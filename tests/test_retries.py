"""At most 10 re-reads for each part of the music and 30 for a photo, used by re-reading bad bands and short bars, and by nothing else."""
import asyncio
import contextvars
import threading

from music21 import converter, layout, meter, note, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter
from PIL import Image

from meetthemusic import config, retries, systems
from meetthemusic.systems import Crop, Piece

from .test_hardening import _read


def _bad_band(tag, top=100, bottom=190):
    """A band whose reading has no bars at all, so it is re-read with every cut."""
    return Piece(tag=tag, top=top, bars=0, full_bars=0, musicxml=None, from_tag=None), Crop(tag, top, bottom, Image.new("RGB", (400, bottom - top), "white"))


def _reread_counting(monkeypatch, bands, **options):
    """Re-reads bands that all come back bad. Returns the number of re-reads made, per band tag, and the events logged."""
    page, reads, events = Image.new("RGB", (400, 1000), "white"), {}, []
    pieces, crops = zip(*bands)

    def fake(crop, settings, beats=None, staves=1):
        reads[crop.tag] = reads.get(crop.tag, 0) + 1
        return _read(crop.tag, 0)  # still no bars: the band stays bad

    monkeypatch.setattr(systems, "_read_crop", fake)
    monkeypatch.setattr(retries, "log_event", lambda event, level=20, **fields: events.append((event, fields)))
    systems.reread_bad_bars(list(pieces), list(crops), page, config.Settings(_env_file=None), 4, retry_unread=True, **options)
    return reads, events


def test_without_an_allowance_begun_nothing_is_limited(monkeypatch):
    reads, events = _reread_counting(monkeypatch, [_bad_band(t) for t in (1, 2, 3)])
    assert reads == {1: 6, 2: 6, 3: 6} and events == []  # every cut of every band, as before


def test_all_re_reads_of_a_page_stop_at_the_limit(monkeypatch):
    retries.begin(10)
    reads, events = _reread_counting(monkeypatch, [_bad_band(t) for t in (1, 2, 3)])
    assert sum(reads.values()) == 10
    assert [name for name, _ in events].count("retries_used_up") == 1
    assert events[-1] == ("retries_used_up", {"part": "line", "limit": 10, "used": {"line": 10}, "total": 30})


def test_the_cuts_are_shared_round_robin_over_the_bad_bands(monkeypatch):
    retries.begin(4)
    reads, _ = _reread_counting(monkeypatch, [_bad_band(t) for t in (1, 2, 3)])
    assert reads == {1: 2, 2: 1, 3: 1}  # one cut for each band in turn, then the first band gets the fourth


def test_a_cut_that_cannot_be_made_does_not_use_up_the_allowance(monkeypatch):
    # a band of 30 px: the cuts that move its top down 40 px or its top down 20 px and bottom up 20 px leave under 40 px, so
    # they are turned down (recut gives None). Only the four cuts that are made use the allowance.
    retries.begin(10)
    reads, _ = _reread_counting(monkeypatch, [_bad_band(1, top=100, bottom=130)])
    assert reads == {1: 4}
    assert retries.left() == 6


def test_a_first_reading_is_never_limited(monkeypatch):
    retries.begin(0)
    piece = Piece(tag=1, top=100, bars=4, full_bars=4, musicxml=_read(1, 4).musicxml, from_tag=1)
    reads, _ = _reread_counting(monkeypatch, [(piece, Crop(1, 100, 190, Image.new("RGB", (400, 90), "white")))])
    assert reads == {} and piece.bars == 4  # the band reads fine the first time: nothing to re-read


def test_the_estimate_shown_while_reading_counts_only_the_allowed_re_reads(monkeypatch):
    from meetthemusic import progress
    retries.begin(3)
    seen = []
    monkeypatch.setattr(progress, "expect", lambda seconds, reread=False: seen.append(seconds))
    _reread_counting(monkeypatch, [_bad_band(t) for t in (1, 2)])
    assert seen == [6]  # 2 * the 3 re-reads allowed, not 2 * 12 cuts wanted


def _line_xml_with_two_short_bars():
    """Two lines of two bars each; the second bar of each line is short (two beats of a 4/4 bar)."""
    part = stream.Part()
    for i, beats in enumerate((4, 2, 4, 2)):
        m = stream.Measure(number=i + 1)
        if i == 0:
            m.append(meter.TimeSignature("4/4"))
        if i == 2:
            m.insert(0, layout.SystemLayout(isNew=True))
        m.append(note.Note("C4", quarterLength=beats))
        part.append(m)
    return GeneralObjectExporter(stream.Score([part])).parse().decode()


def _refill(monkeypatch, allowance, limit=None):
    """Runs refill_short_bars on the two short lines; every re-read comes back empty. Returns the re-reads per crop tag and the events."""
    reads, events = {}, []
    monkeypatch.setattr(systems, "find_staves", lambda img, s: [{"min_y": 100, "max_y": 140}, {"min_y": 300, "max_y": 340}])
    monkeypatch.setattr(systems, "make_crops", lambda img, staves: [Crop(tag=i + 1, top=0, bottom=100, image=Image.new("RGB", (400, 100), "white")) for i in range(2)])
    monkeypatch.setattr(systems, "READS_AT_ONCE", 1)
    monkeypatch.setattr(systems, "log_event", lambda event, level=20, **fields: events.append((event, fields)))
    monkeypatch.setattr(retries, "log_event", lambda event, level=20, **fields: events.append((event, fields)))

    def fake(crop, settings, beats=None, staves=1):
        reads[crop.tag] = reads.get(crop.tag, 0) + 1
        return systems.Piece(tag=crop.tag, top=crop.top, musicxml=None, from_tag=None)

    monkeypatch.setattr(systems, "_read_crop", fake)
    fake_settings = type("S", (), {"prepare_pages": False})()
    if allowance is not None:
        retries.begin(allowance)
    out, filled = systems.refill_short_bars(_line_xml_with_two_short_bars(), Image.new("RGB", (400, 400), "white"), fake_settings, 4.0)
    return reads, filled, out, events


def test_short_bars_share_the_allowance_in_turn(monkeypatch):
    reads, filled, _, _ = _refill(monkeypatch, allowance=3)
    assert reads == {1: 2, 2: 1} and filled == []  # cut 1 for each line, then cut 2 for the first line


def test_short_bars_take_no_more_than_the_allowance_all_together(monkeypatch):
    reads, _, _, _ = _refill(monkeypatch, allowance=10)
    assert reads == {1: 5, 2: 5}  # 7 readings for each short line wanted (the uncut one too), 10 allowed in all


def test_with_no_retries_left_short_bars_are_left_as_they_are(monkeypatch):
    reads, filled, out, events = _refill(monkeypatch, allowance=0)
    assert reads == {} and filled == [] and out.count("<measure") == 4
    assert ("short_bars_skipped", {"reason": "no retries left for this photo", "short": [2, 4]}) in events
    assert [e for e, _ in events].count("retries_used_up") == 1


def test_the_reread_of_bad_bars_and_of_short_bars_share_one_allowance(monkeypatch):
    retries.begin(10)
    reads, _ = _reread_counting(monkeypatch, [_bad_band(t) for t in (1, 2)])
    assert sum(reads.values()) == 10
    assert retries.left() == 0
    reads, filled, _, _ = _refill(monkeypatch, allowance=None)
    assert reads == {} and filled == []  # nothing left for the short bars


def test_two_photos_read_at_once_each_have_their_own_allowance():
    results = {}

    def photo(name, limit, takes):
        retries.begin(limit)
        results[name] = [retries.take(1) for _ in range(takes)]

    contexts = [contextvars.copy_context() for _ in range(2)]
    threads = [threading.Thread(target=contexts[0].run, args=(photo, "first", 3, 5)),
               threading.Thread(target=contexts[1].run, args=(photo, "second", 10, 5))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == {"first": [1, 1, 1, 0, 0], "second": [1, 1, 1, 1, 1]}


def test_photos_in_separate_async_tasks_do_not_share_either():
    async def photo(limit):
        retries.begin(limit)
        await asyncio.sleep(0)
        return sum(retries.take(1) for _ in range(6))

    async def both():
        return await asyncio.gather(asyncio.create_task(photo(2)), asyncio.create_task(photo(4)))

    assert asyncio.run(both()) == [2, 4]


def test_the_default_limit_is_ten_and_first_song_is_on():
    assert config.Settings(_env_file=None).max_retries == 10 and config.Settings(_env_file=None).max_retries_total == 30
    assert config.Settings(_env_file=None).first_song_only is True


def test_the_log_says_how_every_band_ended_and_why_a_retry_was_refused(monkeypatch):
    from PIL import Image
    from meetthemusic import main, systems
    seen = []
    monkeypatch.setattr(systems, "log_event", lambda event, *a, **k: seen.append((event, k)))
    monkeypatch.setattr(systems, "_read_crop", lambda crop, *a: systems.Piece(crop.tag, crop.top, bars=4, full_bars=2, musicxml="<x/>", from_tag=crop.tag))
    page = Image.new("RGB", (400, 1200), "white")
    crops = [systems.make_band_crop(page, t, (t * 300, t * 300, t * 300 + 200, t * 300 + 200), kind="piano") for t in (1, 2, 3)]
    pieces = [systems.Piece(t, t * 300, bars=4, full_bars=2, musicxml="<x/>", from_tag=t) for t in (1, 2, 3)]
    retries.begin(2)
    systems.reread_bad_bars(pieces, crops, page, main.settings, 4)
    assert [k["refused"] for e, k in seen if e == "reread_band"] == [["no fewer wrong bars"]] * 2
    summary = next(k for e, k in seen if e == "retries_summary")
    assert summary["kind"] == "piano" and summary["left_for_part"] == 0 and summary["tried"] == 2
    assert [b["result"] for b in summary["bands"]] == ["no better, and cut short: no retries left"] * 2 + ["never tried: no retries left"]


def test_ink_on_the_edge_of_a_cut_is_measured():
    from PIL import Image, ImageDraw, ImageOps
    from meetthemusic import systems
    band = Image.new("RGB", (400, 200), "white")
    ImageDraw.Draw(band).rectangle((100, 0, 119, 60), fill="black")
    edges = systems.ink_on_edges(ImageOps.expand(band, border=(0, systems.PAD_PX, 0, systems.PAD_PX), fill=(255, 255, 255)))
    assert 0.03 < edges["top"] < 0.1 and edges["bottom"] == 0


def test_the_piano_and_the_solo_each_have_ten_and_all_parts_together_thirty():
    retries.begin(10, 30)
    assert [retries.take(12, part) for part in ("piano", "solo")] == [10, 10]
    assert retries.left("solo") == 0 and retries.left("line") == 10
    assert retries.take(12, "line") == 10
    assert retries.take(5, "a fourth part") == 0  # 30 in all


def test_no_retry_starts_when_the_time_is_nearly_up():
    from meetthemusic import progress
    context = contextvars.copy_context()

    def photo():
        now = progress.begin(180)
        retries.begin(10)
        early = retries.take(1)
        now.started -= 160
        return early, retries.take(1)

    assert context.run(photo) == (1, 0)
