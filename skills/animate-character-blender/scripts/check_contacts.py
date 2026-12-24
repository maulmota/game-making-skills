"""Measure sole height and planted-vertex slip on Blender 5.3 actions at a chosen sample rate."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
import numpy as np


SUBFRAME_EPS_M = 1.e-7


class Unknown(ValueError):
    pass


def need(ok, message):
    if not ok:
        raise Unknown(message)


def number(value, label):
    need(type(value) in (float, int) and math.isfinite(value), f"Missing or invalid {label}")
    return value


def points(obj, unit):
    mesh = obj.data
    xyz = np.empty((len(mesh.vertices), 3), "f")
    mesh.vertices.foreach_get("co", xyz.ravel())
    matrix = np.asarray(obj.matrix_world, dtype=float)
    return (xyz @ matrix[:3, :3].T + matrix[:3, 3]) * unit


def topology(mesh):
    ids = np.empty(len(mesh.loops), dtype=np.int32)
    sizes = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", ids)
    mesh.polygons.foreach_get("loop_total", sizes)
    digest = hashlib.sha256(ids.tobytes())
    digest.update(sizes.tobytes())
    return len(mesh.vertices), len(mesh.polygons), digest.hexdigest()


def select(scene, rig, cfg, unit):
    """Resolve IDs once on the specified surface. Preserve identity throughout the clip."""
    evaluated = cfg.get("surface", "source") == "evaluated_groups"
    need(evaluated or cfg.get("surface", "source") == "source", "Invalid selection surface")
    original = {}
    graph = bpy.context.evaluated_depsgraph_get()
    meshes, patches, selected = {}, {}, set()
    bones = {b.name for b in rig.data.bones if b.use_deform}
    layers, visible = [bpy.context.view_layer.layer_collection], set()
    while layers:
        layer = layers.pop()
        if not layer.exclude and not layer.collection.hide_render:
            visible.update(layer.collection.objects)
            layers.extend(layer.children)
    for foot, parts in cfg["feet"].items():
        candidates = []
        for part in parts:
            name = part["mesh"]
            obj = scene.objects.get(name)
            need(obj in visible and obj.type == "MESH" and obj.visible_get() and not obj.hide_render,
                 f"{name}: missing or hidden mesh")
            need(any(m.type == "ARMATURE" and m.object == rig and m.use_vertex_groups and
                     m.show_viewport and m.show_render for m in obj.modifiers), f"{name}: missing skin binding")
            meshes[name] = obj
            target = obj
            if evaluated:
                need("groups" in part, f"{name}: evaluated selection requires vertex groups")
                need(all(m.type in {"ARMATURE", "SUBSURF", "SOLIDIFY"} for m in obj.modifiers if m.show_viewport),
                     f"{name}: unsupported evaluated modifier stack")
                target = obj.evaluated_get(graph)
            original[name] = topology(target.data)
            groups = {g.name: g.index for g in obj.vertex_groups}
            deform = {groups[n] for n in groups.keys() & bones}
            need(("vertices" in part) != ("groups" in part), f"{name}: select vertices or groups")
            if "vertices" in part:
                ids = part["vertices"]
            else:
                labels = part["groups"]
                need(labels and set(labels) <= groups.keys(), f"{name}: missing vertex group")
                wanted = {groups[n] for n in labels}
                ids = [v.index for v in target.data.vertices
                       if any(g.group in wanted and g.weight > 0 for g in v.groups)]
            rest = points(target, unit)
            need(ids and all(type(i) == int and 0 <= i < len(rest) for i in ids), f"{name}: invalid vertex set")
            used = {loop.vertex_index for loop in target.data.loops}
            for i in ids:
                need(i in used and any(g.group in deform and g.weight > 0 for g in target.data.vertices[i].groups),
                     f"{name}[{i}]: loose or unweighted")
                candidates.append((name, i, rest[i, 2]))
        need(candidates, f"{foot}: empty sole")
        if "rest_band_m" in cfg:
            ceiling = min(p[2] for p in candidates) + number(cfg["rest_band_m"], "rest band")
            candidates = [p for p in candidates if p[2] <= ceiling]
        order = dict.fromkeys(n for n, _, _ in candidates)
        labels = [(n, i) for mesh in order for n, i, _ in candidates if n == mesh]
        need(labels and len(labels) == len(set(labels)) and not selected.intersection(labels),
             f"{foot}: empty or overlapping sole selection")
        selected.update(labels)
        patches[foot] = labels
    need(patches, "No feet specified")
    return meshes, patches, original


def activate(rig, clip, start, stop):
    action = bpy.data.actions.get(clip["action"])
    need(action, f"Missing action {clip['action']}")
    slot = next((s for s in action.slots if s.identifier == clip["slot"] and s.target_id_type == "OBJECT"), None)
    need(slot, f"Missing object slot {clip['slot']}")
    curves = [fc for layer in action.layers for strip in layer.strips for bag in strip.channelbags
              if bag.slot_handle == slot.handle for fc in bag.fcurves
              if not fc.mute and not (fc.group and fc.group.mute) and fc.is_valid and fc.keyframe_points]
    need(curves, "No live keyed curves")
    ranges = [fc.range() for fc in curves]
    need(min(r[0] for r in ranges) <= start and max(r[1] for r in ranges) >= stop,
         "Action does not span playback and any requested loop duplicate")
    if clip["loop"]:
        need(any(r[0] == start and r[1] == stop for r in ranges), "No keyed start and duplicate endpoint")
    ad = rig.animation_data_create()
    ad.use_nla = False
    ad.action = action
    ad.action_slot = slot
    ad.action_blend_type, ad.action_influence = "REPLACE", 1.
    need(ad.action == action and ad.action_slot == slot, "Action slot did not bind")
    return [fc for fc in curves if fc.data_path.startswith("pose.bones[") or fc.data_path in
            {"location", "rotation_euler", "rotation_quaternion", "scale"}]


def frame_at(first, tick, div):
    """Keep integer frame labels and existing JSON types on the one-sample grid."""
    return first + (tick if div == 1 else tick / div)


def sample(scene, rig, clip, meshes, patches, original, unit, div):
    start, end = clip["range"]
    loop = clip["loop"]
    need(type(start) == type(end) == int and start < end and type(loop) == bool, "Invalid playback range")
    stop = end + int(loop)
    tracks = activate(rig, clip, start, stop)
    need(tracks, "No direct pose or object curves")
    # Assert a changing animated channel actually reaches its target on this rig.
    motion = max(tracks, key=lambda c: max(p.co.y for p in c.keyframe_points) - min(p.co.y for p in c.keyframe_points))
    count = (stop - start) * div + 1
    values, series = [], {foot: np.empty((count, len(ids), 3)) for foot, ids in patches.items()}
    blocks = {foot: [(n, np.array([i for m, i in ids if m == n], dtype=int))
                     for n in dict.fromkeys(m for m, _ in ids)] for foot, ids in patches.items()}
    for tick in range(count):
        whole, fraction = divmod(tick, div)
        frame = frame_at(start, tick, div)
        scene.frame_set(start + whole, subframe=fraction / div)
        need(abs(scene.frame_current + scene.frame_subframe - frame) < 1.e-5, f"Invalid sample at {frame}")
        prop = rig.path_resolve(motion.data_path)
        value = prop[motion.array_index] if hasattr(prop, "__len__") else prop
        need(abs(value - motion.evaluate(frame)) <= 1.e-5, f"Overridden action at {frame}")
        values.append(value)
        graph = bpy.context.evaluated_depsgraph_get()
        cache = {}
        for n, obj in meshes.items():
            ev = obj.evaluated_get(graph)
            need(topology(ev.data) == original[n], f"{n}: changing vertex IDs")
            cache[n] = points(ev, unit)
        for foot, parts in blocks.items():
            series[foot][tick] = np.concatenate([cache[n][ids] for n, ids in parts])
    need(np.ptp(values) > 1.e-7, "No measured animation on the sampled interval")
    return series


def window(rows, labels, seq, start, n, step, cycle, ground, band, div):
    """Follow a fixed material point only while it stays close to the floor."""
    pts = rows[seq % n].copy()
    pts[:, :, :2] += (seq[:, None] * step + (seq // n)[:, None] * cycle)[:, None, :]
    z = pts[:, :, 2] - ground
    near = np.abs(z) <= band
    pairs = near[:-1] & near[1:]
    available = pairs.any(1)
    actual = frame_at(start, seq % n, div).tolist()
    result = dict(window=[actual[0], actual[-1]], samples=len(seq),
                  comparable_steps=int(available.sum()),
                  untracked_steps=[[actual[i], actual[i+1]] for i in np.flatnonzero(~available)])
    if not available.any():
        return result
    onset = near & ~np.vstack([np.zeros_like(near[0]), near[:-1]])
    first = np.maximum.accumulate(np.where(onset, np.arange(len(seq))[:, None], 0), axis=0)
    xy = pts[:, :, :2]
    for key, diffs in (("step", np.diff(xy, axis=0)),
                       ("drift", (xy - xy[first, np.arange(xy.shape[1])])[1:])):
        lengths = np.where(pairs, np.linalg.norm(diffs, axis=2), -1.)
        i, j = np.unravel_index(lengths.argmax(), lengths.shape)
        begin = i if key == "step" else first[i+1, j]
        result[key] = dict(m=float(lengths[i, j]), xy_m=diffs[i, j].tolist(),
                           frames=[actual[begin], actual[i+1]], vertex=list(labels[j]))
    if div > 1:
        # Actual vector and length span one grid interval. Retain the limit per source frame.
        result["step"]["m_per_frame"] = result["step"]["m"] * div
    return result


def extreme(values, indices, start, div, high=False):
    i = int(indices[np.argmax(values[indices]) if high else np.argmin(values[indices])])
    return dict(m=float(values[i]), frame=frame_at(start, i, div))


def stance_ticks(a, b, first, end, n, div, loop, foot):
    """Take only grid points inside continuous stance, including wrap across a loop."""
    valid = all(type(x) in (int, float) and math.isfinite(x) and x >= first and
                (x < end + 1 if loop else x <= end) for x in (a, b))
    need(valid and (a <= b or loop), f"{foot}: invalid stance window")
    start = math.ceil((a-first)*div - 1.e-8)
    last = math.floor((b-first)*div + 1.e-8) + (n if b < a else 0)
    if loop and a == first and b == end:
        last = n - 1
    need(start <= last and last - start < n, f"{foot}: no valid sampled stance")
    return np.arange(start, last + 1)


def intervals(mask, first, div):
    ids = np.flatnonzero(mask)
    spans = np.split(ids, np.flatnonzero(np.diff(ids) > 1) + 1) if len(ids) else []
    return [[frame_at(first, int(s[0]), div), frame_at(first, int(s[-1]), div)] for s in spans]


def trace_samples(writer, clip, raw, patches, masks, div, n, ground, band):
    """Write signed lowest point and coverage per sample, including the loop duplicate."""
    for tick in range(n + int(clip["loop"])):
        for foot, rows in raw.items():
            z = rows[tick, :, 2] - ground
            low = int(z.argmin())
            phase = "stance" if masks[foot][tick % n] else "swing"
            writer.writerow([clip["action"], frame_at(clip["range"][0], tick, div), foot,
                             int(tick == n), phase, float(z[low]), *patches[foot][low],
                             int(np.count_nonzero(np.abs(z) <= band))])


def analyze(clip, raw, patches, cfg, row, div, writer):
    first, end = clip["range"]
    n = (end + int(clip["loop"]) - first) * div + int(not clip["loop"])
    # Preserve the original integer comparisons. Protect inclusive subframe limits from float32 noise.
    eps = SUBFRAME_EPS_M if div > 1 else 0.
    limits = {k: cfg["limits_m"][k] + eps for k in ("ground", "band", "step", "drift", "seam")}
    if div > 1:
        row["samples"] = n + int(clip["loop"])
    ground = cfg["ground_m"]
    travel = clip.get("travel")
    need(isinstance(travel, dict) and "mode" in travel, "Missing travel convention")
    step, cycle = np.zeros(2), np.zeros(2)
    if travel["mode"] == "in_place":
        need(set(travel) == {"mode", "velocity_mps"}, "Declare in-place XY velocity_mps")
        step = np.asarray(travel["velocity_mps"], dtype=float) / (cfg["fps"] * div)
    else:
        need(travel["mode"] == "root", "Explicit root or in_place travel required")
        need(set(travel) == ({"mode", "cycle_m"} if clip["loop"] else {"mode"}),
             "For baked root travel declare cycle_m only when looping")
        if clip["loop"]:
            cycle = np.asarray(travel["cycle_m"], dtype=float)
    need(step.shape == cycle.shape == (2,) and np.isfinite(step + cycle).all(), "Invalid XY travel")
    need(set(clip["stance"]) == set(raw), "Specify stance windows for every measured foot")
    if div > 1:
        need(any(clip["stance"].values()), "No sampled support requested")
    support, touching = np.zeros((2, n), dtype=int)
    masks = {}
    for foot, points_ in raw.items():
        need(np.isfinite(points_).all(), f"{foot}: nonfinite geometry")
        low = points_[:n, :, 2].min(1) - ground
        touching += low <= limits["ground"]
        record = row["feet"][foot] = dict(windows=[], lowest=extreme(low, np.arange(n), first, div))
        if low.min() < -limits["ground"]:
            row["failures"].append(f"{foot}: penetrates floor")
        if clip["loop"]:
            diff = points_[-1] - points_[0]
            diff[:, :2] -= cycle
            record["seam_m"] = float(np.linalg.norm(diff, axis=1).max())
            if record["seam_m"] > limits["seam"]:
                row["failures"].append(f"{foot}: loop duplicate")
        mask = np.zeros(n, dtype=bool)
        for a, b in clip["stance"][foot]:
            seq = stance_ticks(a, b, first, end, n, div, clip["loop"], foot)
            idx = seq % n
            need(not mask[idx].any(), f"{foot}: overlapping stance windows")
            mask[idx] = True
            if len(seq) == n and clip["loop"] and (div == 1 or (a == first and b == end)):
                seq = np.append(seq, seq[-1] + 1)
            result = window(points_, patches[foot], seq, first, n, step, cycle, ground, limits["band"], div)
            result.update(low=extreme(low, idx, first, div), high=extreme(low, idx, first, div, True))
            if div > 1:
                result["planned_window"] = [a, b]
            record["windows"].append(result)
            label = f"{foot} {a}-{b}"
            if result["high"]["m"] > limits["ground"]:
                row["failures"].append(label + ": stance floats")
            if result["untracked_steps"] or not result["comparable_steps"]:
                row["unknowns"].append(label + ": no persistent contact for one or more steps")
            for key in ("step", "drift"):
                if key in result and result[key].get("m_per_frame", result[key]["m"]) > limits[key]:
                    row["failures"].append(label + ": excess " + key)
        need(mask.any() or div > 1, f"{foot}: no stated stance")
        masks[foot] = mask
        if div > 1:
            record["penetration"] = intervals(low < -limits["ground"], first, div)
            record["lost_support"] = intervals(mask & (low > limits["ground"]), first, div)
        support += mask
        swing = np.flatnonzero(~mask)
        record.update(stance_frames=int(mask.sum()), swing_frames=len(swing))
        if len(swing):
            record["peak_swing"] = extreme(low, swing, first, div, True)
            record["swing_near_ground"] = frame_at(first, swing[low[swing] <= limits["ground"]], div).tolist()
            if record["peak_swing"]["m"] <= limits["ground"]:
                row["failures"].append(f"{foot}: swing never clears floor")
    need(support.any(), "No sampled support requested")
    if writer:
        trace_samples(writer, clip, raw, patches, masks, div, n, ground, limits["band"])
    row["no_support_frames"] = frame_at(first, np.flatnonzero(support == 0), div).tolist()
    row["multiple_support_frames"] = frame_at(first, np.flatnonzero(support > 1), div).tolist()
    row["airborne_frames"] = frame_at(first, np.flatnonzero(touching == 0), div).tolist()
    row["multiple_touch_frames"] = frame_at(first, np.flatnonzero(touching > 1), div).tolist()
    if row["no_support_frames"] and not np.any((support == 0) & (touching == 0)):
        row["unknowns"].append("No clear airborne sample in the stated flight windows")


def run(cfg, report, div, writer):
    scene = bpy.context.scene
    unit = scene.unit_settings.scale_length
    fps = scene.render.fps / scene.render.fps_base
    report.update(fps=fps, metres_per_unit=unit, rig=cfg["rig"], ground_m=cfg["ground_m"],
                  limits_m=cfg["limits_m"])
    if div > 1:
        report.update(subdivisions=div, sample_hz=fps*div, epsilon_m=SUBFRAME_EPS_M)
    need(math.isclose(fps, number(cfg["fps"], "fps"), rel_tol=1.e-6), "Scene fps differs from plan")
    number(cfg["ground_m"], "ground")
    for name in ("ground", "band", "step", "drift", "seam"):
        need(number(cfg["limits_m"][name], name) >= 0, f"Negative {name} tolerance")
    need(cfg["limits_m"]["band"] > 0, "A positive tracking band is required")
    rig = scene.objects.get(cfg["rig"])
    need(rig and rig.type == "ARMATURE" and rig.data.pose_position == "POSE", "Expected posed armature")
    meshes, patches, original = select(scene, rig, cfg, unit)
    report.update(surface=cfg.get("surface", "source"), selection_frame=scene.frame_current_final,
                  topology=original)
    report["vertex_counts"] = {k: len(v) for k, v in patches.items()}
    # Operate solely in this disposable background process. Do not save the scene.
    for obj in scene.objects:
        for owner in (obj, obj.data, getattr(obj.data, "shape_keys", None)):
            ad = getattr(owner, "animation_data", None)
            if ad and (ad.action or ad.nla_tracks):
                ad.use_nla = False
                ad.action = None
    base = [(b, b.matrix_basis.copy()) for b in [rig, *rig.pose.bones]]
    need(cfg["clips"], "No clips specified")
    for clip in cfg["clips"]:
        row = dict(action=clip.get("action"), slot=clip.get("slot"), playback=clip.get("range"),
                   travel=clip.get("travel"), feet={}, failures=[], unknowns=[])
        report["clips"].append(row)
        try:
            rig.animation_data_create().action = None
            for obj, basis in base:
                obj.matrix_basis = basis
            raw = sample(scene, rig, clip, meshes, patches, original, unit, div)
            analyze(clip, raw, patches, cfg, row, div, writer)
            del raw
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            row["unknowns"].append(str(exc))
        row["status"] = "FAIL" if row["failures"] else "UNKNOWN" if row["unknowns"] else "PASS"
        print("CONTACT", row["status"], row["action"], *row["failures"], *row["unknowns"])
    statuses = {r["status"] for r in report["clips"]}
    report["status"] = "FAIL" if "FAIL" in statuses else "UNKNOWN" if "UNKNOWN" in statuses else "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--subdivisions", type=int, default=1, help="Samples per source frame, default 1")
    parser.add_argument("--trace", type=Path, help="Optional per-foot sample CSV")
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    need(bpy.app.background and bpy.data.filepath, "Load a saved blend in background mode")
    source = Path(bpy.data.filepath)
    need(args.report.suffix.lower() == ".json", "Use a distinct JSON report")
    need(not args.trace or args.trace.suffix.lower() == ".csv", "Use a distinct CSV trace")
    files = [source, args.spec, args.report] + ([args.trace] if args.trace else [])
    for i, path in enumerate(files):
        need(all(path.resolve() != p.resolve() and not (p.exists() and path.exists() and path.samefile(p))
                 for p in files[:i]), "Source, spec and outputs must be distinct")
    report = dict(status="UNKNOWN", blender=bpy.app.version_string, source=source.name, clips=[])
    trace = writer = None
    try:
        need(args.subdivisions >= 1, "Positive subdivisions required")
        with source.open("rb") as stream:
            report["source_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        raw = args.spec.read_bytes()
        if args.subdivisions > 1:
            report["spec_sha256"] = hashlib.sha256(raw).hexdigest()
        if args.trace:
            trace = args.trace.open("w", encoding="utf-8", newline="")
            writer = csv.writer(trace)
            writer.writerow(["action","frame","foot","duplicate","phase","clearance_m","mesh","vertex","near_points"])
        run(json.loads(raw.decode("utf-8-sig")), report, args.subdivisions, writer)
    except Exception as exc:
        report.update(status="UNKNOWN", error=str(exc))
        raise
    finally:
        if trace:
            trace.close()
        args.report.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if report["status"] != "PASS":
        raise RuntimeError("Contact check " + report["status"] + ". Inspect the report.")


if __name__ == "__main__":
    main()
