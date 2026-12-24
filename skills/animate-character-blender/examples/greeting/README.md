# A playable greeting in Blender

Try this with both Blender skills installed side by side. Open the final `play.blend` in Blender 5.3 and press Space. The actor looks aside, blinks, turns, smiles and settles over 60 frames at 24 fps. This is a blocking exercise. [The recipe](character.json) centers the armature object between the wrists for FBX precision. The root bone stays at ground level. The original model stays neutral. The saved copy contains both an unassigned action called Greeting and a paired, active duplicate called Preview_Greeting.

## One command

From this directory, with Python 3.10 or later, give a new output directory and the path to Blender.

```sh
python run_greeting.py --blender PATH/TO/blender NEW_WORK
```

The runner saves NEW_WORK/play.blend, the untouched NEW_WORK/study/actor.blend, the action library, reports and logs. Add `--exchange` on a fresh run for the neutral FBX, sampled body take, facial weights and receiving mesh test. It requires more time and about 260 MB of temporary space just for the vertex cache. Each stage launches a fresh process and checks for 2000 MiB of available memory where supported. Require summary.json for a completed run.

The FBX test deliberately drops smoothing and thickness and compares all exported cage vertices. The contact check uses the viewport surface. On Blender 5.3 the default floor origin failed six short finger axes on import. The supplied wrist origin recipe passed the same stock test with unchanged tolerances. Recheck custom proportions and target-engine import individually.

## Manual steps

Run these commands **from this directory** in a shell with Blender on its path. Use a new study directory each time. If any command fails, stop and examine its output. In PowerShell check `$LASTEXITCODE` after each one.

```sh
blender -b --factory-startup --disable-autoexec --python-exit-code 17 -P ../../../model-character-blender/scripts/human_starter.py -- study --spec character.json
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/actor.blend -P ../../../model-character-blender/scripts/rig_handoff.py -- --capture Actor --primary Face --require-neutral --report study/bind.json
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/actor.blend -P ../../scripts/author_actions.py -- --spec action.json --out study/library.blend --report study/author.json
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/library.blend -P ../../scripts/author_actions.py -- --verify --source study/actor.blend --spec action.json --report study/verify.json
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/library.blend -P ../bridge/make_playable.py -- --action Greeting --copy-as Preview_Greeting --rig Actor --rig-slot OBActor --keys Face --keys-slot KEFace --range 1 60 --out study/play.blend
```

## Verify the saved file

```sh
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/play.blend -P ../../scripts/character_qa.py -- --mode animation --spec active.json --report study/active.json
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/play.blend -P ../../scripts/check_clips.py -- --spec library.json --report study/library.json
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/play.blend -P ../../../model-character-blender/scripts/rig_handoff.py -- --check study/bind.json --report study/motion-bind.json
```

Require two active slots, a passing library clip and an unchanged bind. Scrub to 10 for the blink, 17 for the first turn, 32 for the smile, then back to 1. Look at the lids from the front and each profile. Watch the brows and eye direction. A changing vertex can still move poorly.

For your own rig, adapt [action.json](action.json), [active.json](active.json) and [library.json](library.json) to the inventory, measurements, motion and frame rate. This example uses the default crop hairstyle and height. Remove Crown from the checks for a bald starter and adapt the height bounds for a different body. Allow a new output path on each iteration. For an export test with a known failure and recovery use the [bridge exercise](../bridge/README.md).

## Check stationary feet

```sh
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/play.blend -P ../../scripts/check_contacts.py -- --spec contacts.json --subdivisions 4 --report study/feet.json --trace study/feet.csv
```

The default shoes belong to Workwear. Subdivision and thickness change its topology. [The plan](contacts.json) follows points selected by foot and toe groups on the evaluated viewport surface. Inspect the tracking band and both feet in the trace. This is a stationary greeting. Make a new contact plan with timed support, toe release and actual root travel for locomotion.
