import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

import plate_analysis as pa
from project3mf import inspect_project


BED = dict(origin=[300., -300.], width=256., depth=256., height=240.)


def wall(thickness=.25):
    vertices = np.array([[x,y,z] for x in (0., thickness) for y in (0., 10.) for z in (0., 4.)])
    faces = np.array([[0,1,2],[2,1,3],[4,6,5],[5,6,7],[0,4,1],[1,4,5],
                      [2,3,6],[6,3,7],[0,2,4],[4,2,6],[1,5,3],[3,5,7]], np.int32)
    return vertices, faces


def sample_project(root):
    v, f = wall()
    vertices = ''.join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x,y,z in v)
    faces = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a,b,c in f)
    model = ('<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             '<resources><object id="1" type="model"><mesh>'
             f'<vertices>{vertices}</vertices><triangles>{faces}</triangles>'
             '</mesh></object></resources><build>'
             '<item objectid="1" transform="1 0 0 0 1 0 0 0 1 314 -290 0"/>'
             '<item objectid="1" transform="0 0 1 0 1 0 -1 0 0 340 -290 0"/>'
             '</build></model>')
    path = root/'sample.3mf'
    with ZipFile(path, 'w') as z:
        z.writestr('3D/3dmodel.model', model)
    return path


class PlateAnalysisTests(unittest.TestCase):
    def test_real_3mf_per_instance_rotation_and_translation(self):
        with TemporaryDirectory() as tmp:
            source = sample_project(Path(tmp))
            payload = source.read_bytes()
            objects = inspect_project(source)['objects']
            self.assertEqual(len(objects), 2)
            for obj in objects:
                obj['analysis'] = pa.analyze(source, obj)
            a, b = [obj['analysis'] for obj in objects]
            self.assertEqual(a['risk'], 'high')
            self.assertEqual(a['size'], [.25, 10., 4.])
            self.assertEqual(a['bounds'][0], [314., -290., 0.])
            self.assertEqual(a['thin_area'], 80.)
            self.assertEqual(a['thin_count'], 4)
            self.assertAlmostEqual(a['min_width'], .25)
            self.assertEqual(b['size'], [4., 10., .25])
            self.assertEqual(b['normal_area'], 80.)
            self.assertEqual(b['thin_area'], 0.)
            self.assertEqual(b['risk'], 'low')
            self.assertIsNone(b['min_width'])
            self.assertEqual(pa.layout(objects, BED), [])
            self.assertEqual(source.read_bytes(), payload)
            json.dumps(objects, allow_nan=False)

    def test_nozzle_and_line_width_override(self):
        with patch('project3mf.load_mesh', return_value=wall(.41)):
            obj = dict(faces=12, build_translation_mm=[0,0,0])
            self.assertEqual(pa.analyze('unused', obj)['thin_area'], 0.)
            r = pa.analyze('unused', obj, line_width=.42)
            self.assertEqual(r['thin_area'], 80.)
            self.assertAlmostEqual(r['thin_percent'], 100*80/(80+2*.41*14), places=4)
            self.assertEqual(pa.analyze('unused', obj, nozzle=.6)['thin_count'], 4)
            self.assertEqual(pa.analyze('unused', obj, nozzle=float('nan'))['risk'], 'unknown')

    def test_streaming_path_never_reports_surface_area(self):
        with TemporaryDirectory() as tmp:
            source = sample_project(Path(tmp))
            obj = inspect_project(source)['objects'][0]
            with patch.object(pa, 'RAY_LIMIT', 6), patch.object(pa, 'BLOCK', 3):
                row = pa.analyze(source, obj)
            self.assertIsNone(row['thin_area'])
            self.assertIsNone(row['thin_percent'])
            self.assertEqual(row['valid_layers'], row['sampled_layers'])
            self.assertGreater(row['thin_count'], 0)
            self.assertAlmostEqual(row['min_width'], .25)
            self.assertEqual(row['risk'], 'high')
            json.dumps(row, allow_nan=False)

    def test_unsupported_objects_do_not_report_low_risk(self):
        with patch('project3mf.iter_mesh') as chunks:
            row = pa.analyze(None, dict(faces=pa.FACE_LIMIT+1))
            self.assertEqual(row['risk'], 'unknown')
            self.assertIsNone(row['thin_area'])
            self.assertTrue(row['warnings'])
            pa.analyze(None, dict(faces=pa.RAY_LIMIT+1), sample_large=False)
            chunks.assert_not_called()
        with patch('project3mf.iter_mesh', return_value=iter([('f', np.array([[2,3,4]]))])):
            r = pa.analyze(None, dict(faces=None))
            self.assertEqual(r['risk'], 'unknown')
            self.assertIsNone(r['size'])

    def test_multiple_parts_warn_and_use_primary(self):
        with patch('project3mf.load_mesh', return_value=wall()) as load:
            row = pa.analyze(None, dict(faces=3_000_000, primary_faces=12, parts=[{},{}]))
            self.assertTrue(row['primary_only'])
            self.assertIn('主部件', row['warnings'][0])
            load.assert_called_once()

    def test_reverse_winding_and_open_mesh(self):
        v,f = wall()
        with patch('project3mf.load_mesh', return_value=(v,f[:,::-1])):
            self.assertEqual(pa.analyze(None, dict(faces=12))['thin_count'], 4)
        with patch('project3mf.load_mesh', return_value=(v[:4],f[:2])):
            self.assertEqual(pa.analyze(None, dict(faces=2))['risk'], 'unknown')

    def test_disjoint_projected_hulls_ignore_intersecting_boxes(self):
        def item(name, hull, z=0.):
            xyz = np.c_[hull, np.zeros(3)]
            lo, hi = xyz.min(0), xyz.max(0)
            lo[2], hi[2] = z, z+1.
            return dict(id=name,name=name,analysis={'bounds':[lo.tolist(),hi.tolist()],'hull':hull})
        a = item('a', [[310,-290],[320,-290],[310,-280]])
        b = item('b', [[320,-280],[316,-280],[320,-284]])
        self.assertEqual(pa.layout([a,b], BED), [])
        c = item('c', [[311,-289],[312,-289],[311,-288]])
        self.assertTrue(any('相交' in w for w in pa.layout([a,b,c], BED)))

    def test_layout_range_clipping_and_missing_data(self):
        obj = dict(id='5', name='one', analysis=dict(bounds=[[299.,-290.,-.2],[319.,-285.,243.]]))
        warnings = pa.layout([obj,dict(id='6')], BED)
        self.assertTrue(any('XY' in w for w in warnings))
        self.assertTrue(any('高度' in w for w in warnings))
        self.assertTrue(any('下方' in w for w in warnings))
        self.assertTrue(any('未参与' in w for w in warnings))


if __name__ == '__main__':
    unittest.main()
