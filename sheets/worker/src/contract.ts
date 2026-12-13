// The one source of dist/contract.json and dist/contract.ts (build.mjs) and
// of the Worker's limits, method table and error codes. Plain data only.

export const LIMITS = {
  maxRequestBytes: 1048576,
  maxEdits: 500,
  maxReadCells: 10000,
  maxCellText: 32767,
  maxDeltaBytes: 4194304,
  maxResultBytes: 10485760,
  maxFormulaNesting: 64,
  contextMaxAgeMs: 30000,
  contextMaxFutureMs: 5000,
  maxRequestId: 9007199254740991,
  maxStoredValueBytes: 8000000,
  snapshotEvery: 64,
} as const;

export const ERRORS = {
  InvalidContext: [false, "bad context shape or version, stale or future issuedAt (details.reason)"],
  TenantMismatch: [false, "organization or canvas differs from the workbook's pin"],
  RoleForbidden: [false, "a viewer called a write method"],
  WorkbookNotFound: [false, "the workbook was never created"],
  Deleted: [false, "the workbook was destroyed (tombstone)"],
  WorkbookExists: [false, "the workbook was already created by a different request"],
  InvalidRequest: [false, "bad input shape, field or requestId"],
  RequestTooLarge: [false, "input over maxRequestBytes"],
  RequestMismatch: [false, "requestId reused with different edits"],
  InvalidXlsx: [false, "the XLSX file cannot be imported"],
  InvalidCsv: [false, "the CSV file cannot be imported"],
  ExportFailed: [false, "the workbook cannot be exported"],
  MissingSheet: [false, "unknown tab"],
  InvalidReference: [false, "malformed or out-of-bounds reference"],
  MissingName: [false, "absent name"],
  AmbiguousName: [false, "name defined in several scopes"],
  NonRangeName: [false, "computed or non-fixed name"],
  NotSingleCell: [false, "write target is not exactly one cell"],
  InvalidEdit: [false, "other engine validation failure"],
  BatchLimitExceeded: [false, "over maxEdits edits"],
  ReadLimitExceeded: [false, "area over limit"],
  CellTooLong: [false, "text over maxCellText characters"],
  DeltaTooLarge: [false, "delta over maxDeltaBytes"],
  FormulaNestingExceeded: [false, "formula nesting over maxFormulaNesting"],
  ResultTooLarge: [false, "value over maxResultBytes"],
  EngineMismatch: [true, "this engine cannot reproduce the recorded digest"],
  MigrationFailed: [true, "migration could not complete"],
  EngineUnavailable: [true, "trap, overload, unreachable object or unexpected exception"],
} as const;

const BASE = ["InvalidContext", "TenantMismatch", "InvalidRequest", "EngineUnavailable"];
const COMMON = [...BASE, "Deleted", "EngineMismatch", "MigrationFailed"];
const REF = ["MissingSheet", "InvalidReference", "MissingName", "AmbiguousName", "NonRangeName"];

const ctx = (name: string) => ({ $ref: "#/$defs/" + name });
const str = { type: "string" };
const decimal = { type: "string", pattern: "^(0|[1-9][0-9]*)$" };
const int = { type: "integer" };
const obj = (properties: Record<string, unknown>, required = Object.keys(properties)) =>
  ({ type: "object", properties, required, additionalProperties: false });
const text = { type: "string", minLength: 1, maxLength: 256, pattern: "^[^\\u0000-\\u001f\\u007f]*$" };

export const DEFS = {
  SheetContext: obj({
    version: { const: 1 },
    issuedAt: { type: "integer" },
    organization: text,
    canvas: text,
    workbook: { type: "string", pattern: "^wb_[0-9a-f]{32}$" },
    actor: ctx("Actor"),
    role: { enum: ["viewer", "participant", "editor", "manager", "system"] },
  }),
  Actor: obj({
    kind: { enum: ["person", "agent", "grant", "visitor", "system"] },
    id: text,
    label: text,
  }),
  CellValue: {
    oneOf: [
      { type: "array", prefixItems: [{ const: "blank" }], minItems: 1, maxItems: 1 },
      { type: "array", prefixItems: [{ const: "boolean" }, { type: "boolean" }], minItems: 2, maxItems: 2 },
      { type: "array", prefixItems: [{ const: "text" }, str], minItems: 2, maxItems: 2 },
      { type: "array", prefixItems: [{ const: "error" }, str], minItems: 2, maxItems: 2 },
      { type: "array", prefixItems: [{ const: "number" }, { type: "string", pattern: "^[0-9a-f]{16}$" }], minItems: 2, maxItems: 2 },
    ],
  },
  CellChange: obj({
    sheet_id: int,
    row: int,
    col: int,
    before: ctx("CellValue"),
    after: ctx("CellValue"),
    formula_hash: { type: ["string", "null"] },
  }),
  MutationDiff: obj({
    tx_id: decimal,
    changed_inputs: { type: "array", items: ctx("CellChange") },
    recomputed_dependents: { type: "array", items: ctx("CellChange") },
  }),
  Edit: obj({ ref: str, input: str }),
  Provenance: {
    anyOf: [
      { type: "null" },
      obj({ tx: decimal, clock_ms: { type: "string", pattern: "^(0|-?[1-9][0-9]*)$" }, actor: ctx("Actor") }),
    ],
  },
};

const loaded = obj({ tx: { const: "0" }, engine: str });
const limit = { type: "integer", minimum: 1, maximum: LIMITS.maxReadCells };

export const METHODS = {
  create: { write: true, input: obj({}), output: loaded, errors: [...COMMON, "RoleForbidden", "WorkbookExists", "RequestTooLarge"] },
  open: {
    write: true,
    input: obj({ format: { enum: ["xlsx", "csv"] }, bytes: { type: "bytes" } }),
    output: loaded,
    errors: [...COMMON, "RoleForbidden", "WorkbookExists", "InvalidXlsx", "InvalidCsv", "CellTooLong", "FormulaNestingExceeded"],
  },
  inspect: {
    write: false,
    input: obj({}),
    output: obj({
      tx: decimal,
      sheets: { type: "array", items: { type: "array", prefixItems: [int, str], minItems: 2, maxItems: 2 } },
      names: {
        type: "array",
        items: obj({ name: str, scope: { type: ["integer", "null"] }, definition: str, hidden: { type: "boolean" } }),
      },
    }),
    errors: [...COMMON, "WorkbookNotFound", "RequestTooLarge", "ResultTooLarge"],
  },
  resolve: {
    write: false,
    input: obj({ ref: str }),
    output: obj({ sheet_id: int, top: int, left: int, bottom: int, right: int, canonical: str }),
    errors: [...COMMON, "WorkbookNotFound", "RequestTooLarge", ...REF],
  },
  read: {
    write: false,
    input: obj({ ref: str, limit, formulas: { type: "boolean" } }, ["ref"]),
    output: obj({
      tx: decimal,
      rows: int,
      cols: int,
      values: { type: "array", items: { type: "array", items: ctx("CellValue") } },
      formulas: { type: "array", items: { type: "array", items: { type: ["string", "null"] } } },
    }, ["tx", "rows", "cols", "values"]),
    errors: [...COMMON, "WorkbookNotFound", "RequestTooLarge", "ReadLimitExceeded", "ResultTooLarge", ...REF],
  },
  apply: {
    write: true,
    input: obj({
      requestId: { type: "integer", minimum: 1, maximum: LIMITS.maxRequestId },
      edits: { type: "array", items: ctx("Edit") },
    }),
    output: obj({ tx: decimal, diff: ctx("MutationDiff") }),
    errors: [...COMMON, "RoleForbidden", "WorkbookNotFound", "RequestTooLarge", "RequestMismatch", "NotSingleCell", "InvalidEdit",
      "BatchLimitExceeded", "CellTooLong", "DeltaTooLarge", "FormulaNestingExceeded", "ResultTooLarge", ...REF],
  },
  destroy: {
    write: true,
    input: obj({}),
    output: obj({ destroyed: { const: true } }),
    errors: [...BASE, "RoleForbidden", "RequestTooLarge"],
  },
  export: {
    write: false,
    input: obj({}),
    output: obj({ tx: decimal, bytes: { type: "bytes" } }),
    errors: [...COMMON, "WorkbookNotFound", "RequestTooLarge", "ExportFailed", "ResultTooLarge"],
  },
  lastEdited: {
    write: false,
    input: obj({ ref: str, limit }, ["ref"]),
    output: obj({
      tx: decimal,
      rows: int,
      cols: int,
      cells: { type: "array", items: { type: "array", items: ctx("Provenance") } },
    }),
    errors: [...COMMON, "WorkbookNotFound", "RequestTooLarge", "ReadLimitExceeded", "ResultTooLarge", ...REF],
  },
};
