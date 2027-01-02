"""homr_run.py on a whole page with everything kept: homr's own page, each staff as its reader sees it, every symbol it read there with how sure it was (the
share its best guess got), where the staff is on the page it was given, whether its clef was carried over from the line above, and how long each part took.

    python homr_recorded2.py <folder> <homr_run.py> <image>
"""
import json
import sys
import time
from pathlib import Path

folder, runner, image = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
folder.mkdir(parents=True, exist_ok=True)
sys.argv = [runner, image]
sys.path[0] = str(Path(runner).parent)
began = time.time()

import homr.resize as resize  # noqa: E402

made = resize.resize_image


def resize_image(array):
    from PIL import Image
    out = made(array)
    Image.fromarray(out[..., ::-1] if out.ndim == 3 else out).convert("RGB").save(folder / "homr-page.jpg", quality=88)
    return out


resize.resize_image = resize_image
import homr.staff_parsing as parsing  # noqa: E402
import homr.transformer.staff2score as s2s  # noqa: E402
import numpy as np  # noqa: E402

import homr_run  # noqa: E402

SURE, staves = [], []


class Watched:
    """homr's reader takes its best guess at every step; this notes how large a share that guess had."""

    def __init__(self, real):
        self.__dict__["real"] = real

    def __getattr__(self, name):
        return getattr(self.real, name)

    def get_outputs(self):
        out = self.real.get_outputs()
        v = out[0].numpy()[0, -1].astype(np.float64)
        p = np.exp(v - v.max())
        SURE.append(float(p.max() / p.sum()))
        return out


get_decoder, predict = s2s.get_decoder, s2s.Staff2Score.predict


def watched_decoder(config):
    d = get_decoder(config)
    d.io_binding = Watched(d.io_binding)
    return d


def sure_predict(self, image):
    SURE.clear()
    out = predict(self, image)
    for symbol, p in zip(out, SURE):
        symbol.sure = round(p, 4)
    return out


s2s.get_decoder, s2s.Staff2Score.predict = watched_decoder, sure_predict
tromr, parse = parsing.parse_staff_tromr, parsing.parse_staff_image


def parse_staff_tromr(staff_image, staff, config):
    from PIL import Image
    name = f"homr-staff-{len(staves) + 1:02}.png"
    Image.fromarray(staff_image).convert("L").save(folder / name)
    staves.append({"picture": name, "carried_clef": homr_run.STATE.force is not None})
    return tromr(staff_image=staff_image, staff=staff, config=config)


def parse_staff_image(debug, index, staff, image, regions, config, page_to_input_image=parsing.identity):
    started = time.time()
    halves = staff.split() if staff.is_grandstaff else [staff]
    where = []
    for half in halves:
        p = min(half.grid, key=lambda g: g.x)
        where.append([float(v) for v in page_to_input_image((p.x, float(np.mean(p.y))))])
    out = parse(debug, index, staff, image, regions, config, page_to_input_image)
    staves[-1].update(at=where, seconds=round(time.time() - started, 3), symbols=[
        {"read": s.rhythm, "pitch": s.pitch, "lift": s.lift, "position": s.position, "sure": getattr(s, "sure", None), "xy": [round(float(v)) for v in s.image_coordinates] if s.image_coordinates else None} for s in out])
    (folder / "homr-staves.json").write_text(json.dumps({"staves": staves, "until_reading_began": round(started - began, 2) if len(staves) == 1 else None}))
    return out


parsing.parse_staff_tromr, parsing.parse_staff_image = parse_staff_tromr, parse_staff_image
homr_run.main()
