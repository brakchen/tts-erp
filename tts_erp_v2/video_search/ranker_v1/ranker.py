"""Frozen per-candidate same-author merger. Only model.json and NumPy are needed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

VERSION = '1.0.0'
WEIGHTS_SHA256 = '89bebbd793c84985234ce9b203cd448a933727b707385001474db6d97aa47b65'

def _read():
    raw = Path(__file__).with_name('model.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != WEIGHTS_SHA256:
        raise ValueError("Model checksum mismatch. Restore the archived v1.0.0 files.")
    meta = json.loads(raw)
    params = tuple(np.array(meta[k],dtype=np.float64) for k in ('weights','mean','std'))
    if (meta['version']!=VERSION or [a.shape for a in params]!=[(17,),(16,),(16,)]
            or not all(np.isfinite(a).all() for a in params) or np.any(params[2]<=0)):
        raise ValueError("Invalid model parameters")
    for a in params:a.flags.writeable=False
    return params

_PARAMS = _read()

def align_files(bank,base,feedback):
    """Both lists are individually SHA-distinct. Prefer the original row for a shared file."""
    primary=dict(zip(bank.hash[base],base))
    return [primary.get(h,pk) for h,pk in zip(bank.hash[feedback],feedback)]

def features(sq,seed,base,feedback,chosen):
    confirmed=set(chosen)
    pool=list(dict.fromkeys(base[20:]+feedback[20:]))
    pos=[seed]+[i for i in base[:20] if i in confirmed]
    rest=[i for i in base[:20] if i not in confirmed]
    sims=sq[pool]@sq[pos+rest].T
    good=sims[:,:len(pos)]
    main=sims[:,0];overall=good.mean(1);best=good.max(1)
    other=sims[:,len(pos):].max(1) if rest else best
    k=min(3,good.shape[1])
    top=np.sort(good,axis=1)[:,-k:].mean(1)
    ranks=[{i:j/80 for j,i in enumerate(z[20:],1)} for z in (base,feedback)]
    r1,r2=[np.array([m.get(i,1.05) for i in pool]) for m in ranks]
    const=np.ones_like(main)
    return pool,np.column_stack([main,overall,best,top,other,best-other,overall-other,
            r1,r2,np.minimum(r1,r2),const*len(chosen)/20,const*int(not rest)])

def sigmoid(x):return 1/(1+np.exp(-np.clip(x,-40,40)))

def predict(params,x):
    w,mu,sd=params
    return sigmoid(((x-mu)/sd)@w[1:]+w[0])

def choose(base,fb,pool,score,margin=.1,lock=20):
    lookup=dict(zip(pool,score))
    a,b=set(base),set(fb)
    leave=sorted((i for i in base[lock:] if i not in b),key=lookup.get)
    offer=sorted((i for i in fb if i not in a),key=lookup.get,reverse=True)
    pairs={}
    for old,new in zip(leave,offer):
        if lookup[new]-lookup[old]<=margin:break
        pairs[old]=new
    return [pairs.get(i,i) for i in base]

def feature_matrix(vectors,seed,base,direct,confirmed):
    # Only the symmetric difference could change the hit count.
    unique=set(base)^set(direct)
    ordered,z=features(vectors,seed,base,direct,confirmed)
    idx=[j for j,v in enumerate(ordered) if v in unique]
    pool=[ordered[i] for i in idx]
    z=z[idx]
    offer=np.array([int(i not in base) for i in pool],float)
    shared=len(set(base[20:])&set(direct[20:]))/80
    rate=len(confirmed)/20
    # Interactions allow the ordered-list preference to depend on query evidence.
    x=np.column_stack([z,offer,offer*rate,offer*shared,np.full(len(pool),shared)])
    return pool,x

def learned_policy(params,base,direct,pool,x):
    if not pool:return base.copy(),[]
    scores=predict(params,x)
    return choose(base,direct,pool,scores,0,20),scores.tolist()


class Ranker:
    """Single-author index. Input and output IDs are zero-based rows of vectors."""
    def __init__(self, vectors, file_ids):
        self.sq=np.asarray(vectors)
        self.hash=np.asarray(file_ids)
        if (self.sq.ndim!=2 or self.sq.shape[1]!=768 or self.sq.dtype!=np.float32
                or self.hash.shape!=(len(self.sq),) or self.hash.dtype.kind not in 'iuSU'):
            raise ValueError('Use float32 [n,768] vectors and n integer or string file IDs')
        if self.hash.dtype.kind in 'SU' and np.any(self.hash==self.hash.dtype.type('')):
            raise ValueError('Each file must have a nonempty content identifier')
        if len(np.unique(self.hash))<101:
            raise ValueError('Need the seed and 100 other distinct files for this model')
        for start in range(0,len(self.sq),4096):
            norm=np.linalg.norm(self.sq[start:start+4096],axis=1)
            if not np.allclose(norm,1.,rtol=0,atol=1e-3):
                raise ValueError('Expected finite, unit-normalized video_sq vectors')

    def main(self,seeds,n=20,exclude=()):
        # On normalized vectors, the mean of scores equals scoring the mean of seeds.
        z=self.sq@self.sq[list(seeds)].mean(axis=0)
        return self.distinct(z,seeds,n,exclude)

    def distinct(self,z,seeds,n,exclude=()):
        ex=set(seeds)|set(exclude)
        z[list(ex)]=-np.inf
        seen=set(self.hash[list(ex)])
        result=[]
        # Full ordering also lets us consistently collapse identical files after retrieval.
        for j in np.argsort(-z,kind='stable'):
            if self.hash[j] in seen: continue
            seen.add(self.hash[j]);result.append(int(j))
            if len(result)==n:break
        return result


    def rank(self, seed, confirmed=()):
        """Return 100 row numbers, including the same first 20 as the base search."""
        def row(i):
            if isinstance(i,(bool,np.bool_)) or not isinstance(i,(int,np.integer)) or not 0<=int(i)<len(self.sq):
                raise ValueError('Invalid row number')
            return int(i)
        seed=row(seed)
        base=self.main([seed],100)
        picks={row(i) for i in confirmed}
        if not picks:return base
        if not picks<=set(base[:20]):
            raise ValueError('Only confirm row numbers from the original first 20 results')
        good=[i for i in base[:20] if i in picks]
        direct=align_files(self,base,base[:20]+self.main([seed]+good,80,base[:20]))
        pool,x=feature_matrix(self.sq,seed,base,direct,good)
        result,_=learned_policy(_PARAMS,base,direct,pool,x)
        if (len(result)!=100 or len(set(self.hash[[seed]+result]))!=101
                or result[:20]!=base[:20] or not (set(base)&set(direct))<=set(result)):
            raise RuntimeError("Ranking invariant failed")
        return result

def _check():
    rng=np.random.default_rng(7625)
    x=rng.normal(size=(250,768)).astype(np.float32)
    x/=np.linalg.norm(x,axis=1,keepdims=True)
    instance=Ranker(x,np.arange(len(x))//2)
    b=instance.rank(0)
    assert len(b)==100 and not {0,1}&set(b)
    assert instance.rank(0,[])==b
    for h in [b[:1],b[:8],b[:20]]:
        out=instance.rank(0,h)
        assert out[:20]==b[:20] and out==instance.rank(0,h[::-1]+h)
    try: instance.rank(0,[b[20]])
    except ValueError:pass
    else:raise RuntimeError('Expected out-of-prefix rejection')
    assert choose([1,2],[1,3],[2,3],[.5,.5],0,1)==[1,2]
    print('OK',VERSION,WEIGHTS_SHA256)

if __name__=='__main__':_check()
