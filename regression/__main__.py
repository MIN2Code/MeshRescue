"""Run the official fixture against the current working tree."""
import argparse
import sys
import time
from . import versions as v, runner, watch


def main():
    ap=argparse.ArgumentParser(description='破面拯救器 · 两盘薄壁自动回归')
    arg=ap.add_mutually_exclusive_group()
    arg.add_argument('--if-changed',action='store_true',help='仅在源代码变化时实切，可供提交前检查')
    arg.add_argument('--enable-auto',action='store_true',help='启用本项目的后台监听')
    arg.add_argument('--disable-auto',action='store_true',help='停止监听，已入队任务仍会完成')
    arg.add_argument('--status',action='store_true',help='查看自动回归状态')
    arg.add_argument('--watch',action='store_true',help=argparse.SUPPRESS)
    arg.add_argument('--drain',action='store_true',help=argparse.SUPPRESS)
    args=ap.parse_args()
    if args.watch:
        return watch.run()
    if args.drain:
        return runner.drain()
    if args.enable_auto or args.disable_auto:
        watch.settings(args.enable_auto)
    if args.status or args.enable_auto or args.disable_auto:
        print('自动回归', '开启' if watch.enabled() else '关闭',
              '· 监听进程', '运行中' if watch.alive() else '未运行')
        file=v.RUNS/'latest.json'
        if file.exists():
            obj=v.read(file)
            print(obj['id'],obj['status'],v.RUNS/'latest.html')
        return 0
    files=v.capture()
    digest=v.fingerprint(v.hashes(files))
    # The persisted queue lets a watcher and a developer's explicit command
    # join the same in-flight revision instead of launching two slicers.
    with v.Lock(v.RUNS/'queue.lock'):
        pending=sorted(v.RUNS.glob('20*/queued.json'))
        queued=v.read(pending[-1]) if pending else {}
        if queued.get('code_hash')==digest and queued.get('test_hash')==v.test_hash():
            job=pending[-1].parent
        else:
            job=runner.enqueue(files,'manual',force=not args.if_changed)
    if job is None:
        last=v.read(v.RUNS/'latest.json')
        print('算法未变，沿用已有结果',last['id'],last['status'],v.RUNS/'latest.html')
        return runner.EXIT.get(last['status'],2)
    print('本次回归',job,flush=True)
    while True:
        try:
            runner.drain()
        except v.Busy:
            time.sleep(.5)
        if not (job/'queued.json').exists():
            status=v.read(job/'summary.json')['status']
            print('结果',status,job/'report.html',flush=True)
            return runner.EXIT.get(status,2)


if __name__=='__main__':
    try:
        rc=main()
    except v.Busy:
        print('另一个进程正在管理回归队列，未重复启动。',file=sys.stderr)
        rc=4
    except Exception as exc:
        print('回归未完成',str(exc),file=sys.stderr)
        rc=2
    sys.exit(rc)
