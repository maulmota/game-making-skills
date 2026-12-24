"""Unit tests for portable_core. No Blender needed: python -I -B tests/test_core.py"""
from collections import namedtuple
import copy
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

import portable_core as core  # noqa: E402

# Unit cube: 8 vertices, 6 quads, 12 edges.
CUBE_V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
CUBE_F = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


def faces_to_arrays(faces):
    corners = np.array([i for f in faces for i in f], np.int32)
    sizes = np.array([len(f) for f in faces], np.int32)
    edges = sorted({tuple(sorted((f[i], f[(i + 1) % len(f)]))) for f in faces for i in range(len(f))})
    return corners, sizes, np.array(edges, np.int32)


def cube_record(scale=0.5):
    corners, sizes, edges = faces_to_arrays(CUBE_F)
    co = CUBE_V * scale
    uv = np.stack([co[corners, 0], co[corners, 1]], axis=1)
    v = np.repeat(np.arange(8), 2)
    b = np.tile([0, 1], 8)
    w = np.tile([0.25, 0.75], 8)
    key = np.zeros((8, 3))
    key[6:] = [0.0, 0.0, 0.01]
    probe = co.copy()
    probe[4:, 0] += 0.02
    return dict(co=co, corners=corners, face_sizes=sizes, edges=edges, material=np.zeros(6, np.int32),
                uv_names=["UVMap"], uv=[uv], w_vertex=v, w_bone=b, w_value=w, key_names=["Lift"], keys=[key],
                probes=dict(neutral=co.copy(), bones=probe))


def joints():
    return {"Root": dict(parent=None, head=[0, 0, 0], axes=np.eye(3).tolist()),
            "Tip": dict(parent="Root", head=[0, 0, 0.5], axes=np.eye(3).tolist())}


class Digests(unittest.TestCase):
    def test_seal_round_trip_and_tamper(self):
        m = core.seal(dict(format=core.FORMAT, value=[1, 2.5, "é"]))
        self.assertEqual(core.unseal(m)["value"], [1, 2.5, "é"])
        bad = copy.deepcopy(m)
        bad["value"][0] = 9
        with self.assertRaises(core.PortableError):
            core.unseal(bad)

    def test_wrong_format_rejected(self):
        with self.assertRaises(core.PortableError):
            core.unseal(core.seal(dict(format="other/1")))

    def test_digest_is_order_independent(self):
        self.assertEqual(core.digest({"a": 1, "b": 2}), core.digest({"b": 2, "a": 1}))

    def test_non_finite_rejected(self):
        with self.assertRaises(ValueError):
            core.digest({"x": float("inf")})


class Topology(unittest.TestCase):
    def test_closed_cube(self):
        c, s, e = faces_to_arrays(CUBE_F)
        t = core.topology_stats(s, c, e, 8)
        self.assertEqual((t["vertices"], t["edges"], t["faces"], t["corners"], t["quads"]), (8, 12, 6, 24, 6))
        self.assertEqual((t["boundary_edges"], t["nonmanifold_edges"], t["loose_edges"], t["loose_vertices"]),
                         (0, 0, 0, 0))

    def test_open_sheet_loose_edge_and_vertex(self):
        c, s, e = faces_to_arrays(CUBE_F[:1])
        e = np.vstack([e, [[4, 5]]])
        t = core.topology_stats(s, c, e, 7)
        self.assertEqual(t["boundary_edges"], 4)
        self.assertEqual(t["loose_edges"], 1)
        self.assertEqual(t["loose_vertices"], 3)

    def test_ngon_and_triangle(self):
        c, s, e = faces_to_arrays([[0, 1, 2, 3, 4], [0, 4, 5]])
        t = core.topology_stats(s, c, e, 6)
        self.assertEqual((t["ngons"], t["triangles"], t["boundary_edges"]), (1, 1, 6))

    def test_nonmanifold(self):
        c, s, e = faces_to_arrays([[0, 1, 2], [0, 1, 3], [0, 1, 4]])
        self.assertEqual(core.topology_stats(s, c, e, 5)["nonmanifold_edges"], 1)

    def test_edge_keys_ignore_order_and_direction(self):
        a = core.edge_keys([[2, 1], [0, 3], [1, 2]])
        b = core.edge_keys([[3, 0], [1, 2]])
        self.assertTrue(np.array_equal(a, b))


class Weights(unittest.TestCase):
    def test_sorted_and_zero_dropped(self):
        v, b, w = core.weight_table([2, 0, 0, 1], [0, 1, 0, 3], [0.5, 0.4, 0.6, 0.0])
        self.assertEqual(v.tolist(), [0, 0, 2])
        self.assertEqual(b.tolist(), [0, 1, 0])

    def test_duplicates_rejected(self):
        with self.assertRaises(core.PortableError):
            core.weight_table([0, 0], [1, 1], [0.5, 0.5])

    def test_stats(self):
        s = core.weight_stats(4, [0, 0, 1, 2], [0.5, 0.5, 0.7, 1.0])
        self.assertEqual((s["weighted_vertices"], s["unweighted_vertices"], s["max_influences"],
                          s["unnormalized_vertices"]), (3, 1, 2, 1))
        self.assertEqual(s["influence_histogram"], {"0": 1, "1": 2, "2": 1})


class Comparisons(unittest.TestCase):
    def test_identical_mesh_passes(self):
        r = cube_record()
        a = cube_record()
        a["neutral"] = a["co"].copy()
        m, f = core.compare_mesh("Cube", r, a)
        self.assertEqual(f, [])
        self.assertEqual(m["position_mm"], 0.0)
        self.assertEqual(m["bounds_mm"], [[0.0, 0.0, 0.0], [500.0, 500.0, 500.0]])

    def test_within_tolerance(self):
        r, a = cube_record(), cube_record()
        a["co"] = a["co"] + 0.004e-3
        self.assertEqual(core.compare_mesh("Cube", r, a)[1], [])

    def test_each_mutation_detected(self):
        r = cube_record()
        a = cube_record()
        a["neutral"] = a["co"].copy()
        for kind in core.MESH_TAMPERS:
            bad = core.mutate(a, kind)
            self.assertIsNotNone(bad, kind)
            self.assertTrue(core.compare_mesh("Cube", r, bad)[1], kind)
        self.assertEqual(core.compare_mesh("Cube", r, a)[1], [], "mutate must not touch the original")

    def test_shape_mismatch_fails_without_crash(self):
        r, a = cube_record(), cube_record()
        a["co"] = a["co"][:-1]
        a["keys"] = [a["keys"][0][:-1]]
        m, f = core.compare_mesh("Cube", r, a)
        self.assertTrue(any("vertex count" in x for x in f))
        self.assertEqual(m["position_mm"], float("inf"))

    def test_morph_and_uv_names(self):
        r, a = cube_record(), cube_record()
        a["key_names"] = ["Other"]
        a["uv_names"] = ["Second"]
        f = core.compare_mesh("Cube", r, a)[1]
        self.assertTrue(any("morph names" in x for x in f))
        self.assertTrue(any("UV layer names" in x for x in f))

    def test_reordered_faces_fail(self):
        r, a = cube_record(), cube_record()
        c, s, _ = faces_to_arrays(CUBE_F[1:] + CUBE_F[:1])
        a["corners"], a["face_sizes"] = c, s
        self.assertTrue(any("corner" in x for x in core.compare_mesh("Cube", r, a)[1]))

    def test_joints(self):
        m, f = core.compare_joints(joints(), joints())
        self.assertEqual((f, m["head_mm"]), ([], 0.0))
        bad = joints()
        bad["Tip"]["head"] = [0, 0, 0.5 + 0.02e-3]
        self.assertTrue(core.compare_joints(joints(), bad)[1])
        bad = joints()
        del bad["Tip"]
        self.assertTrue(core.compare_joints(joints(), bad)[1])


class Orientation(unittest.TestCase):
    @staticmethod
    def compare(angle, length=15.):
        source, actual = joints(), joints()
        source["Tip"]["length_mm"] = length
        c, s = np.cos(angle), np.sin(angle)
        actual["Tip"]["axes"] = [[c,0,s], [0,1,0], [-s,0,c]]  # pure roll, no Y-axis change
        return core.compare_joints(source, actual)

    def test_subthreshold_roll_and_projection(self):
        metrics, errors = self.compare(8e-6)
        self.assertEqual(errors, [])
        self.assertAlmostEqual(metrics["angle_rad"], 8e-6, places=12)
        self.assertAlmostEqual(metrics["projected_mm"], .00012, places=12)

    def test_small_physical_error_does_not_excuse_wrong_axis(self):
        metrics, errors = self.compare(1.0001e-5)
        self.assertTrue(any("axes" in x for x in errors))
        self.assertLess(metrics["projected_mm"], .001)

    def test_projection_does_not_waive_linear_tolerance(self):
        metrics, errors = self.compare(9e-6, 2000.)
        self.assertLess(metrics["axis"], 1e-5)
        self.assertTrue(any("projected" in x for x in errors))

    def test_reflection_and_shear_cannot_match_themselves(self):
        for matrix in (np.diag([-1,1,1]), [[1,.001,0],[0,1,0],[0,0,1]]):
            invalid = joints()
            invalid["Root"]["axes"] = matrix
            errors = core.compare_joints(invalid, invalid)[1]
            self.assertTrue(any("improper" in x for x in errors))

    def test_column_major_world_units_and_normalization(self):
        m = np.array([[2,0,0,10],[0,0,2,30],[0,-2,0,-20],[0,0,0,1]], float)
        frame = core.bind_joint("Base", m.T.ravel(), .01)
        np.testing.assert_allclose(frame["head"], [.1,.2,.3])
        np.testing.assert_allclose(frame["axes"], np.eye(3))
        self.assertEqual(frame["parent"], "Base")
        m[:,0] = 0
        with self.assertRaises(core.PortableError):
            core.bind_joint("Base", m.T.ravel(), .01)


class Battery(unittest.TestCase):
    def test_all_detected(self):
        r = {"Cube": cube_record()}
        a = {"Cube": dict(cube_record(), neutral=cube_record()["co"])}
        payload = b"Kaydara FBX Binary  \x00" + bytes(64)
        sealed = core.seal(dict(format=core.FORMAT, x=1))
        out = core.tamper_battery(r, a, joints(), joints(), payload, core.bytes_sha256(payload), sealed)
        self.assertEqual(set(out.values()), {"detected"}, out)
        self.assertEqual(len(out), len(core.MESH_TAMPERS) + 3 + 2)

    def test_not_applicable_without_keys(self):
        rec = cube_record()
        rec.update(key_names=[], keys=[])
        out = core.tamper_battery({"C": rec}, {"C": copy.deepcopy(rec)}, joints(), joints(), b"", "")
        self.assertEqual(out["morph"], "not applicable")
        self.assertEqual(out["neutral"], "not applicable")
        self.assertNotIn("fbx_byte", out)


class Privacy(unittest.TestCase):
    def test_absolute_paths(self):
        found = core.absolute_paths(["/foobar.fbx", "C:\\x\\a.blend", "D:/y", "\\\\server\\share", "~/z",
                                     "/home/u/x", "Lcl Translation", "Hand.L", "a/b"])
        self.assertEqual(found, sorted(["C:\\x\\a.blend", "D:/y", "\\\\server\\share", "~/z", "/home/u/x"]))

    def test_private_hits(self):
        hits = core.private_hits(["abc F:/Work/Thing/x", "fine"], ["f:\\work\\thing", ""])
        self.assertEqual(hits, ["abc F:/Work/Thing/x"])

    def test_collect_strings_from_records(self):
        Elem = namedtuple("FBXElem", ("id", "props", "props_type", "elems"))
        leaf = Elem(b"P", [b"ApplicationNativeFile", b"KString", b"", b"", "C:/x.blend"], b"SSSSS", [])
        root = Elem(b"", [], b"", [Elem(b"SceneInfo", [b"GlobalInfo\x00\x01SceneInfo"], b"S", [leaf])])
        strings = core.collect_strings(root)
        self.assertIn("C:/x.blend", strings)
        self.assertEqual(core.absolute_paths(strings), ["C:/x.blend"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
