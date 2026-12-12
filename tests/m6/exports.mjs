import {readFileSync} from "node:fs";
import assert from "node:assert/strict";

// Inspect the exact binary workerd imports, not the MCP catalogue or TypeScript wrapper.
const exports = WebAssembly.Module.exports(new WebAssembly.Module(readFileSync(process.argv[2])));
const functions = exports.filter(e => e.kind === "function").map(e => e.name);
for (const name of ["facade_new", "facade_restore", "facade_tools", "facade_call"]) {
  assert(functions.includes(name), `missing locked facade entrypoint ${name}`);
}
for (const name of functions) {
  assert(/^(?:facade_(?:new|restore|tools|call|journal|journalSince|stateDigest)|__wbg_facade_free|__wbindgen_(?:malloc|realloc|free|start|exn_store|add_to_stack_pointer|export_\d+)|__externref_(?:table_(?:alloc|dealloc)|drop_slice))$/.test(name),
         `unexpected callable WASM export ${name}`);
}
