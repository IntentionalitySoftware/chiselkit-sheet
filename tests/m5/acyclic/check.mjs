const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const addr = c => `${c.sheet_id},${c.row},${c.col}`;

function cells(result, authored) {
  const values = new Map();
  for (const cell of result.cells) {
    const key = addr(cell);
    if (values.has(key)) throw Error(`duplicate cell ${key}`);
    if (!Array.isArray(cell.value)) throw Error(`missing tagged value at ${key}`);
    values.set(key, cell.value);
  }
  for (const [key, v] of values) {
    if (equal(v, ["blank"]) && !authored.has(key)) values.delete(key);
  }
  return values;
}

export function check(cases, oracle, candidate, wasm) {
  let count = 0;
  for (const [i, { name, request }] of cases.entries()) {
    const authored = new Set();
    for (const batch of request.batches) {
      for (const op of batch.ops.filter(op => op.op === "set")) {
        if (op.input === "") authored.delete(addr(op));
        else authored.add(addr(op));
      }
    }
    const ref = oracle(request, i);
    const expected = cells(ref, authored);
    if (name === "controls/1") {
      // Native libm and wasm differ by one ULP here on Linux. Upstream on
      // the current host is authoritative, never a snapshot from its peer.
      const xirr = expected.get("1,2,1");
      if (xirr?.[0] !== "number") throw Error("upstream XIRR was not numeric");
      const controls = [["number", "3fd3333333333334"], wasm ? ["number", "3fc39ca6daf49579"] : xirr,
        ["error", "#CIRC!"], ["number", "4031000000000000"], ["text", "αβ"], ["boolean", true]];
      for (const [j, v] of controls.entries()) {
        if (!equal(expected.get(`1,${j+1},1`), v)) throw Error(`upstream control A${j+1}: expected ${v}`);
      }
    } else if (name.startsWith("amortization") && !equal(expected.get("1,1,6"), ["boolean", true])) {
      throw Error(`${name}: upstream loan did not amortize`);
    } else if (name.startsWith("dag-") && (expected.size !== 141 ||
               [...expected.values()].some(v => v[0] !== "number"))) {
      throw Error(`${name}: invalid upstream numeric DAG`);
    }
    count += expected.size;
    if (candidate === null) continue;
    const got = candidate(request, i);
    if (got.diffs.length !== request.batches.length ||
        !got.diffs.every((d, j) => d.Ok?.tx_id === j + 1)) throw Error(`${name}: rejected valid batch`);
    if (!equal(got.sheets, ref.sheets)) throw Error(`${name}: sheets ${JSON.stringify(got.sheets)}`);
    const actual = cells(got, authored);
    for (const key of new Set([...expected.keys(), ...actual.keys()])) {
      if (!equal(actual.get(key), expected.get(key))) {
        throw Error(`${name} ${key}: got ${JSON.stringify(actual.get(key))}, expected ${JSON.stringify(expected.get(key))}`);
      }
    }
  }
  return count;
}
