"""Loopback-only UI. A serial queue prevents concurrent large slicer jobs."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import re
import secrets
import subprocess
import sys
import threading
import urllib.request
import webbrowser

from flask import Flask, request, send_file, abort, jsonify, Response
from werkzeug.exceptions import HTTPException

from pipeline import VERSION, ROOT, JOBS, SAMPLE, start, read, dump, phase, parameters
import bbs
import project_api

app=Flask(__name__,static_folder=str(ROOT/'ui'), static_url_path='')
app.config.update(MAX_CONTENT_LENGTH=2*1024**3, SEND_FILE_MAX_AGE_DEFAULT=0)
queue=ThreadPoolExecutor(max_workers=1)
project_api.queue=queue
app.register_blueprint(project_api.api)
# The public workbench starts without the optional local test suite.
dashboard=None
if (ROOT/'regression'/'dashboard.py').is_file():
    from regression import dashboard
    app.register_blueprint(dashboard.api)

routes={'original':'original.stl','repaired':'Rescued.stl','flags':'flags.bin',
        'repaired_flags':'repaired_flags.bin','initial':'initial.bin','project':'output/project.3mf',
        'report':'report.json','layers':'layers.json'}


@app.before_request
def local():
    if request.method=='POST' and request.path!='/api/projects/upload':
        limit=100000084 if request.path=='/api/upload' else 36*1024*1024
        if request.content_length is not None and request.content_length>limit:
            abort(413)
    if not re.fullmatch(r'(localhost|127\.0\.0\.1)(:\d{1,5})?',request.host):
        abort(403)
    if request.headers.get('Sec-Fetch-Site','none') not in ('none','same-origin'):
        abort(403)
    origin=request.headers.get('Origin')
    if origin and origin!='http://'+request.host:
        abort(403)
    if request.method=='POST' and not origin and request.headers.get('Sec-Fetch-Site')!='same-origin':
        abort(403)


@app.after_request
def headers(response):
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Cross-Origin-Resource-Policy']='same-origin'
    if request.path.startswith('/api/'):
        response.headers['Cache-Control']='no-store'
    if request.path.endswith('.js'):
        response.mimetype='text/javascript'
    return response


@app.errorhandler(HTTPException)
def fail(err):
    if err.code==413 and request.path.startswith('/api/projects'):
        return jsonify(error='工程上限为 2 GiB，操作数据上限为 36 MiB。'),413
    return jsonify(error={400:'参数无效',403:'只允许本地工作台操作',404:'未找到任务或文件',
                          413:'文件过大，最多 200 万面'}.get(err.code,err.description)),err.code


@app.get('/')
def index():
    return app.send_static_file('index.html')


def locate(j):
    if not re.fullmatch(r'[a-z0-9_-]{1,48}',j) or not (JOBS/j/'status.json').is_file():
        abort(404)
    return JOBS/j


@app.get('/api/info')
def info():
    try:
        bbs._exe_path(None)
        available=True
    except FileNotFoundError:
        available=False
    demo=None
    if (JOBS/'demo.txt').is_file():
        candidate=(JOBS/'demo.txt').read_text(encoding='utf8').strip()
        if re.fullmatch('[a-z0-9_-]{1,48}',candidate) and (JOBS/candidate/'report.json').is_file():
            demo=candidate
    return jsonify(bbs=available,sample=SAMPLE.is_file() or bool(demo),demo=demo,
                   regression=dashboard.status() if dashboard else None,
                   thin_walls=project_api.EXAMPLE.is_file(),
                   service="mesh-rescue-v1",version=VERSION)


def work(folder):
    try:
        env=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1",
                 OMP_NUM_THREADS="2",MKL_THREADING_LAYER="SEQUENTIAL")
        with (folder/'worker.log').open('wb') as log:
            result=subprocess.run([sys.executable,'-B','-u','-X','utf8',str(ROOT/'worker.py'),folder.name],
                                  cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,env=env,
                                  creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode and read(folder/'status.json')['status']=='running':
            raise ValueError(f"计算进程退出 {result.returncode}，请查看任务目录 worker.log")
    except Exception as e:
        phase(folder,'任务停止',100,status='error',error=str(e)[:350])


def enqueue(folder, data):
    dump(folder/'request.json',data)
    queue.submit(work,folder)
    return jsonify(id=folder.name),202


@app.post('/api/sample')
def sample():
    if not SAMPLE.is_file():
        return jsonify(error='示例源文件不可用，请导入自己的 STL。'),404
    folder=JOBS/secrets.token_hex(12)
    start(folder,SAMPLE.name)
    return enqueue(folder,dict(sample=True))


@app.post('/api/upload')
def upload():
    name=Path(request.args.get('name','')).name
    if not name.lower().endswith('.stl') or not request.content_length or request.content_length<30:
        return jsonify(error='请导入有效的 STL 文件。'),400
    folder=JOBS/secrets.token_hex(12)
    start(folder,name[:240])
    with (folder/'incoming.stl').open('xb') as fp:
        while True:
            block=request.stream.read(1<<20)
            if not block:
                break
            fp.write(block)
    return enqueue(folder,dict(sample=False))


@app.get('/api/jobs/<j>')
def state(j):
    job=locate(j)
    data=read(job/'status.json')
    if (job/'parent.json').is_file():
        data['parent']=read(job/'parent.json')
    return jsonify(data)


@app.post('/api/jobs/<j>/open')
def open_project(j):
    folder=locate(j)
    state=read(folder/'status.json')
    file=folder/routes['project']
    if state['status']!='done' or 'project' not in state['files'] or not file.is_file():
        return jsonify(error='请先完成复切。'),409
    try:
        # Explicit user action. Open the editable geometry project, never a print task.
        subprocess.Popen([str(bbs._exe_path(None)),str(file)],cwd=folder,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except OSError:
        return jsonify(error='未找到 Bambu Studio，可下载 3MF 手动打开。'),503
    return jsonify(ok=True)


@app.post('/api/jobs/<j>/run')
def process(j):
    if (locate(j)/'parent.json').exists():
        return jsonify(error='请在所属 3MF 工程中重新运行此零件。'),409
    prev=read(locate(j)/'status.json')
    if prev['status'] not in ('ready','done'):
        return jsonify(error='请等检测完成再开始修复。'),409
    source=locate(prev.get('source',j))
    try:
        params=parameters(request.get_json(),prev['stats']['faces'])
    except ValueError as e:
        return jsonify(error=str(e)),400
    folder=JOBS/secrets.token_hex(12)
    start(folder,prev['name'],params)
    return enqueue(folder,dict(source=source.name,params=params))


@app.post('/api/jobs/<j>/opposite')
def opposite(j):
    """Preview a single hop across measured thin walls, never a screen-space through brush."""
    import numpy as np
    state=read(locate(j)/'status.json')
    if state['status'] not in ('ready','done'):
        return jsonify(error='请等检测完成再补选。'),409
    source=locate(state.get('source',j))
    data=request.get_json()
    if not isinstance(data,dict) or data.keys()-{'target','force','protect'}:
        return jsonify(error='补选参数无效。'),400
    count=state['stats']['faces']
    try:
        p=parameters(dict(data,scope='selected'),count)
    except ValueError as exc:
        return jsonify(error=str(exc)),400
    if not (source/'scan.npz').is_file():
        return jsonify(error='未找到原件检测记录，请重新载入。'),409
    with np.load(source/'scan.npz',allow_pickle=False) as scan:
        a,b,width=scan['src'],scan['dst'],scan['width']
    selected=np.zeros(count,bool)
    selected[p['force']]=True
    pairs=(width<p['target']) & (selected[a] | selected[b])
    extra=np.zeros(count,bool)
    extra[a[pairs]]=True
    extra[b[pairs]]=True
    extra[selected]=False
    extra[p['protect']]=False
    return Response(np.flatnonzero(extra).astype('<u4').tobytes(),mimetype='application/octet-stream')


@app.get('/api/jobs/<j>/<key>')
def artifact(j,key):
    if key not in routes:
        abort(404)
    folder=locate(j)
    state=read(folder/'status.json')
    if state['status'] not in ('ready','done') or request.path not in state['files'].values():
        abort(404)
    file=folder/routes[key]
    if not file.is_file():
        abort(404)
    if key in ('repaired','project','report'):
        stem=Path(state['name']).stem
        return send_file(file,as_attachment=True,download_name=stem+'_Rescued'+file.suffix)
    return send_file(file,mimetype='application/json' if key=='layers' else 'application/octet-stream')


@app.get('/api/jobs/<j>/layer/<side>/<int:i>')
def layer(j,side,i):
    job=locate(j)
    state=read(job/'status.json')
    if (state['status']!='done' or 'layers' not in state['files'] or
        side not in ('before','after') or not (job/(side+'.idx')).is_file()):
        abort(404)
    index=read(job/(side+'.idx'))
    if i+1>=len(index):
        abort(404)
    with (job/(side+'.bin')).open('rb') as fp:
        fp.seek(index[i])
        data=fp.read(index[i+1]-index[i])
    return Response(data,mimetype='application/octet-stream')


if __name__=='__main__':
    from werkzeug.serving import make_server
    if dashboard:
        dashboard.ensure_watcher()
    port=int(os.environ.get("MESH_RESCUE_PORT","8773"))
    if port and '--no-browser' not in sys.argv:
        url=f"http://127.0.0.1:{port}/"
        try:
            with urllib.request.urlopen(url+"api/info",timeout=1) as r:
                import json
                if json.load(r).get('service')=='mesh-rescue-v1':
                    webbrowser.open(url)
                    sys.exit(0)
        except (OSError,ValueError,AttributeError):
            pass
    with make_server("127.0.0.1",port,app,threaded=True) as http:
        project_api.recover_on_start()
        url=f"http://127.0.0.1:{http.server_port}/"
        print("薄面拯救器  "+url,flush=True)
        if '--no-browser' not in sys.argv:
            threading.Timer(.3,webbrowser.open,args=(url,)).start()
        http.serve_forever()
