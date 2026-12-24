"""Build or verify a head-start study inside background Blender.

    blender --background --factory-startup --disable-autoexec --python-exit-code 17 \
        --python blender_head_start.py -- build SPEC.json --out NEW_DIR
    blender --background --factory-startup --disable-autoexec --python-exit-code 17 \
        NEW_DIR/head.blend --python blender_head_start.py -- verify NEW_DIR

build refuses an existing --out. It writes head.blend, mapping.json, landmarks.json
and qa.json. verify reads them in a fresh process and writes reopen.json; it
never changes the .blend. Exit 1 means a refusal or a failed check.
"""
import json
import math
import sys
from pathlib import Path

import bpy

sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent))
import head_start as hs  # noqa: E402

FILES = ("head.blend", "mapping.json", "landmarks.json", "qa.json")
TOL_M = 1e-6     # float32 storage of coordinates within a metre
TOL_UV = 1e-6


def _write(path, data):
    path.write_text(json.dumps(data, indent=1), encoding="utf8")


def _coords(me):
    flat = [0.0] * (3 * len(me.vertices))
    me.vertices.foreach_get("co", flat)
    return [flat[i:i + 3] for i in range(0, len(flat), 3)]


def _key_coords(kb, n):
    flat = [0.0] * (3 * n)
    kb.data.foreach_get("co", flat)
    return [flat[i:i + 3] for i in range(0, len(flat), 3)]


def _ids(me, name):
    at = me.attributes.get(name)
    if at is None or at.domain != "POINT" or at.data_type != "INT":
        return None
    out = [0] * len(me.vertices)
    at.data.foreach_get("value", out)
    return out


def build(spec_path, out):
    out = Path(out).resolve()
    if out.exists():
        raise hs.SpecError(f"refusing to overwrite existing output {out}")
    spec = hs.load_spec(spec_path)
    if out == Path(spec["source"]["_path"]).parent or out in Path(spec["source"]["_path"]).parents:
        raise hs.SpecError("output must not contain the source OBJ")
    p = hs.plan(spec)
    o = spec["object"]
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob)
    for block in (bpy.data.meshes, bpy.data.cameras, bpy.data.lights, bpy.data.materials):
        for item in list(block):
            block.remove(item)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    scene.unit_settings.length_unit = "METERS"

    me = bpy.data.meshes.new(o["name"])
    me.from_pydata(p["verts"], [], p["quads"])
    if me.validate(verbose=False):
        raise hs.SpecError("Blender mesh validation changed the selection; source topology is unusable")
    if [list(poly.vertices) for poly in me.polygons] != p["quads"]:
        raise hs.SpecError("Blender reordered faces or corners")
    if p["corner_uv"] is not None:
        layer = me.uv_layers.new(name=o["uv_name"])
        flat = [c for face in p["corner_uv"] for uv in face for c in uv]
        layer.data.foreach_set("uv", flat)
    at = me.attributes.new(o["id_attribute"], "INT", "POINT")
    at.data.foreach_set("value", p["ids"])
    obj = bpy.data.objects.new(o["name"], me)
    scene.collection.objects.link(obj)
    obj.shape_key_add(name="Basis", from_mix=False)
    obj["head_start_schema"] = hs.SCHEMA
    obj["source_sha256"] = p["source"]["sha256"]
    obj["source_id_base"] = 0
    obj["source_id_attribute"] = o["id_attribute"]

    ref = p["scale_reference"]
    if ref:
        rme = bpy.data.meshes.new(o["scale_reference"])
        rme.from_pydata([ref["a_m"], ref["b_m"]], [(0, 1)], [])
        robj = bpy.data.objects.new(o["scale_reference"], rme)
        scene.collection.objects.link(robj)
        robj.hide_render = True
        robj["length_m"] = ref["length_m"]
        robj["between"] = f"{ref['from']} -> {ref['to']} centroids"

    stored = _coords(me)
    drift = max(math.dist(a, b) for a, b in zip(stored, p["verts"]))
    if drift > TOL_M:
        raise hs.SpecError(f"stored coordinates drift {drift} m; inputs are too large for float32")
    out.mkdir(parents=True)
    blend = out / "head.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend), compress=True, check_existing=False)

    mapping = {"schema": "head-start-map/1", "object": obj.name, "source_sha256": p["source"]["sha256"],
               "source_id_base": 0, "index_order": "ascending source ID",
               "columns": ["source_id", "blender_index", "x_m", "y_m", "z_m"],
               "vertices": [[s, i] + stored[i] for i, s in enumerate(p["ids"])],
               "faces": p["quads"]}
    world = {n: stored[d["index"]] for n, d in p["landmarks"].items()}
    landmarks = {
        "schema": "head-start-landmarks/1", "object": obj.name,
        "index_base_given": spec["landmarks"]["index_base"], "source_id_base": 0,
        "landmarks": {n: {"source_id": d["source_id"], "index": d["index"], "world_m": world[n]}
                      for n, d in p["landmarks"].items()},
        # Drop-in blocks for the registration and landmark-fit tools.
        "register_views_model": {"units": "m", "up": "+Z", "forward": "-Y", "left": "+X",
                                 "landmarks": world},
        "landmark_fit_anchors": {n: {"vertex": d["index"]} for n, d in p["landmarks"].items()},
    }
    qa = {"schema": "head-start-qa/1", "blender": bpy.app.version_string,
          "spec": spec["_spec_path"], "blend": str(blend),
          "source": p["source"], "frame": p["frame"], "selection": p["selection"],
          "scale_reference": ref, "anchors_m": p["anchors_m"],
          "float32_storage_max_m": drift, "landmark_count": len(world),
          "object": {"name": obj.name, "matrix_world_identity": _identity(obj),
                     "shape_keys": [k.name for k in me.shape_keys.key_blocks],
                     "uv_layers": [u.name for u in me.uv_layers], "id_attribute": o["id_attribute"]},
          "checks": {"float32_storage_within_m": TOL_M}}
    for name, data in (("mapping.json", mapping), ("landmarks.json", landmarks), ("qa.json", qa)):
        _write(out / name, data)
    print(f"head-start built {len(stored)} vertices, {len(p['quads'])} quads, {len(world)} landmarks -> {out}")


def _identity(obj):
    m = obj.matrix_world
    return all(abs(m[r][c] - (1.0 if r == c else 0.0)) < 1e-12 for r in range(4) for c in range(4))


def verify(out):
    out = Path(out).resolve()
    problems = []
    try:
        mapping, lmk, qa = (json.loads((out / n).read_text(encoding="utf8"))
                            for n in ("mapping.json", "landmarks.json", "qa.json"))
    except (OSError, ValueError) as e:
        raise hs.SpecError(f"cannot read outputs in {out}: {e}") from None
    if Path(bpy.data.filepath).resolve() != out / "head.blend":
        raise hs.SpecError("open OUT/head.blend in this Blender process before verify")
    if mapping.get("schema") != "head-start-map/1" or lmk.get("schema") != "head-start-landmarks/1":
        raise hs.SpecError("mapping.json or landmarks.json has the wrong schema")
    try:
        rows = mapping["vertices"]
        faces = mapping["faces"]
        ids = [int(r[0]) for r in rows]
        idx = [int(r[1]) for r in rows]
        xyz = [[float(c) for c in r[2:5]] for r in rows]
        if any(len(r) != 5 for r in rows):
            raise ValueError("row width")
    except (KeyError, TypeError, ValueError, IndexError) as e:
        raise hs.SpecError(f"mapping.json is malformed: {e}") from None
    obj = bpy.data.objects.get(mapping.get("object", ""))
    if obj is None or obj.type != "MESH":
        raise hs.SpecError(f"mesh object {mapping.get('object')!r} missing after reopen")
    me = obj.data
    n = len(me.vertices)
    co = _coords(me)
    attr = qa["object"]["id_attribute"]
    got_ids = _ids(me, attr)
    if idx != list(range(len(rows))):
        problems.append("mapping blender_index column is not 0..n-1 in order")
    if n != len(rows):
        problems.append(f"vertex count {n} != mapping {len(rows)}")
    if got_ids is None:
        problems.append(f"INT point attribute {attr!r} missing")
    elif got_ids != ids:
        problems.append("source ID attribute differs from mapping")
    if ids != sorted(set(ids)):
        problems.append("source IDs are not unique and ascending")
    if n == len(rows):
        worst = max(math.dist(a, b) for a, b in zip(co, xyz))
        if worst > 0.0:
            problems.append(f"vertex coordinates differ from mapping by up to {worst} m")
    else:
        worst = None
    if [list(pl.vertices) for pl in me.polygons] != faces:
        problems.append("faces or corner order differ from mapping")
    if any(pl.loop_total != 4 for pl in me.polygons):
        problems.append("non-quad face present")
    if not _identity(obj):
        problems.append("object transform is not identity; world coordinates would differ from mapping")
    keys = me.shape_keys.key_blocks if me.shape_keys else []
    if [k.name for k in keys] != ["Basis"]:
        problems.append(f"expected only a Basis shape key, got {[k.name for k in keys]}")
    elif _key_coords(keys[0], n) != co:
        problems.append("Basis key differs from mesh coordinates")
    uvn = qa["object"]["uv_layers"]
    if [u.name for u in me.uv_layers] != uvn:
        problems.append(f"UV layers {[u.name for u in me.uv_layers]} != {uvn}")
    for name, d in lmk.get("landmarks", {}).items():
        i = d.get("index")
        if not isinstance(i, int) or not 0 <= i < n:
            problems.append(f"landmark {name}: index {i} out of range")
            continue
        if got_ids and got_ids[i] != d.get("source_id"):
            problems.append(f"landmark {name}: vertex {i} carries source ID {got_ids[i]}, not {d.get('source_id')}")
        if math.dist(co[i], d.get("world_m", [math.inf] * 3)) > 0.0:
            problems.append(f"landmark {name}: world position differs")
        if lmk["register_views_model"]["landmarks"].get(name) != d.get("world_m") or \
                lmk["landmark_fit_anchors"].get(name) != {"vertex": i}:
            problems.append(f"landmark {name}: consumer blocks disagree")
    ref = qa.get("scale_reference")
    rname = None
    if ref:
        robj = next((ob for ob in bpy.data.objects if ob.get("length_m") is not None), None)
        if robj is None or len(robj.data.vertices) != 2:
            problems.append("scale reference object missing")
        else:
            rname = robj.name
            a, b = (robj.matrix_world @ v.co for v in robj.data.vertices)
            if abs((a - b).length - ref["length_m"]) > TOL_M or not robj.hide_render:
                problems.append("scale reference length or render visibility changed")
    if bpy.context.scene.unit_settings.scale_length != 1.0 or bpy.context.scene.unit_settings.system != "METRIC":
        problems.append("scene units are not metric at scale 1")
    rep = {"schema": "head-start-reopen/1", "blender": bpy.app.version_string, "blend": bpy.data.filepath,
           "blend_sha256": hs.sha256(bpy.data.filepath), "vertices": n, "faces": len(me.polygons),
           "landmarks": len(lmk.get("landmarks", {})), "max_coordinate_difference_m": worst,
           "scale_reference": rname, "problems": problems, "ok": not problems}
    target = out / "reopen.json"
    if target.exists():
        raise hs.SpecError(f"refusing to overwrite {target}")
    _write(target, rep)
    print("head-start verify", "ok" if not problems else "FAILED", *problems, sep="\n  ")
    return not problems


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    try:
        if len(argv) == 4 and argv[0] == "build" and argv[2] == "--out":
            build(argv[1], argv[3])
            return 0
        if len(argv) == 2 and argv[0] == "verify":
            return 0 if verify(argv[1]) else 1
        print(__doc__)
        return 2
    except hs.SpecError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    code = main()
    if code:
        sys.stdout.flush()
        sys.stderr.flush()
        import os
        os._exit(code)
