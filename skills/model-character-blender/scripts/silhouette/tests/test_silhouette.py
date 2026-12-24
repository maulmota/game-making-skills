"""Synthetic known-answer tests for silhouette_agreement.py (no external images needed).

Run: python -m unittest discover -s tests -v     (from the folder that holds the script)
"""
import csv
import io
import json
import math
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import silhouette_agreement as sa  # noqa: E402

SS = 8  # supersampling for anti-aliased, sub-pixel exact test shapes
W, H = 400, 520
BODY = dict(x0=120.0, x1=280.0, y0=150.0, y1=470.0)
HEAD = dict(cx=200.0, cy=95.0, rx=48.0, ry=60.0)
BODY_ROWS = "body:200:440"   # px rows well inside the straight body sides


def coverage(size=(W, H), scale=1.0, body=None, head=HEAD, transform=None, extra=None):
    """Anti-aliased coverage of a head ellipse plus a rectangular body, in design pixels times scale.
    transform(x, y) maps design coordinates before drawing (used for scale/translate cases)."""
    body = dict(BODY, **(body or {}))
    w, h = size
    hi = np.zeros((h * SS, w * SS), np.uint8)
    polys = [np.array([[body["x0"], body["y0"]], [body["x1"], body["y0"]],
                       [body["x1"], body["y1"]], [body["x0"], body["y1"]]])]
    if head:
        t = np.linspace(0, 2 * math.pi, 720, endpoint=False)
        polys.append(np.stack([head["cx"] + head["rx"] * np.cos(t), head["cy"] + head["ry"] * np.sin(t)], 1))
    polys += extra or []
    for p in polys:
        if transform:
            p = np.array([transform(x, y) for x, y in p])
        q = np.round(p * scale * SS * 16).astype(np.int32)   # 4 fractional bits at the high resolution
        cv2.fillPoly(hi, [q], 255, lineType=cv2.LINE_8, shift=4)
    return cv2.resize(hi.astype(np.float32) / 255, (w, h), interpolation=cv2.INTER_AREA)


def compose(cov, fg=(60, 70, 150), bg=(180, 180, 180), gradient=None):
    h, w = cov.shape
    back = np.empty((h, w, 3), np.float32)
    back[:] = bg
    if gradient:
        back += np.linspace(0, gradient, h, dtype=np.float32)[:, None, None]
    fg = np.broadcast_to(np.asarray(fg, np.float32), (h, w, 3)) if np.ndim(fg) == 1 else fg
    return back * (1 - cov[..., None]) + fg * cov[..., None]


def save(path, img):
    ok, buf = cv2.imencode(".png", np.clip(np.round(img), 0, 255).astype(np.uint8))
    assert ok
    buf.tofile(str(path))
    return str(path)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def img(self, img, name=None):
        self.n += 1
        return save(self.dir / (name or f"img{self.n}.png"), img)

    def run_tool(self, ref, ren, *extra):
        self.n += 1
        out = self.dir / f"out{self.n}"
        with redirect_stdout(io.StringIO()):
            res, _ = sa.run(["--reference", ref, "--render", ren, "--out", str(out), *extra])
        return res, out

    def region(self, res, name="body", block="unaligned"):
        return res[block]["regions"][name]

    def near(self, value, target, tol, msg=""):
        self.assertIsNotNone(value, msg)
        self.assertLess(abs(value - target), tol, f"{msg}: {value} vs {target}")


class Known(Case):
    def test_identical_figures_agree(self):
        ref = self.img(compose(coverage()))
        res, _ = self.run_tool(ref, ref, "--units", "px", "--region", BODY_ROWS)
        reg = self.region(res)
        for side in ("left", "right"):
            self.near(reg[side]["residual"]["max_abs_px"], 0, 1e-6, side)
        self.assertGreater(reg["iou"], 0.9999)

    def test_absolute_edges_are_subpixel(self):
        cov = coverage(body=dict(x0=120.3, x1=279.6))
        ref = self.img(compose(cov))
        res, out = self.run_tool(ref, ref, "--units", "px", "--region", BODY_ROWS)
        rows = list(csv.DictReader((out / "rows.csv").read_text(encoding="utf-8").splitlines()))
        mid = [r for r in rows if r["row"] == "300"][0]
        row = cov[300]
        full = np.flatnonzero(row > 0.999)
        true_left = full[0] - row[:full[0]].sum()          # edge implied by the drawn coverage
        true_right = full[-1] + 1 + row[full[-1] + 1:].sum()
        self.near(float(mid["ref_left"]), true_left, 0.02, "left edge vs coverage")
        self.near(float(mid["ref_right"]), true_right, 0.02, "right edge vs coverage")
        self.near(float(mid["ref_left"]), 120.3, 0.2, "left edge vs design")
        self.near(float(mid["ref_right"]), 279.6, 0.2, "right edge vs design")

    def test_signs_narrower_left_wider_right(self):
        """Render left edge moves inward 3 px, right edge outward 5 px."""
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(body=dict(x0=123.0, x1=285.0))))
        reg = self.region(self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS)[0])
        self.near(reg["left"]["residual"]["median_px"], -3.0, 0.15, "left inward is negative")
        self.near(reg["right"]["residual"]["median_px"], 5.0, 0.15, "right outward is positive")
        self.near(reg["width_difference"]["median_px"], 2.0, 0.2, "width")
        self.near(reg["centre_shift"]["median_px"], 4.0, 0.15, "centre shift")

    def test_signs_wider_left_narrower_right(self):
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(body=dict(x0=116.0, x1=278.0))))
        reg = self.region(self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS)[0])
        self.near(reg["left"]["residual"]["median_px"], 4.0, 0.15, "left outward is positive")
        self.near(reg["right"]["residual"]["median_px"], -2.0, 0.15, "right inward is negative")

    def test_subpixel_shift(self):
        ref = self.img(compose(coverage()))
        shift = lambda x, y: (x + 2.4, y)
        ren = self.img(compose(coverage(transform=shift)))
        reg = self.region(self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS)[0])
        self.near(reg["left"]["residual"]["median_px"], -2.4, 0.12, "left")
        self.near(reg["right"]["residual"]["median_px"], 2.4, 0.12, "right")
        self.near(reg["width_difference"]["median_px"], 0.0, 0.15, "width")
        self.near(reg["centre_shift"]["median_px"], 2.4, 0.12, "centre")

    def test_noisy_images_keep_sign_and_size(self):
        rng = np.random.default_rng(3)
        noisy = lambda img: img + rng.normal(0, 3.0, img.shape)
        ref = self.img(noisy(compose(coverage())))
        ren = self.img(noisy(compose(coverage(body=dict(x0=121.5, x1=283.0)))))
        reg = self.region(self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS)[0])
        self.near(reg["left"]["residual"]["median_px"], -1.5, 0.2, "left")
        self.near(reg["right"]["residual"]["median_px"], 3.0, 0.2, "right")
        self.assertEqual(reg["left"]["rows_ambiguous"] + reg["right"]["rows_ambiguous"], 0)

    def test_render_resolution_and_normalisation(self):
        """A render at 0.7x resolution of a figure 6 px wider on the right (reference pixels)."""
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(size=(280, 364), scale=0.7, body=dict(x1=286.0))))
        res, _ = self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS, "--region", "all:0:520",
                               "--norm-region", "all", "--physical-length", "1.8")
        reg = self.region(res)
        self.near(reg["left"]["residual"]["median_px"], 0.0, 0.25, "left")
        self.near(reg["right"]["residual"]["median_px"], 6.0, 0.25, "right")
        L = res["normalisation"]["length_px"]
        self.near(L, 470 - 35, 1.01, "figure height")
        self.near(reg["right"]["residual"]["median_norm"], 6.0 / L, 0.25 / L, "normalised")
        self.near(res["normalisation"]["physical"]["per_px"], 1.8 / L, 1e-9, "physical")

    def test_named_rows_widths(self):
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(body=dict(x0=115.0, x1=285.0))))
        res, _ = self.run_tool(ref, ren, "--units", "px", "--row", "waist:300", "--row", "brow:80")
        waist = res["unaligned"]["rows"]["waist"]
        self.near(waist["ref_width_px"], 160, 0.2, "reference width")
        self.near(waist["render_width_px"], 170, 0.2, "render width")
        self.near(waist["width_ratio"], 170 / 160, 0.002, "ratio")
        self.assertEqual(waist["left_flag"], "clear")
        self.near(res["unaligned"]["rows"]["brow"]["width_difference_px"], 0, 0.2, "head row unchanged")

    def test_figure_units(self):
        ref = self.img(compose(coverage()))
        res, _ = self.run_tool(ref, ref, "--region", "head:0:0.28", "--row", "mid:0.5")
        top, bottom = res["figure_extent_reference"]["top"], res["figure_extent_reference"]["bottom"]
        self.assertIn(top, (35, 36))              # crown of the head ellipse at y = 35
        self.assertEqual(bottom, 470)
        self.assertEqual(list(res["regions_px"]["head"]), [top, round(top + 0.28 * (bottom - top))])
        self.assertEqual(res["rows_px"]["mid"], round(top + 0.5 * (bottom - top)))


class Alignment(Case):
    def test_scale_translate_recovered_and_unaligned_kept(self):
        s, tx, ty = 1.05, 3.0, -4.0
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(transform=lambda x, y: (s * (x - 200) + 200 + tx, s * (y - 260) + 260 + ty))))
        res, _ = self.run_tool(ref, ren, "--units", "px", "--region", "all:0:520", "--align", "scale-translate")
        un = self.region(res, "all")
        al = self.region(res, "all", "aligned")
        # unaligned result preserved: body sides at 1.05 * (+-80) + 3 about x = 200 -> left +1, right +7
        self.near(un["left"]["residual"]["median_px"], 1.0, 0.2, "unaligned left")
        self.near(un["right"]["residual"]["median_px"], 7.0, 0.2, "unaligned right")
        self.near(res["alignment"]["scale"], 1 / s, 0.003, "scale render -> reference")
        M = np.array(res["alignment"]["matrix_render_to_reference"])
        p = np.array([s * (250 - 200) + 200 + tx, s * (300 - 260) + 260 + ty, 1.0])
        self.near(float(np.linalg.norm(M @ p - [250, 300])), 0, 0.5, "mapped point")
        for side in ("left", "right"):
            self.near(al[side]["residual"]["median_px"], 0, 0.4, f"aligned {side}")
        self.assertLess(res["alignment"]["rms_outline_distance_px"]["aligned"], 0.7)
        u = res["alignment"]["uncertainty"]
        self.assertTrue(u["tx_sd_px"] is not None and u["tx_sd_px"] < 1.0)

    def test_translate_only_keeps_unit_scale(self):
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(transform=lambda x, y: (x - 5.5, y + 2.0))))
        res, _ = self.run_tool(ref, ren, "--units", "px", "--region", "all:0:520", "--align", "translate",
                               "--bootstrap", "8")
        self.assertEqual(res["alignment"]["scale"], 1.0)
        self.near(res["alignment"]["tx_px"], 5.5, 0.3, "tx")
        self.near(res["alignment"]["ty_px"], -2.0, 0.3, "ty")
        self.near(self.region(res, "all")["left"]["residual"]["median_px"], 5.5, 0.2, "unaligned left")
        self.near(self.region(res, "all", "aligned")["left"]["residual"]["median_px"], 0, 0.3, "aligned left")


class Segmentation(Case):
    def test_sweep_shadow_and_card_are_not_measured(self):
        clean = self.img(compose(coverage()))
        cov = coverage()
        img = compose(cov, gradient=28.0)          # floor sweep: background brightens towards the bottom
        yy, xx = np.mgrid[0:H, 0:W]
        shadow = np.clip(1 - (((xx - 200) / 150.0) ** 2 + ((yy - 470) / 22.0) ** 2), 0, 1) ** 0.5
        img *= (1 - 0.3 * shadow * (1 - cov))[..., None]                   # neutral darkening only
        card = np.zeros((H, W), np.float32)
        card[40:120, 320:380] = 1                                         # a separate reference card
        img = img * (1 - card[..., None]) + np.array([90, 200, 230], np.float32) * card[..., None]
        ren = self.img(img)
        res, _ = self.run_tool(clean, ren, "--units", "px", "--region", BODY_ROWS, "--region", "feet:440:470")
        seg = res["inputs"]["render"]["segmentation"]
        self.assertEqual(len(seg["parts_dropped"]), 1)
        self.near(seg["parts_dropped"][0]["bbox_image_fraction"][0], 320 / W, 0.01, "card position")
        self.assertGreater(seg["shadow_excluded_fraction"], 0.002)
        body = self.region(res)
        for side in ("left", "right"):
            self.near(body[side]["residual"]["max_abs_px"], 0, 0.3, f"body {side}")
        feet = self.region(res, "feet")
        self.assertGreater(feet["left"]["rows_ambiguous"] + feet["right"]["rows_ambiguous"], 5)
        for side in ("left", "right"):
            r = feet[side]["residual"]
            self.assertTrue(r is None or abs(r["median_px"]) < 0.5, f"shadow measured on {side}")
        self.assertTrue(any("excluded" in w for w in res["warnings"]))

    def test_transparent_background(self):
        cov = coverage()
        ref = self.img(compose(cov))
        rgba = np.dstack([compose(np.ones_like(cov)), cov * 255])   # straight alpha over figure colour
        ren = self.img(rgba)
        res, _ = self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS)
        self.assertEqual(res["inputs"]["render"]["segmentation"]["method"], "alpha")
        for side in ("left", "right"):
            self.near(self.region(res)[side]["residual"]["max_abs_px"], 0, 0.1, side)

    def test_explicit_masks_override_background(self):
        cov = coverage()
        fg = np.empty((H, W, 3), np.float32)
        fg[:] = (60, 70, 150)
        fg[:, 200:] = (181, 180, 179)            # right half of the figure matches the background
        ren_cov = coverage(body=dict(x1=284.0))
        ref = self.img(compose(cov, fg=fg))
        ren = self.img(compose(ren_cov, fg=fg))
        ref_mask = self.img(cov[..., None].repeat(3, 2) * 255)
        ren_mask = self.img(ren_cov[..., None].repeat(3, 2) * 255)
        res, _ = self.run_tool(ref, ren, "--reference-mask", ref_mask, "--render-mask", ren_mask,
                               "--units", "px", "--region", BODY_ROWS)
        self.assertEqual(res["inputs"]["reference"]["segmentation"]["method"], "explicit mask")
        self.near(self.region(res)["right"]["residual"]["median_px"], 4.0, 0.15, "masked right")

    def test_low_contrast_edge_is_flagged_ambiguous(self):
        cov = coverage()
        fg = np.empty((H, W, 3), np.float32)
        fg[:] = (60, 70, 150)
        ramp = np.clip((np.arange(W) - 200) / 80.0, 0, 1)        # fades to near-background at the right side
        fg[:] = fg * (1 - ramp[None, :, None]) + np.array([172, 172, 191], np.float32) * ramp[None, :, None]
        blur = cv2.GaussianBlur(cov, (0, 0), 3.5)
        soft = np.where(np.arange(W)[None, :] > 200, blur, cov)
        ref = self.img(compose(cov))
        ren = self.img(compose(soft, fg=fg))
        res, _ = self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS)
        reg = self.region(res)
        self.assertEqual(reg["left"]["rows_ambiguous"], 0)
        self.assertGreater(reg["right"]["rows_ambiguous"], 0.9 * 240)
        self.assertIsNone(reg["right"]["residual"])
        self.assertTrue(any("right" in w and "clear" in w for w in res["warnings"]))

    def test_frame_crop_and_roi_censor_edges(self):
        """Figure cut by the left and bottom frame: those edges are censored, not measured."""
        crop = dict(x0=-20.0, y1=560.0)
        ref = self.img(compose(coverage(body=crop)))
        ren = self.img(compose(coverage(body=dict(crop, x1=283.0))))
        res, _ = self.run_tool(ref, ren, "--units", "px", "--region", "body:200:520")
        reg = self.region(res)
        self.assertIsNone(reg["left"]["residual"])
        self.assertEqual(reg["left"]["rows_censored"], 320)
        self.near(reg["right"]["residual"]["median_px"], 3.0, 0.15, "right")
        self.assertIsNone(res["unaligned"]["extent"]["bottom_px"])
        res2, _ = self.run_tool(ref, ren, "--units", "px", "--region", "body:200:520", "--roi", "0,0,0.6,1")
        self.assertEqual(self.region(res2)["right"]["rows_censored"], 320)


class Interface(Case):
    def test_outputs_command_and_no_overwrite(self):
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(body=dict(x1=284.0))))
        res, out = self.run_tool(ref, ren, "--units", "px", "--region", BODY_ROWS, "--row", "waist:300",
                                 "--align", "translate", "--bootstrap", "4")
        for name in ("result.json", "rows.csv", "report.txt", "plot.svg"):
            self.assertTrue((out / name).stat().st_size > 0, name)
        ET.parse(out / "plot.svg")
        saved = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], sa.SCHEMA)
        self.assertIn("--align translate", saved["command"])
        self.assertEqual(len(saved["inputs"]["reference"]["sha256"]), 64)
        header = next(csv.reader((out / "rows.csv").read_text(encoding="utf-8").splitlines()))
        self.assertIn("aligned_left_px", header)
        with redirect_stderr(io.StringIO()):
            code = sa.main(["--reference", ref, "--render", ren, "--out", str(out)])
        self.assertEqual(code, 2)

    def test_mismatched_aspect_is_refused(self):
        ref = self.img(compose(coverage()))
        ren = self.img(compose(coverage(size=(400, 500))))
        err = io.StringIO()
        with redirect_stderr(err):
            code = sa.main(["--reference", ref, "--render", ren, "--out", str(self.dir / "x")])
        self.assertEqual(code, 2)
        self.assertIn("Aspect", err.getvalue())

    def test_view_labels(self):
        ref = self.img(compose(coverage()))
        res, _ = self.run_tool(ref, ref, "--view", "front")
        self.assertEqual(res["sides"]["image_left"], "subject right")
        res, _ = self.run_tool(ref, ref, "--view", "profile-left")
        self.assertEqual(res["sides"]["image_left"], "front")


if __name__ == "__main__":
    unittest.main()
