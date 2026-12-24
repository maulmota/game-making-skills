# Fit skin weights to a close garment

Use `scripts/fit_weights.py` to give a new, close-fitting garment the deform weights of a mesh already bound to the same armature. Either a suitable body surface or an existing bound garment can supply the weights. Then prove the result with `scripts/verify_bind.py` in a clean process. Both run in stock background Blender 5.3 and need only the standard library and `bpy`.

```sh
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 WORK/dressed.blend \
  --python scripts/fit_weights.py -- --spec WORK/cuff-spec.json --out WORK/v02/cuff-bound.blend --report WORK/v02/cuff-fit.json
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 WORK/v02/cuff-bound.blend \
  --python scripts/verify_bind.py -- --fit-report WORK/v02/cuff-fit.json --report WORK/v02/cuff-verify.json --frames 1,24,48
```

`run_blender.py` can check memory before launching a job with `python scripts/run_blender.py --min-free-gib 5.5 --blend SRC.blend SCRIPT.py -- ARGS`.

## What it does

1. Evaluates donor and target in **rest-pose world space**, with shape keys at their current values, every modifier off and the armature at REST. Object transforms, parent inverses, non-uniform and negative scale are respected. Normals use the inverse transpose.
2. Normalizes each donor vertex's weights over the armature's **deform** bones. Groups named after non-deform bones, or after no bone, are ignored. Donor triangles touching an unweighted vertex are excluded.
3. For every target vertex it collects the donor triangles within `max_distance`. It keeps those whose face normal lies within `max_normal_angle` of the vertex normal and takes the nearest. The result is the **barycentric** blend of that triangle's three weight sets.
4. **Ambiguity:** another accepted surface within `best * ambiguity_ratio + ambiguity_margin` makes the vertex ambiguous when its weights differ by more than `ambiguity_delta` (half L1). Examples are the torso beside an inner sleeve, the next finger, or the other thigh.
5. Applies the bone restrictions, then keeps the strongest `max_influences` weights, prunes those below `prune` and renormalizes.
6. **Fails closed.** Any unmapped, distant, misoriented, ambiguous, over-restricted or weightless vertex, or an unsupported setup, writes the report and exits 3 without saving. Unsupported setups are envelopes, a multi-modifier or mask group, a bone or vertex parent, a different armature already on the target, existing deform weights without `replace_existing_deform`, or an object outside the view layer. Exit 2 means usage: the output or report already exists or equals the source.
7. On success it writes only the target's deform groups, adds or retargets one Armature modifier at the top of the stack and saves a **copy** to the new `--out`. Non-deform groups and their weights, topology and shape keys are preserved and hashed. The source is never saved, and its SHA-256 is checked before and after the run.

## Spec

```json
{
  "donor": "Body", "target": "Sleeve",
  "max_distance": 0.02, "max_normal_angle": 60,
  "ambiguity_ratio": 1.5, "ambiguity_margin": 0.002, "ambiguity_delta": 0.35,
  "donor_region": {"group": "arm_zone", "min_weight": 0.5},
  "regions": [
    {"target_group": "upper_sleeve", "donor_group": "arm_zone"},
    {"target_group": "cuff", "donor_group": "arm_zone", "bones": ["forearm.L", "hand.L"]}
  ],
  "unmapped": "fail",
  "bones": null, "deny_bones": [], "max_dropped": 0.15,
  "max_influences": 4, "prune": 0.01, "replace_existing_deform": false
}
```

Distances are in world units. Set `max_distance` just above the garment's real clearance plus its thickness. A target vertex belongs to a region when its weight in `target_group` is at least `min_weight`. That region samples only donor triangles whose three vertices all lie in `donor_group`. A vertex in two regions fails. `unmapped: "default"` sends the remaining vertices to `donor_region` (or the whole donor). `bones` (per region or global) and `deny_bones` drop weight from other bones. A vertex fails if more than `max_dropped` would be removed. Unknown keys and non-deform bone names are refused.

## Reading failures

The report lists failures by reason with vertex indices and distances.

- **too_far**: the garment floats, or the wrong donor or region was chosen. Fix the garment fit, or raise `max_distance` only if the clearance is intended.
- **normal**: the normals are reversed, or this is a lining or back face. Fix the orientation, or fit the layer separately.
- **ambiguous**: paint a target region and a donor region, or a bone allowlist. Do not just loosen the ratio.
- **bone_restriction**: the region crosses a joint the allowlist forbids. Widen the allowlist or split the region.

## Proving the bind

`verify_bind.py` reopens the output. It confirms the file is the reported output (its hash matches) and that the source is unchanged. It then checks the modifier, the topology, the non-deform groups and the stored weight hash. Each vertex must be bound, normalized and within the influence cap. It rotates each weighted bone ±35° on two axes, and walks the action frames passed in `--frames`. Each garment vertex is measured in its donor anchor triangle's frame: slide (`--max-drift`, default 4 mm) and crossings to the other side of the donor (`side_flips`). Exit 4 means a check failed. Also inspect the worst vertices in renders at the extreme poses. A numeric pass is not a visual approval.

## Limits: needs an artist's control

- **Layers.** Each garment is fitted to one donor. Stacked layers (shirt, tunic, cloak) need an inside-out order, per-layer clearances and often a slightly different falloff so outer layers do not pinch through. Fit each layer to the one beneath it, or to the body with explicit regions, then check the layers for interpenetration at the extreme poses. This tool does not do that check.
- Loose cloth, hanging sleeves, skirts between the legs, capes, long hair and anything more than a few centimetres from the donor need a proxy or cage, a physics or corrective-shape pass, or hand painting. The fit refuses them rather than guessing.
- Linings, back faces and double-sided cloth fail the normal check by design. Fit them separately.
- Only linear vertex-group skinning is handled: no envelopes, dual-quaternion-specific tuning, corrective shape keys, bone or vertex parenting, drivers or constraints.
- The donor's own defects (candy-wrapping, collapsed elbows) are copied faithfully. Corrective bones such as `fold_*` are carried over when the donor uses them.
- Correspondence uses the current shape-key mix and the bind (rest) pose. A garment modelled in another pose must be brought into the rest pose first.
- The result uses at most `max_influences` weights. Smoothing across seams or across vertices with different donor triangles is not done. Inspect seams and hems.
