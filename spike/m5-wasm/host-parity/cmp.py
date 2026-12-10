import json,sys
def load(p): return dict(l.rstrip('\n').split('\t',1) for l in open(p))
files=sys.argv[1:]; outs=[load(f) for f in files]
def cells(t):
    if not t.startswith('{'): return 'ERR'
    A=json.loads(t); return {(c['row'],c['col']):tuple(c['value']) for c in A['cells']}
for k in sorted(outs[0]):
    cs=[cells(o.get(k,'')) for o in outs]
    tags=[]
    for c in cs:
        if c=='ERR': tags.append('CRASH'); continue
        tags.append(f"circ{sum(1 for v in c.values() if v==('error','#CIRC!'))}")
    same = all(c==cs[0] for c in cs)
    print(f"{k:24s} {'SAME' if same else 'DIFF'} "+" ".join(f"{f.split('-')[-1][:-4]}={t}" for f,t in zip(files,tags)))
