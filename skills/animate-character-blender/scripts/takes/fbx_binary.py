"""Read binary FBX 7.x files without Blender and check armature takes.

This reader is independent of Blender's FBX add-on. It is used by
portable_take.py and can also be run with any Python 3.10+ interpreter:

    python fbx_binary.py inspect TAKE.fbx
    python fbx_binary.py compare A.fbx B.fbx        # same curves and skeleton?
    python fbx_binary.py pair NEUTRAL.fbx TAKE.fbx  # same skeleton conventions?
"""
from __future__ import annotations

import json
import re
import struct
import sys
import zlib
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"
KTIME_V7 = 46186158000
SEP = b"\x00\x01"
# Blender writes this placeholder for document paths.
BLENDER_DUMMY_PATH = "/foobar.fbx"
PATHLIKE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/(?!foobar\.fbx$)[^/]+/)")
ARRAY_CODES = {"f": "f", "d": "d", "l": "q", "i": "i", "b": "?"}
SCALAR = {"Y": "<h", "C": "<?", "I": "<i", "F": "<f", "D": "<d", "L": "<q"}
# GlobalSettings for Blender's -Z forward, Y up export (RIGHT_HAND_AXES).
AXES_NEG_Z_FORWARD_Y_UP = dict(UpAxis=1, UpAxisSign=1, FrontAxis=2, FrontAxisSign=1,
                               CoordAxis=0, CoordAxisSign=1)
# FBX TimeMode enums for whole-number rates (FBX_FRAMERATES in the add-on).
TIME_MODES = {120: {1}, 100: {2}, 60: {3}, 50: {4}, 48: {5}, 30: {6, 7}, 25: {10}, 24: {11},
              96: {15}, 72: {16}}
CUSTOM_TIME_MODE = 14


class FBXError(ValueError):
    pass


@dataclass
class Node:
    name: str
    props: list
    children: list = field(default_factory=list)

    def first(self, name):
        return next((c for c in self.children if c.name == name), None)

    def all(self, name):
        return [c for c in self.children if c.name == name]


def _read_props(data, pos, count, arrays=True):
    props = []
    for _ in range(count):
        code = chr(data[pos])
        pos += 1
        if code in SCALAR:
            fmt = SCALAR[code]
            props.append(struct.unpack_from(fmt, data, pos)[0])
            pos += struct.calcsize(fmt)
        elif code in ARRAY_CODES:
            length, encoding, size = struct.unpack_from("<III", data, pos)
            pos += 12
            if not arrays:
                # A character can carry millions of geometry, weight and morph values.
                # The pairing summary only needs array contents on animation curves.
                pos += size
                props.append(None)
                continue
            raw = data[pos:pos + size]
            pos += size
            if encoding == 1:
                raw = zlib.decompress(raw)
            elif encoding != 0:
                raise FBXError(f"Unknown array encoding {encoding}")
            fmt = "<%d%s" % (length, ARRAY_CODES[code])
            if struct.calcsize(fmt) != len(raw):
                raise FBXError("Array length mismatch")
            props.append(list(struct.unpack(fmt, raw)))
        elif code in "SR":
            (size,) = struct.unpack_from("<I", data, pos)
            pos += 4
            props.append(data[pos:pos + size])
            pos += size
        else:
            raise FBXError(f"Unknown property type {code!r} at {pos - 1}")
    return props, pos


def _read_node(data, pos, wide, summary_only=False):
    head = "<QQQB" if wide else "<IIIB"
    end, count, _, length = struct.unpack_from(head, data, pos)
    pos += struct.calcsize(head)
    if end == 0:
        return None, pos
    name = data[pos:pos + length].decode("ascii")
    pos += length
    props, pos = _read_props(data, pos, count, not summary_only or name in ("KeyTime", "KeyValueFloat"))
    node = Node(name, props)
    sentinel = 25 if wide else 13
    while pos < end:
        if end - pos == sentinel and not any(data[pos:end]):
            pos = end
            break
        child, pos = _read_node(data, pos, wide, summary_only)
        if child is None:
            break
        node.children.append(child)
    if pos != end:
        raise FBXError(f"Corrupt node {name} ending at {pos}, expected {end}")
    return node, pos


def parse(path_or_bytes, *, summary_only=False):
    data = path_or_bytes if isinstance(path_or_bytes, (bytes, bytearray)) else Path(path_or_bytes).read_bytes()
    data = bytes(data)
    if bytes(data[:23]) != MAGIC:
        raise FBXError("Not a binary FBX file")
    (version,) = struct.unpack_from("<I", data, 23)
    wide = version >= 7500
    pos, root = 27, Node("", [])
    while pos < len(data):
        node, pos = _read_node(data, pos, wide, summary_only)
        if node is None:
            break
        root.children.append(node)
    return version, root


def _text(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def object_name(value):
    return _text(value.split(SEP)[0])


def properties(node):
    p70 = node.first("Properties70") if node else None
    return {_text(p.props[0]): p.props[4:] for p in (p70.all("P") if p70 else [])}


def _strings(node, out):
    for value in node.props:
        if isinstance(value, bytes):
            out.append(_text(value))
    for child in node.children:
        _strings(child, out)
    return out


def summarize(path):
    """Plain description of what the file actually stores."""
    version, root = parse(path, summary_only=True)
    header = root.first("FBXHeaderExtension")
    ktime = KTIME_V7
    flags = header and header.first("OtherFlags")
    tc = flags and flags.first("TCDefinition")
    if tc and tc.props and tc.props[0] == 0:
        ktime = 141120000
    settings = properties(root.first("GlobalSettings"))
    objects = root.first("Objects") or Node("Objects", [])
    kinds, models, stacks, nodes, curves = {}, {}, [], {}, {}
    clusters, seen_ids = set(), set()
    for o in objects.children:
        kinds[o.name] = kinds.get(o.name, 0) + 1
        uid = o.props[0] if o.props else None
        if uid is not None:
            if uid == 0 or uid in seen_ids:
                raise FBXError(f"Invalid or duplicate object ID {uid}")
            seen_ids.add(uid)
        if o.name == "Model":
            models[uid] = (object_name(o.props[1]), _text(o.props[2]))
        elif o.name == "Deformer" and _text(o.props[2]) == "Cluster":
            clusters.add(uid)
        elif o.name == "AnimationStack":
            p = properties(o)
            stacks.append(dict(name=object_name(o.props[1]),
                               local_start=p.get("LocalStart", [0])[0], local_stop=p.get("LocalStop", [0])[0]))
        elif o.name == "AnimationCurveNode":
            nodes[uid] = object_name(o.props[1])
        elif o.name == "AnimationCurve":
            times = (o.first("KeyTime") or Node("", [[]])).props[0]
            values = (o.first("KeyValueFloat") or Node("", [[]])).props[0]
            if len(times) != len(values):
                raise FBXError("Curve key time and value counts differ")
            curves[uid] = (times, values)
    parents, cluster_bones, node_owner, curve_owner = {}, {}, {}, {}
    for c in (root.first("Connections") or Node("", [])).all("C"):
        kind, child, parent = _text(c.props[0]), c.props[1], c.props[2]
        if kind == "OO" and child in models:
            # A LimbNode also connects to a skin Cluster for each mesh. Only
            # Model -> Model and Model -> scene root (0) describe hierarchy.
            if parent == 0 or parent in models:
                if child in parents:
                    raise FBXError(f"Multiple hierarchy parents for {models[child][0]}")
                parents[child] = parent
            elif parent in clusters:
                if models[child][1] != "LimbNode" or parent in cluster_bones:
                    raise FBXError(f"Invalid or ambiguous bone link to cluster {parent}")
                cluster_bones[parent] = child
            elif parent not in seen_ids:
                raise FBXError(f"Unknown connection target {parent} for {models[child][0]}")
        elif kind == "OP" and child in nodes and parent in models:
            node_owner[child] = (parent, _text(c.props[3]))
        elif kind == "OP" and child in curves and parent in nodes:
            curve_owner[child] = (parent, _text(c.props[3]))
    named = {}
    for uid, (name, kind) in models.items():
        if name in named:
            raise FBXError(f"Duplicate model name {name}")
        if uid not in parents and kind in ("LimbNode", "Null"):
            raise FBXError(f"Missing hierarchy parent for {name}")
        named[name] = dict(type=kind, parent=models[parents[uid]][0] if parents.get(uid) else None)
    tracks = {}
    for uid, (times, values) in curves.items():
        if uid not in curve_owner:
            continue
        cnode, channel = curve_owner[uid]
        if cnode not in node_owner:
            continue
        model, prop = node_owner[cnode]
        tracks[f"{models[model][0]}/{prop}/{channel}"] = dict(times=list(times), values=list(values))
    private = sorted({s for s in _strings(root, []) if PATHLIKE.match(s.split("\x00")[0])})
    return dict(version=version, ktime=ktime, settings={k: v[0] if len(v) == 1 else v
                                                           for k, v in settings.items()},
                object_kinds=kinds, models=named, stacks=stacks, tracks=tracks, private_paths=private)


def expected_ticks(first, last, substeps, fps, ktime=KTIME_V7):
    count = (last - first) * substeps + 1
    return [Fraction(first * substeps + i, substeps) * ktime / fps for i in range(count)]


def _close(a, b):
    return abs(a - b) <= 1e-9 * max(1., abs(a), abs(b))


def check_take(summary, stack, fps, first, last, substeps, unit_factor, root, bones, tick_slack=2):
    """Return a list of problems with one armature-only take."""
    errors = []
    s = summary["settings"]
    if summary["version"] < 7400:
        errors.append(f"FBX version {summary['version']} is older than 7400")
    for key, value in AXES_NEG_Z_FORWARD_Y_UP.items():
        if s.get(key) != value:
            errors.append(f"GlobalSettings {key}={s.get(key)}, expected {value} for -Z forward, Y up")
    if "UnitScaleFactor" not in s or not _close(float(s["UnitScaleFactor"]), unit_factor):
        errors.append(f"UnitScaleFactor {s.get('UnitScaleFactor')} expected {unit_factor}")
    mode = s.get("TimeMode")
    if fps in TIME_MODES:
        if mode not in TIME_MODES[fps]:
            errors.append(f"TimeMode {mode} does not mean {fps} fps")
    elif mode != CUSTOM_TIME_MODE or not _close(float(s.get("CustomFrameRate", 0)), fps):
        errors.append(f"Custom frame rate {s.get('CustomFrameRate')} expected {fps}")
    banned = {k: v for k, v in summary["object_kinds"].items()
              if k in {"Geometry", "Material", "Texture", "Video", "Deformer", "Pose"}}
    if banned:
        errors.append(f"Not armature-only: {banned}")
    if [x["name"] for x in summary["stacks"]] != [stack]:
        errors.append(f"Animation stacks {[x['name'] for x in summary['stacks']]} expected only {stack!r}")
    models = summary["models"]
    limbs = {n for n, m in models.items() if m["type"] == "LimbNode"}
    if limbs != set(bones):
        errors.append(f"Bone set differs: missing {sorted(set(bones) - limbs)[:8]}, "
                      f"extra {sorted(limbs - set(bones))[:8]}")
    if models.get(root, {}).get("type") != "Null" or models[root]["parent"] is not None:
        errors.append(f"Expected top-level Null {root!r} for the armature object")
    for name, parent in bones.items():
        if name in models and models[name]["parent"] != (parent or root):
            errors.append(f"Bone {name} parent {models[name]['parent']} expected {parent or root}")
    if summary["private_paths"]:
        errors.append(f"File stores path-like strings {summary['private_paths']}")
    ticks = expected_ticks(first, last, substeps, fps, summary["ktime"])
    if summary["stacks"]:
        st = summary["stacks"][0]
        if abs(st["local_start"] - ticks[0]) > tick_slack or abs(st["local_stop"] - ticks[-1]) > tick_slack:
            errors.append(f"Stack span {st['local_start']}..{st['local_stop']} expected {float(ticks[0])}..{float(ticks[-1])}")
    animated = set()
    for key, t in summary["tracks"].items():
        times = t["times"]
        animated.add(key.split("/")[0])
        if len(times) != len(ticks):
            errors.append(f"{key}: {len(times)} keys, expected {len(ticks)}")
        elif max(abs(a - b) for a, b in zip(times, ticks)) > tick_slack:
            errors.append(f"{key}: key times leave the {substeps}-substep grid of frames {first}..{last}")
        if any(v != v or v in (float("inf"), float("-inf")) for v in t["values"]):
            errors.append(f"{key}: non-finite values")
        if len(errors) > 20:
            errors.append("... further curve problems omitted")
            break
    missing = (limbs | {root}) - animated
    if missing:
        errors.append(f"No baked curves for {sorted(missing)[:8]}")
    return errors


def compare_takes(a, b, tolerance=0.):
    """Same skeleton, stacks, key times and values (ignores creation time and file bytes)."""
    errors = []
    if a["models"] != b["models"]:
        errors.append("Model names, types or parents differ")
    if a["stacks"] != b["stacks"]:
        errors.append(f"Stacks differ: {a['stacks']} vs {b['stacks']}")
    if set(a["tracks"]) != set(b["tracks"]):
        errors.append(f"Curve sets differ: {sorted(set(a['tracks']) ^ set(b['tracks']))[:8]}")
    worst = 0.
    for key in sorted(set(a["tracks"]) & set(b["tracks"])):
        ta, tb = a["tracks"][key], b["tracks"][key]
        if ta["times"] != tb["times"]:
            errors.append(f"{key}: key times differ")
            continue
        worst = max([worst] + [abs(x - y) for x, y in zip(ta["values"], tb["values"])])
    if worst > tolerance:
        errors.append(f"Curve values differ by up to {worst:.9g} (limit {tolerance})")
    for key in ("UnitScaleFactor", "TimeMode", *AXES_NEG_Z_FORWARD_Y_UP):
        if a["settings"].get(key) != b["settings"].get(key):
            errors.append(f"GlobalSettings {key} differs")
    return errors, worst


def compare_pair(neutral, take):
    """Problems that would stop a take binding to the neutral character by name."""
    errors = []
    for key in ("UnitScaleFactor", *AXES_NEG_Z_FORWARD_Y_UP):
        if key not in neutral["settings"] or neutral["settings"].get(key) != take["settings"].get(key):
            errors.append(f"GlobalSettings {key}: neutral {neutral['settings'].get(key)} "
                          f"take {take['settings'].get(key)}")

    def skeleton(s, label):
        models = s["models"]
        limbs = {n: m["parent"] for n, m in models.items() if m["type"] == "LimbNode"}
        roots = sorted({p for p in limbs.values() if p not in limbs}, key=str)
        if len(roots) != 1 or models.get(roots[0]) != dict(type="Null", parent=None):
            errors.append(f"{label} requires one top-level armature Null, found bone parents {roots}")
        visited = set()
        for name in limbs:
            path = set()
            while name in limbs and name not in visited:
                if name in path:
                    errors.append(f"{label} bone hierarchy cycle at {name}")
                    break
                path.add(name)
                name = limbs[name]
            visited.update(path)
        return limbs, roots

    nl, nr = skeleton(neutral, "Neutral")
    tl, tr = skeleton(take, "Take")
    if not nl:
        errors.append("Neutral file has no LimbNode bones")
    if nr != tr:
        errors.append(f"Armature root names differ: neutral {nr}, take {tr}")
    if set(nl) != set(tl):
        errors.append(f"Bones only in neutral {sorted(set(nl) - set(tl))[:8]}, "
                      f"only in take {sorted(set(tl) - set(nl))[:8]}")
    changed = sorted(n for n in set(nl) & set(tl) if nl[n] != tl[n])
    if changed:
        errors.append(f"Different parents for {changed[:8]}")
    return errors


def main(argv):
    if len(argv) < 2 or argv[0] not in {"inspect", "compare", "pair"}:
        print(__doc__)
        return 2
    if argv[0] == "inspect":
        s = summarize(argv[1])
        brief = dict(s, tracks={k: dict(keys=len(v["times"]), first=v["times"][:1], last=v["times"][-1:])
                                for k, v in list(s["tracks"].items())[:12]},
                     track_count=len(s["tracks"]))
        print(json.dumps(brief, indent=1, default=str))
        return 0
    a, b = summarize(argv[1]), summarize(argv[2])
    errors = compare_takes(a, b)[0] if argv[0] == "compare" else compare_pair(a, b)
    print(json.dumps(dict(status="PASS" if not errors else "FAIL", problems=errors), indent=1))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
