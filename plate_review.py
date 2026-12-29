"""Slice only changed plates, from the final archive, under an isolated CLI profile."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import zipfile

import numpy as np
import bbs
from paths import Toolpath


def slice_plate(project,plate,out):
    from project_mesh import checked_zip, control
    from project_profile import _guard
    with checked_zip(project) as archive:
        cfg=json.loads(control(archive,bbs.CONFIG).decode('utf-8-sig'))
        _guard(cfg)
    index=plate['plate_index']+1
    if index<1 or index>512:
        raise ValueError('打印盘编号无效。')
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        target=Path(tmp)
        data=target/'profile'
        data.mkdir()
        cmd=[str(bbs._exe_path(None)),'--datadir',str(data),'--debug','3','--outputdir',tmp,
             '--arrange','0','--orient','0','--export-3mf','preview.3mf','--slice',str(index),
             str(project.resolve())]
        with (out/'slice.log').open('wb') as fp:
            cp=subprocess.run(cmd,cwd=tmp,env=dict(os.environ,LANG='C',LC_ALL='C'),stdout=fp,
                stderr=subprocess.STDOUT,timeout=1200,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        result=target/'result.json'
        if not result.is_file():
            raise RuntimeError(f'切片器未生成结果（{cp.returncode}）。')
        shutil.copyfile(result,out/'result.json')
        info=json.loads(result.read_text(encoding='utf-8-sig'))
        plates=info.get('sliced_plates',[])
        if cp.returncode or info.get('return_code')!=0 or len(plates)!=1 or int(plates[0]['id'])!=index:
            raise RuntimeError(' '.join(p.get('warning_message','') for p in plates).strip()
                               or info.get('error_string') or '打印盘与切片结果不符。')
        code=out/'model.gcode'
        raw=target/f'plate_{index}.gcode'
        if raw.is_file():
            shutil.copyfile(raw,code)
        else:
            with zipfile.ZipFile(target/'preview.3mf') as z, z.open(f'Metadata/plate_{index}.gcode') as stream, code.open('xb') as fp:
                shutil.copyfileobj(stream,fp)
        if not code.stat().st_size or not plates[0].get('objects'):
            raise RuntimeError('整盘没有可核验的模型走线。')
        return code,plates[0]


def check_part(project,plate,item,path):
    import continuity
    import project3mf
    from types import SimpleNamespace
    label=item.get('identify_id')
    if not label and len(plate['objects'])>1:
        raise ValueError('多件盘缺少独立走线编号，无法确认走线归属。')
    tool=Toolpath.from_gcode(path,object_id=label,raft_layers=item['raft_layers'])
    v,f=project3mf.load_mesh(project,item)
    if len(f)*len(tool.z)>650_000_000:
        raise ValueError('大件未完成逐层连通性检查。')
    bounds=np.array([v.min(0),v.max(0)])
    ox,oy=plate['bed']['origin']
    tool._translation=np.array(item['build_translation_mm'])-[ox,oy,0.]
    off=tool.offset_for(bounds)
    footprint=np.array([a[:,:2].min(0) for a in tool._layers]).min(0)
    far=np.array([a[:,:2].max(0) for a in tool._layers]).max(0)
    if (np.any(footprint<bounds[0,:2]+off[:2]-1.) or np.any(far>bounds[1,:2]+off[:2]+1.)
            or tool.z[0]<bounds[0,2]+off[2]-.01 or tool.z[-1]>bounds[1,2]+off[2]+1.):
        raise ValueError('走线与该对象在盘上的位置不一致，无法核验。')
    events=continuity.detect(SimpleNamespace(v=v,f=f,bounds=bounds),tool)
    return dict(id=item['id'],name=item['name'],layers=len(tool.z),raft_lift_mm=tool.raft_lift,
                mode=item['mode'],**continuity.summary(events)),events


def review(project,dest,doc,plates,selected=None,progress=None):
    """Preserve even a failed export for inspection, but never label it passed."""
    rows=[]
    for number,pid in enumerate(plates,1):
        if progress:
            progress(pid,number,len(plates))
        plate=next(p for p in doc['plates'] if p['id']==pid)
        folder=dest/str(plate['plate_index']+1)
        row=dict(plate=pid,status='passed',objects=[],message='')
        rows.append(row)
        try:
            gcode,result=slice_plate(project,plate,folder)
            row.update(seconds=result['total_predication'],grams=round(sum(float(f['total_used_g'])
                       for f in result.get('filaments',[])),3),message=result.get('warning_message',''))
            if row['message']:
                row['status']='review'
            for item in doc['objects']:
                if item['plate']!=pid or (selected is not None and item['id'] not in selected):
                    continue
                try:
                    obj,events=check_part(project,plate,item,gcode)
                    row['objects'].append(obj)
                    (folder/f"events_{len(row['objects'])}.json").write_text(
                        json.dumps(events,ensure_ascii=False),encoding='utf8')
                    if obj['splits'] or obj['regions']:
                        row['status']='review'
                except (ValueError,KeyError,RuntimeError,OSError) as exc:
                    row.update(status='review',message=(row['message']+' '+str(exc))[:450])
            if not row['objects'] and row['status']=='passed':
                row.update(status='review',message='未能匹配回填件的走线。')
        except Exception as exc:
            row.update(status='failed',message=str(exc)[:450])
    status=('failed' if any(p['status']=='failed' for p in rows) else
            'review' if any(p['status']=='review' for p in rows) else 'passed' if rows else 'skipped')
    return dict(status=status,plates=rows)
