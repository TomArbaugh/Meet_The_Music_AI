"""What a reading looked like after every step, so a wrong note can be traced to the step that made it.

A page goes through many steps (note reader, line-by-line reading, short bars read again, layout, filler rests...), and each one hands on a
new MusicXML. `stage()` logs the music after a step (`reading_stage`): bars, notes, rests, clefs, keys, time signatures, sharps and flats,
bars that don't add up, and which bars the step changed, before and after. `report()` logs one line per reading (`reading_report`) with
what is needed to check a page by hand, in twelve numbered groups (see LOGGING.md).

With MT_LOG_DIR set (the default in development) the files behind the log are kept too: .data/readings/<time>-<request id>/ holds the page
as the note reader saw it, every crop, homr's own output and the MusicXML after each step. Production logs the lines and keeps no files.

Bars are written the way the answer keys in grading/ are: "C4:1 E4+G4:.5 r:.5", lengths in quarter notes, voices split by " / ".
r is a rest, x a hidden rest or a gap (nothing on the page), ~ a note held over from the one before.
"""
from __future__ import annotations

import contextvars
import re
import shutil
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from .logging_setup import log_event, request_id_var

KEEP_READINGS = 20  # folders of files kept in development
MAX_CHANGES = 24  # changed bars written out per step
_ALTER = {-2: "bb", -1: "b", 0: "", 1: "#", 2: "##"}
_CLEFS = {("G", 2): "treble", ("F", 4): "bass", ("C", 3): "alto", ("C", 4): "tenor"}


def _num(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") or "0"


def outline(xml: str) -> list[dict[str, Any]]:
    """Every staff of the music, top to bottom, read straight from the MusicXML (no music21, so it takes a few milliseconds).
    Bars are counted from 1 in the order they come, as the page shows them."""
    # The documents come from homr and music21 on this server, never from a visitor.
    root = ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", xml, count=1))  # noqa: S314
    staves: list[dict[str, Any]] = []
    for part in root.findall("part"):
        rows: dict[int, dict[str, Any]] = {}
        divisions, meter = 1.0, None

        def row(n: int) -> dict[str, Any]:
            return rows.setdefault(n, {"clefs": [], "keys": [], "times": [], "bars": []})

        for number, measure in enumerate(part.findall("measure"), start=1):
            at, last, reach = 0.0, None, 0.0
            voices: dict[int, dict[str, list]] = {}
            for el in measure:
                if el.tag == "attributes":
                    divisions = float(el.findtext("divisions") or divisions)
                    for k in el.findall("key"):
                        row(int(k.get("number", 1)))["keys"].append([number, int(k.findtext("fifths") or 0)])
                    for t in el.findall("time"):
                        if t.findtext("beats"):
                            meter = (t.findtext("beats"), t.findtext("beat-type"))
                            row(int(t.get("number", 1)))["times"].append([number, "/".join(meter)])
                    for c in el.findall("clef"):
                        sign, line = c.findtext("sign") or "?", int(c.findtext("line") or 0)
                        name = _CLEFS.get((sign, line), f"{sign}{line}") + (" 8va" if c.findtext("clef-octave-change") not in (None, "0") else "")
                        row(int(c.get("number", 1)))["clefs"].append([number, round(at + 1, 2), name])
                elif el.tag in ("backup", "forward"):
                    at += (1 if el.tag == "forward" else -1) * float(el.findtext("duration") or 0) / divisions
                    reach = max(reach, at)
                elif el.tag == "note":
                    length = float(el.findtext("duration") or 0) / divisions
                    staff, voice = int(el.findtext("staff") or 1), el.findtext("voice") or "1"
                    row(staff)
                    line = voices.setdefault(staff, {}).setdefault(voice, [])
                    if el.find("rest") is not None:
                        name, tied = "x" if el.get("print-object") == "no" else "r", False
                    else:
                        p = el.find("pitch")
                        name = "?" if p is None else (p.findtext("step") or "?") + _ALTER.get(round(float(p.findtext("alter") or 0)), "?") + (p.findtext("octave") or "")
                        tied = any(t.get("type") == "stop" for t in el.findall("tie"))
                    if el.find("chord") is not None and last is not None:
                        last["names"].append(name)
                        continue
                    last = {"at": at, "names": [name], "len": length, "tied": tied, "grace": el.find("grace") is not None}
                    line.append(last)
                    at += length
                    reach = max(reach, at)
            want = float(meter[0]) * 4 / float(meter[1]) if meter and meter[0].isdigit() else None
            for n in set(rows) | set(voices) or {1}:
                events = voices.get(n, {})
                own = max((e["at"] + e["len"] for v in events.values() for e in v), default=0.0)
                row(n)["bars"].append({"n": number, "want": want, "have": round(max(own, reach if len(rows) < 2 else own), 3), "voices": [events[v] for v in sorted(events)]})
        staves += [rows[n] for n in sorted(rows)]
    return staves


def bar_text(bar: dict[str, Any]) -> str:
    """One bar as text. A place where a voice is silent and nothing is written is shown as x too."""
    out = []
    for voice in bar["voices"]:
        at, items = 0.0, []
        for e in voice:
            if e["at"] > at + 1e-3:
                items.append(f"x:{_num(e['at'] - at)}")
            items.append("+".join(e["names"]) + (":g" if e["grace"] else f":{_num(e['len'])}") + ("~" if e["tied"] else ""))
            at = max(at, e["at"] + e["len"])
        out.append(" ".join(items))
    return " / ".join(out) or "(empty)"


def _events(staff: dict[str, Any]):
    return ((b, e) for b in staff["bars"] for v in b["voices"] for e in v)


def _sounding(e: dict[str, Any]) -> bool:
    return e["names"][0] not in ("r", "x")


def summary(staff: dict[str, Any]) -> dict[str, Any]:
    """One staff in numbers."""
    signs = Counter({1: "sharps", -1: "flats"}.get((n.count("#") > 0) - ("b" in n), "plain") for _, e in _events(staff) if _sounding(e) for n in e["names"])
    return {
        "bars": len(staff["bars"]),
        "notes": sum(len(e["names"]) for _, e in _events(staff) if _sounding(e)),
        "rests": sum(e["names"][0] == "r" for _, e in _events(staff)),
        "hidden_rests": sum(e["names"][0] == "x" for _, e in _events(staff)),
        "clefs": staff["clefs"], "keys": staff["keys"], "times": staff["times"], "signs": dict(signs),
        "wrong_bars": [[b["n"], b["have"], b["want"]] for b in staff["bars"] if b["want"] and abs(b["have"] - b["want"]) > 0.01],
        "empty_bars": [b["n"] for b in staff["bars"] if not any(_sounding(e) for v in b["voices"] for e in v)],
    }


class Trace:
    """One reading: its folder (if files are kept), and the music as the last step left it."""

    def __init__(self, folder: Path | None):
        self.folder, self.count, self.last = folder, 0, None
        self.facts: dict[str, Any] = {}  # what each reader said about the page, for the report at the end
        self._lock = threading.Lock()  # crops are read several at a time

    def path(self, name: str) -> Path | None:
        if self.folder is None:
            return None
        with self._lock:
            self.count += 1
            return self.folder / f"{self.count:03d}-{re.sub(r'[^A-Za-z0-9._-]+', '_', name)}"


_trace: contextvars.ContextVar[Trace | None] = contextvars.ContextVar("reading_trace", default=None)


def begin(log_dir: str) -> Trace:
    """Start following a reading. `log_dir`: where the log file is kept; empty means no files."""
    folder = None
    if log_dir:
        root = Path(log_dir).parent / "readings"
        folder = root / f"{time.strftime('%Y%m%d-%H%M%S')}-{(request_id_var.get() or 'none')[:12]}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for old in sorted(p for p in root.iterdir() if p.is_dir())[:-KEEP_READINGS]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError as exc:  # a full or read-only disk must not stop a reading
            log_event("trace_files_off", error=str(exc)[:200])
            folder = None
    trace = Trace(folder)
    _trace.set(trace)
    log_event("reading_started", files=str(folder) if folder else None)
    return trace


def fact(**facts: Any) -> None:
    """Remember what a reader said about the page (Claude's clef, homr's key...), for the report at the end."""
    if trace := _trace.get():
        trace.facts.update(facts)


def save(name: str, content: Any) -> str | None:
    """Keep a file of this reading: text, or a picture. Returns its name, or None when files aren't kept."""
    trace = _trace.get()
    path = trace.path(name) if trace else None
    if path is None or content is None:
        return None
    try:
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            content.convert("RGB").save(path, quality=80)
    except OSError as exc:
        log_event("trace_file_failed", file=path.name, error=str(exc)[:200])
        return None
    return path.name


def stage(name: str, xml: str, **why: Any) -> None:
    """Log the music as this step left it, and what the step changed. Never stops a reading."""
    trace = _trace.get()
    if trace is None:
        return
    try:
        staves = outline(xml)
        texts = [[bar_text(b) for b in s["bars"]] for s in staves]
        before, trace.last = trace.last, texts
        same_shape = before is not None and [len(s) for s in before] == [len(s) for s in texts]
        changed = [{"staff": s + 1, "bar": b + 1, "was": old, "now": new}
                   for s, (olds, news) in enumerate(zip(before, texts)) for b, (old, new) in enumerate(zip(olds, news)) if old != new] if same_shape else []
        fields: dict[str, Any] = {"step": name, "staves": [summary(s) for s in staves], "changed_bars": len(changed) if same_shape else None, "changes": changed[:MAX_CHANGES]}
        if not same_shape:  # the first reading, or a new one: every bar is written out
            fields["bars"] = texts
            fields["bars_before"] = [len(s) for s in before] if before is not None else None
        log_event("reading_stage", file=save(f"{name}.musicxml", xml), **fields, **why)
    except Exception as exc:  # noqa: BLE001
        log_event("trace_failed", step=name, error=f"{type(exc).__name__}: {exc}"[:200])


def report(xml: str, analysis: Any, playback: Any) -> None:
    """One line that holds what is needed to check the reading against the page, in the order of the twelve checks in LOGGING.md."""
    trace = _trace.get()
    if trace is None:
        return
    try:
        said = trace.facts
        staves = outline(xml)
        sums = [summary(s) for s in staves]
        chords: dict[int, list[str]] = {}
        for c in analysis.chords:
            chords.setdefault(c.measure or 0, []).append(c.symbol)
        voice1 = {round(e[0], 2) for e in playback.events if e[3] == 1}
        log_event(
            "reading_report",
            c01_measures={"app": analysis.measures, "claude": said.get("claude_measures"), "per_staff": [s["bars"] for s in sums], "per_line": said.get("bars_per_line")},
            c02_notes={"per_staff": [s["notes"] for s in sums]},
            c03_key={"used": analysis.key_signature, "estimated": analysis.estimated_key, "chosen_by": said.get("key_chosen_by"),
                     "claude_sharps": said.get("claude_sharps"), "homr_sharps": said.get("homr_sharps"), "per_staff": [s["keys"] for s in sums]},
            c04_time={"used": analysis.time_signatures, "claude": said.get("claude_time"), "homr": said.get("homr_times"), "per_staff": [s["times"] for s in sums]},
            c05_clefs={"claude": said.get("claude_clef"), "homr": said.get("homr_clef"), "per_staff": [s["clefs"] for s in sums]},
            c06_chords={"lined_up": analysis.chords_aligned, "by_bar": chords, "not_understood": [[c.measure, c.symbol] for c in analysis.chords if not c.pitches],
                        "played_at": len(voice1)},
            c07_staves={"per_staff_notes": [s["notes"] for s in sums], "solo_line": said.get("claude_solo_line")},
            c08_signs={"per_staff": [s["signs"] for s in sums], "key_put_back": said.get("key_put_back")},
            c09_bar_numbers={"first": analysis.first_measure, "last": analysis.last_measure, "same_in_every_staff": len({s["bars"] for s in sums}) <= 1},
            c10_beats={"wrong_bars": [s["wrong_bars"] for s in sums], "read_wrong": said.get("bars_padded"), "read_long": said.get("bars_long")},
            c11_staves_joined={"claude": said.get("claude_staves"), "app": len(staves)},
            c12_rests={"per_staff": [s["rests"] for s in sums], "hidden": [s["hidden_rests"] for s in sums], "empty_bars": [s["empty_bars"] for s in sums]},
            bars=[[bar_text(b) for b in s["bars"]] for s in staves],
        )
    except Exception as exc:  # noqa: BLE001
        log_event("trace_failed", step="report", error=f"{type(exc).__name__}: {exc}"[:200])
