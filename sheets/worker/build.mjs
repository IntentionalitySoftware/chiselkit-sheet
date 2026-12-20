// npm run build: the production XLSX session engine (M8 ABI) to
// dist/engine.wasm, the bundled Worker to dist/sheets.mjs (importing
// "./engine.wasm"), dist/wrangler.json, and dist/contract.json and
// dist/contract.ts from src/contract.ts. Needs the wasm32-unknown-unknown
// target and wasm-opt (scripts/install-m5-wasm-tools.sh).
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const target = resolve(process.env.CARGO_TARGET_DIR ?? join(root, "target"));
const run = (cmd, args, env = process.env) => execFileSync(cmd, args, { cwd: root, stdio: "inherit", env });
const output = (cmd, args) => execFileSync(cmd, args, { cwd: root, encoding: "utf8" }).trim();

const core = /^version = "([^"]+)"$/m.exec(readFileSync(join(root, "crates/engine-core/Cargo.toml"), "utf8"))?.[1];
if (!core) throw new Error("crates/engine-core/Cargo.toml has no package version");
const RELEASE = "chiselkit-sheet-" + core;
const commit = output("git", ["rev-parse", "HEAD"]);

// The M5 production build of the XLSX tier (tests/m5/wasm/build.py).
const wasmTarget = join(target, "m10-engine");
run("cargo", ["build", "--release", "-p", "engine-wasm", "--target", "wasm32-unknown-unknown", "--no-default-features",
  "--features", "tier3_full,xlsx_io", "--target-dir", wasmTarget], {
  ...process.env,
  CARGO_PROFILE_RELEASE_LTO: "true", CARGO_PROFILE_RELEASE_PANIC: "abort", CARGO_PROFILE_RELEASE_CODEGEN_UNITS: "1",
  CARGO_PROFILE_RELEASE_OPT_LEVEL: "2", CARGO_PROFILE_RELEASE_DEBUG: "0", CARGO_PROFILE_RELEASE_STRIP: "none",
  RUSTFLAGS: '--cfg getrandom_backend="unsupported" -Csymbol-mangling-version=v0',
});
const built = join(wasmTarget, "wasm32-unknown-unknown", "release", "engine_wasm.wasm");

const dist = join(here, "dist");
const gen = join(here, "build");
rmSync(dist, { recursive: true, force: true });
mkdirSync(dist, { recursive: true });
mkdirSync(gen, { recursive: true });
const features = ["bulk-memory", "sign-ext", "nontrapping-float-to-int", "mutable-globals", "reference-types",
  "multivalue"].map((f) => "--enable-" + f);
const named = join(wasmTarget, "engine.named.wasm");
run("wasm-opt", ["-g", "-Oz", ...features, built, "-o", named]);
run("wasm-opt", ["--strip-debug", ...features, named, "-o", join(dist, "engine.wasm")]);

// The contract, from its one source.
const { LIMITS, ERRORS, DEFS, METHODS } = await import(join(here, "src", "contract.ts"));
const contract = {
  version: 1,
  commit,
  engine: RELEASE,
  context: { $ref: "#/$defs/SheetContext" },
  methods: METHODS,
  errors: Object.fromEntries(Object.entries(ERRORS).map(([code, [retryable, description]]) => [code, { retryable, description }])),
  limits: LIMITS,
  $defs: DEFS,
};
writeFileSync(join(dist, "contract.json"), JSON.stringify(contract, null, 2) + "\n");

function tsType(schema) {
  if (schema.$ref) return schema.$ref.split("/").pop();
  if ("const" in schema) return JSON.stringify(schema.const);
  if (schema.enum) return schema.enum.map((v) => JSON.stringify(v)).join(" | ");
  if (schema.oneOf || schema.anyOf) return (schema.oneOf ?? schema.anyOf).map((s) => "(" + tsType(s) + ")").join(" | ");
  const types = Array.isArray(schema.type) ? schema.type : [schema.type];
  return types.map((type) => {
    switch (type) {
      case "string": return "string";
      case "integer": case "number": return "number";
      case "boolean": return "boolean";
      case "null": return "null";
      case "bytes": return "Uint8Array";
      case "array":
        if (schema.prefixItems) return "[" + schema.prefixItems.map(tsType).join(", ") + "]";
        return "Array<" + tsType(schema.items) + ">";
      case "object": {
        const required = new Set(schema.required ?? []);
        const fields = Object.entries(schema.properties ?? {}).map(([k, s]) => `${k}${required.has(k) ? "" : "?"}: ${tsType(s)}`);
        return fields.length ? "{ " + fields.join("; ") + " }" : "Record<string, never>";
      }
      default: throw new Error("schema type " + type);
    }
  }).join(" | ");
}
const cap = (name) => name[0].toUpperCase() + name.slice(1);
const names = Object.keys(METHODS);
const codes = Object.keys(ERRORS);
const lines = [
  `// Generated from chiselkit-sheet at commit ${commit}. Do not edit.`,
  "",
  ...Object.entries(DEFS).map(([name, schema]) => `export type ${name} = ${tsType(schema)};`),
  `export type ErrorCode = ${codes.map((c) => JSON.stringify(c)).join(" | ")};`,
  "export type Outcome<T> = { ok: true; value: T } | { ok: false; code: ErrorCode; message: string; details?: Record<string, unknown> };",
  ...names.flatMap((name) => [
    `export type ${cap(name)}Input = ${tsType(METHODS[name].input)};`,
    `export type ${cap(name)}Value = ${tsType(METHODS[name].output)};`,
  ]),
  "export interface SheetsContract {",
  ...names.map((name) => `  ${name}(ctx: SheetContext, input: ${cap(name)}Input): Promise<Outcome<${cap(name)}Value>>;`),
  "}",
  `export const CONTRACT_COMMIT = ${JSON.stringify(commit)};`,
  `export const ENGINE = ${JSON.stringify(RELEASE)};`,
  `export const METHODS = ${JSON.stringify(names)} as const;`,
  `export const WRITE_METHODS = ${JSON.stringify(names.filter((n) => METHODS[n].write))} as const;`,
  `export const ERROR_CODES = ${JSON.stringify(codes)} as const;`,
  `export const RETRYABLE = ${JSON.stringify(codes.filter((c) => ERRORS[c][0]))} as const;`,
  `export const LIMITS = ${JSON.stringify(LIMITS)} as const;`,
  "",
];
writeFileSync(join(dist, "contract.ts"), lines.join("\n"));
copyFileSync(join(dist, "contract.ts"), join(gen, "contract.ts"));

// M12 §8: production and staging (the only env); sampled logs, no traces.
const durableObjects = { bindings: [{ name: "WORKBOOKS", class_name: "WorkbookObject" }] };
const observability = { enabled: true, head_sampling_rate: 0.05 };
writeFileSync(join(dist, "wrangler.json"), JSON.stringify({
  name: "chiselkit-sheet",
  main: "sheets.mjs",
  compatibility_date: "2026-11-01",
  compatibility_flags: [],
  workers_dev: false,
  preview_urls: false,
  no_bundle: true,
  rules: [{ type: "ESModule", globs: ["**/*.mjs"] }, { type: "CompiledWasm", globs: ["**/*.wasm"] }],
  durable_objects: durableObjects,
  migrations: [{ tag: "v1", new_sqlite_classes: ["WorkbookObject"] }],
  observability,
  env: {
    staging: { name: "chiselkit-staging-sheet", workers_dev: false, preview_urls: false, durable_objects: durableObjects, observability },
  },
}, null, 2) + "\n");

await build({
  entryPoints: [join(here, "src", "index.ts")],
  outfile: join(dist, "sheets.mjs"),
  bundle: true,
  format: "esm",
  platform: "browser",
  conditions: ["workerd", "worker", "browser"],
  target: "es2022",
  external: ["cloudflare:workers", "./engine.wasm"],
  define: { RELEASE: JSON.stringify(RELEASE) },
  logLevel: "warning",
});
console.log("built dist/sheets.mjs, dist/engine.wasm, dist/wrangler.json, dist/contract.json, dist/contract.ts");
