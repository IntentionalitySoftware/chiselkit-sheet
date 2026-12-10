# Spill referee

`spill_policy(case, i, prior, current, affected)` returns a set of permitted
reason codes. `i` is zero-based. It never reads `current`, fixture permission
lists, witnesses, candidate output, counters, or the candidate graph.

- Start from raw cells, typed values, sheet identities and actual spill owners
  in the **prior** upstream snapshot. Overlay authored operations in order;
  compare at each sheet insertion (the upstream model evaluates on insertion)
  and at batch end. Intermediate `set`s without an insertion coalesce.
- For each array formula in the fixture language, project its desired children:
  `SEQUENCE` takes its first two arguments as height and width (default width
  one); a returned range takes its rectangle; `IF` takes the selected result.
  Coordinates are one-based and sheet IDs are stable. `SEQUENCE` start/step and
  range member values do not determine dimensions. The projection checks
  observed prior upstream children against their actual owners' desired areas.
- An anchor participates if it is independently affected, was written, has a
  desired child at an affected/written coordinate, or reads a newly appended
  sheet at that checkpoint. Test both old and projected areas.
- `spill_shape_change`: a participating anchor's signature differs between
  checkpoints. Without any desired child, its signature is absent. Otherwise
  the signature is its desired child rectangle plus one obstruction class,
  in priority order: **authored nonempty child**, **active read of its own
  desired child**, **neither**. Rewriting a nonempty blocker, changing only
  elements, or switching a hidden self-read behind a continuous blocker is
  not a signature change.
- `spill_overlap`: two distinct attempted rectangles (including their
  anchors) intersect in a checkpoint's old or projected layout, with at
  least one anchor participating. Current ownership does not need to
  change. A same-shape edit to a competing anchor allows this code, not
  `spill_shape_change`.
- A narrowly defined *prior pending* interaction can seed work even without
  a relevant edit. A `SEQUENCE` returning `#CIRC!` (never a successful
  `SEQUENCE` element) with an active read of its own desired child competes
  if that child **already has a different upstream owner**. It and the owner
  become roots and `spill_overlap` is allowed. The winning range's first
  element is irrelevant: it may be text or an error. Separately, the
  oscillating two-anchor fixture has reciprocal reads of desired children
  across **disjoint** areas, one such self-reading circular anchor, one
  non-self-reading `SEQUENCE` peer, and no authored obstruction. The peer
  must already own a read child, or both anchors must be circular with all
  desired children unowned. Those two are cycle roots, **not** grounds for
  `spill_overlap`.

All other cases receive neither spill code. A generic static cycle, dynamic
function name in a string, scalar result change, or the existence of stable
spills/competitors elsewhere is not evidence for either code. Other reason
families are evaluated separately. The small shape-expression grammar covers
the M2 histories; it is not an Excel evaluator or a substitute for the pinned
full-evaluation oracle.
