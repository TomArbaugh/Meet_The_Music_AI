"""Every staff start of round 3 with what homr and Claude read there -> .data/left_side_round3/gallery.html (one file, pictures inside)."""
import base64
import html
import re
from collections import Counter

from corpus import OUT, TRUTH
from results3 import claude_says, homr, kind, pages


def says(clef, key):
    return f"{clef} {abs(key)}{'♯' if key > 0 else '♭' if key < 0 else ' sharps or flats'}" if clef else "nothing"


def img(path):
    return f'<img src="data:image/jpeg;base64,{base64.b64encode(path.read_bytes()).decode()}" alt="">'


out = ["""<!doctype html><meta charset="utf-8"><title>Left-side tests, round 3</title><style>body{font:15px/1.45 system-ui;margin:0;padding:20px;background:#f4f4f2;color:#222}
section{background:#fff;border:1px solid #ddd;border-radius:8px;padding:14px;margin:0 0 18px}.g{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.c{border-left:5px solid #999;padding-left:8px}.ok{border-color:#2e8b57}.bad{border-color:#c0392b}.un{border-color:#d9920a}img{width:100%;border:1px solid #ddd}small{display:block;color:#444}h1,h2{margin:0 0 8px}</style>
<h1>Every photo, new crops</h1><p>Green: right, or rightly nothing. Orange: printed, but homr wasn't sure enough. Red: wrong.</p>"""]
for name, t in TRUTH.items():
    p, new, old = pages[name], claude_says(pages[name], "new"), claude_says(pages[name], "old")
    short = re.sub(r"\W", "", name.replace(" ", "_"))
    out.append(f"<section><h2>{html.escape(name)}</h2><div class=g>")
    for s in p["staves"]:
        k, want = kind(s["truth"])
        clef, key, by = homr(s["looks"])
        ok = (clef, key) == want if want else clef is None
        printed = says(*want) + (" (squeezed by the fold)" if k == "tight" else "") if want else {"none": "nothing", "fold": "lost in the fold", "not": "not a start of this page's music"}[k]
        raw = s["looks"]["plain normal"]
        c = lambda d: ", ".join(f"{n}× {says(*v)}" for v, n in Counter(d.get(s["staff"], [])).most_common()) or "–"  # noqa: E731, B023
        out.append(f"<div class='c {'ok' if ok else 'bad' if clef else 'un'}'>{img(OUT / 'pictures' / f'{short}-new-{s['staff']}.jpg')}<b>{s['staff']}. Printed: {printed}</b>"
                   f"<small>homr: {says(clef, key) if clef else 'not sure'}{' (sharpened)' if by.startswith('soft') else ''} · first look {raw['clef'][0] if raw['clef'] else 'no clef'} {round(100 * raw['clef'][1]) if raw['clef'] else 0}%</small>"
                   f"<small>Claude, new crops: {c(new)}</small><small>Claude, app's crops: {c(old)}</small></div>")
    out.append("</div></section>")
(OUT / "gallery.html").write_text("\n".join(out))
print(round((OUT / "gallery.html").stat().st_size / 1e6, 1), "MB")
