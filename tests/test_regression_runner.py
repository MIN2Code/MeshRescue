import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

from regression import runner as r, versions as v, watch
from server import app


class Runs(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=v.ROOT)
        self.addCleanup(tmp.cleanup)
        ctx=patch.object(v,'RUNS',Path(tmp.name))
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_baseline(self):
        baseline=v.baseline()
        self.assertEqual(baseline['totals']['wall']['after_hits'],1185)
        self.assertEqual(baseline['totals']['control']['after_hits'],300)
        self.assertEqual(baseline['totals']['gap']['after_hits'],0)
        self.assertEqual(r.seed()['code_hash'],v.fingerprint(r.seed()['source_files']))
        self.assertIn('repair.py',v.names())
        self.assertIn('geometry.py',v.names())
        self.assertNotIn('server.py',v.names())

    def test_lock_released(self):
        self.assertFalse(watch.alive())
        with v.Lock(v.RUNS/'watch.lock'):
            self.assertTrue(watch.alive())
        self.assertFalse(watch.alive())

    def test_debounce(self):
        d=watch.Debounce(8)
        self.assertFalse(d.ready('A',0))
        self.assertFalse(d.ready('B',7))
        self.assertFalse(d.ready('B',14))
        self.assertTrue(d.ready('B',15))
        d.sent='B'
        self.assertFalse(d.ready('B',40))
        self.assertFalse(d.ready('C',41))
        self.assertTrue(d.ready('C',49))

    def test_prev_measured_not_last_failed_or_repeat(self):
        a=dict(id='A',status='pass',code_hash='a')
        b=dict(id='B',status='regression',code_hash='b')
        c=dict(id='C',status='error',code_hash='c')
        x=dict(id='X',status='incompatible',code_hash='x')
        self.assertIs(r.previous([x,c,b,a],'c',None),b)
        self.assertIs(r.previous([b,a],'b',None),a)
        self.assertIsNone(r.previous([a],'a',None))

    def test_snapshots_are_distinct_and_ignore_repeated_edits(self):
        tree=v.capture()
        first=watch.submit(tree,'watch')
        self.assertIsNone(watch.submit(tree,'watch'))
        original=tree['geometry.py']
        tree['geometry.py']+=b'\n# different code\n'
        second=watch.submit(tree,'watch')
        with zipfile.ZipFile(first/'source.zip') as snap:
            self.assertEqual(snap.read('geometry.py'),original)
        self.assertNotEqual(first,second)
        self.assertEqual(v.read(second/'input.json')['code_hash'],v.make_input(tree)['code_hash'])
        tree['geometry.py']=original
        self.assertIsNotNone(watch.submit(tree,'watch'))

    def test_drift_does_not_call_slicer(self):
        tree=v.capture()
        tree[v.MANIFEST]+=b' '
        d=watch.submit(tree,'watch')
        with patch('regression.runner.measure') as measure:
            self.assertEqual(r.drain(),3)
        measure.assert_not_called()
        self.assertEqual(v.read(d/'summary.json')['status'],'incompatible')
        self.assertEqual(v.read(v.RUNS/'latest.json')['id'],d.name)

    def test_measure_failure_does_not_advance_previous(self):
        job=watch.submit(v.capture(),'manual')
        with patch('regression.runner.measure',side_effect=RuntimeError('test error')):
            self.assertEqual(r.drain(),2)
        self.assertIn('test error',v.read(job/'summary.json')['reasons'])
        self.assertIsNone(r.previous(list(r.history()),'new',None))
        self.assertIsNotNone(watch.submit(v.capture(),'watch'))

    def test_invalid_input_releases_queue_and_can_retry(self):
        tree=v.capture()
        job=watch.submit(tree,'watch')
        (job/'input.json').write_bytes(b'{')
        self.assertEqual(r.drain(),2)
        self.assertEqual(v.read(job/'summary.json')['status'],'error')
        self.assertFalse((job/'queued.json').exists())
        self.assertIsNotNone(watch.submit(tree,'watch'))

    def test_parameter_drift_is_not_cached_or_sliced(self):
        tree=v.capture()
        req=v.make_input(tree)
        v.persist(v.RUNS/'latest.json',{**req,'status':'pass'})
        self.assertIsNone(watch.submit(tree,'watch'))
        with patch.dict(v.CONFIG,{'max_move':.17}), patch('regression.runner.measure') as measure:
            job=watch.submit(tree,'watch')
            self.assertNotEqual(v.read(job/'input.json')['test_hash'],req['test_hash'])
            self.assertEqual(r.drain(),3)
            measure.assert_not_called()
        self.assertIn('修复参数',v.read(job/'summary.json')['reasons'][0])

    def test_manual_check_reuses_matching_finished_result_and_returns_failure(self):
        from regression.__main__ import main
        latest={**v.make_input(v.capture()),'id':'finished','status':'regression'}
        v.persist(v.RUNS/'latest.json',latest)
        with patch('sys.argv',['regression','--if-changed']), patch('regression.runner.measure') as measure:
            self.assertEqual(main(),1)
            measure.assert_not_called()

    def test_new_regression_never_overrides_fixed_anchor(self):
        good={'status':'pass'}
        bad={'status':'regression'}
        incompatible={'status':'incompatible'}
        self.assertEqual(r.verdict(good,bad),'regression')
        self.assertEqual(r.verdict(bad,good),'regression')
        self.assertEqual(r.verdict(good,good,['warning']),'regression')
        self.assertEqual(r.verdict(incompatible,bad),'incompatible')

    def test_report_route_only_allows_public_artifacts(self):
        web=app.test_client()
        run='20261227-000000-123456-0123456789-0abcf'
        for path in [run+'/source.zip',run+'/run.log',run+'/input.json',
                     'watch.log','..%2f..%2fexample','fake/report.html']:
            self.assertEqual(web.get('/regression/'+path).status_code,404)
        self.assertEqual(web.post('/regression/latest.html',headers={'Origin':'http://localhost'}).status_code,405)

    def test_incomplete_record_is_a_failure_not_a_baseline(self):
        job=watch.submit(v.capture(),'manual')
        v.persist(job/'summary.json',dict(id=job.name,status='running',code_hash='A'))
        self.assertEqual(r.drain(),2)
        self.assertEqual(v.read(job/'summary.json')['status'],'error')
        self.assertFalse((job/'queued.json').exists())
