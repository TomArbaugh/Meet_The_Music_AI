"""Open the Soggy Notes to play an interval or a modal pattern.

The Soggy Notes (Soggy_Notes_JAVA, deployed at soggynotes.com) is embedded in a pop-up. It reads its settings from
the page address (?key=D&pattern=arpeggio&modes=1,4,5&play=true) and from "ear-trainer:configure" messages, and only
accepts either when the embedding site is on its own allow-list.

The chat model never builds that address. It only says what the person asked for (the guard's `soggy_*` fields); this
module checks every value against what the Soggy Notes understands and builds the address itself, so nothing the
model or the person types can put anything else into the URL.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode, urlsplit

CHROMATIC = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT_TO_SHARP = {"DB": "C#", "EB": "D#", "GB": "F#", "AB": "G#", "BB": "A#", "CB": "B", "FB": "E", "E#": "F", "B#": "C"}
MODE_NAMES = ["Ionian", "Dorian", "Phrygian", "Lydian", "Mixolydian", "Aeolian", "Locrian"]
INTERVAL_KINDS = {"major": (2, 3, 6, 7), "minor": (2, 3, 6, 7), "perfect": (4, 5)}
PATTERNS = ("interval", "scale", "arpeggio")
MAX_ITEMS = 8


# An interval's notes are played one after the other, and a mode's all together, unless the person's own words ask otherwise.
_SEPARATE = re.compile(r"\b(separate(?:ly)?|one (?:note )?(?:at a time|by one|after (?:the other|another))|note by note|in (?:sequence|order|turn)|broken|melodic(?:ally)?)\b", re.I)
_TOGETHER = re.compile(r"\b(together|simultaneous(?:ly)?|same time|at once|harmonic(?:ally)?|as a chord|block chord)\b", re.I)


_MODE_TALK = re.compile(r"\b(modes?|modal|" + "|".join(MODE_NAMES) + r")\b", re.I)


def asks_about_modes(message: str) -> bool:
    return bool(_MODE_TALK.search(message))


def asked_together(message: str) -> bool:
    return bool(_TOGETHER.search(message))


def asks_why(message: str) -> bool:
    return bool(re.search(r"\b(?:why|how come|how (?:do|did|can|does)|explain|what makes)\b", message, re.I))


def asked_separate(message: str) -> bool:
    return bool(_SEPARATE.search(message))


_OFFER = re.compile(r"I can play (?:that|those|the) measures?(?:\(s\))?\b.{0,20}so you can hear (?:it|them)\.\s*$")
_YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|do it|play (?:it|them|that|those|the measures?))\b", re.I)


# Said with every answer about the modes of a piece.
ESTIMATE = "These modes are high-level estimates, meant to help you see the shape of the song."
_APP_WROTE = ("The intervals include:", "That is a tritone!", "Those are the same note", "Going by the root of the chord on each downbeat", "so I can't name a mode there", "so I went by the note each bar rests on", " arpeggio in the key of ", ESTIMATE)


def about_this_piece(message: str) -> bool:
    return bool(re.search(r"\b(?:song|piece|tune|music|page|here|bars?|measures?|melody|they|these|those|it|you)\b", message, re.I))


def accepts_measure(message: str, last_reply: str) -> bool:
    """A yes to the app's own offer to play the measure an octave or a tritone is in."""
    return bool(_OFFER.search(last_reply) and _YES.search(message))


def app_wrote(reply: str) -> bool:
    """Whether the app worked out (part of) this reply from the notes, so the chat model doesn't take it back as its own guess."""
    return any(words in reply for words in _APP_WROTE)


def describe_chord(title: str, key: str, mode: int) -> str:
    return f"{title} is the {MODE_NAMES[mode - 1]} arpeggio in the key of {key}."


def modes_named(message: str) -> list[int]:
    """The modes the person actually wrote, in the order they wrote them: names ("Dorian"), or "mode 4" / "modes 1, 4 and 5"."""
    found: list[tuple[int, int]] = [(m.start(), i + 1) for i, name in enumerate(MODE_NAMES) for m in re.finditer(rf"\b{name}\b", message, re.I)]
    for m in re.finditer(r"\bmodes?\s+((?:[1-7](?:\s*(?:,|and|&)\s*)?)+)", message, re.I):
        found += [(m.start(1) + d.start(), int(d.group())) for d in re.finditer(r"[1-7]", m.group(1))]
    return list(dict.fromkeys(n for _, n in sorted(found)))


# ---- modes of a key ---------------------------------------------------------------------------------------------
# Soggy Notes numbers the modes of a KEY by degree: in F, mode 1 is F Ionian, 2 is G Dorian, 3 is A Phrygian, 4 is B-flat
# Lydian, 5 is C Mixolydian, 6 is D Aeolian, 7 is E Locrian. They are all the notes of F major, starting on each degree.
DEGREE_STEPS = (0, 2, 4, 5, 7, 9, 11)
# Soggy Notes only knows sharps (D#), but musicians say E-flat major. Keys keep their proper spelling everywhere here, and are
# turned into sharps by clean_key only for what is sent to Soggy Notes. These are the major keys that exist on paper (at most
# seven sharps or flats); any other spelling, such as D# major, is written as the key that sounds the same.
MAJOR_KEYS = ("C", "G", "D", "A", "E", "B", "F#", "C#", "F", "Bb", "Eb", "Ab", "Db", "Gb", "Cb")
_PITCH = re.compile(r"\b([A-G])([#\-b]*)\d")
_LETTER = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_LENGTH = {"w": 4.0, "h": 2.0, "q": 1.0, "8th": 0.5, "16th": 0.25, "32nd": 0.125, "64th": 0.0625}
_TONIC_MODE = re.compile(r"\b([A-G][#b♯♭]?)\s+(" + "|".join(MODE_NAMES) + r")\b", re.I)


def clean_note(raw: str) -> str | None:
    """'e♭' -> 'Eb': a note as the person spelled it, or None if it isn't one."""
    note = raw.strip().replace("♯", "#").replace("♭", "b")
    note = note[:1].upper() + note[1:].lower()
    return note if re.fullmatch(r"[A-G][#b]?", note) else None


def _pc(note: str) -> int:
    return _pitch_class(note[0], note[1:])


def _spell(letter: str, pc: int) -> str:
    """The note on `letter` that sounds as `pc`: ("E", 3) -> "Eb", ("E", 5) -> "E#"."""
    off = (pc - _LETTER[letter] + 6) % 12 - 6
    return letter + ("#" * off if off > 0 else "b" * -off)


def major_key(note: str) -> str:
    """The major key on `note`, as it is written on paper: "Eb" -> "Eb", "D#" -> "Eb", "F#" -> "F#", "Gb" -> "Gb"."""
    return note if note in MAJOR_KEYS else next(k for k in reversed(MAJOR_KEYS) if _pc(k) == _pc(note) and k != "Cb")


def _letter_up(note: str, steps: int) -> str:
    return "CDEFGAB"[("CDEFGAB".index(note[0]) + steps) % 7]


def degree_name(key: str, degree: int) -> str:
    """The note on a degree of a major key, one letter per degree: 4 of F is Bb, 7 of F# is E#."""
    return _spell(_letter_up(key, degree - 1), (_pc(key) + DEGREE_STEPS[degree - 1]) % 12)


def mode_names_in(key: str, modes: list[int]) -> list[str]:
    """['D Aeolian', 'A Phrygian'] for key F and modes [6, 3]."""
    return [f"{degree_name(major_key(key), n)} {MODE_NAMES[n - 1]}" for n in modes]


def tonic_modes(message: str) -> tuple[str, list[int]] | None:
    """"D Dorian" written out means the mode that STARTS on D, which is the 2nd mode of C: (key "C", [2]). Only the
    modes that share the first one's key are kept, since the Soggy Notes plays one key at a time."""
    found = []
    for m in _TONIC_MODE.finditer(message):
        tonic, name = clean_note(m.group(1)), m.group(2).lower()
        n = next(i + 1 for i, x in enumerate(MODE_NAMES) if x.lower() == name)
        if tonic:
            found.append((major_key(_spell(_letter_up(tonic, 1 - n), (_pc(tonic) - DEGREE_STEPS[n - 1]) % 12)), n))
    if not found:
        return None
    key = found[0][0]
    return key, list(dict.fromkeys(n for k, n in found if _pc(k) == _pc(key)))


def _pitch_class(letter: str, accidentals: str) -> int:
    return (_LETTER[letter] + accidentals.count("#") - accidentals.count("-") - accidentals.count("b")) % 12


def _centre(text: str) -> int | None:
    """The note a bar rests on: the pitch that sounds longest in it (the first of equals)."""
    totals: dict[int, float] = {}
    for item in text.split(","):
        pitches = [_pitch_class(m.group(1), m.group(2)) for m in _PITCH.finditer(item)]
        words = item.split()
        if not pitches or not words:
            continue
        last = words[-1]
        weight = _LENGTH.get(last.rstrip("."), 1.0) * (1.5 ** (len(last) - len(last.rstrip("."))))
        for pc in pitches:
            totals[pc] = totals.get(pc, 0.0) + weight
    return max(totals, key=totals.get) if totals else None


def relative_major(tonic: str) -> str:
    """The major key with the same notes as a minor one: "D" -> "F", "Eb" -> "Gb", "D#" -> "F#"."""
    return major_key(_spell(_letter_up(tonic, 2), (_pc(tonic) + 3) % 12))


def same_notes(tonic: str) -> str:
    return f"{relative_major(tonic)} major, which has the same notes as {tonic} minor"


# A key as people write it. Capital letters only, so "in a way" doesn't count, unless "minor" or "major" follows ("in d minor";
# never a lone "a", as in "in a minor key"). "A minor third" is an interval, not a key.
_NOTE = r"(?:[A-G]|[b-g](?=(?:[#b♯♭]|[ -](?:flat|sharp))?[ -]+(?:minor|major)\b))(?:[#b♯♭]|[ -](?:flat|sharp)\b)?"
_MINOR = r"[ -]*(?:natural )?(?:minor|min|m)\b(?! *(?:2nd|3rd|6th|7th|second|third|sixth|seventh|[2367]))"
_KEY_SAID = re.compile(rf"\b(?:in|key of|from|on|[Mm]odes?(?: [1-7](?:(?:,| and| &|,? ?)* ?[1-7])*)? of)\s+(?:the key of\s+)?(?P<note>{_NOTE})(?:(?P<minor>{_MINOR})|(?![A-Za-z]))"
                       rf"|\b(?P<note2>{_NOTE})(?P<minor2>{_MINOR})(?= modes?\b)")
_MINOR_KEY = re.compile(rf"\b(?P<note>{_NOTE}){_MINOR}(?! *(?:chord|triad))")
_ALL_MODES = re.compile(rf"\b[Mm]odes (?:of|in|from) (?:the key of )?{_NOTE}(?:{_MINOR}| major\b|(?![A-Za-z]))|\b{_NOTE}(?:{_MINOR}| major) modes\b")


def _said_note(text: str) -> str:
    return clean_note(re.sub(r"[ -]flat$", "b", re.sub(r"[ -]sharp$", "#", text)))


def key_named(message: str) -> tuple[str, str | None] | None:
    """The key the person wrote ("bars 1-3 in F", "key of Bb", "this song is in D minor"), as the major key its modes are counted
    in, and the minor key's own note if it was minor: ("F", None), ("F", "D")."""
    m = _KEY_SAID.search(message)
    if not m:
        return None
    note = _said_note(m["note"] or m["note2"])
    return (relative_major(note), note) if m["minor"] or m["minor2"] else (major_key(note), None)


def key_in_message(message: str) -> str | None:
    named = key_named(message)
    return named[0] if named else None


def asks_for_every_mode(message: str) -> bool:
    """"Play the modes of D minor": the key's own seven modes, not the ones a piece uses."""
    return bool(_ALL_MODES.search(message)) and not modes_named(message)


def tonic_of(estimated_key: str | None) -> str | None:
    return clean_note(estimated_key.split()[0].replace("-", "b")) if estimated_key else None


def home_major_of(estimated_key: str | None) -> tuple[str, str] | None:
    """The major key whose notes the modes are counted against, and a plain phrase for the reply. A minor key counts in its
    relative major (D minor -> F), because D Aeolian is mode 6 of F. ("D minor" is not "D major".)"""
    tonic = tonic_of(estimated_key)
    if not tonic:
        return None
    if estimated_key.split()[1:2] == ["minor"]:
        return relative_major(tonic), f"{same_notes(tonic)}, the key I estimated"
    return major_key(tonic), f"{major_key(tonic)} major, the key I estimated"


def bar_modes(measure_text: list[str], bars: list[int | str], key: str) -> list[tuple[int, int]]:
    """(bar, mode) for each chosen bar that rests on a note of `key`. A bar's mode is the degree of the key it rests on (its
    longest-sounding note): a bar resting on D in F is mode 6, on A is mode 3. A bar resting on a note outside the key is
    skipped. No bars chosen means the whole page."""
    by_number = {}
    for line in measure_text:
        head, _, rest = line.partition(":")
        if head[:1] == "m" and head[1:].isdigit():
            by_number[int(head[1:])] = rest
    wanted = [b for b in bars if isinstance(b, int)] or sorted(by_number)
    if "last" in bars and by_number:
        wanted.append(max(by_number))
    root = _pc(key)
    degree = {(root + step) % 12: i + 1 for i, step in enumerate(DEGREE_STEPS)}
    out = []
    for number in wanted:
        centre = _centre(by_number.get(number, ""))
        if centre in degree:
            out.append((number, degree[centre]))
    return out


def modes_in_bars(measure_text: list[str], bars: list[int | str], key: str) -> list[int]:
    return list(dict.fromkeys(mode for _, mode in bar_modes(measure_text, bars, key)))


def describe_bar_modes(pairs: list[tuple[int, int]], key: str) -> str:
    """"Bars 1-3 rest on D (mode 6 of F, D Aeolian). Bar 4 rests on C (mode 5 of F, C Mixolydian)." for the chat model."""
    groups: list[list] = []
    for bar, mode in pairs:
        if groups and groups[-1][2] == mode and groups[-1][1] == bar - 1:
            groups[-1][1] = bar
        else:
            groups.append([bar, bar, mode])
    parts = []
    for first, last, mode in groups:
        name = mode_names_in(key, [mode])[0]
        where = f"Bar {first}" if first == last else f"Bars {first}-{last}"
        parts.append(f"{where} {'rests' if first == last else 'rest'} on {name.split()[0]} (mode {mode} of {key} major, {name})")
    return ". ".join(parts) + "."


def chord_modes(chords: list[tuple[int | None, str, list[str]]], bars: list[int | str], key: str, last: int) -> tuple[dict[int, list[tuple[int, str]]], list[tuple[int, str]]]:
    """The mode of each measure, from the root of the chord on its downbeat, when every note of that chord is in `key`: F-7 in
    Eb is mode 2, F Dorian. `chords`: (measure, symbol, notes) in order; a measure's first chord is the one on its downbeat, and
    a measure with none keeps the chord before it. Returns {mode: [(measure, symbol)]} in order of appearance, and the measures
    whose downbeat chord isn't in the key."""
    downbeat: dict[int, tuple[str, list[str]]] = {}
    ending: dict[int, tuple[str, list[str]]] = {}
    for measure, symbol, notes in chords:
        if measure is not None:
            downbeat.setdefault(measure, (symbol, notes))
            ending[measure] = (symbol, notes)
    if not downbeat:
        return {}, []
    last = max(last, *downbeat)
    wanted = [b for b in bars if isinstance(b, int)] + ([last] if "last" in bars else []) or list(range(min(downbeat), last + 1))
    degree = {(_pc(key) + step) % 12: i + 1 for i, step in enumerate(DEGREE_STEPS)}
    found: dict[int, list[tuple[int, str]]] = {}
    outside: list[tuple[int, str]] = []
    for number in dict.fromkeys(wanted):
        before = [m for m in ending if m < number]
        symbol, notes = downbeat.get(number) or (ending[max(before)] if before and number <= last else ("", []))
        root = clean_note((re.match(r"[A-Ga-g][#b♯♭]?", symbol) or [""])[0])
        if not root:
            continue
        read = [_read_note(n) for n in notes]
        if read and all(read) and all(_pc(n[0]) in degree for n in read) and _pc(root) in degree:
            found.setdefault(degree[_pc(root)], []).append((number, symbol))
        else:
            outside.append((number, symbol))
    return found, outside


def _measures(numbers: list[int]) -> str:
    """[1, 2, 3, 7] -> "measures 1-3 and 7"."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    words = [str(a) if a == b else f"{a}-{b}" for a, b in runs]
    return f"measure{'s' if len(numbers) > 1 else ''} " + (", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1 else words[0])


def _key_hint(key: str, said_key: bool, basis: str) -> str:
    if said_key:
        return f" I counted in {basis}." if basis else ""
    return f" I counted in {basis or f'{key} major, the key I estimated'}; if the song is in another key, tell me (\"in F\") and ask again."


def summarize_chord_modes(found: dict[int, list[tuple[int, str]]], outside: list[tuple[int, str]], key: str, said_key: bool, basis: str = "") -> str:
    """The reply itself for "what modes are in ..." when the page has chord symbols."""
    lines = []
    for mode, places in found.items():
        symbols = list(dict.fromkeys(s for _, s in places))
        lines.append(f"- **{mode_names_in(key, [mode])[0]}** (mode {mode} of {key} major) at {_measures([n for n, _ in places])}: {', '.join(symbols)}")
    text = f"Going by the root of the chord on each downbeat, when that chord is in the key of {key} major:\n" + "\n".join(lines)
    if not found:
        many = len(outside) > 1
        text = f"{', '.join(f'{s} (measure {n})' for n, s in outside)}, on the downbeat{'s' if many else ''}, {'are' if many else 'is'} not in the key of {key} major, so I can't name a mode there."
    elif outside:
        text += f"\n\nNot in the key, so I gave no mode: {', '.join(f'{s} (measure {n})' for n, s in outside)}."
    return text + "\n\n" + (ESTIMATE + _key_hint(key, said_key, basis) if found else _key_hint(key, said_key, basis).strip()).strip()


def summarize_bar_modes(pairs: list[tuple[int, int]], key: str, whole_page: bool, said_key: bool, basis: str = "") -> str:
    """The same for a page with no chord symbols: worked out from the notes, so nothing is left for a model to invent."""
    why = "This page has no chord symbols I can place, so I went by the note each bar rests on (its longest-sounding note)."
    if whole_page:
        counts: dict[int, int] = {}
        for _, mode in pairs:
            counts[mode] = counts.get(mode, 0) + 1
        lines = [f"- {mode_names_in(key, [m])[0]} (mode {m} of {key} major): {n} bar{'s' if n != 1 else ''}"
                 for m, n in sorted(counts.items(), key=lambda kv: -kv[1])]
        body = f"{why} The {len(pairs)} bars I could place fall into:\n" + "\n".join(lines) + "\n\n"
    else:
        body = f"{why} {describe_bar_modes(pairs, key)}"
    return (body.rstrip(" ") + ("" if body.endswith("\n\n") else " ") + ESTIMATE + _key_hint(key, said_key, basis)).strip()


def clean_key(raw: str) -> str | None:
    key = raw.strip().upper().replace("♯", "#").replace("♭", "B")
    key = FLAT_TO_SHARP.get(key, key)
    return key if key in CHROMATIC else None


def clean_mode(raw: str) -> int | None:
    text = raw.strip().lower()
    if text.isdigit():
        return int(text) if 1 <= int(text) <= 7 else None
    return next((i + 1 for i, name in enumerate(MODE_NAMES) if name.lower() == text), None)


def clean_interval(raw: str) -> str | None:
    """'major 3rd', 'Perfect-5', 'minor 7' -> 'major-3'. None for anything the Soggy Notes doesn't have (tritone, octave...)."""
    m = re.match(r"^\s*(major|minor|perfect)[\s-]*([2-7])", raw, re.I)
    if not m:
        return None
    kind, size = m.group(1).lower(), int(m.group(2))
    return f"{kind}-{size}" if size in INTERVAL_KINDS[kind] else None


# The app ends the reply with this question itself. Soggy Notes opens only on a yes, and the first time it says what it is.
WHAT_IT_IS = "Soggy Notes is an ear-training site with a piano keyboard on screen. It plays intervals, scales and arpeggios in any key, and you can change the key yourself."


def offer(earlier_replies: list[str], several: bool = False, how: str = "") -> str:
    ask = f"Would you like me to open Soggy Notes so you can hear {'them' if several else 'it'}{' ' + how if how else ''} and play around with the key?"
    return ask if any("open Soggy Notes" in r for r in earlier_replies) else f"{WHAT_IT_IS} {ask}"


_BY_HALF_STEPS = {1: "minor-2", 2: "major-2", 3: "minor-3", 4: "major-3", 5: "perfect-4", 7: "perfect-5", 8: "minor-6", 9: "major-6", 10: "minor-7", 11: "major-7"}
# Soggy Notes plays the 1-3-5-7 chord of each mode, so a seventh chord is the mode it belongs to.
_CHORD_MODES = ((re.compile(r"(?:(?i:maj|ma)|M|Δ|\^)7|Δ"), 1), (re.compile(r"7"), 5), (re.compile(r"(?:-|m|(?i:min|mi))7"), 2),
                (re.compile(r"ø7?|(?:-|m|(?i:min|mi))7\(?b5\)?"), 7))


_COUNT = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh")
_NTH = {2: "2nd", 3: "3rd", 4: "4th", 5: "5th", 6: "6th", 7: "7th"}


def _read_note(raw: Any) -> tuple[str, int | None] | None:
    """"Cb4" -> ("Cb", its height in half steps); the height is None when no octave is given."""
    m = re.fullmatch(r"([A-G])(##?|bb?)?(-?\d)?", str(raw).strip().replace("♯", "#").replace("♭", "b"))
    if not m:
        return None
    signs = m[2] or ""  # Cb4 is written in octave 4 but sounds below C4, so the height isn't taken from the pitch class
    return m[1] + signs, int(m[3]) * 12 + _LETTER[m[1]] + signs.count("#") - signs.count("b") if m[3] else None


def _interval_name(low: str, high: str) -> str:
    """"minor 3rd"; and when the notes are spelled as another size, "minor 6th by ear, written as a 5th"."""
    size = ("CDEFGAB".index(high[0]) - "CDEFGAB".index(low[0])) % 7 + 1
    steps = (_pc(high) - _pc(low)) % 12
    if steps == 6:
        return "tritone"
    kind, number = _BY_HALF_STEPS[steps].split("-")
    name = f"{kind} {_NTH[int(number)]}"
    return name if size == int(number) or size not in _NTH else f"{name} by ear, written as a {_NTH[size]}"


def best_mode(root: str, notes: list[str], home: str | None) -> tuple[str, int, str, list[str]]:
    """The mode on `root` that holds the most of `notes`: (its name, its number, its major key, any others that fit as well).
    When several fit equally, the one nearest the song's own key wins (fewest sharps or flats apart)."""
    wanted = {_pc(n) for n in notes}
    around = [0, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10, 5]  # the circle of fifths
    found = []
    for n in range(1, 8):
        parent = major_key(_spell(_letter_up(root, 1 - n), (_pc(root) - DEGREE_STEPS[n - 1]) % 12))
        fits = len(wanted & {(_pc(parent) + step) % 12 for step in DEGREE_STEPS})
        apart = (around.index(_pc(parent)) - around.index(_pc(home or parent))) % 12
        found.append((-fits, min(apart, 12 - apart), n, parent))
    found.sort()
    names = [mode_names_in(parent, [n])[0] for _, _, n, parent in found]
    return names[0], found[0][2], found[0][3], [name for name, f in zip(names[1:], found[1:]) if f[0] == found[0][0]]


def _several_notes(notes: list[str], heights: list[int | None], home: str | None) -> tuple[str, dict[str, Any] | None]:
    """Three or more notes: each one is played against the lowest (the root), and the app itself says that is what it is doing."""
    at = heights.index(min(heights)) if None not in heights else 0  # with no octaves (a chord symbol) the first is the root
    root, names, intervals, lines = notes[at], [notes[at]], [], []
    repeats = False
    for i, note in enumerate(notes):
        if i == at or _pc(note) in {_pc(n) for n in names}:
            repeats = repeats or i != at and _pc(note) == _pc(root) and heights[i] != heights[at]
            continue
        names.append(note)
        steps = (_pc(note) - _pc(root)) % 12
        wide = heights[i] is not None and heights[i] - heights[at] > 12
        missing = "" if steps != 6 else " (Soggy Notes can't play this one)"
        lines.append(f"- Root to {_COUNT[len(lines)]} harmony: {root} to {note}, {_interval_name(root, note)}{', plus an octave' if wide else ''}{missing}")
        if steps != 6:
            intervals.append(_BY_HALF_STEPS[steps])
    if len(intervals) > MAX_ITEMS or not intervals:
        return "Soggy Notes can't play that set of notes.", None
    mode, number, parent, others = best_mode(root, names, home)
    inside = sum((_pc(n) - _pc(parent)) % 12 in DEGREE_STEPS for n in names)
    fit = f"Together, these notes fit best into **{mode}**, mode {number} of {parent} major."
    if inside < len(names):
        fit += f" {inside} of the {len(names)} notes are in it."
    elif others:
        kinds = [name.split()[1] for name in others]
        fit += (f" They also fit {' and '.join(kinds)}" if len(kinds) < 3 else " So few notes fit other modes too") + (f"; I chose the one closest to this song's key, {home} major." if home else ".")
    fit += " That mode is a high-level estimate."
    say = (f"I took each note against the root, {root}{' (the lowest note)' if None not in heights else ''}. The intervals include:\n"
           + "\n".join(lines) + (f"\n\n{root} also comes back in another octave, which I left out." if repeats else "") + f"\n\n{fit}")
    title = f"{root} to {', '.join(names[1:])}"
    return f"each note against the root: {title}", {"pattern": "interval", "key": _soggy_note(root), "intervals": intervals, "modes": [], "title": title, "say": say}


def _tritone(raw: dict[str, Any]) -> dict[str, Any]:
    """Soggy Notes has no tritone, so nothing opens: this is the whole reply."""
    count = _measure_count(raw)
    offer = f"I can play {'that measure' if count == 1 else 'those measures'} again so you can hear it." if count else "Soggy Notes doesn't have that one, so I can't play it on its own."
    return {"pattern": "", "say": f"That is a tritone! {offer}"}


def _measure_count(raw: dict[str, Any]) -> int:
    measures = raw.get("measures")
    return len(set(measures)) if isinstance(measures, list) and all(isinstance(m, int) for m in measures) else 0


def _arpeggio(root: str, mode: int, title: str) -> dict[str, Any]:
    """The arpeggio of the mode on `root`: B, mode 5 -> Mixolydian in the key of E."""
    key = major_key(_spell(_letter_up(root, 1 - mode), (_pc(root) - DEGREE_STEPS[mode - 1]) % 12))
    return {"pattern": "arpeggio", "key": key, "intervals": [], "modes": [str(mode)], "title": title}


def _seventh_chord(symbol: str, home: str | None = None) -> dict[str, Any] | None:
    """A plain seventh chord as the arpeggio of the mode it belongs to: major 7 Ionian, 7 Mixolydian, minor 7 Dorian, minor 7b5
    Locrian. The minor 7 on the relative minor of `home` (the song's major key) is Aeolian: C-7 in Eb. Its notes are the same."""
    m = re.fullmatch(r"([A-G][#b]?)([^/]*)(?:/[A-G][#b]?)?", symbol)
    mode = next((n for kind, n in _CHORD_MODES if m and kind.fullmatch(m[2])), None)
    if not mode:
        return None
    if mode == 2 and home and _pc(m[1]) == (_pc(home) + 9) % 12:
        mode = 6
    return _arpeggio(m[1], mode, m[1] + m[2])


# A seventh chord as people write or say it: "C-7", "Cmaj7", "a D minor 7 flat 5", "F# half diminished". Small letters count too,
# except where they are likelier something else: "a minor 7" (an interval) and "b7" (a flat seventh).
_ROOT = r"(?<![\w#])(?P<root>[A-G]|[c-g]|(?<=\b[Aa]n )a|b(?=b?[ -]?(?:-|m|[Mm]aj|half|Δ|ø)|b7))(?P<sign>[#b]|[ -](?:flat|sharp)\b)?"
_7TH = r"(?:7(?:th)?|(?i:seventh))"
_MINOR_7 = rf"[ -]*(?:-|m|(?i:minor|min|mi))[ -]*{_7TH}"
_SAID_CHORD = re.compile(
    rf"{_ROOT}(?:(?P<m7b5>{_MINOR_7}[ -]*\(?(?:b5|(?i:flat)[ -]*(?:5|(?i:five|fifth)))\)?|[ -]*(?:ø7?|(?i:half[ -]*dim(?:inished)?)(?:[ -]*{_7TH})?))"
    rf"|(?P<m7>{_MINOR_7})|(?P<maj7>[ -]*(?:(?:M|\^|(?i:major|maj|ma))[ -]*{_7TH}|Δ7?))|(?P<dom>7| (?i:dominant)(?: {_7TH})?| {_7TH}))"
    r"(?![\w#+]|[ (]*[b#]\d| *(?:flat|sharp|sus|alt)\b| +(?:from|above|below|up|down|interval)\b)")
_MINOR_SCALE = re.compile(r"\b(?:relative|natural)[ -]minor\b", re.I)
_NAMED = r"(?P<root>[A-G]|[b-g](?=[#b]?\b)|(?<=\b[Aa]n )a)(?P<sign>[#b]|[ -](?:flat|sharp)\b)?(?![\w#])"
_NATURAL_ON = re.compile(rf"(?<![\w#]){_NAMED} (?i:natural[ -]minor)\b|\b(?i:natural[ -]minor)(?: scale| arpeggio| chord)? (?:of|in|on|from|starting on) {_NAMED.replace('<root>', '<root2>').replace('<sign>', '<sign2>')}")
_RELATIVE_OF = re.compile(rf"\b(?i:relative[ -]minor)(?: scale| arpeggio| chord)? (?:of|to|for|in) (?:the key of )?{_NAMED}(?! ?(?:-|m\b|minor))")
_TO_HEAR = re.compile(r"\b(?:play|hear|listen to|sound(?:s|ed)?|arpeggiate)\b", re.I)
_RIGHT_BEFORE = re.compile(r"\b(?:play|hear|listen to|arpeggiate)(?: me| us)?(?: just| only)?(?: (?:the )?(?:notes|arpeggio|sound) (?:of|in|for))?(?: the| an?| that| this)?(?: chord)? *$", re.I)
_PART_OF_CHORD = re.compile(r"\b(?:intervals?|root|thirds?|fifths?|tritones?|octaves?)\b", re.I)


def _chord_root(letter: str, sign: str | None) -> str:
    sign = (sign or "").strip(" -").lower()
    return letter.upper() + {"flat": "b", "sharp": "#"}.get(sign, sign)


def named_arpeggio(message: str, home: str | None, wants_to_hear: bool) -> dict[str, Any] | None:
    """The one seventh chord, relative minor or natural minor that the message asks to hear, as part_of_bar's arguments. Read here
    from the person's own words, so that it is never another chord or key. `home`: the song's major key. `wants_to_hear`: the
    classifier saw a request to play something small; without it, the chord must come right after "play" or "hear"."""
    if asks_about_modes(message):
        return None  # they name the mode themselves
    text = message.replace("♭", "b").replace("♯", "#")
    if _MINOR_SCALE.search(text):
        if not wants_to_hear and not _TO_HEAR.search(text):
            return None
        if m := _NATURAL_ON.search(text):
            root = _chord_root(m["root"] or m["root2"], m["sign"] or m["sign2"])
            return _arpeggio(root, 6, f"{root} natural minor")
        of = _RELATIVE_OF.search(text)
        major = major_key(_chord_root(of["root"], of["sign"])) if of else home
        if not major:
            return None
        root = degree_name(major, 6)
        return _arpeggio(root, 6, f"{root} natural minor" if re.search(r"natural", text, re.I) else f"{root} minor, the relative minor of {major} major,")
    found = list(_SAID_CHORD.finditer(text))
    kinds = {"m7b5": "-7b5", "m7": "-7", "maj7": "maj7", "dom": "7"}
    chords = {_chord_root(m["root"], m["sign"]) + next(kinds[k] for k in kinds if m[k]) for m in found}
    if len(chords) != 1 or _PART_OF_CHORD.search(_SAID_CHORD.sub(" ", text)):
        return None
    if not wants_to_hear and not _RIGHT_BEFORE.search(text[:found[0].start()]):
        return None
    args = _seventh_chord(chords.pop(), home)
    return {**args, "separate": True} if args and re.search(r"\bnotes (?:of|in|from)\b", text, re.I) else args  # "the notes of the B7"


_SIZES = {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7}
_ROOTED = re.compile(rf"\b(?P<kind>major|minor|perfect)[ -](?P<size>{'|'.join(_SIZES)}) (?:up )?(?:from|on|above|over) (?:an? )?{_NAMED}", re.I)
_NOTE_TO_NOTE = re.compile(rf"(?<![A-Za-z#])([A-G])(#|b|[- ]?(?:sharp|flat)\b)?(?![A-Za-z#\d])\s*(?:(?P<down>down to)|(?:up )?to|→)\s*(?:an? )?([A-G])(#|b|[- ]?(?:sharp|flat)\b)?(?![A-Za-z#\d])")


def several_named(message: str, home: str | None, wants_to_hear: bool) -> list[dict[str, Any]]:
    """Two or more things the message asks to hear, in the order they are named, as part_of_bar's arguments: seventh chords, modes on their own
    note ("D Dorian"), intervals from a note ("a minor third from D") and pairs of notes ("C to E"). Empty when it names fewer than two, or only
    modes of one key, which Soggy Notes plays in a row by itself. Read from the person's words, like named_arpeggio."""
    text = message.replace("♭", "b").replace("♯", "#")
    if not wants_to_hear and not _TO_HEAR.search(text):
        return []
    found: list[tuple[int, dict[str, Any]]] = []

    def take(pattern: re.Pattern[str], make: Callable[[re.Match[str]], dict[str, Any] | None]) -> None:
        nonlocal text
        for m in pattern.finditer(text):
            if (args := make(m)) and args["pattern"]:
                found.append((m.start(), args))
        text = pattern.sub(lambda m: "." * len(m[0]), text)  # so nothing in it is taken for something else

    def mode(m: re.Match[str]) -> dict[str, Any] | None:
        tonic = clean_note(m[1])
        number = next(i + 1 for i, x in enumerate(MODE_NAMES) if x.lower() == m[2].lower())
        return _arpeggio(tonic, number, f"{tonic} {MODE_NAMES[number - 1]}") if tonic else None

    def interval(m: re.Match[str]) -> dict[str, Any] | None:
        name, root = clean_interval(f"{m['kind']} {_SIZES[m['size'].lower()]}"), _chord_root(m["root"], m["sign"])
        return {"pattern": "interval", "key": _soggy_note(root), "intervals": [name], "modes": [], "title": f"{name.replace('-', ' ')} from {root}"} if name else None

    def chord(m: re.Match[str]) -> dict[str, Any] | None:
        kind = next(k for k in ("m7b5", "m7", "maj7", "dom") if m[k])
        return _seventh_chord(_chord_root(m["root"], m["sign"]) + {"m7b5": "-7b5", "m7": "-7", "maj7": "maj7", "dom": "7"}[kind], home)

    take(_TONIC_MODE, mode)
    take(_ROOTED, interval)
    if not _PART_OF_CHORD.search(text):  # "the third of C7 and F7" isn't the chords
        take(_SAID_CHORD, chord)
    take(_NOTE_TO_NOTE, lambda m: named_interval(m[0]))
    asked = [args for _, args in sorted(found, key=lambda f: f[0])]
    one_key = all(a["pattern"] == "arpeggio" for a in asked) and len({_pc(a["key"]) for a in asked}) == 1 and bool(_TONIC_MODE.search(message))
    return [] if len(asked) < 2 or one_key else asked[:MAX_ITEMS]


def in_turn(first: dict[str, Any], *more: dict[str, Any]) -> dict[str, Any]:
    """Requests that play one after the other: the first, with every one of them in "steps"."""
    steps = [s for r in (first, *more) for s in r.get("steps") or [{"config": r["config"], "label": r["label"]}]][:MAX_ITEMS]
    return {**first, "steps": steps, "label": ", then ".join(s["label"] for s in steps)}


def _soggy_note(note: str) -> str:
    return CHROMATIC[_pc(note)] if len(note) > 2 else note


def part_of_bar(raw: Any, chords: dict[str, list[str]] | None = None, home: str | None = None) -> tuple[str, dict[str, Any] | None]:
    """Notes or one chord from the piece, as Soggy Notes can play them: (text for the chat model, arguments for build_request), or
    (what is wrong, None). Everything is worked out here from the notes, never taken from the model. "say" is text the app
    writes in the reply itself; with no pattern, that text is the whole reply and nothing opens. `chords`: symbol -> its notes."""
    raw = raw if isinstance(raw, dict) else {}
    notes, chord = raw.get("notes"), raw.get("chord")
    if isinstance(notes, list) and notes:
        found = [_read_note(n) for n in notes]
        if not 2 <= len(found) <= 24 or not all(found):
            return "Give two or more notes, such as [\"Cb4\", \"Eb4\"].", None
        names, heights = [n for n, _ in found], [h for _, h in found]
        different = list({_pc(n): n for n in reversed(names)}.values())
        if len(different) == 1:
            count = _measure_count(raw)
            same = "the same note" if len(set(heights)) == 1 and None not in heights else "the same note an octave apart"
            where = "measure they are" if count == 1 else "measures they are" if count > 1 else "measure(s) they are"
            return same, {"pattern": "", "say": f"Those are {same}, I can play the {where} in so you can hear them."}
        spelled = {_pc(n) for n in names}
        for symbol, members in (chords or {}).items():  # all the notes of one of the piece's seventh chords: that chord, note by note
            if len(spelled) == 4 and all(map(_read_note, members)) and {_pc(_read_note(n)[0]) for n in members} == spelled and (args := _seventh_chord(symbol, home)):
                return f"the notes of the chord {args['title']}", {**args, "separate": True}
        if len(names) > 2:
            if len(different) == 2 and (_pc(different[0]) - _pc(different[1])) % 12 == 6:
                return "a tritone", _tritone(raw)
            return _several_notes(names, heights, home)
        first = next(i for i, n in enumerate(names) if _pc(n) == _pc(names[0]))
        second = next(i for i, n in enumerate(names) if _pc(n) != _pc(names[0]))
        if None not in heights and heights[second] < heights[first]:
            first, second = second, first
        low, high = names[first], names[second]
        interval = _BY_HALF_STEPS.get((_pc(high) - _pc(low)) % 12)
        if not interval:
            return "a tritone", _tritone(raw)
        what = f"{low} to {high} ({_interval_name(low, high)})"
        return what, {"pattern": "interval", "key": _soggy_note(low), "intervals": [interval], "modes": [], "title": what}
    if isinstance(chord, str) and chord.strip():
        symbol = chord.strip().replace("♯", "#").replace("♭", "b")
        m = re.fullmatch(r"([A-G][#b]?)([^/]*)(?:/[A-G][#b]?)?", symbol)
        if args := _seventh_chord(symbol, home):
            return f"the chord {args['title']}", args
        members = [_read_note(n) for n in (chords or {}).get(symbol, [])]
        if m and len(members) > 2 and all(members):  # another kind of chord: its notes, one by one against its root
            names = sorted((n for n, _ in members), key=lambda n: _pc(n) != _pc(m[1]))
            if _pc(names[0]) == _pc(m[1]):
                return _several_notes(names, [None] * len(names), home)
        return f"{symbol[:20]} isn't a chord in this reading that Soggy Notes can play.", None
    return "Give either the notes or one chord.", None


_NAME = r"([A-G])(#|b|[- ]?(?:sharp|flat)\b)?(\d)?(?![A-Za-z#\d])"
_TWO_NOTES = re.compile(rf"(?<![A-Za-z#]){_NAME}\s*(?:(?P<down>down to)|(?:up )?to|and|-|–|→)\s*(?:an? )?{_NAME}")


def named_interval(message: str) -> dict[str, Any] | None:
    """The interval between two notes the message names ("from B to Bb"), as part_of_bar's arguments, or None. Worked out here from the notes,
    so it is never the classifier's guess. It is counted up from the first note, unless they say "down", give octaves, or name one letter
    twice: B to Bb is the half step between them, not the major seventh up. For one Soggy Notes can't play (a tritone) the pattern is ""."""
    m = _TWO_NOTES.search(message.replace("♭", "b").replace("♯", "#"))
    if not m:
        return None
    first, second = _chord_root(m[1], m[2]), _chord_root(m[5], m[6])
    if m[3] and m[7]:
        notes = [first + m[3], second + m[7]]
    else:
        half_steps_up = (_pc(second) - _pc(first)) % 12
        notes = [second, first] if m["down"] or (first[0] == second[0] and half_steps_up > 6) else [first, second]
    return part_of_bar({"notes": notes})[1]


def build_request(pattern: str, key: str, intervals: list[str], modes: list[str], together: bool, base_url: str,
                  message: str = "") -> dict[str, Any] | None:
    """What to send to the front end, or None if the request names nothing the Soggy Notes can play.

    Modes are always played as arpeggios, and only the modes written in `message` (if it names any)."""
    pattern = (pattern or "").strip().lower()
    if pattern == "scale":
        pattern = "arpeggio"
    if pattern not in PATTERNS:
        return None
    parts = urlsplit(base_url)
    if parts.scheme not in ("https", "http") or not parts.netloc:
        return None
    origin = f"{parts.scheme}://{parts.netloc}"

    note, basis = clean_note(key or "") or "C", ""
    cfg: dict[str, Any] = {"pattern": pattern}
    if pattern == "interval":
        ids = list(dict.fromkeys(i for i in (clean_interval(x) for x in intervals[:MAX_ITEMS]) if i))
        if not ids:
            return None
        cfg["intervals"] = ids
        cfg["playback"] = "all-together" if together else "sequence"
        label = f"{', '.join(i.replace('-', ' ') for i in ids)} in {note}"
    else:
        nums = modes_named(message) or list(dict.fromkeys(n for n in (clean_mode(x) for x in modes[:MAX_ITEMS]) if n))
        named = tonic_modes(message)
        if named:  # "D Dorian": the mode that starts on D, so the key is C
            note, nums = named
        elif minor := _MINOR_KEY.search(message):  # a minor key's modes are those of its relative major
            tonic = _said_note(minor["note"])
            note, basis = relative_major(tonic), same_notes(tonic)
        if asks_for_every_mode(message):
            nums = list(range(1, 8))
            note = note if basis else key_in_message(message) or note
        note = major_key(note)
        nums = nums[:MAX_ITEMS]
        if not nums:
            return None
        cfg["modes"] = nums
        if pattern == "arpeggio":
            cfg["playback"] = "all-together" if together else "sequence"
        label = ", ".join(mode_names_in(note, nums)) + (" arpeggios" if pattern == "arpeggio" else "") + f" (modes {', '.join(map(str, nums))} of {note} major)"
    cfg["key"] = clean_key(note)

    # The address says what to show; playing starts when the page says it's ready (see web/app.js), not on load.
    query = {"key": cfg["key"], "pattern": pattern}
    if "intervals" in cfg:
        query["intervals"] = ",".join(cfg["intervals"])
    if "modes" in cfg:
        query["modes"] = ",".join(str(n) for n in cfg["modes"])
    if "playback" in cfg:
        query["playback"] = cfg["playback"]
    return {"url": f"{origin}/?{urlencode(query, safe=',')}", "origin": origin, "config": {**cfg, "play": True}, "label": label, "basis": basis}
