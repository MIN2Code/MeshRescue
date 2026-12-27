import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from paths import Toolpath
import audit


FIRST = """; printable_area = 0x0,256x0,256x256,0x256
; line_width = 0.42
M83
; CHANGE_LAYER
; Z_HEIGHT: 0.2
; LAYER_HEIGHT: 0.2
; OBJECT_ID: 100
; FEATURE: Outer wall
; LINE_WIDTH: 0.40
G1 X10 Y20 F5000
"""


class PathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'plate_1.gcode'

    def read(self, body):
        self.path.write_text(body, encoding='utf-8')
        return Toolpath.from_gcode(self.path)

    def test_capsule_sides_ends_and_signed_distance(self):
        t = self.read(FIRST + "G1 X20 E.5")
        pts = [[15, 20, .1], [15, 20.2, .1], [15, 20.23, .1],
               [9.9, 20.1, .1], [9.8, 20.2, .1], [22, 20, .1]]
        np.testing.assert_array_equal(t.covered(pts), [1, 1, 1, 1, 0, 0])
        np.testing.assert_array_equal(t.covered(pts, tolerance=0), [1, 1, 0, 1, 0, 0])
        np.testing.assert_allclose(t.clearance(pts),
                                   [-.2, 0, .03, np.sqrt(.02) - .2, np.sqrt(.08) - .2, np.inf],
                                   atol=1e-6)
        self.assertEqual(t.covered([]).shape, (0,))

    def test_variable_layer_and_edge_inclusive(self):
        t = self.read(FIRST + """G1 X20 E.4
; CHANGE_LAYER
; Z_HEIGHT: .28
; LAYER_HEIGHT: .08
G0 Y21
; LINE_WIDTH: .32
G1 X10 E.3
""")
        np.testing.assert_allclose(t.z, [.2, .28])
        np.testing.assert_allclose(t.heights, [.2, .08])
        pts = [[15, 20, -.001], [15, 20, 0], [15, 20, .2], [15, 21, .2],
               [15, 21, .28], [15, 21, .281], [15, 20, .25], [15, 21.18, .25]]
        np.testing.assert_array_equal(t.covered(pts, tolerance=0), [0, 1, 1, 1, 1, 0, 0, 0])

    def test_filtering_and_midwall_timelapse(self):
        t = self.read("""M83
G1 X1 Y1
G1 X500 E1
""" + FIRST + """G1 X11 E.1
; SKIPPABLE_START
M622 J1
G1 X123 Y456 E.1
M623
; SKIPPABLE_END
G1 X12 E.1
G1 X13 E-.1
G1 E.1
G1 X14
; WIPE_START
G1 X15 E.2
; WIPE_END
; FEATURE: Brim
G1 X20 E.9
; FEATURE: Support
G1 X21 E.5
; FEATURE: Support interface
G1 X22 E.5
; FEATURE: Prime tower
G1 X23 E.5
; FEATURE: Custom
G1 X24 E.5
; FEATURE: Gap infill
G1 X25 E.3
; MACHINE_END_GCODE_START
G1 X99 E1
""")
        np.testing.assert_allclose(t.layer(0)[:, [0, 2]], [[10, 11], [11, 12], [24, 25]])
        self.assertEqual(t.segment_count, 3)

    def test_absolute_extrusion_relative_motion_and_g92(self):
        t = self.read(FIRST + """M82
G92 E10
G1 X11 E9
G1 X12 E9.5
G91
G1 Y-2 E10.2
G90
G92 E0
G1X14Y17E.04 ; X42 Y40
M83
G01 Y16 E.01
""")
        np.testing.assert_allclose(t.layer(0)[:, :4], [[11, 20, 12, 20], [12, 20, 12, 18],
                                                       [12, 18, 14, 17], [14, 17, 14, 16]])

    def test_arcs_ccw_cw_full_turn_and_travel(self):
        t = self.read(FIRST + """G3 X12 Y20 I1 J0 E.2
G2 X14 Y20 R1 E.2
G3 I1 J0 P1 E.3
G3 Z.6 I-1 J-.2 P1
""")
        pts = [[11, 19, .1], [11, 21, .1], [13, 21, .1], [13, 19, .1],
               [15, 21, .1], [15, 19, .1], [16, 20, .1], [12, 20, .1]]
        np.testing.assert_array_equal(t.covered(pts), [1, 0, 1, 0, 1, 1, 1, 1])
        np.testing.assert_allclose(t.clearance(pts)[[0, 2, 4, 5]], -.2, atol=.0041)

    def test_centered_fallback_and_exact_sidecar_translation(self):
        body = FIRST + "G1 X20 E.1"
        bounds = np.array([[-10, -5, -4], [20, 25, 20]])
        t = self.read(body)
        np.testing.assert_allclose(t.offset_for(bounds), [123, 118, 4])
        offset = [10, 20, 3]
        self.path.with_name("placement.json").write_text(
            json.dumps({"translation_mm": offset}), encoding="utf-8")
        t = self.read(body)
        np.testing.assert_allclose(t.offset_for(bounds), offset)
        np.testing.assert_allclose(t.layer(0, offset), [[0, 0, 10, 0, .4]])
        np.testing.assert_allclose(t.layer(0), [[10, 20, 20, 20, .4]])
        self.assertTrue(t.covered([[1, 0, -2.9]], offset)[0])

    def test_refuse_empty_invalid_or_multiobject(self):
        with self.assertRaises(ValueError):
            self.read(FIRST + "G1 X15")
        with self.assertRaises(ValueError):
            self.read(FIRST + "G1 X15 E.1\n; OBJECT_ID: 101\nG1 X20 E.2")
        with self.assertRaises(ValueError):
            self.read(FIRST + "; LINE_WIDTH: -1\nG1 X15 E.1")
        with self.assertRaises(ValueError):
            self.read(FIRST + "G2 X100 Y20 R1 E.5")
        t = self.read(FIRST + "G1 X15 E.1")
        with self.assertRaises(ValueError):
            t.covered([[np.nan, 0, 0]])

    def test_against_brute_force_random_paths(self):
        rng = np.random.default_rng(42)
        rows = [FIRST]
        for x, y, w in rng.uniform([0, 0, .25], [20, 20, .75], (300, 3)):
            rows.append(f"; LINE_WIDTH: {w:.4f}\nG1 X{x:.3f} Y{y:.3f} E.1\n")
        t = self.read("".join(rows))
        line = t.layer(0).astype(float)
        probes = rng.uniform([-2, -2, 0], [22, 22, .2], (2000, 3))
        expected = np.full(len(probes), np.inf)
        for x1, y1, x2, y2, w in line:
            u, v = probes[:, 0] - x1, probes[:, 1] - y1
            dx, dy = x2 - x1, y2 - y1
            coef = np.clip((u * dx + v * dy) / (dx * dx + dy * dy), 0, 1)
            d = np.hypot(u - coef * dx, v - coef * dy) - w / 2
            expected = np.minimum(d, expected)
        expected[expected > .2] = np.inf
        np.testing.assert_allclose(t.clearance(probes, max_distance=.2), expected, atol=1e-6)


class SectionTests(unittest.TestCase):
    @staticmethod
    def strip(x0, x1):
        corners = np.array([[x0, 0], [x1, 0], [x1, 5], [x0, 5]])
        return np.stack((corners, np.roll(corners, 1, axis=0)), axis=1)

    def test_rotated_strips_and_known_gap(self):
        contours = np.vstack([self.strip(0, .22), self.strip(.5, .74)])
        for angle in (0, .1, np.pi / 8, .7, 1, 2):
            c, s = np.cos(angle), np.sin(angle)
            lines = np.einsum("nij,jk->nik", contours, [[c, s], [-s, c]])
            self.assertTrue(audit._closed(lines))
            self.assertFalse(audit._closed(lines[:-1]))
            rows = np.vstack([audit._sweep(lines, .1, k * np.pi / 4) for k in range(4)])
            widths = np.unique(np.round(rows[rows[:, 5] == 0, 2], 5))
            np.testing.assert_allclose(widths, [.22, .24])
            gaps = rows[rows[:, 5] == 1, 2]
            self.assertGreaterEqual(len(gaps), 44)
            np.testing.assert_allclose(gaps, .28)

    def test_intersect_fixed_stl_then_report_new_coverage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            stl = root / "two.stl"
            # Two 5 mm strips. The section midway up the walls is closed.
            faces = []
            for a, b in np.vstack([self.strip(0, .22), self.strip(.5, .74)]):
                faces.extend([[[*a, 0], [*b, 0], [*a, .2]],
                              [[*b, 0], [*a, .2], [*b, .2]]])
            data = np.zeros(len(faces), dtype=[("n", "<3f4"), ("p", "<9f4"), ("tag", "<u2")])
            data["p"] = np.asarray(faces).reshape(-1, 9)
            stl.write_bytes(bytes(80) + len(faces).to_bytes(4, "little") + data.tobytes())
            (root / "placement.json").write_text('{"translation_mm": [0, 0, 0]}', encoding="utf-8")
            before, after = root / "a.gcode", root / "b.gcode"
            base = FIRST + "; LINE_WIDTH: .22\nG0 X.11 Y0\nG1 Y5 E.1\n"
            before.write_text(base, encoding="utf-8")
            after.write_text(base + "; LINE_WIDTH: .24\nG0 X.62 Y5\nG1 Y0 E.1\n", encoding="utf-8")
            out = audit.audit(stl, before, after, csv_path=root / "probes.csv")
            self.assertEqual(out["wall_010_040"], dict(count=100, before_hits=50, after_hits=100,
                                                       gained=50, lost=0))
            self.assertEqual(out["gap_020_060"], dict(count=50, before_hits=0, after_hits=0,
                                                      gained=0, lost=0))
            self.assertEqual(len((root / "probes.csv").read_text().splitlines()), 151)


if __name__ == "__main__":
    unittest.main()
