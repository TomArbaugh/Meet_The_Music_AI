"""homr's reader on a picture of one staff's start, with how sure it is of the clef, key and time. It stops at the first note, so a look takes a fraction of a second."""
import inspect
import textwrap
import threading
from types import SimpleNamespace

import cv2
import numpy as np

_P = SimpleNamespace(sure=[], lock=threading.Lock())
_model = None


def model():
    global _model
    if _model is None:
        from homr.transformer import decoder_inference as di
        from homr.transformer.configs import Config
        from homr.transformer.staff2score import Staff2Score
        src = textwrap.dedent(inspect.getsource(di.ScoreDecoder.generate)).splitlines()
        at = [i for i, x in enumerate(src) if "symbols.append(symbol)" in x]
        assert len(at) == 1
        pad = src[at[0]][:len(src[at[0]]) - len(src[at[0]].lstrip())]
        src[at[0] + 1:at[0] + 1] = [pad + x for x in ("_v = rhythmsp[0, -1].astype(np.float64); _v = np.exp(_v - _v.max()); _v /= _v.sum(); _o = _v.argsort()[::-1][:3]",
                                                      "_P.sure.append([(self.inv_rhythm_vocab[int(i)], round(float(_v[i]), 4)) for i in _o])",
                                                      "if rhythm_token[0].startswith(('note', 'rest', 'measureRest')) or 'barline' in rhythm_token[0] or step > 11: break")]
        space = dict(vars(di)) | {"_P": _P}
        exec(compile("\n".join(src), "<reader>", "exec"), space)  # noqa: S102
        di.ScoreDecoder.generate = space["generate"]
        c = Config()
        c.use_gpu_inference = False
        _model = Staff2Score(c)
    return _model


def canvas(crop, lines, space, size):
    """The crop on the 1280×256 white strip homr reads from, its staff `size` pixels from line to line and in the middle. Returns (strip, top line on it)."""
    k = size / space
    small = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    out = np.full((256, 1280), 255, np.uint8)
    top = lines * k
    dy = round(128 - 2 * size - top)
    y0, y1 = max(dy, 0), min(dy + small.shape[0], 256)
    w = min(small.shape[1], 1280)
    out[y0:y1, :w] = small[y0 - dy:y1 - dy, :w]
    return out, top + dy


def read(strip, top, size):
    """{clef, key, time: (what, how sure)} with None for what it read nothing of, and everything it considered."""
    from homr.number_recognition import StaffLines, _get_reader, crop_at
    with _P.lock:
        _P.sure.clear()
        symbols = model().predict(strip)
        sure = list(_P.sure)
    got = {"clef": None, "key": None, "time": None}
    for symbol, considered in zip(symbols, sure):
        r, p = symbol.rhythm, considered[0][1]
        if r.startswith("clef") and got["clef"] is None:
            got["clef"] = ({"clef_F4": "bass", "clef_G2": "treble", "clef_C3": "alto", "clef_C4": "tenor"}.get(r, r), p)
        elif r.startswith("keySignature") and got["key"] is None:
            got["key"] = (int(r.split("_")[1]), p)
        elif r.startswith("timeSignature") and got["time"] is None:
            xy = np.asarray(symbol.coordinates, float).reshape(-1)
            n = _get_reader().read([crop_at(strip, float(xy[0]), StaffLines(top, size))])[0]
            got["time"] = (f"{n.numerator}/{n.denominator}" if n.numerator and n.denominator else r.replace("timeSignature", "?"), round(n.probability_time_signature if n.numerator and n.denominator else p, 4))
    return got | {"considered": sure}
