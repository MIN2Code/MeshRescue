"""Run inside a disposable copy of exactly one algorithm revision."""
from pathlib import Path
import json
import os
import shutil
import sys
import time

import bbs
import project_work as app
from regression.slicer import slice_plates
from examples.thin_walls.verify import verify


def main(out):
    request = app.read(out / 'input.json')
    fixture = Path('examples/thin_walls')
    original = fixture/'ThinWalls.3mf'
    manifest = fixture/'manifest.json'
    exe = bbs._exe_path(None)
    print('1/4  原件两盘 · Bambu Studio', flush=True)
    before = slice_plates(original, out/'before', exe)
    t = time.monotonic()
    project = app.PROJECTS/app.uid()
    project.mkdir(parents=True)
    shutil.copyfile(original, project/'input.3mf')
    state = app.initial(project, original.name)
    doc = app.roster(project, state)
    app.scan(project, state, doc)
    if not state['profile']['verify'] or len(state['plates']) != 2:
        raise ValueError('人工件盘数或工艺已变化')
    params = request['parameters']
    chosen = {}
    repairs = {}
    for oid in request['objects']:
        row = app.find(state['objects'], oid)
        print('2/4  单件修复 · '+row['name'], flush=True)
        if not row['editable'] or not row['verify']:
            raise ValueError(row['name']+' 无法校验或修复')
        config = app.request_params(row, params, False)
        src = app.job_folder(project, state, row, {})
        dst = app.job_folder(project, state, row, config)
        app.one(project, dict(object=oid,source=src.name,job=dst.name,params=config))
        report = app.read(dst/'report.json')
        if report['stop_reason'].startswith('第 '):
            raise RuntimeError(row['name']+'：'+report['stop_reason'])
        stats = report['stats']
        repairs[oid] = dict(name=row['name'],stats=stats,
                            warnings=report['warnings'],passes=report['passes'],
                            stop_reason=report['stop_reason'])
        if stats['selected_pass'] and (stats['moved'] or report.get('removed_degenerate_faces') or
                                        report.get('topology',{}).get('applied')):
            chosen[oid] = dst.name
            row.update(job=dst.name,can_export=True)
    app.dump(out/'repairs.json', repairs)
    repaired = out/'repaired.3mf'
    if chosen:
        eid = app.uid()
        app.export(project,state,dict(jobs=chosen,export=eid))
        base = project/'exports'/eid
        shutil.copyfile(base/'project.3mf',repaired)
        shutil.copyfile(base/'report.json',out/'backfill.json')
    else:
        # A no-op candidate must be scored on its real unchanged geometry.
        shutil.copyfile(original,repaired)
    processing = round(time.monotonic()-t,3)
    print('3/4  修复件两盘 · Bambu Studio', flush=True)
    after = slice_plates(repaired, out/'after', exe)
    print('4/4  独立测量设计点', flush=True)
    measured = verify(original,manifest,out/'before',repaired,out/'after')
    app.dump(out/'measurements.json', measured)
    versions = {str(p['bambu_version']) for run in [before,after] for p in run['plates'].values()}
    if len(versions)!=1:
        raise ValueError('同一轮各盘切片器版本不一致')
    app.dump(out/'evidence.json',dict(
        slicer=str(exe),slicer_version=versions.pop(),processing_seconds=processing,
        repaired_ids=list(chosen),repaired_sha256=measured['repaired_sha256'],
        warnings=before['warnings']+after['warnings']))
    if request.get('skirt_fixture'):
        from regression.skirt import run
        run(out,Path('skirt.3mf'))
        run(out,Path('skirt_original.3mf'),raw=True)


if __name__=='__main__':
    # Running this worker directly against the development project would
    # pollute its task list. Only the runner creates the disposable marker.
    where = Path(sys.argv[1]).resolve(strict=True)
    if Path.cwd().resolve().parent != where or not Path('.isolated').is_file():
        raise RuntimeError('请从项目根目录使用 python -m regression')
    main(where)
