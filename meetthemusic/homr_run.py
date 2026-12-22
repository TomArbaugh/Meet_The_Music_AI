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

LEFT_ZONE_UNITS = 12  # how far from the staff's left end a clef or key shape still counts as "at the start"

STATE = SimpleNamespace(boxes=[], voice_of={}, carry={}, force=None, steps=[], to_input=None, input_shape=None)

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

    def repair_unless_single_staves(debug, staffs):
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
        sidecar = os.environ.get("MT_STAFF_JSON")
        if sidecar:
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
                        "tl": float(tl), "bl": float(bl), "tr": float(tr), "br": float(br), "unit": float(unit)}

            def _singles(st):
                halves = st.split() if getattr(st, "is_grandstaff", False) else None
                return list(halves) if halves else [st]

            boxes = sorted((_box(one) for row in staffs for st in row.staffs for one in _singles(st)), key=lambda b: b["min_y"])
            with open(sidecar, "w", encoding="utf-8") as f:
                json.dump({"image_h": int(shape[0]), "image_w": int(shape[1]), "staffs": boxes}, f)
            eprint(f"Staves: wrote the positions of {len(boxes)} staves to {sidecar}")
            if os.environ.get("MT_DETECT_ONLY") == "1":
                raise SystemExit(0)  # the caller only wanted to know where the staves are
        if os.environ.get("MT_STAVES_PER_SYSTEM") == "1":
            # The page is single-line (Claude read that from the photo): homr must not pair staves into grand staves.
            apart = single_staves(staffs)
            eprint(f"Staves: the page has one staff per system, so {len(staffs)} rows became {len(apart)}")
            for line in _describe(apart):
                eprint("Staves: now", line)
            staffs = apart
        STATE.voice_of = {id(s): v for row in staffs for v, s in enumerate(row.staffs)}
        STATE.carry = {}
        eprint("Staves: voices", sorted(set(STATE.voice_of.values())), "rows per voice", {v: list(STATE.voice_of.values()).count(v) for v in set(STATE.voice_of.values())})
        voices = parse_staffs(debug, staffs, *args, **kwargs)
        eprint("Staves: homr returned", len(voices), "voice(s); systems (newlines) per voice:",
               [sum(1 for sym in voice if getattr(sym, "rhythm", "") == "newline") for voice in voices],
               "; symbols per voice:", [len(voice) for voice in voices])
        return voices

    def parse_staff_image_carrying_clef(*args, **kwargs):
        staff = args[2] if len(args) > 2 else kwargs["staff"]  # noqa: PLR2004
        index = args[1] if len(args) > 1 else kwargs["index"]
        voice = STATE.voice_of.get(id(staff), 0)
        printed = _has_clef_shape(staff)
        carried = STATE.carry.get(voice)
        forced = carried is not None and not printed
        STATE.force = [ids for ids, _ in carried] if forced else None
        STATE.steps = []
        try:
            result = parse_staff_image(*args, **kwargs)
        finally:
            STATE.force = None
        opening = _opening(STATE.steps)
        names = [r for _, r in opening if r != "chord"]
        if forced:
            eprint(f"Staff {index}: no clef or key printed at its start, keeping the previous ones ({', '.join(names)})")
        elif names and names[0].startswith("clef"):
            STATE.carry[voice] = opening
            eprint(f"Staff {index}: reads {', '.join(names)}" + (" (printed)" if printed else " (first staff)"))
        return result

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
