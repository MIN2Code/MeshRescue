"""Guard displacement with checks on the stored STL precision, in mm."""
import numpy as np
from scipy.spatial import cKDTree
from geometry import length


def collisions(vertices, faces):
    import pymeshlab as pm
    mesh = pm.MeshSet()
    mesh.add_mesh(pm.Mesh(vertex_matrix=vertices, face_matrix=faces))
    mesh.compute_selection_by_self_intersections_per_face()
    return mesh.current_mesh().face_selection_array().copy()


def check_normals(v, f, candidate):
    def cross(p):
        return np.cross(p[:,1]-p[:,0], p[:,2]-p[:,0])
    n0 = cross(v[f])
    n1 = cross(candidate[f])
    proj = np.einsum('ij,ij->i',n0,n1)
    return proj < .15*np.einsum('ij,ij->i',n0,n0)


def guard(s, v, report, *, baseline=None, progress=lambda msg:None, shape=None, taper=None):
    v0=s.v
    changed=np.any(v!=v0,axis=1)
    f=s.f[s.area>1e-14]
    involved=changed[f].any(axis=1)
    subset=f[involved]
    disp=v-v0
    weights=np.ones(len(v))
    # Exclude near-zero area polygons from the intersection test. They are
    # dropped on export. Keep all original drawing IDs in the source mesh.
    progress("检查原网格自交")
    if baseline is None:
        baseline = collisions(v0, f)
    report["input_intersection_faces"]=int(baseline.sum())
    active=np.flatnonzero(changed)

    def reduce_near(ids, radius):
        anchors=np.unique(ids)
        if len(anchors):
            dist=cKDTree(v0[anchors]).query(v0[active],distance_upper_bound=radius)[0]
            weights[active]*=np.minimum(1,dist/radius)
            weights[anchors]=0.

    if shape is not None:
        report["crease_before"],report["max_bend_before"]=shape.report(v)
    # Avoid disturbing existing crossings. An unchanged old crossing cannot
    # hide a new one if all original intersecting triangles remain fixed.
    reduce_near(f[baseline],.28)
    folds=0
    for i in range(5):
        for j in range(15):
            result=(v0+weights[:,None]*disp).astype('f4').astype(float)
            bad=check_normals(v0,subset,result)
            if not bad.any():
                break
            folds+=int(bad.sum())
            reduce_near(subset[bad],min(.65,.16+.06*j))
        else:
            raise ValueError('局部面翻转未收敛，请减小最大位移。')
        if shape is not None:
            progress("检查折角变化和尖端截面")
            shape.cap=np.minimum(shape.cap,weights*shape.initial_cap)
            shape.free[weights==0]=False
            result=shape.fit(result,subset,taper,report)
        progress(f"检查变形后的自交 · {i+1}")
        check=collisions(result,f)
        if not (check & ~baseline).any():
            report.update(fold_constraints=folds, safety_passes=i+1,
                          guarded_intersection_faces=int(check.sum()))
            return result
        reduce_near(f[check & ~baseline],.30+.15*i)
    raise ValueError('无法避免新增自交，已停止导出。请降低位移或保护冲突区。')
