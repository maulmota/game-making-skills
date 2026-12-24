"""Build the small test rig and its ground-truth key spec. Generic geometry only.

blender -b --factory-startup --disable-autoexec --python make_rig.py -- OUT_DIR
Writes OUT_DIR/rig.blend, base_spec.json (parent motion), truth_spec.json (parent motion +
known FK keys for the chains, hinge-consistent) and fixture.json (grip offset).
"""
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Euler, Matrix, Quaternion, Vector

out_dir = Path(sys.argv[sys.argv.index("--") + 1])
blend = out_dir / "rig.blend"
if blend.exists():
    raise SystemExit(f"refusing to overwrite {blend}")
D = math.radians

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps, scene.render.fps_base = 24, 1.0
scene.frame_start, scene.frame_end, scene.frame_current = 1, 33, 1
coll = scene.collection

arm = bpy.data.armatures.new("RigData")
rig = bpy.data.objects.new("Rig", arm)
coll.objects.link(rig)
rig.location = (0.4, -0.2, 0.05)
rig.rotation_euler = (D(5), D(-3), D(25))
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
BONES = [  # name, head, tail, roll deg, parent, connected
    ("Root", (0, 0, 1.0), (0, 0, 1.1), 0, None, False),
    ("Spine", (0, 0, 1.1), (0, 0, 1.45), 0, "Root", True),
    ("Clavicle.L", (0.03, 0, 1.42), (0.17, 0.03, 1.40), 0, "Spine", False),
    ("UpperArm.L", (0.17, 0.03, 1.40), (0.43, 0.07, 1.20), 37, "Clavicle.L", True),
    ("Forearm.L", (0.43, 0.07, 1.20), (0.64, 0.0, 1.05), -20, "UpperArm.L", True),
    ("Hand.L", (0.64, 0.0, 1.05), (0.72, -0.03, 1.0), 65, "Forearm.L", True),
    ("Thigh.L", (0.1, 0, 0.97), (0.11, 0.01, 0.53), 10, "Root", False),
    ("Shin.L", (0.11, 0.01, 0.53), (0.12, 0.02, 0.09), -5, "Thigh.L", True),
    ("Foot.L", (0.12, 0.02, 0.09), (0.12, -0.13, 0.03), 0, "Shin.L", True),
]
eb = {}
for name, head, tail, roll, parent, conn in BONES:
    b = arm.edit_bones.new(name)
    b.head, b.tail, b.roll = head, tail, D(roll)
    if parent:
        b.parent = eb[parent]
        b.use_connect = conn
    eb[name] = b
bpy.ops.object.mode_set(mode="OBJECT")

scaled = bpy.data.objects.new("RigScaled", arm)   # same bones, own pose, uniform scale 1.3
coll.objects.link(scaled)
scaled.location, scaled.rotation_euler, scaled.scale = (2.0, 1.0, 0.0), (0, 0, D(-60)), (1.3, 1.3, 1.3)
bpy.context.view_layer.update()
for ob in (rig, scaled):
    for pb in ob.pose.bones:
        pb.rotation_mode = "QUATERNION"
bpy.context.view_layer.update()

# Off-axis grip point, bone-parented to the hand.
grip = Matrix.LocRotScale(Vector((0.035, 0.07, -0.025)), Euler((D(20), D(-35), D(70)), "XYZ"), None)
marker = bpy.data.objects.new("GripPoint", None)
marker.empty_display_type, marker.empty_display_size = "ARROWS", 0.05
coll.objects.link(marker)
marker.parent, marker.parent_type, marker.parent_bone = rig, "BONE", "Hand.L"
bpy.context.view_layer.update()
want = rig.matrix_world @ rig.pose.bones["Hand.L"].matrix @ grip
marker.matrix_world = want
bpy.context.view_layer.update()
assert (marker.matrix_world.translation - want.translation).length < 1e-6

me = bpy.data.meshes.new("ToolMesh")
v = [(x * .015, y * .15, z * .015) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
f = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
me.from_pydata(v, [], f)
tool = bpy.data.objects.new("Tool", me)
coll.objects.link(tool)
tool.rotation_mode, tool.location = "QUATERNION", (1.0, 0.0, 0.0)

# A pre-existing library action that must survive untouched.
act = bpy.data.actions.new("Existing_Idle")
act.use_fake_user = True
slot = act.slots.new(id_type="OBJECT", name="Rig")
bag = act.layers.new("Layer").strips.new(type="KEYFRAME").channelbags.new(slot)
for i, (a, b) in enumerate(((1, 1), (0, 0.05), (0, 0), (0, 0))):
    fc = bag.fcurves.new('pose.bones["Spine"].rotation_quaternion', index=i)
    fc.keyframe_points.add(2)
    fc.keyframe_points.foreach_set("co", [1, a, 24, a + b if i else math.sqrt(1 - 0.05 ** 2)])
bpy.ops.wm.save_as_mainfile(filepath=str(blend), compress=False)


# ---------------------------------------------------------------- key specs
def hinge_lower(upper, lower):
    U, L = arm.bones[upper], arm.bones[lower]
    qRL = (U.matrix_local.inverted() @ L.matrix_local).to_quaternion()
    kU = Vector((0, 1, 0)).cross(qRL @ Vector((0, 1, 0))).normalized()
    return qRL.inverted() @ kU


def q(e):
    return list(Euler([D(x) for x in e], "XYZ").to_quaternion())


kL = hinge_lower("UpperArm.L", "Forearm.L")
S = math.sin
PI = math.pi
parents = [
    {"bone": "Root", "property": "location",
     "keys": [[1, [0, 0, 0]], [9, [0.02, -0.03, 0.01]], [17, [0.03, -0.05, 0]], [25, [0.01, -0.02, -0.01]], [33, [0, 0, 0]]]},
    {"bone": "Root", "property": "rotation", "format": "euler", "order": "XYZ",
     "keys": [[1, [0, 0, 0]], [17, [0, 8, 0]], [33, [0, 0, 0]]]},
    {"bone": "Spine", "property": "rotation", "format": "euler", "order": "XYZ",
     "keys": [[1, [0, 0, 0]], [11, [8, 0, -6]], [23, [-4, 5, 4]], [33, [0, 0, 0]]]},
]
arm_frames = list(range(1, 34, 2))


def arm_keys(t):
    return (q((10 + 15 * S(PI * t), -12 * t, -10 + 35 * t)),
            list(Quaternion(kL, D(20 + 60 * S(PI * t)))),
            q((30 * S(2 * PI * t), 15 * t, -25 * t)))


truth_arm = [arm_keys((f - 1) / 32) for f in arm_frames]
leg_pose = (q((-25, 0, 0)), list(Quaternion((1, 0, 0), D(45))), q((-20, 0, 0)))
loop_frames = [1, 5, 9, 13, 17]


def loop_keys(t):
    return (q((15 * S(2 * PI * t), 0, 10 * math.cos(2 * PI * t))),
            list(Quaternion(kL, D(40 + 25 * S(2 * PI * t)))),
            q((20 * math.cos(2 * PI * t), 0, 0)))


truth_loop = [loop_keys((f - 1) / 20) for f in loop_frames]


def chan(bone, frames, values):
    return {"bone": bone, "property": "rotation", "format": "quat_wxyz", "keys": [[f, v] for f, v in zip(frames, values)]}


head = {"format": "action-author/1", "units": {"time": "frame", "length": "m", "angle": "deg"}, "fps": 24}
base = dict(head, actions=[{"name": "Reach_Plant", "kind": "one_shot", "range": [1, 33],
                            "slots": [{"object": "Rig", "slot": "Rig", "channels": parents}]}])
truth = dict(head, actions=[
    {"name": "Reach_Plant", "kind": "one_shot", "range": [1, 33], "slots": [{"object": "Rig", "slot": "Rig", "channels":
        parents + [chan(b, arm_frames, [k[i] for k in truth_arm]) for i, b in enumerate(("UpperArm.L", "Forearm.L", "Hand.L"))]
        + [chan(b, [1, 33], [leg_pose[i]] * 2) for i, b in enumerate(("Thigh.L", "Shin.L", "Foot.L"))]}]},
    {"name": "Scaled_Reach", "kind": "loop", "range": [1, 21], "slots": [{"object": "RigScaled", "slot": "RigScaled", "channels":
        [chan(b, loop_frames, [k[i] for k in truth_loop]) for i, b in enumerate(("UpperArm.L", "Forearm.L", "Hand.L"))]}]},
])
(out_dir / "base_spec.json").write_text(json.dumps(base, indent=1) + "\n", encoding="utf-8")
(out_dir / "truth_spec.json").write_text(json.dumps(truth, indent=1) + "\n", encoding="utf-8")
(out_dir / "fixture.json").write_text(json.dumps({
    "grip_offset_location_m": list(grip.translation),
    "grip_offset_rotation_wxyz": list(grip.to_quaternion()),
    "arm_hinge_lower_local": list(kL)}, indent=1) + "\n", encoding="utf-8")
print("RIG FIXTURE OK", blend)
