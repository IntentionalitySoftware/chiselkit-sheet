import uno, sys, time, subprocess, itertools
from com.sun.star.beans import PropertyValue
p=subprocess.Popen(["soffice","--headless","--invisible","--norestore","--accept=socket,host=localhost,port=2002;urp;"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
ctx=None
for i in range(60):
    try:
        lc=uno.getComponentContext()
        r=lc.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver",lc)
        ctx=r.resolve("uno:socket,host=localhost,port=2002;urp;StarOffice.ComponentContext");break
    except Exception: time.sleep(1)
desk=ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop",ctx)
doc=desk.loadComponentFromURL("private:factory/scalc","_blank",0,())
print("IsIterationEnabled:",doc.IsIterationEnabled)
sheets=doc.Sheets
def run(name,cells,recalc=2,watch=None):
    if sheets.hasByName(name): sheets.removeByName(name)
    sheets.insertNewByName(name,sheets.Count)
    sh=sheets.getByName(name)
    for a,f in cells:
        c=sh.getCellRangeByName(a)
        if isinstance(f,str): c.setFormula(f)
        else: c.setValue(f)
    for _ in range(recalc): doc.calculateAll()
    out=[]
    for a in (watch or [a for a,_ in cells]):
        c=sh.getCellRangeByName(a)
        out.append(f"{a}: err={c.getError()} str={c.getString()!r} val={c.getValue()} f={c.getFormula()[:30]!r}")
    print(f"## {name}"); print("\n".join("  "+o for o in out)); sys.stdout.flush()
def perm(name,cells,watch=None):
    for k,pm in enumerate(itertools.permutations(cells)):
        run(f"{name}_p{k}",list(pm),watch=sorted(a for a,_ in cells))
run("s1_self",[("A1","=A1+1"),("B1","=ISERROR(A1)"),("C1","=IFERROR(A1;7)")])
s2=[("A1","=B1+1"),("B1","=A1+1"),("C1","=A1*2"),("D1","=ISERROR(B1)")]
run("s2_two",s2)
s3=[("A1","=-(A2+A3)"),("A2","=A1"),("A3","=ISERROR(A1)")]
run("s3_three",s3)
run("s3_nested142",[("A1","="+"-"*142+"(A2+A3)"),("A2","=A1"),("A3","=ISERROR(A1)")])
c4=[(f"A{r}",f"=ABS(IFERROR(A{r+1};0))") for r in range(1,55)]+[("A55","=A56+A57"),("A56","=A55"),("A57","=ISERROR(A55)")]
run("s4_abs_chain",c4,watch=["A1","A54","A55","A56","A57"])
run("s5_inactive_D0",[("A1","=IF(FALSE();A1;5)"),("B1","=IF(TRUE();7;B1)"),("C1","=IF(D1;C1;3)"),("D1","=FALSE()")])
run("s5_inactive_D1",[("A1","=IF(FALSE();A1;5)"),("B1","=IF(TRUE();7;B1)"),("C1","=IF(D1;C1;3)"),("D1","=TRUE()")])
run("s6_refonly",[("A1","=ROW(A1)"),("B1","=COLUMN(B1)"),("C1","=ROWS(C1:C5)"),("D1","=ISREF(D1)"),("E1","=FORMULA(E1)"),("H1","=ISFORMULA(H1)"),("F1","=OFFSET(F1;0;1)"),("G1",4)])
run("s7_range",[(f"A{i}",1) for i in range(1,10)]+[("A10","=SUM(A1:A20)"),("B5","=SUM(B:B)")],watch=["A10","B5"])
run("s8_indirect",[("A1",'=INDIRECT("B1")'),("B1","=A1+1"),("C1","=ISERROR(A1)")])
run("s9_iferror_in_cycle",[("A1","=IFERROR(B1;0)+1"),("B1","=A1")])
run("s10_downstream",[("A1","=B1"),("B1","=A1"),("C1","=A1+1"),("D1","=C1+1")])
run("s11_lazy_B0",[("A1","=IF(B1>0;A1;1)"),("B1",0)])
run("s11_lazy_B1",[("A1","=IF(B1>0;A1;1)"),("B1",1)])
run("s11_choose",[("A1","=CHOOSE(1;5;A1)")])
run("s11_choose2",[("A1","=CHOOSE(2;5;A1)")])
perm("perm2",s2)
perm("perm3",s3)
# single-pass (no explicit calculateAll beyond first) 
run("s2_once",s2,recalc=1)
doc.close(True)
try: desk.terminate()
except Exception: pass
