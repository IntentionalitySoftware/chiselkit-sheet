import json
C=1781100000000
def s(r,c,v): return {"op":"set","sheet_id":1,"row":r,"col":c,"input":v}
def case(name, ops, ms=None):
    d={"batches":[{"ops":ops,"clock_ms":C,"seed":0}]}
    if ms is not None: d["max_stack"]=ms
    json.dump(d,open(f"stack/{name}.json","w"))
MAX=2**63
for ms,tag in [(None,"dflt"),(MAX,"max")]:
    for k in range(20,420,20):
        case(f"{tag}_three_k{k:03d}",[s(1,1,"="+"-"*k+"A2+A3"),s(2,1,"=A1"),s(3,1,"=ISERROR(A1)")],ms)
    for n in (20,30,40,50,54,60,64,70,100):
        case(f"{tag}_absif_n{n:03d}",[s(r,1,f"=ABS(IFERROR(A{r+1},0))") for r in range(1,n+1)]+[s(n+1,1,f"=A{n+2}+A{n+3}"),s(n+2,1,f"=A{n+1}"),s(n+3,1,f"=ISERROR(A{n+1})")],ms)
    for k in (50,150,300):
        case(f"{tag}_deepchain70_k{k:03d}",[s(r,1,"="+"-"*k+f"A{r+1}") for r in range(1,70)]+[s(70,1,"1")],ms)
