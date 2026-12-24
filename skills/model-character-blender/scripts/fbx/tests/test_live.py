"""Disposable Blender 5.3 exercise for a successful stock exchange with one or more live channels.

Run with an exported example directory after the stock check. This only reads the exchange.
"""
import json
from pathlib import Path
import sys

import bpy

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import portable_fbx as tool
import portable_core as core
from io_scene_fbx import fbx_utils_threading, import_fbx


def main(folder):
    core.need(bpy.app.background and not bpy.data.filepath, "Start a fresh background Blender")
    manifest = core.unseal(json.loads((folder / tool.MANIFEST).read_text("utf-8")))
    stock = json.loads((folder / tool.VERIFY).read_text("utf-8"))
    core.need(stock["status"] == "pass" and stock["import_mode"] == "stock", "Use a passing stock example")
    for filename, expected in manifest["sha256"].items():
        core.need(core.file_sha256(folder / filename) == expected, "Exchange file changed")
    ref, _ = tool.load_reference(folder / tool.REFERENCE, manifest)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system, scene.unit_settings.scale_length = "METRIC", 1.0
    fbx_utils_threading._MULTITHREADING_ENABLED = False
    bpy.ops.import_scene.fbx(filepath=str(folder / tool.FBX_NAME), **tool.IMPORT_SETTINGS)
    bpy.context.view_layer.update()
    rig = scene.objects[manifest["armature"]]
    ob = next(o for o in scene.objects if o.type == "MESH" and o.data.shape_keys)
    key = ob.data.shape_keys
    block = next(k for k in key.key_blocks if k != key.reference_key)
    state, failures = tool.neutral_keys(ob)
    core.need(not failures and state["live"], "Initial imported keys are not neutral")
    print("Imported keys", state)
    key.reference_key.name = "Reference geometry"
    key.reference_key.value = 1.0
    block.name = "Basis"
    core.need(not tool.neutral_keys(ob)[1], "A reference value of one must be accepted regardless of name")
    block.value = .25
    bpy.context.view_layer.update()
    state, failures = tool.neutral_keys(ob)
    core.need(state["live"]["Basis"] == .25 and any("nonzero" in x for x in failures),
              "Missed imported nonzero live shape called Basis")
    print("Detected live key", failures[0])
    block.value = 0
    actual = tool.joints_world(rig, 1.)
    core.need(not core.compare_joints(ref, actual)[1], "Expected the initial orientation to match")
    rig.scale.x *= -1.
    bpy.context.view_layer.update()
    invalid = tool.joints_world(rig, 1.)
    failures = core.compare_joints(ref, invalid)[1]
    core.need(any("improper" in x for x in failures), "Missed a mirrored live armature")
    print("Detected reflection", next(x for x in failures if "improper" in x))
    original = import_fbx.similar_values_iter
    try:
        with tool.exact_connection_trial(True, {}):
            core.need(import_fbx.similar_values_iter is not original, "Diagnostic did not install")
            raise InterruptedError
    except InterruptedError:
        pass
    core.need(import_fbx.similar_values_iter is original, "Importer function was not restored")
    print("PASS live key, reflection and diagnostic restoration")


if __name__ == "__main__":
    main(Path(sys.argv[sys.argv.index("--")+1]).resolve())
