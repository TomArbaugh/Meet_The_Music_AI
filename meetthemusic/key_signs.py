"""Sharps and flats of the key that the note reader forgot.

homr reports a real natural and a forgotten flat (or sharp) the same way: a plain note. On pages that print the key signature on the
first line only it forgets the key on later lines. For each line of music, in this order:
  1. scan the picture for a sign (natural, sharp or flat) printed just left of each note;
  2. apply the key signature to every plain note;
  3. go back and restore each natural that step 2 erased: a plain note with a sign printed at it, the same note later in that bar,
     and a note tied over the bar line from it.

Used by homr_run.py inside homr's process, so nothing here imports the rest of the app.
"""
from __future__ import annotations

SHARPS, FLATS = "FCGDAEB", "BEADGCF"
PLAIN = ("_", ".", "")  # homr's marks for a note with no sharp, flat or natural
_BOTTOM_LINE = {"clef_F4": 19, "clef_G2": 31, "clef_C3": 25, "clef_C4": 23}  # the note on the lowest staff line, counted in steps from C0 = 1
INK = 0.1  # share of the space left of a note that homr marked as a sign; measured: 0.22 and up with a sign, 0.004 and under without


def altered(sharps: int) -> dict[str, str]:
    """The notes a key signature changes, and homr's mark for the change."""
    return dict.fromkeys(SHARPS[:sharps], "#") if sharps > 0 else dict.fromkeys(FLATS[:-sharps], "b")


def _step(pitch: str) -> int:
    return int(pitch[1:]) * 7 + "CDEFGAB".index(pitch[0]) + 1


def _is_note(s) -> bool:
    return s.rhythm.startswith("note") and s.pitch[:1] in "ABCDEFG" and s.pitch[1:].isdigit()


def _pair(want: list[int], have: list[int]) -> dict[int, int]:
    """Matches the notes read (their height on the staff) to the noteheads found in the picture, both left to right."""
    best = [[0.0] * (len(have) + 1) for _ in range(len(want) + 1)]
    for a, w in enumerate(want):
        for b, h in enumerate(have):
            fit = 1 if w == h else 0.4 if abs(w - h) == 1 else -1
            best[a + 1][b + 1] = max(best[a][b] + fit, best[a][b + 1], best[a + 1][b])
    a, b, pairs = len(want), len(have), {}
    while a and b:
        if best[a][b] == best[a - 1][b]:
            a -= 1
        elif best[a][b] == best[a][b - 1]:
            b -= 1
        else:
            a, b = a - 1, b - 1
            pairs[a] = b
    return pairs


def scan_signs(symbols: list, clef: str, staff, heads: list, ink) -> set[int]:
    """Step 1: the places in `symbols` of the notes with a sign printed just left of them. `heads` are the (centre, size) of the
    noteheads homr found on the page, `ink` its map of clefs, key signatures and accidentals."""
    unit = staff.average_unit_size

    def lines(x: float) -> list[float]:
        return min(staff.grid, key=lambda p: abs(p.x - x)).y

    mine = []
    for (x, y), size in heads:
        if staff.min_x - unit <= x <= staff.max_x + unit and min(size) > 0.45 * unit:
            top, bottom = lines(x)[0], lines(x)[-1]
            if top - 3.5 * unit <= y <= bottom + 3 * unit:
                mine.append((x, y, round((bottom - y) / ((bottom - top) / 8))))
    mine.sort()
    places, heights = [], []
    for i, s in enumerate(symbols):
        if s.rhythm.startswith("clef"):
            clef = s.rhythm
        elif _is_note(s) and clef in _BOTTOM_LINE:
            places.append(i)
            heights.append(_step(s.pitch) - _BOTTOM_LINE[clef])
    found = set()
    for n, h in _pair(heights, [m[2] for m in mine]).items():
        x, y, _ = mine[h]
        left = ink[max(int(y - 1.3 * unit), 0) : int(y + 1.3 * unit), max(int(x - 2.3 * unit), 0) : max(int(x - 0.75 * unit), 0)]
        if left.size and (left > 0).mean() > INK:
            found.add(places[n])
    return found


def restore_key(symbols: list, signs: set[int], sharps: int, held: str | None = None) -> tuple[list, str | None, int, int]:
    """Steps 2 and 3 for one line. `held`: a natural note tied over from the line before. Returns the line, the natural still held at
    its end, how many notes the key was put back on, and how many naturals were restored."""
    out, changed = list(symbols), set()
    key = altered(sharps)
    for i, s in enumerate(symbols):  # 2: the key, on every plain note
        if i and s.rhythm.startswith("keySignature_") and changed_key(symbols, i):
            key = altered(int(s.rhythm.split("_")[1]))
        if _is_note(s) and s.lift in PLAIN and s.pitch[0] in key:
            out[i] = s.change_lift(key[s.pitch[0]])
            changed.add(i)
    natural: set[str] = set()
    first, restored = True, 0
    for i, s in enumerate(symbols):  # 3: the naturals it erased
        if "barline" in s.rhythm or s.rhythm.startswith("repeat"):
            natural, first = set(), True
        if not _is_note(s):
            continue
        plain = s.lift in PLAIN or s.lift == "N"
        keep = plain and (i in signs or s.lift == "N" or s.pitch in natural or (first and held == s.pitch))
        if keep:
            natural.add(s.pitch)
            if i in changed:
                out[i] = s.change_lift("N")
                restored += 1
        else:
            natural.discard(s.pitch)
        held, first = s.pitch if keep else None, False
    return out, held, len(changed) - restored, restored


def changed_key(symbols: list, i: int) -> bool:
    """Whether the key signature at `i` comes after a note: a new key inside the line, not the one the line opens with."""
    return any(s.rhythm.startswith(("note", "rest")) for s in symbols[:i])
