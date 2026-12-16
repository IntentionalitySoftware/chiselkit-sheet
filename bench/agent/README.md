# Agent benchmark kit: Sheet vs file tools

Does an agent finish real spreadsheet work faster, cheaper and more correctly with ChiselKit Sheet than with openpyxl plus
headless LibreOffice? This directory builds everything except the agents: a Sheet command line, fixtures, a step clock, an
answer key and one scorer. Nothing here changes the engine.

## Layout

| Path | What it is |
|---|---|
| `kit/` | Everything an agent under test may see (installs to `~/chiselkit-bench/kit`): the `sheet` CLI over the Sheets worker, the `session` clock, the session prompts, the file-tools recipe. |
| `key/` | Scorer, specs, reference solutions, key builder, validation (installs to `~/chiselkit-key`, outside the bench folder so agents cannot browse it). Never referenced from `kit/`. |
| `fixtures/` | Deterministic generators for the workbooks and the CSV. |
| `replay/` | Engine-only replays: `replay.py` (session E) and `replay2.py` (F and G). |
| `setup-tools.sh` | One-time, user-space: openpyxl venv, portable LibreOffice, workerd. |
| `install.sh` | Copies kit and key into `~/chiselkit-bench` and builds the fixtures. |

## Build and install

```sh
(cd sheets/worker && npm ci && npm run build)      # one cargo build, about 30 s here
bench/agent/setup-tools.sh                          # venv + LibreOffice + workerd under ~/chiselkit-bench/{venv,tools}
bench/agent/install.sh                              # kit/, key/, fixtures
~/chiselkit-bench/venv/bin/python ~/chiselkit-key/build_key.py    # key + Sheet/LibreOffice agreement check
~/chiselkit-bench/venv/bin/python ~/chiselkit-key/validate.py     # item 7: correct and wrong references, both arms
~/chiselkit-bench/venv/bin/python ~/chiselkit-key/replay.py       # session E
~/chiselkit-bench/venv/bin/python ~/chiselkit-key/replay2.py --runs 10  # engine-only numbers for F and G
```

`build_key.py F G` and `validate.py F G` build and check only the later sessions (the A-D keys are left alone).

## Run a session

Start a fresh agent thread with the arm preamble below, naming the session and a unique label. The agent runs
`session start`, works, and calls `session next` after each step; the clock records timestamps and snapshots each step's files
under `~/chiselkit-bench/runs/<label>/`.

Score afterwards (any arm, one scorer):

```sh
~/chiselkit-bench/venv/bin/python ~/chiselkit-key/scorer.py --run ~/chiselkit-bench/runs/<label> [--json]
~/chiselkit-bench/venv/bin/python ~/chiselkit-key/scorer.py --session A --step 2 --xlsx out/step2.xlsx --answer answers/step2.md
```

### Preamble, Sheet arm (replace SESSION and LABEL)

```
You are doing a timed spreadsheet task, in steps. For all spreadsheet work use only the ChiselKit Sheet command-line tool that the
session start command below describes. Do not use Python spreadsheet libraries (openpyxl, pandas, xlsxwriter), LibreOffice or Excel,
and do not unzip or parse .xlsx files yourself. Ordinary shell commands (ls, cat, writing your answer files) are fine.

Start with:
    ~/chiselkit-bench/kit/bin/session start --session SESSION --arm sheet --label LABEL
It prints your workspace, the path of your sheet command (run its help first) and step 1. When a step's files are saved, run the
session next command it names: that submits the step and shows the next one. Work only on the current step. Do not read other
files under ~/chiselkit-bench besides your workspace and the tools the output names.
```

### Preamble, file-tools arm

```
You are doing a timed spreadsheet task, in steps. For all spreadsheet work use only bash, python3 with openpyxl, and headless
LibreOffice (paths and a short recalculation recipe are printed by the session start command below). Do not use the sheet command
or anything under ~/chiselkit-bench/kit/engine. Ordinary shell commands (ls, cat, writing your answer files) are fine.

Start with:
    ~/chiselkit-bench/kit/bin/session start --session SESSION --arm file --label LABEL
It prints your workspace, the tool paths and step 1. When a step's files are saved, run the session next command it names: that
submits the step and shows the next one. Work only on the current step. Do not read other files under ~/chiselkit-bench besides
your workspace and the tools the output names.
```

## Sessions

| Session | Workbook | Formulas | Steps |
|---|---|---|---|
| A | `dcf-a.xlsx` (25 products, 11 tabs) | 1,422 | 1 cause of the 2028 gross-margin decline; 2 raise 2028 raw-material cost 8%, 2029+ unchanged, valuation impact; 3 make it 5%, what changed |
| B | `budget.xlsx` (distributor budget, 7 tabs) | 472, one broken | find and repair the one broken cross-sheet reference whose #REF! reaches the Summary |
| C | `transactions.csv` (5,000 rows) + `summary-template.xlsx` | 26 in the template (+144 the agent writes) | load the CSV, build a category by month SUMIFS summary |
| D | `dcf-d.xlsx` (270 products) | 13,182 | same three steps as A |
| E | A and D, no agent | | `replay/replay.py` |
| F | `dcf-d.xlsx` (the 270-product DCF) | 13,182 | 20 cumulative what-ifs on typed-in inputs, each reporting the valuation; then 5 history steps: valuation as it stood after step 9, list every changed input (`CHANGED: Sheet!Cell \| original \| current` lines), which step moved EV most, valuation without step 7's change, restore the state after step 12 to `out/restored.xlsx`. Neither arm is told how to keep history |
| G | `network.xlsx` (Meridian Freight FY2027, 7,400 shipments, 600 lanes, 5 tabs) | 23,464 (94,360 populated cells) | 1 why cost per tonne jumps in September, top 3 lanes; 2 cut the September fuel surcharge by 25%; 3 make it 10% instead. Sized just under Sheet's documented limits |

Sheet's limits (`docs/contracts/m12.md` section 7, `sheets/worker/src/contract.ts`): 100,000 populated cells, 25,000 formula cells, 50 sheets, 4,194,304 import bytes (33,554,432 expanded), 500 edits per apply, 10,000 cells per read. F is answer-checked per step plus the saved `restored.xlsx`; G steps 2 and 3 are outcome-checked like A/D (any route passes if every value matches the key and no original formula became a typed-in number). Every constraint the scorer enforces is stated in the prompt (answer tolerances, the CHANGED line format, the `restored.xlsx` name, "do not change the current state").

Sheet and LibreOffice agree to 1e-14 relative on every key cell; the scorer's tolerance is 1e-6 relative. Scoring is strict where the prompt says "do not change any other cell" (B, C) and outcome-based where it states results only (A and D, steps 2 and 3: any edit route passes if the values downstream match, no formula became a typed-in number and no errors remain; the route-dependent index and inflation cells `Assumptions!E5:J6` are exempt). The key may live anywhere (the scorer finds its own directory): `python <keydir>/scorer.py --run ...`.

## What the Sheet arm runs on

`kit/lib/sheet.mjs` is a thin Node wrapper over the existing public contract: it launches the repository's own
`sheets/worker` (M12 engine, `sheets.mjs` + `engine.wasm`) in local workerd through a 50-line bridge Worker
(`kit/lib/caller.mjs`, modeled on `tests/m10/caller.mjs`) and keeps one workerd per run, so the loaded workbook persists between
calls. It adds no engine behavior; it formats the engine's answers (hex doubles become decimals) and keeps a call log.
The repository had no agent-usable local entry point for xlsx: the README CLI and `engine-facade-cli` serve only closed,
generated tool bundles (no xlsx import, no grid read), `diff-harness` takes a JSON book, and the Sheets worker is only run by
the gate scripts' Python harnesses.
