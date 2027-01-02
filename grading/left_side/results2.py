"""Round 2 in numbers: .venv/bin/python grading/left_side/results2.py"""
import json
from collections import Counter, defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / ".data" / "left_side_round2"
T = [t for line in open(OUT / "tests.jsonl") if (t := json.loads(line))["set"] == "round2"]
PARTS = ("clef", "key", "time")
SONGS = [s for s in ("dragon3", "dragon6", "limehouse", "always") if any(t["song"] == s for t in T)]


def ok(part, said, want):
    return said == want[part]


def first(v):
    return v[0] if v else None


print("runs", Counter(t["song"] for t in T), "| staves found", {s: set(t["staves_found"] for t in T if t["song"] == s) for s in SONGS}, "| homr reads", sum(t["reads"] for t in T), "| Claude errors", sum("claude_error" in t for t in T), "| usd", round(sum(t["usd"] for t in T), 3))
print("\n1. Right on staves that print something (time only where it is printed)")
for s in SONGS:
    ts = [t for t in T if t["song"] == s]
    row = {}
    for who, get in (("homr page", lambda r, k: first(r["homr_page"][k])), ("homr + left side", lambda r, k: r["homr"][k]), ("Claude", lambda r, k: (r["claude"] or {}).get(k))):
        row[who] = []
        for k in PARTS:
            v = [(get(r, k) is not None, ok(k, get(r, k), r["printed"])) for t in ts for r in t["staves"] if r["printed"]["clef"] and r["printed"][k] is not None]
            row[who].append(f"{k} {sum(b for _, b in v)}/{len(v)}" + (f" (nothing {sum(not a for a, _ in v)})" if any(not a for a, _ in v) else ""))
    for who, x in row.items():
        print(f"  {s:10} {who:17}", " · ".join(x))
    print(f"  {s:10} beats counted   ", Counter(json.dumps(t["counted"]) for t in ts).most_common(2))
print("\n2. Something claimed on staves that print nothing")
for s in SONGS:
    v = [r for t in T if t["song"] == s for r in t["staves"] if not r["printed"]["clef"]]
    if v:
        print(f"  {s:10} of {len(v)}: homr page clef", sum(r["homr_page"]["clef"] is not None for r in v), "| homr + left side clef", sum(r["homr"]["clef"] is not None for r in v), "| Claude clef", sum((r["claude"] or {}).get("clef") is not None for r in v), "time", sum((r["claude"] or {}).get("time") is not None for r in v))
print("\n3. Who was right when they differed (staves that print something)")
for s in SONGS:
    c = Counter()
    for t in T:
        for r in t["staves"]:
            if t["song"] == s and r["printed"]["clef"]:
                for k in r["differ"]:
                    h, a = ok(k, r["homr"][k], r["printed"]), ok(k, (r["claude"] or {}).get(k), r["printed"])
                    top = next(iter(r["votes"][k]))
                    c[k, "homr right" if h else "Claude right" if a else "neither", "filters' vote right" if top == str(r["printed"][k]) else "filters' vote wrong"] += 1
    print(f"  {s:10}", dict(c))
print("\n4. Each filter and size, clef/key/time right of staves that print them; sureness when right and when wrong")
reads = defaultdict(list)
for t in T:
    for r in t["staves"]:
        for x in r["reads"]:
            reads[x["filter"], x["size"]].append((t["song"], r["printed"], x))
for (f, z), v in reads.items():
    cells = []
    for k in PARTS:
        w = [(first(x[k]) == p[k], x[k][1] if x[k] else 0) for _, p, x in v if p["clef"] and p[k] is not None]
        good, bad = [q for a, q in w if a], [q for a, q in w if not a]
        cells.append(f"{k} {100 * len(good) / len(w):5.1f}% ({sum(good) / max(len(good), 1):.2f}/{sum(bad) / len(bad):.2f})" if bad else f"{k} {100 * len(good) / len(w):5.1f}% ({sum(good) / max(len(good), 1):.2f}/–)")
    by = " ".join(f"{s[:5]} {sum(first(x['key']) == p['key'] for q, p, x in v if q == s and p['clef'])}/{sum(q == s and bool(p['clef']) for q, p, x in v)}" for s in SONGS)
    print(f"  {f:13}{z:9}", " · ".join(cells), "| key by song:", by)
print("\n5. How sure of a clef: where one is printed, and where none is (plain, normal size)")
for s in SONGS:
    for printed in (True, False):
        v = sorted(x["clef"][1] if x["clef"] else 0 for q, p, x in reads["plain", "normal"] if q == s and bool(p["clef"]) == printed)
        if v:
            print(f"  {s:10}", "printed" if printed else "none   ", "lowest", v[0], "middle", v[len(v) // 2], "highest", v[-1])
print("\n6. Runs that gave the same homr answers:", {s: len({json.dumps([(r["homr_page"], r["homr"], [(x["clef"], x["key"], x["time"]) for x in r["reads"]]) for r in t["staves"]]) for t in T if t["song"] == s}) for s in SONGS}, "different sets of answers")
print("7. Seconds, middle run:", {s: {k: sorted(t["seconds"].get(k, 0) for t in T if t["song"] == s)[sum(t["song"] == s for t in T) // 2] for k in ("find and cut the staves", "homr on the whole page", "Claude", "left side alone", "five filters at three sizes", "all")} for s in SONGS})
print("   alone on the machine:", {t["song"]: t["seconds"] for line in open(OUT / "tests.jsonl") if (t := json.loads(line))["set"] == "try"})
print("   usd a run:", {s: round(sum(t["usd"] for t in T if t["song"] == s) / sum(t["song"] == s for t in T), 5) for s in SONGS})
if (OUT / "compare.jsonl").exists():
    print("\n8. SVG and cuts: clef/key/time right (clef and time also on staves that print none, for Claude)")
    for line in open(OUT / "compare.jsonl"):
        c = json.loads(line)
        share = lambda v, i: f"{sum(r['right'][i] for r in v if r['right'][i] is not None)}/{sum(r['right'][i] is not None for r in v)}"  # noqa: E731
        print(f"  {c['song']:10}{c['kind']:9} homr", *[share(c["homr"], i) for i in range(3)], "| Claude", *[share(c["claude"], i) for i in range(3)], "| svg made in", c["svg_seconds"], "s")
