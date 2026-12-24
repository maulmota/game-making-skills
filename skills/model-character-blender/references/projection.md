# Camera-to-UV diffuse guide baker

This tool projects registered perspective images onto a mesh's existing UV layout. It writes a base-colour draft, a per-texel coverage and confidence record, and a JSON report. It does not use a camera-projection shader. The result is an ordinary image for the UV map the mesh already has.

Run the example commands from `scripts/projection` within the modeling skill. Use absolute paths for the input, output and Blender executable where necessary.

**Treat the color as an estimate.** Source images can contribute lighting, cast shadow, specular highlights, exposure, compression and registration error. Do not report it as albedo or a scan. Each base-colour PNG carries this label in a text chunk, and so does `report.json`. Label generated or painted views as interpretations. Set `kind` on each view so the report records what the colours came from.

## Requirements

- Blender 5.x run in the background, through `scripts/bake_projection.py`. The script uses the NumPy bundled with Blender, plus `bpy`.
- Alternatively, Python 3.9+ with NumPy for OBJ meshes, through `scripts/projection_cli.py`. Pillow is optional: with it, the CLI can read formats other than PNG and decodes PNG faster.
- No GPU, no network and no other dependencies. Blender reads images through its own loader and leaves the source images and the .blend file unchanged.

## Inputs

- **A mesh with unwrapped UVs**, in a neutral pose. In Blender the script takes the evaluated mesh at the current frame: modifiers and shape keys are applied in world space. UVs must lie in [0, 1] (UDIM tiles are not supported). Overlapping UVs are reported and resolved deterministically.
- **Registered perspective cameras.** These can be one of three things:
  - `camera` in a views file: a Blender `matrix_world`, `lens` (mm), `sensor_width`/`sensor_height`, `sensor_fit` (AUTO, HORIZONTAL or VERTICAL), `shift_x`, `shift_y`, `resolution` [w, h] and optionally `clip_start`;
  - `camera_object`, the name of a perspective camera in the opened .blend. A custom property `registration_resolution` [w, h] on the camera takes precedence over the scene resolution;
  - a `multiview-registration/1-result` file, passed directly as `--views`. The tool reads each view's `blender` camera, `image` and `summary.median_fit_px`, and converts the camera translation from metres to the result's model units (`--mesh-unit-m` overrides this).
- **Images.** Each image must have the camera's aspect ratio; a uniformly resized image is accepted. Images are assumed to be sRGB-encoded unless Blender loads them as float, or the view sets `"encoding": "linear"`.
- **Optional per view:** `mask` (`mask_mode` `include`, where white means usable, or `exclude`), image alpha (`use_alpha`, on by default; alpha below `--alpha-threshold` is rejected), `weight`, `kind`, `registration_px` and `background_key`.

### Views file (`uv-projection-bake/1`)

```json
{
  "schema": "uv-projection-bake/1",
  "views": {
    "front": {"image": "front.png", "camera_object": "Cam_front", "kind": "photo",
              "mask": "front_mask.png", "mask_mode": "include"},
    "left":  {"image": "left.jpg", "kind": "photo", "registration_px": 2.5,
              "camera": {"matrix_world": [[1,0,0,0],[0,0,-1,-1.2],[0,1,0,1.6],[0,0,0,1]],
                         "lens": 85, "sensor_width": 36, "sensor_fit": "AUTO",
                         "shift_x": 0, "shift_y": 0, "resolution": [1200, 1600]}}
  }
}
```

Relative paths resolve from the views file's folder, or from `--image-root` if given. `units_scale` multiplies every camera translation, for files written in other units.

## Commands

```sh
# inside Blender (recommended)
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 \
    scene.blend --python scripts/bake_projection.py -- \
    --object Head --views views.json --out bake_01 --resolution 1024 \
    [--uv UVMap] [--occluders auto|none|NAME ...] [--holdout VIEW ...] \
    [--background-key auto] [--match-exposure] [--npz]

# without Blender, OBJ input
python scripts/projection_cli.py --mesh head.obj --occluder hat.obj --views views.json \
    --out bake_01 --resolution 1024

# memory-gated launcher: adds the background/factory/autoexec flags and -t 2
python scripts/run_blender.py --min-free-gib 6.5 --wait 300 -- scene.blend \
    --python scripts/bake_projection.py -- --object Head --views views.json --out bake_01
```

The output folder must be new or empty; `--allow-existing` overrides this. Errors in the input exit with code 2 and print a message.

**Occluders.** With `--occluders auto`, every render-visible mesh, curve, surface, metaball and text object in the view layer, other than the target, can hide the target. Hair `CURVES` objects are included as thin strand occluders, partly transparent and using their `radius` attribute (`--strand-radius` supplies one when the attribute is missing). Name objects explicitly to restrict the set. The OBJ CLI accepts `--occluder` meshes but no strands.

## How a texel is decided

For each texel centre on the UV layout, the tool finds the world position and the geometric and smooth normals. For each view it then:

1. rejects the texel if it is behind the camera or within `border_px` of the frame;
2. rejects back faces (geometric normal), and surfaces more than `--max-angle-deg` (80) away from the view (smooth normal);
3. runs a depth test against a z-buffer of the target and occluders at image resolution (images above `--max-image-px` 2048 are box-downsampled). The tolerance is slope-aware;
4. builds an edge-distance feather from depth discontinuities, concave creases (`--crease-deg` 60), other objects, alpha, masks and the background key. The feather defaults to 2 × the view's registration error, with a minimum of 3 px;
5. applies strand coverage: rejected above `--strand-reject` (0.5) of a pixel, otherwise attenuated;
6. sets the weight to `feather × strand × cos(angle)^facing_power × min(1, image px per texel)² × weight`;
7. samples the image trilinearly at a mip level matched to the texel footprint.

Weights raised to `--sharpness` (4) blend the views in linear light, so the best view dominates and seams stay soft. `--match-exposure` solves per-view RGB gains from overlaps. One view stays at gain 1: `--exposure-reference`, or by default the view with the largest total weight. Islands are padded by `--padding` (4) gutter texels.

## Outputs

| File | Content |
| --- | --- |
| `basecolor_inferred.png` | RGBA 8-bit. Alpha is 1 on projected texels and the gutter, 0 elsewhere. |
| `confidence.png` | 16-bit grey, 0–1: best-view quality × agreement between views (`single_view_factor` 0.7 when one view only). 0 means no projection. |
| `coverage_rgb.png` | R: best-view quality. G: number of contributing views divided by the number of views. B: agreement. |
| `confidence_preview.png` | For people. Dark grey: outside the UV islands. Red: in an island but unprojected. Blue: gutter. Yellow to green: rising confidence. |
| `best_view.png` | Colour of the dominant view per texel. The legend is in `report.json` → `best_view_colours`. |
| `maps.npz` | Optional (`--npz`): every float map and each view's weight. |
| `holdout_*_render.png`, `holdout_*_diff_x4.png` | With `--holdout`: the draft re-rendered unlit (nearest texel) into the held-out camera, and the ×4 difference. |
| `report.json` | Label and evidence, coverage, per-view rejection counts by reason, camera conversion check, exposure gains, hold-out errors (also at texel scale), warnings, options, time and peak memory. |

Hold-out views are excluded from the bake. The best quality check is a view kept out of both registration and baking.

## Limits

- Pinhole cameras only: no lens distortion, no orthographic or panoramic cameras, square pixels.
- Triangles that cross a camera's near plane are left out of that view's depth test, with a warning. Large floors or walls behind the camera can do this.
- Visibility is decided at image-pixel resolution. Within about one pixel of a silhouette or concave contact, the feather settles the outcome, not the geometry.
- Hair, fur and fibres count only when they exist as curves (or meshes) in the scene. Hair visible in the images but missing from the scene is baked in as colour.
- Shading and highlights are not removed. Where views disagree, agreement and confidence drop, and the colour does not change.
- The background key keeps only backdrop-coloured regions connected to the image border. It assumes a plain, fairly even backdrop. Use masks for anything harder.
- Mirrored or stacked UVs share one colour: the lowest triangle index wins.
- Memory and time depend mostly on the image size and the number of depth-test triangles, and hardly on the texture size. In one measured case, a scene that took 0.95 GiB once loaded had five views of 1.6 megapixels, a 144k-triangle target, 617k occluder triangles and 578k strand segments. Blender's peak memory reached 2.5 GiB at 512² and 2.7 GiB at 1024², and each bake took 23–29 s with two threads. Lower `--max-image-px` to save memory.

## Tests

```sh
python tests/run_tests.py --blender PATH/TO/blender     # NumPy suite, then the Blender self-test (memory-gated)
python tests/test_synthetic.py [-k NAME]                 # NumPy only
```

The synthetic scenes use known textures with asymmetric landmarks. They test one UV island per face, foreground occluders, concave self-occlusion, a rear wall, alpha and mask rejection, backdrop keying on an oversized mesh, strands, UV boundaries and gutters, off-screen and grazing rejection, hold-out reprojection, exposure matching, sensor fit and shift, determinism and invalid inputs. The Blender self-test renders inputs with Cycles on the CPU (tiny, 16 samples), including hair curves. This gives an image source independent of the baker's own projection.
