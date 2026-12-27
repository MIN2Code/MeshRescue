"""Keep native geometry libraries and external slicing away from the web process."""
import sys
import traceback
from pipeline import JOBS, SAMPLE, prepare, execute, phase, read


def run(job_id):
    folder=JOBS/job_id
    try:
        req=read(folder/'request.json')
        if 'source' in req:
            from heal import clean
            execute(folder,JOBS/req['source'],req['params'],fix=clean)
        else:
            prepare(folder,SAMPLE if req['sample'] else folder/'incoming.stl')
            if not req['sample']:
                (folder/'incoming.stl').unlink()
    except Exception as e:
        traceback.print_exc()
        phase(folder,'请检查模型与设置',100,status='error',error=str(e)[:350])
        return 1
    return 0


if __name__=='__main__':
    sys.exit(run(sys.argv[1]))
