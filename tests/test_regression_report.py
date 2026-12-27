"""Small deterministic fixtures. No real slicer, mesh or disk artefact needed."""
from copy import deepcopy
from html.parser import HTMLParser
import unittest

from regression.report import render


class Parse(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags=[]
        self.words=[]
        self.links=[]
        self.feed(html)
        self.close()
        self.text=" ".join(self.words)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag=="a":
            self.links.append(dict(attrs)["href"])

    def handle_data(self,data):
        self.words.append(data)


def sample():
    def metric(key,label,unit,old,new,total=None,reason=""):
        return dict(key=key,label=label,unit=unit,count=total,baseline=old,current=new,
                    delta=None if new is None or old is None else round(new-old,6),
                    status='regression' if reason else 'pass',reason=reason)

    prior=dict(
        status='regression',reasons=['锥尖最高覆盖点后退'],
        totals={
            'wall':dict(count=1193,before=268,current=1184,previous=1185,delta=-1,gained=1,lost=2),
            'gap':dict(count=300,before=0,current=0,previous=0,delta=0,gained=0,lost=0),
            'control':dict(count=300,before=300,current=300,previous=300,delta=0,gained=0,lost=0)},
        rows=[
            dict(key='2',plate=1,name='Step',status='pass',metrics=[
                metric('wall_hits','薄壁覆盖','点',160,160,160),
                metric('step_0.12','0.12 mm 阶梯','点',19,20,20)]),
            dict(key='8',plate=2,name='Pair',status='pass',metrics=[
                metric('wall_hits','薄壁覆盖','点',600,600,600),
                metric('gap_min_width','最小剩余间隙','mm',.196976,.196611),
                metric('gap_solid','实体封缝','点',0,0,300),
                metric('gap_three_hits','间隙三点覆盖','点',0,0,300)]),
            dict(key='10',plate=2,name='Tip',status='regression',metrics=[
                metric('wall_hits','薄壁覆盖','点',25,24,33,'新增 2 个薄壁缺失点'),
                metric('wall_misses','薄壁缺失','点',8,9,33),
                metric('tip_height','最高覆盖测点','mm',10.32,10.24,reason='锥尖最高覆盖点后退')])],
        details=[dict(id='10',kind='wall',change='新增缺失',xyz=[30.0,81.31,10.32],
                      previous=True,current=False,width=.12,status='regression')])
    fixed=deepcopy(prior)
    fixed['details']=[]
    fixed['rows'][1]['metrics'][1].update(baseline=.19761,delta=-.000999)
    return dict(status='regression',trigger='watch',id='mock_003',code_hash='a'*64,
                started_at='2026-12-27T11:40:00+08:00',elapsed_seconds=127.125,
                previous=dict(id='mock_002',code_hash='b'*64),
                reference=dict(id='V1.3',code_hash='c'*64),
                changed_files=['geometry.py','repair.py'],parameters={'max_passes':2},
                environment=dict(fixture_sha256='d'*64,manifest_sha256='e'*64,python='3.9.19',
                                 slicer='Bambu Studio',slicer_version='02.09.02.65'),
                source_files={'repair.py':'f'*64},reasons=['锥尖最高覆盖点后退'],
                comparison=prior,baseline_comparison=fixed,
                history=[dict(id='mock_002',status='pass',elapsed_seconds=113.5,
                              started_at='2026-12-26T11:40:00+08:00',code_hash='b'*64,
                              href='../mock_002/report.html',wall_hits=1185)])


class TestReport(unittest.TestCase):
    def test_two_references_have_distinct_metrics_and_event_directions(self):
        data=sample()
        original=deepcopy(data)
        html=render(data)
        self.assertEqual(data,original)
        self.assertEqual(html,render(data))
        page=Parse(html)
        for item in ('发现退化','固定 V1.3 基准','文件变更触发','mock_002',
                     '1,184','1,185','恢复 1','丢失 2','0.12 mm 阶梯',
                     '最小剩余间隙','0.196611','-0.000365','-0.000999','最高覆盖测点',
                     '10.32','-0.08','新增缺失','81.31','2 分 7.1 秒','02.09.02.65',
                     'max_passes','geometry.py','d'*64,'e'*64,'f'*64):
            self.assertIn(item,page.text)
        self.assertEqual(set(page.links),{'summary.json','measurements.json','repaired.3mf',
                                          '../mock_002/report.html'})
        self.assertNotIn('<script',html)
        self.assertIn('charset="utf-8"',html)

    def test_latest_uses_requested_subdirectory_and_supports_first_run(self):
        data=sample()
        data.update(previous=None,comparison=None,artifact_prefix='r_003/',status='pass',reasons=[])
        base=data['baseline_comparison']
        base.update(status='pass',reasons=[],rows=base['rows'][:2])
        data['history'][0]['href']='mock_002/report.html'
        result=Parse(render(data))
        self.assertIn('暂无对照',result.text)
        self.assertIn('r_003/repaired.3mf',result.links)
        self.assertIn('mock_002/report.html',result.links)
        self.assertIn('0.19761',result.text)

    def test_missing_tip_and_zero_measurements_are_distinguished(self):
        data=sample()
        for name in ('comparison','baseline_comparison'):
            data[name]['rows'][2]['metrics'][2].update(current=None,delta=None)
            data[name]['totals']['wall'].update(current=0,count=0)
        page=Parse(render(data))
        self.assertIn('未命中',page.text)
        self.assertNotIn('None',page.text)
        self.assertNotIn('nan%',page.text)

    def test_unfinished_or_incompatible_not_advertised_as_downloadable(self):
        for state,expected in [('running','运行中'),('error','运行失败'),
                               ('incompatible','不可比较'),('superseded','已有更新')]:
            with self.subTest(status=state):
                data=sample()
                data.update(status=state,comparison=None,baseline_comparison=None,
                            history=[],reasons=['原始测试工程暂时无法读取'])
                page=Parse(render(data))
                self.assertIn(expected,page.text)
                self.assertIn('原始测试工程暂时无法读取',page.text)
                self.assertEqual([],page.links)
        self.assertEqual(Parse(render({})).links,[])

    def test_drift_can_be_located_even_without_comparable_rows(self):
        data=sample()
        comp=data['comparison']
        comp.update(status='incompatible',reasons=['原片发生变化'],rows=[],totals={})
        comp['details'][0].update(change='原片覆盖变化',status='incompatible')
        data.update(status='incompatible',reasons=[],baseline_comparison=None)
        page=Parse(render(data))
        self.assertIn('原片覆盖变化',page.text)
        self.assertIn('无法归因',page.text)
        self.assertNotIn('repaired.3mf',page.links)

    def test_untrusted_history_links_text_and_commands_never_become_markup(self):
        data=sample()
        attack='</style><img src=x onerror="bad()"><script>alert(1)</script>'
        data.update(id=attack,changed_files=[attack],command=['C:/Python/mock.exe',attack],
                    parameters={'mode':attack},artifact_prefix='//remote/path/')
        data['comparison']['rows'][0]['name']=attack
        data['comparison']['details'][0]['change']=attack
        data['comparison']['details'][0]['status']=attack
        data['reasons']=[attack]
        data['environment']['slicer_version']=attack
        unsafe=['javascript:bad()','data:text/html,test','//evil/path','../../run/report.html',
                '../bad%2Ftest/report.html','report.html?next=bad','report.html" onclick="bad',
                r'..\host\report.html','C:/bad/report.html']
        data['history']=[dict(id=attack,href=href,status=attack,code_hash=attack) for href in unsafe]
        page=Parse(render(data))
        self.assertIn(attack,page.text)
        self.assertEqual(page.links,[])
        for tag,attrs in page.tags:
            self.assertNotIn(tag,{'script','img','iframe','link','form','base','object','svg','video','style-src'})
            self.assertFalse(any(key.startswith('on') for key in attrs))


if __name__=='__main__':
    unittest.main()

