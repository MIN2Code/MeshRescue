import unittest
from types import SimpleNamespace

import numpy as np

from geometry import length
from join_guard import analyze


def mesh(v, f):
    p = v[f]
    area = length(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]))/2
    return SimpleNamespace(v=v, f=f, area=area)


def keyed(height=3., close=True, skew=False):
    base = [[0, 0, 0], [18, 0, 0], [18, 16, 0], [0, 16, 0]]
    rim = [[6, 6, 0], [9, 6, 0], [9, 8, 0], [6, 8, 0]]
    tip = [[x, y, height] for x, y, _ in rim]
    if skew:
        tip[1][0] += 4.
    f = []
    for offset in (0, 4):
        for i in range(4):
            j = (i + 1) % 4
            f.extend([[offset+i, offset+j, offset+j+4], [offset+i, offset+j+4, offset+i+4]])
    if close:
        f.extend([[8, 9, 10], [8, 10, 11]])
    return mesh(np.array(base+rim+tip, dtype=float), np.array(f, np.int32))


class TestJoinGuard(unittest.TestCase):
    def test_peg_and_recess_rotated_under_reindexing(self):
        for height in (3., -4.):
            obj = keyed(height=height)
            v = np.roll(obj.v, 1, axis=1) + np.array([10., -125., 9.])
            order = np.random.default_rng(25).permutation(len(v))
            s = mesh(v[order], np.argsort(order)[obj.f[::-1]])
            state = analyze(s)
            self.assertEqual(state.stats['rectangular_keys'], 1)
            self.assertTrue((state.cap == 0).all())

    def test_opening_and_surface_details_not_pegs(self):
        for part in [keyed(close=False), keyed(height=.2), keyed(skew=True)]:
            state = analyze(part)
            self.assertEqual(state.stats['rectangular_keys'], 0)
            self.assertTrue(np.isinf(state.cap).all())

    def test_plain_thin_wall_stays_unlocked(self):
        s = mesh(np.array([[0., 0, 0], [60, 0, 0], [60, .35, 0], [0, .35, 0]]),
                 np.array([[0, 1, 2], [0, 2, 3]], dtype=int))
        self.assertTrue(np.isinf(analyze(s).cap).all())

    def test_sliver_fan_soft_limit_only(self):
        v = np.array([[0., 0., 0.]] + [[20., y, 0.] for y in np.linspace(-2, 2, 25)])
        f = np.array([[0, i, i+1] for i in range(1, 25)])
        guard = analyze(mesh(v, f))
        self.assertEqual(guard.stats['fan_patches'], 1)
        self.assertTrue((guard.cap > 0).all())
        self.assertTrue((guard.cap <= .085).all())


if __name__ == '__main__':
    unittest.main()
