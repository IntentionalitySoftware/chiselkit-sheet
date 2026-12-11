"""Integrity referee for the gate's formula grammar, not an evaluator.

Only stored formula identity, parseability, authored syntax and name/sheet
definitions come from the oracle. No selector values, spill extents, trace
claims or candidate code contribute links or SUM boundaries.
"""

from lineage import coordinates, members, parse, rectangle


def static_graph(scenario, snapshot):
    sheets = {name: sid for sid, name in scenario["sheets"]}
    names = {name.upper(): definition for name, definition in scenario["names"]}
    invalid = {tuple(a) for a in snapshot.get("parse_errors", ())}
    authored = {tuple(cell[:3]) for cell in snapshot["cells"] if cell[3] is not None}
    graph, boundaries = {}, {}

    def analyze(raw, sid):
        mentions, sums = set(), set()

        def walk(node, sheet, locals_, expanding):
            """Record every mention; return only concrete reference-valued alternatives."""
            kind = node[0]
            if kind == "ref":
                _, qualifier, coord = node
                address = (sheet if qualifier is None else sheets.get(qualifier), *coordinates(coord))
                area = rectangle(address, address)
                if area:
                    mentions.add(area)
                    return (area,)
            elif kind == "name":
                name = node[1]
                if name in locals_:
                    return locals_[name]
                if name in names and name not in expanding:
                    return walk(parse(names[name]), sheet, {}, expanding | {name})
            elif kind == "un":
                operand = walk(node[2], sheet, locals_, expanding)
                return operand if node[1] == "+" else ()
            elif kind == "bin":
                _, op, left, right = node
                left_areas = walk(left, sheet, locals_, expanding)
                rhs_sheet = sheet
                if op == ":" and left[0] == right[0] == "ref" and left[1] is not None:
                    rhs_sheet = sheets.get(left[1])
                right_areas = walk(right, rhs_sheet, locals_, expanding)
                if op == ":":
                    if (left[0] in ("ref", "name") and right[0] in ("ref", "name")
                            and left_areas and right_areas and len(left_areas) == len(right_areas) == 1):
                        area = rectangle(left_areas[0][0], right_areas[0][1])
                        if area:
                            mentions.add(area)
                            return (area,)
                    return ()
            elif kind == "call":
                _, func, args = node
                if func in ("LET", "LAMBDA"):
                    scope = dict(locals_)
                    if func == "LET":
                        for binding, value in zip(args[:-1:2], args[1:-1:2], strict=True):
                            if binding[0] != "name":
                                raise ValueError(f"unsupported LET binding: {binding}")
                            scope[binding[1]] = walk(value, sheet, scope, expanding)
                    else:
                        for binding in args[:-1]:
                            if binding[0] != "name":
                                raise ValueError(f"unsupported LAMBDA parameter: {binding}")
                            scope[binding[1]] = ()
                    body = walk(args[-1], sheet, scope, expanding)
                    return body if func == "LET" else ()
                if func in names and func not in locals_ and func not in expanding:
                    walk(parse(names[func]), sheet, {}, expanding | {func})
                arguments = [walk(arg, sheet, locals_, expanding) for arg in args]
                if func == "SUM":
                    for areas in arguments:
                        sums.update(areas)
                if func in ("CHOOSE", "IF"):
                    return tuple(area for areas in arguments[1:] for area in areas)
            return ()

        walk(parse(raw), sid, {}, frozenset())
        reads = set()
        for area in mentions:
            (tab, top, left), (_, bottom, right) = area
            if (bottom - top + 1) * (right - left + 1) <= len(authored):
                reads.update(members(area))
            else:
                # Blanks cannot lie on a cycle or be authored orphan candidates.
                reads.update(a for a in authored if a[0] == tab and top <= a[1] <= bottom
                             and left <= a[2] <= right)
        return reads, sums

    for sheet, row, col, raw, _, is_formula in snapshot["cells"]:
        a = (sheet, row, col)
        if is_formula and a not in invalid:
            graph[a], sums = analyze(raw, sheet)
            if sums:
                boundaries[a] = sums
    return graph, boundaries
