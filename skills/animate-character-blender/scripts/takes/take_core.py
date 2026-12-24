"""Blender-free helpers shared by portable_take.py and the offline tests."""
from __future__ import annotations

import hashlib
import json
import math
import re
from fractions import Fraction
from pathlib import Path

import numpy as np

SCHEMA = "portable-take/1"
SUBSTEPS = (1, 2, 4, 8)
TOOL_FILES = ("portable_take.py", "take_core.py", "fbx_binary.py")
NAME = re.compile(r"[^A-Za-z0-9_-]+")

# One armature, one global take, every bone keyed on every sample. These match a
# neutral character FBX written with -Z forward, Y up and FBX_SCALE_UNITS.
EXPORT_SETTINGS = dict(
    use_selection=True, use_visible=False, use_active_collection=False, object_types={"ARMATURE"},
    use_custom_props=False, global_scale=1.0, apply_unit_scale=True, apply_scale_options="FBX_SCALE_UNITS",
    axis_forward="-Z", axis_up="Y", bake_space_transform=False, add_leaf_bones=False,
    primary_bone_axis="Y", secondary_bone_axis="X", use_armature_deform_only=False,
    armature_nodetype="NULL", bake_anim=True, bake_anim_use_all_bones=True,
    bake_anim_use_nla_strips=False, bake_anim_use_all_actions=False,
    bake_anim_force_startend_keying=True, bake_anim_simplify_factor=0.0,
    path_mode="STRIP", embed_textures=False, batch_mode="OFF", use_metadata=True)
IMPORT_SETTINGS = dict(
    use_manual_orientation=False, global_scale=1.0, bake_space_transform=False, use_custom_normals=False,
    use_image_search=False, use_alpha_decals=False, use_anim=True, anim_offset=0.0,
    use_subsurf=False, use_custom_props=False, ignore_leaf_bones=False, force_connect_children=False,
    automatic_bone_orientation=False, primary_bone_axis="Y", secondary_bone_axis="X",
    use_prepost_rot=True)


def need(ok, message):
    if not ok:
        raise ValueError(message)


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def tool_hashes(folder):
    return {name: sha256(Path(folder) / name) for name in TOOL_FILES}


def jsonable(settings):
    return {k: sorted(v) if isinstance(v, set) else v for k, v in settings.items()}


def write_new(path, doc):
    """Write JSON to a path that must not exist yet."""
    text = json.dumps(doc, indent=1, allow_nan=False) + "\n"
    with Path(path).open("x", encoding="utf-8", newline="\n") as f:
        f.write(text)


def safe_stem(name):
    stem = NAME.sub("_", name).strip("_")
    need(stem, f"Action name {name!r} has no usable file characters")
    return stem


def metres_per_unit(system, scale_length):
    need(math.isfinite(scale_length) and scale_length > 0, "Invalid unit scale")
    return 1.0 if system == "NONE" else float(scale_length)


def fbx_unit_factor(system, scale_length):
    """UnitScaleFactor Blender writes with apply_unit_scale and FBX_SCALE_UNITS (centimetres per unit)."""
    return 100.0 * metres_per_unit(system, scale_length)


def check_rate(fps, fps_base, expected):
    need(fps_base == 1.0 and int(fps) == fps and fps > 0, f"Use a whole-number frame rate, found {fps}/{fps_base}")
    need(expected is None or int(fps) == expected, f"Scene runs at {fps} fps, expected {expected}")
    return int(fps)


def check_endpoints(first, last, keyed, substeps):
    need(type(first) is int and type(last) is int and 0 <= first < last,
         f"Endpoints must be whole frames 0 <= first < last, got {first}..{last}")
    need(substeps in SUBSTEPS, f"Substeps must be one of {SUBSTEPS}")
    lo, hi = keyed
    need(lo == first and hi == last,
         f"Requested {first}..{last} but the slot is keyed {lo:g}..{hi:g}. Use the keyed endpoints")


def grid(first, last, substeps):
    """Sample times as exact fractions of a frame, endpoints included."""
    return [Fraction(first * substeps + i, substeps) for i in range((last - first) * substeps + 1)]


def midpoints(times):
    return [(a + b) / 2 for a, b in zip(times, times[1:])]


def split(frame):
    whole = math.floor(frame)
    return whole, float(frame - whole)


def off_grid(key_times, substeps):
    return sum(abs(t * substeps - round(t * substeps)) > 1e-4 for t in key_times)


def metric(matrices, unit):
    """Scale the 3x3 and translation parts to metres. Shape (..., 4, 4)."""
    m = np.array(matrices, dtype=np.float64, copy=True)
    m[..., :3, :] *= unit
    m[..., 3, :] = (0., 0., 0., 1.)
    return m


def local(matrices, parents):
    """Parent-relative transforms. Index 0 is the armature object; its parent is the world."""
    out = np.empty_like(matrices)
    out[:, 0] = matrices[:, 0]
    for i, p in enumerate(parents[1:], 1):
        out[:, i] = np.linalg.solve(matrices[:, p], matrices[:, i])
    return out


def _axes(m):
    lengths = np.linalg.norm(m[..., :3, :3], axis=-2)
    return m[..., :3, :3] / lengths[..., None, :], lengths


def errors(source, imported):
    """Largest translation (m), axis and relative scale differences, with the worst index."""
    pos = np.linalg.norm(source[..., :3, 3] - imported[..., :3, 3], axis=-1)
    (ra, la), (rb, lb) = _axes(source), _axes(imported)
    axis = np.max(np.abs(ra - rb), axis=(-2, -1))
    scale = np.max(np.abs(la - lb) / la, axis=-1)
    i = np.unravel_index(int(np.argmax(pos)), pos.shape)
    return dict(position_m=float(pos.max()), axis=float(axis.max()), scale=float(scale.max()),
                worst=[int(x) for x in i])


def compare(source, imported, parents):
    need(source.shape == imported.shape, f"Sample shapes differ {source.shape} vs {imported.shape}")
    need(np.isfinite(source).all() and np.isfinite(imported).all(), "Non-finite pose samples")
    return dict(world=errors(source, imported), parent_relative=errors(local(source, parents), local(imported, parents)))


def stretch(matrices):
    """Largest relative departure of any bone from the armature object's uniform scale."""
    _, lengths = _axes(matrices)
    base = lengths[:, :1, :1]
    return float(np.max(np.abs(lengths - base) / base))


def root_motion(matrices, names, parents):
    rows = {}
    for i, name in enumerate(names):
        if i == 0 or parents[i] == 0:
            start, end = matrices[0, i, :3, 3], matrices[-1, i, :3, 3]
            rows[name] = dict(start_m=[round(float(x), 9) for x in start], end_m=[round(float(x), 9) for x in end],
                              displacement_m=round(float(np.linalg.norm(end - start)), 9))
    return rows


MANIFEST_FIELDS = {"schema", "tool", "blender", "source", "rig", "export_settings", "import_settings", "takes"}
TAKE_FIELDS = {"action", "slot", "file", "sha256", "bytes", "first", "last", "substeps", "samples", "fps",
               "duration_s", "time_zero_frame", "fcurves", "off_grid_keys", "partial_curves", "ignored",
               "root_motion", "max_stretch"}


def check_manifest(doc, folder, source, tools):
    """Refuse stale or edited output before anything is imported."""
    need(isinstance(doc, dict) and set(doc) == MANIFEST_FIELDS and doc["schema"] == SCHEMA,
         "Not a portable-take/1 manifest")
    need(doc["tool"] == tools, "Manifest was written by a different version of the tool. Export again")
    need(doc["export_settings"] == jsonable(EXPORT_SETTINGS) and doc["import_settings"] == IMPORT_SETTINGS,
         "Manifest records different FBX settings. Export again")
    need(doc["source"]["file"] == Path(source).name, f"Manifest names {doc['source']['file']}, not {Path(source).name}")
    need(doc["source"]["sha256"] == sha256(source), "Source .blend changed since export. Export again")
    takes = doc["takes"]
    need(isinstance(takes, list) and takes, "Manifest lists no takes")
    files = set()
    for t in takes:
        need(set(t) == TAKE_FIELDS, f"Take fields differ: {sorted(set(t) ^ TAKE_FIELDS)}")
        path = Path(folder) / t["file"]
        need(Path(t["file"]).name == t["file"] and path.suffix == ".fbx", f"Unsafe take path {t['file']}")
        need(path.is_file() and sha256(path) == t["sha256"] and path.stat().st_size == t["bytes"],
             f"{t['file']} is missing or changed since export")
        need(t["samples"] == (t["last"] - t["first"]) * t["substeps"] + 1, f"{t['file']}: wrong sample count")
        files.add(t["file"])
    need(len(files) == len(takes), "Duplicate take file")
    extra = {p.name for p in Path(folder).glob("*.fbx")} - files
    need(not extra, f"Unlisted FBX files in the folder: {sorted(extra)}")
    return takes
