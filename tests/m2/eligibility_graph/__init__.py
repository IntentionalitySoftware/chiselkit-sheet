"""Pre-evaluation M2 cycle eligibility and formula cone, in referee coordinates."""

from collections import defaultdict

from eligibility_spill import footprints, pending_anchors

from fixture_formula import UNKNOWN, dependencies


def _reverse(graph):
    users = defaultdict(set)
    for p, refs in graph.items():
        for ref in refs:
            users[ref].add(p)
    return users


def _walk(graph, seeds):
    seen = set(seeds)
    todo = list(seen)
    while todo:
        for p in graph.get(todo.pop(), ()):
            if p not in seen:
                seen.add(p)
                todo.append(p)
    return seen


def _cyclic(graph, users):
    """Iterative Kosaraju; never merge old and new edges to manufacture an SCC."""
    order, seen = [], set()
    for p in graph:
        if p in seen:
            continue
        seen.add(p)
        stack = [(p, iter(graph[p]))]
        while stack:
            at, refs = stack[-1]
            q = next(refs, None)
            if q is None:
                order.append(at)
                stack.pop()
            elif q in graph and q not in seen:
                seen.add(q)
                stack.append((q, iter(graph[q])))
    cyclic = set()
    while order:
        p = order.pop()
        if p not in seen:
            continue
        seen.remove(p)
        component, stack = {p}, [p]
        while stack:
            for q in users.get(stack.pop(), ()):
                if q in seen:
                    seen.remove(q)
                    component.add(q)
                    stack.append(q)
        if len(component) > 1 or p in graph[p]:
            cyclic.update(component)
    return cyclic


class _View:
    def __init__(self, state, areas):
        catalog = {name.casefold(): sid for sid, name in state["sheets"]}
        raws = {(s, r, c): raw for s, r, c, raw, _ in state["cells"] if raw}

        def scalar(p):
            raw = raws.get(p, "")
            if raw.startswith("="):
                return UNKNOWN
            if not raw:
                return 0
            if raw.startswith("'"):
                return raw[1:]
            if raw.upper() in ("TRUE", "FALSE"):
                return raw.upper() == "TRUE"
            try:
                return float(raw)
            except ValueError:
                return raw

        self.formulas = {p for p, raw in raws.items() if raw.startswith("=")}
        self.graph, self.selected = {}, {}
        self.host, self.catalog_reads = defaultdict(set), set()
        for p in self.formulas:
            refs, selected, hosts, metadata = dependencies(raws[p], p[0], catalog, scalar)
            self.graph[p], self.selected[p] = refs, selected
            for host in hosts:
                self.host[host].add(p)
            if metadata:
                self.catalog_reads.add(p)
        self.users = _reverse(self.graph)
        occupied = set(raws) if areas else set()
        for anchor, children in areas.items():
            if children.isdisjoint(occupied):
                self.users[anchor].update(children)
            for child in children:
                if child not in raws:
                    self.graph.setdefault(child, set()).add(anchor)
        self.cycles = _cyclic(self.graph, _reverse(self.graph) if areas else self.users)

    def entry_sites(self, targets):
        """First cyclic members on provably selected paths; never cross a cycle."""
        if not self.cycles:
            return set()
        seen, found, todo = set(), set(), list(targets)
        while todo:
            p = todo.pop()
            if p in seen:
                continue
            seen.add(p)
            if p in self.cycles:
                found.add(p)
            else:
                todo.extend(self.selected.get(p, ()))
        return found


def graph_policy(case, tx_zero_based, prior, current):
    """Return (affected coordinates, cycle eligible, distinct affected current formulas).

    `prior` is pinned oracle state. `current` supplies final authored strings and
    catalog only: no computed after-value or candidate statistic participates.
    """
    batch = case["batches"][tx_zero_based]
    if batch.get("reject"):
        return set(), False, 0
    edits = {(op["sheet_id"], op["row"], op["col"]) for op in batch["ops"] if op["op"] == "set"}
    before, after = footprints(prior), footprints(prior, batch)
    old, new = _View(prior, before), _View(current, after)
    previous = next((case["batches"][i] for i in range(tx_zero_based - 1, -1, -1)
                     if not case["batches"][i].get("reject")), None)
    seeds = edits | pending_anchors(prior)
    for host, sites in new.host.items():
        if previous is None or previous[host] != batch[host]:
            seeds.update(sites)
    if prior["sheets"] != current["sheets"]:
        seeds |= new.catalog_reads
        seeds.update(p for p in old.formulas & new.formulas if old.graph[p] != new.graph[p])
    for areas in (before, after):
        seeds.update(anchor for anchor, children in areas.items() if not edits.isdisjoint(children))

    users = new.users
    for s, r, c, ar, ac in prior.get("owners", ()):
        users[s, ar, ac].add((s, r, c))
    affected = _walk(users, seeds)

    # A reader may change *where* a full pass first enters a clean upstream
    # SCC. Only changed selected entry edges count; not its unchanged reads.
    if not (old.cycles | new.cycles) <= affected:
        entries = set()
        for p in affected:
            was = old.selected.get(p, set())
            now = new.selected.get(p, set())
            if was != now:
                entries |= old.entry_sites(was - now) ^ new.entry_sites(now - was)
        if entries:
            affected |= _walk(users, entries)
    prior_circ = {(s, r, c) for s, r, c, _, v in prior["cells"] if v == ["error", "#CIRC!"]}
    cycle = not affected.isdisjoint(old.cycles | new.cycles | prior_circ)
    if not cycle and new.cycles:
        installed = edits & new.formulas
        cycle = bool(installed and _walk(new.graph, installed) & new.cycles)
    return affected, cycle, len(affected & new.formulas)
