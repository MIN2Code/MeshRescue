"""Limit changes of the signed dihedral on retained, paired STL facets."""
import numpy as np
from scipy.spatial import cKDTree
from geometry import unit, length


def dot(x,y):
    return np.einsum('ij,ij->i',x,y)


def hinges(f,n):
    # Order the endpoints by the first face's winding. Non-manifold edges
    # have no unique neighbour and are excluded from the dihedral statistic.
    i=f.ravel().astype(np.int64)
    j=f[:,[1,2,0]].ravel()
    code=np.minimum(i,j)*n+np.maximum(i,j)
    order=code.argsort()
    same=np.diff(code[order])==0
    pos=np.flatnonzero(same & ~np.r_[False,same[:-1]] & ~np.r_[same[1:],False])
    a,b=order[pos],order[pos+1]
    ok=i[a]==j[b]
    a,b=a[ok],b[ok]
    k=f[:,[2,0,1]].ravel()
    return np.column_stack((i[a],j[a],k[a],k[b])).astype(np.int32)


def angle(v,h,gradient=False):
    a,b,c,d=v[h].transpose(1,0,2)
    e=b-a
    x,y=c-a,d-a
    n,m=np.cross(e,x),np.cross(y,e)
    en=np.maximum(length(e),1.e-15)
    u=e/en[:,None]
    hn,hm=np.maximum(length(n),1.e-15),np.maximum(length(m),1.e-15)
    n=n/hn[:,None]
    m=m/hm[:,None]
    theta=np.arctan2(dot(np.cross(n,m),u),dot(n,m))
    if not gradient:
        return theta
    # Negative derivative of the signed angle. Correct normal motion only,
    # leaving an in-plane stretch (e.g. a flat wall end cap) unpenalized.
    gc=n*(en/hn)[:,None]
    gd=m*(en/hm)[:,None]
    gb=-gc*(dot(u,x)/en)[:,None]-gd*(dot(u,y)/en)[:,None]
    return theta,np.stack((-(gb+gc+gd),gb,gc,gd),axis=1)


def wrap(a):
    return (a+np.pi)%(2*np.pi)-np.pi


def shape_stats(v0,v,f):
    h=hinges(f,len(v0))
    h=h[np.any(np.any(v0!=v,axis=1)[h],axis=1)]
    if not len(h):
        return dict(above20=0,max_bend=0.,above10=0)
    change=np.abs(np.abs(angle(v,h))-np.abs(angle(v0,h)))*(180./np.pi)
    return dict(above20=int((change>20).sum()),max_bend=round(float(change.max()),4),
                above10=int((change>10).sum()))


class ShapeGuard:
    def __init__(self,s,v,cap,locked):
        self.v0=s.v
        self.bounds=s.bounds
        self.cap=np.maximum(cap,0.)
        self.initial_cap=self.cap.copy()
        self.active=np.any(v!=s.v,axis=1) & ~locked
        self.free=np.repeat(self.active[:,None],3,axis=1)
        self.free[(s.v[:,2]==s.bounds[0,2])|(s.v[:,2]==s.bounds[1,2]),2]=False
        self.h=hinges(s.f[s.area>1.e-14],len(s.v))
        self.h=self.h[np.any(v!=s.v,axis=1)[self.h].any(axis=1)]
        self.old=angle(s.v,self.h)
        self.limit=np.deg2rad(np.clip(9+np.abs(self.old)*50,9,19.75))

    def clamp(self,v,ix):
        anchor=self.v0[ix]
        drift=(v[ix]-anchor)*self.free[ix]
        gain=np.minimum(1.,self.cap[ix]/np.maximum(length(drift),1e-12))
        v[ix]=anchor+gain[:,None]*drift
        v[ix,2]=np.clip(v[ix,2],*self.bounds[:,2])

    def regularize(self,v,rounds=18):
        if not len(self.h):
            return v.copy()
        out=v.copy()
        ids=np.arange(len(self.h))
        for step in range(rounds):
            if step==0 or step%5==0:
                ids=np.arange(len(self.h))
            error=wrap(angle(out,self.h[ids])-self.old[ids])
            # Aim below the hard bound; avoid a cliff at the threshold.
            lim=self.limit[ids]*(.42 if step<5 else .7)
            mask=np.abs(error)>lim
            if not mask.any():
                if step%5==0:
                    break
                ids=np.arange(len(self.h))
                continue
            h=self.h[ids[mask]]
            _,grad=angle(out,h,True)
            grad*=self.free[h]
            norm=np.einsum('ijk,ijk->i',grad,grad)
            delta=error[mask]-np.clip(error[mask],-lim[mask],lim[mask])*.7
            step_size=delta/np.maximum(norm,1.e-10)
            corr=grad*step_size[:,None,None]
            # Damped simultaneous projection. Vertices next to locked regions
            # never inherit a correction from the other side of the lock.
            mass=np.einsum('ijk,ijk->ij',grad,grad)/np.maximum(norm[:,None],1.e-10)
            used,inv=np.unique(h.ravel(),return_inverse=True)
            w=np.bincount(inv,weights=mass.ravel())
            step3=np.column_stack([np.bincount(inv,weights=corr[:,:,k].ravel()) for k in range(3)])
            out[used]+=.72*step3/np.maximum(w,1.25)[:,None]
            self.clamp(out,used)
            touched=np.zeros(len(out),bool)
            touched[used]=True
            ids=np.flatnonzero(touched[self.h].any(axis=1))
        return out.astype('f4').astype(float)

    def deviations(self,v):
        return np.abs(wrap(angle(v,self.h)-self.old))

    def report(self,v):
        d=np.abs(np.abs(angle(v,self.h))-np.abs(self.old))*(180./np.pi)
        return int(np.sum(d>20)),round(float(d.max(initial=0)),4)

    def fit(self, proposed, faces, taper, report):
        """Bound the actual stored angles, including at the taper's root.

        Recheck both limits after every constraint projection. If a very
        thin or multiply locked region cannot be smoothed, let it fade back
        to the original STL. Never blend positions of the original model.
        """
        from guard import check_normals
        active=np.flatnonzero(self.active)
        out=proposed.copy()
        self.clamp(out,np.arange(len(out)))
        for k in range(14):
            out=self.regularize(out,rounds=16 if k==0 else 6)
            out=taper.adjust(out).astype('f4').astype(float)
            bend=self.deviations(out)
            bad=check_normals(self.v0,faces,out)
            too_far=bend>np.deg2rad(19.95)
            if not (bad.any() or too_far.any()):
                break
            # A single narrow triangle can be ill-conditioned. Use a smooth
            # distance ramp around all four vertices of the offending edge.
            at=np.unique(np.r_[self.h[too_far].ravel(),faces[bad].ravel()])
            radius=min(.55,.14+.045*k)
            d=cKDTree(self.v0[at]).query(self.v0[active],distance_upper_bound=radius)[0]
            x=np.minimum(d/radius,1.)
            # Keep a fraction of the useful correction in the first few
            # passes. A hard reset at one vertex can create a fresh crease.
            retain=max(0.,.76-.14*k)
            weight=retain+(1.-retain)*x*x*(3-2*x)
            self.cap[active]*=weight
            if retain==0.:
                self.free[at]=False
            self.clamp(out,active)
            report["local_fades"]=report.get("local_fades",0)+1
        else:
            # On densely tessellated tips, a few adjacent slivers may keep
            # exchanging strain. Withdraw the edit farther around them, then
            # gradually reduce the rest. The acceptance limits never change.
            out=proposed.copy()
            self.clamp(out,active)
            for k in range(28):
                out=self.regularize(out,rounds=4 if k<9 else 1)
                out=taper.adjust(out).astype('f4').astype(float)
                wrong=self.deviations(out)>np.deg2rad(19.95)
                bad=check_normals(self.v0,faces,out)
                if not (wrong.any() or bad.any()):
                    report['dense_fallback_steps']=k+1
                    break
                problem=np.unique(np.r_[self.h[wrong].ravel(),faces[bad].ravel()])
                distance=cKDTree(self.v0[problem]).query(self.v0[active],distance_upper_bound=1.4)[0]
                u=np.clip((distance-.30)/1.10,0,1)
                self.cap[active]*=u*u*(3.-2.*u)
                self.free[problem]=False
                if k>=9:
                    self.cap*=.70
                self.clamp(out,active)
            else:
                raise ValueError('保形检查未收敛，已停止该轮。')
        count,peak=self.report(out)
        report.update(crease_after=count,max_bend=peak)
        return out


def bound_motion(s,cap,cross,joint,taper):
    bound=np.minimum(np.minimum(cap,joint.cap),taper.cap)
    np.minimum.at(bound,s.f.ravel(),np.repeat(s.clearance*.32,3))
    if cross is not None:
        np.minimum(bound,cross.cap,out=bound)
    return bound
