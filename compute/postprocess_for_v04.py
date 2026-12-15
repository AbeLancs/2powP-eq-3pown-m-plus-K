import json
from datetime import datetime
from preprocessor_v0_4_0 import load
from struct import Struct
from enum import Enum, auto
import os
import json
import hashlib
import tempfile
from time import perf_counter_ns, thread_time_ns
import re

from pathlib import Path
from struct import Struct

STATE_FILE = Path(
    os.environ.get("XH_STATE_FILE", "state_v0_4.json")
)

RESULT_DIR = Path(
    os.environ.get("XH_RESULT_DIR", "results_v04")
)

BATCH_SIZE = int(
    os.environ.get("XH_BATCH_SIZE", "64")
)

print(f"PID: {os.getpid()}", flush=True)
print(f"State: {STATE_FILE.resolve()}", flush=True)
print(f"Results: {RESULT_DIR.resolve()}", flush=True)
print(f"Batch size: {BATCH_SIZE}", flush=True)

BATCH_MAGIC = b"XHBV0401"
BATCH_HEADER = Struct("<8sQQQ32s32s")

ITER_HEADER = Struct("<QI")
RESULT_RECORD = Struct("<HHHQQQ")

VERSION = "0.1.0"

DATA_FILE = "dataset_v0_4_0.bin"

def atomicWrite(path, *blocks):

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    tmpPath = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            delete=False
        ) as f:

            tmpPath = Path(f.name)

            for block in blocks:
                f.write(block)

            f.flush()
            os.fsync(f.fileno())

        os.replace(tmpPath, path)

        # Persist directory metadata on POSIX systems
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    finally:
        if tmpPath is not None:
            tmpPath.unlink(missing_ok=True)

def writeBatch(firstXH, lastXH, batch, dataset_id, overwrite=False):
    print(f"writing Batch {firstXH}, {lastXH}")
    path = RESULT_DIR / f"batch_v04_{firstXH}_{lastXH}.bin"

    checksum = hashlib.sha256(batch).digest()
    datasetHash = bytes.fromhex(dataset_id)

    if len(datasetHash) != 32:
        raise ValueError("Invalid dataset identifier")

    header = BATCH_HEADER.pack(
        BATCH_MAGIC,
        firstXH,
        lastXH,
        len(batch),
        datasetHash,
        checksum
    )

    # Prevent overwriting a different committed batch
    if path.exists() and not overwrite:
        with path.open("rb") as f:
            if (
                f.read(BATCH_HEADER.size) == header
                and f.read() == batch
            ):
                return path

        raise FileExistsError(f"Conflicting batch: {path}")

    atomicWrite(path, header, batch)

    return path

def writeState(state):
    #print(f"writing state {state}")
    data = json.dumps(state, indent=4).encode("utf-8")

    atomicWrite(STATE_FILE, data)

def appendIteration(batch, xH0, results):

    count = sum(len(group) for group in results.values())

    batch.extend(ITER_HEADER.pack(xH0, count))

    for P, group in results.items():
        for (K, N), (minPi, maxPi, cnt) in group.items():

            batch.extend(
                RESULT_RECORD.pack(
                    P, K, N,
                    minPi, maxPi, cnt
                )
            )


class CallSite(Enum):
    PC_XNO_2P = auto()
    PC_XNI_2P = auto()
    PC_END_L2 = auto()
    PC_XH0_E0 = auto()
    PC_NUL_00 = auto()

def process_optimization(ds, state):
    BASE, XH_BASE_1 = 16, (2**16)-1
    results = {}
    results2 = None
    
    lower, upper = state["xH"]["range"]
    current = state["xH"]["current"]

    outofbound = (upper+1) << BASE

    EXP_LUT = [3**i for i in range(17)]
    PMAX = 1000  #guard
    
    #bind variables:
    #P2T, CF32, CF64, EXP, W, T, TERM_LIMIT, P2KN, K, N = (ds.P2T, ds.CF32, ds.CF64, ds.EXP, ds.cf32_limit, ds.term_limit, ds.term_limit, ds.P2KN, ds.K, ds.N)
    P2T, T = (ds.P2T, ds.T)
    batch = bytearray()
    batchCount = 0
    batchStart = current

    # Loop 1
    itr=0
    callsite = CallSite.PC_NUL_00
    singleRun = False

    # Validate checkpoint
    if not lower <= current <= upper + 1:
        raise ValueError("Invalid checkpoint position")
    wall_start = perf_counter_ns()
    cpu_start = thread_time_ns()
    # Loop 1 : with resumption logic 
    for xH0 in range(current, upper + 1):    

    #Loop 1 : for testing
    #for xH0 in range(lower, upper + 1):       
        #wall_start = perf_counter_ns()
        #cpu_start = thread_time_ns()
        results: dict[int, dict[tuple[int, int], list[int]]] = {}

        full_base = xH0 << BASE
        # Loop 2
        for tid0, word in enumerate(ds.PAIRS):
            cf0, exp0 = word >> 5, word & 31
            start = ds.START[tid0]
            stop = ds.START[tid0 + 1]
            
            pvals = ds.PVALS
            
            if singleRun:
                tid0, cf0, exp0 = 15373,56983,10
                
            if xH0==0: #special condition, one extra comparison for all eternity
                if tid0 < T: #double special
                    #termination
                    final_word = ds.FINAL[tid0]
                    if final_word == 0x8000:
                        updates = (
                            (ds.FINAL_OVERRIDES[pi], pi, pi, 1)
                            for pi in pvals[start:stop]
                        )
                    else:
                        updates = ((final_word, pvals[start], pvals[stop - 1], stop - start),)
                    for word, first_pi, last_pi, count in updates:
                        p = word >> 8
                        key = ((word >> 4) & 15, word & 15)
                        lo = full_base | first_pi
                        hi = full_base | last_pi

                        group = results.get(p)
                        if group is None:
                            results[p] = {key: [lo, hi, count]}
                        else:
                            entry = group.get(key)
                            if entry is None:
                                group[key] = [lo, hi, count]
                            else:
                                if lo < entry[0]:
                                    entry[0] = lo
                                if hi > entry[1]:
                                    entry[1] = hi
                                entry[2] += count
                    continue
            #when we get the cf0, exp0, the first 16 bits have already been zeroed out
                #a non-zero xH0 needs to be processed (3^exp0)*xH0 + cf0
                    #this can result in xN = 2^P
            xN = (xH0)*EXP_LUT[exp0] + cf0  #here we update (xH<<BASE with exponent mult and then add cf0, due to how we setup cf,exp, xH0 is already xH<<BASE)
            if (xN&(xN-1))==0: #xN=2^P
                p = xN.bit_length()-1+BASE
                group = results.get(p)
                if group is None:
                    group = results[p] = {}
                for pi in ds.PVALS[start:stop]:
                    key = ds.EPAIRS[ds.EID[pi]]
                    full_pi = full_base | pi

                    entry = group.get(key)
                    if entry is None:
                        group[key] = [full_pi, full_pi, 1]
                    else:
                        if full_pi < entry[0]:
                            entry[0] = full_pi
                        elif full_pi > entry[1]:
                            entry[1] = full_pi
                        entry[2] += 1                
                if singleRun:
                    print("Finalized compute")
                    break
                
                continue #no need to go into loop3

            #if here xN is not a 2^P and we already have the BASE*2 processing ready to use
            xHi = xN>>BASE  #since we are operating on BASE*2, this picks all bits > BASE*2
            xLi = xN&(XH_BASE_1) #the BASE*2 boundary, gives us an pval within BASE,BASE*2 to manipulate

            cumlP, cumlK, cumlN, terminated = BASE, BASE, exp0, False #reset loop vars
            #loop3
            while (not terminated) and (cumlP<PMAX): #loop exit and guard for runaways
                tid1 = P2T[xLi] #get handle to next cfi, expi using current xLi=>processing xLi normally for BASE gives us cfi and expi      
                    
                if xHi==0: #only important when upper bits are already zero
                    terminated = tid1 < T  #all terminating xLi have their cfi,expi tuples stored with block index < T
                    #callsite = CallSite.PC_END_L2

                if terminated: #xLi terminates within full BASE and xHi is zero.
                    #pF, kF, nF = ds.getFinals(xLi) #this is what the terminating xLi contributes to overall processing
                    final_word = ds.FINAL[tid1]
                    if final_word == 0x8000:
                        final_word = ds.FINAL_OVERRIDES[xLi]

                    pF = final_word >> 8
                    kF = (final_word >> 4) & 15
                    nF = final_word & 15
                    cumlP, cumlK, cumlN = cumlP+pF, cumlK+kF, cumlN+nF
                else:
                    #we need a new xN using the new cfi, expi from xLi
                    #cfi, expi = ds.pair_by_tid(tid1)
                    pair_word = ds.PAIRS[tid1]
                    cfi = pair_word >> 5
                    expi = pair_word & 31

                    xN  = (xHi)*EXP_LUT[expi] + cfi
                    if (xN&(xN-1))==0: #xN=2^P #xLi may not terminate but its processing may collapse xN to 2^P
                        ki, ni = ds.EPAIRS[ds.EID[xLi]] #ds.getExceeded(xLi) #, 0 #TBD
                        cumlP, cumlK, cumlN = cumlP+(xN.bit_length()-1)+BASE, cumlK+ki, cumlN+ni
                        terminated = True
                        #callsite = CallSite.PC_XNI_2P
                        break
                    else: #compute the next xLi to work with
                        xHi = xN>>BASE
                        xLi = xN&(XH_BASE_1)
                        cumlP, cumlK, cumlN = cumlP+BASE, cumlK+BASE, cumlN+expi
            #end loop3
            if cumlP>=PMAX: #exit due to guard
                print(f"ERR: xH0:(cf0,exp0,tid0)=> {xH0}:({cf0}, {exp0}, {tid0})")
            else: 
                #for pi in ds.pvals_by_tid(tid0):
                    #finalizeCompute(ds,xH0, pi, cumlP, cumlK, cumlN,  results, results2, callsite, False)
                
                #start = ds.START[tid0]
                #stop = ds.START[tid0 + 1]

                # Each tuple group has at least one pval.
                lo = full_base | ds.PVALS[start]
                hi = full_base | ds.PVALS[stop - 1]
                count = stop - start
    
                key = (cumlK, cumlN)
                group = results.get(cumlP)

                if group is None:
                    results[cumlP] = {key: [lo, hi, count]}
                else:
                    entry = group.get(key)
                    if entry is None:
                        group[key] = [lo, hi, count]
                    else:
                        if lo < entry[0]:
                            entry[0] = lo
                        if hi > entry[1]:
                            entry[1] = hi
                        entry[2] += count

            if singleRun:
                break
        
        appendIteration(batch, xH0, results)
        batchCount += 1

        # Release iteration aggregation
##        print(
##            xH0,
##            "groups", len(results),
##            "entries", sum(len(group) for group in results.values()),
##            "count", sum(entry[2] for group in results.values() for entry in group.values())
##        )
                
        del results
        #cpu_ms = (thread_time_ns() - cpu_start) / 1_000_000
        #wall_ms = (perf_counter_ns() - wall_start) / 1_000_000
        #print(f"L{itr}: Wall: {wall_ms:.3f} ms | Thread CPU: {cpu_ms:.3f} ms")
        itr +=1
        # Persist completed batch
        if batchCount == BATCH_SIZE or xH0 == upper:
  
            writeBatch(batchStart, xH0, batch, ds.dataset_id, True)
            cpu_ms = (thread_time_ns() - cpu_start) / 1_000_000
            wall_ms = (perf_counter_ns() - wall_start) / 1_000_000
            print(f"Batch time {itr}: Wall: {wall_ms:.3f} ms | Thread CPU: {cpu_ms:.3f} ms")
            #reset
            wall_start = perf_counter_ns()
            cpu_start = thread_time_ns()
            state["xH"]["current"] = xH0 + 1
            state["xH"]["lastWriteTS"] = (
                datetime.now().strftime("%y.%m.%d-%H:%M.%S")
            )
    
            writeState(state)

            batch.clear()
            batchCount = 0
            batchStart = xH0 + 1
    #end loop3
    if results2 is not None:
        dump_json_output(results2)

def dump_json_output(results2):
    data = {
        p: {
            f"{k},{n}": sorted(v)
            for (k, n), v in sorted(
                group.items(),
                key=lambda item: (int(item[0][0]), int(item[0][1])),
            )
        }
        for p, group in sorted(
            results2.items(),
            key=lambda item: int(item[0]),
        )
    }

    output = json.dumps(data, indent=4)
    output = re.sub(
        r"\[[^\[\]]*\]",
        lambda match: json.dumps(json.loads(match.group())),
        output,
    )

    with open(
        f"results2-new-2Pow{BASE + (upper + 1 - lower)}_v04.json",
        "w",
        encoding="utf-8",
    ) as f:
        f.write(output)         


def process_restructured(ds, state):

    print("DO NOT USE")
    return
    start_compute = perf_counter()

    results = {}
    results2 = {}
    results3 = {}
    lower, upper = state["xH"]["range"]
    
    current = state["xH"]["current"]
    print(f"range: [{lower},{upper+1}]", x in range(lower, upper+1))
    EXP_LUT = [3**i for i in range(17)]
    BASE, XH_BASE_1 = 16, (2**16)-1
    PMAX = 1000
    
    #bind variables:
    #P2T, CF32, CF64, EXP, W, T, TERM_LIMIT, P2KN, K, N = (ds.P2T, ds.CF32, ds.CF64, ds.EXP, ds.cf32_limit, ds.term_limit, ds.term_limit, ds.P2KN, ds.K, ds.N)
    P2T, T = (ds.P2T, ds.T)
    batch = bytearray()
    batchCount = 0
    batchStart = current

    # Loop 1
    itr=0
    callsite = CallSite.PC_NUL_00
    singleRun = False
    for xH0 in range(lower, upper + 1):
        results: dict[int, dict[tuple[int, int], list[int]]] = {}
        # Loop 2
        for tid0, (cf0, exp0) in ds.iter_tuples():
            if singleRun:
                tid0, cf0, exp0 = 15373,56983,10
                
            if xH0==0: #special condition, one extra comparison for all eternity
                if tid0 < T: #double special
                    #termination
                    for pi in ds.pvals_by_tid(tid0):
                        finalizeCompute(ds, xH0, pi,0,0,0, results, results2, CallSite.PC_XH0_E0, singleRun) #finals come from pval, and cummulatives are zero
                    continue 

            #when we get the cf0, exp0, the first 16 bits have already been zeroed out
                #a non-zero xH0 needs to be processed (3^exp0)*xH0 + cf0
                    #this can result in xN = 2^P
            xN = (xH0)*EXP_LUT[exp0] + cf0  #here we update (xH<<BASE with exponent mult and then add cf0, due to how we setup cf,exp, xH0 is already xH<<BASE)
            if (xN&(xN-1))==0: #xN=2^P
                for pi in ds.pvals_by_tid(tid0):
                    #xH0 and pi are needed for generating the full pval
                    #pF = xN's bits plus BASE (since cf0 is gen after BASE steps)
                    pskip, ki, ni = ds.getExceeded(pi) 
                    finalizeCompute(ds, xH0, pi, xN.bit_length()-1+BASE, ki,ni, results, results2, CallSite.PC_XNO_2P, singleRun)
                if singleRun:
                    print("Finalized compute")
                    break
                
                continue #no need to go into loop3

            #if here xN is not a 2^P and we already have the BASE*2 processing ready to use
            xHi = xN>>BASE  #since we are operating on BASE*2, this picks all bits > BASE*2
            xLi = xN&(XH_BASE_1) #the BASE*2 boundary, gives us an pval within BASE,BASE*2 to manipulate

            cumlP, cumlK, cumlN, terminated = BASE, BASE, exp0, False #reset loop vars
            #loop3
            while (not terminated) and (cumlP<PMAX): #loop exit and guard for runaways
                tid1 = P2T[xLi] #get handle to next cfi, expi using current xLi=>processing xLi normally for BASE gives us cfi and expi      
                    
                if xHi==0: #only important when upper bits are already zero
                    terminated = tid1 < T  #all terminating xLi have their cfi,expi tuples stored with block index < T
                    callsite = CallSite.PC_END_L2

                if terminated: #xLi terminates within full BASE and xHi is zero.
                    pF, kF, nF = ds.getFinals(xLi) #this is what the terminating xLi contributes to overall processing
                    cumlP, cumlK, cumlN = cumlP+pF, cumlK+kF, cumlN+nF
                else:
                    #we need a new xN using the new cfi, expi from xLi
                    #cfi, expi = CF32[tid1], EXP[tid1] # if tid1 < W else CF64[tid1 - W]
                    cfi, expi = ds.pair_by_tid(tid1)

                    xN  = (xHi)*EXP_LUT[expi] + cfi
                    if (xN&(xN-1))==0: #xN=2^P #xLi may not terminate but its processing may collapse xN to 2^P
                        pe, ki, ni = ds.getExceeded(xLi) #, 0 #TBD
                        cumlP, cumlK, cumlN = cumlP+(xN.bit_length()-1)+BASE, cumlK+ki, cumlN+ni
                        terminated = True
                        callsite = CallSite.PC_XNI_2P
                        break
                    else: #compute the next xLi to work with
                        xHi = xN>>BASE
                        xLi = xN&(XH_BASE_1)
                        cumlP, cumlK, cumlN = cumlP+BASE, cumlK+BASE, cumlN+expi
            #end loop3
            if cumlP>=PMAX: #exit due to guard
                print(f"ERR: xH0:(cf0,exp0,tid0)=> {xH0}:({cf0}, {exp0}, {tid0})")
            else:
                for pi in ds.pvals_by_tid(tid0):
                    finalizeCompute(ds,xH0, pi, cumlP, cumlK, cumlN,  results, results2, callsite, False)

            if singleRun:
                break
            
        appendIteration(batch, xH0, results)
        batchCount += 1

        # Release iteration aggregation
        del results
        end_compute = perf_counter()
        print(f"Done... Time:{(end_compute - start_compute) * 1_000:.3f} ms")
        # Persist completed batch
        if batchCount == BATCH_SIZE or xH0 == upper:
  
            writeBatch(batchStart, xH0, batch, ds.dataset_id, True)

            state["xH"]["current"] = xH0 + 1
            state["xH"]["lastWriteTS"] = (
                datetime.now().strftime("%y.%m.%d-%H:%M.%S")
            )
    
            writeState(state)

            batch.clear()
            batchCount = 0
            batchStart = xH0 + 1
    #end loop3
    data = {
        p: {
            f"{k},{n}": sorted(v)
            for (k, n), v in sorted(
                group.items(),
                key=lambda item: (int(item[0][0]), int(item[0][1])),
            )
        }
        for p, group in sorted(
            results2.items(),
            key=lambda item: int(item[0]),
        )
    }

    output = json.dumps(data, indent=4)
    output = re.sub(
        r"\[[^\[\]]*\]",
        lambda match: json.dumps(json.loads(match.group())),
        output,
    )

    with open(
        f"results2-new-2Pow{BASE + (upper + 1 - lower)}.json",
        "w",
        encoding="utf-8",
    ) as f:
        f.write(output)         


def finalizeCompute(ds, xH0, pi, p, k, n, results, results2, site: CallSite, debug=False):

    fullPi = (xH0 << 16) | pi
    if site is CallSite.PC_XH0_E0:
        P, K, N = ds.getFinals(pi)
    elif site is CallSite.PC_XNO_2P: #validated?
        P, K, N = p, k, n
    elif site is CallSite.PC_XNI_2P: #validated?
        #pe, ke, ne = ds.getExceeded(pi)
        P, K, N = p, k, n
        if debug:
            print(f"[{site.name}] pi={pi}->{hex(pi)}, (P,K,n)=({P},{K},{N})")
    elif site is CallSite.PC_END_L2: #validated?
        P, K, N = p, k, n
    else:
        print(f"ERR: Unk path: {xH0}, {pi}")

##    # Path A: original tuple is terminating
##    if p == k == n == 0:
##        p, k, n = ds.getFinals(pi)
##        if pi==0 and xH0==0: #fix error in precompute
##            k = 0
##    elif k == n == 0: #from loop1 straight termination
##        print(f"xH):{xH0}, pi:{pi}, p:{p}, {preLoop} {tid0}")
##        knid = ds.P2KN[pi]
##        k = ds.K[knid]
##        n = ds.N[knid]
##         
##    # Placeholder: compute final P, K, N
##    P, K, N = p, k, n
##
##    # Placeholder: construct the full pi using xH0
    

    #testing
    if results2 is not None:
        group2 = results2.setdefault(P, {})
        group2.setdefault((K, N), []).append(fullPi)
    delta = len(results)
    # Aggregate within the current Loop 1 iteration
    group = results.setdefault(P, {})
    key = (K, N)

    entry = group.get(key)

    if entry is None:
        group[key] = [fullPi, fullPi, 1]
    else:
        if fullPi < entry[0]:
            entry[0] = fullPi

        if fullPi > entry[1]:
            entry[1] = fullPi

        entry[2] += 1
    return len(results) - delta



def getFullRecord(xLi,ds):
    if(xLi > (2**16)-1):
        print(f"xLi: {hex(xLi)} too large, processing lower 16 bits-> {hex(xLi&((2**16)-1))}")
    xLi = xLi&((2**16)-1)
    tid = ds.P2T[xLi]
    #cf = ds.CF32[tid]
    #exp = ds.EXP[tid]
    cf, exp = ds.pair_by_tid(tid)
    #term = tid<ds.term_limit
    print(f"p:{xLi}->{hex(xLi)}-->tid:{tid}, cf:{cf}->{hex(cf)}-shifted->{hex(cf<<16)} exp:{exp}")

def computeNext(xHi, cf, exp):
    xN  = xHi*(3**exp) + cf
    xHi = xN>>16
    xLi = xN&(XH_BASE_1)

def postCompute(ds, xH0, pi, p, k, n, results, results2, preLoop=False, tid0=-1):

    # Path A: original tuple is terminating
    if p == k == n == 0:
        p, k, n = ds.getFinals(pi)
        if pi==0 and xH0==0: #fix error in precompute
            k = 0
    elif k == n == 0: #from loop1 straight termination
        print(f"xH):{xH0}, pi:{pi}, p:{p}, {preLoop} {tid0}")
        knid = ds.P2KN[pi]
        k = ds.K[knid]
        n = ds.N[knid]
         
    # Placeholder: compute final P, K, N
    P, K, N = p, k, n

    # Placeholder: construct the full pi using xH0
    fullPi = (xH0 << 16) | pi

    #testing
    if results2 is not None:
        group2 = results2.setdefault(P, {})
        group2.setdefault((K, N), []).append(fullPi)

    # Aggregate within the current Loop 1 iteration
    group = results.setdefault(P, {})
    key = (K, N)

    entry = group.get(key)

    if entry is None:
        group[key] = [fullPi, fullPi, 1]
    else:
        if fullPi < entry[0]:
            entry[0] = fullPi

        if fullPi > entry[1]:
            entry[1] = fullPi

        entry[2] += 1
        
import pdb

if __name__ == "__main__":

    ds = load(DATA_FILE)

    with open(STATE_FILE, "r") as f:
        state = json.load(f)

    process_optimization(ds, state)
            
    #pdb.runcall(process, ds, state)
