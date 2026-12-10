// Copies the facade WASM pkg and the demo book/spec into src/generated/.
// Usage: node scripts/prepare.mjs [--stub] [--pkg DIR] [--demo DIR]
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { homedir } from "node:os";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "..");
const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const pkg = resolve(opt("--pkg", process.env.FACADE_PKG ?? join(homedir(), ".capy/work/m6/pkg")));
const demo = resolve(opt("--demo", join(root, "../demo/dcf")));
const out = join(root, "src/generated");
mkdirSync(out, { recursive: true });

const useStub = args.includes("--stub");
if (!useStub && !existsSync(join(pkg, "engine_facade_wasm_bg.wasm"))) {
  console.error("prepare: no wasm at " + pkg + " (build it, set FACADE_PKG/--pkg, or pass --stub)");
  process.exit(1);
}
if (useStub) {
  cpSync(join(root, "stub/engine_facade_wasm.js"), join(out, "engine_facade_wasm.js"));
  cpSync(join(root, "stub/engine_facade_wasm.d.ts"), join(out, "engine_facade_wasm.d.ts"));
  writeFileSync(join(out, "engine_facade_wasm_bg.wasm"), Buffer.from([0, 0x61, 0x73, 0x6d, 1, 0, 0, 0]));
  console.log("prepare: using JS STUB facade (--stub)");
} else {
  cpSync(join(pkg, "engine_facade_wasm.js"), join(out, "engine_facade_wasm.js"));
  cpSync(join(pkg, "engine_facade_wasm_bg.wasm"), join(out, "engine_facade_wasm_bg.wasm"));
  if (existsSync(join(pkg, "snippets"))) cpSync(join(pkg, "snippets"), join(out, "snippets"), { recursive: true });
  if (existsSync(join(pkg, "engine_facade_wasm.d.ts"))) cpSync(join(pkg, "engine_facade_wasm.d.ts"), join(out, "engine_facade_wasm.d.ts"));
  console.log("prepare: using real wasm from " + pkg);
}
writeFileSync(join(out, "book.txt"), readFileSync(join(demo, "book.json"), "utf8"));
writeFileSync(join(out, "app.facade.txt"), readFileSync(join(demo, "app.facade.json"), "utf8"));
writeFileSync(join(out, "build-info.txt"), JSON.stringify({ stub: useStub, pkg, demo, at: new Date().toISOString() }));
console.log("prepare: book + facade from " + demo);
