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
import sys
import textwrap
from types import SimpleNamespace

LEFT_ZONE_UNITS = 12  # how far from the staff's left end a clef or key shape still counts as "at the start"

STATE = SimpleNamespace(boxes=[], voice_of={}, carry={}, force=None, steps=[])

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

    def parse_staffs_with_voices(debug, staffs, *args, **kwargs):
        STATE.voice_of = {id(s): v for row in staffs for v, s in enumerate(row.staffs)}
        STATE.carry = {}
        return parse_staffs(debug, staffs, *args, **kwargs)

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
