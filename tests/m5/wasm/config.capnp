using Workerd = import "/workerd/workerd.capnp";
const config :Workerd.Config = (
  services = [(name = "parity", worker = (
    compatibilityDate = "2026-11-01",
    modules = [
      (name = "worker.mjs", esModule = embed "worker.mjs"),
      (name = "runner.mjs", esModule = embed "runner.mjs"),
      (name = "requests", json = embed "requests.json"),
      (name = "responses", json = embed "responses.json"),
      (name = "engine.wasm", wasm = embed "engine.wasm"),
    ]
  ))]
);
