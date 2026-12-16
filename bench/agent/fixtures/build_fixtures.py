"""Build every fixture into <bench>/key/fixtures: generate with openpyxl, then let LibreOffice save each workbook so it carries
calculated values like a workbook that came out of a spreadsheet program. Deterministic for fixed seeds.
Run with the bench venv python: python build_fixtures.py [network]   (network builds only the session G workbook)"""
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "key")]
import benchlib as B  # noqa: E402
import gen_dcf  # noqa: E402
import gen_freight  # noqa: E402
import gen_repair  # noqa: E402
import gen_transactions  # noqa: E402

SEED_A, SEED_D = 20261216, 20261217


def settle(raw, final):
    """LibreOffice round trip: raw (formulas only) -> final (formulas plus cached values)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = B.lo_convert(raw, tmp)
        shutil.copy(out, final)


def main(only=None):
    dest = B.KEY / "fixtures"
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if only in (None, "network"):
            gen_freight.build(tmp / "network.xlsx")
            settle(tmp / "network.xlsx", dest / "network.xlsx")
        if only is None:
            gen_dcf.build(tmp / "dcf-a.xlsx", 25, SEED_A)
            gen_dcf.build(tmp / "dcf-d.xlsx", 270, SEED_D)
            gen_repair.build(tmp / "budget.xlsx", broken=True)
            gen_repair.build(tmp / "budget-repaired.xlsx", broken=False)
            gen_transactions.build_csv(tmp / "transactions.csv")
            gen_transactions.build_template(tmp / "summary-template.xlsx")
            for name in ("dcf-a", "dcf-d", "budget", "budget-repaired", "summary-template"):
                settle(tmp / (name + ".xlsx"), dest / (name + ".xlsx"))
            shutil.copy(tmp / "transactions.csv", dest / "transactions.csv")
    for p in sorted(dest.iterdir()):
        print(p.name, p.stat().st_size)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
