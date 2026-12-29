"""A thin, closed wall can fail before there is any reference G-code."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import json
import numpy as np

import bbs
import geometry
import pipeline
from test_app import box


class ClassicStart(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.src, self.dst = root/'src', root/'dst'
        self.src.mkdir()
        self.write(box(.3))
        self.params = dict(mode='classic', verify=True, direction='symmetric', shape_guard=False)
        pipeline.start(self.dst, 'thin.stl', self.params)
        self.code = -100
        self.extrude_to = 133
        self.fail_after = False
        self.modes = []

    def write(self, tri):
        geometry.save_stl(self.src/'original.stl', tri.reshape(-1,3), np.arange(tri.size//3).reshape(-1,3))
        self.scan = geometry.scan(tri)

    def cli(self, cmd, **kw):
        # Only the external process is emulated. Use the real generated 3MF,
        # the CLI exit status on Windows, the public parser and publication code.
        folder = Path(kw['cwd'])
        out = folder/'slice'
        with zipfile.ZipFile(folder/'project.3mf') as z:
            cfg = json.loads(z.read(bbs.CONFIG))
        self.modes.append((cfg['wall_generator'], cfg['detect_thin_wall']))
        if folder.name == 'base' or self.fail_after:
            pipeline.dump(out/'result.json',dict(return_code=self.code,error_string='Failed slicing the model.'))
            return bbs.subprocess.CompletedProcess(cmd, 2**32+self.code)
        meta = pipeline.read(folder/'placement.json')
        lo, hi = np.array(meta['bounds_mm'])
        bbox = dict(zip(('x','y','z','width','depth','height'),
                        np.r_[lo + meta['translation_mm'],hi-lo]))
        plate = dict(objects=[dict(bbox=bbox)],total_predication=12,filaments=[dict(total_used_g=1)])
        pipeline.dump(out/'result.json',dict(return_code=0,sliced_plates=[plate]))
        (out/'preview.3mf').touch()
        (out/'plate_1.gcode').write_text(
            'M83\n; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; LAYER_HEIGHT: 0.2\n'
            '; FEATURE: Outer wall\n; LINE_WIDTH: 0.5\nG1 X128 Y123\n'
            f'G1 Y{self.extrude_to} E.3\n',encoding='utf8')
        return bbs.subprocess.CompletedProcess(cmd, 0)

    def run_job(self):
        with patch('bbs._exe_path', return_value='bbs'), patch('bbs.subprocess.run',self.cli):
            return pipeline.execute(self.dst,self.src,self.params,scan=self.scan)

    def test_new_stl_defaults_to_classic_and_preserves_explicit_selection(self):
        self.assertEqual(pipeline.parameters({},12)['mode'],'classic')
        self.assertEqual(pipeline.parameters({'mode':'arachne'},12)['mode'],'arachne')

    def test_classic_first_slice_failure_is_salvaged_without_faking_before(self):
        original = (self.src/'original.stl').read_bytes()
        try:
            report = self.run_job()
        except RuntimeError as e:
            self.fail(f'Expected a measured classic repair of the foot: {e}')
        self.assertEqual(self.modes,[('classic','0'),('classic','0')])
        self.assertEqual((self.src/'original.stl').read_bytes(),original)
        st = report['stats']
        self.assertTrue(st['baseline_unavailable'])
        self.assertEqual(st['first_layer_coverage'],100)
        self.assertLessEqual(st['max_move'],.18001)
        self.assertGreater(st['output_size'][0],.5)
        for k in ['missing','recovered','lost']:
            self.assertIsNone(st[k])
        self.assertNotIn('before',report)
        self.assertIn('after',report)
        layers = pipeline.read(self.dst/'layers.json')
        self.assertNotIn('before',layers)
        self.assertIn('after',layers)
        self.assertFalse((self.dst/'before.bin').exists())
        self.assertFalse(set((self.dst/'repaired_flags.bin').read_bytes()) & {3,7})
        self.assertTrue((self.dst/'output/project.3mf').exists())

    def test_thick_base_or_unrelated_failure_does_not_trigger(self):
        self.write(box(2))
        with self.assertRaisesRegex(RuntimeError,'-100'):
            self.run_job()
        self.assertEqual(len(self.modes),1)

    def test_other_cli_codes_are_not_suppressed(self):
        self.code=-102
        with self.assertRaisesRegex(RuntimeError,'-102'):
            self.run_job()
        self.assertEqual(len(self.modes),1)

    def test_arachne_never_switches_wall_type(self):
        self.params['mode']='arachne'
        with self.assertRaisesRegex(RuntimeError,'-100'):
            self.run_job()
        self.assertEqual(self.modes,[('arachne','0')])

    def test_disconnected_higher_feature_is_untouched(self):
        self.write(np.vstack([box(.30),box(.20)+[0,0,6]]))
        self.run_job()
        fixed=geometry.load_stl(self.dst/'Rescued.stl')
        np.testing.assert_array_equal(fixed[12:],geometry.load_stl(self.src/'original.stl')[12:])

    def test_protected_base_cannot_be_published_as_fixed(self):
        self.params['protect']=list(range(12))
        with self.assertRaisesRegex(RuntimeError,'保护|位移'):
            self.run_job()
        self.assertFalse((self.dst/'Rescued.stl').exists())

    def test_partial_first_layer_is_not_a_success(self):
        self.extrude_to=129
        with self.assertRaisesRegex(RuntimeError,'首层'):
            self.run_job()
        self.assertEqual(len(self.modes),2)
        self.assertFalse((self.dst/'Rescued.stl').exists())

    def test_second_failure_never_publishes_geometry_only(self):
        self.fail_after=True
        with self.assertRaisesRegex(RuntimeError,'经典墙'):
            self.run_job()
        self.assertEqual(len(self.modes),2)
        self.assertFalse((self.dst/'Rescued.stl').exists())
