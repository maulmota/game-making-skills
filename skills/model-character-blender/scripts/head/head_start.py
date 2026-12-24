#!/usr/bin/env python3
"""Head start: crop an editable head-and-neck cage from a rights-cleared quad OBJ.

Stock Python 3.9+ only. This module holds everything that does not need Blender:
spec validation, OBJ parsing, the frame transform, the crop and the landmark
mapping. blender_head_start.py imports it to build and verify the .blend.

    python head_start.py check SPEC.json            # parse, select, report; writes nothing
    python head_start.py check SPEC.json --json     # same, machine-readable

Conventions (see README.md):
- A source ID is the zero-based position of a `v` line in the OBJ. It is stored
  on every Blender vertex as the INT point attribute named by object.id_attribute.
- Blender vertex index i is the i-th selected source ID in ascending order.
- World coordinates are metres after axes -> scale -> origin -> translate.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

SCHEMA = "head-start/1"
UNITS = {"m": 1.0, "dm": 0.1, "cm": 0.01, "mm": 0.001, "in": 0.0254, "ft": 0.3048}
AXIS = {"x": 0, "y": 1, "z": 2}


class SpecError(Exception):
    """A refusal: bad spec, malformed source, failed sanity or mapping check."""


# ---------------------------------------------------------------- spec

def _need(d, key, where, kind=None):
    if not isinstance(d, dict) or key not in d:
        raise SpecError(f"{where}: missing '{key}'")
    v = d[key]
    if kind is not None and not isinstance(v, kind) or isinstance(v, bool) and kind is not bool:
        raise SpecError(f"{where}.{key}: expected {kind.__name__ if isinstance(kind, type) else kind}")
    return v


def _axes(spec_axes):
    if not (isinstance(spec_axes, list) and len(spec_axes) == 3):
        raise SpecError("frame.axes: expected three entries such as [\"+x\", \"-z\", \"+y\"]")
    out = []
    for a in spec_axes:
        if not (isinstance(a, str) and len(a) == 2 and a[0] in "+-" and a[1] in AXIS):
            raise SpecError(f"frame.axes: bad entry {a!r}")
        out.append((AXIS[a[1]], 1.0 if a[0] == "+" else -1.0))
    if sorted(i for i, _ in out) != [0, 1, 2]:
        raise SpecError("frame.axes: each source axis must be used exactly once")
    return out


def _vec3(v, where):
    if not (isinstance(v, list) and len(v) == 3 and all(isinstance(c, (int, float)) and not isinstance(c, bool)
                                                         and math.isfinite(c) for c in v)):
        raise SpecError(f"{where}: expected [x, y, z] of finite numbers")
    return [float(c) for c in v]


def load_spec(path):
    path = Path(path).resolve()
    try:
        spec = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError) as e:
        raise SpecError(f"cannot read spec {path}: {e}") from None
    if not isinstance(spec, dict) or spec.get("schema") != SCHEMA:
        raise SpecError(f"spec schema must be {SCHEMA!r}")
    src = _need(spec, "source", "spec", dict)
    obj = Path(_need(src, "obj", "source", str))
    src["_path"] = obj if obj.is_absolute() else (path.parent / obj).resolve()
    units = _need(src, "units", "source", str)
    if units not in UNITS:
        raise SpecError(f"source.units must be one of {sorted(UNITS)}")
    sha = src.get("sha256")
    if sha is not None and not (isinstance(sha, str) and len(sha) == 64):
        raise SpecError("source.sha256 must be a 64-character hex digest")
    fr = _need(spec, "frame", "spec", dict)
    fr["_axes"] = _axes(fr.get("axes", ["+x", "+y", "+z"]))
    org = fr.get("origin", {"point_m": [0, 0, 0]})
    if not isinstance(org, dict) or len(org) != 1 or not set(org) <= {"point_m", "group_centroids"}:
        raise SpecError("frame.origin: give exactly one of point_m or group_centroids")
    if "point_m" in org:
        _vec3(org["point_m"], "frame.origin.point_m")
    elif not (isinstance(org["group_centroids"], list) and org["group_centroids"]
              and all(isinstance(g, str) for g in org["group_centroids"])):
        raise SpecError("frame.origin.group_centroids: expected a list of group names")
    fr["_origin"] = org
    fr["_translate"] = _vec3(fr.get("translate_m", [0, 0, 0]), "frame.translate_m")
    sel = _need(spec, "selection", "spec", dict)
    groups = _need(sel, "groups", "selection", list)
    if not groups or not all(isinstance(g, str) for g in groups):
        raise SpecError("selection.groups: expected a non-empty list of group names")
    crop = _need(sel, "keep_above", "selection", dict)
    if _need(crop, "axis", "selection.keep_above", str) not in AXIS:
        raise SpecError("selection.keep_above.axis must be x, y or z")
    if not isinstance(crop.get("value_m"), (int, float)) or isinstance(crop.get("value_m"), bool):
        raise SpecError("selection.keep_above.value_m: expected a number in output metres")
    if crop.get("rule", "all_corners") not in ("all_corners", "any_corner"):
        raise SpecError("selection.keep_above.rule must be all_corners or any_corner")
    lim = sel.setdefault("max_extent_m", 0.45)
    if not isinstance(lim, (int, float)) or lim <= 0:
        raise SpecError("selection.max_extent_m must be positive")
    rng = sel.setdefault("height_range_m", [0.12, 0.40])
    if not (isinstance(rng, list) and len(rng) == 2 and 0 < rng[0] < rng[1]):
        raise SpecError("selection.height_range_m: expected [min, max] metres")
    uv = spec.setdefault("uv", {"required": True})
    if not isinstance(uv.get("required", True), bool):
        raise SpecError("uv.required must be true or false")
    o = spec.setdefault("object", {})
    o.setdefault("name", "Head")
    o.setdefault("uv_name", "UVMap")
    o.setdefault("id_attribute", "source_id")
    o.setdefault("scale_reference", "Scale reference")
    for k in ("name", "uv_name", "id_attribute", "scale_reference"):
        if not (isinstance(o[k], str) and o[k].strip()):
            raise SpecError(f"object.{k} must be a non-empty string")
    if o["name"] == o["scale_reference"]:
        raise SpecError("object.name and object.scale_reference must differ")
    lm = spec.setdefault("landmarks", {})
    if not isinstance(lm, dict):
        raise SpecError("landmarks must be an object")
    base = lm.setdefault("index_base", 0)
    if not isinstance(base, int) or isinstance(base, bool) or base < 0:
        raise SpecError("landmarks.index_base must be a non-negative integer (0 zero-based, 1 OBJ-native)")
    for k in ("midline", "paired"):
        d = lm.setdefault(k, {})
        if not isinstance(d, dict) or not all(isinstance(i, int) and not isinstance(i, bool) for i in d.values()):
            raise SpecError(f"landmarks.{k}: expected name -> integer source index")
    for k, dv in (("midline_tol_m", 0.002), ("mirror_tol_m", 5e-5)):
        v = lm.setdefault(k, dv)
        if not isinstance(v, (int, float)) or v < 0:
            raise SpecError(f"landmarks.{k} must be a non-negative number")
    suf = lm.setdefault("suffixes", ["_r", "_l"])
    if not (isinstance(suf, list) and len(suf) == 2 and all(isinstance(s, str) and s for s in suf) and suf[0] != suf[1]):
        raise SpecError("landmarks.suffixes: expected two different strings [given side, mirrored side]")
    if lm.setdefault("given_side", "right") not in ("right", "left"):
        raise SpecError("landmarks.given_side must be right or left")
    names = list(lm["midline"]) + [n + s for n in lm["paired"] for s in suf]
    if len(set(names)) != len(names):
        raise SpecError("landmarks: duplicate landmark names after adding side suffixes")
    exp = spec.setdefault("expect", {})
    if not isinstance(exp, dict) or not all(isinstance(v, int) and not isinstance(v, bool) for v in exp.values()):
        raise SpecError("expect: integer counts only")
    unknown = set(exp) - {"vertices", "faces", "boundary_edges"}
    if unknown:
        raise SpecError(f"expect: unknown keys {sorted(unknown)}")
    spec["_spec_path"] = str(path)
    return spec


# ---------------------------------------------------------------- OBJ

def _index(tok, count, lineno, kind):
    try:
        i = int(tok)
    except ValueError:
        raise SpecError(f"OBJ line {lineno}: bad {kind} index {tok!r}") from None
    j = i - 1 if i > 0 else count + i  # OBJ is one-based; negatives are relative
    if i == 0 or not 0 <= j < count:
        raise SpecError(f"OBJ line {lineno}: {kind} index {i} outside 1..{count} defined so far")
    return j


def parse_obj(path):
    """Return points, uvs and faces [(groups, [vertex ids], [uv ids or None])]."""
    pts, uvs, faces = [], [], []
    groups = ("default",)
    try:
        f = open(path, encoding="utf8")
    except OSError as e:
        raise SpecError(f"cannot read OBJ {path}: {e}") from None
    with f:
        for lineno, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            tag, *rest = line.split()
            if tag in ("v", "vt"):
                n = 3 if tag == "v" else 2
                try:
                    vals = [float(t) for t in rest[:n]]
                except ValueError:
                    raise SpecError(f"OBJ line {lineno}: non-numeric {tag}") from None
                if len(vals) < n or not all(math.isfinite(c) for c in vals):
                    raise SpecError(f"OBJ line {lineno}: {tag} needs {n} finite numbers")
                (pts if tag == "v" else uvs).append(vals)
            elif tag == "g":
                groups = tuple(rest) or ("default",)
            elif tag == "f":
                if len(rest) < 3:
                    raise SpecError(f"OBJ line {lineno}: face with fewer than 3 corners")
                vi, ti = [], []
                for corner in rest:
                    parts = corner.split("/")
                    vi.append(_index(parts[0], len(pts), lineno, "vertex"))
                    ti.append(_index(parts[1], len(uvs), lineno, "uv")
                              if len(parts) > 1 and parts[1] else None)
                if len(set(vi)) != len(vi):
                    raise SpecError(f"OBJ line {lineno}: face repeats a vertex")
                faces.append((groups, vi, ti, lineno))
    if not pts or not faces:
        raise SpecError("OBJ has no vertices or no faces")
    return pts, uvs, faces


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---------------------------------------------------------------- plan

def _xf(p, axes, scale):
    return [p[i] * s * scale for i, s in axes]


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def plan(spec):
    """Everything the Blender side needs, plus the QA numbers. Raises SpecError."""
    src, fr, sel = spec["source"], spec["frame"], spec["selection"]
    path = src["_path"]
    digest = sha256(path) if path.is_file() else None
    if digest is None:
        raise SpecError(f"source OBJ not found: {path}")
    if src.get("sha256") and src["sha256"].lower() != digest:
        raise SpecError(f"source sha256 {digest} does not match spec {src['sha256']}")
    pts, uvs, faces = parse_obj(path)
    scale = UNITS[src["units"]]
    P = [_xf(p, fr["_axes"], scale) for p in pts]
    org = fr["_origin"]
    anchors = {}
    if "point_m" in org:
        origin = [float(c) for c in org["point_m"]]
    else:
        cents = []
        for g in org["group_centroids"]:
            ids = sorted({i for gs, vi, _, _ in faces if g in gs for i in vi})
            if not ids:
                raise SpecError(f"frame.origin: group {g!r} has no faces")
            c = [sum(P[i][k] for i in ids) / len(ids) for k in range(3)]
            anchors[g] = c
            cents.append(c)
        origin = [sum(c[k] for c in cents) / len(cents) for k in range(3)]
    # C is the centred frame: crop, midline and mirror tests use it. W adds translate_m.
    C = [_sub(p, origin) for p in P]
    tr = fr["_translate"]
    W = [[c[0] + tr[0], c[1] + tr[1], c[2] + tr[2]] for c in C]
    anchors = {g: [c[k] - origin[k] + tr[k] for k in range(3)] for g, c in anchors.items()}

    want = set(sel["groups"])
    present = {g for gs, _, _, _ in faces for g in gs}
    missing = sorted(want - present)
    if missing:
        raise SpecError(f"selection.groups not in OBJ: {missing}")
    ax, cut = AXIS[sel["keep_above"]["axis"]], float(sel["keep_above"]["value_m"])
    test = all if sel["keep_above"].get("rule", "all_corners") == "all_corners" else any
    chosen = [f for f in faces if want & set(f[0]) and test(C[i][ax] > cut for i in f[1])]
    if not chosen:
        raise SpecError("selection kept no faces: check groups, axes, units and keep_above")
    bad = [f[3] for f in chosen if len(f[1]) != 4]
    if bad:
        raise SpecError(f"selected faces must be quads; {len(bad)} are not (first at OBJ line {bad[0]})")
    no_uv = [f[3] for f in chosen if any(t is None for t in f[2])]
    if no_uv and (spec["uv"].get("required", True) or len(no_uv) != len(chosen)):
        raise SpecError(f"{len(no_uv)} of {len(chosen)} selected faces lack per-corner UVs "
                        f"(first at OBJ line {no_uv[0]}); set uv.required false only for a source with none")
    has_uv = not no_uv

    used = sorted({i for f in chosen for i in f[1]})
    local = {s: k for k, s in enumerate(used)}
    verts = [W[s] for s in used]
    quads = [[local[i] for i in f[1]] for f in chosen]
    corner_uv = [[list(uvs[t]) for t in f[2]] for f in chosen] if has_uv else None

    lo = [min(v[k] for v in verts) for k in range(3)]
    hi = [max(v[k] for v in verts) for k in range(3)]
    ext = [hi[k] - lo[k] for k in range(3)]
    height = ext[ax]
    hr = sel["height_range_m"]
    if max(ext) > sel["max_extent_m"] or not hr[0] <= height <= hr[1]:
        raise SpecError(f"selection extent {[round(e, 4) for e in ext]} m along x,y,z (height {height:.4f} m) "
                        f"is outside height_range_m {hr} or max_extent_m {sel['max_extent_m']}: "
                        f"source.units {src['units']!r} or the crop is probably wrong; "
                        f"this tool builds a head-and-neck study only")

    edges = {}
    for q in quads:
        for a, b in zip(q, q[1:] + q[:1]):
            e = (min(a, b), max(a, b))
            edges[e] = edges.get(e, 0) + 1
    boundary = sum(1 for c in edges.values() if c == 1)
    nonmanifold = sum(1 for c in edges.values() if c > 2)
    dup = len(quads) - len({tuple(sorted(q)) for q in quads})
    if nonmanifold or dup:
        raise SpecError(f"selection has {nonmanifold} non-manifold edges and {dup} duplicate faces")
    uv_bad = 0
    if has_uv:
        uv_bad = sum(1 for c in corner_uv for u in c if not (math.isfinite(u[0]) and math.isfinite(u[1])))

    lm = spec["landmarks"]
    base = lm["index_base"]
    landmarks, problems = {}, []

    def resolve(name, given):
        s = given - base
        if not 0 <= s < len(pts):
            problems.append(f"{name}: index {given} (index_base {base}) is outside the OBJ's {len(pts)} vertices")
            return None
        if s not in local:
            problems.append(f"{name}: source ID {s} exists but is outside the selection")
            return None
        return s

    for name, given in lm["midline"].items():
        s = resolve(name, given)
        if s is None:
            continue
        if abs(C[s][0]) > lm["midline_tol_m"]:
            problems.append(f"{name}: source ID {s} lies {C[s][0]*1000:.2f} mm off the midline (x=0)")
        landmarks[name] = s
    gs, ms = lm["suffixes"]
    sign = -1.0 if lm["given_side"] == "right" else 1.0  # character's left is +X
    for name, given in lm["paired"].items():
        s = resolve(name + gs, given)
        if s is None:
            continue
        p = C[s]
        if p[0] * sign <= 0:
            problems.append(f"{name}{gs}: source ID {s} is on the wrong side (x={p[0]*1000:.2f} mm, "
                            f"given_side {lm['given_side']})")
            continue
        mp = [-p[0], p[1], p[2]]
        best, bd = None, math.inf
        for t in used:
            d = math.dist(C[t], mp)
            if d < bd:
                best, bd = t, d
        if bd > lm["mirror_tol_m"]:
            problems.append(f"{name}{ms}: no selected mirror of source ID {s} within "
                            f"{lm['mirror_tol_m']*1000:.3f} mm (nearest {bd*1000:.3f} mm)")
            continue
        landmarks[name + gs] = s
        landmarks[name + ms] = best
    if problems:
        raise SpecError("landmark problems:\n  " + "\n  ".join(problems))

    counts = {"vertices": len(verts), "faces": len(quads), "boundary_edges": boundary}
    off = {k: (counts[k], v) for k, v in spec["expect"].items() if counts[k] != v}
    if off:
        raise SpecError("expected counts differ (got, expected): " + json.dumps(off))

    ref = None
    if len(anchors) == 2:
        (na, a), (nb, b) = anchors.items()
        ref = {"from": na, "to": nb, "a_m": a, "b_m": b, "length_m": math.dist(a, b)}
    return {
        "source": {"path": str(path), "sha256": digest, "units": src["units"], "scale_to_m": scale,
                   "obj_vertices": len(pts), "obj_uvs": len(uvs), "obj_faces": len(faces)},
        "frame": {"axes": fr.get("axes", ["+x", "+y", "+z"]), "origin_source_m": origin,
                  "translate_m": fr["_translate"], "up": "+Z", "forward": "-Y", "left": "+X",
                  "note": "world = axes(source) * scale - origin + translate; metres; crop, midline and mirror use the frame before translate"},
        "selection": {"groups": sel["groups"], "keep_above": sel["keep_above"], "counts": counts,
                      "bounds_min_m": lo, "bounds_max_m": hi, "extent_m": ext,
                      "nonmanifold_edges": nonmanifold, "nonfinite_uv": uv_bad, "has_uv": has_uv},
        "ids": used, "verts": verts, "quads": quads, "corner_uv": corner_uv,
        "landmarks": {n: {"source_id": s, "index": local[s], "world_m": W[s]} for n, s in landmarks.items()},
        "anchors_m": anchors, "scale_reference": ref,
    }


def summary(p):
    s = p["selection"]
    return {k: p[k] for k in ("source", "frame", "scale_reference", "anchors_m")} | {
        "selection": s, "landmarks": {n: {k: v for k, v in d.items()} for n, d in p["landmarks"].items()}}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != "check":
        print(__doc__)
        return 2
    try:
        p = plan(load_spec(argv[1]))
    except SpecError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1
    if "--json" in argv:
        print(json.dumps(summary(p), indent=1))
    else:
        c = p["selection"]["counts"]
        print(f"ok: {c['vertices']} vertices, {c['faces']} quads, {c['boundary_edges']} boundary edges, "
              f"{len(p['landmarks'])} landmarks, extent m {[round(e, 4) for e in p['selection']['extent_m']]}")
        if p["scale_reference"]:
            print(f"scale reference {p['scale_reference']['length_m']*1000:.3f} mm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
