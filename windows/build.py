"""Build a self-extracting Windows x64 workbench from a pinned embeddable interpreter and wheels."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZipFile, ZIP_DEFLATED

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
CACHE=ROOT/'runs/portable14/wheels'
DEST=ROOT/'dist'
LOCK=json.loads((HERE/'runtime-lock.json').read_text(encoding='utf8'))
CRT='Microsoft.VC143.'


def digest(file):
    h=hashlib.sha256()
    with file.open('rb') as stream:
        for data in iter(lambda:stream.read(1048576),b''):
            h.update(data)
    return h.hexdigest()


def fetch(rec):
    target=CACHE/rec['file']
    if not target.is_file():
        CACHE.mkdir(parents=True,exist_ok=True)
        with urllib.request.urlopen(rec['url'],timeout=180) as src,target.open('xb') as dst:
            shutil.copyfileobj(src,dst)
    if digest(target)!=rec['sha256']:
        raise ValueError('Verify the cached file before retrying: '+target.name)
    return target


def unpack(runtime):
    runtime.mkdir()
    lib=runtime/'packages'
    notices=[]
    for dep in LOCK:
        file=fetch(dep)
        print('Bundling',file.name,flush=True)
        with ZipFile(file) as z:
            for name in z.namelist():
                path=Path(name)
                if name.endswith('/') or '__pycache__' in path.parts:
                    continue
                if path.drive or path.is_absolute() or '..' in path.parts:
                    raise ValueError('Unexpected archive member')
                if file.suffix=='.zip':
                    output=runtime/path
                else:
                    if path.parts[0].endswith('.data'):
                        if path.parts[1] not in ('purelib','platlib'):
                            continue
                        path=Path(*path.parts[2:])
                    if path.parts[0]=='open3d' and not (path.parts[1]=='cpu' or path.name=='tbb12.dll'):
                        continue
                    if path.suffix in ('.lib','.pdb','.exp'):
                        continue
                    output=lib/path
                output.parent.mkdir(parents=True,exist_ok=True)
                with z.open(name) as src,output.open('xb') as dst:
                    shutil.copyfileobj(src,dst)
                if path.name.upper().startswith(('LICENSE','NOTICE','COPYING')):
                    notices.append(str(output.relative_to(runtime.parent)))
    # Only the official CPU bindings are used for ray casting. No web viewer,
    # notebooks, ML stack, PyTorch or CUDA runtime is required.
    (lib/'open3d/__init__.py').write_text(
        'import os as _os\n'
        '_dlls = _os.add_dll_directory(_os.path.dirname(__file__))\n'
        'from .cpu.pybind import core, geometry, t, utility\n',encoding='utf8')
    redist=Path(os.environ['VCToolsRedistDir'])/'x64'
    for folder in (redist/(CRT+'CRT'),redist/(CRT+'OpenMP')):
        if not folder.is_dir():
            raise ValueError('Missing VC++ redistributables: '+str(folder))
        for dll in folder.glob('*.dll'):
            if not (runtime/dll.name).exists():
                shutil.copyfile(dll,runtime/dll.name)
    (runtime/'python312._pth').write_text('python312.zip\n.\npackages\n../app\n',encoding='ascii')
    (runtime.parent/'ThirdParty.txt').write_text(
        'Mesh Rescue 1.4.1 for Windows x64\n\n'
        'The embedded Python runtime and packages retain their respective licenses.\n'
        'Open3D uses the CPU extension with a minimal import wrapper.\n'
        'Microsoft Visual C++ runtime files are distributed with this application.\n'
        'Three.js: app/ui/vendor/LICENSE.txt\n'
        'PyMeshLab source: https://github.com/cnr-isti-vclab/PyMeshLab/tree/v2023.12.post3\n'
        'Qt source: https://download.qt.io/archive/qt/5.15/\n\n'
        + '\n'.join(notices)+'\n\n'+json.dumps(LOCK,indent=2),encoding='utf8')


def copy_app(app):
    # Explicit allowlist. Never ship local preferences, jobs or real regression fixtures.
    files=[*ROOT.glob('*.py'),*(ROOT/'regression').glob('*.py'),ROOT/'P2S.json',
           ROOT/'examples/thin_walls/ThinWalls.3mf',ROOT/'README.md']
    for directory in (ROOT/'ui',ROOT/'ui/vendor'):
        files.extend(p for p in directory.iterdir() if p.suffix in ('.svg','.css','.html','.js','.txt'))
    for src in files:
        dst=app/src.relative_to(ROOT)
        dst.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src,dst)


def main():
    if sys.platform!='win32':
        raise SystemExit('Use the x64 VS 2022 developer shell on Windows.')
    DEST.mkdir(exist_ok=True)
    exe=DEST/'MeshRescue-1.4.1-win-x64.exe'
    compiler=Path(os.environ['SystemRoot'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    with tempfile.TemporaryDirectory(dir=DEST) as temp:
        work=Path(temp)
        payload=work/'runtime'
        payload.mkdir()
        unpack(payload/'python')
        copy_app(payload/'app')
        if '--runtime-test' in sys.argv:
            check=work/'check'
            check.mkdir()
            clean_env={k:os.environ[k] for k in ('SystemRoot','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA') if k in os.environ}
            clean_env.update(PATH=os.environ['SystemRoot']+'\\System32',OMP_NUM_THREADS='2')
            subprocess.run([str(payload/'python/python.exe'),'-B','-c',
               'import server,project_work,open3d,pymeshlab,numpy,scipy,shapely,sys; '
               'assert pymeshlab.MeshSet().compute_selection_by_self_intersections_per_face; '
               'print(sys.version,sys.path,open3d.t.geometry.RaycastingScene)'],
               cwd=check,env=clean_env,check=True)
        archive=work/'payload.zip'
        with ZipFile(archive,'w',ZIP_DEFLATED,compresslevel=5) as z:
            for file in sorted(payload.rglob('*')):
                if file.is_file():
                    z.write(file,file.relative_to(payload).as_posix())
        (work/'Payload.cs').write_text('class Payload {public const string ID = "'+digest(archive)+'";}',encoding='utf8')
        cmd=[str(compiler),'/nologo','/platform:x64','/target:exe','/optimize+','/codepage:65001',
             '/reference:System.IO.Compression.dll','/resource:payload.zip,MeshRescue.zip',
             '/out:'+str(exe),'Payload.cs',str(HERE/'Launcher.cs')]
        if (HERE/'mark.ico').is_file():
            cmd.append('/win32icon:'+str(HERE/'mark.ico'))
        subprocess.run(cmd,cwd=work,check=True)
    checksum=digest(exe)
    exe.with_suffix('.exe.sha256').write_text(checksum+'  '+exe.name+'\n',encoding='ascii')
    print(exe,exe.stat().st_size,checksum)


if __name__=='__main__':
    main()
