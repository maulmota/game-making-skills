"""Build a small, original arm-and-sleeve bind fixture. Blender 5.3, no inputs.

    blender --background --factory-startup --disable-autoexec --python-exit-code 17 \
        --python make_fixture.py -- OUT.blend

World geometry (metres): a torso shell and a separate A-pose arm shell 6 mm
from its side form one donor, weighted analytically along the arm. Every object
has a nontrivial transform: the rig is rotated and scaled, the donor is parented
with a parent inverse and non-uniform scale, the sleeve is mirrored and skewed
by rotation with non-uniform scale. Extra objects feed the negative tests.
"""
import math
import sys

TOP = (0.201, 0.0, 1.47)
TILT = math.radians(10.0)
DIR = (math.sin(TILT), 0.0, -math.cos(TILT))
UPPER, FORE, HAND = 0.30, 0.26, 0.18
ELBOW, WRIST, END = UPPER, UPPER + FORE, UPPER + FORE + HAND


def clamp(x):
    return min(1.0, max(0.0, x))


def arm_radius(s):
    if s <= ELBOW:
        return 0.045 - 0.005 * s / ELBOW
    if s <= WRIST:
        return 0.040 - 0.007 * (s - ELBOW) / FORE
    if s <= END - 0.04:
        return 0.033 - 0.003 * clamp((s - WRIST) / 0.04)
    return 0.030 - 0.010 * (s - (END - 0.04)) / 0.04


def analytic(s):
    """Reference deform weights of the arm shell at arm length s."""
    sp = 0.5 * clamp(1.0 - s / 0.06)
    f = clamp((s - (ELBOW - 0.04)) / 0.08)
    g = clamp((s - (WRIST - 0.03)) / 0.06)
    w = {"upperarm.L": 1.0 - f, "forearm.L": f * (1.0 - g), "hand.L": f * g}
    w = {k: v * (1.0 - sp) for k, v in w.items()}
    w["spine"] = sp
    return {k: v for k, v in w.items() if v > 1e-6}


def arm_point(s):
    return tuple(t + s * d for t, d in zip(TOP, DIR))


if __name__ == "__main__":
    import bpy
    from mathutils import Euler, Matrix, Vector

    out = sys.argv[sys.argv.index("--") + 1]
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob)
    scene = bpy.context.scene
    col = scene.collection
    axis = Vector(DIR)
    U = axis.cross(Vector((0, 1, 0))).normalized()
    V = axis.cross(U).normalized()

    def tube(center, radius, svals, seg, phase=0.0, caps=False):
        """Rings around center(s); faces wound so normals point away from the axis."""
        verts, faces, params = [], [], []
        for s in svals:
            c, (u, v) = center(s)
            for j in range(seg):
                a = phase + 2 * math.pi * j / seg
                verts.append(c + radius(s) * (math.cos(a) * u + math.sin(a) * v))
                params.append(s)
        for i in range(len(svals) - 1):
            for j in range(seg):
                faces.append([i * seg + j, i * seg + (j + 1) % seg, (i + 1) * seg + (j + 1) % seg, (i + 1) * seg + j])
        refs = [None] * len(faces)
        along = center(svals[-1])[0] - center(svals[0])[0]
        if caps:
            for end, ring, sign in ((svals[0], 0, -1), (svals[-1], len(svals) - 1, 1)):
                verts.append(center(end)[0])
                params.append(end)
                cidx = len(verts) - 1
                for j in range(seg):
                    faces.append([cidx, ring * seg + j, ring * seg + (j + 1) % seg])
                    refs.append(sign * along)
        fixed = []
        for f, ref in zip(faces, refs):
            p = [verts[i] for i in f]
            n = (p[1] - p[0]).cross(p[2] - p[0])
            if ref is None:
                ref = sum(p, Vector()) / len(p) - center(params[f[0]])[0]
            fixed.append(f if n.dot(ref) > 0 else list(reversed(f)))
        return verts, fixed, params

    def arm_center(s):
        return Vector(arm_point(s)), (U, V)

    def torso_center(z):
        return Vector((0, 0, z)), (Vector((1, 0, 0)), Vector((0, 1, 0)))

    def mesh_object(name, verts, faces, matrix):
        """Create name with world-space verts/faces, stored under object matrix."""
        inv = matrix.inverted()
        mirror = matrix.to_3x3().determinant() < 0
        me = bpy.data.meshes.new(name)
        me.from_pydata([inv @ v for v in verts], [], [list(reversed(f)) if mirror else f for f in faces])
        me.update()
        ob = bpy.data.objects.new(name, me)
        col.objects.link(ob)
        ob.matrix_world = matrix
        return ob

    def mat(loc, rot_deg, scale):
        return Matrix.LocRotScale(Vector(loc), Euler([math.radians(r) for r in rot_deg]), Vector(scale))

    # Rig: rotated, uniformly scaled, offset.
    arm_data = bpy.data.armatures.new("RigData")
    rig = bpy.data.objects.new("Rig", arm_data)
    col.objects.link(rig)
    rig.matrix_world = mat((0.3, -0.2, 0.1), (0, 0, 20), (1.25, 1.25, 1.25))
    bpy.context.view_layer.update()
    rinv = rig.matrix_world.inverted()
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm_data.edit_bones

    def bone(name, head, tail, parent=None, deform=True, connect=False):
        b = eb.new(name)
        b.head, b.tail = rinv @ Vector(head), rinv @ Vector(tail)
        b.parent, b.use_connect, b.use_deform = parent, connect, deform
        return b

    spine = bone("spine", (0, 0, 0.95), (0, 0, 1.50))
    ua = bone("upperarm.L", arm_point(0), arm_point(ELBOW), spine)
    fa = bone("forearm.L", arm_point(ELBOW), arm_point(WRIST), ua, connect=True)
    bone("hand.L", arm_point(WRIST), arm_point(END), fa, connect=True)
    bone("ctrl_ik", arm_point(WRIST), tuple(Vector(arm_point(WRIST)) + Vector((0.1, -0.15, 0))), deform=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Donor: torso + arm shells in one mesh.
    zs = [0.95 + 0.02 * i for i in range(31)]
    tv, tf, _ = tube(torso_center, lambda z: 0.15, zs, 32, caps=True)
    ss = [0.0 + 0.015 * i for i in range(int(END / 0.015) + 1)] + [END]
    av, af, ap = tube(arm_center, arm_radius, ss, 24, caps=True)
    n0 = len(tv)
    M_d = mat((0.05, 0.1, -0.02), (10, 0, 25), (1.1, 0.9, 1.05))
    donor = mesh_object("Body", tv + av, tf + [[i + n0 for i in f] for f in af], M_d)
    donor.parent = rig
    donor.matrix_parent_inverse = rig.matrix_world.inverted()
    donor.matrix_basis = M_d
    groups = {n: donor.vertex_groups.new(name=n) for n in
              ("spine", "upperarm.L", "forearm.L", "hand.L", "ctrl_ik", "arm_zone", "torso_zone", "paint_mask")}
    for i in range(n0):
        groups["spine"].add([i], 1.0, "REPLACE")
        groups["torso_zone"].add([i], 1.0, "REPLACE")
    for k, s in enumerate(ap):
        i = n0 + k
        for b, w in analytic(s).items():
            groups[b].add([i], w, "REPLACE")
        groups["arm_zone"].add([i], 1.0, "REPLACE")
        groups["ctrl_ik"].add([i], 0.7, "REPLACE")  # matches a non-deform bone: must be ignored
        if k % 3 == 0:
            groups["paint_mask"].add([i], 0.25, "REPLACE")
    mod = donor.modifiers.new("Armature", "ARMATURE")
    mod.object = rig

    # Target sleeve: different resolution and phase, 4 mm off the arm, mirrored transform.
    sl = [0.015 + 0.01 * i for i in range(55)]
    M_t = mat((-0.1, 0.05, 0.03), (0, 15, -30), (-1.0, 1.2, 0.95))

    def sleeve(name, bulge=0.0, flip=False, matrix=M_t):
        rad = (lambda s: arm_radius(s) + 0.004 + (bulge if 0.2 <= s <= 0.25 else 0.0))
        v, f, p = tube(arm_center, rad, sl, 18, phase=math.radians(7))
        if flip:
            f = [list(reversed(x)) for x in f]
        ob = mesh_object(name, v, f, matrix)
        cuff, upper, pin = (ob.vertex_groups.new(name=n) for n in ("cuff", "upper_sleeve", "pin_cloth"))
        for i, s in enumerate(p):
            (cuff if s >= 0.50 else upper).add([i], 1.0, "REPLACE")
            if (i // 18) % 2 == 0:
                pin.add([i], round(0.1 + 0.8 * s / 0.55, 4), "REPLACE")
        return ob

    sleeve_ob = sleeve("Sleeve")
    sub = sleeve_ob.modifiers.new("Subdivision", "SUBSURF")
    sub.levels = 1
    sleeve("Sleeve_flipped", flip=True)
    sleeve("Sleeve_loose", bulge=0.03)
    bound = sleeve("Sleeve_bound")
    g = bound.vertex_groups.new(name="forearm.L")
    g.add(list(range(len(bound.data.vertices))), 1.0, "REPLACE")

    # A separate cuff band, parented to the rig object with an identity parent inverse.
    cv, cf, _ = tube(arm_center, lambda s: arm_radius(s) + 0.003, [0.50 + 0.005 * i for i in range(12)], 32)
    M_c = mat((0.0, 0.0, 0.0), (5, -8, 40), (1.0, 1.0, 1.0))
    band = mesh_object("Cuff_band", cv, cf, M_c)
    band.parent = rig
    band.matrix_world = M_c

    env = bpy.data.objects.new("Body_envelope", donor.data)
    col.objects.link(env)
    env.matrix_world = M_d
    em = env.modifiers.new("Armature", "ARMATURE")
    em.object, em.use_bone_envelopes = rig, True
    loose = bpy.data.objects.new("Body_unrigged", donor.data)
    col.objects.link(loose)
    loose.matrix_world = M_d
    empty = bpy.data.objects.new("Marker", None)
    col.objects.link(empty)

    # A small action, so verify can also walk real animated frames.
    rig.animation_data_create()
    act = bpy.data.actions.new("ArmSwing")
    rig.animation_data.action = act
    for name in ("upperarm.L", "forearm.L", "hand.L"):
        rig.pose.bones[name].rotation_mode = "XYZ"
    for f, (a, b, c) in ((1, (0, 0, 0)), (12, (25, 40, 20)), (24, (-15, 70, -25))):
        for name, ang in zip(("upperarm.L", "forearm.L", "hand.L"), (a, b, c)):
            pb = rig.pose.bones[name]
            pb.rotation_euler = (math.radians(ang), 0, 0)
            pb.keyframe_insert("rotation_euler", frame=f)
    for name in ("upperarm.L", "forearm.L", "hand.L"):
        rig.pose.bones[name].rotation_euler = (0, 0, 0)
    scene.frame_set(1)
    bpy.ops.wm.save_as_mainfile(filepath=out)
    print("fixture:", out, {o.name: len(o.data.vertices) for o in bpy.data.objects if o.type == "MESH"})
