"""Four-core launcher for post-processor v_04; standard library only.
Requires the two environment-based path overrides documented in README_launcher.md.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from compaction_core_v0_4_0 import Manifest, workspace_lock, coverage, checkpoint, fsync_dir

VERSION = '0.1.0'


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf- 8', dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path); fsync_dir(path.parent)
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)


def partition(first, last, workers, batch):
    # Divide by complete batches, with a possible partial final batch.
    units = (last-first+batch)//batch
    if units < workers: raise ValueError('Fewer remaining batches than workers')
    q, r = divmod(units, workers)
    out = []
    for i in range(workers):
        end = min(last, first + (q+(i<r))*batch-1)
        out.append([first,end]); first = end+1
    return out


def set_affinity(cpu):
    if os.name == 'nt':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessAffinityMask.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        kernel.SetProcessAffinityMask.restype = ctypes.c_int
        if cpu >= ctypes.sizeof(ctypes.c_size_t)*8 or not kernel.SetProcessAffinityMask(kernel.GetCurrentProcess(), 1 << cpu):
            raise OSError(f'Cannot set CPU {cpu}: Windows error {ctypes.get_last_error()}')
    elif hasattr(os, 'sched_setaffinity'):
        os.sched_setaffinity(0, {cpu})
    else:
        raise OSError('Affinity unsupported on this OS')


def worker(script, cpu, state, results, batch):
    # Separate lock per worker, released by OS on process exit.
    with workspace_lock(state.parent):
        set_affinity(cpu)
        os.environ.update(XH_STATE_FILE=str(state), XH_RESULT_DIR=str(results), XH_BATCH_SIZE=str(batch))
        sys.argv = [str(script)]
        sys.path.insert(0, str(script.parent))
        print(f'Worker PID {os.getpid()}, CPU {cpu}, state {state}', flush=True)
        runpy.run_path(str(script), run_name='__main__')


def validate_files(root, low, high, current, ranges=None):
    # Called with workspace lock held. Existing compaction manifest remains authoritative.
    with closing(Manifest(root)) as manifest:
        sources, _, _ = manifest.discover()
        if sources: coverage(sources)
        pos = low
        for src in sources:
            if src.first < current:
                if src.first != pos or src.last >= current:
                    raise ValueError('Existing results disagree with master checkpoint')
                pos = src.last+1
            else:
                if ranges is None or src.level or not any(a <= src.first <= src.last <= b for a,b in ranges):
                    raise ValueError(f'Unexpected batch beyond master checkpoint: {src.path}')
            if src.last > high: raise ValueError('Result beyond master upper bound')
        if pos != current: raise ValueError('Missing committed prefix')
        return sources


def launch(args):
    script, master, results, plan_path = (Path(p).resolve() for p in (args.script,args.state,args.results,args.plan))
    if not script.is_file(): raise ValueError(f'Post-processor not found: {script}')
    cpus = [int(s) for s in args.cpus.split(',')]
    if not cpus or min(cpus)<0 or len(set(cpus))!=len(cpus) or args.batch_size<1:
        raise ValueError('CPUs must be distinct nonnegative IDs and batch size positive')
    if args.workers != len(cpus): raise ValueError('--workers must match number of CPU IDs')
    results.mkdir(parents=True, exist_ok=True)
    with workspace_lock(results):
        low, high, current = checkpoint(master)
        config = dict(version=VERSION, script=str(script), master=str(master), results=str(results), cpus=cpus, batch=args.batch_size)
        if plan_path.exists():
            plan = json.loads(plan_path.read_text(encoding='utf-8'))
            if any(plan.get(k)!=v for k,v in config.items()): raise ValueError('Resume with original launcher arguments')
            if (low,high)!=(plan['lower'],plan['upper']): raise ValueError('Master range changed; use a new plan only after previous run finishes')
            if current == high+1:
                validate_files(results,low,high,current)
                print('Run already complete.'); return 0
            if current != plan['start']: raise ValueError('Master checkpoint changed during run')
        else:
            validate_files(results,low,high,current)
            if current == high+1: print('Nothing to process.'); return 0
            plan = dict(config,lower=low,upper=high,start=current,ranges=partition(current,high,args.workers,args.batch_size))
            atomic_json(plan_path,plan)
        ranges = plan['ranges']
        sources = validate_files(results,low,high,current,ranges)
        states = []
        for i,(a,b) in enumerate(ranges):
            state = plan_path.parent / (plan_path.stem+'_workers') / f'W{i}' / 'state.json'
            state.parent.mkdir(parents=True,exist_ok=True)
            # Detect a surviving worker from an interrupted launcher before reading state.
            with workspace_lock(state.parent):
                if not state.exists():
                    if any(a <= s.first <= b for s in sources): raise ValueError(f'Missing worker state for existing batches: W{i}')
                    atomic_json(state, {'xH':{'range':[a,b],'current':a,'lastWriteTS':None}})
                aa,bb,cc = checkpoint(state)
                if (aa,bb)!=(a,b): raise ValueError(f'Worker range changed: W{i}')
                pos = a
                for s in sources:
                    if a <= s.first <= b:
                        if s.first != pos: raise ValueError(f'Gap in W{i} results')
                        pos = s.last+1
                # Allow exactly one durable batch ahead of state (idempotent writeBatch recovery).
                if pos < cc or pos > min(b+1,cc+args.batch_size) or (pos>cc and not any(s.first==cc and s.last+1==pos for s in sources)):
                    raise ValueError(f'Worker W{i} results disagree with checkpoint')
                states.append((state,cc))
        children = []
        try:
            for i,((a,b),(state,cc),cpu) in enumerate(zip(ranges,states,cpus)):
                print(f'W{i}: CPU {cpu}, xH {a}..{b}, next {cc}',flush=True)
                if cc == b+1: continue
                log = state.parent/'worker.log'
                with log.open('ab') as f:
                    proc = subprocess.Popen([sys.executable,'-u',str(Path(__file__).resolve()),'--worker-internal',str(script),str(cpu),str(state),str(results),str(args.batch_size)],cwd=script.parent,stdout=f,stderr=subprocess.STDOUT)
                children.append((i,proc,log))
            while children and any(p.poll() is None for _,p,_ in children):
                failed = [(i,p.returncode,log) for i,p,log in children if p.poll() not in (None,0)]
                if failed: raise RuntimeError(f'Worker failed: {failed}')
                time.sleep(1)
            for i,p,log in children:
                if p.wait()!=0: raise RuntimeError(f'W{i} failed; see {log}')
            for (a,b),(state,_) in zip(ranges,states):
                if checkpoint(state)!=(a,b,b+1): raise ValueError(f'Worker did not finish: {state}')
            validate_files(results,low,high,high+1)
            data = json.loads(master.read_text(encoding='utf-8'))
            if checkpoint(master)!=(low,high,current): raise ValueError('Master checkpoint changed externally')
            from datetime import datetime
            data['xH'].update(current=high+1,lastWriteTS=datetime.now().strftime('%y.%m.%d-%H:%M.%S'))
            atomic_json(master,data)
            print(f'All workers complete. Master current={high+1}.')
        finally:
            for _,p,_ in children:
                if p.poll() is None: p.terminate()
            for _,p,_ in children:
                try: p.wait(timeout=10)
                except subprocess.TimeoutExpired: p.kill(); p.wait()
    return 0


def main():
    if len(sys.argv)>1 and sys.argv[1]=='--worker-internal':
        script,cpu,state,results,batch = sys.argv[2:]
        worker(Path(script),int(cpu),Path(state),Path(results),int(batch)); return 0
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--script',required=True)
    p.add_argument('--state',default='state_v0_4.json')
    p.add_argument('--results',default='results_v04')
    p.add_argument('--plan',default='.launcher/plan.json')
    p.add_argument('--workers',type=int,default=4)
    p.add_argument('--cpus',default='4,6,8,10')
    p.add_argument('--batch-size',type=int,default=64)
    args=p.parse_args()
    try: return launch(args)
    except KeyboardInterrupt: print('Interrupted; resume with same arguments.',file=sys.stderr); return 130
    except (ValueError,OSError,RuntimeError) as exc: print(f'Error: {exc}',file=sys.stderr); return 1

if __name__=='__main__': raise SystemExit(main())
