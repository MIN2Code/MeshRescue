"""A single local job: immutable input, reproducible toolpaths, new outputs."""
import json
from pathlib import Path
import os
import shutil
import time

import numpy as np
import geometry as geo
from guard import collisions
from paths import Toolpath
import bbs

VERSION = "1.5.0"
DEFAULTS = dict(mode="classic", verify=True, layer_height=.08, target=.45,
                max_move=.18, protect=[], force=[], direction='auto', max_passes=3,
                shape_guard=True, scope='all')
ROOT = Path(__file__).resolve().parent
SAMPLE_FILE = ROOT/"local_sample.txt"
SAMPLE = Path(SAMPLE_FILE.read_text(encoding="utf-8-sig").strip()) if SAMPLE_FILE.exists() else ROOT/"sample.stl"
JOBS = ROOT / "runs" / "jobs"


def dump(path, obj):
    temp = path.with_suffix(".part")
    temp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2,
                              default=lambda x:x.item()), encoding='utf-8')
    # Windows readers (the progress poll or an indexer) can briefly prevent
    # replacing the file. Keep the last complete state visible until success.
    for retry in range(10):
        try:
            os.replace(temp, path)
            break
        except PermissionError:
            if retry==9:
                raise
            time.sleep(min(.01 * 2**retry,.25))


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def parameters(raw, faces, *, project_layer=None):
    if not isinstance(raw,dict) or raw.keys()-DEFAULTS.keys():
        raise ValueError("修复参数无效。")
    p={**DEFAULTS, **raw}
    if type(p['shape_guard']) is not bool:
        raise ValueError("保形选项无效。")
    if p['direction'] not in ('auto','symmetric','inner'):
        raise ValueError("请选择智能选侧、双向均分或优先向内。")
    if type(p['max_passes']) is not int or p['max_passes'] not in (1,2,3):
        raise ValueError("最大修复轮数须为 1、2 或 3。")
    if not p['verify']:
        p['max_passes']=1
    for name,lo,hi in (('target',.3,.7),('max_move',.01,.35),('layer_height',.02,1.)):
        if type(p[name]) not in (int,float) or not lo<=p[name]<=hi:
            raise ValueError("厚度或位移参数超出范围。")
    layers=(.08,.12,.16,.2) if project_layer is None else (project_layer,)
    if p['mode'] not in ('classic','arachne') or type(p['verify']) is not bool or p['layer_height'] not in layers:
        raise ValueError("请选择支持的墙生成器和层高。")
    for key in ('protect','force'):
        if not isinstance(p[key],list) or len(p[key])>faces or not all(type(x) is int and 0<=x<faces for x in p[key]):
            raise ValueError("笔刷面号与该模型不匹配。")
    if p['scope'] not in ('all','selected'):
        raise ValueError("请选择整个模型或仅选中区域。")
    if p['scope']=='selected':
        protected=set(p['protect'])
        p['force']=[i for i in p['force'] if i not in protected]
        if not p['force']:
            raise ValueError("请先用紫色修复笔刷涂选要修复的区域。蓝色保护区不会参与修复。")
    return p


def summary(s):
    return dict(faces=len(s.f),size=np.diff(s.bounds, axis=0)[0].tolist(),
                thin_area=round(s.area[s.src[s.width < .4]].sum(),3),moved=0,max_move=0,
                missing=None,recovered=None,lost=None)


def phase(folder, stage, percent, **updates):
    state=folder/'status.json'
    obj=read(state) if state.exists() else {}
    obj.update(stage=stage,progress=percent,**updates)
    dump(state,obj)
    print(f"{percent:3d}% {stage}",flush=True)


def start(folder,name,params=DEFAULTS):
    folder.mkdir(exist_ok=False,parents=True)
    phase(folder,"已排队",1,id=folder.name,name=name,status='running',revision=0,
          files={},stats={},params=params,warnings=[])


def prepare(folder, src):
    phase(folder,'读取三角网格',5)
    t=geo.load_stl(src)
    original=folder/'original.stl'
    if src.stat().st_size==84+len(t)*50:
        shutil.copyfile(src,original)
    else:
        geo.save_stl(original,t.reshape(-1,3).astype(float),np.arange(t.size//3).reshape(-1,3))
    phase(folder,'测量对向表面与邻近间隙',32)
    s=geo.scan(t)
    s.save(folder/'scan.npz')
    s.flags().tofile(folder/'initial.bin')
    base='/api/jobs/'+folder.name+'/'
    phase(folder,'检测完成',100,status='ready',revision=1,stats=summary(s),
          files=dict(original=base+'original',flags=base+'initial'))
    return s


def layer_files(folder, before, after, bounds, issues=None):
    z=sorted({round(z,5) for tool in (before,after) if tool is not None for z in tool.z})
    links={}
    for tool,tag in ((before,'before'), (after,'after')):
        if tool is None:
            continue
        off=tool.offset_for(bounds)
        index={round(z,5):i for i,z in enumerate(tool.z)}
        positions=[0]
        with (folder/(tag+'.bin')).open('wb') as file:
            for h in z:
                if h in index:
                    tool.layer(index[h],off).astype('<f4').tofile(file)
                positions.append(file.tell())
        dump(folder/(tag+'.idx'),positions)
        links[tag]='/api/jobs/'+folder.name+'/layer/'+tag+'/{i}'
    dump(folder/'layers.json',dict(z=[round(h-off[2],5) for h in z],print_z=z,issues=issues or [],**links))


def compare(s,before,after,target,*,pairs=None):
    scope=s.width<target
    if pairs is not None:
        scope &= pairs
    gap=scope & ~before
    missing=scope & ~after
    weight=s.area[s.src]
    return dict(samples=int(scope.sum()),missing=int(gap.sum()),recovered=int((gap&after).sum()),
                lost=int((missing&before).sum()),remaining=int(missing.sum()),
                missing_area_mm2=round(weight[gap].sum(),4),
                remaining_area_mm2=round(weight[missing].sum(),4),
                lost_area_mm2=round(weight[missing&before].sum(),4))


def stats_for(gcode):
    plate=read(gcode.parent/'slice'/'result.json')['sliced_plates'][0]
    return dict(seconds=round(plate['total_predication'],2),
                grams=round(sum(float(slot['total_used_g']) for slot in plate['filaments']),3),
                warning=plate.get('warning_message',''))


def add_audit(report, warnings, audit):
    report["section_audit"]=audit
    n=audit["gap_020_060"]["gained"]
    if n:
        levels=list(audit["new_gap_hits_by_before_layer"])
        label="、".join(levels[:3])
        warnings.append(f"新增 {n} 个窄缝风险采样点，可先看原第 {label} 层。")


def execute(folder,source,params,*,reference=None,scan=None,baseline=None,fix=None,profile=None):
    from tempfile import TemporaryDirectory
    from feedback import Feedback,Sections
    from repair import select,publish_slice

    start_time=time.monotonic()
    s=scan if scan is not None else geo.Scan.read(source/'scan.npz')
    project_layer=float(profile.settings['layer_height']) if profile is not None else None
    p=parameters(params,len(s.f),project_layer=project_layer)
    region=geo.Selection(s,p['force']) if p['scope']=='selected' else None
    stats=summary(s)
    warnings=[]
    source_stl=source/'original.stl'
    base='/api/jobs/'+folder.name+'/'
    files=dict(original='/api/jobs/'+source.name+'/original',flags=base+'flags',
               repaired=base+'repaired',report=base+'report')
    report=dict(algorithm="Mesh Rescue · 智能平衡",version=VERSION,coordinates="mm",params=p,
                input_bounds=s.bounds.tolist(),reference=source.name)
    before=orig=sections=details=contact=None
    proposal=p
    missing=np.ones(len(s.src),bool)
    def progress(msg,i):
        phase(folder,msg,i)

    if p['verify']:
        progress("Bambu Studio 正在切原件",5)
        opts={}
        if profile is not None:
            opts=dict(profile=profile,nozzle=float(profile.settings['nozzle_diameter'][0]),
                      timeout=900)
        try:
            orig=reference or bbs.slice_stl(source_stl,folder/'base',mode=p['mode'],layer_height=p['layer_height'],**opts)
        except bbs.SliceError as exc:
            if exc.code != -100 or p['mode'] != 'classic':
                raise
            import first_layer
            contact=first_layer.diagnose(s,folder/'base',p)
            if contact is None:
                raise
            progress('原件首层过薄，定位与底面相连的薄壁',15)
            proposal=dict(p,target=contact.goal)
            missing=contact.active
            report.update(translation=contact.translation,tolerance_mm=.04)
    if orig is not None:
        progress("定位薄壁截面内未覆盖的中点",15)
        before=Toolpath.from_gcode(orig)
        offset=before.offset_for(s.bounds)
        missing=~before.covered(s.mid,offset)
        report.update(before=stats_for(orig),translation=offset.tolist(),tolerance_mm=.04)
        if len(s.f)*len(before.z) <= 650_000_000:
            from shapely.errors import GEOSException
            progress("建立原件薄壁与窄缝截面",19)
            try:
                sections=Sections(s,before)
            except (ValueError,GEOSException) as exc:
                report['section_audit_skipped']=str(exc)
                warnings.append('未获得可用薄壁或窄缝截面，请手动核对。')
        else:
            warnings.append('大模型已跳过额外的逐层窄缝检查。')
    plan=Feedback(s,missing,sections,proposal['target'],p['max_move'],region=region)
    plan.events=None
    if before is not None:
        report['raft_lift_mm']=before.raft_lift
        if len(s.f)*len(before.z)<=650_000_000:
            import continuity
            progress('核对外墙连通性与折返',20)
            plan.events=continuity.detect(s,before)
            report['continuity_before']=continuity.summary(plan.events)
            report['continuity_points_before']=plan.events
        else:
            warnings.append('超大模型已跳过外墙连通及折返检查。')
    plan.joint=plan.tips=None
    if p['shape_guard']:
        import join_guard,taper
        progress("识别拼接面和渐细尖端",21)
        plan.joint=join_guard.analyze(s)
        plan.tips=taper.analyze(s)
    else:
        warnings.append("加强保形已关闭，请核对尖端、拼接面和装配间隙。")
    if p['direction']!='symmetric':
        import sides
        progress("分析遮挡、表面细节与装配孔",23)
        details=sides.analyze(s,extra_faces=plan.extra_faces())
        report['side_analysis']=details.stats
    progress("检查原网格自交",27)
    good=s.area>1e-14
    if baseline is None:
        baseline=collisions(s.v,s.f[good])
    # Only the selected, measured candidate is published. TemporaryDirectory
    # owns its own per-run files; old jobs and the original are never removed.
    with TemporaryDirectory(prefix='trials-',dir=folder) as temp:
        chosen,history,stop=select(s,proposal,Path(temp),source_stl,before,orig,plan,sections,
                                   details,baseline,fix,progress,compare,profile=profile)
        if contact is not None:
            progress('按原经典墙设置复切，检查首层走线',84)
            first_layer.verify(contact,chosen,s,p,opts)
            stop='原件未生成走线，已完成一次底部增厚并通过经典墙复切。'
            warnings.append(f'原件首层过薄，底部以 {contact.goal:.2f} mm 为目标增厚。仅修复件有走线，无法计算恢复率。')
            warnings.append('经典墙在薄壁处可能有相邻走线重叠，请预览首层并检查实际挤出。')
        progress('保存选中轮次的模型和走线',95)
        shutil.copyfile(chosen.stl,folder/'Rescued.stl')
        stats.update(chosen.stats,passes=len(history),selected_pass=chosen.turn,
                     section_before=None,section_after=None,gap_risks=None)
        report.update(chosen.report,passes=history,stop_reason=stop)
        if region is not None:
            changed=(chosen.motion[s.f]>0).any(axis=1)
            if changed[~region.faces].any():
                raise ValueError('选区外的面发生位移，已停止导出。')
            selection=dict(faces=int(region.faces.sum()),interior_vertices=int(region.free.sum()),
                           changed_faces=int(changed.sum()))
            if before is not None:
                selection.update(compare(s,~missing,chosen.reached,p['target'],pairs=region.pairs))
            stats['selection']=selection
        if not chosen.turn:
            warnings.append('候选修复没有净收益，已保留原件。')
        if stop.startswith('第 '):
            warnings.append(stop)
        if report['input_intersection_faces'] and not report.get('topology',{}).get('applied'):
            warnings.append(f"原件有 {report['input_intersection_faces']} 个自交面，已锁定。")
        if report['boundary_edges'] or report['multi_edges']:
            warnings.append(f"尚有 {report['boundary_edges']} 条开放边、{report['multi_edges']} 条多面共边。")
        flags=s.flags(limit=p['target'])
        flags[np.any(chosen.motion[s.f]>0,axis=1)]=4
        if chosen.tool is not None:
            publish_slice(chosen,folder)
            report.update(after=stats_for(chosen.gcode))
            if plan.events is not None:
                post=chosen.report.get('continuity_after',report['continuity_before'])
                stats.update(continuity_before=report['continuity_before'],continuity_after=post,
                             raft_lift_mm=chosen.tool.raft_lift)
                if post['splits'] or post['regions']:
                    warnings.append(f"复切仍有 {post['split_layers']} 层疑似断线、{post['return_layers']} 层折返，建议查看走线。")
            if report['after']['warning']:
                warnings.append('切片器有警告，请检查悬空和支撑。' if "floating" in report['after']['warning'] else '切片器有警告，详见报告。')
            reached=chosen.reached
            scope=s.width<p['target']
            if before is not None:
                flags[s.src[scope & ~reached]]=2
                flags[s.src[scope & ~reached & ~missing]]=7
                flags[s.src[scope & reached & missing]]=3
            if chosen.audit:
                add_audit(report,warnings,chosen.audit)
                q=chosen.audit['wall_010_040']
                if q['count']:
                    stats.update(section_before=100*q['before_hits']/q['count'],
                                 section_after=100*q['after_hits']/q['count'])
                if chosen.audit['gap_020_060']['count']:
                    stats['gap_risks']=chosen.audit['gap_020_060']['gained']
            points=[]
            if plan.events is not None:
                for side,events in [('after',chosen.report.get('continuity_points_after',plan.events)),
                                    ('before',plan.events)]:
                    for e in events[:600]:
                        points.append(dict(side=side,**e))
            layer_files(folder,before,chosen.tool,s.bounds,points)
            files.update(project=base+'project',layers=base+'layers')
        else:
            warnings.append('仅几何增厚，尚未验证切片走线。')
        if not stats['moved'] and chosen.turn and region is not None:
            warnings.append('选区内没有可安全增厚的薄壁。可扩大紫色选区，或旋转后补选薄壁另一侧。')
        elif not stats['moved'] and chosen.turn:
            warnings.append('未移动顶点，请检查目标厚度和笔刷范围。')
        flags.tofile(folder/'flags.bin')
        if contact is not None:
            flags[s.src[scope & ~reached]]=2
        info=report.get('topology',{})
        updated=np.delete(flags[good],np.asarray(info.get('removed_indices',[]),int)) if chosen.turn and region is None else flags
        updated=np.r_[updated,np.full(info.get('added_faces',0),4,np.uint8)]
        if len(updated)!=report['output_faces']:
            raise ValueError("修复面序号不一致。")
        updated.tofile(folder/'repaired_flags.bin')
        files.update(repaired_flags=base+'repaired_flags')
    report.update(stats=stats,warnings=warnings,elapsed_seconds=round(time.monotonic()-start_time,1))
    dump(folder/'report.json',report)
    phase(folder,'修复完成',100,revision=2,status='done',stats=stats,files=files,
          warnings=warnings,params=p,source=source.name)
    return report
