# Motion verification

## Start with the loaded scene

Use the real subject's names. With a valid, actively playing action on Rig, this minimal spec checks a 48-frame in-place loop with an extra interpolation key. Adapt the numbers, and omit loop pairs for a one-shot.

```json
{
  "meshes": ["Shirt", "Hands"],
  "skin": {"Shirt": "Rig", "Hands": "Rig"},
  "actions": ["Walk"],
  "frames": [1, 8, 13, 25, 37, 44, 49],
  "probes": ["Shirt", "Hands"],
  "motion": "deform",
  "loops": [[1, 49]],
  "tolerance_m": 0.0001
}
```

```sh
blender --background --factory-startup --disable-autoexec --python-exit-code 17 WORK/animated.blend --python scripts/character_qa.py -- --mode animation --spec WORK/active.json --report WORK/active-report.json
```

This tests the currently assigned slots. Set `motion` to `world` only for intentionally rigid motion. The deform test removes the best rigid translation and rotation per mesh. Every named probe must move. Use `holds` for still intervals, `loops` only for intended returning world transforms, and `min_motion_m` for an explicit minimum excursion. A shape-key action needs an active binding on the mesh's Key data. A saved preview can be a hold even while the scene's full range contains motion.

## Action library

Check which action and slot each owner receives. In recent Blender releases a track may exist but have no bound slot. Use explicit action activation plus a fresh depsgraph evaluation. Disable unrelated tracks for an isolated clip test. For mixed actions, test each binding in isolation and in context. Keep the scene on disk untouched. Check the number of delivered actions after a save and reopen. Compare actual first and last evaluated vertices in world space. A seam of zero position error can still have a velocity hitch. Check the speed and direction on both sides of a looping boundary, including quaternion hemisphere continuity. Align expected displacement before testing root motion.

## Test an action library

Use the two scripts in the same directory. Use a fresh output path. Inventory a saved file and copy the **exact** action names and slot identifiers into the spec. An object slot usually begins with OB, a shape-key slot with KE.

```sh
blender --background --factory-startup --disable-autoexec --python-exit-code 17 WORK/actions.blend --python scripts/check_clips.py -- --inventory --report WORK/slots.json
blender --background --factory-startup --disable-autoexec --python-exit-code 17 WORK/actions.blend --python scripts/check_clips.py -- --spec WORK/library.json --report WORK/library-report.json
```

For example, a 24-frame loop with the repeating key at 25 has this library spec.

```json
{
  "default_frame": 1,
  "saved_preview": null,
  "tolerance_m": 0.00002,
  "clips": [{
    "name": "Step and smile",
    "range": [1,25], "loop": true,
    "frames": [1,6,12,18,24,25],
    "bindings": [
      {"object":"Rig","action":"Step","slot":"OBRig","probes":["Body"]},
      {"shape_keys":"Head","action":"Smile","slot":"KEKey","probes":["Head"]}
    ]
  }]
}
```

This checker requires unused library slots, one target per binding and explicit keys at both endpoints on each tested channel. Preserve library actions with a fake user or asset flag. Keep an independent preview action active in the review file. Bind a deforming mesh via `probes` and a moving rigid object via `props`. Each binding must affect its own listed targets. For a face-only action, keep just the second binding. The checker temporarily silences unrelated actions, tests loop position and rewind, seeks in shuffled order and restores the saved pose. It reports the seam speed and last displayed step. Use `velocity_tolerance_m_per_frame` and `max_wrap_step_m` on each relevant clip to enforce those limits. A one-shot uses `"loop": false` and includes its last played key.

If a tool must remain fixed in world space while the hand moves, add `"stationary_prop": true` on the object's binding. Its `props` must contain just that object. This requires constant key values, no curve modifiers, linear or constant interpolation and no measured motion above `tolerance_m`. The clip must still include a deforming mesh binding. Use this only when the setup specifies a stationary tool and check the moving fingers against the grip separately.

When a held object appears only in one shot, set `"setup_frame": 150` at clip level to an actual frame in the **saved edit** where that object is visible. The checker seeks there first, silences the edit and activates the specified source actions in their own time. It restores the opening frame and camera on exit. Test a frame on which the object is hidden as a negative control. This option cannot override hidden layers or supply a missing prop. Verify visibility across the actual shot cuts separately.

The **library** range includes the duplicate. The separate [contact checker](contacts.md) expects the **playback** range without the duplicate. A walk with a 24-frame cycle is 1–25 in the library spec and 1–24 in the contact spec. Never reduce the contact band after a failure without retaining the original results and a physical reason for the alternate interpretation.

## Reversible playback

Keep a table of shots with a source action, source range, camera and destination range. Build a separate review track on each owner. Match channel names and explicit action slots. Retain fractional contact keys when concatenating motion. Cut directly across camera changes. Key viewport and render visibility for each prop and add a reset at its exit. Reopen the file with script execution disabled and seek forward **and backward** across each boundary. Compare world matrices, eye and mouth shapes, prop state and the active camera against the independent sources. Keep the presentation edit out of the exported clip library.

For walking transitions, decide whether the root carries travel or stays in place before comparing endpoints. Compare both joint positions and their approach and departure velocities in a common world frame. Keep the end pose of a one-shot even if it coincides with the following loop. Test the outside foot and inside swinging hand through every direction change. A perfect pair of endpoint poses can still hide collisions halfway through a turn.

## Contact and deformation

The practical tolerance depends on scale and framing. Document units and thresholds. Keep measurements for feet and held objects separate.

- Compute ground clearance from the evaluated shoe sole or toe patch. A convenient ankle joint can be several centimetres above the tread. Report the worst signed distance and frame within each support interval. Sample the contact phase, double support and toe roll. Check both the lower foot and each foot that is meant to stay planted.
- In an in-place clip with speed v, add the travel vector v times elapsed seconds to the planted patch before judging horizontal slide. Change the active patch at heel-toe transfer. For running, preserve real flight. Do not force every sole to the floor or force all airborne movement onto a planned minimum. Smooth corrections between support phases and rerun all contacts.
- For tools, measure error at the intended grip point in the tool's local frame. Follow the actual hand and tool transforms, including any axis conversion and object scale. Intersections can persist despite a perfect wrist target. Check the swept handle against the subdivided palm, fingertips and thumb, then offset it deliberately to confirm the detector sees the fault. Inspect finger closure, elbows, palm penetration, occlusion, sheath, purse and wide skirt through the entire trajectory. Include negative controls to prove a collision detector catches intentional intersections.
- Recheck each driven secondary surface after save and reopen. A newly constructed geometry-node tree can remove the group referenced by earlier modifiers. Verify every follower still has a group, drivers resolve, and the evaluated beard and lash roots move with their correct skin regions. Corrective shapes should activate under the intended combination and return to zero.
- Keep gallery lighting and contact shadows consistent across a comparison. Include shoulders, waist and floor in the body proof. Render the mouth from a front and three-quarter camera. Label pose studies honestly if timing, grips, foot slide or collision work remains.

Keep native files when an interchange format drops materials, curves, constraints, driven morphs or animated props. Reimport into an empty setup and check axis, scale, duration, root convention, skeleton, action bindings, first/last contacts and silhouette. Engine verification requires an engine run.

## What to preserve across a game export

**Declare the turning point.** A root joint, the armature origin and the ground point under the resting pelvis can all have different coordinates. Specify which point the plan moves. Derive it from the bind pose before reading a clip. For a world-space rest point `p` and a root transform `B` in bind space, use `q = inverse(B) @ p` with homogeneous point coordinates. At sample `t` compare `root_world(t) @ q` with the expected path. Include object transforms, axis conversion and scene unit scale exactly once. Verify the start offset separately. A pure turn can move the root joint several millimetres while leaving the specified point stationary. Report both. Reject a test that picks whichever point has the lowest error after seeing the result.

**Keep small channels.** Save local translations even on non-root joints. A constant correction to finger length or grip can be smaller than one tenth of a millimetre. Recover the target local matrix from the child and parent world matrices at each key. Compare with bind-relative local movement after undoing axis conversions. In a test copy, drop a constant correction or shift a keyed finger by one sample and verify that the check notices both. An aggregate joint error or root-only check can hide these losses.

**Compare topology like for like.** Quads can choose different tessellation diagonals after a bend. Compare native ordered polygon corners, edges, vertex correspondence and attributes on matching surfaces at a common stage of evaluation. For collision tests use the actual posed triangles. If the triangulation is a delivery requirement, preserve it explicitly and test the exported mesh separately. Reject altered winding, reassigned corners and lost faces.
