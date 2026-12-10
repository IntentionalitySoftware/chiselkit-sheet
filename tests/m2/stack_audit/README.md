# Same-profile cycle parity

`scripts/m2-stack-audit.py --raw` runs the pinned oracle **first** in debug and
release, then checks complete snapshots against the raw fork (hooks off, then
on) and `Workbook::apply_batch`. The raw controls compile the same oracle
adapter source, differing only in its base dependency and Cargo feature.
This is a value test, not a frame-size budget: debug and release IronCalc can
disagree with each other. Each candidate must match **its own profile**.

Quick repro on `43e1c5b`, x86-64 Linux, rustc 1.99.0:

```sh
scripts/m2-stack-audit.py --minimal --profile release
```

One ordinary batch sets A1 to `=` + 142 unary minus signs + `A2+A3`, A2 to
`=A1` and A3 to `=ISERROR(A1)`. A3 is `#CIRC!` upstream but `TRUE` through
the fork's full `cycle` fallback. Without `--minimal`, the audit also tests a
chain of 54 ordinary `ABS(IFERROR(...,0))` formulas entering a three-cell
cycle and the original 22 multisheet histories.

To inspect the actual stack distance without recompiling or lowering the
evaluation limits, first run the release audit, then:

```sh
scripts/m2-stack-audit.py --emit-minimal > /tmp/m2-stack.in
cat >/tmp/m2-stack.gdb <<'EOF'
set language c
set $first=0
break ironcalc_base::evaluation::stack_address
commands
silent
if $first==0
set $first=$rsp
end
printf "distance: %ld\n", (long)$first-(long)$rsp
continue
end
run < /tmp/m2-stack.in
EOF
for binary in target/release/m2-{oracle,candidate}; do
  echo "$binary"; gdb -batch -x /tmp/m2-stack.gdb "$binary" | grep distance:
done
```

On that build, the first recursive check uses 259,952 bytes upstream and
262,144 in the candidate. Only the latter reaches the 256 KiB unwind
threshold. With debug code generation both use 935,952 bytes and both
unwind. Those numbers explain the result on that compiler; the gate asserts
values against the live oracle, not machine-specific byte counts.
