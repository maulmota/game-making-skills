"""Synthetic head-like test data shared by the NumPy and Blender tests.

Character frame: +Z up, faces -Y, character's left is +X, metres.
"""
from __future__ import annotations

import math

import numpy as np

RADII = np.array([0.075, 0.095, 0.11])


def ellipsoid(n_lat=28, n_lon=40, radii=RADII):
    """Closed ellipsoid: quads plus pole triangles. Returns V, faces, uv-per-loop."""
    V = [np.array([0.0, 0.0, radii[2]])]
    for i in range(1, n_lat):
        th = math.pi * i / n_lat
        for j in range(n_lon):
            ph = 2 * math.pi * j / n_lon
            V.append(radii * np.array([math.sin(th) * math.sin(ph), -math.sin(th) * math.cos(ph),
                                       math.cos(th)]))
    V.append(np.array([0.0, 0.0, -radii[2]]))
    V = np.array(V)

    def idx(i, j):
        return 1 + (i - 1) * n_lon + (j % n_lon)
    faces = []
    for j in range(n_lon):
        faces.append([0, idx(1, j + 1), idx(1, j)][::-1])
    for i in range(1, n_lat - 1):
        for j in range(n_lon):
            faces.append([idx(i, j), idx(i, j + 1), idx(i + 1, j + 1), idx(i + 1, j)][::-1])
    last = len(V) - 1
    for j in range(n_lon):
        faces.append([last, idx(n_lat - 1, j), idx(n_lat - 1, j + 1)][::-1])
    return V, faces


def nearest(V, p):
    return int(np.argmin(np.linalg.norm(V - p, axis=1)))


def look_at_matrix(eye, target, up=(0, 0, 1)):
    eye, target = np.asarray(eye, float), np.asarray(target, float)
    f = target - eye
    f /= np.linalg.norm(f)
    x = np.cross(f, up)
    x /= np.linalg.norm(x)
    y = np.cross(x, f)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = x, y, -f, eye
    return M


def camera(az_deg, el_deg=0.0, dist=1.0, lens=85.0, res=(1000, 1200), target=(0, 0, 0.0),
           sensor_fit="AUTO", shift=(0.0, 0.0)):
    a, e = math.radians(az_deg), math.radians(el_deg)
    # azimuth + toward the character's right (-X); front camera on -Y
    eye = np.array(target) + dist * np.array([-math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e),
                                              math.sin(e)])
    return {"matrix_world": look_at_matrix(eye, target).tolist(), "lens_mm": lens,
            "sensor_width_mm": 36.0, "sensor_height_mm": 24.0, "sensor_fit": sensor_fit,
            "shift_x": shift[0], "shift_y": shift[1], "resolution": list(res),
            "pixel_convention": "index"}


FIVE = {"front": 0, "tq_right": 40, "tq_left": -40, "prof_right": 85, "prof_left": -85}

# anchor seeds on the front of the ellipsoid (approximate directions)
ANCHOR_DIRS = {
    "brow_mid": (0.0, -1, 0.45), "nose_tip": (0.0, -1, 0.0), "chin": (0.0, -1, -0.6),
    "cheek_left": (0.6, -0.8, -0.1), "cheek_right": (-0.6, -0.8, -0.1),
    "jaw_left": (0.75, -0.5, -0.55), "jaw_right": (-0.75, -0.5, -0.55),
    "eye_left": (0.38, -0.9, 0.25), "eye_right": (-0.38, -0.9, 0.25),
    "temple_left": (0.85, -0.3, 0.35),
}


def anchor_vertices(V):
    """The surface vertex lying furthest in each seed direction."""
    out = {}
    for k, d in ANCHOR_DIRS.items():
        d = np.asarray(d, float) / np.linalg.norm(d)
        n = V / np.linalg.norm(V, axis=1, keepdims=True)
        out[k] = int(np.argmax(n @ d))
    return out


def observe(cams, X_true, names, noise_px=0.0, seed=0, visible=None, normals=None):
    """Pixel observations (index convention) of true points in each camera."""
    rng = np.random.default_rng(seed)
    obs = {}
    for vn, cam in cams.items():
        pts = {}
        for k in names:
            X = X_true[k]
            if normals is not None:
                to_cam = cam.C - X
                if normals[k] @ to_cam / np.linalg.norm(to_cam) < 0.15:
                    continue
            uv = cam.project(X)[0] - cam.offset + rng.normal(0, noise_px, 2)
            pts[k] = {"xy": uv.tolist(), "sigma_px": max(noise_px, 0.5)}
        obs[vn] = pts
    return obs
