"""Opt-in end-to-end watcher acceptance. Uses a disposable project, no live edits."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from regression import versions as v


def check():
    def until(condition, seconds=900):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            if condition():
                return
            time.sleep(.4)
        raise TimeoutError('没有收到预期的自动回归结果。')

    with TemporaryDirectory(prefix='watch-acceptance-',dir=v.RUNS) as tmp:
        root=Path(tmp)
        folder=root/'runs/regression'
        folder.mkdir(parents=True)
        for rel,data in v.capture().items():
            dst=root/rel
            dst.parent.mkdir(exist_ok=True,parents=True)
            dst.write_bytes(data)
        for src in (ROOT/'regression').glob('*'):
            if src.is_file() and src.suffix in ('.py','.json','.gz'):
                (root/'regression').mkdir(exist_ok=True)
                shutil.copyfile(src,root/'regression'/src.name)
        if v.skirt_config():
            private=root/'.local-fixtures'
            private.mkdir()
            shutil.copyfile(ROOT/'.local-fixtures/skirt.3mf',private/'skirt.3mf')
            shutil.copyfile(ROOT/'.local-fixtures/skirt_original.3mf',private/'skirt_original.3mf')
        # The reference is a real validated run of this same revision.
        first=v.read(v.RUNS/'latest.json')
        assert first['status']=='pass' and first['code_hash']==v.make_input(v.capture())['code_hash']
        shutil.copytree(v.RUNS/first['id'],folder/first['id'])
        v.persist(folder/'latest.json',first)
        v.persist(folder/'auto.json',{'enabled':True})
        out=folder/'output.log'
        history=lambda:sorted(folder.glob('20*/summary.json'))
        status=lambda:v.read(folder/'watch-status.json')
        env=dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1')
        with out.open('wb') as log:
            proc=subprocess.Popen([sys.executable,'-B','-u','-m','regression','--watch'],
                                  cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            until(lambda:(folder/'watch-status.json').is_file() and status()['status']=='idle',30)
            assert len(history())==1
            code=root/'geometry.py'
            original=code.read_bytes()
            (root/'README.md').write_text('mock docs',encoding='utf8')
            code.touch()
            time.sleep(3)
            assert len(history())==1
            marker=b'    use = (s.width < target)'
            assert original.count(marker)==1
            code.write_bytes(original+b'\n# simulated in-progress edit\n')
            time.sleep(2.5)
            code.write_bytes(original.replace(marker,b'    return v.copy(), hard\n'+marker))
            until(lambda:len(history())==2,35)
            print('Queued changed algorithm after consecutive saves',flush=True)
            assert v.read(history()[-1])['status']=='running'
            # Change it back while the first test is running. The two versions
            # must never mix, and exactly one follow-up test should be queued.
            code.write_bytes(original)
            until(lambda:len(history())==3)
            first_bad=v.read(history()[1])
            print('Failure caught:',first_bad['status'],first_bad.get('wall_hits'),flush=True)
            assert first_bad['status']=='regression' and first_bad['changed_files']==['geometry.py']
            assert first_bad['comparison']['totals']['wall']['lost']>0
            assert first_bad['previous']['id']==first['id']
            until(lambda:not list(folder.glob('20*/queued.json')))
            time.sleep(3)
            assert len(history())==3
            restored=v.read(history()[2])
            assert restored['status']=='pass' and restored['code_hash']==first['code_hash']
            assert restored['previous']['id']==first_bad['id']
            assert restored['comparison']['totals']['wall']['gained']>0
            assert restored['baseline_comparison']['totals']['wall']['lost']==0
            print('Restored:',restored['status'],restored['wall_hits'],flush=True)
            evidence=dict(test='Disposable copy only. No edits to the working algorithm.',
                          unrelated_save_ignored=True,coalesced=True,queued_during_run=True,
                          records=[{k:row[k] for k in ('id','code_hash','status','wall_hits','previous','trigger',
                                                       'elapsed_seconds','changed_files')}
                                   for row in (first,first_bad,restored)])
            for title,row in [('regression',first_bad),('recovered',restored)]:
                evidence[title]=row['comparison']['totals']
            v.persist(v.RUNS/'watch-acceptance.json',evidence)
        finally:
            v.persist(folder/'auto.json',{'enabled':False})
            proc.wait(timeout=15)
            if (folder/'watch.log').exists():
                print((folder/'watch.log').read_text(encoding='utf8')[-540:])
            print(out.read_text(encoding='utf8')[-600:])


if __name__=='__main__':
    if not __debug__:
        raise ValueError('请不要使用 -O')
    check()
