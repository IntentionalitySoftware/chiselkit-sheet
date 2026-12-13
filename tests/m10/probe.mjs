// M10 probe: imports the production main module in a service of its own (no
// bindings, no socket) and reports its exports and the Sheets entrypoint's
// public methods, so the gate can compare them with the generated contract.
import * as production from "./sheets.mjs";
import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";

function methods(cls, stop) {
  const names = new Set();
  for (let proto = cls?.prototype; proto && proto !== stop?.prototype && proto !== Object.prototype;
       proto = Object.getPrototypeOf(proto)) {
    for (const name of Object.getOwnPropertyNames(proto)) {
      if (name === "constructor" || name.startsWith("#")) continue;
      const descriptor = Object.getOwnPropertyDescriptor(proto, name);
      if (typeof descriptor.value === "function" || descriptor.get) names.add(name);
    }
  }
  return [...names].sort();
}

export default {
  async fetch() {
    const { Sheets, WorkbookObject } = production;
    return Response.json({
      exports: Object.keys(production).sort(),
      defaultFetch: typeof production.default?.fetch,
      defaultKeys: production.default && typeof production.default === "object" ? Object.keys(production.default).sort() : null,
      sheetsIsEntrypoint: typeof Sheets === "function" && Sheets.prototype instanceof WorkerEntrypoint,
      workbookIsDurableObject: typeof WorkbookObject === "function" && WorkbookObject.prototype instanceof DurableObject,
      sheetsMethods: methods(Sheets, WorkerEntrypoint),
    });
  },
};
