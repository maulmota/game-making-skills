"""Fit armature skin weights on a close garment from a bound donor mesh.

Run in stock background Blender (5.3) with the source .blend opened read-only:

    blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 \
        SRC.blend --python fit_weights.py -- --spec SPEC.json --out NEW.blend --report NEW.json

Correspondence is made in rest-pose world space (shape keys applied, modifiers
off, armature at REST). Each target vertex takes the barycentric blend of the
donor's normalized deform weights on the nearest accepted donor triangle. The
fit fails closed: any unmapped, distant, misoriented, ambiguous or
bone-restricted vertex, or an unsupported setup, writes the report and exits 3
without saving a .blend. The source file is never saved. Exit 2 = bad usage.
"""
import argparse
import hashlib
import json
import math
import os
import sys
import time
from array import array

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc

VERSION = "0.1"
DEFAULTS = {
    "armature": None,            # inferred from the donor's single Armature modifier
    "max_distance": 0.02,        # world units, nearest accepted donor surface
    "max_normal_angle": 60.0,    # degrees between target vertex normal and donor face normal
    "ambiguity_ratio": 1.5,      # other surface within best*ratio + margin ...
    "ambiguity_margin": 0.002,
    "ambiguity_delta": 0.35,     # ... whose weights differ by more than this (half L1) -> ambiguous
    "donor_region": None,        # {"group": name, "min_weight": 0.5}: default donor faces
    "regions": [],               # [{"target_group", "donor_group", "bones", "min_weight"}]
    "unmapped": "default",       # target vertices outside every region: "default" or "fail"
    "bones": None,               # global bone allowlist
    "deny_bones": [],
    "max_dropped": 0.15,         # largest weight share removed by a bone restriction
    "max_influences": 4,
    "prune": 0.01,
    "replace_existing_deform": False,
    "max_failures_listed": 200,
}


class Refuse(Exception):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def topology_hash(me):
    """Hash base coordinates, edges, faces and shape keys of an original mesh."""
    h = hashlib.sha256()
    for coll, attr, kind, width in ((me.vertices, "co", "f", 3), (me.edges, "vertices", "i", 2),
                                    (me.polygons, "loop_start", "i", 1),
                                    (me.polygons, "loop_total", "i", 1), (me.loops, "vertex_index", "i", 1)):
        buf = array(kind, [0]) * (len(coll) * width)
        coll.foreach_get(attr, buf)
        h.update(attr.encode() + buf.tobytes())
    if me.shape_keys:
        for kb in me.shape_keys.key_blocks:
            buf = array("f", [0.0]) * (len(me.vertices) * 3)
            kb.data.foreach_get("co", buf)
            h.update(kb.name.encode() + buf.tobytes())
    return h.hexdigest()


def group_table(obj):
    """{group name: {vertex index: weight}} for every vertex group of obj."""
    names = {g.index: g.name for g in obj.vertex_groups}
    table = {n: {} for n in names.values()}
    for v in obj.data.vertices:
        for g in v.groups:
            if g.group in names:
                table[names[g.group]][v.index] = g.weight
    return table


def groups_hash(table, names):
    h = hashlib.sha256()
    for n in sorted(names):
        h.update(n.encode() + b"\0")
        for vi, w in sorted(table.get(n, {}).items()):
            h.update(f"{vi}:{w:.6f};".encode())
    return h.hexdigest()


def weights_hash(obj, deform):
    t = group_table(obj)
    return groups_hash(t, [n for n in t if n in deform])


def armature_modifiers(obj):
    return [m for m in obj.modifiers if m.type == "ARMATURE"]


def rest_geometry(obj, arm):
    """World-space rest positions/normals with shape keys, no modifiers, armature at REST."""
    saved = [(m, m.show_viewport) for m in obj.modifiers]
    pose = arm.data.pose_position
    try:
        for m, _ in saved:
            m.show_viewport = False
        arm.data.pose_position = "REST"
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()
        ev = obj.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            if len(me.vertices) != len(obj.data.vertices):
                raise Refuse("unsupported", object=obj.name, why="vertex count changes without modifiers")
            mw = ev.matrix_world.copy()
            nm = mw.to_3x3().inverted_safe().transposed()
            co = [mw @ v.co for v in me.vertices]
            vn = [(nm @ v.normal).normalized() for v in me.vertices]
            me.calc_loop_triangles()
            tris = [tuple(t.vertices) for t in me.loop_triangles]
            tn = [(nm @ t.normal).normalized() for t in me.loop_triangles]
        finally:
            ev.to_mesh_clear()
    finally:
        for m, s in saved:
            m.show_viewport = s
        arm.data.pose_position = pose
        bpy.context.view_layer.update()
    return co, vn, tris, tn, mw


def finalize(w, max_inf, prune):
    tot = sum(w.values())
    if tot <= 1e-9:
        return None, 1.0
    items = sorted(((k, v / tot) for k, v in w.items()), key=lambda kv: -kv[1])
    kept = [(k, v) for k, v in items[:max_inf] if v >= prune]
    if not kept:
        return None, 1.0
    s = sum(v for _, v in kept)
    return {k: v / s for k, v in kept}, 1.0 - s


def half_l1(a, b):
    return 0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b))


def load_spec(path):
    with open(path, encoding="utf-8") as fh:
        spec = json.load(fh)
    unknown = set(spec) - set(DEFAULTS) - {"donor", "target", "note"}
    if unknown:
        raise Refuse("bad_spec", unknown_keys=sorted(unknown))
    for key in ("donor", "target"):
        if not isinstance(spec.get(key), str):
            raise Refuse("bad_spec", missing=key)
    cfg = dict(DEFAULTS)
    cfg.update(spec)
    if cfg["unmapped"] not in ("default", "fail"):
        raise Refuse("bad_spec", unmapped=cfg["unmapped"])
    return cfg


def check_setup(cfg):
    donor = bpy.data.objects.get(cfg["donor"])
    target = bpy.data.objects.get(cfg["target"])
    for role, ob in (("donor", donor), ("target", target)):
        if ob is None or ob.type != "MESH":
            raise Refuse("unsupported", why=f"{role} is missing or not a mesh", name=cfg[role])
        if ob.name not in bpy.context.view_layer.objects:
            raise Refuse("unsupported", why=f"{role} is not in the active view layer", name=ob.name)
        if ob.parent_type in ("BONE", "VERTEX", "VERTEX_3") and ob.parent:
            raise Refuse("unsupported", why=f"{role} uses a {ob.parent_type} parent")
    if donor == target or donor.data == target.data:
        raise Refuse("unsupported", why="donor and target share data")
    mods = armature_modifiers(donor)
    if len(mods) != 1 or mods[0].object is None:
        raise Refuse("unsupported", why="donor needs exactly one Armature modifier with an object",
                     found=len(mods))
    dm = mods[0]
    if not dm.use_vertex_groups or dm.use_bone_envelopes or dm.use_multi_modifier or dm.vertex_group:
        raise Refuse("unsupported", why="donor Armature modifier must deform only by vertex groups "
                     "(no envelopes, multi-modifier or mask group)")
    arm = dm.object
    if cfg["armature"] and cfg["armature"] != arm.name:
        raise Refuse("unsupported", why="spec armature differs from the donor's", donor_uses=arm.name)
    for m in armature_modifiers(target):
        if m.object not in (None, arm):
            raise Refuse("unsupported", why="target already deforms with another armature",
                         modifier=m.name)
    if len(armature_modifiers(target)) > 1:
        raise Refuse("unsupported", why="target has several Armature modifiers")
    deform = {b.name for b in arm.data.bones if b.use_deform}
    for key in ("bones", "deny_bones"):
        for b in cfg[key] or []:
            if b not in deform:
                raise Refuse("bad_spec", why=f"{key} names an unknown or non-deform bone", bone=b)
    for r in cfg["regions"]:
        for b in r.get("bones") or []:
            if b not in deform:
                raise Refuse("bad_spec", why="region names an unknown or non-deform bone", bone=b)
    before_mods = []
    for m in donor.modifiers:
        if m == dm:
            break
        if m.show_viewport or m.show_render:
            before_mods.append(m.type)
    return donor, target, arm, dm, deform, before_mods


def member(table, group, minw):
    return {vi for vi, w in table.get(group, {}).items() if w >= minw}


def fit(cfg, report):
    donor, target, arm, dm, deform, before_mods = check_setup(cfg)
    warnings = report["warnings"]
    if before_mods:
        warnings.append(f"donor modifiers before Armature are ignored for correspondence: {before_mods}")
    if donor.data.shape_keys:
        warnings.append("donor shape keys are included at their current values")
    dtable = group_table(donor)
    ttable = group_table(target)
    t_nondeform = [n for n in ttable if n not in deform]
    t_deform_used = sorted(n for n in ttable if n in deform and ttable[n])
    if t_deform_used and not cfg["replace_existing_deform"]:
        raise Refuse("existing_deform_weights", groups=t_deform_used)
    for r in cfg["regions"]:
        if r.get("target_group") not in ttable:
            raise Refuse("bad_spec", why="region target_group missing on target", group=r.get("target_group"))
        if r.get("donor_group") not in dtable:
            raise Refuse("bad_spec", why="region donor_group missing on donor", group=r.get("donor_group"))
    if cfg["donor_region"] and cfg["donor_region"].get("group") not in dtable:
        raise Refuse("bad_spec", why="donor_region group missing", group=cfg["donor_region"].get("group"))

    report["input"]["target_topology"] = topology_hash(target.data)
    report["input"]["target_nondeform_groups"] = sorted(t_nondeform)
    report["input"]["target_nondeform_hash"] = groups_hash(ttable, t_nondeform)
    report["input"]["donor_topology"] = topology_hash(donor.data)

    # Donor deform weights, normalized per vertex as the Armature modifier does.
    dco, _dvn, dtris, dtn, _ = rest_geometry(donor, arm)
    tco, tvn, _tt, _tn, tmw = rest_geometry(target, arm)
    W = [dict() for _ in dco]
    for name, wmap in dtable.items():
        if name in deform:
            for vi, w in wmap.items():
                if w > 0.0:
                    W[vi][name] = w
    for wv in W:
        s = sum(wv.values())
        for k in wv:
            wv[k] /= s
    unweighted = {i for i, wv in enumerate(W) if not wv}
    weighted_tris = [i for i, t in enumerate(dtris) if not (set(t) & unweighted)]
    report["donor"] = {"name": donor.name, "vertices": len(dco), "triangles": len(dtris),
                       "unweighted_vertices": len(unweighted),
                       "triangles_excluded_unweighted": len(dtris) - len(weighted_tris),
                       "modifiers_before_armature": before_mods}

    trees = {}

    def tree_for(group, minw):
        key = (group, minw)
        if key not in trees:
            ok = member(dtable, group, minw) if group else None
            idx = [i for i in weighted_tris if ok is None or all(v in ok for v in dtris[i])]
            if not idx:
                raise Refuse("bad_spec", why="donor region has no weighted triangles", group=group)
            trees[key] = (BVHTree.FromPolygons(dco, [dtris[i] for i in idx], all_triangles=True), idx)
        return trees[key]

    dr = cfg["donor_region"] or {}
    default = {"name": "default", "tree": (dr.get("group"), dr.get("min_weight", 0.5)),
               "bones": cfg["bones"]}
    regions = []
    for r in cfg["regions"]:
        regions.append({"name": r["target_group"], "members": member(ttable, r["target_group"], r.get("min_weight", 0.5)),
                        "tree": (r["donor_group"], r.get("min_weight", 0.5)),
                        "bones": r.get("bones") or cfg["bones"]})
    deny = set(cfg["deny_bones"])
    cos_max = math.cos(math.radians(cfg["max_normal_angle"]))
    md, ratio, margin, delta = cfg["max_distance"], cfg["ambiguity_ratio"], cfg["ambiguity_margin"], cfg["ambiguity_delta"]

    def interp(t, loc):
        a, b, c = dtris[t]
        bc = poly_3d_calc([dco[a], dco[b], dco[c]], loc)
        out = {}
        for vi, f in zip((a, b, c), bc):
            for k, w in W[vi].items():
                out[k] = out.get(k, 0.0) + f * w
        return out, (a, b, c), bc

    results, anchors, failures = {}, [], []
    counts = {}
    dists, dropped_max, pruned_max = [], 0.0, 0.0
    for vi, (co, n) in enumerate(zip(tco, tvn)):
        hits = [r for r in regions if vi in r["members"]]
        if len(hits) > 1:
            failures.append({"v": vi, "reason": "region_overlap", "regions": [r["name"] for r in hits]})
            continue
        reg = hits[0] if hits else (default if cfg["unmapped"] == "default" else None)
        if reg is None:
            failures.append({"v": vi, "reason": "unmapped"})
            continue
        tree, idx = tree_for(*reg["tree"])
        cands = tree.find_nearest_range(co, md)
        if not cands:
            near = tree.find_nearest(co)
            failures.append({"v": vi, "reason": "too_far", "region": reg["name"],
                             "nearest": round(near[3], 6) if near[0] is not None else None})
            continue
        valid = sorted((d, idx[i], loc) for loc, _nn, i, d in cands if n.dot(dtn[idx[i]]) >= cos_max)
        if not valid:
            failures.append({"v": vi, "reason": "normal", "region": reg["name"],
                             "nearest": round(min(c[3] for c in cands), 6)})
            continue
        d0, t0, l0 = valid[0]
        w0, tri, bc = interp(t0, l0)
        amb = None
        for d, t, loc in valid[1:]:
            if d > d0 * ratio + margin:
                break
            w, _, _ = interp(t, loc)
            diff = half_l1(w0, w)
            if diff > delta:
                amb = {"best": round(d0, 6), "other": round(d, 6), "weight_difference": round(diff, 3),
                       "best_bone": max(w0, key=w0.get), "other_bone": max(w, key=w.get)}
                break
        if amb:
            failures.append(dict(v=vi, reason="ambiguous", region=reg["name"], **amb))
            continue
        allow = set(reg["bones"]) if reg["bones"] else None
        drop = sum(w for k, w in w0.items() if k in deny or (allow is not None and k not in allow))
        if drop > cfg["max_dropped"]:
            failures.append({"v": vi, "reason": "bone_restriction", "region": reg["name"],
                             "dropped": round(drop, 3), "bones": {k: round(w, 3) for k, w in w0.items() if w > 0.01}})
            continue
        kept = {k: w for k, w in w0.items() if k not in deny and (allow is None or k in allow)}
        final, pruned = finalize(kept, cfg["max_influences"], cfg["prune"])
        if final is None:
            failures.append({"v": vi, "reason": "no_weight", "region": reg["name"]})
            continue
        dropped_max, pruned_max = max(dropped_max, drop), max(pruned_max, pruned)
        results[vi] = final
        anchors.append([vi, *tri, *(round(x, 6) for x in bc)])
        dists.append(d0)
        counts[reg["name"]] = counts.get(reg["name"], 0) + 1

    dists.sort()
    pct = (lambda q: round(dists[min(len(dists) - 1, int(q * len(dists)))], 6)) if dists else (lambda q: None)
    by_reason = {}
    for f in failures:
        by_reason[f["reason"]] = by_reason.get(f["reason"], 0) + 1
    report["target"] = {"name": target.name, "vertices": len(tco), "bound": len(results),
                        "by_region": counts, "distance": {"p50": pct(0.5), "p95": pct(0.95), "max": pct(1.0)},
                        "max_dropped": round(dropped_max, 4), "max_pruned": round(pruned_max, 4)}
    report["failures"] = {"count": len(failures), "by_reason": by_reason,
                          "listed": failures[:cfg["max_failures_listed"]]}
    if failures:
        raise Refuse("unbound_vertices", by_reason=by_reason)

    # Write: clear old deform groups (only when allowed), add weights, ensure the modifier.
    for name in [n for n in ttable if n in deform]:
        target.vertex_groups.remove(target.vertex_groups[name])
    groups = {}
    for vi, wv in results.items():
        for k, w in wv.items():
            if k not in groups:
                groups[k] = target.vertex_groups.new(name=k)
            groups[k].add([vi], w, "REPLACE")
    tm = armature_modifiers(target)
    if tm:
        mod = tm[0]
        mod.object = arm
        added = False
    else:
        mod = target.modifiers.new("Armature", "ARMATURE")
        mod.object = arm
        added = True
        if len(target.modifiers) > 1:
            target.modifiers.move(len(target.modifiers) - 1, 0)
    mod.use_vertex_groups, mod.use_bone_envelopes = True, False
    mod.use_deform_preserve_volume = dm.use_deform_preserve_volume
    after = group_table(target)
    if groups_hash(after, t_nondeform) != report["input"]["target_nondeform_hash"]:
        raise RuntimeError("non-deform groups changed while writing")
    if topology_hash(target.data) != report["input"]["target_topology"]:
        raise RuntimeError("target topology changed while writing")
    report["result"] = {"armature": arm.name, "modifier": mod.name, "modifier_added": added,
                        "modifier_index": list(target.modifiers).index(mod),
                        "bones": sorted(groups), "weights_hash": weights_hash(target, deform),
                        "target_matrix_world": [list(r) for r in tmw]}
    report["anchors"] = anchors


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="fit_weights.py")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True, help="new .blend to create")
    ap.add_argument("--report", required=True, help="new JSON report to create")
    a = ap.parse_args(argv)
    src = bpy.data.filepath
    out, rep = os.path.abspath(a.out), os.path.abspath(a.report)
    problems = []
    if not src:
        problems.append("open the source .blend on the command line")
    if os.path.exists(out) or os.path.exists(rep):
        problems.append("--out and --report must not exist")
    if src and os.path.normcase(os.path.abspath(src)) in (os.path.normcase(out), os.path.normcase(rep)):
        problems.append("--out/--report must differ from the source")
    if not out.lower().endswith(".blend") or os.path.normcase(out) == os.path.normcase(rep):
        problems.append("--out must be a .blend distinct from --report")
    if problems:
        print("fit_weights: " + "; ".join(problems), file=sys.stderr)
        sys.exit(2)
    src_sha = sha256_file(src)
    report = {"tool": "fit_weights.py", "version": VERSION, "blender": bpy.app.version_string,
              "script_sha256": sha256_file(__file__) if os.path.isfile(__file__) else None,
              "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "status": "running",
              "input": {"path": os.path.abspath(src), "sha256": src_sha}, "out": out,
              "spec_path": os.path.abspath(a.spec), "warnings": []}
    code = 0
    try:
        cfg = load_spec(a.spec)
        report["settings"] = cfg
        report["frame"] = bpy.context.scene.frame_current
        fit(cfg, report)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=out, copy=True, check_existing=False)
        report["out_sha256"] = sha256_file(out)
        report["status"] = "ok"
    except Refuse as e:
        report["status"] = "refused"
        report["refusal"] = {"reason": e.reason, **e.details}
        code = 3
    report["input"]["sha256_after"] = sha256_file(src)
    report["input"]["unchanged"] = report["input"]["sha256_after"] == src_sha
    os.makedirs(os.path.dirname(rep), exist_ok=True)
    with open(rep, "x", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    print(f"fit_weights: {report['status']}"
          + (f" ({report['refusal']['reason']})" if code else f" -> {out}"))
    if not report["input"]["unchanged"]:
        code = 17
    sys.stdout.flush()
    sys.exit(code)


main()
