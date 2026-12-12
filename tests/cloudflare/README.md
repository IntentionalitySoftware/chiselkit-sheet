# Cloudflare staging harness (hunt 4, staging only)

Deploys the unchanged M6/M7 Worker (`facade/worker/dist`) to `chiselkit-staging-sheet` on workers.dev,
with each bundle as a Text module (a `text` binding over 5.1 kB is refused, code 10054).

1. `python3 bundles.py OUT` writes DCF, freight (M6 seed 73) and a synthetic `big` bundle.
2. `INSPECT_TOKEN_FILE=... python3 deploy.py OUT STAGE host` deploys; `restart` redeploys the same code with
   the RESTART host inputs; `delete-classes` drops every object, then `wrangler delete`.
3. `hunt.py` runs model-sized sessions (`cf.py` caps requests and keeps raw reply bytes);
   `logs.py dump` saves the M7 lines from Workers Logs; `trace.py` joins them by cf-ray, checks the rows
   and runs `everystate conform`; `replay.py` replays the rows over stdio; `sweep.py` retries every key.

`traces/` holds the 14 conforming traces from the 2026-12-12 run. Use `wrangler tail` only for spot checks:
it dropped DO events and attributed log lines to the wrong concurrent request.
