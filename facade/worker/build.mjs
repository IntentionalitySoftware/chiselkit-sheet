// npm run build: the Rust facade core to dist/facade.wasm and the bundled
// Worker to dist/worker.mjs, which imports "./facade.wasm".
//
// wasm-bindgen's glue keeps one instance in module state for the life of the
// isolate. The Worker must replace an instance after a trap, so the glue is
// also written as build/pkg/bindings.js: a function returning fresh glue state
// (Facade and initSync) around one new instance, whose exports pass through a
// guard the Worker supplies.
//
// wasm-bindgen-cli is built at the exact version engine-facade-wasm pins, into
// $CARGO_TARGET_DIR/m6-tools, unless that binary already exists.
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const target = resolve(process.env.CARGO_TARGET_DIR ?? join(root, "target"));
const run = (cmd, args, cwd = root) => execFileSync(cmd, args, { cwd, stdio: "inherit", env: process.env });

const manifest = readFileSync(join(root, "crates/engine-facade-wasm/Cargo.toml"), "utf8");
// The engine release id, as engine-base's build.rs derives INFO("release").
const core = /^version = "([^"]+)"$/m.exec(readFileSync(join(root, "crates/engine-core/Cargo.toml"), "utf8"))?.[1];
if (!core) throw new Error("crates/engine-core/Cargo.toml has no package version");
const version = /^wasm-bindgen = "=([0-9.]+)"$/m.exec(manifest)?.[1];
if (!version) throw new Error("engine-facade-wasm must pin wasm-bindgen with =x.y.z");

run("cargo", ["build", "--release", "-p", "engine-facade-wasm", "--target", "wasm32-unknown-unknown"]);

const tools = join(target, "m6-tools", "wasm-bindgen-" + version);
const bindgen = join(tools, "bin", "wasm-bindgen");
if (!existsSync(bindgen)) {
  run("cargo", ["install", "wasm-bindgen-cli", "--version", "=" + version, "--locked", "--root", tools]);
}
const pkg = join(here, "build", "pkg");
rmSync(pkg, { recursive: true, force: true });
run(bindgen, ["--target", "web", "--out-dir", pkg,
  join(target, "wasm32-unknown-unknown", "release", "engine_facade_wasm.wasm")]);

let glue = readFileSync(join(pkg, "engine_facade_wasm.js"), "utf8");
for (const [from, to] of [
  ["export class Facade {", "class Facade {"],
  ["    wasm = instance.exports;", "    wasm = guard(instance.exports);"],
  ["export { initSync, __wbg_init as default };", "return { Facade, initSync };"],
]) {
  if (glue.split(from).length !== 2) throw new Error("unexpected wasm-bindgen glue: " + JSON.stringify(from));
  glue = glue.replace(from, to);
}
writeFileSync(join(pkg, "bindings.js"), "export function bindings(guard) {\n" + glue + "\n}\n");
writeFileSync(join(pkg, "bindings.d.ts"), `import type { Facade, InitOutput, SyncInitInput } from "./engine_facade_wasm.js";
export function bindings(guard: (exports: InitOutput) => InitOutput): {
  Facade: typeof Facade;
  initSync(module: { module: SyncInitInput }): InitOutput;
};
`);

const dist = join(here, "dist");
rmSync(dist, { recursive: true, force: true });
mkdirSync(dist, { recursive: true });
copyFileSync(join(pkg, "engine_facade_wasm_bg.wasm"), join(dist, "facade.wasm"));
await build({
  entryPoints: [join(here, "src", "index.ts")],
  outfile: join(dist, "worker.mjs"),
  bundle: true,
  format: "esm",
  platform: "browser",
  conditions: ["workerd", "worker", "browser"],
  target: "es2022",
  external: ["cloudflare:workers", "./facade.wasm"],
  define: { RELEASE: JSON.stringify("chiselkit-sheet-" + core) },
  logLevel: "warning",
});
console.log("built dist/worker.mjs and dist/facade.wasm");
