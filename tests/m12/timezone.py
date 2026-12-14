"""M12 time zone step (docs/contracts/m12.md §9): each workbook's TODAY() and NOW() follow its time zone
(UTC by default) exactly as Excel on a machine in that zone: the transaction clock truncated to the
second, shifted by the zone's offset at that instant, as a 1900-system serial. Zones are set at
create and open and changed by setTimeZone (one transaction with change data, previous, conflicts);
invalid names are refused; fork, revertTo, past reads and cold opens keep each tx's zone and values.

Expected values come from the pinned Node's bundled ICU (Intl.DateTimeFormat, independent of the
host's tz database and of the engine's) for zones and instants whose rules have been stable since
2020 (so any recent tz data agrees with the engine's IANA 2026e); a control checks that ICU knows
every zone."""

import datetime as dt
import functools
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from harness import Book, Failures, build, details, serving, short, target_ctx

ZONES = ["UTC", "America/Chicago", "America/St_Johns", "Asia/Kolkata", "Asia/Kathmandu", "Australia/Lord_Howe",
         "Pacific/Kiritimati", "Pacific/Pago_Pago", "Europe/London", "Australia/Adelaide", "America/Sao_Paulo",
         "Asia/Tokyo", "US/Central", "Etc/GMT+5"]
INSTANTS = [
    1772956799999,  # 2026-03-08T07:59:59.999Z: 01:59:59 CST, the last second before Chicago springs forward
    1772956800000,  # 2026-03-08T08:00:00Z: 03:00 CDT
    1793514600500,  # 2026-11-01T06:30:00.5Z: 01:30 CDT, the first 01:30 in Chicago
    1793518200000,  # 2026-11-01T07:30:00Z: 01:30 CST, the second
    1781521199000,  # 2026-06-15T10:59:59Z: Kiritimati 2026-06-16 00:59:59, Pago Pago 2026-06-14 23:59:59
    1775311200000,  # 2026-04-04T14:00:00Z: an hour before Lord Howe falls back from +11 to +10:30
    1798761599000,  # 2026-12-31T23:59:59Z: New Year in every zone east of UTC
]
INVALID = ["PST", "+05:00", "UTC+1", "america/chicago", "Mars/Olympus", "", "Europe/London ", "EST5EDT/x"]


WALL = """
const [ms, zone] = JSON.parse(process.argv[1]);
const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", year: "numeric", month: "numeric",
  day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" }).formatToParts(new Date(ms));
const get = (type) => Number(parts.find((p) => p.type === type).value);
console.log(JSON.stringify(["year", "month", "day", "hour", "minute", "second"].map(get)));
"""


@functools.cache
def wall(ms, zone):
    """The local wall time (year, month, day, hour, minute, second) in zone at Unix ms, from ICU."""
    done = subprocess.run(["node", "-e", WALL, json.dumps([ms, zone])], capture_output=True, text=True)
    if done.returncode:
        raise ValueError(done.stderr.strip().splitlines()[-1] if done.stderr.strip() else "node failed")
    return tuple(json.loads(done.stdout))


def serial(ms, zone):
    """Excel's NOW() in zone at Unix ms: (days, days + seconds/86400) as IronCalc computes them."""
    year, month, day, hour, minute, second = wall(ms // 1000 * 1000, zone)
    days = dt.date(year, month, day).toordinal() - dt.date(1899, 12, 30).toordinal()
    fraction = (hour * 3600 + minute * 60 + second) / 86400.0
    return float(days), float(days) + fraction


def hexbits(x):
    return struct.pack(">d", x).hex()


def number(result, r, c=0):
    try:
        value = result.value["values"][r][c]
        return value[1] if value[0] == "number" else value
    except (TypeError, KeyError, IndexError, AttributeError):
        return None


CELLS = [{"ref": "A1", "input": "=TODAY()"}, {"ref": "A2", "input": "=NOW()"}, {"ref": "A3", "input": "=NOW(\"UTC\")"},
         {"ref": "A4", "input": "=TODAY(\"Asia/Tokyo\")"}]


def check_values(failures, label, read, zone, ms):
    today, now = serial(ms, zone)
    _, utc = serial(ms, "UTC")
    tokyo, _ = serial(ms, "Asia/Tokyo")
    failures.expect(f"{label}: TODAY()", number(read, 0), hexbits(today))
    failures.expect(f"{label}: NOW()", number(read, 1), hexbits(now))
    failures.expect(f"{label}: NOW(\"UTC\") keeps its explicit zone", number(read, 2), hexbits(utc))
    failures.expect(f"{label}: TODAY(\"Asia/Tokyo\") keeps its explicit zone", number(read, 3), hexbits(tokyo))


def host_at(ms):
    return {"load": {"clock_ms": str(ms), "seed": "73"}, "edit": {"clock_ms": str(ms), "seed": "227"}}


def instants(failures, tmp):
    for i, ms in enumerate(INSTANTS):
        with serving(tmp / f"at{i}", state=tmp / f"at{i}-state", host=host_at(ms)) as (bridge, server):
            for zone in ZONES:
                label = f"{zone} at {dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat()}"
                with failures.guard(label):
                    book = Book(bridge, **({} if zone == "UTC" and i % 2 else {"timeZone": zone}))
                    done = book.apply(CELLS)
                    if not failures.check(f"{label}: apply", done.ok, done.describe()):
                        continue
                    check_values(failures, label, book.call("read", {"ref": "A1:A4"}), zone, ms)
            with failures.guard("open with a zone"):
                opened = Book(bridge, create=False)
                done = opened.call("open", {"format": "csv", "bytes": b_csv(), "timeZone": "Pacific/Kiritimati"})
                if failures.check("open csv with a zone", done.ok, done.describe()):
                    check_values(failures, f"open csv in Pacific/Kiritimati at {ms}", opened.call("read", {"ref": "A1:A4"}),
                                 "Pacific/Kiritimati", ms)


def b_csv():
    from harness import b
    return b(b'=TODAY(),\n=NOW()\n"=NOW(""UTC"")"\n"=TODAY(""Asia/Tokyo"")"\n')


def settings(book, at=None):
    result = book.call("inspect", {"settings": True, **({} if at is None else {"at": at})})
    return (result.value or {}).get("settings") if result.ok else result.describe()


def lifecycle(failures, tmp):
    ms = INSTANTS[4]
    directory, state = tmp / "life", tmp / "life-state"
    with serving(directory, state=state, host=host_at(ms)) as (bridge, server):
        book = Book(bridge)
        failures.expect("the default zone", settings(book), {"timeZone": "UTC"})
        plain = book.call("inspect", {})
        failures.check("inspect without settings has no settings key", plain.ok and "settings" not in plain.value, plain.describe())
        book.apply(CELLS)
        check_values(failures, "UTC by default", book.call("read", {"ref": "A1:A4"}), "UTC", ms)
        changed = book.apply([{"op": "setTimeZone", "timeZone": "Pacific/Kiritimati"}])
        if not failures.check("setTimeZone", changed.ok, changed.describe()):
            return
        value = changed.value
        failures.expect("the change set names the new zone", (value.get("changes") or {}).get("timeZone"), "Pacific/Kiritimati")
        listed = {(c.get("row"), c.get("col")) for c in (value.get("changes") or {}).get("cells") or []}
        failures.check("the change set lists the cells whose values changed", {(1, 1), (2, 1)} <= listed, short(listed))
        failures.expect("previous restores the zone", value.get("previous"), [{"op": "setTimeZone", "timeZone": "UTC"}])
        check_values(failures, "after setTimeZone", book.call("read", {"ref": "A1:A4"}), "Pacific/Kiritimati", ms)
        failures.expect("settings after setTimeZone", settings(book), {"timeZone": "Pacific/Kiritimati"})
        failures.expect("settings at the earlier tx", settings(book, at="1"), {"timeZone": "UTC"})
        check_values(failures, "read at the earlier tx", book.call("read", {"ref": "A1:A4", "at": "1"}), "UTC", ms)
        same = book.apply([{"op": "setTimeZone", "timeZone": "Pacific/Kiritimati"}])
        failures.check("setting the same zone has no timeZone in its change set",
                       same.ok and "timeZone" not in (same.value.get("changes") or {}), same.describe())
        conflict = book.apply([{"ref": "B1", "input": "1"}], baseTx="1")
        failures.expect("a write based before setTimeZone", conflict.code, "Conflict")
        failures.expect("conflict is structural", (details(conflict) or {}).get("structural"), True)
        undo = book.apply(value["previous"])
        failures.check("undo", undo.ok, undo.describe())
        failures.expect("settings after undo", settings(book), {"timeZone": "UTC"})
        book.apply([{"op": "setTimeZone", "timeZone": "Asia/Kathmandu"}])
        reverted = book.call("revertTo", {"requestId": book.next_key(), "tx": "2"})
        failures.check("revertTo", reverted.ok, reverted.describe())
        failures.expect("revertTo restores the zone", settings(book), {"timeZone": "Pacific/Kiritimati"})
        check_values(failures, "after revertTo", book.call("read", {"ref": "A1:A4"}), "Pacific/Kiritimati", ms)
        target = target_ctx()
        forked = bridge.call("fork", book.ctx(), {"requestId": 1, "target": target})
        if failures.check("fork", forked.ok, forked.describe()):
            copy = Book(bridge, target["workbook"], organization=target["organization"], canvas=target["canvas"], create=False)
            failures.expect("fork copies the zone", settings(copy), {"timeZone": "Pacific/Kiritimati"})
            check_values(failures, "the fork's values", copy.call("read", {"ref": "A1:A4"}), "Pacific/Kiritimati", ms)
        for name in INVALID + [5, None]:
            failures.expect(f"create with timeZone {name!r}", Book(bridge, create=False).call("create", {"timeZone": name}).code,
                            "InvalidRequest")
            bad = book.apply([{"op": "setTimeZone", "timeZone": name}])
            if isinstance(name, str):
                failures.expect(f"setTimeZone {name!r}", (bad.code, (details(bad) or {}).get("reason")),
                                ("InvalidStructure", "invalidTimeZone"))
            else:
                failures.expect(f"setTimeZone {name!r}", bad.code, "InvalidRequest")
        before = book.call("read", {"ref": "A1:A4"}).value
        head = book.head()
    with serving(directory, state=state, host=host_at(INSTANTS[0]), fresh=False) as (bridge, server):
        again = Book(bridge, book.id, create=False)
        failures.expect("a cold open keeps the zone and every value", again.call("read", {"ref": "A1:A4"}).value, before)
        failures.expect("and the head", again.head(), head)


def controls(failures):
    for zone in ZONES:
        try:
            wall(INSTANTS[0], zone)
        except Exception as error:  # noqa: BLE001
            failures.append(f"control: ICU lacks {zone}: {error}")
    failures.expect("control: ICU answers 24-hour wall time", wall(1772956800000, "America/Chicago"), (2026, 3, 8, 3, 0, 0))
    failures.expect("control: Chicago springs forward", (serial(INSTANTS[0], "America/Chicago")[1] % 1) * 24 > 1.99, True)
    failures.expect("control: 01:59:59 then 03:00:00", round((serial(INSTANTS[1], "America/Chicago")[1] % 1) * 86400), 3 * 3600)
    failures.expect("control: Kiritimati and Pago Pago two dates apart",
                    serial(INSTANTS[4], "Pacific/Kiritimati")[0] - serial(INSTANTS[4], "Pacific/Pago_Pago")[0], 2.0)
    failures.expect("control: milliseconds are truncated",
                    serial(INSTANTS[2], "UTC")[1], serial(INSTANTS[2] - 500, "UTC")[1])


def main():
    failures = Failures()
    controls(failures)
    build()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        instants(failures, tmp)
        with failures.guard("zone lifecycle"):
            lifecycle(failures, tmp)
    return failures.report("timezone")


if __name__ == "__main__":
    sys.exit(main())
