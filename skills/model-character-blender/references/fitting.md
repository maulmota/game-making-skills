# Fitting and inspection notes

## A small measurement table

Choose at least one view that will remain independent of the fit. Preserve its image and record why it is independent. Overhead and rear quarters are useful ways to reveal a flat cranium, a repeated eye mask and an unexplained collar line. Use the other views as independent observations with reliability notes. Generated views may have different lenses, poses and details.

- Name sides anatomically and write down a visible asymmetric feature on each. Confirm in profile and by rotating the 3D view. A camera called Right might describe the direction the nose points. A legacy left bone might appear on the other side.
- Record landmarks in original image pixels with origin at the upper left, x right and y down. Record corresponding vertex IDs or 3D positions, object transforms and physical units. Omit invisible features. Do not manufacture a far-side point by reflection.
- Fit approximate yaw, pitch, distance, pixel scale and principal point to shared 3D landmarks. Constrain improbable lens and camera solutions, down-weight outliers and inspect the residual vector field. A clustered error around the mouth often needs a local sculpt. A uniform drift often points to a camera transform. Compare silhouette rows on the evaluated mesh as a cross-check. The [landmark and camera tools](registration.md) can fit a shared lens, test held-out points and rebuild the cameras on a Blender copy. Re-sample in world space after scaling or changing the pose. A painted canthus and the end of a hidden eyelid loop are different measurements.
- Normalize crown-to-sole height for a full-body comparison. Estimate physical differences by multiplying the normalized error by the assumed height. Record beard extent separately from bony chin, boot height separately from leg length and shoulder fabric separately from arm width. Reconcile the figure and portrait before detailing fingers. State the actual eyeball spacing after a scale change.
- To resize a portrait around a fixed crown, apply the same similarity transform to each surface, facial key, groom guide, camera centre and globe pivot. Fade displacement to zero over a sufficiently long neck region. Recompute offsets and verify the neck under the costume in the most extreme turn. Check that a garment does not stretch when its corresponding joint changes.

## Material and assembly checks

Register pigment against a stable neutral surface. For each UV texel, find a rest triangle and barycentric position. Cast towards candidate camera centres with a small normal offset and reject occluded, grazing and out-of-frame hits. Prefer one well-observed source per defining mark, register others to that mark in 3D and suppress conflicting copies. Feather ordinary transitions in consistent colour space. Limit illumination correction on dark hair. Generate separate roughness and relief, and distinguish inferred detail from real measured displacement.

A UV island can contain more than the part implied by its position. Combine the island, connected surface, normal direction, lateral extent, height **and bounded depth** for eye, lip and hair filters. Check the neck for a captured shirt, the back of the skull for a pair of mirrored sockets, the chin for an unwanted mouth interior, and the crown for a legacy hair cap. Inspect in flat colour, clay and a moving light. Match skin value at the face, ears, neck and forearm. Avoid replacing a material correction with a light that only works at one camera.

Inspect tiny features after a real export in target units. A ring at the optical axis can collapse to coincident float32 vertices. Use one central vertex with one true centre UV and a consistently wound fan into the next ring. Confirm there are no degenerate triangles after triangulation. Compare the offset of every joint, the skeleton hierarchy and at least one known root translation. A correct mesh height can hide a scale error in the bind pose.

Keep strands rooted to actual outer skin triangles. Exclude internal surfaces. Transfer facial motion to curves with stable surface binding or barycentric deltas. Teeth, tongue, gum line, lids, lashes and moisture strips must move with their appropriate parent. On the dressed body test the cuff return, braid ends, partial overlaps, purse straps and shoe ties. Deliberate buried attachments need separate checks from exposed ends. Inspect hands against the wide skirt as well as against accessories. Reset the neutral file to the agreed authoring pose.

## Moving skin and attachments

Render open, halfway and closed lids from in front, at grazing angles and from below. An open photograph may bake the eye socket or lashes onto newly exposed skin. Sample a matching closed pose for that small area. Keep the same polygon corners and UVs between states. Fix the triangulation once at rest. A quad may select a different diagonal after deformation, which invalidates a naive per-triangle transfer. Compute barycentric coordinates in the fixed layout and read the **deformed** vertices using those same indices. Mask lashes, sclera, cast shadows and highlights. Feather into the fixed atlas, and update roughness and relief too. Verify the result in an unlit pass and again under a moving light. A perfectly closed aperture can still look bruised.

Fit strand roots after the final proportional adjustments. Validate UV availability and unique surface association. When binding a combed guide, carry its internal offsets through the root's local frame and inspect both root drift and tip burial in the widest expression. A nearest-surface query alone can jump to a different cheek, lip or jaw. Compare the same anatomical sample over time.

## Example model check

Tailor this minimal spec to the actual objects. In this file, `materials` and `uv` list **mesh object names** for which the checker requires assigned materials or usable coordinates. The height band below is illustrative. If a mesh has no weight binding yet, omit it from skin and name the pending work. With no skinned objects omit both skin and max_influences. Use explicit meshes so a floor or free-standing cube cannot satisfy the subject test.

```json
{
  "meshes": ["Face", "Shirt", "Hands"],
  "materials": ["Face", "Shirt", "Hands"],
  "uv": ["Face", "Shirt", "Hands"],
  "skin": {"Face": "Rig", "Shirt": "Rig", "Hands": "Rig"},
  "max_influences": 4,
  "neutral_keys": {"Face": ["Blink_L", "Blink_R"]},
  "default_frame": 1
}
```

The checker uses the active layer and evaluated geometry at open. For a whole character with both scalp and footwear selected, add `height_m` as an inclusive pair. An `anchors` list may include `{"object":"Rig","bone":"head","point":"head","at":[0,0,1.6],"tolerance_m":0.005}` with a known **world** target. Missing images and unapproved external dependencies fail. Prefer a packed file. Use `external_files` only for intentionally shipped and verified dependencies. The checker cannot judge identity, image quality, self-intersections or artistic intent. Split triangle soups can also require a dedicated topology check.

## Independent cameras

Supply the names of the subject meshes and native hair objects. Omit the rig, sweep, cards and lights. Include visible accessories. Run in a clean process with a new output directory per pose. The default reference pack faces −Y. When the model faces +Y, omit `--front-deg 180`. Check signs with an asymmetric feature.

```sh
blender --background --factory-startup --disable-autoexec --python-exit-code 17 WORK/model.blend --python scripts/view_checks.py -- --objects Face Shirt Hands Hair --mode clay --front-deg 180 --preset review --size 450 600 --samples 8 --out WORK/clay
blender --background --factory-startup --disable-autoexec --python-exit-code 17 WORK/model.blend --python scripts/view_checks.py -- --objects-json WORK/subject.json --mode textured --front-deg 180 --view high 33 26 --view reverse 147 21 --out WORK/new-angles
```

An objects file is a JSON list of unique Blender names. `--preset compass` selects eight level directions. `--preset height` adds high and low views. The helper copies evaluated posed geometry to an isolated CPU studio. The PNGs share a scale within a run. Inspect the transforms and bounds in `views.json`. This deliberately excludes the original world, rig, compositing and background. Materials with scene-object inputs and volume or particle effects may need a dedicated verification scene. Verify matched perspective views separately with the fitted cameras.
