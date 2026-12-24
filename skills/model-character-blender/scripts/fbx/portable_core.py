"""Blender-free checks for portable_fbx.py: digests, comparisons, privacy scan and tamper battery.

Imports only the standard library and NumPy so the comparison logic can be unit-tested with any
Python 3.11+ that has NumPy, including the interpreter bundled with Blender. Units: positions in
metres (float64), tolerances in millimetres.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re

import numpy as np

FORMAT = "portable-fbx/1"
TOLERANCE = dict(mm=0.01, axis=1e-5, weight=1e-6, uv=1e-6)


class PortableError(RuntimeError):
    """A declared unsupported case or a failed check."""


def need(ok, why):
    if not ok:
        raise PortableError(why)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def bytes_sha256(payload):
    return hashlib.sha256(payload).hexdigest()


def file_sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def seal(manifest):
    """Return a copy with a digest over everything except the digest field itself."""
    body = {k: v for k, v in manifest.items() if k != "manifest_digest"}
    return dict(body, manifest_digest=digest(body))


def unseal(manifest):
    body = {k: v for k, v in manifest.items() if k != "manifest_digest"}
    need(manifest.get("manifest_digest") == digest(body), "Manifest contents changed after export")
    need(body.get("format") == FORMAT, "Unexpected manifest format " + str(body.get("format")))
    return body


def max_distance(a, b):
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    if a.shape != b.shape:
        return math.inf
    if not a.size:
        return 0.0
    d = np.linalg.norm(a.reshape(-1, 3) - b.reshape(-1, 3), axis=1)
    return float(d.max()) if np.isfinite(d).all() else math.inf


def max_abs(a, b):
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    if a.shape != b.shape:
        return math.inf
    if not a.size:
        return 0.0
    d = np.abs(a - b)
    return float(d.max()) if np.isfinite(d).all() else math.inf


def bounds_mm(co):
    co = np.asarray(co, np.float64).reshape(-1, 3)
    if not len(co):
        return None
    return [(co.min(axis=0) * 1000).tolist(), (co.max(axis=0) * 1000).tolist()]


def edge_keys(edges):
    """Order-independent edge set: each pair sorted, rows sorted and unique."""
    e = np.sort(np.asarray(edges, np.int64).reshape(-1, 2), axis=1)
    return np.unique(e, axis=0) if len(e) else e


def topology_stats(face_sizes, corners, edges, n_vertices):
    """Counts used in the manifest. Edges are (E,2) vertex pairs."""
    sizes = np.asarray(face_sizes, np.int64)
    corners = np.asarray(corners, np.int64)
    need(int(sizes.sum()) == len(corners), "Face sizes do not cover the corners")
    keys = edge_keys(edges)
    used = np.zeros(n_vertices, bool)
    used[corners] = True
    starts = np.repeat(np.cumsum(sizes) - sizes, sizes)
    span = np.repeat(sizes, sizes)
    nxt = corners[starts + (np.arange(len(corners)) - starts + 1) % np.maximum(span, 1)] if len(corners) else corners
    face_edges = np.sort(np.stack([corners, nxt], axis=1), axis=1)
    if len(face_edges):
        uniq, counts = np.unique(face_edges, axis=0, return_counts=True)
    else:
        uniq, counts = face_edges, np.zeros(0, np.int64)
    width = max(int(n_vertices), 1)
    loose = int(np.sum(~np.isin(keys[:, 0] * width + keys[:, 1], uniq[:, 0] * width + uniq[:, 1]))) if len(keys) else 0
    return dict(vertices=int(n_vertices), edges=int(len(keys)), faces=int(len(sizes)), corners=int(len(corners)),
                triangles=int(np.sum(sizes == 3)), quads=int(np.sum(sizes == 4)), ngons=int(np.sum(sizes > 4)),
                boundary_edges=int(np.sum(counts == 1)), nonmanifold_edges=int(np.sum(counts > 2)),
                loose_edges=int(loose), loose_vertices=int(n_vertices - used.sum()))


def weight_table(vertex, bone, weight):
    v = np.asarray(vertex, np.int64)
    b = np.asarray(bone, np.int64)
    w = np.asarray(weight, np.float64)
    keep = w > 0
    v, b, w = v[keep], b[keep], w[keep]
    order = np.lexsort((b, v))
    v, b, w = v[order], b[order], w[order]
    if len(v) > 1:
        need(not np.any((np.diff(v) == 0) & (np.diff(b) == 0)), "Duplicate vertex weight entry")
    return v, b, w


def weight_stats(n_vertices, vertex, weight):
    v = np.asarray(vertex, np.int64)
    w = np.asarray(weight, np.float64)
    totals = np.bincount(v, weights=w, minlength=n_vertices) if n_vertices else np.zeros(0)
    counts = np.bincount(v, minlength=n_vertices) if n_vertices else np.zeros(0, np.int64)
    weighted = totals > 0
    return dict(weighted_vertices=int(weighted.sum()), unweighted_vertices=int((~weighted).sum()),
                max_influences=int(counts.max(initial=0)),
                unnormalized_vertices=int(np.sum(weighted & (np.abs(totals - 1) > 1e-4))),
                influence_histogram={str(k): int(c) for k, c in enumerate(np.bincount(counts)) if c})


def compare_mesh(name, ref, act, tol=TOLERANCE):
    """Compare one mesh record. Both sides are dicts of arrays with the same layout.

    Keys: co, corners, face_sizes, edges, material, uv_names, uv (list), w_vertex, w_bone, w_value,
    key_names, keys (list of dense world deltas), probes (dict). The actual side may add 'neutral'
    (live evaluated rest positions). Returns (metrics, failures).
    """
    mm = tol["mm"] / 1000.0
    fail = []
    m = {}

    def check(label, ok, detail=""):
        if not ok:
            fail.append(f"{name}: {label}{(' ' + detail) if detail else ''}")

    check("vertex count", len(ref["co"]) == len(act["co"]), f"{len(ref['co'])} != {len(act['co'])}")
    m["position_mm"] = max_distance(ref["co"], act["co"]) * 1000
    check("rest position", m["position_mm"] <= tol["mm"], f"{m['position_mm']:.6g} mm")
    if "neutral" in act:
        m["neutral_mm"] = max_distance(ref["co"], act["neutral"]) * 1000
        check("evaluated neutral", m["neutral_mm"] <= tol["mm"], f"{m['neutral_mm']:.6g} mm")
    rb, ab = bounds_mm(ref["co"]), bounds_mm(act["co"])
    m["bounds_mm"] = ab
    m["bounds_error_mm"] = max_abs(rb, ab) if rb is not None and ab is not None else (0.0 if rb == ab else math.inf)
    check("bounds", m["bounds_error_mm"] <= tol["mm"], f"{m['bounds_error_mm']:.6g} mm")
    check("face sizes", np.array_equal(ref["face_sizes"], act["face_sizes"]))
    check("corner vertex order", np.array_equal(ref["corners"], act["corners"]))
    check("edge set", np.array_equal(edge_keys(ref["edges"]), edge_keys(act["edges"])))
    check("face material indices", np.array_equal(ref["material"], act["material"]))
    check("UV layer names", list(ref["uv_names"]) == list(act["uv_names"]),
          f"{list(ref['uv_names'])} != {list(act['uv_names'])}")
    m["uv_max"] = max((max_abs(a, b) for a, b in zip(ref["uv"], act["uv"])), default=0.0)
    if len(ref["uv"]) != len(act["uv"]):
        m["uv_max"] = math.inf
    check("UV values", m["uv_max"] <= tol["uv"], f"{m['uv_max']:.3g}")
    rv, rbn, rw = weight_table(ref["w_vertex"], ref["w_bone"], ref["w_value"])
    av, abn, aw = weight_table(act["w_vertex"], act["w_bone"], act["w_value"])
    same = np.array_equal(rv, av) and np.array_equal(rbn, abn)
    check("weight membership", same, f"{len(rv)} != {len(av)} entries" if len(rv) != len(av) else "")
    m["weight_max"] = max_abs(rw, aw) if same else math.inf
    check("weight values", m["weight_max"] <= tol["weight"], f"{m['weight_max']:.3g}")
    check("morph names", list(ref["key_names"]) == list(act["key_names"]),
          f"{list(ref['key_names'])} != {list(act['key_names'])}")
    morph = {}
    if list(ref["key_names"]) == list(act["key_names"]):
        for k, a, b in zip(ref["key_names"], ref["keys"], act["keys"]):
            morph[k] = max_distance(a, b) * 1000
            check("morph delta " + k, morph[k] <= tol["mm"], f"{morph[k]:.6g} mm")
    m["morph_mm"] = morph
    probes = {}
    check("probe set", set(ref["probes"]) == set(act["probes"]))
    for p in sorted(set(ref["probes"]) & set(act["probes"])):
        probes[p] = max_distance(ref["probes"][p], act["probes"][p]) * 1000
        check("live probe " + p, probes[p] <= tol["mm"], f"{probes[p]:.6g} mm")
    m["probe_mm"] = probes
    return m, fail


def bind_joint(parent, values, mpu):
    """FBX column-major global bind matrix, declared +Y up / -Z forward, to Blender world."""
    m = np.asarray(values, np.float64).reshape(4, 4).T
    need(np.isfinite(m).all() and np.array_equal(m[3], [0, 0, 0, 1]), "Invalid FBX bind matrix")
    world = m[[0, 2, 1], :] * np.array([[1.], [-1.], [1.]])
    scale = np.linalg.norm(world[:, :3], axis=0)
    need((scale > 0).all(), "Singular FBX bind matrix")
    return dict(parent=parent, head=(world[:, 3] * mpu).tolist(), axes=(world[:, :3] / scale).tolist())


def orientation_error(ref, act, length_mm, tol):
    """Keep the original component gate. A polar rotation gives a stable angle at tiny errors."""
    r, a = (np.asarray(x, np.float64) for x in (ref, act))
    for q in (r, a):
        need(q.shape == (3, 3) and np.isfinite(q).all() and np.linalg.det(q) > 0
             and max_abs(q.T @ q, np.eye(3)) <= tol["axis"], "improper or non-orthonormal axes")
    u, _, vt = np.linalg.svd(a @ r.T)
    rot = u @ vt
    angle = math.atan2(np.linalg.norm(rot - rot.T) / math.sqrt(8), (np.trace(rot) - 1) * .5)
    # Maximum displacement from the two orientations at one source bone length, including roll.
    return float(angle), float(length_mm * np.linalg.norm(a - r, 2))


def compare_joints(ref, act, tol=TOLERANCE):
    """World head in m and unit columns. The source length only sets a projection radius."""
    fail = []
    if set(ref) != set(act):
        fail.append(f"joint names differ: missing {sorted(set(ref) - set(act))[:8]} "
                    f"extra {sorted(set(act) - set(ref))[:8]}")
    head = axis = angle = projected = 0.0
    details = {}
    for n in sorted(set(ref) & set(act)):
        if ref[n]["parent"] != act[n]["parent"]:
            fail.append(f"joint {n}: parent {ref[n]['parent']} != {act[n]['parent']}")
        h = max_distance(ref[n]["head"], act[n]["head"]) * 1000
        a = max_abs(ref[n]["axes"], act[n]["axes"])
        if h > tol["mm"]:
            fail.append(f"joint {n}: head {h:.6g} mm")
        if a > tol["axis"]:
            fail.append(f"joint {n}: axes {a:.3g}")
        length = ref[n].get("length_mm", 0.0)
        try:
            theta, disp = orientation_error(ref[n]["axes"], act[n]["axes"], length, tol)
        except PortableError as e:
            fail.append(f"joint {n}: {e}")
            theta = disp = math.inf
        if disp > tol["mm"]:
            fail.append(f"joint {n}: projected orientation displacement {disp:.6g} mm")
        angle, projected = max(angle, theta), max(projected, disp)
        details[n] = dict(head_mm=h, axis=a, angle_rad=theta, projected_mm=disp, source_length_mm=length)
        head, axis = max(head, h), max(axis, a)
    return dict(head_mm=head, axis=axis, angle_rad=angle, projected_mm=projected, errors=details), fail


def collect_strings(node, out=None):
    """Gather str/bytes leaves from nested lists, tuples and objects with .props/.elems (parse_fbx)."""
    if out is None:
        out = []
    if isinstance(node, (bytes, bytearray)):
        out.append(bytes(node).decode("utf-8", "replace"))
    elif isinstance(node, str):
        out.append(node)
    elif isinstance(node, (list, tuple)):
        for x in node:
            collect_strings(x, out)
    elif hasattr(node, "props") and hasattr(node, "elems"):
        collect_strings(list(node.props), out)
        collect_strings(list(node.elems), out)
    return out


def private_hits(strings, needles):
    """Return strings that contain any needle, ignoring case and slash direction."""
    norm = lambda s: s.replace("\\", "/").casefold()
    keys = [norm(n).rstrip("/") for n in needles if n and len(norm(n).rstrip("/")) > 3]
    return sorted({s for s in strings if any(k in norm(s) for k in keys)})


_ABSOLUTE = re.compile(r"(^|[\s\"'=])([A-Za-z]:[\\/]|\\\\[^\\]|~[\\/])|^/(?!foobar\.fbx$)\S")


def absolute_paths(strings):
    """Strings that look like absolute or home-relative paths. Blender's fixed '/foobar.fbx' is allowed."""
    return sorted({s for s in strings if _ABSOLUTE.search(s)})


def mutate(mesh, kind, tol=TOLERANCE):
    """Return a deep-copied mesh record with one deliberate defect, or None when not applicable."""
    m = copy.deepcopy(mesh)
    step = 10 * tol["mm"] / 1000.0
    if kind == "position":
        if not len(m["co"]):
            return None
        m["co"] = np.array(m["co"], np.float64)
        m["co"][0, 0] += step
        if "neutral" in m:
            m["neutral"] = m["co"].copy()
    elif kind == "neutral":
        if "neutral" not in m or not len(m["co"]):
            return None
        m["neutral"] = np.array(m["neutral"], np.float64)
        m["neutral"][0, 2] += step
    elif kind == "corner":
        c = np.array(m["corners"])
        if len(c) < 2 or len(m["co"]) < 2:
            return None
        c[0] = (c[0] + 1) % len(m["co"])
        m["corners"] = c
    elif kind == "weight":
        if not len(m["w_value"]):
            return None
        w = np.array(m["w_value"], np.float64)
        w[0] = w[0] - 0.01 if w[0] > 0.02 else w[0] + 0.01
        m["w_value"] = w
    elif kind == "morph":
        if not m["keys"] or not len(m["co"]):
            return None
        m["keys"] = [np.array(k, np.float64) for k in m["keys"]]
        m["keys"][0][0, 1] += step
    elif kind == "uv":
        if not m["uv"] or not len(m["uv"][0]):
            return None
        m["uv"] = [np.array(u, np.float64) for u in m["uv"]]
        m["uv"][0][0, 0] += 100 * tol["uv"]
    elif kind == "material":
        if not len(m["material"]):
            return None
        mat = np.array(m["material"])
        mat[0] += 1
        m["material"] = mat
    elif kind == "probe":
        if not m["probes"] or not len(m["co"]):
            return None
        m["probes"] = {k: np.array(v, np.float64) for k, v in m["probes"].items()}
        m["probes"][sorted(m["probes"])[0]][0, 0] -= step
    else:
        raise ValueError(kind)
    return m


MESH_TAMPERS = ("position", "neutral", "corner", "weight", "morph", "uv", "material", "probe")


def tamper_battery(ref_meshes, act_meshes, ref_joints, act_joints, payload, payload_sha, manifest=None,
                   tol=TOLERANCE):
    """Confirm each comparison rejects a deliberate in-memory defect. Returns name -> verdict.

    Verdicts: 'detected', 'MISSED' or 'not applicable'. Nothing is written to disk.
    """
    out = {}
    if manifest is not None:
        bad = copy.deepcopy(manifest)
        bad["tampered"] = True
        try:
            unseal(bad)
            out["manifest_field"] = "MISSED"
        except PortableError:
            out["manifest_field"] = "detected"
    for kind in MESH_TAMPERS:
        verdict = "not applicable"
        for name in sorted(ref_meshes):
            bad = mutate(act_meshes[name], kind, tol)
            if bad is None:
                continue
            _, fail = compare_mesh(name, ref_meshes[name], bad, tol)
            verdict = "detected" if fail else "MISSED"
            break
        out[kind] = verdict
    if act_joints:
        first = sorted(act_joints)[0]
        for kind in ("joint_head", "joint_axes", "joint_parent"):
            bad = copy.deepcopy(act_joints)
            if kind == "joint_head":
                bad[first]["head"] = list(np.asarray(bad[first]["head"], float) + [10 * tol["mm"] / 1000, 0, 0])
            elif kind == "joint_axes":
                axes = np.array(bad[first]["axes"], float)
                axes[0, 0] += 10 * tol["axis"]
                bad[first]["axes"] = axes.tolist()
            else:
                bad[first]["parent"] = "\x00tampered"
            _, fail = compare_joints(ref_joints, bad, tol)
            out[kind] = "detected" if fail else "MISSED"
    if payload:
        flipped = bytearray(payload)
        flipped[len(flipped) // 2] ^= 0x01
        out["fbx_byte"] = "detected" if bytes_sha256(bytes(flipped)) != payload_sha else "MISSED"
    return out
