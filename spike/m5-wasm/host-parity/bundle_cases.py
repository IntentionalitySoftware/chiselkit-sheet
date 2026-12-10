import json,os,sys
d=sys.argv[1]; cases=[[f[:-5],open(os.path.join(d,f)).read()] for f in sorted(os.listdir(d))]
open(sys.argv[2],'w').write("export default "+json.dumps(cases)+";\n")
