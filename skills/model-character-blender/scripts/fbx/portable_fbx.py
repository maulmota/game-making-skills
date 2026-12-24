"""Portable neutral skeletal-mesh FBX: export one armature and the meshes it deforms, then verify in a fresh process.

    blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P portable_fbx.py -- \
        export SOURCE.blend --armature RIG --out NEW_DIR [--mesh NAME ...] [options]
    blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P portable_fbx.py -- verify NEW_DIR

Start Blender with no file: this script opens the source itself, changes it only in memory and never
saves it. See README.md for the contract, the unsupported cases and the report fields.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import math
from pathlib import Path
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import bpy  # noqa: E402
from mathutils import Matrix, Quaternion, Vector  # noqa: E402
import numpy as np  # noqa: E402

import portable_core as core  # noqa: E402
from portable_core import need, PortableError  # noqa: E402

FBX_NAME = "character.fbx"
REFERENCE = "reference.npz"
MANIFEST = "export.json"
VERIFY = "verify.json"
EXPECTED_AXES = ((1, 1), (2, 1), (0, 1))  # FBX Up=+Y, Front=+Z, Coord=+X for axis_up 'Y', axis_forward '-Z'
PROBE_AXIS = (1.0, 0.3, 0.6)
PROBE_DEGREES = 25.0
PROBE_KEY_VALUE = 0.5
MAX_PROBE_BONES = 3

EXPORT_SETTINGS = dict(
    use_selection=True, use_visible=False, use_active_collection=False, object_types={"ARMATURE", "MESH"},
    axis_forward="-Z", axis_up="Y", global_scale=1.0, apply_unit_scale=True,
    apply_scale_options="FBX_SCALE_UNITS", use_space_transform=True, bake_space_transform=False,
    use_mesh_modifiers=False, use_mesh_modifiers_render=False, mesh_smooth_type="FACE", use_subsurf=False,
    use_mesh_edges=False, use_tspace=False, use_triangles=False, use_custom_props=False, colors_type="NONE",
    prioritize_active_color=False, add_leaf_bones=False, primary_bone_axis="Y", secondary_bone_axis="X",
    use_armature_deform_only=False, armature_nodetype="NULL", bake_anim=False, path_mode="STRIP",
    embed_textures=False, batch_mode="OFF", use_metadata=True)

IMPORT_SETTINGS = dict(
    use_manual_orientation=False, global_scale=1.0, bake_space_transform=False, use_custom_normals=True,
    colors_type="NONE", use_image_search=False, use_alpha_decals=False, decal_offset=0.0, use_anim=False,
    use_subsurf=False, use_custom_props=False, ignore_leaf_bones=False, force_connect_children=False,
    automatic_bone_orientation=False, primary_bone_axis="Y", secondary_bone_axis="X", use_prepost_rot=True)

DECLARED = dict(
    exported=["one armature as an FBX Null with LimbNode bones (rest pose, all bones, no leaf bones)",
              "stored (pre-modifier) mesh cages skinned by one vertex-group Armature modifier",
              "bone vertex weights > 0 on deforming bones", "relative shape keys as Basis-relative blend shapes",
              "UV layers", "named material slots and face material indices (plain base colour only)",
              "object transforms, -Z forward / Y up, FBX_SCALE_UNITS"],
    not_exported=["animation, actions, NLA, drivers and their combination rules", "constraints and IK",
                  "B-bone curvature (rejected for deforming bones)", "non-Armature modifiers (rejected unless "
                  "--allow-dropped-modifiers)", "textures, image paths and node graphs", "colour attributes",
                  "vertex groups that are not bone names", "shape-key slider ranges and mute state",
                  "bone tails, roll-free lengths, connect, deform and inheritance flags (FBX infers lengths)",
                  "custom properties, hair curves, empties and bone-parented rigid parts"],
    not_verified=["normals and smoothing", "engine import (Unreal, Unity, Godot...)", "rendered appearance",
                  "deformation quality, intersections and range of motion"])


# ----------------------------------------------------------------------------- small Blender helpers

def field(seq, prop, width, dtype):
    out = np.empty(len(seq) * width, dtype)
    if out.size:
        seq.foreach_get(prop, out)
    return out.reshape(-1, width) if width > 1 else out


def key_points(block):
    return block.points if hasattr(block, "points") else block.data


def key_co(block):
    return field(key_points(block), "co", 3, np.float32)


def mat(m):
    return np.array([list(r) for r in m], np.float64)


def to_world(co, matrix, mpu):
    m = mat(matrix)
    return (np.asarray(co, np.float64) @ m[:3, :3].T + m[:3, 3]) * mpu


def unit_axes(m4):
    m = mat(m4)[:3, :3]
    s = np.linalg.norm(m, axis=0)
    need(np.isfinite(s).all() and (s > 0).all(), "Singular or non-finite joint orientation")
    return (m / s).tolist()


def neutral_keys(ob):
    """Return observed reference and live slider values before any probe writes."""
    key = ob.data.shape_keys
    if not key:
        return None, []
    ref = key.reference_key
    need(key.use_relative and ref, ob.name + ": expected a relative shape stack")
    live = {k.name: k.value for k in key.key_blocks if k != ref}
    failures = [f"{ob.name}: imported shape key {n} is nonzero ({v:.9g})" for n, v in live.items() if v != 0.0]
    return dict(reference=ref.name, reference_value=ref.value, live=live), failures


def clean(value):
    """JSON-safe copy: NumPy scalars to Python, non-finite floats to strings."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (np.integer, np.bool_)):
        return value.item()
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else str(float(value))
    return value


def note(*args):
    print("[portable_fbx]", *args, flush=True)


def uv_arrays(me):
    names, arrays = [], []
    for layer in me.uv_layers:
        attr = me.attributes.get(layer.name)
        need(attr is not None and attr.domain == "CORNER" and attr.data_type == "FLOAT2",
             f"Unreadable UV layer {layer.name} on {me.name}")
        names.append(layer.name)
        arrays.append(field(attr.data, "vector", 2, np.float32).astype(np.float64))
    return names, arrays


def weight_triples(ob, bone_index):
    groups = {g.index: bone_index[g.name] for g in ob.vertex_groups if g.name in bone_index}
    v, b, w = [], [], []
    for vert in ob.data.vertices:
        for g in vert.groups:
            if g.group in groups and g.weight > 0:
                v.append(vert.index)
                b.append(groups[g.group])
                w.append(g.weight)
    return core.weight_table(v, b, w)


def is_sheared(m4, rel=1e-6):
    m = mat(m4)[:3, :3]
    g = m.T @ m
    scale = max(float(np.abs(np.diag(g)).max()), 1e-30)
    return float(np.abs(g - np.diag(np.diag(g))).max()) > rel * scale


def mesh_record(ob, bone_index, mpu, key_names=None):
    """Arrays shared by the export reference and the import check. World metres."""
    me = ob.data
    co = field(me.vertices, "co", 3, np.float32)
    uv_names, uvs = uv_arrays(me)
    v, b, w = weight_triples(ob, bone_index)
    keys, names = [], []
    if me.shape_keys:
        blocks = me.shape_keys.key_blocks
        base = key_co(me.shape_keys.reference_key).astype(np.float64)
        lin = mat(ob.matrix_world)[:3, :3] * mpu
        for k in blocks:
            if k == me.shape_keys.reference_key:
                continue
            names.append(k.name)
            keys.append((key_co(k).astype(np.float64) - base) @ lin.T)
    if key_names is not None:
        need(names == list(key_names), f"Shape key order differs on {ob.name}")
    return dict(co=to_world(co, ob.matrix_world, mpu), corners=field(me.loops, "vertex_index", 1, np.int32),
                face_sizes=field(me.polygons, "loop_total", 1, np.int32), edges=field(me.edges, "vertices", 2, np.int32),
                material=field(me.polygons, "material_index", 1, np.int32), uv_names=uv_names, uv=uvs,
                w_vertex=v, w_bone=b, w_value=w, key_names=names, keys=keys, probes={})


def evaluated_world(obs, mpu):
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    out = {}
    for ob in obs:
        ev = ob.evaluated_get(dg)
        co = field(ev.data.vertices, "co", 3, np.float32)
        need(len(co) == len(ob.data.vertices), "Evaluated vertex count differs on " + ob.name)
        out[ob.name] = to_world(co, ev.matrix_world, mpu)
    return out


def probe_rotation():
    return Quaternion(Vector(PROBE_AXIS).normalized(), math.radians(PROBE_DEGREES))


def apply_probe(rig, obs, probe, bones, key_values, rotation=None):
    q = (rotation or probe_rotation()).to_matrix().to_4x4()
    for pb in rig.pose.bones:
        pb.matrix_basis = q if (probe in ("bones", "combined") and pb.name in bones) else Matrix.Identity(4)
    for ob in obs:
        key = ob.data.shape_keys
        if not key:
            continue
        for k in key.key_blocks:
            if k != key.reference_key:
                k.value = key_values.get(ob.name, {}).get(k.name, 0.0) if probe in ("morphs", "combined") else 0.0


def joints_world(rig, mpu):
    out = {}
    for b in rig.data.bones:
        m = mat(rig.matrix_world) @ mat(b.matrix_local)
        out[b.name] = dict(parent=b.parent.name if b.parent else None,
                           head=(m[:3, 3] * mpu).tolist(), axes=unit_axes(m),
                           length_mm=float(np.linalg.norm(m[:3, 1]) * b.length * mpu * 1000))
    return out


def fbx_addon_version():
    import addon_utils
    for mod in addon_utils.modules():
        if mod.__name__ == "io_scene_fbx":
            return list(mod.bl_info.get("version", ()))
    return None


# ----------------------------------------------------------------------------- FBX binary inspection

def inspect_fbx(path, manifest, needles, reference):
    """Read the FBX records directly, independently of the Blender importer."""
    from io_scene_fbx import parse_fbx
    from io_scene_fbx.fbx_utils import RIGHT_HAND_AXES
    root, version = parse_fbx.parse(str(path))

    def kids(node, kind):
        return [e for e in node.elems if e.id == kind]

    def one(node, kind):
        k = kids(node, kind)
        need(len(k) == 1, f"Expected one FBX {kind.decode()} record, got {len(k)}")
        return k[0]

    def label(e):
        return bytes(e.props[1]).split(b"\x00\x01")[0].decode("utf-8")

    def array(e, kind):
        k = kids(e, kind)
        return np.asarray(k[0].props[0]) if k else np.zeros(0)

    props = one(one(root, b"GlobalSettings"), b"Properties70")
    system = {bytes(p.props[0]).decode(): p.props[-1] for p in props.elems if p.id == b"P"}
    axes = tuple((int(system[a + "Axis"]), int(system[a + "AxisSign"])) for a in ("Up", "Front", "Coord"))
    need(axes == EXPECTED_AXES == tuple(RIGHT_HAND_AXES[("Y", "-Z")]), f"Unexpected FBX axes {axes}")
    unit = float(system["UnitScaleFactor"])
    mpu = manifest["metres_per_unit"]
    need(math.isclose(unit, 100.0 * mpu, rel_tol=1e-9), f"UnitScaleFactor {unit} != {100 * mpu}")
    objects = one(root, b"Objects").elems
    need(not any(bytes(o.id).startswith(b"Animation") for o in objects), "Animation records present")
    need(not any(o.id in (b"Texture", b"Video") for o in objects), "Texture or image records present")
    models = [o for o in objects if o.id == b"Model"]
    kinds = {}
    for o in models:
        kinds.setdefault(bytes(o.props[2]).decode(), []).append(label(o))
    joints = manifest["joints"]["names"]
    meshes = [m["name"] for m in manifest["meshes"]]
    need(sorted(kinds.get("LimbNode", [])) == sorted(joints), "FBX bone set differs")
    need(kinds.get("Null", []) == [manifest["armature"]], "FBX armature node differs")
    need(sorted(kinds.get("Mesh", [])) == sorted(meshes), "FBX mesh set differs")
    need(set(kinds) <= {"LimbNode", "Null", "Mesh"}, "Unexpected FBX model types " + str(sorted(kinds)))
    by_uuid = {o.props[0]: o for o in objects}
    model_of, bone_links, parents = {}, {}, {}
    for c in one(root, b"Connections").elems:
        if c.props[0] == b"OO" and c.props[1] in by_uuid and c.props[2] in by_uuid:
            child, parent = by_uuid[c.props[1]], by_uuid[c.props[2]]
            if child.id == b"Geometry" and bytes(child.props[2]) == b"Mesh" and parent.id == b"Model":
                model_of[label(parent)] = child
            if child.id == b"Model" and child.props[2] == b"LimbNode":
                if parent.id == b"Deformer" and parent.props[2] == b"Cluster":
                    need(parent.props[0] not in bone_links, "More than one bone on a cluster")
                    bone_links[parent.props[0]] = label(child)
                elif parent.id == b"Model":
                    need(label(child) not in parents, "More than one parent on a bone")
                    parents[label(child)] = None if parent.props[2] == b"Null" else label(parent)
    geometry = {}
    tol_bu = manifest["tolerance"]["mm"] / 1000.0 / mpu
    for m in manifest["meshes"]:
        g = model_of.get(m["name"])
        need(g is not None, "No FBX geometry for " + m["name"])
        pts = array(g, b"Vertices").reshape(-1, 3)
        poly = array(g, b"PolygonVertexIndex")
        need(len(pts) == m["topology"]["vertices"], "FBX control point count differs on " + m["name"])
        need(int(np.sum(poly < 0)) == m["topology"]["faces"], "FBX polygon count differs on " + m["name"])
        local = np.array([pts.min(axis=0), pts.max(axis=0)])
        err = float(np.abs(local - np.array(m["local_bounds_bu"])).max())
        need(err <= tol_bu, f"FBX raw bounds differ on {m['name']} by {err * mpu * 1000:.6g} mm")
        geometry[m["name"]] = dict(control_points=len(pts), polygons=int(np.sum(poly < 0)),
                                   raw_bounds_error_mm=err * mpu * 1000,
                                   uv_layers=len(kids(g, b"LayerElementUV")),
                                   material_layers=len(kids(g, b"LayerElementMaterial")))
        need(geometry[m["name"]]["uv_layers"] == len(m["uv_layers"]), "FBX UV layer count differs on " + m["name"])
    deformers = {}
    percents, full = [], []
    for o in objects:
        if o.id == b"Deformer":
            kind = bytes(o.props[2]).decode()
            deformers[kind] = deformers.get(kind, 0) + 1
            if kind == "BlendShapeChannel":
                percents.append(float(one(o, b"DeformPercent").props[0]))
                full.extend(np.asarray(one(o, b"FullWeights").props[0]).tolist())
    n_keys = sum(len(m["morphs"]) for m in manifest["meshes"])
    need(deformers.get("Skin", 0) == len(meshes), "FBX skin count differs")
    need(deformers.get("Cluster", 0) == len(meshes) * len(joints), "FBX cluster count differs")
    need(deformers.get("BlendShapeChannel", 0) == n_keys, "FBX blend-shape channel count differs")
    need(all(p == 0.0 for p in percents), "A blend shape is active in the bind pose")
    need(all(w == 100.0 for w in full), "Blender-only masked blend-shape weights present")
    poses = [o for o in objects if o.id == b"Pose" and bytes(o.props[2]) == b"BindPose"]
    # Multiple meshes repeat the same bone transforms. Check every copy before comparing to the source.
    bindings = {}
    for p in poses:
        for node in kids(p, b"PoseNode"):
            matrix = np.asarray(one(node, b"Matrix").props[0], np.float64)
            need(np.isfinite(matrix).all(), "Non-finite bind pose")
            model = by_uuid[one(node, b"Node").props[0]]
            if model.props[2] == b"LimbNode":
                bindings.setdefault(label(model), []).append(matrix)
    raw = {}
    for n in joints:
        copies = bindings.get(n, [])
        need(len(copies) == len(meshes) and all(np.array_equal(m, copies[0]) for m in copies),
             "Missing or conflicting bind poses on " + n)
        raw[n] = core.bind_joint(parents[n], copies[0], mpu)
    for uid, n in bone_links.items():
        tx = array(by_uuid[uid], b"TransformLink")
        need(np.array_equal(tx, bindings[n][0]), "Skin cluster differs from bind pose on " + n)
    need(sorted(bone_links.values()) == sorted(joints * len(meshes)), "Incomplete skin cluster links")
    joint_metrics, errors = core.compare_joints(reference, raw, manifest["tolerance"])
    need(not errors, "FBX bind data differs: " + " | ".join(errors[:6]))
    joint_metrics.pop("errors")
    strings = core.collect_strings(root)
    leaks = core.private_hits(strings, needles) + core.absolute_paths(strings)
    need(not leaks, "FBX contains absolute or private paths: " + str(sorted(set(leaks))[:4]))
    return dict(fbx_version=version, axes=dict(up=axes[0], front=axes[1], coord=axes[2]), unit_scale_factor=unit,
                models={k: len(v) for k, v in kinds.items()}, deformers=deformers, bind_poses=len(poses),
                bind_joints=joint_metrics,
                geometry=geometry, animation_records=0, texture_records=0, strings_scanned=len(strings))


# ----------------------------------------------------------------------------- export

def select_meshes(scene, rig, requested):
    deformed = [o for o in scene.objects if o.type == "MESH"
                and any(m.type == "ARMATURE" and m.object == rig for m in o.modifiers)]
    if requested:
        need(len(set(requested)) == len(requested), "Repeated --mesh name")
        chosen = []
        for n in requested:
            o = scene.objects.get(n)
            need(o is not None and o.type == "MESH", "No mesh object named " + n + " in the active scene")
            need(o in deformed, f"{n} has no Armature modifier targeting {rig.name}")
            chosen.append(o)
    else:
        chosen = deformed
    need(chosen, "No mesh in the active scene is deformed by " + rig.name)
    skipped = sorted(o.name for o in scene.objects if o.type == "MESH" and o.parent == rig
                     and o.parent_type == "BONE" and o not in deformed)
    return sorted(chosen, key=lambda o: o.name), sorted(o.name for o in deformed if o not in chosen), skipped


def check_rig(rig, problems):
    need(rig.type == "ARMATURE" and len(rig.data.bones) > 0, rig.name + " is not an armature with bones")
    m = rig.matrix_world
    s = np.linalg.norm(mat(m)[:3, :3], axis=0)
    if m.to_3x3().determinant() <= 0 or is_sheared(m) or float(s.max() - s.min()) > 1e-6 * float(s.max()):
        problems.append("Armature object needs a positive uniform scale without shear")
    for b in rig.data.bones:
        if "::" in b.name or "\x00" in b.name:
            problems.append("Bone name not portable: " + b.name)
        if b.use_deform and b.bbone_segments > 1:
            problems.append(f"Deforming B-bone {b.name} has {b.bbone_segments} segments")


def check_mesh(ob, rig, deform, nondeform, args, problems, warn):
    name, me = ob.name, ob.data
    if "::" in name or "\x00" in name:
        problems.append("Object name not portable: " + name)
    users = [o.name for o in bpy.context.scene.objects if o.type == "MESH" and o.data == me]
    if len(users) > 1:
        problems.append(f"{name} shares mesh data with {users}")
    arms = [m for m in ob.modifiers if m.type == "ARMATURE"]
    if len(arms) != 1:
        problems.append(f"{name} needs exactly one Armature modifier, has {len(arms)}")
    else:
        a = arms[0]
        if not (a.object == rig and a.use_vertex_groups and not a.use_bone_envelopes and not a.vertex_group
                and not a.use_deform_preserve_volume and not a.use_multi_modifier and a.show_viewport):
            problems.append(f"{name}: Armature modifier must target {rig.name}, use vertex groups only, be "
                            "enabled, with no envelopes, mask, preserve volume or multi-modifier")
    dropped = [[m.name, m.type] for m in ob.modifiers if m.type != "ARMATURE"]
    if dropped and not args.allow_dropped_modifiers:
        problems.append(f"{name} has non-Armature modifiers {dropped}; FBX gets the stored cage. "
                        "Pass --allow-dropped-modifiers to accept that")
    p, chain = ob.parent, []
    while p is not None:
        chain.append(p)
        p = p.parent
    if ob.parent == rig and ob.parent_type != "OBJECT":
        problems.append(f"{name} has {ob.parent_type} parenting to the rig; use Object parenting or none")
    if rig in chain[1:]:
        problems.append(f"{name} follows the rig through an intermediate parent")
    if ob.matrix_world.to_3x3().determinant() <= 0 or is_sheared(ob.matrix_world):
        problems.append(f"{name} has a mirrored, singular or sheared world transform")
    if not len(me.polygons):
        problems.append(f"{name} has no faces")
    co = field(me.vertices, "co", 3, np.float32)
    if not np.isfinite(co).all():
        problems.append(f"{name} has non-finite vertex positions")
    stats = core.topology_stats(field(me.polygons, "loop_total", 1, np.int32), field(me.loops, "vertex_index", 1, np.int32),
                                field(me.edges, "vertices", 2, np.int32), len(me.vertices))
    if stats["loose_edges"]:
        problems.append(f"{name} has {stats['loose_edges']} loose edges")
    slots = [s.material for s in ob.material_slots]
    if any(s is None for s in slots):
        problems.append(f"{name} has an empty material slot")
    if len({s.name for s in slots if s}) != len([s for s in slots if s]):
        problems.append(f"{name} uses one material in several slots")
    mi = field(me.polygons, "material_index", 1, np.int32)
    if len(mi) and int(mi.max()) >= max(len(slots), 1):
        problems.append(f"{name} has face material indices beyond its slots")
    for g in ob.vertex_groups:
        if g.name in nondeform and not args.drop_nondeform_weights:
            if any(x.group == g.index and x.weight > 0 for v in me.vertices for x in v.groups):
                problems.append(f"{name} has weights on non-deforming bone {g.name}; FBX would deform with them. "
                                "Pass --drop-nondeform-weights to drop them in memory")
    key = me.shape_keys
    if key:
        if not key.use_relative:
            problems.append(f"{name} uses absolute shape keys")
        elif not np.array_equal(co, key_co(key.reference_key)):
            problems.append(f"{name}: stored mesh differs from its reference shape key")
        for k in key.key_blocks:
            if k != key.reference_key and k.mute:
                problems.append(f"{name}: muted shape key {k.name}")
            if k.vertex_group and k.vertex_group not in ob.vertex_groups:
                warn.append(f"{name}: shape key {k.name} names missing mask group {k.vertex_group}")
    return stats, dropped


def neutralize(scene, rig, obs):
    """Disposable-process only: clear motion, mute constraints, rest pose, zero keys, disable other modifiers."""
    muted, sliders = [], {}
    for idb in [rig, rig.data] + obs + [o.data.shape_keys for o in obs if o.data.shape_keys]:
        if idb.animation_data:
            idb.animation_data_clear()
    for pb in rig.pose.bones:
        for c in pb.constraints:
            if not c.mute:
                muted.append(f"{pb.name}/{c.name}")
            c.mute = True
        pb.matrix_basis = Matrix.Identity(4)
    rig.data.pose_position = "POSE"
    for ob in obs:
        ob.show_only_shape_key = False
        for m in ob.modifiers:
            if m.type != "ARMATURE":
                m.show_viewport = m.show_render = False
        key = ob.data.shape_keys
        if key:
            for k in key.key_blocks:
                if k != key.reference_key:
                    sliders[(ob.name, k.name)] = [k.slider_min, k.slider_max]
                    k.slider_min, k.slider_max = min(k.slider_min, 0.0), max(k.slider_max, 1.0)
                    k.value = 0.0
    bpy.context.view_layer.update()
    gap = max(float(np.abs(mat(pb.matrix) - mat(pb.bone.matrix_local)).max()) for pb in rig.pose.bones)
    need(gap < 1e-5, f"Pose still differs from rest by {gap} after neutralizing")
    return muted, sliders


def bake_morphs(ob, sliders):
    """Make every key Basis-relative and unmasked, keeping its live delta. Returns per-key notes."""
    key = ob.data.shape_keys
    if not key:
        return []
    ref = key.reference_key
    snap = {k.name: key_co(k).astype(np.float64) for k in key.key_blocks}
    groups = {g.name: g.index for g in ob.vertex_groups}
    notes = []
    for k in key.key_blocks:
        if k == ref:
            continue
        info = dict(name=k.name, slider=sliders[(ob.name, k.name)], rebased_from=None, baked_mask=None)
        rel = k.relative_key
        delta = snap[k.name] - snap[rel.name]
        if k.vertex_group and k.vertex_group in groups:
            w = np.zeros(len(ob.data.vertices))
            gi = groups[k.vertex_group]
            for v in ob.data.vertices:
                for g in v.groups:
                    if g.group == gi:
                        w[v.index] = g.weight
            delta *= w[:, None]
            info["baked_mask"] = k.vertex_group
        if rel != ref:
            info["rebased_from"] = rel.name
        if info["baked_mask"] or info["rebased_from"]:
            key_points(k).foreach_set("co", (snap[ref.name] + delta).astype(np.float32).ravel())
        k.relative_key, k.vertex_group = ref, ""
        notes.append(info)
    ob.data.update()
    return notes


def strip_textures(obs):
    """Disposable-process only: leave each exported material a plain Principled swatch with no image links."""
    out = {}
    for ob in obs:
        for s in ob.material_slots:
            m = s.material
            if m.name in out:
                continue
            images = 0
            if m.node_tree:
                images = sum(n.type == "TEX_IMAGE" for n in m.node_tree.nodes)
                m.node_tree.nodes.clear()
                bsdf = m.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
                outp = m.node_tree.nodes.new("ShaderNodeOutputMaterial")
                m.node_tree.links.new(bsdf.outputs[0], outp.inputs["Surface"])
                bsdf.inputs["Base Color"].default_value = m.diffuse_color
            out[m.name] = dict(image_nodes_not_exported=images, base_color_linear=list(m.diffuse_color))
    return out


def choose_probe_bones(rig, records, joint_names, requested):
    deform = {b.name for b in rig.data.bones if b.use_deform}
    if requested:
        for n in requested:
            need(n in deform, "--probe-bone must name a deforming bone: " + n)
        return list(dict.fromkeys(requested))
    counts = {n: 0 for n in joint_names}
    for r in records.values():
        for i in np.unique(r["w_bone"]):
            counts[joint_names[int(i)]] += int(np.sum(r["w_bone"] == i))

    def plain(b):
        return all(c.use_inherit_rotation and not c.use_relative_parent for c in [b] + list(b.children_recursive))

    ranked = sorted((n for n in counts if counts[n] and n in deform and plain(rig.data.bones[n])),
                    key=lambda n: (rig.data.bones[n].parent is None, -counts[n], n))
    return ranked[:MAX_PROBE_BONES]


@contextmanager
def anonymous_header():
    """The stock writer stores bpy.data.filepath as ApplicationNativeFile. Hide it for this call only."""
    from io_scene_fbx import export_fbx_bin as writer
    from io_scene_fbx import fbx_utils_threading

    class Data:
        filepath = ""

        def __getattr__(self, k):
            return getattr(bpy.data, k)

    class Module:
        data = Data()

        def __getattr__(self, k):
            return getattr(bpy, k)

    original, threads = writer.fbx_header_elements, fbx_utils_threading._MULTITHREADING_ENABLED

    def header(*a, **k):
        saved = writer.bpy
        writer.bpy = Module()
        try:
            return original(*a, **k)
        finally:
            writer.bpy = saved

    writer.fbx_header_elements = header
    fbx_utils_threading._MULTITHREADING_ENABLED = False
    try:
        yield
    finally:
        writer.fbx_header_elements = original
        fbx_utils_threading._MULTITHREADING_ENABLED = threads


def tool_hashes():
    return {p.name: core.file_sha256(p) for p in (HERE / "portable_fbx.py", HERE / "portable_core.py")}


def export(args):
    source, out = args.source.resolve(), args.out.resolve()
    need(source.is_file() and source.suffix.lower() == ".blend", "Expected an existing .blend source")
    need(not out.exists(), "Destination already exists: choose a new folder")
    need(out.parent.is_dir(), "The destination's parent folder must exist")
    tol = dict(core.TOLERANCE, mm=args.tolerance_mm)
    source_sha = core.file_sha256(source)
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    need(bpy.data.filepath and Path(bpy.data.filepath).samefile(source), "Failed to open the source")
    active = bpy.context.view_layer.objects.active
    if active and active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    need(bpy.context.mode == "OBJECT", "Could not enter Object Mode in the disposable copy")
    scene = bpy.context.scene
    units = scene.unit_settings
    mpu = 1.0 if units.system == "NONE" else float(units.scale_length)
    need(math.isfinite(mpu) and mpu > 0, "Scene unit scale must be positive")
    rig = scene.objects.get(args.armature)
    need(rig is not None, "No object named " + args.armature + " in the active scene")
    problems, warn = [], []
    check_rig(rig, problems)
    obs, other_deformed, bone_children = select_meshes(scene, rig, args.mesh)
    joint_names = [b.name for b in rig.data.bones]
    deform = {b.name for b in rig.data.bones if b.use_deform}
    nondeform = set(joint_names) - deform
    checked = {ob.name: check_mesh(ob, rig, deform, nondeform, args, problems, warn) for ob in obs}
    need(not problems, "Unsupported source: " + " | ".join(problems))
    if bone_children:
        warn.append(f"Bone-parented meshes not exported: {bone_children}")
    if rig.constraints or rig.parent:
        warn.append("Armature object constraints or parent are frozen into its exported world transform")

    muted, sliders = neutralize(scene, rig, obs)
    if args.drop_nondeform_weights:
        for ob in obs:
            for g in [g for g in ob.vertex_groups if g.name in nondeform]:
                ob.vertex_groups.remove(g)
    bone_index = {n: i for i, n in enumerate(joint_names) if n in deform}
    records = {ob.name: mesh_record(ob, bone_index, mpu) for ob in obs}

    # Live probes on the original stack (before any morph baking): rest, bone rotations, key mix, both.
    probe_bones = choose_probe_bones(rig, records, joint_names, args.probe_bone)
    key_values = {}
    for ob in obs:
        key = ob.data.shape_keys
        if key:
            key_values[ob.name] = {k.name: PROBE_KEY_VALUE for k in key.key_blocks if k != key.reference_key}
    probes = ["neutral"] + (["bones"] if probe_bones else []) + (["morphs"] if key_values else []) + \
             (["combined"] if probe_bones and key_values else [])
    for probe in probes:
        apply_probe(rig, obs, probe, probe_bones, key_values)
        for name, co in evaluated_world(obs, mpu).items():
            records[name]["probes"][probe] = co
    apply_probe(rig, obs, "neutral", probe_bones, key_values)
    bpy.context.view_layer.update()
    source_neutral = max(core.max_distance(r["co"], r["probes"]["neutral"]) for r in records.values()) * 1000
    need(source_neutral <= tol["mm"], f"Source rest evaluation moves by {source_neutral:.6g} mm")

    morph_notes = {ob.name: bake_morphs(ob, sliders) for ob in obs}
    bake_error = 0.0
    for ob in obs:  # baked Basis-relative deltas must reproduce the live mix measured on the original stack
        r = records[ob.name]
        r["keys"] = mesh_record(ob, bone_index, mpu, r["key_names"])["keys"]
        if "morphs" in r["probes"]:
            mix = r["co"] + sum((key_values.get(ob.name, {})[k] * d for k, d in zip(r["key_names"], r["keys"])),
                                np.zeros_like(r["co"]))
            bake_error = max(bake_error, core.max_distance(mix, r["probes"]["morphs"]) * 1000)
    need(bake_error <= tol["mm"], f"Baked shape keys differ from the live mix by {bake_error:.6g} mm")
    materials = strip_textures(obs)
    joints = joints_world(rig, mpu)

    meshes = []
    for i, ob in enumerate(obs):
        r, (stats, dropped) = records[ob.name], checked[ob.name]
        me = ob.data
        local = field(me.vertices, "co", 3, np.float32)
        r_stats = core.weight_stats(len(me.vertices), r["w_vertex"], r["w_value"])
        meshes.append(dict(
            index=i, name=ob.name, mesh_data=me.name, parent=ob.parent.name if ob.parent else None,
            topology=stats, bounds_mm=core.bounds_mm(r["co"]),
            local_bounds_bu=[local.min(axis=0).tolist(), local.max(axis=0).tolist()],
            world_matrix=[list(row) for row in ob.matrix_world],
            material_slots=[s.material.name for s in ob.material_slots], uv_layers=r["uv_names"],
            weights=dict(r_stats, groups=sorted({joint_names[int(b)] for b in np.unique(r["w_bone"])})),
            morphs=morph_notes[ob.name], probe_key_values=key_values.get(ob.name, {}),
            dropped_modifiers=dropped, colour_attributes_not_exported=[a.name for a in me.color_attributes],
            vertex_groups_not_exported=sorted(g.name for g in ob.vertex_groups if g.name not in bone_index)))
        if r_stats["unnormalized_vertices"]:
            warn.append(f"{ob.name}: {r_stats['unnormalized_vertices']} vertices have weights not summing to 1; "
                        "Blender normalizes them, other consumers may too")
        for k in morph_notes[ob.name]:
            if k["slider"] != [0.0, 1.0]:
                warn.append(f"{ob.name}: shape key {k['name']} slider range {k['slider']} is not exported")

    arrays = dict(joint_head=np.array([joints[n]["head"] for n in joint_names]),
                  joint_length_mm=np.array([joints[n]["length_mm"] for n in joint_names]),
                  joint_axes=np.array([joints[n]["axes"] for n in joint_names]))
    for m in meshes:
        r, p = records[m["name"]], f"m{m['index']}_"
        for k in ("co", "corners", "face_sizes", "edges", "material", "w_vertex", "w_bone", "w_value"):
            arrays[p + k] = np.asarray(r[k])
        for j, uv in enumerate(r["uv"]):
            arrays[f"{p}uv{j}"] = uv
        for j, d in enumerate(r["keys"]):
            rows = np.flatnonzero(np.any(d != 0, axis=1)).astype(np.int32)
            arrays[f"{p}key{j}_rows"], arrays[f"{p}key{j}_delta"] = rows, d[rows]
        for probe, co in r["probes"].items():
            arrays[f"{p}probe_{probe}"] = co

    manifest = dict(format=core.FORMAT, status="fail", mode="export", blender=bpy.app.version_string,
                    fbx_addon=fbx_addon_version(), tools=tool_hashes(), source=dict(name=source.name, sha256=source_sha),
                    armature=rig.name, metres_per_unit=mpu, unit_system=units.system, tolerance=tol,
                    export_settings={k: sorted(v) if isinstance(v, set) else v for k, v in EXPORT_SETTINGS.items()},
                    import_settings=IMPORT_SETTINGS, declared=DECLARED,
                    joints=dict(names=joint_names, parents=[joints[n]["parent"] for n in joint_names],
                                deform=[n in deform for n in joint_names],
                                head_mm=[[round(x * 1000, 6) for x in joints[n]["head"]] for n in joint_names],
                                tail_mm=[[round(x * mpu * 1000, 6) for x in rig.matrix_world @ b.tail_local]
                                         for b in rig.data.bones]),
                    meshes=meshes, materials=materials, other_deformed_meshes=other_deformed,
                    probe=dict(poses=probes, bones=probe_bones, axis=list(PROBE_AXIS), degrees=PROBE_DEGREES,
                               rotation_wxyz=list(probe_rotation()), key_value=PROBE_KEY_VALUE),
                    source_neutral_mm=source_neutral, morph_bake_error_mm=bake_error,
                    constraints_muted=muted, warnings=warn)
    created = False
    try:
        out.mkdir()  # fails if the destination appeared meanwhile; nothing is written into it then
        created = True
        for ob in bpy.context.view_layer.objects:
            ob.select_set(False)
        for ob in [rig] + obs:
            if ob.name not in scene.collection.objects:
                scene.collection.objects.link(ob)
            ob.hide_viewport = ob.hide_select = False
            ob.hide_set(False)
        bpy.context.view_layer.update()
        for ob in [rig] + obs:
            ob.select_set(True)
        bpy.context.view_layer.objects.active = rig
        need(set(bpy.context.selected_objects) == set([rig] + obs), "Could not select exactly the export set")
        with anonymous_header():
            result = bpy.ops.export_scene.fbx(filepath=str(out / FBX_NAME), **EXPORT_SETTINGS)
        need("FINISHED" in result, "FBX export failed")
        np.savez_compressed(out / REFERENCE, **arrays)
        manifest["binary"] = inspect_fbx(out / FBX_NAME, manifest, [str(source), str(source.parent), str(out),
                                                                    str(Path.home())], joints)
        need(core.file_sha256(source) == source_sha, "Source file changed during export")
        manifest["sha256"] = {FBX_NAME: core.file_sha256(out / FBX_NAME), REFERENCE: core.file_sha256(out / REFERENCE)}
        manifest["status"] = "pass"
    except Exception as e:  # report every failure in the new folder, then exit 4
        if not created:
            raise
        manifest["error"] = f"{type(e).__name__}: {e}"
    sealed = core.seal(clean(manifest))
    with (out / MANIFEST).open("x", encoding="utf-8") as f:
        json.dump(sealed, f, indent=1, ensure_ascii=False, allow_nan=False)
    note(manifest["status"], manifest.get("error", ""), "manifest_digest", sealed["manifest_digest"])
    return manifest["status"] == "pass"


# ----------------------------------------------------------------------------- verify

def load_reference(path, manifest):
    with np.load(path, allow_pickle=False) as z:
        a = {k: z[k] for k in z.files}
    names = manifest["joints"]["names"]
    lengths = a.get("joint_length_mm")
    if lengths is None:  # Earlier portable-fbx/1 references stored these endpoints in the manifest.
        lengths = np.linalg.norm(np.subtract(manifest["joints"]["tail_mm"], manifest["joints"]["head_mm"]), axis=1)
    joints = {n: dict(parent=p, head=a["joint_head"][i].tolist(), axes=a["joint_axes"][i].tolist(),
                      length_mm=float(lengths[i]))
              for i, (n, p) in enumerate(zip(names, manifest["joints"]["parents"]))}
    meshes = {}
    for m in manifest["meshes"]:
        p, n = f"m{m['index']}_", m["topology"]["vertices"]
        keys = []
        for j in range(len(m["morphs"])):
            d = np.zeros((n, 3))
            d[a[f"{p}key{j}_rows"]] = a[f"{p}key{j}_delta"]
            keys.append(d)
        meshes[m["name"]] = dict(
            co=a[p + "co"], corners=a[p + "corners"], face_sizes=a[p + "face_sizes"], edges=a[p + "edges"],
            material=a[p + "material"], uv_names=m["uv_layers"], uv=[a[f"{p}uv{j}"] for j in range(len(m["uv_layers"]))],
            w_vertex=a[p + "w_vertex"], w_bone=a[p + "w_bone"], w_value=a[p + "w_value"],
            key_names=[k["name"] for k in m["morphs"]], keys=keys,
            probes={q: a[f"{p}probe_{q}"] for q in manifest["probe"]["poses"]})
    return joints, meshes


@contextmanager
def exact_connection_trial(enabled, report):
    """Diagnostic only. Limit the temporary hook to 5.3's child_connect call site."""
    if not enabled:
        yield
        return
    from io_scene_fbx import import_fbx as reader, fbx_utils
    need(bpy.app.version[:2] == (5, 3), "Exact connection trial requires Blender 5.3")
    code = reader.FbxImportHelperNode.build_skeleton.__code__
    targets = [x for x in code.co_consts if getattr(x, "co_name", None) == "child_connect"]
    need(len(targets) == 1 and {"similar_values_iter", "head", "tail", "use_connect"} <= set(targets[0].co_names)
         and reader.similar_values_iter is fbx_utils.similar_values_iter, "Unexpected FBX importer connection site")
    original = reader.similar_values_iter
    log = report["connection_trial"] = dict(calls=0, near_connections_avoided=0)

    def compare(a, b, *args, **kwargs):
        stock = original(a, b, *args, **kwargs)
        if sys._getframe(1).f_code is not targets[0]:
            return stock
        log["calls"] += 1
        exact = tuple(a) == tuple(b)
        log["near_connections_avoided"] += int(stock and not exact)
        return stock and exact

    reader.similar_values_iter = compare
    try:
        yield
    finally:
        reader.similar_values_iter = original


def verify(args):
    folder = args.folder.resolve()
    trial = args.exact_connect
    report_path = (args.report or folder / ("verify-exact.json" if trial else VERIFY)).resolve()
    need((folder / MANIFEST).is_file(), "No export.json in " + folder.name)
    need(report_path.suffix.lower() == ".json" and not report_path.exists(), "Verification report already exists")
    report = dict(format=core.FORMAT, mode="verify", status="fail", blender=bpy.app.version_string,
                  import_mode="exact_connect_diagnostic" if trial else "stock", diagnostic_only=trial)
    if trial:
        need((folder / VERIFY).is_file(), "Run stock verify first and retain verify.json")
    failures = []
    with report_path.open("x", encoding="utf-8") as f:
        try:
            sealed = json.loads((folder / MANIFEST).read_text("utf-8"))
            manifest = core.unseal(sealed)
            need(manifest["status"] == "pass", "The export did not pass: " + str(manifest.get("error")))
            report["manifest_digest"] = core.digest(manifest)
            report["tools_match_export"] = tool_hashes() == manifest["tools"]
            payload = (folder / FBX_NAME).read_bytes()
            for name, want in manifest["sha256"].items():
                need(core.file_sha256(folder / name) == want, "Changed exchange file " + name)
            report["fbx_sha256"] = manifest["sha256"][FBX_NAME]
            if trial:
                path = folder / VERIFY
                stock = json.loads(path.read_text("utf-8"))
                need(stock.get("mode") == "verify" and stock.get("import_mode", "stock") == "stock"
                     and stock["manifest_digest"] == report["manifest_digest"]
                     and stock["fbx_sha256"] == report["fbx_sha256"] and "summary" in stock,
                     "Expected a completed stock import on the same files")
                report["stock"] = dict(sha256=core.file_sha256(path), status=stock["status"],
                                       summary=stock["summary"], failures=stock["failures"])
            tol = manifest["tolerance"]
            ref_joints, ref_meshes = load_reference(folder / REFERENCE, manifest)
            report["binary"] = inspect_fbx(folder / FBX_NAME, manifest, [str(folder), str(Path.home())], ref_joints)

            bpy.ops.wm.read_factory_settings(use_empty=True)
            from io_scene_fbx import fbx_utils_threading
            fbx_utils_threading._MULTITHREADING_ENABLED = False
            scene = bpy.context.scene
            scene.unit_settings.system, scene.unit_settings.scale_length = "METRIC", 1.0
            with exact_connection_trial(trial, report):
                result = bpy.ops.import_scene.fbx(filepath=str(folder / FBX_NAME), **IMPORT_SETTINGS)
            need("FINISHED" in result, "FBX import failed")
            bpy.context.view_layer.update()
            rigs = [o for o in scene.objects if o.type == "ARMATURE"]
            need(len(rigs) == 1 and rigs[0].name == manifest["armature"], "Expected the one named armature")
            rig = rigs[0]
            want = sorted(m["name"] for m in manifest["meshes"])
            got = sorted(o.name for o in scene.objects if o.type == "MESH")
            need(got == want and len(scene.objects) == len(want) + 1, f"Imported objects differ: {got}")
            need(len(bpy.data.actions) == 0, "Import created actions")
            basis = max(float(np.abs(mat(pb.matrix_basis) - np.eye(4)).max()) for pb in rig.pose.bones)
            report["pose_basis_error"] = basis
            if basis > tol["axis"]:
                failures.append(f"imported pose is not the bind pose ({basis:.3g})")
            act_joints = joints_world(rig, 1.0)
            jm, jf = core.compare_joints(ref_joints, act_joints, tol)
            failures += jf
            lengths = {n: j["length_mm"] for n, j in act_joints.items()}
            report["joints"] = dict(jm, count=len(act_joints),
                                    imported_lengths_mm={n: round(v, 4) for n, v in lengths.items()})
            names = manifest["joints"]["names"]
            bone_index = {n: i for i, n in enumerate(names) if manifest["joints"]["deform"][i]}
            obs = [scene.objects[n] for n in want]
            act_meshes = {}
            report["key_state"] = {}
            for ob in obs:
                m = next(x for x in manifest["meshes"] if x["name"] == ob.name)
                arms = [x for x in ob.modifiers if x.type == "ARMATURE"]
                if len(arms) != 1 or arms[0].object != rig:
                    failures.append(ob.name + ": no single Armature modifier on the imported rig")
                slots = [s.material.name if s.material else None for s in ob.material_slots]
                if slots != m["material_slots"]:
                    failures.append(f"{ob.name}: material slots {slots} != {m['material_slots']}")
                loaded = {g.index for g in ob.vertex_groups if g.name in names and g.name not in bone_index}
                loaded = {g for v in ob.data.vertices for x in v.groups if x.group in loaded and x.weight > 0
                          for g in [ob.vertex_groups[x.group].name]}
                extra = sorted({g.name for g in ob.vertex_groups if g.name not in names} | loaded)
                if extra:
                    failures.append(f"{ob.name}: unexpected vertex groups {extra[:6]}")
                state, issues = neutral_keys(ob)
                if state:
                    report["key_state"][ob.name] = state
                failures.extend(issues)
                act_meshes[ob.name] = mesh_record(ob, bone_index, 1.0)
            probe = manifest["probe"]
            for name, co in evaluated_world(obs, 1.0).items():
                act_meshes[name]["neutral"] = co
            q = Quaternion(probe["rotation_wxyz"])
            need(q.angle > 0 or not probe["bones"], "Bad probe rotation")
            values = {m["name"]: m["probe_key_values"] for m in manifest["meshes"]}
            for p in probe["poses"]:
                apply_probe(rig, obs, p, probe["bones"], values, q)
                for name, co in evaluated_world(obs, 1.0).items():
                    act_meshes[name]["probes"][p] = co
            apply_probe(rig, obs, "neutral", probe["bones"], values)
            report["meshes"] = {}
            for name in want:
                mm, mf = core.compare_mesh(name, ref_meshes[name], act_meshes[name], tol)
                report["meshes"][name] = mm
                failures += mf
            if not failures:
                tamper = core.tamper_battery(ref_meshes, act_meshes, ref_joints, act_joints, payload,
                                             manifest["sha256"][FBX_NAME], sealed, tol)
                report["tamper"] = tamper
                missed = [k for k, v in tamper.items() if v == "MISSED"]
                if missed:
                    failures.append("Tamper checks missed: " + ", ".join(missed))
            report["imported_transforms"] = {o.name: dict(scale=list(o.matrix_world.to_scale()),
                                                          rotation_wxyz=list(o.matrix_world.to_quaternion()))
                                             for o in [rig] + obs}
            report["summary"] = dict(
                bones=len(act_joints), meshes=len(want),
                vertices=sum(m["topology"]["vertices"] for m in manifest["meshes"]),
                morphs=sum(len(m["morphs"]) for m in manifest["meshes"]),
                max_position_mm=max(v["position_mm"] for v in report["meshes"].values()),
                max_neutral_mm=max(v["neutral_mm"] for v in report["meshes"].values()),
                max_joint_head_mm=jm["head_mm"], max_joint_axis=jm["axis"],
                max_joint_angle_rad=jm["angle_rad"], max_joint_projected_mm=jm["projected_mm"],
                max_weight_error=max(v["weight_max"] for v in report["meshes"].values()),
                max_uv_error=max(v["uv_max"] for v in report["meshes"].values()),
                max_morph_mm=max((x for v in report["meshes"].values() for x in v["morph_mm"].values()), default=0.0),
                max_probe_mm={p: max(v["probe_mm"].get(p, 0.0) for v in report["meshes"].values())
                              for p in probe["poses"]})
            report["failures"] = failures[:64]
            report["status"] = "pass" if not failures else "fail"
        except Exception as e:  # any failure still leaves a complete fail report
            report["error"] = f"{type(e).__name__}: {e}"
            report["failures"] = failures[:64]
        json.dump(clean(report), f, indent=1, ensure_ascii=False, allow_nan=False)
    note(report["import_mode"], report["status"], report.get("error", ""), (report.get("failures") or [])[:6],
         report.get("summary", ""))
    return report["status"] == "pass"


def main():
    need(bpy.app.background and not bpy.data.filepath,
         "Start a fresh background Blender with no file; the script opens the source itself")
    p = argparse.ArgumentParser(prog="portable_fbx.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    ex = sub.add_parser("export", help="Write a new folder with the FBX, a reference and export.json")
    ex.add_argument("source", type=Path)
    ex.add_argument("--armature", required=True, help="Armature object name")
    ex.add_argument("--out", type=Path, required=True, help="New destination folder (must not exist)")
    ex.add_argument("--mesh", action="append", default=[], help="Export only these deformed meshes (repeatable)")
    ex.add_argument("--allow-dropped-modifiers", action="store_true",
                    help="Accept that non-Armature modifiers (subdivision, solidify...) are left out")
    ex.add_argument("--drop-nondeform-weights", action="store_true",
                    help="Drop, in memory, weights on bones whose Deform flag is off")
    ex.add_argument("--probe-bone", action="append", default=[], help="Bones rotated in the live probe")
    ex.add_argument("--tolerance-mm", type=float, default=core.TOLERANCE["mm"])
    ve = sub.add_parser("verify", help="Re-import the folder's FBX in this fresh process and compare")
    ve.add_argument("folder", type=Path)
    ve.add_argument("--exact-connect", action="store_true",
                    help="Diagnostic only after stock verify. Avoid near-coincident child snaps in Blender 5.3")
    ve.add_argument("--report", type=Path, help="New JSON path (default FOLDER/verify.json)")
    args = p.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    from io_scene_fbx import fbx_utils_threading
    fbx_utils_threading._MULTITHREADING_ENABLED = False  # stay within the -t thread budget
    if args.command == "export":
        need(0 < args.tolerance_mm <= 1, "--tolerance-mm must be in (0, 1]")
        ok = export(args)
    else:
        ok = verify(args)
    if not ok:
        raise SystemExit(4)


if __name__ == "__main__":
    try:
        main()
    except (PortableError, RuntimeError, ValueError, KeyError, TypeError, OSError, AttributeError) as e:
        print("[portable_fbx] fail", type(e).__name__, e, flush=True)
        raise SystemExit(4)
