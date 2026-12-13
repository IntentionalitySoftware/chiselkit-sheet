// M9 test entry around the unmodified production Worker (dist/worker.mjs).
// It observes WebAssembly instances and can inject one real trap, so the
// gate can check that a trap recycles the instance without losing any other
// workbook. Nothing here changes how the production Worker serves requests.
//
// * Every instance export is wrapped. A WebAssembly.RuntimeError from any
//   export poisons that instance: a later call on it is counted and fails,
//   because a trapped Rust instance (panic = abort) is in an undefined state.
// * A request carrying "x-m9-trap: 1" arms a trap. The next engine export
//   call (not a __wbindgen_* allocator shim) first calls the real
//   __wbindgen_malloc with an invalid alignment inside the real instance,
//   which aborts (an `unreachable` trap), then the request fails.
// * GET /__m9/stats answers the counters for this isolate, plus the linear
//   memory of the newest instance (WASM memory only grows, so this is its
//   high-water mark).
import * as production from "./worker.mjs";

const Real = WebAssembly.Instance;
const stats = { instances: 0, traps: 0, injected: 0, poisoned_calls: 0 };
let armed = false;
let newest;

function Instance(module, imports) {
  const real = new Real(module, imports);
  stats.instances += 1;
  newest = real;
  let poisoned = false;
  const exports = {};
  for (const [name, value] of Object.entries(real.exports)) {
    if (typeof value !== "function") {
      exports[name] = value;
      continue;
    }
    exports[name] = function (...args) {
      if (poisoned) {
        stats.poisoned_calls += 1;
        throw new WebAssembly.RuntimeError("m9: instance called again after a trap");
      }
      if (armed && !name.startsWith("__wbindgen")) {
        armed = false;
        stats.injected += 1;
        try {
          real.exports.__wbindgen_malloc(16, 3);
        } catch (error) {
          if (error instanceof WebAssembly.RuntimeError) {
            poisoned = true;
            stats.traps += 1;
          }
          throw error;
        }
        throw new Error("m9: the injected trap did not trap");
      }
      try {
        return value.apply(this, args);
      } catch (error) {
        if (error instanceof WebAssembly.RuntimeError) {
          poisoned = true;
          stats.traps += 1;
        }
        throw error;
      }
    };
  }
  return { exports: Object.freeze(exports) };
}
Instance.prototype = Real.prototype;
WebAssembly.Instance = Instance;

export class FacadeObject extends production.FacadeObject {
  async fetch(request) {
    if (request.headers.get("x-m9-trap") === "1") armed = true;
    return super.fetch(request);
  }
}

export default {
  async fetch(request, env, ctx) {
    if (new URL(request.url).pathname === "/__m9/stats") {
      const memory = newest?.exports.memory?.buffer.byteLength ?? 0;
      return Response.json({ ...stats, memory_bytes: memory });
    }
    return production.default.fetch(request, env, ctx);
  },
};
