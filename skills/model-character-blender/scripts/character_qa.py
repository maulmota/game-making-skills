"""Read-only Blender 5.3 character audit. Load a .blend before -P. Use a new path for every JSON report."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import sys

import bpy
import numpy as np


MODEL = {"meshes", "height_m", "skin", "anchors", "default_frame", "external_files",
         "max_influences", "materials", "uv", "neutral_keys"}
ANIMATION = {"actions", "probes", "frames", "holds", "loops", "tolerance_m",
             "motion", "min_motion_m", "velocity_tolerance_m_per_frame"}


def require(ok, error):
    if not ok:
        raise ValueError(error)


def names(items, label):
    require(isinstance(items, list) and all(isinstance(s, str) and s for s in items)
            and len(items) == len(set(items)), f"{label}: expected a list of unique names")
    return items


def distance(value):
    require(type(value) in (float, int) and math.isfinite(value) and value >= 0,
            f"Expected a finite nonnegative distance, got {value!r}")
    return value


def assets(cfg, report):
    def normalized(path):
        return os.path.normcase(os.path.realpath(bpy.path.abspath(path)))

    allowed = {normalized(p) for p in names(cfg.get("external_files", []), "external_files")}
    paths = {normalized(p) for p in bpy.utils.blend_paths(absolute=True, packed=False) if p}
    packed = 0
    for im in bpy.data.images:
        if im.source in {"VIEWER", "GENERATED"} or im.type in {"RENDER_RESULT", "COMPOSITING"}:
            continue
        require(not im.is_missing, f"{im.name}: missing image ID")
        if im.packed_files:
            require(all(p.packed_file and p.packed_file.size > 0 for p in im.packed_files),
                    f"{im.name}: empty packed image")
            if im.source == "TILED":
                require(len(im.packed_files) >= len(im.tiles), f"{im.name}: incomplete packed tiles")
            packed += 1
        else:
            require(im.filepath, f"{im.name}: no file and no packed bytes")
            paths.add(normalized(bpy.path.abspath(im.filepath, library=im.library)))
    report["packed_images"] = packed
    report["external"] = sorted(os.path.basename(p) for p in paths)
    for path in sorted(paths):
        name = os.path.basename(path)
        require(os.path.isfile(path) and os.path.getsize(path) > 0, f"Missing or empty external file: {name}")
        require(path in allowed, f"Unapproved external file: {name}")
    for lib in bpy.data.libraries:
        require(not lib.is_missing, f"Missing library: {lib.name}")


def array(collection, field, cols=1, dtype=np.float32):
    values = np.empty((len(collection), cols), dtype=dtype)
    collection.foreach_get(field, values.ravel())
    return values if cols != 1 else values.ravel()


def world_points(obj, unit):
    """World metres. Ignore loose vertices so they cannot give a flat card depth."""
    data = obj.data
    require(len(data.polygons) and len(data.vertices), f"{obj.name}: empty evaluated mesh")
    points = array(data.vertices, "co", 3)
    matrix = np.asarray(obj.matrix_world, dtype=float)
    require(np.isfinite(points).all() and np.isfinite(matrix).all(), f"{obj.name}: nonfinite geometry")
    require(np.linalg.matrix_rank(matrix[:3, :3]) == 3, f"{obj.name}: singular transform")
    used = np.zeros(len(points), dtype=bool)
    used[array(data.loops, "vertex_index", dtype=np.int32)] = True
    return (points[used] @ matrix[:3, :3].T + matrix[:3, 3]) * unit


def has_bend(mesh):
    """Joined, disconnected photo cards also have 3-D bounds. Look for a shared fold."""
    edges = array(mesh.loops, "edge_index", dtype=np.int32)
    faces = np.repeat(np.arange(len(mesh.polygons), dtype=np.int32),
                      array(mesh.polygons, "loop_total", dtype=np.int32))
    adjacent = np.empty(len(mesh.edges), dtype=np.int32)
    adjacent[edges] = faces
    normal = array(mesh.polygons, "normal", 3)
    dots = np.einsum("ij,ij->i", normal[faces], normal[adjacent[edges]])
    return bool(np.any(np.abs(dots) < 1. - 1.e-6))


def weights(obj, cfg, report, animated):
    rig_name = cfg.get("skin", {}).get(obj.name)
    found = False
    for mod in obj.modifiers:
        if mod.type != "ARMATURE":
            continue
        rig = mod.object
        require(rig and rig.type == "ARMATURE" and len(rig.data.bones),
                f"{obj.name}: broken armature modifier {mod.name}")
        strict = rig.name == rig_name
        found |= strict
        if strict:
            require(mod.show_viewport and mod.show_render and mod.use_vertex_groups,
                    f"{obj.name}: required vertex-group skin is disabled")
            require(not animated or rig.data.pose_position == "POSE", f"{rig.name}: in REST mode")
        if not mod.use_vertex_groups:
            continue
        deform = {b.name for b in rig.data.bones if b.use_deform}
        groups = {g.index for g in obj.vertex_groups if g.name in deform}
        empty = off = peak = 0
        for vertex in obj.data.vertices:
            w = [g.weight for g in vertex.groups if g.group in groups and g.weight > 0]
            empty += not w
            off += bool(w) and not math.isclose(sum(w), 1., abs_tol=.001)
            peak = max(peak, len(w))
        row = dict(mesh=obj.name, rig=rig.name, bones=len(rig.data.bones),
                   unweighted=empty, unnormalized=off, max_influences=peak)
        report["skins"].append(row)
        if strict:
            require(peak and not (empty or off), f"{obj.name}: {empty} unweighted, {off} unnormalized")
            if "max_influences" in cfg:
                require(peak <= cfg["max_influences"], f"{obj.name}: up to {peak} influences")
        elif empty or off:
            report["warnings"].append(f"{obj.name}: check partial skin ({empty} unweighted, {off} unnormalized)")
    require(not rig_name or found, f"{obj.name}: expected skin bound to {rig_name}")


def render_members():
    """Collect objects on any render-enabled path, including multiply linked collections."""
    pending = [bpy.context.view_layer.layer_collection]
    members = set()
    while pending:
        layer = pending.pop()
        if layer.exclude or layer.collection.hide_render:
            continue
        members.update(layer.collection.objects)
        pending.extend(layer.children)
    return members


def geometry(scene, cfg, report, unit, animated):
    renderable = render_members()
    visible = {o.name: o for o in scene.objects if o.type == "MESH" and o in renderable
               and o.visible_get() and not o.hide_render}
    targets = names(cfg.get("meshes", list(visible)), "meshes")
    require(targets, "No visible subject mesh")
    require(not set(targets) - visible.keys(), f"Missing or hidden meshes: {sorted(set(targets) - visible.keys())}")
    for key in ("skin", "neutral_keys"):
        require(isinstance(cfg.get(key, {}), dict), f"{key}: expected object")
        require(set(cfg.get(key, {})) <= set(targets), f"{key}: mesh not listed in meshes")
    require(all(isinstance(v, str) and v for v in cfg.get("skin", {}).values()), "skin: expected armature names")
    if "max_influences" in cfg:
        require(cfg.get("skin") and type(cfg["max_influences"]) == int and cfg["max_influences"] > 0,
                "max_influences requires skin and a positive integer")
    for key in ("uv", "materials"):
        require(set(names(cfg.get(key, []), key)) <= set(targets), f"{key}: mesh not listed in meshes")
    dg = bpy.context.evaluated_depsgraph_get()
    low, high = np.full(3, np.inf), np.full(3, -np.inf)
    report.update(meshes={}, skins=[])
    for name in targets:
        obj = visible[name]
        ev = obj.evaluated_get(dg)
        points = world_points(ev, unit)
        for which, mesh in (("source", obj.data), ("evaluated", ev.data)):
            area = array(mesh.polygons, "area")
            bad = np.count_nonzero(~np.isfinite(area) | (area <= 0))
            require(not bad, f"{name}: {bad} invalid {which} faces")
        require(np.isfinite(array(obj.data.vertices, "co", 3)).all(), f"{name}: nonfinite source mesh")
        if name in cfg.get("uv", []):
            layer = ev.data.uv_layers.active
            require(layer and len(layer.uv), f"{name}: missing UV layer")
            uv = array(layer.uv, "vector", 2).astype(float)
            require(np.isfinite(uv).all() and np.linalg.matrix_rank(uv - uv.mean(0)) == 2,
                    f"{name}: invalid or collapsed UV layer")
        if ev.material_slots or name in cfg.get("materials", []):
            for i in np.unique(array(ev.data.polygons, "material_index", dtype=np.int32)):
                require(i < len(ev.material_slots) and ev.material_slots[int(i)].material,
                        f"{name}: empty material slot {i}")
        for key in names(cfg.get("neutral_keys", {}).get(name, []), "neutral_keys"):
            keys = obj.data.shape_keys
            require(keys and key in keys.key_blocks, f"{name}: missing key {key}")
            require(abs(keys.key_blocks[key].value) <= 1e-5, f"{name}: {key} not neutral on open")
        weights(obj, cfg, report, animated)
        low, high = np.minimum(low, points.min(0)), np.maximum(high, points.max(0))
        centered = points - points.mean(0)
        eig = np.linalg.eigvalsh(centered.T @ centered)
        planar = bool(eig[-1] <= 0 or eig[0] <= eig[-1] * 1.e-10)
        report["meshes"][name] = dict(source_faces=len(obj.data.polygons),
                                      evaluated_faces=len(ev.data.polygons), planar=planar,
                                      connected_depth=not planar and has_bend(ev.data))
    require(any(m["connected_depth"] for m in report["meshes"].values()),
            "Only planar or disconnected flat surfaces in subject")
    span = high - low
    report["span_m"] = span.round(7).tolist()
    if "height_m" in cfg:
        a, b = map(distance, cfg["height_m"])
        # Blender stores unit scale as a float32. Allow two relative epsilons at the boundary.
        height = float(span[2])
        rounding = max(1e-9, height * (2. * float(np.finfo(np.float32).eps)))
        require(a <= b and a - rounding <= height <= b + rounding,
                f"Height {height:.10g} m outside [{a}, {b}]")
    report["anchors"] = []
    for row in cfg.get("anchors", []):
        require(not set(row) - {"object", "bone", "point", "at", "tolerance_m"}, "Unknown anchor field")
        obj = scene.objects.get(row["object"])
        require(obj and obj.name in bpy.context.view_layer.objects, f"Missing anchor {row['object']}")
        ev = obj.evaluated_get(dg)
        point = ev.matrix_world.translation
        label = obj.name
        if "bone" in row:
            label += "/" + row["bone"]
            require(ev.pose and row["bone"] in ev.pose.bones, f"Missing anchor bone {label}")
            field = row.get("point", "head")
            require(field in ("head", "tail"), f"Invalid bone point {field}")
            point = ev.matrix_world @ getattr(ev.pose.bones[row["bone"]], field)
            label += "/" + field
        else:
            require("point" not in row, "Anchor point requires bone")
        target = np.asarray(row["at"], dtype=float)
        require(target.shape == (3,) and np.isfinite(target).all(), f"Expected finite xyz for {label}")
        err = np.linalg.norm(np.asarray(point) * unit - target)
        report["anchors"].append(dict(anchor=label, error_m=float(err)))
        require(err <= distance(row["tolerance_m"]), f"{label}: anchor displaced {err:.6g} m")
    return [visible[n] for n in targets], float(np.linalg.norm(span))


def active_binding(owner, action, slot):
    anim = owner.animation_data
    if not anim:
        return False
    if anim.action == action and anim.action_slot == slot and anim.action_influence > 0:
        return True
    if anim.use_nla:
        solo = any(t.is_solo for t in anim.nla_tracks)
        for track in anim.nla_tracks:
            if track.mute or (solo and not track.is_solo):
                continue
            for strip in track.strips:
                if not strip.mute and strip.action == action and strip.action_slot == slot:
                    return True
    return False


def actions(scene, cfg, report):
    owners = set()
    for obj in scene.objects:
        if obj.type in {"MESH", "ARMATURE", "EMPTY", "LATTICE", "CURVE", "CURVES"}:
            owners.update([obj, obj.data, getattr(obj.data, "shape_keys", None)])
    requested = names(cfg.get("actions", []), "actions")
    usable = set()
    report["active_slots"] = []
    for act in bpy.data.actions:
        for slot in act.slots:
            users = [u for u in slot.users() if u in owners and active_binding(u, act, slot)]
            if not users:
                continue
            curves = [fc for layer in act.layers for strip in layer.strips
                      for bag in strip.channelbags if bag.slot_handle == slot.handle
                      for fc in bag.fcurves if not fc.mute and not (fc.group and fc.group.mute)]
            for user in users:
                label = f"{act.name}/{slot.identifier} on {user.name}"
                count = 0
                for fc in curves:
                    points = fc.keyframe_points or fc.sampled_points
                    if not points:
                        continue
                    path = fc.data_path
                    try:
                        prop = user.path_resolve(path)
                    except (ValueError, TypeError):
                        raise ValueError(f"{label}: unresolved channel {path}") from None
                    width = len(prop) if hasattr(prop, "__len__") else 1
                    require(fc.is_valid and 0 <= fc.array_index < width,
                            f"{label}: invalid channel {path}[{fc.array_index}]")
                    require(np.isfinite(array(points, "co", 2)).all(), f"{label}: nonfinite keys")
                    count += 1
                require(count, f"{label}: no usable channels")
                usable.add(act.name)
                report["active_slots"].append(dict(action=act.name, slot=slot.identifier,
                                                   owner=user.name, curves=count))
    require(usable, "No assigned, usable character action slots")
    require(set(requested) <= usable, f"Missing active actions: {sorted(set(requested) - usable)}")


def delta(a, b, deform=False):
    """Max vertex distance. With deform=True remove the best proper rigid transform."""
    if deform:
        a = a - a.mean(0)
        b = b - b.mean(0)
        u, _, vt = np.linalg.svd(a.T @ b)
        if np.linalg.det(u @ vt) < 0:
            u[:, -1] *= -1
        a = a @ (u @ vt)
    return float(np.linalg.norm(a - b, axis=1).max())


def animation(scene, cfg, report, unit, objects, size):
    actions(scene, cfg, report)
    probes = names(cfg.get("probes", [o.name for o in objects]), "probes")
    require(probes and set(probes) <= {o.name for o in objects}, "probes must be selected meshes")
    mode = cfg.get("motion", "deform")
    require(mode in ("deform", "world"), "motion must be deform or world")
    tolerance = distance(cfg.get("tolerance_m", size * 1.e-5))
    minimum = distance(cfg.get("min_motion_m", size * 1.e-5))
    # A preview can be a still portrait inside a much longer set of takes.
    start, end = scene.frame_start, scene.frame_end
    frames = cfg.get("frames", sorted({round(x) for x in np.linspace(start, end, 5)}))
    require(isinstance(frames, list) and all(type(x) == int for x in frames)
            and len(set(frames)) == len(frames) >= 2, "frames needs at least two distinct integers")
    require("velocity_tolerance_m_per_frame" not in cfg or cfg.get("loops"), "Velocity check requires loops")
    original = scene.frame_current, scene.frame_subframe
    topology = {}

    def snapshot(frame=None):
        if frame is not None:
            scene.frame_set(frame)
            require(scene.frame_current == frame, f"Invalid frame {frame}")
        dg = bpy.context.evaluated_depsgraph_get()
        result = {}
        for name in probes:
            obj = scene.objects[name].evaluated_get(dg)
            mesh = obj.data
            identity = (len(mesh.vertices), len(mesh.polygons),
                        hash(array(mesh.loops, "vertex_index", dtype=np.int32).tobytes()),
                        hash(array(mesh.polygons, "loop_start", dtype=np.int32).tobytes()))
            require(topology.setdefault(name, identity) == identity, f"{name}: topology changed at {frame}")
            result[name] = world_points(obj, unit)
        return result

    def compare(a, b, label, limit=tolerance):
        peak = 0.
        for name in probes:
            err = delta(a[name], b[name])
            require(err <= limit, f"{label}: {name} differs by {err:.6g}, limit {limit:.6g}")
            peak = max(peak, err)
        return peak

    original_points = snapshot()
    movement = dict.fromkeys(probes, 0.)
    seek = 0.
    report.update(frames=frames, motion=mode, motion_m=movement, holds=[], loops=[],
                  tolerance_m=tolerance, min_motion_m=minimum)
    try:
        reference = None
        for frame in frames:
            # Compare arriving from the preceding frame with a direct nonlocal seek.
            scene.frame_set(frame - 1)
            current = snapshot(frame)
            if reference is None:
                reference = current
            else:
                for name in probes:
                    change = delta(reference[name], current[name], mode == "deform")
                    movement[name] = max(movement[name], change)
            scene.frame_set(max(frames, key=lambda f: abs(frame - f)))
            seek = max(seek, compare(current, snapshot(frame), f"Seek at {frame}"))
        report["max_seek_error_m"] = seek
        for kind in ("holds", "loops"):
            for a, b in cfg.get(kind, []):
                require(type(a) == type(b) == int and a < b, f"Invalid {kind} range")
                first = snapshot(a)
                check = dict(frames=[a, b])
                if kind == "holds":
                    check["max_drift_m"] = max(compare(first, snapshot(f), f"Hold {a} to {f}")
                                               for f in range(a + 1, b + 1))
                else:
                    last = snapshot(b)
                    check["seam_m"] = compare(first, last, f"Loop {a} to {b}")
                    if "velocity_tolerance_m_per_frame" in cfg:
                        after, before = snapshot(a + 1), snapshot(b - 1)
                        check["velocity_error_m_per_frame"] = compare(
                            {n: after[n] - first[n] for n in probes},
                            {n: last[n] - before[n] for n in probes},
                            f"Loop velocity {a} to {b}", distance(cfg["velocity_tolerance_m_per_frame"]))
                report[kind].append(check)
    finally:
        scene.frame_set(original[0], subframe=original[1])
    report["reset_error_m"] = compare(original_points, snapshot(), "Return to saved pose")
    if "probes" in cfg:
        for name, metres in movement.items():
            require(metres > minimum, f"{name}: insufficient {mode} motion ({metres:.6g} m)")
    else:
        require(max(movement.values()) > minimum, f"No measurable {mode} motion on sampled meshes")


def run(args, report):
    require(bpy.app.background and bpy.data.filepath, "Run in background after loading a saved blend")
    cfg = json.loads(args.spec.read_text(encoding="utf-8-sig")) if args.spec else {}
    animated = args.mode == "animation"
    require(isinstance(cfg, dict), "Expected a JSON object")
    extra = set(cfg) - MODEL - (ANIMATION if animated else set())
    require(not extra, f"Unknown {args.mode} fields: {sorted(extra)}")
    scene = bpy.context.scene
    current = scene.frame_current + scene.frame_subframe
    unit = scene.unit_settings.scale_length
    report.update(blender=bpy.app.version_string, blend=Path(bpy.data.filepath).name,
                  scene=scene.name, objects=dict(Counter(o.type for o in scene.objects)),
                  actions=len(bpy.data.actions), default_frame=current, metres_per_unit=unit,
                  scene_frames=[scene.frame_start, scene.frame_end],
                  preview_frames=[scene.frame_preview_start, scene.frame_preview_end]
                  if scene.use_preview_range else None)
    if "default_frame" in cfg:
        require(current == cfg["default_frame"], f"Opened at frame {current}, expected {cfg['default_frame']}")
    assets(cfg, report)
    subjects, size = geometry(scene, cfg, report, unit, animated)
    if animated:
        animation(scene, cfg, report, unit, subjects, size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["model", "animation"], required=True)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    if args.report:
        require(args.report.suffix.lower() == ".json" and
                not args.report.exists() and not args.report.is_symlink() and
                (not args.spec or args.spec.resolve() != args.report.resolve()), "Use a new, distinct .json report")
    report = dict(mode=args.mode, ok=False, warnings=[])
    try:
        run(args, report)
        report["ok"] = True
    except Exception as err:
        report["error"] = str(err)
        raise
    finally:
        result = json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False)
        if args.report:
            with args.report.open("x", encoding="utf-8") as fh:
                fh.write(result + "\n")
        label = "PASS" if report["ok"] else "FAIL"
        print("CHARACTER QA", label, args.mode, report.get("error", ""),
              f"meshes={len(report.get('meshes', {}))} packed={report.get('packed_images', 0)} "
              f"active_slots={len(report.get('active_slots', []))} warnings={len(report['warnings'])}")
        for warning in report["warnings"]:
            print("WARNING", warning)
        if not args.report:
            print(result)


if __name__ == "__main__":
    main()
