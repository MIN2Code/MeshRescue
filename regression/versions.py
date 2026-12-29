"""Source fingerprints, fixed fixture and cross-process locks. Standard library only."""
from __future__ import annotations

import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import tempfile
import time
import zipfile

ROOT=Path(__file__).resolve().parents[1]
RUNS=ROOT/'runs'/'regression'
FIXTURE='examples/thin_walls/ThinWalls.3mf'
MANIFEST='examples/thin_walls/manifest.json'
VERIFY='examples/thin_walls/verify.py'
CONFIG=dict(mode='project',verify=True,direction='auto',target=.45,max_move=.18,
            shape_guard=True,max_passes=2,protect=[],force=[])
PARTS=['2','4','8','10']
GOLDEN_SHA='5baf0a90a651389e59d27baae9528551d98cf50feddbe9ff221a25fdc24f5c4c'
VERIFY_SHA='1c776b7b2a11c2c79a1f824ebfb96ff50af66e04f0252dba9e9ae169ad008aad'
SLICER_VERSION='02.09.02.65'
PARAMETERS_SHA='0f3f9b0a969a1863508e5537ad813f946a967cc6c7662bfe0a8f6ed8cdc38396'
# New algorithm modules at the root are included automatically. The dashboard,
# server and validation machinery are outside the repair computation.
EXCLUDE={'server.py','project_api.py','worker.py','screen.py'}
FIXED=(FIXTURE,MANIFEST,VERIFY,'P2S.json','requirements.txt')
WORKER=('regression/__init__.py','regression/execute.py','regression/slicer.py','regression/skirt.py')


class Busy(Exception):
    pass


class Lock:
    """A one-byte OS lock is released even after a crash."""
    def __init__(self,file):
        self.path=file
        self.stream=None

    def __enter__(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        f=self.path.open('a+b')
        if f.tell()==0:
            f.write(b'0')
            f.flush()
        f.seek(0)
        deadline=time.monotonic()+(10 if self.path.name=='queue.lock' else 0)
        while True:
            try:
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic()>=deadline:
                    f.close()
                    raise Busy(str(self.path)) from exc
                time.sleep(.08)
        self.stream=f
        return self

    def __exit__(self,*args):
        self.stream.close()


def persist(path, value):
    """Do not expose a partially written report to the web view or a second CLI."""
    path.parent.mkdir(parents=True,exist_ok=True)
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',encoding='utf-8',delete=False) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        for i in range(10):
            try:
                os.replace(tmp.name,path)
                break
            except PermissionError:
                if i==9:
                    raise
                time.sleep(.05*(i+1))
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def baseline():
    data=gzip.decompress((ROOT/'regression/v13.json.gz').read_bytes())
    if sha256(data).hexdigest()!=GOLDEN_SHA:
        raise ValueError('固定 V1.3 测量记录校验失败，禁止替换基线。')
    return json.loads(data)


def fingerprint(files):
    return sha256(json.dumps(files,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def names():
    dynamic=[p.name for p in ROOT.glob('*.py') if p.name not in EXCLUDE]
    return sorted(dynamic+list(FIXED))


def source_bytes(name):
    path=ROOT/name
    if path.resolve().parent!=(ROOT/Path(name).parent).resolve() or not path.resolve().is_relative_to(ROOT):
        raise ValueError('回归输入不能链接到项目以外')
    return path.read_bytes()


def capture():
    return {n:source_bytes(n) for n in names()}


def hashes(files):
    return {k:sha256(v).hexdigest() for k,v in files.items()}


def skirt_config(name='skirt'):
    # Private geometry is never included in a code snapshot or exposed on the web.
    folder=ROOT/'.local-fixtures'
    path=folder/(name+'.3mf')
    if not (folder/'skirt.enabled').exists() and not any(folder.glob('skirt*.3mf')):
        return None
    if not path.is_file() or path.resolve().parent!=folder or path.stat().st_size>32_000_000:
        return 'missing'
    return sha256(path.read_bytes()).hexdigest()


def test_hash():
    harness=hashes({n:source_bytes(n) for n in (*WORKER,'regression/compare.py')})
    return fingerprint(dict(parameters=CONFIG,objects=PARTS,harness=harness,
                            skirt=skirt_config(),raw=skirt_config('skirt_original')))


def make_input(source):
    files=hashes(source)
    return dict(code_hash=fingerprint(files),test_hash=test_hash(),source_files=files,
                parameters=CONFIG,objects=PARTS,skirt_fixture=skirt_config(),raw_fixture=skirt_config('skirt_original'),
                environment=dict(python=platform.python_version(),slicer='Bambu Studio',
                                 slicer_version='待测',fixture_sha256=files[FIXTURE],
                                 manifest_sha256=files[MANIFEST],verify_sha256=files[VERIFY]))


def snapshot(source,path):
    with zipfile.ZipFile(path,'x',zipfile.ZIP_DEFLATED) as z:
        for n,data in source.items():
            z.writestr(n,data)
        for n in WORKER:
            z.writestr(n,source_bytes(n))


def unpack(path,work,expected):
    # No extractall and no archive-supplied paths outside the allowlist.
    with zipfile.ZipFile(path) as z:
        names=set(expected)|set(WORKER)
        if set(z.namelist())!=names or len(z.infolist())!=len(names):
            raise ValueError('快照文件清单与版本不符')
        for n in names:
            if n not in FIXED+WORKER and (Path(n).name!=n or not n.endswith('.py')):
                raise ValueError('快照包含越界路径')
            body=z.read(n)
            if (n in expected and sha256(body).hexdigest()!=expected[n]) or (
                    n in WORKER and body!=source_bytes(n)):
                raise ValueError('快照内容变化，已阻止混合版本')
            dest=work/n
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(body)
    (work/'.isolated').touch()
