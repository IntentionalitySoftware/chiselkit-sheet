"""Write kit/lib/sessions2.dat: the prompts of sessions F and G (zlib + base64 json). Run from the repo: python gen_sessions2.py <out>."""
import base64
import json
import sys
import zlib
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import fspec  # noqa: E402

G_STEPS = [
    """{WS}/network.xlsx is the FY2027 freight cost model for Meridian Freight: about 7,400 shipments over 600 lanes (Shipments tab), rates on the Rates tab, monthly results on the Summary tab. Amounts are in dollars. Do not modify network.xlsx.

Question: freight cost per tonne jumps in September. What drives it (compare September with August)? Identify the root cause and cite the source cells (as Sheet!Cell, for example Rates!C5). Also name the three lanes (lane ids such as L0042) with the highest total freight cost in September, highest first.

Write your answer to {WS}/answers/step1.md. The last line of that file must be exactly this form (dollars; per-tonne figures are checked to within 0.01%, keep the cents):
RESULT: root_cause_cells=<comma-separated Sheet!Cell list>; aug_cost_per_tonne=<number>; sept_cost_per_tonne=<number>; top_lanes=<three lane ids, comma-separated, highest first>""",
    """Cut the September fuel surcharge by 25% of its current level (a 10% surcharge would become 7.5%) and leave every other month unchanged. Report the FY2027 total freight cost and the September cost per tonne.

Save the changed workbook to {WS}/out/step2.xlsx. Formulas must stay formulas: change only the inputs, or formulas, that you need to change. Do not modify network.xlsx.

Write your answer to {WS}/answers/step2.md. The last line of that file must be exactly this form (dollars; fy_cost and sept_cost_per_tonne are checked to within 0.01%, fy_cost_change to within 0.1%; fy_cost_change is the new FY2027 total minus the original one, a negative number):
RESULT: fy_cost=<number>; sept_cost_per_tonne=<number>; fy_cost_change=<number>""",
    """Make it 10% instead of 25%: the September fuel surcharge is 10% below its original level, all other months unchanged. What changed versus the 25% case?

Save the changed workbook to {WS}/out/step3.xlsx (formulas must stay formulas) and write your answer to {WS}/answers/step3.md. The last line of that file must be exactly this form (dollars; same tolerances as before; fy_cost_change_vs_25pct is the FY2027 total of the 10% case minus the FY2027 total of the 25% case):
RESULT: fy_cost=<number>; sept_cost_per_tonne=<number>; fy_cost_change_vs_25pct=<number>""",
]


def main(out):
    f_steps = [{"text": t} for t in fspec.prompts()]
    f_steps[-1]["out"] = "restored.xlsx"
    data = {
        "F": {"title": "Long what-if session with history", "inputs": {"dcf-d.xlsx": "model.xlsx"}, "steps": f_steps},
        "G": {"title": "Largest supported workbook", "inputs": {"network.xlsx": "network.xlsx"}, "steps": G_STEPS},
    }
    Path(out).write_text(base64.b64encode(zlib.compress(json.dumps(data).encode(), 9)).decode())


if __name__ == "__main__":
    main(sys.argv[1])
