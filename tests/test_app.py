import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import numpy as np
import geometry as g
from guard import check_normals, guard
from pipeline import start, parameters, prepare, execute, read, dump
import server

def box(dx):
 v=np.array([[x,y,z] for x in (0,dx) for y in (0,10.) for z in (0,4.)])
 f=np.array([[0,1,2],[2,1,3],[4,6,5],[5,6,7],[0,4,1],[1,4,5],[2,3,6],[6,3,7],[0,2,4],[4,2,6],[1,5,3],[3,5,7]])
 return v[f]


class MeshTests(unittest.TestCase):
    def test_flat_walls_do_not_cancel(self):
        s=g.scan(box(.25))
        self.assertEqual(len(s.src),4)
        np.testing.assert_allclose(s.width,.25)
        proposed,lock=g.propose(s)
        v=guard(s,proposed,{})
        self.assertAlmostEqual(np.ptp(v[:,0]),.45,places=5)
        np.testing.assert_array_equal(v[:,2],s.v[:,2])
        self.assertFalse(lock.any())
        self.assertFalse(check_normals(s.v,s.f,v).any())

    def test_lock_and_override(self):
        s=g.scan(box(.25))
        found=np.zeros(len(s.src),bool)
        v,_=g.propose(s,missing=found)
        np.testing.assert_array_equal(v,s.v)
        v,locked=g.propose(s,missing=found,force=[0,1],protect=[0,1],max_move=.08)
        np.testing.assert_array_equal(v[locked],s.v[locked])
        self.assertAlmostEqual(g.length(v-s.v).max(),.08,places=5)
        v,_=g.propose(s,protect=list(range(len(s.f))))
        np.testing.assert_array_equal(v,s.v)

    def test_no_change_to_thick_part(self):
        s=g.scan(box(3))
        self.assertFalse(s.flags().any())
        np.testing.assert_array_equal(g.propose(s)[0],s.v)

    def test_orientation(self):
        a=g.scan(box(.25))
        b=g.scan(box(.25)[:,::-1])
        self.assertNotEqual(a.inverted,b.inverted)
        np.testing.assert_allclose(a.width,b.width)

    def test_limit_across_gap(self):
        s=g.scan(np.vstack([box(.25),box(.25)+[.35,0,0]]))
        v,_=g.propose(s)
        self.assertGreater(v[s.v[:,0]>.3,0].min()-v[s.v[:,0]<.3,0].max(),.03)

    def test_invalid_parameters(self):
        for vals in [dict(max_move=2),dict(target=float('nan')),dict(layer_height=.1),
                     dict(protect=[-1]),dict(force=[12]),dict(force=[True]),
                     dict(verify=1),dict(exe='input'),dict(mode='other')]:
            with self.assertRaises(ValueError):
                parameters(vals,12)

    def test_ascii_and_damage(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'test.stl'
            p.write_text("solid test\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid test\n")
            self.assertEqual(g.load_stl(p).shape,(1,3,3))
            p.write_bytes(b"broken")
            with self.assertRaises(ValueError):
                g.load_stl(p)

    def test_job_outputs_and_machine_open(self):
        import heal
        with tempfile.TemporaryDirectory() as d,patch.object(server,'JOBS',Path(d)):
            app=server.app.test_client()
            job,run=Path(d)/'abc',Path(d)/'out'
            src=Path(d)/'test.stl'
            tri=box(.25)
            g.save_stl(src,tri.reshape(-1,3),np.arange(36).reshape(-1,3))
            orig=src.read_bytes()
            start(job,src.name)
            prepare(job,src)
            start(run,src.name)
            self.assertEqual(app.get('/api/jobs/out/repaired').status_code,404)
            r=execute(run,job,dict(verify=False),fix=heal.clean)
            state=read(run/'status.json')
            self.assertEqual(r['version'],app.get('/api/info').get_json()['version'])
            self.assertEqual(state['status'],'done')
            self.assertIsNone(r['stats']['missing'])
            self.assertEqual(src.read_bytes(),orig)
            self.assertAlmostEqual(r['stats']['output_size'][0],.45,places=5)
            for key,url in state['files'].items():
                with app.get(url) as response:
                    self.assertEqual(response.status_code,200,key)
                    self.assertTrue(response.data)
            headers=dict(Origin='http://localhost')
            self.assertEqual(app.post('/api/jobs/out/open',headers=headers).status_code,409)
            # No GUI process is actually started during testing.
            project=run/'output'/'project.3mf'
            project.parent.mkdir()
            project.write_bytes(b'fixture')
            state['files']['project']='/api/jobs/out/project'
            dump(run/'status.json',state)
            with patch('bbs._exe_path',return_value='studio'),patch('server.subprocess.Popen') as launch:
                self.assertEqual(app.post('/api/jobs/out/open',headers=headers).status_code,200)
                self.assertEqual(launch.call_args.args[0],['studio',str(project)])
            state['status']='error'
            dump(run/'status.json',state)
            self.assertEqual(app.get('/api/jobs/out/project').status_code,404)

    def test_no_external_requests(self):
        app=server.app.test_client()
        self.assertEqual(app.get('/api/info',headers={'Host':'bad.invalid'}).status_code,403)
        self.assertEqual(app.post('/api/sample',headers={'Origin':'http://bad.invalid'}).status_code,403)
        self.assertEqual(app.get('/api/jobs/../../P2S.json').status_code,404)
        self.assertEqual(app.get('/api/jobs/dummy/status.json').status_code,404)
