# Inspect mesh winding before handoff

Use `inspect_orientation.py` in a fresh stock Blender 5.3 process. It evaluates named mesh objects in the active view layer at the saved time or optional integer `--frame`. It never edits faces, applies modifiers, renders or saves the blend. Use distinct input and output paths.

```sh
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 WORK/model.blend --python scripts/inspect_orientation.py -- --spec WORK/intent.json --report WORK/orientation.json
```

```json
{
  "objects": {
    "Teeth": {"expect": "closed", "count": 14, "separate": true},
    "Tongue": "closed",
    "Iris": {"expect": "open", "front": [0, 1, 0]},
    "Liner": "cavity",
    "Vessel": {"expect": "closed", "count": 2, "by_face": {"6": "cavity"}},
    "Reflected part": {"expect": "closed", "basis": "mesh"},
    "Unclassified": "auto"
  }
}
```

Replace the names and expectations with the model's own construction. The example's front axis is only an assumption. Start with `"auto"` or `{}` for uncertain pieces. Inspect the reported components before declaring their intent.

- `closed` requests a closed outward surface. `cavity` requests a closed inward surface, even for a separately modeled liner. `open` requires boundary edges. To check which side of a curved sheet faces forward, supply a world-space `front` vector. The area-weighted mean normal must point into that hemisphere. Without a front, only sheet topology and internal consistency are checked.
- Components connect through shared edges. Each part's `face` is its lowest evaluated polygon index. `by_face` overrides intent for the component containing a chosen zero-based evaluated face. Verify selectors again after topology or modifier changes. `count` checks the number of components. `separate: true` rejects detected triangle crossings between components of the same object.
- `world` is the default basis. A reflected object can have inward world winding and outward evaluated mesh winding. Both signs and the matrix determinant are reported. Use `"basis":"mesh"` only for an intentional reflection. A reversed surface can look correct with two-sided materials. Inspect exports and any applied transforms separately.

Read the exit code and fresh report. `FAIL` denotes a measured defect or expectation mismatch. `UNKNOWN` includes missing meshes, ambiguous selectors and unspecified intent on an open, nested or inward shell. Both exit nonzero with the command above. `PASS` covers only the requested checks. Inspect `parts`, `examples`, `locations_m`, `bounds_m` and `contacts`. Locations mark representative edge midpoints, vertices or face centers in world metres. Boundary counts are separate from branching edges with more than two incident faces.

Only coherent, closed components without detected topology faults or self-crossings receive `signed_volume_m3`. Volume is measured per shell. `nested_in` lists enclosing components by seed face within the same object. Open sheets get no volume and are never flipped. The optional top-level `area_epsilon_m2` sets the minimum accepted triangle area, default 1e-16.

Blender's viewport triangulation and BVH provide a numerical screen. A second triangle test excludes mere edge and point contact. Very small, tangent or coincident overlaps can escape detection. Separate objects, rendered displacement, custom shading normals, face appearance and collision clearance require their own checks.
