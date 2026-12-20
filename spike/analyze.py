"""Phase 0 spike: summarize homr MusicXML output with music21.

Usage: python spike/analyze.py spike/out/*.musicxml
"""
import sys
from pathlib import Path

from music21 import converter, harmony, key, meter, clef, note, chord


def summarize(path: Path) -> dict:
    score = converter.parse(str(path))
    flat = score.flatten()
    notes = list(flat.getElementsByClass(note.Note))
    chords = list(flat.getElementsByClass(chord.Chord))
    rests = list(flat.getElementsByClass(note.Rest))
    pitches = [n.pitch for n in notes] + [p for c in chords for p in c.pitches]
    measures = score.parts[0].getElementsByClass("Measure") if score.parts else []

    # Measures whose contents don't add up to the time signature = likely misreads
    bad_measures = 0
    for m in measures:
        ts = m.getContextByClass(meter.TimeSignature)
        if ts and abs(m.duration.quarterLength - ts.barDuration.quarterLength) > 0.01:
            bad_measures += 1

    try:
        est = score.analyze("key")
        est_key = f"{est.tonic.name} {est.mode} (confidence {est.correlationCoefficient:.2f})"
    except Exception as e:  # noqa: BLE001 - spike: report, don't crash
        est_key = f"n/a ({e.__class__.__name__})"

    return {
        "file": path.name,
        "parts": len(score.parts),
        "measures": len(measures),
        "notes": len(notes),
        "chords": len(chords),
        "rests": len(rests),
        "chord_symbols": len(list(flat.getElementsByClass(harmony.ChordSymbol))),
        "key_sigs": sorted({ks.sharps for ks in flat.getElementsByClass(key.KeySignature)}),
        "time_sigs": sorted({ts.ratioString for ts in flat.getElementsByClass(meter.TimeSignature)}),
        "clefs": sorted({c.sign + str(c.line) for c in flat.getElementsByClass(clef.Clef)}),
        "range": f"{min(pitches).nameWithOctave}–{max(pitches).nameWithOctave}" if pitches else "-",
        "estimated_key": est_key,
        "measures_wrong_length": f"{bad_measures}/{len(measures)}",
    }


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        p = Path(arg)
        try:
            s = summarize(p)
            print(" | ".join(f"{k}={v}" for k, v in s.items()))
        except Exception as e:  # noqa: BLE001
            print(f"file={p.name} | PARSE FAILED: {e.__class__.__name__}: {e}")
