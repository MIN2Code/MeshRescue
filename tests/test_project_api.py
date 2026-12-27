"""End-to-end in temporary storage. Real ZIP roundtrip and geometric repair, no printer."""
from pathlib import Path
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np

import bbs
import pipeline
import project3mf
import project_api as api
import project_work as pw
import project_profile
import server

from test_project3mf import external, obj, standard, MODEL
from test_app import box


class Synchronous:
    @staticmethod
    def submit(func,*args):
        func(*args)


def inline(folder,req):
    pipeline.dump(folder/'request.json',req)
    pw.worker(folder)


def archive(files):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as z:
        for k,v in files.items():
            z.writestr(k,v)
    return stream.getvalue()


def thin(i,dx):
    v,f=np.unique(box(dx).reshape(-1,3),axis=0,return_inverse=True)
    head=''.join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x,y,z in v)
    tail=''.join(f'<triangle v1="{x}" v2="{y}" v3="{z}"/>' for x,y,z in f.reshape(-1,3))
    return obj(i,'<mesh><vertices>'+head+'</vertices><triangles>'+tail+'</triangles></mesh>')


class Projects(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=pipeline.ROOT)
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for ctx in [patch.object(pw,'PROJECTS',self.root/'projects'),
                    patch.object(pw,'JOBS',self.root/'jobs'),
                    patch.object(server,'JOBS',self.root/'jobs'),
                    patch.object(api,'child',side_effect=inline),
                    patch.object(api,'queue',Synchronous())]:
            ctx.start()
            self.addCleanup(ctx.stop)
        self.app=server.app.test_client()
        self.headers=dict(Origin='http://localhost')

    def post(self,route,body=None):
        return self.app.post(route,headers=self.headers,json=body)

    def upload(self,data):
        res=self.app.post('/api/projects/upload?name=test.3mf',data=data,headers=self.headers)
        self.assertEqual(res.status_code,202)
        self.pid=res.json['id']
        self.route='/api/projects/'+self.pid
        self.path=pw.PROJECTS/self.pid
        return self.state()

    def state(self):
        return self.app.get(self.route).json

    def test_standard_oriented_repair_and_selective_backfill(self):
        data=archive({MODEL:standard(thin(9,.2)+thin(8,1.2),
              '<item objectid="9" transform="1 0 0 0 1 0 0 0 1 45 60 0"/><item objectid="8"/>')})
        initial=self.upload(data)
        self.assertEqual(initial['status'],'ready')
        self.assertFalse(initial['profile']['verify'])
        self.assertEqual(self.post(self.route+'/run',{'objects':['9'],'params':{'verify':True}}).status_code,400)
        self.assertEqual(self.post(self.route+'/run',{'objects':['9','9']}).status_code,400)
        src=self.post(self.route+'/prepare',{'object':'9'}).json['job']
        head=self.app.get('/api/jobs/'+src).json
        self.assertEqual(head['parent'],dict(project=self.pid,object='9'))
        with self.app.get(head['files']['flags']) as flags:
            self.assertEqual(flags.status_code,200)
        self.assertEqual(self.post('/api/jobs/'+src+'/run',{}).status_code,409)
        self.assertEqual(self.post(self.route+'/run',{'objects':['9','8'],'params':{'force':[0]}}).status_code,400)
        r=self.post(self.route+'/run',{'objects':['9','8'],'params':{'verify':False}})
        self.assertEqual(r.status_code,202)
        self.assertEqual(set(r.json['jobs']),{'9','8'})
        a,b=self.state()['objects']
        self.assertTrue(a['can_export'])
        self.assertFalse(b['can_export'])
        self.assertEqual(self.post(self.route+'/export',{'objects':['8']}).status_code,400)
        self.assertEqual(self.post(self.route+'/export',{'objects':['9'],'jobs':{'9':'old'}}).status_code,409)
        ok=self.post(self.route+'/export',{'objects':['9'],'jobs':{'9':a['job']}})
        self.assertEqual(ok.status_code,202)
        entry=self.state()['exports'][0]
        self.assertEqual(entry['id'],ok.json['export'])
        self.assertEqual(entry['objects'],['9'])
        with self.app.get(entry['url']) as content:
            self.assertEqual(content.status_code,200)
            output=self.root/'checked.3mf'
            output.write_bytes(content.data)
        self.assertEqual((self.path/'input.3mf').read_bytes(),data)
        manifest=project3mf.inspect_project(output)
        self.assertEqual(manifest['objects'][0]['build_translation_mm'],[45.,60.,0.])
        fixed,_=project3mf.load_mesh(output,manifest['objects'][0])
        control,_=project3mf.load_mesh(output,manifest['objects'][1])
        self.assertGreater(float(np.ptp(fixed[:,0])),.25)
        self.assertAlmostEqual(float(np.ptp(control[:,0])),1.2,places=4)
        with patch('bbs._exe_path',return_value='studio'),patch('project_api.subprocess.Popen') as proc:
            self.assertEqual(self.post(entry['url'].rsplit('/',1)[0]+'/open',{}).status_code,200)
            self.assertEqual(Path(proc.call_args.args[0][1]).suffix,'.3mf')
        with patch.object(api,'child',side_effect=RuntimeError('故意失败')):
            self.post(self.route+'/run',{'objects':['9'],'params':{'verify':False}})
        failed=self.state()['objects'][0]
        self.assertEqual(failed['status'],'error')
        self.assertEqual(failed['job'],a['job'])
        self.assertEqual(self.post(self.route+'/export',{'objects':['9']}).status_code,400)
        self.assertEqual(self.post(self.route+'/export',{'objects':['9'],'jobs':{'9':a['job']}}).status_code,202)
        self.assertEqual(len(self.state()['exports']),2)
        self.assertEqual(self.app.get('/api/projects').json['projects'][0]['id'],self.pid)

    def test_profile_slot_support_and_no_external_processing(self):
        files=external()
        cfg=pipeline.read(bbs.DEFAULT_PROFILE)
        cfg.update(post_process=["unused"],enable_support='1',layer_height='0.10',
                   filament_settings_id=['one','two'],wipe_tower_y=[1.,2.])
        files[bbs.CONFIG]=json.dumps(cfg)
        source=self.root/'setup.3mf'
        source.write_bytes(archive(files))
        doc=project3mf.inspect_project(source)
        result=project_profile.parse(source,doc)
        item=doc['objects'][0]
        self.assertTrue(result['verify'])
        self.assertEqual(item['layer_height'],.10)
        setup=project_profile.single(source,doc,item)
        self.assertEqual(setup.extruder,2)
        settings=bbs._settings(setup,'arachne',.10,.4)
        self.assertEqual(settings['enable_support'],'1')
        self.assertEqual(settings['post_process'],[])
        self.assertEqual(settings['wall_generator'],'arachne')
        self.assertTrue(any('后处理' in m for m in doc['warnings']))
        dest=self.root/'no-script.3mf'
        project3mf.export_project(source,{},dest,wall_modes={'9':'arachne'})
        with zipfile.ZipFile(dest) as z:
            self.assertEqual(json.loads(z.read(bbs.CONFIG))['post_process'],[])
        with zipfile.ZipFile(source) as z:
            self.assertEqual(json.loads(z.read(bbs.CONFIG))['post_process'],['unused'])

    def test_example_import_stop_resume_and_readonly(self):
        self.assertTrue(self.app.get('/api/info').json['thin_walls'])
        with self.app.get('/api/projects/example.3mf') as f:
            self.assertEqual(f.data,api.EXAMPLE.read_bytes())
        def stop_now(folder,req):
            (folder/'stop').touch()
            inline(folder,req)
        with patch.object(api,'child',side_effect=stop_now):
            pid=self.post('/api/projects/example',{}).json['id']
        self.pid=pid
        self.route='/api/projects/'+pid
        self.assertEqual(self.state()['scanned'],0)
        self.assertEqual(self.post(self.route+'/scan',{}).status_code,202)
        state=self.state()
        self.assertEqual((len(state['plates']),state['scanned']),(2,5))
        self.assertEqual(self.post(self.route+'/stop',{}).status_code,409)
        self.assertTrue(all(row['analysis'] for row in state['objects']))
        locked=archive({MODEL:standard(thin(9,.20),'<item objectid="9"/><item objectid="9"/>')})
        s=self.upload(locked)
        self.assertTrue(all(not row['editable'] for row in s['objects']))
        self.assertEqual(self.post(self.route+'/prepare',{'object':s['objects'][0]['id']}).status_code,400)

    def test_unknown_content_does_not_make_exports(self):
        with patch('project_api.traceback.print_exc'):
            s=self.upload(b'broken'*20)
        self.assertEqual(s['status'],'error')
        self.assertFalse(s['exports'])
        self.assertEqual(self.app.get(self.route+'/exports/'+pw.uid()+'/download').status_code,404)
        self.assertEqual(self.post(self.route+'/scan',{}).status_code,409)
        self.assertEqual(self.app.post('/api/projects/example',headers={'Origin':'https://unrelated.invalid'}).status_code,403)

    def test_busy_project_conflict(self):
        with patch.object(api,'enqueue'):
            state=self.upload(b'x'*200)
        self.assertEqual(state['status'],'importing')
        self.assertEqual(self.post(self.route+'/prepare',{'object':'4'}).status_code,409)
        api.recover(self.path,'中断')
        self.assertEqual(self.state()['status'],'error')

    def test_state_publish_retries_transient_reader(self):
        path=self.root/'status.json'
        replace=os.replace
        count=[]
        def transient(a,b):
            if not count:
                count.append(1)
                raise PermissionError('sharing violation')
            return replace(a,b)
        with patch.object(pipeline.os,'replace',side_effect=transient):
            pipeline.dump(path,{'state':'ok'})
        self.assertEqual(pipeline.read(path),{'state':'ok'})
