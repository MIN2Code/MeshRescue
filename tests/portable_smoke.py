"""Exercise the release in a fresh Windows directory without a developer PATH."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import socket


def smoke(binary, with_slicer):
    if not binary.is_file():
        raise SystemExit('Build the EXE before testing: '+str(binary))
    system = Path(os.environ['SystemRoot'])
    env = {k: os.environ[k] for k in ('SystemRoot','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA','COMSPEC') if k in os.environ}
    env.update(PATH=str(system/'System32')+';'+str(system))
    if with_slicer:
        env['BAMBU_STUDIO_EXE'] = with_slicer
    with tempfile.TemporaryDirectory(dir=binary.parent, prefix='免安装 验证 ') as tmp:
        folder=Path(tmp)
        exe=folder/'MeshRescue.exe'
        shutil.copyfile(binary,exe)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            env['MESH_RESCUE_PORT']=str(sock.getsockname()[1])
        base='http://127.0.0.1:'+env['MESH_RESCUE_PORT']
        def api(path,data=None):
            req=urllib.request.Request(base+path,headers={'Origin':base,'Content-Type':'application/json'},
                                        data=json.dumps(data).encode() if data is not None else None)
            with urllib.request.urlopen(req,timeout=8) as res:
                return json.load(res)
        def wait_for(path,states):
            for _ in range(480):
                data=api(path)
                if data['status']=='error' or data.get('error'):
                    for plate in folder.glob('MeshRescue-data/*/app/runs/jobs/*/base/project.3mf'):
                        debug=binary.parent.parent/'runs'/'portable14'/'diagnostic'
                        debug.mkdir(parents=True,exist_ok=True)
                        shutil.copyfile(plate,debug/'project.3mf')
                        shutil.copyfile(plate.parent/'slice'/'result.json',debug/'result.json')
                        print('Failed request stored at',debug)
                    for worker in folder.glob('MeshRescue-data/*/app/runs/projects/*/worker.log'):
                        print(worker.read_text(encoding='utf8',errors='replace')[-1900:])
                    raise RuntimeError([o.get('error') for o in data.get('objects',[])] or data.get('error'))
                if data['status'] in states:
                    return data
                time.sleep(.5)
            raise TimeoutError(path)
        # The launcher watches this process handle, so only the server started
        # for this test exits when the test requests shutdown.
        with (folder/'test.log').open('wb') as log:
            proc=subprocess.Popen([str(exe),'--smoke-test'],env=env,cwd=folder,stdin=subprocess.PIPE,
                                  stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline=time.monotonic()+65
            while time.monotonic()<deadline:
                if proc.poll() is not None:
                    raise RuntimeError((folder/'test.log').read_text(encoding='utf8',errors='replace')[-800:])
                try:
                    info=api('/api/info')
                    break
                except OSError:
                    time.sleep(.45)
            else:
                raise TimeoutError('Server did not start: '+(folder/'test.log').read_text(encoding='utf8',errors='replace')[-700:])
            assert info['version']=='1.4.1' and info['thin_walls'] and not info.get('sample')
            with urllib.request.urlopen(base+'/',timeout=8) as res:
                home=res.read().decode('utf8')
            assert '薄面拯救器' in home and 'Mesh Rescue v'+info['version'] in home
            assert not with_slicer or info['bbs']
            print('Server:',info,flush=True)
            pid=api('/api/projects/example',{})['id']
            path='/api/projects/'+pid
            state=wait_for(path,['ready'])
            assert len(state['plates'])==2 and len(state['objects'])==5
            params={'mode':'project','verify':bool(with_slicer),'max_passes':2}
            jobs=api(path+'/run',{'objects':['2'],'params':params})['jobs']
            state=wait_for(path,['ready'])
            step=next(o for o in state['objects'] if o['id']=='2')
            assert step['can_export'] and step['stats']['moved']>0,step.get('error')
            print('Repaired Step, moved',step['stats']['moved'],flush=True)
            api(path+'/export',{'objects':['2'],'jobs':jobs,'verify_plates':bool(with_slicer)})
            export=wait_for(path,['ready'])['exports'][-1]
            review=export['plate_review']
            assert review['status'] in (('passed','review') if with_slicer else ('skipped',)),review
            assert not with_slicer or review['plates'][0]['objects'][0]['id']=='2'
            print('Export:',export['bytes'],'plate:',review['status'],flush=True)
            subprocess.run([str(exe),'--no-browser'],env=env,cwd=folder,timeout=30,check=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            assert api('/api/info')['service']=='mesh-rescue-v1'
        finally:
            if proc.poll() is None:
                proc.communicate(input=b'\n',timeout=20)
            print((folder/'test.log').read_text(encoding='utf8',errors='replace')[-380:])
        assert proc.returncode==0
        print('Portable smoke passed')


if __name__=='__main__':
    smoke(Path(sys.argv[1]).resolve(),sys.argv[2] if len(sys.argv)>2 else None)
