from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
import bbs
import geometry


class ProjectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.stl = self.path / '测试 & 薄片.stl'
        self.verts = np.array([[-1., 4., -3.], [1., 4., -3.], [-1., 9., -3.], [1., 9., 6.]])
        faces = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]])
        geometry.save_stl(self.stl, self.verts, faces)

    def test_project_geometries_and_profile(self):
        p = bbs.make_project(self.stl, self.path, mode='arachne')
        meta = json.loads((p.parent / 'placement.json').read_text(encoding='utf8'))
        np.testing.assert_allclose(meta['translation_mm'], [128., 121.5, 3.])
        with zipfile.ZipFile(p) as z:
            cfg = json.loads(z.read(bbs.CONFIG))
            self.assertEqual(cfg['wall_generator'], 'arachne')
            self.assertEqual(cfg['enable_support'], '0')
            self.assertEqual(cfg['bottom_shell_layers'], '7')
            self.assertEqual(cfg['top_shell_layers'], '9')
            self.assertEqual(cfg['post_process'], [])
            self.assertEqual(cfg['filament_settings_id'], ['Bambu PLA Basic @BBL P2S'])
            for name in z.namelist():
                if name != bbs.CONFIG:
                    ET.fromstring(z.read(name))
            model = ET.fromstring(z.read('3D/3dmodel.model'))
            transform = np.fromstring(model.find('.//{*}item').get('transform'), sep=' ')
            np.testing.assert_array_equal(transform[:9], np.eye(3).ravel())
            part = ET.fromstring(z.read(bbs.MESH))
            v = np.array([[float(vert.get(k)) for k in 'xyz'] for vert in part.findall('.//{*}vertex')])
            np.testing.assert_allclose(v + transform[-3:],
                                       np.unique(self.verts, axis=0) + meta['translation_mm'])
            self.assertEqual(len(part.findall('.//{*}triangle')), 4)

    def test_explicit_offset_and_no_overwrite(self):
        p = bbs.make_project(self.stl, self.path, translation_mm=(100., 85., 3.))
        meta = json.loads((p.parent / 'placement.json').read_text(encoding='utf8'))
        self.assertEqual(meta['translation_mm'], [100., 85., 3.])
        with self.assertRaises(FileExistsError):
            bbs.make_project(self.stl, self.path)

    def test_recentered_coordinates_roundtrip_at_double_precision(self):
        v = self.verts.astype('f4')
        v[0,0] = np.float32(-1.00000036)
        f = np.array([[0,2,1], [0,1,3], [1,2,3], [2,0,3]])
        geometry.save_stl(self.stl,v.astype(float),f)
        path = bbs.make_project(self.stl,self.path)
        with zipfile.ZipFile(path) as z:
            part=ET.fromstring(z.read(bbs.MESH))
            pts=np.array([[float(p.get(a)) for a in 'xyz'] for p in part.findall('.//{*}vertex')])
        v=np.unique(v.astype(float),axis=0)
        np.testing.assert_array_equal(pts,v-(v.max(0)+v.min(0))/2)

    def test_input_guards(self):
        for options in [dict(translation_mm=(100., 85., 2.)), dict(translation_mm=(0., 0., 3.)),
                        dict(mode='incorrect'), dict(nozzle=.2), dict(layer_height=float('nan'))]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                bbs.make_project(self.stl, self.path, **options)

    def test_profile_clears_post_process(self):
        cfg = json.loads(bbs.DEFAULT_PROFILE.read_text(encoding='utf8'))
        cfg.update(post_process=['never-run'], enable_support='1', wall_loops='4')
        p = self.path / 'custom.3mf'
        with zipfile.ZipFile(p, 'w') as z:
            z.writestr(bbs.CONFIG, json.dumps(cfg))
        with zipfile.ZipFile(bbs.make_project(self.stl, self.path, profile=p)) as z:
            out = json.loads(z.read(bbs.CONFIG))
        self.assertEqual(out['post_process'], [])
        self.assertEqual(out['wall_loops'], '4')
        self.assertEqual(out['enable_support'], '0')

    def test_cli_error_does_not_open_a_project(self):
        with patch('bbs._exe_path', return_value=Path('bambu-studio')), patch('bbs.subprocess.run') as run:
            run.return_value.returncode = 2
            with self.assertRaises(RuntimeError):
                bbs.slice_stl(self.stl, self.path)
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[cmd.index('--datadir') + 1], str(self.path.resolve() / 'data'))
            self.assertEqual(cmd[cmd.index('--orient') + 1], '0')
            self.assertEqual(cmd[cmd.index('--arrange') + 1], '0')
            self.assertNotIn('--send', cmd)


if __name__ == '__main__':
    unittest.main()
