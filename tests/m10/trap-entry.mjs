// M10 test entry around the unmodified production module (docs/contracts/m10.md §7).
// patch.mjs is evaluated first, so every instance the production Worker makes
// is observed. The Sheets entrypoint is the production class with its
// WORKBOOKS binding wrapped: when an overload is armed, the next N stub calls
// reject with the errors Cloudflare documents for an overloaded or reset
// Durable Object. Control (a second entrypoint, bound only to the test caller)
// arms traps and overloads and reports the counters.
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

export const WorkbookObject = production.WorkbookObject;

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
  stats() {
    return { ...stats, armedTrap: arming.trap, armedOverload: arming.overload };
  }
}

export default production.default;
