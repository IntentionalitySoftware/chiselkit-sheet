// npm run build: the Rust facade core to dist/facade.wasm and the bundled
// Worker to dist/worker.mjs, which imports "./facade.wasm".
//
// wasm-bindgen-cli is built at the exact version engine-facade-wasm pins, into
// $CARGO_TARGET_DIR/m6-tools, unless that binary already exists.
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const target = resolve(process.env.CARGO_TARGET_DIR ?? join(root, "target"));
const run = (cmd, args, cwd = root) => execFileSync(cmd, args, { cwd, stdio: "inherit", env: process.env });

const manifest = readFileSync(join(root, "crates/engine-facade-wasm/Cargo.toml"), "utf8");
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
  logLevel: "warning",
});
console.log("built dist/worker.mjs and dist/facade.wasm");
