"""Two-bone contact solver for Blender 5.3. World-space end targets (wrist, foot or a
calibrated grip point) and an elbow/knee pole become local quaternion keys for the upper,
lower and end bones, written as channels of an author_actions.py spec (action-author/1).

Solve (reads the loaded copy, never saves it; writes a new spec and a report):
  blender -b --factory-startup --disable-autoexec --python-exit-code 17 COPY.blend \
      --python arm_solve.py -- --solve contacts.json --author author_actions.py \
      [--into poses.json] --out-spec solved.json --report solve_report.json
Check (fresh process on the file author_actions.py wrote from solved.json):
  blender -b ... AUTHORED.blend --python arm_solve.py -- --check --solve contacts.json \
      --author author_actions.py --solve-report solve_report.json --report check.json

Exit code 17 means refused or failed; the report's "error" says why. See README.md.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

FORMAT = "arm-solve/1"
AXES = {"X": (1, 0, 0), "-X": (-1, 0, 0), "Z": (0, 0, 1), "-Z": (0, 0, -1)}
LENGTH = {"m": 1.0, "cm": 0.01}
ANGLE = {"deg": math.pi / 180, "rad": 1.0}
LIMITS = dict(max_extension=0.999, fold_margin=0.01, pole_min_deg=2.0,
              max_upper_twist_deg=120.0, residual_m=1e-5, residual_deg=1e-3)
OBJ_TRANSFORM = ("location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale",
                 "delta_location", "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale",
                 "matrix", "parent")
Y = Vector((0, 1, 0))


class SolveError(ValueError):
    pass


def need(ok, msg):
    if not ok:
        raise SolveError(msg)


def load_author(path):
    need(path and path.is_file(), "--author must name author_actions.py")
    spec = importlib.util.spec_from_file_location("author_actions_staged", str(path))
    mod = importlib.util.module_from_spec(spec)
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True   # leave the author's folder untouched
    try:
        spec.loader.exec_module(mod)   # top level only defines functions; main() is guarded
    finally:
        sys.dont_write_bytecode = keep
    for name in ("parse", "fields", "num", "vec", "rot_value_fn", "write_channel", "assign",
                 "snapshot_bindings", "restore_bindings", "capture_values", "restore_values",
                 "animated_owners", "check_constraints_bone", "fcurves_of", "FORMAT"):
        need(hasattr(mod, name), f"{path.name} lacks {name}; not a compatible author_actions.py")
    need(mod.FORMAT == "action-author/1", f"author format {mod.FORMAT!r} is not action-author/1")
    return mod


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def deg(rad):
    return math.degrees(rad)


def qangle(a, b):
    d = a.rotation_difference(b)
    return deg(2 * math.atan2(math.hypot(d.x, d.y, d.z), abs(d.w)))


def vangle(a, b):
    """Angle between vectors, accurate near 0 and 180 degrees (radians)."""
    return math.atan2(a.cross(b).length, a.dot(b))


def rigid(m):
    """Location and normalized rotation of a 4x4 (drops a uniform scale)."""
    return Matrix.LocRotScale(m.translation, m.to_quaternion().normalized(), None)


def eval_frame(scene, f):
    scene.frame_set(int(math.floor(f)), subframe=f - math.floor(f))


def flist(v):
    return [float(x) for x in v]


# ---------------------------------------------------------------- spec

class NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def parse_solve(spec, A, scene):
    A.fields(spec, "solve", "format units armature action chains", "limits")
    need(spec["format"] == FORMAT, f"solve: format must be {FORMAT!r}")
    u = spec["units"]
    A.fields(u, "units", "length angle")
    need(u["length"] in LENGTH, f"units.length must be one of {sorted(LENGTH)}")
    need(u["angle"] in ANGLE, f"units.angle must be one of {sorted(ANGLE)}")
    ns = NS(length=LENGTH[u["length"]] / scene.unit_settings.scale_length, angle=ANGLE[u["angle"]],
            unit=u["length"])
    rig = scene.objects.get(spec["armature"]) if isinstance(spec["armature"], str) else None
    need(rig is not None and rig.type == "ARMATURE", f"armature {spec['armature']!r} is not an armature in the scene")
    need(rig.library is None and rig.override_library is None, f"{rig.name!r} is linked or overridden")
    act = spec["action"]
    A.fields(act, "action", "name kind range slot", "interpolation")
    need(isinstance(act["name"], str) and act["name"], "action.name must be a string")
    need(act["kind"] in ("loop", "one_shot"), "action.kind must be 'loop' or 'one_shot'")
    need(isinstance(act["slot"], str) and act["slot"], "action.slot must be a string")
    rng = A.vec(act["range"], 2, "action.range")
    lim = dict(LIMITS)
    if "limits" in spec:
        A.fields(spec["limits"], "limits", "", " ".join(LIMITS))
        lim.update({k: A.num(v, f"limits.{k}") for k, v in spec["limits"].items()})
    need(0 < lim["max_extension"] < 1, "limits.max_extension must be in (0, 1)")
    need(0 <= lim["fold_margin"] < 0.5 and 0 < lim["pole_min_deg"] < 90, "limits out of range")
    need(lim["residual_m"] > 0 and lim["residual_deg"] > 0, "residual limits must be positive")
    chains = [parse_chain(ch, i, A, ns, rig, act, rng, scene) for i, ch in enumerate(spec["chains"])]
    need(chains, "chains: expected a non-empty list")
    used = [b for c in chains for b in (c["upper"], c["lower"], c["end"])]
    need(len(used) == len(set(used)), "chains share a bone")
    props = [c["prop"]["object"] for c in chains if c["prop"]]
    need(len(props) == len(set(props)), "two chains drive the same prop")
    need(len({c["name"] for c in chains}) == len(chains), "duplicate chain name")
    return NS(rig=rig, action=act, range=rng, loop=act["kind"] == "loop", chains=chains, limits=lim, ns=ns)


def parse_rot(r, A, ns, where):
    A.fields(r, where, "format value", "order")
    return A.rot_value_fn(r, ns, where)(r["value"], where)


def parse_chain(ch, i, A, ns, rig, act, rng, scene):
    w = f"chains[{i}]"
    A.fields(ch, w, "name upper lower end hinge targets", "grip prop pole elbow_deg interpolation")
    pbs = rig.pose.bones
    for k in ("upper", "lower", "end"):
        need(isinstance(ch[k], str) and ch[k] in pbs, f"{w}: unknown bone {ch[k]!r} on {rig.name!r}")
    need(ch["hinge"] == "auto" or ch["hinge"] in AXES, f"{w}: hinge must be 'auto' or one of {sorted(AXES)}")
    out = dict(name=ch["name"], upper=ch["upper"], lower=ch["lower"], end=ch["end"], hinge=ch["hinge"],
               grip=None, prop=None, elbow=None, interp=ch.get("interpolation"), where=w)
    if "grip" in ch:
        g = ch["grip"]
        if isinstance(g, dict) and "from_object" in g:
            A.fields(g, f"{w}.grip", "from_object")
            out["grip"] = dict(from_object=g["from_object"])
        else:
            A.fields(g, f"{w}.grip", "offset_location offset_rotation")
            loc = Vector(A.vec(g["offset_location"], 3, f"{w}.grip.offset_location")) * ns.length
            out["grip"] = dict(matrix=Matrix.LocRotScale(loc, parse_rot(g["offset_rotation"], A, ns,
                                                                       f"{w}.grip.offset_rotation"), None))
    if "prop" in ch:
        p = ch["prop"]
        A.fields(p, f"{w}.prop", "object slot", "step")
        need(isinstance(p["object"], str) and isinstance(p["slot"], str) and p["slot"], f"{w}.prop: names must be strings")
        need(p["slot"] != act["slot"], f"{w}.prop: slot name must differ from the armature slot")
        step = A.num(p.get("step", 1), f"{w}.prop.step")
        need(step > 0, f"{w}.prop.step must be positive")
        out["prop"] = dict(object=p["object"], slot=p["slot"], step=step)
    if "elbow_deg" in ch:
        lo, hi = A.vec(ch["elbow_deg"], 2, f"{w}.elbow_deg")
        need(0 <= lo < hi <= 180, f"{w}.elbow_deg must be [min, max] within 0..180")
        out["elbow"] = (lo, hi)
    default_pole = Vector(A.vec(ch["pole"], 3, f"{w}.pole")) * ns.length if "pole" in ch else None
    tg = ch["targets"]
    need(isinstance(tg, list) and tg, f"{w}.targets: expected a non-empty list")
    targets = []
    for j, t in enumerate(tg):
        tw = f"{w}.targets[{j}]"
        A.fields(t, tw, "frame location rotation", "pole")
        f = A.num(t["frame"], f"{tw}.frame")
        loc = Vector(A.vec(t["location"], 3, f"{tw}.location")) * ns.length
        rot = parse_rot(t["rotation"], A, ns, f"{tw}.rotation")
        pole = Vector(A.vec(t["pole"], 3, f"{tw}.pole")) * ns.length if "pole" in t else default_pole
        need(pole is not None, f"{tw}: no pole (give chains[].pole or a per-target pole)")
        targets.append(dict(frame=f, world=Matrix.LocRotScale(loc, rot, None), pole=pole))
    fr = [t["frame"] for t in targets]
    need(all(b > a for a, b in zip(fr, fr[1:])), f"{w}: target frames must strictly increase")
    need(abs(fr[0] - rng[0]) < 1e-9, f"{w}: first target must be at the action start {rng[0]:g}")
    if act["kind"] == "loop":
        need(fr[-1] < rng[1] - 1e-9, f"{w}: a loop's last target must precede the duplicate frame {rng[1]:g}")
    else:
        need(abs(fr[-1] - rng[1]) < 1e-9, f"{w}: a one-shot needs a target at the action end {rng[1]:g}")
    out["targets"] = targets
    return out


# ---------------------------------------------------------------- rig checks

def bone_paths(names):
    return {f'pose.bones["{bpy.utils.escape_identifier(n)}"]' for n in names}


def touches(path, prefixes):
    return any(path.startswith(p) for p in prefixes)


def check_rig(P, A, scene):
    rig, lim = P.rig, P.limits
    s = rig.matrix_world.to_scale()
    need(rig.matrix_world.determinant() > 0, f"{rig.name!r} has a mirrored world transform; unsupported")
    need(max(s) - min(s) <= 1e-6 * max(s), f"{rig.name!r} has non-uniform world scale "
         f"{tuple(round(x, 5) for x in s)}; apply it on a copy first")
    obj = rig
    while obj is not None:
        need(not any(c.enabled and c.influence > 0 for c in obj.constraints),
             f"object {obj.name!r} has an active constraint; the armature transform must be static")
        ad = obj.animation_data
        if ad:
            need(not len(ad.nla_tracks), f"{obj.name!r} has NLA tracks; ambiguous parent animation, unsupported")
            for d in ad.drivers:
                need(d.data_path.split("[")[0] not in OBJ_TRANSFORM,
                     f"{obj.name!r} transform is driven ({d.data_path}); unsupported")
            if ad.action is not None:
                for slot, fc in A.fcurves_of(ad.action):
                    if ad.action_slot is not None and slot != ad.action_slot:
                        continue
                    need(fc.data_path.split("[")[0] not in OBJ_TRANSFORM,
                         f"object {obj.name!r} transform is animated by action {ad.action.name!r}; the "
                         "armature transform must be static")
        obj = obj.parent

    pbs = rig.pose.bones
    chain_bones = {b for c in P.chains for b in (c["upper"], c["lower"], c["end"])}
    ancestors = set()
    for c in P.chains:
        b = pbs[c["upper"]].parent
        while b is not None:
            ancestors.add(b.name)
            b = b.parent
    need(not (ancestors & chain_bones), "one chain is the parent of another; solve them in separate passes")
    P.ancestors = ancestors
    anc_paths, chain_paths = bone_paths(ancestors), bone_paths(chain_bones)
    ad = rig.animation_data
    if ad and ad.action is not None:
        for slot, fc in A.fcurves_of(ad.action):
            if ad.action_slot is not None and slot != ad.action_slot:
                continue
            need(not touches(fc.data_path, anc_paths), f"{rig.name!r} has assigned action {ad.action.name!r} "
                 f"animating {fc.data_path}; ambiguous parent animation (key parents in --into instead)")
    for owner in (rig, rig.data):
        oad = owner.animation_data
        if oad:
            for d in oad.drivers:
                need(not touches(d.data_path, anc_paths | chain_paths) and
                     not any(f'bones["{bpy.utils.escape_identifier(n)}"]' in d.data_path
                             for n in ancestors | chain_bones),
                     f"driver on {owner.name!r} {d.data_path}; driven chain or parent bones are unsupported")
    for name in sorted(ancestors | chain_bones):
        pb = pbs[name]
        A.check_constraints_bone(rig, pb, f"bone {name!r}")
        need(all(abs(x - 1) <= 1e-6 for x in pb.scale), f"bone {name!r} has pose scale {tuple(pb.scale)}; "
             "stretch and scale are unsupported")
        need(pb.bone.use_inherit_rotation, f"bone {name!r} does not inherit rotation; unsupported")
        need(not pb.bone.use_relative_parent, f"bone {name!r} uses a relative parent; unsupported")
    for name in sorted(chain_bones):
        pb = pbs[name]
        need(pb.rotation_mode == "QUATERNION", f"bone {name!r} rotation_mode is {pb.rotation_mode}; set QUATERNION "
             "on the copy first")
        need(pb.location.length <= 1e-9, f"bone {name!r} has a pose location offset; unsupported")
    for c in P.chains:
        geometry(c, rig)


def geometry(c, rig):
    w, pbs = c["where"], rig.pose.bones
    U, L, E = pbs[c["upper"]], pbs[c["lower"]], pbs[c["end"]]
    need(L.parent == U and E.parent == L, f"{w}: chain must be upper > lower > end by parenting")
    a, b = U.bone.length, L.bone.length
    tol = 1e-5 * (a + b)
    need((L.bone.head_local - U.bone.tail_local).length <= tol,
         f"{w}: {L.name!r} does not start at the tail of {U.name!r}; only connected chains are supported")
    need((E.bone.head_local - L.bone.tail_local).length <= tol,
         f"{w}: {E.name!r} does not start at the tail of {L.name!r}; only connected chains are supported")
    RL = U.bone.matrix_local.inverted() @ L.bone.matrix_local
    RE = L.bone.matrix_local.inverted() @ E.bone.matrix_local
    qRL = RL.to_quaternion()
    y_rest = qRL @ Y
    rest_bend = vangle(Y, y_rest)
    k_auto = Y.cross(y_rest).normalized() if rest_bend > math.radians(1) else None
    if c["hinge"] == "auto":
        need(k_auto is not None, f"{w}: the rest chain is straight ({deg(rest_bend):.2f} deg), so the hinge is "
             "ambiguous; give hinge as X, -X, Z or -Z in the lower bone's axes")
        kU = k_auto
    else:
        kU = qRL @ Vector(AXES[c["hinge"]])
        if k_auto is not None:
            need(deg(vangle(kU, k_auto)) <= 5, f"{w}: hinge {c['hinge']} disagrees with the rest bend axis by "
                 f"{deg(vangle(kU, k_auto)):.1f} deg; use hinge 'auto'")
    kU = (kU - Y * kU.dot(Y)).normalized()
    c.update(a=a, b=b, RL=RL, RE=RE, qRL=qRL, rest_bend=rest_bend, kU=kU, kL=qRL.inverted() @ kU)


def calibrate(c, rig, scene, A):
    """Grip offset in the end bone's pose space, armature units."""
    w, g = c["where"], c["grip"]
    if g is None:
        c["offset"], c["offset_source"] = Matrix(), "end bone head frame"
        return
    if "matrix" in g:
        c["offset"], c["offset_source"] = g["matrix"], "explicit"
        return
    obj = scene.objects.get(g["from_object"])
    need(obj is not None, f"{w}.grip: unknown object {g['from_object']!r}")
    need(obj.parent == rig and obj.parent_type == "BONE" and obj.parent_bone == c["end"],
         f"{w}.grip: {obj.name!r} must be bone-parented to {rig.name!r}:{c['end']} to calibrate a grip point")
    need(not any(x.enabled and x.influence > 0 for x in obj.constraints), f"{w}.grip: {obj.name!r} has a constraint")
    need(obj.animation_data is None or (obj.animation_data.action is None and not obj.animation_data.drivers
                                        and not len(obj.animation_data.nla_tracks)),
         f"{w}.grip: {obj.name!r} is animated; a calibration marker must be rigid")
    raw = (rig.matrix_world @ rig.pose.bones[c["end"]].matrix).inverted() @ obj.matrix_world
    need(all(abs(x - 1) <= 1e-5 for x in raw.to_scale()), f"{w}.grip: marker {obj.name!r} is scaled relative to the bone")
    c["offset"], c["offset_source"] = rigid(raw), f"calibrated from {obj.name}"
    c["marker"] = obj.name


# ---------------------------------------------------------------- parent evaluation

def base_parent_channels(P, A, base, scene):
    """Ancestor channels the base spec keys in this action's armature slot, parsed by the author."""
    if base is None:
        return []
    _, plan = A.parse(base, scene)
    out = []
    names = {f'pose.bones["{bpy.utils.escape_identifier(n)}"]' for n in P.ancestors}
    chain = {f'pose.bones["{bpy.utils.escape_identifier(b)}"]' for c in P.chains for b in (c["upper"], c["lower"], c["end"])}
    for a in plan:
        if a["name"] != P.action["name"]:
            continue
        need(a["loop"] == P.loop and all(abs(x - y) < 1e-9 for x, y in zip(a["range"], P.range)),
             f"base action {a['name']!r} kind/range differ from the solve spec")
        for s in a["slots"]:
            if s["kind"] != "OBJECT":
                continue
            for ch in s["channels"]:
                if s["obj"] == P.rig:
                    need(not touches(ch["path"], chain), f"base spec already keys {ch['path']}; a solved chain "
                         "bone may only be keyed by this solver")
                    if s["name"] == P.action["slot"] and touches(ch["path"], names):
                        out.append(ch)
            need(not any(c["prop"] and s["obj"].name == c["prop"]["object"] for c in P.chains),
                 f"base action already keys prop {s['obj'].name!r}")
            if s["obj"] == P.rig:
                need(s["name"] == P.action["slot"], f"base action uses slot {s['name']!r} for {P.rig.name!r}, "
                     f"not {P.action['slot']!r}")
    return out


class ParentPose:
    """Evaluates the armature with only the base spec's parent keys (written by the author)."""

    def __init__(self, P, A, channels, scene):
        self.P, self.A, self.scene = P, A, scene
        self.owners = A.animated_owners(scene) | {P.rig}
        self.state = A.snapshot_bindings(self.owners)
        self.values = A.capture_values(self.owners)
        self.frame = scene.frame_current, scene.frame_subframe
        self.act = None
        for o in self.owners:
            if o.animation_data:
                o.animation_data.action = None
                o.animation_data.use_nla = False
        if channels:
            name = "__arm_solve_parent_eval"
            need(name not in bpy.data.actions, f"action {name!r} already exists")
            self.act = bpy.data.actions.new(name)
            strip = self.act.layers.new("Layer").strips.new(type="KEYFRAME")
            slot = self.act.slots.new(id_type="OBJECT", name=P.action["slot"])
            bag = strip.channelbags.new(slot)
            for ch in channels:
                A.write_channel(bag, ch, P.loop)
            A.assign(P.rig, self.act, slot)
        self.source = (f"{len(channels)} parent channel(s) of base action {P.action['name']!r}, curves built by "
                       "author_actions.write_channel" if channels else "saved pose (no parent keys)")

    def close(self):
        A = self.A
        A.restore_bindings(self.state)
        A.restore_values(self.values)
        if self.act is not None:
            bpy.data.actions.remove(self.act)
        self.scene.frame_set(self.frame[0], subframe=self.frame[1])


# ---------------------------------------------------------------- solver

def solve_frame(c, rig, t, lim):
    w = c["where"]
    pbs = rig.pose.bones
    U = pbs[c["upper"]]
    W = rig.matrix_world
    s = W.to_scale()[0]
    Winv = W.inverted()
    par = U.parent
    P_U = (par.matrix @ par.bone.matrix_local.inverted() @ U.bone.matrix_local) if par else U.bone.matrix_local.copy()
    need(all(abs(x - 1) <= 1e-5 for x in P_U.to_scale()), f"{w}: parent chain of {U.name!r} is scaled at frame "
         f"{t['frame']:g}; stretch is unsupported")
    h = P_U.translation.copy()
    G = rigid(Winv @ t["world"])
    M_E = G @ c["offset"].inverted()
    wp = M_E.translation.copy()
    pole = Winv @ t["pole"]
    a, b = c["a"], c["b"]
    d = (wp - h).length
    fr = t["frame"]
    need(d <= (a + b) * (1 + 1e-9), f"{w}: frame {fr:g} target is unreachable: {d * s:.4f} > chain length "
         f"{(a + b) * s:.4f} (world units); stretch is unsupported")
    need(d <= lim["max_extension"] * (a + b), f"{w}: frame {fr:g} chain is {d / (a + b):.5f} extended, past "
         f"max_extension {lim['max_extension']}; near-straight singularity")
    need(d >= abs(a - b) + lim["fold_margin"] * (a + b), f"{w}: frame {fr:g} target is too close to the root "
         f"({d * s:.4f}); fold singularity")
    n = (wp - h) / d
    pv = pole - h
    need(pv.length > 1e-9, f"{w}: frame {fr:g} pole sits on the chain root")
    pang = deg(vangle(pv, n))
    need(lim["pole_min_deg"] <= pang <= 180 - lim["pole_min_deg"], f"{w}: frame {fr:g} pole is {pang:.3f} deg "
         "from the root-to-target axis; the bend plane is undefined")
    u = (pv - n * pv.dot(n)).normalized()
    x = (a * a - b * b + d * d) / (2 * d)
    r = math.sqrt(max(a * a - x * x, 0.0))
    e = h + n * x + u * r
    Yu, Yl = (e - h).normalized(), (wp - e).normalized()
    theta = vangle(Yu, Yl)
    kw = Yu.cross(Yl).normalized()
    if c["elbow"]:
        lo, hi = c["elbow"]
        need(lo - 1e-6 <= deg(theta) <= hi + 1e-6, f"{w}: frame {fr:g} bend {deg(theta):.2f} deg is outside "
             f"elbow_deg [{lo:g}, {hi:g}]")
    kU = c["kU"]
    local = Matrix((kU, Y, kU.cross(Y))).transposed()
    world = Matrix((kw, Yu, kw.cross(Yu))).transposed()
    R_U = (world @ local.transposed()).to_quaternion()
    q_hinge = Quaternion(c["kL"], theta - c["rest_bend"])
    R_L = R_U @ c["qRL"] @ q_hinge
    M_U = Matrix.LocRotScale(h, R_U, None)
    M_L = Matrix.LocRotScale(e, R_L, None)
    bU = (P_U.inverted() @ M_U)
    bL = ((M_U @ c["RL"]).inverted() @ M_L)
    bE = ((M_L @ c["RE"]).inverted() @ M_E)
    qU, qL, qE = (m.to_quaternion().normalized() for m in (bU, bL, bE))
    model_err = max(bU.translation.length, bL.translation.length, bE.translation.length)
    need(model_err <= 1e-6 * (a + b), f"{w}: frame {fr:g} internal model error {model_err:.3g}")
    twist = deg(2 * math.atan2(qU.y, qU.w))
    twist = (twist + 180) % 360 - 180
    need(abs(twist) <= lim["max_upper_twist_deg"], f"{w}: frame {fr:g} upper bone twists {twist:.1f} deg about "
         f"its axis (limit {lim['max_upper_twist_deg']:g}); check the hinge sign and pole")
    return dict(qU=qU, qL=qL, qE=qE, elbow=e, info=dict(
        frame=fr, extension=d / (a + b), bend_deg=deg(theta), pole_axis_deg=pang, upper_twist_deg=twist,
        end_local_deg=qangle(Quaternion(), qE), shoulder_world=flist(W @ h)))


def blender_residual(c, rig, t, sol, scene):
    """Set the solved basis, let Blender evaluate the pose, and measure the contact."""
    pbs = rig.pose.bones
    for name, q in ((c["upper"], sol["qU"]), (c["lower"], sol["qL"]), (c["end"], sol["qE"])):
        pbs[name].rotation_quaternion = q
    bpy.context.view_layer.update()
    W = rig.matrix_world
    have = W @ pbs[c["end"]].matrix @ c["offset"]
    unit = scene.unit_settings.scale_length
    perr = (have.translation - t["world"].translation).length * unit
    aerr = qangle(have.to_quaternion(), t["world"].to_quaternion())
    eerr = (pbs[c["lower"]].head - sol["elbow"]).length * W.to_scale()[0] * unit
    return perr, aerr, eerr


def continuous(qs):
    out = []
    for q in qs:
        q = q.copy()
        if out and out[-1].dot(q) < 0:
            q.negate()
        out.append(q)
    return out


def request(path):
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()


def calibration(c, rig, unit):
    """Independent of the keyed pose. Construct from the live rig and parsed request only."""
    scale = rig.matrix_world.to_scale()[0]
    axes = rig.data.bones[c["end"]].matrix_local.to_3x3()
    return dict(name=c["name"], bones=[c["upper"], c["lower"], c["end"]], keys=len(c["targets"]),
                lengths_m=[c["a"] * scale * unit, c["b"] * scale * unit], armature_scale=scale,
                rest_bend_deg=deg(c["rest_bend"]), hinge=c["hinge"], hinge_lower_local=flist(c["kL"]),
                end_rest_axes=[flist(r) for r in axes], offset_source=c["offset_source"],
                offset_matrix=[flist(r) for r in c["offset"]], marker=c.get("marker"), prop=c["prop"])


def matches(value, expected):
    """Allow float32 reevaluation noise, but reject malformed, nonfinite or partial records."""
    if isinstance(expected, float):
        return (type(value) in (int, float) and math.isfinite(value)
                and math.isclose(value, expected, rel_tol=1e-6, abs_tol=1e-6))
    if type(value) is not type(expected):
        return False
    if isinstance(expected, list):
        return len(value) == len(expected) and all(matches(x, y) for x, y in zip(value, expected))
    if isinstance(expected, dict):
        return value.keys() == expected.keys() and all(matches(value[k], v) for k, v in expected.items())
    return value == expected


def solve(args, A):
    scene = bpy.context.scene
    src = Path(bpy.data.filepath)
    src_hash = sha(src)
    out = args.out_spec.resolve()
    need(out.suffix == ".json" and not out.exists(), "--out-spec must be a new .json path")
    spec, digest = request(args.solve)
    base = json.loads(args.into.read_text(encoding="utf-8")) if args.into else None
    P = parse_solve(spec, A, scene)
    bpy.context.view_layer.update()
    check_rig(P, A, scene)
    for c in P.chains:
        calibrate(c, P.rig, scene, A)
        if c["prop"]:
            po = scene.objects.get(c["prop"]["object"])
            need(po is not None and po != P.rig, f"{c['where']}.prop: unknown object {c['prop']['object']!r}")
    parent_ch = base_parent_channels(P, A, base, scene)
    rep = dict(source=src.name, source_sha256=src_hash, solve_sha256=digest, blender=bpy.app.version_string,
               armature=P.rig.name, action=P.action["name"], action_spec=P.action, chains=[])
    pp = ParentPose(P, A, parent_ch, scene)
    try:
        rep["parent_pose"] = pp.source
        unit = scene.unit_settings.scale_length
        for c in P.chains:
            rows, sols, worst = [], [], [0.0, 0.0, 0.0]
            for t in c["targets"]:
                eval_frame(scene, t["frame"])
                sol = solve_frame(c, P.rig, t, P.limits)
                perr, aerr, eerr = blender_residual(c, P.rig, t, sol, scene)
                need(perr <= P.limits["residual_m"] and aerr <= P.limits["residual_deg"] and eerr <= P.limits["residual_m"],
                     f"{c['where']}: frame {t['frame']:g} Blender evaluates the solved pose {perr:.3g} m / "
                     f"{aerr:.3g} deg / elbow {eerr:.3g} m away from the model; an unsupported rig feature is "
                     "affecting the chain")
                worst = [max(worst[0], perr), max(worst[1], aerr), max(worst[2], eerr)]
                sols.append(sol)
                rows.append(sol["info"])
            c["solution"] = sols
            ex = [r["extension"] for r in rows]
            bend = [r["bend_deg"] for r in rows]
            tw = [r["upper_twist_deg"] for r in rows]
            rep["chains"].append(dict(
                **calibration(c, P.rig, unit),
                extension_range=[min(ex), max(ex)], bend_range_deg=[min(bend), max(bend)],
                upper_twist_range_deg=[min(tw), max(tw)],
                max_end_local_deg=max(r["end_local_deg"] for r in rows),
                min_pole_axis_deg=min(min(r["pole_axis_deg"], 180 - r["pole_axis_deg"]) for r in rows),
                blender_residual=dict(position_m=worst[0], angle_deg=worst[1], elbow_m=worst[2]),
                frames=rows))
    finally:
        pp.close()
    result = merge(P, A, base, scene)
    A.parse(result, scene)   # the author's own validation, before anything is written
    need(sha(src) == src_hash, "the loaded source changed on disk")
    out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    rep.update(out_spec=out.name, out_spec_sha256=sha(out), limits=P.limits)
    return rep


def merge(P, A, base, scene):
    if base is None:
        fps = scene.render.fps / scene.render.fps_base
        result = dict(format=A.FORMAT, units=dict(time="frame", length=P.ns.unit, angle="deg"),
                      fps=fps if fps != int(fps) else int(fps), actions=[])
    else:
        result = copy.deepcopy(base)
    unit_len = A.LENGTH[result["units"]["length"]] / scene.unit_settings.scale_length
    acts = [a for a in result["actions"] if a.get("name") == P.action["name"]]
    if acts:
        act = acts[0]
        need(act["kind"] == P.action["kind"] and act["range"] == P.action["range"],
             f"base action {act['name']!r} kind/range differ from the solve spec")
    else:
        act = dict(name=P.action["name"], kind=P.action["kind"], range=P.action["range"], slots=[])
        if "interpolation" in P.action:
            act["interpolation"] = P.action["interpolation"]
        result["actions"].append(act)
    slots = [s for s in act["slots"] if s.get("object") == P.rig.name]
    if slots:
        slot = slots[0]
    else:
        slot = dict(object=P.rig.name, slot=P.action["slot"], channels=[])
        act["slots"].append(slot)
    for c in P.chains:
        sols = c["solution"]
        frames = [t["frame"] for t in c["targets"]]
        for bone, key in ((c["upper"], "qU"), (c["lower"], "qL"), (c["end"], "qE")):
            qs = continuous([s[key] for s in sols])
            ch = dict(bone=bone, property="rotation", format="quat_wxyz",
                      keys=[[f, flist(q)] for f, q in zip(frames, qs)])
            if c["interp"]:
                ch["interpolation"] = c["interp"]
            slot["channels"].append(ch)
        if c["prop"]:
            need(not any(s.get("object") == c["prop"]["object"] for s in act["slots"]),
                 f"base action already has a slot for prop {c['prop']['object']!r}")
            off = c["offset"]
            r0, r1 = P.action["range"]
            act["slots"].append(dict(object=c["prop"]["object"], slot=c["prop"]["slot"], channels=[dict(
                property="grip", armature=P.rig.name, bone=c["end"], source_slot=P.action["slot"],
                offset_location=[x / unit_len for x in off.translation],
                offset_rotation=dict(format="quat_wxyz", value=flist(off.to_quaternion())),
                frames=dict(start=r0, end=r1, step=c["prop"]["step"]))]))
    return result


# ---------------------------------------------------------------- check

def check(args, A):
    scene = bpy.context.scene
    spec, digest = request(args.solve)
    srep = json.loads(args.solve_report.read_text(encoding="utf-8"))
    need(srep.get("ok") is True and srep.get("mode") == "solve", "--solve-report is not a successful solve report")
    need(srep.get("solve_sha256") == digest,
         "solve report does not match --solve bytes; rerun the solve with this request and solver")
    P = parse_solve(spec, A, scene)
    need(srep.get("action") == P.action["name"] and srep.get("armature") == P.rig.name
         and matches(srep.get("action_spec"), P.action), "solve report action or armature mismatch")
    need(matches(srep.get("limits"), P.limits), "solve report limits mismatch")
    records = srep.get("chains")
    need(isinstance(records, list) and len(records) == len(P.chains), "solve report chain count mismatch")
    bpy.context.view_layer.update()
    check_rig(P, A, scene)
    act = bpy.data.actions.get(P.action["name"])
    need(act is not None and act.library is None, f"no local action {P.action['name']!r} in the file")
    slots = {s.identifier: s for s in act.slots}
    rig = P.rig
    unit = scene.unit_settings.scale_length
    owners = A.animated_owners(scene) | {rig}
    props = {}
    for i, c in enumerate(P.chains):
        # Report values are evidence to compare, never input to the measured transform.
        calibrate(c, rig, scene, A)
        rc = records[i]
        for key, value in calibration(c, rig, unit).items():
            need(isinstance(rc, dict) and key in rc and matches(rc[key], value),
                 f"solve report chains[{i}].{key} mismatch with request or reopened rig")
        frames = rc.get("frames")
        need(isinstance(frames, list) and len(frames) == len(c["targets"])
             and all(isinstance(r, dict) and r.get("frame") == t["frame"] for r, t in zip(frames, c["targets"])),
             f"solve report chains[{i}] frame list mismatch")
        if c["prop"]:
            po = scene.objects[c["prop"]["object"]]
            props[c["name"]] = po
            owners.add(po)
    state = A.snapshot_bindings(owners)
    values = A.capture_values(owners)
    frame0 = scene.frame_current, scene.frame_subframe
    rep = dict(file=Path(bpy.data.filepath).name, blender=bpy.app.version_string, action=act.name,
               solve_sha256=digest, chains=[])
    try:
        for o in owners:
            if o.animation_data:
                o.animation_data.action = None
                o.animation_data.use_nla = False
        ident = "OB" + P.action["slot"]
        need(ident in slots, f"action {act.name!r} lacks slot {ident}")
        A.assign(rig, act, slots[ident])
        for c in P.chains:
            if c["prop"]:
                pid = "OB" + c["prop"]["slot"]
                need(pid in slots, f"action {act.name!r} lacks prop slot {pid}")
                A.assign(props[c["name"]], act, slots[pid])
        pbs = rig.pose.bones
        for c in P.chains:
            scale_m = rig.matrix_world.to_scale()[0] * unit
            a_m, b_m = c["a"] * scale_m, c["b"] * scale_m
            row = dict(name=c["name"], keys=len(c["targets"]), max_position_m=0.0, max_angle_deg=0.0,
                       max_pole_plane_deg=0.0, max_stretch_m=0.0, max_marker_m=None, max_prop_m=None,
                       between_keys=dict(max_lerp_deviation_m=0.0, max_slerp_deviation_deg=0.0, samples=0))
            if c.get("marker"):
                row["max_marker_m"], row["max_marker_deg"] = 0.0, 0.0
            if c["prop"]:
                row["max_prop_m"], row["max_prop_deg"] = 0.0, 0.0

            def grip_world():
                return rig.matrix_world @ pbs[c["end"]].matrix @ c["offset"]

            for t in c["targets"]:
                eval_frame(scene, t["frame"])
                W = rig.matrix_world
                tw = t["world"]
                g = grip_world()
                row["max_position_m"] = max(row["max_position_m"], (g.translation - tw.translation).length * unit)
                row["max_angle_deg"] = max(row["max_angle_deg"], qangle(g.to_quaternion(), tw.to_quaternion()))
                for key, obj in (("marker", scene.objects.get(c.get("marker", ""))), ("prop", props.get(c["name"]))):
                    if obj is not None:
                        m = obj.matrix_world
                        row[f"max_{key}_m"] = max(row[f"max_{key}_m"], (m.translation - tw.translation).length * unit)
                        row[f"max_{key}_deg"] = max(row[f"max_{key}_deg"], qangle(m.to_quaternion(), tw.to_quaternion()))
                h, e, wp = (W @ pbs[n].head for n in (c["upper"], c["lower"], c["end"]))
                row["max_stretch_m"] = max(row["max_stretch_m"], abs((e - h).length * unit - a_m),
                                           abs((wp - e).length * unit - b_m))
                n = (wp - h).normalized()
                bend = (e - h) - n * (e - h).dot(n)
                pdir = (t["pole"] - h) - n * (t["pole"] - h).dot(n)
                row["max_pole_plane_deg"] = max(row["max_pole_plane_deg"], deg(vangle(bend, pdir)))
            for t0, t1 in zip(c["targets"], c["targets"][1:]):
                fm = 0.5 * (t0["frame"] + t1["frame"])
                eval_frame(scene, fm)
                g = grip_world()
                lerp = t0["world"].translation.lerp(t1["world"].translation, 0.5)
                slerp = t0["world"].to_quaternion().slerp(t1["world"].to_quaternion(), 0.5)
                bk = row["between_keys"]
                bk["max_lerp_deviation_m"] = max(bk["max_lerp_deviation_m"], (g.translation - lerp).length * unit)
                bk["max_slerp_deviation_deg"] = max(bk["max_slerp_deviation_deg"], qangle(g.to_quaternion(), slerp))
                bk["samples"] += 1
            ok = (row["max_position_m"] <= args.tol_m and row["max_angle_deg"] <= args.tol_deg
                  and row["max_pole_plane_deg"] <= args.pole_tol_deg and row["max_stretch_m"] <= args.tol_m
                  and all(row.get(k) is None or row[k] <= args.tol_m for k in ("max_marker_m", "max_prop_m"))
                  and all(row.get(k) is None or row[k] <= args.tol_deg for k in ("max_marker_deg", "max_prop_deg")))
            row["ok"] = ok
            rep["chains"].append(row)
            need(ok, f"{c['name']}: contact check failed {json.dumps(row)}")
            if args.between_tol_m is not None:
                need(row["between_keys"]["max_lerp_deviation_m"] <= args.between_tol_m,
                     f"{c['name']}: between keys the end leaves the straight path by "
                     f"{row['between_keys']['max_lerp_deviation_m']:.4g} m (limit {args.between_tol_m})")
    finally:
        A.restore_bindings(state)
        A.restore_values(values)
        scene.frame_set(frame0[0], subframe=frame0[1])
    rep["tolerances"] = dict(m=args.tol_m, deg=args.tol_deg, pole_deg=args.pole_tol_deg, between_m=args.between_tol_m)
    return rep


# ---------------------------------------------------------------- main

def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--solve", type=Path, required=True, help="contact spec (arm-solve/1)")
    p.add_argument("--author", type=Path, required=True, help="path to author_actions.py")
    p.add_argument("--into", type=Path, help="existing action-author/1 spec to extend")
    p.add_argument("--out-spec", type=Path, help="new action-author/1 spec to write")
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--check", action="store_true")
    p.add_argument("--solve-report", type=Path)
    p.add_argument("--tol-m", type=float, default=1e-4)
    p.add_argument("--tol-deg", type=float, default=0.01)
    p.add_argument("--pole-tol-deg", type=float, default=0.05)
    p.add_argument("--between-tol-m", type=float)
    args = p.parse_args(argv)
    report = dict(ok=False, mode="check" if args.check else "solve")
    try:
        need(bpy.app.background and bpy.data.filepath, "run in background with a saved .blend loaded")
        need(bpy.app.version >= (5, 3, 0), f"needs Blender 5.3+, got {bpy.app.version_string}")
        need(args.report.suffix == ".json" and not args.report.exists(), "--report must be a new .json path")
        A = load_author(args.author)
        if args.check:
            need(args.solve_report and not args.out_spec and not args.into, "--check takes --solve-report only")
            report.update(check(args, A))
        else:
            need(args.out_spec, "solve needs --out-spec")
            report.update(solve(args, A))
        report["ok"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        print("ARM SOLVE FAIL:", report["error"])
        raise
    finally:
        if args.report and not args.report.exists():
            args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print("ARM SOLVE PASS", report["mode"])


if __name__ == "__main__":
    main()
