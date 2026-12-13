// Stack headroom for the M9 LAMBDA host sweep (tests/m9/lambda_hosts.py): before each session
// call, recurse through a fixed JS frame until `fraction` of this host's measured stack is used, so a
// call that still answers proves that much headroom. Not a tail call (JSC has proper tail calls).
function deep(n, f) {
  if (n <= 0) return f();
  const r = deep(n - 1, f);
  return r === undefined ? r : r;
}

function fits(n) {
  try {
    deep(n, () => 0);
    return true;
  } catch (e) {
    if (e instanceof RangeError) return false;
    throw e;
  }
}

export function capacity() {
  let lo = 0, hi = 1 << 24;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1;
    if (fits(mid)) lo = mid; else hi = mid;
  }
  return lo;
}

export function eaten(call, fraction) {
  if (!(fraction > 0)) return call;
  return packet => deep(Math.floor(capacity() * fraction), () => call(packet));
}
