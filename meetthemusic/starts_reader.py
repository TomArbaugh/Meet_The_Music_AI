"""homr's reader on the starts of a page's staves (starts.py). A process of its own, as homr_run.py is.

    python starts_reader.py <strips.npy> <looks.json> <sure>

strips: one 256 x 1280 picture for every start. looks: for each, the clef and key homr reads and how sure it is (the share its best guess has among all it
could say). A strip it is less than `sure` of the clef on is looked at again, softly sharpened. Reading stops at the first note, so a look takes a
fraction of a second.
"""
import inspect
import json
import sys
import textwrap
from types import SimpleNamespace

import numpy as np

CLEFS = {"clef_F4": "bass", "clef_G2": "treble", "clef_C3": "alto", "clef_C4": "tenor"}
_P = SimpleNamespace(sure=[])


def model():
    from homr.transformer import decoder_inference as di
    from homr.transformer.configs import Config
    from homr.transformer.staff2score import Staff2Score

    src = textwrap.dedent(inspect.getsource(di.ScoreDecoder.generate)).splitlines()
    at = [i for i, x in enumerate(src) if "symbols.append(symbol)" in x]
    if len(at) != 1:
        raise RuntimeError("homr's decoder loop is not the one this was written for")
    pad = src[at[0]][:len(src[at[0]]) - len(src[at[0]].lstrip())]
    src[at[0] + 1:at[0] + 1] = [pad + x for x in ("_v = rhythmsp[0, -1].astype(np.float64); _v = np.exp(_v - _v.max()); _v /= _v.sum()",
                                                  "_P.sure.append(round(float(_v.max()), 4))",
                                                  "if rhythm_token[0].startswith(('note', 'rest', 'measureRest')) or 'barline' in rhythm_token[0] or step > 11: break")]
    space = dict(vars(di)) | {"_P": _P}
    exec(compile("\n".join(src), "<starts_reader>", "exec"), space)  # noqa: S102
    di.ScoreDecoder.generate = space["generate"]
    c = Config()
    c.use_gpu_inference = False
    return Staff2Score(c)


def look(reader, strip) -> dict:
    _P.sure.clear()
    got = {"clef": None, "key": None}
    for symbol, sure in zip(reader.predict(strip), list(_P.sure)):
        if symbol.rhythm.startswith("clef") and got["clef"] is None:
            got["clef"] = [CLEFS.get(symbol.rhythm, symbol.rhythm), sure]
        elif symbol.rhythm.startswith("keySignature") and got["key"] is None:
            got["key"] = [int(symbol.rhythm.split("_")[1]), sure]
    return got


def main() -> None:
    import cv2

    strips, least, reader = np.load(sys.argv[1]), float(sys.argv[3]), model()
    out = []
    for strip in strips:
        looks = [look(reader, strip)]
        if not looks[0]["clef"] or looks[0]["clef"][1] < least:
            sharp = strip + 1.5 * (strip.astype(np.float32) - cv2.GaussianBlur(strip, (0, 0), 1.5))
            looks.append(look(reader, np.clip(sharp, 0, 255).astype(np.uint8)))
        out.append(looks)
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(out, f)


if __name__ == "__main__":
    main()
