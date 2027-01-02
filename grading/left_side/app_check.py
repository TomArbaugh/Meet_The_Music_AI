"""The app's own code (meetthemusic/starts.py) on the 14 photos, scored like the final table of round 3. Claude's answers are the recorded ones.
  app_check.py [page ...]"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
import pillow_heif  # noqa: E402
from corpus import OUT, TRUTH  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402
from results3 import kind  # noqa: E402

from meetthemusic import main as app, recheck, starts  # noqa: E402
from meetthemusic.llm import LineStart  # noqa: E402

pillow_heif.register_heif_opener()
pages = {(p := json.loads(x))["page"]: p for x in (OUT / "pages.jsonl").read_text().splitlines()}
total = [0, 0.0, 0]
for name, truth in TRUTH.items():
    if sys.argv[1:] and name not in sys.argv[1:]:
        continue
    photo = next(p for p in (Path.home() / "Desktop" / "music-for-app").rglob("*.HEIC") if p.stem == name)
    full = ImageOps.exif_transpose(Image.open(photo)).convert("RGB").rotate(truth["turn"], expand=True)
    page = full.copy()
    page.thumbnail((app.settings.work_long_side_px,) * 2, Image.Resampling.LANCZOS)
    found = starts.look(page, full.convert("L"), app.settings)
    want = [kind(t) for t in truth["staves"]]
    clear = sum(k == "clear" for k, _ in want) + sum(q[2] == "clear" for q in truth.get("missed", []))

    def score():
        pairs = [(s, *want[s.staff - 1]) for s in found]
        return sum(k == "clear" and (s.clef, s.sharps) == w for s, k, w in pairs), [(s.staff, s.clef, s.sharps, k, w) for s, k, w in pairs if s.clef and (s.clef, s.sharps) != w]
    alone, wrong = (starts.settle(found, [], []), score())[1]
    looks = [a for a in pages[name]["claude"]["old"] if not isinstance(a, str)]
    boxes = sorted(recheck.staves_on(page).staves, key=lambda s: s.top + s.bottom) if looks else []
    with_claude = []
    for a in looks:
        starts.settle(found, [LineStart(**x) for x in a], boxes)
        with_claude.append(score()[0])
    mean = sum(with_claude) / len(with_claude) if with_claude else alone
    total = [total[0] + clear, total[1] + alone, total[2] + mean]
    print(f"{name:18} clear {clear:2}  homr alone {alone:2}  with Claude {with_claude}  homr alone said something else: {wrong}", flush=True)
print("total", total)
