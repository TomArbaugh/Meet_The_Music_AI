"""Test the bugs listed in report.md against a run of readings, playback and live chat. Graded apart from the 12 reading checks.

    .venv/bin/python grading/bugs.py 2026-12-23a          # reading and playback, free
    .venv/bin/python grading/bugs.py 2026-12-23a --chat   # also asks Claude 14 questions, three times each (about 8 cents)

Each line says PASS, PART or FAIL, whether report.md lists the bug as fixed or open, and what was seen. For an open bug, FAIL means it is still there.
Chat replies are saved to chat.json beside the results: read them too, since a rule can only check so much.
"""
from __future__ import annotations

import json
import os
import re
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor

from grade import CHECKS, ROOT, app_bars, converter, grade

warnings.simplefilter("ignore")
RUN = ROOT / ".data" / "grading" / sys.argv[1]
SONGS = ["All_by_myself", "Always", "Cant_Help_Loving", "Limehouse_blues"]
DATA = {f.stem: json.loads(f.read_text()) for f in RUN.glob("*.json") if f.stem not in ("grades", "bugs", "chat")}
GRADE = {n: grade(n, d)[0] for n, d in DATA.items() if "musicxml" in d}
LOGS: dict[str, list[dict]] = {}
for line in (RUN / "logs" / "meetthemusic.jsonl").read_text().splitlines():
    row = json.loads(line)
    LOGS.setdefault(row.get("request_id"), []).append(row)
SCORE = {n: converter.parse(DATA[n]["musicxml"]) for n in DATA if "musicxml" in DATA[n]}
RESULTS: list[dict] = []


def said(area, listed, bug, good, seen):
    """good: True, False or a share between 0 and 1."""
    share = float(good)
    RESULTS.append({"area": area, "listed": listed, "bug": bug, "result": "PASS" if share == 1 else "FAIL" if share == 0 else "PART", "share": round(100 * share), "seen": seen})


def event(name, kind):
    return [r for r in LOGS.get(DATA[name]["request_id"], []) if r.get("event") == kind]


def bar(name, staff, number):
    return app_bars(list(SCORE[name].parts)[staff])[number - 1]


def names(b):
    return " ".join(f"{n}:{d:g}" for _, n, d in b["notes"])


def reading():
    A, g = "Reading", lambda n, i: GRADE[n]["grades"][CHECKS[i - 1]]
    signs = {n: g(n, 8) for n in [*SONGS, "IMG_8207", "IMG_8208", "IMG_8214"]}
    said(A, "fixed", "Flats and sharps lost after the first line", sum(v == 100 for v in signs.values()) / len(signs), signs)
    said(A, "fixed", "Limehouse Blues read with five flats", g("Limehouse_blues", 3) == 100, GRADE["Limehouse_blues"]["why"][CHECKS[2]])
    said(A, "fixed", "Can't Help Lovin' in 2/2", g("Cant_Help_Loving", 4) == 100, GRADE["Cant_Help_Loving"]["why"][CHECKS[3]])
    counts = {n: GRADE[n]["why"][CHECKS[0]] for n in [*SONGS, "IMG_8207", "IMG_8208", "IMG_8210", "IMG_8213", "IMG_8214"]}
    said(A, "fixed", "Bars missed or counted wrong on single-line pages", sum(g(n, 1) == 100 for n in counts) / len(counts), counts)
    single = {n: len(list(SCORE[n].parts)) for n in DATA if n in SCORE and not n.startswith("Dragon") and n != "IMG_8212"}
    said(A, "fixed", "Single-line pages paired up as piano music", sum(v == 1 for v in single.values()) / len(single), single)
    solo = {n: len(list(SCORE[n].parts)) for n in ("Dragon_3", "Dragon_6")}
    said(A, "fixed", "Solo staff missed or mixed into the piano", all(v == 3 for v in solo.values()), {**solo, "notes on the right staff": [g("Dragon_3", 7), g("Dragon_6", 7)]})
    turned = {}
    for n in ("Limehouse_blues", "IMG_8209", "IMG_8211"):
        page, chosen = event(n, "page_reading")[-1], event(n, "omr_chosen")
        turned[n] = {"claude read it upright": not page["upside_down"], "notes read at": chosen[-1]["rotation"] if chosen else None}
    said(A, "fixed", "Upside-down photos misread", sum(v["claude read it upright"] for v in turned.values()) / len(turned), turned)
    keys = {"All_by_myself": "C major", "Always": "F major", "Cant_Help_Loving": "Eb major", "Limehouse_blues": "Ab major", "Dragon_3": "A major", "Dragon_6": "A major", "IMG_8207": "G major", "IMG_8214": "G major"}
    got = {n: DATA[n]["analysis"]["estimated_key"] for n in keys}
    said(A, "fixed", "Key guessed as the relative minor or major", sum(got[n] == k for n, k in keys.items()) / len(keys), got)
    said(A, "fixed", "Always bar 21 lost its first note", names(bar("Always", 0, 21)).startswith("D3:2"), names(bar("Always", 0, 21)))
    said(A, "fixed", "False ending brackets in Always", "<ending" not in DATA["Always"]["musicxml"], f"{DATA['Always']['musicxml'].count('<ending')} brackets")
    b6, b30, b32 = bar("All_by_myself", 0, 6), bar("All_by_myself", 0, 30), bar("Always", 0, 32)
    said(A, "open", "All by Myself bars 6 and 30", (names(b6).startswith("F3:2") + (b30["length"] == 4 and bool(b30["rests"]))) / 2, {"6": names(b6), "30": names(b30)})
    said(A, "open", "Always bar 32", names(b32) == "F3:2", names(b32))
    said(A, "open", "Limehouse Blues shows 34 bars", g("Limehouse_blues", 1) == 100, GRADE["Limehouse_blues"]["why"][CHECKS[0]])
    d1, d17, d20 = (names(bar("Dragon_6", 0, n)) for n in (1, 17, 20))
    said(A, "open", "Dragonetti p. 6 solo: high D as C, C# without its sharp", ("D5:0.25 C#5" in d1) / 4 + ("D5:0.5" in d17) / 4 + ("C#5:0.5" in d17) / 4 + ("D5:0.5 F#5" in d20) / 4, {"1": d1[:40], "17": d17[:40], "20": d20[:40]})
    r1 = bar("Dragon_6", 1, 1)
    said(A, "open", "Dragonetti p. 6 piano right hand bar 1 too long", r1["length"] == 4 and "C#4:0.5 D#4:1 B3:0.5" in names(r1), names(r1))
    said(A, "open", "Dragonetti p. 3: clefs, top notes, fast octaves", (GRADE["Dragon_3"]["exact"] >= 95), {"exact notes": GRADE["Dragon_3"]["exact"], "clefs": g("Dragon_3", 5)})
    said(A, "open", "Signs missing on solo-and-piano pages", all(g(n, 8) == 100 for n in ("Dragon_3", "Dragon_6")), {n: GRADE[n]["why"][CHECKS[7]] for n in ("Dragon_3", "Dragon_6")})
    said(A, "open", "Key change partway through a page", sum(g(n, 3) == 100 and g(n, 8) == 100 for n in ("IMG_8207", "IMG_8210")) / 2, {n: GRADE[n]["why"][CHECKS[2]] for n in ("IMG_8207", "IMG_8210")})
    b3 = [c["symbol"] for c in DATA["Cant_Help_Loving"]["analysis"]["chords"] if c["measure"] == 3]
    said(A, "open", "Chord symbols change between readings", b3 == ["Ebmaj7", "Bb-7", "Eb7"], f"Can't Help bar 3 this time: {b3}")
    said(A, "open", "2/2 shown as 4/4 without Claude", g("IMG_8207", 4) == 100, GRADE["IMG_8207"]["why"][CHECKS[3]] + " (Claude's reading had failed)")


def playback():
    from meetthemusic.analysis import chord_info

    A = "Playback"
    bars = {n: DATA[n]["playback"]["measures"] for n in DATA if "playback" in DATA[n]}
    chords = {n: [e for e in DATA[n]["playback"]["events"] if e[3] == 1] for n in bars}
    span = lambda n, k: next((m["start"], m["start"] + m["dur"]) for m in bars[n] if m["n"] == k)
    sounding = lambda n, k: [e for e in chords[n] if e[0] < span(n, k)[1] and e[0] + e[1] > span(n, k)[0]]
    starts = lambda n, k: sorted({round(e[0] - span(n, k)[0], 2) for e in chords[n] if span(n, k)[0] <= e[0] < span(n, k)[1]})
    printed = [n for n in SONGS + ["IMG_8207", "IMG_8208", "IMG_8214"]]
    said(A, "fixed", "No chords on the jazz tunes", sum(bool(chords[n]) for n in printed) / len(printed), {n: len(chords[n]) for n in printed})
    held = {k: bool(starts("All_by_myself", k)) for k in (4, 8, 12, 14, 16, 24)}
    said(A, "fixed", "Chords under a held-over whole note silent (All by Myself)", all(held.values()), held)
    said(A, "fixed", "Chord stopped where the next bar prints none (Always 22)", bool(sounding("Always", 22)), f"{len(sounding('Always', 22))} chord notes sounding")
    want = {"Cmaj9": "C E G B D", "C6/9": "C E G A D", "Cm(maj7)": "C Eb G B", "C+7": "C E G# Bb"}
    got = {s: " ".join(chord_info(s, 1, None)[0].pitches) for s in [*want, "C7alt", "C(b5)", "G°maj7", "C#7"]}
    pcs = lambda text: {({"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[p[0]] + p.count("#") - p[1:].count("b")) % 12 for p in text.split()}
    said(A, "fixed", "Chord spellings silent or wrong", sum(pcs(got[s]) == pcs(w) for s, w in want.items()) / len(want), {s: got[s] for s in want})
    said(A, "fixed", "Three chords in a 4/4 bar split evenly", starts("Cant_Help_Loving", 3) == [0, 2, 3], starts("Cant_Help_Loving", 3))
    joined = {n: all(abs(x["start"] + x["dur"] - y["start"]) < 0.01 for x, y in zip(b, b[1:])) for n, b in bars.items()}
    late_notes = {n: sum(1 for e in DATA[n]["playback"]["events"] if e[3] == 0 and e[0] >= bars[n][-1]["start"] + bars[n][-1]["dur"]) for n in bars}
    said(A, "fixed", "A bar read wrong pushes the rest of that part out of time", all(joined.values()) and not any(late_notes.values()), "every bar starts where the last one ends, in every part" if all(joined.values()) else joined)
    long = {n: [(m["n"], round(m["dur"], 2)) for m in b if m["dur"] > 4.01] for n, b in bars.items() if n != "IMG_8212"}
    said(A, "new", "Bars left too long on single-line pages also play too long", not any(long.values()), {n: v for n, v in long.items() if v} or "none")
    solo = [n for n in app_bars(list(SCORE["Dragon_6"].parts)[0])[0]["notes"]]
    said(A, "fixed", "Dragonetti p. 6: the solo's run ends 2 beats late", solo[-1][0] + solo[-1][2] == 4 and span("Dragon_6", 1) == (0.0, 4.0), f"the last note ends {solo[-1][0] + solo[-1][2]:g} beats into a {span('Dragon_6', 1)[1]:g}-beat bar")
    shifts = {n: DATA[n]["playback"]["solo_shift"] for n in ("Dragon_3", "Dragon_6")}
    said(A, "fixed", "Solo bass a whole step flat", all(v == 2 for v in shifts.values()), shifts)
    said(A, "open", "C7alt silent, C(b5) wrong", (bool(got["C7alt"]) + (pcs(got["C(b5)"]) == {0, 4, 6})) / 2, {k: got[k] for k in ("C7alt", "C(b5)")})
    said(A, "new", "G°maj7 is not understood, so it is silent", bool(got["G°maj7"]), got["G°maj7"] or "no notes")


ROUNDS = 3
ASK = [
    ("key", "Cant_Help_Loving", "What key is this song in?"),
    ("chord name", "Cant_Help_Loving", "What chords are in bar 3?"),
    ("spelling", "Cant_Help_Loving", "Which key has three flats, and what are its notes?"),
    ("modes", "Cant_Help_Loving", "What modes are used in bars 1 to 4?"),
    ("left hand", "Dragon_6", "What notes does the left hand play in bar 2, and on which beats?"),
    ("dotted half", "Always", "How long is the second note of bar 3? Answer with its name."),
    ("minor modes", "Always", "Play the modes of D minor"),
    ("B to Bb", "Always", "Play the interval from B to Bb"),
    ("relative minor", "Always", "Play the relative minor of this key"),
    ("interval offer", "Always", "What interval is between the two notes in bar 3?"),
    ("tritone", "Always", "Play a tritone"),
    ("not in the book", "Always", "What is spectral music?"),
    ("theory", "Always", "What is a circle of fifths progression?"),
    ("one thing plays", "Always", "Play bars 1 to 4 three times and open Soggy Notes"),
]


def money():
    """Two copies of the app adding to one spending file at the same time (a scratch file, never the real one)."""
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        code = f"from meetthemusic.budget import FileStore\ns=FileStore({str(d + '/spend.json')!r})\nfor _ in range(60):\n    try: s.add('m',1)\n    except OSError: pass"
        both = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT) for _ in range(2)]
        for p in both:
            p.wait()
        from meetthemusic.budget import FileStore
        total = FileStore(d + "/spend.json").get("m")
    said("Money", "open", "Spending count misses calls when two copies run", total == 120, f"{total} of 120 counted with two copies writing nonstop (far busier than real use)")
    slow = {n: DATA[n]["grading"]["seconds"] for n in DATA}
    said("Speed", "open", "Readings slower than CloudFront's 60 seconds", sum(v < 60 for v in slow.values()) / len(slow), dict(sorted(slow.items(), key=lambda x: -x[1])))


def chat():
    from fastapi.testclient import TestClient

    from meetthemusic.main import app

    client = TestClient(app, raise_server_exceptions=False)
    client.__enter__()  # one event loop for every question, as on a real server

    def ask(item):
        label, name, question = item
        r = client.post("/api/chat", json={"analysis": DATA[name]["analysis"], "signature": DATA[name]["signature"], "history": [], "message": question})
        if r.status_code != 200:
            raise SystemExit(f"The app refused \"{question}\": {r.text[:200]}")
        events = [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: ")]
        return label, {"song": name, "question": question, "text": "".join(e.get("text", "") for e in events if e["type"] == "text"), "events": [e for e in events if e["type"] != "text"]}

    # Replies differ each time, so everything is asked three times and the results are averaged.
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(ask, ASK * ROUNDS))
    client.__exit__(None, None, None)
    rounds = [dict(answers[i:i + len(ASK)]) for i in range(0, len(answers), len(ASK))]
    (RUN / "chat.json").write_text(json.dumps(rounds, indent=1, ensure_ascii=False))
    before, tries = len(RESULTS), []
    for got in rounds:
        judge(got)
        tries.append(RESULTS[before:])
        del RESULTS[before:]
    for same in zip(*tries):
        share = round(sum(r["share"] for r in same) / len(same))
        worst = min(same, key=lambda r: r["share"])
        RESULTS.append({**worst, "share": share, "result": "PASS" if share == 100 else "FAIL" if share == 0 else "PART"})


def judge(got):
    A, text = "Chat", {k: v.get("text", "") for k, v in got.items()}
    plays = {k: [e["type"] for e in v.get("events", []) if e["type"] in ("play", "soggy", "soggy_notes")] for k, v in got.items()}
    flat = lambda s: s.replace("♭", "b").replace("♯", "#").replace("-flat", "b").replace(" flat", "b")
    said(A, "fixed", "E♭ major shown as E- major", "Eb major" in flat(text["key"]) and "E- major" not in text["key"], text["key"][:140])
    whole = {k: t.rstrip()[-25:] for k, t in text.items() if t and not re.search(r"[.!?:)\"”*]$", t.rstrip())}
    said(A, "fixed", "Replies stop mid-sentence", 1 - len(whole) / len(text), whole or f"all {len(text)} replies end on a whole sentence")
    said(A, "fixed", "E♭7 shown as E♭", "Eb7" in flat(text["chord name"]), text["chord name"][:160])
    said(A, "fixed", "Keys spelled D♯ major", "D# major" not in flat(" ".join(text.values())), "no D# major in any reply")
    said(A, "fixed", "D minor counted as D major", bool(re.search(r"F major|relative major|F Ionian", text["minor modes"])), text["minor modes"][:200])
    said(A, "fixed", "Theory from Claude's own memory", bool(re.search(r"(book|textbook|Open Music Theory)", text["not in the book"])), text["not in the book"][:200])
    said(A, "fixed", "Couldn't say where a mode is used", len(set(re.findall(r"\b(?:bar|measure)s? ?\d", text["modes"], re.I))) >= 2 or "1" in text["modes"], text["modes"][:260])
    said(A, "fixed", "Can't see the piano part", "E2" in text["left hand"] or ("B2" in text["left hand"]) or " E" in text["left hand"], text["left hand"][:260])
    said(A, "fixed", "Dotted half called a half", "dotted half" in text["dotted half"] and bool(re.search(r"\bA3?\b", text["dotted half"])), text["dotted half"][:160])
    said(A, "fixed", "Mode answers sound too certain", "estimate" in text["modes"].lower(), text["modes"][-200:])
    many = {k: v for k, v in plays.items() if len(v) > 1}
    said(A, "fixed", "More than one thing plays per reply", not many, many or "never more than one")
    said(A, "fixed", "An interval question is enough to be offered Soggy Notes", bool(plays["interval offer"]) or "Soggy Notes" in text["interval offer"], text["interval offer"][-200:])
    opened = {k: next((e["config"] for e in v.get("events", []) if e["type"] == "soggy"), None) for k, v in got.items()}
    one = opened["B to Bb"] or {}
    said("Soggy", "fixed", "B to B♭ set up as B to C", (one.get("key"), one.get("intervals")) in [("A#", ["minor-2"]), ("B", ["major-7"])], one or "nothing offered")
    rel = opened["relative minor"] or {}
    said("Soggy", "fixed", "Relative minor played A minor", (rel.get("key"), rel.get("modes")) == ("F", [6]), rel or "nothing offered")
    said("Soggy", "open", "Tritones can't be played", bool(opened["tritone"]) and "perfect-4" not in (opened["tritone"].get("intervals") or []), f"opens {opened['tritone']}: {text['tritone'][:160]}")
    said(A, "open", "Theory answers can slip", "minor second" not in text["B to Bb"], text["B to Bb"][:200])
    offers = {k: t.count("Soggy Notes") for k, t in text.items() if "Would you like me to open Soggy Notes" in t}
    said(A, "open", "Claude offers Soggy Notes just before the app does", 1 - sum(v > 2 for v in offers.values()) / max(1, len(offers)), {k: f"named {v} times (the app's own offer names it twice)" for k, v in offers.items()})
    twice = {}
    for k, t in text.items():
        lines = [x.strip() for x in re.split(r"(?<=[.!?])\s*", t) if len(x) > 25]
        if len(lines) > len(set(lines)):
            twice[k] = f"{len(lines) - len(set(lines))} sentences repeated"
        elif glued := re.search(r"[a-z][.!?][A-Z][a-z♭]* [^\n]{0,40}", t):  # no space between two sentences: two drafts were joined
            twice[k] = f"two drafts joined: ...{glued.group()[:50]}"
    said(A, "new", "Two drafts of a reply run together, often repeating each other", 1 - len(twice) / len(text), twice or "none")
    broken = {k: [e["message"] for e in v.get("events", []) if e["type"] == "error"] for k, v in got.items()}
    said(A, "new", "A reply dies when Claude can't be reached on the second call", not any(broken.values()), {k: v for k, v in broken.items() if v} or "none")


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    os.environ |= {"MT_LOG_DIR": str(RUN / "logs"), "MT_EMBEDDINGS": os.environ.get("MT_EMBEDDINGS", "off"), "MT_VISITOR_MAX_USD": "0", "MT_RATE_LIMIT_PER_MINUTE": "1000"}
    reading()
    playback()
    money()
    if "--chat" in sys.argv:
        chat()
    elif (RUN / "bugs.json").exists():  # keep the last chat results
        RESULTS += [r for r in json.loads((RUN / "bugs.json").read_text()) if r["area"] in ("Chat", "Soggy")]
    (RUN / "bugs.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False))
    for r in RESULTS:
        print(f"{r['result']:4} {r['share']:>3}% {r['area']:8} {r['listed']:5} {r['bug']} | {str(r['seen'])[:260]}")
