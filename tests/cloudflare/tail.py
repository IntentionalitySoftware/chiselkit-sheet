"""Parse `wrangler tail --format json` output (concatenated pretty JSON objects)."""
import json
import sys


def events(path):
    text = open(path, encoding="utf-8").read()
    dec, i, out = json.JSONDecoder(), 0, []
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            return out
        try:
            obj, i = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            return out  # a partially written final object
        out.append(obj)


def summary(e):
    req = (e.get("event") or {}).get("request") or {}
    url = req.get("url", "")
    inspect = "x-chiselkit-inspect" in (req.get("headers") or {})
    return {"ts": e.get("eventTimestamp"), "model": e.get("executionModel"), "outcome": e.get("outcome"),
            "cpu": e.get("cpuTime"), "wall": e.get("wallTime"), "book": url.rsplit("/", 1)[-1],
            "inspect": inspect, "ray": (req.get("headers") or {}).get("cf-ray"),
            "version": (e.get("scriptVersion") or {}).get("id"),
            "logs": [(l.get("timestamp"), " ".join(map(str, l.get("message", [])))) for l in e.get("logs", [])],
            "exceptions": [(x.get("name"), x.get("message")) for x in e.get("exceptions", [])]}


if __name__ == "__main__":
    for e in events(sys.argv[1]):
        print(json.dumps(summary(e)))
