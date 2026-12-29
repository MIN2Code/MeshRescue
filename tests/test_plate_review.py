import json
import zipfile
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

import bbs, project3mf, project_profile
import paths
from test_project3mf import external
from test_project_api import archive
from test_app import box


class PlateTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_object_overrides_including_existing_manifest(self):
        files=external()
        cfg=json.loads(bbs.DEFAULT_PROFILE.read_bytes())
        cfg.update(filament_settings_id=['A','B'], support_remove_small_overhang='1')
        files[bbs.CONFIG]=json.dumps(cfg)
        files[project3mf.SETTINGS]=files[project3mf.SETTINGS].replace('<object id="9">','''<object id="9">
          <metadata key="raft_layers" value="2"/>
          <metadata key="support_remove_small_overhang" value="0"/>
          <metadata key="seam_gap" value="13%"/>
          <metadata key="machine_start_gcode" value="forbidden"/>''')
        src=self.root/'plate.3mf'
        src.write_bytes(archive(files))
        doc=project3mf.inspect_project(src)
        project_profile.parse(src,doc)
        item=doc['objects'][0]
        item['overrides'].pop('raft_layers',None)
        setup=project_profile.single(src,doc,item)
        self.assertEqual(setup.settings['raft_layers'],'2')
        self.assertEqual(setup.settings['support_remove_small_overhang'],'0')
        self.assertEqual(setup.settings['seam_gap'],'13%')
        self.assertEqual(setup.settings['machine_start_gcode'],cfg['machine_start_gcode'])

    def test_raft_moves_probe_offset_only(self):
        path=self.root/'plate_1.gcode'
        path.write_text('M83\n; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; LAYER_HEIGHT: 0.2\n'
                        '; FEATURE: Support\nG1 X5 Y0\nG1 X5 Y1 E.1\n'
                        '; CHANGE_LAYER\n; Z_HEIGHT: 0.58\n; LAYER_HEIGHT: 0.08\n'
                        '; FEATURE: Outer wall\n; LINE_WIDTH: 0.43\nG1 X1 Y0\nG1 X1 Y3 E.2\n')
        path.with_name('placement.json').write_text('{"raft_layers":2,"translation_mm":[1,0,4]}')
        tool=paths.Toolpath.from_gcode(path)
        np.testing.assert_allclose(tool.offset_for(None),[1,0,4.5])
        self.assertTrue(tool.covered(np.array([[0.,1.,-3.96]]),tool.offset_for(None))[0])
        np.testing.assert_allclose(tool.placement_for(None),[1,0,4])

    def test_by_object_isolation(self):
        path=self.root/'plate_1.gcode'
        path.write_text('M83\n'+''.join(
            f'; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; LAYER_HEIGHT: 0.2\n; OBJECT_ID: {i}\n'
            f'; FEATURE: Outer wall\nG1 X{i} Y0\nG1 X{i} Y5 E.1\n' for i in (8,9)))
        tool=paths.Toolpath.from_gcode(path,object_id='9')
        self.assertEqual(tool.segment_count,1)
        self.assertEqual(tool.layer(0)[0,0],9)

    def test_connectivity_and_return_not_intentional_slot(self):
        import continuity
        def pair(distance):
            def ring(a,b):
                v=np.array([[a,-.09],[b,-.09],[b,.09],[a,.09],[a,-.09]])
                return np.c_[v[:-1],v[1:],np.full(4,.43)]
            return np.vstack((ring(-3.,-distance/2),ring(3.,distance/2)))
        tri=box(.6)[:,:,[1,0,2]]-[5,.3,0]
        for width,expected in [(.476,'split'),(.18,'return')]:
            result=continuity.layer_events(pair(width),tri,1.)
            self.assertEqual(len(result),1)
            self.assertEqual(result[0]['kind'],expected)
            self.assertAlmostEqual(result[0]['gap'],max(0,width-.43),places=4)
        separate=np.vstack([tri-[5.1,0,0],tri+[5.1,0,0]])
        self.assertEqual(continuity.layer_events(pair(.476),separate,1.),[])

    def test_plate_settings_failure_is_not_a_pass(self):
        import plate_review
        with patch('plate_review.slice_plate',side_effect=RuntimeError('empty layer')):
            result=plate_review.review(self.root/'proj.3mf',self.root/'check',
                {'plates':[dict(id='1',plate_index=0)],'objects':[]},['1'])
        self.assertEqual(result['status'],'failed')
        self.assertIn('empty layer',result['plates'][0]['message'])

    def test_only_persistent_necks_are_thickened_and_locks_win(self):
        import continuity,geometry
        s=geometry.scan(box(.34))
        events=[dict(xyz=[.17,5.,k*.08+1.8],normal=[1.,0.,0.],width=.43,
                     gap=.03,kind='split',print_z=k*.08+1.84,layer=k) for k in range(6)]
        self.assertFalse(continuity.groups(events[:1]))
        self.assertEqual(len(continuity.groups(events)),1)
        import trimesh
        mesh=trimesh.Trimesh(s.v,s.f)
        for _ in range(4):
            mesh=mesh.subdivide()
        s=geometry.scan(mesh.triangles)
        locked=s.v[:,0]==0.
        cap=np.full(len(s.v),.11)
        delta=continuity.reinforce(s,events,cap,locked,1)
        self.assertGreater(np.max(delta[:,0]),.08)
        self.assertLessEqual(np.max(geometry.length(delta)),.11001)
        self.assertFalse(delta[locked].any())
        self.assertFalse(delta[s.v[:,1]<1.].any())

    def test_regression_flags_single_lost_crossing(self):
        from regression.skirt import compare
        def data(loss):
            return dict(version='02.09.02.65',fixture='pinned',raft=.5,
                        zones={'A':[dict(z=7.3,split=False,crossings=1 if loss else 2),dict(z=7.38,split=False,crossings=3 if loss else 2)]},
                        projected={'corner':[]})
        self.assertEqual(compare(data(False),data(False))['status'],'pass')
        self.assertEqual(compare(data(False),data(True))['status'],'regression')
        self.assertEqual(compare(data(False),{**data(False),'raft':0})['status'],'incompatible')

    def test_wide_loss_can_be_traced_beyond_vanished_path(self):
        from types import SimpleNamespace
        import continuity
        events=[dict(xyz=[0,0,.08*i],normal=[1.,0.,0.],width=.43,
                     gap=.38,kind='split',print_z=i*.08+.04,layer=i) for i in range(4)]
        points=np.array([[0.,0.,.04*i] for i in range(37)])
        mock=SimpleNamespace(mid=points,width=np.full(len(points),.22),
                             axis=np.tile([1.,0.,0.],(len(points),1)))
        extension=continuity.trace_loss(mock,[events],.08)
        self.assertTrue(any(e['xyz'][2]>1. for g in extension for e in g))
        mock.width[:]=2.
        self.assertFalse(continuity.trace_loss(mock,[events],.08))

    def test_both_private_inputs_participate_without_going_in_source_zip(self):
        from regression import versions as v
        import shutil
        tree=v.capture()
        with patch.object(v,'ROOT',self.root):
            for n in (*v.WORKER,'regression/compare.py'):
                path=self.root/n
                path.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(Path(__file__).resolve().parents[1]/n,path)
            d=self.root/'.local-fixtures'
            d.mkdir()
            (d/'skirt.3mf').write_bytes(b'01')
            (d/'skirt.enabled').touch()
            marker=v.test_hash()
            (d/'skirt_original.3mf').write_bytes(b'original')
            self.assertNotEqual(marker,v.test_hash())
            v.snapshot(tree,self.root/'snapshot.zip')
            with zipfile.ZipFile(self.root/'snapshot.zip') as z:
                self.assertFalse(any('.local-fixtures' in n or 'skirt.3mf' in n or 'skirt_original.3mf' in n for n in z.namelist()))

    def test_old_real_case_is_not_reported_as_current_success(self):
        from regression import skirt
        from regression.report import render
        baseline=skirt.reference()
        self.assertEqual(skirt.compare(baseline,baseline)['status'],'regression')
        page=render({'status':'running','skirt_fixture':'local'})
        self.assertIn('裙摆',page)
        self.assertNotIn('28 / 28',page)

    def test_regression_distinguishes_both_limits_and_measured_baselines(self):
        from regression import skirt
        from regression.report import render
        def section(raw):
            record=skirt.reference(raw)
            return dict(previous=record,current=record,status='regression',previous_id='input')
        html=render(dict(status='regression',skirt=section(False),skirt_original=section(True)))
        self.assertEqual(html.count('修复 01 · 位移上限 0.18 mm'),1)
        self.assertEqual(html.count('原件 · 位移上限 0.24 mm'),1)
