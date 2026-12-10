"""Validate the gate's own answer keys independently of the candidate."""

import json
import sys
import unittest
from itertools import islice

from fixtures import LOCKED, cases

sys.path.insert(0, str(LOCKED.parent / "m3"))
from integrity import _template
from lineage import coordinates, parse


class FixtureTests(unittest.TestCase):
    def test_locked_and_seeded_models(self):
        for case_id, book, labels in cases(540178):
            with self.subTest(case_id=case_id):
                slug = case_id.removesuffix("-v1")
                locked = json.loads((LOCKED / (slug + ".json")).read_bytes())
                original_order = [name for _, name in locked["sheets"]]
                names = {name: s for s, name in book["sheets"]}
                cells = {tuple(addr): v for *addr, v in book["cells"]}
                self.assertEqual(book["sheets"][0], [1, "Sheet1"])
                self.assertEqual(len(names), len(set(names.values())))
                if case_id == slug:
                    self.assertEqual(book, locked)
                    role_ids = [s for s, _ in locked["sheets"]]
                else:
                    self.assertNotEqual(len(book["cells"]), len(locked["cells"]))
                    for old in original_order[1:]:
                        self.assertTrue(all(old not in new for new in names))
                    for _, r, c, raw in locked["cells"]:
                        if r == 1 and c == 1:
                            self.assertNotIn(raw, cells.values())
                    old_summary = {raw for s, r, c, raw in locked["cells"] if s == 1 and 3 <= r <= 6 and c == 1}
                    self.assertTrue(old_summary.isdisjoint(label for label, *_ in labels["kpis"]))
                    old_inputs = {k for k, _ in locked["names"]} - {"DeskQuote", "CaseIndex"}
                    self.assertTrue(all(old not in k for k, _ in book["names"] for old in old_inputs))
                    defined = dict(book["names"])
                    _, drivers_tab, quote_addr = parse("=" + defined["DeskQuote"])
                    driver = names[drivers_tab]
                    _, matrix_tab, _ = parse("=" + cells[driver, *coordinates(quote_addr)])
                    matrix = names[matrix_tab]
                    ledger = names[parse("=" + defined["ExposureBand"])[2][1]]
                    role_ids = [1, driver, ledger, matrix]
                    other = set(names.values()) - set(role_ids)
                    role_ids.extend(sorted(other, key=lambda s: len({c for sid, r, c in cells if sid == s})))
                    self.assertNotEqual([s for s, _ in book["sheets"]], role_ids)
                    self.assertTrue(all(s > len(names) for s in names.values() if s != 1))
                    trial = next(f for s, *_, f in labels["templates"] if s == matrix)
                    self.assertEqual(parse(trial)[:2], ("bin", "*"))
                    self.assertTrue(0.95 < parse(trial)[3][2] < 1)
                    old_head = {v for s, r, c, v in locked["cells"] if s == 3 and r == 3}
                    new_head = next(t[-1] for t in labels["tables"] if t[0] == ledger)
                    self.assertGreaterEqual(len(old_head.difference(new_head)), 3)
                self.assertEqual(len(cells), len(book["cells"]))
                self.assertGreaterEqual(len(cells), 10_000)
                self.assertTrue(all(cells[tuple(a)].startswith("=") for a in book["targets"]))
                self.assertEqual(set(labels), {"inputs", "kpis", "tables", "templates", "triple"})
                tables = {t[0]: t for t in labels["tables"]}
                self.assertEqual(set(tables), set(role_ids[1:4] + role_ids[5:]))
                self.assertEqual(len(tables), len(labels["tables"]))
                for s, hr, c0, bottom, headers in labels["tables"]:
                    addrs = [(r, c) for sheet, r, c in cells if s == sheet]
                    self.assertEqual([min(c for _, c in addrs), max(c for _, c in addrs)],
                                     [c0, c0 + len(headers) - 1])
                    self.assertEqual(max(r for r, _ in addrs), bottom)
                    self.assertEqual(headers, [cells[s, hr, c] for c in range(c0, c0 + len(headers))])
                    self.assertGreater(bottom, hr)
                    if case_id != slug:
                        self.assertGreater(c0, 1)
                        self.assertGreater(hr, 3)

                expected_inputs = []
                range_names = []
                for name, raw in book["names"]:
                    expr = parse("=" + raw)
                    if expr[0] == "ref":
                        _, tab, token = expr
                        r, c = coordinates(token)
                        addr = (names[tab], r, c)
                        self.assertEqual(cells[addr[0], r, c - 1], name)
                        expected_inputs.append([name, *addr])
                        if name == "DeskQuote":
                            _, quote_sheet, quote_ref = parse("=" + cells[addr])
                            qr, qc = coordinates(quote_ref)
                            self.assertEqual(names[quote_sheet], role_ids[3])
                            self.assertTrue(cells[names[quote_sheet], qr, qc].startswith("="))
                    else:
                        self.assertEqual(expr[:2], ("bin", ":"))
                        range_names.append(name)
                        (_, tab, start), (_, _, stop) = expr[2:]
                        s, top, left, bottom, _ = tables[role_ids[2]]
                        self.assertEqual(names[tab], s)
                        if name == "ExposureBand":
                            self.assertEqual(coordinates(start), (top + 1, left + 1))
                            self.assertEqual(coordinates(stop), (bottom, left + 1))
                        else:
                            self.assertEqual(name, "InputWindow")
                            self.assertEqual(coordinates(start), (top + 3, left + 1))
                            self.assertEqual(coordinates(stop), (top + 4, left + 2))
                            for r in (top + 3, top + 4):
                                for c in (left + 1, left + 2):
                                    self.assertFalse(cells[s, r, c].startswith("="))
                self.assertCountEqual(range_names, [] if case_id == slug else ["ExposureBand", "InputWindow"])
                expected_kpis = []
                for s in [role_ids[0], *role_ids[4:]]:
                    start = min(c for sid, _, c in cells if sid == s)
                    for (sid, r, c), raw in cells.items():
                        if sid != s or c == start:
                            continue
                        if s in tables:
                            _, hr, _, _, headers = tables[s]
                            if r <= hr:
                                continue
                            label = f"{cells[s, r, start]} / {headers[c - start]}"
                        else:
                            label = cells[s, r, start]
                        dest = expected_kpis if raw.startswith("=") else expected_inputs
                        dest.append([label, s, r, c])
                self.assertCountEqual(labels["kpis"], expected_kpis)
                self.assertCountEqual(labels["inputs"], expected_inputs)
                for rows in (expected_inputs, expected_kpis):
                    self.assertEqual(len(rows), len({label for label, *_ in rows}))
                triple = {tuple(a): v for *a, v in labels["triple"]}
                self.assertEqual(len(labels["triple"]), 3)
                self.assertEqual(len(triple), 3)
                self.assertTrue(set(triple) <= {tuple(a) for _, *a in expected_inputs})
                self.assertTrue(all(v != cells[a] and isinstance(v, str) for a, v in triple.items()))
                self.assert_template_partition(cells, labels["templates"])

    def assert_template_partition(self, cells, templates):
        forms = {a: _template(f, a) for a, f in cells.items() if f.startswith("=")}
        claimed = {}
        for i, (s, r, c, rr, cc, first) in enumerate(templates):
            self.assertTrue(r <= rr and c <= cc and (r, c) != (rr, cc))
            self.assertEqual(cells[s, r, c], first)
            for row in range(r, rr + 1):
                for col in range(c, cc + 1):
                    a = (s, row, col)
                    self.assertNotIn(a, claimed)
                    self.assertEqual(forms[a], forms[s, r, c])
                    claimed[a] = i
        for (s, r, c), f in forms.items():
            for b in ((s, r + 1, c), (s, r, c + 1)):
                if forms.get(b) == f:
                    self.assertIn((s, r, c), claimed)
                    self.assertEqual(claimed[s, r, c], claimed.get(b))

    def test_reproducible_seed_not_global_state_or_variant_count(self):
        def sample(seed, count):
            return list(islice(cases(seed, variants=count), count + 1))
        locked, first = sample(73, 1)
        again, same, second = sample(73, 2)
        self.assertEqual((locked, first), (again, same))
        self.assertNotEqual(first[1:], second[1:])
        other_locked, other = sample(74, 1)
        self.assertEqual(locked, other_locked)
        self.assertNotEqual(first[1:], other[1:])
        first_scale, other_scale = (parse(case[2]["templates"][-1][-1])[3] for case in (first, other))
        self.assertNotEqual(first_scale, other_scale)
        self.assertEqual(next(cases(73, variants=0)), locked)


if __name__ == "__main__":
    unittest.main()
