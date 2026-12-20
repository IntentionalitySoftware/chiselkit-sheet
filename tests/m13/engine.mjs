// M13 engine hosts (docs/contracts/m13.md §2): one engine instance per configuration, driven through the
// session ABI exactly as the Worker drives it. A host answers raw reply bytes, so the gate compares bytes,
// never a re-serialized parse.
//   wasm:<path>    the production WASM in this runtime (Node or Bun), a fresh instance per open()
//   native:<path>  crates/diff-harness/m13 (the same Sessions natively), a fresh process per open()
import { readFileSync } from "node:fs";
import { spawn } from "node:child_process";

const utf8 = new TextEncoder();
const strict = new TextDecoder("utf-8", { fatal: true });
const PK = [0x50, 0x4b, 0x03, 0x04];

export function decode(bytes) {
  return strict.decode(bytes);
}

class Engine {
  /** The parsed reply; throws on an engine error object. */
  async call(request, file) {
    const bytes = await this.raw(JSON.stringify(request), file);
    const reply = JSON.parse(decode(bytes));
    if (!reply || typeof reply !== "object" || !("ok" in reply)) {
      const error = new Error("engine " + request.op + ": " + decode(bytes).slice(0, 300));
      error.reply = reply;
      throw error;
    }
    return reply.ok;
  }

  /** The parsed reply or the engine error object, never throwing on {"error":...}. */
  async attempt(request, file) {
    return JSON.parse(decode(await this.raw(JSON.stringify(request), file)));
  }
}

class WasmEngine extends Engine {
  constructor(module) {
    super();
    if (WebAssembly.Module.imports(module).length !== 0) throw new Error("the engine must be import-free (M8 ABI)");
    this.api = new WebAssembly.Instance(module).exports;
    if (this.api.ck_session_version() !== 1) throw new Error("expected session ABI 1");
  }

  async raw(text, file) {
    const json = utf8.encode(text);
    const length = file?.length ?? 0;
    const api = this.api;
    const ptr = api.ck_alloc(json.length + length) >>> 0;
    const view = new Uint8Array(api.memory.buffer);
    view.set(json, ptr);
    if (length) view.set(file, ptr + json.length);
    const size = api.ck_session(ptr, json.length, length) >>> 0;
    return new Uint8Array(api.memory.buffer, api.ck_out_ptr() >>> 0, size).slice();
  }

  memory() {
    return this.api.memory.buffer.byteLength;
  }

  close() {}
}

/** Frames on stdin: u32le json length, u32le file length, the bytes; on stdout: u32le length, the bytes. */
class NativeEngine extends Engine {
  constructor(bin) {
    super();
    this.proc = spawn(bin, [], { stdio: ["pipe", "pipe", "inherit"] });
    this.buffer = Buffer.alloc(0);
    this.waiting = [];
    this.proc.stdout.on("data", (chunk) => {
      this.buffer = Buffer.concat([this.buffer, chunk]);
      while (this.buffer.length >= 4) {
        const n = this.buffer.readUInt32LE(0);
        if (this.buffer.length < 4 + n) break;
        const out = new Uint8Array(this.buffer.subarray(4, 4 + n));
        this.buffer = this.buffer.subarray(4 + n);
        this.waiting.shift().resolve(out);
      }
    });
    this.proc.on("exit", (code, signal) => {
      for (const w of this.waiting.splice(0)) w.reject(new Error("native engine exited " + (signal ?? code)));
    });
  }

  raw(text, file) {
    const json = Buffer.from(text, "utf8");
    const body = file ? Buffer.from(file) : Buffer.alloc(0);
    const head = Buffer.alloc(8);
    head.writeUInt32LE(json.length, 0);
    head.writeUInt32LE(body.length, 4);
    return new Promise((resolve, reject) => {
      this.waiting.push({ resolve, reject });
      this.proc.stdin.write(Buffer.concat([head, json, body]));
    });
  }

  memory() {
    return 0;
  }

  close() {
    this.proc.stdin.end();
  }
}

export function host(spec) {
  const [kind, path] = spec.split(/:(.*)/s);
  if (kind === "wasm") {
    const module = new WebAssembly.Module(readFileSync(path));
    return { label: spec, open: async () => new WasmEngine(module) };
  }
  if (kind === "native") return { label: spec, open: async () => new NativeEngine(path) };
  throw new Error("unknown host " + spec + " (wasm:<path> or native:<path>)");
}

export const isZip = (bytes) => PK.every((b, i) => bytes[i] === b);
