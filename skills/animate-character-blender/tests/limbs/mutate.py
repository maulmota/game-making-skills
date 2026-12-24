"""Test helper: change the loaded scene in memory (never saved) before arm_solve.py runs.

blender -b ... rig_copy.blend --python mutate.py --python arm_solve.py -- <arm_solve args>
The mutation name comes from the ARM_SOLVE_MUTATION environment variable.
"""
import os

import bpy

name = os.environ["ARM_SOLVE_MUTATION"]
rig = bpy.data.objects["Rig"]
pb = rig.pose.bones


def edit(fn):
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    fn(rig.data.edit_bones)
    bpy.ops.object.mode_set(mode="OBJECT")


def disconnect(eb):
    eb["Hand.L"].use_connect = False
    eb["Hand.L"].head = eb["Forearm.L"].tail + eb["Forearm.L"].z_axis * 0.02


def nla():
    rig.keyframe_insert('pose.bones["Spine"].rotation_quaternion', frame=1)
    ad = rig.animation_data
    act = ad.action
    strip = ad.nla_tracks.new().strips.new("held", 1, act)
    strip.action_slot = ad.action_slot
    ad.action = None


def parent_anim():
    mover = bpy.data.objects.new("Mover", None)
    bpy.context.scene.collection.objects.link(mover)
    mover.keyframe_insert("location", frame=1)
    mover.location.x = 0.3
    mover.keyframe_insert("location", frame=33)
    rig.parent = mover


MUTATIONS = {
    "nonuniform_scale": lambda: setattr(rig, "scale", (1.0, 1.2, 1.0)),
    "object_anim": lambda: rig.keyframe_insert("location", frame=1),
    "ancestor_action": lambda: rig.keyframe_insert('pose.bones["Spine"].rotation_quaternion', frame=1),
    "nla": nla,
    "copy_rotation": lambda: pb["Forearm.L"].constraints.new("COPY_ROTATION"),
    "ik_chain": lambda: setattr(pb["Hand.L"].constraints.new("IK"), "chain_count", 2),
    "parent_driver": lambda: rig.driver_add('pose.bones["Spine"].rotation_quaternion', 1),
    "chain_scale": lambda: setattr(pb["UpperArm.L"], "scale", (1.1, 1.1, 1.1)),
    "ancestor_scale": lambda: setattr(pb["Spine"], "scale", (1.0, 1.05, 1.0)),
    "euler_mode": lambda: setattr(pb["Forearm.L"], "rotation_mode", "XYZ"),
    "no_inherit": lambda: setattr(rig.data.bones["Forearm.L"], "use_inherit_rotation", False),
    "disconnected": lambda: edit(disconnect),
    "parent_object_anim": parent_anim,
}
MUTATIONS[name]()
bpy.context.view_layer.update()
print("MUTATED", name)
