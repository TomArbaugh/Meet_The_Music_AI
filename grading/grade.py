"""Grade a run of readings against the answer keys, on the 12 checks listed in LOGGING.md.

    .venv/bin/python grading/grade.py 2026-12-23a            # table of all photos
    .venv/bin/python grading/grade.py 2026-12-23a Dragon_3   # and every wrong bar of that photo
    .venv/bin/python grading/grade.py --first-song NAME      # pages with more than one song are graded on their first song only

Reads .data/grading/<run>/<Photo>.json (made by run.py) and writes grades.json and grades.md beside them.
The keys live in grading/keys/keys.py, which stays out of git because some of the songs are in copyright.
"""
import json
import re
import sys
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from music21 import chord, clef, converter, harmony, key, meter, pitch, stream

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent / "keys"))
CHECKS = ["1 measures", "2 notes", "3 key", "4 time signature", "5 clefs", "6 chords", "7 right staff", "8 sharps and flats",
          "9 bar numbers", "10 beats in bars", "11 joined staffs", "12 rests"]

midi = lru_cache(None)(lambda n: int(pitch.Pitch(n).midi))
step = lru_cache(None)(lambda n: pitch.Pitch(n).diatonicNoteNum)


def beats(text):
    return {"t": Fraction(1, 3), "T": Fraction(2, 3)}.get(text) or Fraction(text)


def spans(rests):
    """Neighbouring rests counted as one silence, so a half rest equals two quarter rests."""
    out = []
    for start, end in sorted(rests):
        if out and abs(out[-1][1] - start) < 0.02:
            out[-1][1] = end
        else:
            out.append([start, end])
    return [(round(a, 2), round(b, 2)) for a, b in out]


def key_bars(text):
    """[{notes: [(start, name, length)], rests: [(start, end)], length}] from the typed form."""
    bars = []
    for bar in text.split("|"):
        notes, rests, lengths = [], [], []
        for voice in bar.split("/ " if "/ " in bar else "\0"):
            at, silent = Fraction(0), []
            for token in voice.split():
                name, length = token.split(":")
                length = beats(length)
                if name == "r":
                    silent.append((float(at), float(at + length)))
                elif name == "s":  # silent, but the page prints no rest there
                    pass
                else:
                    notes += [(float(at), n.rstrip("x").replace("b", "-"), float(length)) for n in name.split("+")]
                at += length
            rests += spans(silent)
            lengths.append(at)
        bars.append({"notes": sorted(notes, key=lambda n: (n[0], midi(n[1]))), "rests": sorted(set(rests)), "length": float(max(lengths))})
    return bars


def app_bars(part):
    bars = []
    for measure in part.getElementsByClass(stream.Measure):
        notes, rests, length = [], [], 0.0
        for voice in list(measure.voices) or [measure]:
            silent = []
            for item in voice.notesAndRests:
                if isinstance(item, harmony.ChordSymbol) or item.duration.isGrace or item.quarterLength == 0:
                    continue
                at = float(item.getOffsetInHierarchy(measure))
                size = float(item.quarterLength)
                if item.isRest:
                    if not item.style.hideObjectOnPrint:
                        silent.append((at, at + size))
                        length = max(length, at + size)
                    continue
                length = max(length, at + size)
                notes += [(at, p.nameWithOctave, size) for p in item.pitches]
            rests += spans(silent)
        bars.append({"notes": sorted(notes, key=lambda n: (round(n[0], 2), midi(n[1]))), "rests": sorted(set(rests)), "length": length})
    return bars


def common(a, b, same):
    table = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            table[i + 1][j + 1] = table[i][j] + 1 if same(x, y) else max(table[i][j + 1], table[i + 1][j])
    return table[-1][-1]


same_pitch = lambda x, y: midi(x[1]) == midi(y[1])
same_line = lambda x, y: step(x[1]) == step(y[1])
same_all = lambda x, y: same_pitch(x, y) and abs(x[0] - y[0]) < 0.03 and abs(x[2] - y[2]) < 0.03


def line_up(key_parts, app_parts):
    """Which app bar each printed bar became, judged by all staffs together."""
    n, m = len(key_parts[0]), max((len(p) for p in app_parts), default=0)
    best, step_back = [[0.0] * (m + 1) for _ in range(n + 1)], {}
    pairs = list(zip(key_parts, app_parts))
    for i in range(n):
        for j in range(m):
            value = 0.1 + (0.05 if i == j else 0)
            for k, a in pairs:
                if j < len(a):
                    value += common(k[i]["notes"], a[j]["notes"], same_pitch) + 0.3 * common(k[i]["rests"], a[j]["rests"], lambda x, y: x == y)
            best[i + 1][j + 1], step_back[i + 1, j + 1] = max((best[i][j] + value, 0), (best[i][j + 1], 1), (best[i + 1][j], 2))
    i, j, where = n, m, {}
    while i and j:
        move = step_back[i, j]
        if move == 0:
            where[i - 1] = j - 1
        i, j = i - (move != 2), j - (move != 1)
    return where


def chord_name(text):
    """One spelling for the many ways to write a chord: Cmaj7, C△7, CM7 -> CM7; C-7, Cmin7 -> Cm7; C+7, C7+5 -> C7#5."""
    s = re.sub(r"[\s()]", "", str(text)).replace("♭", "b").replace("♯", "#").replace("△", "maj")
    s = re.sub(r"^([A-G])-(?=[A-G]|$|maj|m|6|7/)", r"\1b", s) if re.match(r"^[A-G]-(maj|m)", s) else s
    s = re.sub(r"maj|Maj|ma(?=\d)", "M", s)
    s = re.sub(r"min|mi(?=\d)|(?<=[A-Gb#])-(?=\d|$|/)", "m", s)
    s = re.sub(r"ø7?|halfdim7?", "m7b5", s)
    s = re.sub(r"[°o](?=7|$|/)", "dim", s)
    s = re.sub(r"°", "o", s)
    s = re.sub(r"\+7|7\+5?|7aug|aug7", "7#5", s)
    s = re.sub(r"^([A-G][b#]?)M(?=/|$)", r"\1", s)
    return s


def share(good, total):
    return None if not total else round(100 * good / total, 1)


def app_chords(result):
    """[(bar, name)] as shown above the staff."""
    out = []
    for item in result["analysis"].get("chords") or []:
        if isinstance(item, dict):
            out.append((int(item.get("measure") or item.get("bar") or 0), chord_name(item.get("symbol") or item.get("chord") or item.get("name") or "")))
    return out


def grade(name, result, first_song=False):
    from keys import CHORDS, FIRST_SONG, K, PAGE

    page, score = PAGE[name], converter.parse(result["musicxml"])
    if first_song and name in FIRST_SONG:  # the same checks, against the bars of the first song
        page = FIRST_SONG[name]
        K = {k: v for k, v in K.items() if k != name} | ({} if "notes" in page else {name: [(staff, sharps, "|".join(text.split("|")[:page["bars"]])) for staff, sharps, text in K[name]]})
        CHORDS = {**CHORDS, name: CHORDS[name][:page["bars"]]}
    parts = list(score.parts)
    read = [app_bars(p) for p in parts]
    out, why = {}, {}
    app_count = max((len(b) for b in read), default=0)
    out[CHECKS[0]] = max(0.0, round(100 * (1 - abs(app_count - page["bars"]) / page["bars"]), 1))
    why[CHECKS[0]] = f"{app_count} read, {page['bars']} printed"

    keys_read = [[k.sharps for k in p.recurse().getElementsByClass(key.KeySignature)] or [0] for p in parts]
    if page["keys"] is None:
        out[CHECKS[2]] = None
    else:
        if len(page["keys"]) == len(PAGE[name]["clefs"]) > 1:
            wanted = [[k] for k in page["keys"]]
        else:
            wanted = [page["keys"]] * page["staves"]
        got = [[k for i, k in enumerate(ks) if not i or k != ks[i - 1]] for ks in keys_read]
        if page.get("lower_piece_only"):  # the excerpts at the top run into the page fold: only the graded piece's key counts
            got = [ks[-1:] for ks in got]
        hits = sum(common(w, g, lambda x, y: x == y) for w, g in zip(wanted, got))
        out[CHECKS[2]] = share(hits, sum(max(len(w), len(g)) for w, g in zip(wanted, got + [[]] * len(wanted))))
        why[CHECKS[2]] = f"read {got}, printed {wanted} (sharps +, flats -)"

    times = [t.ratioString for t in parts[0].recurse().getElementsByClass(meter.TimeSignature)] if parts else []
    times = [t for i, t in enumerate(times) if not i or t != times[i - 1]]
    if page.get("lower_piece_only"):
        times = times[-1:]
    if page["times"] is None:
        out[CHECKS[3]] = None
    else:
        out[CHECKS[3]] = share(common(page["times"], times, lambda x, y: x == y), max(len(page["times"]), len(times)))
    why[CHECKS[3]] = f"read {times}, printed {page['times']}"

    clefs = []
    for part in parts:
        seen = []
        for bar, measure in enumerate(part.getElementsByClass(stream.Measure), 1):
            for c in measure.recurse().getElementsByClass(clef.Clef):
                kind = "treble" if c.sign == "G" else "bass" if c.sign == "F" else c.name or c.sign
                late = c.getOffsetInHierarchy(measure) >= measure.duration.quarterLength > 0
                if not seen or seen[-1][1] != kind:
                    seen.append((bar + late, kind))
        clefs.append(seen)

    if name in K:
        printed = [key_bars(text) for _, _, text in K[name]]
        where = line_up(printed, read)
        empty = {"notes": [], "rests": [], "length": 0}
        total = right = exact = line = numbered = full = r_good = r_all = own = other = 0
        wrong = []
        for s, staff in enumerate(printed):
            mine = read[s] if s < len(read) else []
            for i, want in enumerate(staff):
                j = where.get(i)
                got = mine[j] if j is not None and j < len(mine) else empty
                hit = common(want["notes"], got["notes"], same_pitch)
                both = common(want["notes"], got["notes"], same_all)
                total += len(want["notes"]); right += hit; exact += both
                line += common(want["notes"], got["notes"], same_line)
                numbered += j == i and (hit * 2 >= len(want["notes"]))
                full += abs(want["length"] - got["length"]) < 0.03 and len(want["notes"]) == len(got["notes"])
                r_good += common(want["rests"], got["rests"], lambda x, y: x == y); r_all += max(len(want["rests"]), len(got["rests"]))
                if len(printed) > 1 and j is not None:
                    missing = [n for n in want["notes"]]
                    for n in got["notes"]:
                        match = next((w for w in missing if same_all(w, n)), None)
                        if match: missing.remove(match)
                    for o, rest in enumerate(read):
                        if o == s or j >= len(rest): continue
                        theirs = [(w[0], midi(w[1])) for w in (printed[o][i]["notes"] if o < len(printed) else [])]
                        spare = [n for n in rest[j]["notes"] if (round(n[0], 2), midi(n[1])) not in [(round(a, 2), b) for a, b in theirs]]
                        other += sum(any(abs(w[0] - n[0]) < .03 and same_pitch(w, n) for n in spare) for w in missing)
                    own += hit
                if both != len(want["notes"]) or len(got["notes"]) != len(want["notes"]) or want["rests"] != got["rests"]:
                    wrong.append((K[name][s][0], i + 1, None if j is None else j + 1, want, got))
        count = sum(len(b["notes"]) for p in read for b in p)
        cells = sum(len(p) for p in printed)
        out[CHECKS[1]] = share(right, total)
        why[CHECKS[1]] = f"{right} of {total} printed notes at the right pitch in the right bar; {exact} ({share(exact, total)}%) also exact in rhythm; {count} read"
        out[CHECKS[6]] = share(own, own + other) if len(printed) > 1 else None
        why[CHECKS[6]] = f"{other} notes on another staff"
        out[CHECKS[7]] = share(right, line)
        why[CHECKS[7]] = f"{line - right} notes on the right line or space with the wrong sharp, flat or natural"
        out[CHECKS[8]] = share(numbered, cells)
        out[CHECKS[9]] = share(full, cells)
        out[CHECKS[11]] = share(r_good, r_all)
        why[CHECKS[11]] = f"{r_good} right, {sum(len(b['rests']) for p in printed for b in p)} printed, {sum(len(b['rests']) for p in read for b in p)} read"
        extra = {"exact": share(exact, total), "perfect_bars": cells - len(wrong), "bars_all_staffs": cells}
        # a clef change is right when its bar lines up with the printed bar
        back = {j + 1: i + 1 for i, j in where.items()}
        if page.get("lower_piece_only") and back:
            first = min(back)  # the app's bar where the graded piece starts; the clef it is under opens it
            clefs = [[(1, [c for b, c in seen if b <= first][-1:] and [c for b, c in seen if b <= first][-1])] + [(b, c) for b, c in seen if b > first] for seen in clefs]
        clefs = [[(1 if b <= 1 else back.get(b, back.get(b - 1, b - 1) + 1), c) for b, c in seen] for seen in clefs]  # the opening clef belongs to printed bar 1, even when bar 1 itself was not read
    else:
        count = sum(len(b["notes"]) for p in read for b in p)
        out[CHECKS[1]] = max(0.0, round(100 * (1 - abs(count - page["notes"]) / page["notes"]), 1))
        why[CHECKS[1]] = f"count only: {count} read, {page['notes']} printed"
        lengths = [b["length"] for p in read for b in p]
        printed_lengths = page.get("lengths") or [4] * max(len(lengths), page["bars"])  # in quarter notes
        full = common(printed_lengths, lengths, lambda x, y: abs(x - y) < 0.03)
        out[CHECKS[9]] = share(full, max(len(lengths), page["bars"])); why[CHECKS[9]] = f"{full} of {len(lengths)} bars read hold as many beats as printed"
        for c in (6, 7, 8, 11): out[CHECKS[c]] = None
        wrong, extra = [], {}
    hits = sum(common(w, g, lambda x, y: x == y) for w, g in zip(page["clefs"], clefs))
    out[CHECKS[4]] = share(hits, sum(max(len(w), len(g)) for w, g in zip(page["clefs"], clefs + [[]] * len(page["clefs"]))))
    why[CHECKS[4]] = f"read {clefs}, printed {page['clefs']}"

    out[CHECKS[10]] = 100.0 if len(parts) == page["staves"] else 0.0
    why[CHECKS[10]] = f"{len(parts)} read, {page['staves']} printed"
    shown, want = app_chords(result), CHORDS[name]
    if not any(want):
        out[CHECKS[5]] = None if not shown else 0.0
        why[CHECKS[5]] = f"none printed, {len(shown)} read"
    else:
        flat = [(i, chord_name(c)) for i, bar in enumerate(want, 1) for c in bar]
        names = common(flat, shown, lambda x, y: x[1] == y[1])
        placed = common(flat, [((back.get(b, 0)), c) for b, c in shown], lambda x, y: x == y)
        out[CHECKS[5]] = share(placed, max(len(flat), len(shown)))
        why[CHECKS[5]] = f"{len(flat)} printed, {len(shown)} read, {names} right names in order, {placed} also in the right bar"
    return {"grades": {c: out[c] for c in CHECKS}, "why": why, "note": page.get("note", ""), **extra}, wrong


def short(bar):
    return " ".join(f"{n}:{round(d, 2):g}" for _, n, d in bar["notes"]) + (f"  rests {bar['rests']}" if bar["rests"] else "")


if __name__ == "__main__":
    first_song = "--first-song" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--first-song"]
    folder = ROOT / ".data" / "grading" / args[0]
    results, show = {}, args[1:]
    for file in sorted(folder.glob("*.json")):
        if file.stem in ("grades", "bugs", "chat"):
            continue
        data = json.loads(file.read_text())
        if "musicxml" not in data:
            results[file.stem] = {"failed": str(data.get("detail") or data)[:300], "status": data.get("grading", {}).get("status")}
            continue
        result, wrong = grade(file.stem, data, first_song)
        results[file.stem] = {**result, "seconds": data.get("grading", {}).get("seconds")}
        if file.stem in show:
            for staff, bar, at, want, got in wrong:
                print(f"{file.stem} {staff} bar {bar} (app bar {at})\n   page {short(want)}\n   app  {short(got)}")
    (folder / "grades.json").write_text(json.dumps(results, indent=1))
    cell = lambda v: "–" if v is None else f"{v:g}"
    lines = ["| Photo | " + " | ".join(c.split(" ", 1)[0] for c in CHECKS) + " | exact notes | perfect bars | seconds |", "|---" * (len(CHECKS) + 4) + "|"]
    for name, r in results.items():
        if "failed" in r:
            lines.append(f"| {name} | " + " | ".join(["failed"] * len(CHECKS)) + f" | | | {r['failed'][:80]} |")
        else:
            lines.append(f"| {name} | " + " | ".join(cell(r["grades"][c]) for c in CHECKS) + f" | {cell(r.get('exact'))} | {r.get('perfect_bars', '–')}/{r.get('bars_all_staffs', '–')} | {r["seconds"] or 0:.0f} |")
    (folder / "grades.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
