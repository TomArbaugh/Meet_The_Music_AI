"""homr_run.py, with every picture homr makes for itself kept: the page after homr cropped and resized it, and each staff as its reader sees it,
with the clef, key and time it read there. Nothing about the reading changes unless LS_HOMR_WIDTH asks for another page width than homr's own 1920.

    python homr_recorded.py <folder to record in> <homr_run.py> <image>
"""
import json
import os
import runpy
import sys
from pathlib import Path

folder, runner, image = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
folder.mkdir(parents=True, exist_ok=True)
sys.argv = [runner, image]
sys.path[0] = str(Path(runner).parent)

import homr.resize as resize  # noqa: E402

width = int(os.environ.get("LS_HOMR_WIDTH", "0"))
if width:
    resize.calc_target_image_size = lambda w, h: (width, round(h * width / w))
made = resize.resize_image


def resize_image(array):
    from PIL import Image
    out = made(array)
    Image.fromarray(out).convert("RGB").save(folder / "homr-page.jpg", quality=88)
    return out


resize.resize_image = resize_image
import homr.staff_parsing as parsing  # noqa: E402

read, staves = parsing.parse_staff_tromr, []


def parse_staff_tromr(staff_image, staff, config):
    from PIL import Image
    name = f"homr-staff-{len(staves) + 1:02}.png"
    Image.fromarray(staff_image).convert("L").save(folder / name)
    out = read(staff_image=staff_image, staff=staff, config=config)
    opening = []
    for symbol in out:
        if symbol.rhythm.startswith(("note", "rest", "measureRest", "barline")):
            break
        opening.append(symbol.rhythm)
    staves.append({"picture": name, "opening": opening, "top": float(staff.min_y), "bottom": float(staff.max_y)})
    (folder / "homr-staves.json").write_text(json.dumps(staves))
    return out


parsing.parse_staff_tromr = parse_staff_tromr
runpy.run_path(runner, run_name="__main__")
