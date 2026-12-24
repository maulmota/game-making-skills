"""Build a tiny synthetic test scene for author_actions.py. Generic geometry only.

blender -b --factory-startup --python make_fixture.py -- OUT.blend
"""
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector

out = Path(sys.argv[sys.argv.index("--") + 1])
if out.exists():
    raise SystemExit(f"Refusing to overwrite {out}")

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps, scene.render.fps_base = 24, 1.0
scene.frame_start, scene.frame_end = 1, 48
scene.frame_current = 1
coll = scene.collection


def link(obj):
    coll.objects.link(obj)
    return obj


# Armature: Root > Spine > (Head, Arm > Hand)
arm = bpy.data.armatures.new("RigData")
rig = link(bpy.data.objects.new("Rig", arm))
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
bones = {}
for name, head, tail, parent in [
    ("Root", (0, 0, 0), (0, 0, .1), None),
    ("Spine", (0, 0, .1), (0, 0, .9), "Root"),
    ("Head", (0, 0, .9), (0, 0, 1.2), "Spine"),
    ("Arm", (.1, 0, .85), (.55, 0, .85), "Spine"),
    ("Hand", (.55, 0, .85), (.7, 0, .85), "Arm"),
]:
    b = arm.edit_bones.new(name)
    b.head, b.tail = head, tail
    if parent:
        b.parent = bones[parent]
        b.use_connect = Vector(head) == bones[parent].tail
    bones[name] = b
bpy.ops.object.mode_set(mode="OBJECT")


def box_mesh(name, boxes):
    """boxes: list of (centre, size, group)."""
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    groups = []
    for centre, size, group in boxes:
        res = bmesh.ops.create_cube(bm, size=1.0)
        for v in res["verts"]:
            v.co = Vector(centre) + Vector(a * s for a, s in zip(v.co, size))
            groups.append(group)
    bm.to_mesh(me)
    bm.free()
    obj = link(bpy.data.objects.new(name, me))
    return obj, groups


body, groups = box_mesh("Body", [
    ((0, 0, .5), (.25, .15, .8), "Spine"),
    ((0, 0, 1.05), (.2, .2, .3), "Head"),
    ((.33, 0, .85), (.45, .08, .08), "Arm"),
    ((.62, 0, .85), (.14, .1, .1), "Hand"),
])
for name in sorted(set(groups)):
    vg = body.vertex_groups.new(name=name)
    vg.add([i for i, g in enumerate(groups) if g == name], 1.0, "REPLACE")
mod = body.modifiers.new("Armature", "ARMATURE")
mod.object = rig
body.parent = rig

# A constraint that overrides Head rotation: keying Head must be refused.
look = link(bpy.data.objects.new("LookTarget", None))
look.location = (0, -2, 1.1)
dt = rig.pose.bones["Head"].constraints.new("DAMPED_TRACK")
dt.target = look

# Face with paired left/right shape keys. Left is +X.
face, _ = box_mesh("Face", [((-.06, -.11, 1.1), (.05, .02, .02), "L"),
                            ((.06, -.11, 1.1), (.05, .02, .02), "R"),
                            ((0, -.11, .98), (.12, .02, .02), "M")])
face.shape_key_add(name="Basis")
verts = face.data.vertices
for side, sign in (("R", -1), ("L", 1)):
    blink = face.shape_key_add(name=f"Blink_{side}", from_mix=False)
    smile = face.shape_key_add(name=f"Smile_{side}", from_mix=False)
    for i, v in enumerate(verts):
        if (v.co.x > 0) == (sign > 0) and v.co.z > 1.05:
            blink.data[i].co.z -= .015
        if v.co.z < 1.0 and (v.co.x > 0) == (sign > 0):
            smile.data[i].co.z += .02 * abs(v.co.x) / .12
face.data.shape_keys.name = "FaceKeys"

# Rigid prop, no parent, quaternion rotation.
tool, _ = box_mesh("Tool", [((0, 0, 0), (.03, .03, .3), "T")])
tool.rotation_mode = "QUATERNION"
tool.location = (.75, 0, .85)

# Pre-existing material the tool must preserve.
marker = link(bpy.data.objects.new("Marker", None))
marker.keyframe_insert("location", index=2, frame=1)
marker.location.z = .5
marker.keyframe_insert("location", index=2, frame=20)
marker.animation_data.action.name = "Existing"
stored = bpy.data.actions.new("Stored_Idle")
stored.use_fake_user = True
slot = stored.slots.new(id_type="OBJECT", name="Rig")
bag = stored.layers.new("Layer").strips.new(type="KEYFRAME").channelbags.new(slot)
fc = bag.fcurves.new('pose.bones["Spine"].rotation_quaternion', index=0)
fc.keyframe_points.insert(1, 1.0)
fc.keyframe_points.insert(10, .99)

# A portable (non-Python) driver: keying the driven channel must be refused.
driven = link(bpy.data.objects.new("Driven", None))
drv = driven.driver_add("location", 2).driver
drv.type = "AVERAGE"
var = drv.variables.new()
var.type = "TRANSFORMS"
var.targets[0].id = marker
var.targets[0].transform_type = "LOC_Z"

# Euler-mode prop for the rotation-mode error case.
link(bpy.data.objects.new("EulerProp", None)).rotation_mode = "XYZ"

bpy.ops.wm.save_as_mainfile(filepath=str(out), compress=False)
print("FIXTURE", out.name)
