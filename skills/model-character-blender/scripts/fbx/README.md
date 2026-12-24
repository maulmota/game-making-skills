# Portable neutral skeletal-mesh FBX

An optional interchange pass for the modeling skill. It exports **one named armature and the meshes it directly deforms** to a binary FBX in the rest pose, with no animation. A **separate, fresh Blender process** then imports that FBX and measures what survived. The tool uses stock Blender 5.3 `bpy`, the bundled `io_scene_fbx` add-on and NumPy. It needs no network access and no other add-ons.

**Development candidate.** Blender 5.3.0 passed the example exchange. A second model passed the raw bind checks but failed the stock reimport orientation check on ten finger bones. See [Measured results](#measured-results). Keep the stock report as the decision record.

| File | Role |
|---|---|
| `portable_fbx.py` | Blender entry point for `export` and `verify` |
| `portable_core.py` | Blender-free comparisons, digests, path scan and tamper battery |
| `tests/test_core.py`, `tests/test_static.py` | Unit and AST tests that need no Blender |
| `tests/test_live.py` | Blender test for live morphs, reflected axes and restoration after a diagnostic exception |

## Commands

Start Blender **without** a `.blend` on the command line. The script opens the source itself, changes it only in memory and never saves it. Each export needs a new destination folder, and each verification writes a new `verify.json`. Exit code 0 means pass, 4 means a reported failure, and 17 means an unexpected Python error.

In PowerShell, start at the modeling skill root. Adjust Blender’s path for your installation.

```powershell
$blender = 'C:/Program Files/Blender Foundation/Blender 5.3/blender.exe'
$tool    = (Resolve-Path -LiteralPath 'scripts/fbx/portable_fbx.py').Path
$source  = 'PATH/TO/rigged.blend'
$out     = 'PATH/TO/new-export-folder'        # must not exist; its parent must
$env:OPENBLAS_NUM_THREADS = '2'; $env:OMP_NUM_THREADS = '2'; $env:MKL_NUM_THREADS = '2'
& $blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P $tool -- export $source --armature 'RIG' --out $out
if ($LASTEXITCODE -ne 0) { throw "export failed ($LASTEXITCODE)" }
& $blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P $tool -- verify $out
if ($LASTEXITCODE -ne 0) { throw "verify failed ($LASTEXITCODE)" }
```

With a POSIX shell, start inside `scripts/fbx`.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P portable_fbx.py -- export rigged.blend --armature RIG --out new-folder || exit
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P portable_fbx.py -- verify new-folder
```

Export options:

- `--mesh NAME`: repeat it to export an explicit subset. Each named mesh must have an Armature modifier on the rig. With no `--mesh`, every mesh in the active scene that has such a modifier is exported.
- `--allow-dropped-modifiers`: accept that non-Armature modifiers, such as Subdivision, Solidify or Mirror, are left out. The FBX gets the stored cage. Without this flag, such modifiers are refused.
- `--drop-nondeform-weights`: drop, in memory, any weights on bones whose Deform flag is off. Blender ignores those weights but an FBX consumer would deform with them, so without this flag they are refused.
- `--probe-bone NAME`: choose the bones rotated in the live probe. Repeat it for several bones. By default the tool picks up to three heavily weighted, non-root deforming bones whose subtrees inherit rotation normally.
- `--tolerance-mm X`: position tolerance, 0.01 mm by default.

`verify FOLDER [--report NEW.json]` reads `FOLDER/export.json`. It writes `FOLDER/verify.json` unless you pass `--report`. Keep the default name to enable a later diagnostic run.

### First bind example

Run these from the modeling skill root with `$blender` and `$tool` set as above. The example Tube carries Subdivision and the Sleeve carries Solidify and Subdivision, so the extra flag is required. The FBX then gets the unsubdivided cages, and the sleeve becomes a single surface.

```powershell
& $blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P examples/first_bind_example.py -- sample
& $blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 sample/plain.blend -P scripts/first_bind.py -- --spec sample/joints.json --out sample/rig.blend --report sample/apply.json
& $blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P $tool -- export sample/rig.blend --armature Pivot --out sample/fbx --allow-dropped-modifiers
& $blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P $tool -- verify sample/fbx
```

The resulting scene should contain the following items.

- Two meshes and three bones.
- Scene scale 0.01, which gives `UnitScaleFactor` 1.0, centimetres.
- The `Flare` key is reported with `baked_mask: "Rim"`.
- `Rim` is listed under `vertex_groups_not_exported`.
- Four probe poses: `neutral`, `bones`, `morphs` and `combined`.

## What the export does

All of this happens in a disposable process. On disk, the source is only read, and its SHA-256 is checked again after the export.

1. **Open and check.** The tool opens the source with scripts disabled and checks every [unsupported case](#unsupported-cases-refused-with-exit-4). All problems are reported together, and no folder is created if any are found.
2. **Neutralise.** It clears actions and drivers on the rig, its data, the meshes and their shape keys. It mutes pose constraints, resets pose channels and checks that the pose matches the rest matrices to 1e-5. It sets each live morph slider to 0 and disables non-Armature modifiers. The reference block supplies the neutral coordinates. Blender can report a value of 1 on that block.
3. **Probe the live source.** It evaluates each mesh in world space for several poses:
   - `neutral`
   - `bones`: each probe bone rotated 25° about the normalized local axis (1, 0.3, 0.6)
   - `morphs` mixes every live channel at 0.5
   - `combined`: both at once

   These positions come from Blender's own deformation of the original stack.
4. **Make morphs portable.** It rebases each key onto the reference key and bakes any vertex-group mask into its deltas. The stock writer stores masks in `FullWeights`, which only Blender reads. The baked mix must reproduce the live `morphs` probe within tolerance.
5. **Strip textures.** Each exported material keeps its name and slot but becomes a plain Principled swatch of its viewport colour. The stock writer would otherwise store absolute texture paths.
6. **Write the FBX** with the settings below. The stock header writer puts `bpy.data.filepath` into `ApplicationNativeFile`, so that single call is wrapped to write an empty string. Nothing else in the add-on is changed.
7. **Inspect the binary records** independently of the importer:
   - axes and `UnitScaleFactor`
   - no `Animation*`, `Texture` or `Video` records
   - exact LimbNode, Null and Mesh name sets
   - per-mesh control points, polygons, raw local bounds and UV layer count
   - Skin, Cluster and BlendShapeChannel counts
   - every DeformPercent at 0 and every FullWeight at 100
   - finite bind poses and consistent copies of every joint’s PoseNode matrix and skin cluster TransformLink
   - stored bind heads and normalized orientation columns after axis and unit conversion, compared with the source
   - no absolute or private path in any string
8. **Write the outputs.** `character.fbx`, `reference.npz` and `export.json`, with SHA-256 for the first two and a digest over the manifest itself.

FBX writer settings, which `export.json` repeats:

```
axis_forward -Z, axis_up Y, apply_unit_scale True, apply_scale_options FBX_SCALE_UNITS, global_scale 1,
bake_space_transform False, use_mesh_modifiers False, use_subsurf False, use_triangles False,
mesh_smooth_type FACE, use_tspace False, colors_type NONE, add_leaf_bones False, primary/secondary bone
axis Y/X, use_armature_deform_only False, armature_nodetype NULL, bake_anim False, path_mode STRIP,
embed_textures False, object_types {ARMATURE, MESH}, use_selection True
```

Under `FBX_SCALE_UNITS`, coordinates are written in Blender units and `UnitScaleFactor = 100 × metres per unit`. The stock add-on counts one unit as one metre when the unit system is `NONE`, and the tool records the same `metres_per_unit`. A cm-scale scene therefore gives factor 1, and a metre scene gives 100.

## What verify does

The verify process starts from `read_factory_settings(use_empty=True)` with `unit_settings.system = METRIC` and `scale_length = 1`.

1. **Check the files.** It checks the manifest digest and the hashes of the FBX and the reference, and repeats the binary inspection.
2. **Import** with `use_anim=False`, `automatic_bone_orientation=False`, the same Y/X bone axes, `ignore_leaf_bones=False`, `use_prepost_rot=True` and file orientation (`use_manual_orientation=False`).
3. **Compare** everything in world space, in millimetres, so any FBX axis or unit conversion has to round-trip:

| Check | Rule |
|---|---|
| Objects | exactly the named armature and the exported mesh names, no actions |
| Joints | same names and parents, world head within tolerance, right-handed orthonormal frames with each unit-axis component within 1e-5 including roll, projected orientation displacement within position tolerance |
| Bind pose | every imported `matrix_basis` is identity within 1e-5 |
| Topology | vertex count, face sizes, ordered corner vertex indices, edge set |
| Rest geometry | stored world positions, live-evaluated neutral and world bounds within tolerance |
| Weights | identical (vertex, bone) membership on deforming bones, values within 1e-6, no unexpected or non-deform weighted groups |
| Morphs | identical live channel names in order, world deltas within tolerance, every live value exactly 0 at import |
| UV and materials | same UV layer names in order, values within 1e-6, same material slot names in order and same face indices |
| Live probes | the same local quaternion and key values reproduce the source's Blender-evaluated positions within tolerance |

4. **Run the tamper battery.** Only after every check passes, it applies a deliberate defect to an in-memory copy for each comparison: position, neutral, corner index, weight, morph, UV, material index, probe, joint head, axes and parent, one flipped FBX byte, and one added manifest field. Every applicable defect must be detected. Nothing is written for these tests.

The report records:

- the maximum error for each category
- imported bone lengths measured in world millimetres, inferred by the importer because there are no exported tails
- reference key identity and value plus every live slider in `key_state`, read before the probes. Even a live slider named `Basis` must be zero. The reference block is identified by `Key.reference_key`.
- the imported object scale and rotation, which shows the FBX conversion
- whether the tool hashes match the ones used for the export

## Stored and imported orientations

`binary.bind_joints` measures stored FBX transforms independently of Blender’s skeleton reconstruction. Each global matrix is read in column-major order, converted from the declared FBX axes into Blender world space and normalized by column. The comparison checks every repeated joint matrix against its skin clusters and compares heads, parents and orientations against the source. A reflected or sheared orientation fails.

`joints.errors` measures the bones Blender actually created. Each entry gives the world head error in millimetres, maximum absolute unit-axis component error, relative angle in radians, source length and projected orientation displacement. The angle uses the closest proper rotation of the relative matrix and an atan2 calculation for stability at tiny angles. The **1e-5 threshold applies to each normalized component**. The angle is a separate diagnostic.

The projected error is the source bone length multiplied by the largest singular value of the difference between the two unit-axis matrices. It bounds the change due to orientation alone at one source bone length, including twist. Head translation is reported separately. The imported bone can have a different inferred length, particularly at a fingertip. The projection does not compare inferred tails and does not predict a vertex’s full displacement. The default position threshold of 0.01 mm also applies to the projection. A small displacement never clears a failed axis check.

### Optional connection diagnostic

Blender 5.3 can move a child’s head to its parent’s tail if the endpoints are nearly equal, even when `force_connect_children=False`. A tiny head displacement has a larger angular effect on a short bone. After completing a stock check and retaining its default `verify.json`, use a new process to test this specific explanation.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P portable_fbx.py -- verify new-folder --exact-connect
```

This writes `verify-exact.json` with `diagnostic_only=true`. It records the stock report’s SHA-256, outcome, failures and summary, and counts near connections avoided. It requires a completed stock import of the same files. It checks Blender 5.3 and the expected importer call site. During this import only, the child connection test requires exact endpoint equality in addition to the stock decision. A guarded context restores the original function even after an exception. The FBX, installed importer, baseline report and tolerances stay unchanged. **A diagnostic pass leaves a stock failure open.** Other importers can make different connection decisions.

## Unsupported cases (refused with exit 4)

- A destination folder or report file that already exists. Blender started with a file already open.
- A missing or empty armature. An armature object that is mirrored, sheared or non-uniformly scaled.
- A deforming bone with B-bone segments greater than 1. A name containing `::` or NUL.
- A selected mesh with:
  - zero or several Armature modifiers
  - an Armature modifier on another object, or one that is disabled or uses envelopes, a mask group, preserve volume or multi-modifier
  - Bone or Armature parenting to the rig, or an intermediate parent below the rig
  - a mirrored, sheared or singular world transform
  - shared mesh data
  - no faces, loose edges or non-finite positions
  - empty material slots, one material in two slots, or face material indices past the last slot
  - absolute shape keys, muted keys, or a stored mesh that differs from its reference key
- Non-Armature modifiers, unless `--allow-dropped-modifiers` is passed.
- Weights on non-deforming bones, unless `--drop-nondeform-weights` is passed.

Some things are reported but not refused:

- Bone-parented rigid meshes are listed and left out. To include one, give it a single-bone vertex group and an Armature modifier in a copy of the file.
- Other deformed meshes left out by `--mesh` are listed.
- Constraints and drivers are cleared or muted.
- Shape-key slider ranges other than 0..1 are reported. The FBX does not carry them.
- Weights that do not sum to 1 are reported. Blender normalizes them, and most engines do too.
- An armature parent or constraint is frozen into the armature's world transform.

Not exported:

- animation, NLA, drivers and corrective combination rules
- constraints and IK
- textures and node graphs
- colour attributes
- vertex groups that are not bone names
- bone tails, connect, deform and inheritance flags
- custom properties, hair curves and empties

Not verified:

- normals and smoothing
- engine imports
- rendered appearance
- deformation quality

## Assumptions

- Blender 5.3 with its bundled `io_scene_fbx`. The tool records the add-on version, and the static test checks every keyword against the operator source next to the interpreter.
- The active scene of the saved file holds the character, and object names in it are unique.
- With `add_leaf_bones=False` the importer infers tails and lengths. If a target depends on those values, test them separately. Orientation including roll is checked through all three bone axes.
- The probe compares Blender with Blender. It shows that the weights, the bind and the morph deltas round-trip into the same live result. It does not show how another engine skins the character. For bones you name with `--probe-bone`, any non-default rotation inheritance in their subtree will show up as a probe difference.
- The reference and the reports hold object and bone names, counts and geometry, but no paths: the source is recorded by file name and hash only. The digest catches accidental edits. It does not authenticate anyone.

## Tests without Blender

Run these with any Python 3.11+ that has NumPy, for example Blender's bundled interpreter. That starts no Blender session:

```powershell
$py = 'C:/Program Files/Blender Foundation/Blender 5.3/5.3/python/bin/python.exe'
& $py -I -B tests/test_core.py
& $py -I -B tests/test_static.py
```

The 29 core tests cover comparisons, proper orientation, roll, thresholds, units, deliberate defects and the path scan. Nine static tests check settings, the stock operator keywords and file safety.

## Live regression test

After a passing stock check on the first-bind example, run this from the directory containing the tool. Supply the exported folder as the last argument.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P tests/test_live.py -- ../../sample/fbx
```

The test changes only the imported scene in memory. It renames the reference, gives a real slider the name `Basis` and sets that slider to 0.25. The validator must reject the slider. It then reflects the armature and checks the orientation rejection, and exercises restoration after an interrupted connection diagnostic.

## Measured results

Blender 5.3.0 ran fresh background processes with autoexec disabled. Both exports used `--allow-dropped-modifiers` to retain stored cages, leaving subdivision and thickness outside the comparison. Both passed the raw FBX checks. All distances below are in millimetres.

| Case | Raw axis max | Imported axis max | Imported angle max | Projected max | Live neutral max | Stock result |
|---|---:|---:|---:|---:|---:|---|
| Centimetre example, 3 bones, 2 meshes, 1 live shape | 3.84e-8 | 1.77e-7 | 0.172 µrad | 0.0000548 | 0.000241 | Pass |
| Metre example, 53 bones, 32 meshes, 12 live shapes | 7.37e-8 | 1.557e-5 | 21.250 µrad | 0.000480 | 0.001282 | Fail on 10 finger axes |

The two files contained 176 and 68,802 vertices. Imported reference blocks had value 1, every live channel had value 0 and all FBX DeformPercent fields were zero. The maximum combined pose error was 0.000226 mm and 0.000807 mm respectively. The metre example’s largest angle occurred on a 15.15 mm joint. Its largest orientation displacement occurred on a separate 35.01 mm joint.

The optional diagnostic on the metre example avoided 29 near snaps in 52 connection decisions. It passed with a maximum component error of 3.693e-6, angle 4.703 µrad and projected displacement 0.000173 mm. These numbers describe the diagnostic importer only. The stock import still failed.

The 38 Blender-free tests and the live negative test passed. Seven separate command-line checks returned exit 4 as expected for an existing export directory, existing verification report, disallowed modifiers, missing selected mesh, changed FBX byte, changed manifest and a diagnostic requested before stock verification. No engine import or appearance test was performed.
