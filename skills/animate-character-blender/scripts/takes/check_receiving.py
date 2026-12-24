"""Play a take on a separately imported skinned FBX. Compare every control vertex to the authored motion."""
import argparse
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import morph_sidecar
import portable_take
import take_core as core

need = core.need


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def surface(scene, parts, t, unit, weights=None):
    scene.frame_set(math.floor(t), subframe=t-math.floor(t))
    if weights is not None:
        for name in parts:
            keys = scene.objects[name].data.shape_keys
            if keys:
                for k in keys.key_blocks[1:]:
                    if k.name in weights:
                        k.value = weights[k.name]
        bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    chunks = []
    for name, count in parts.items():
        obj = scene.objects[name].evaluated_get(graph)
        need(len(obj.data.vertices) == count, "Vertex count changed for "+name)
        co = np.empty((count, 3), dtype=np.float32)
        obj.data.vertices.foreach_get("co", co.ravel())
        m = np.asarray(obj.matrix_world)
        chunks.append((co @ m[:3, :3].T + m[:3, 3]) * (1000 * unit))
    xyz = np.concatenate(chunks)
    need(np.isfinite(xyz).all(), "Invalid evaluated position")
    return xyz


def native(args, doc, take, parts, sample_times, cache):
    bpy.ops.wm.open_mainfile(filepath=str(args.source), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    unit = core.metres_per_unit(scene.unit_settings.system, scene.unit_settings.scale_length)
    rig = scene.objects[doc["rig"]["object"]]
    act = bpy.data.actions[take["action"]]
    rig.animation_data_clear()
    for bone in rig.pose.bones:
        bone.matrix_basis = np.eye(4)
    portable_take.bind(rig, act, take["slot"])
    for name in parts:
        obj = scene.objects[name]
        for m in obj.modifiers:
            if m.type != "ARMATURE":
                m.show_viewport = False
        keys = obj.data.shape_keys
        if keys and keys.animation_data:
            keys.animation_data.action = None
            keys.animation_data.use_nla = False
    for name, slot in args.shape_slot:
        need(name in parts, "Shape owner missing from the neutral export: "+name)
        portable_take.bind(scene.objects[name].data.shape_keys, act, slot)
    size = (len(sample_times), sum(parts.values()), 3)
    with cache.open("xb") as stream:
        for t in sample_times:
            surface(scene, parts, t, unit).astype("<f4").tofile(stream)
    return size


def playback(args, doc, neutral, take, parts, cache, sample_times, face):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system, scene.unit_settings.scale_length = "METRIC", 1.
    scene.render.fps = doc["source"]["fps"]
    options = neutral["import_settings"]
    need(options.get("use_anim") is False and options.get("use_image_search") is False,
         "Expected a static character export with image search disabled")
    need("FINISHED" in bpy.ops.import_scene.fbx(filepath=str(args.neutral/"character.fbx"), **options),
         "Character import failed")
    rig = scene.objects[neutral["armature"]]
    need(set(parts) == {o.name for o in scene.objects if o.type == "MESH"}, "Unexpected receiving meshes")
    for name in parts:
        need(any(m.type == "ARMATURE" and m.object == rig for m in scene.objects[name].modifiers),
             "Imported mesh is not bound to the receiver: "+name)
    old = set(scene.objects)
    need("FINISHED" in bpy.ops.import_scene.fbx(filepath=str(args.takes/take["file"]), **core.IMPORT_SETTINGS),
         "Take import failed")
    imported = list(set(scene.objects)-old)
    need(len(imported) == 1 and imported[0].type == "ARMATURE", "Expected an armature-only take")
    motion = imported[0]
    need(scene.render.fps/scene.render.fps_base == doc["source"]["fps"], "Frame rate changed on import")
    def parents(arm):
        return {b.name: b.parent.name if b.parent else None for b in arm.data.bones}
    need(parents(rig) == parents(motion) == doc["rig"]["parents"], "Bone hierarchy changed")
    delta = max(float(np.abs(np.asarray(rig.matrix_world @ b.matrix_local) -
                             np.asarray(motion.matrix_world @ motion.data.bones[b.name].matrix_local)).max())
                for b in rig.data.bones)
    ad = motion.animation_data
    need(tuple(ad.action.frame_range) == (take["first"], take["last"]), "Take range changed")
    portable_take.bind(rig, ad.action, ad.action_slot.identifier)
    bpy.data.objects.remove(motion, do_unlink=True)
    if face:
        names = {k.name for name in parts if (keys := scene.objects[name].data.shape_keys)
                 for k in keys.key_blocks[1:]}
        need(set(face["channel_order"]) <= names, "Missing imported morph targets")

    peak = {"mm": -1.}
    counts = np.cumsum(list(parts.values()))
    for j, t in enumerate(sample_times):
        weights = None if not face else morph_sidecar.evaluate(face, (t-take["first"])/doc["source"]["fps"], "dense")
        received = surface(scene, parts, t, 1., weights)
        err = np.linalg.norm(received - cache[j], axis=1)
        vertex = int(err.argmax())
        if err[vertex] > peak["mm"]:
            part = int(np.searchsorted(counts, vertex, side="right"))
            peak = dict(mm=float(err[vertex]), frame=t, mesh=list(parts)[part],
                        vertex=vertex-int(counts[part-1] if part else 0))
    return delta, peak


def check(args, scratch):
    doc = read(args.takes/"manifest.json")
    takes = core.check_manifest(doc, args.takes, args.source, core.tool_hashes(HERE))
    matches = [row for row in takes if row["action"] == args.action]
    need(len(matches) == 1, "Select a single named take")
    take = matches[0]
    neutral = read(args.neutral/"export.json")
    need(neutral["status"] == "pass" and neutral["armature"] == doc["rig"]["object"], "Wrong neutral character")
    need(neutral["sha256"]["character.fbx"] == core.sha256(args.neutral/"character.fbx"), "Changed character FBX")
    parts = {item["name"]: item["topology"]["vertices"] for item in neutral["meshes"]}
    need(parts and all(v > 0 for v in parts.values()), "No vertices")
    rate = take["substeps"]*2
    times = [i/rate for i in range(take["first"]*rate, take["last"]*rate+1)]
    face = morph_sidecar.load(args.morph) if args.morph else None
    if face:
        body = face["body"]
        need(body["action"] == args.action and body["slot"] == take["slot"] and body["object"] == neutral["armature"]
             and (body["frame_start"], body["frame_end"]) == (take["first"], take["last"])
             and abs(body["duration_s"]-(take["last"]-take["first"])/doc["source"]["fps"]) < 1e-5,
             "Wrong body, slot or duration in morph sidecar")
    path = scratch/"source.raw"
    shape = native(args, doc, take, parts, times, path)
    cache = np.memmap(path, mode="r", dtype="<f4", shape=shape)
    try:
        rest, worst = playback(args, doc, neutral, take, parts, cache, times, face)
    finally:
        del cache
    ok = rest <= 1.e-4 and worst["mm"] <= args.tol_mm
    return dict(status="PASS" if ok else "FAIL", action=args.action, worst=worst, rest_max_element=rest,
                tolerance_mm=args.tol_mm, samples=len(times), vertices=shape[1], substeps=take["substeps"],
                source=doc["source"]["sha256"], neutral=neutral["sha256"]["character.fbx"],
                take=take["sha256"], morph=core.sha256(args.morph) if face else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("neutral", type=Path)
    p.add_argument("takes", type=Path)
    p.add_argument("action")
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--tol-mm", default=.05, type=float)
    p.add_argument("--morph", type=Path)
    p.add_argument("--shape-slot", nargs=2, action="append", default=[], metavar=("MESH", "SLOT"))
    args = p.parse_args(sys.argv[sys.argv.index("--")+1:])
    need(bpy.app.background and not bpy.data.filepath, "Use a fresh background process")
    need(math.isfinite(args.tol_mm) and args.tol_mm > 0, "Invalid tolerance")
    need(bool(args.shape_slot) == bool(args.morph), "Pair explicit morph slots with their sidecar")
    need(not args.report.exists(), "Choose a new report")
    portable_take.no_threads()
    with TemporaryDirectory(dir=args.report.parent) as scratch:
        result = check(args, Path(scratch))
    with args.report.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    print("Receiving mesh", result["status"], result["worst"], result["rest_max_element"])
    need(result["status"] == "PASS", "Rest or deformed mesh mismatch")


if __name__ == "__main__":
    main()
