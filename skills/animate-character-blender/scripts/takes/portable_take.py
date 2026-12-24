"""Export named skeletal actions as armature-only FBX takes and verify them in a fresh Blender.

Run with Blender 5.3 in background mode. See README.md for the full walkthrough.

  inventory SOURCE.blend
  export SOURCE.blend NEW_FOLDER --rig RIG --fps FPS --take ACTION SLOT FIRST LAST [--take ...] [--substeps 1|2|4|8]
  verify FOLDER SOURCE.blend [--neutral NEUTRAL.fbx] [--mid-mm MM] [--report REPORT.json]
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

import bpy
import numpy as np

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fbx_binary as fbx  # noqa: E402
import take_core as core  # noqa: E402

need = core.need
STRETCH_LIMIT = 1e-5


def log(*parts):
    print("[portable_take]", *parts, flush=True)


def slot_curves(action, slot):
    return [fc for layer in action.layers for strip in layer.strips
            for bag in strip.channelbags if bag.slot_handle == slot.handle for fc in bag.fcurves]


def key_times(fc):
    points = fc.keyframe_points or fc.sampled_points
    return [float(p.co[0]) for p in points]


def active_constraints(rig):
    found = [f"object:{c.name}" for c in rig.constraints if not c.mute and c.influence > 0]
    found += [f"{b.name}:{c.name}" for b in rig.pose.bones for c in b.constraints if not c.mute and c.influence > 0]
    return found


def inspect(source, rig_name, takes, fps_expected):
    """Read the saved file with scripts disabled and refuse unsupported rigs before any bake."""
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    fps = core.check_rate(scene.render.fps, scene.render.fps_base, fps_expected)
    units = dict(system=scene.unit_settings.system, scale_length=float(scene.unit_settings.scale_length))
    rig = bpy.data.objects.get(rig_name)
    need(rig and rig.type == "ARMATURE", f"No armature object named {rig_name!r}")
    need(rig.library is None and rig.data.library is None, f"{rig_name} is linked from a library. Make it local")
    need(rig.parent is None, f"{rig_name} has parent {rig.parent and rig.parent.name}. Export an unparented rig")
    constraints = active_constraints(rig)
    need(not constraints, f"Active constraints {constraints[:6]}. Bake them into a plain deform copy first")
    for owner in (rig, rig.data):
        ad = owner.animation_data
        drivers = [d.data_path for d in (ad.drivers if ad else ()) if not d.mute]
        need(not drivers, f"Drivers on {owner.name}: {drivers[:6]}. Bake them first")
    bones = {b.name: b.parent.name if b.parent else None for b in rig.data.bones}
    need(bones, f"{rig_name} has no bones")
    need(rig.name not in bones, "The armature object and a bone share a name")
    ad = rig.animation_data
    names = {t[0] for t in takes}
    ignored_rig = dict(
        saved_active_action=ad.action.name if ad and ad.action and ad.action.name not in names else None,
        nla_tracks=[t.name for t in ad.nla_tracks] if ad else [],
        armature_data_action=bool(rig.data.animation_data and rig.data.animation_data.action),
        rig_custom_properties=sorted(rig.keys()), saved_pose_position=rig.data.pose_position)
    rows = []
    for action_name, slot_id, first, last, substeps in takes:
        act = bpy.data.actions.get(action_name)
        need(act and act.library is None, f"No local action named {action_name!r}")
        slot = next((s for s in act.slots if s.identifier == slot_id), None)
        need(slot, f"{action_name}: no slot {slot_id!r}. Slots: {[s.identifier for s in act.slots]}")
        need(slot.target_id_type == "OBJECT", f"{action_name}/{slot_id} targets {slot.target_id_type}, not OBJECT")
        curves = slot_curves(act, slot)
        live = [fc for fc in curves if not fc.mute and not (fc.group and fc.group.mute)]
        need(live, f"{action_name}/{slot_id} has no unmuted curves")
        for fc in live:
            need(fc.is_valid, f"Invalid curve {fc.data_path}[{fc.array_index}]")
            try:
                value = rig.path_resolve(fc.data_path)
            except ValueError:
                raise ValueError(f"{action_name}: curve {fc.data_path} does not resolve on {rig_name}") from None
            size = len(value) if hasattr(value, "__len__") else 1
            need(fc.array_index < size, f"{action_name}: bad index on {fc.data_path}[{fc.array_index}]")
        times = [key_times(fc) for fc in live]
        need(all(times), f"{action_name}: a curve has no keys")
        keyed = (min(t[0] for t in times), max(t[-1] for t in times))
        core.check_endpoints(first, last, keyed, substeps)
        manual = list(act.frame_range) if act.use_frame_range else None
        rows.append(dict(
            action=action_name, slot=slot_id, first=first, last=last, substeps=substeps, fcurves=len(live),
            off_grid_keys=core.off_grid([x for t in times for x in t], substeps),
            partial_curves=sum(t[0] != first or t[-1] != last for t in times),
            ignored=dict(ignored_rig, other_slots=[s.identifier for s in act.slots if s != slot],
                         muted_curves=len(curves) - len(live), modifier_curves=sum(bool(fc.modifiers) for fc in live),
                         layers=len(act.layers), manual_frame_range=manual,
                         action_custom_properties=sorted(act.keys()))))
    rig_info = dict(object=rig.name, bones=list(bones), parents=bones,
                    deform_bones=sum(b.use_deform for b in rig.data.bones),
                    bbone_bones=[b.name for b in rig.data.bones if b.bbone_segments > 1],
                    inherit_scale_not_full=[b.name for b in rig.data.bones if b.inherit_scale != "FULL"])
    return dict(scene=scene.name, fps=fps, units=units, rig=rig_info, takes=rows)


def inventory(source):
    """Print armatures, object-slot actions and keyed ranges. Changes nothing."""
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    slots = []
    for act in bpy.data.actions:
        for slot in act.slots:
            times = [key_times(fc) for fc in slot_curves(act, slot) if not fc.mute]
            times = [t for t in times if t]
            slots.append(dict(action=act.name, slot=slot.identifier, target=slot.target_id_type,
                              users=[u.name for u in slot.users()], curves=len(times),
                              keyed=[min(t[0] for t in times), max(t[-1] for t in times)] if times else None))
    doc = dict(file=source.name, sha256=core.sha256(source), blender=bpy.app.version_string, scene=scene.name,
               fps=scene.render.fps / scene.render.fps_base, unit_system=scene.unit_settings.system,
               scale_length=scene.unit_settings.scale_length,
               armatures=[dict(object=o.name, bones=len(o.data.bones), parent=o.parent and o.parent.name,
                               constraints=active_constraints(o)) for o in bpy.data.objects if o.type == "ARMATURE"],
               slots=slots)
    print(json.dumps(doc, indent=1))


def clean_scene(source, info, action_names):
    """A fresh file holding only the rig and the named actions. Nothing else can evaluate."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps, scene.render.fps_base = info["fps"], 1.0
    scene.unit_settings.system = info["units"]["system"]
    scene.unit_settings.scale_length = info["units"]["scale_length"]
    rig_name = info["rig"]["object"]
    with bpy.data.libraries.load(str(source), link=False) as (src, dst):
        need(rig_name in src.objects, f"{rig_name} missing on append")
        dst.objects = [rig_name]
        dst.actions = list(action_names)
    rig = dst.objects[0]
    actions = dict(zip(action_names, dst.actions))
    need(rig and rig.name == rig_name and all(actions.values()), "Append changed names. Rename clashing data")
    scene.collection.objects.link(rig)
    rig.hide_viewport = False
    rig.hide_set(False)
    rig.animation_data_clear()
    rig.data.animation_data_clear()
    rig.data.pose_position = "POSE"
    # Unkeyed bone channels start from rest, never from a pose left by another action.
    # Unkeyed armature-object channels keep the saved placement.
    for pb in rig.pose.bones:
        pb.location, pb.scale = (0., 0., 0.), (1., 1., 1.)
        pb.rotation_quaternion, pb.rotation_euler = (1., 0., 0., 0.), (0., 0., 0.)
        pb.rotation_axis_angle = (0., 0., 1., 0.)
    need(not active_constraints(rig) and not rig.parent, "Appended rig gained dependencies")
    need(list(scene.objects) == [rig], "Clean scene holds unexpected objects")
    bpy.context.view_layer.update()
    return scene, rig, actions


def bind(rig, action, slot_id):
    ad = rig.animation_data_create()
    ad.use_nla = False
    ad.action = action
    ad.action_slot = next(s for s in action.slots if s.identifier == slot_id)
    ad.action_influence, ad.action_blend_type = 1.0, "REPLACE"
    need(ad.action == action and ad.action_slot.identifier == slot_id, f"Could not bind {action.name}/{slot_id}")


def sample(scene, rig, bones, times):
    """World matrices of the armature object (index 0) and every bone at exact frame times."""
    out = np.empty((len(times), len(bones) + 1, 4, 4))
    pose = [rig.pose.bones[n] for n in bones]
    for i, t in enumerate(times):
        whole, sub = core.split(t)
        scene.frame_set(whole, subframe=sub)
        need(scene.frame_current == whole, f"Could not seek to {float(t)}")
        world = np.array(rig.matrix_world, dtype=np.float64)
        out[i, 0] = world
        out[i, 1:] = world @ np.array([np.array(b.matrix, dtype=np.float64) for b in pose])
    need(np.isfinite(out).all(), "Non-finite pose samples")
    return out


def parent_index(rig_info):
    names = [rig_info["object"], *rig_info["bones"]]
    where = {n: i for i, n in enumerate(names)}
    return names, [0] + [where[rig_info["parents"][b]] if rig_info["parents"][b] else 0 for b in rig_info["bones"]]


def describe(e, labels, times):
    """Name the worst sample and joint of an error summary."""
    sample_index, joint = e["worst"]
    return dict(e, position_mm=e["position_m"] * 1000, frame=float(times[sample_index]), bone=labels[joint])


def no_threads():
    try:
        from io_scene_fbx import fbx_utils_threading
        fbx_utils_threading._MULTITHREADING_ENABLED = False
    except ImportError:
        pass


def neutral_defaults(scene, rig, action, times):
    """The FBX writer restores its starting frame to read the default pose.
    On the temporary rig, sample a separate take with one neutral frame before
    that range. Leave the source keys, modifiers and exported range unchanged.
    """
    before = int(times[0]) - 1
    baked = bpy.data.actions.new("Export samples")
    slot = baked.slots.new("OBJECT", rig.name)
    layer = baked.layers.new("Samples")
    channels = layer.strips.new(type="KEYFRAME").channelbags.new(slot)
    grid = [float(t) for t in times]
    for fc in slot_curves(action, rig.animation_data.action_slot):
        if fc.mute or (fc.group and fc.group.mute):
            continue
        component = fc.data_path.rsplit(".", 1)[-1]
        values = [fc.evaluate(t) for t in grid]
        if fc.data_path.startswith("pose.bones["):
            zero = float(component == "scale" or (component == "rotation_quaternion" and fc.array_index == 0)
                         or (component == "rotation_axis_angle" and fc.array_index == 2))
        else:
            zero = values[0]
        data = channels.fcurves.new(fc.data_path, index=fc.array_index)
        data.keyframe_points.add(len(grid)+1)
        data.keyframe_points.foreach_set("co", np.column_stack(([before]+grid, [zero]+values)).astype("f").ravel())
        for point in data.keyframe_points:
            point.interpolation = "LINEAR"
        data.update()
    bind(rig, baked, slot.identifier)
    scene.frame_set(before)
    bpy.context.view_layer.update()
    for bone in rig.pose.bones:
        need(np.allclose(bone.matrix_basis, np.eye(4), atol=1e-6, rtol=0),
             f"Could not set neutral FBX transform for {bone.name}")


def export(a):
    source, out = a.source, a.folder
    need(not out.exists(), f"{out} already exists. Choose a new folder")
    need(out.parent.is_dir(), f"Parent folder {out.parent} does not exist")
    for _, _, first, last in a.take:
        need(first.isdigit() and last.isdigit(), f"Give whole-frame endpoints, got {first} {last}")
    takes = [(name, slot, int(first), int(last), a.substeps) for name, slot, first, last in a.take]
    need(len({t[0] for t in takes}) == len(takes), "Each action may be listed once")
    stems = [core.safe_stem(t[0]) for t in takes]
    need(len({s.lower() for s in stems}) == len(stems), f"Action names map to the same file name: {stems}")
    digest = core.sha256(source)
    info = inspect(source, a.rig, takes, a.fps)
    unit = core.metres_per_unit(**info["units"])
    factor = core.fbx_unit_factor(**info["units"])
    names, parents = parent_index(info["rig"])
    out.mkdir()
    rows = []
    for row, stem in zip(info["takes"], stems):
        scene, rig, actions = clean_scene(source, info, [row["action"]])  # fresh per take, as in verify
        act = actions[row["action"]]
        bind(rig, act, row["slot"])
        times = core.grid(row["first"], row["last"], row["substeps"])
        poses = core.metric(sample(scene, rig, info["rig"]["bones"], times), unit)
        lengths = np.linalg.norm(poses[:, 0, :3, :3], axis=-2)
        need(np.ptp(lengths) <= STRETCH_LIMIT * lengths.max(), "Armature object scale is non-uniform or animated")
        stretch = core.stretch(poses)
        need(stretch <= STRETCH_LIMIT, f"{row['action']}: bone scale departs from the rig by {stretch:.3g} (stretch)")
        scene.name = act.name
        scene.use_preview_range = False
        scene.frame_start, scene.frame_end = row["first"], row["last"]
        neutral_defaults(scene, rig, act, times)
        for o in bpy.context.view_layer.objects:
            o.select_set(o == rig)
        bpy.context.view_layer.objects.active = rig
        path = out / f"{stem}.fbx"
        status = bpy.ops.export_scene.fbx(filepath=str(path), bake_anim_step=1.0 / row["substeps"],
                                          **core.EXPORT_SETTINGS)
        need("FINISHED" in status and path.is_file(), f"FBX export failed for {row['action']}")
        problems = fbx.check_take(fbx.summarize(path), act.name, info["fps"], row["first"], row["last"],
                                  row["substeps"], factor, rig.name, info["rig"]["parents"])
        need(not problems, f"{path.name}: {problems}")
        rows.append(dict(row, file=path.name, sha256=core.sha256(path), bytes=path.stat().st_size,
                         samples=len(times), fps=info["fps"], time_zero_frame=0,
                         duration_s=(row["last"] - row["first"]) / info["fps"],
                         root_motion=core.root_motion(poses, names, parents), max_stretch=stretch))
        log("Wrote", path.name, len(times), "samples", f"{rows[-1]['duration_s']:.6g} s")
    need(core.sha256(source) == digest, "Source changed during export")
    manifest = dict(schema=core.SCHEMA, tool=core.tool_hashes(HERE), blender=bpy.app.version_string,
                    source=dict(file=source.name, sha256=digest, scene=info["scene"], fps=info["fps"],
                                metres_per_unit=unit, fbx_unit_scale_factor=factor, **info["units"]),
                    rig=info["rig"], export_settings=core.jsonable(core.EXPORT_SETTINGS),
                    import_settings=core.IMPORT_SETTINGS, takes=rows)
    core.write_new(out / "manifest.json", manifest)
    log("EXPORTED", len(rows), "takes to", out.name, "- now run verify in a new Blender process")


def import_take(path, rig_info, fps):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system, scene.unit_settings.scale_length = "METRIC", 1.0
    status = bpy.ops.import_scene.fbx(filepath=str(path), **core.IMPORT_SETTINGS)
    need("FINISHED" in status, f"Import failed for {path.name}")
    objects = list(scene.objects)
    need(len(objects) == 1 and objects[0].type == "ARMATURE", f"Expected one armature, got {[o.name for o in objects]}")
    arm = objects[0]
    need(arm.name == rig_info["object"], f"Imported armature is {arm.name!r}, expected {rig_info['object']!r}")
    parents = {b.name: b.parent.name if b.parent else None for b in arm.data.bones}
    need(parents == rig_info["parents"], "Imported bone names or hierarchy differ")
    need(abs(scene.render.fps / scene.render.fps_base - fps) < 1e-9, "Imported frame rate differs")
    ad = arm.animation_data
    need(ad and ad.action and ad.action_slot, "Imported armature has no action")
    return scene, arm, slot_curves(ad.action, ad.action_slot)


def verify(a):
    folder, source = a.folder, a.source
    doc = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    takes = core.check_manifest(doc, folder, source, core.tool_hashes(HERE))
    digest = core.sha256(source)
    rig_info, fps = doc["rig"], doc["source"]["fps"]
    plan = [(t["action"], t["slot"], t["first"], t["last"], t["substeps"]) for t in takes]
    info = inspect(source, rig_info["object"], plan, fps)
    need(info["units"] == {k: doc["source"][k] for k in ("system", "scale_length")}, "Source units changed")
    need(info["rig"] == rig_info, "Source rig differs from the manifest")
    unit = core.metres_per_unit(**info["units"])
    factor = core.fbx_unit_factor(**info["units"])
    names, parents = parent_index(rig_info)
    neutral = fbx.summarize(a.neutral) if a.neutral else None
    tol_m, axis_tol = a.tol_mm / 1000., a.axis_tol
    report = dict(schema=core.SCHEMA + "-verify", blender=bpy.app.version_string, manifest_blender=doc["blender"],
                  source=source.name, source_sha256=digest, folder=folder.name,
                  neutral=dict(file=a.neutral.name, sha256=core.sha256(a.neutral)) if a.neutral else None,
                  limits=dict(position_mm=a.tol_mm, axis=axis_tol, scale=a.axis_tol, midpoint_mm=a.mid_mm),
                  takes=[])
    for t in takes:
        path = folder / t["file"]
        summary = fbx.summarize(path)
        checks = {"binary": fbx.check_take(summary, t["action"], fps, t["first"], t["last"], t["substeps"],
                                           factor, rig_info["object"], rig_info["parents"])}
        if neutral:
            checks["pairs_with_neutral"] = fbx.compare_pair(neutral, summary)
        times = core.grid(t["first"], t["last"], t["substeps"])
        mids = core.midpoints(times)
        scene, rig, actions = clean_scene(source, info, [t["action"]])
        bind(rig, actions[t["action"]], t["slot"])
        src = core.metric(sample(scene, rig, rig_info["bones"], times), unit)
        src_mid = core.metric(sample(scene, rig, rig_info["bones"], mids), unit)
        scene, arm, curves = import_take(path, rig_info, fps)
        expected = np.array([float(x) for x in times])
        bad = []
        for fc in curves:
            k = np.array(key_times(fc))
            if len(k) != len(expected) or np.max(np.abs(k - expected)) > 1e-3:
                bad.append(f"{fc.data_path}[{fc.array_index}]")
        checks["imported_keys_on_grid"] = [] if curves and not bad else [f"Off-grid or missing keys: {bad[:6]}"]
        imp = core.metric(sample(scene, arm, rig_info["bones"], times), 1.0)
        imp_mid = core.metric(sample(scene, arm, rig_info["bones"], mids), 1.0)
        local = core.compare(src, imp, parents)["parent_relative"]
        found = dict(bones_world=describe(core.errors(src[:, 1:], imp[:, 1:]), names[1:], times),
                     bones_parent_relative=describe(local, names, times),
                     armature_object=describe(core.errors(src[:, :1], imp[:, :1]), names[:1], times))
        for label, e in found.items():
            checks[label] = ([f"position {e['position_mm']:.6g} mm on {e['bone']} at frame {e['frame']}"]
                             if e["position_m"] > tol_m else [])
            if e["axis"] > axis_tol or e["scale"] > axis_tol:
                checks[label].append(f"axis {e['axis']:.3g}, scale {e['scale']:.3g} (limit {axis_tol})")
        mid = describe(core.errors(src_mid, imp_mid), names, mids) if mids else None
        if a.mid_mm is not None and mid:
            checks["midpoints"] = ([] if mid["position_mm"] <= a.mid_mm else
                                   [f"{mid['position_mm']:.6g} mm between samples. Try --substeps 2, 4 or 8"])
        root_src, root_imp = core.root_motion(src, names, parents), core.root_motion(imp, names, parents)
        root_err = max(abs(root_src[n]["displacement_m"] - root_imp[n]["displacement_m"]) for n in root_src)
        checks["root_motion"] = [] if root_err <= tol_m else [f"Root displacement differs by {root_err * 1000:.6g} mm"]
        row = dict(file=t["file"], action=t["action"], slot=t["slot"], frames=[t["first"], t["last"]],
                   substeps=t["substeps"], samples=len(times), **found, midpoints_between_samples=mid,
                   root_motion_source=root_src, root_motion_imported=root_imp,
                   root_displacement_error_mm=root_err * 1000, checks=checks,
                   status="PASS" if not any(checks.values()) else "FAIL")
        report["takes"].append(row)
        log(row["status"], t["file"], f"worst bone {found['bones_world']['position_mm']:.6g} mm;",
            f"between samples {mid['position_mm']:.6g} mm" if mid else "")
    report["source_unchanged"] = core.sha256(source) == digest
    report["same_blender_as_export"] = doc["blender"] == bpy.app.version_string
    ok = report["source_unchanged"] and report["same_blender_as_export"] and all(
        r["status"] == "PASS" for r in report["takes"])
    report["status"] = "PASS" if ok else "FAIL"
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = a.report or folder / f"verify_{stamp}.json"
    core.write_new(out, report)
    log("VERIFY", report["status"], "report", out.name)
    need(ok, "Verification failed. Read the checks in the report")


def main():
    parser = argparse.ArgumentParser(prog="portable_take.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    cmd = parser.add_subparsers(dest="mode", required=True)
    i = cmd.add_parser("inventory")
    i.add_argument("source", type=Path)
    e = cmd.add_parser("export")
    e.add_argument("source", type=Path)
    e.add_argument("folder", type=Path)
    e.add_argument("--rig", required=True, help="Armature object name")
    e.add_argument("--fps", type=int, required=True, help="Expected scene frame rate")
    e.add_argument("--take", nargs=4, action="append", required=True, metavar=("ACTION", "SLOT", "FIRST", "LAST"))
    e.add_argument("--substeps", type=int, choices=core.SUBSTEPS, default=1,
                   help="Samples per frame. 2, 4 or 8 for contact-critical motion")
    v = cmd.add_parser("verify")
    v.add_argument("folder", type=Path)
    v.add_argument("source", type=Path)
    v.add_argument("--neutral", type=Path, help="Paired character FBX to compare skeleton conventions with")
    v.add_argument("--tol-mm", type=float, default=0.05)
    v.add_argument("--axis-tol", type=float, default=1e-4)
    v.add_argument("--mid-mm", type=float, help="Fail if a pose between samples differs by more than this")
    v.add_argument("--report", type=Path)
    a = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    need(bpy.app.background and bpy.app.version >= (5, 3, 0), "Use Blender 5.3+ in background mode")
    need(not bpy.data.filepath, "Do not pass a .blend before --python. Give the source after --")
    a.source = a.source.resolve()
    need(a.source.is_file() and a.source.suffix.lower() == ".blend", f"Missing source {a.source}")
    if a.mode == "inventory":
        return inventory(a.source)
    a.folder = a.folder.absolute()
    no_threads()
    if a.mode == "export":
        export(a)
    else:
        need((a.folder / "manifest.json").is_file(), "No manifest.json. Export did not finish")
        need(a.neutral is None or a.neutral.is_file(), "Missing neutral FBX")
        need(a.report is None or (a.report.suffix == ".json" and not a.report.exists()), "Choose a new .json report")
        verify(a)


if __name__ == "__main__":
    main()
