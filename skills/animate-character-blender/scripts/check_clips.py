"""Check unassigned Blender 5.3 animation clips in memory. See references/motion.md in this skill."""
import argparse
from contextlib import contextmanager
import json
import math
from pathlib import Path
import random
import re
import sys

import bpy
import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from character_qa import array, delta, distance, names, require


def fields(obj, allowed):
    require(isinstance(obj, dict), "Expected a JSON object")
    extra = set(obj) - set(allowed.split())
    require(not extra, f"Unexpected fields: {sorted(extra)}")


def curves(action, slot):
    return [fc for layer in action.layers for strip in layer.strips
            for bag in strip.channelbags if bag.slot_handle == slot.handle for fc in bag.fcurves]


def key_values(fc):
    return array(fc.keyframe_points or fc.sampled_points, "co", 2)


def inventory(scene):
    result = []
    for action in bpy.data.actions:
        for slot in action.slots:
            tracks = curves(action, slot)
            ranges = [list(map(float, (k[0, 0], k[-1, 0]))) for k in map(key_values, tracks) if len(k)]
            result.append(dict(action=action.name, slot=slot.identifier, target=slot.target_id_type,
                               users=[u.name for u in slot.users()], channels=len(tracks),
                               key_ranges=sorted({tuple(r) for r in ranges})))
    return dict(slots=result, shape_owners={o.name: o.data.shape_keys.name for o in scene.objects
                                           if getattr(o.data, "shape_keys", None)})


def read(owner, fc):
    prop = owner.path_resolve(fc.data_path)
    index = fc.array_index
    if hasattr(prop, "__len__"):
        return prop[index]
    require(index == 0, f"Invalid scalar channel: {fc.data_path}[{index}]")
    return prop


def write(owner, fc, value):
    """Restore an RNA array element, ordinary scalar, or numeric custom property."""
    path = fc.data_path
    prop = owner.path_resolve(path)
    if hasattr(prop, "__len__"):
        prop[fc.array_index] = value
    elif path.endswith("]"):
        match = re.fullmatch(r'(.*)\[("(?:[^"\\]|\\.)*")\]', path)
        require(match, f"Unsupported custom property {path}")
        target = owner.path_resolve(match[1]) if match[1] else owner
        target[json.loads(match[2])] = value
    else:
        prefix, _, attr = path.rpartition(".")
        setattr(owner.path_resolve(prefix) if prefix else owner, attr, value)


def binding(scene, spec, first, last):
    fields(spec, "object shape_keys action slot probes props stationary_prop")
    require(("object" in spec) != ("shape_keys" in spec), "Specify exactly one object or shape_keys owner")
    shape = "shape_keys" in spec
    name = spec["shape_keys" if shape else "object"]
    obj = scene.objects.get(name)
    require(obj and name in bpy.context.view_layer.objects, f"Missing owner {name}")
    owner = getattr(obj.data, "shape_keys", None) if shape else obj
    require(owner, f"{name}: no shape keys")
    action = bpy.data.actions.get(spec["action"])
    require(action, f"Missing action {spec['action']}")
    label = action.name + "/" + spec["slot"]
    slot = next((s for s in action.slots if s.identifier == spec["slot"]), None)
    require(slot and slot.target_id_type == ("KEY" if shape else "OBJECT"),
            f"{label}: no exact slot of required ID type. Available: {[s.identifier for s in action.slots]}")
    require(not slot.users(), f"{label}: slot already assigned on open")
    tracks = curves(action, slot)
    require(tracks, f"{label}: no channels")
    saved = []
    seen = set()
    for fc in tracks:
        path = f"{label} {fc.data_path}[{fc.array_index}]"
        require(not fc.mute and not (fc.group and fc.group.mute) and fc.is_valid, f"Muted or invalid {path}")
        require(path not in seen, f"Duplicate channel {path}")
        seen.add(path)
        keys = key_values(fc)
        require(len(keys) >= 2 and np.isfinite(keys).all() and np.all(np.diff(keys[:, 0]) > 0),
                f"Invalid key data {path}")
        require(keys[0, 0] == first and keys[-1, 0] == last,
                f"{path}: expected keyed endpoints {first},{last}, got {keys[0,0]},{keys[-1,0]}")
        try:
            value = read(owner, fc)
        except (TypeError, ValueError, IndexError):
            raise ValueError(f"Unresolved channel {path} on {name}") from None
        require(isinstance(value, (float, int)) and math.isfinite(value), f"Non-numeric channel {path}")
        saved.append(value)
    probes = names(spec.get("probes", []), "probes")
    props = names(spec.get("props", []), "props")
    require(probes or props, f"{label}: supply deformation probes or props")
    require(not set(probes).intersection(props), f"{label}: choose probe or prop for each object")
    fixed = spec.get("stationary_prop", False)
    require(type(fixed) is bool, f"{label}: stationary_prop must be boolean")
    if fixed:
        require(not shape and not probes and props == [name],
                f"{label}: a stationary prop must bind only its own object")
        for fc in tracks:
            points = key_values(fc)
            require(not fc.modifiers and np.ptp(points[:, 1]) < 1e-7,
                    f"{label}: expected constant prop keys without modifiers")
            for k in fc.keyframe_points:
                require(k.interpolation in {"LINEAR", "CONSTANT"},
                        f"{label}: use linear or constant interpolation for a static prop")
    return dict(owner=owner, action=action, slot=slot, label=label, tracks=tracks,
                saved=saved, probes=probes, props=props, stationary=fixed)


def assign(b):
    data = b["owner"].animation_data_create()
    data.use_nla = False
    data.action = b["action"]
    data.action_slot = b["slot"]
    data.action_blend_type = "REPLACE"
    data.action_influence = 1.


def controls(b, frame, tolerance):
    owner = b["owner"]
    data = owner.animation_data
    require(data.action == b["action"] and data.action_slot == b["slot"] and not data.use_nla,
            f"{b['label']}: lost active slot at {frame}")
    values = [read(owner, fc) for fc in b["tracks"]]
    for value, fc in zip(values, b["tracks"]):
        require(abs(value - fc.evaluate(frame)) <= tolerance,
                f"{b['label']}: stale or overridden {fc.data_path}[{fc.array_index}] at {frame}")
    return values


def preview(scene, start, end):
    scene.use_preview_range = True
    scene.frame_preview_end = max(scene.frame_preview_start, end)
    scene.frame_preview_start = start
    scene.frame_preview_end = end
    require((scene.frame_preview_start, scene.frame_preview_end) == (start, end), "Stale preview range")


@contextmanager
def isolated(scene, bindings, playback):
    """Temporarily freeze other takes, leaving drivers and constraints available."""
    ids = {b["owner"] for b in bindings}
    for o in scene.objects:
        for owner in (o, o.data, getattr(o.data, "shape_keys", None)):
            ad = getattr(owner, "animation_data", None)
            if ad and (ad.action or ad.nla_tracks):
                ids.add(owner)
    state = {}
    for owner in ids:
        ad = owner.animation_data
        require(not ad or not ad.use_tweak_mode, f"{owner.name}: leave NLA tweak mode first")
        state[owner] = ((ad.action, ad.action_slot, ad.action_influence, ad.action_blend_type,
                         ad.use_nla, ad.last_slot_identifier)
                        if ad else None)
    frame = scene.frame_current, scene.frame_subframe
    old = scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end
    try:
        for owner in state:
            ad = owner.animation_data_create()
            ad.use_nla = False
            ad.action = None
        for b in bindings:
            assign(b)
        preview(scene, *playback)
        yield
    finally:
        for b in bindings:
            b["owner"].animation_data.action = None
            for fc, value in zip(b["tracks"], b["saved"]):
                write(b["owner"], fc, value)
        for owner, before in state.items():
            if before is None:
                owner.animation_data_clear()
                continue
            ad = owner.animation_data
            ad.action = before[0]
            if ad.action:
                ad.action_slot = before[1]
            ad.action_influence, ad.action_blend_type, ad.use_nla, ad.last_slot_identifier = before[2:]
        preview(scene, old[1], old[2])
        scene.use_preview_range = old[0]
        scene.frame_set(frame[0], subframe=frame[1])
        require((scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end) == old,
                "Saved preview did not restore")
        for owner, before in state.items():
            ad = owner.animation_data
            after = (ad.action, ad.action_slot, ad.action_influence, ad.action_blend_type,
                     ad.use_nla, ad.last_slot_identifier) if ad else None
            require(before == after, f"{owner.name}: animation binding did not restore")


class Samples:
    def __init__(self, scene, bindings):
        self.scene, self.unit = scene, scene.unit_settings.scale_length
        self.topology, self.used, self.objects = {}, {}, {}
        for b in bindings:
            for name in b["probes"] + b["props"]:
                obj = scene.objects.get(name)
                require(obj and obj.visible_get() and not obj.hide_render, f"Missing or hidden probe {name}")
                require(name not in b["probes"] or obj.type == "MESH", f"Expected mesh probe {name}")
                self.objects[name] = obj

    def take(self, frame=None):
        if frame is not None:
            self.scene.frame_set(frame)
            require(self.scene.frame_current == frame, f"Could not seek to {frame}")
        graph = bpy.context.evaluated_depsgraph_get()
        result = {}
        for name, obj in self.objects.items():
            ev = obj.evaluated_get(graph)
            m = np.asarray(ev.matrix_world, dtype=float)
            if ev.type == "MESH":
                mesh = ev.data
                require(len(mesh.polygons), f"{name}: no evaluated faces")
                ids = array(mesh.loops, "vertex_index", dtype=np.int32)
                identity = (len(mesh.vertices), hash(ids.tobytes()),
                            hash(array(mesh.polygons, "loop_start", dtype=np.int32).tobytes()))
                require(self.topology.setdefault(name, identity) == identity,
                        f"{name}: topology changed at {frame}")
                if name not in self.used:
                    used = np.zeros(len(mesh.vertices), dtype=bool)
                    used[ids] = True
                    self.used[name] = used
                points = array(mesh.vertices, "co", 3)
            else:
                # A local 10 cm triad makes rotation and translation observable on empties.
                points = np.vstack([np.zeros(3), np.eye(3) * (.1 / self.unit)])
                self.used[name] = slice(None)
            world = (points @ m[:3, :3].T + m[:3, 3]) * self.unit
            require(np.isfinite(world).all(), f"{name}: invalid evaluated geometry at {frame}")
            result[name] = world
        return result

    def compare(self, a, b, label, limit):
        peak = 0.
        for name, valid in self.used.items():
            err = delta(a[name][valid], b[name][valid])
            require(err <= limit, f"{label}: {name} differs by {err:.7g} m, limit {limit}")
            peak = max(peak, err)
        return peak


def check_contact(row, samples, poses):
    name = row["mesh"]
    require(name in samples.topology, f"{name}: contact requires a sampled mesh")
    verts = row["vertices"]
    require(isinstance(verts, list) and verts and all(type(v) == int and 0 <= v < len(samples.used[name])
            and samples.used[name][v] for v in verts), f"{name}: invalid evaluated contact vertex")
    z = row["floor_m"]
    require(type(z) in (int, float) and math.isfinite(z), "Invalid floor height")
    points = np.stack([poses[f][name][verts] for f in row["frames"]])
    height = float(np.max(np.abs(points[:, :, 2] - z)))
    slide = float(np.linalg.norm(points[:, :, :2] - points[:1, :, :2], axis=-1).max())
    require(height <= distance(row["tolerance_m"]), f"{name}: floor error {height:.7g} m")
    require(slide <= distance(row["max_slide_m"]), f"{name}: contact slide {slide:.7g} m")
    return dict(mesh=name, max_height_error_m=height, max_slide_m=slide, frames=row["frames"])


def contribution(b, samples, poses, opening, threshold, tolerance, channel_tol):
    """Compare the same frame with one binding frozen, keeping all other controls active."""
    owner = b["owner"]
    owner.animation_data.action = None
    for fc, initial in zip(b["tracks"], opening):
        write(owner, fc, initial)
    owner.update_tag()
    effects = dict.fromkeys(b["probes"] + b["props"], 0.)
    movement = effects.copy()
    start = next(iter(poses))
    for frame, active in poses.items():
        held = samples.take(frame)
        require(all(abs(read(owner, fc) - initial) <= channel_tol
                    for fc, initial in zip(b["tracks"], opening)),
                f"{b['label']}: could not isolate controls at {frame}")
        if frame == start:
            samples.compare(active, held, "Frozen start", tolerance)
        for name in effects:
            used = samples.used[name]
            deform = name in b["probes"]
            points = active[name][used]
            movement[name] = max(movement[name], delta(points, poses[start][name][used], deform))
            effects[name] = max(effects[name], delta(points, held[name][used], deform))
    assign(b)
    for name, peak in effects.items():
        if b["stationary"]:
            require(max(peak, movement[name]) <= tolerance,
                    f"{b['label']}: stationary prop moved {max(peak, movement[name]):.7g} m")
            continue
        require(peak > threshold, f"{b['label']}: no independent motion on {name} ({peak:.7g} m)")
        require(movement[name] > threshold, f"{b['label']}: no delivered motion on {name}")
    return dict(action=b["action"].name, slot=b["slot"].identifier, owner=b["owner"].name,
                channels=len(b["tracks"]), motion_m=movement, effect_m=effects, stationary_prop=b["stationary"])


def verify_clip(scene, cfg, spec, row):
    fields(spec, "name range loop frames bindings contacts setup_frame min_motion_m tolerance_m "
                 "max_wrap_step_m velocity_tolerance_m_per_frame")
    first, last = spec["range"]
    loop = spec["loop"]
    require(type(first) == type(last) == int and type(loop) == bool and last - first >= 1 + int(loop),
            "Invalid key range or loop flag")
    require(loop or not {"max_wrap_step_m", "velocity_tolerance_m_per_frame"}.intersection(spec),
            "Wrap limits require a loop")
    tol = distance(spec.get("tolerance_m", cfg.get("tolerance_m", 1e-5)))
    threshold = distance(spec.get("min_motion_m", cfg.get("min_motion_m", 1e-4)))
    channel_tol = distance(cfg.get("channel_tolerance", 1e-5))
    bindings = [binding(scene, b, first, last) for b in spec["bindings"]]
    require(bindings and len({b["owner"] for b in bindings}) == len(bindings)
            and len({b["label"] for b in bindings}) == len(bindings), "Empty or duplicate binding")
    require(any(b["probes"] for b in bindings), "At least one deforming mesh probe is required")
    frame_list = spec.get("frames", [round(x) for x in np.linspace(first, last, 5)])
    require(isinstance(frame_list, list), "frames must be an array")
    frames = [first, last, *frame_list]
    if loop:
        frames += [first+1, last-1]
    for c in spec.get("contacts", []):
        fields(c, "mesh vertices frames floor_m tolerance_m max_slide_m")
        require(isinstance(c["frames"], list) and c["frames"], "Specify contact frames")
        frames.extend(c["frames"])
    require(all(type(f) == int and first <= f <= last for f in frames), "Frame outside keyed range")
    frames = sorted(set(frames))
    playback = [first, last - int(loop)]
    row.update(key_range=[first, last], playback=playback, loop=loop, frames=frames,
               tolerance_m=tol, min_motion_m=threshold, bindings=[])
    samples = Samples(scene, bindings)
    original = samples.take()
    with isolated(scene, bindings, playback):
        poses = {}
        for frame in frames:
            poses[frame] = samples.take(frame)
            values = [controls(b, frame, channel_tol) for b in bindings]
            if frame == first:
                opening = values
        row["contacts"] = [check_contact(c, samples, poses) for c in spec.get("contacts", [])]
        if loop:
            row["seam_m"] = samples.compare(poses[first], poses[last], "Loop duplicate", tol)
            row["wrap_step_m"] = samples.compare(
                poses[last-1], poses[first], "Last playback frame to first",
                distance(spec["max_wrap_step_m"]) if "max_wrap_step_m" in spec else math.inf)
            row["velocity_error_m_per_frame"] = samples.compare(
                {n: poses[first+1][n] - x for n, x in poses[first].items()},
                {n: x - poses[last-1][n] for n, x in poses[last].items()}, "Loop velocity",
                distance(spec["velocity_tolerance_m_per_frame"]) if "velocity_tolerance_m_per_frame" in spec else math.inf)
            row["rewind_error_m"] = samples.compare(poses[first], samples.take(first), "Loop rewind", tol)
        seek_order = frames.copy()
        random.Random(71).shuffle(seek_order)
        if seek_order == frames:
            seek_order.reverse()
        row["seek_order"] = seek_order
        row["seek_error_m"] = 0.
        for frame in seek_order:
            err = samples.compare(poses[frame], samples.take(frame), f"Random seek {frame}", tol)
            row["seek_error_m"] = max(row["seek_error_m"], err)
            for b in bindings:
                controls(b, frame, channel_tol)
        require(scene.use_preview_range and [scene.frame_preview_start, scene.frame_preview_end] == playback,
                "Stale preview range during sampling")
        for b, opening_values in zip(bindings, opening):
            row["bindings"].append(contribution(b, samples, poses, opening_values, threshold, tol, channel_tol))
    row["reset_error_m"] = samples.compare(original, samples.take(), "Restore saved pose", tol)
    for b in bindings:
        require(all(abs(read(b["owner"], fc) - saved) <= channel_tol
                    for fc, saved in zip(b["tracks"], b["saved"])), f"{b['label']}: stale saved controls")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--spec", type=Path)
    group.add_argument("--inventory", action="store_true")
    p.add_argument("--report", type=Path)
    args = p.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    require(bpy.app.background and bpy.data.filepath, "Load a saved .blend in background first")
    if args.report:
        require(args.report.suffix.lower() == ".json" and
                (not args.spec or args.spec.resolve() != args.report.resolve()), "Use a distinct JSON report")
    scene = bpy.context.scene
    opened = scene.frame_current + scene.frame_subframe
    saved = [scene.frame_preview_start, scene.frame_preview_end] if scene.use_preview_range else None
    report = dict(ok=False, blend=Path(bpy.data.filepath).name, blender=bpy.app.version_string,
                  default_frame=opened, saved_preview=saved, fps=scene.render.fps/scene.render.fps_base, clips=[])
    try:
        if args.inventory:
            report.update(inventory(scene))
        else:
            cfg = json.loads(args.spec.read_text(encoding="utf-8-sig"))
            fields(cfg, "clips default_frame saved_preview tolerance_m min_motion_m channel_tolerance")
            require(cfg.get("default_frame", opened) == opened, f"Unexpected saved frame {opened}")
            require(cfg.get("saved_preview", saved) == saved, f"Unexpected saved preview {saved}")
            require(names([s["name"] for s in cfg["clips"]], "clips"), "No clips requested")
            for spec in cfg["clips"]:
                row = dict(name=spec["name"])
                report["clips"].append(row)
                if "setup_frame" in spec:
                    # A prop can be intentionally invisible on the opening title
                    # or belong only to this shot. Seek to the saved shot first.
                    start = spec["setup_frame"]
                    require(type(start) is int and scene.frame_start <= start <= scene.frame_end,
                            "setup_frame must be an integer inside the saved scene")
                    frame = scene.frame_current, scene.frame_subframe
                    camera = scene.camera
                    row["setup_frame"] = start
                    try:
                        scene.frame_set(start)
                        require(scene.frame_current == start, "Could not reach setup frame")
                        verify_clip(scene, cfg, spec, row)
                    finally:
                        scene.frame_set(frame[0], subframe=frame[1])
                        if scene.camera != camera:
                            scene.camera = camera
                        require((scene.frame_current, scene.frame_subframe) == frame,
                                "Original timeline position did not restore")
                else:
                    verify_clip(scene, cfg, spec, row)
                print("CLIP PASS", spec["name"], len(row["frames"]), "samples")
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        result = json.dumps(report, indent=2, allow_nan=False)
        if args.report:
            args.report.write_text(result + "\n", encoding="utf-8")
        else:
            print(result)
        print("CLIP QA", "PASS" if report["ok"] else "FAIL", report.get("error", ""))


if __name__ == "__main__":
    main()
