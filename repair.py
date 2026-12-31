"""Candidate generation, slicing and selection. Every pass starts from the same STL."""
from dataclasses import dataclass
from pathlib import Path
import shutil
from subprocess import TimeoutExpired

import numpy as np
import bbs
import continuity
import geometry as geo
from guard import guard
from paths import Toolpath


@dataclass
class Candidate:
    turn: int
    stl: Path
    gcode: object
    tool: object
    motion: np.ndarray
    reached: object
    hits: object
    report: dict
    stats: dict
    audit: object
    score: float = 0.


def grade(stats, audit):
    """All quantities are changes against the original at fixed sampling points.
    Prioritize transverse section recovery over face count. Penalize new losses
    and closed air gaps; do not accept a net regression of wall coverage.
    """
    net=stats["recovered"]-stats["lost"]
    saved=stats["missing_area_mm2"]-stats["remaining_area_mm2"]
    if net<0 or saved < -1.e-4:
        return -1.
    if audit is None:
        return float(net-.35*stats['lost']+saved)
    walls=audit['wall_010_040']
    gaps=audit['gap_020_060']
    change=walls['gained']-walls['lost']
    if change<0:
        return -1.
    # Each new three-point gap closure costs eight wall probes. Per-face
    # evidence can break a tie, but dense tessellation shouldn't dominate.
    support=net/max(1,stats['missing'])+saved/max(.001,stats['missing_area_mm2'])
    if not walls['count'] or not walls['gained'] and not walls['lost']:
        return float(net-.35*stats['lost']+saved-8*gaps['gained'])
    return float(change-.35*walls['lost']-8*gaps['gained']+support)


def detailed_candidate(s,p,turn,plan,details,baseline,fix,progress):
    """Constrained displacement followed by topology checks, with immutable face IDs."""
    target=p['target']
    cap,boost,cross=plan.plan(turn,p['direction'],details)
    share=None
    if details is not None:
        share=details.inner_share if p['direction']=='inner' else details.share
    from shape_guard import ShapeGuard,bound_motion
    joint,tips=plan.joint,plan.tips
    v,lock=geo.propose(s,target=target,max_move=p['max_move'],protect=p['protect'],
                       force=p['force'],missing=plan.active,share=share,limit=cap,
                       boost=boost,cross=cross,joint=joint.cap if joint is not None else None,
                       region=plan.region)
    info=dict(chords=0 if cross is None else len(cross.a),
              raised_targets=int(np.count_nonzero(boost[plan.missing & plan.active])),
              rollback_zones=len(plan.gaps)+(len(plan.defects) if turn==2 else 0),
              retry_probes=int((plan.active&~plan.missing).sum()))
    bound=bound_motion(s,cap,cross,joint,tips) if joint is not None else cap.copy()
    if getattr(plan,'events',None) and p['mode']=='classic' and continuity.groups(plan.events):
        # First try a dedicated repair of repeated breaks. Subsequent passes
        # can also address the ordinary thin-wall targets, from the same input.
        if not hasattr(plan,'neck_delta') or turn==2:
            travel=np.full(len(s.v),p['max_move'])
            if plan.region is not None:
                travel[~plan.region.free]=0.
            if joint is not None:
                travel=np.minimum(travel,np.minimum(joint.cap,tips.cap))
            plan.neck_delta=continuity.intervention(s,plan.events,travel,lock,
                                                      p['layer_height'] if turn>=2 else None)
            plan.neck_limit=travel
        delta=plan.neck_delta
        local=geo.length(delta)>0
        if local.any():
            if turn==1 and not p['force']:
                v=s.v.copy()
            use=local if turn==1 else geo.length(delta)>.0005
            v[use]=s.v[use]+delta[use]
            bound[local]=plan.neck_limit[local]
            cap[local]=plan.neck_limit[local]
            v[:,2]=np.clip(v[:,2],*s.bounds[:,2])
            v=v.astype('f4').astype(float)
            info['neck_vertices']=int(local.sum())
    shape=ShapeGuard(s,v,bound,lock) if joint is not None else None
    if shape is not None and info.get('neck_vertices') and turn>=2 and len(shape.h):
        # Protect narrow hinges before the hard flip check, which otherwise
        # freezes a whole neighborhood at the first ill-conditioned facet.
        for _ in range(3):
            v=shape.regularize(v,rounds=20)
            if shape.deviations(v).max()<.34:
                break
    v=guard(s,v,info,baseline=baseline,progress=progress,shape=shape,taper=tips)
    if shape is not None:
        info['taper']=dict(tips.stats)
        info['joins']=dict(joint.stats)
    if not np.array_equal(v[lock],s.v[lock]):
        raise ValueError("保护区发生位移，已停止导出。")
    motion=geo.length(v-s.v)
    if (motion>cap+1e-5).any():
        raise ValueError("STL 存储精度不足，超出位移限制。")
    good=s.area>1e-14
    # A local edit must preserve even unpainted degenerate faces and the
    # input winding. Full-model cleanup is not a local operation.
    faces=s.f if plan.region is not None else s.f[good]
    if s.inverted and plan.region is None:
        faces=faces[:,::-1].copy()
    new_v,new_f=v,faces
    if fix and plan.region is None:
        progress("修补微小网格缺陷")
        protected=np.flatnonzero(lock[faces].all(axis=1) | np.isin(np.flatnonzero(good),p['protect']))
        new_v,new_f,patch=fix(v,faces,si_mask=baseline,protect=protected)
        info['topology']=patch
    _,counts,_=geo.edges(new_f,len(new_v))
    info.update(boundary_edges=int(np.sum(counts==1)),multi_edges=int(np.sum(counts>2)),
                output_bounds=[new_v.min(axis=0).tolist(),new_v.max(axis=0).tolist()],
                output_faces=len(new_f),removed_degenerate_faces=int(len(s.f)-len(faces)))
    biased=0
    if share is not None:
        auto=plan.active|np.isin(s.src,p['force'])|np.isin(s.dst,p['force'])
        biased=int(((s.width<target)&auto&(np.abs(share-.5)>=.10)).sum())
    if cross is not None:
        biased+=int((np.abs(cross.share-.5)>=.10).sum())
    stats=dict(biased_pairs=biased,moved=int((motion>0).sum()),
               max_move=round(float(motion.max()),6),output_size=np.ptp(new_v,axis=0).tolist())
    stats.update(shape_guard=shape is not None,crease_before=info.get('crease_before'),
                 crease_after=info.get('crease_after'),max_bend=info.get('max_bend'))
    return new_v,new_f,motion,info,stats


def entry(candidate):
    stats=candidate.stats
    r=candidate.report
    row=dict(turn=candidate.turn,score=round(candidate.score,4),
             moved=stats['moved'],max_move=stats['max_move'],
             biased_pairs=stats['biased_pairs'],extra_chords=r['chords'],
             raised_targets=r['raised_targets'],rollback_probes=r['rollback_zones'],
             retry_probes=r.get('retry_probes',0),
             crease_before=r.get('crease_before'),crease_after=r.get('crease_after'),
             max_bend=r.get('max_bend'),
             boundary_edges=r['boundary_edges'],multi_edges=r['multi_edges'])
    if candidate.audit:
        row.update(wall=candidate.audit['wall_010_040'],gap=candidate.audit['gap_020_060'])
    if candidate.reached is not None:
        row.update({key:stats[key] for key in ('lost','recovered','remaining','remaining_area_mm2')})
    if 'continuity_after' in r:
        row['continuity']=r['continuity_after']
    return row


def publish_slice(candidate,folder):
    """Publish the actual measured winner without copying CLI temp/profile trees."""
    dest=folder/'output'
    (dest/'slice').mkdir(parents=True)
    src=candidate.gcode.parent
    for path in ['project.3mf','placement.json','plate_1.gcode','slice/result.json']:
        shutil.copyfile(src/path,dest/path)


def select(s,p,workdir,source_stl,original,original_gcode,plan,sections,details,baseline,
           fix,progress,compare,profile=None):
    history=[]
    best=None
    n=p['max_passes'] if original is not None else 1
    reason='达到轮数上限'
    for turn in range(1,n+1):
        def update(msg,step=12):
            progress(f'第 {turn}/{n} 轮 · {msg}',int(32+62*((turn-1)+step/100)/n))
        update('计算受限位移',1)
        try:
            new_v,new_f,motion,r,stats=detailed_candidate(s,p,turn,plan,details,baseline,fix,update)
            d=workdir/str(turn)
            d.mkdir()
            stl=d/'Rescued.stl'
            geo.save_stl(stl,new_v,new_f)
            del new_v,new_f
            if best is not None and np.array_equal(motion,best.motion):
                import filecmp
                if filecmp.cmp(stl,best.stl,shallow=False):
                    reason='几何已无变化'
                    break
            cand=Candidate(turn,stl,None,None,motion,None,None,r,stats,None)
            if original is None:
                history.append(entry(cand))
                return cand,history,'未开启复切，仅执行一次几何修复'
            update('Bambu Studio 复切',51)
            offset=original.placement_for(s.bounds) if isinstance(original,Toolpath) else original.offset_for(s.bounds)
            opts={} if profile is None else dict(profile=profile,timeout=900,
                                                nozzle=float(profile.settings['nozzle_diameter'][0]))
            cand.gcode=bbs.slice_stl(stl,d/'output',translation_mm=offset,mode=p['mode'],
                                     layer_height=p['layer_height'],**opts)
            update('检查走线、薄壁和窄缝',87)
            cand.tool=Toolpath.from_gcode(cand.gcode)
            if isinstance(original,Toolpath) and abs(cand.tool.raft_lift-original.raft_lift)>1e-4:
                raise ValueError('两次复切的底筏高度不一致。')
            cand.reached=cand.tool.covered(s.mid,cand.tool.offset_for(s.bounds))
            stats.update(compare(s,~plan.missing,cand.reached,p['target']))
            if sections is not None:
                cand.hits=sections.hits(cand.tool)
                cand.audit=sections.summary(cand.tool,cand.hits)
            cand.score=grade(stats,cand.audit)
            if plan.region is not None:
                local=compare(s,~plan.missing,cand.reached,p['target'],pairs=plan.region.pairs)
                # Global coverage or an unrelated seam cannot mask a net
                # loss in the region that the user actually asked to repair.
                if grade(local,None)<0:
                    cand.score=-1.
            if getattr(plan,'events',None) is not None:
                from types import SimpleNamespace
                mesh=SimpleNamespace(v=geo.load_stl(stl).reshape(-1,3).astype(float),
                    f=np.arange(r['output_faces']*3).reshape(-1,3),bounds=s.bounds)
                issues=continuity.detect(mesh,cand.tool)
                old=continuity.summary(plan.events)
                post=continuity.summary(issues)
                r.update(continuity_after=post,continuity_points_after=issues)
                if cand.score>=0:
                    cand.score+=12*(old['splits']-post['splits'])+4*(old['repeated']-post['repeated'])
        except (ValueError,RuntimeError,TimeoutError,TimeoutExpired) as exc:
            if not history:
                raise
            reason=f'第 {turn} 轮未通过，保留已验证结果：{str(exc)[:150]}'
            break
        history.append(entry(cand))
        # A later candidate may not undo a verified topology fix.
        valid=best is None or (r['boundary_edges']<=best.report['boundary_edges']
                     and r['multi_edges']<=best.report['multi_edges']
                     and (not best.report.get('topology',{}).get('watertight')
                          or r.get('topology',{}).get('watertight')))
        if valid and cand.score>=0 and (best is None or cand.score>best.score+1e-5):
            best=cand
        plan.update(cand.reached,cand.hits)
        if not len(plan.misses) and not len(plan.gaps) and not len(plan.defects) and not r.get('continuity_after',{}).get('regions'):
            reason='未发现待处理的残余或新增缺失'
            break
    if best is None:
        _,counts,_=geo.edges(s.f[s.area>1e-14],len(s.v))
        info=dict(output_bounds=s.bounds.tolist(),output_faces=len(s.f),
                  input_intersection_faces=int(baseline.sum()),
                  boundary_edges=int((counts==1).sum()),multi_edges=int((counts>2).sum()))
        stats=compare(s,~plan.missing,~plan.missing,p['target'])
        stats.update(moved=0,max_move=0.,biased_pairs=0,output_size=np.ptp(s.v,axis=0).tolist())
        hits=sections.base if sections is not None else None
        audit=sections.summary(original,hits) if sections is not None else None
        best=Candidate(0,source_stl,original_gcode,original,np.zeros(len(s.v)),
                       ~plan.missing,hits,info,stats,audit)
    return best,history,reason
