"""Blender side of the landmark fit. Run inside background Blender.

    blender -b --factory-startup --disable-autoexec -t 1 --python-exit-code 17 MODEL.blend \
        --python blender_landmark_fit.py -- --spec SPEC.json --out OUTDIR [--save OUT.blend]
    blender ... OUT.blend --python blender_landmark_fit.py -- --verify OUTDIR/report.json

Fit mode reads the object's rest (basis) coordinates, converts them to world
space with the object's matrix_world, computes the fit with landmark_fit.py,
converts the displacements back to local space and writes either a new shape
key (relative to the basis) or a new object copy. The source object's vertex
order, UVs, other shape keys and vertex groups are verified unchanged. The
file is only saved with --save, to a new path. Verify mode reopens a saved
file and checks that the stored result is intact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import landmark_fit as lf  # noqa: E402


# ------------------------------------------------------------------ mesh io
def basis_coords(me):
    n = len(me.vertices)
    co = np.empty(n * 3, np.float32)
    if me.shape_keys and me.shape_keys.reference_key:
        me.shape_keys.reference_key.data.foreach_get("co", co)
    else:
        me.vertices.foreach_get("co", co)
    return co.reshape(n, 3).astype(float)


def key_coords(kb, n):
    co = np.empty(n * 3, np.float32)
    kb.data.foreach_get("co", co)
    return co.reshape(n, 3)


def polygons(me):
    starts = np.empty(len(me.polygons), np.int32)
    totals = np.empty(len(me.polygons), np.int32)
    loops = np.empty(len(me.loops), np.int32)
    me.polygons.foreach_get("loop_start", starts)
    me.polygons.foreach_get("loop_total", totals)
    me.loops.foreach_get("vertex_index", loops)
    return [loops[s:s + t].tolist() for s, t in zip(starts, totals)]


def group_weights(obj, name, n):
    vg = obj.vertex_groups.get(name)
    if vg is None:
        raise lf.FitError(f"vertex group {name} not found on {obj.name}")
    w = np.zeros(n)
    gi = vg.index
    for v in obj.data.vertices:
        for g in v.groups:
            if g.group == gi:
                w[v.index] = g.weight
    return w


def _h(*arrays):
    h = hashlib.sha256()
    for a in arrays:
        h.update(np.ascontiguousarray(a).tobytes())
    return h.hexdigest()


def fingerprint(obj, exclude_key=None):
    """Hashes of what the fit must not change, except the basis/new key."""
    me = obj.data
    n = len(me.vertices)
    out = {"n_verts": n, "n_polys": len(me.polygons), "n_loops": len(me.loops)}
    ev = np.empty(len(me.edges) * 2, np.int32)
    me.edges.foreach_get("vertices", ev)
    lv = np.empty(len(me.loops), np.int32)
    me.loops.foreach_get("vertex_index", lv)
    out["topology"] = _h(ev, lv)
    uvs = {}
    for layer in me.uv_layers:
        a = np.empty(len(me.loops) * 2, np.float32)
        layer.data.foreach_get("uv", a)
        uvs[layer.name] = _h(a)
    out["uv"] = uvs
    keys = {}
    if me.shape_keys:
        ref = key_coords(me.shape_keys.reference_key, n)
        for kb in me.shape_keys.key_blocks:
            if kb.name == exclude_key or kb == me.shape_keys.reference_key:
                continue
            # relative offset, rounded to float32 noise so a basis shift that
            # is carried into every key compares equal
            d = key_coords(kb, n) - (key_coords(kb.relative_key, n) if kb.relative_key else ref)
            keys[kb.name] = {"relative_key": kb.relative_key.name if kb.relative_key else None,
                             "max_abs": float(np.abs(d).max()) if n else 0.0, "delta": d}
    out["keys"] = keys
    groups = {}
    for vg in obj.vertex_groups:
        groups[vg.name] = None
    wts = {g: np.zeros(n, np.float32) for g in groups}
    names = {vg.index: vg.name for vg in obj.vertex_groups}
    for v in me.vertices:
        for g in v.groups:
            wts[names[g.group]][v.index] = g.weight
    out["groups"] = {g: _h(w) for g, w in wts.items()}
    return out


def compare_fingerprints(a, b, tol):
    problems = []
    for k in ("n_verts", "n_polys", "n_loops", "topology", "uv", "groups"):
        if a[k] != b[k]:
            problems.append(f"{k} changed")
    if set(a["keys"]) != set(b["keys"]):
        problems.append(f"shape key set changed: {sorted(a['keys'])} -> {sorted(b['keys'])}")
    for k in set(a["keys"]) & set(b["keys"]):
        da, db = a["keys"][k]["delta"], b["keys"][k]["delta"]
        if a["keys"][k]["relative_key"] != b["keys"][k]["relative_key"]:
            problems.append(f"shape key {k} relative key changed")
        elif np.abs(da - db).max(initial=0) > tol:
            problems.append(f"shape key {k} offset changed by {np.abs(da - db).max():.3g}")
    return problems


def strip(fp):
    fp = dict(fp)
    fp["keys"] = {k: {kk: vv for kk, vv in v.items() if kk != "delta"} for k, v in fp["keys"].items()}
    return fp


# ------------------------------------------------------------------ cameras
def camera_spec(obj, scene):
    c = obj.data
    if c.type != "PERSP":
        raise lf.FitError(f"camera {obj.name}: only perspective cameras are supported")
    r = scene.render
    W = int(r.resolution_x * r.resolution_percentage / 100)
    H = int(r.resolution_y * r.resolution_percentage / 100)
    if abs(r.pixel_aspect_x - r.pixel_aspect_y) > 1e-9:
        raise lf.FitError("non-square render pixels are not supported")
    return {"matrix_world": [list(row) for row in obj.matrix_world], "lens_mm": c.lens,
            "sensor_width_mm": c.sensor_width, "sensor_height_mm": c.sensor_height,
            "sensor_fit": c.sensor_fit, "shift_x": c.shift_x, "shift_y": c.shift_y,
            "resolution": [W, H]}


def visibility(cams, X0, Vw, faces, tol):
    tris = []
    for f in faces:
        for j in range(1, len(f) - 1):
            tris.append((f[0], f[j], f[j + 1]))
    bvh = BVHTree.FromPolygons([Vector(p) for p in Vw], tris, all_triangles=True)
    out = {}
    for vn, cam in cams.items():
        out[vn] = {}
        for a, X in X0.items():
            d = np.asarray(X) - cam.C
            dist = float(np.linalg.norm(d))
            hit = bvh.ray_cast(Vector(cam.C), Vector(d / dist), max(dist - tol, 0.0))
            out[vn][a] = hit[0] is None
    return out


# ------------------------------------------------------------------ fit
def resolve_anchor(obj, a, n):
    if "vertex" in a:
        return {"index": [int(a["vertex"])], "weight": [1.0]}
    if "vertices" in a:
        idx = [int(i) for i in a["vertices"]]
        return {"index": idx, "weight": [float(w) for w in a.get("weights", [1.0] * len(idx))]}
    if "group" in a:
        w = group_weights(obj, a["group"], n)
        idx = np.nonzero(w > 0)[0]
        if not len(idx):
            raise lf.FitError(f"anchor group {a['group']} is empty")
        return {"index": idx.tolist(), "weight": w[idx].tolist()}
    raise lf.FitError("an anchor needs vertex, vertices or group")


def run_fit(spec, base, out_dir, save, overwrite):
    obj = bpy.data.objects.get(spec["object"])
    if obj is None or obj.type != "MESH":
        raise lf.FitError(f"mesh object {spec['object']} not found")
    if obj.mode != "OBJECT":
        raise lf.FitError("object must be in Object Mode")
    me = obj.data
    n = len(me.vertices)
    Mw = np.array(obj.matrix_world, float)
    A = Mw[:3, :3]
    det = float(np.linalg.det(A))
    sv = np.linalg.svd(A, compute_uv=False)
    warnings = []
    if sv.min() < 1e-9 * max(sv.max(), 1e-30) or abs(det) < 1e-18:
        raise lf.FitError(f"{obj.name}: zero or degenerate scale in matrix_world "
                          f"(singular values {sv.tolist()}); apply or fix the transform first")
    if det < 0:
        warnings.append("object transform is mirrored (negative determinant): left/right names "
                        "refer to world space, not the mesh's local axes")
    if sv.max() / sv.min() > 1.0001:
        warnings.append(f"non-uniform object scale {sv.round(6).tolist()}: limits and radii are "
                        "measured in world space")
    mods = [m.name + ":" + m.type for m in obj.modifiers if m.show_viewport or m.show_render]
    if mods:
        warnings.append(f"modifiers {mods} are not evaluated: anchors and the field use the base "
                        "mesh, so check the evaluated surface separately")
    if me.shape_keys and any(kb.value != 0 for kb in me.shape_keys.key_blocks[1:]):
        warnings.append("other shape keys are active; the fit is measured on the basis")
    if me.shape_keys and me.shape_keys.use_relative is False:
        raise lf.FitError("absolute shape keys are not supported")
    L = basis_coords(me)
    Vw = L @ A.T + Mw[:3, 3]
    faces = polygons(me)

    anchors = {k: resolve_anchor(obj, a, n) for k, a in spec["anchors"].items()}

    # cameras and observations
    cams, obs = {}, {}
    if spec.get("registration"):
        res = json.loads((base / spec["registration"]).read_text(encoding="utf-8"))
        c, o = lf.cameras_from_registration(res, spec.get("registration_to_world"),
                                            spec.get("camera_sigma", "loo"))
        cams.update(c)
        obs.update(o)
        lm = res.get("model", {}).get("landmarks_m", {})
        T = np.asarray(spec.get("registration_to_world", np.eye(4)), float)
        for k, a in anchors.items():
            if k in lm:
                p = T[:3, :3] @ np.asarray(lm[k]) + T[:3, 3]
                x = (Vw[a["index"]] * np.asarray(a["weight"])[:, None]).sum(0) / sum(a["weight"])
                gap = float(np.linalg.norm(p - x))
                spec.setdefault("_frame_check", {})[k] = gap
    if spec.get("cameras"):
        cams.update(lf.load_cameras(spec["cameras"]))
    for cname in spec.get("scene_cameras", []):
        cobj = bpy.data.objects.get(cname)
        if cobj is None or cobj.type != "CAMERA":
            raise lf.FitError(f"camera object {cname} not found")
        s = camera_spec(cobj, bpy.context.scene)
        s.update(spec.get("scene_camera_options", {}).get(cname, {}))
        cams[cname] = lf.Camera.from_blender(cname, s)
    for vn, pts in (spec.get("observations") or {}).items():
        obs.setdefault(vn, {}).update(pts)
    unknown_views = set(obs) - set(cams)
    if unknown_views:
        warnings.append(f"observations for views without cameras ignored: {sorted(unknown_views)}")

    pins = spec.get("pins", {})
    pin_w = np.zeros(n)
    for g in pins.get("groups", []):
        pin_w = np.maximum(pin_w, group_weights(obj, g, n))
    region_w = None
    if spec.get("region", {}).get("groups"):
        region_w = np.zeros(n)
        for g in spec["region"]["groups"]:
            region_w = np.maximum(region_w, group_weights(obj, g, n))
    rigid = [np.nonzero(group_weights(obj, g, n) > 0)[0] for g in spec.get("rigid_groups", [])]
    limits = dict(spec.get("limits", {}))
    if pins.get("boundary"):
        limits["pin_boundary"] = True
    if spec.get("region", {}).get("radius"):
        limits["radius"] = spec["region"]["radius"]
    opts = lf.resolve_options(limits, lf.mesh_rms_radius(Vw))
    X0 = {k: (Vw[a["index"]] * np.asarray(a["weight"])[:, None]).sum(0) / sum(a["weight"])
          for k, a in anchors.items()}
    vis = None
    if opts["occlusion"] != "off" and cams and faces:
        vis = visibility(cams, X0, Vw, faces, opts["occlusion_tolerance"])

    delta_w, rep = lf.plan_fit(Vw, faces, anchors, cams, obs, spec.get("targets_3d"), limits,
                               pin_w, region_w, pins.get("anchors", []), rigid, vis)
    rep["warnings"] = warnings + rep["warnings"]
    if "_frame_check" in spec:
        rep["frame_check_registration_vs_anchor"] = spec["_frame_check"]
        big = {k: v for k, v in spec["_frame_check"].items() if v > opts["max_shift"]}
        if big:
            rep["warnings"].append(
                f"registration landmarks lie far from the anchors ({ {k: round(v, 5) for k, v in big.items()} }): "
                "the cameras may be in another frame, or anchors map to other features")
    if vis is not None:
        rep["model_visibility"] = vis
    delta_l = delta_w @ np.linalg.inv(A).T

    # ---- write
    out = spec.get("output", {})
    mode = out.get("mode", "shape_key")
    key_name = out.get("name", "LandmarkFit")
    before = fingerprint(obj)
    if mode == "shape_key":
        target = obj
        if me.shape_keys is None:
            obj.shape_key_add(name="Basis", from_mix=False)
        if me.shape_keys.key_blocks.get(key_name):
            raise lf.FitError(f"shape key {key_name} already exists; choose another output name")
        kb = obj.shape_key_add(name=key_name, from_mix=False)
        kb.relative_key = me.shape_keys.reference_key
        co = basis_coords(me) + delta_l
        kb.data.foreach_set("co", co.astype(np.float32).ravel())
        kb.value = float(out.get("value", 0.0))
        kb.slider_min = min(0.0, kb.slider_min)
        me.update()
        after = fingerprint(obj, exclude_key=key_name)
        realised = key_coords(kb, n) - basis_coords(me)
    elif mode == "copy":
        target = obj.copy()
        target.data = me.copy()
        target.name = out.get("name", obj.name + "_LandmarkFit")
        target.data.name = target.name
        for col in obj.users_collection:
            col.objects.link(target)
        tme = target.data
        co = basis_coords(tme) + delta_l
        tme.vertices.foreach_set("co", co.astype(np.float32).ravel())
        if tme.shape_keys:
            # carry the shift into every key so their offsets stay as they were
            for kb in tme.shape_keys.key_blocks:
                kco = key_coords(kb, n).astype(float) + delta_l
                kb.data.foreach_set("co", kco.astype(np.float32).ravel())
        tme.update()
        after = fingerprint(target)
        realised = basis_coords(tme) - L
        src_after = fingerprint(obj)
        if compare_fingerprints(before, src_after, 0.0) or not np.array_equal(basis_coords(me), L):
            raise lf.FitError("source object changed while making the copy")
    else:
        raise lf.FitError("output.mode must be shape_key or copy")
    tol = 1e-5 * max(rep["mesh_rms_radius"], 1e-6) / max(sv.min(), 1e-30) + 1e-7
    problems = compare_fingerprints(before, after, tol)
    rel_err = float(np.abs(realised - delta_l).max()) if n else 0.0
    rep["output"] = {"mode": mode, "object": target.name, "key": key_name if mode == "shape_key" else None,
                     "value": float(out.get("value", 0.0)) if mode == "shape_key" else None,
                     "preservation_problems": problems, "max_write_error_local": rel_err,
                     "fingerprint_before": strip(before), "fingerprint_after": strip(after)}
    if problems:
        rep["warnings"].append(f"preservation check failed: {problems}")
    out_dir.mkdir(parents=True, exist_ok=True)
    np.save(out_dir / "delta_local.npy", delta_l.astype(np.float32))
    if out.get("svg", True):
        for vn, cam in cams.items():
            lf.write_svg(out_dir / f"view-{_safe(vn)}.svg", cam, Vw, delta_w, rep, obs)
    if save:
        save = Path(save).resolve()
        src = Path(bpy.data.filepath).resolve() if bpy.data.filepath else None
        if src is not None and save == src:
            raise lf.FitError("refusing to overwrite the source .blend; give a new --save path")
        if save.exists() and not overwrite:
            raise lf.FitError(f"{save} exists; pass --overwrite-output or choose a new path")
        save.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(save), copy=True, check_existing=False,
                                    compress=False)
        rep["output"]["saved"] = str(save)
    rep["blender"] = bpy.app.version_string
    (out_dir / "report.json").write_text(lf.to_json(rep), encoding="utf-8")
    (out_dir / "report.txt").write_text(lf.text_report(rep), encoding="utf-8")
    print(lf.text_report(rep))
    return rep


def _safe(s):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in s)


def verify(report_path):
    rep = json.loads(Path(report_path).read_text(encoding="utf-8"))
    o = rep["output"]
    obj = bpy.data.objects.get(o["object"])
    problems = []
    if obj is None:
        problems.append(f"object {o['object']} missing after reopen")
    else:
        me = obj.data
        n = len(me.vertices)
        expected = np.load(Path(report_path).parent / "delta_local.npy").astype(float)
        if o["mode"] == "shape_key":
            kb = me.shape_keys and me.shape_keys.key_blocks.get(o["key"])
            if not kb:
                problems.append("fit shape key missing")
            else:
                got = key_coords(kb, n) - basis_coords(me)
                err = float(np.abs(got - expected).max())
                if err > 1e-5 * rep["mesh_rms_radius"] + 1e-6:
                    problems.append(f"shape key differs by {err}")
                if abs(kb.value - o["value"]) > 1e-6:
                    problems.append("shape key value changed")
            fp = strip(fingerprint(obj, exclude_key=o["key"]))
        else:
            fp = strip(fingerprint(obj))
        want = o["fingerprint_after"]
        for k in ("n_verts", "topology", "uv", "groups"):
            if fp[k] != want[k]:
                problems.append(f"{k} differs after reopen")
        if set(fp["keys"]) != set(want["keys"]):
            problems.append("shape key set differs after reopen")
    result = {"reopened": bpy.data.filepath, "problems": problems, "ok": not problems}
    (Path(report_path).parent / "reopen.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result))
    return result


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec")
    ap.add_argument("--out")
    ap.add_argument("--save")
    ap.add_argument("--overwrite-output", action="store_true")
    ap.add_argument("--verify")
    a = ap.parse_args(argv)
    if a.verify:
        r = verify(a.verify)
        sys.exit(0 if r["ok"] else 2)
    spec_path = Path(a.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if spec.get("schema") not in (None, lf.SCHEMA):
        raise lf.FitError(f"unknown spec schema {spec.get('schema')}")
    rep = run_fit(spec, spec_path.parent, Path(a.out).resolve(), a.save, a.overwrite_output)
    sys.exit(2 if rep["output"]["preservation_problems"] else 0)


if __name__ == "__main__":
    main()
