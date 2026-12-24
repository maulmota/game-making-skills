"""Read the current Blender scene. Capture the neutral data or compare it to a prior capture."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

import bpy
import numpy as np

SCHEMA = "rig-handoff/1"


def need(ok, why):
    if not ok:
        raise ValueError(why)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def field(items, prop, width, dtype="<i4"):
    data = np.empty(len(items) * width, dtype)
    items.foreach_get(prop, data)
    need(np.isfinite(data).all(), "Non-finite " + prop)
    return hashlib.sha256(data.tobytes()).hexdigest()


def edge_set(edges):
    # Blender may enumerate edges in another order on an independent rebuild.
    # Preserve duplicates and each pair of endpoint IDs.
    pairs = np.empty(len(edges)*2, dtype="<i4")
    edges.foreach_get("vertices", pairs)
    pairs = np.sort(pairs.reshape(-1, 2), axis=1)
    ordered = pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]
    return hashlib.sha256(ordered.tobytes()).hexdigest()


def positions(items):
    return field(items, "co", 3, "<f4")


def matrix(m):
    return [round(x, 7) for row in m for x in row]


def drivers(owner):
    return owner.animation_data.drivers if owner.animation_data else ()


def action(owner):
    ad = owner.animation_data
    if ad and ad.action:
        return dict(name=ad.action.name, slot=ad.action_slot.identifier if ad.action_slot else None)


def placement(o, rig):
    """Use local channels and inverse parenting. Bone-parent world matrices include the pose."""
    need(not o.constraints, "Unsupported object constraint on " + o.name)
    anchor={}
    p=o.parent
    if p and p != rig:
        # Preserve a placement Empty from the first bind. Inspect its saved
        # matrix independently of the mesh's inverse and active pose.
        need(o != rig and p.type == "EMPTY" and not p.parent and o.parent_type == "OBJECT"
             and p.instance_type == "NONE", "Unsupported parent on " + o.name)
        ad=p.animation_data
        need(not p.constraints and not p.rigid_body and
             not (ad and (ad.action or ad.drivers or ad.nla_tracks)),
             "Placement Empty must be static on " + o.name)
        need(abs(p.matrix_basis.to_3x3().determinant())>0, "Singular placement Empty on " + o.name)
        anchor["empty_basis"]=matrix(p.matrix_basis)
    if p:
        need(abs(o.matrix_parent_inverse.to_3x3().determinant())>0, "Singular parent inverse on " + o.name)
    need(not o.parent or o.parent_type in {"BONE", "OBJECT"}, "Unsupported parent type on " + o.name)
    curves = list(drivers(o))
    ad = o.animation_data
    if ad:
        need(not ad.nla_tracks, "Object NLA outside scope on " + o.name)
        if ad.action and ad.action_slot:
            for layer in ad.action.layers:
                for strip in layer.strips:
                    bag = strip.channelbag(ad.action_slot)
                    if bag:
                        curves.extend(bag.fcurves)
    for c in curves:
        path = c.data_path.removeprefix("delta_")
        need(not path.startswith(("location", "rotation_", "scale", "matrix_")), "Animated object transform on " + o.name)
    need(abs(o.matrix_basis.to_3x3().determinant()) > 0, "Singular transform on " + o.name)
    return dict(basis=matrix(o.matrix_basis), parent=o.parent.name if o.parent else None,
                type=o.parent_type if o.parent else None, bone=o.parent_bone if o.parent_type == "BONE" else None,
                inverse=matrix(o.matrix_parent_inverse) if o.parent else None, **anchor)


def bone(b):
    return dict(parent=b.parent.name if b.parent else None, connected=b.use_connect, deform=b.use_deform,
                inherit_scale=b.inherit_scale, inherit_rotation=b.use_inherit_rotation,
                local_location=b.use_local_location, relative_parent=b.use_relative_parent,
                head=list(b.head_local), tail=list(b.tail_local), matrix=matrix(b.matrix_local))


def weights(o, mask):
    names = sorted(mask)
    rank = {name: i for i, name in enumerate(names)}
    table = {g.index: rank[g.name] for g in o.vertex_groups if g.name in rank}
    h = hashlib.sha256()
    for v in o.data.vertices:
        for i, w in sorted((table[g.group], g.weight) for g in v.groups if g.group in table):
            need(0 <= w <= 1, "Invalid weight on " + o.name)
            h.update(struct.pack("<IIf", v.index, i, w))
    return dict(groups=sorted(names[j] for j in table.values()), sha256=h.hexdigest())


def paths(key):
    return {b.path_from_id("value"): b.name for b in key.key_blocks if b != key.reference_key}


def links(key, source):
    own, targets, out = paths(key), paths(source), {}
    for c in drivers(key):
        d = c.driver
        need(c.data_path in own and c.array_index == 0 and not c.modifiers and not c.sampled_points,
             "Unsupported key driver " + c.data_path)
        name = own[c.data_path]
        need(d.variables and name not in out and not c.mute and d.is_valid and c.is_valid,
             "Missing, muted, invalid or repeated driver " + name)
        plain = d.type == "SCRIPTED" and len(d.variables) == 1 and d.expression.strip() == d.variables[0].name
        need(plain or d.type in {"SUM", "MIN", "MAX", "AVERAGE"}, "Unsupported driver operation on " + name)
        inputs = []
        for v in d.variables:
            t = v.targets[0]
            need(v.type == "SINGLE_PROP" and t.id == source and t.data_path in targets
                 and not getattr(t, "use_fallback_value", False), "Invalid primary key link on " + name)
            inputs.append(targets[t.data_path])
        need(key == source or inputs == [name], "Follower must use its matching primary channel " + name)
        mapping = [[list(p.co), p.interpolation, list(p.handle_left), list(p.handle_right)] for p in c.keyframe_points]
        out[name] = dict(operation=d.type, inputs=inputs, points=mapping, extrapolation=c.extrapolation)
    return out


def shapes(key, source, primary):
    need(key.use_relative, "Absolute shape keys outside scope")
    blocks = key.key_blocks
    need(len(blocks) > 1 and key.reference_key == blocks[0], "Expected a relative shape stack")
    values = {b.name: dict(co=positions(b.data), relative=b.relative_key.name,
                           limits=[b.slider_min, b.slider_max], mask=b.vertex_group, mute=b.mute)
              for b in blocks}
    shared = sorted(set(paths(key).values()) & set(paths(source).values()))
    wiring = links(key, source)
    independent = [] if source == key else sorted(set(shared) - set(wiring))
    kind = "primary" if primary else "shared_data" if source == key else "driven" if wiring else "named_only"
    return dict(kind=kind, named_only=independent,
                basis=key.reference_key.name, order=list(blocks.keys()), keys=values,
                shared=shared, drivers=wiring)


def mesh(o, rig, main, track):
    me = o.data
    mods = [m for m in o.modifiers if m.type == "ARMATURE"]
    need(len(mods) <= 1, "Multiple armatures on " + o.name)
    arm, masks = None, set()
    if mods:
        m = mods[0]
        need(m.object == rig and m.use_vertex_groups and not m.use_bone_envelopes, "Unsupported bind on " + o.name)
        masks.update(rig.data.bones.keys())
        if m.vertex_group:
            masks.add(m.vertex_group)
        arm = dict(index=list(o.modifiers).index(m), target=m.object.name, mask=m.vertex_group,
                   invert=m.invert_vertex_group, preserve=m.use_deform_preserve_volume,
                   multi=m.use_multi_modifier, viewport=m.show_viewport, render=m.show_render)
    co = positions(me.vertices)
    key = me.shape_keys
    if key:
        need(co == positions(key.reference_key.data), "Stored mesh and reference key differ on " + o.name)
    morph = None
    if track:
        morph = shapes(key, main.data.shape_keys, o == main)
        masks.update(b.vertex_group for b in key.key_blocks if b.vertex_group)
    topo = dict(vertices=len(me.vertices), edges=len(me.edges), faces=len(me.polygons),
                edge_set=edge_set(me.edges), edge_indices=field(me.edges, "vertices", 2), corner_indices=field(me.loops, "vertex_index", 1),
                face_sizes=field(me.polygons, "loop_total", 1))
    return dict(bind=placement(o, rig), armature=arm, topology=topo, coordinates=co,
                weights=weights(o, masks) if masks else None, morph=morph)


def snapshot(scene, rig_name, primary, expected=None):
    objects = scene.objects
    rig = objects.get(rig_name)
    need(rig and rig.type == "ARMATURE" and rig.data.bones, "Missing or empty rig " + rig_name)
    main = objects.get(primary) if primary else None
    need(not primary or (main and main.type == "MESH" and main.data.shape_keys), "Missing primary morph mesh")
    need(not primary or main.parent == rig or any(m.type == "ARMATURE" and m.object == rig for m in main.modifiers),
         "Primary mesh must be bound to the selected rig")
    src = main.data.shape_keys if main else None
    channels = set(paths(src).values()) if src else set()
    skin, morph, auxiliary = set(), set(), {}
    for o in objects:
        if o.type != "MESH":
            continue
        if any(m.type == "ARMATURE" and m.object == rig for m in o.modifiers):
            skin.add(o.name)
        k = o.data.shape_keys
        if k and src and (k == src or channels.intersection(paths(k).values()) or
                          any(t.id == src for f in drivers(k) for v in f.driver.variables for t in v.targets)):
            morph.add(o.name)
        elif k and o.name in skin:
            auxiliary[o.name] = list(k.key_blocks.keys())
    required = set(expected["meshes"]) if expected else skin | morph
    need(skin and required, "No skinned meshes for the selected rig")
    items = {}
    for n in sorted(required):
        obj = objects.get(n)
        need(obj and obj.type == "MESH", "Missing required mesh " + n)
        items[n] = mesh(obj, rig, main, n in morph)
    units = scene.unit_settings
    static = dict(rig=rig.name, placement=placement(rig, rig), primary=primary,
                  units=dict(system=units.system, scale_length=units.scale_length),
                  bones={b.name: bone(b) for b in rig.data.bones}, meshes=items)
    # A rig can keep its exact rest data and gain Euler controls. Report solver
    # compatibility separately from the static geometry comparison.
    basis = rig.matrix_world.to_3x3()
    channels = {p.name: dict(rotation_mode=p.rotation_mode,
                            joint_gap_m=((basis @ (p.bone.head_local - p.bone.parent.tail_local)).length *
                                         units.scale_length if p.bone.parent else None),
                            constraints=[dict(name=c.name, kind=c.type, muted=c.mute, influence=c.influence)
                                         for c in p.constraints]) for p in rig.pose.bones}
    current = dict(frame=scene.frame_current_final, fps=scene.render.fps / scene.render.fps_base,
                   controls=channels, object_rotation_mode=rig.rotation_mode,
                   action_count=len(bpy.data.actions), rig_action=action(rig), pose_mode=rig.data.pose_position,
                   shape_action=action(src) if src else None,
                   active_keys={b.name: b.value for b in src.key_blocks[1:] if b.value} if src else {},
                   nonidentity_channels=sum(not np.allclose(b.matrix_basis, np.eye(4), atol=1e-6, rtol=0)
                                            for b in rig.pose.bones))
    outside = dict(additional_skinned=sorted(skin-required), additional_followers=sorted(morph-required),
                   auxiliary_keys=auxiliary)
    return static, current, outside


def differences(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(a.keys() | b.keys()):
            label = path + "/" + k
            if k not in a or k not in b:
                yield label
            else:
                yield from differences(a[k], b[k], label)
    elif a != b:
        yield path


def run(args):
    result = dict(schema=SCHEMA, mode="check" if args.check else "capture", blender=bpy.app.version_string)
    try:
        source = Path(bpy.data.filepath)
        need(source.is_file(), "Open a saved Blender file")
        with source.open("rb") as f:
            result["source_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
        baseline = None
        rig, primary = args.capture, args.primary
        if args.check:
            doc = json.loads(args.check.read_text(encoding="utf8"))
            need(doc["schema"] == SCHEMA and doc["status"] == "pass" and doc["mode"] == "capture",
                 "Expected a successful capture")
            baseline = doc["static"]
            need(digest(baseline) == doc["static_sha256"], "Changed capture data")
            result["baseline_sha256"] = doc["source_sha256"]
            rig, primary = baseline["rig"], baseline["primary"]
        data, state, outside = snapshot(bpy.context.scene, rig, primary, baseline)
        result.update(static=data, static_sha256=digest(data), current=state, outside=outside)
        if args.require_neutral or args.rebuild:
            need(not state["active_keys"] and not state["nonidentity_channels"],
                 "Non-neutral primary shape or bone channels")
            for name in data["meshes"]:
                keys = bpy.context.scene.objects[name].data.shape_keys
                need(not keys or all(abs(k.value) <= 1.e-7 for k in keys.key_blocks[1:]),
                     "Non-neutral shape on "+name)
        if baseline:
            for name, saved in baseline["meshes"].items():
                if "edge_set" not in saved["topology"]:
                    need(not args.rebuild, "For a rebuild use a fresh capture with edge connectivity")
                    data["meshes"][name]["topology"].pop("edge_set")
            result["static_sha256"] = digest(data)
        diff = list(differences(baseline, data)) if baseline else []
        if args.rebuild:
            reindexed = []
            for name, saved in baseline["meshes"].items():
                old, new = saved["topology"], data["meshes"][name]["topology"]
                if old["edge_set"] == new["edge_set"] and old["edge_indices"] != new["edge_indices"]:
                    diff.remove("/meshes/"+name+"/topology/edge_indices")
                    reindexed.append(name)
            result["reindexed"] = reindexed
            need(not outside["additional_skinned"] and not outside["additional_followers"],
                 "Rebuild added skinned meshes or followers")
        result.update(status="fail" if diff else "pass", differences=diff)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as e:
        result.update(status="fail", error=str(e))
    return result


def main():
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--capture", metavar="ARMATURE")
    g.add_argument("--check", type=Path, metavar="CAPTURE_JSON")
    p.add_argument("--primary", metavar="MORPH_MESH")
    p.add_argument("--require-neutral", action="store_true", help="Reject active shapes or posed bones")
    p.add_argument("--rebuild", action="store_true", help="Check a fresh neutral rebuild by edge connectivity")
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    if args.rebuild and not args.check:
        p.error("--rebuild requires --check")
    if args.check and args.primary:
        p.error("--check takes its primary from the capture")
    if args.report.suffix.lower() != ".json" or args.report.exists():
        p.error("--report must be a new JSON file")
    result = run(args)
    with args.report.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=1, allow_nan=False)
    print("rig_handoff", result["status"], result.get("error") or result.get("differences", [])[:8], flush=True)
    if result["status"] != "pass":
        raise SystemExit(4)


if __name__ == "__main__":
    main()
