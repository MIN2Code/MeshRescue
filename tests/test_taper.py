import unittest

import numpy as np

from geometry import scan
from taper import analyze

def spike(n=24, length=3.2, slope=.15, aspect=1.):
    z = np.linspace(0, length, 33)
    radius = .025 + z*slope
    theta = np.arange(n) * (2*np.pi/n)
    x = radius[:, None]*np.cos(theta)
    y = radius[:, None]*np.sin(theta)*aspect
    rings = np.stack((x, y, np.repeat(z[:, None], n, axis=1)), axis=2)
    triangles = []
    for a, b in zip(rings[:-1], rings[1:]):
        for i in range(n):
            triangles.extend([[a[i-1], a[i], b[i]], [a[i-1], b[i], b[i-1]]])
    for i in range(n):
        triangles.extend([[[0,0,0], rings[0,i], rings[0,i-1]],
                          [[0,0,length], rings[-1,i-1], rings[-1,i]]])
    return np.array(triangles)


class TaperTests(unittest.TestCase):
    def test_tip_is_selected_but_root_is_free(self):
        s = scan(spike())
        guard = analyze(s)
        self.assertEqual(guard.stats["tips"], 1)
        cap = guard.cap
        self.assertEqual(cap.shape, (len(s.v),))
        self.assertTrue((cap[s.v[:, 2] < .1] < .04).all())
        self.assertTrue(np.isinf(cap[s.v[:, 2] > 2.9]).all())

    def test_no_change_to_flat_blade_or_uniform_wire(self):
        for tri in (spike(slope=0.), spike(aspect=.07)):
            s = scan(tri)
            guard = analyze(s)
            self.assertEqual(guard.stats["tips"], 0)
            self.assertTrue(np.isinf(guard.cap).all())
            np.testing.assert_array_equal(guard.adjust(s.v), s.v)

    def test_a_plate_is_not_a_tip(self):
        v = np.array([[x,y,z] for x in (0,.2) for y in (0,25.) for z in (0,5.)])
        f = np.array([[0,1,2],[2,1,3],[4,6,5],[5,6,7],[0,4,1],[1,4,5],
                      [2,3,6],[6,3,7],[0,2,4],[4,2,6],[1,5,3],[3,5,7]])
        self.assertTrue(np.isinf(analyze(scan(v[f])).cap).all())

    def test_narrowing_is_resolved_by_shortening_existing_motion(self):
        s = scan(spike())
        guard = analyze(s)
        tip = guard._ends[0]
        u = s.v[:, :2]/np.maximum(1.e-10, np.linalg.norm(s.v[:, :2], axis=1)[:, None])
        v = s.v.copy()
        v[:, :2] += u * (.17*np.exp(-.5*((v[:, 2]-1.15)/.35)**2))[:, None]
        original = v.copy()
        adjusted = guard.adjust(v)
        np.testing.assert_array_equal(original, v)
        self.assertTrue((np.diff(tip.profile(original)) < 0).any())
        self.assertTrue((np.diff(tip.profile(adjusted)) > 0).all())
        self.assertGreater(np.linalg.norm(adjusted - s.v, axis=1).max(), .025)
        self.assertTrue((np.linalg.norm(adjusted - s.v, axis=1)
                         <= np.linalg.norm(original - s.v, axis=1) + 1.e-12).all())
        np.testing.assert_allclose(np.cross(adjusted - s.v, original - s.v), 0, atol=1.e-10)

    def test_tilted_and_reversed(self):
        m = [[.6, 0, .8], [0, 1, 0], [-.8, 0, .6]]
        tri = np.einsum('nij,jk->nik', spike(), m) + [18, 24, 2]
        for body in (tri, tri[:, ::-1]):
            s = scan(body)
            guard = analyze(s)
            self.assertEqual(guard.stats["tips"], 1)
            self.assertGreater((guard._ends[0].axis*np.array(m[2])).sum(), .97)
            np.testing.assert_array_equal(guard.adjust(s.v.copy()), s.v)


if __name__ == "__main__":
    unittest.main()
