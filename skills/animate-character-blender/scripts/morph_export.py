"""Bake evaluated relative shape weights. Run export and verify in separate background Blender sessions."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import bpy
import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import morph_sidecar as side

HEAD_MM, PART_MM = .001, .005
ROUND = 2*side.QUANTUM
RULES = {"MIN": np.min, "MAX": np.max, "AVERAGE": np.mean, "SUM": np.sum}


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def save(path, doc):
    text = json.dumps(doc, indent=1, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        f.write(text)


def rounded(v):
    return round(float(v), 8)


def go(scene, f):
    scene.frame_set(math.floor(f), subframe=f-math.floor(f))


def blocks(key):
    return {b.name: b for b in key.key_blocks if b != key.reference_key}


def paths(key):
    return {b.path_from_id("value"): n for n,b in blocks(key).items()}


def bind(owner, name, target, slot_id):
    act = bpy.data.actions.get(name)
    need(act and not act.library, f"No local action {name!r}")
    slots = [s for s in act.slots if s.target_id_type == target and (not slot_id or s.identifier == slot_id)]
    need(len(slots) == 1, f"Choose one {target} slot on {name!r}, found {len(slots)}")
    slot = slots[0]
    need(len(act.layers) == 1 and len(act.layers[0].strips) == 1, "Use one keyframe strip per action")
    bag = act.layers[0].strips[0].channelbag(slot)
    need(bag and len(bag.fcurves), f"No curves on {slot.identifier}")
    keyed = {}
    mapping = paths(owner) if target == "KEY" else None
    for c in bag.fcurves:
        path = c.data_path
        need(not c.mute and not (c.group and c.group.mute) and c.is_valid and len(c.keyframe_points)
             and not c.modifiers and not c.sampled_points, f"Inactive or unsupported action curve {path}")
        if mapping is not None:
            need(path in mapping and c.array_index == 0 and mapping[path] not in keyed, f"Unbound shape curve {path}")
            keyed[mapping[path]] = c
        else:
            value = owner.path_resolve(path)
            need(0 <= c.array_index < (len(value) if hasattr(value, "__len__") else 1), f"Unbound body curve {path}")
    ad = owner.animation_data_create()
    need(not ad.nla_tracks, f"NLA would mix on {owner.name}")
    ad.use_nla = False
    ad.action, ad.action_slot = act, slot
    need(ad.action == act and ad.action_slot == slot, f"Could not bind {slot.identifier}")
    return act, slot.identifier, keyed


def links(key):
    return key.animation_data.drivers if key.animation_data else ()


def followers(scene, primary):
    out = []
    for o in scene.objects:
        key = o.type == "MESH" and o.data.shape_keys
        if key and key != primary and any(t.id == primary for f in links(key)
                for v in f.driver.variables for t in v.targets):
            out.append(o)
    linked = {o.data.shape_keys for o in out}
    for o in scene.objects:
        key = o.type == "MESH" and o.data.shape_keys
        if key and any(t.id in linked for f in links(key) for v in f.driver.variables for t in v.targets):
            raise ValueError(f"Indirect morph dependency on {o.name}")
    return sorted(out, key=lambda o: o.name)


def inspect_drivers(key, primary, keyed):
    """Only direct property links. A follower must copy each same-named primary control."""
    own, source, rules, edges = paths(key), paths(primary), {}, {}
    for c in links(key):
        d, p = c.driver, c.data_path
        need(d.type in RULES and d.variables and not c.mute and c.is_valid and d.is_valid and
             p in own and c.array_index == 0 and not c.modifiers and not c.sampled_points,
             f"Unsupported driver {key.name} {p} ({d.type})")
        n = own[p]
        need(n not in rules and n not in keyed, f"Conflicting driver {key.name} {p}")
        inputs = []
        for v in d.variables:
            t = v.targets[0]
            need(v.type == "SINGLE_PROP" and t.id == primary and t.data_path in source and
                 not getattr(t, "use_fallback_value", False), f"Invalid driver source for {p}")
            inputs.append(dict(var=v.name, id=primary.name, path=t.data_path))
        edges[n] = [source[i["path"]] for i in inputs]
        need(key == primary or edges[n] == [n], f"Dependency mismatch on {key.name} {p}")
        rules[n] = dict(type=d.type, inputs=inputs, expression=None, modifiers=[],
                        mapping_keys=[list(k.co) for k in c.keyframe_points])
    if key != primary:
        need(set(rules) == set(own.values()), f"Missing follow driver on {key.name}")
    else:
        while edges:
            ready = [n for n,inputs in edges.items() if not set(inputs).intersection(edges)]
            need(ready, "Cyclic shape drivers")
            for n in ready:
                del edges[n]
    return rules


def focus(scene, probes):
    # Retain the parents and referenced objects of the chosen meshes, including armature targets.
    keep, todo = set(), list(probes)
    while todo:
        o = todo.pop()
        if not o or o in keep:
            continue
        keep.add(o)
        todo.append(o.parent)
        refs = list(o.modifiers) + list(o.constraints)
        if o.pose:
            refs.extend(c for b in o.pose.bones for c in b.constraints)
        for mod in refs:
            for prop in mod.bl_rna.properties:
                if prop.type == "POINTER" and prop.fixed_type and prop.fixed_type.identifier == "Object":
                    todo.append(getattr(mod, prop.identifier))
        todo.extend(t.id for d in links(o) for v in d.driver.variables for t in v.targets
                    if isinstance(t.id, bpy.types.Object))
    for o in list(scene.objects):
        if o not in keep and o.type == "MESH":
            o.hide_viewport = True
    for o in keep:
        if o.name not in scene.collection.objects:
            scene.collection.objects.link(o)
        o.hide_viewport = False
        o.hide_set(False)
    bpy.context.view_layer.update()


def open_source(file, cfg):
    source_hash = sha(file)
    if "source_hash" in cfg:
        need(cfg["source_hash"] == source_hash, "Different source file")
    bpy.ops.wm.open_mainfile(filepath=str(file), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    obj = scene.objects.get(cfg["object"])
    need(obj and obj.type == "MESH" and obj.data.shape_keys, f"No mesh with shape keys {cfg['object']}")
    key = obj.data.shape_keys
    perf, slot, keyed = bind(key, cfg["performance"], "KEY", cfg.get("slot"))
    deps = followers(scene, key)
    if cfg.get("parts") is not None:
        need(sorted(cfg["parts"]) == [o.name for o in deps], "Dependent parts differ from the expected list")
    fps = scene.render.fps / scene.render.fps_base
    body, rig = None, None
    f0, f1 = map(float, perf.frame_range)
    if cfg.get("body"):
        rig = scene.objects.get(cfg.get("body_object") or "")
        need(rig and rig.type == "ARMATURE", "Supply --body-object for the companion armature")
        act, body_slot, _ = bind(rig, cfg["body"], "OBJECT", cfg.get("body_slot"))
        start, end = map(float, act.frame_range)
        frames = int(act["frames"]) if "frames" in act else None
        need(end > start and (frames is None or frames > 0), "Invalid companion duration")
        body = dict(action=act.name, object=rig.name, slot=body_slot, frame_start=start, frame_end=end,
                    frames=frames, duration_s=rounded((frames or end-start)/fps),
                    loop=bool(act.get("loop", act.use_cyclic)), offset_s=rounded((start-f0)/fps))
    probes = [obj] + deps
    focus(scene, probes + ([rig] if rig else []))
    go(scene, f0)
    for o in probes:
        k = o.data.shape_keys
        need(not o.library and not k.library and k.use_relative and not o.show_only_shape_key
             and blocks(k) and all(not b.mute for b in blocks(k).values()), f"Unsupported shapes on {o.name}")
        if o != obj:
            need(not k.animation_data.action and not k.animation_data.nla_tracks, f"Mixed follower action {o.name}")
            inspect_drivers(k, key, {})
    rules = inspect_drivers(key, key, keyed)
    times = [p.co[0] for c in keyed.values() for p in c.keyframe_points]
    info = dict(file=file.name, sha256=source_hash, blender=bpy.app.version_string, object=obj.name, key=key.name,
                basis=key.reference_key.name, action=perf.name, slot=slot, fps=fps, frame_start=f0, frame_end=f1,
                manual_frame_range=perf.use_frame_range, key_extent_frames=[min(times), max(times)],
                morph_count=len(blocks(key)))
    return SimpleNamespace(scene=scene, obj=obj, key=key, deps=deps, probes=probes, rules=rules,
                           keyed=keyed, fps=fps, f0=f0, f1=f1, info=info, body=body)


def read_weights(ctx, dg):
    result = {}
    for o in ctx.probes:
        key = o.data.shape_keys
        weights = {n: b.value for n,b in blocks(key.evaluated_get(dg)).items()}
        need(all(math.isfinite(x) for x in weights.values()) and
             all(c.is_valid and c.driver.is_valid for c in links(key)), f"Bad evaluated weights on {o.name}")
        result[o.name] = weights
    return result


def simplify(times, values, tol):
    """Split at the largest interpolation error on the actual serialized grid."""
    chosen = {0, len(times)-1}
    pending = [(0, len(times)-1)]
    while pending:
        i, j = pending.pop()
        if j <= i+1:
            continue
        slope = (values[j]-values[i]) / (times[j]-times[i])
        error, k = max((abs(values[i]+slope*(times[k]-times[i])-values[k]), k) for k in range(i+1, j))
        if error > tol:
            chosen.add(k)
            pending.extend(((i, k), (k, j)))
    return [[times[i], values[i]] for i in sorted(chosen)]



def grid(ctx, steps):
    n = (ctx.f1-ctx.f0)*steps
    need(n >= 1 and abs(n-round(n)) < 1e-5, "Action duration is not on the requested sample grid")
    return [ctx.f0 + i/steps for i in range(round(n)+1)]


def package(ctx, steps, rows, tolerance, loop):
    frames = grid(ctx, steps)
    times = [rounded((f-ctx.f0)/ctx.fps) for f in frames]
    need(len(rows) == len(frames), "Missing samples")
    head = [r[ctx.obj.name] for r in rows]
    tracks = {n: [r[n] for r in head] for n in blocks(ctx.key)}
    need(any(max(tracks[n])-min(tracks[n]) > 1e-7 for n in ctx.keyed), "No varying bound shape curves")
    discrepancy = max(abs(c.evaluate(f)-r[n]) for n,c in ctx.keyed.items() for f,r in zip(frames,head))
    need(discrepancy <= 2e-6, f"Keyed versus evaluated weight mismatch {discrepancy}")
    info = dict(ctx.info, keyed_vs_fcurve_max=discrepancy)
    parts = {}
    for o in ctx.deps:
        follows = list(blocks(o.data.shape_keys))
        err = max(abs(row[o.name][n]-base[n]) for row,base in zip(rows,head) for n in follows)
        need(err <= side.MAX_FOLLOW, f"Follower {o.name!r} deviates by {err:.8g}")
        parts[o.name] = dict(follows=follows, max_follow_error=err, unmatched=[])
    dense, channels, constants = {}, {}, {}
    source_paths = paths(ctx.key)
    for n,b in blocks(ctx.key).items():
        raw = tracks[n]
        values = [rounded(x) for x in raw]
        if max(values)-min(values) <= side.QUANTUM:
            constants[n] = values[0]
            continue
        need(not loop or abs(raw[0]-raw[-1]) <= ROUND, f"Loop endpoint mismatch on {n!r}")
        rule = ctx.rules.get(n)
        channel = dict(range=[b.slider_min,b.slider_max], relative_to=b.relative_key.name,
                       keyed=n in ctx.keyed, driver=rule, min=min(values), max=max(values),
                       keys=simplify(times, values, tolerance))
        if rule:
            inputs = [tracks[source_paths[t["path"]]] for t in rule["inputs"]]
            plain = RULES[rule["type"]](inputs, axis=0)
            channel["driver_output_vs_plain_rule_max"] = float(np.max(np.abs(plain-raw)))
        dense[n], channels[n] = values, channel
    return side.validate(dict(schema=side.SCHEMA, name=info["action"], time_unit="s", start_s=0.,
        duration_s=times[-1], loop=loop, interpolation="linear", apply="by_morph_name_to_every_part",
        channel_order=list(channels), source=info, body=ctx.body, parts=parts, channels=channels,
        constants=constants, dense=dict(rate_hz=ctx.fps*steps, times=times, values=dense),
        precision=dict(decimals=8, sparse_tolerance=tolerance, vary_epsilon=side.QUANTUM)))


def export(a):
    need(0 < a.tolerance <= side.MAX_SPARSE, "Tolerance must be positive and at most 1e-5")
    need(a.body or not a.body_slot, "Supply --body when selecting a body slot")
    ctx = open_source(a.source, vars(a))
    dg = bpy.context.evaluated_depsgraph_get()
    rows = []
    for f in grid(ctx, a.substeps):
        go(ctx.scene, f)
        rows.append(read_weights(ctx, dg))
    doc = package(ctx, a.substeps, rows, a.tolerance, a.loop)
    need(sha(a.source) == ctx.info["sha256"], "Source changed during export")
    save(a.out, doc)
    print("EXPORTED", a.out.name, len(doc["channels"]), "channels", len(rows), "samples")


def coords(o, dg):
    ev = o.evaluated_get(dg)
    vertices = ev.data.vertices
    co = np.empty((len(vertices),3), dtype=np.float32)
    vertices.foreach_get("co", co.ravel())
    world = np.asarray(ev.matrix_world)
    xyz = co @ world[:3,:3].T + world[:3,3]
    need(len(xyz) and np.isfinite(xyz).all(), "Invalid evaluated vertices on " + o.name)
    return xyz


def playback(ctx, doc, steps):
    """Compare both layouts on the same posed surfaces. No animation data on the cloned Keys."""
    clones = {}
    for o in ctx.probes:
        c = o.copy()
        c.data = o.data.copy()
        k = c.data.shape_keys
        need(k and k != o.data.shape_keys, "Key copy failed on " + o.name)
        k.animation_data_clear()
        need(not k.animation_data, "Key still animated on " + o.name)
        ctx.scene.collection.objects.link(c)
        clones[o.name] = c
    dg = bpy.context.evaluated_depsgraph_get()
    unit = ctx.scene.unit_settings.scale_length*1000.
    times = doc["dense"]["times"]
    frames = grid(ctx, steps)
    need(len(times) == len(frames), "Dense frame count mismatch")
    events = [("grid",t,f) for t,f in zip(times,frames)]
    events += [("mid",(a+b)/2,(f+g)/2) for a,b,f,g in zip(times,times[1:],frames,frames[1:])]
    # Compare the actual wrap to a played source pose, never the extrapolated last frame.
    d = doc["duration_s"]
    for t,index in ((times[1]-d,1), (d+times[len(times)//2],len(times)//2), (2*d,0)):
        expected = frames[index] if doc["loop"] else (ctx.f0 if t < 0 else ctx.f1)
        events.append(("outside",t,expected))
    rows, stats = [], {}
    for kind,t,f in events:
        go(ctx.scene, f)
        truth = read_weights(ctx, dg)
        if kind == "grid":
            rows.append(truth)
        ref = {o.name: coords(o,dg) for o in ctx.probes}
        for layout in ("dense", "sparse"):
            weights = side.evaluate(doc, t, layout)
            for c in clones.values():
                for n,b in blocks(c.data.shape_keys).items():
                    b.value = weights[n]
            bpy.context.view_layer.update()
            s = stats.setdefault(kind+"_"+layout, dict(samples=0, max_control=0., max_part_control=0.,
                max_mm=0., parts_mm={}, controls={}, worst_control_time_s=None, worst_mesh_time_s=None))
            s["samples"] += 1
            for n,c in clones.items():
                err = max(abs(weights[k]-v) for k,v in truth[n].items())
                s["controls"][n] = max(s["controls"].get(n,0.), err)
                if n == ctx.obj.name:
                    if err > s["max_control"]:
                        s.update(max_control=err, worst_control_time_s=t)
                else:
                    s["max_part_control"] = max(s["max_part_control"], err)
                xyz = coords(c, dg)
                need(xyz.shape == ref[n].shape, "Topology mismatch on " + n)
                mm = float(np.max(np.linalg.norm(xyz-ref[n], axis=1)))*unit
                s["parts_mm"][n] = max(s["parts_mm"].get(n,0.), mm)
                if mm > s["max_mm"]:
                    s.update(max_mm=mm, worst_mesh_time_s=t)
    return rows, stats


def verify(a):
    doc = side.load(a.sidecar)
    src, body = doc["source"], doc["body"]
    ctx = open_source(a.source, dict(object=src["object"], performance=src["action"], slot=src["slot"],
        body=body and body["action"], body_object=body and body["object"], body_slot=body and body["slot"],
        parts=list(doc["parts"]), source_hash=src["sha256"]))
    need(ctx.fps == src["fps"] and ctx.body == body, "FPS or body metadata mismatch")
    steps = round(doc["dense"]["rate_hz"]/ctx.fps)
    tol = doc["precision"]["sparse_tolerance"]
    rows, stats = playback(ctx, doc, steps)
    expected = package(ctx, steps, rows, tol, doc["loop"])
    expected["source"].update(file=src["file"], blender=src["blender"])
    checks = dict(rebuilt_samples_and_bindings=doc == expected, source_unchanged=sha(a.source)==src["sha256"])
    # Use independently measured, per-part follow error. File-supplied maxima never set acceptance limits.
    for label,s in stats.items():
        if label.startswith("mid_"):
            if a.mid_weight is not None:
                checks[label+"_weight"] = max(s["controls"].values()) <= a.mid_weight
            if a.mid_mm is not None:
                checks[label+"_mesh"] = s["max_mm"] <= a.mid_mm
            continue
        bound = ROUND + (tol if label.endswith("_sparse") else 0.)
        checks[label+"_primary_controls"] = s["max_control"] <= bound
        checks[label+"_part_controls"] = all(s["controls"][n] <= info["max_follow_error"]+bound
                                               for n,info in expected["parts"].items())
        checks[label+"_primary_mesh"] = s["parts_mm"][ctx.obj.name] <= HEAD_MM
        checks[label+"_parts_mesh"] = s["max_mm"] <= PART_MM
    report = dict(sidecar=a.sidecar.name, sha256=sha(a.sidecar), source_sha256=src["sha256"],
        blender=bpy.app.version_string, performance=doc["name"], body=body and body["action"],
        duration_s=doc["duration_s"], loop=doc["loop"], channels=doc["channel_order"],
        constants=sorted(doc["constants"]), parts=[o.name for o in ctx.probes],
        unit_mm_per_blender_unit=ctx.scene.unit_settings.scale_length*1000., results=stats, checks=checks,
        limits=dict(primary_mm=HEAD_MM, part_mm=PART_MM, mid_weight=a.mid_weight, mid_mm=a.mid_mm),
        status="PASS" if all(checks.values()) else "FAIL")
    save(a.out, report)
    print(report["status"], a.out.name, "failed checks", [k for k,v in checks.items() if not v])
    for layout in ("dense","sparse"):
        s = stats["mid_"+layout]
        print(f"Midpoints {layout}: max weight error {max(s['controls'].values()):.8g} "
              f"(limit {a.mid_weight if a.mid_weight is not None else 'unset'}), "
              f"max mesh error {s['max_mm']:.8g} mm (limit {a.mid_mm if a.mid_mm is not None else 'unset'})")
    need(report["status"] == "PASS", "Verification failed")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="mode", required=True)
    e = commands.add_parser("export")
    e.add_argument("source", type=Path)
    e.add_argument("out", type=Path)
    e.add_argument("--object", required=True)
    e.add_argument("--performance", required=True)
    e.add_argument("--slot")
    e.add_argument("--part", dest="parts", action="append", help="Expected follower. Repeat for the complete list")
    e.add_argument("--body")
    e.add_argument("--body-object")
    e.add_argument("--body-slot")
    e.add_argument("--substeps", type=int, choices=(1,2,4,8), default=1)
    e.add_argument("--tolerance", type=float, default=side.MAX_SPARSE)
    e.add_argument("--loop", action="store_true")
    v = commands.add_parser("verify")
    v.add_argument("sidecar", type=Path)
    v.add_argument("source", type=Path)
    v.add_argument("--report", dest="out", type=Path)
    v.add_argument("--mid-weight", type=float)
    v.add_argument("--mid-mm", type=float)
    a = p.parse_args(sys.argv[sys.argv.index("--")+1:])
    need(bpy.app.background and bpy.app.version >= (5,3,0), "Use Blender 5.3+ background mode")
    a.source = a.source.resolve()
    need(a.source.is_file() and a.source.suffix.lower() == ".blend", "Missing source blend")
    if a.mode == "verify":
        a.sidecar = a.sidecar.resolve()
        a.out = a.out or a.sidecar.with_name(a.sidecar.name.removesuffix(".morph.json")+".verify.json")
        for n in (a.mid_mm, a.mid_weight):
            need(n is None or math.isfinite(n) and n >= 0, "Invalid midpoint limit")
    a.out = a.out.absolute()
    need(a.out.suffix.lower() == ".json" and not a.out.exists() and not a.out.is_symlink(),
         "Choose a new .json output path")
    (export if a.mode == "export" else verify)(a)


if __name__ == "__main__":
    main()
