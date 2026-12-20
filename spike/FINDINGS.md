# Phase 0 Spike: Findings (2026-12-19)

Tested **homr 1.0.0** (optical music recognition) and **music21 10.5.2** on 8 iPhone photos (`~/Desktop/music for app/`), running on a Mac on CPU.

Reproduce:

```bash
.venv/bin/homr spike/out/<image>.png
.venv/bin/python spike/analyze.py spike/out/*.musicxml
```

## Results per photo

| Photo | Content | homr result | Time | Notes |
|---|---|---|---|---|
| 8207 | Lead sheet: "Here's That Rainy Day" + "High Society" | ✅ 92 measures | 10 s | First 7 measures checked by hand: **pitches and rhythms all correct**; cut time correct. **All chord symbols dropped.** Two songs merged into one stream. |
| 8208 | Bass étude | ✅ 13 measures | 5 s | 1 of 13 measures has the wrong total duration |
| 8209 | Two-page spread, dense 16th-note études, shadows | ⚠️ 39 measures | 8 s | **35 of 39 measures have the wrong duration**; picked up stray clefs from the facing page |
| 8210 | Bass études | ✅ 90 measures | 9 s | 9 of 90 measures wrong |
| 8211 | Upside down, heavy page curl | ⚠️ as shot: 45 of 55 measures wrong | 7 s | **Rotated upright: 3 of 40 measures wrong, 22 staffs found instead of 15** |
| 8212 | Fingering chart, Japanese text | ✅ 38 measures | 9 s | Detected a bogus 1/4 time signature (the chart has no meter); key detection meaningless here |
| 8213 | Orchestral excerpts + Otello bass solo | ✅ 38 measures | 15 s | 4-flat key and 4/4 correct; some naturals missed (e.g. B♮ read as B♭); invented a clef change in one spot |
| 8214 | Lead sheet, phone held sideways | ❌ as shot: **no staffs found** | 2 s | Rotated upright: 6 staffs, but 13 of 14 measures wrong (small, blurry print) |

"Measures wrong" means measures whose note durations don't add up to the time signature: a cheap, automatic warning that the reading is off.

## What this means for the app

1. **homr is good enough to build on.** On reasonably clean photos, pitch and rhythm are largely right, at 5–15 s per image on a laptop CPU.
2. **Orientation must be fixed before OMR.** The phone's rotation flag is applied (OpenCV honours it), but 2 of 8 photos were still physically sideways or upside down. Plan: try 0°, 90°, 180° and 270°, and keep the rotation that finds the most staffs; or ask Claude vision "which way is up?". This one fix took 8211 from mostly wrong to mostly right.
3. **Chord symbols are lost.** homr outputs notes only. For lead sheets (a core use case: jazz standards), extract the chord symbols with **Claude vision** and merge them into the MusicXML as `<harmony>` elements. This makes Claude vision a required stage, not just a fallback.
4. **Build in a confidence score.** "Measures with the wrong duration" is free to compute and tracks quality well (3/92 good, 35/39 bad). Use it to decide when to warn the user ("retake the photo: flatter, better light") or to fall back to Claude vision.
5. **One photo can hold several pieces**, or two facing pages. Key analysis across two merged songs is meaningless (8207 came out as "C major"). Split by title or system before analysing, or let the user crop or select one piece in the UI.
6. **Ask users for better photos.** The UI should prompt for one page, flat, even light and portrait orientation, with crop handles before upload. The worst results all came from two-page spreads, shadows and curl.
7. **Deployment fits Lambda.** The full Python environment is about 650 MB, and the models total about 160 MB. Bake them into the container image with `homr --init`. Expect more than 5–15 s on Lambda's CPUs: run analysis asynchronously (upload → job ID → poll or stream), and give it 3–4 GB of memory.

## Pipeline as updated by the spike

```
photo → validate → fix orientation (staff-count vote) → crop / select piece
      → homr (notes)  ┐
      → Claude vision (chord symbols, title, sanity check) ┘→ merged MusicXML
      → music21 (key, Roman numerals, measure-duration check = confidence)
      → RAG + guardrails → Claude chat
```
