import json
C=1781100000000
def s(r,c,v): return {"op":"set","sheet_id":1,"row":r,"col":c,"input":v}
def case(name, ops, ms=None, md=None):
    d={"batches":[{"ops":ops,"clock_ms":C,"seed":0}]}
    if ms is not None: d["max_stack"]=ms
    if md is not None: d["max_depth"]=md
    json.dump(d,open(f"grid/{name}.json","w"))
MAX=2**63
for md in (8,16,32,64):
    for k in (16,32,64):
        case(f"max_d{md:02d}_minus{k:02d}", [s(r,1,"="+"-"*k+f"A{r+1}") for r in range(1,70)]+[s(70,1,"1")], MAX, md)
        fn="".join("ABS(" for _ in range(k)); close=")"*k
        case(f"max_d{md:02d}_abs{k:02d}", [s(r,1,"="+fn+f"A{r+1}"+close) for r in range(1,70)]+[s(70,1,"1")], MAX, md)
        case(f"max_d{md:02d}_three{k:02d}", [s(1,1,"="+"-"*(k*3)+"A2+A3"),s(2,1,"=A1"),s(3,1,"=ISERROR(A1)")], MAX, md)
for k in (500,1000,2000,5000,20000):
    case(f"dflt_single_minus{k:05d}", [s(1,1,"="+"-"*k+"1")])
    case(f"dflt_single_abs{k:05d}", [s(1,1,"="+"ABS("*k+"1"+")"*k)])
