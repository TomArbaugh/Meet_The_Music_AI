"""Save the theory chapters of Open Music Theory 2e from its LibreTexts copy (CC BY-SA 4.0).

    python scripts/fetch_libretexts.py <empty output folder>

Fetches parts 01-11 (Fundamentals ... Rhythm and Meter) and every section page under them; skips
front matter, anthology, workbook, ear-training appendix and back matter. LibreTexts' robots.txt asks for
a 5-second delay between requests, so this takes about 10 minutes. Pages already saved are not fetched again.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = "https://human.libretexts.org/Bookshelves/Music/Music_Theory/Open_Music_Theory_2e_(Gotham_et_al.)"
PARTS = ["01%3A_Fundamentals", "02%3A_Counterpoint_and_Galant_Schemas", "03%3A_Form",
         "04%3A_Diatonic_Harmony_Tonicization_and_Modulation", "05%3A_Chromaticism", "06%3A_Jazz",
         "07%3A_Popular_Music", "08%3A_20th-_and_21st-Century_Techniques", "09%3A_Twelve-Tone_Music",
         "10%3A_Orchestration", "11%3A_Rhythm_and_Meter"]
DELAY = 5  # seconds between requests, as the site's robots.txt asks
UA = "MeetTheMusic-library-builder (personal project; polite 5s crawl)"


def get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=40) as response:
        return response.read().decode("utf-8", errors="replace")


def children(html: str, url: str) -> list[str]:
    found = re.findall(r'href="(' + re.escape(url) + r'/[^"#?]+)"', html)
    return list(dict.fromkeys(found))


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    queue = [f"{ROOT}/{p}" for p in PARTS]
    seen: set[str] = set()
    manifest = []
    last = 0.0
    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        name = url[len(ROOT) + 1 :].replace("/", "__") + ".html"
        path = out / name
        if path.exists():
            html = path.read_text(encoding="utf-8", errors="replace")
        else:
            time.sleep(max(0.0, DELAY - (time.time() - last)))
            last = time.time()
            try:
                html = get(url)
            except Exception as exc:  # noqa: BLE001
                print(f"FAILED {url}: {exc}", flush=True)
                manifest.append({"url": url, "file": None, "error": str(exc)})
                continue
            path.write_text(html, encoding="utf-8")
        kids = children(html, url)
        queue = kids + queue  # depth first: sections of this part before the next part
        manifest.append({"url": url, "file": name, "children": len(kids)})
        print(f"saved {name} ({len(html) // 1024} KB, {len(kids)} children), {len(queue)} queued", flush=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"done: {sum(1 for m in manifest if m['file'])} pages, {sum(1 for m in manifest if not m['file'])} failed")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
