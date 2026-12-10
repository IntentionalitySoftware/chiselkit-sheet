import re,subprocess,sys
s=subprocess.run(["wasm-dis",sys.argv[1]],capture_output=True,text=True).stdout
for name in sys.argv[2:]:
    for m in re.finditer(r"\n \(func \$(\S*%d%s) " % (len(name), name), s):
        h=s[m.start():m.start()+8000]; mm=re.search(r"\(global.get \$__stack_pointer\)\s*\(i32.const (\d+)\)",h); print(name, mm.group(1) if mm else "no frame")
