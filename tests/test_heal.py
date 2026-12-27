import unittest
import json
import numpy as np

import heal


class HealTest(unittest.TestCase):
    def setUp(self):
        self.v = np.array([[0., 0., 0.], [.08, 0, 0], [0, .1, 0], [0, 0, 1.]])
        self.f = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int32)

    def test_preserve_closed_mesh(self):
        v, f, info = heal.clean(self.v, self.f)
        np.testing.assert_array_equal(v, self.v)
        np.testing.assert_array_equal(f, self.f)
        self.assertEqual(info['reason'], 'no_repair_needed')

    def test_close_tiny_gap_and_preserve_original_faces(self):
        v, f, info = heal.clean(self.v, self.f[1:])
        self.assertTrue(info['applied'])
        self.assertEqual(info['added_faces'], 1)
        self.assertEqual(info['open_edges_after'], 0)
        self.assertEqual(info['self_intersections_after'], 0)
        np.testing.assert_array_equal(v[f[:3]], self.v[self.f[1:]])
        json.dumps(info, allow_nan=False)

    def test_refuse_large_boundary(self):
        v, f, info = heal.clean(self.v * 10, self.f[1:])
        self.assertFalse(info['applied'])
        self.assertEqual(info['reason'], 'large_or_ambiguous_open_boundary')
        np.testing.assert_array_equal(f, self.f[1:])

    def test_protected_hole_rim_is_not_capped(self):
        _, f, info = heal.clean(self.v, self.f[1:], protect=[0])
        self.assertEqual(info['reason'], 'protected_face')
        np.testing.assert_array_equal(f, self.f[1:])

    def test_degenerate_faces_mapping_and_protection(self):
        raw = np.vstack([self.f[:2], [1, 1, 1], self.f[2:]])
        v, f, info = heal.clean(self.v, raw)
        self.assertEqual(info['removed_indices'], [2])
        np.testing.assert_array_equal(f, self.f)
        _, f, info = heal.clean(self.v, raw, protect=[2])
        self.assertEqual(info['reason'], 'protected_face')
        np.testing.assert_array_equal(f, raw)

    def test_bad_mask_raises(self):
        with self.assertRaisesRegex(ValueError, 'per input face'):
            heal.clean(self.v, self.f, si_mask=[False, False])


if __name__ == '__main__':
    unittest.main()
