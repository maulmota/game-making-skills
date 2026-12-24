"""Test helper: read world contact targets from the ground-truth authored file.

blender -b ... truth.blend --python extract_targets.py -- FIXTURE_JSON OUT_DIR
Writes OUT_DIR/arm_leg.solve.json and OUT_DIR/scaled.solve.json (arm-solve/1). The arm grip
comes from the bone-parented GripPoint empty as Blender evaluates it. The leg target is the
frame-1 foot transform held fixed for the whole clip while the pelvis moves.
"""
import json
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

args = sys.argv[sys.argv.index("--") + 1:]
fixture = json.loads(Path(args[0]).read_text(encoding="utf-8"))
out_dir = Path(args[1])
scene = bpy.context.scene
unit = scene.unit_settings.scale_length


def assign(ob, action_name, ident):
    act = bpy.data.actions[action_name]
    ad = ob.animation_data_create()
    ad.use_nla = False
    ad.action = act
    ad.action_slot = act.slots[ident]


def m(v):
    return [x * unit for x in v]


def pole_of(ob, chain, reach):
    W, pbs = ob.matrix_world, ob.pose.bones
    h, e, w = (W @ pbs[n].head for n in chain)
    n = (w - h).normalized()
    bend = (e - h) - n * (e - h).dot(n)
    return e + bend.normalized() * reach + n * 0.05


def target(frame, world, pole=None):
    t = {"frame": frame, "location": m(world.translation),
         "rotation": {"format": "quat_wxyz", "value": list(world.to_quaternion().normalized())}}
    if pole is not None:
        t["pole"] = m(pole)
    return t


rig, marker = scene.objects["Rig"], scene.objects["GripPoint"]
assign(rig, "Reach_Plant", "OBRig")
ARM, LEG = ("UpperArm.L", "Forearm.L", "Hand.L"), ("Thigh.L", "Shin.L", "Foot.L")
arm_t = []
for f in range(1, 34, 2):
    scene.frame_set(f)
    arm_t.append(target(f, marker.matrix_world.copy(), pole_of(rig, ARM, 0.3)))
scene.frame_set(1)
foot = rig.matrix_world @ rig.pose.bones["Foot.L"].matrix
knee_pole = pole_of(rig, LEG, 0.35)
solve = {
    "format": "arm-solve/1", "units": {"length": "m", "angle": "deg"}, "armature": "Rig",
    "action": {"name": "Reach_Plant", "kind": "one_shot", "range": [1, 33], "slot": "Rig"},
    "chains": [
        {"name": "arm_L", "upper": ARM[0], "lower": ARM[1], "end": ARM[2], "hinge": "auto",
         "grip": {"from_object": "GripPoint"}, "prop": {"object": "Tool", "slot": "Tool"}, "targets": arm_t},
        {"name": "leg_L", "upper": LEG[0], "lower": LEG[1], "end": LEG[2], "hinge": "X", "pole": m(knee_pole),
         "targets": [target(f, foot) for f in range(1, 34)]},
    ]}
(out_dir / "arm_leg.solve.json").write_text(json.dumps(solve, indent=1) + "\n", encoding="utf-8")

ob = scene.objects["RigScaled"]
assign(ob, "Scaled_Reach", "OBRigScaled")
grip = Matrix.LocRotScale(Vector(fixture["grip_offset_location_m"]), Quaternion(fixture["grip_offset_rotation_wxyz"]), None)
sc_t = []
for f in (1, 5, 9, 13, 17):
    scene.frame_set(f)
    sc_t.append(target(f, ob.matrix_world @ ob.pose.bones["Hand.L"].matrix @ grip, pole_of(ob, ARM, 0.4)))
scaled = {
    "format": "arm-solve/1", "units": {"length": "cm", "angle": "deg"}, "armature": "RigScaled",
    "action": {"name": "Scaled_Reach", "kind": "loop", "range": [1, 21], "slot": "RigScaled"},
    "chains": [{"name": "arm_scaled", "upper": ARM[0], "lower": ARM[1], "end": ARM[2], "hinge": "auto",
                "grip": {"offset_location": [x * 100 for x in fixture["grip_offset_location_m"]],
                         "offset_rotation": {"format": "quat_wxyz", "value": fixture["grip_offset_rotation_wxyz"]}},
                "targets": [dict(t, location=[x * 100 for x in t["location"]], pole=[x * 100 for x in t["pole"]])
                            for t in sc_t]}]}
(out_dir / "scaled.solve.json").write_text(json.dumps(scaled, indent=1) + "\n", encoding="utf-8")
print("TARGETS OK")
