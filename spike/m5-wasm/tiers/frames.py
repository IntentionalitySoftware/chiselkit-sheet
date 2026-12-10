#!/usr/bin/env python3
"""Stack frame sizes of the recursive evaluator functions.
usage: frames.py native <lib.so> | wasm <unstripped.wasm>
native: total = 8*pushes + `sub $N,%rsp` (+8 return address not counted)
wasm: the constant subtracted from __stack_pointer in the prologue (shadow stack)."""
import re, subprocess, sys
NAMES = ["evaluate_function", "evaluate_node_or_union", "evaluate_cell", "evaluate_node_in_context"]
kind, path = sys.argv[1], sys.argv[2]
res = {}
if kind == "native":
    out = subprocess.run(["objdump", "-d", "--no-show-raw-insn", "-C", path], capture_output=True, text=True).stdout
    funcs = re.split(r"\n(?=[0-9a-f]+ <)", out)
    for f in funcs:
        m = re.match(r"[0-9a-f]+ <<ironcalc_base::[\w:]*Model>::(\w+)>:", f)
        if not m or m.group(1) not in NAMES: continue
        body = f.splitlines()[1:30]
        pushes = 0; sub = 0
        for l in body:
            if re.search(r"\tpush\s", l): pushes += 1; continue
            mm = re.search(r"\tsub\s+\$0x([0-9a-f]+),%rsp", l)
            if mm: sub += int(mm.group(1), 16); break
            if "probestack" in l or "call" in l: break
        res.setdefault(m.group(1), []).append(f"{8*pushes+sub} (push {pushes}, sub {sub})")
else:
    out = subprocess.run(["wasm-dis", path], capture_output=True, text=True).stdout
    funcs = re.split(r"\n(?= \(func \$)", out)
    for f in funcs:
        m = re.match(r" \(func \$(\S+)", f)
        if not m: continue
        ks = [k for k in NAMES if m.group(1).endswith(f"{len(k)}{k}")]
        if not ks: continue
        name = ks[0]
        head = f[:6000]
        mm = re.search(r"\(global.get \$__stack_pointer\)\s*\(i32.const (\d+)\)", head)
        res.setdefault(name, []).append(int(mm.group(1)) if mm else "no shadow frame")
for k in NAMES:
    print(f"  {k}: {res.get(k, 'inlined (no symbol)')}")
