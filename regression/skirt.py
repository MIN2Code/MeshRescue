"""Independent, layer-specific acceptance for the private, previously repaired skirt."""
import hashlib
import math
import shutil
import zipfile

import numpy as np
import shapely as sh

from paths import Toolpath

SHA='69867a444d6130852fc18425413a1c96b12a25f1b7a94bc4c7d29160c05bfb26'
RAW='f2559a8eeaf25db990b3ce0278d0bc417ee14fc7a1471806c75c47f67d041989'
# Coordinates belong only to this test. Production code never reads them.
ZONES={
    'A':((100.,70.8,102.55,74.1),101.2,102.,6.74,10),
    'B':((96.4,70.7,98.8,72.9),97.05,97.95,8.42,18),
}
PROJECTIONS={
    'A':(-45,101.61,71.48,5.,8.5,.8),
    'B':(-45,97.48,71.73,8.3,10.,.7),
    'corner':(35,128.45,82.74,20.,24.,1.3),
}


def check_layer(rows,bounds,low,high):
    rect=sh.box(*bounds)
    x0,y0,x1,y1=bounds
    rows=rows[(rows[:,[0,2]].min(1)<x1+.5)&(rows[:,[0,2]].max(1)>x0-.5)&
              (rows[:,[1,3]].min(1)<y1+.5)&(rows[:,[1,3]].max(1)>y0-.5)]
    if not len(rows):
        return True,0
    segs=rows[:,:4].reshape(-1,2,2)
    area=sh.union_all(sh.buffer(sh.linestrings(segs),rows[:,4]*.5,quad_segs=24)) & rect
    pieces=[p for p in sh.get_parts(area) if p.area>.01]
    breaks=np.where(np.linalg.norm(segs[:-1,1]-segs[1:,0],axis=1)>.003)[0]+1
    across=0
    for chunk in np.split(segs,breaks):
        line=sh.LineString(np.vstack([chunk[:,0],chunk[-1:,1]]))
        across+=sum(1 for p in sh.get_parts(line&rect) if p.bounds[0]<low and p.bounds[2]>high)
    return len(pieces)!=1,across


def projection(t,angle,x,y,bottom,top,span):
    u=np.array([math.cos(math.radians(angle)),math.sin(math.radians(angle))])
    center=u@[x,y]
    holes=[]
    for i in np.flatnonzero((t.z>=bottom)&(t.z<=top)):
        a=t.layer(i)
        q=a[:,:4].reshape(-1,2,2)@u
        lo,hi=q.min(1)-a[:,4]*.5,q.max(1)+a[:,4]*.5
        order=lo.argsort()
        starts=np.maximum.accumulate(hi[order])[:-1]
        ends=lo[order][1:]
        if np.any((ends>starts+.00001)&(starts<center+span)&(ends>center-span)):
            holes.append(round(float(t.z[i]),3))
    return holes


def measure(path,fixture=SHA):
    with path.open(encoding='utf-8-sig') as fp:
        version=next((line.split()[2] for _,line in zip(range(10),fp) if line.startswith('; BambuStudio ')),None)
    t=Toolpath.from_gcode(path,raft_layers=2)
    zones={}
    for key,(bounds,x0,x1,z0,n) in ZONES.items():
        zones[key]=[]
        for j in range(n):
            z=round(z0+j*.08,2)
            k=int(abs(t.z-z).argmin())
            missing=abs(t.z[k]-z)>.001
            split,crossings=(True,0) if missing else check_layer(t.layer(k),bounds,x0,x1)
            zones[key].append(dict(z=z,split=split,crossings=crossings))
    return dict(version=version,fixture=fixture,raft=t.raft_lift,zones=zones,
                projected={k:projection(t,*v) for k,v in PROJECTIONS.items()})


def reference(raw=False):
    """Measured pre-repair values, used only for the first automated comparison."""
    if raw:
        base=reference()
        base['fixture']=RAW
        for p in base['zones']['B']:
            p['split']=p['z']<=9.38
        base['projected']={name:[round(z+.08*j,2) for j in range(n)]
                           for name,z,n in [('A',6.42,23),('B',8.66,10),('corner',21.70,8)]}
        return base
    return dict(version='02.09.02.65',fixture=SHA,raft=.5,
        zones={k:[dict(z=round(z0+i*.08,2),split=k=='A',crossings=0) for i in range(n)]
               for k,(_,_,_,z0,n) in ZONES.items()},
        projected=dict(A=[round(6.82+i*.08,2) for i in range(9)],B=[],
                       corner=[round(21.94+i*.08,2) for i in range(5)]))


def compare(previous,current):
    issues=[]
    if (any(previous[k]!=current[k] for k in ('fixture','version','raft'))
            or previous['zones'].keys()!=current['zones'].keys()
            or previous['projected'].keys()!=current['projected'].keys()):
        return dict(status='incompatible',reasons=['裙摆工艺、模型或底筏高度发生变化。'])
    for name,points in current['zones'].items():
        old=previous['zones'][name]
        if [p['z'] for p in old]!=[p['z'] for p in points]:
            return dict(status='incompatible',reasons=['裙摆测量层不匹配。'])
        for a,b in zip(old,points):
            if b['split'] or b['crossings']<2:
                issues.append(f"裙摆 {name} · Z {b['z']:.2f} mm 走线未双向贯通")
    for key,holes in current['projected'].items():
        if holes:
            issues.append(f'裙摆 {key} 投影仍有 {len(holes)} 层透空')
    return dict(status='regression' if issues else 'pass',reasons=issues)


def run(out,fixture,raw=False):
    import project_work as app
    import plate_review
    digest=RAW if raw else SHA
    if app.sha(fixture)!=digest:
        raise ValueError('裙摆测试件指纹不匹配，已停止复切。')
    path=app.PROJECTS/app.uid()
    path.mkdir(parents=True)
    src=path/'input.3mf'
    shutil.copyfile(fixture,src)
    state=app.initial(path,'skirt.3mf')
    doc=app.roster(path,state)
    row=app.find(state['objects'],'2')
    if row['plate']!='1' or row['mode']!='classic' or row['raft_layers']!=2:
        raise ValueError('裙摆对象工艺未继承，停止验收。')
    print('裙摆原件' if raw else '裙摆 01','· 经典墙，底筏两层，开始修复',flush=True)
    params=app.request_params(row,dict(mode='project',max_passes=2,verify=True,max_move=.24 if raw else .18),False)
    ref=app.job_folder(path,state,row,{})
    job=app.job_folder(path,state,row,params)
    app.one(path,dict(object='2',source=ref.name,job=job.name,params=params))
    rep=app.read(job/'report.json')
    stat=rep['stats']
    if abs(stat.get('raft_lift_mm',0)-.5)>.001 or stat['max_move']>params['max_move']+.00001:
        raise ValueError('裙摆单件复切未正确配准底筏。')
    if not raw:
        points=rep['continuity_points_before']
        for key,region in ZONES.items():
            (x0,y0,x1,y1),_,_,start,count=region
            observed={p['print_z'] for p in points if p['kind']==('split' if key=='A' else 'return')
                      and x0<=p['xyz'][0]+rep['translation'][0]<=x1
                      and y0<=p['xyz'][1]+rep['translation'][1]<=y1}
            if not all(round(start+i*.08,2) in observed for i in range(count)):
                raise ValueError('裙摆 01 的断线或折返未被单件诊断完整识别。')
    if stat['selected_pass'] and stat['moved']:
        row.update(job=job.name,can_export=True,status='done')
        eid=app.uid()
        app.export(path,state,dict(jobs={'2':job.name},export=eid,verify_plates=True))
        result=state['exports'][-1]['plate_review']
        if result['status']=='failed' or not result['plates'][0]['objects']:
            raise ValueError('裙摆整盘验收失败。'+result['plates'][0]['message'])
        base=path/'exports'/eid
        with zipfile.ZipFile(src) as a,zipfile.ZipFile(base/'project.3mf') as b:
            for k in ['Metadata/project_settings.config']+[o['mesh_path'] for o in doc['objects'] if o['plate']!='1']:
                if a.read(k)!=b.read(k):
                    raise ValueError('裙摆回填影响了其他盘或全局工艺。')
        code=base/'review/1/model.gcode'
        warning=result['plates'][0]['message']
    else:
        code,plate=plate_review.slice_plate(src,doc['plates'][0],path/'unchanged')
        warning=plate.get('warning_message','')
    sample=measure(code,digest)
    sample.update(selected_pass=stat['selected_pass'],warning=warning,
                  before=stat.get('continuity_before'),after=stat.get('continuity_after'))
    app.dump(out/('skirt_original.json' if raw else 'skirt.json'),sample)
    print('裙摆 · 第 1 盘实际走线验收完成',flush=True)
