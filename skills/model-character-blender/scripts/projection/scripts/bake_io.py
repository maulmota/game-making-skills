"""Inputs and outputs for the UV projection baker (no Blender needed).

* PNG read/write with the standard library (zlib) and NumPy.
* Views file parsing: the generic `uv-projection-bake/1` views file, or a
  `multiview-registration/1-result` file from a landmark registration.
* Writing the draft, confidence, coverage and provenance maps.
* A hold-out check that re-renders the draft into an unused camera.
"""
from __future__ import annotations

import json
import math
import os
import struct
import zlib
from pathlib import Path

import numpy as np

import uvproject_core as core

SOFTWARE = "uv-projection-bake prototype"


# ---------------------------------------------------------------- PNG I/O
def _chunk(tag, data):
    c = struct.pack(">I", len(data)) + tag + data
    return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(path, arr, bits=8, text=None):
    """Write (H, W), (H, W, 3) or (H, W, 4) floats in [0, 1] (or ints) as PNG."""
    a = np.asarray(arr)
    if a.ndim == 2:
        a = a[..., None]
    H, W, C = a.shape
    ctype = {1: 0, 2: 4, 3: 2, 4: 6}[C]
    if a.dtype.kind == "f":
        a = np.round(np.clip(a, 0, 1) * (2 ** bits - 1))
    a = a.astype(">u2" if bits == 16 else np.uint8)
    raw = np.concatenate([np.zeros((H, 1), np.uint8), a.reshape(H, -1).view(np.uint8)], 1)
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, bits, ctype, 0, 0, 0))
    for k, v in (text or {}).items():
        out += _chunk(b"tEXt", k.encode("latin-1") + b"\0" + v.encode("latin-1", "replace"))
    out += _chunk(b"IDAT", zlib.compress(raw.tobytes(), 6)) + _chunk(b"IEND", b"")
    Path(path).write_bytes(out)


def _unfilter(data, H, stride, bpp):
    rows = np.frombuffer(data, np.uint8).reshape(H, stride + 1)
    out = np.zeros((H, stride), np.uint8)
    prev = np.zeros(stride, np.int32)
    for y in range(H):
        f = rows[y, 0]
        line = rows[y, 1:].astype(np.int32)
        if f == 0:
            cur = line
        elif f == 1:
            cur = line.copy()
            for k in range(bpp):
                cur[k::bpp] = np.cumsum(line[k::bpp]) % 256
        elif f == 2:
            cur = (line + prev) % 256
        elif f in (3, 4):
            cur = line.copy()
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                if f == 3:
                    cur[i] = (cur[i] + (a + b) // 2) % 256
                else:
                    c = prev[i - bpp] if i >= bpp else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    cur[i] = (cur[i] + pr) % 256
        else:
            raise core.BakeError(f"bad PNG filter {f}")
        out[y] = cur
        prev = cur
    return out


def read_png(path):
    """Read a non-interlaced PNG as float32 (H, W, C) in [0, 1].

    Pure-Python unfiltering is slow for large images with Average or
    Paeth rows; Pillow, when installed, is used instead."""
    try:
        from PIL import Image  # optional
        with Image.open(path) as im:
            mode = im.mode
            if mode in ("I;16", "I;16B", "I"):
                return (np.asarray(im, np.float32) / 65535.0)[..., None]
            if mode not in ("L", "LA", "RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in mode or "transparency" in im.info else "RGB")
            a = np.asarray(im)
            a = a[..., None] if a.ndim == 2 else a
            return a.astype(np.float32) / 255.0
    except ImportError:
        pass
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise core.BakeError(f"{path}: not a PNG (install Pillow for other formats)")
    pos, idat, plte, trns = 8, [], None, None
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        tag, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if tag == b"IHDR":
            W, H, bits, ctype, _, _, inter = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"PLTE":
            plte = np.frombuffer(body, np.uint8).reshape(-1, 3)
        elif tag == b"tRNS":
            trns = np.frombuffer(body, np.uint8)
        elif tag == b"IEND":
            break
    if inter:
        raise core.BakeError(f"{path}: interlaced PNG needs Pillow")
    C = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    if bits < 8 and ctype != 3:
        raise core.BakeError(f"{path}: {bits}-bit PNG needs Pillow")
    bpp = max(1, C * bits // 8)
    stride = (W * C * bits + 7) // 8
    raw = _unfilter(zlib.decompress(b"".join(idat)), H, stride, bpp)
    if ctype == 3:
        if bits < 8:
            raw = np.unpackbits(raw, axis=1).reshape(H, -1, bits)[:, :W]
            raw = (raw * (1 << np.arange(bits - 1, -1, -1))).sum(-1).astype(np.uint8)
        rgb = plte[raw].astype(np.float32) / 255
        if trns is not None:
            alpha = np.ones(256, np.float32)
            alpha[:len(trns)] = trns / 255
            return np.concatenate([rgb, alpha[raw][..., None]], -1)
        return rgb
    if bits == 16:
        a = raw.view(">u2").reshape(H, W, C).astype(np.float32) / 65535
    else:
        a = raw.reshape(H, W, C).astype(np.float32) / 255
    return a


def as_rgba(img):
    """Grey, grey+alpha, RGB or RGBA float image -> RGB or RGBA."""
    img = np.asarray(img, np.float32)
    if img.ndim == 2:
        img = img[..., None]
    C = img.shape[2]
    if C == 1:
        return np.repeat(img, 3, 2)
    if C == 2:
        return np.concatenate([np.repeat(img[..., :1], 3, 2), img[..., 1:2]], 2)
    return img[..., :4]


def mask_from_image(img, mode="include"):
    """Mask image -> usable weight. Luminance of the colour channels, times
    alpha when present. mode exclude inverts (white = reject)."""
    img = np.asarray(img, np.float32)
    if img.ndim == 2:
        img = img[..., None]
    C = img.shape[2]
    lum = img[..., :3].mean(2) if C >= 3 else img[..., 0]
    if C in (2, 4):
        lum = lum * img[..., -1]
    if mode == "exclude":
        return 1.0 - lum
    if mode != "include":
        raise core.BakeError(f"mask mode must be include or exclude, not {mode}")
    return lum


def background_key_mask(img, key="auto", tolerance=0.08, scale=4):
    """Usable mask for a photo on a plain backdrop, without a hand-made mask.

    Pixels within `tolerance` (max channel difference, in the image's
    encoding) of the key colour *and connected to the image border* through
    such pixels are rejected. key "auto" takes the median of the outermost
    pixel ring. Region growing runs on a 1/scale image, then is refined at
    full resolution. Returns (mask (H, W) float, key rgb, rejected fraction)."""
    rgb = np.asarray(img, np.float32)[..., :3]
    H, W = rgb.shape[:2]
    if isinstance(key, str):
        if key != "auto":
            raise core.BakeError(f"background key must be 'auto' or [r, g, b], not {key!r}")
        ring = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        key = np.median(ring, 0)
    key = np.asarray(key, np.float32).reshape(3)
    near = np.abs(rgb - key).max(2) <= tolerance
    s = max(1, int(scale))
    h, w = H // s, W // s
    small = near[:h * s, :w * s].reshape(h, s, w, s).mean((1, 3)) > 0.5
    bg = np.zeros_like(small)
    bg[0], bg[-1], bg[:, 0], bg[:, -1] = small[0], small[-1], small[:, 0], small[:, -1]
    for _ in range(h + w):
        p = np.pad(bg, 1)
        grown = (p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:] | bg) & small
        if np.array_equal(grown, bg):
            break
        bg = grown
    # back to full resolution: dilate one coarse cell, then keep only key-like pixels
    p = np.pad(bg, 1)
    bgd = bg | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    full = np.zeros((H, W), bool)
    full[:h * s, :w * s] = np.repeat(np.repeat(bgd, s, 0), s, 1)
    full[h * s:, :] |= near[h * s:, :]
    full[:, w * s:] |= near[:, w * s:]
    full &= near
    return (~full).astype(np.float32), key.tolist(), float(full.mean())


# ----------------------------------------------------------- views files
def _camera_from_dict(d, units_scale=None):
    M = np.asarray(d["matrix_world"], np.float64)
    if units_scale is not None:
        M = M.copy()
        M[:3, 3] = units_scale
    res = d.get("resolution") or d.get("size")
    if not res:
        raise core.BakeError("camera needs resolution [width, height]")
    return core.Camera(M, float(d["lens"]), float(d.get("sensor_width", 36.0)),
                       float(d.get("sensor_height", 24.0)), str(d.get("sensor_fit", "AUTO")),
                       float(d.get("shift_x", 0.0)), float(d.get("shift_y", 0.0)),
                       int(res[0]), int(res[1]), float(d.get("clip_start", 1e-4)))


def _resolve(p, base):
    if p is None:
        return None
    p = Path(os.path.expandvars(os.path.expanduser(str(p))))
    return p if p.is_absolute() else (base / p)


def parse_views(path, image_root=None, mesh_unit_m=None):
    """Read a views file. Returns a list of view specs (dicts) with resolved
    paths, a Camera or a camera object name, and metadata.

    mesh_unit_m: metres per mesh/world unit, for registration results whose
    camera translation is in metres (None = take the result's own units)."""
    path = Path(path)
    try:
        d = json.loads(path.read_text("utf8"))
    except (OSError, json.JSONDecodeError) as e:
        raise core.BakeError(f"cannot read views file {path}: {e}")
    base = Path(image_root) if image_root else path.parent
    schema = d.get("schema", "")
    specs = []
    if schema.startswith("multiview-registration/") and schema.endswith("-result"):
        units = (d.get("model") or {}).get("units", "m")
        to_m = {"m": 1.0, "cm": 0.01, "mm": 0.001, "in": 0.0254, "ft": 0.3048}.get(units)
        if to_m is None:
            raise core.BakeError(f"unknown model units {units}")
        unit_m = mesh_unit_m or to_m
        for name, v in d.get("views", {}).items():
            b = v.get("blender")
            if not b:
                raise core.BakeError(f"registration view {name} has no blender camera")
            loc = np.asarray(b["matrix_world"], float)[:3, 3] / unit_m
            cam = _camera_from_dict(b, units_scale=loc)
            summ = v.get("summary") or {}
            specs.append({"name": name, "camera": cam, "image": _resolve(v.get("image"), base),
                          "mask": None, "mask_mode": "include", "use_alpha": True, "weight": 1.0,
                          "kind": v.get("kind", "unspecified"),
                          "registration_px": summ.get("median_fit_px"),
                          "meta": {"registration_flags": [f.get("code") for f in v.get("flags", [])],
                                   "registration_median_holdout_px": summ.get("median_holdout_px")}})
        return specs, {"source_schema": schema}
    if schema != core.SCHEMA:
        raise core.BakeError(f"views file schema must be {core.SCHEMA} or a multiview-registration result, "
                             f"not {schema!r}")
    unit = float(d.get("units_scale", 1.0))
    if not d.get("views"):
        raise core.BakeError("views file has no views")
    for name, v in d["views"].items():
        cam = None
        if "camera" in v:
            cam = _camera_from_dict(v["camera"])
            if unit != 1.0:
                M = cam.matrix_world.copy()
                M[:3, 3] *= unit
                cam = core.Camera(M, cam.lens_mm, cam.sensor_width_mm, cam.sensor_height_mm, cam.sensor_fit,
                                  cam.shift_x, cam.shift_y, cam.width, cam.height, cam.clip_start * unit)
        elif "camera_object" not in v:
            raise core.BakeError(f"view {name}: give camera or camera_object")
        if "image" not in v:
            raise core.BakeError(f"view {name}: image is required")
        specs.append({"name": name, "camera": cam, "camera_object": v.get("camera_object"),
                      "image": _resolve(v["image"], base), "mask": _resolve(v.get("mask"), base),
                      "mask_mode": v.get("mask_mode", "include"), "use_alpha": bool(v.get("use_alpha", True)),
                      "weight": float(v.get("weight", 1.0)), "kind": v.get("kind", "unspecified"),
                      "registration_px": v.get("registration_px"), "encoding": v.get("encoding"),
                      "background_key": v.get("background_key"), "key_tolerance": v.get("key_tolerance"),
                      "meta": {}})
    return specs, {"source_schema": schema}


def select_views(specs, only=None, exclude=None):
    names = [s["name"] for s in specs]
    for n in (only or []) + (exclude or []):
        if n not in names:
            raise core.BakeError(f"unknown view {n}; views are {names}")
    if only:
        specs = [s for s in specs if s["name"] in only]
    if exclude:
        specs = [s for s in specs if s["name"] not in exclude]
    return specs


def build_view(spec, image, mask=None, background_key=None, key_tolerance=0.08):
    """View from a parsed spec. background_key ('auto' or [r, g, b]) is the
    default for views that do not set their own ("background_key": false
    switches it off for one view)."""
    if spec.get("weight", 1.0) < 0:
        raise core.BakeError(f"view {spec['name']}: weight must be >= 0")
    img = as_rgba(image)
    m = None if mask is None else mask_from_image(mask, spec.get("mask_mode", "include"))
    if m is not None and m.shape != img.shape[:2]:
        raise core.BakeError(f"view {spec['name']}: mask size {m.shape[::-1]} differs from image "
                             f"{img.shape[1]}x{img.shape[0]}")
    meta = dict(spec.get("meta", {}))
    key = spec.get("background_key")
    key = background_key if key is None else key
    if key not in (None, False):
        tol = spec.get("key_tolerance") or key_tolerance
        km, rgb, frac = background_key_mask(img, key, tol)
        m = km if m is None else m * km
        meta.update(background_key=[round(x, 4) for x in rgb], background_key_tolerance=tol,
                    background_rejected_fraction=round(frac, 4))
    return core.View(spec["name"], spec["camera"], img, m, spec.get("use_alpha", True),
                     spec.get("weight", 1.0), spec.get("kind", "unspecified"),
                     spec.get("registration_px"), meta)


def parse_key(text):
    if text is None or text == "auto":
        return text
    try:
        rgb = [float(x) for x in text.split(",")]
    except ValueError:
        rgb = []
    if len(rgb) != 3:
        raise core.BakeError("--background-key takes auto or R,G,B in 0..1")
    return rgb


# ------------------------------------------------------------------ output
PALETTE = np.array([[230, 25, 75], [60, 180, 75], [255, 225, 25], [0, 130, 200], [245, 130, 48],
                    [145, 30, 180], [70, 240, 240], [240, 50, 230], [210, 245, 60], [250, 190, 212],
                    [0, 128, 128], [220, 190, 255], [170, 110, 40], [255, 250, 200], [128, 0, 0],
                    [170, 255, 195]], np.float32) / 255


def confidence_preview(out):
    """Human-readable map: dark grey = outside UV islands, red = in UV but
    unprojected, blue = padding gutter, yellow to green = rising confidence."""
    c = out["confidence"]
    img = np.full(c.shape + (3,), 0.15, np.float32)
    img[out["uv_covered"]] = (0.75, 0.05, 0.05)
    img[out["gutter"]] = (0.1, 0.2, 0.6)
    p = out["projected"]
    t = c[p][:, None]
    img[p] = (1 - t) * np.array([1.0, 0.85, 0.1]) + t * np.array([0.05, 0.7, 0.2])
    return img


def write_outputs(out, report, outdir, views, npz=False):
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    text = {"Description": core.LABEL, "Software": SOFTWARE}
    rgba = np.concatenate([out["color"], out["alpha"][..., None]], 2)
    files = {}
    files["basecolor"] = "basecolor_inferred.png"
    write_png(outdir / files["basecolor"], rgba, 8, text)
    files["confidence"] = "confidence.png"
    write_png(outdir / files["confidence"], out["confidence"], 16,
              {"Description": "per-texel confidence 0..1 (best-view quality x agreement); 0 = no projection",
               "Software": SOFTWARE})
    nmax = max(1, len(views))
    cov = np.stack([out["quality"], np.clip(out["n_views"] / nmax, 0, 1), out["agreement"]], 2)
    files["coverage"] = "coverage_rgb.png"
    write_png(outdir / files["coverage"], cov, 8,
              {"Description": f"R = best-view quality, G = contributing views / {nmax}, B = agreement",
               "Software": SOFTWARE})
    files["preview"] = "confidence_preview.png"
    write_png(outdir / files["preview"], confidence_preview(out), 8, {"Software": SOFTWARE})
    bv = out["best_view"]
    img = np.zeros(bv.shape + (3,), np.float32)
    has = bv >= 0
    img[has] = PALETTE[bv[has] % len(PALETTE)]
    files["best_view"] = "best_view.png"
    write_png(outdir / files["best_view"], img, 8, {"Software": SOFTWARE})
    report["best_view_colours"] = {v.name: [int(x) for x in np.round(PALETTE[i % len(PALETTE)] * 255)]
                                   for i, v in enumerate(views)}
    if npz:
        files["arrays"] = "maps.npz"
        np.savez_compressed(outdir / files["arrays"], **{k: v for k, v in out.items() if isinstance(v, np.ndarray)},
                            **{"weight_" + k: v for k, v in out["per_view_weight"].items()})
    report["files"] = files
    (outdir / "report.json").write_text(json.dumps(report, indent=1, default=_json_default), "utf8")
    return files


def _json_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, Path):
        return str(o)
    raise TypeError(type(o))


# ----------------------------------------------------------------- holdout
def holdout_check(mesh, view, out, opts, occluder_tris=None, outdir=None, strands=None):
    """Render the draft into a held-out camera and compare with its image
    over pixels where the mesh is visible, the image is usable and the draft
    has projected colour. Errors are in the image encoding (0..1)."""
    img = view.image
    H, W = img.shape[:2]
    cam = view.camera.scaled(W, H)
    tex = np.concatenate([out["color"], out["projected"][..., None].astype(np.float32)], 2)
    rend = core.render_reference(mesh, tex, cam, occluder_tris, occluder_color=(0, 0, 0))
    # render_reference sets alpha 1 on every hit; recover projected flag from the texture's 4th channel
    flag = core.render_reference(mesh, np.repeat(tex[..., 3:4], 4, 2), cam, occluder_tris,
                                 occluder_color=(0, 0, 0))[..., 0]
    usable = flag > 0.5
    if strands is not None:
        tris = mesh.world_tris if occluder_tris is None else np.concatenate([mesh.world_tris, occluder_tris])
        zb, _, _, _ = core.zbuffer(cam, tris, np.zeros(len(tris), np.int64))
        dens, _ = core.strand_density(cam, strands, zb, opts)
        usable &= core.strand_cover(dens) <= opts.strand_reject
    if img.shape[2] == 4 and view.use_alpha:
        usable &= img[..., 3] >= opts.alpha_threshold
    if view.mask is not None:
        usable &= view.mask > 0.5
    n = int(usable.sum())
    res = {"view": view.name, "pixels_compared": n}
    if n:
        d = np.abs(rend[..., :3] - img[..., :3])[usable]
        res.update(mean_abs=float(d.mean()), median_abs=float(np.median(d)), p90_abs=float(np.percentile(d, 90)))
        # the same comparison at the draft's own scale: box-filter both images to the median
        # texel footprint, so missing sub-texel detail does not dominate the error
        xy, z = cam.project(mesh.world_tris.reshape(-1, 3))
        xy = xy.reshape(-1, 3, 2)
        ia = 0.5 * np.abs((xy[:, 1, 0] - xy[:, 0, 0]) * (xy[:, 2, 1] - xy[:, 0, 1])
                          - (xy[:, 2, 0] - xy[:, 0, 0]) * (xy[:, 1, 1] - xy[:, 0, 1]))
        uv = mesh.uvs * opts.resolution
        ua = 0.5 * np.abs((uv[:, 1, 0] - uv[:, 0, 0]) * (uv[:, 2, 1] - uv[:, 0, 1])
                          - (uv[:, 2, 0] - uv[:, 0, 0]) * (uv[:, 1, 1] - uv[:, 0, 1]))
        ok = (z.reshape(-1, 3) > 0).all(1) & (ua > 0) & (ia > 0)
        k = int(max(1, round(float(np.median(np.sqrt(ia[ok] / ua[ok]))))) if ok.any() else 1)
        res["texel_scale_px"] = k
        if k > 1:
            u = core.box_downsample(usable[..., None].astype(np.float32), k)[..., 0] > 0.999
            a = core.box_downsample(rend[..., :3], k)
            b = core.box_downsample(np.ascontiguousarray(img[..., :3]), k)
            if u.any():
                d2 = np.abs(a - b)[u]
                res.update(texel_scale_mean_abs=float(d2.mean()), texel_scale_median_abs=float(np.median(d2)),
                           texel_scale_p90_abs=float(np.percentile(d2, 90)))
        # signed mean: a global brightness/colour offset between the draft and this view
        res["mean_signed_rgb"] = (rend[..., :3] - img[..., :3])[usable].mean(0).tolist()
    if outdir is not None:
        diff = np.zeros((H, W, 3), np.float32)
        diff[usable] = np.clip(np.abs(rend[..., :3] - img[..., :3])[usable] * 4, 0, 1)
        write_png(Path(outdir) / f"holdout_{_safe(view.name)}_render.png",
                  np.concatenate([rend[..., :3], usable[..., None].astype(np.float32)], 2), 8,
                  {"Description": "draft re-rendered (unlit, nearest texel) into the held-out camera",
                   "Software": SOFTWARE})
        write_png(Path(outdir) / f"holdout_{_safe(view.name)}_diff_x4.png", diff, 8, {"Software": SOFTWARE})
    return res


def _safe(name):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)


def options_from_args(a):
    o = core.Options()
    for k in o.__dict__:
        v = getattr(a, k, None)
        if v is not None:
            setattr(o, k, v)
    return o


def add_bake_arguments(ap):
    g = ap.add_argument_group("bake")
    g.add_argument("--views", required=True, help="views JSON (uv-projection-bake/1 or a registration result)")
    g.add_argument("--out", required=True, help="new output directory")
    g.add_argument("--image-root", help="base for relative image paths (default: the views file's folder)")
    g.add_argument("--resolution", type=int, help="texture size in texels (square), default 512")
    g.add_argument("--only", nargs="*", help="bake only these views")
    g.add_argument("--exclude", nargs="*", help="leave out these views")
    g.add_argument("--holdout", nargs="*", default=[], help="views to leave out and compare against the draft")
    g.add_argument("--max-angle-deg", dest="max_angle_deg", type=float)
    g.add_argument("--facing-power", dest="facing_power", type=float)
    g.add_argument("--sharpness", type=float)
    g.add_argument("--alpha-threshold", dest="alpha_threshold", type=float)
    g.add_argument("--feather-px", dest="feather_px", type=float)
    g.add_argument("--edge-px", dest="edge_px", type=float)
    g.add_argument("--depth-bias-px", dest="depth_bias_px", type=float)
    g.add_argument("--depth-bias-rel", dest="depth_bias_rel", type=float)
    g.add_argument("--padding", type=int)
    g.add_argument("--max-image-px", dest="max_image_px", type=int)
    g.add_argument("--linear-input", dest="srgb", action="store_false", default=None,
                   help="images and output are linear (default: sRGB-encoded)")
    g.add_argument("--match-exposure", dest="match_exposure", action="store_true", default=None,
                   help="per-view colour gains so overlapping views agree")
    g.add_argument("--exposure-reference", dest="exposure_reference", help="view kept at gain 1")
    g.add_argument("--crease-deg", dest="crease_deg", type=float)
    g.add_argument("--strand-reject", dest="strand_reject", type=float,
                   help="reject samples where strand occluders hide more than this fraction of a pixel")
    g.add_argument("--background-key", help="auto or R,G,B: reject border-connected backdrop pixels "
                   "of this colour in views without their own setting")
    g.add_argument("--key-tolerance", type=float, default=0.08, help="max channel difference for the key")
    g.add_argument("--npz", action="store_true", help="also save all float maps as maps.npz")
    g.add_argument("--allow-existing", action="store_true", help="write into a non-empty output folder")
    return ap


def prepare_outdir(path, allow_existing):
    p = Path(path)
    if p.exists() and any(p.iterdir()) and not allow_existing:
        raise core.BakeError(f"output folder {p} is not empty (use a new folder or --allow-existing)")
    p.mkdir(parents=True, exist_ok=True)
    return p


def peak_memory_mib():
    """Peak resident memory of this process in MiB, or None."""
    try:
        import sys as _sys
        if _sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            c = PMC()
            c.cb = ctypes.sizeof(PMC)
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = wintypes.HANDLE
            gpmi = ctypes.windll.psapi.GetProcessMemoryInfo
            gpmi.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            if not gpmi(k.GetCurrentProcess(), ctypes.byref(c), c.cb):
                return None
            return round(c.PeakWorkingSetSize / 2 ** 20, 1)
        import resource
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(r / 2 ** 20 if _sys.platform == "darwin" else r / 1024, 1)
    except Exception:
        return None


def run(mesh, views, holdouts, opts, outdir, occluder_tris=None, npz=False, extra_report=None, log=print,
        strands=None):
    import time
    t0 = time.time()
    out, report = core.bake(mesh, views, opts, occluder_tris, progress=log, strands=strands)
    report["holdout"] = [holdout_check(mesh, v, out, opts, occluder_tris, outdir, strands) for v in holdouts]
    report["seconds"] = round(time.time() - t0, 2)
    report["peak_memory_mib"] = peak_memory_mib()
    if extra_report:
        report.update(extra_report)
    write_outputs(out, report, outdir, views, npz)
    log(f"projected {report['texels']['projected']} of {report['texels']['uv_covered']} UV texels "
        f"({100 * report['texels']['projected_fraction_of_uv']:.1f}%), mean confidence "
        f"{report['confidence']['mean_projected']:.3f}, {report['seconds']} s, peak memory "
        f"{report['peak_memory_mib']} MiB")
    for w in report["warnings"]:
        log("warning: " + w)
    for h in report["holdout"]:
        log(f"holdout {h['view']}: {h}")
    return out, report
