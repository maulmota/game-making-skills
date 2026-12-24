# Portable skeletal takes

Export named, baked Blender actions as **one armature-only FBX per action**, then prove in a second Blender process that the file reproduces the source joints. Written for Blender 5.3 in background mode with its bundled numpy. Works on any plain armature. It does not depend on a particular character.

| File | Role |
| --- | --- |
| `portable_take.py` | Blender script: `inventory`, `export`, `verify` |
| `take_core.py` | Settings, timing grid, comparisons, manifest checks (no Blender) |
| `fbx_binary.py` | Independent FBX 7.x binary reader. Also a command-line tool |
| `tests/test_offline.py` | Offline tests with any Python 3.10+ and numpy |

## What it guarantees

- **Explicit input.** You name the armature object, each action, its exact **object slot** identifier and its first and last keyed frame. Nothing is guessed. Other actions, slots, NLA tracks, armature-data animation and custom properties are left out and listed under `ignored` in the manifest.
- **A clean bake.** Export appends only that armature and the named actions into an empty file, so other objects cannot affect the result. A bone channel the take does not key stays at rest, never at a pose left by another action. An unkeyed armature-object channel keeps the saved placement. Every bone and the armature object are keyed on every sample from FIRST to LAST inclusive. A take keyed 1..73 at 24 fps gives 73 samples spanning 3.0 s. FBX time 0 is frame 0, so frame 1 is stored at 1/24 s. Root motion is baked as recorded, on the armature object, on the root bone or on both.
- **Neutral FBX conventions**, so a take binds to a character FBX exported with the same options: forward -Z, up Y, `FBX_SCALE_UNITS`, `add_leaf_bones=False`, `use_armature_deform_only=False`, primary bone axis Y, secondary X, armature node type Null and no custom properties. The full list is `EXPORT_SETTINGS` in `take_core.py`.
- **An independent check.** `verify` runs in a fresh Blender process. It checks the manifest, the tool and source hashes, then reads the FBX bytes with its own parser. It samples the source again from the `.blend` and imports each FBX into an empty metre-scale scene. It then compares every bone in world space and relative to its parent at every sample, and between samples.

## Before you start

1. Bake the motion to the deform armature. Refuse anything listed under [Limitations](#limitations).
2. Work on a saved `.blend`. The tool opens it with scripts disabled and never saves it.
3. In PowerShell, define these once. Replace the values in angle brackets.

```powershell
$bl  = '<path to Blender 5.3>\blender.exe'
$pt  = '<folder containing portable_take.py>\portable_take.py'
$src = '<your scene>.blend'
function Invoke-Blender { & $bl --background --factory-startup --disable-autoexec --python-exit-code 17 --python $pt -- @args; if ($LASTEXITCODE) { throw "exit $LASTEXITCODE" } }
```

Do **not** put the `.blend` before `--python`. The script opens it itself.

## 1. Find names, slots and ranges

```powershell
Invoke-Blender inventory $src
```

The JSON lists each armature, with its active constraints, and each action slot. A slot entry shows the target type, its current users, the curve count and the keyed range. Copy the exact `action`, an `OBJECT` `slot` identifier (usually `OB` plus the object name) and the `keyed` endpoints. Note `fps` and `scale_length`.

## 2. Export

```powershell
Invoke-Blender export $src '<new folder>' --rig '<Armature>' --fps 24 `
    --take '<Action name>' '<OBSlot>' 1 73
```

Repeat `--take` for more actions on the same rig. Each gets `<Action_name>.fbx`. Spaces and symbols become `_`. The FBX animation stack keeps the exact action name. Writing goes into the new folder, which the export creates. An existing folder is refused, so a manifest is always fresh. Export refuses to run when:

- the frame rate is not a whole number or differs from `--fps`
- FIRST/LAST are not the slot's first and last keyed frames
- the slot is missing, or its target is not an `OBJECT`
- a curve does not resolve on the rig
- the rig has active constraints, drivers or a parent object, or is linked
- any bone scale departs from the armature's uniform scale (stretch), or the armature scale is animated or non-uniform

`manifest.json` is written last. A folder without it is an unfinished export. Delete it and run again.

### Substeps for contact-critical motion

`--substeps 2` or `--substeps 4` bakes 2 or 4 samples per frame on the same frame rate, so 1..73 gives 145 or 289 samples. The key times are 1, 1.25, 1.5 and so on, still at 24 fps. Use them when feet or hands must stay planted between frames, or when `off_grid_keys` in the manifest is not 0. Fractional source keys fall between whole-frame samples. Whole frames remain exact either way. Substeps only reduce the linear error *between* stored samples. Never resample a substep take onto whole frames later.

## 3. Verify (always a new Blender process)

```powershell
Invoke-Blender verify '<new folder>' $src --neutral '<character>.fbx' --mid-mm 1.0
```

`--neutral` is optional. When given, it must agree with every take on axes, unit factor, armature root name, bone names and parents. `--mid-mm` is optional. Without it, the between-sample error is only reported. Default limits are 0.05 mm and 1e-4 on bone axes and scale (`--tol-mm`, `--axis-tol`). The report `verify_<UTC time>.json` is written next to the takes, or to `--report`. The process exits with code 17 on any failure.

To diagnose a pairing problem before opening Blender, run the independent reader on the original files.

```powershell
& '<any python>' -I -B '<folder>\fbx_binary.py' pair '<character>.fbx' '<take>.fbx'
```

A skinned neutral can link each bone to many skin clusters. The FBX reader follows only Model-to-Model object connections for the hierarchy and an explicit link to scene ID zero for the top-level armature Null. It keeps bone-to-cluster bindings separate regardless of link order. Conflicting parents, missing hierarchy links, cycles and ambiguous bone owners on a cluster fail. A genuine mismatch in armature name, axes or units requires compatible source rigs and export settings.

Every run records the hashes of all three Python tools. After changing a tool, export to a fresh folder before running the full verifier. The offline `pair` command can still examine earlier FBX files directly.

For each take, the report gives:

- `checks`: every named check with its problems. An empty list means it passed.
- `bones_world`, `bones_parent_relative`, `armature_object`: the worst position error in mm, with its bone and frame, plus the axis and scale errors
- `midpoints_between_samples`: the same measure halfway between stored samples
- `root_motion_source`/`root_motion_imported`: armature and root-bone start, end and displacement, in metres

The binary check covers the FBX version, the axes, `UnitScaleFactor` (100 × metres per Blender unit) and `TimeMode`. It also checks that there is only one stack with the action's name and that no geometry, materials or deformers are present. Bone names and parents must match, and every curve must have exactly the expected key times on the substep grid. Path-like strings are refused, so private folders do not leak into the file.

## 4. Show that foreign data changes nothing

On a **copy** of the scene, add an unrelated action, an NLA track, a second slot or custom properties. Export the copy to another new folder, then compare curve keys and values. Creation time is ignored:

```powershell
& '<any python>' -I -B '<folder>\fbx_binary.py' compare '<run A>\Take.fbx' '<run B>\Take.fbx'
```

`PASS` means the skeleton, the stack, every key time and every value are identical. `inspect FILE` prints a summary. `pair NEUTRAL TAKE` runs the neutral comparison alone.

## Negative tests

Each of these must fail with a clear message (exit 17, or 1 for `fbx_binary.py`):

1. **Wrong endpoint:** export with `... 1 72` for a 1..73 take.
2. **Wrong slot:** export with `OBNotThere`. The message lists the real slots.
3. **Edited take:** copy a finished folder, flip one byte near the end of a `.fbx`, then verify the copy.
4. **Stale source:** verify against a changed copy of the `.blend` (same file name, different hash).
5. **Unlisted file:** put an extra `.fbx` into the folder.
6. **Too sparse for contacts:** verify a whole-frame walk with a tight `--mid-mm`, such as 0.05. Then export with `--substeps 4` and check again.
7. **Different skeleton:** verify with `--neutral` set to another character's FBX.

The offline suite includes a two-mesh neutral with cluster links in both orders and deliberate hierarchy faults, plus the binary, timing and manifest checks.

```powershell
$env:BLENDER_FBX_ADDON = '<Blender>\5.3\scripts\addons_core\io_scene_fbx'   # optional: option-name check
& '<python with numpy>' -I -B tests\test_offline.py
```

## Limitations

- Blender 5.3 layered actions only. One armature per run and object slots only. Shape-key, camera and prop channels are not exported.
- No constraints, drivers, parent objects or stretch. B-bone segments and non-`FULL` scale inheritance are listed in the manifest but not represented. A B-bone exports as one straight bone.
- Whole-number frame rates with `fps_base` 1, whole-frame endpoints at or after frame 0, substeps of 1, 2 or 4 only.
- The default transforms in each take are its **first sampled pose**. Blender's importer rebuilds the take's own rest from these defaults. The full verifier compares posed world and parent-relative transforms. Pairing checks skeleton names and hierarchy, axes and units. It leaves bind matrices, skin weights and neutral mesh fidelity to the character verifier.
- The tool does not mark loops. If a take is a loop, its last frame duplicates the first. Trim that frame in the engine. The FBX stores floats in single precision. Very large root travel, such as hundreds of metres, raises the position error accordingly.
- Verification proves only that the take round-trips through Blender's FBX importer. Unreal or another engine still has to be checked in that engine.
