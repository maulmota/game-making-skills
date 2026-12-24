# Proof views for an editable Blender model

`scripts/render_proofs.py` renders a saved `.blend` through its registered cameras and through new perspective viewpoints that you name in a JSON spec. Each view can be rendered in **clay**, where one diffuse grey replaces every material so only real geometry shows, and in **material**, which keeps the saved materials unchanged. It writes one PNG per view and mode, plus `proofs.json` with the source digest, the actual camera settings and what was hidden.

Use `scripts/view_checks.py` for isolated orthographic views. This tool uses the original scene and perspective cameras. Use [camera registration](registration.md) to create matched cameras. Run the following commands from the skill directory.

## Run it

Use stock Blender 5.3 in the background, on the CPU, with one process at a time.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 MODEL.blend \
    --python scripts/render_proofs.py -- --inventory
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 MODEL.blend \
    --python scripts/render_proofs.py -- --spec SPEC.json --out NEW_FOLDER
```

`--inventory` prints the cameras (with any `registration_*` properties), rendered and unrendered geometry, hair, lights, unlinked objects, camera-bound timeline markers and holdout layers. Read it before you write the spec. Exit code 0 means every render passed, 2 means the spec or scene was refused, and 17 means Blender raised an error. Before a large file, check that the machine has enough free memory. Start with a small `size` or `percent`.

## Spec (`render-proofs/1`)

Use [examples/spec.example.json](../examples/spec.example.json) as a starting point. Unknown keys are refused.

| Key | Default | Meaning |
| --- | --- | --- |
| `schema` | required | `"render-proofs/1"` |
| `scene`, `view_layer` | the active scene and layer | Where to render |
| `frame` | as saved | Pose frame. The saved frame is restored afterwards. |
| `forward`, `up` | none, `+Z` | The axis the model faces and its up axis, for example `-Y` and `+Z`. An orbit requires `forward`. As a check, a registered front camera should measure near azimuth 0 in the evidence. |
| `objects` or `exclude` | all rendered geometry | Keep only these objects, or hide these for the proof. Use one or the other. |
| `modes` | `["clay"]` | `clay`, `material` or both |
| `lighting` | `studio` | `studio` (neutral world and a camera-relative sun, scene lights hidden) or `scene`. Use a string, or set it per mode. |
| `clay_hair` | `hide` | Hide groom curves and hair particles in clay, or `keep` them |
| `clay_color` | `[0.48, 0.44, 0.395]` | Linear RGB |
| `size`, `percent` | `[192, 256]`, 100 | Pixel size for new views, and Blender's resolution percentage for every view |
| `samples`, `seed`, `denoise` | 16, 0, false | Cycles settings |
| `allow_missing_images` | false | Render material mode despite missing texture files |
| `views` | required | A list, described below |

Each view has a unique `name` (letters, digits, `_` and `-`) and exactly one of:

- `"camera": "Reg_front"`: an existing camera object, used unchanged. Its size comes from the `registration_resolution` property, or from the view's `size`.
- `"orbit": {"azimuth_deg": 180, "elevation_deg": 0}`: a new camera around the target. Azimuth 0 is in front of the model. A positive azimuth moves toward the model's own right, so +90 is its right profile. Elevation runs from −90 to 90, and ±90 looks straight down or up. Optional keys are `distance` (in scene units, or `"fit"`, the nearest distance at which every corner of the subjects' bounding box fits in the frame), `target` (`[x, y, z]` or `"bounds"`) and `margin` (0.1, extra room as a fraction of the half frame).
- `"look_at": {"location": [x, y, z], "target": [x, y, z]}`: a new camera at an explicit position. `target` defaults to the centre of the bounds. `up` names an axis for a straight-down view.

New cameras accept `focal_mm` (default 50, on a 36 mm sensor across the longer side). `withheld: true` marks a view that was not used in fitting. `allow_empty: true` accepts a render with no visible pixels. Withhold at least one rear, overhead or oblique view, and inspect it before you approve the proportions.

## What the scene can contain

- **Hidden layers and render-disabled objects** stay hidden. The tool never unhides anything. If you name one, it is refused. The inventory lists them.
- **Unlinked objects** do not render, and naming one is refused.
- **Markers, guide meshes and props** render if the file renders them. Remove them with `exclude`, or list the subject in `objects`. Empties never render.
- **Camera-bound timeline markers** would switch cameras during rendering. They are detached for the run and reported.
- **Groom curves and hair particles** are hidden in clay by default, because solid clay strands hide the scalp and read as a cap. Material mode keeps them as saved.
- **Textures**: missing image files would render pink, so material mode refuses them unless `allow_missing_images` is set. Pack textures, or audit them with the draft's `character_qa.py`.
- **A saved view-layer material override** is replaced by clay in clay mode and removed in material mode, and is reported. A per-layer sample count is cleared so the spec's `samples` apply.
- **Compositing, the sequencer, motion blur, stamps and border crops** are switched off. The background is transparent so empty or cropped views can be detected. Colour management stays as saved and is recorded.

All changes are made in memory and undone in reverse order. The file is never saved, and its SHA-256 must match before and after the run. Every output file is new: the output folder must be new or empty.

## Evidence

`proofs.json` has no absolute paths or timestamps. It records the source file name, SHA-256 and size, the Blender version and build, the spec as given, the subjects and the objects hidden for the proof, the saved-state inventory, and the bounds, frame and render settings. Each render entry gives the file and its SHA-256, the view, mode, lighting and hair handling, its size and where the size came from, the full camera record (type, lens, sensor and fit, shift, clip, depth of field, world matrix, any `registration_*` properties, the resolved orbit or look-at spec for a temporary camera, and the camera's measured azimuth and elevation from the bounds centre), the alpha bounding box in pixels from the upper left, coverage, and whether the subject touches the frame edge. `notes` lists simplification, depth of field, blocked Python drivers and a missing withheld view.

## Limits

- Clay proves silhouette and surface shape. It cannot judge likeness or materials. It also removes material displacement, so detail that is only displaced does not appear in clay.
- Image cards and alpha-masked planes render in clay as flat geometry, which is honest, but they look like solid sheets.
- A camera that touches the subject, or a backdrop that fills the frame, gives coverage near 1. Read `touches_edge` and inspect the image.
- Hair made by Geometry Nodes on a mesh object is not detected as hair and renders in clay. Exclude that object or keep `clay_hair` in mind.
- Volumes and holdout or indirect-only layers render as saved, and layer flags are reported.
- `--disable-autoexec` blocks Python drivers, so a pose that depends on them may differ. The evidence notes this.
- Repeat runs match byte for byte in the synthetic test on one machine and build. Other machines, builds or thread counts can change pixels.
- Only Cycles on the CPU is supported. EEVEE and Workbench need a GPU context.

## Tests

```sh
python tests/run_tests.py --blender PATH/TO/blender --work NEW_FOLDER
```

This checks for at least 6.5 GiB of free memory, then runs `tests/selftest_blender.py` in one Blender process. It builds a small synthetic scene and runs 21 renders of 48×64 to 60×80 pixels. It checks the registered camera against a hijacking marker, a saved layer override, orbit sides, measured camera angles, framing, the overhead pole, hair hiding, marker exclusion against a control, reporting of hidden and unlinked objects, state restoration, byte-identical repeat evidence, an unchanged source and 13 refusals.
