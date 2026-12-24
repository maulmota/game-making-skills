"""Save a playable review copy: assign one authored clip to its rig and shape-key owners.

Load the authored .blend before --python. Arguments after --:
  --action NAME --rig OBJECT --rig-slot ID --keys MESH --keys-slot ID --range START END --out NEW.blend
With --copy-as NEW_NAME, the source stays in the library and a new preview becomes active.
"""
import argparse
from pathlib import Path
import sys

import bpy


def need(ok, message):
    if not ok:
        raise SystemExit("make_playable: " + message)


def bind(owner, action, ident):
    slot = next((s for s in action.slots if s.identifier == ident), None)
    need(slot is not None, f"{action.name} has no slot {ident}")
    need(not slot.users(), f"{action.name}/{ident} is already assigned")
    data = owner.animation_data_create()
    need(data.action is None and not data.nla_tracks, f"{owner.name} already has animation")
    data.action = action
    data.action_slot = slot


def main():
    p = argparse.ArgumentParser()
    for name in ("--action", "--rig", "--rig-slot", "--keys", "--keys-slot"):
        p.add_argument(name, required=True)
    p.add_argument("--copy-as", help="Keep the source independent. Activate a named duplicate.")
    p.add_argument("--range", type=int, nargs=2, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(sys.argv[sys.argv.index("--") + 1:])
    need(bpy.app.background and bpy.data.filepath, "load the authored .blend in background first")
    need(a.out.suffix == ".blend" and not a.out.exists(), "use a new .blend path")
    action = bpy.data.actions.get(a.action)
    need(action is not None, f"missing action {a.action}")
    need(a.range[0] <= a.range[1], "backwards review range")
    if a.copy_as:
        need(a.copy_as not in bpy.data.actions, "preview name is already in use")
        action.use_fake_user = True
        action = action.copy()
        action.name = a.copy_as
        need(action.name == a.copy_as, "use a shorter preview name")
    scene = bpy.context.scene
    bind(scene.objects[a.rig], action, a.rig_slot)
    bind(scene.objects[a.keys].data.shape_keys, action, a.keys_slot)
    scene.frame_start, scene.frame_end = a.range
    scene.use_preview_range = False
    scene.frame_set(a.range[0])
    bpy.ops.wm.save_as_mainfile(filepath=str(a.out), compress=True)
    print("make_playable saved", a.out.name, "with", action.name)


main()
