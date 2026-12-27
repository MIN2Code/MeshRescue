"""Local algorithm-save trigger. No network access, system service or login hook."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

from . import versions as v
from . import runner

QUIET_SECONDS=8
INTERVAL=2


class Debounce:
    """Ignore repeated saves of identical content, including touches by an IDE."""
    def __init__(self,seconds=QUIET_SECONDS):
        self.seconds=seconds
        self.pending=None
        self.since=0.
        self.sent=None

    def ready(self,digest,now):
        if digest!=self.pending:
            self.pending=digest
            self.since=now
        return digest!=self.sent and now-self.since>=self.seconds


def submit(source,trigger,force=False):
    with v.Lock(v.RUNS/'queue.lock'):
        return runner.enqueue(source,trigger,force)


def enabled():
    path=v.RUNS/'auto.json'
    return path.is_file() and v.read(path).get('enabled') is True


def alive():
    try:
        with v.Lock(v.RUNS/'watch.lock'):
            return False
    except v.Busy:
        return True


def launch(*args):
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',PYTHONIOENCODING='utf-8',
             OMP_NUM_THREADS='2',MKL_THREADING_LAYER='SEQUENTIAL',OPENBLAS_NUM_THREADS='1')
    v.RUNS.mkdir(parents=True,exist_ok=True)
    with (v.RUNS/'watch.log').open('ab') as f:
        return subprocess.Popen([sys.executable,'-B','-u','-m','regression',*args],
            cwd=v.ROOT,stdout=f,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
            env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


def ensure_watcher():
    if enabled() and not alive():
        return launch('--watch')
    return None


def settings(on):
    v.persist(v.RUNS/'auto.json',dict(enabled=on))
    if on:
        ensure_watcher()
    for i in range(40):
        if alive()==on:
            return
        time.sleep(.2)
    raise RuntimeError('自动回归进程未按预期切换，请查看 runs/regression/watch.log')


def save_status(**extra):
    v.persist(v.RUNS/'watch-status.json',dict(pid=os.getpid(),at=runner.now(),**extra))


def run():
    # Only one watcher per local checkout. Snapshot files here while the
    # previous test runs in its own process, so intermediate stable revisions
    # are not silently replaced by the final file content.
    with v.Lock(v.RUNS/'watch.lock'):
        if not enabled():
            print('尚未启用，请先执行 python -m regression --enable-auto')
            return 2
        pending=Debounce()
        first=True
        child=None
        prev_meta=None
        last_status=None
        prev_scan=0.
        digest=None
        files={}
        while enabled():
            try:
                now=time.monotonic()
                meta=[]
                for name in v.names():
                    st=(v.ROOT/name).stat()
                    meta.append((name,st.st_mtime_ns,st.st_size))
                if prev_meta!=meta or now-prev_scan>=60:
                    files=v.capture()
                    digest=v.fingerprint(v.hashes(files))
                    prev_scan=now
                    prev_meta=meta
                if pending.ready(digest,now):
                    # A path can be replaced while hashing. Check it again
                    # after the quiet interval before committing a revision.
                    current=v.capture()
                    actual=v.fingerprint(v.hashes(current))
                    if actual!=digest:
                        prev_meta=None
                        pending.ready(actual,now)
                        continue
                    job=submit(current,'startup' if first else 'watch')
                    if job:
                        print('已排入回归',job.name,flush=True)
                    pending.sent=actual
                    first=False
                count=sum(1 for _ in v.RUNS.glob('20*/queued.json'))
                if count and (child is None or child.poll() is not None):
                    try:
                        with v.Lock(v.RUNS/'run.lock'):
                            pass
                    except v.Busy:
                        pass
                    else:
                        child=launch('--drain')
                status='settling' if digest!=pending.sent else ('running' if count else 'idle')
                if status!='idle' or now-prev_scan<INTERVAL or first or status!=last_status:
                    save_status(status=status,code_hash=digest,pending=count)
                last_status=status
            except v.Busy:
                pass
            except Exception as exc:
                prev_meta=None
                print('监听检查失败',str(exc),flush=True)
                save_status(status='error',reason=str(exc))
            time.sleep(INTERVAL)
        save_status(status='stopped')
    return 0
