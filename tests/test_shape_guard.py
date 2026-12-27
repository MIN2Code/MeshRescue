import unittest
from types import SimpleNamespace

import numpy as np
from shape_guard import ShapeGuard, hinges, shape_stats, angle, wrap
import geometry
import taper
from test_app import box


def pair():
    # Two nearly coplanar triangular slivers sharing their 8 mm side.
    v=np.array([[0.,0.,1.],[8.,0.,1.],[.22,.017,1.],[.2,-.125,1.],
                [0.,0.,0.],[0.,0.,2.]],dtype=np.float32).astype(float)
    f=np.array([[0,1,2],[1,0,3]],np.int32)
    return SimpleNamespace(v=v,f=f,area=np.array([.068,.5]),
                           bounds=np.array([v.min(0),v.max(0)]))


class ShapeTests(unittest.TestCase):
    def test_directed_gradient(self):
        s=pair()
        h=hinges(s.f,len(s.v))
        self.assertEqual(h.shape,(1,4))
        q=s.v.copy()
        q[2,2]+=.054
        t,grad=angle(q,h,True)
        for i,vertex in enumerate(h[0]):
            for j in range(3):
                q[vertex,j]+=1e-7
                change=wrap(t-angle(q,h))/1e-7
                self.assertAlmostEqual(change[0],grad[0,i,j],delta=.00015)
                q[vertex,j]-=1e-7

    def test_slivers_keep_their_shallow_crease(self):
        s=pair()
        raw=s.v.copy()
        raw[2,2]+=.1
        raw[3,2]+=.11
        cap=np.full(len(s.v),.18)
        hard=np.zeros(len(s.v),bool)
        hard[3]=True
        q=ShapeGuard(s,raw,cap,hard)
        self.assertGreater(q.report(raw)[1],90)
        clean=q.fit(raw,s.f,SimpleNamespace(adjust=lambda v:v),{})
        self.assertEqual(q.report(clean)[0],0)
        self.assertLess(q.report(clean)[1],20)
        np.testing.assert_array_equal(clean[[0,1,3]],s.v[[0,1,3]])

    def test_flat_wall_and_base(self):
        s=geometry.scan(box(.25))
        raw,lock=geometry.propose(s)
        q=ShapeGuard(s,raw,np.full(len(s.v),.18),lock)
        clean=q.fit(raw,s.f,taper.analyze(s),{})
        np.testing.assert_array_equal(raw,clean)
        np.testing.assert_array_equal(clean[:,2],s.v[:,2])
        self.assertEqual(shape_stats(s.v,clean,s.f)['above20'],0)

    def test_unpaired_edges_have_no_false_dihedral(self):
        s=pair()
        self.assertFalse(len(hinges(s.f[:1],len(s.v))))
        self.assertFalse(len(hinges(np.vstack((s.f,[1,0,4])),len(s.v))))
        self.assertFalse(len(hinges(np.array([[0,1,2],[0,1,3]]),len(s.v))))

    def test_signed_reversal_is_guarded_even_if_absolute_value_is_identical(self):
        s=pair()
        s.v[2,2]=1.017
        v=s.v.copy()
        v[2,2]=.983
        limit=np.full(len(v),.18)
        q=ShapeGuard(s,v,limit,np.zeros(len(v),bool))
        self.assertLess(q.report(v)[1],.001)
        self.assertGreater(np.rad2deg(q.deviations(v)).max(),89.)
        clean=q.fit(v,s.f,SimpleNamespace(adjust=lambda x:x),{})
        self.assertLess(np.rad2deg(q.deviations(clean)).max(),20.)

    def test_shared_fixed_corner_does_not_lock_other_three(self):
        s=geometry.scan(box(.25))
        j=np.full(len(s.v),np.inf)
        j[s.f[0,0]]=0
        v,lock=geometry.propose(s,joint=j)
        self.assertEqual(lock.sum(),1)
        np.testing.assert_array_equal(v[lock],s.v[lock])
        self.assertTrue((v[~lock]!=s.v[~lock]).any())

    def test_mating_locks_survive_no_rays_for_hole_repair(self):
        s=geometry.scan(box(3))
        self.assertEqual(len(s.src),0)
        joint=np.full(len(s.v),np.inf)
        joint[s.f[0]]=0.
        v,lock=geometry.propose(s,joint=joint)
        np.testing.assert_array_equal(lock,joint==0)
        np.testing.assert_array_equal(v,s.v)
