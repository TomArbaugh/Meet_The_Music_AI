from pathlib import Path

import pytest
from music21 import key

from meetthemusic.analysis import Analysis, analyze, chord_info, normalize_chord_symbol

from .helpers import scale_musicxml


def test_basic_facts():
    result, xml, _ = analyze(scale_musicxml())
    assert result.measures == 4
    assert result.notes == 16
    assert result.time_signatures == ["4/4"]
    assert result.estimated_key == "C major"
    assert result.key_signature.startswith("no sharps or flats")
    assert result.quality == "good" and result.wrong_length_measures == 0
    assert result.measure_text[0] == "m1: C4 q, D4 q, E4 q, F4 q"
    assert "<score-partwise" in xml


def test_wrong_length_measure_lowers_quality():
    result, _, _ = analyze(scale_musicxml(wrong_measure=True))
    assert result.wrong_length_measures == 1
    assert result.quality == "fair"  # 1 of 4 = 25%


def test_chords_are_analyzed_and_merged():
    result, xml, _ = analyze(scale_musicxml(), chord_symbols=[(1, ["Cmaj7"]), (2, ["Dm7", "G7"]), (4, ["G7", "C"])])
    assert result.chords_aligned
    by_symbol = {c.symbol: c for c in result.chords}
    assert by_symbol["Dm7"].roman == "ii7" and by_symbol["Dm7"].measure == 2
    assert by_symbol["G7"].pitches == ["G", "B", "D", "F"]
    assert by_symbol["Cmaj7"].roman == "Imaj7"
    assert xml.count("<harmony") == 5


def test_unalignable_chords_are_kept_with_a_warning():
    result, xml, _ = analyze(scale_musicxml(), chord_symbols=[(40, ["C"])])
    assert not result.chords_aligned
    assert result.chords[0].symbol == "C"
    assert "<harmony" not in xml
    assert any("lined up" in w for w in result.warnings)


def test_unreadable_chord_symbol_is_kept_as_text():
    result, _, _ = analyze(scale_musicxml(), chord_symbols=[(1, ["N.C."])])
    assert result.chords[0].symbol == "N.C." and result.chords[0].pitches == []


def test_several_pieces_warns():
    result, _, _ = analyze(scale_musicxml(), titles=["Song A", "Song B"])
    assert "Several pieces on one page" in result.warnings and not any("Song A" in w for w in result.warnings)


@pytest.mark.parametrize(
    "printed, figure",
    [("EbM7", "E-M7"), ("B♭7/F", "B-7/F"), ("G7+5", "G7#5"), ("C+", "Caug"), ("C♯°7", "C#dim7"), ("GM9/F#", "GM9/F#"),
     ("AMI7", "Am7"), ("Dmi7", "Dm7"), ("BbMI7", "B-m7"), ("FMI6", "Fm6"), ("EMin7", "Em7"), ("CMIN", "Cm"), ("F#MI7(b5)", "F#m7b5"), ("CMI(MA7)", "CmM7"),
     ("EMI9/G", "Em9/G"), ("CMA7", "Cmaj7"), ("CM7", "CM7"), ("Edim7", "Edim7")],
)
def test_normalize_chord_symbol(printed, figure):
    assert normalize_chord_symbol(printed) == figure


@pytest.mark.parametrize(
    "symbol, roman",
    [("EbM7", "bVImaj7"), ("Am7", "ii7"), ("D7b5b9", "V7b5b9"), ("C#dim7", "#ivo7"), ("Bm7b5", "iiiø7"), ("GM9/F#", "Imaj9/F#")],
)
def test_jazz_roman_numerals_in_g(symbol, roman):
    info, _ = chord_info(symbol, 1, key.Key("G"))
    assert info.roman == roman


def test_playback_timings():
    result, _, pb = analyze(scale_musicxml(), chord_symbols=[(2, ["Dm7", "G7"])])
    assert [m.n for m in pb.measures] == [1, 2, 3, 4]
    assert pb.measures[1].start == 4.0 and pb.measures[1].dur == 4.0
    melody = [e for e in pb.events if e[3] == 0]
    assert melody[0] == (0.0, 1.0, 60, 0)  # C4 on beat 1
    assert len(melody) == 16
    chords = [e for e in pb.events if e[3] == 1]
    dm7 = [e for e in chords if e[0] == 4.0]
    g7 = [e for e in chords if e[0] == 6.0]
    assert len(dm7) == 4 and all(e[1] == 2.0 for e in dm7)  # Dm7 lasts until G7
    assert len(g7) == 4 and all(e[1] == 2.0 for e in g7)  # G7 lasts to the barline
    assert all(48 <= e[2] <= 76 for e in chords)
    assert result.first_measure == 1 and result.last_measure == 4


def _one_note_bars(bars: str) -> str:
    return ('<?xml version="1.0"?><score-partwise version="4.0"><part-list><score-part id="P1"><part-name>x</part-name></score-part></part-list><part id="P1">'
            + bars + "</part></score-partwise>")


def test_a_chord_under_a_whole_note_held_over_from_the_bar_before_is_played():
    whole = '<note><pitch><step>G</step><octave>4</octave></pitch><duration>4</duration>{tie}<type>whole</type></note>'
    time = "<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
    xml = _one_note_bars(f'<measure number="1">{time}{whole.format(tie='<tie type="start"/>')}</measure>'
                         f'<measure number="2">{whole.format(tie='<tie type="stop"/><tie type="start"/>')}</measure>'
                         f'<measure number="3">{whole.format(tie='<tie type="stop"/>')}</measure>')
    _, _, playback = analyze(xml, chord_symbols=[(1, ["C"]), (2, ["E7"]), (3, ["A-7", "D7"])])
    assert [(e[0], e[1]) for e in playback.events if e[3] == 0] == [(0, 12)]  # still one long note
    assert sorted({(e[0], e[1]) for e in playback.events if e[3] == 1}) == [(0, 4), (4, 4), (8, 2), (10, 2)]


@pytest.mark.parametrize("symbol, notes", [
    ("Cmaj9", "C E G B D"), ("CMaj7", "C E G B"), ("Cma7", "C E G B"), ("CΔ7", "C E G B"), ("CΔ", "C E G B"), ("C7(b9)", "C E G Bb Db"), ("Dm7(b5)", "D F Ab C"),
    ("Cm(maj7)", "C Eb G B"), ("C-maj7", "C Eb G B"), ("C6/9", "C E G A D"), ("C+7", "C E G# Bb"), ("G7+5", "G B D# F"), ("C7#5", "C E G# Bb"), ("C-7/Bb", "Bb C Eb G"),
])
def test_chord_spellings_that_used_to_be_silent_or_wrong(symbol, notes):
    from meetthemusic.analysis import chord_info
    assert chord_info(symbol, 1, None)[0].pitches == notes.split()


def test_the_chat_is_not_given_the_notes_about_the_reading():
    a = Analysis(measures=2, warnings=["Extra bars left out"])
    assert "warnings" not in a.for_chat() and a.for_chat()["measures"] == 2
    for client in ("llm", "converse", "local"):  # every way of reaching a model
        source = (Path(__file__).parent.parent / "meetthemusic" / f"{client}.py").read_text()
        assert "analysis.for_chat()" in source and "analysis.model_dump" not in source


@pytest.mark.parametrize("symbol", ["AMI7", "Ami7", "AMi7", "AMIN7", "A-7"])
def test_mi_is_minor_wherever_a_chord_is_read(symbol):
    from meetthemusic.readings import is_chord_name
    from meetthemusic.soggynotes import _seventh_chord

    assert is_chord_name(symbol)
    info, _ = chord_info(symbol, 1, key.Key("G"))
    assert info.pitches == ["A", "C", "E", "G"] and info.roman == "ii7"
    assert _seventh_chord(symbol)["modes"] == ["2"]  # Dorian: a minor 7


def test_ma_is_still_major():
    from meetthemusic.readings import is_chord_name

    for symbol in ("CMA7", "Cma7", "CM7", "Cmaj7"):
        assert is_chord_name(symbol) and chord_info(symbol, 1, None)[0].pitches == ["C", "E", "G", "B"]
