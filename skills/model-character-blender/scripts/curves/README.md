# Native hair roots in Blender 5.3

Run from this directory. Use a trusted local .blend and keep the scripts together. The helper needs only Blender's bundled Python. For a quick recipe check, ordinary Python 3.10+ works too.

## Two-process smoke test

Use a fresh directory for results or choose unused filenames. The first command creates a small curved, UV-mapped patch, a Smile shape key, a weighted Flex bone, 35 brow strands and 20 lashes. The second opens the saved file in a new process and makes no scene saves.

```text
blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python make_curves.py -- --demo --recipe tiny.json --out bound.blend --report build.json
blender --background --disable-autoexec bound.blend --python-exit-code 1 --python verify_roots.py -- --build build.json --report verify.json
```

Check the process exit codes and require `passed: true` in the second report. The verifier compares stored positions, root UVs, radii, colour slots, mesh geometry, UVs and active map with the build record. It samples each evaluated triangle independently in world space and measures both ends of every strand at rest, Smile alone, 18° bend alone and both together. The demo's Colour UV stays active while the hairs use Roots.

The demo checks a root gap below 0.03 mm, motion above 0.1 mm at both ends, root-to-tip length drift below 0.03 mm, and a tip within 0.65 mm of the rotated triangle prediction. Bending must turn the average strand by more than 1°. One 5.3 run measured a maximum root gap under 0.000016 mm. Mean tip travel in the combined pose was 10.12 mm for brows and 7.10 mm for lashes.

## Bind a saved skin

Copy `tiny.json` to your own recipe and replace the example object name, UV map and guides. Open the saved skin as Blender's positional input. Omit `--demo`.

```text
blender --background --disable-autoexec "skin source.blend" --python-exit-code 1 --python make_curves.py -- --recipe "my guides.json" --out "skin bound.blend" --report "skin build.json"
blender --background --disable-autoexec "skin bound.blend" --python-exit-code 1 --python verify_roots.py -- --build "skin build.json" --report "skin check.json"
```

By default the verifier inspects the saved pose. For an animated file, also supply distinct integer frames from its timeline. For example, append `--frames 1 13 25 37 49 --min-travel-mm 1` to the second command, with a fresh report name. Each group needs at least one sampled pose where **every** strand has moved at least this far at both ends relative to the saved pose. Include a moving pose. The duplicated endpoints of a loop can look perfectly attached while proving no travel. The four automatic states use demo-specific controls. The check always tests the root gap and reports drift and tip errors. For a custom skin, inspect the latter two against a tolerance chosen for that shot.

The report compares tip transport along the first triangle edge and independently along the UV map’s U direction. A quad can switch diagonals during a bend. Check `triangle_changes` and compare `worst_by_edge` to `worst_by_uv` for the strand index, UVs and the old and new triangles. Each entry includes both distances for that same strand. An edge change can inflate the first estimate. Surface shear or a bad UV tangent can disturb the second. Inspect the actual tip over neighboring frames before editing a guide. The reported length is the chord from root to tip.

All destinations need existing parent directories and unused .blend or .json names. The source is never resaved. Keep the original assets accessible for relative links.

## Author a recipe

- `surface` is a local mesh object in the current view layer. `uv_map` defaults to its active UV. `seed` defaults to zero. Keep group and guide order stable for repeatable variation.
- Each item of `groups` creates one editable Curves object. Supply a unique `name`, two linear RGB triples `dark` and `light`, and `diameter` as root and tip widths in skin-local units. Widths taper linearly across points and are halved when stored as radii. Every Nth strand uses the light slot when `light_every` is N. Zero keeps every strand dark.
- Each guide has one `uv` pair and 2–64 `points`. Start at [0,0,0]. The following points are absolute offsets from the root along increasing U, orthogonalized increasing V and the outward face normal. The example uses one unit per metre. Author offsets and widths in skin-local Blender units. The verifier reports world distances in millimetres using the saved scene scale.
- `copies` includes the exact authored guide and defaults to one. Additional copies scatter inside an ellipse defined by `scatter_uv` radii. Optional `turn_deg` and fractional `scale_jitter` vary the offset direction and length.

## Limits and negative checks

The skin retains its active UV, geometry and materials. The helper enables the object's rest position attribute, parents the Curves in the same local frame, writes each root to `surface_uv_coordinate` and uses **Deform Curves on Surface**. Keep this modifier first. Avoid a second armature on the hair. Use an unmodified base cage or a stack of armature and fixed subdivision modifiers with optional shape keys. Match viewport and render levels. Disable adaptive subdivision and scene simplification. The original cage supplies the source triangle, and Blender moves the strand to the evaluated surface. Binding to an already smoothed or posed surface can displace the root twice. Apply any other topology changes before binding. Rebind after changing UV islands or topology. Use consistent normals and applied object scale.

Stay inside a single, non-overlapping UV island per patch, including the scatter extent. UV lookup rejects uncovered roots, overlaps and triangle edges. Move the guide slightly or reduce scatter. A seam or nearby second island can change directions abruptly. This helper samples sparse guides and assumes a stable triangulation. It does no collision detection, interpolation between guides or export conversion.

```text
python make_curves.py --help
python verify_roots.py --help
python make_curves.py --check --recipe tiny.json
```

The last command should report 55 strands without writing a file. On a recipe copy, try an empty groups list, a negative diameter or a first point away from zero. Each must fail before output. To exercise UV rejection, use the demo with the first UV set to [0,0] and new destination names. Repeating a successful command with the same output or report names must also fail.
