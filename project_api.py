"""Local 3MF API. One queue is shared with all existing STL operations."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import traceback

from flask import Blueprint, abort, jsonify, request, send_file

import bbs
import project_work as pw
from pipeline import ROOT, dump, read, phase

api=Blueprint('projects',__name__,url_prefix='/api/projects')
EXAMPLE=ROOT/'examples'/'thin_walls'/'ThinWalls.3mf'
_lock=threading.RLock()
_active={}
queue=None


def location(pid):
    if not pw.safe_id(pid):
        abort(404)
    folder=pw.PROJECTS/pid
    if not (folder/'state.json').is_file():
        abort(404)
    return folder


def arguments(*keys):
    body=request.get_json(silent=True)
    if not isinstance(body,dict) or body.keys()-set(keys):
        raise ValueError('工程操作参数不完整或含有未知字段。')
    return body


def rows_for(state,ids):
    if not isinstance(ids,list) or not ids or len(ids)>len(state['objects']) or not all(isinstance(i,str) for i in ids):
        raise ValueError('请选择工程中的零件。')
    if len(set(ids))!=len(ids):
        raise ValueError('选件重复。')
    rows=[pw.find(state['objects'],i) for i in ids]
    for row in rows:
        if not row['editable']:
            raise ValueError(row['name']+' 为只读件。'+(row['reason'] or ''))
    return rows


def prefix(stage,row):
    return f"{stage} · {row['name']}"


def fail_job(jid,message):
    if jid:
        d=pw.get_job(jid)
        if (d/'status.json').exists() and read(d/'status.json')['status']=='running':
            phase(d,'任务中断',100,status='error',error=message)


def recover(folder, message):
    """Release interrupted tasks. Keep earlier completed results and exports."""
    state=read(folder/'state.json')
    if state['status'] in ('ready','error'):
        return
    for row in state['objects']:
        if row['status']=='scanning':
            row['status']='pending'
        if row['status'] in ('preparing','repairing','queued'):
            fail_job(row.pop('current',None),message)
            fail_job(row['source'],message)
            if row['source'] and read(pw.get_job(row['source'])/'status.json')['status']!='ready':
                row['source']=None
            row.update(status='error',error=message)
    pw.save(folder,state,status='ready' if state['objects'] else 'error',stage='任务中断',
            stopping=False,error=message,running_object=None)


def recover_on_start():
    if not pw.PROJECTS.is_dir():
        return
    for f in pw.PROJECTS.iterdir():
        if pw.safe_id(f.name) and (f/'state.json').exists():
            try:
                recover(f,'上次服务已中断，已保留完成的结果。请继续筛查或重新运行。')
            except Exception:
                traceback.print_exc()


def child(folder,req):
    dump(folder/'request.json',req)
    (folder/'failed.json').unlink(missing_ok=True)
    env=dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',
             OMP_NUM_THREADS='2',MKL_THREADING_LAYER='SEQUENTIAL')
    with (folder/'worker.log').open('ab') as log:
        proc=subprocess.run([sys.executable,'-B','-u','-X','utf8',str(ROOT/'project_work.py'),folder.name],
                            cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,env=env,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if proc.returncode:
        if (folder/'failed.json').is_file():
            raise ValueError(read(folder/'failed.json')['message'])
        raise RuntimeError(f'计算进程退出 {proc.returncode}，请检查模型或改用较小的单件。')


def batch(folder,requests):
    state=read(folder/'state.json')
    failures=0
    stopped=False
    for i,req in enumerate(requests):
        row=pw.find(state['objects'],req['object'])
        if (folder/'stop').exists():
            stopped=True
            fail_job(req.get('job'),'已取消排队。')
            fail_job(req['source'],'已取消排队。')
            if read(pw.get_job(req['source'])/'status.json')['status']!='ready':
                row['source']=None
            row.pop('current',None)
            row.update(status='done' if row['job'] else ('ready' if row['analysis'] else 'pending'))
            continue
        row['status']='repairing' if req.get('job') else 'preparing'
        pw.save(folder,state,running_object=row['id'],progress=round(100*i/len(requests)),
                stage=prefix(f"{i+1}/{len(requests)}",row))
        try:
            child(folder,req)
            if req.get('job'):
                jobid=req['job']
                d=pw.get_job(jobid)
                outcome=read(d/'status.json')
                if outcome['status']!='done':
                    raise ValueError('未生成有效结果。')
                stats=outcome['stats']
                report=read(d/'report.json')
                changed=bool(stats['selected_pass'] and
                             (stats['moved'] or report.get('removed_degenerate_faces') or
                              report.get('topology',{}).get('applied')))
                notices=list(outcome['warnings'])
                if not changed:
                    notices.append('未产生可回填的改变，保留原件。')
                row.update(job=jobid,stats=stats,status='done',error='',can_export=changed,
                           warnings=notices,result_mode=req['params']['mode'])
            else:
                row.update(status='done' if row['job'] else 'ready',error='')
        except Exception as exc:
            failures+=1
            message=pw.error_text(exc)
            fail_job(req['source'],message)
            fail_job(req.get('job'),message)
            if read(pw.get_job(req['source'])/'status.json')['status']!='ready':
                row['source']=None
            row.update(status='error',error=message)
        row.pop('current',None)
        pw.save(folder,state,running_object=None,progress=round(100*(i+1)/len(requests)))
    pw.save(folder,state,status='ready',stage='已停止，保留完成项' if stopped else '处理完成',
            error=f'{failures} 件处理失败，可展开查看并单独重试。' if failures else '',
            running_object=None,stopping=False)


def work(folder,kind,payload):
    try:
        if kind=='batch':
            batch(folder,payload)
        else:
            child(folder,dict(kind=kind,**payload))
    except Exception as ex:
        traceback.print_exc()
        recover(folder,pw.error_text(ex))
    finally:
        with _lock:
            _active.pop(folder.name,None)


def enqueue(folder,kind,payload):
    (folder/'stop').unlink(missing_ok=True)
    _active[folder.name]=kind
    try:
        queue.submit(work,folder,kind,payload)
    except Exception:
        _active.pop(folder.name,None)
        recover(folder,'队列不可用，请稍后重试。')
        raise


def require_ready(folder):
    state=read(folder/'state.json')
    if folder.name in _active or state['status']!='ready':
        abort(409,description='工程仍在处理，请等待当前任务完成。')
    return state


@api.errorhandler(ValueError)
def invalid(e):
    return jsonify(error=pw.error_text(e)),400


@api.get('')
def recent():
    folders=[d for d in pw.PROJECTS.glob('*') if pw.safe_id(d.name) and (d/'state.json').is_file()]
    items=[]
    for d in sorted(folders,key=lambda x:(x/'state.json').stat().st_mtime,reverse=True)[:20]:
        st=read(d/'state.json')
        items.append(dict({k:st.get(k) for k in ('id','name','status','created','error')},
                          updated=int((d/'state.json').stat().st_mtime)))
    return jsonify(projects=items)


@api.post('/upload')
def upload():
    filename=Path(request.args.get('name','')).name
    if not filename.casefold().endswith('.3mf') or not request.content_length or request.content_length<30:
        raise ValueError('请上传完整的 .3mf 工程。')
    if request.content_length>pw.MAX_BYTES:
        abort(413)
    if shutil.disk_usage(ROOT).free<request.content_length+64*1024**2:
        return jsonify(error='磁盘空间不足，无法保存工程副本。'),507
    folder=pw.PROJECTS/pw.uid()
    folder.mkdir(parents=True)
    try:
        with (folder/'input.3mf').open('xb') as stream:
            shutil.copyfileobj(request.stream,stream,1024*1024)
        if (folder/'input.3mf').stat().st_size!=request.content_length:
            raise ValueError('工程传输未完成。')
    except Exception:
        (folder/'input.3mf').unlink(missing_ok=True)
        raise
    with _lock:
        pw.initial(folder,filename[:-4][:160]+'.3mf')
        enqueue(folder,'import',{})
    return jsonify(id=folder.name),202


@api.route('/example.3mf',methods=['GET'])
@api.route('/example',methods=['POST'])
def example():
    if not EXAMPLE.is_file():
        abort(404)
    if request.method=='GET' or request.method=='HEAD':
        return send_file(EXAMPLE,as_attachment=True)
    folder=pw.PROJECTS/pw.uid()
    folder.mkdir(parents=True)
    shutil.copyfile(EXAMPLE,folder/'input.3mf')
    with _lock:
        pw.initial(folder,'薄壁测试工程.3mf')
        enqueue(folder,'import',{})
    return jsonify(id=folder.name),202


@api.get('/<pid>')
def project(pid):
    folder=location(pid)
    with _lock:
        st=read(folder/'state.json')
        # A native worker may still be shutting down after its final save.
        # Wait for it to exit before presenting controls as ready.
        if st['status']=='ready' and pid in _active:
            st['status']={'import':'scanning','scan':'scanning','export':'exporting',
                          'batch':'working'}[_active[pid]]
            st['stage']='正在完成本次处理'
    st['stopping']=st['status'] in ('working','scanning','importing') and (folder/'stop').exists()
    if st.get('running_object') and st['status']=='working':
        row=pw.find(st['objects'],st['running_object'])
        for key in ['source','current']:
            job=row.get(key)
            if job:
                sub=read(pw.get_job(job)/'status.json')
                if sub['status']=='running':
                    st['stage']+=' · '+sub['stage']
                    st['progress']=min(99,st['progress']+round(sub['progress']/max(st.get('batch_size',1),1)))
                    break
    for row in st['objects']:
        if row.get('analysis'):
            row['analysis'].pop('hull',None)
    return jsonify(st)


@api.post('/<pid>/stop')
def stop(pid):
    folder=location(pid)
    with _lock:
        if read(folder/'state.json')['status'] not in ('working','scanning','importing'):
            abort(409,description='没有正在筛查或修复的任务。')
        (folder/'stop').touch()
    return jsonify(id=pid),202


@api.post('/<pid>/scan')
def scan(pid):
    folder=location(pid)
    with _lock:
        st=require_ready(folder)
        pw.save(folder,st,status='scanning',progress=0,stage='等待继续筛查',error='')
        enqueue(folder,'scan',{})
    return jsonify(id=pid),202


@api.post('/<pid>/prepare')
@api.post('/<pid>/run')
def process(pid):
    folder=location(pid)
    prepare=request.path.endswith('/prepare')
    data=arguments('object') if prepare else arguments('objects','params')
    with _lock:
        st=require_ready(folder)
        rows=rows_for(st,[data.get('object')] if prepare else data.get('objects'))
        actions=[]
        jobs={}
        configurations={}
        if not prepare:
            for row in rows:
                params=pw.request_params(row,data.get('params',{}),len(rows)==1)
                if params['verify']:
                    try:
                        bbs._exe_path(None)
                    except FileNotFoundError:
                        raise ValueError('未找到 Bambu Studio，请关闭复切后再试。')
                configurations[row['id']]=params
        for row in rows:
            if row['source'] and read(pw.get_job(row['source'])/'status.json')['status']=='ready':
                if prepare:
                    return jsonify(id=pid,job=row['source']),200
            else:
                row['source']=pw.job_folder(folder,st,row,{}).name
            req=dict(kind='one',object=row['id'],source=row['source'])
            if not prepare:
                req['params']=configurations[row['id']]
                req['job']=pw.job_folder(folder,st,row,req['params']).name
                jobs[row['id']]=req['job']
            actions.append(req)
            row.update(status='queued',current=req.get('job'),error='')
        pw.save(folder,st,status='working',stage='已加入处理队列',progress=0,
                batch_size=len(rows),running_object=None,error='')
        enqueue(folder,'batch',actions)
    if prepare:
        return jsonify(id=pid,job=rows[0]['source']),202
    return jsonify(id=pid,jobs=jobs),202


@api.post('/<pid>/export')
def export(pid):
    folder=location(pid)
    data=arguments('objects','jobs','verify_plates')
    with _lock:
        st=require_ready(folder)
        rows=rows_for(st,data.get('objects'))
        if any(not row['can_export'] or
               (row['status']!='done' and not (row['status']=='error' and 'jobs' in data))
               for row in rows):
            raise ValueError('仅可选择已完成且有有效改动的结果。')
        jobs={row['id']:row['job'] for row in rows}
        if 'jobs' in data and data['jobs']!=jobs:
            abort(409,description='修复结果已变化，请刷新后再导出。')
        export_id=pw.uid()
        verify=data.get('verify_plates',bool(st['profile']['verify'] and all(
            read(pw.get_job(job)/'status.json')['params'].get('verify') for job in jobs.values())))
        if type(verify) is not bool or (verify and not st['profile']['verify']):
            raise ValueError('该工程不支持整盘复切。')
        pw.save(folder,st,status='exporting',stage='等待回填副本',progress=0,error='')
        enqueue(folder,'export',dict(export=export_id,jobs=jobs,verify_plates=verify))
    return jsonify(id=pid,export=export_id),202


def exported(pid,eid):
    folder=location(pid)
    if not pw.safe_id(eid):
        abort(404)
    st=read(folder/'state.json')
    export=next((item for item in st['exports'] if item['id']==eid),None)
    file=folder/'exports'/eid/'project.3mf'
    if export is None or not file.is_file():
        abort(404)
    return file,export


@api.get('/<pid>/exports/<eid>/download')
def download(pid,eid):
    file,entry=exported(pid,eid)
    return send_file(file,download_name=entry['name'],as_attachment=True)


@api.post('/<pid>/exports/<eid>/open')
def open_project(pid,eid):
    file,entry=exported(pid,eid)
    if pw.sha(file)!=entry['sha256']:
        raise ValueError('工程副本在导出后已被改动，请手动检查。')
    try:
        subprocess.Popen([str(bbs._exe_path(None)),str(file)],cwd=file.parent,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except OSError:
        return jsonify(error='未找到 Bambu Studio，可下载副本手动打开。'),503
    return jsonify(ok=True)
