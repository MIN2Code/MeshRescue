"""Regression tests for the bounded passes and preserving the winning geometry."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import numpy as np

import geometry as g
import feedback
from repair import select, grade
from pipeline import compare, parameters
from test_app import box


class FeedbackTest(unittest.TestCase):
    def test_retry_only_after_local_rollback(self):
        s=g.scan(box(.25))
        originally_missing=np.array([True,False,False,False])
        plan=feedback.Feedback(s,originally_missing,None,.45,.18)
        reached=np.array([True,False,True,True])
        plan.update(reached,None)
        plan.plan(2,'auto',None)
        np.testing.assert_array_equal(plan.active,originally_missing)
        plan.update(reached,None)
        plan.plan(3,'auto',None)
        np.testing.assert_array_equal(plan.active,[True,True,False,False])
        np.testing.assert_array_equal(plan.missing,originally_missing)

    def test_gap_closure_keeps_previous_round_exclusion(self):
        s=g.scan(box(.25))
        sec=Mock()
        sec.grid=np.array([[0.,0.,0.,.35,.1,0.,1.,2.]])
        sec.gap=np.array([True])
        sec.base=np.array([False])
        plan=feedback.Feedback(s,np.ones(4,bool),sec,.45,.18)
        plan.update(np.ones(4,bool),np.array([True]))
        plan.update(np.ones(4,bool),np.array([False]))
        cap,_,_=plan.plan(3,'auto',None)
        self.assertEqual(cap[np.argmin(g.length(s.v))],0.)
        self.assertEqual(cap.max(),.18)

    def test_settings(self):
        self.assertEqual(parameters({},12)['max_passes'],3)
        self.assertEqual(parameters({'verify':False},12)['max_passes'],1)
        for value in [False,0,4,None,'1',2.5]:
            with self.assertRaises(ValueError):
                parameters(dict(max_passes=value),12)
        with self.assertRaises(ValueError):
            parameters(dict(direction='unknown'),12)

    def test_midpoint_chords_and_mismatch(self):
        s=g.scan(box(.2))
        probes=np.array([[.1,4.,1.,.2,.05,0,0,1],
                         [.1,7.,1.,.2,.02,0,0,1],
                         [2.,3.,1.,.2,.05,0,0,1]])
        c=feedback.backproject(s,probes,.45)
        self.assertEqual(len(c.a),1)
        np.testing.assert_allclose(c.extra,.25)
        self.assertFalse(np.intersect1d(s.f[c.a],s.f[c.b]).size)
        # A chord contributes even when a face-center ray was not a candidate.
        v,_=g.propose(s,missing=np.zeros(len(s.src),bool),cross=c)
        self.assertGreater(np.ptp(v[:,0]),.2)
        v,_=g.propose(s,missing=np.zeros(len(s.src),bool),cross=c,protect=list(range(len(s.f))))
        np.testing.assert_array_equal(v,s.v)

    def test_local_rollback_and_boost(self):
        s=g.scan(box(.2))
        cap,boost=feedback.residual_limits(s,s.mid[:1],s.v[:1],target=.45,turn=3,max_move=.18)
        self.assertEqual(cap[0],0)
        self.assertEqual(cap.max(),.18)
        self.assertAlmostEqual(boost[0],.15)
        self.assertTrue((boost<=.15+1e-9).all())
        v,_=g.propose(s,limit=cap,boost=boost)
        self.assertTrue((g.length(v-s.v)<=cap+1e-6).all())

    def test_gap_penalty_and_regression(self):
        stats=dict(recovered=12,lost=3,missing=20,missing_area_mm2=10,remaining_area_mm2=9)
        audit=dict(wall_010_040=dict(count=30,gained=11,lost=1),gap_020_060=dict(gained=0))
        self.assertGreater(grade(stats,audit),0)
        audit["gap_020_060"]["gained"]=2
        self.assertLess(grade(stats,audit),0)
        self.assertLess(grade(dict(stats,remaining_area_mm2=12),None),0)

    def selection(self,outputs):
        s=g.scan(box(.25))
        params=parameters(dict(direction="symmetric",max_passes=len(outputs)),12)
        original=Mock()
        original.offset_for.return_value=np.zeros(3)
        plan=feedback.Feedback(s,np.array([1,1,1,0],bool),None,.45,.18)
        def candidate(s,p,turn,*args):
            v=s.v.copy()
            v[:,0]+=turn*.01
            return v,s.f,np.full(len(v),turn*.01),dict(chords=0,raised_targets=0,rollback_zones=0,
                    boundary_edges=0,multi_edges=0),dict(moved=len(v),max_move=turn*.01,biased_pairs=0)
        tools=[]
        for values in outputs:
            obj=Mock()
            obj.covered.return_value=np.array(values,bool)
            tools.append(obj)
        with tempfile.TemporaryDirectory() as folder,patch('repair.detailed_candidate',side_effect=candidate),\
             patch('repair.bbs.slice_stl',side_effect=[Path(str(i)) for i in range(1,len(tools)+1)]),\
             patch('repair.Toolpath.from_gcode',side_effect=tools):
            best,history,why=select(s,params,Path(folder),Path('original.stl'),original,Path('original.gcode'),
                                   plan,None,None,np.zeros(len(s.f),bool),None,lambda *args:None,compare)
            if best.turn:
                self.assertAlmostEqual(g.load_stl(best.stl)[:,:,0].min(),best.turn*.01)
            return best,history,why

    def test_reject_last_and_preserve_exact_artifacts(self):
        best,history,_=self.selection([[1,0,0,1],[1,1,0,1],[1,0,0,0]])
        self.assertEqual(len(history),3)
        self.assertEqual(best.turn,2)
        self.assertEqual(best.gcode,Path('2'))

    def test_regression_returns_original(self):
        best,_,_=self.selection([[0,0,0,0]])
        self.assertEqual(best.turn,0)
        self.assertEqual(best.stl,Path('original.stl'))

    def test_early_exit_after_full_recovery(self):
        best,history,_=self.selection([[1,1,1,1],[0,0,0,0]])
        self.assertEqual(len(history),1)
        self.assertEqual(best.turn,1)
