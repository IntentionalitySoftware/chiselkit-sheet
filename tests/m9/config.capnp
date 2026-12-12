using W = import "/workerd/workerd.capnp";
const config :W.Config = (
  sockets = [(name = "http", address = "127.0.0.1:0", http = (), service = "facade")],
  services = [
    (name = "state", disk = (writable = true)),
    (name = "facade", worker = (
      compatibilityDate = "2026-11-01",
      modules = [
        (name = "trap-entry.mjs", esModule = embed "trap-entry.mjs"),
        (name = "worker.mjs", esModule = embed "worker.mjs"),
        (name = "facade.wasm", wasm = embed "facade.wasm")
      ],
      bindings = [
        (name = "FACADE", durableObjectNamespace = "FacadeObject"),
        (name = "BUNDLE", text = embed "bundle.json"),
        (name = "HOST", text = embed "host.json")
      ],
      durableObjectNamespaces = [(className = "FacadeObject", uniqueKey = "m6-book", enableSql = true)],
      durableObjectStorage = (localDisk = "state")
    ))
  ]
);
