export function sessions(module) {
  if (WebAssembly.Module.imports(module).length !== 0) throw Error("unexpected WASM imports");
  const api = new WebAssembly.Instance(module).exports;
  if (api.ck_session_version() !== 1) throw Error("expected session ABI 1");
  const utf8 = new TextEncoder();
  const decode = new TextDecoder("utf-8", { fatal: true });
  function invoke(ptr, jsonLength, fileLength) {
    const length = api.ck_session(ptr, jsonLength, fileLength) >>> 0;
    const offset = api.ck_out_ptr() >>> 0;
    const bytes = new Uint8Array(api.memory.buffer, offset, length).slice();
    if (bytes[0] === 80 && bytes[1] === 75 && bytes[2] === 3 && bytes[3] === 4)
      return {file: Array.from(bytes)};
    return {result: JSON.parse(decode.decode(bytes))};
  }
  const valid = utf8.encode('{"op":"create","clock_ms":"0","seed":"0"}');
  for (const [shift, json, file] of [[1, valid.length, 0], [0, valid.length, 5], [0, valid.length, 0xffffffff]]) {
    const ptr = api.ck_alloc(valid.length + 1) >>> 0;
    new Uint8Array(api.memory.buffer, ptr + shift, valid.length).set(valid);
    if (invoke(ptr + shift, json, file).result?.error !== "InvalidRequest")
      throw Error("invalid session buffer was not refused");
  }
  const call = ({request, file}) => {
    const bytes = utf8.encode(request);
    const ptr = api.ck_alloc(bytes.length + file.length) >>> 0;
    const view = new Uint8Array(api.memory.buffer);
    view.set(bytes, ptr);
    view.set(file, ptr + bytes.length);
    return invoke(ptr, bytes.length, file.length);
  };
  call.memory = api.memory;
  return call;
}
