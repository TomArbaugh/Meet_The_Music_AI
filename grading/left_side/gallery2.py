"""Every picture of round 2 with what was read from it: .venv/bin/python grading/left_side/gallery2.py  ->  .data/left_side_round2/gallery.html (stays on this computer)"""
import base64
import html
import io
import json
from collections import Counter, OrderedDict
from pathlib import Path

from PIL import Image

OUT = Path(__file__).resolve().parents[2] / ".data" / "left_side_round2"
NAMES = {"dragon3": "Dragon 3", "dragon6": "Dragon 6", "limehouse": "Limehouse Blues", "always": "Always"}
e = lambda x: html.escape(str(x))  # noqa: E731
T = [t for line in open(OUT / "tests.jsonl") if (t := json.loads(line))["set"] == "round2"]
pages = {}


def small(file, wide=420, strip=False):
    img = Image.open(file).convert("RGB")
    if strip:  # the strip homr reads is mostly empty white: the part with the picture is shown
        img = img.crop((0, 20, 345, 236))
    img.thumbnail((wide, wide))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=62)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def key(k):
    return "–" if k is None else "none" if k == 0 else f"{abs(k)}{'♯' if k > 0 else '♭'}"


def figure(file, text, **kw):
    return f"<figure><a href='pictures/{file}' target='_blank'><img src='{small(OUT / 'pictures' / file, **kw)}' alt=''></a><figcaption>{text}</figcaption></figure>"


def counted(xs):
    return ", ".join(f"{n}× {e(x)}" for x, n in Counter(xs).most_common())


def say(v):
    return f"{v['clef'] or 'no clef'} {key(v['key'])} {v['time'] or 'no time'}"


body = []
for song, name in NAMES.items():
    ts = [t for t in T if t["song"] == song]
    if not ts:
        continue
    body.append(f"<h2 id='{song}'>{name} <small>{len(ts)} tests, number {ts[0]['id']} to {ts[-1]['id']}</small></h2><div class='pics'>")
    seen = OrderedDict()
    for t in ts:
        for p in {p["file"]: p for p in t["pictures"]}.values():
            if not p["what"].startswith("staff "):
                seen.setdefault(p["file"], [p, 0])[1] += 1
    body += [figure(f, f"{e(p['what'])} · {p['size'][0]}×{p['size'][1]} · in {n} of {len(ts)}") for f, (p, n) in seen.items()]
    body.append("</div>")
    for i in range(len(ts[0]["staves"])):
        rows = [t["staves"][i] for t in ts if len(t["staves"]) > i]
        w = rows[0]["printed"]
        page = [{k: (r["homr_page"][k] or [None])[0] for k in ("clef", "key", "time")} for r in rows]
        body.append(f"<section><h3>Staff {i + 1} <small>printed: {e(say(w) if w['clef'] else 'nothing')}</small></h3><p>homr, whole page: {counted([say(v) for v in page])}<br>homr with the left side alone: {counted([say(r['homr']) for r in rows])}<br>Claude: {counted([say(r['claude']) if r['claude'] else 'no answer' for r in rows])}</p><div class='grid'>")
        for x in rows[0]["reads"]:
            good = all((x[k] or [None])[0] == w[k] for k in ("clef", "key", "time")) if w["clef"] else None
            same = {json.dumps([y[k] for k in ("clef", "key", "time")]) for r in rows for y in r["reads"] if (y["filter"], y["size"]) == (x["filter"], x["size"])}
            what = " · ".join(f"{key(x[k][0]) if k == 'key' else x[k][0]} {x[k][1]:.0%}" if x[k] else f"no {k}" for k in ("clef", "key", "time"))
            body.append(f"<div class='{'good' if good else 'bad' if good is False else ''}'>" + figure(x["picture"], f"<b>{x['filter'].replace('_', ' ')}, {x['size']}</b><br>{e(what)}" + ("" if len(same) == 1 else f"<br>{len(same)} different answers"), wide=260, strip=True) + "</div>")
        body.append("</div></section>")
if (OUT / "compare.jsonl").exists():
    body.append("<h2 id='compare'>SVG and the old and new cuts, as Claude saw them</h2><div class='pics'>")
    for line in open(OUT / "compare.jsonl"):
        c = json.loads(line)
        for file, size in c["pictures"]:
            body.append(f"<figure><a href='compare/{file}' target='_blank'><img src='{small(OUT / 'compare' / file)}' alt=''></a><figcaption>{NAMES[c['song']]} · {c['kind'].replace('_', ' ')} · {size[0]}×{size[1]}</figcaption></figure>")
    body.append("</div>")
page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Left-side tests, round 2</title><style>
body{{margin:0 auto;max-width:1300px;padding:1rem;font:15px/1.5 system-ui,sans-serif;background:#f6f6f4;color:#222}} nav a{{margin-right:1rem}} section{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:1rem;margin:1rem 0}}
h3{{margin:0}} small{{font-weight:400;color:#666}} .pics{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:.8rem}} .grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:.5rem}} figure{{margin:0}}
img{{max-width:100%;max-height:360px;border:1px solid #ccc}} figcaption{{font-size:12px;overflow-wrap:anywhere}} .good figure,.bad figure{{padding-left:.5rem;border-left:5px solid #2e8b57}} .bad figure{{border-color:#c0392b}}</style>
<h1>Left-side tests, round 2: every picture</h1><p>{len(T)} tests, {sum(t['reads'] for t in T):,} readings by homr of single staves, ${sum(t['usd'] for t in T):.2f} of Claude. Green: clef, key and time all as printed. Red: at least one wrong or missing. The percentage is how sure homr was. Click a picture for the original.</p>
<nav>{''.join(f"<a href='#{s}'>{n}</a>" for s, n in NAMES.items())}<a href='#compare'>SVG and cuts</a></nav>{''.join(body)}</html>"""
(OUT / "gallery.html").write_text(page)
print(len(T), "tests,", page.count("<img"), "pictures,", round(len(page) / 1e6, 1), "MB")
