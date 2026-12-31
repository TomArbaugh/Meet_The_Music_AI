"""Music theory source of truth: everything here is computed by music21, not guessed by a model.

The chat model receives this analysis as facts to explain. Chord symbols come from Claude
vision (homr does not read them); music21 parses each one and derives its Roman numeral.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from . import trace
from .notices import warn
from .logging_setup import log_event
from music21 import clef, converter, harmony, interval, key, meter, note, pitch, stream, tempo
from music21.musicxml.m21ToXml import GeneralObjectExporter
from pydantic import BaseModel

MAX_MEASURE_LINES = 120  # measures of note text sent to the chat model


class ChordInfo(BaseModel):
    measure: int | None
    symbol: str
    roman: str | None = None
    pitches: list[str] = []


class Weak(BaseModel):
    """A category the app was not sure enough of (confidence.py)."""
    category: str
    label: str
    score: float  # the app's own estimate, 0 to 100
    why: str = ""


class Analysis(BaseModel):
    titles: list[str] = []
    printed_text: list[str] = []  # words printed on the page outside the music (title, composer, dates, notes), kept for history questions
    key_signature: str | None = None
    estimated_key: str | None = None
    key_confidence: float | None = None
    time_signatures: list[str] = []
    clefs: list[str] = []
    solo_sounds: str | None = None  # set when the solo part is printed at another pitch than it sounds
    measures: int = 0
    first_measure: int = 0
    last_measure: int = 0
    notes: int = 0
    rests: int = 0
    pitch_range: str | None = None
    quality: Literal["good", "fair", "poor"] = "poor"
    wrong_length_measures: int = 0
    chords: list[ChordInfo] = []
    chords_aligned: bool = False
    measure_text: list[str] = []
    lower_staves: list[str] = []  # the staves under the top one (the piano of a solo page, the left hand of a piano page), bar by bar with the beat of each note
    rotation_applied: int = 0
    warnings: list[str] = []  # notes about how the page was read, for us: not on the page, and not given to the chat (for_chat)
    turned_down: list[Weak] = []  # why this picture was turned down; empty for a reading that passed. It stays when the person opens it anyway

    def for_chat(self) -> dict:
        """What the chat is given. Not the warnings: they are about how the page was read, and it took them for facts about the music."""
        return self.model_dump(mode="json", exclude_none=True, exclude={"warnings"})


class PlaybackMeasure(BaseModel):
    n: int  # measure number
    start: float  # quarter notes from the start of the piece
    dur: float


class Playback(BaseModel):
    """Note timings for the browser synth. Times are in quarter notes."""

    tempo_bpm: int
    measures: list[PlaybackMeasure]
    events: list[tuple[float, float, int, int]]  # (start, duration, MIDI pitch, voice: 0 notes, 1 chord symbol)
    solo_shift: int = 0  # semitones the solo part (the first one) sounds above where it is printed; already in the events


DEFAULT_TEMPO = 96


def _bars_together(parts: list) -> tuple[list[PlaybackMeasure], list]:
    """The bars for playback, each starting at the same moment in every part. A bar lasts as long as its time signature when at least one
    part fills it exactly; a part read too long there is squeezed into it, so the others don't fall silent waiting for it. When no part
    fits, the bar lasts as long as its longest part. Also returns, for each part, the function that turns a time in that part into the
    time it is played (`end=True` for the end of a note, which on a bar line belongs to the bar before; `voice` is the note's voice,
    since only the voice that is too long is squeezed)."""
    bars, voices = [], []
    for p in parts:
        own = list(p.getElementsByClass(stream.Measure))
        bars.append([(float(m.getOffsetInHierarchy(p)), float(m.duration.quarterLength), m.number) for m in own])
        voices.append([{v.id: float(v.highestTime) for v in m.voices} for m in own])
    metres = [[float(m.barDuration.quarterLength) for m in p.getElementsByClass(stream.Measure)] for p in parts]
    starts = [0.0]
    for i in range(max(map(len, bars), default=0)):
        lengths = [b[i][1] for b in bars if i < len(b)]
        fits = any(i < len(b) and abs(b[i][1] - metre[i]) < 1e-6 for b, metre in zip(bars, metres))
        metre = next(metre[i] for metre in metres if i < len(metre))
        starts.append(starts[-1] + (metre if fits else max(lengths)))
    measures = [PlaybackMeasure(n=n, start=starts[i], dur=starts[i + 1] - starts[i]) for i, (_, _, n) in enumerate(bars[0])]

    def placer(own: list[tuple[float, float, int]], own_voices: list[dict]):
        def at(t: float, end: bool = False, voice=None) -> float:
            i = max((k for k, (start, _, _) in enumerate(own) if (start < t - 1e-6 if end else start <= t + 1e-6)), default=None)
            if i is None:
                return t
            room, length = starts[i + 1] - starts[i], own_voices[i].get(voice, own[i][1])
            return starts[i] + (t - own[i][0]) * (room / length if length > room + 1e-6 else 1.0)
        return at

    return measures, [placer(b, v) for b, v in zip(bars, voices)]


def _solo_shift(parts: list, played: list[list[tuple[float, float, int]]]) -> int:
    """How many semitones above its printed notes a solo part sounds (a bass in solo tuning, a clarinet), from two clues that must
    agree: its key signature against the piano's, and which of the 12 shifts makes most of its notes match what the piano plays at
    the same moment. 0 if the key signatures are the same or the clues disagree."""
    signs = [_printed_sharps(list(p.recurse().getElementsByClass(key.KeySignature))) for p in parts]
    piano_signs = {s for s in signs[1:] if s is not None}
    if signs[0] is None or len(piano_signs) != 1:
        return 0
    shift = 7 * (piano_signs.pop() - signs[0]) % 12  # each sharp more is a fifth up
    shift -= 12 if shift > 6 else 0
    if shift == 0:
        return 0
    piano = [n for notes in played[1:] for n in notes]
    match = dict.fromkeys(range(-5, 7), 0.0)
    for start, dur, midi in played[0]:
        under = {p % 12 for s, d, p in piano if s < start + dur - 0.01 and s + d > start + 0.01}
        for by in match:
            match[by] += dur * ((midi + by) % 12 in under)
    best = max(match, key=match.get)
    log_event("solo_shift", from_keys=shift, from_notes=best, used=best == shift)
    return shift if best == shift else 0


def build_playback(score: stream.Score, solo: bool = False, unread: frozenset[int] = frozenset()) -> Playback:
    """`solo`: the first part is a solo line above a piano; it is played at the pitch it sounds. `unread`: measures with a printed chord
    symbol that has no notes here (N.C., or one the app can't read), so the chord before must not sound on through them."""
    parts = list(score.parts) or [score]
    measures, place = _bars_together(parts)
    marks = list(score.flatten().getElementsByClass(tempo.MetronomeMark))
    bpm = int(marks[0].getQuarterBPM() or DEFAULT_TEMPO) if marks else DEFAULT_TEMPO

    events: list[tuple[float, float, int, int]] = []
    played: list[list[tuple[float, float, int]]] = []
    for at, part in zip(place, parts):
        played.append([])
        merged = part.stripTies()  # tied notes become one long note
        chord_marks: list[tuple[float, harmony.ChordSymbol, float]] = []
        for el in merged.recurse().notes:
            start = float(el.getOffsetInHierarchy(merged))
            if isinstance(el, harmony.ChordSymbol):
                continue
            dur = float(el.duration.quarterLength)
            if dur <= 0:  # grace notes
                continue
            voice = el.activeSite.id if isinstance(el.activeSite, stream.Voice) else None
            begin = at(start, voice=voice)
            for p in el.pitches:
                played[-1].append((begin, at(start + dur, end=True, voice=voice) - begin, int(p.midi)))
        # Chord symbols are timed on the part as written: joining tied notes empties a bar whose only note is held over from the
        # bar before, and an empty bar has no length, so its chord would be silent.
        for cs in part.recurse().getElementsByClass(harmony.ChordSymbol):
            start = float(cs.getOffsetInHierarchy(part))
            m = cs.getContextByClass(stream.Measure)
            chord_marks.append((start, cs, float(m.getOffsetInHierarchy(part) + m.duration.quarterLength) if m else start + 4))
        # A chord lasts until the next one is printed: a bar with none plays the chord before it again.
        chord_marks.sort(key=lambda c: c[0])
        held, carried = None, []
        for m in part.getElementsByClass(stream.Measure):
            begin = float(m.getOffsetInHierarchy(part))
            bar_end = begin + float(m.duration.quarterLength)
            here = [c for c in chord_marks if begin - 1e-6 <= c[0] < bar_end - 1e-6]
            if m.number in unread:
                held = None
            elif here:
                held = here[-1][1]
            elif held is not None:
                carried.append((begin, held, bar_end))
        chord_marks = sorted(chord_marks + carried, key=lambda c: c[0])
        # Within its bar a chord sounds until the next one.
        for i, (start, cs, bar_end) in enumerate(chord_marks):
            end = min(chord_marks[i + 1][0] if i + 1 < len(chord_marks) else bar_end, bar_end)
            midis = sorted(int(p.midi) for p in cs.pitches)
            if not midis or end <= start:
                continue
            shift = 12 * max(0, (48 - midis[0] + 11) // 12) - 12 * max(0, (midis[-1] - 76 + 11) // 12)
            begin = at(start)
            events.extend((begin, at(end, end=True) - begin, m + shift, 1) for m in midis)
    shift = _solo_shift(parts, played) if solo and len(parts) > 1 else 0
    for i, notes in enumerate(played):
        events.extend((start, dur, midi + (shift if i == 0 else 0), 0) for start, dur, midi in notes)
    events.sort(key=lambda e: (e[0], e[3], e[2]))
    return Playback(tempo_bpm=bpm, measures=measures, events=events, solo_shift=shift)


@dataclass
class Quality:
    measures: int
    wrong: int

    @property
    def wrong_ratio(self) -> float:
        return self.wrong / self.measures if self.measures else 1.0

    @property
    def label(self) -> Literal["good", "fair", "poor"]:
        r = self.wrong_ratio
        return "good" if r < 0.15 else "fair" if r < 0.4 else "poor"


def write_as_is(score: stream.Score) -> str:
    """MusicXML with every bar as it is. music21 otherwise tidies the notation on each save, which moves the beats a bar has too many into the bar after it:
    music that is opened and saved again (a double check) would get a little worse every time."""
    exporter = GeneralObjectExporter(score)
    exporter.makeNotation = False
    return exporter.parse().decode("utf-8")


def parse_musicxml(xml: str) -> stream.Score:
    score = converter.parseData(xml, format="musicxml")
    if not isinstance(score, stream.Score):
        wrapper = stream.Score()
        wrapper.insert(0, score)
        score = wrapper
    return score


def _measures(score: stream.Score) -> list[stream.Measure]:
    return list(score.parts[0].getElementsByClass(stream.Measure)) if score.parts else []


def reading_quality(score: stream.Score, every_part: bool = False) -> Quality:
    """Count measures whose contents don't add up to the time signature: a cheap misread signal. With `every_part` a measure is wrong
    if it is wrong in any part (what the person is shown); without it only the top part is looked at (comparing two readings)."""
    measures = _measures(score)
    wrong: set[int] = set()
    for part in (score.parts if every_part else list(score.parts)[:1]):
        for i, m in enumerate(part.getElementsByClass(stream.Measure)):
            ts = m.timeSignature or m.getContextByClass(meter.TimeSignature)
            if ts is None:
                continue
            over = m.duration.quarterLength - ts.barDuration.quarterLength
            if over > 0.01 or (over < -0.01 and i > 0):  # a short first bar may be a pickup
                wrong.add(min(i, len(measures) - 1))
    return Quality(measures=len(measures), wrong=len(wrong))


_DUR = {"whole": "w", "half": "h", "quarter": "q", "eighth": "8th", "16th": "16th", "32nd": "32nd"}


def _flat(name: str) -> str:
    """music21 writes a flat as "-" (E-flat is "E-"), which a musician reads as minor. Everything shown or sent to the chat uses "b"."""
    return name.replace("-", "b")


def _pitch_text(p: pitch.Pitch) -> str:
    return f"{_flat(p.name)}{p.octave if p.octave is not None else ''}"


def _key_text(k: key.Key) -> str:
    return f"{_flat(k.tonic.name)} {k.mode}"


def _note_text(n: note.GeneralNote) -> str:
    d = _DUR.get(n.duration.type, n.duration.type) + "." * n.duration.dots
    if n.isRest:
        return f"rest {d}"
    if n.isChord:
        return "[" + " ".join(_pitch_text(p) for p in n.pitches) + f"] {d}"
    return f"{_pitch_text(n.pitch)} {d}"


def _bar_notes(m: stream.Measure) -> list[note.GeneralNote]:
    """The notes and rests of a bar in order, including those written in separate voices. Hidden rests (fillers) are left out there."""
    # A chord symbol counts as a chord to music21, but it is printed above the staff: it is not one of the notes.
    if not m.voices:
        return [n for n in m.notesAndRests if not isinstance(n, harmony.ChordSymbol)]
    found = [(float(n.getOffsetInHierarchy(m)), n) for n in m.recurse().notesAndRests if not isinstance(n, harmony.ChordSymbol) and not (n.isRest and n.style.hideObjectOnPrint)]
    return [n for _, n in sorted(found, key=lambda x: x[0])]


def _staff_names(count: int, solo: bool) -> list[str]:
    """What the staves under the top one are called."""
    if count == 2 and solo:
        return ["piano, right hand", "piano, left hand"]
    return ["left hand"] if count == 1 else [f"staff {i + 2}" for i in range(count)]


def _beat_text(m: stream.Measure) -> str:
    """"beat 1: [G#3 B3 E4] h; beat 3: D#4 q": what starts on each beat, lowest note first, so notes that sound together can be compared."""
    ts = m.timeSignature or m.getContextByClass(meter.TimeSignature)
    beat = 4 / ts.denominator if ts else 1.0
    at: dict[float, list[str]] = {}
    for n in _bar_notes(m):
        if isinstance(n, harmony.ChordSymbol) or (n.isRest and n.style.hideObjectOnPrint):
            continue
        held = getattr(n, "tie", None)
        pitches = [_pitch_text(p) for p in sorted(n.pitches, key=lambda p: p.ps)]
        length = _note_text(n).rsplit(" ", 1)[1]
        text = f"rest {length}" if n.isRest else f"{pitches[0] if len(pitches) == 1 else '[' + ' '.join(pitches) + ']'} {length}"
        at.setdefault(round(float(n.getOffsetInHierarchy(m)) / beat + 1, 2), []).append(text + (" (held over)" if held and held.type in ("stop", "continue") else ""))
    return "; ".join(f"beat {k:g}: {' + '.join(v)}" for k, v in sorted(at.items())) or "(empty)"


def _key_sig_text(sharps: int) -> str:
    ks = key.KeySignature(sharps)
    count = "no sharps or flats" if sharps == 0 else f"{abs(sharps)} {'sharp' if sharps > 0 else 'flat'}{'s' if abs(sharps) > 1 else ''}"
    return f"{count} ({_key_text(ks.asKey('major'))} / {_key_text(ks.asKey('minor'))})"


def normalize_chord_symbol(symbol: str) -> str:
    """Printed symbols → music21 figures: ♭/♯ glyphs, a minus sign after the root means minor (A-7 is Am7), and a flat root written 'b' → '-'."""
    s = symbol.strip().replace("♭", "b").replace("♯", "#").replace("Δ7", "maj7").replace("Δ", "maj7")
    if m := re.fullmatch(r"([A-G])([#b]?)\([b-]5\)(?:/([A-G])([#b]?))?", s):  # C(b5): a major chord with a flat fifth. Without the brackets it would be Cb.
        return f"{m[1]}{m[2].replace('b', '-')}b5" + (f"/{m[3]}{m[4].replace('b', '-')}" if m[3] else "")
    s = re.sub(r"7?\(?alt\)?(?=/|$)", "7b9#9#5", s)  # C7alt: the altered dominant, with both ninths and a raised fifth
    s = re.sub(r"(?:°|dim|(?<=[A-G#b])o)\(?maj7\)?", "mM7b5", s)  # G°maj7: a diminished chord with a major seventh
    s = re.sub(r"\((maj?7|[b#+]\d+(?:[b#+]\d+)*)\)", r"\1", s, flags=re.I)  # C7(b9) → C7b9, Cm(maj7) → Cmmaj7
    s = re.sub(r"^([A-G][#b]?)(?:min|mi)", r"\1m", s, flags=re.I)  # AMI7, Ami7, AMIN7 → Am7: a capital M is major only when it isn't MI
    s = re.sub(r"(?<=.)(?:Maj|MAJ|MA|Ma|ma(?!j))(?=\d)", "maj", s)  # CMaj7, CMA7, Cma7 → Cmaj7
    s = re.sub(r"^([A-G][#b]?)6/9", r"\g<1>6add9", s)  # not a slash bass
    s = re.sub(r"^([A-G][#b]?)69$", r"\g<1>6add9", s)
    s = re.sub(r"ø7?", "m7b5", s)  # half-diminished: Fø7 / Fø → Fm7b5
    s = s.replace("°", "dim")  # diminished: C°7 → Cdim7
    s = re.sub(r"^([A-G][#b]?)o(?=\d|/|$)", r"\1dim", s)  # diminished written with a small o: F#o7 → F#dim7, Co → Cdim
    s = re.sub(r"^([A-G][#b]?)-", r"\1m", s)  # lead-sheet minor: A-7 → Am7, Bb-7 → Bbm7, F#-7 → F#m7, F- → Fm. Done before flats become "-".
    s = re.sub(r"(?<=\d)\+(?=\d)", "#", s)  # G7+5 → G7#5, but C+7 is an augmented seventh
    s = re.sub(r"maj(?=9|11|13)", "M", s)  # the only spelling music21 has for these
    s = re.sub(r"^([A-G][#b]?)(?:m|min)maj7", r"\1mM7", s)
    s = s.replace("+", "aug")  # C+ → Caug
    if len(s) >= 2 and s[0] in "ABCDEFG" and s[1] == "b":
        s = s[0] + "-" + s[2:]
    if "/" in s:  # slash bass note: "GM9/F#", "Bb7/F"
        head, bass = s.split("/", 1)
        if len(bass) >= 2 and bass[1] == "b":
            bass = bass[0] + "-" + bass[2:]
        s = f"{head}/{bass}"
    return s


_NUMERALS = ["I", "II", "III", "IV", "V", "VI", "VII"]
_ROOT_RE = re.compile(r"^[A-G][-#]?")


def jazz_roman(figure: str, cs: harmony.ChordSymbol, tonality: key.Key) -> str | None:
    """Roman numeral in lead-sheet style: EbM7 in G → bVImaj7, Am7 → ii7, C#dim7 → #ivo7."""
    root = cs.root()
    degree, accidental = tonality.getScaleDegreeAndAccidentalFromPitch(root)
    if degree is None:
        return None
    alter = accidental.alter if accidental is not None else 0
    prefix = "b" * int(-alter) if alter < 0 else "#" * int(alter)
    numeral = _NUMERALS[degree - 1]

    head, _, bass = figure.partition("/")
    suffix = _ROOT_RE.sub("", head)
    if suffix == "7b9#9#5":
        suffix = "7alt"
    elif suffix == "mM7b5":
        numeral, suffix = numeral.lower(), "o(maj7)"
    if suffix.startswith("m7b5"):
        numeral, suffix = numeral.lower(), "ø7" + suffix[4:]
    elif suffix.startswith("dim"):
        numeral, suffix = numeral.lower(), "o" + suffix[3:]
    elif suffix.startswith("m") and not suffix.startswith("maj"):
        numeral, suffix = numeral.lower(), suffix[1:]
    elif suffix.startswith("M"):
        suffix = "maj" + suffix[1:]
    suffix = suffix.replace("aug", "+")
    text = f"{prefix}{numeral}{suffix}"
    return f"{text}/{bass.replace('-', 'b')}" if bass else text


def chord_info(symbol: str, measure: int | None, tonality: key.Key | None) -> tuple[ChordInfo, harmony.ChordSymbol | None]:
    info = ChordInfo(measure=measure, symbol=symbol)
    try:
        figure = normalize_chord_symbol(symbol)
        cs = harmony.ChordSymbol(figure)
        pitches = [_flat(p.name) for p in cs.pitches]
        if not pitches:
            return info, None
        info.pitches = pitches
        if tonality is not None:
            info.roman = jazz_roman(figure, cs, tonality)
        return info, cs
    except Exception:  # noqa: BLE001 - an unreadable symbol is kept as text only
        return info, None


def chord_offsets(count: int, bar: stream.Measure) -> list[float]:
    """Where each of a bar's chords starts, in quarter notes. Three chords in a 4/4 bar last 2, 1 and 1 beats; otherwise the chords
    share the bar evenly."""
    length = float(bar.duration.quarterLength)
    ts = bar.timeSignature or bar.getContextByClass(meter.TimeSignature)
    if count == 3 and ts is not None and ts.ratioString == "4/4" and length >= 4:
        return [0.0, 2.0, 3.0]
    return [i * length / count for i in range(count)]


def _first_chord(chord_symbols: list[tuple[int, list[str]]] | None) -> tuple[int, bool] | None:
    """(root pitch class, is minor) of the first chord symbol printed on the page, if it can be read."""
    for _, symbols in sorted(chord_symbols or []):
        for symbol in symbols:
            m = re.match(r"^([A-G][#b]?)(.*)$", symbol.strip())
            if not m:
                continue
            quality = m.group(2)
            minor = (quality.startswith(("m", "-", "min")) and not quality.startswith(("maj", "mM"))) or quality.startswith("dim")
            return pitch.Pitch(m.group(1).replace("b", "-")).pitchClass, minor
    return None


def _key_from_signature(sharps: int, notes: list, guess: key.Key, chord_symbols: list[tuple[int, list[str]]] | None = None) -> key.Key:
    """The printed key signature allows two keys: its major and the relative minor (1 flat: F major or D minor). The statistics
    often pick the wrong one of the pair (a melody that leans on D in an F major tune), so the page itself decides, in this order:
    the first chord symbol (F major 7 -> F major; D minor 7 -> D minor), then the note the piece ends on (it rests on the minor
    tonic -> minor, on the major tonic -> major). When neither points at one of the two, the statistical guess stays."""
    major = key.Key(key.KeySignature(sharps).asKey("major").tonic)
    minor = key.Key(key.KeySignature(sharps).asKey("minor").tonic, "minor")
    first = _first_chord(chord_symbols)
    if first is not None:
        root, is_minor = first
        if root == minor.tonic.pitchClass and is_minor:
            return minor
        if root == major.tonic.pitchClass and not is_minor:
            return major
    if not notes:
        return _closer_of(major, minor, guess)
    last = max(notes, key=lambda n: n.offset + n.duration.quarterLength)  # the notes come from the flattened score
    final = min(last.pitches, key=lambda p: p.ps).pitchClass
    if final == minor.tonic.pitchClass:
        return minor
    if final == major.tonic.pitchClass:
        return major
    return _closer_of(major, minor, guess)


def _closer_of(major: key.Key, minor: key.Key, guess: key.Key) -> key.Key:
    """Neither the chords nor the ending decide. The statistical guess stays if it is one of the two keys the signature allows;
    if it is some other key (E major under three sharps), the better-scoring of the two is used."""
    def score(k: key.Key) -> float:
        for c in [guess, *getattr(guess, "alternateInterpretations", [])]:
            if c.tonic.pitchClass == k.tonic.pitchClass and c.mode == k.mode:
                return float(c.correlationCoefficient)
        return -1.0

    if (guess.tonic.pitchClass, guess.mode) in ((major.tonic.pitchClass, "major"), (minor.tonic.pitchClass, "minor")):
        return guess
    return max((major, minor), key=score)


def _printed_sharps(sigs: list) -> int | None:
    """The key signature (sharps, flats as negative) that most of the printed signatures agree on; None if none is printed or two tie."""
    from collections import Counter

    counts = Counter(s.sharps for s in sigs).most_common(2)
    if not counts or (len(counts) > 1 and counts[0][1] == counts[1][1]):
        return None
    return counts[0][0]


def analyze(
    xml: str,
    chord_symbols: list[tuple[int, list[str]]] | None = None,
    titles: list[str] | None = None,
    rotation: int = 0,
    printed_text: list[str] | None = None,
    solo: bool = False,
    chords_sure: bool | None = None,
    page_sharps: int | None = None,
    as_is: bool = False,
) -> tuple[Analysis, str, Playback]:
    """Analyze homr's MusicXML. Returns the analysis, MusicXML with chord symbols merged in,
    and note timings for playback. `chords_sure`: whether every chord is known to be over the right bar (None: judge by the bar numbers).
    `page_sharps`: the key signature Claude read from the page. `as_is`: the music was saved by this function before (see write_as_is)."""
    score = parse_musicxml(xml)
    flat = score.flatten()
    notes = list(flat.getElementsByClass(note.Note)) + list(flat.getElementsByClass("Chord"))
    pitches = [p for n in notes for p in n.pitches]
    measures = _measures(score)
    q = reading_quality(score, every_part=True)

    result = Analysis(
        titles=[t for t in (titles or []) if t.strip()],
        printed_text=list(printed_text or []),
        time_signatures=sorted({ts.ratioString for ts in flat.getElementsByClass(meter.TimeSignature)}),
        clefs=sorted({f"{c.sign}{c.line}" for c in flat.getElementsByClass(clef.Clef)}),
        measures=len(measures),
        first_measure=measures[0].number if measures else 0,
        last_measure=measures[-1].number if measures else 0,
        notes=len(notes),
        rests=len(flat.getElementsByClass(note.Rest)),
        pitch_range=(
            f"{_pitch_text(min(pitches))}–{_pitch_text(max(pitches))}" if pitches else None
        ),
        quality=q.label,
        wrong_length_measures=q.wrong,
        rotation_applied=rotation,
    )

    sigs = list(flat.getElementsByClass(key.KeySignature))
    # One vote per staff (its first printed signature), so a part that repeats the signature in every bar does not outvote the others.
    firsts = [next(iter(pt.recurse().getElementsByClass(key.KeySignature)), None) for pt in (score.parts if len(score.parts) else [score])]
    if len(firsts) == 1 and firsts[0] is not None and page_sharps is not None:  # two pieces on the page: the one Claude read the key of is the page's own
        firsts = [min(sigs, key=lambda k: abs(k.sharps - page_sharps))]
    printed = _printed_sharps([k for k in firsts if k is not None])  # the signature most of the page prints (a solo line may print another one)
    if sigs:
        result.key_signature = _key_sig_text(printed if printed is not None else sigs[0].sharps)
        if len({s.sharps for s in sigs}) > 1:
            warn(result.warnings, "Key signature differs between staves" if len(firsts) > 1 else "Key signature changes partway down the page", "the key signature changes, or was misread, in part of the page")

    tonality: key.Key | None = None
    if notes:
        try:
            tonality = score.analyze("key")
            result.estimated_key = _key_text(tonality)
            result.key_confidence = round(float(tonality.correlationCoefficient), 2)
            by_notes, chosen_by = result.estimated_key, "statistics of the notes"
            if printed is not None:
                fixed = _key_from_signature(printed, notes, tonality, chord_symbols)
                if fixed is not tonality:
                    tonality = fixed
                    result.estimated_key = _key_text(fixed)
                    result.key_confidence = None  # chosen by the printed signature and the page's first chord or last note, not by a score
                    chosen_by = "printed key signature with the first chord or last note"
            trace.fact(key_chosen_by=chosen_by)
            log_event("key_decided", signature=printed, by_notes=by_notes, used=result.estimated_key, chosen_by=chosen_by,
                      first_chord=_first_chord(chord_symbols), signatures=[k.sharps if k is not None else None for k in firsts])
        except Exception:  # noqa: BLE001
            warn(result.warnings, "Key couldn't be estimated")

    # Chord symbols from the vision stage: analyze each, and merge into the score when the
    # measure numbers fit the score homr produced.
    by_number = {m.number: m for m in measures}
    unread: set[int] = set()
    if chord_symbols:
        max_measure = max((m for m, _ in chord_symbols), default=0)
        fits = 0 < max_measure <= len(measures) + 1
        aligned = fits if chords_sure is None else fits and chords_sure  # placed, but not certain, on a line whose bars were counted differently
        for number, symbols in chord_symbols:
            m = by_number.get(number) if fits else None
            offsets = chord_offsets(len(symbols), m) if m is not None else []
            for i, symbol in enumerate(symbols):
                info, cs = chord_info(symbol, number, tonality)
                result.chords.append(info)
                if m is not None and cs is not None:
                    m.insert(offsets[i], cs)
                elif cs is None:
                    unread.add(number)
        result.chords_aligned = aligned
        log_event("chords_placed", lined_up=aligned, last_chord_bar=max_measure, bars=len(measures), count=len(result.chords),
                  not_understood=[[c.measure, c.symbol] for c in result.chords if not c.pitches], no_such_bar=[n for n, _ in chord_symbols if n not in by_number])
        if not fits:
            warn(result.warnings, "Chord symbols not lined up with the bars", "they are listed in order instead")

    for m in measures[:MAX_MEASURE_LINES]:
        items = [_note_text(n) for n in _bar_notes(m)]
        result.measure_text.append(f"m{m.number}: " + (", ".join(items) if items else "(empty)"))
    below = list(score.parts)[1:]
    names = _staff_names(len(below), solo)
    for i, m in enumerate(measures[:MAX_MEASURE_LINES]):
        for name, part_bars in zip(names, [list(p.getElementsByClass(stream.Measure)) for p in below]):
            if i < len(part_bars):
                long = float(part_bars[i].duration.quarterLength) > float(part_bars[i].barDuration.quarterLength) + 1e-6
                result.lower_staves.append(f"m{m.number} {name}: {_beat_text(part_bars[i])}{' (read too long for the bar, so its later beats are uncertain)' if long else ''}")
    if len(measures) > MAX_MEASURE_LINES:
        warn(result.warnings, "Chat sees only part of this piece", f"only the first {MAX_MEASURE_LINES} measures are in the chat context")

    if len(result.titles) > 1:
        warn(result.warnings, "Several pieces on one page", f"{len(result.titles)} pieces: {', '.join(result.titles)}")
    if q.label == "poor":
        warn(result.warnings, "Poor reading quality", f"{q.wrong} of {q.measures} measures don't add up to the time signature")

    merged_xml = write_as_is(score) if as_is else GeneralObjectExporter(score).parse().decode("utf-8")
    playback = build_playback(score, solo, frozenset(unread))
    lasts = {}
    for start, dur, _, voice in playback.events:
        if voice == 1:
            lasts[round(start, 3)] = round(dur, 3)
    log_event("playback_built", bars=len(playback.measures), length=playback.measures[-1].start + playback.measures[-1].dur if playback.measures else 0,
              odd_bars=[[m.n, m.dur] for m in playback.measures if m.dur != playback.measures[0].dur][:40], notes=sum(e[3] == 0 for e in playback.events),
              chords=len(lasts), silent_chords=[[c.measure, c.symbol] for c in result.chords if not c.pitches], solo_shift=playback.solo_shift)
    if playback.solo_shift:
        up, name = playback.solo_shift > 0, interval.Interval(abs(playback.solo_shift)).niceName.lower()
        result.solo_sounds = (f"The solo part sounds a {name} {'higher' if up else 'lower'} than it is printed (a transposing instrument, or a "
                              "string bass in solo tuning). Its notes here are as printed; playback uses the sounding pitch.")
    return result, merged_xml, playback
