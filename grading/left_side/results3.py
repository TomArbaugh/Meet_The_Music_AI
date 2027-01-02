"""Applies the recipe to what corpus.py recorded and scores it.  results3.py [--all]"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from corpus import OUT, TRUTH

SURE = .85  # the least sure homr may be of a clef; the cutoff from round 2, set before these pages were run
pages = {}
for x in (OUT / "pages.jsonl").read_text().splitlines():
    x = json.loads(x)
    pages[x["page"]] = x
OLD_FOUR = ("Dragon 3", "Dragon 6", "Limehouse blues", "Always")


def kind(t):
    if isinstance(t, str):
        return t, None
    return ("tight", tuple(t[1:])) if t[0] == "tight" else ("clear", tuple(t))


def homr(looks):
    """(clef, key, which look settled it): no filter first, a soft sharpening when that isn't sure; (None, best key, 'unsure') when neither is."""
    for name in ("plain normal", "soft_sharpen normal"):
        x = looks[name]
        if x["clef"] and x["clef"][1] >= SURE:
            return x["clef"][0], x["key"][0] if x["key"] else 0, name.split()[0]
    return None, None, "unsure"


def guess(looks, clef):
    """homr's surest key among its two looks, for a staff where Claude supplied the clef."""
    got = [looks[n]["key"] for n in ("plain normal", "soft_sharpen normal") if looks[n]["key"]]
    return max(got, key=lambda k: k[1])[0] if got else 0


def claude_says(p, which):
    """{staff: [clef or None per look]} and the keys."""
    out = defaultdict(list)
    for a in p["claude"][which]:
        if isinstance(a, str):
            continue
        taken = set()
        for x in a:
            i = x["line"] - 1
            if which == "new":
                n = x["line"] if any(s["staff"] == x["line"] for s in p["staves"]) else None  # the number drawn beside it
            else:
                same = p["app_staves"]["same"]
                n = same[i][1] if i < len(same) and same[i] and same[i][0] == "found" else f"missed{same[i][1]}" if i < len(same) and same[i] else None
            if n is not None and n not in taken:  # a second piece of the same staff further right isn't its start
                taken.add(n)
                out[n].append((x["clef"], x["sharps"] - x["flats"]))
    return out


if __name__ == "__main__":
    total = defaultdict(Counter)
    print("homr alone: clef/key right of clear staves | squeezed | invented on staves printing none, lost in the fold, not staves")
    misses = []
    for name in TRUTH:
        p = pages[name]
        c, how = Counter(), Counter()
        for s in p["staves"]:
            k, want = kind(s["truth"])
            clef, key, by = homr(s["looks"])
            how[by if want else "-"] += 1
            if want:
                c[k] += 1
                c[k + " clef"] += clef == want[0]
                c[k + " key"] += clef == want[0] and key == want[1]
                c[k + " both wrong"] += clef is not None and (clef, key) != want
                if (clef, key) != want:
                    misses.append((name, s["staff"], k, want, (clef, key), by, {n.replace("soft_sharpen", "soft"): (v["clef"], v["key"]) for n, v in s["looks"].items() if "normal" in n}))
            else:
                c[k] += 1
                c[k + " invented"] += clef is not None
                if clef is not None:
                    misses.append((name, s["staff"], k, None, (clef, key), by, s["looks"]["plain normal"]["clef"]))
        for q in TRUTH[name].get("missed", []):
            c[q[2]] += 1
            c["not found"] += 1
            misses.append((name, "-", q[2], q[3:], "staff not found", "", ""))
        total["old" if name in OLD_FOUR else "new"] += c
        print(f"  {name:18} clef {c['clear clef']}/{c['clear']} key {c['clear key']}/{c['clear']} | tight {c['tight key']}/{c['tight']} (wrong {c['tight both wrong']}) | none {c['none invented']}/{c['none']} fold {c['fold invented']}/{c['fold']} not {c['not invented']}/{c['not']} | settled by {dict(how)} | usd {p['usd']}")
    for k, c in total.items():
        print(f"  {k} pages: clef {c['clear clef']}/{c['clear']} key {c['clear key']}/{c['clear']}, squeezed clef {c['tight clef']} key {c['tight key']}/{c['tight']}, invented: none {c['none invented']}/{c['none']} fold {c['fold invented']}/{c['fold']} not {c['not invented']}/{c['not']}, not found {c['not found']}")
    print("\nmisses"); [print("  ", *m) for m in misses]

    print("\nClaude's clef, each look counted: right of staves printing one (clear) | squeezed | invented on none / fold / not a staff; key right")
    for which in ("new", "old"):
        T = Counter()
        for name in TRUTH:
            p, c = pages[name], Counter()
            says = claude_says(p, which)
            looks = sum(not isinstance(a, str) for a in p["claude"][which])
            todo = {s["staff"]: kind(s["truth"]) for s in p["staves"]} | {f"missed{i}": (q[2], tuple(q[3:])) for i, q in enumerate(TRUTH[name].get("missed", []))}
            for n, (k, want) in todo.items():
                c[k] += looks
                got = says.get(n, [])
                c[k + " seen"] += len(got)
                c[k + " right"] += sum(g[0] == want[0] for g in got) if want else sum(g[0] is not None for g in got)
                c[k + " wrong"] += sum(g[0] not in (None, want[0]) for g in got) if want else 0
                c[k + " key"] += sum(g == want for g in got) if want else 0
            T += c
            print(f"  {which} {name:18} clear {c['clear right']}/{c['clear']} (shown {c['clear seen']}, wrong clef {c['clear wrong']}) key {c['clear key']} | tight {c['tight right']}/{c['tight']} key {c['tight key']} | invented none {c['none right']}/{c['none seen']} fold {c['fold right']}/{c['fold seen']} not {c['not right']}/{c['not seen']}", [a for a in p["claude"][which] if isinstance(a, str)][:1])
        print(f"  {which} ALL clear {T['clear right']}/{T['clear']} (shown {T['clear seen']}, wrong {T['clear wrong']}) key {T['clear key']}/{T['clear']} | tight {T['tight right']}/{T['tight']} key {T['tight key']} | invented none {T['none right']}/{T['none seen']} fold {T['fold right']}/{T['fold seen']} not {T['not right']}/{T['not seen']}")

    print("\nThe whole recipe, with Claude asked for the clef where homr isn't sure (every look of Claude counted)")
    for which in ("new", "old"):
        T = Counter()
        for p in pages.values():
            says = claude_says(p, which)
            looks = sum(not isinstance(a, str) for a in p["claude"][which])
            for s in p["staves"]:
                k, want = kind(s["truth"])
                clef, key, by = homr(s["looks"])
                for i in range(looks):
                    got = says.get(s["staff"], [])
                    a, b = clef, key
                    if clef is None and i < len(got) and got[i][0]:
                        a, b = got[i][0], guess(s["looks"], got[i][0])
                    T[k] += 1
                    T[k + " asked"] += clef is None
                    T[k + " clef"] += bool(want) and a == want[0] or (not want and a is not None)
                    T[k + " key"] += bool(want) and (a, b) == want
                    T[k + " wrong"] += bool(want) and a is not None and (a, b) != want
        print(f"  {which}", dict(T))

    print("\nBeats counted, by line, and the meter for each song of a page")
    for name, t in TRUTH.items():
        lines = pages[name].get("lines", {}).get("bars", [])
        whole = Counter(b for x in lines for b in x["beats"])
        print(f"  {name:18} whole page {whole.most_common(3)} printed {t['printed_time']} want {t['beats']} | by line {[Counter(x['beats']).most_common(1)[0][0] if x['beats'] else None for x in lines]}")
    print("usd", round(sum(p["usd"] for p in pages.values()), 4))
