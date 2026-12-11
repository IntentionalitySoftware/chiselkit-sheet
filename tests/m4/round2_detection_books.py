"""Independent authored layouts. Coordinates and write targets never come from the engine."""

from fixtures import letters
from red_detection_books import Book, freight_history


def customer_ledger(b, small):
    s, r, c = b.data, b.r, b.c
    # Repeated customers and distinct tickets are transactions, not statement lines.
    n = 2 if small else b.rng.randint(2500, 2510)
    customers = b.rng.sample(["Orchid Mills", "Mesa Ceramics", "Redwood Tea", "Quarry Glass"], 3)
    headers = ["Bill to", "Ticket number", "Crates", "Extended freight"]
    b.table(r, c, headers, n)
    seq = b.rng.randint(6000, 8000)
    for i in range(1, n+1):
        row = r+i
        b.put(s, row, c, customers[((i-1)//2) % len(customers)])
        b.put(s, row, c+1, seq+i)
        b.put(s, row, c+2, b.rng.randint(2, 77))
        b.put(s, row, c+3, f"={letters(c+2)}{row}*UnitCost", "freight")


def digit_statement(b, small):
    s, r, c = b.data, b.r, b.c
    accounts = ["Cash", "IFRS 16 lease liability"]
    if not small:
        accounts += b.rng.sample(["Equipment", "Receivables", "Inventory", "Land"], 2)
    b.rng.shuffle(accounts)
    b.table(r, c, ["Account", "Opening", "Closing"], len(accounts))
    for i, account in enumerate(accounts, 1):
        b.put(s, r+i, c, account)
        b.put(s, r+i, c+1, b.rng.randint(31, 115))
        b.put(s, r+i, c+2, f"={letters(c+1)}{r+i}*FeeRate", "rollforward")
        b.entry("p", account+" / Opening", s, r+i, c+1)
        b.entry("k", account+" / Closing", s, r+i, c+2)


def sparse_text(b, small):
    s, r, c = b.data, b.r, b.c
    depth = 2 if small else b.rng.randint(4, 9)
    b.table(r, c, ["Requester", "", "Reviewer"], depth)
    names = b.rng.sample(["Noor", "Amira", "Rafael", "Margot", "Sasha"], 4)
    for i in range(1, depth+1):
        # The unheaded middle column is a free-text work site.
        for j, raw in enumerate([names[i % 4], b.rng.choice(["Seaport", "Airport"]),
                                 names[(i+2) % 4]]):
            b.put(s, r+i, c+j, raw)


def year_formula(b, small):
    s, r, c = b.data, b.r, b.c
    depth = 1 if small else b.rng.randint(4, 7)
    b.table(r, c, ["SKU", str(b.rng.randint(2024, 2030)), f"={letters(c+1)}{r}+1"], depth)
    for i in range(1, depth+1):
        for j, raw in enumerate([f"Lot-{143+i}", b.rng.randint(2, 50), b.rng.randint(3, 60)]):
            b.put(s, r+i, c+j, raw)


def ledger_footnote(b, small):
    s, r, c = b.data, b.r, b.c
    depth = 1 if small else b.rng.randint(3, 8)
    b.table(r, c, ["Receipt number", "Pallet count"], depth)
    for i in range(1, depth+1):
        b.put(s, r+i, c, f"RC-{801+i}")
        b.put(s, r+i, c+1, b.rng.randint(2, 91))
    b.note = (s, r+depth+(2 if small else b.rng.randint(3, 9)), c)
    b.put(*b.note, "Note: pallet counts exclude empty containers.")


def panel(b, small, paired=False):
    s, r, c = b.data, b.r, b.c
    rows = [[("Gross billings", "=BaseLoad*FeeRate"), ("Net cash", "=BaseLoad-UnitCost")],
            [("Unit margin", "=FeeRate-UnitCost"), ("Net revenue", "=BaseLoad*FeeRate-UnitCost")]]
    if not small:
        b.rng.shuffle(rows)
    for i, row in enumerate(rows):
        for j, (name, formula) in enumerate(row if paired else row[:1]):
            b.put(s, r+i, c+2*j, name)
            b.put(s, r+i, c+2*j+1, formula)
            b.entry("k", name, s, r+i, c+2*j+1)


FAMILIES = {
    "customer_ledger": customer_ledger, "digit_statement": digit_statement,
    "year_formula": year_formula, "ledger_footnote": ledger_footnote,
    "single_panel": panel, "sparse_text": sparse_text,
    "paired_panel": lambda b, small: panel(b, small, paired=True),
}

# Lack of title/field metadata or an inter-panel delimiter admits another reading.
# These labels describe the AUTHOR'S interpretation, not a wire requirement.
SCOPE = {"sparse_text", "paired_panel"}


def make(seed, family, small):
    b = Book(seed, "round2/"+family)
    FAMILIES[family](b, small)
    if not small and len(b.cells) < 10000:
        freight_history(b)
    assert small or len(b.cells) >= 10000
    b.templates()
    return b
