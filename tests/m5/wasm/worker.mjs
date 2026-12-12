import wasm from "./engine.wasm";
import requests from "./requests";
import responses from "./responses";
import { run } from "./runner.mjs";

export default {
  test() {
    for (let i = 0; i < requests.length; ++i) {
      if (run(wasm, requests[i]) !== responses[i]) {
        throw Error(`workerd byte mismatch at request ${i}`);
      }
    }
  },
};
