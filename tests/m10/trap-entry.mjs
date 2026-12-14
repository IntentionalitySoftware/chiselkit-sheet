// M10 test entry around the unmodified production module (docs/contracts/m10.md §7).
// patch.mjs is evaluated first, so every instance the production Worker makes
// is observed. The Sheets entrypoint is the production class with its
// WORKBOOKS binding wrapped: when an overload is armed, the next N stub calls
// reject with the errors Cloudflare documents for an overloaded or reset
// Durable Object. The WorkbookObject class is the production class with its own
// WORKBOOKS binding wrapped the same way for the tombstone registry: when a
// registry failure is armed, the next markTombstone call either rejects before
// reaching the registry ("refused") or reaches it, commits, and then rejects as
// a lost reply ("lost"), without resetting the calling object (CHIS-94 F1).
// Control (a second entrypoint, bound only to the test caller) arms traps,
// overloads and registry failures and reports the counters.
import { arming, stats } from "./patch.mjs";
import * as production from "./sheets.mjs";
import { WorkerEntrypoint } from "cloudflare:workers";

const FAILURES = [
  () => Object.assign(new Error("Durable Object is overloaded. Too many requests queued."), { overloaded: true, retryable: true }),
  () => Object.assign(new Error("Network connection lost."), { retryable: true }),
  () => Object.assign(new Error("Durable Object reset because its code was updated."), { retryable: true }),
];

function failing() {
  if (arming.overload <= 0) return undefined;
  arming.overload -= 1;
  stats.overloads = (stats.overloads ?? 0) + 1;
  return FAILURES[(stats.overloads - 1) % FAILURES.length]();
}

function stub(real) {
  return new Proxy(real, {
    get(target, name) {
      const value = Reflect.get(target, name);
      if (typeof value !== "function") return value;
      return (...args) => {
        const error = failing();
        if (error) return Promise.reject(error);
        return Reflect.apply(value, target, args);
      };
    },
  });
}

function namespace(real) {
  return new Proxy(real, {
    get(target, name) {
      const value = Reflect.get(target, name);
      if (name === "get" || name === "getByName") return (...args) => stub(Reflect.apply(value, target, args));
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}

function registryNamespace(real) {
  return new Proxy(real, {
    get(target, name) {
      const value = Reflect.get(target, name);
      if (name === "get" || name === "getByName") return (...args) => registryStub(Reflect.apply(value, target, args));
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}

function registryStub(real) {
  return new Proxy(real, {
    get(target, name) {
      const value = Reflect.get(target, name);
      if (name !== "markTombstone" || typeof value !== "function") return value;
      return async (...args) => {
        const mode = arming.registry.shift();
        if (mode === undefined) return Reflect.apply(value, target, args);
        stats.registryFailures = (stats.registryFailures ?? 0) + 1;
        if (mode === "lost") await Reflect.apply(value, target, args);
        throw Object.assign(new Error("Network connection lost."), { retryable: true });
      };
    },
  });
}

export class WorkbookObject extends production.WorkbookObject {
  constructor(ctx, env) {
    super(ctx, { ...env, WORKBOOKS: registryNamespace(env.WORKBOOKS) });
  }
}

export class Sheets extends production.Sheets {
  constructor(ctx, env) {
    super(ctx, { ...env, WORKBOOKS: namespace(env.WORKBOOKS) });
  }
}

export class Control extends WorkerEntrypoint {
  armTrap(skip) {
    arming.trap = skip;
    return true;
  }
  armOverload(count) {
    arming.overload = count;
    return true;
  }
  armRegistry(...modes) {
    arming.registry = modes.filter((mode) => mode === "lost" || mode === "refused");
    return arming.registry.length === modes.length;
  }
  stats() {
    return { ...stats, armedTrap: arming.trap, armedOverload: arming.overload, armedRegistry: [...arming.registry] };
  }
}

export default production.default;
