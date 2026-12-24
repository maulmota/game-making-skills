"""Destination checks, exclusive publication, and small source/reopen fingerprints."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import tempfile


def unused(raw, suffix):
    p = Path(raw).expanduser()
    reserved = os.path.isreserved(p.name) if hasattr(os.path, "isreserved") else p.is_reserved()
    if p.suffix.lower() != suffix or reserved or any(
            ord(c) < 32 or c in '<>:"|?*' for c in p.name):
        raise ValueError(f"Expected an unused {suffix} filename: {raw!r}")
    p = p.parent.resolve(strict=True) / p.name
    if len(os.fsencode(p)) > 940:
        raise ValueError("Use a shorter destination path")
    if not p.parent.is_dir() or os.path.lexists(p):
        raise FileExistsError(p)
    return p


def report(path, record):
    data = json.dumps(record, indent=2, allow_nan=False) + "\n"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(data)


def publish(bpy, target):
    # A sibling temporary file keeps the directory for // relative resources.
    # Exclusive creation at the final name prevents a check/write race.
    fd, raw = tempfile.mkstemp(dir=target.parent, prefix="curve_", suffix=".blend")
    os.close(fd)
    temp = Path(raw)
    prefs = bpy.context.preferences.filepaths
    old = prefs.save_version
    try:
        prefs.save_version = 0
        done = bpy.ops.wm.save_as_mainfile(filepath=raw, copy=True,
            check_existing=False, relative_remap=True)
        if "FINISHED" not in done or temp.stat().st_size < 32:
            raise RuntimeError("Save failed")
        try:
            os.link(temp, target)
        except FileExistsError:
            raise
        except OSError:
            with temp.open("rb") as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    finally:
        prefs.save_version = old
        temp.unlink(missing_ok=True)


def digest(rows):
    h = hashlib.sha256()
    for row in rows:
        h.update(json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def skin_stamp(obj):
    mesh = obj.data
    return dict(active_uv=mesh.uv_layers.active.name,
                geometry=digest(tuple(v.co) for v in mesh.vertices),
                topology=digest(tuple(p.vertices) for p in mesh.polygons),
                uvs={u.name:digest(tuple(x.vector) for x in mesh.attributes[u.name].data)
                     for u in mesh.uv_layers},
                materials=[m.name if m else None for m in mesh.materials],
                assignments=digest(p.material_index for p in mesh.polygons))


def hair_stamp(obj):
    h = obj.data
    def values(name, vector):
        return digest(tuple(x.vector) if vector else x.value for x in h.attributes[name].data)
    return dict(points=values("position", True), roots=values("surface_uv_coordinate", True),
                radii=values("radius", False), assignments=values("material_index", False),
                materials=[[m.name, list(m.diffuse_color)] for m in h.materials])
