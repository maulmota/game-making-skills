"""Regression tests for shared UV edges. Run with python tests/test_uv_edge_ties.py."""
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import uvproject_core as core

Q = np.array([[0, 1, 2], [0, 2, 3]])
UV = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])[Q]
# Two subdivided face triangles in Blender. Both sides of their common
# mesh edge have float32 endpoint UVs that differ by one representable step.
PAIR = np.array([[[.5900978446006775, .4823504686355591],
                  [.6030041575431824, .48555585741996765],
                  [.5920156836509705, .4897799491882324]],
                 [[.5810627937316895, .49392279982566833],
                  [.5900979042053223, .48235049843788147],
                  [.5920156836509705, .48977991938591003]]])
IDS = np.array([[1727, 14189, 5810], [14481, 1727, 5810]])


class EdgeTests(unittest.TestCase):
    def test_shared_and_reversed(self):
        for order in ([0, 1, 2], [2, 1, 0], [1, 2, 0]):
            uv, q = UV.copy(), Q.copy()
            uv[1], q[1] = uv[1, order], q[1, order]
            owner, bary, n = core.rasterize_uv(uv, 16)
            self.assertEqual(n, 0)
            self.assertTrue((owner >= 0).all())
            self.assertTrue((np.fliplr(owner).diagonal() == 0).all())
            np.testing.assert_allclose(bary.sum(2), 1.)
            self.assertEqual(core._rasterize_uv(uv, 16, q)[2:], (0, 16))

    def test_one_step_subdivision(self):
        owner, bary, n = core.rasterize_uv(PAIR, 768)
        self.assertEqual(n, 1)  # no mesh IDs to support a rounding decision
        chosen, bc, n, ties = core._rasterize_uv(PAIR, 768, IDS)
        self.assertEqual((n, ties, chosen[392, 454]), (0, 1, 0))
        np.testing.assert_array_equal(chosen, owner)
        np.testing.assert_array_equal(bc, bary)
        moved = PAIR.copy()
        moved[1, 1, 0] = np.nextafter(np.float32(moved[1, 1, 0]), np.float32(1))
        self.assertEqual(core._rasterize_uv(moved, 768, IDS)[2:], (1, 0))

    def test_disconnected(self):
        q = Q.copy()
        q[1] += 4
        self.assertEqual(core._rasterize_uv(UV, 16, q)[2:], (16, 0))

    def test_stacked_and_mirrored(self):
        for second in (UV[0], UV[0, ::-1]):
            uv = np.stack([UV[0], second])
            self.assertEqual(core.rasterize_uv(uv, 16)[2], 136)
            self.assertEqual(core._rasterize_uv(uv, 16, Q)[2:], (136, 0))

    def test_folded(self):
        uv = UV.copy()
        uv[1, 2] = [.75, .25]  # same diagonal, both interiors below it
        claims = core.rasterize_uv(uv[1:], 16)[0] >= 0
        self.assertGreater(int(claims.sum()), 16)
        self.assertEqual(core._rasterize_uv(uv, 16, Q)[2:], (int(claims.sum()), 0))

    def test_cross_chunk_and_third_claim(self):
        original = core._bbox_pairs
        for limit in (1, 512, 100000):
            def split(xy, width, height):
                return original(xy, width, height, max_pairs=limit)
            with mock.patch.object(core, "_bbox_pairs", split):
                self.assertEqual(core._rasterize_uv(UV, 16, Q)[2:], (0, 16))
                ids = [0, 1, 0]
                result = core._rasterize_uv(UV[ids], 16, Q[ids])
                self.assertEqual(result[2:], (136, 0))
                np.testing.assert_array_equal(result[0], core.rasterize_uv(UV, 16)[0])


if __name__ == "__main__":
    unittest.main()
