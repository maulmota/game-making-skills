# What the Blender beta has demonstrated

These observations come from fresh installations of the [skills at b145a0b](https://github.com/maulmota/game-making-skills/commit/b145a0bbeb3cdfb0e9b56cb38ac2a50b1735107e) on Windows with Blender 5.3.0. The reports describe specific scenes and sample times. Treat other characters, platforms and engine versions as separate tests.

## Reproduce the exercises

Run from a checkout with Python 3.10 or newer. Put Blender on the path or substitute its full executable path. Each output directory must be new. For installed skills start in their parent directory and remove the initial `skills/` from the script paths.

```sh
python skills/animate-character-blender/examples/greeting/run_greeting.py --blender blender output/human --exchange
python skills/animate-character-blender/examples/bridge/run_bridge.py --blender blender output/bind
python skills/animate-character-blender/examples/bridge/run_exchange.py --blender blender output/bind output/paired
```

| Exercise | Observed result | Check it locally |
| --- | --- | --- |
| [Dressed starter](../../skills/model-character-blender/references/human.md) | 55 bones, six weighted meshes and 19 non-basis controls on Face with matching brow followers. The neutral model reopened and survived head, eye, limb and finger probes. | Open `human/study/actor.blend`. Review the recipe and bind report. |
| [Greeting](../../skills/animate-character-blender/examples/greeting/README.md) | Both slots played. The unassigned library action passed at 18 samples. All 237 quarter-frame samples through frame 60 kept the shoes stationary. The evaluated soles were about 1.22 mm above the floor. | Open `human/play.blend` and inspect frames 1, 10, 17, 32 and 60. Check `active.json`, `library.json` and `feet.csv`. |
| Neutral FBX | The supplied wrist origin recipe passed the stock importer with a maximum unit-axis component error of 0.00000627 or less. A floor-origin run exceeded the 0.00001 limit on six finger joints. | Check `human/neutral/verify.json` for stock mode and the individual joints. Preserve all stock failures, including those later explained by diagnostic tests. |
| Combined body and face | The greeting’s imported cage agreed within 0.031 mm across 22,611 vertices and 945 sample times including midpoints. The largest difference was on Face near frame 9.94. | Inspect `human/received.json`, the skeletal take verification and `human/shapes.json` together. |
| [First bind and playback](../../skills/animate-character-blender/examples/bridge/README.md) | All 15 steps passed. A separate bent-start test deliberately failed at 0.170 mm with four samples per frame and passed at 0.0454 mm or less with eight. The limit was 0.05 mm. | Check `bind/summary.json`, `paired/received4.json` and `paired/received8.json`. The first rejection is required. |
| Contact between keys | Four subdivisions missed a synthetic hand crossing. Seven, eight and ten detected it. A missed touch also triggered failure. | Run `blender -b --factory-startup --disable-autoexec --python-exit-code 17 -P skills/animate-character-blender/tests/test_surfaces.py`. |

The modeling self-test passed, as did 20 rig comparison cases, 55 action-author checks and 11 standalone modeling and animation test scripts. The FBX option checks used the Blender 5.3 add-on source. A separate [reference input test](../../skills/model-character-blender/tests/test_reference_inventory.py) checked exclusions by ID and by file content.

## Transfer to a new design

An independent trial used four generated views of an original adult mountain rescue ranger, a fresh copy of the draft skills and a new workspace. The trial reached a neutral model and a playable greeting. An independent action check found no seek or reset error at 25 samples. A custom camera adjustment and a preview script were needed. Their reusable parts now appear in the starter cameras and greeting helper.

The first sole test returned UNKNOWN because the clothing modifiers changed vertex IDs. The new evaluated group option measured 237 stationary samples with zero horizontal drift and about 1.51 mm of ground clearance. This only tests standing. The design still needed custom tailoring, the adjusted hairstyle had a gap at the nape, and one brow follower differed from its input by about 0.000099. The likeness remained approximate. The trial used fewer views than the standard 22-view modeling plan.

## Before treating a character as ready

- Judge the likeness from unseen views, check the head without projected color and review the silhouette, eyes, hands, scalp and garment seams at the intended camera distance.
- Recheck a full walking and prop sequence on the actual rig with its final weight paint. Watch for sliding, contact loss, material intersections and changes after switching actions.
- Reimport into the intended engine. Verify units, rest transforms, root motion, morph bindings, LODs, materials, hair, clothing and animation playback. This beta tested Blender reimport. The FBX exercise drops smoothing and thickness and sends facial weights separately. It does not establish Unreal Engine compatibility for a finished character.
- Keep the [Martim and Bento studies](README.md) separate from these measurements. Their custom builds informed the workflow. The numbers above come from the reusable exercises and the independent trial.
