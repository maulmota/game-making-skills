#!/usr/bin/env python3
"""Bake registered images onto an OBJ mesh's UVs without Blender.

    python projection_cli.py --mesh MESH.obj --views VIEWS.json --out OUT_DIR
                             [--occluder OTHER.obj ...] [--resolution 512]

The OBJ must carry texture coordinates (vt) on every face; polygons are
fan-triangulated. Coordinates are used as written (OBJ files exported from
Blender with the default "Y up" option are rotated relative to Blender's
world: export with +Z up, or use bake_projection.py inside Blender).
Images are read as PNG (Pillow, if installed, adds other formats).
"""
import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bake_io  # noqa: E402
import uvproject_core as core  # noqa: E402


def read_obj(path, need_uv=True):
    V, VT, VN, tris, uvs, nrm = [], [], [], [], [], []
    have_n = True
    for ln, line in enumerate(Path(path).read_text("utf8", errors="replace").splitlines(), 1):
        p = line.split()
        if not p or p[0].startswith("#"):
            continue
        if p[0] == "v":
            V.append([float(x) for x in p[1:4]])
        elif p[0] == "vt":
            VT.append([float(x) for x in p[1:3]])
        elif p[0] == "vn":
            VN.append([float(x) for x in p[1:4]])
        elif p[0] == "f":
            corners = []
            for c in p[1:]:
                s = c.split("/")
                vi = int(s[0])
                ti = int(s[1]) if len(s) > 1 and s[1] else None
                ni = int(s[2]) if len(s) > 2 and s[2] else None
                vi = vi - 1 if vi > 0 else len(V) + vi
                if ti is not None:
                    ti = ti - 1 if ti > 0 else len(VT) + ti
                if ni is not None:
                    ni = ni - 1 if ni > 0 else len(VN) + ni
                corners.append((vi, ti, ni))
            if need_uv and any(c[1] is None for c in corners):
                raise core.BakeError(f"{path}:{ln}: face without texture coordinates (unwrap the mesh first)")
            for k in range(1, len(corners) - 1):
                tri = (corners[0], corners[k], corners[k + 1])
                tris.append([c[0] for c in tri])
                uvs.append([VT[c[1]] if c[1] is not None else (0.0, 0.0) for c in tri])
                if all(c[2] is not None for c in tri):
                    nrm.append([VN[c[2]] for c in tri])
                else:
                    have_n = False
    if not tris:
        raise core.BakeError(f"{path}: no faces")
    cn = np.array(nrm) if have_n and len(nrm) == len(tris) else None
    return core.Mesh(np.array(V), np.array(tris), np.array(uvs), cn)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mesh", required=True, help="target OBJ with UVs")
    ap.add_argument("--occluder", nargs="*", default=[], help="other OBJ meshes that can hide the target")
    bake_io.add_bake_arguments(ap)
    a = ap.parse_args(argv)
    try:
        outdir = bake_io.prepare_outdir(a.out, a.allow_existing)
        mesh = read_obj(a.mesh)
        occ = None
        if a.occluder:
            occ = np.concatenate([read_obj(p, need_uv=False).world_tris for p in a.occluder])
        specs, info = bake_io.parse_views(a.views, a.image_root)
        specs = bake_io.select_views(specs, a.only, a.exclude)
        views, holdouts = [], []
        for s in specs:
            if s.get("camera") is None:
                raise core.BakeError(f"view {s['name']}: camera_object needs Blender (bake_projection.py)")
            for key in ("image", "mask"):
                if s.get(key) is not None and not Path(s[key]).is_file():
                    raise core.BakeError(f"view {s['name']}: {key} {s[key]} not found")
            img = bake_io.read_png(s["image"])
            mask = bake_io.read_png(s["mask"]) if s.get("mask") else None
            v = bake_io.build_view(s, img, mask, bake_io.parse_key(a.background_key), a.key_tolerance)
            (holdouts if s["name"] in a.holdout else views).append(v)
        missing = set(a.holdout) - {v.name for v in holdouts}
        if missing:
            raise core.BakeError(f"unknown holdout views {sorted(missing)}")
        opts = bake_io.options_from_args(a)
        bake_io.run(mesh, views, holdouts, opts, outdir, occ, a.npz,
                    {"inputs": {"mesh": str(a.mesh), "views": str(a.views), **info,
                                "frontend": "projection_cli.py (OBJ)"}})
    except core.BakeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
