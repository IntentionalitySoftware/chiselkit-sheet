// M12 instance hook: tests/m10/patch.mjs (the M10 recycling hook, the same behaviour) plus the
// engine's linear memory, read after every export call (docs/contracts/m12.md §6.3):
// stats.memoryPeak is the largest byteLength any exported WebAssembly.Memory of any instance
// reached, stats.memoryNow the latest. Staged as patch.mjs, imported by tests/m10/trap-entry.mjs.
// Every WebAssembly instance the Worker creates (new WebAssembly.Instance or
// WebAssembly.instantiate) is wrapped: its exported functions are counted, and
// once a call has thrown a WebAssembly.RuntimeError the instance is poisoned,
// so any later call is counted as poisoned and fails. When armed, the Nth next
// export call (skip = N) throws a WebAssembly.RuntimeError instead of running
// and poisons its instance: the same observable state as a Rust abort.
// Nothing here changes how the Worker serves requests when not armed.
export const stats = { instances: 0, traps: 0, injected: 0, poisonedCalls: 0, calls: 0, memoryPeak: 0, memoryNow: 0 };

function measure(memories) {
  for (const memory of memories) {
    const size = memory.buffer.byteLength;
    stats.memoryNow = size;
    if (size > stats.memoryPeak) stats.memoryPeak = size;
  }
}
export const arming = { trap: -1, overload: 0, registry: [] };

const RealInstance = WebAssembly.Instance;
const realInstantiate = WebAssembly.instantiate;

function wrap(real) {
  stats.instances += 1;
  // One fixed line per instance, so the M12 log scan (tests/m12/ops.py) knows the Worker's console reaches the log.
  console.log(`m12-hook: instance ${stats.instances}`);
  let poisoned = false;
  const exports = {};
  const memories = Object.values(real.exports).filter((value) => value instanceof WebAssembly.Memory);
  measure(memories);
  for (const [name, value] of Object.entries(real.exports)) {
    if (typeof value !== "function") {
      exports[name] = value;
      continue;
    }
    exports[name] = function (...args) {
      if (poisoned) {
        stats.poisonedCalls += 1;
        throw new WebAssembly.RuntimeError("m10: instance called again after a trap");
      }
      stats.calls += 1;
      if (arming.trap === 0) {
        arming.trap = -1;
        stats.injected += 1;
        stats.traps += 1;
        poisoned = true;
        throw new WebAssembly.RuntimeError("unreachable (m10 injected trap)");
      }
      if (arming.trap > 0) arming.trap -= 1;
      try {
        return Reflect.apply(value, this, args);
      } catch (error) {
        if (error instanceof WebAssembly.RuntimeError) {
          poisoned = true;
          stats.traps += 1;
        }
        throw error;
      } finally {
        measure(memories);
      }
    };
  }
  return Object.freeze(exports);
}

function Instance(module, imports) {
  const real = new RealInstance(module, imports);
  const exports = wrap(real);
  return Object.create(RealInstance.prototype, { exports: { value: exports, enumerable: true } });
}
Instance.prototype = RealInstance.prototype;
WebAssembly.Instance = Instance;
WebAssembly.instantiate = async function (source, imports) {
  const result = await realInstantiate.call(WebAssembly, source, imports);
  if (result instanceof RealInstance) {
    return Object.create(RealInstance.prototype, { exports: { value: wrap(result), enumerable: true } });
  }
  return { module: result.module, instance: Object.create(RealInstance.prototype, { exports: { value: wrap(result.instance), enumerable: true } }) };
};
