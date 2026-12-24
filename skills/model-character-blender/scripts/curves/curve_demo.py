"""A small, asymmetric UV patch with a shape key and an independent armature."""
import bpy
import math


def build():
    if bpy.data.filepath:
        raise RuntimeError("The demo only runs in an unsaved factory startup")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    link = bpy.context.scene.collection.objects.link
    nx, ny = 9, 6
    uv = [(i/nx, j/ny) for j in range(ny+1) for i in range(nx+1)]
    v = [(.075*(u-.5), .032*(w-.5), -.002*(2*u-1)**2) for u,w in uv]
    faces = []
    for j in range(ny):
        for i in range(nx):
            a = j*(nx+1)+i
            faces.extend([(a,a+1,a+nx+2), (a,a+nx+2,a+nx+1)])
    mesh = bpy.data.meshes.new("Test patch")
    mesh.from_pydata(v, [], faces)
    mesh.update()
    skin = bpy.data.objects.new("Skin", mesh)
    link(skin)
    # The active map intentionally differs from the one used for binding.
    for name in ("Colour", "Roots"):
        mesh.uv_layers.new(name=name)
        for loop in mesh.loops:
            u,w = uv[loop.vertex_index]
            mesh.attributes[name].data[loop.index].vector = (1.-u,w) if name == "Colour" else (u,w)
    mesh.uv_layers.active_index = 0
    mesh.materials.append(bpy.data.materials.new("Patch clay"))
    skin.shape_key_add(name="Basis")
    key = skin.shape_key_add(name="Smile")
    for p,(u,w) in zip(key.data,uv):
        p.co.y += .0007+.004*(2*u-1)**2
        p.co.z += .0014*(w-.3)+.00035*math.sin(2*math.pi*u)

    arm = bpy.data.armatures.new("Driver")
    rig = bpy.data.objects.new("Patch rig", arm)
    link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = arm.edit_bones.new("Flex")
    bone.head, bone.tail = (0.,-.021,0.), (0.,.018,0.)
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.pose.bones["Flex"].rotation_mode = "XYZ"
    vg = skin.vertex_groups.new(name="Flex")
    for i,(u,w) in enumerate(uv):
        vg.add([i], .2+.8*w, "REPLACE")
    skin.modifiers.new("Bend", "ARMATURE").object = rig
    # Deliberately test nonzero object-space origins.
    skin.location = rig.location = (.017,-.013,.054)
    bpy.context.view_layer.objects.active = skin
    rig.select_set(False)
    skin.select_set(True)
    bpy.context.view_layer.update()
