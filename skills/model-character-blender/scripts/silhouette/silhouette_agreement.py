#!/usr/bin/env python3
"""Compare the outer outline of a figure in a reference image and a render from a matched camera.

Offline analysis only: reads images or masks and writes JSON, CSV, a text report and an SVG plot.
Residuals are signed per image row: positive means the render lies outside the reference outline.
"""
import argparse
import csv
import hashlib
import json
import math
import shlex
import sys
from pathlib import Path

import cv2
import numpy as np

VERSION = "1.0"
SCHEMA = "silhouette-agreement/1"
SIDES = {  # what the image-left and image-right outline belong to, for labels only
    "front": ("subject right", "subject left"),
    "back": ("subject left", "subject right"),
    "profile-right": ("back", "front"),
    "profile-left": ("front", "back"),
    "other": ("image left", "image right"),
}


class InputError(ValueError):
    pass


def need(cond, msg):
    if not cond:
        raise InputError(msg)


# ----------------------------------------------------------------------------- images and masks

def read_image(path):
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED) if data.size else None
    need(img is not None, f"Cannot read image: {path}")
    scale = 257.0 if img.dtype == np.uint16 else 1.0
    img = img.astype(np.float32) / scale
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), None
    if img.shape[2] == 4:
        return img[..., :3], img[..., 3] / 255.0
    return img[..., :3], None


def read_mask(path, shape):
    img, alpha = read_image(path)
    m = alpha if alpha is not None and alpha.min() < 0.99 else img.mean(2) / 255.0
    h, w = shape
    need(abs(m.shape[1] / m.shape[0] - w / h) < 0.005 * w / h, f"Mask aspect differs from its image: {path}")
    if m.shape != (h, w):
        m = cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA if m.shape[0] > h else cv2.INTER_LINEAR)
    return np.clip(m, 0, 1).astype(np.float32)


def background_rows(img, side, gate):
    """Track the background colour down both image sides, so a vertical sweep gradient is followed."""
    h = img.shape[0]
    strips = np.concatenate([img[:side].reshape(-1, 3), img[:, :side].reshape(-1, 3), img[:, -side:].reshape(-1, 3)])
    prev = np.median(strips, 0)
    for _ in range(3):
        d = np.linalg.norm(strips - prev, axis=1)
        prev = np.median(strips[d < max(gate, 2 * np.median(d))], 0)
    sides = np.concatenate([img[:, :side], img[:, -side:]], 1)
    est = np.full((h, 3), np.nan, np.float32)
    for y in range(h):
        px = sides[y]
        ok = np.linalg.norm(px - prev, axis=1) < gate
        if ok.sum() >= max(2, side // 2):
            est[y] = prev = np.median(px[ok], 0)
    known = np.isfinite(est[:, 0])
    need(known.mean() > 0.2, "No plain background found along the image sides; supply a mask")
    ys = np.arange(h)
    for c in range(3):
        est[:, c] = np.interp(ys, ys[known], est[known, c])
    k = max(3, int(h * 0.02) | 1)
    padded = np.pad(est, ((k // 2, k // 2), (0, 0)), mode="edge")
    est = np.stack([np.median(padded[i:i + k], 0) for i in range(h)])
    return est, known


def plain_masks(img, a):
    """Two passes: a per-row background tracked down the image sides (follows a sweep), then a smooth
    surface interpolated from confident background pixels (follows vignettes and halos)."""
    h, w = img.shape[:2]
    raw = img
    if a.blur > 0:
        img = cv2.GaussianBlur(img, (0, 0), a.blur)
    side = max(2, round(0.01 * min(h, w)))
    est, known = background_rows(img, side, gate=a.bg_gate)
    bg = np.broadcast_to(est[:, None, :], img.shape)
    sigma = 0.02 * min(h, w)
    for _ in range(2):
        dist = np.linalg.norm(img - bg, axis=2)
        sides = np.concatenate([dist[:, :side], dist[:, -side:]], 1)[known]
        noise = float(np.percentile(sides[sides < a.bg_gate], 95))
        tol = max(a.min_tol, a.tol_k * noise)
        ratio = img.sum(2) / np.maximum(bg.sum(2), 1e-3)
        chroma = np.linalg.norm(img - ratio[..., None] * bg, axis=2)
        shadow = (ratio >= a.shadow_min) & (ratio < 1.0) & (chroma < 0.5 * tol)
        core = (dist > tol) & ~shadow
        near = cv2.dilate(core.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, round(sigma))) > 0
        wgt = ((dist < tol) & ~near).astype(np.float32)
        den = cv2.GaussianBlur(wgt, (0, 0), sigma)
        num = cv2.GaussianBlur(img * wgt[..., None], (0, 0), sigma)
        surf = num / np.maximum(den, 1e-6)[..., None]
        blend = np.clip(den / 0.05, 0, 1)[..., None]   # fall back to the row model deep inside the figure
        bg = blend * surf + (1 - blend) * est[:, None, :]
    strict = (dist > 1.6 * tol) & ~shadow
    loose = dist > 0.6 * tol  # also counts shadow-like pixels: their rows become ambiguous
    # Sub-pixel coverage near the outline: colour distance from the background relative to the
    # contrast of the nearby figure (a linear blend gives coverage exactly), from the unblurred image.
    cb = core.astype(np.uint8)
    k3 = np.ones((3, 3), np.uint8)
    band = (cv2.dilate(cb, k3, iterations=2) > 0) & ~(cv2.erode(cb, k3, iterations=2) > 0)
    raw_dist = np.linalg.norm(raw - bg, axis=2)
    contrast = cv2.dilate(np.where(core & ~band, raw_dist, 0).astype(np.float32), np.ones((7, 7), np.uint8))
    soft = np.clip(raw_dist / np.maximum(contrast, tol), 0, 1)
    soft = np.where(band, np.where(shadow & ~core, 0, soft), core).astype(np.float32)
    info = {"method": "plain", "tolerance": round(tol, 2), "noise_p95": round(noise, 2),
            "background_bgr_top": [round(float(v), 1) for v in est[0]],
            "background_bgr_bottom": [round(float(v), 1) for v in est[-1]],
            "shadow_excluded_fraction": round(float((shadow & (dist > tol)).mean()), 4)}
    return soft, strict, loose, info


def keep_parts(core, strict, loose, keep_frac, info):
    """Keep the largest connected part (and any declared large secondary parts); report the rest."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats((core >= 0.5).astype(np.uint8), connectivity=8)
    need(n > 1, "No figure found: the mask is empty")
    areas = stats[1:, cv2.CC_STAT_AREA]
    big = areas.max()
    keep = [i + 1 for i, ar in enumerate(areas) if ar == big or (keep_frac > 0 and ar >= keep_frac * big)]
    h, w = core.shape
    dropped = []
    for i, ar in enumerate(areas):
        if i + 1 not in keep and ar >= 5e-4 * h * w:
            x, y, bw, bh = stats[i + 1, :4]
            dropped.append({"area_fraction": round(ar / (h * w), 5),
                            "bbox_image_fraction": [round(v, 4) for v in (x / w, y / h, (x + bw) / w, (y + bh) / h)]})
    kept = np.isin(lab, keep)
    nl, llab = cv2.connectedComponents(loose.astype(np.uint8), connectivity=8)
    touching = np.unique(llab[kept & loose])
    loose = np.isin(llab, touching[touching > 0])
    info["parts_kept"] = len(keep)
    info["parts_dropped"] = dropped
    zone = cv2.dilate(kept.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=2) > 0  # keep partial edge pixels
    return np.where(zone, core, 0).astype(np.float32), strict & kept, loose | kept, info


def figure(image_path, mask_path, a):
    img, alpha = read_image(image_path)
    shape = img.shape[:2]
    if mask_path:
        m = read_mask(mask_path, shape)
        return m, m >= 0.9, m >= 0.1, {"method": "explicit mask", "mask": str(mask_path)}, shape
    use_alpha = alpha is not None and (a.background == "alpha" or (a.background == "auto" and alpha.min() < 0.98))
    if use_alpha:
        core, strict, loose, info = alpha, alpha >= 0.9, alpha >= 0.1, {"method": "alpha"}
    else:
        need(a.background != "alpha", f"No transparency in {image_path}")
        core, strict, loose, info = plain_masks(img, a)
    core, strict, loose, info = keep_parts(core, strict, loose, a.keep_parts, info)
    return core, strict, loose, info, shape


def to_frame(m, h, w):
    m = m.astype(np.float32)
    if m.shape == (h, w):
        return m
    return cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA if m.shape[0] > h else cv2.INTER_LINEAR)


# ----------------------------------------------------------------------------- row measurement

def edges(m, valid):
    """Sub-pixel outer edges per row, in continuous x (pixel k spans [k, k+1]); censored where the
    outline meets the image frame or the declared region of interest."""
    f = (m >= 0.5) & valid
    h, w = f.shape
    rows = np.arange(h)
    has = f.any(1)
    i = np.argmax(f, 1)
    j = w - 1 - np.argmax(f[:, ::-1], 1)
    p = np.pad(np.where(valid, m, 0), ((0, 0), (2, 2)))
    left = i + 2 - sum(p[rows, i + k] for k in range(4))          # window i-2 .. i+1
    right = j - 1 + sum(p[rows, j + k] for k in range(1, 5))      # window j-1 .. j+2
    left = np.clip(left, i - 0.5, i + 0.5)
    right = np.clip(right, j + 0.5, j + 1.5)
    vpad = np.pad(valid, ((0, 0), (1, 1)))
    cl = ~vpad[rows, i]            # pixel i-1
    cr = ~vpad[rows, j + 2]        # pixel j+1
    nan = np.where(has, 0, np.nan)
    runs = (f[:, 1:] & ~f[:, :-1]).sum(1) + f[:, 0]
    return {"L": left + nan, "R": right + nan, "cl": cl & has, "cr": cr & has, "runs": runs}


def extent(m, valid):
    f = (m >= 0.5) & valid
    ys = np.flatnonzero(f.any(1))
    if not ys.size:
        return None
    top, bot = int(ys[0]), int(ys[-1])
    vpad = np.pad(valid, ((1, 1), (0, 0)))
    return {"top": top, "bottom": bot + 1,
            "top_censored": bool((f[top] & ~vpad[top]).any()),
            "bottom_censored": bool((f[bot] & ~vpad[bot + 2]).any())}


def side_table(ref, ren, valid):
    """Per-row edges and signed residuals. Edge ambiguity is how far an edge moves between the strict
    and loose segmentation, in each image's own pixels (the render may be resampled to the frame)."""
    e = {k: edges(m, valid) for k, m in (("ref", ref["core"]), ("ren", ren["core"]))}
    amb = {}
    for who, src in (("ref", ref), ("ren", ren)):
        s, lo = edges(src["strict"].astype(np.float32), valid), edges(src["loose"].astype(np.float32), valid)
        for side in "LR":
            d = np.abs(s[side] - lo[side]) / src.get("scale", 1.0)
            d[~np.isfinite(s[side]) & np.isfinite(lo[side])] = np.inf
            amb[who + side] = d
    t = {"ref_L": e["ref"]["L"], "ref_R": e["ref"]["R"], "ren_L": e["ren"]["L"], "ren_R": e["ren"]["R"],
         "res_L": e["ref"]["L"] - e["ren"]["L"], "res_R": e["ren"]["R"] - e["ref"]["R"],
         "cen_L": e["ref"]["cl"] | e["ren"]["cl"], "cen_R": e["ref"]["cr"] | e["ren"]["cr"],
         "amb_L": np.fmax(amb["refL"], amb["renL"]), "amb_R": np.fmax(amb["refR"], amb["renR"]),
         "runs_ref": e["ref"]["runs"], "runs_ren": e["ren"]["runs"]}
    t["width"] = t["res_L"] + t["res_R"]
    t["shift"] = (t["ren_L"] + t["ren_R"] - t["ref_L"] - t["ref_R"]) / 2
    return t


def summary(v, L):
    v = v[np.isfinite(v)]
    if not v.size:
        return None
    k = int(np.argmax(np.abs(v)))
    return {"n": int(v.size), "median_px": r3(np.median(v)), "mean_px": r3(v.mean()),
            "p90_abs_px": r3(np.percentile(np.abs(v), 90)), "max_abs_px": r3(abs(v[k])),
            "median_norm": r5(np.median(v) / L), "p90_abs_norm": r5(np.percentile(np.abs(v), 90) / L)}


def r3(x):
    return None if x is None or not np.isfinite(x) else round(float(x), 3)


def r5(x):
    return None if x is None or not np.isfinite(x) else round(float(x), 5)


def measure(ref, ren, valid, regions, rows, L, a):
    t = side_table(ref, ren, valid)
    t["amb_thr"] = a.ambiguous_px
    h = valid.shape[0]
    A = (ref["core"] >= 0.5) & valid
    B = (ren["core"] >= 0.5) & valid
    clear = {}
    for s in "LR":
        ok = np.isfinite(t["res_" + s]) & ~t["cen_" + s]
        clear[s] = ok & (t["amb_" + s] <= a.ambiguous_px)
        t["ok_" + s] = ok
    out = {"regions": {}, "rows": {}}
    for name, (y0, y1) in regions.items():
        sel = np.zeros(h, bool)
        sel[max(0, y0):min(h, y1)] = True
        present = sel & (np.isfinite(t["ref_L"]) | np.isfinite(t["ren_L"]))
        both = clear["L"] & clear["R"] & sel
        inter, union = (A & B)[sel].sum(), (A | B)[sel].sum()
        reg = {"rows_px": [int(y0), int(y1)], "rows_with_figure": int(present.sum()),
               "iou": r5(inter / union) if union else None}
        for s, label in (("L", "left"), ("R", "right")):
            reg[label] = {"rows_clear": int((clear[s] & sel).sum()),
                          "rows_censored": int((t["cen_" + s] & present).sum()),
                          "rows_ambiguous": int((t["ok_" + s] & ~clear[s] & sel).sum()),
                          "rows_missing": int((present & ~np.isfinite(t["res_" + s]) & ~t["cen_" + s]).sum()),
                          "residual": summary(t["res_" + s][clear[s] & sel], L),
                          "residual_incl_ambiguous": summary(t["res_" + s][t["ok_" + s] & sel], L),
                          "ambiguity_median_src_px": r3(np.median(np.minimum(t["amb_" + s][t["ok_" + s] & sel], 999)))
                          if (t["ok_" + s] & sel).any() else None}
        reg["width_difference"] = summary(t["width"][both], L)
        reg["centre_shift"] = summary(t["shift"][both], L)
        reg["rows_part_count_differs"] = int((sel & present & (t["runs_ref"] != t["runs_ren"])).sum())
        ys = np.flatnonzero(present)
        reg["bands"] = []
        for band in (np.array_split(np.arange(ys[0], ys[-1] + 1), min(a.bands, len(ys))) if ys.size and a.bands else []):
            med = lambda key, ok: r3(np.median(t[key][band][ok[band]])) if ok[band].any() else None
            reg["bands"].append({"rows_px": [int(band[0]), int(band[-1]) + 1],
                                 "left_px": med("res_L", clear["L"]), "right_px": med("res_R", clear["R"]),
                                 "width_px": med("width", clear["L"] & clear["R"]),
                                 "clear_rows": [int(clear["L"][band].sum()), int(clear["R"][band].sum())],
                                 "rows": int(len(band))})
        out["regions"][name] = reg
    for name, y in rows.items():
        band = np.arange(max(0, y - a.row_band), min(h, y + a.row_band + 1))
        rec = {"row_px": int(y)}
        for s, label in (("L", "left"), ("R", "right")):
            vals = t["res_" + s][band][t["ok_" + s][band]]
            rec[label + "_px"] = r3(np.median(vals)) if vals.size else None
            rec[label + "_flag"] = ("censored" if t["cen_" + s][band].any() else "missing" if not vals.size
                                    else "ambiguous" if np.nanmax(t["amb_" + s][band]) > a.ambiguous_px else "clear")
        wr = (t["ref_R"] - t["ref_L"])[band]
        wn = (t["ren_R"] - t["ren_L"])[band]
        both = t["ok_L"][band] & t["ok_R"][band]
        if both.any():
            rec.update(ref_width_px=r3(np.median(wr[both])), render_width_px=r3(np.median(wn[both])),
                       width_ratio=r5(np.median(wn[both]) / np.median(wr[both])))
            rec["width_difference_px"] = r3(rec["render_width_px"] - rec["ref_width_px"])
            rec["width_difference_norm"] = r5(rec["width_difference_px"] / L)
        out["rows"][name] = rec
    er, en = extent(ref["core"], valid), extent(ren["core"], valid)
    if er and en:
        out["extent"] = {"reference": er, "render": en,
                         "top_px": None if er["top_censored"] or en["top_censored"] else er["top"] - en["top"],
                         "bottom_px": None if er["bottom_censored"] or en["bottom_censored"] else en["bottom"] - er["bottom"]}
    return out, t


# ----------------------------------------------------------------------------- constrained alignment

def outline_points(m, domain, rows, limit=6000):
    b = (m >= 0.5).astype(np.uint8)
    cs, _ = cv2.findContours(b, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return np.zeros((0, 2))
    p = np.concatenate([c[:, 0, :] for c in cs]).astype(np.float64)
    safe = cv2.erode(np.pad(domain.astype(np.uint8), 3), np.ones((5, 5), np.uint8))[3:-3, 3:-3] > 0
    xi, yi = p[:, 0].astype(int), p[:, 1].astype(int)
    p = p[safe[yi, xi] & (yi >= rows[0]) & (yi < rows[1])] + 0.5
    return p[:: max(1, len(p) // limit)]


def dist_map(m):
    b = (m >= 0.5).astype(np.uint8)
    edge = b - cv2.erode(b, np.ones((3, 3), np.uint8))
    return cv2.distanceTransform((1 - edge).astype(np.uint8), cv2.DIST_L2, 5)


def bilinear(img, pts, domain, cap):
    """Distance at continuous points; points outside the comparison domain count as the cap."""
    mx = (pts[:, :1] - 0.5).astype(np.float32)
    my = (pts[:, 1:] - 0.5).astype(np.float32)
    v = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=cap)[:, 0]
    ok = cv2.remap(domain, mx, my, cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0)[:, 0]
    return np.where(ok > 0, np.minimum(v, cap), cap)


class Aligner:
    def __init__(self, ref, ren, ref_dom, ren_dom, rows, centre, cap):
        self.pr = outline_points(ref, ref_dom, rows)
        self.pn = outline_points(ren, ren_dom, rows)
        need(len(self.pr) > 20 and len(self.pn) > 20, "Too few uncensored outline points to align")
        self.dr, self.dn = dist_map(ref), dist_map(ren)
        self.ref_dom, self.ren_dom = ref_dom.astype(np.float32), ren_dom.astype(np.float32)
        self.c, self.cap = np.asarray(centre, float), cap

    def cost(self, p, ir=None, inn=None):
        s, tx, ty = math.exp(p[0]), p[1], p[2]
        t = np.array([tx, ty])
        pn = self.pn if inn is None else self.pn[inn]
        pr = self.pr if ir is None else self.pr[ir]
        fwd = bilinear(self.dr, s * (pn - self.c) + self.c + t, self.ref_dom, self.cap)
        back = bilinear(self.dn, (pr - self.c - t) / s + self.c, self.ren_dom, self.cap)
        return 0.5 * (np.mean(fwd ** 2) + np.mean(back ** 2))

    def refine(self, p, steps, use_scale, **kw):
        p, f = np.array(p, float), self.cost(p, **kw)
        steps = np.array(steps, float)
        dims = [0, 1, 2] if use_scale else [1, 2]
        while steps[1] > 0.01:
            moved = False
            for d in dims:
                for sgn in (1, -1):
                    q = p.copy()
                    q[d] += sgn * steps[d]
                    fq = self.cost(q, **kw)
                    if fq < f:
                        p, f, moved = q, fq, True
            if not moved:
                steps /= 2
        return p, f


def align(ref, ren, valid, rows, L, a):
    h, w = valid.shape
    ys, xs = np.nonzero((ref["core"] >= 0.5) & valid)
    sel = (ys >= rows[0]) & (ys < rows[1])
    centre = (xs[sel].mean() + 0.5, ys[sel].mean() + 0.5)
    cap = max(3.0, 0.03 * L)
    al = Aligner(ref["core"], ren["core"], valid, valid, rows, centre, cap)
    use_scale = a.align == "scale-translate"
    r = a.align_range * L
    grid_t = np.linspace(-r, r, 15)
    grid_s = np.log(np.linspace(1 - a.align_range * 2, 1 + a.align_range * 2, 15)) if use_scale else [0.0]
    sub_r = np.arange(0, len(al.pr), max(1, len(al.pr) // 600))
    sub_n = np.arange(0, len(al.pn), max(1, len(al.pn) // 600))
    best = min(((al.cost((ls, tx, ty), sub_r, sub_n), (ls, tx, ty))
                for ls in grid_s for tx in grid_t for ty in grid_t), key=lambda x: x[0])[1]
    step = [0.01, r / 8, r / 8]
    p, f = al.refine(best, step, use_scale)
    rng = np.random.default_rng(a.seed)
    draws = []
    for _ in range(a.bootstrap):
        kw = {}
        for key, pts in (("ir", al.pr), ("inn", al.pn)):
            nb = 20
            blocks = np.array_split(np.arange(len(pts)), nb)
            kw[key] = np.concatenate([blocks[i] for i in rng.integers(0, nb, nb)])
        draws.append(al.refine(p, [0.004, 2.0, 2.0], use_scale, **kw)[0])
    draws = np.array(draws) if draws else np.zeros((0, 3))
    s = math.exp(p[0])
    M = np.array([[s, 0, (1 - s) * centre[0] + p[1]], [0, s, (1 - s) * centre[1] + p[2]]])

    def sd(k, f=float):
        return r5(np.std([f(d[k]) for d in draws], ddof=1)) if len(draws) > 1 else None
    res = {"mode": a.align, "scale": r5(s), "tx_px": r3(p[1]), "ty_px": r3(p[2]),
           "about_px": [r3(centre[0]), r3(centre[1])],
           "matrix_render_to_reference": [[r5(v) for v in row] for row in M],
           "tx_norm": r5(p[1] / L), "ty_norm": r5(p[2] / L),
           "uncertainty": {"method": f"block bootstrap of outline points, {a.bootstrap} draws",
                           "scale_sd": sd(0, math.exp) if use_scale else 0.0,
                           "tx_sd_px": sd(1), "ty_sd_px": sd(2)},
           "rms_outline_distance_px": {"unaligned": r3(math.sqrt(al.cost((0, 0, 0)))), "aligned": r3(math.sqrt(f))},
           "cap_px": r3(cap), "outline_points": {"reference": len(al.pr), "render": len(al.pn)}}
    return res, M


def warp(ren, valid, M):
    h, w = valid.shape
    wa = lambda m: cv2.warpAffine(m.astype(np.float32), M, (w, h), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    inside = wa(np.ones((h, w))) >= 0.999
    return ({"core": wa(ren["core"]), "strict": wa(ren["strict"]) >= 0.5, "loose": wa(ren["loose"]) >= 0.5,
             "scale": ren["scale"] * M[0, 0]},
            valid & inside)


# ----------------------------------------------------------------------------- output

def svg_plot(path, t_un, t_al, regions, rows, size, title, sides):
    h, w = size
    ph = 640
    k = ph / h
    pw = w * k
    rw = 360
    inreg = np.zeros(h, bool)
    for y0, y1 in regions.values():
        inreg[max(0, y0):min(h, y1)] = True
    lim = 1.0
    for t in [t_un] + ([t_al] if t_al else []):
        for s in "LR":
            v = t["res_" + s][t["ok_" + s] & inreg]
            if v.size:
                lim = max(lim, float(np.percentile(np.abs(v), 98)))
    mag = 10 ** math.floor(math.log10(lim / 3))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag * 3 >= lim)
    lim = step * math.ceil(lim / step)
    W, H, ox, oy = 60 + pw + 70 + rw + 80, ph + 150, 60, 60
    rx = ox + pw + 70
    xr = lambda v: rx + rw / 2 + v / lim * rw / 2
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W:.0f}" height="{H}" viewBox="0 0 {W:.0f} {H}" '
         'font-family="sans-serif" font-size="11">', '<rect width="100%" height="100%" fill="white"/>',
         f'<text x="{ox}" y="22" font-size="14" font-weight="bold">{esc(title)}</text>',
         f'<text x="{ox}" y="40">Outer outline per row, reference frame. Residual + = render outside reference. '
         f'Image left = {esc(sides[0])}, image right = {esc(sides[1])}.</text>',
         f'<rect x="{ox}" y="{oy}" width="{pw:.1f}" height="{ph}" fill="none" stroke="#999"/>',
         f'<rect x="{rx}" y="{oy}" width="{rw}" height="{ph}" fill="none" stroke="#999"/>',
         f'<clipPath id="res"><rect x="{rx}" y="{oy}" width="{rw}" height="{ph}"/></clipPath>']
    for i, (name, (y0, y1)) in enumerate(regions.items()):
        y0c, y1c = max(0, y0), min(h, y1)
        for x0, bw in ((ox, pw), (rx, rw)):
            o.append(f'<rect x="{x0:.1f}" y="{oy + y0c * k:.1f}" width="{bw:.1f}" height="{(y1c - y0c) * k:.1f}" '
                     f'fill="{["#e8f0fb", "#fbf3e4", "#eaf6ea", "#f6e9f3"][i % 4]}" fill-opacity="0.55"/>')
        stack = sum(1 for (a0, _) in list(regions.values())[:i] if abs(max(0, a0) - y0c) * k < 12)
        o.append(f'<text x="{rx + rw + 4}" y="{oy + y0c * k + 11 + 12 * stack:.1f}" font-size="10">{esc(name)}</text>')
    for v in np.arange(-lim, lim + step / 2, step):
        o.append(f'<line x1="{xr(v):.1f}" y1="{oy}" x2="{xr(v):.1f}" y2="{oy + ph}" stroke="#ddd"/>')
        o.append(f'<text x="{xr(v):.1f}" y="{oy + ph + 14}" text-anchor="middle">{v:g}</text>')
    o.append(f'<line x1="{xr(0):.1f}" y1="{oy}" x2="{xr(0):.1f}" y2="{oy + ph}" stroke="#555"/>')
    o.append(f'<text x="{rx + rw / 2}" y="{oy + ph + 30}" text-anchor="middle">signed residual (px, reference frame)</text>')
    thr = t_un["amb_thr"]
    amb = ((t_un["ok_L"] & (t_un["amb_L"] > thr)) | (t_un["ok_R"] & (t_un["amb_R"] > thr))) & inreg
    for y in np.flatnonzero(amb)[::2]:
        o.append(f'<rect x="{rx}" y="{oy + y * k:.1f}" width="{rw}" height="{max(1, 2 * k):.1f}" fill="#bbb" fill-opacity="0.35"/>')
    for name, y in rows.items():
        o.append(f'<line x1="{ox}" y1="{oy + y * k:.1f}" x2="{rx + rw}" y2="{oy + y * k:.1f}" stroke="#777" stroke-dasharray="2 3"/>')
        o.append(f'<text x="{ox - 4}" y="{oy + y * k + 3:.1f}" text-anchor="end" font-size="9">{esc(name)}</text>')

    def poly(xs, ok, colour, dash="", fx=lambda v: ox + v * k, width=1.4, clip=""):
        ys = np.arange(len(xs))
        good = ok & np.isfinite(xs)
        for run in np.split(ys, np.flatnonzero(np.diff(good.astype(int)) != 0) + 1):
            if good[run[0]] and len(run) > 1:
                pts = " ".join(f"{fx(xs[y]):.1f},{oy + (y + 0.5) * k:.1f}" for y in run[:: max(1, len(run) // 400)])
                o.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="{width}" {dash} {clip}/>')

    every = np.ones(h, bool)
    for s in "LR":
        poly(t_un["ref_" + s], every, "#222", width=1.8)
        poly(t_un["ren_" + s], every, "#d55e00")
        if t_al:
            poly(t_al["ren_" + s], every, "#0072b2", 'stroke-dasharray="5 3"')
    for s, col in (("L", "#7b3294"), ("R", "#1b9e77")):
        clip = 'clip-path="url(#res)"'
        poly(t_un["res_" + s], t_un["ok_" + s] & inreg, col, fx=xr, clip=clip)
        if t_al:
            poly(t_al["res_" + s], t_al["ok_" + s] & inreg, col, 'stroke-dasharray="5 3"', fx=xr, clip=clip)
    legend = [("#222", "", "reference outline"), ("#d55e00", "", "render, unaligned"),
              ("#7b3294", "", "left residual"), ("#1b9e77", "", "right residual")]
    if t_al:
        legend += [("#0072b2", "5 3", "render, aligned (dashed)"), ("#555", "5 3", "aligned residuals dashed")]
    legend.append(("#bbb", "", "grey band: ambiguous edge rows"))
    for i, (col, dash, label) in enumerate(legend):
        x = ox + (i % 4) * 230
        y = oy + ph + 54 + (i // 4) * 18
        o.append(f'<line x1="{x}" y1="{y - 4}" x2="{x + 22}" y2="{y - 4}" stroke="{col}" stroke-width="2" '
                 f'stroke-dasharray="{dash}"/><text x="{x + 27}" y="{y}">{esc(label)}</text>')
    o.append("</svg>")
    Path(path).write_text("\n".join(o), encoding="utf-8")


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_csv(path, t_un, t_al, regions, scale_y):
    names = ["row", "pos", "region", "ref_left", "ref_right", "render_left", "render_right", "left_px",
             "right_px", "width_px", "shift_px", "left_ambiguity_src_px", "right_ambiguity_src_px", "left_flag", "right_flag"]
    if t_al:
        names += ["aligned_left_px", "aligned_right_px", "aligned_left_flag", "aligned_right_flag"]
    flag = lambda t, s, y: ("censored" if t["cen_" + s][y] else "missing" if not t["ok_" + s][y]
                            else "ambiguous" if t["amb_" + s][y] > t["amb_thr"] else "clear")
    with open(path, "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(names)
        for y in range(len(t_un["res_L"])):
            reg = [n for n, (a, b) in regions.items() if a <= y < b]
            if not reg or not (np.isfinite(t_un["ref_L"][y]) or np.isfinite(t_un["ren_L"][y])):
                continue
            row = [y, r5(scale_y(y)), "|".join(reg)] + [r3(t_un[k][y]) for k in
                   ("ref_L", "ref_R", "ren_L", "ren_R", "res_L", "res_R", "width", "shift")]
            row += [r3(min(t_un["amb_L"][y], 999)), r3(min(t_un["amb_R"][y], 999)), flag(t_un, "L", y), flag(t_un, "R", y)]
            if t_al:
                row += [r3(t_al["res_L"][y]), r3(t_al["res_R"][y]), flag(t_al, "L", y), flag(t_al, "R", y)]
            wr.writerow(row)


def report_text(res):
    L = res["normalisation"]["length_px"]
    lines = [f"Silhouette agreement {VERSION}: {res['inputs']['reference']['path']} vs {res['inputs']['render']['path']}",
             f"Frame {res['frame']['width']}x{res['frame']['height']} px (reference); render scaled x{res['frame']['render_to_frame_scale']}.",
             f"Length unit {L} px = {res['normalisation']['basis']}"
             + (f" = {res['normalisation']['physical']['length']} {res['normalisation']['physical']['unit']}" if res['normalisation'].get('physical') else "")
             + ". + = render outside reference.",
             f"Image left = {res['sides']['image_left']}, image right = {res['sides']['image_right']}."]
    for label, block in (("UNALIGNED (as rendered)", res["unaligned"]), ("ALIGNED (" + str(res["alignment"] and res["alignment"]["mode"]) + ")", res.get("aligned"))):
        if not block:
            continue
        lines.append("")
        lines.append(label)
        for name, reg in block["regions"].items():
            lines.append(f"  region {name} rows {reg['rows_px']}  IoU {reg['iou']}")
            for side in ("left", "right"):
                s = reg[side]
                r = s["residual"]
                txt = (f"median {r['median_px']:+.2f} px ({100 * r['median_norm']:+.2f}%), p90|.| {r['p90_abs_px']:.2f}, max|.| {r['max_abs_px']:.2f}"
                       if r else "no clear rows")
                lines.append(f"    {side:5s}: {txt}; rows clear {s['rows_clear']}, ambiguous {s['rows_ambiguous']}, censored {s['rows_censored']}")
                ra = s["residual_incl_ambiguous"]
                if ra and s["rows_ambiguous"]:
                    lines.append(f"           incl. ambiguous rows: median {ra['median_px']:+.2f} px, p90|.| {ra['p90_abs_px']:.2f}; "
                                 f"median edge ambiguity {s['ambiguity_median_src_px']} src px")
            for key in ("width_difference", "centre_shift"):
                r = reg[key]
                if r:
                    lines.append(f"    {key}: median {r['median_px']:+.2f} px ({100 * r['median_norm']:+.2f}%)")
            if reg["bands"]:
                lines.append("    band rows      left px  right px  width px  clear rows L/R")
                fmt = lambda v: "     -  " if v is None else f"{v:+8.1f}"
                for b in reg["bands"]:
                    lines.append(f"    {b['rows_px'][0]:5d}-{b['rows_px'][1]:<5d} {fmt(b['left_px'])} {fmt(b['right_px'])}  "
                                 f"{fmt(b['width_px'])}  {b['clear_rows'][0]}/{b['clear_rows'][1]} of {b['rows']}")
        for name, r in block["rows"].items():
            wd = r.get("width_difference_px")
            lines.append(f"  row {name} y={r['row_px']}: left {r['left_px']} ({r['left_flag']}), right {r['right_px']} ({r['right_flag']})"
                         + (f", width ref {r['ref_width_px']} render {r['render_width_px']} diff {wd:+.2f} px" if wd is not None else ""))
        if block.get("extent"):
            e = block["extent"]
            lines.append(f"  extent: top {e['top_px']} px, bottom {e['bottom_px']} px (+ = render extends further; None = censored)")
    if res["alignment"]:
        al = res["alignment"]
        u = al["uncertainty"]
        lines += ["", f"Alignment {al['mode']}: scale {al['scale']} (sd {u['scale_sd']}), t = ({al['tx_px']}, {al['ty_px']}) px "
                  f"(sd {u['tx_sd_px']}, {u['ty_sd_px']}); RMS outline distance {al['rms_outline_distance_px']['unaligned']} -> {al['rms_outline_distance_px']['aligned']} px"]
    lines += ["", "Warnings:"] + [f"  - {w}" for w in res["warnings"]] if res["warnings"] else []
    lines += ["", "Command: " + res["command"]]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- driver

def parse_named(items, n, what):
    out = {}
    for item in items or []:
        parts = item.split(":")
        need(len(parts) == n + 1 and parts[0], f"Use NAME:{':'.join(['VALUE'] * n)} for {what}: {item!r}")
        need(parts[0] not in out, f"Duplicate {what} name {parts[0]!r}")
        try:
            out[parts[0]] = [float(v) for v in parts[1:]]
        except ValueError:
            raise InputError(f"Bad number in {what} {item!r}")
    return out


def options(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--reference", required=True, type=Path, help="Reference image (defines the measurement frame)")
    p.add_argument("--render", required=True, type=Path, help="Render from the matched camera, same aspect ratio")
    p.add_argument("--reference-mask", type=Path, help="Explicit figure mask for the reference (white = figure)")
    p.add_argument("--render-mask", type=Path, help="Explicit figure mask for the render (white = figure)")
    p.add_argument("--out", required=True, type=Path, help="Output folder (files are not overwritten)")
    p.add_argument("--background", choices=("auto", "alpha", "plain"), default="auto")
    p.add_argument("--units", choices=("figure", "image", "px"), default="figure",
                   help="Units for --region and --row: figure = 0 at the reference top, 1 at its bottom")
    p.add_argument("--region", action="append", metavar="NAME:TOP:BOTTOM", help="Vertical band; repeatable")
    p.add_argument("--row", action="append", metavar="NAME:POS", help="Named anatomical row; repeatable")
    p.add_argument("--roi", metavar="X0,Y0,X1,Y1", help="Declared measuring box in image fractions")
    p.add_argument("--roi-mask", type=Path, help="Declared measuring area in the reference frame (white = use)")
    p.add_argument("--view", choices=list(SIDES), default="other", help="Labels image sides anatomically")
    p.add_argument("--align", choices=("none", "translate", "scale-translate"), default="none")
    p.add_argument("--align-region", help="Region used to fit the alignment (default: the first region)")
    p.add_argument("--align-range", type=float, default=0.08, help="Search range, fraction of the length unit")
    p.add_argument("--bootstrap", type=int, default=24)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--norm-region", help="Region whose reference height is the length unit (default: first)")
    p.add_argument("--physical-length", type=float, help="Real size of the length unit, e.g. 1.78")
    p.add_argument("--physical-unit", default="m")
    p.add_argument("--tol-k", type=float, default=3.0, help="Background tolerance in multiples of noise p95")
    p.add_argument("--min-tol", type=float, default=12.0, help="Minimum colour distance (0-255 scale)")
    p.add_argument("--bg-gate", type=float, default=30.0, help="Colour distance tracked as background")
    p.add_argument("--shadow-min", type=float, default=0.45, help="Darkest neutral shade still read as shadow")
    p.add_argument("--blur", type=float, default=1.0, help="Gaussian sigma before plain-background test")
    p.add_argument("--keep-parts", type=float, default=0.0,
                   help="Also keep separate parts at least this fraction of the largest (0 = largest only)")
    p.add_argument("--ambiguous-px", type=float, default=4.0,
                   help="Flag an edge that moves more than this (source pixels) between strict and loose thresholds")
    p.add_argument("--row-band", type=int, default=2, help="Rows either side averaged for a named row")
    p.add_argument("--bands", type=int, default=10, help="Equal sub-bands reported within each region")
    p.add_argument("--overwrite", action="store_true")
    a = p.parse_args(argv)
    need(0 < a.align_range < 0.4 and a.bootstrap >= 0 and a.ambiguous_px > 0 and a.row_band >= 0, "Invalid option value")
    return a


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(argv=None):
    a = options(argv)
    names = ["result.json", "rows.csv", "report.txt", "plot.svg"]
    a.out.mkdir(parents=True, exist_ok=True)
    clash = [n for n in names if (a.out / n).exists()]
    need(a.overwrite or not clash, f"Output exists in {a.out}: {', '.join(clash)} (use a new folder or --overwrite)")
    warnings = []

    rc, rs, rl, rinfo, rshape = figure(a.reference, a.reference_mask, a)
    nc, ns, nl, ninfo, nshape = figure(a.render, a.render_mask, a)
    H, W = rshape
    aspect_r, aspect_n = W / H, nshape[1] / nshape[0]
    need(abs(aspect_r - aspect_n) < 0.005 * aspect_r,
         f"Aspect ratios differ ({W}x{H} vs {nshape[1]}x{nshape[0]}): cameras are not matched; crop or pad explicitly")
    ref = {"core": rc, "strict": rs, "loose": rl}
    ren = {"core": to_frame(nc, H, W), "strict": to_frame(ns, H, W) >= 0.5, "loose": to_frame(nl, H, W) >= 0.5,
           "scale": H / nshape[0]}
    for who, info in (("reference", rinfo), ("render", ninfo)):
        if info.get("parts_dropped"):
            warnings.append(f"{who}: {len(info['parts_dropped'])} separate part(s) excluded (cards, props or debris?); see inputs")
        if info.get("shadow_excluded_fraction", 0) > 0.001:
            warnings.append(f"{who}: neutral darker pixels excluded as shadow ({info['shadow_excluded_fraction']:.2%} of image); "
                            "their rows are flagged ambiguous where they touch the outline")

    valid = np.ones((H, W), bool)
    if a.roi:
        try:
            x0, y0, x1, y1 = [float(v) for v in a.roi.split(",")]
        except ValueError:
            raise InputError("Use --roi X0,Y0,X1,Y1 in image fractions")
        need(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1, "ROI must lie inside 0..1 with x0<x1, y0<y1")
        box = np.zeros_like(valid)
        box[round(y0 * H):round(y1 * H), round(x0 * W):round(x1 * W)] = True
        valid &= box
    if a.roi_mask:
        valid &= read_mask(a.roi_mask, (H, W)) >= 0.5

    ext = extent(ref["core"], valid)
    need(ext is not None, "Reference figure is empty inside the declared measuring area")
    if ext["top_censored"] or ext["bottom_censored"]:
        warnings.append("reference figure is cut by the frame or ROI vertically: figure units span only the visible part")

    def to_px(v):
        if a.units == "figure":
            return ext["top"] + v * (ext["bottom"] - ext["top"])
        return v * H if a.units == "image" else v
    from_px = {"figure": lambda y: (y - ext["top"]) / (ext["bottom"] - ext["top"]),
               "image": lambda y: y / H, "px": lambda y: y}[a.units]
    regions = {n: (int(round(to_px(t))), int(round(to_px(b)))) for n, (t, b) in
               (parse_named(a.region, 2, "region") or {"whole": [0.0, 1.0] if a.units != "px" else [0, H]}).items()}
    for n, (t, b) in regions.items():
        need(b > t, f"Region {n} is empty")
    rows = {n: int(round(to_px(v[0]))) for n, v in parse_named(a.row, 1, "row").items()}
    for n, y in rows.items():
        need(0 <= y < H, f"Row {n} falls outside the image")
    first = next(iter(regions))
    norm_name = a.norm_region or first
    need(norm_name in regions, f"Unknown --norm-region {norm_name}")
    sel = np.zeros((H, W), bool)
    sel[max(0, regions[norm_name][0]):regions[norm_name][1]] = True
    ne = extent(ref["core"], valid & sel)
    need(ne is not None, f"No reference figure in region {norm_name}")
    L = float(ne["bottom"] - ne["top"])

    un, t_un = measure(ref, ren, valid, regions, rows, L, a)
    res = {"schema": SCHEMA, "version": VERSION,
           "inputs": {"reference": {"path": str(a.reference), "sha256": sha256(a.reference),
                                    "size": [rshape[1], rshape[0]], "segmentation": rinfo},
                      "render": {"path": str(a.render), "sha256": sha256(a.render),
                                 "size": [nshape[1], nshape[0]], "segmentation": ninfo}},
           "frame": {"width": W, "height": H, "render_to_frame_scale": r5(H / nshape[0]),
                     "x": "continuous, 0 at the left edge of pixel 0", "y": "row index from the top"},
           "sides": {"view": a.view, "image_left": SIDES[a.view][0], "image_right": SIDES[a.view][1]},
           "sign": "left_px = ref_left - render_left, right_px = render_right - ref_right: + = render outside reference",
           "normalisation": {"length_px": L, "basis": f"reference silhouette height in region '{norm_name}'"},
           "figure_extent_reference": ext, "regions_px": regions, "rows_px": rows,
           "unaligned": un, "alignment": None, "warnings": warnings}
    if a.physical_length:
        res["normalisation"]["physical"] = {"length": a.physical_length, "unit": a.physical_unit,
                                            "per_px": a.physical_length / L}
    t_al = None
    if a.align != "none":
        aname = a.align_region or first
        need(aname in regions, f"Unknown --align-region {aname}")
        res["alignment"], M = align(ref, ren, valid, regions[aname], L, a)
        res["alignment"]["region"] = aname
        ren_w, valid_w = warp(ren, valid, M)
        res["aligned"], t_al = measure(ref, ren_w, valid_w, regions, rows, L, a)
        u = res["alignment"]["uncertainty"]
        if u["tx_sd_px"] and max(u["tx_sd_px"], u["ty_sd_px"]) > a.ambiguous_px:
            warnings.append("alignment translation is uncertain by more than the ambiguity threshold")
    for name, reg in un["regions"].items():
        for side in ("left", "right"):
            s = reg[side]
            total = s["rows_clear"] + s["rows_ambiguous"] + s["rows_censored"] + s["rows_missing"]
            if total and s["rows_clear"] < 0.5 * total:
                warnings.append(f"region {name}, {side}: only {s['rows_clear']} of {total} rows are clear")
    cmd = [Path(sys.executable).name, Path(__file__).name] + (sys.argv[1:] if argv is None else list(argv))
    res["command"] = " ".join(shlex.quote(str(c)) for c in cmd)
    res["environment"] = {"python": sys.version.split()[0], "numpy": np.__version__, "opencv": cv2.__version__}
    (a.out / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    write_csv(a.out / "rows.csv", t_un, t_al, regions, from_px)
    svg_plot(a.out / "plot.svg", t_un, t_al, regions, rows, (H, W),
             f"{a.reference.name} vs {a.render.name}", SIDES[a.view])
    text = report_text(res)
    (a.out / "report.txt").write_text(text, encoding="utf-8")
    return res, text


def main(argv=None):
    try:
        _, text = run(argv)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
