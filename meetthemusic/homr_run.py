"""Run homr (the music reader) with one change: a staff that prints no clef or key keeps the ones above it.

    python homr_run.py <image>        # same arguments and output files as the `homr` command

Why: homr reads every staff on its own, and on a staff with no clef at its left edge it guesses one.
On lead sheets, which print the clef and key only on the first line, it guesses wrong: a bass or alto clef
(so every pitch after that is wrong, because the notes are decoded under the clef it guessed) and "no key
signature" (so every B-flat after the first line comes out natural).

What this does, per staff (read top to bottom, separately for each voice of a grand staff):
  - A clef or key shape was found at the staff's left edge -> homr reads the staff freely, and the clef it
    reads replaces the carried one.
  - Nothing was found there -> the decoder's opening symbols are set to the previous staff's clef and key
    signature, so the notes are decoded under them.

A staff whose clef and key the app already settled from a picture of its start (starts.py, MT_STARTS) is read under those, whatever shapes
homr finds there.

On a page of single lines (MT_PAGE_LAYOUT is set) it also puts back the sharps and flats of the key that homr forgot (key_signs.py),
and reports the clef and key it saw printed at the start of the page (MT_LAYOUT_JSON).

The patch only touches homr's decoder loop through a source edit that must match exactly. If homr changes
and the edit no longer applies, this runs homr unmodified and says so on stderr.
"""
from __future__ import annotations

import inspect
import json
import os
import sys
import textwrap
from types import SimpleNamespace

try:
    from .key_signs import restore_key, scan_signs
except ImportError:  # run as a script
    from key_signs import restore_key, scan_signs

LEFT_ZONE_UNITS = 12  # how far from the staff's left end a clef or key shape still counts as "at the start"

CLEF_NAMES = {"clef_F4": "bass", "clef_G2": "treble", "clef_C3": "alto", "clef_C4": "tenor"}

STATE = SimpleNamespace(page=None, printed=None, guess=None, music_seen=False, held=None, sharps=None, heads=[], ink=None, boxes=[], found=None, voice_of={}, carry={}, known={}, force=None, steps=[], to_input=None, input_shape=None)

_ANCHOR = "lift_token = detokenize(lift_sample, self.inv_lift_vocab)"
_HOOK = """\
if _MT.force is not None and step < len(_MT.force):
    (rhythm_sample, pitch_sample, lift_sample,
     articulation_sample, slur_sample, position_sample) = (np.array([[v]]) for v in _MT.force[step])
_MT.steps.append((tuple(int(x[0][0]) for x in (rhythm_sample, pitch_sample, lift_sample,
                                                articulation_sample, slur_sample, position_sample)),
                  detokenize(rhythm_sample, self.inv_rhythm_vocab)[0]))
"""


def _patched_generate(decoder_module):
    source = textwrap.dedent(inspect.getsource(decoder_module.ScoreDecoder.generate))
    lines = source.splitlines()
    hits = [i for i, line in enumerate(lines) if _ANCHOR in line]
    if len(hits) != 1:
        raise RuntimeError("homr's decoder loop is not the one this patch was written for")
    indent = lines[hits[0]][: len(lines[hits[0]]) - len(lines[hits[0]].lstrip())]
    lines[hits[0] : hits[0]] = [indent + h if h else h for h in _HOOK.splitlines()]
    namespace = dict(vars(decoder_module))
    namespace["_MT"] = STATE
    exec(compile("\n".join(lines), "<homr_run: ScoreDecoder.generate>", "exec"), namespace)  # noqa: S102
    return namespace["generate"]


def _opening(steps):
    """The decoder steps that set the clef and key before the first note, rest or barline."""
    leading = []
    for ids, rhythm in steps:
        if rhythm.startswith(("note", "rest", "measureRest")) or "barline" in rhythm:
            break
        leading.append((ids, rhythm))
    ends = [i for i, (_, r) in enumerate(leading) if r.startswith(("clef", "keySignature"))]
    return leading[: ends[-1] + 1] if ends else []


def _settled_opening(there: list) -> list:
    """The decoder steps that say this clef and key, for one staff, or for the two of a grand staff (which homr writes as one, with one key)."""
    from homr.transformer.configs import Config  # noqa: PLC0415

    say = Config().rhythm_vocab
    shapes = {name: shape for shape, name in CLEF_NAMES.items()}
    steps = []
    for lower, one in enumerate(there):
        if lower:
            steps.append(((say["chord"], 0, 0, 0, 0, 0), "chord"))
        shape = shapes[one["clef"]]
        steps.append(((say[shape], 1, 1, 1, 1, 3 if lower else 1), shape))  # 1 and 3: the upper and the lower staff
    sign = f"keySignature_{there[-1]['sharps']}"
    return [*steps, ((say[sign], 0, 0, 0, 0, 0), sign)]


def _settled(rows, back) -> dict:
    """{staff: its settled opening} for the staves the app knows the start of (MT_STARTS): told by their place on the page, or, for a piece
    cut from it, by their order."""
    told = json.loads(os.environ.get("MT_STARTS") or "null")
    if not told:
        return {}
    halves = {id(st): (list(st.split()) if getattr(st, "is_grandstaff", False) else [st]) for row in rows for st in row.staffs}
    singles = sorted((one for some in halves.values() for one in some), key=lambda one: one.min_y)
    found = {}
    if told["by"] == "order":
        if len(singles) == len(told["starts"]):
            found = {id(one): start for one, start in zip(singles, told["starts"])}
    else:
        for one in singles:
            left = min(one.grid, key=lambda p: p.x)
            x, y = back(left.x, (left.y[0] + left.y[-1]) / 2)
            space = abs(back(0, float(one.average_unit_size))[1] - back(0, 0)[1])
            away = [(abs(_height(s["line"], x) - y), i) for i, s in enumerate(told["starts"])]
            if away and min(away)[0] < 2 * space:
                found[id(one)] = told["starts"][min(away)[1]]
    there = {staff: [found.get(id(one)) for one in some] for staff, some in halves.items()}
    return {staff: _settled_opening(some) for staff, some in there.items() if all(some)}


def _height(line, x: float) -> float:
    """Where a line given by its points, left to right, is at x."""
    if x <= line[0][0]:
        return line[0][1]
    for (x0, y0), (x1, y1) in zip(line, line[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1e-6)
    return line[-1][1]


def _has_clef_shape(staff) -> bool:
    unit = staff.average_unit_size
    for box in STATE.boxes:
        x, y = box.center
        if (
            staff.min_y - unit <= y <= staff.max_y + unit
            and staff.min_x - unit <= x <= staff.min_x + LEFT_ZONE_UNITS * unit
        ):
            return True
    return False


def _clef_at_start(staff) -> bool:
    """A clef, and not just a sharp or flat before the first note: a clef is wider. homr misses many clefs, so False only means that
    none was seen."""
    unit = staff.average_unit_size
    return any(
        min(box.size) >= 1.7 * unit
        and staff.min_y - 2 * unit <= box.center[1] <= staff.max_y + 2 * unit
        and staff.min_x - unit <= box.center[0] <= staff.min_x + 6 * unit
        for box in STATE.boxes
    )


def _put_back_key(index: int, staff, symbols: list, opening: list, printed: bool, settled: bool = False) -> list:
    """One line of a single-line page: notes the clef and key printed at the start of the music, then restores the key's sharps and
    flats (see key_signs.py)."""
    from homr.simple_logging import eprint

    names = [r for _, r in opening]
    clef = next((r for r in names if r.startswith("clef")), None)
    read = next((int(r.split("_")[1]) for r in names if r.startswith("keySignature_")), None)
    if not any(s.rhythm.startswith("note") for s in symbols):
        return symbols  # a ruled line under the title, an empty staff
    first, STATE.music_seen = not STATE.music_seen, True
    cut_out = bool(STATE.page.get("opening"))
    if first and printed and clef in CLEF_NAMES and read is not None and not cut_out:
        STATE.printed = {"clef": CLEF_NAMES[clef], "sharps": read, "one_key": True, "opening": opening}
    elif first and read is not None and not cut_out:
        STATE.guess = read  # less sure: no clef shape was found beside it
    if first:
        if STATE.printed:
            STATE.sharps = read
        elif cut_out or CLEF_NAMES.get(clef) == STATE.page.get("clef"):
            STATE.sharps = STATE.page.get("sharps")  # homr saw nothing printed (or this line is cut out): the page's key
    if (settled or printed and _clef_at_start(staff)) and read is not None and read != STATE.sharps:
        STATE.sharps = read  # the line prints a new key
        if STATE.printed and not first:
            STATE.printed["one_key"] = False
    if clef is None or STATE.sharps is None:
        return symbols
    signs = scan_signs(symbols, clef, staff, STATE.heads, STATE.ink)
    out, STATE.held, put_back, restored = restore_key(symbols, signs, STATE.sharps, STATE.held)
    eprint(f"Staff {index}: key {STATE.sharps}: {len(signs)} signs seen, key put back on {put_back} notes, {restored} naturals kept"
           f"; signs at {' '.join(symbols[i].pitch for i in sorted(signs)) or 'none'}"
           f"; changed {' '.join(a.pitch + b.lift for a, b in zip(symbols, out) if a.lift != b.lift) or 'none'}")
    return out


def install() -> None:
    import homr.main as main_module
    import homr.staff_parsing as parsing
    from homr.simple_logging import eprint
    from homr.transformer import decoder_inference

    generate = _patched_generate(decoder_inference)

    predict_symbols = main_module.predict_symbols
    parse_staffs = main_module.parse_staffs
    parse_staff_image = parsing.parse_staff_image

    def predict_symbols_and_keep_clefs(debug, predictions):
        symbols = predict_symbols(debug, predictions)
        STATE.boxes = list(symbols.clefs_keys)
        STATE.heads = [(n.center, n.size) for n in symbols.noteheads]
        STATE.ink = predictions.clefs_keys
        return symbols

    repair_systems = main_module.repair_systems

    def single_staves(rows):
        """Every staff on its own, top to bottom. homr fuses two staves it takes for a grand staff into one tall staff
        (`is_grandstaff`); it has the inverse (`split`), used here."""
        from homr.model import MultiStaff  # noqa: PLC0415

        out = []
        for row in rows:
            for staff in row.staffs:
                halves = staff.split() if getattr(staff, "is_grandstaff", False) else None
                out.extend(MultiStaff([half], []) for half in (halves or (staff,)))
        return sorted(out, key=lambda r: r.staffs[0].min_y)

    def _singles(st):
        halves = st.split() if getattr(st, "is_grandstaff", False) else None
        return list(halves) if halves else [st]

    def repair_unless_single_staves(debug, staffs):
        # Every staff on the page, before the repair below regroups them or drops one: the page is cut into its rows along these.
        STATE.found = [one for row in staffs for st in row.staffs for one in _singles(st)]
        if os.environ.get("MT_STAVES_PER_SYSTEM") != "1":
            return repair_systems(debug, staffs)
        # One staff per system (Claude read that from the photo): homr's grouping into grand staffs and its repair of "systems with
        # different numbers of staves" only invent pairs here and drop whole lines of music, so every staff stands alone.
        alone = single_staves(staffs)
        eprint(f"Staves: one staff per system, so homr's {len(staffs)} grouped rows became {len(alone)} single staves (no layout repair)")
        return alone

    def _describe(rows):
        return [f"row {n}: {len(row.staffs)} staff(s) at y=" + ",".join(str(int(st.min_y)) for st in row.staffs) for n, row in enumerate(rows)]

    def parse_staffs_with_voices(debug, staffs, *args, **kwargs):
        eprint(f"Staves: MT_STAVES_PER_SYSTEM={os.environ.get('MT_STAVES_PER_SYSTEM')!r}; homr found {len(staffs)} rows")
        for line in _describe(staffs):
            eprint("Staves: found", line)
        sidecar, everything = os.environ.get("MT_STAFF_JSON"), os.environ.get("MT_ALL_STAVES_JSON")
        if sidecar or everything:
            # Where homr found each staff (in the pixels of the image it worked on), top to bottom, so the page can be cut into systems.
            shape = STATE.input_shape if STATE.to_input and STATE.input_shape is not None else (args[0].shape if args and hasattr(args[0], "shape") else kwargs["image"].shape)
            def _back(x, y):
                return STATE.to_input((x, y)) if STATE.to_input else (x, y)

            def _box(st):
                # where the staff's top and bottom lines are at its left and right ends (the page is photographed at a tilt), in the
                # pixels of the picture we gave homr
                grid = sorted(st.grid, key=lambda p: p.x)
                (x0, tl), (x1, tr) = _back(grid[0].x, grid[0].y[0]), _back(grid[-1].x, grid[-1].y[0])
                (_, bl), (_, br) = _back(grid[0].x, grid[0].y[-1]), _back(grid[-1].x, grid[-1].y[-1])
                (_, top), (_, bottom) = _back(st.min_x, st.min_y), _back(st.max_x, st.max_y)
                unit = _back(0, float(st.average_unit_size))[1] - _back(0, 0)[1]
                return {"min_x": float(x0), "max_x": float(x1), "min_y": float(top), "max_y": float(bottom),
                        "tl": float(tl), "bl": float(bl), "tr": float(tr), "br": float(br), "unit": float(unit),
                        "clef": _clef_at_start(st)}

            def _write(name, singles):
                boxes = sorted((_box(one) for one in singles), key=lambda b: b["min_y"])
                with open(name, "w", encoding="utf-8") as f:
                    json.dump({"image_h": int(shape[0]), "image_w": int(shape[1]), "staffs": boxes}, f)
                eprint(f"Staves: wrote the positions of {len(boxes)} staves to {name}")

            if everything and STATE.found is not None:
                try:
                    _write(everything, STATE.found)
                except Exception as exc:  # noqa: BLE001 - only saves a second look for the staves
                    eprint(f"Staves: could not note them all ({exc})")
            if sidecar:
                _write(sidecar, [one for row in staffs for st in row.staffs for one in _singles(st)])
            if os.environ.get("MT_DETECT_ONLY") == "1":
                raise SystemExit(0)  # the caller only wanted to know where the staves are
        if os.environ.get("MT_STAVES_PER_SYSTEM") == "1":
            # The page is single-line (Claude read that from the photo): homr must not pair staves into grand staves.
            apart = single_staves(staffs)
            eprint(f"Staves: the page has one staff per system, so {len(staffs)} rows became {len(apart)}")
            for line in _describe(apart):
                eprint("Staves: now", line)
            staffs = apart
        try:
            STATE.known = _settled(staffs, lambda x, y: STATE.to_input((x, y)) if STATE.to_input else (x, y))
        except Exception as exc:  # noqa: BLE001 - without them homr reads the starts itself
            STATE.known = {}
            eprint(f"Staves: the settled starts could not be used ({exc})")
        STATE.voice_of = {id(s): v for row in staffs for v, s in enumerate(row.staffs)}
        STATE.carry = {}
        STATE.page = json.loads(os.environ.get("MT_PAGE_LAYOUT") or "null")
        STATE.printed, STATE.guess, STATE.music_seen, STATE.held, STATE.sharps = None, None, False, None, None
        if STATE.page and STATE.page.get("opening"):
            # A line cut out of its page: it opens with the clef and key the page's first line printed, unless it prints its own.
            STATE.carry = {0: [(tuple(ids), rhythm) for ids, rhythm in STATE.page["opening"]]}
        eprint("Staves: voices", sorted(set(STATE.voice_of.values())), "rows per voice", {v: list(STATE.voice_of.values()).count(v) for v in set(STATE.voice_of.values())})
        voices = parse_staffs(debug, staffs, *args, **kwargs)
        report = os.environ.get("MT_LAYOUT_JSON")
        if report and (STATE.printed or STATE.guess is not None):
            with open(report, "w", encoding="utf-8") as f:
                json.dump(STATE.printed or {"key_guess": STATE.guess}, f)
        eprint("Staves: homr returned", len(voices), "voice(s); systems (newlines) per voice:",
               [sum(1 for sym in voice if getattr(sym, "rhythm", "") == "newline") for voice in voices],
               "; symbols per voice:", [len(voice) for voice in voices])
        return voices

    def parse_staff_image_carrying_clef(*args, **kwargs):
        staff = args[2] if len(args) > 2 else kwargs["staff"]  # noqa: PLR2004
        index = args[1] if len(args) > 1 else kwargs["index"]
        voice = STATE.voice_of.get(id(staff), 0)
        settled = STATE.known.get(id(staff))
        printed = bool(settled) or _has_clef_shape(staff)
        carried = settled or STATE.carry.get(voice)
        forced = carried is not None and (bool(settled) or not printed)
        STATE.force = [ids for ids, _ in carried] if forced else None
        STATE.steps = []
        try:
            result = parse_staff_image(*args, **kwargs)
        finally:
            STATE.force = None
        opening = _opening(STATE.steps)
        names = [r for _, r in opening if r != "chord"]
        if settled:
            STATE.carry[voice] = settled
            eprint(f"Staff {index}: settled before, {', '.join(names)}")
        elif forced:
            eprint(f"Staff {index}: no clef or key printed at its start, keeping the previous ones ({', '.join(names)})")
        elif names and names[0].startswith("clef"):
            STATE.carry[voice] = opening
            eprint(f"Staff {index}: reads {', '.join(names)}" + (" (printed)" if printed else " (first staff)"))
        return _put_back_key(index, staff, result, opening, printed, bool(settled)) if STATE.page else result

    decoder_inference.ScoreDecoder.generate = generate
    main_module.predict_symbols = predict_symbols_and_keep_clefs
    main_module.parse_staffs = parse_staffs_with_voices
    detect = main_module.detect_staffs_in_image

    def detect_and_keep_mapping(image_path, *args, **kwargs):
        # homr crops the picture to the paper and resizes it before it finds the staves; its own mapping takes a point back to the
        # picture it was given. Keep it so the positions written to the sidecar are in the pixels of the picture we sent.
        result = detect(image_path, *args, **kwargs)
        try:
            import cv2  # noqa: PLC0415

            STATE.to_input, STATE.input_shape = result[5], cv2.imread(str(image_path)).shape
        except Exception as exc:  # noqa: BLE001
            eprint(f"Staves: could not keep homr's mapping to the input picture ({exc})")
        return result

    main_module.detect_staffs_in_image = detect_and_keep_mapping
    main_module.repair_systems = repair_unless_single_staves
    parsing.parse_staff_image = parse_staff_image_carrying_clef


def main() -> None:
    try:
        install()
    except Exception as exc:  # noqa: BLE001 - never let the patch stop a reading
        print(f"homr_run: clef carry-forward not applied ({exc}); running homr unchanged", file=sys.stderr)
    from homr.main import main as homr_main

    homr_main()


if __name__ == "__main__":
    main()
