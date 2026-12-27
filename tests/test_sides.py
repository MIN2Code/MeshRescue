import json
import unittest

import numpy as np

from geometry import propose, scan
from sides import analyze


def box(x, y, z, center):
    v = np.array([[-x,-y,-z], [x,-y,-z], [x,y,-z], [-x,y,-z],
                  [-x,-y,z], [x,-y,z], [x,y,z], [-x,y,z]], float) / 2 + center
    f = np.array([[0,2,1], [2,0,3], [4,5,6], [6,7,4], [0,1,5], [5,4,0],
                  [1,2,6], [6,5,1], [2,3,7], [7,6,2], [3,0,4], [4,7,3]])
    return v[f]


def plate(gap=None):
    sheet = box(10, 10, .22, [0, 0, .11])
    if gap is None:
        return sheet
    return np.concatenate((sheet, box(15, 15, 1, [0, 0, -gap-.5])))


def tube(radius, thickness, height, n=48):
    theta = np.arange(n)*np.pi*2/n
    sections = [(radius, 0), (radius+thickness, 0), (radius+thickness, height), (radius, height)]
    circles = [np.stack([r*np.cos(theta), r*np.sin(theta), np.full(n, z)], axis=-1)
               for r, z in sections]
    faces = []
    for a, b in zip(circles, circles[1:]+circles[:1]):
        for i in range(n):
            faces.extend([[a[i-1], a[i], b[i]], [a[i-1], b[i], b[i-1]]])
    return np.array(faces)


def ridged():
    x = np.linspace(-2., 2., 9)
    a = np.column_stack((x, np.full(len(x), -1.5), np.zeros(len(x))))
    b = a + [0, 3, 0]
    d = a + [0, 0, .22]
    d[4, 2] += .14
    c = d + [0, 3, 0]
    blocks = []
    for start, end in zip([a,b,c,d], [b,c,d,a]):
        for i in range(len(x)-1):
            blocks.extend([[start[i],end[i],end[i+1]], [start[i],end[i+1],start[i+1]]])
    blocks.extend([[a[0],d[0],c[0]], [c[0],b[0],a[0]], [a[-1],b[-1],c[-1]], [c[-1],d[-1],a[-1]]])
    return np.array(blocks)


class AllocationTests(unittest.TestCase):
    def test_standalone_sheet_neutral(self):
        s = scan(plate())
        out = analyze(s)
        np.testing.assert_array_equal(out.share, [.5]*4)
        np.testing.assert_array_equal(out.inner_share, [.5]*4)
        self.assertTrue(np.isinf(out.cap).all())
        self.assertEqual(out.stats["fixed_vertices"], 0)
        json.dumps(out.stats, allow_nan=False)

    def test_clear_back_gets_larger_share_in_both_windings(self):
        for tri in [plate(2), plate(2)[:, ::-1]]:
            s = scan(tri)
            out = analyze(s)
            back = s.axis[:, 2] < 0
            self.assertGreater(out.share[back].min(), .70)
            self.assertTrue(np.all(out.inner_share[back] > out.share[back]))
            self.assertTrue(np.all((out.inner_share >= .12) & (out.inner_share <= .88)))
            np.testing.assert_allclose(out.for_pairs(s.dst, s.src), 1 - out.share)
            np.testing.assert_allclose(out.for_pairs(s.src, s.dst, inner=True), out.inner_share)
            self.assertTrue(np.isinf(out.cap).all())

    def test_near_contact_only_locks_the_facing_surface(self):
        s = scan(plate(.15))
        out = analyze(s)
        np.testing.assert_array_equal(out.cap == 0, s.v[:, 2] == 0)
        self.assertEqual(out.stats["contact_faces"], 2)
        self.assertEqual(out.stats["bore_faces"], 0)

    def test_moderately_narrow_gap_gets_a_soft_limit(self):
        s = scan(plate(.30))
        out = analyze(s)
        np.testing.assert_allclose(out.cap[s.v[:, 2] == 0], .06, atol=1e-5)
        self.assertLess(out.share[s.axis[:, 2] < 0].max(), .45)
        self.assertFalse((out.cap == 0).any())

    def test_detail_stays_on_the_low_motion_side(self):
        s = scan(ridged())
        out = analyze(s)
        crest = (abs(s.mid[:, 0]) < .4) & (s.axis[:, 2] > .9)
        self.assertGreaterEqual(crest.sum(), 4)
        self.assertLess(out.share[crest].max(), .45)
        np.testing.assert_allclose(out.share[abs(s.mid[:, 0]) > 1.5], .5, atol=.01)

    def test_bore_keeps_radius_and_frees_outer_wall(self):
        for n in (12, 24, 48):
            s = scan(tube(2., .22, 3., n))
            out = analyze(s)
            inside = np.hypot(s.v[:, 0], s.v[:, 1]) < 2.1
            np.testing.assert_array_equal(out.cap == 0, inside)
            np.testing.assert_array_equal(np.isinf(out.cap), ~inside)
            self.assertEqual(out.stats["bore_faces"], 2*n)

    def test_shallow_bore_in_arbitrary_orientation(self):
        x = .7
        basis = [[1,0,0], [0,np.cos(x),np.sin(x)], [0,-np.sin(x),np.cos(x)]]
        tri = np.einsum("nij,jk->nik", tube(2, .25, .5), basis) + [10, 20, 30]
        s = scan(tri)
        out = analyze(s)
        original = np.einsum("ij,kj->ik", s.v - [10,20,30], basis)
        np.testing.assert_array_equal(out.cap == 0, np.hypot(original[:, 0], original[:, 1]) < 2.1)

    def test_hidden_material_preserves_the_requested_total_on_vertical_sheet(self):
        s = scan(np.roll(plate(2.), 1, axis=2))
        out = analyze(s)
        front, rear = s.v[:, 0] > .20, s.v[:, 0] == 0
        shifts = []
        for split in (None, out.share, out.inner_share):
            p, _ = propose(s, target=.40, max_move=.18, share=split, limit=out.cap)
            self.assertAlmostEqual(p[front, 0].mean() - p[rear, 0].mean(), .4, places=5)
            shifts.append((p[front, 0] - s.v[front, 0]).mean())
        self.assertLess(shifts[1], shifts[0] * .6)
        self.assertLess(shifts[2], shifts[1])

    def test_cylinder_interior_unchanged_after_proposal(self):
        s = scan(tube(2., .22, 3.))
        out = analyze(s)
        p, _ = propose(s, target=.40, max_move=.18, share=out.share, limit=out.cap)
        inside = np.hypot(s.v[:, 0], s.v[:, 1]) < 2.1
        np.testing.assert_array_equal(p[inside], s.v[inside])
        self.assertGreater(np.hypot(*p[~inside, :2].T).mean(), 2.34)

    def test_extra_faces_and_unobserved_pairs(self):
        s = scan(box(5, 5, 5, [0, 0, 0]))
        out = analyze(s)
        self.assertEqual(len(out.share), 0)
        self.assertEqual(out.stats["observed_faces"], 0)
        self.assertTrue(np.isinf(out.cap).all())
        out = analyze(s, extra_faces=[-1, 0, 1, 2, 3, 3])
        self.assertEqual(out.stats["observed_faces"], 4)
        np.testing.assert_allclose(out.for_pairs([0, -1, 999], [8, 1, 8]), .5)


if __name__ == "__main__":
    unittest.main()
