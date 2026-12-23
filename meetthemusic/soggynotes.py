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


def asked_separate(message: str) -> bool:
    return bool(_SEPARATE.search(message))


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


def summarize_bar_modes(pairs: list[tuple[int, int]], key: str, whole_page: bool, said_key: bool, basis: str = "", together: bool = True) -> str:
    """The reply itself for "what modes are in ...": worked out from the notes, so nothing is left for a model to invent."""
    if whole_page:
        counts: dict[int, int] = {}
        for _, mode in pairs:
            counts[mode] = counts.get(mode, 0) + 1
        lines = [f"- {mode_names_in(key, [m])[0]} (mode {m} of {key} major): {n} bar{'s' if n != 1 else ''}"
                 for m, n in sorted(counts.items(), key=lambda kv: -kv[1])]
        body = f"Counting by the note each bar rests on (its longest-sounding note), the {len(pairs)} bars I could place fall into:\n" + "\n".join(lines)
    else:
        body = describe_bar_modes(pairs, key)
    if said_key:
        hint = f" I counted in {basis}." if basis else ""
    else:
        hint = f" I counted in {basis or f'{key} major, the key I estimated'}; if the song is in another key, tell me (\"in F\") and ask again."
    return f"{body}\n\nThe player is sounding the arpeggios of those modes {'together' if together else 'one note at a time'}.{hint} Want me to explain why a bar fits its mode?"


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
