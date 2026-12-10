import mod from './engine.wasm';
import cases from './cases.mjs';
import { runSuite } from './runner.mjs';
export default {
  async fetch() {
    const out = runSuite(mod, cases);
    const text = Object.keys(out).sort().map(k => `${k}\t${out[k]}`).join('\n') + '\n';
    return new Response(text);
  }
};
