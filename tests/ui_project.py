"""V1.3 desktop and phone exercise against a fully intercepted local 3MF API.

No server, desktop app, project upload or printer is required. Tests keep all
fixtures and request bodies in memory. Run with the FLYSIM environment.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

os.environ.setdefault("MKL_THREADING_LAYER","SEQUENTIAL")
from playwright.sync_api import sync_playwright, expect
import trimesh

ROOT=Path(__file__).resolve().parents[1]
BASE="http://localhost:8787"
CHECK="霜星 <img src=x onerror=alert(7)>.3mf"
PID="8b4fa6e34ac1fbc2013475dc"
DIR='/api/projects/'+PID


def row(oid,plate,name,risk='low',*,editable=True,verify=True):
    a=dict(method='按打印方向估算',risk=risk,thin_area=17.842,thin_percent=1.34,threshold_mm=.42,
           warnings=['不闭合的切面，已跳过部分采样'] if risk=='high' else [])
    return dict(id=str(oid),plate=str(plate),name=name,editable=editable,mode='classic',
                faces=2143002 if oid==45 else 428189,reason='' if editable else '多个组件共用网格',
                status='ready',job=None,source=None,verify=verify,analysis=a,stats=None,
                warnings=[],can_export=False,error='')


class Fixture:
    def __init__(self):
        self.calls=[]
        self.dropped=False
        self.jobs={}
        self.mesh=trimesh.creation.icosphere(subdivisions=3,radius=12)
        self.stl=self.mesh.export(file_type='stl')
        self.count=len(self.mesh.faces)
        self.rows=[
            row(45,1,'Hair_Back.stl','high'),row(47,1,'前发.stl','medium'),
            row(53,1,'Head.stl'),row(44,3,'耳饰 <img src=x onerror=alert(1)>.stl','low',verify=False),
            row(27,5,'Body_Up.stl','high'),row(7,5,'锁定的连接件.stl','unknown',editable=False),
            row(77,6,'Coat_1.stl','unknown',editable=False),
        ]
        self.rows[-1].update(status='pending',analysis=None,faces=13000023,reason='网格超过单件上限，仅抽查')
        self.rows[1].update(status='scanning',analysis=None)
        self.state=dict(id=PID,name=CHECK,status='scanning',stage='按打印盘筛查 2/7',progress=28,error='',
                        profile=dict(printer='Bambu Lab A1',nozzle=.4,mode='classic',layer_height=.12,support=True,
                                     verify=True,note='使用工程里的打印参数'),
                        plates=[dict(id=str(i),name=n,warnings=['两个零件投影重叠，请核对支撑'] if i==1 else [])
                                for i,n in enumerate(('头发与头部','空盘','装饰件','备用','躯干与配件','大衣'),1)],
                        objects=self.rows,exports=[],warnings=['只读件会随原工程保留。'],running_object='47')
        self.received={}
        self.index=0
        self.flip=False

    def ready(self,error=''):
        self.state.update(status='ready',progress=100,running_object=None,error=error,stage='常规件已筛查 · 还有 1 个超大件可选抽查')
        self.rows[1].update(analysis=row(47,1,'','medium')['analysis'])
        if self.rows[1]['status']=='scanning': self.rows[1].update(status='ready')

    def prepare(self,part,params=None):
        self.index+=1
        job='task'+str(self.index)
        stats=dict(faces=self.count,thin_area=3.812,size=[24,24,24],missing=None)
        record=dict(id=job,name=part['name'],status='ready',stats=stats,warnings=[],
                    files={'original':'/model.stl','flags':'/raw.flags'},params={})
        if params:
            record.update(status='done',params=params)
            record['files'].update(repaired='/model.stl',flags='/result.flags',report='/report.json')
            stats.update(moved=70,max_move=.14,selected_pass=1,shape_guard=True,max_bend=19.62)
            if params.get('verify'):
                record['files'].update(layers='/layers',project='/diagnostic.3mf')
                stats.update(missing=54,recovered=39,lost=1,remaining=16)
        self.jobs[job]=record
        return job

    def find(self,oid):
        return next(o for o in self.rows if o['id']==oid)

    def route(self,r):
        parsed=urlsplit(r.request.url)
        path=parsed.path
        assert parsed.netloc=='localhost:8787',r.request.url
        if r.request.method=='POST':
            if path=='/api/projects/upload':
                assert r.request.post_data_buffer==b'PKmock'
                self.dropped=True
                return r.fulfill(json={'id':PID},status=202)
            body=json.loads(r.request.post_data)
            self.calls.append((path,body))
            if path=='/api/projects/example':
                return r.fulfill(json={'id':PID},status=202)
            if path==DIR+'/stop':
                self.ready()
            elif path==DIR+'/scan':
                self.state.update(stage='抽查结束')
                self.rows[-1].update(status='ready',analysis=dict(risk='medium',method='截面抽查',
                  thin_area=None,thin_count=43,sampled_layers=21,valid_layers=18,warnings=[]))
            elif path==DIR+'/prepare':
                o=self.find(body['object'])
                o['source']=self.prepare(o)
                return r.fulfill(json={'id':PID,'job':o['source']},status=202)
            elif path==DIR+'/run':
                self.received=body
                jobs={}
                for oid in body['objects']:
                    part=self.find(oid)
                    assert not body['params']['verify'] or part['verify']
                    assert part['editable']
                    if not part.get('source'):part['source']=self.prepare(part)
                    job=jobs[oid]=self.prepare(part,body['params'])
                    part.update(job=job,status='done',can_export=True,stats=self.jobs[job]['stats'])
                return r.fulfill(json={'id':PID,'jobs':jobs},status=202)
            elif path==DIR+'/export':
                if self.flip:
                    self.ready(error='输出目录可用空间不足')
                    return r.fulfill(json={'id':PID,'export':'failed'},status=202)
                assert body['jobs']=={oid:self.find(oid)['job'] for oid in body['objects']}
                entry=dict(id='copy1',objects=body['objects'],name='霜星_修复_01.3mf',
                           plate_review=dict(status='review',plates=[dict(plate='1',status='review',
                              message='测试底筏',objects=[dict(name='测试件',split_layers=2,return_layers=3,raft_lift_mm=.50)])]),
                           url='/outputs/plate.3mf',created='2026-12-27T10:23:00+08:00')
                self.state['exports'].append(entry)
                self.state.update(error='',stage='工程副本已生成')
                return r.fulfill(json={'id':PID,'export':'copy1'},status=202)
            elif path==DIR+'/exports/copy1/open':
                return r.fulfill(json={'ok':True})
            else:
                raise AssertionError('Unexpected POST: '+path)
            return r.fulfill(json={'id':PID},status=202)
        if path=='/api/info':return r.fulfill(json={'bbs':True,'sample':False,'thin_walls':True,'regression':'pass'})
        if path=='/api/projects':return r.fulfill(json={'projects':[self.state]})
        if path==DIR:return r.fulfill(json=self.state)
        if path.startswith('/api/jobs/'):return r.fulfill(json=self.jobs[path.split('/')[-1]])
        if path=='/model.stl':return r.fulfill(body=self.stl)
        if path.endswith('.flags'):return r.fulfill(body=bytes([0,1,0,3] if path=='/result.flags' else [0,1,0,1])*(self.count//4))
        if path=='/layers':return r.fulfill(json={'before':'/a/{i}','after':'/b/{i}','z':[.2,.32],'print_z':[.2,.32]})
        if path.startswith(('/a/','/b/')):return r.fulfill(body=b'')
        asset=(ROOT/'ui'/(path.lstrip('/') or 'index.html')).resolve()
        if (ROOT/'ui') in asset.parents and asset.is_file():return r.fulfill(path=str(asset))
        return r.fulfill(status=404,json={'error':'文件不存在'})


def test_project_ui(visual=False):
    mock=Fixture()
    errors=[]
    expect.set_options(timeout=8000)
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge',headless=True,
                args=['--enable-unsafe-swiftshader','--use-angle=swiftshader'])
        page=browser.new_page(viewport={'width':1400,'height':860})
        page.set_default_timeout(8000)
        page.route('**/*',mock.route)
        page.on('pageerror',lambda e:errors.append(str(e)))
        def dialog(d):
            if d.type=='confirm' and 'Bambu Studio' in d.message:d.accept()
            else:errors.append(d.message);d.dismiss()
        page.on('dialog',dialog)
        q=page.locator
        def snap(name):
            if visual:
                print('snap',name,base64.b64encode(page.screenshot(type='jpeg',quality=80)).decode(),flush=True)
        def plate(n):
            q(f'[data-plate="{n}"]').click()
        def pick(oid):
            return q(f'input[data-key="pick-{oid}"]')
        def write(oid):
            return q(f'input[data-key="write-{oid}"]')
        page.goto(BASE)
        expect(q('#stl')).to_have_attribute('accept','.stl,.3mf')
        expect(q('#example')).to_be_visible()
        expect(q('#thinTest a[download]')).to_have_attribute('href','/api/projects/example.3mf')
        expect(q('#regression')).to_be_visible()
        expect(q('#regression')).to_have_text('回归报告 · 通过')
        expect(q('#regression')).to_have_attribute('href','/regression/latest.html')
        q('#stl').set_input_files(dict(name='Frost.3mf',mimeType='application/octet-stream',buffer=b'PKmock'))
        expect(q('#projectBoard')).to_be_visible()
        expect(q('#projectProgress')).to_be_visible()
        expect(q('#partRows tr')).to_have_count(7)
        assert mock.dropped
        assert not q('#projectBoard img').count()
        expect(q('#projectName')).to_have_text(CHECK)
        expect(q('#layer_height')).to_have_value('0.12 mm')
        expect(q('#layer_height')).to_be_disabled()
        expect(q('#max_passes')).to_have_value('2')
        expect(q('#mode')).to_have_value('project')
        expect(q('#verify')).to_be_checked()
        pick(45).check()
        expect(q('#run')).to_be_disabled()
        expect(pick(77)).to_be_disabled()
        snap('scanning')
        q('#scanControl').click()
        expect(q('#scanControl')).to_have_text('抽查大件')
        expect(q('#run')).to_be_enabled()
        plate(2)
        expect(q('#noParts')).to_contain_text('空盘')
        plate(5)
        q('#selectParts').check()
        expect(pick(27)).to_be_checked()
        expect(pick(7)).not_to_be_checked()
        page.reload()
        expect(q('[data-plate="5"]')).to_have_attribute('aria-pressed','true')
        expect(pick(27)).to_be_checked()
        plate(1)
        expect(pick(45)).to_be_checked()
        plate(3)
        pick(44).check()
        expect(q('#repairScope')).to_contain_text('分批')
        expect(q('#run')).to_be_disabled()
        pick(44).uncheck()
        expect(q('#run')).to_be_enabled()
        plate('')
        q('#run').click()
        expect(write(27)).to_be_enabled()
        assert set(mock.received['objects'])=={'27','45'}
        assert mock.received['params']['mode']=='project'
        assert mock.received['params']['max_passes']==2
        assert not set(mock.received['params']).intersection({'layer_height','force','protect'})
        expect(write(27)).not_to_be_checked()
        write(27).check()
        snap('results')
        q('#scanControl').click()
        expect(q('#scanControl')).to_be_hidden()
        expect(q('[data-object="77"]')).to_contain_text('43 个窄点')
        q('button[data-inspect="47"]').click()
        expect(q('[data-view=scan]')).to_have_attribute('aria-pressed','true')
        expect(q('#projectBack')).to_be_visible()
        expect(q('#run')).to_be_enabled()
        q('[data-mode=protect]').click()
        box=q('canvas').bounding_box()
        page.mouse.click(box['width']/2,box['y']+box['height']/2)
        expect(q('#countProtect')).not_to_have_text('0')
        q('#mode').select_option('arachne')
        q('#run').click()
        expect(q('[data-view=paths]')).to_be_enabled()
        assert mock.received['objects']==['47'] and mock.received['params']['protect']
        assert mock.received['params']['mode']=='arachne'
        q('#save').click()
        expect(q('#save-project')).to_be_hidden()
        expect(q('#openBBS')).to_be_hidden()
        page.keyboard.press('Escape')
        q('[data-view=paths]').click()
        expect(q('#layerPanel')).to_be_visible()
        expect(q('#writeOne')).to_be_visible()
        q('#writePart').check()
        page.reload()
        expect(q('#writePart')).to_be_checked()
        foreign=mock.find('27')['job']
        page.goto(BASE+'/?project='+PID+'&part=47&job='+foreign)
        expect(q('#partHint')).to_contain_text('最新记录')
        expect(q('#run')).to_be_enabled()
        assert 'job='+mock.find('47')['job'] in page.url
        assert foreign not in page.url
        q('#projectBack').click()
        expect(write(47)).to_be_checked()
        expect(write(27)).to_be_checked()
        expect(write(45)).not_to_be_checked()
        q('#exportProject').click()
        expect(q('#dialogBody')).to_contain_text('整盘')
        expect(q('#verifyPlates')).to_be_checked()
        q('#dialogActions .primary').click()
        expect(q('#dialogTitle')).to_have_text('新工程已生成')
        assert mock.calls[-1][1]['verify_plates']
        expect(q('#dialogBody')).to_contain_text('断线 2 层')
        expect(q('#dialogBody')).to_contain_text('折返 3 层')
        expect(q('#dialogBody')).to_contain_text('底筏 0.50 mm')
        expect(q('#dialogBody a')).to_have_attribute('href',BASE+'/outputs/plate.3mf')
        assert set(mock.calls[-1][1]['objects'])=={'27','47'}
        q('#dialogBody button').click()
        expect(q('#projectDialog')).to_be_hidden()
        assert mock.calls[-1][0].endswith('/exports/copy1/open')
        mock.flip=True
        q('#exportProject').click()
        q('#dialogActions .primary').click()
        expect(q('#projectMessage')).to_contain_text('空间不足')
        expect(q('#exportProject')).to_be_enabled()
        q('#recent').click()
        expect(q('#dialogBody .project-line')).to_have_count(1)
        page.keyboard.press('Escape')
        mock.find('47').update(status='error',error='原件表面异常',warnings=['旧结果尚可查看。'])
        page.reload()
        expect(q('[data-object="47"]')).to_contain_text('原件表面异常')
        expect(write(47)).not_to_be_checked()
        q('#partSearch').fill('Hair')
        expect(q('#partRows tr')).to_have_count(1)
        q('#partSearch').fill('')
        page.set_viewport_size({'width':390,'height':844})
        snap('mobile')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        q('#partFilter').select_option('error')
        expect(q('#partRows tr')).to_have_count(3)
        mock.state['profile']['verify']=False
        page.reload()
        expect(q('#verify')).to_be_disabled()
        expect(q('#verify')).not_to_be_checked()
        page.goto(BASE)
        q('#example').click()
        expect(q('#profileNote')).to_contain_text('双薄片')
        assert mock.calls[-1][0]=='/api/projects/example'
        assert not errors,errors
        browser.close()
    print('3MF project UI smoke passed')


if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--visual',action='store_true',help='Emit in-memory screenshot bytes for local review')
    test_project_ui(args.parse_args().visual)

