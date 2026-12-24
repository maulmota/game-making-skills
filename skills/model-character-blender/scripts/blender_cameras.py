"""Create Blender camera objects from a register_views.py result and verify them.

Run inside Blender (tested with Blender 5.3, CPU, no rendering):

  blender -b -t 1 --factory-startup --disable-autoexec --python-exit-code 17 [SCENE.blend] \
      --python blender_cameras.py -- --result RESULT.json [--save OUT.blend] [--report REPORT.json]
      [--views Front ProfileRight] [--prefix Reg_] [--background-images] [--tolerance-px 0.01]

The cameras go in the collection "Registered cameras", named PREFIX + view.
Each keeps its resolution and registration summary as custom properties
(Blender stores resolution per scene; --set-resolution VIEW applies one).
Verification projects every landmark through the actual camera object with
bpy_extras.object_utils.world_to_camera_view and with the camera's own
projection matrix, and compares them with the solver's predicted pixels and the
observed pixels. With --save the file is reopened and checked again.
Exit code 1 when a projection differs by more than --tolerance-px.
"""
import json
import math
import sys
from pathlib import Path

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

COLLECTION = "Registered cameras"


def args_after_dashes():
    import argparse
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="blender_cameras.py")
    ap.add_argument("--result", required=True)
    ap.add_argument("--views", nargs="*")
    ap.add_argument("--prefix", default="Reg_")
    ap.add_argument("--save")
    ap.add_argument("--report")
    ap.add_argument("--background-images", action="store_true",
                    help="attach each reference image as the camera background")
    ap.add_argument("--set-resolution", help="set the scene resolution to this view's image size")
    ap.add_argument("--tolerance-px", type=float, default=0.01)
    return ap.parse_args(argv)


def collection(scene):
    col = bpy.data.collections.get(COLLECTION)
    if col is None:
        col = bpy.data.collections.new(COLLECTION)
    if col.name not in scene.collection.children:
        scene.collection.children.link(col)
    return col


def make_camera(scene, name, b, view=None, image=None):
    """Create or update a camera object from a result's 'blender' block."""
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "CAMERA":
        data = bpy.data.cameras.new(name)
        obj = bpy.data.objects.new(name, data)
        collection(scene).objects.link(obj)
    cam = obj.data
    cam.type = "PERSP"
    cam.lens_unit = "MILLIMETERS"
    cam.lens = b["lens"]
    cam.sensor_width = b["sensor_width"]
    cam.sensor_fit = b.get("sensor_fit", "AUTO")
    cam.shift_x = b["shift_x"]
    cam.shift_y = b["shift_y"]
    cam.clip_start = b["clip_start"]
    cam.clip_end = b["clip_end"]
    obj.parent = None
    obj.matrix_world = Matrix(b["matrix_world"])
    obj["registration_resolution"] = list(b["resolution"])
    if view is not None:
        obj["registration_median_fit_px"] = float(view["summary"]["median_fit_px"])
        obj["registration_flags"] = ", ".join(f["code"] for f in view["flags"]) or "none"
    if image:
        ip = Path(image)
        if ip.exists():
            img = bpy.data.images.load(str(ip), check_existing=True)
            cam.show_background_images = True
            bg = cam.background_images[0] if len(cam.background_images) else cam.background_images.new()
            bg.image = img
            bg.alpha = 0.6
            bg.frame_method = "FIT"
    return obj


def set_resolution(scene, size):
    scene.render.resolution_x, scene.render.resolution_y = int(size[0]), int(size[1])
    scene.render.resolution_percentage = 100
    scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1.0


def blender_pixels(scene, obj, points, size, offset):
    """Project world points through the camera object two independent ways.
    Returns lists of [x, y] in the case's pixel convention (offset = 0.5 for
    integer pixel centres)."""
    set_resolution(scene, size)
    W, H = size
    a = []
    for co in points:
        u, v, _ = world_to_camera_view(scene, obj, Vector(co))
        a.append([u * W - offset, (1.0 - v) * H - offset])
    dg = bpy.context.evaluated_depsgraph_get()
    P = obj.calc_matrix_camera(dg, x=W, y=H, scale_x=1.0, scale_y=1.0) @ obj.matrix_world.inverted()
    b = []
    for co in points:
        h = P @ Vector((co[0], co[1], co[2], 1.0))
        ndc = (h.x / h.w, h.y / h.w)
        b.append([(ndc[0] + 1) / 2 * W - offset, (1 - (ndc[1] + 1) / 2) * H - offset])
    return a, b


def camera_params(obj, size):
    """Read back an actual camera as intrinsics and pose (for reports)."""
    cam = obj.data
    W, H = size
    big = max(W, H)
    fit = cam.sensor_fit
    if fit != "AUTO":
        raise ValueError(f"{obj.name}: sensor_fit {fit}; this reader assumes AUTO")
    f_px = cam.lens / cam.sensor_width * big
    return {"focal_mm": cam.lens, "sensor_width_mm": cam.sensor_width, "focal_px": f_px,
            "shift_x": cam.shift_x, "shift_y": cam.shift_y,
            "principal_point_px": [W / 2 - cam.shift_x * big, H / 2 + cam.shift_y * big],
            "location_m": list(obj.matrix_world.translation),
            "matrix_world": [list(r) for r in obj.matrix_world]}


def verify(scene, result, names, prefix, offset_of):
    lm = result["model"]["landmarks_m"]
    report, worst = {}, 0.0
    for vn in names:
        view = result["views"][vn]
        obj = bpy.data.objects[prefix + vn]
        pts = view["points"]
        world = [lm[p["name"]] for p in pts]
        off = offset_of(vn)
        a, b = blender_pixels(scene, obj, world, view["size"], off)
        d_solver = [math.hypot(x[0] - p["predicted_px"][0], x[1] - p["predicted_px"][1]) for x, p in zip(a, pts)]
        d_matrix = [math.hypot(x[0] - y[0], x[1] - y[1]) for x, y in zip(a, b)]
        err = sorted(math.hypot(x[0] - p["observed_px"][0], x[1] - p["observed_px"][1])
                     for x, p in zip(a, pts) if p["use"] == "fit")
        med = err[len(err) // 2] if len(err) % 2 else 0.5 * (err[len(err) // 2 - 1] + err[len(err) // 2])
        worst = max(worst, max(d_solver), max(d_matrix))
        report[vn] = {"camera": obj.name, "max_px_blender_vs_solver": max(d_solver),
                      "max_px_view_vs_projection_matrix": max(d_matrix),
                      "median_fit_px_actual_camera": med,
                      "median_fit_px_solver": view["summary"]["median_fit_px"],
                      "readback": camera_params(obj, view["size"])}
    return report, worst


def main():
    a = args_after_dashes()
    if a.save:
        dest = Path(a.save).resolve()
        if dest.suffix.lower() != ".blend" or dest.exists():
            raise FileExistsError("Choose a fresh .blend file for the camera copy")
        dest.parent.mkdir(parents=True, exist_ok=True)
    if a.report:
        report_path = Path(a.report).resolve()
        protected = [Path(a.result).resolve()]
        if a.save:
            protected.append(Path(a.save).resolve())
        if bpy.data.filepath:
            protected.append(Path(bpy.data.filepath).resolve())
        if report_path in protected or report_path.exists():
            raise FileExistsError("Use a fresh report path")
        report_path.parent.mkdir(parents=True, exist_ok=True)
    result = json.loads(Path(a.result).read_text("utf8"))
    names = a.views or list(result["views"])
    case = {}
    if result.get("case") and Path(result["case"]).exists():
        case = json.loads(Path(result["case"]).read_text("utf8"))

    def offset_of(vn):
        conv = result["views"][vn].get("pixel_convention") or case.get("views", {}).get(vn, {}).get(
            "pixel_convention", case.get("pixel_convention", "index"))
        return 0.5 if conv == "index" else 0.0

    scene = bpy.context.scene
    for vn in names:
        if bpy.data.objects.get(a.prefix + vn):
            raise ValueError("Camera name in use. Supply a distinct --prefix")
        if len((a.prefix + vn).encode('utf8')) > 63:
            raise ValueError("Use shorter view names or --prefix")
        view = result["views"][vn]
        image = None
        if a.background_images and view.get("image"):
            image = view["image"]
            if not Path(image).is_absolute() and result.get("case"):
                image = str((Path(result["case"]).parent / image).resolve())
        make_camera(scene, a.prefix + vn, view["blender"], view, image)
    report, worst = verify(scene, result, names, a.prefix, offset_of)
    out = {"blender": bpy.app.version_string, "result": a.result, "views": report,
           "max_projection_difference_px": worst, "tolerance_px": a.tolerance_px}
    if a.set_resolution:
        set_resolution(scene, result["views"][a.set_resolution]["size"])
        scene.camera = bpy.data.objects[a.prefix + a.set_resolution]
    if a.save:
        bpy.ops.wm.save_as_mainfile(filepath=str(Path(a.save).resolve()), check_existing=False)
        bpy.ops.wm.open_mainfile(filepath=str(Path(a.save).resolve()), load_ui=False)
        again, worst2 = verify(bpy.context.scene, result, names, a.prefix, offset_of)
        out["reopened"] = {"file": a.save, "max_projection_difference_px": worst2}
        worst = max(worst, worst2)
    text = json.dumps(out, indent=1)
    if a.report:
        Path(a.report).write_text(text, "utf8")
    for vn, r in report.items():
        print(f"{vn}: blender vs solver {r['max_px_blender_vs_solver']:.2e}px, view vs matrix "
              f"{r['max_px_view_vs_projection_matrix']:.2e}px, median fit {r['median_fit_px_actual_camera']:.2f}px")
    print(f"max projection difference {worst:.3e}px (tolerance {a.tolerance_px})")
    if worst > a.tolerance_px:
        sys.exit(1)


if __name__ == "__main__":
    main()
