// No host APIs: Node, Bun and workerd consume the same compiled module and ABI.
export function run(module, request) {
  const imports = WebAssembly.Module.imports(module);
  if (imports.length) throw Error(`candidate imports: ${JSON.stringify(imports)}`);
  const { exports: e } = new WebAssembly.Instance(module, {});
  const bytes = new TextEncoder().encode(JSON.stringify(request));
  const ptr = e.ck_alloc(bytes.length);
  new Uint8Array(e.memory.buffer, ptr, bytes.length).set(bytes);
  const len = e.ck_run(ptr, bytes.length);
  return new TextDecoder("utf-8", { fatal: true }).decode(
    new Uint8Array(e.memory.buffer, e.ck_out_ptr(), len)
  );
}
