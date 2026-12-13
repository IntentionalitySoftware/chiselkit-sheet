using W = import "/workerd/workerd.capnp";
const config :W.Config = (
  sockets = [(name = "http", address = "127.0.0.1:0", http = (), service = "facade")],
  services = [
    (name = "state", disk = (writable = true)),
    (name = "facade", worker = (
      compatibilityDate = "2026-11-01",
      modules = [
        (name = "deploy-entry.mjs", esModule = embed "deploy-entry.mjs"),
        (name = "worker.mjs", esModule = embed "worker.mjs"),
        (name = "facade.wasm", wasm = embed "facade.wasm"),
        (name = "dcf.bundle.json", text = embed "dcf.bundle.json"),
        (name = "freight.bundle.json", text = embed "freight.bundle.json")
      ],
      bindings = [
        (name = "DCF", durableObjectNamespace = "FacadeDcf"),
        (name = "FREIGHT", durableObjectNamespace = "FacadeFreight"),
        (name = "HOST", text = embed "host.json")
      ],
      durableObjectNamespaces = [
        (className = "FacadeDcf", uniqueKey = "m9-dcf", enableSql = true),
        (className = "FacadeFreight", uniqueKey = "m9-freight", enableSql = true)
      ],
      durableObjectStorage = (localDisk = "state")
    ))
  ]
);
