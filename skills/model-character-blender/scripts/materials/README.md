# Attach finished maps in Blender 5.3

Use a local mesh object with existing face assignments and a UV layer. Keep the JSON file next to its map folder. Each entry names one mesh **object**, a zero-based slot, a UV layer and an sRGB colour image. This minimal example creates an opaque matte surface.

~~~json
{
  "version": 1,
  "materials": [
    {"mesh":"Sample", "slot":0, "uv":"PaintUV", "color":"maps/paint.png"}
  ]
}
~~~

Run these commands from the helper folder. Use a fresh destination filename with an existing parent directory.

~~~sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 1 -P material_fit.py -- build source.blend maps.json dressed.blend
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 1 -P material_fit.py -- check source.blend maps.json dressed.blend
~~~

"build" gives each selected slot a new object-linked Principled material. Other users of shared mesh data keep their bindings. A replaced single-user shader receives a fake user if it would become orphaned. The source file stays untouched. Only the specified maps are packed. Keep any unrelated scene dependencies available.

The helper reopens a sibling staging copy, checks it, then publishes the new file without replacing an existing path. The separate "check" command compares the source, JSON, original map bytes and packed result. It examines links from the active material output, UV routing, texture spaces, scalar settings, scene membership, mesh and slot data, and existing top-level shader wiring and socket values. For revisions, start again from the original and choose a new file. On non-Windows systems the destination filesystem must support hard links.

## Optional fields on a material

| Key | Meaning |
|---|---|
| confidence and fallback | Give both a linear mask path and three linear RGB numbers in [0,1]. Black selects the fallback pigment, white selects the sRGB image decoded to linear. Opacity remains 1. |
| roughness | Number in [0,1] or linear image path. Default 0.55. |
| metallic | Number in [0,1] or linear image path. Default 0. |
| normal_gl | OpenGL tangent-space RGB normal map with positive Y, sampled on the named UV. |
| height | Use e.g. {"image":"maps/raised.png","distance_m":0.00025} for a 0.25 mm bump distance at the scene unit scale. White is high. Geometry stays unchanged. |

Choose at most one of normal_gl and height. Non-colour inputs use Non-Color. Scalar images use red. Image alpha is ignored. Use single still images and forward-slash paths beneath the JSON folder. Absolute paths, traversal, escaping links, duplicate targets and missing or zero-area face UVs fail validation. No filenames or channels are inferred.

## Synthetic smoke test

The fixture creates a new folder with tiny coloured tiles, the full JSON example and a source containing shared geometry. Use a fresh folder name on repeat runs.

~~~sh
python -B -m unittest -v test_material_fit
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 1 -P fixture.py -- sample
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 1 -P material_fit.py -- build sample/source.blend sample/maps.json sample/dressed.blend
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 1 -P material_fit.py -- check sample/source.blend sample/maps.json sample/dressed.blend
~~~

Expect two assembled slots and five packed images. Sample slot 2 and all Control slots retain the original shader. Inspect a render separately for seams, baked lighting and plausible colour.
