"""Headless interaction check for the standalone viewer. No printer or API calls.

Uses intercepted local fixtures, or --url for a read-only pass against a completed
demo. Add --model to test a real binary STL against the fixture API.
"""
import argparse
import json
import os
from pathlib import Path
import re
import struct

os.environ.setdefault("MKL_THREADING_LAYER","SEQUENTIAL")
import numpy as np
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def fixture(page, model):
    if model:
        source = model.read_bytes()
    else:
        import trimesh
        source = trimesh.creation.icosphere(subdivisions=3, radius=12).export(file_type='stl')
    count = struct.unpack_from('<I',source,80)[0]
    flags = np.zeros(count, np.uint8)
    saved = {}
    job = dict(id="demo",status="ready",name=model.name if model else "薄壁球.stl",
               stats=dict(faces=count,thin_area=19.56,size=[44.08,69.34,52.64]),
               files=dict(original="/original.stl", flags="/flags"))
    if model and (ROOT/'runs/scan.npz').is_file():
        with np.load(ROOT/'runs/scan.npz') as s:
            if len(s['f'])==count:
                flags[s['src'][s['width'] < .4]]=1
    else:
        flags[::13]=1
    def route(r):
        path = r.request.url.split('http://localhost:8787')[-1].split('?')[0]
        if path == '/api/info':
            return r.fulfill(json=dict(sample=True,bbs=True))
        if path in ('/api/sample','/api/upload'):
            return r.fulfill(json={'id':'demo'})
        if path == '/api/jobs/demo':
            return r.fulfill(json=job)
        if path == '/api/jobs/classic':
            single=json.loads(json.dumps(job))
            single['params']={'verify':True,'mode':'classic'}
            single['stats'].update(baseline_unavailable=True,missing=None,recovered=None,lost=None,
                                   samples=1600,remaining=12,first_layer_coverage=99.875)
            single['files'].update(layers='/classic-layers')
            return r.fulfill(json=single)
        if path == '/classic-layers':
            return r.fulfill(json={'z':[.2,.28,.36],'after':'/a/{i}'})
        if path == '/api/jobs/legacy':
            old=json.loads(json.dumps(job))
            old['params']={'verify':True,'mode':'classic'}
            for key in ('passes','selected_pass','biased_pairs','gap_risks','section_before','section_after',
                        'shape_guard','crease_before','crease_after','max_bend'):
                old['stats'].pop(key,None)
            return r.fulfill(json=old)
        if path == '/api/jobs/demo/run':
            saved.update(json.loads(r.request.post_data))
            job['params']=saved
            job['status']='done'
            job['files'].update(repaired='/fixed.stl', layers='/layers', report='/report')
            job['stats'].update(missing=6101,recovered=4502,lost=122,moved=12490,max_move=.18,
                                continuity_before=dict(split_layers=1,return_layers=2,first_z=.32),
                                continuity_after=dict(split_layers=0,return_layers=1,first_z=None),
                                passes=3,selected_pass=2,biased_pairs=1704,gap_risks=5,
                                section_before=62.89,section_after=94.02,
                                shape_guard=saved['shape_guard'],crease_before=2374,crease_after=0,max_bend=19.73,
                                output_size=[44.18,69.34,52.64])
            if saved['direction']=='inner':
                job['stats'].update(passes=2,selected_pass=0,biased_pairs=0,gap_risks=None,
                                    section_before=None,section_after=None,moved=0,max_move=0,
                                    crease_before=None,crease_after=None,max_bend=0,
                                    output_size=job['stats']['size'],recovered=0,lost=0)
            if not saved['verify']:
                job['files'].pop('layers')
                job['stats'].update(passes=1,selected_pass=1,missing=None)
            job['warnings']=['示例走线，仅用于测试。']
            flags[flags==1]=3
            return r.fulfill(json={'id':'demo'})
        if path=='/layers':
            return r.fulfill(json={'z':[0,.12,.24],'print_z':[.2,.32,.44],'before':'/b/{i}','after':'/a/{i}',
                'issues':[dict(side='before',kind='split',print_z=.32,xyz=[2,67,0],gap=.045),
                          dict(side='after',kind='return',print_z=.44,xyz=[3,68,0],gap=0)]})
        if path.startswith(('/b/','/a/')):
            return r.fulfill(body=struct.pack('<5f',-10,65,14,70,.5))
        if path=='/flags':
            return r.fulfill(body=flags.tobytes())
        if path in ('/original.stl','/fixed.stl'):
            return r.fulfill(body=source)
        asset=ROOT/'ui'/(path.lstrip('/') or 'index.html')
        return r.fulfill(path=str(asset)) if asset.is_file() else r.abort()
    page.route('**/*',route)
    return saved


def compare_views(page, live):
    button=page.locator('#compare')
    original=page.locator('[data-view=original]')
    fixed=page.locator('[data-view=fixed]')
    plain=page.locator('[data-view=plain]')
    expect(button).to_be_visible()
    def crop():
        # Centre of canvas only, away from overlays and camera buttons.
        box=page.locator('canvas').bounding_box()
        return page.screenshot(clip={'x':box['x']+box['width']/2-120,
                                     'y':box['y']+box['height']/2-120,'width':240,'height':240})
    if not live:
        before=crop()
    page.keyboard.down('Space')
    expect(button).to_have_attribute('aria-pressed','true')
    expect(original).to_have_attribute('aria-pressed','true')
    expect(page.locator('#legend')).to_be_hidden()
    if not live:
        gray=crop()
        assert before!=gray, "Colour labels should disappear in the original"
    page.keyboard.up('Space')
    expect(fixed).to_have_attribute('aria-pressed','true')
    if not live:
        assert before==crop(), "Releasing Space must restore the exact original camera and annotations"
        original.click()
        expect(button).to_be_hidden()
        assert gray==crop(), "The preview must display the original grey geometry"
    plain.click()
    page.keyboard.down('Space')
    expect(original).to_have_attribute('aria-pressed','true')
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    expect(plain).to_have_attribute('aria-pressed','true')
    page.keyboard.up('Space')
    page.locator('#target').focus()
    page.keyboard.down('Space')
    expect(button).to_have_attribute('aria-pressed','false')
    page.keyboard.up('Space')
    button.hover()
    page.mouse.down()
    expect(original).to_have_attribute('aria-pressed','true')
    page.mouse.move(300,300)
    page.mouse.up()
    expect(plain).to_have_attribute('aria-pressed','true')
    expect(button).to_have_attribute('aria-pressed','false')


def check(opt):
    errors=[]
    with sync_playwright() as api:
        expect.set_options(timeout=30000)
        browser=api.chromium.launch(channel=opt.browser, headless=True,
                                    args=['--enable-unsafe-swiftshader','--use-angle=swiftshader'])
        page=browser.new_page(viewport={'width':1366,'height':790})
        page.set_default_timeout(30000)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console',lambda m: print(m.type,m.text[:180]) if m.type in ('warning','error') else None)
        if not opt.url:
            saved=fixture(page,opt.model)
        else:
            # Never start a real repair or launch a desktop program from a UI test.
            states=[]
            page.on('response',lambda r:states.append(r) if re.search(r'/api/jobs/[a-z0-9_-]+$',r.url) else None)
            page.route('**/api/jobs/**/run',lambda r:r.abort())
            page.route('**/api/jobs/**/open',lambda r:r.abort())
            if not opt.scan:
                page.route('**/*',lambda r:r.continue_() if r.request.method=='GET' else r.abort())
        def snap(name):
            if opt.shots:
                page.wait_for_timeout(300)
                page.screenshot(path=Path(__file__).parent/('ui_'+name+'.png'))
        page.goto(opt.url or 'http://localhost:8787/')
        if not opt.url or opt.scan:
            expect(page.locator('#startSample')).to_be_visible()
            snap('intro')
            page.locator('#startSample').click()
            expect(page.locator('#run')).to_be_enabled()
            print("Scan",page.url,page.locator('#area').inner_text())
            snap('scan')
            page.locator('[data-mode=protect]').click()
            box=page.locator('canvas').bounding_box()
            for i in range(5):
                page.mouse.click(box['width']*(.40+.05*i),box['y']+.52*box['height'])
                if page.locator('#countProtect').inner_text()!='0':
                    break
            expect(page.locator('#countProtect')).not_to_have_text('0')
            snap('protect')
            page.locator('#undo').click()
            expect(page.locator('#countProtect')).to_have_text('0')
            page.keyboard.press('b')
            page.mouse.click(box['width']*(.40+.05*i),box['y']+.52*box['height'])
            expect(page.locator('#countForce')).not_to_have_text('0')
            if opt.scan:
                page.locator('#clear').click()
                expect(page.locator('#countForce')).to_have_text('0')
                assert not errors, errors
                browser.close()
                print('Live scan + brush passed')
                return
            page.locator('#target').fill('0.49')
            expect(page.locator('#mode')).to_have_value('classic')
            expect(page.locator('#max_passes')).to_have_value('3')
            expect(page.locator('#direction')).to_have_value('auto')
            expect(page.locator('#shape_guard')).to_be_checked()
            expect(page.locator('#shapeHint')).to_contain_text('少恢复')
            page.evaluate("""() => {
                const guard=document.getElementById('shape_guard');
                window.guardLocked=false;
                new MutationObserver(()=>{window.guardLocked ||= guard.disabled})
                  .observe(guard,{attributes:true,attributeFilter:['disabled']});
            }""")
            page.locator('#run').click()
        expect(page.locator('[data-view=paths]')).to_be_enabled()
        if opt.url:
            data=states[-1].json()
            params,stats=data.get('params',{}),data['stats']
            expect(page.locator('#max_passes')).to_have_value(str(params.get('max_passes',1)))
            expect(page.locator('#direction')).to_have_value(params.get('direction','symmetric'))
            expect(page.locator('#shape_guard')).to_be_checked(checked=params.get('shape_guard') is not False)
            expect(page.locator('#warnings p')).to_have_count(len(data.get('warnings',[])))
            if stats.get('shape_guard') is None and stats.get('max_bend') is None:
                expect(page.locator('#shapeRow')).to_be_hidden()
            if stats.get('shape_guard') is not None:
                expect(page.locator('#shapeStatus')).to_have_text('已开启' if stats['shape_guard'] else '未开启')
            if stats.get('max_bend') is not None:
                expect(page.locator('#maxBend')).to_have_text(f"最大面夹角变化 {stats['max_bend']:.2f}°")
            if stats.get('crease_before') is not None and stats.get('crease_after') is not None:
                expect(page.locator('#creases')).to_have_text(
                    f"{stats['crease_before']:,} → {stats['crease_after']:,} 条")
            if 'passes' in stats:
                selected=stats['selected_pass']
                choice=f'采用第 {selected} 轮' if selected else '保留原件'
                expect(page.locator('#passes')).to_have_text(f"已试 {stats['passes']} 轮，{choice}")
                if stats.get('section_before') is not None and stats.get('section_after') is not None:
                    expect(page.locator('#sectionRate')).to_have_text(
                        f"{stats['section_before']:.2f}% → {stats['section_after']:.2f}%")
                if stats.get('gap_risks') is not None:
                    expect(page.locator('#gaps')).to_have_text(f"{stats['gap_risks']:,} 个采样点")
                if stats.get('biased_pairs') is not None:
                    expect(page.locator('#biased')).to_have_text(f"{stats['biased_pairs']:,} 个采样点")
            print('Live',data['id'],page.locator('#passes').inner_text(),page.locator('#sectionRate').inner_text())
        snap('fixed')
        compare_views(page,opt.url)
        page.locator('[data-view=plain]').click()
        expect(page.locator('#legend')).to_be_hidden()
        page.keyboard.press("h")
        expect(page.locator('[data-view=fixed]')).to_have_attribute("aria-pressed","true")
        page.locator('#save').click()
        expect(page.locator('#save-stl')).to_be_visible()
        if opt.url:
            expect(page.locator('#openBBS')).to_be_visible()
        page.keyboard.press('Escape')
        if not opt.url:
            assert saved['target']==.49 and saved['force'] and not saved['protect']
            assert saved['mode']=='classic'
            assert saved['direction']=='auto' and saved['max_passes']==3
            assert saved['shape_guard'] is True and page.evaluate('window.guardLocked')
            expect(page.locator('#shape_guard')).to_be_enabled()
            expect(page.locator('#dims')).to_contain_text('44.18')
            expect(page.locator('#passes')).to_have_text('已试 3 轮，采用第 2 轮')
            expect(page.locator('#sectionRate')).to_have_text('62.89% → 94.02%')
            expect(page.locator('#biased')).to_contain_text('1,704')
            expect(page.locator('#gaps')).to_have_text('5 个采样点')
            expect(page.locator('#shapeStatus')).to_have_text('已开启')
            expect(page.locator('#maxBend')).to_have_text('最大面夹角变化 19.73°')
            expect(page.locator('#creases')).to_have_text('2,374 → 0 条')
        page.locator('[data-view=paths]').click()
        expect(page.locator('#compare')).to_be_hidden()
        expect(page.locator('#layerPanel')).to_be_visible()
        if opt.url and stats.get('baseline_unavailable'):
            expect(page.locator('#before')).to_be_disabled()
            expect(page.locator('#coverage')).to_be_hidden()
            expect(page.locator('#verified')).to_have_text('仅修复件已复切')
        else:
            page.locator('#before').click()
        page.locator('#next').click()
        expect(page.locator('#hints')).not_to_contain_text('正在读取')
        snap('paths')
        if not opt.url:
            expect(page.locator('#z')).to_have_text('平台 Z 0.44 mm')
            expect(page.locator('#splits')).to_have_text('1 → 0 层',timeout=2000)
            page.locator('#issueSelect').select_option('0')
            expect(page.locator('#z')).to_have_text('平台 Z 0.32 mm')
            expect(page.locator('#before')).to_have_attribute('aria-pressed','true')
            page.locator('#issueSelect').select_option('1')
            expect(page.locator('#after')).to_have_attribute('aria-pressed','true')
            page.locator('#centerline').check()
        page.locator('[data-view=original]').click()
        page.locator('[data-view=scan]').click()
        snap('scan2')
        page.locator('#shape_guard').click()
        expect(page.locator('#save')).to_be_disabled()
        expect(page.locator('#pending')).to_be_visible()
        page.locator('#target').fill('0.52')
        expect(page.locator('#save')).to_be_disabled()
        expect(page.locator('#pending')).to_be_visible()
        page.set_viewport_size({'width':390,'height':844})
        snap('mobile')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        if not opt.url:
            page.goto('http://localhost:8787/?job=classic')
            expect(page.locator('#run')).to_be_enabled()
            expect(page.locator('#verified')).to_have_text('仅修复件已复切',timeout=1500)
            expect(page.locator('#results')).to_contain_text('原件未生成走线')
            expect(page.locator('#results')).to_contain_text('1,588 / 1,600')
            expect(page.locator('#results')).to_contain_text('99.88%')
            for row in ('coverage','gapRow','sectionRow'):
                expect(page.locator('#'+row)).to_be_hidden()
            page.locator('[data-view=paths]').click()
            expect(page.locator('#before')).to_be_disabled()
            expect(page.locator('#after')).to_have_attribute('aria-pressed','true')
            expect(page.locator('#hints')).to_contain_text('走线宽度示意')
            page.locator('#next').click()
            expect(page.locator('#z')).to_have_text('模型 Z 0.36 mm')
            expect(page.locator('#hints')).to_contain_text('走线宽度示意')
            expect(page.locator('#notice')).to_be_hidden()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.goto('http://localhost:8787/?job=legacy')
            expect(page.locator('#run')).to_be_enabled()
            expect(page.locator('#max_passes')).to_have_value('1')
            expect(page.locator('#direction')).to_have_value('symmetric')
            expect(page.locator('#passRow')).to_be_hidden()
            expect(page.locator('#gapRow')).to_be_hidden()
            expect(page.locator('#shapeRow')).to_be_hidden()
            expect(page.locator('#creaseRow')).to_be_hidden()
            expect(page.locator('#shape_guard')).to_be_checked()
            page.locator('#shape_guard').uncheck()
            expect(page.locator('#shapeHint')).to_contain_text('鼓包或起折')
            page.locator('#mode').select_option('arachne')
            page.locator('#defaults').click()
            expect(page.locator('#mode')).to_have_value('classic')
            expect(page.locator('#shape_guard')).to_be_checked()
            expect(page.locator('#max_passes')).to_have_value('3')
            expect(page.locator('#direction')).to_have_value('auto')
            page.locator('#direction').select_option('inner')
            expect(page.locator('#directionHint')).to_contain_text('可见性')
            page.locator('#shape_guard').uncheck()
            page.locator('#max_passes').select_option('2')
            page.locator('#verify').uncheck()
            expect(page.locator('#max_passes')).to_be_disabled()
            expect(page.locator('#shape_guard')).to_be_enabled()
            expect(page.locator('#max_passes')).to_have_value('1')
            page.locator('#verify').check()
            expect(page.locator('#max_passes')).to_have_value('2')
            page.locator('#run').click()
            expect(page.locator('#passes')).to_have_text('已试 2 轮，保留原件')
            expect(page.locator('#save-stl')).to_have_text('保留的原始 STL')
            assert saved['direction']=='inner' and saved['max_passes']==2
            assert saved['shape_guard'] is False
            expect(page.locator('#gaps')).to_have_text('未评估')
            expect(page.locator('#sectionRate')).to_have_text('未评估')
            expect(page.locator('#shapeStatus')).to_have_text('未开启')
            expect(page.locator('#creaseRow')).to_be_hidden()
            expect(page.locator('#maxBend')).to_have_text('最大面夹角变化 0.00°')
            page.reload()
            expect(page.locator('#run')).to_be_enabled()
            expect(page.locator('#shape_guard')).not_to_be_checked()
            page.locator('#verify').uncheck()
            page.locator('#shape_guard').check()
            page.locator('#direction').select_option('symmetric')
            page.locator('#run').click()
            expect(page.locator('#verified')).to_have_text('未复切')
            assert not saved['verify'] and saved['max_passes']==1 and saved['direction']=='symmetric'
            assert saved['shape_guard'] is True
            expect(page.locator('#gapRow')).to_be_hidden()
            expect(page.locator('[data-view=paths]')).to_be_disabled()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        expect(page.locator('#notice')).to_be_hidden()
        assert not errors, errors
        browser.close()
    print('UI smoke passed')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',type=Path)
    parser.add_argument('--url')
    parser.add_argument('--scan',action='store_true')
    parser.add_argument('--browser',default='msedge')
    parser.add_argument('--shots',action='store_true')
    check(parser.parse_args())

