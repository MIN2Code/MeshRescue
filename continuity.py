"""Detect interrupted extrusion across real material, including overlapping U-turns."""
import numpy as np
import shapely as sh
from audit import _section, _closed


def _loops(segments):
    if not len(segments):
        return []
    jumps=np.linalg.norm(segments[1:,:2]-segments[:-1,2:4],axis=1)
    loops=[]
    for rows in np.split(segments,np.flatnonzero(jumps>.003)+1):
        if len(rows)<3:
            continue
        p=np.vstack([rows[:,:2],rows[-1,2:4]])
        if np.linalg.norm(p[0]-p[-1])>max(rows[0,4],rows[-1,4])*.75:
            continue
        line=sh.LineString(p)
        if line.length>=2*rows[0,4]:
            loops.append((line,rows))
    return loops


def _tip(loop,pt):
    line,rows=loop
    i=line.project(pt)
    arc=np.linalg.norm(rows[:,:2]-rows[:,2:4],axis=1).cumsum()
    width=float(rows[min(len(rows)-1,arc.searchsorted(i)),4])
    delta=min(line.length*.24,width*1.5)
    vectors=np.array([line.interpolate(k%line.length).coords[0] for k in (i-delta,i+delta)])-np.array(pt.coords[0])
    vectors/=np.maximum(1e-8,np.linalg.norm(vectors,axis=1)[:,None])
    return width,float(vectors[0]@vectors[1])


def layer_events(segments,triangles,z):
    loops=_loops(segments)
    if len(loops)<2:
        return []
    lines=[it[0] for it in loops]
    reach=min(3.,max(float(segments[:,4].max())*3,.8))
    pairs=sh.STRtree(lines).query(lines,predicate='dwithin',distance=reach).T
    solid=None
    result=[]
    for i,j in pairs:
        if i>=j:
            continue
        link=sh.shortest_line(lines[i],lines[j])
        distance=link.length
        if distance<.001:
            continue
        a,b=sh.get_point(link,0),sh.get_point(link,1)
        width,c1=_tip(loops[i],a)
        width2,c2=_tip(loops[j],b)
        # Parallel walls or a nested hole are not two ends of a missing path.
        if min(c1,c2)<-.7 or max(c1,c2)<-.1:
            continue
        if solid is None:
            edge=_section(triangles,z)
            if not len(edge) or not _closed(edge):
                return []
            solid=sh.build_area(sh.multilinestrings(edge))
        if not solid.covers(link):
            continue
        gap=distance-(width+width2)*.5
        # The join must be near a thin boundary, not a pair of unrelated
        # internal loops in a broad solid.
        center=link.centroid
        if solid.boundary.distance(center)>max(width,width2)*.95:
            continue
        xy=np.array(link.coords)
        axis=(xy[1]-xy[0])/distance
        result.append(dict(kind='split' if gap>1e-5 else 'return',
                           gap=round(max(0.,gap),6),width=round(.5*(width+width2),5),
                           xyz=[center.x,center.y,float(z)],normal=[-axis[1],axis[0],0.]))
    return result


def detect(scan,tool):
    off=tool.offset_for(scan.bounds)
    t=scan.v[scan.f]
    lo,hi=t[:,:,2].min(1),t[:,:,2].max(1)
    events=[]
    for i,rows in enumerate(tool.walls):
        z=tool.z[i]-tool.heights[i]*.5-off[2]
        if len(rows)<6 or not np.any(np.linalg.norm(rows[1:,:2]-rows[:-1,2:4],axis=1)>.003):
            continue
        mask=(lo<=z)&(hi>z)
        seg=rows.astype(float)
        seg[:,:4]-=np.tile(off[:2],2)
        for point in layer_events(seg,t[mask],z):
            point.update(layer=i+1,print_z=round(float(tool.z[i]),5))
            events.append(point)
    return events


def summary(events):
    split=[p for p in events if p['kind']=='split']
    persistent=groups(events)
    return dict(splits=len(split),returns=len(events)-len(split),
                split_layers=len({p['layer'] for p in split}),
                return_layers=len({p['layer'] for p in events if p['kind']=='return'}),
                max_gap_mm=max([p['gap'] for p in split],default=0.),
                repeated=sum(map(len,persistent)),regions=len(persistent),
                first_z=min((p['print_z'] for p in split),default=None))


def trace_loss(scan,regions,layer_height):
    """Continue a wide break through layers where the slicer dropped the whole strip."""
    from scipy.spatial import cKDTree
    extra=[]
    if not len(scan.mid):
        return extra
    tree=cKDTree(scan.mid)
    for region in regions:
        w=region[0]['width']
        if max(e['gap'] for e in region)<w*.56:
            continue
        xyz=np.array([e['xyz'] for e in region])
        close=tree.query_ball_point(xyz,w*3.2)
        ids=sorted(set(i for row in close for i in row))
        if not ids:
            continue
        _,nearest=cKDTree(xyz).query(scan.mid[ids])
        for i,k in zip(ids,nearest):
            e=region[k]
            if scan.width[i]<w*.86 and abs(scan.axis[i]@e['normal'])>.63:
                shift=round((scan.mid[i,2]-xyz[k,2])/layer_height)
                extra.append(dict(e,xyz=scan.mid[i].tolist(),layer=e['layer']+shift))
    # Avoid extrapolating from a single horizontal edge or a tiny engraving.
    return [g for g in groups(extra[::2]) if any(e['kind']=='split' for e in g)
            and np.ptp([e['xyz'][2] for e in g])>=2*g[0]['width']]


def intervention(s,events,cap,locked,trace_height=None):
    import geometry as geo
    # Ease the field across triangles before enforcing fold and collision limits.
    seed=reinforce(s,events,cap,locked,2,trace_height)
    if not seed.any():
        return seed
    smooth=geo.diffusion(s.v,geo.edges(s.f,len(s.v))[0])
    delta=seed.copy()
    for _ in range(7):
        delta=.18*seed+.82*(smooth@delta)
        delta[locked]=0
    delta[geo.length(delta)<.0002]=0
    delta*=np.minimum(1.,cap/np.maximum(geo.length(delta),1e-10))[:,None]
    delta[(s.v[:,2]==s.bounds[0,2])|(s.v[:,2]==s.bounds[1,2]),2]=0
    return delta


def groups(events):
    """Repeated necks only. Don't inflate a single seam, sharp tip or isolated island."""
    from scipy.spatial import cKDTree
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    if len(events)<3:
        return []
    xyz=np.array([e['xyz'] for e in events])
    axes=np.array([e['normal'] for e in events])
    # Transfer only between neighboring layers; reject folds running in different directions.
    index=np.array([e['layer'] for e in events])
    width=np.array([e['width'] for e in events])
    a,b=cKDTree(xyz).query_pairs(min(1.,width.max()*1.3),output_type='ndarray').T
    good=((np.abs(index[a]-index[b])<=2)&(index[a]!=index[b])&
          (np.abs((axes[a]*axes[b]).sum(1))>.75)&
          (np.linalg.norm(xyz[a]-xyz[b],axis=1)<np.maximum(width[a],width[b])*1.15))
    graph=coo_matrix((np.ones(good.sum()),(a[good],b[good])),shape=(len(xyz),len(xyz)))
    _,labels=connected_components(graph,directed=False)
    result=[]
    for k in np.flatnonzero(np.bincount(labels)>=3):
        ids=np.flatnonzero(labels==k)
        if len(np.unique(index[ids]))>=3:
            result.append([events[i] for i in ids])
    return result


def reinforce(s,events,cap,locked,turn,trace_height=None):
    """Spread two opposing offsets along the surface, never across the air between folds."""
    import geometry as geo
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    regions=groups(events)
    if regions and trace_height:
        regions.extend(trace_loss(s,regions,trace_height))
    out=np.zeros_like(s.v)
    if not regions:
        return out
    import open3d as o3d
    scene=o3d.t.geometry.RaycastingScene(nthreads=3)
    scene.add_triangles(s.v.astype('f4'),s.f.astype('u4'))
    e=geo.edges(s.f,len(s.v))[0]
    e=e[~locked[e].any(1)]
    graph=csr_matrix((geo.length(s.v[e[:,0]]-s.v[e[:,1]]),e.T),shape=(len(s.v),len(s.v)))
    tri=s.v[s.f]
    normals=geo.unit(np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0]))*(-1 if s.inverted else 1)
    n=np.zeros_like(s.v)
    np.add.at(n,s.f.ravel(),np.repeat(normals,3,axis=0))
    n=geo.unit(n)
    for region in regions:
        pos=np.array([row['xyz'] for row in region])
        axis=np.array([row['normal'] for row in region])
        axis[axis@axis[0]<0]*=-1
        mean=geo.unit(axis.mean(0)[None])[0]
        width=float(np.median([row['width'] for row in region]))
        split=any(row['kind']=='split' for row in region)
        strength=width*((.45 if split else .245)+.055*(turn-1))
        if len(region)<8:
            strength*=.72
        radius=width*(3.7+.5*(turn-1))
        directions=np.vstack((axis,-axis))
        origin=np.tile(pos,(2,1))
        rays=scene.cast_rays(np.c_[origin,directions].astype('f4'),nthreads=3)
        faces=rays['primitive_ids'].numpy().astype(np.int32)
        depth=rays['t_hit'].numpy()
        good=(faces>=0)&(depth>0)&(depth<width*1.25)
        good&=(normals[faces]*directions).sum(1)>.20
        count=len(pos)
        ok=good[:count]&good[count:]&(depth[:count]+depth[count:]<width*1.65)
        if not ok.any():
            continue
        # A clearance cast blocks growth into a close neighboring sheet.
        for start,sign in [(0,1),(count,-1)]:
            ix=start+np.flatnonzero(ok)
            d=mean*sign
            pt=origin[ix]+directions[ix]*depth[ix,None]
            clear=scene.cast_rays(np.c_[pt+.001*directions[ix],directions[ix]].astype('f4'),nthreads=3)['t_hit'].numpy()
            free=clear>width*.50
            if np.median(clear)<width*.7 and np.median(depth[ix])>width*.44:
                continue
            if not free.any():
                continue
            ix=ix[free]
            hit=s.f[faces[ix]]
            dist=np.linalg.norm(s.v[hit]-pt[free,None],axis=2)
            ids=hit[np.arange(len(ix)),dist.argmin(1)]
            ids=ids[(~locked[ids]) & ((n[ids]@d)>.1)]
            if not len(ids):
                continue
            distance=dijkstra(graph,directed=False,indices=np.unique(ids),min_only=True,limit=radius)
            near=np.flatnonzero(distance<radius)
            u=np.clip((distance[near]-width)/(radius-width),0.,1.)
            local=n[near].copy()
            local[:,2]=0
            blend=geo.unit(.97*d+.03*geo.unit(local))
            out[near]+=blend*(strength*(1-u*u*(3-2*u)))[:,None]
    out[locked]=0
    # For a concave fold the face-normal ray may hit its own fold. Measure
    # available space in the actual travel direction at each moving vertex.
    ix=np.flatnonzero(geo.length(out)>1e-6)
    if len(ix):
        direction=geo.unit(out[ix])
        rays=np.c_[s.v[ix]+direction*.001,direction].astype('f4')
        measured=scene.cast_rays(rays,nthreads=3)
        room=measured['t_hit'].numpy()
        other=measured['primitive_ids'].numpy().astype(np.int32)
        # Moving an entire concave ridge together doesn't eat its clearance.
        step=np.minimum(1.,cap/np.maximum(geo.length(out),1e-10))
        drift=(step[:,None]*out)[s.f[other]].mean(1)
        along=(drift*direction).sum(1)
        facing=(normals[other]*direction).sum(1)<-.05
        cap=cap.copy()
        cap[ix]=np.minimum(cap[ix],np.where(facing,room*.4+np.maximum(0,along),np.inf))
    out*=np.minimum(1.,cap/np.maximum(geo.length(out),1e-10))[:,None]
    return out
