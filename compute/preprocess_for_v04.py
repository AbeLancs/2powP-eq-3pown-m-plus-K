from collections import defaultdict
import json
from time import perf_counter


def colz(pk,k):
    is_kth_bit_one = ((pk>>k) & 0x1)==1
    if is_kth_bit_one:
        return (pk*3)+(1<<k), True
    else:
        return pk, False


def computeFull(h): #always return P, k, n
    pk = h
    k, n3C1 = 0,0

    if pk==0:
        return 0,0,0 #zero is a special case 2^0 returns 1, but we include it with Z+ for completeness

    if pk==1:
        return 0,0,0 #one is 2^0, no operations

    if ((pk-1)&pk)==0:
        return h.bit_length()-1,0,0 #all 2^P should return P,0,0

    #we only enter the loop for values where h is not already terminated
    while ((pk-1)&pk)!=0:  #when pk = 2^P, this breaks the computation
        pk, n3op = colz(pk, k) #operate on the 0th to nth bit sequentially
        if n3op:
            n3C1 +=1
        if ((pk-1)&pk)!=0:
            k+=1 #increment if there is a next loop
        #if k%16==0:
        #    print(pk, n3C1, k)

    #when here, pk is a 2^P value
    return pk.bit_length()-1, k, n3C1

def computeKasW(h):
    pk = h
    k, n3C1 = 0,0
    kPat = 0
    if pk==0:
        return 0,0,0, kPat #zero is a special case 2^0 returns 1, but we include it with Z+ for completeness

    if pk==1:
        return 0,0,0, kPat #one is 2^0, no operations

    if ((pk-1)&pk)==0:
        return h.bit_length()-1,0,0, kPat #all 2^P should return P,0,0

    #we only enter the loop for values where h is not already terminated
    while ((pk-1)&pk)!=0:  #when pk = 2^P, this breaks the computation
        pk, n3op = colz(pk, k) #operate on the 0th to nth bit sequentially
        if n3op:
            n3C1 +=1
            kPat = (1<<k)+kPat
        if ((pk-1)&pk)!=0:
            k+=1 #increment if there is a next loop
        #if k%16==0:
        #    print(pk, n3C1, k)

    #when here, pk is a 2^P value
    return pk.bit_length()-1, k, n3C1, kPat    

def computePartial(h, kMax=16): #again always return pk, k, n, terminated, PF, kF, nF (terminates early if terminating condition found)
    pk = h
    k, n3C1 = 0,0

    if pk==0:
        return 0,0,0, True, 0,0,0 #zero is a special case 2^0 returns 1, but we include it with Z+ for completeness

    if pk==1:
        return 0,0,0, True, 0,0,0 #one is 2^0, no operations

    if ((pk-1)&pk)==0:
        return h.bit_length()-1,0,0, True,h.bit_length()-1,0,0  #all 2^P should return P,0,0
    ki,ni= 0,0
    while ((pk-1)&pk)!=0:  #when pk = 2^P, this breaks the computation
        pk, n3op = colz(pk, k) #operate on the 0th to nth bit sequentially
        if n3op:
            n3C1 +=1
        if ((pk-1)&pk)!=0:
            k+=1 #increment if there is a next loop for pk
            if k==kMax: #0 to kMax-1 processed
                break #second point of exit in loop

    #when here, either kMax reached or termination encountered
    if k==kMax:
        return pk, k, n3C1, False, 0, 0, 0
    else: #termination prior to kMax being reached
        return pk, k, n3C1, True, pk.bit_length()-1, k, n3C1

def computeForced(h, kMax=16, cfShift=True): #we compute to kMax irrespective of the situation. (saves terminating condition but continues till end)
    pk = h
    k, n3C1    = 0, 0    
    pF, kF, nF = 0, 0, 0
    ki, ni, partial = 0, 0, False
    terminated = False
    if pk==0:
        return 0,16,0, True, 0,16,0 #zero is a special case 2^0 returns 1, but we include it with Z+ for completeness

   #we process all 2^P normally
    
    while k<kMax:  #when pk = 2^P, this breaks the computation
        if ((pk-1)&pk)==0 and k==0: #pre-termination to handle 2^P
            pF, kF, nF = pk.bit_length()-1, 0, 0
            terminated = True

        pk, n3op = colz(pk, k) #operate on the 0th to nth bit sequentially
        if n3op:
            n3C1 +=1

        if ((pk-1)&pk)==0 and not terminated: #pre-termination for other entries
            pF, kF, nF = pk.bit_length()-1, k, n3C1
            terminated = True

        #we want to know when pk becomes fully larger than 2**kMax
        if not partial:            
            if (pk>>kMax)>0 and pk&((2**kMax)-1)==0:
                partial = True
                ki = k
                ni = n3C1
        
        k+=1 #increment irrespective of termination

    if terminated:
        return pk >> (kMax if cfShift else 0), k, n3C1, terminated, pF, kF, nF 
    else:
        return pk >> (kMax if cfShift else 0), k, n3C1, terminated, pF, ki, ni 
    
def computeBaseline(h, kMax=16, cfShift=True): #we compute to kMax irrespective of the situation. (saves terminating condition but continues till end)  

    pk = h
    k, n3C1    = 0, 0    
    pF, kF, nF = 0, 0, 0
    pE, kE, nE = 0, 0, 0
    ki, ni, partial = 0, 0, False
    terminated = False
    exceeded = False

    kMaxFF = (1<<kMax)-1
    
    if pk==0:
        return 0,0,True,0,0,0, False, 0,0,0 #zero is a special case 2^0 returns 1, but we include it with Z+ for completeness

   #we process all 2^P normally
    
    while k<kMax:  #when pk = 2^P, this breaks the computation
        if k==0 and ((pk-1)&pk)==0: #handle 2^P as they are already at termination
            pF, kF, nF = pk.bit_length()-1, 0, 0 #final P, no ks and no 3C1s
            terminated = True

        pk, n3op = colz(pk, k) #operate on the 0th to nth bit sequentially
        if n3op:
            n3C1 +=1

        if not terminated and ((pk-1)&pk)==0: #termination happens prior to kMax e.g. 5
            pF, kF, nF = pk.bit_length()-1, k, n3C1  #final P, k at termination, n at termination
            terminated = True

        if not exceeded and pk&(kMaxFF)==0:
            pE, kE, nE = pk, k, n3C1 #pk may not be 2^P, but is greater than 2^kMax, k at exceeded, n at exceeded
            exceeded = True
        
        k+=1 #increment irrespective of termination

    cf = pk >> (kMax if cfShift else 0)
    exp = n3C1
    if exceeded and pk!=pE:
        print(f"{h} faila")

    return cf, exp, terminated, pF, kF, nF, exceeded, pE, kE, nE



from preprocessor_v0_4_0 import build, load
start_compute = perf_counter()
build("dataset_v0_4_0.bin", computeBaseline)
end_compute = perf_counter()
print(f"Preprocessor ... Time:{(end_compute - start_compute) * 1_000:.3f} ms")

def build_new():
    rows = [computeBaseline(i) for i in range(2**16)]
    cf, exp, terminated, pF, kF, nF, exceeded, pE, kE, nE = zip(*rows)

    print(f"Max cf: {hex(max(cf))}, max exp: {max(exp)}, max pF: {max(pF)}, max pE: {hex(max(pE))}, min pE: {hex(min(pE))}")
    print(f"cf values above 2**16: {sum(value > 2**16 for value in cf)}")
    print(f"Unique (cf, exp) pairs: {len(set(zip(cf, exp)))}, {len(set(zip(cf, exp, terminated)))}")
    print(f"Terminated: {sum(terminated)}, exceeded: {sum(exceeded)}")
    print("Unique (pF, kF, nF) triples:", len(sorted(set(zip(pF, kF, nF)))), len(sorted(set(zip(pF, kF, nF, terminated)))))
    print("Unique (pE, kE, nE) triples:", len(sorted(set(zip(pE, kE, nE)))))

start_compute = perf_counter()






# Generate and save datasets (run once)
#binary_path, json_path = build(computeForced)
#build_new()
end_compute = perf_counter()
print(f"Done... Time:{(end_compute - start_compute) * 1_000:.3f} ms")

import re
def build_ref():
    results2 = {}
    start_compute = perf_counter()
    for pi in range(2**18):
        p,k,n = computeFull(pi)
        group2 = results2.setdefault(p, {})
        group2.setdefault((k, n), []).append(pi)

    end_compute = perf_counter()
    print(f"Done... Time:{(end_compute - start_compute) * 1_000:.3f} ms")
    data = {
        p: {
            f"{k},{n}": v
            for (k, n), v in sorted(
                group.items(),
                key=lambda x: (float(x[0][0]), int(x[0][1]))
            )
        }
        for p, group in sorted(
            results2.items(),
            key=lambda x: float(x[0])
        )
    }

    output = json.dumps(data, indent=4)
    output = re.sub(r'\[[^\[\]]*\]',
                    lambda m: json.dumps(json.loads(m.group())), output)

    with open("results2-ref.json", "w") as f:
        f.write(output)


def main_process(cfexpTuples):

    for xH0 in range(2**4):
        for i, (cf0, exp0) in enumerate(cfexpTuples):
            xL0s = forward(cf0,exp0)
            skipInner = False
            if xH0==0: #special condition
                if len(xL0s[True])>0: #terminates
                    #jump to p-val processing
                    skipInner = True

            if not skipInner:
                xHi = xH0 #we need xH0 later, xHi will change each iteration below
                cfi, expi = cf0, exp0
                cumPF, cumK, cumExp = BASE, BASE, exp0
                terminated = False
                while not terminated:
                    xN = xHi*exp_LUT[expi] + cfi
                    xHi = xN>>BASE
                    xLi = xN&(XH_BASE_1)
                    expiT = expi 
                    cfi, expi = reverse(xLi)
                    if xHi==0: #check for termination
                        valuesi = forward(cfi, expi)
                        if len(valuesi[True])>0: #terminates
                            pF, kF, nF = getFinals(xLi)
                            terminated = True

                    if terminated:
                        cumPF, cumK, cumExp = cumPF+ pF, cumK+kF, cumExp+nF
                    else:
                        cumPF, cumK, cumExp = cumPF+BASE, cumK + BASE, cumExp+expiT #save for next iteration
                    
            if xH0==0: #again special condition
                if len(xL0s[True])>0: #again terminates
                    for pval in xL0s[True]:
                        process(pval, 0, 0, 0)
            else: #xH0 was not zero and whatever we get is to be processed
                pvals = xL0s[True] if len(xL0s)>0 else xL0s[False]
                for pval in pvals:
                    process ((xH0<<BASE)+pval, cumPF, cumK, cumExp)
            
    
