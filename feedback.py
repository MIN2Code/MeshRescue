"""Back-project residual horizontal wall chords, always on the original STL."""
from dataclasses import dataclass
import numpy as np
from scipy.spatial import cKDTree
import geometry as geo
from audit import _probes, _status, summarize


@dataclass
class Chords:
    a: np.ndarray
    b: np.ndarray
    axis: np.ndarray
    share: np.ndarray
    extra: np.ndarray
    weight: np.ndarray
    cap: np.ndarray
    rows: np.ndarray = None


class Sections:
    """Reusable, identically registered comparison grid for every candidate."""
    def __init__(self, s, original, step=.1):
        self.offset=original.offset_for(s.bounds)
        z=(original.z-original.heights/2)-self.offset[2]
        self.step=step
        self.grid,self.excluded,self.empty=_probes(s.v[s.f],z,step)
        self.original=original
        self.base=self.hits(original)
        self.gap=self.grid[:,6]==1

    def hits(self,tool):
        return _status(tool,self.offset,self.grid,.04)

    def summary(self,tool,hits):
        return summarize(self.grid,self.base,hits,self.original,tool,self.step,.04,
                         self.excluded,self.empty)


def backproject(s, rows, target, sides=None, inner=False, *, region=None):
    """Turn missing XY intervals into new opposite triangle constraints.

    Confirm the two faces by ray casting from the solid midpoint. Reject
    tangencies, inconsistent winding, spurious hits and mismatched contours.
    """
    if not len(rows):
        return None
    import open3d as o3d
    mid=rows[:,:3]
    delta=np.column_stack((rows[:,4:6],np.zeros(len(rows))))
    axis=geo.unit(delta)
    half=2*geo.length(delta)
    scene=o3d.t.geometry.RaycastingScene(nthreads=3)
    scene.add_triangles(s.v.astype('f4'),s.f.astype('u4'))
    dirs=np.vstack((axis,-axis))
    xyz=np.tile(mid,(2,1))
    hits=scene.cast_rays(np.c_[xyz,dirs].astype('f4'),nthreads=3)
    indices=hits['primitive_ids'].numpy().astype(np.int32)
    distance=hits['t_hit'].numpy()
    normals=hits['primitive_normals'].numpy().astype(float)*(-1 if s.inverted else 1)
    dot=np.einsum('ij,ij->i',dirs,normals)
    n=len(rows)
    valid=(indices>=0)&(np.abs(distance-np.tile(half,2))<.003)&(dot>.16)
    use=valid[:n]&valid[n:]&(indices[:n]!=indices[n:])&(rows[:,3]<target)
    if region is not None:
        ids=np.flatnonzero(use)
        use[ids] &= region.faces[indices[ids]] | region.faces[indices[ids+n]]
    if not np.any(use):
        return None
    a,b=indices[:n][use],indices[n:][use]
    axis=axis[use]
    # Keep the transverse direction in XY to avoid upsetting Z layering.
    sel=np.tile(use,2)
    exits=xyz[sel]+dirs[sel]*(distance[sel,None]+.0007)
    air=scene.cast_rays(np.c_[exits,dirs[sel]].astype('f4'),nthreads=3)['t_hit'].numpy()
    cap=np.full(len(s.v),np.inf)
    np.minimum.at(cap,s.f[indices[sel]].ravel(),np.repeat(.32*air,3))
    share=sides.for_pairs(a,b,inner=inner) if sides is not None else np.full(len(a),.5)
    extra=target-rows[use,3]
    # Avoid giving a large facet unlimited votes just because many layers
    # cross it. A coherent run of missing chords should outweigh a lone ray.
    na=np.bincount(a,minlength=len(s.f))[a]
    nb=np.bincount(b,minlength=len(s.f))[b]
    weight=.18/np.sqrt(np.maximum(na,nb))
    return Chords(a,b,axis,share,extra,weight,cap,np.flatnonzero(use) if region is not None else None)


def residual_limits(s, missed, hazards, *, target, turn, max_move, base_cap=None):
    """Escalate only persistent misses, shrink around actual regressions."""
    cap=np.full(len(s.v),max_move,dtype=float)
    if base_cap is not None:
        np.minimum(cap,base_cap,out=cap)
    if len(hazards):
        d=cKDTree(hazards).query(s.v,distance_upper_bound=.86)[0]
        x=np.clip((d-.20)/.66,0,1)
        cap=np.minimum(cap,max_move*x*x*(3-2*x))
    boost=np.zeros(len(s.src))
    # The escalation is bounded both by requested single-side travel and by
    # an absolute thickness goal. It never accumulates displacement on a mesh.
    if len(missed):
        close=cKDTree(missed).query(s.mid,distance_upper_bound=.46)[0]
        x=np.clip((.46-close)/.31,0,1)
        boost=x*np.clip(.08*(turn-1),0,max(0.,.60-target))
    return cap,boost


class Feedback:
    def __init__(self,s,missing,sections,target,max_move,*,region=None):
        self.s=s
        self.region=region
        self.target=target
        self.max_move=max_move
        self.missing=missing & (s.width<target)
        self.sections=sections
        self.prev=self.missing.copy()
        self.active=self.missing.copy()
        self.dropped=None
        self.defects=np.empty((0,3))
        self.gaps=np.empty((0,3))
        self.misses=np.empty((0,3))
        self.cross=None
        if sections is not None:
            initial=~sections.gap&~sections.base&(sections.grid[:,3]<target)
            self.cross=backproject(s,sections.grid[initial],target,region=region)
            if region is not None:
                self.local_rows=np.zeros(len(initial),bool)
                if self.cross is not None:
                    self.local_rows[np.flatnonzero(initial)[self.cross.rows]]=True

    def extra_faces(self):
        return () if self.cross is None else np.r_[self.cross.a,self.cross.b]

    def update(self,reached,hits):
        self.prev=(~reached)&(self.s.width<self.target)
        self.defects=self.s.mid[self.prev & ~self.missing]
        residual=self.prev & self.missing
        if self.region is not None:
            residual &= self.region.pairs
        self.misses=self.s.mid[residual]
        if self.sections is not None:
            sec=self.sections
            self.dropped=sec.base & ~hits & ~sec.gap
            bad=sec.gap & hits & ~sec.base
            self.gaps=np.vstack((self.gaps,sec.grid[bad,:3]))
            self.defects=np.vstack((self.defects,sec.grid[~sec.gap&~hits&sec.base,:3]))
            still=~sec.gap&~hits&~sec.base&(sec.grid[:,3]<self.target)
            if self.region is not None:
                still &= self.local_rows
            self.misses=np.vstack((self.misses,sec.grid[still,:3]))

    def plan(self,turn,direction,details):
        s=self.s
        # Pass two dampens the original displacement at newly dropped walls.
        # If the slicer still drops a previously printable wall, constrain both
        # of its sides explicitly. Keep gap rollback and hard locks throughout.
        retry=turn>=3
        self.active=(self.missing | self.prev) if retry else self.missing
        if self.region is not None:
            # Preserve full-model evidence for the safety checks and report.
            self.active=self.active & self.region.pairs
        cap,boost=residual_limits(s,self.misses,self.gaps,target=self.target,
                                  max_move=self.max_move,turn=turn,
                                  base_cap=details.cap if details is not None else None)
        if turn==2 and len(self.defects):
            # Revert local displacements near newly dropped walls, except
            # where the same area also contains original uncovered material.
            d=cKDTree(self.defects).query(s.v,distance_upper_bound=.46)[0]
            near=cKDTree(s.mid[self.missing]).query(s.v,distance_upper_bound=.6)[0]
            x=np.clip((d-.04)/.42,0,1)
            alpha=np.where(near<.3,.40,1.)
            cap=np.minimum(cap,self.max_move*(1-alpha*(1-x)))
        added=None
        c=self.cross
        if retry and self.dropped is not None and self.dropped.any():
            sec=self.sections
            c=backproject(s,sec.grid[~sec.gap & (~sec.base | self.dropped)],self.target,region=self.region)
        if turn>1 and c is not None:
            from dataclasses import replace
            share=c.share if details is None else details.for_pairs(c.a,c.b,inner=direction=='inner')
            extra=c.extra.copy()
            if turn>=3 and len(self.misses):
                center=s.v[s.f[c.a]].mean(axis=1)
                d=cKDTree(self.misses).query(center,distance_upper_bound=.52)[0]
                extra+=np.clip(.60-self.target,0,.12)*np.clip((.52-d)/.31,0,1)
            added=replace(c,share=share,extra=extra)
        return cap,boost,added
