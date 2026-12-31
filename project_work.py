"""Local, resumable project workflow. State belongs to the server, not the browser."""
from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import traceback
from zipfile import BadZipFile

from pipeline import ROOT, JOBS, dump, read, phase, start, parameters

PROJECTS=ROOT/'runs'/'projects'
MAX_BYTES=2*1024**3
ID_PATTERN=r'[a-f0-9]{24}'


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def safe_id(i):
    return isinstance(i,str) and re.fullmatch(ID_PATTERN,i) is not None


def uid():
    return secrets.token_hex(12)


def error_text(exc):
    if isinstance(exc,BadZipFile):
        return '3MF 不是完整的 ZIP 工程，请重新另存或下载。'
    if isinstance(exc,MemoryError):
        return '可用内存不足，请减少同一工程的网格面数。'
    if isinstance(exc,subprocess.TimeoutExpired):
        return 'Bambu Studio 复切超时，已保留原件。'
    if isinstance(exc,(OSError,ValueError,RuntimeError)):
        msg=str(exc).strip()
        if 'empty layer' in msg:
            return 'Bambu Studio 检测到空层，请尝试切换墙生成器或先关闭复切。'+msg.split(' See ')[0][:160]
        if 'outside build volume' in msg:
            return '单件超出打印机空间，请在 Bambu Studio 中检查尺寸。'
        return msg.split(' See ')[0][:350] or '此对象无法处理。'
    return '工程信息或网格异常，详情见本机任务日志。'


def sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(2**20),b''):
            digest.update(block)
    return digest.hexdigest()


def initial(folder,name):
    state=dict(id=folder.name,name=name,status='importing',created=now(),stage='等待读取工程',
               progress=0,plates=[],objects=[],warnings=[],exports=[],error='',profile=None,
               running_object=None,stopping=False)
    dump(folder/'state.json',state)
    return state


def save(folder,state,**values):
    state.update(values)
    dump(folder/'state.json',state)


def find(rows,oid):
    for item in rows:
        if item['id']==oid:
            return item
    raise ValueError('零件编号与当前工程不符。')


def get_job(job):
    if not safe_id(job):
        raise ValueError('无效的任务编号。')
    return JOBS/job


def roster(folder, state):
    from project3mf import inspect_project
    from project_profile import parse
    src=folder/'input.3mf'
    doc=inspect_project(src)
    profile=parse(src,doc)
    if not 1<=len(doc['objects'])<=2000 or not 1<=len(doc['plates'])<=512:
        raise ValueError('工程为空或超出 512 盘、2000 个对象的上限。')
    doc['sha256']=sha(src)
    dump(folder/'manifest.json',doc)
    plates=[dict(id=pl['id'],name=pl['name'],locked=pl.get('locked',False),warnings=[])
            for pl in doc['plates']]
    rows=[]
    for item in doc['objects']:
        row={k:item.get(k) for k in ('id','name','plate','faces','editable','reason','mode','verify','layer_height','support','raft_layers')}
        row.update(status='pending',analysis=None,source=None,job=None,stats=None,error='',
                   can_export=False,warnings=[])
        rows.append(row)
    notices=list(doc.get('warnings') or [])
    if any(not r['editable'] for r in rows):
        notices.append('只读件会随原工程保留。')
    if profile['verify']:
        notices.append('单件复切用于比较走线。导出时可按原排盘复切所有写回盘。')
    save(folder,state,objects=rows,plates=plates,profile=profile,warnings=notices,status='scanning',
         stage='开始按盘筛查',progress=0,error='')
    return doc


def scan(folder,state,doc,*,large=True):
    import plate_analysis
    by_id={x['id']:x for x in doc['objects']}
    rows=state['objects']
    profile=state['profile']
    # A very large body should not keep a plate of small parts from appearing.
    todo=sorted((r for r in rows if r['analysis'] is None),
                key=lambda r:(not r['editable'], (r.get('faces') or 0)>2500000))
    for step,row in enumerate(todo):
        if (folder/'stop').exists():
            break
        if not large and (row.get('faces') or 0)>2500000:
            continue
        item=by_id[row['id']]
        row['status']='scanning'
        i=len(rows)-len(todo)+step
        save(folder,state,running_object=row['id'],stage=f"筛查 {i+1}/{len(rows)} · {row['name']}",
             progress=round(100*i/len(rows)))
        try:
            result=plate_analysis.analyze(folder/'input.3mf',item,nozzle=profile['nozzle'],
                    layer_height=row['layer_height'],line_width=item['line_width'],
                    first_layer_height=profile['first_layer'])
        except Exception as exc:
            traceback.print_exc()
            result=dict(risk='unknown',method='跳过',thin_area=None,size=None,warnings=[error_text(exc)])
        row['analysis']=result
        row['status']='done' if row['job'] else 'ready'
        plate=find(state['plates'],row['plate'])
        group=[x for x in rows if x['plate']==row['plate']]
        if all(x['analysis'] is not None for x in group):
            plate['warnings']=plate_analysis.layout(group,find(doc['plates'],row['plate'])['bed'])
    for item in rows:
        if item['status']=='scanning':
            item['status']='pending'
    n=sum(x['analysis'] is not None for x in rows)
    label='筛查完成' if n==len(rows) else f'已暂停 · {n}/{len(rows)}'
    if not large and n<len(rows) and not (folder/'stop').exists():
        label=f'常规件已筛查 · 还有 {len(rows)-n} 个超大件可选抽查'
    for pl in state['plates']:
        partial=[x for x in rows if x['plate']==pl['id']]
        if any(x['analysis'] is not None for x in partial):
            pl['warnings']=plate_analysis.layout(partial,find(doc['plates'],pl['id'])['bed'])
    save(folder,state,status='ready',stage=label,
         progress=round(n*100/len(rows)),running_object=None,stopping=False,scanned=n)


def request_params(row, raw, brush):
    if not isinstance(raw,dict) or not raw.keys() <= {'verify','direction','target','max_move','shape_guard',
                                                       'mode','max_passes','force','protect','scope'}:
        raise ValueError('修复参数无效。')
    if not brush and (raw.get('scope','all')!='all' or raw.get('force') or raw.get('protect')):
        raise ValueError('笔刷只能用于单件。')
    opt={'mode':'project','max_passes':2,'verify':bool(row['verify']),**raw}
    if opt['verify'] and not row['verify']:
        raise ValueError('选件中含无法单件复切的工艺，请分批处理或关闭复切。')
    if opt['mode']=='project' or opt['verify'] is False:
        opt['mode']=row['mode']
    if (opt.get('force') or opt.get('protect')) and not row['source']:
        raise ValueError('请先载入该零件再使用笔刷。')
    opt['layer_height']=row['layer_height'] if opt['verify'] else .08
    return parameters(opt,row['faces'] or 0,project_layer=opt['layer_height'])


def job_folder(folder,state,row,params):
    dst=get_job(uid())
    start(dst,row['name'],params)
    dump(dst/'parent.json',dict(project=folder.name,object=row['id']))
    return dst


def belongs(folder,job,oid):
    path=get_job(job)/'parent.json'
    return path.is_file() and read(path)==dict(project=folder.name,object=oid)


def one(folder,req):
    import geometry
    import project3mf
    from pipeline import summary,execute
    doc=read(folder/'manifest.json')
    item=find(doc['objects'],req['object'])
    src=get_job(req['source'])
    source=folder/'input.3mf'
    if not belongs(folder,src.name,item['id']) or not item['editable']:
        raise ValueError('零件与工程不匹配，已中止。')
    mesh=None
    if read(src/'status.json')['status']!='ready':
        phase(src,'按原件姿态提取网格',6)
        v,f=project3mf.load_mesh(source,item)
        if len(f)>2500000 or len(f)==0:
            raise ValueError('单件修复支持 1 至 250 万个三角面。')
        geometry.save_stl(src/'original.stl',v,f)
        phase(src,'检测薄壁候选和两侧间隙',32)
        mesh=geometry.scan(v[f])
        del v,f
        mesh.save(src/'scan.npz')
        mesh.flags().tofile(src/'initial.bin')
        url='/api/jobs/'+src.name+'/'
        phase(src,'检测完成',100,status='ready',revision=1,stats=summary(mesh),
              files=dict(original=url+'original',flags=url+'initial'))
    if not req.get('job'):
        return
    from project_profile import single
    from heal import clean
    dest=get_job(req['job'])
    if not belongs(folder,dest.name,item['id']):
        raise ValueError('目标任务与工程不匹配。')
    profile=single(source,doc,item) if req['params']['verify'] else None
    # This diagnostic contains only the one oriented mesh. Plate review later
    # slices the verified output copy, with external post-processing disabled.
    report=execute(dest,src,req['params'],scan=mesh,fix=clean,profile=profile)
    report['project_context']=dict(project=folder.name,object=item['id'],plate=item['plate'],
             project_mode=item['mode'],nozzle=profile.settings['nozzle_diameter'][0] if profile else None,
             printer=profile.settings.get('printer_settings_id') if profile else None,
             support=item['support'] if profile else None,isolated=True)
    dump(dest/'report.json',report)


def export(folder,state,req):
    import project3mf
    doc=read(folder/'manifest.json')
    inp=folder/'input.3mf'
    if sha(inp)!=doc['sha256']:
        raise ValueError('工程源副本已变化，未写回。请重新导入。')
    replacements={}
    modes={}
    for oid,job in req['jobs'].items():
        row=find(state['objects'],oid)
        if not (row['editable'] and row['can_export'] and row['job']==job and belongs(folder,job,oid)):
            raise ValueError('选定的修复结果已变动，请重新检查。')
        data=read(get_job(job)/'status.json')
        if data['status']!='done' or not data['stats']['selected_pass']:
            raise ValueError('不能导出未完成或未采纳的修复。')
        item=find(doc['objects'],oid)
        if data['params']['verify'] and data['params']['mode']!=item['mode']:
            modes[oid]=data['params']['mode']
        replacements[oid]=get_job(job)/'Rescued.stl'
    if not replacements:
        raise ValueError('请先选择有效的修复结果。')
    dest=folder/'exports'/req['export']
    dest.mkdir(parents=True)
    if shutil.disk_usage(folder).free<inp.stat().st_size+64*1024**2:
        raise ValueError('磁盘空间不足以生成工程副本。')
    save(folder,state,stage='写入新工程并回读校验',progress=40)
    output=dest/'project.3mf'
    info=project3mf.export_project(inp,replacements,output,wall_modes=modes)
    save(folder,state,stage='核对工程结构与打印盘',progress=55)
    result=project3mf.inspect_project(output)
    def identity(d):
        return ([(p['id'],p['name']) for p in d['plates']],
                [(o['id'],o['plate'],o['build_transform'],o['component_transform']) for o in d['objects']])
    if identity(result)!=identity(doc):
        raise ValueError('回读的盘目录或零件变换不一致，停止导出。')
    for oid,mode in modes.items():
        if find(result['objects'],oid).get('wall_generator')!=mode:
            raise ValueError('对象墙设置未正确写回，停止导出。')
    digest=sha(output)
    check=dict(status='skipped',plates=[])
    if req.get('verify_plates'):
        import project_profile,plate_review
        profile=project_profile.parse(output,result)
        if not profile['verify']:
            raise ValueError('回填件缺少可复切工艺。')
        def progress(pid,i,n):
            save(folder,state,stage=f'整盘复切 · 第 {pid} 盘（{i}/{n}）',progress=60+int(38*(i-1)/n))
        check=plate_review.review(output,dest/'review',result,info['changed_plates'],replacements,progress)
        if sha(output)!=digest:
            raise ValueError('复切期间工程内容发生变化。')
    dump(dest/'report.json',dict(source_sha256=doc['sha256'],sha256=digest,
                                 objects=req['jobs'],wall_modes=modes,validation=info,plate_review=check))
    seq=len(state['exports'])+1
    entry=dict(id=req['export'],name=Path(state['name']).stem+f'_修复_{seq:02d}.3mf',
               created=now(),url=f"/api/projects/{folder.name}/exports/{req['export']}/download",
               objects=list(replacements),jobs=req['jobs'],wall_modes=modes,
               bytes=output.stat().st_size,sha256=digest,plate_review=check)
    state['exports'].append(entry)
    stage={'failed':'副本已保存，整盘复切失败','passed':'副本已保存，整盘复切通过',
           'review':'副本已保存，请检查整盘提示','skipped':'工程副本已生成，未整盘复切'}[check['status']]
    save(folder,state,status='ready',progress=100,stage=stage,error='',running_object=None)


def worker(folder):
    req=read(folder/'request.json')
    if req['kind']=='one':
        one(folder,req)
    else:
        state=read(folder/'state.json')
        if req['kind']=='export':
            export(folder,state,req)
        elif req['kind'] in ('import','scan'):
            doc=roster(folder,state) if req['kind']=='import' else read(folder/'manifest.json')
            scan(folder,state,doc,large=req['kind']=='scan')
        else:
            raise ValueError('未知任务。')


if __name__=='__main__':
    pid=sys.argv[1]
    if not safe_id(pid):
        sys.exit(2)
    workdir=PROJECTS/pid
    try:
        worker(workdir)
    except Exception as e:
        traceback.print_exc()
        dump(workdir/'failed.json',{'message':error_text(e)})
        sys.exit(1)
