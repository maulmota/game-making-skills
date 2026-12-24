# From a first bind to a playable swing

This is a miniature reproducibility test. It carries the modeling skill's original tube and sleeve through each handoff into the animation skill. The result is a small playable scene with a reversible bend at the Bridge joint and a matching Flare shape. Nothing here is art. Every step runs a script the two skills already ship. This folder adds three short fixtures and one helper that makes the review copy playable.

The folder belongs at `animate-character-blender/examples/bridge`. The sibling skill `model-character-blender` sits next to `animate-character-blender`. Run the commands below from this folder. Use Blender 5.3 and a new work folder each time.

## What is here

| File | Purpose |
|---|---|
| `fixtures/swing_actions.json` | Two identical loops for the action author. `Bridge_Swing` is the library clip. `Preview_Swing` becomes the active clip in the review scene. |
| `fixtures/library.json` | The clip checker spec for the unassigned library clip. |
| `fixtures/active.json` | The character audit spec for the active preview clip. |
| `make_playable.py` | Assigns `Preview_Swing` to the rig and the tube's shape keys, sets frames 1 to 24 and saves a new file. |
| `run_bridge.py` | Optional runner. It uses only the Python standard library and runs each step in its own Blender process. |

## The swing

The stored cage spans 0.90 m. With the example’s one subdivision level the evaluated surface spans about 0.87778 m at frame 1 in Blender 5.3. The active check uses a 0.877 to 0.879 m range for that surface. If it fails, inspect the scene units and modifier levels before changing the expectation.

Each loop lasts 24 frames at 24 fps, with the repeated key at frame 25. Bridge turns about its local Z axis to 25 degrees at frame 7, returns to rest at frame 13, turns to minus 25 degrees at frame 19 and closes back at rest. Flare rises to 1 at frame 7 and is back at 0 by frame 13. Frame 1 is the neutral bind pose, so the swing is reversible by construction. Each action has two slots. `OBPivot` drives the armature and `KETubeKeys` drives the tube's shape keys.

## Run it in one go

Set `BLENDER` to the Blender 5.3 executable, or pass `--blender`.

```sh
python run_bridge.py --blender PATH/TO/blender NEW_WORK
```

Before each launch the runner checks that at least 2000 MiB of physical memory is free. With less, it stops at once and prints the commands that remain. Each Blender process runs with `-b -t 1 --factory-startup --disable-autoexec --python-exit-code 17`. Logs and reports go into `NEW_WORK`. The runner writes `summary.json` at the end and exits with 0 for a full pass and 1 for any failed or incomplete check.

## Walk through it by hand

Use this prefix for every Blender line.

```sh
B="blender -b -t 1 --factory-startup --disable-autoexec --python-exit-code 17"
M=../../../model-character-blender
A=../..
W=NEW_WORK
mkdir "$W"
```

**1. Make the original tube and sleeve.** The model example creates `$W/sample` with `plain.blend` and `joints.json`.

```sh
$B --python $M/examples/first_bind_example.py -- $W/sample
```

**2. Give it a neutral bind and verify it in a second process.** Both reports should say `"status": "pass"`.

```sh
$B $W/sample/plain.blend --python $M/scripts/first_bind.py -- --spec $W/sample/joints.json --out $W/sample/rig.blend --report $W/bind_apply.json
$B $W/sample/rig.blend --python $M/scripts/first_bind.py -- --spec $W/sample/joints.json --verify --report $W/bind_check.json --source $W/sample/plain.blend
```

**3. Capture the rig handoff.** The sleeve uses a static placement Empty named `Offset`. Its saved transform is part of this check.

```sh
$B $W/sample/rig.blend --python $M/scripts/rig_handoff.py -- --capture Pivot --primary Tube --report $W/model-rig.json
```

**4. Author the swing on a copy.** The neutral rig file stays untouched.

```sh
cp $W/sample/rig.blend $W/scene_copy.blend
$B $W/scene_copy.blend --python $A/scripts/author_actions.py -- --spec fixtures/swing_actions.json --out $W/authored.blend --report $W/author_apply.json
$B $W/authored.blend --python $A/scripts/author_actions.py -- --verify --spec fixtures/swing_actions.json --source $W/scene_copy.blend --report $W/author_verify.json
```

**5. Check the library clip while nothing is assigned.** The inventory should list slots `OBPivot` and `KETubeKeys` on both actions with no users. The library report should end with `CLIP QA PASS`.

```sh
$B $W/authored.blend --python $A/scripts/check_clips.py -- --inventory --report $W/slots.json
$B $W/authored.blend --python $A/scripts/check_clips.py -- --spec fixtures/library.json --report $W/library.json
```

**6. Save the playable scene and check the active clip.** Open `playable.blend` in Blender and press play to watch the bend and the flare. The audit should print `CHARACTER QA PASS animation` with two active slots. The second library check confirms that `Bridge_Swing` is still unassigned and intact in the playable file.

```sh
$B $W/authored.blend --python make_playable.py -- --action Preview_Swing --rig Pivot --rig-slot OBPivot --keys Tube --keys-slot KETubeKeys --range 1 24 --out $W/playable.blend
$B $W/playable.blend --python $A/scripts/character_qa.py -- --mode animation --spec fixtures/active.json --report $W/active.json
$B $W/playable.blend --python $A/scripts/check_clips.py -- --spec fixtures/library.json --report $W/library-playable.json
```

**7. Compare with the handoff.** Once step 3 passes, run the check on both animated files. Each report should say `"status": "pass"`.

```sh
$B $W/authored.blend --python $M/scripts/rig_handoff.py -- --check $W/model-rig.json --report $W/authored-rig.json
$B $W/playable.blend --python $M/scripts/rig_handoff.py -- --check $W/model-rig.json --report $W/playable-rig.json
```

Finally, compare SHA-256 hashes. `plain.blend` and `rig.blend` should be unchanged since step 2, and `scene_copy.blend` should equal `rig.blend`.

## Limits of the first exercise

The first exercise does not render anything or judge appearance, clearance, the crease or export. It does not test contacts, grips, the limb solver or morph export. The active and library checks sample the frames listed in the two specs.

## Play the take on the receiving mesh

After run_bridge succeeds, keep NEW_WORK and choose a second new path for the exchange.

```sh
python run_exchange.py --blender PATH/TO/blender NEW_WORK NEW_EXCHANGE
```

This test starts an action at a 25° bend. Exporting the first pose as the rest transform can change how a separately imported skin deforms. The exporter now samples the neutral bone channels outside the keyed range. The exercise verifies the neutral tube, bone take and Flare track individually, then replays both tracks together on the imported skin.

The deliberately coarse take must fail **on vertex error** and the denser take must pass. With Blender 5.3 the maximum world-space error across 96 cage vertices was about 0.170 mm at four samples per frame and 0.045 mm at eight, against a limit of 0.05 mm. Both skeleton checks passed. Read `received4.json` and `received8.json` for the peak frame and vertex. These measurements include midpoints. Choose a rate and tolerance for the real asset independently.

The exchange tests the tube without the subdivision modifier. It leaves the sleeve, engine import and rendered appearance for other checks.
