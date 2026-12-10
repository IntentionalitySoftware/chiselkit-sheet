import re,itertools
exec(open('run.py').read().split('run("s1_self"')[0])
def mv(cells,order):  # cells: list of (formula-template using {a},{b}..); order: row assignment
    pass
def pos(name,forms,n):
    # forms: dict label->formula with %label% placeholders referring to cells A<row>
    labels=list(forms)
    seen={}
    for rows in itertools.permutations(range(1,n+1),len(labels)):
        m={l:f"A{r}" for l,r in zip(labels,rows)}
        cells=[(m[l],re.sub(r"%(\w+)%",lambda x:m[x.group(1)],f)) for l,f in forms.items()]
        run("t",cells,watch=[]) 
        sh=sheets.getByName("t")
        res=tuple((l,sh.getCellRangeByName(m[l]).getError(),sh.getCellRangeByName(m[l]).getString()) for l in labels)
        seen.setdefault(res,[]).append(rows)
    print("POSITION-PERM",name,len(seen),"distinct outcomes")
    for k,v in seen.items(): print(" ",k,"e.g. rows",v[0],"count",len(v))
pos("shape2",{"a":"=%b%+1","b":"=%a%+1","c":"=%a%*2","d":"=ISERROR(%b%)"},4)
pos("shape3",{"a":"=-(%b%+%c%)","b":"=%a%","c":"=ISERROR(%a%)"},4)
doc.close(True)
