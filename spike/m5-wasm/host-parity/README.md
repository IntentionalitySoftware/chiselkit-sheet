# M5 spike: host parity harness (evidence, not a gate)

Build (from repo root):

    cargo build -p engine-wasm --target wasm32-unknown-unknown --profile wasm
    wasm-opt -Oz --enable-bulk-memory --enable-sign-ext --enable-nontrapping-float-to-int \
      --enable-mutable-globals target/wasm32-unknown-unknown/wasm/engine_wasm.wasm -o engine.wasm

Run (in a scratch dir; gen_suite.py writes ./suite):

    python3 gen_suite.py
    node run-node.mjs engine.wasm suite out-node.txt     # prints imports, exports, sha256
    bun  run-node.mjs engine.wasm suite out-bun.txt
    cp engine.wasm runner.mjs worker/ && python3 bundle_cases.py suite worker/cases.mjs
    (cd worker && npx workerd serve config.capnp --experimental) &  curl -s 127.0.0.1:8789/ > out-workerd.txt
    cargo run --release -p engine-wasm --example native -- suite/<case>.json   # native control
    python3 cmp.py out-node.txt out-bun.txt out-workerd.txt out-native.txt

See handoffs/sheet/spikes/m5-wasm.md in the Captain's drive for results.
