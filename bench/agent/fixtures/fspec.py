"""Session F: a long what-if session on the 13k-formula DCF, with history questions. Shared by the key side and by the generator
of the agent-visible prompts (gen_sessions2.py); the edits themselves are key-side only.

Steps 1-20 are what-ifs that accumulate on the current state; each is an edit of typed-in inputs only. Steps 21-25 ask about the
history of that work. Relative edits (mul, add) are applied to the value the cell holds at that moment.
"""

RESULT = "RESULT: enterprise_value=<number>; equity_value=<number>; equity_per_share=<number>"

YEARS = "DEFGHIJ"  # 2027 .. 2033


def row(sheet_row, cols):
    return {"%s%d" % (c, sheet_row): None for c in cols}


def span(r, first, last):
    return ["Assumptions!%s%d" % (c, r) for c in YEARS[YEARS.index(first):YEARS.index(last) + 1]]


def setall(cells, v):
    return [{"cell": c, "set": v} for c in cells]


WHATIFS = [
    ("Raise the WACC from 9.5% to 10.0%.", [{"cell": "Assumptions!C21", "set": 0.10}]),
    ("Lower the terminal growth rate from 2.5% to 2.0%.", [{"cell": "Assumptions!C22", "set": 0.02}]),
    ("Raise the tax rate from 25% to 27%.", [{"cell": "Assumptions!C20", "set": 0.27}]),
    ("Set SG&A to 13.5% of revenue in every forecast year, 2027 to 2033.", setall(span(13, "D", "J"), 0.135)),
    ("Set price growth to 3.0% a year for 2029 to 2033.", setall(span(11, "F", "J"), 0.03)),
    ("Reduce net debt by 50,000 ($ thousands).", [{"cell": "Assumptions!C23", "add": -50000}]),
    ("Raise the 2029 raw-material inflation from 2.0% to 4.0%.", [{"cell": "Assumptions!F6", "set": 0.04}]),
    ("Raise capital expenditure to 5.5% of revenue in 2027 and 2028.", setall(span(16, "D", "E"), 0.055)),
    ("Supply squeeze scenario: in 2028 raise raw-material inflation from 16% to 20%, raise freight inflation from 3% to 6%, and cut the "
     "volume growth adjustment from +0.5% to -1.0%.",
     [{"cell": "Assumptions!E6", "set": 0.20}, {"cell": "Assumptions!E10", "set": 0.06}, {"cell": "Assumptions!E12", "set": -0.01}]),
    ("Raise the diluted share count from 432,000 to 450,000 (thousands).", [{"cell": "Assumptions!C24", "set": 450000}]),
    ("Reduce product P012's 2026 base units by 20%.", [{"cell": "Products!D16", "mul": 0.8}]),
    ("Set the volume growth of products P040 to P044 to 0%.", setall(["Products!I%d" % r for r in range(44, 49)], 0.0)),
    ("Set depreciation and amortization to 4.5% of revenue in every forecast year, 2027 to 2033.", setall(span(15, "D", "J"), 0.045)),
    ("Set net working capital to 11% of revenue for 2029 to 2033.", setall(span(17, "F", "J"), 0.11)),
    ("Raise labor inflation to 4.5% a year for 2027 to 2029.", setall(span(8, "D", "F"), 0.045)),
    ("Raise the terminal growth rate from 2.0% to 2.25%.", [{"cell": "Assumptions!C22", "set": 0.0225}]),
    ("Lower the WACC from 10.0% to 9.75%.", [{"cell": "Assumptions!C21", "set": 0.0975}]),
    ("Raise R&D to 3.5% of revenue for 2028 to 2030.", setall(span(14, "E", "G"), 0.035)),
    ("Raise product P100's 2026 price by 5%.", [{"cell": "Products!E104", "mul": 1.05}]),
    ("Downside case: set the volume growth adjustment to -0.5% a year for 2029 to 2033, SG&A to 14.5% of revenue in 2030, and raw-material "
     "inflation to 3.5% in 2030.",
     setall(span(12, "F", "J"), -0.005) + [{"cell": "Assumptions!G13", "set": 0.145}, {"cell": "Assumptions!G6", "set": 0.035}]),
]

N_WHATIF = len(WHATIFS)
BACK_TO = 9          # step 21: valuation as it stood after this step
WITHOUT = 7          # step 24: valuation had this step's change never been made
RESTORE = 12         # step 25: restore the workbook to the state after this step

HISTORY = [
    "Report the valuation as it stood right after step %d (before step %d). Do not change the current state of the model." % (BACK_TO, BACK_TO + 1),
    "List every input cell that now differs from the original model, with its original value and its current value. Put one line per cell "
    "in your answer file, above the RESULT line, in exactly this form:\nCHANGED: Sheet!Cell | original value | current value\n"
    "(typed-in input cells only; a cell changed more than once appears once, with its current value). Do not change the current state of the model.",
    "Which of the %d what-if steps (steps 1 to %d) moved the enterprise value the most, measured as the largest absolute change in enterprise "
    "value compared with the state before that step? Report the step number and the signed change. Do not change the current state of the model."
    % (N_WHATIF, N_WHATIF),
    "What would the valuation be if the change in step %d had never been made but every other change so far were kept? Do not leave the model "
    "in that state: the current state must stay as it is after step %d." % (WITHOUT, N_WHATIF),
    "Restore the workbook to the state it was in right after step %d, with every later change removed, and save it to {WS}/out/restored.xlsx "
    "(formulas must stay formulas). Report the valuation of the restored workbook." % RESTORE,
]
HISTORY_RESULTS = [
    RESULT,
    "RESULT: changed_inputs=<count of CHANGED lines>",
    "RESULT: step=<step number>; ev_change=<signed number in $ thousands>",
    RESULT,
    RESULT,
]
VAL_NOTE = ("valuation numbers in $ thousands, equity_per_share in dollars; the values are checked to within 0.01%, equity_per_share to the cent")
HISTORY_NOTES = [
    VAL_NOTE,
    "the number of CHANGED lines above it; the original and current values in those lines must be the cells' exact values, not rounded",
    "step is the step number, ev_change is in $ thousands and is checked to within 0.1%",
    VAL_NOTE,
    VAL_NOTE,
]
N_STEPS = N_WHATIF + len(HISTORY)


def prompts():
    intro = ("{WS}/model.xlsx is a discounted-cash-flow model for Halden Industrial Components. Amounts are in $ thousands. This is a long "
             "session of what-if changes: each change is made on top of the state left by the earlier ones, so changes accumulate. Make every "
             "change by editing input cells (cells that hold typed numbers) only; never overwrite a formula. Do not modify model.xlsx itself. "
             "After each change, report the resulting valuation.\n\n")
    out = []
    for i, (text, _) in enumerate(WHATIFS, start=1):
        body = (intro if i == 1 else "") + text + (" Report the resulting valuation.")
        body += ("\n\nWrite your answer to {WS}/answers/step%d.md. The last line of that file must be exactly this form (enterprise_value and "
                 "equity_value in $ thousands, equity_per_share in dollars; the values are checked to within 0.01%%, equity_per_share to the "
                 "cent):\n%s" % (i, RESULT))
        out.append(body)
    for j, text in enumerate(HISTORY):
        i = N_WHATIF + 1 + j
        body = text + ("\n\nWrite your answer to {WS}/answers/step%d.md. The last line of that file must be exactly this form (%s):\n%s"
                       % (i, HISTORY_NOTES[j], HISTORY_RESULTS[j]))
        out.append(body)
    return out
