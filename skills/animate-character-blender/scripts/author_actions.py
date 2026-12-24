"""Author named Blender 5.3 Actions with explicit slots from key-pose JSON, or verify them.

Apply (load a copy of the scene first, writes a NEW file):
  blender -b --factory-startup --disable-autoexec --python-exit-code 17 COPY.blend \
      --python author_actions.py -- --spec poses.json --out authored.blend --report apply.json
Verify (fresh process on the saved file; compares against the untouched source):
  blender -b ... authored.blend --python author_actions.py -- --verify --spec poses.json \
      --source COPY.blend --report verify.json

Writes only pose-bone/object location and quaternion rotation and shape-key values,
built from whitelisted names. Never creates drivers, constraints or NLA tracks, never
assigns the new actions, never evaluates expressions. See references/author.md.
"""
import argparse
import hashlib
import json
import math
import struct
from pathlib import Path
import sys

import bpy
from mathutils import Euler, Matrix, Quaternion, Vector

FORMAT = "action-author/1"
MARKER = "action_author"
EULER_ORDERS = {"XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX"}
INTERP = {"BEZIER", "LINEAR", "CONSTANT"}
LENGTH = {"m": 1.0, "cm": 0.01}
ANGLE = {"deg": math.pi / 180, "rad": 1.0}
QUAT_NORM_TOL = 1e-3


class SpecError(ValueError):
    pass


def need(ok, msg):
    if not ok:
        raise SpecError(msg)


def fields(obj, where, required="", optional=""):
    need(isinstance(obj, dict), f"{where}: expected a JSON object")
    req, opt = set(required.split()), set(optional.split())
    missing = req - set(obj)
    extra = set(obj) - req - opt
    need(not missing, f"{where}: missing fields {sorted(missing)}")
    need(not extra, f"{where}: unexpected fields {sorted(extra)}")


def num(v, where):
    need(type(v) in (int, float) and math.isfinite(v), f"{where}: expected a finite number, got {v!r}")
    return float(v)


def vec(v, n, where):
    need(isinstance(v, list) and len(v) == n, f"{where}: expected {n} numbers")
    return [num(x, where) for x in v]


def key_time(value):
    """Blender stores key coordinates as IEEE binary32, even on 64-bit hosts."""
    try:
        single = struct.unpack("=f", struct.pack("=f", value))[0]
    except (OverflowError, struct.error) as exc:
        raise SpecError(f"Frame {value!r} outside the supported range") from exc
    need(math.isfinite(single), f"Invalid frame {value!r}")
    return single


def check_resolution(frames, end, loop, where):
    got = [key_time(f) for f in frames]
    if loop:
        got.append(key_time(end))
    need(all(b > a for a, b in zip(got, got[1:])),
         f"{where}: times coincide at Blender key precision")


def close(a, b, tol=1e-6):
    return abs(a - b) <= tol


# ---------------------------------------------------------------- spec parsing

class Ctx:
    def __init__(self, spec, scene, verify=False):
        fields(spec, "spec", "format units fps actions")
        need(spec["format"] == FORMAT, f"spec: format must be {FORMAT!r}")
        u = spec["units"]
        fields(u, "units", "time length angle")
        need(u["time"] == "frame", "units.time must be 'frame'")
        need(u["length"] in LENGTH, f"units.length must be one of {sorted(LENGTH)}")
        need(u["angle"] in ANGLE, f"units.angle must be one of {sorted(ANGLE)}")
        self.length = LENGTH[u["length"]] / scene.unit_settings.scale_length  # -> Blender units
        self.angle = ANGLE[u["angle"]]
        fps = scene.render.fps / scene.render.fps_base
        need(close(num(spec["fps"], "fps"), fps, 1e-9),
             f"fps {spec['fps']} does not match the scene ({fps:g}); the tool does not retime scenes")
        self.scene, self.verify = scene, verify
        need(isinstance(spec["actions"], list) and spec["actions"], "actions: expected a non-empty list")


def frames_keys(track, where, rng, loop, value_fn):
    """Return [(frame, value)] from sparse 'keys' or dense 'samples', with endpoint rules."""
    first, last = rng
    if "keys" in track:
        need("samples" not in track, f"{where}: give keys or samples, not both")
        keys = track["keys"]
        need(isinstance(keys, list) and keys, f"{where}: keys must be a non-empty list")
        out = []
        for i, k in enumerate(keys):
            need(isinstance(k, list) and len(k) == 2, f"{where}.keys[{i}]: expected [frame, value]")
            out.append((num(k[0], f"{where}.keys[{i}] frame"), value_fn(k[1], f"{where}.keys[{i}]")))
    else:
        need("samples" in track, f"{where}: needs keys or samples")
        s = track["samples"]
        fields(s, f"{where}.samples", "start step values")
        start, step = num(s["start"], f"{where}.samples.start"), num(s["step"], f"{where}.samples.step")
        need(step > 0, f"{where}.samples.step must be positive")
        need(isinstance(s["values"], list) and len(s["values"]) >= 2, f"{where}.samples.values: need 2+")
        out = [(start + i * step, value_fn(v, f"{where}.samples.values[{i}]"))
               for i, v in enumerate(s["values"])]
    fr = [f for f, _ in out]
    need(all(b > a for a, b in zip(fr, fr[1:])), f"{where}: frames must strictly increase")
    need(close(fr[0], first), f"{where}: first key must be at the range start {first:g}")
    if loop:
        need(fr[-1] < last - 1e-9, f"{where}: frame {fr[-1]:g} is at/after the loop duplicate {last:g}; "
             "the duplicate of the first key is written automatically")
    else:
        need(close(fr[-1], last), f"{where}: one-shot must key the range end {last:g}, last key is {fr[-1]:g}")
        need(fr[-1] <= last, f"{where}: key outside range")
    check_resolution(fr, last, loop, where)
    return out


def rot_value_fn(track, ctx, where):
    fmt = track.get("format")
    need(fmt in ("quat_wxyz", "euler"), f"{where}: rotation format must be 'quat_wxyz' or 'euler'")
    if fmt == "euler":
        order = track.get("order")
        need(order in EULER_ORDERS, f"{where}: euler rotation needs an explicit order, one of {sorted(EULER_ORDERS)}")

        def fn(v, w):
            return Euler([a * ctx.angle for a in vec(v, 3, w)], order).to_quaternion()
    else:
        need("order" not in track, f"{where}: order applies only to euler")

        def fn(v, w):
            q = Quaternion(vec(v, 4, w))
            need(abs(q.magnitude - 1) <= QUAT_NORM_TOL, f"{w}: not a unit quaternion (|q|={q.magnitude:.6f})")
            return q.normalized()
    return fn


def continuous(keys, loop, last):
    """Hemisphere-align successive quaternions; close a loop with the first key."""
    flips, out = 0, []
    for f, q in keys:
        q = q.copy()
        if out and out[-1][1].dot(q) < 0:
            q.negate()
            flips += 1
        out.append((f, q))
    negated_close = False
    if loop:
        q0 = out[0][1].copy()
        if out[-1][1].dot(q0) < 0:
            q0.negate()
            negated_close = True
        out.append((last, q0))
    return out, flips, negated_close


def interp_of(track, action_spec, where):
    v = track.get("interpolation", action_spec.get("interpolation", "BEZIER"))
    need(v in INTERP, f"{where}: interpolation must be one of {sorted(INTERP)}")
    return v


def check_constraints_bone(rig, pb, where):
    for c in pb.constraints:
        need(not (c.enabled and c.influence > 0),
             f"{where}: bone {pb.name!r} has an active constraint {c.name!r} ({c.type}) that would override keys")
    for other in rig.pose.bones:
        for c in other.constraints:
            if c.type in {"IK", "SPLINE_IK"} and c.enabled and c.influence > 0:
                chain, b, n = [], other, getattr(c, "chain_count", 0)
                while b and (n == 0 or len(chain) < n):
                    chain.append(b.name)
                    b = b.parent
                need(pb.name not in chain,
                     f"{where}: bone {pb.name!r} is inside the active {c.type} chain of {other.name!r}")


def check_driver(owner, path, n, where):
    ad = owner.animation_data
    for i in range(n):
        need(not (ad and ad.drivers.find(path, index=i)),
             f"{where}: {path}[{i}] is driven on {owner.name!r}; keys would be ignored")


def unit_scale(obj, where):
    s = obj.matrix_world.to_scale()
    need(all(close(x, 1, 1e-5) for x in s), f"{where}: {obj.name!r} has world scale {tuple(round(x, 5) for x in s)};"
         " metres would be ambiguous. Apply scale on a copy first")


def resolve_object(ctx, name, where):
    need(isinstance(name, str), f"{where}: object name must be a string")
    obj = ctx.scene.objects.get(name)
    need(obj is not None, f"{where}: Unknown object {name!r} in scene {ctx.scene.name!r}")
    need(obj.library is None and obj.override_library is None, f"{where}: {name!r} is linked or overridden")
    return obj


def esc(name):
    return bpy.utils.escape_identifier(name)


def parse_channel(ctx, a, slot, ch, where):
    """Return a list of channel dicts: path, n, group, keys[(f, [values])], interp, info."""
    rng, loop = a["range"], a["loop"]
    owner = slot["owner"]
    if slot["kind"] == "KEY":
        key = owner
        if "shape_pair" in ch:
            fields(ch, where, "shape_pair keys", "second_offset second_scale interpolation")
            pair = ch["shape_pair"]
            need(isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1], f"{where}: shape_pair needs two names")
            names = pair
        else:
            fields(ch, where, "shape", "keys samples interpolation")
            names = [ch["shape"]]
        blocks = []
        for nm in names:
            need(isinstance(nm, str), f"{where}: shape name must be a string")
            kb = key.key_blocks.get(nm)
            need(kb is not None, f"{where}: Unknown shape key {nm!r} on {slot['target']!r}; "
                 f"available {[k.name for k in key.key_blocks][1:]}")
            need(kb != key.reference_key, f"{where}: {nm!r} is the reference key (Basis) and cannot be keyed")
            need(not kb.mute, f"{where}: shape key {nm!r} is muted")
            blocks.append(kb)

        base = frames_keys(ch, where, rng, loop, num)
        tracks = [(blocks[0], base)]
        if len(blocks) == 2:
            # Endpoints stay pinned to the clip bounds; interior keys shift and scale.
            off = num(ch.get("second_offset", 0), f"{where}.second_offset")
            scale = num(ch.get("second_scale", 1), f"{where}.second_scale")
            inner = base[1:] if loop else base[1:-1]
            shifted = [base[0]] + [(f + off, v * scale) for f, v in inner] + ([] if loop else [base[-1]])
            fr = [f for f, _ in shifted]
            end = rng[1]
            need(all(b > a for a, b in zip(fr, fr[1:])) and (fr[-1] < end - 1e-9 if loop else
                 all(f < end - 1e-9 for f in fr[1:-1]) and close(fr[-1], end)),
                 f"{where}: second_offset {off:g} moves keys outside the clip or onto an endpoint")
            check_resolution(fr, end, loop, where)
            tracks.append((blocks[1], shifted))
        out = []
        for kb, keys in tracks:
            for f, v in keys:
                need(kb.slider_min - 1e-9 <= v <= kb.slider_max + 1e-9,
                     f"{where}: {kb.name!r} value {v:g} at frame {f:g} is outside its slider range "
                     f"[{kb.slider_min:g}, {kb.slider_max:g}]")
            if loop:
                keys = keys + [(rng[1], keys[0][1])]
            out.append(dict(path=f'key_blocks["{esc(kb.name)}"].value', n=1, group=kb.name,
                            keys=[(f, [v]) for f, v in keys], interp=interp_of(ch, a["spec"], where),
                            info=dict(shape=kb.name)))
        for o in out:
            check_driver(key, o["path"], 1, where)
        return out

    obj = owner
    if ch.get("property") == "grip":
        fields(ch, where, "property armature bone source_slot offset_location offset_rotation frames", "interpolation")
        rig = resolve_object(ctx, ch["armature"], where)
        need(rig.type == "ARMATURE", f"{where}: {rig.name!r} is not an armature")
        need(isinstance(ch["bone"], str) and ch["bone"] in rig.pose.bones, f"{where}: Unknown bone {ch['bone']!r} on {rig.name!r}")
        need(obj.parent is None, f"{where}: grip prop {obj.name!r} must have no parent")
        need(obj != rig, f"{where}: prop and armature must differ")
        fr = ch["frames"]
        fields(fr, f"{where}.frames", "start end step")
        start, end, step = (num(fr[k], f"{where}.frames.{k}") for k in ("start", "end", "step"))
        need(step > 0 and close(start, rng[0]) and close(end, rng[1]),
             f"{where}: grip frames must span the action range {rng} (loop: including the duplicate)")
        count = round((end - start) / step)
        need(close(start + count * step, end), f"{where}: grip step must divide the range")
        ro = ch["offset_rotation"]
        fields(ro, f"{where}.offset_rotation", "format value", "order")
        rfn = rot_value_fn(ro, ctx, f"{where}.offset_rotation")
        offset = Matrix.LocRotScale(Vector(vec(ch["offset_location"], 3, where)) * ctx.length,
                                    rfn(ro["value"], f"{where}.offset_rotation"), None)
        rotation_ok(obj, where)
        grip = dict(rig=rig, bone=ch["bone"], source_slot=ch["source_slot"], offset=offset,
                    frames=[start + i * step for i in range(count + 1)])
        for p, n in (("location", 3), ("rotation_quaternion", 4)):
            check_driver(obj, p, n, where)
        interp = interp_of(ch, a["spec"], where)
        return [dict(path="location", n=3, group="Object Transforms", keys=None, interp=interp,
                     grip=grip, info=dict(grip=ch["bone"])),
                dict(path="rotation_quaternion", n=4, group="Object Transforms", keys=None, interp=interp,
                     grip=grip, info=dict(grip=ch["bone"]))]

    fields(ch, where, "property", "bone keys samples format order interpolation")
    prop = ch["property"]
    need(prop in ("location", "rotation"), f"{where}: property must be 'location', 'rotation' or 'grip'")
    if "bone" in ch:
        need(obj.type == "ARMATURE", f"{where}: bone channels need an armature slot target")
        need(isinstance(ch["bone"], str), f"{where}: bone must be a string")
        pb = obj.pose.bones.get(ch["bone"])
        need(pb is not None, f"{where}: Unknown bone {ch['bone']!r} on {obj.name!r}")
        check_constraints_bone(obj, pb, where)
        prefix, group, rmode, holder = f'pose.bones["{esc(pb.name)}"].', pb.name, pb.rotation_mode, pb
        if prop == "location":
            unit_scale(obj, where)
    else:
        for c in obj.constraints:
            need(not (c.enabled and c.influence > 0),
                 f"{where}: object {obj.name!r} has an active constraint {c.name!r} ({c.type})")
        prefix, group, rmode, holder = "", "Object Transforms", obj.rotation_mode, obj
        if prop == "location" and obj.parent:
            unit_scale(obj.parent, where)
        need(all(close(x, 0) for x in obj.delta_location) and obj.delta_rotation_quaternion == Quaternion(),
             f"{where}: {obj.name!r} has delta transforms")
    interp = interp_of(ch, a["spec"], where)
    if prop == "location":
        need("format" not in ch and "order" not in ch, f"{where}: format/order apply to rotation only")
        keys = frames_keys(ch, where, rng, loop, lambda v, w: [x * ctx.length for x in vec(v, 3, w)])
        if loop:
            keys = keys + [(rng[1], keys[0][1])]
        path, n, info = prefix + "location", 3, {}
    else:
        need(rmode == "QUATERNION", f"{where}: {holder.name!r} rotation_mode is {rmode}; set it to QUATERNION "
             "on the copy before authoring (the tool will not change modes)")
        qkeys = frames_keys(ch, where, rng, loop, rot_value_fn(ch, ctx, where))
        qkeys, flips, neg = continuous(qkeys, loop, rng[1])
        keys = [(f, list(q)) for f, q in qkeys]
        path, n, info = prefix + "rotation_quaternion", 4, dict(sign_flips=flips, loop_closes_negated=neg)
    check_driver(obj, path, n, where)
    return [dict(path=path, n=n, group=group, keys=keys, interp=interp, info=info)]


def rotation_ok(obj, where):
    need(all(close(x, 0) for x in obj.delta_location) and obj.delta_rotation_quaternion == Quaternion(),
         f"{where}: {obj.name!r} has delta transforms")
    need(obj.rotation_mode == "QUATERNION", f"{where}: {obj.name!r} rotation_mode is {obj.rotation_mode}; "
         "set it to QUATERNION on the copy before authoring")
    for c in obj.constraints:
        need(not (c.enabled and c.influence > 0), f"{where}: object {obj.name!r} has an active constraint {c.name!r}")
    return True


def parse(spec, scene, verify=False):
    ctx = Ctx(spec, scene, verify)
    plan, names = [], set()
    for ai, a in enumerate(spec["actions"]):
        w = f"actions[{ai}]"
        fields(a, w, "name kind range slots", "replace interpolation")
        name = a["name"]
        need(isinstance(name, str) and name and len(name) <= 63, f"{w}: invalid name")
        need(name not in names, f"{w}: duplicate action name {name!r}")
        names.add(name)
        w = f"action {name!r}"
        need(a["kind"] in ("loop", "one_shot"), f"{w}: kind must be 'loop' or 'one_shot'")
        rng = vec(a["range"], 2, f"{w}.range")
        need(rng[1] - rng[0] >= 2, f"{w}: range too short")
        replace = a.get("replace", False)
        need(type(replace) == bool, f"{w}: replace must be true/false")
        old = bpy.data.actions.get(name)
        if old is not None and not verify:
            need(replace, f"{w}: an action with this name already exists; refusing to overwrite. "
                 "Choose a new name, or set replace:true for an action this tool authored")
            need(old.library is None and old.get(MARKER), f"{w}: existing action was not authored by this tool; "
                 "refusing to replace it")
            need(all(not s.users() for s in old.slots) and old.users == int(old.use_fake_user),
                 f"{w}: existing action is in use ({old.users} users); unassign it on a copy first")
        act = dict(name=name, range=rng, loop=a["kind"] == "loop", spec=a, slots=[], replace=old is not None)
        need(isinstance(a["slots"], list) and a["slots"], f"{w}: slots must be a non-empty list")
        idents, owners = set(), set()
        for si, s in enumerate(a["slots"]):
            sw = f"{w}.slots[{si}]"
            need(isinstance(s, dict) and (("object" in s) != ("shape_keys" in s)),
                 f"{sw}: give exactly one of object or shape_keys")
            kind = "OBJECT" if "object" in s else "KEY"
            fields(s, sw, ("object" if kind == "OBJECT" else "shape_keys") + " slot channels")
            target = s["object" if kind == "OBJECT" else "shape_keys"]
            obj = resolve_object(ctx, target, sw)
            if kind == "KEY":
                owner = getattr(obj.data, "shape_keys", None)
                need(owner is not None and owner.use_relative, f"{sw}: {target!r} has no relative shape keys")
            else:
                owner = obj
            need(isinstance(s["slot"], str) and s["slot"] and len(s["slot"]) <= 60, f"{sw}: invalid slot name")
            ident = ("OB" if kind == "OBJECT" else "KE") + s["slot"]
            need(ident not in idents, f"{sw}: duplicate slot {ident}")
            need(owner not in owners, f"{sw}: {target!r} already has a slot in this action")
            idents.add(ident)
            owners.add(owner)
            slot = dict(kind=kind, target=target, obj=obj, owner=owner, name=s["slot"], ident=ident, channels=[])
            need(isinstance(s["channels"], list) and s["channels"], f"{sw}: channels must be a non-empty list")
            paths = set()
            for ci, ch in enumerate(s["channels"]):
                for c in parse_channel(ctx, act, slot, ch, f"{sw}.channels[{ci}]"):
                    need(c["path"] not in paths, f"{sw}: channel {c['path']} given twice")
                    paths.add(c["path"])
                    slot["channels"].append(c)
            act["slots"].append(slot)
        for slot in act["slots"]:
            for c in slot["channels"]:
                if "grip" in c:
                    src = c["grip"]["source_slot"]
                    match = [x for x in act["slots"] if x["kind"] == "OBJECT" and x["name"] == src]
                    need(match and match[0]["obj"] == c["grip"]["rig"],
                         f"{w}: grip source_slot {src!r} must be this action's slot on {c['grip']['rig'].name!r}")
        plan.append(act)
    return ctx, plan


# ---------------------------------------------------------------- fingerprints

def fcurves_of(action):
    for layer in action.layers:
        for strip in layer.strips:
            for bag in strip.channelbags:
                for fc in bag.fcurves:
                    yield bag.slot, fc


def fingerprint(action):
    h = hashlib.sha256()
    h.update(repr((action.use_frame_range, tuple(action.frame_range), action.use_cyclic,
                   [(s.identifier, s.target_id_type) for s in action.slots])).encode())
    for slot, fc in sorted(fcurves_of(action), key=lambda t: (t[0].identifier, t[1].data_path, t[1].array_index)):
        h.update(repr((slot.identifier, fc.data_path, fc.array_index, fc.mute,
                       [(tuple(k.co), k.interpolation, tuple(k.handle_left), tuple(k.handle_right))
                        for k in fc.keyframe_points], [m.type for m in fc.modifiers])).encode())
    return h.hexdigest()[:16]


def driver_census(ids):
    out = {}
    for idb in ids:
        ad = getattr(idb, "animation_data", None)
        if ad and ad.drivers:
            out[f"{type(idb).__name__}:{idb.name}"] = sorted(
                f"{d.data_path}[{d.array_index}]:{d.driver.type}" for d in ad.drivers)
    return out


def local_ids():
    return [i for coll in (bpy.data.objects, bpy.data.shape_keys, bpy.data.armatures, bpy.data.meshes)
            for i in coll if i.library is None]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------- binding helpers

def snapshot_bindings(owners):
    state = {}
    for o in owners:
        ad = o.animation_data
        state[o] = None if ad is None else (ad.action, ad.action_slot, ad.use_nla, ad.action_influence,
                                            ad.action_blend_type, ad.last_slot_identifier)
    return state


def restore_bindings(state):
    for o, st in state.items():
        if st is None:
            if o.animation_data:
                o.animation_data_clear()
            continue
        ad = o.animation_data
        ad.action = st[0]
        if st[0]:
            ad.action_slot = st[1]
        ad.use_nla, ad.action_influence, ad.action_blend_type, ad.last_slot_identifier = st[2:]


TRANSFORM = ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle", "scale")


def capture_values(owners):
    """Raw channel values that an unassigned action leaves behind; restored between tests."""
    out = []
    for o in owners:
        holders = []
        if isinstance(o, bpy.types.Object):
            holders.append(o)
            if o.pose:
                holders.extend(o.pose.bones)
            for h in holders:
                out.append((h, {p: tuple(getattr(h, p)) for p in TRANSFORM}))
        elif isinstance(o, bpy.types.Key):
            out.extend((kb, {"value": kb.value}) for kb in o.key_blocks)
    return out


def restore_values(saved):
    for h, vals in saved:
        for p, v in vals.items():
            setattr(h, p, v)


def assign(owner, action, slot):
    ad = owner.animation_data_create()
    need(not ad.use_tweak_mode, f"{owner.name}: leave NLA tweak mode first")
    ad.use_nla = False
    ad.action = action
    ad.action_slot = slot
    ad.action_influence = 1.0
    ad.action_blend_type = "REPLACE"


def animated_owners(scene):
    out = set()
    for o in scene.objects:
        for idb in (o, o.data, getattr(o.data, "shape_keys", None)):
            if idb is not None and getattr(idb, "animation_data", None) is not None:
                out.add(idb)
    return out


# ---------------------------------------------------------------- writing

def write_channel(bag, c, loop):
    curves = []
    for i in range(c["n"]):
        fc = bag.fcurves.new(c["path"], index=i, group_name=c["group"])
        pts = fc.keyframe_points
        pts.add(len(c["keys"]))
        pts.foreach_set("co", [x for f, v in c["keys"] for x in (f, v[i])])
        for k in pts:
            k.interpolation = c["interp"]
            k.handle_left_type = k.handle_right_type = "AUTO_CLAMPED"
        if loop and not c["info"].get("loop_closes_negated"):
            fc.modifiers.new("CYCLES")  # cycle-aware auto handles; playback repeats
        fc.update()
        curves.append(fc)
    return curves


def bake_grip(scene, action, slots_by_name, c):
    g = c["grip"]
    rig, pb_name = g["rig"], g["bone"]
    state = snapshot_bindings({rig})
    values = capture_values({rig})
    frame = scene.frame_current, scene.frame_subframe
    keys_loc, keys_rot, prev = [], [], None
    try:
        assign(rig, action, slots_by_name[g["source_slot"]])
        for f in g["frames"]:
            scene.frame_set(int(math.floor(f)), subframe=f - math.floor(f))
            world = rig.matrix_world @ rig.pose.bones[pb_name].matrix @ g["offset"]
            loc, rot, _ = world.decompose()
            if prev is not None and prev.dot(rot) < 0:
                rot.negate()
            prev = rot
            keys_loc.append((f, list(loc)))
            keys_rot.append((f, list(rot)))
    finally:
        restore_bindings(state)
        restore_values(values)
        scene.frame_set(frame[0], subframe=frame[1])
    return keys_loc, keys_rot


def apply(spec, args):
    scene = bpy.context.scene
    src = Path(bpy.data.filepath)
    out = args.out.resolve()
    need(out.suffix == ".blend", "--out must end in .blend")
    need(not out.exists(), f"--out {out.name} already exists; refusing to overwrite")
    need(out != src.resolve(), "--out must differ from the loaded file")
    need(out.parent.is_dir(), "--out folder does not exist")
    src_hash = sha(src)
    _, plan = parse(spec, scene)   # validates everything before any change
    replaced = {a["name"] for a in plan if a["replace"]}
    before = {a.name: fingerprint(a) for a in bpy.data.actions}
    drivers_before = driver_census(local_ids())
    for a in plan:
        if a["replace"]:
            bpy.data.actions.remove(bpy.data.actions[a["name"]])
    report = dict(source=src.name, source_sha256=src_hash, blender=bpy.app.version_string, actions=[])
    for a in plan:
        act = bpy.data.actions.new(a["name"])
        need(act.name == a["name"], f"Could not create action {a['name']!r}")
        act[MARKER] = FORMAT
        act.use_fake_user = True
        act.use_frame_range = True
        act.frame_start, act.frame_end = a["range"]
        act.use_cyclic = a["loop"]
        strip = act.layers.new("Layer").strips.new(type="KEYFRAME")
        slots, rows = {}, []
        for s in a["slots"]:
            slot = act.slots.new(id_type=s["kind"], name=s["name"])
            need(slot.identifier == s["ident"], f"Slot {s['ident']} became {slot.identifier}")
            slots[s["name"]] = slot
        for s in a["slots"]:
            bag = strip.channelbags.new(slots[s["name"]])
            for c in s["channels"]:
                if "grip" in c and c["keys"] is None:
                    loc, rot = bake_grip(scene, act, slots, c)
                    for cc in s["channels"]:
                        if cc.get("grip") is c["grip"]:
                            cc["keys"] = loc if cc["path"] == "location" else rot
                            if a["loop"] and cc["path"] != "location":
                                cc["info"]["loop_closes_negated"] = Quaternion(rot[0][1]).dot(Quaternion(rot[-1][1])) < 0
                write_channel(bag, c, a["loop"])
                rows.append(dict(slot=s["ident"], path=c["path"], keys=len(c["keys"]), **c["info"]))
        report["actions"].append(dict(name=act.name, kind="loop" if a["loop"] else "one_shot",
                                      range=a["range"], playback=[a["range"][0], a["range"][1] - 1] if a["loop"] else a["range"],
                                      slots=sorted(slots[n].identifier for n in slots), channels=rows))
    for name, fp in before.items():
        if name not in replaced:
            need(fingerprint(bpy.data.actions[name]) == fp, f"Pre-existing action {name!r} changed")
    need(driver_census(local_ids()) == drivers_before, "Driver set changed")
    for a in plan:
        need(all(not s.users() for s in bpy.data.actions[a["name"]].slots), "New action unexpectedly assigned")
    bpy.ops.wm.save_as_mainfile(filepath=str(out), copy=True, compress=False)
    need(out.is_file() and out.stat().st_size > 0, "Save produced no file")
    need(sha(src) == src_hash, "Loaded source file changed on disk")
    report.update(out=out.name, out_sha256=sha(out), preserved_actions=sorted(set(before) - replaced),
                  replaced_actions=sorted(replaced))
    return report


# ---------------------------------------------------------------- verification

def owner_value(owner, path, i):
    return owner.path_resolve(path)[i] if path.endswith(("location", "rotation_quaternion")) else owner.path_resolve(path)


def verify_curve(name, fc, channel, loop):
    """Check the interpolation, handles and modifiers produced by write_channel."""
    label = f"{name}: {fc.data_path}[{fc.array_index}]"
    points = fc.keyframe_points
    need(points and not fc.mute and not (fc.group and fc.group.mute), f"{label} missing or muted keys")
    need(all(k.interpolation == channel["interp"] for k in points),
         f"{label} interpolation differs from {channel['interp']}")
    if channel["interp"] == "BEZIER":
        need(all(k.handle_left_type == k.handle_right_type == "AUTO_CLAMPED" for k in points),
             f"{label} expected AUTO_CLAMPED Bezier handles")
    cyclic = loop and not channel["info"].get("loop_closes_negated")
    need(len(fc.modifiers) == int(cyclic), f"{label} unexpected number of modifiers")
    if cyclic:
        m = fc.modifiers[0]
        need(m.type == "CYCLES" and not m.mute and not m.use_restricted_range and not m.use_influence
             and m.mode_before == m.mode_after == "REPEAT" and m.cycles_before == m.cycles_after == 0,
             f"{label} expected unrestricted repeating Cycles modifier")
    if "grip" in channel:
        need([k.co.x for k in points] == [key_time(f) for f in channel["grip"]["frames"]],
             f"{label} grip bake frame grid differs")


def verify(spec, args):
    scene = bpy.context.scene
    need(args.source and args.source.is_file(), "--verify needs --source (the untouched pre-authoring file)")
    need(math.isfinite(args.grip_tolerance_m) and args.grip_tolerance_m >= 0, "Invalid grip distance limit")
    need(0 <= args.grip_tolerance_deg <= 180, "Grip angle limit must be between 0 and 180 degrees")
    _, plan = parse(spec, scene, verify=True)
    rep = dict(file=Path(bpy.data.filepath).name, blender=bpy.app.version_string, actions=[])
    tol = args.tolerance
    # Compare against the source by linking its actions and objects (never saved).
    local_drv = driver_census(local_ids())
    with bpy.data.libraries.load(str(args.source.resolve()), link=True) as (src, dst):
        dst.actions = list(src.actions)
        dst.objects = list(src.objects)
    lib = next(l for l in bpy.data.libraries if Path(bpy.path.abspath(l.filepath)).resolve() == args.source.resolve())
    src_actions = {a.name: a for a in bpy.data.actions if a.library == lib}
    linked_ids = [i for coll in (bpy.data.objects, bpy.data.shape_keys, bpy.data.armatures, bpy.data.meshes)
                  for i in coll if i.library == lib]
    need(driver_census(linked_ids) == local_drv, "Drivers differ from the source file")
    rep["drivers"] = local_drv
    rep["scripted_drivers"] = [k for k, v in local_drv.items() if any(x.endswith(":SCRIPTED") for x in v)]
    authored = {a["name"] for a in plan}
    local_actions = {a.name: a for a in bpy.data.actions if a.library is None}
    need(set(local_actions) == set(src_actions) | authored,
         f"Unexpected action set {sorted(set(local_actions) ^ (set(src_actions) | authored))}")
    rep["preserved"] = {}
    for name, sa in src_actions.items():
        if name in authored:
            continue
        need(fingerprint(local_actions[name]) == fingerprint(sa), f"Pre-existing action {name!r} differs from source")
        rep["preserved"][name] = fingerprint(sa)

    owners = animated_owners(scene) | {s["owner"] for a in plan for s in a["slots"]}
    state = snapshot_bindings(owners)
    values = capture_values(owners)
    frame0 = scene.frame_current, scene.frame_subframe
    try:
        for a in plan:  # each action starts from the saved pose, not the previous test's leftovers
            restore_values(values)
            rep["actions"].append(verify_action(scene, a, local_actions[a["name"]], owners, tol,
                                                args.grip_tolerance_m, args.grip_tolerance_deg))
    finally:
        restore_bindings(state)
        restore_values(values)
        scene.frame_set(frame0[0], subframe=frame0[1])
    after = snapshot_bindings(owners)
    need(after == state, "Bindings did not restore")
    return rep


def verify_action(scene, a, act, owners, tol, grip_tol, angle_tol):
    name, (first, last), loop = a["name"], a["range"], a["loop"]
    need(act.get(MARKER) == FORMAT and act.use_fake_user, f"{name}: missing marker or fake user")
    need(act.use_frame_range and close(act.frame_range[0], first) and close(act.frame_range[1], last)
         and act.use_cyclic == loop, f"{name}: frame range or cyclic flag wrong")
    row = dict(name=name, loop=loop, range=[first, last], slots={}, max_key_error=0.0, max_frame_roundoff=0.0, max_override_error=0.0)
    slots = {s.identifier: s for s in act.slots}
    need(set(slots) == {s["ident"] for s in a["slots"]}, f"{name}: slot set {sorted(slots)}")
    stored = {}
    for slot, fc in fcurves_of(act):
        stored[(slot.identifier, fc.data_path, fc.array_index)] = fc
    expect = {(s["ident"], c["path"], i) for s in a["slots"] for c in s["channels"] for i in range(c["n"])}
    need(set(stored) == expect, f"{name}: channel set differs: {sorted(set(stored) ^ expect)}")
    for s in a["slots"]:
        sl = slots[s["ident"]]
        need(sl.target_id_type == s["kind"] and not sl.users(), f"{name}/{s['ident']}: wrong type or assigned on open")
        for c in s["channels"]:
            fcs = [stored[(s["ident"], c["path"], i)] for i in range(c["n"])]
            # The apply pass knows the sign when baking a grip. Reconstruct it from the
            # stored quaternion so a full turn has the same Cycles exception on reopen.
            if loop and "grip" in c and c["n"] == 4:
                need(all(fc.keyframe_points for fc in fcs), f"{name}: missing grip rotation keys")
                c["info"]["loop_closes_negated"] = sum(
                    fc.keyframe_points[0].co.y * fc.keyframe_points[-1].co.y for fc in fcs) < 0
            for fc in fcs:
                verify_curve(name, fc, c, loop)
            if c["keys"] is not None:
                for i, fc in enumerate(fcs):
                    got = [tuple(k.co) for k in fc.keyframe_points]
                    need(len(got) == len(c["keys"]), f"{name}: {c['path']}[{i}] key count")
                    for (f, v), (gf, gv) in zip(c["keys"], got):
                        expected_time = key_time(f)
                        row["max_frame_roundoff"] = max(row["max_frame_roundoff"], abs(f - expected_time))
                        need(gf == expected_time, f"{name}: {c['path']}[{i}] frame {gf!r}, expected {expected_time!r}")
                        err = abs(v[i] - gv)
                        row["max_key_error"] = max(row["max_key_error"], err)
                        need(err <= 1e-5, f"{name}: {c['path']}[{i}] key at {f:g} stored as ({gf:g},{gv:g})")
            if c["n"] == 4:  # quaternion hemisphere continuity on stored keys
                ks = list(zip(*[[k.co[1] for k in fc.keyframe_points] for fc in fcs]))
                for q0, q1 in zip(ks, ks[1:]):
                    need(sum(x * y for x, y in zip(q0, q1)) >= 0, f"{name}: {c['path']} hemisphere jump")
            if loop:
                for fc in fcs:
                    k = fc.keyframe_points
                    need(close(k[-1].co[0], last), f"{name}: {fc.data_path} missing loop duplicate")
                    if not c["info"].get("loop_closes_negated"):
                        need(close(k[0].co[1], k[-1].co[1], 1e-6), f"{name}: {fc.data_path} loop duplicate differs")
    # Evaluate with only this action's slots active.
    for o in owners:
        if o.animation_data:
            o.animation_data.action = None
            o.animation_data.use_nla = False
    for s in a["slots"]:
        assign(s["owner"], act, slots[s["ident"]])
    frames = sorted({round(first + i * 0.5, 3) for i in range(int((last - first) * 2) + 1)} |
                    {f for s in a["slots"] for c in s["channels"] for f, _ in c["keys"] or []} |
                    {f for s in a["slots"] for c in s["channels"] if "grip" in c for f in c["grip"]["frames"]})
    grip_err, grip_ang = 0.0, 0.0
    snaps, peaks = {}, {}
    for f in frames:
        scene.frame_set(int(math.floor(f)), subframe=f - math.floor(f))
        for s in a["slots"]:
            owner = s["owner"]
            for c in s["channels"]:
                for i in range(c["n"]):
                    fc = stored[(s["ident"], c["path"], i)]
                    val = owner_value(owner, c["path"], i)
                    if s["kind"] == "KEY" and val > peaks.get(c["group"], (-1, -math.inf))[1] + 1e-9:
                        peaks[c["group"]] = (f, val)
                    need(abs(val - fc.evaluate(f)) <= 1e-5, f"{name}: {c['path']}[{i}] not delivered at {f:g}")
                if "grip" in c and c["path"] == "location":
                    g = c["grip"]
                    want = g["rig"].matrix_world @ g["rig"].pose.bones[g["bone"]].matrix @ g["offset"]
                    have = s["obj"].matrix_world
                    unit = scene.unit_settings.scale_length
                    grip_err = max(grip_err, (want.translation - have.translation).length * unit)
                    d = want.to_quaternion().rotation_difference(have.to_quaternion())
                    angle = 2 * math.atan2(math.hypot(d.x, d.y, d.z), abs(d.w))
                    grip_ang = max(grip_ang, math.degrees(angle))
            if s["kind"] == "OBJECT" and s["obj"].type == "ARMATURE":
                rig = s["obj"]
                for c in s["channels"]:
                    if c["path"].startswith("pose.bones"):
                        pb = rig.pose.bones[c["info"].get("bone") or c["group"]]
                        par = pb.parent
                        expect_m = pb.bone.convert_local_to_pose(
                            pb.matrix_basis, pb.bone.matrix_local,
                            parent_matrix=par.matrix if par else Matrix(),
                            parent_matrix_local=par.bone.matrix_local if par else Matrix())
                        err = max(abs(x - y) for r1, r2 in zip(expect_m, pb.matrix) for x, y in zip(r1, r2))
                        row["max_override_error"] = max(row["max_override_error"], err)
                        need(err <= tol, f"{name}: bone {pb.name} evaluated pose overridden at {f:g} ({err:.3g})")
        if f in (first, last):
            snaps[f] = {s["ident"]: [owner_value(s["owner"], c["path"], i)
                                     for c in s["channels"] for i in range(c["n"])] for s in a["slots"]}
            snaps[f]["_world"] = {s["obj"].name: [x for r in s["obj"].matrix_world for x in r] for s in a["slots"]}
            for s in a["slots"]:
                if s["obj"].type == "ARMATURE":
                    snaps[f]["_world"].update({pb.name: [x for r in pb.matrix for x in r] for pb in s["obj"].pose.bones})
    if loop:
        seam = max(abs(x - y) for k in snaps[first]["_world"] for x, y in
                   zip(snaps[first]["_world"][k], snaps[last]["_world"][k]))
        row["loop_seam_matrix_error"] = seam
        need(seam <= tol, f"{name}: loop seam differs by {seam:.3g}")
    for s in a["slots"]:
        s["owner"].animation_data.action = None
    row["sampled_frames"] = len(frames)
    if grip_err or any("grip" in c for s in a["slots"] for c in s["channels"]):
        row["grip_max_position_error_m"] = grip_err
        row["grip_max_angle_error_deg"] = grip_ang
        row.update(grip_tolerance_m=grip_tol, grip_tolerance_deg=angle_tol)
        need(grip_err <= grip_tol, f"{name}: grip drifts {grip_err:.4g} m from the hand (limit {grip_tol})")
        need(grip_ang <= angle_tol, f"{name}: grip rotation error {grip_ang:.4g} deg (limit {angle_tol})")
    if peaks:
        row["shape_peaks"] = {k: {"frame": f, "value": round(v, 6)} for k, (f, v) in sorted(peaks.items())}
    row["slots"] = {s["ident"]: len(s["channels"]) for s in a["slots"]}
    return row


# ---------------------------------------------------------------- main

def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--spec", type=Path, required=True)
    p.add_argument("--out", type=Path)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--verify", action="store_true")
    p.add_argument("--source", type=Path)
    p.add_argument("--tolerance", type=float, default=1e-5, help="matrix tolerance for verify")
    p.add_argument("--grip-tolerance-m", type=float, default=0.001, help="max prop drift from its grip, metres")
    p.add_argument("--grip-tolerance-deg", type=float, default=1.0, help="max prop rotation error, degrees")
    args = p.parse_args(argv)
    report = dict(ok=False, mode="verify" if args.verify else "apply")
    try:
        need(bpy.app.background and bpy.data.filepath, "Run in background with a saved .blend loaded")
        need(bpy.app.version >= (5, 3, 0), f"Needs Blender 5.3+, got {bpy.app.version_string}")
        need(args.report.suffix == ".json" and not args.report.exists(), "--report must be a new .json path")
        need(args.verify or args.out, "apply needs --out")
        need(not (args.verify and args.out), "--verify does not write a .blend")
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
        report.update(verify(spec, args) if args.verify else apply(spec, args))
        report["ok"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        print("ACTION AUTHOR FAIL:", report["error"])
        raise
    finally:
        if args.report and not args.report.exists():
            args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print("ACTION AUTHOR PASS", report["mode"])


if __name__ == "__main__":
    main()
