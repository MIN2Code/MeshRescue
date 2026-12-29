"""Versioned, isolated ThinWalls runs, with two independent comparison anchors."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
import uuid

from . import versions as v
from .compare import compare
from .report import render


EXIT={'pass':0,'regression':1,'error':2,'incompatible':3}
REF_HASH='08e148f5897de4686533b01564b97404fa2e03d0bbb9294c9aeb9b8d82060803'


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def new_id(digest):
    return datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'-'+digest[:10]+'-'+uuid.uuid4().hex[:5]


def seed():
    path=v.ROOT/'regression/v13-source.json'
    if sha256(path.read_bytes()).hexdigest()!=REF_HASH:
        raise ValueError('V1.3 版本清单校验失败。')
    return v.read(path)


def history():
    for path in sorted(v.RUNS.glob('20*/summary.json'),reverse=True):
        row=v.read(path)
        if row.get('id')!=path.parent.name:
            raise ValueError('回归记录与目录编号不一致。')
        yield row


def previous(entries,digest,reference):
    """Repeat runs of the same revision must not mask its changes."""
    return next((row for row in entries if row['status'] in ('pass','regression')
                 and row['code_hash']!=digest),reference)


def previous_data(row,golden):
    if row['id']=='V1.3':
        return golden
    file=v.RUNS/row['id']/'measurements.json'
    if sha256(file.read_bytes()).hexdigest()!=row['measurements_sha256']:
        raise ValueError('上一版测量文件已改动，不自动切换对照版本。')
    return v.read(file)


def changed(old,new):
    return sorted(n for n in set(old)|set(new) if old.get(n)!=new.get(n))


def links(entries,prefix):
    result=[]
    for row in entries[:16]:
        item={k:row.get(k) for k in ('id','started_at','status','code_hash','elapsed_seconds','wall_hits')}
        item['href']=prefix+item['id']+'/report.html'
        result.append(item)
    return result


def publish(folder,summary,entries):
    obj={**summary,'history':links(entries,'../'),'artifact_prefix':''}
    html=render(obj)
    newest={**summary,'history':links(entries,''),'artifact_prefix':folder.name+'/'}
    current=render(newest)
    v.persist(folder/'summary.json',obj)
    v.persist(folder/'report.html',html)
    v.persist(v.RUNS/'latest.html',current)
    v.persist(v.RUNS/'latest.json',newest)


def enqueue(source,trigger,force=False):
    """Called inside the queue lock; enqueue a complete immutable source tree."""
    req=v.make_input(source)
    digest=req['code_hash']
    queued=sorted(v.RUNS.glob('20*/queued.json'))
    if not force:
        if queued:
            last=v.read(queued[-1])
        elif (v.RUNS/'latest.json').exists():
            last=v.read(v.RUNS/'latest.json')
            if last.get('status') not in ('pass','regression'):
                last={}
        else:
            last={}
        if last.get('code_hash')==digest and last.get('test_hash')==req['test_hash']:
            return None
    job=v.RUNS/new_id(digest)
    job.mkdir(parents=True)
    v.snapshot(source,job/'source.zip')
    req.update(id=job.name,trigger=trigger,queued_at=now(),
               snapshot_sha256=sha256((job/'source.zip').read_bytes()).hexdigest())
    v.persist(job/'input.json',req)
    v.persist(job/'queued.json',dict(code_hash=digest,test_hash=req['test_hash']))
    return job


def check_input(req,reference,folder):
    config=req['environment']
    drift=[]
    for k,ref in [('fixture_sha256',reference['original_sha256']),
                  ('manifest_sha256',reference['manifest_sha256']),('verify_sha256',v.VERIFY_SHA)]:
        if config[k]!=ref:
            drift.append(k)
    if v.fingerprint(dict(parameters=req['parameters'],objects=req['objects']))!=v.PARAMETERS_SHA:
        drift.append('修复参数')
    if req.get('test_hash')!=v.test_hash():
        drift.append('排队期间测试工具发生了变化')
    if req.get('skirt_fixture'):
        from .skirt import SHA,RAW
        if req['skirt_fixture']!=SHA or req['raw_fixture']!=RAW:
            drift.append('裙摆测试件丢失或已变更')
    if drift:
        raise ValueError('固定测试条件已变化，未运行：'+'、'.join(drift))
    if sha256((folder/'source.zip').read_bytes()).hexdigest()!=req['snapshot_sha256']:
        raise RuntimeError('版本快照校验失败。')


def measure(folder,req):
    env=dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',
             MKL_THREADING_LAYER='SEQUENTIAL',OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1')
    # Never import a working-tree algorithm over a previously queued snapshot.
    env.pop('PYTHONPATH',None)
    with tempfile.TemporaryDirectory(dir=folder,prefix='work-') as tmp:
        work=Path(tmp)
        v.unpack(folder/'source.zip',work,req['source_files'])
        if req.get('skirt_fixture'):
            import shutil
            shutil.copyfile(v.ROOT/'.local-fixtures/skirt.3mf',work/'skirt.3mf')
            shutil.copyfile(v.ROOT/'.local-fixtures/skirt_original.3mf',work/'skirt_original.3mf')
        env.update(TMP=tmp,TEMP=tmp)
        with (folder/'run.log').open('wb') as log:
            code=subprocess.run([sys.executable,'-B','-u','-m','regression.execute',str(folder)],
                cwd=work,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=1800,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).returncode
        if code:
            tail=(folder/'run.log').read_text(encoding='utf-8',errors='replace').strip().splitlines()
            last=tail[-1][:250] if tail else '请查看 run.log'
            raise RuntimeError(f'实切或验证失败（退出码 {code}） · {last}')


def verdict(previous_result,baseline_result,warnings=()):
    tests=(previous_result,baseline_result)
    if any(x['status']=='incompatible' for x in tests):
        return 'incompatible'
    if warnings or any(x['status']=='regression' for x in tests):
        return 'regression'
    return 'pass'


def run(folder):
    start=time.monotonic()
    records=[]
    summary={'id':folder.name,'code_hash':'','status':'running','started_at':now(),'elapsed_seconds':0,
             'command':'python -B -m regression','reasons':[],'comparison':None,
             'baseline_comparison':None,'previous':{},'reference':{}}
    try:
        req=v.read(folder/'input.json')
        if req['id']!=folder.name or req['code_hash']!=v.fingerprint(req['source_files']):
            raise ValueError('版本清单与快照编号不匹配。')
        summary.update(req)
        records=[row for row in history() if row['id']!=folder.name]
        golden=v.baseline()
        ref=seed()
        parent=previous(records,req['code_hash'],ref)
        for key,item in [('previous',parent),('reference',ref)]:
            summary[key]={k:item[k] for k in ('id','code_hash')}
        summary['changed_files']=changed(parent['source_files'],req['source_files'])
        publish(folder,summary,records)
        old_data=previous_data(parent,golden)
        try:
            check_input(req,golden,folder)
        except ValueError as ex:
            summary.update(status='incompatible',reasons=[str(ex)])
        else:
            measure(folder,req)
            data=v.read(folder/'measurements.json')
            evidence=v.read(folder/'evidence.json')
            summary['environment'].update({k:evidence[k] for k in ('slicer','slicer_version')})
            summary.update(measurements_sha256=sha256((folder/'measurements.json').read_bytes()).hexdigest(),
                           repaired_sha256=evidence['repaired_sha256'],repaired_ids=evidence['repaired_ids'],
                           wall_hits=data['totals']['wall']['after_hits'])
            if evidence['slicer_version']!=v.SLICER_VERSION:
                summary.update(status='incompatible',
                               reasons=['Bambu Studio 版本与 V1.3 基准不同，请先复核切片环境。'])
            else:
                a=compare(old_data,data)
                b=compare(golden,data)
                summary.update(comparison=a,baseline_comparison=b,status=verdict(a,b,evidence['warnings']))
                summary['reasons']=list(dict.fromkeys(list(evidence['warnings'])+a['reasons']+b['reasons']))
                for key in (('skirt','skirt_original') if req.get('skirt_fixture') else ()):
                    from . import skirt
                    current=v.read(folder/(key+'.json'))
                    prior=next((r for r in records if r['status'] in ('pass','regression')
                                and r['code_hash']!=req['code_hash'] and r.get(key)),None)
                    previous_case=prior[key]['current'] if prior else skirt.reference(key=='skirt_original')
                    case=skirt.compare(previous_case,current)
                    if current.get('warning'):
                        case['reasons'].append(current['warning'])
                        if case['status']=='pass':
                            case['status']='regression'
                    summary[key]=dict(**case,current=current,previous=previous_case,
                        previous_id=prior['id'] if prior else '本件修复前整盘实测')
                    summary['reasons'].extend(('原件 · ' if key=='skirt_original' else '01 · ')+x for x in case['reasons'])
                    summary['status']=verdict(dict(status=summary['status']),case)
    except Exception as e:
        summary.update(status='error',reasons=[str(e)[:500] or type(e).__name__])
        with (folder/'run.log').open('a',encoding='utf-8') as fp:
            traceback.print_exc(file=fp)
    summary.update(elapsed_seconds=round(time.monotonic()-start,2),ended_at=now())
    publish(folder,summary,records)
    print(f"{summary['id']}  {summary['status']}  {summary.get('wall_hits','—')} / 1193  ·  "
          f"{summary['elapsed_seconds']} s",flush=True)
    for msg in summary['reasons'][:8]:
        print(msg,flush=True)
    print(folder/'report.html',flush=True)
    return EXIT[summary['status']]


def drain():
    """A second process may submit while a run is in flight; execute strictly in order."""
    with v.Lock(v.RUNS/'run.lock'):
        result=0
        while True:
            with v.Lock(v.RUNS/'queue.lock'):
                pending=sorted(v.RUNS.glob('20*/queued.json'))
            if not pending:
                return result
            folder=pending[0].parent
            if (folder/'summary.json').exists():
                # A worker was interrupted. Partial files are not usable evidence.
                try:
                    state=v.read(folder/'summary.json')
                except (ValueError,OSError):
                    state=dict(status='running',id=folder.name,code_hash='',started_at=now())
                if state.get('status')=='running':
                    state.update(status='error',ended_at=now(),reasons=['上次测试中断，结果未用作对照。'])
                    publish(folder,state,[])
                    result=2
            else:
                result=run(folder) or result
            with v.Lock(v.RUNS/'queue.lock'):
                (folder/'queued.json').unlink(missing_ok=True)
