"""Synthetic known objects for the projection baker tests.

All scenes use Blender's frame (+Z up) in metres. The 'box' has one UV
island per face in a 3 x 2 grid with gutters, distinct face colours,
smooth gradients and asymmetric landmarks whose texel positions are known.
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import uvproject_core as core  # noqa: E402

# face: (normal axis, sign, u axis, v axis) chosen so each face is seen un-mirrored from outside
FACES = {
    "px": (np.array([1, 0, 0]), np.array([0, 1, 0]), np.array([0, 0, 1])),
    "nx": (np.array([-1, 0, 0]), np.array([0, -1, 0]), np.array([0, 0, 1])),
    "py": (np.array([0, 1, 0]), np.array([-1, 0, 0]), np.array([0, 0, 1])),
    "ny": (np.array([0, -1, 0]), np.array([1, 0, 0]), np.array([0, 0, 1])),
    "pz": (np.array([0, 0, 1]), np.array([1, 0, 0]), np.array([0, 1, 0])),
    "nz": (np.array([0, 0, -1]), np.array([1, 0, 0]), np.array([0, -1, 0])),
}
ORDER = ["ny", "px", "py", "nx", "pz", "nz"]
BASE = {"ny": (0.8, 0.55, 0.4), "px": (0.35, 0.6, 0.8), "py": (0.55, 0.75, 0.35),
        "nx": (0.75, 0.45, 0.7), "pz": (0.85, 0.8, 0.4), "nz": (0.4, 0.4, 0.5)}
CELL = 1 / 3.0
MARGIN = 0.03          # island inset inside its grid cell (gutter = 2 * MARGIN)


def island_rect(face):
    i = ORDER.index(face)
    col, row = i % 3, i // 3
    u0 = col * CELL + MARGIN
    v0 = (1 - (row + 1) * 0.5) + MARGIN
    return u0, v0, CELL - 2 * MARGIN, 0.5 - 2 * MARGIN


def box_mesh(size=(1.0, 1.0, 1.0), center=(0, 0, 0), n=6, uv_island=island_rect):
    """Box with n x n quads (2n^2 triangles) per face, unwelded between faces."""
    size = np.asarray(size, float) / 2
    center = np.asarray(center, float)
    V, T, UV = [], [], []
    for f in ORDER:
        nrm, ua, va = FACES[f]
        u0, v0, du, dv = uv_island(f)
        g = np.linspace(-1, 1, n + 1)
        base = len(V)
        for j in range(n + 1):
            for i in range(n + 1):
                V.append(center + size * (nrm + g[i] * ua + g[j] * va))
        for j in range(n):
            for i in range(n):
                a = base + j * (n + 1) + i
                b, c, d = a + 1, a + n + 2, a + n + 1
                for tri in ((a, b, c), (a, c, d)):
                    T.append(tri)
                    uvt = []
                    for k in tri:
                        li = k - base
                        ii, jj = li % (n + 1), li // (n + 1)
                        uvt.append((u0 + du * ii / n, v0 + dv * jj / n))
                    UV.append(uvt)
    return core.Mesh(np.array(V), np.array(T), np.array(UV))


LANDMARKS = {
    # name: (face, s, t) in face-local [0,1]^2 coordinates; asymmetric on purpose
    "px_dot": ("px", 0.75, 0.75),
    "ny_dot": ("ny", 0.25, 0.70),
    "ny_bar": ("ny", 0.70, 0.25),
    "pz_dot": ("pz", 0.8, 0.2),
}
LM_RADIUS = 0.08       # face-local units


def landmark_uv(name):
    f, s, t = LANDMARKS[name]
    u0, v0, du, dv = island_rect(f)
    return u0 + s * du, v0 + t * dv


def box_texture(res=512):
    """Ground-truth texture (sRGB-encoded floats, RGB)."""
    tex = np.full((res, res, 3), 0.0, np.float32)
    jj, ii = np.mgrid[0:res, 0:res]
    u = (ii + 0.5) / res
    v = 1 - (jj + 0.5) / res
    for f in ORDER:
        u0, v0, du, dv = island_rect(f)
        # paint a bit beyond the island so nearest lookups at edges stay on-face
        m = (u >= u0 - 0.01) & (u <= u0 + du + 0.01) & (v >= v0 - 0.01) & (v <= v0 + dv + 0.01)
        s = np.clip((u - u0) / du, 0, 1)
        t = np.clip((v - v0) / dv, 0, 1)
        b = np.array(BASE[f], np.float32)
        col = b[None] * (0.8 + 0.25 * s[m, None]) * (0.85 + 0.2 * t[m, None])
        tex[m] = np.clip(col, 0, 1)
        for name, (lf, ls, lt) in LANDMARKS.items():
            if lf != f:
                continue
            d = np.hypot(s - ls, t - lt)
            if name.endswith("bar"):
                d = np.maximum(np.abs(s - ls) / 2.5, np.abs(t - lt))
            hit = m & (d < LM_RADIUS)
            tex[hit] = (0.05, 0.05, 0.05)
    return tex


def gt_at_texels(tex, res):
    """Ground-truth texture sampled at the centres of a res x res bake."""
    T = tex.shape[0]
    jj, ii = np.mgrid[0:res, 0:res]
    tx = np.clip(((ii + 0.5) / res * T).astype(int), 0, T - 1)
    ty = np.clip(((jj + 0.5) / res * T).astype(int), 0, T - 1)
    return tex[ty, tx]


def orbit_camera(az_deg, el_deg, dist=4.0, target=(0, 0, 0), lens=50.0, size=(320, 240), **kw):
    """az 0 looks from -Y toward +Y (sees face ny); +90 from +X."""
    a, e = np.radians([az_deg, el_deg])
    eye = np.array(target) + dist * np.array([np.sin(a) * np.cos(e), -np.cos(a) * np.cos(e), np.sin(e)])
    return core.Camera(core.look_at(eye, target), lens, width=size[0], height=size[1], **kw)


def ring_views(tex, mesh, cams, occluders=None):
    views = []
    for name, cam in cams.items():
        img = core.render_reference(mesh, tex, cam, occluders)
        views.append(core.View(name, cam, img))
    return views


def default_cams():
    return {"front": orbit_camera(0, 10), "right": orbit_camera(90, 10), "back": orbit_camera(180, 10),
            "left": orbit_camera(-90, 10), "top": orbit_camera(30, 70), "bottom": orbit_camera(-150, -70),
            "front_right": orbit_camera(45, 25), "back_left": orbit_camera(-135, 25)}


def plane(center, normal, up, w, h):
    """Two-triangle rectangle as world triangles (T, 3, 3)."""
    c, n, u = (np.asarray(x, float) for x in (center, normal, up))
    x = np.cross(u, n)
    x /= np.linalg.norm(x)
    u = u / np.linalg.norm(u)
    p = [c - x * w / 2 - u * h / 2, c + x * w / 2 - u * h / 2, c + x * w / 2 + u * h / 2, c - x * w / 2 + u * h / 2]
    return np.array([[p[0], p[1], p[2]], [p[0], p[2], p[3]]])


def write_obj(path, mesh):
    lines = []
    for v in mesh.verts:
        lines.append("v %.9g %.9g %.9g" % tuple(v))
    for t in mesh.uvs.reshape(-1, 2):
        lines.append("vt %.9g %.9g" % tuple(t))
    for k, tri in enumerate(mesh.tris):
        lines.append("f " + " ".join(f"{tri[c] + 1}/{3 * k + c + 1}" for c in range(3)))
    Path(path).write_text("\n".join(lines) + "\n")


def camera_dict(cam):
    return {"matrix_world": cam.matrix_world.tolist(), "lens": cam.lens_mm, "sensor_width": cam.sensor_width_mm,
            "sensor_height": cam.sensor_height_mm, "sensor_fit": cam.sensor_fit, "shift_x": cam.shift_x,
            "shift_y": cam.shift_y, "resolution": [cam.width, cam.height], "clip_start": cam.clip_start}
