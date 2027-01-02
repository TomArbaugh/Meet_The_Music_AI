"""One page showing every picture the left-side tests evaluated, with what was read from it: .venv/bin/python grading/left_side/gallery.py
Writes .data/left_side_tests/gallery.html beside the pictures. It stays on this computer: the songs are in copyright."""
import base64
import html
import json
from collections import Counter, OrderedDict
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / ".data" / "left_side_tests"
WAYS = {"claude": "Claude alone", "starts": "Claude, line starts only", "homr": "homr alone", "app": "the app as it is"}
SETS = {"1-claude": "Test 1: Claude", "2-homr": "Test 2: homr only", "3-enlarged": "Test 3: the app, enlarged photo", "4-shrunken": "Test 4: the app, shrunken photo", "fix": "The app, with only homr's copy sharpened",
        "sizes": "Other sizes", "changes": "Other changes to the photo", "cuts": "Other ways to cut the line starts", "songs": "Three more songs", "homr-sizes": "homr at other sizes", "homr-changes": "homr with other changes", "try": "Trying out the recorder"}
NAMES = {"dragon3": "Dragon 3", "limehouse": "Limehouse Blues", "cant_help": "Can't Help Lovin' Dat Man", "always": "Always", "img_8214": "Red Sails in the Sunset (IMG_8214)"}
TRUTH = {"dragon3": "solo: bass clef, 1 sharp; piano: treble and bass, 3 sharps; no time printed", "limehouse": "bass clef, 4 flats, 4/4", "cant_help": "bass clef, 3 flats, 4/4", "always": "bass clef, 1 flat, 4/4", "img_8214": "treble clef, 1 sharp"}
e = lambda x: html.escape(str(x))  # noqa: E731


def small(name):
    """A light copy to look through; a click opens the picture itself."""
    from PIL import Image
    file = OUT / "small-460" / (Path(name).stem + ".jpg")
    if not file.exists():
        file.parent.mkdir(exist_ok=True)
        img = Image.open(OUT / "pictures" / name).convert("RGB")
        img.thumbnail((460, 460))
        img.save(file, quality=65)
    return "data:image/jpeg;base64," + base64.b64encode(file.read_bytes()).decode()


def key(k):
    return "can't tell" if k is None else "none" if k == 0 else f"{abs(k)} {'sharp' if k > 0 else 'flat'}{'s' if abs(k) > 1 else ''}"


def said(x):
    clefs, keys = x.get("clefs", [x.get("clef")]), x.get("keys", [x.get("key")])
    return f"{', '.join(map(str, clefs)) or 'no answer'} · {', '.join(map(key, keys)) or 'no answer'} · {'/'.join(map(str, x['time'])) if x.get('time') else 'no time'}"


def counts(xs):
    return "".join(f"<li><b>{n}×</b> {e(k)}</li>" for k, n in Counter(xs).most_common())


tests = [json.loads(line) for line in open(OUT / "tests.jsonl", encoding="utf-8")]
groups = OrderedDict()
for t in sorted(tests, key=lambda t: (list(SETS).index(t["set"]), t["song"], t["scale"], t["change"], t["homr_width"])):
    groups.setdefault((t["set"], t["way"], t["song"], t["scale"], t["change"], t["homr_width"]), []).append(t)
body, menu, last = [], [], None
for i, ((which, way, song, scale, change, width), ts) in enumerate(groups.items()):
    if which != last:
        body.append(f"<h2 id='{which}'>{e(SETS[which])}</h2>")
        menu.append(f"<a href='#{which}'>{e(SETS[which])}</a>")
        last = which
    how = ", ".join(filter(None, [f"{scale:g}× the normal size" if scale != 1 else "normal size", change.replace("_", " "), f"homr's page {width} pixels wide" if width else ""]))
    body.append(f"<section><h3>{e(NAMES[song])} <small>{e(WAYS[way])} · {e(how)} · {len(ts)} tests, number {ts[0]['id']} to {ts[-1]['id']}</small></h3><p>Printed: {e(TRUTH[song])}</p><div class='answers'>")
    for part, title in (("page", "From the whole page, top staff"), ("starts", "From the line starts, as the app uses them")):
        if got := [said(t["result"][part]) for t in ts if part in t["result"]]:
            body.append(f"<div><h4>{title}</h4><ul>{counts(got)}</ul></div>")
    if got := [said(t["result"]) + (f" · REFUSED over {', '.join(t['result']['refused_over'])}" if t["result"].get("refused") else "") for t in ts if "clefs" in t["result"]]:
        body.append(f"<div><h4>Final answer</h4><ul>{counts(got)}</ul></div>")
    if got := [str(t["result"]["error"])[:160] for t in ts if t["result"].get("error")]:
        body.append(f"<div><h4>No answer</h4><ul>{counts(got)}</ul></div>")
    staves = [s for t in ts for s in t["result"].get("staff_by_staff") or []]
    if staves and song == "dragon3":
        rows = OrderedDict()
        for s in staves:
            rows.setdefault(s["staff"], []).append(s)
        body.append("<div><h4>Staff by staff, both clef and key right</h4><ul>" + "".join(
            f"<li>{n}: {sum(s['clef'] == s['want_clef'] and s['sharps'] == s['want_sharps'] for s in ss)} of {len(ss)}</li>" for n, ss in sorted(rows.items())) + "</ul></div>")
    body.append("</div>")
    shown = OrderedDict()  # every different picture of these tests, and in how many of them it was used
    for t in ts:
        for f in {p["file"]: p for p in t["pictures"]}.values():
            shown.setdefault(f["file"], [f, 0])[1] += 1
    read = {}
    for t in ts:
        for run in t["homr"]:
            for s in run.get("staves", []):
                read[s["picture"]] = ", ".join(x for x in s["opening"] if x.startswith(("clef", "key", "time"))) or "nothing"
    for reader, title in (("claude", "Pictures Claude was shown"), ("homr", "Pictures homr was given, and made for itself"), ("app", "The page before words were erased")):
        pics = [(p, n) for p, n in shown.values() if p["for"] == reader]
        if pics:
            body.append(f"<details {'open' if len(pics) < 25 else ''}><summary>{title} ({len(pics)} different)</summary><div class='pics'>" + "".join(
                f"<figure class='{'wide' if p['size'][0] > 2.5 * p['size'][1] else ''}'><a href='pictures/{p['file']}' target='_blank'><img loading='lazy' src='{small(p['file'])}' alt=''></a><figcaption>{e(p['what'])} · {p['size'][0]}×{p['size'][1]} · in {n} of {len(ts)}"
                + (f"<br>homr read: {e(read[p['file']])}" if p["file"] in read else "") + "</figcaption></figure>" for p, n in pics) + "</div></details>")
    body.append("</section>")
page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Left-side tests</title><style>
body{{margin:0;font:15px/1.5 system-ui,sans-serif;background:#f6f6f4;color:#222}} header,main{{max-width:1300px;margin:auto;padding:1rem}} nav{{display:flex;flex-wrap:wrap;gap:.4rem 1rem}}
section{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:1rem;margin:1rem 0}} h3{{margin:0}} small{{font-weight:400;color:#666}} h4{{margin:.3rem 0}} ul{{margin:0;padding-left:1.1rem}}
.answers{{display:flex;flex-wrap:wrap;gap:1rem 2.5rem;margin:.6rem 0}} .pics{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:.8rem;margin-top:.6rem}} figure{{margin:0}} .wide{{grid-column:span 2}}
img{{max-width:100%;max-height:420px;border:1px solid #ccc}} figcaption{{font-size:12px;color:#555;overflow-wrap:anywhere}} summary{{cursor:pointer;font-weight:600;margin-top:.6rem}} @media(max-width:600px){{.wide{{grid-column:span 1}}}}
</style><header><h1>Left-side tests: every picture that was evaluated</h1><p>{len(tests)} tests · ${sum(t['usd'] for t in tests):.2f} of Claude. A picture used in many tests is shown once, with how many used it. Click one for its full size.</p><nav>{' '.join(menu)}</nav></header><main>{''.join(body)}</main></html>"""
(OUT / "gallery.html").write_text(page, encoding="utf-8")
print(len(tests), "tests,", len(groups), "groups,", len({p['file'] for t in tests for p in t['pictures']}), "different pictures")
