# Give an unrigged mesh its first skeleton

Use Blender 5.3 and an artist-authored joint and weight file. The script creates one neutral deform rig for any number of separate meshes. You choose the joint positions, axes, topology and influences. The script does no anatomical inference or automatic weighting.

## Working example

Start from the modeling skill root. Use a fresh output directory. The first command builds an original tube with a loose sleeve from eight-sided loops, a shape key, an unrelated vertex group and three existing modifiers. The next two commands bind and independently reopen the result.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P examples/first_bind_example.py -- sample
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 sample/plain.blend -P scripts/first_bind.py -- --spec sample/joints.json --out sample/rig.blend --report sample/apply.json
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 sample/rig.blend -P scripts/first_bind.py -- --spec sample/joints.json --verify --report sample/check.json --source sample/plain.blend
```

Open `sample/rig.blend`. In Pose Mode, rotate Bridge about its local Z axis by about 25 degrees. The sleeve should bend with the tube. Inspect both sides of the crease. Clear the rotation before using the file as a neutral baseline.

## Plan the first deformation

Place the pelvis and spine in the dressed silhouette. Locate shoulder, elbow, wrist, hip, knee and ankle centres in more than one view. Test the hinge direction on a throwaway pose. On a straight limb give the solver an explicit bend direction. Record the coarse joints before fitting shorter finger and toe segments. Set the head and eye pivots in three dimensions.

For an original mesh, start with rigid weights away from each joint and blend the supporting rings through the fold. The tube example shows how to author those rows from a loop layout. At the shoulder, thigh and thumb base, inspect each side and paint the distribution to keep the volume through a bend. Check detached pieces and under-sleeve vertices independently. Never copy weights by vertex number after changing the index order.

For a licensed donor with identical topology, verify the original vertex mapping, order, parentage, axes, units and bind pose. Reposition the joints with any proportion change. Retain a full-precision copy of the weights before pruning for an influence limit. Inspect the largest discarded weights on the actual mesh. A body, a close-fitting shirt and a loose cape can need different approaches.

## Adapt the example

Start with a saved file in Object Mode and no armature in its active scene. Use local single-user meshes with invertible transforms and no Armature modifiers. Keep the names of all proposed bones free of existing vertex-group names on each target. Leave the source intact and use new paths for the output and reports.

Edit a copy of `sample/joints.json` or generate it alongside the mesh as in [the example generator](../examples/first_bind_example.py).

- Set `format` to `first-bind/1`, `rig` to a free object name and `max_influences` to a positive integer.
- Each entry in `bones` needs a unique `name`, direct `parent` name or `null`, XYZ triples for `head` and `tail`, a `roll` in radians and booleans `deform` and `connected`. A connected child's head must coincide with its parent's tail. Connectivity is independent of parentage. Roll turns the local axes around the bone's head-to-tail direction.
- Enter joint coordinates in **world metres**. To read a point on a mesh, multiply its local position by the object's world matrix, then multiply by the scene's unit scale. The example uses 0.01 metre per Blender unit, so a height of 30 scene units becomes 0.30 in the file. The armature sits at world identity.
- Each `meshes` property name is a mesh **object** name. Its array must have one row per stored vertex in index order, before any modifier runs. A row maps deforming bone names to strictly positive finite weights summing to one within 0.000001. Omit zero entries. Rows cannot exceed the influence limit. The script rejects incomplete or invalid data without guessing missing values.

For the first bend the example assigns identical weights to all eight vertices on each loop. It repeats the same pattern on the matching sleeve loops. The next bend transfers from Bridge to End.

| Height in metres | Base | Bridge |
|---|---:|---:|
| 0.20 | 1 | 0 |
| 0.26 | 0.85 | 0.15 |
| 0.30 | 0.50 | 0.50 |
| 0.34 | 0.15 | 0.85 |
| 0.42 | 0 | 1 |

On a character, place each hinge at the intended pivot. Keep loops on both sides of a bending joint. Choose the transition width for the actual tissue and garment. Inspect compression and extension and adjust the rows before binding again from the original mesh.

## Check the result

Require exit code zero and `status` equal to `pass` in both reports. Compare their spec, source and output SHA-256 values to confirm the same inputs and result. A reported bind failure exits with code 4. A syntax or file error may stop before a report is created.

The new rig uses quaternion rotation channels. The Armature modifier is first, uses linear vertex-group deformation and leaves object parenting intact. Existing groups keep their weights and existing modifiers keep their relative order. Verification reads the reopened rig, then opens the original without saving either. It checks scene units, bone names, parents, flags, rest positions and axes, neutral channels, group membership and weights. It compares stored coordinates, indexed topology, object placement, shape geometry and key settings, unrelated group weights, modifier order and visible writable scalar settings against the original.

This is a structural check. It does not compare every modifier reference, node graph, driver, material or UV layer. Perform a pose review before starting animation. A clean bind alone cannot establish range of motion, clothing clearance or export behavior.

For an optional regression run, use a fresh directory and no input scene. The test generates the example, reopens the bound copy, compares one posed bend with linear skinning and exercises deliberately invalid inputs and changes.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 -P tests/test_first_bind.py -- smoke
```
