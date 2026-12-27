# Report two: findings and suggestions

**Written:** December 23, 2026, after stage 1 of the fixes.

This is for you to read, and for Claude to pick up from in a new session. To start that session, say:

> Read report_two.md and do suggestion 2.

**How it fits with the other files**

| File | What it is for |
|---|---|
| `report_two.md` (this one) | Where things stand, what I found, and what to do next. If it disagrees with an older file, go by this one |
| [report.md](report.md) | The full bug list, fixed and not fixed |
| [FIX_PLAN.md](FIX_PLAN.md) | The three stages of fixes, and every score before and after stage 1 |
| [LOGGING.md](LOGGING.md) | How to use the logs to find out why a reading is wrong |

**Words used here**

- **The note reader** is homr, the program that turns the photo into notes.
- **Claude** also looks at the page. It reads the key, time signature, clef, chords and number of bars.
- **A line** is one printed row of music. **A staff** is one set of five lines.

---

## 1. Where things stand

- Stage 1 is finished, and so is the check that looks at each photo before reading it.
- Stages 2 and 3 have not been started.
- All 477 automatic tests pass. Seven more are marked as known weak spots in the textbook search.
- All of this work is committed on the branch `reading-fixes-stage-1`. It has not been pushed to GitHub or merged into `main`.
- The app is not bug-free. Section 5 lists what is still wrong.

---

## 2. Scores now

Percent correct. A dash means there was nothing to grade.

| Photo | Notes | Key | Clefs | Chords | Beats | Seconds | In short |
|---|---|---|---|---|---|---|---|
| *Can't Help Lovin'* | 100 | 100 | 100 | 98 | 100 | 52 | Every note right |
| *Limehouse Blues* | 100 | 100 | 100 | 100 | 100 | 54 | Perfect |
| *Always* | 99 | 100 | 100 | 100 | 100 | 40 | Bar 32 is wrong |
| *All by Myself* | 99 | 100 | 100 | 100 | 94 | 50 | Bars 6 and 30 are wrong |
| IMG_8207 | 100 | 100 | 100 | 69 | 98 | 214 | Good, but slow |
| IMG_8208 | 99 | 100 | 100 | 90 | 92 | 78 | Good |
| Dragonetti p. 6 | 97 | 100 | 91 | – | 91 | 70 | Good |
| IMG_8210 | 94 | 50 | 100 | – | 91 | 75 | The second key is missed |
| IMG_8213 | 89 | 100 | 33 | – | 88 | 104 | Two bars under a wrong clef |
| IMG_8214 | 87 | 100 | 100 | 79 | 49 | 147 | Blurry photo |
| Dragonetti p. 3 | 76 | 75 | 56 | – | 68 | 111 | The weakest real page |
| IMG_8212 | 49 | 100 | 100 | – | 60 | 38 | A fingering chart, not a song |
| IMG_8209 | 96* | – | 0 | – | 59 | 204 | Wrong clef, and slow |
| IMG_8211 | 95* | – | 0 | – | 94 | 54 | Wrong clef |

\* For these two I could only count notes, not check them. With the clef wrong, most of the notes are probably wrong too.

**How sure these are:** they come from one run of all 14 photos. The exception is IMG_8208, which I fixed and read again afterward. I wrote the answer keys by eye. Claude's answers vary, so scores can move a little from run to run.

---

## 3. What was built

**What you asked for (stage 1 and the photo check)**

1. The photo is checked first. It is straightened, brightened or cropped if needed, or you are asked for a new one.
2. When the page is read twice, the better reading is kept.
3. Bars that aren't on the page are dropped, and chords are matched to their printed line.
4. If Claude runs out of room on a long page, it is asked again.
5. In the chat, "B to B♭" is set up correctly and replies no longer come out as two drafts.
6. C7alt, C(♭5) and G°maj7 now play.

**What I added because the tests showed a need**

7. A second key partway down a page is kept.
8. When the note reader and Claude disagree on the key, Claude is asked once more, and two votes out of three win.
9. The app looks on the photo for the lines that join staves, because Claude sometimes miscounts them.
10. A random bug is fixed: a page in 4/4 and 3/4 sometimes came out in 3/4 only.

**Changes to the grading, so you can judge the scores fairly**

- IMG_8213 is graded only on its lower piece, because the page fold hides the key of the music at the top. The "before" scores were regraded the same way.
- "Dotted half" in the chat was being marked wrong when the answer was right. Fixed.
- "Tritone" in the chat was being marked right when it opened the wrong interval. Fixed.

---

## 4. The main findings

### Finding 1: most of the slow time is spent on retries that don't help

This is new since FIX_PLAN.md was written.

When a line has bars that don't add up, the app cuts that line out of the photo six more times, slightly differently, and reads it again each time. In the last full run it did this **170 times, and only 10 were used**.

| Photo | Retries | Used | Time spent on them |
|---|---|---|---|
| IMG_8209 | 60 | 1 | 148 of 204 seconds |
| IMG_8214 | 36 | 2 | 63 of 147 seconds |
| Dragonetti p. 3 | 30 | 4 | not timed separately |
| IMG_8213 | 24 | 0 | 54 of 104 seconds |
| Dragonetti p. 6 | 8 | 3 | not timed separately |
| *All by Myself* | 6 | 0 | 6 seconds |
| *Limehouse Blues* | 6 | 0 | 11 seconds |

On IMG_8209 it is pure waste. The line-by-line reading had 7 good bars against 23 in the first reading, so it was always going to lose. The app found that out only after all 60 retries.

**My first plan was to stop after two tries. That would be a mistake.** The fifth try was used 4 times, more than any other, so stopping at two would lose good readings. It is better to decide *whether* to retry than to cut every line short.

### Finding 2: Claude's reading of a page changes from one time to the next

The note reader gives the same answer each time. Claude doesn't. This caused every sudden drop I saw late in the testing:

- IMG_8210: wrong key in 3 of 7 readings.
- IMG_8212: four joined staves seen as single ones in 4 of 8 readings.
- IMG_8208: tablature taken for a second staff in 1 of 6 readings.

The lesson: **don't let one answer from Claude decide something big when the photo or the note reader can check it.** Fixes 8 and 9 above do that for the key and the staves. The clef, time signature and bar counts are not double-checked this way yet.

### Finding 3: IMG_8209 has a wrong clef because Claude read it upside down

The quick check said the page was the right way up. Claude's full reading then said it was upside down, and the note reader agreed and turned it over. Nobody asked Claude to read it again the right way up, so the clef still comes from the upside-down page. This happened the same way in all four full runs I checked.

### Finding 4: IMG_8211 has a wrong clef for a different reason

That page was turned correctly. The clef is hidden in the page fold, so Claude guesses treble, and the app uses the guess. The page is really in bass clef.

### Finding 5: IMG_8207 is slow because Claude's first try is thrown away

Claude's first try ran out of room after 51 seconds and gave nothing. The second took 70 seconds and worked. After that, 40 seconds went on retrying one short bar, which didn't help either. This page also costs the most: 1.6 cents, against about a quarter of a cent for the others.

### Finding 6: fixing every photo makes good photos worse

Brightening, cropping or straightening every page hurt some that were already fine. For example, brightening took IMG_8212 from 49% to 22% of its notes. That is why each photo fix runs only when the photo shows that fault.

---

## 5. What is still wrong

**Reading**

- *All by Myself* bars 6 and 30, and *Always* bar 32.
- Clefs on IMG_8209 and IMG_8211 (whole page), and on IMG_8213 (two bars, where a clef is seen that isn't there).
- The second key on IMG_8210.
- Dragonetti p. 3: clef changes, top notes in repeated chords, fast octaves, and one key.
- Dragonetti p. 6: the solo's high D is read as C, and one C♯ loses its sharp.
- Some chords on IMG_8207 and IMG_8214 are in the wrong bar, though the names are right.
- Bars read too long also play too long, on single-line pages.

**Chat**

- Asked for a tritone, it opened F♯ to B in 1 of 3 tries. That is a perfect 4th.
- It calls B♭ to B a "minor second". By letter name it isn't one, since both notes are B.
- It often mentions Soggy Notes just before the app makes its own offer.

**Speed and money**

- About half of the photos take over a minute. The 60-second cutoff was removed on December 25, 2026.
- If two copies of the app run at once on the same computer, the spending count can miss calls. In a heavy test it counted 61 of 120. The hosted version is designed to use a database that avoids this.

**Not tested**

- The key vote with Amazon Bedrock. The code is there, but it has only been run with the Claude API, which is also the plan for launch.
- The photo check on photos other than these 14 and spoiled copies of them. Its limits were set from these photos.
- The live soggynotes.com, and anything on the live site.

---

## 6. Suggestions, in order

### Suggestion 1: commit this work (done)

It is on the branch `reading-fixes-stage-1`. It is still only on this computer until it is pushed to GitHub.

### Suggestion 2: retry lines only when it could change the result

Compare the two readings *before* the retries. If one is clearly ahead, skip them. If they are close, retry as now, and stop once a round of retries on that page has helped nothing.

- **Pro:** IMG_8209 could drop from 204 to about 56 seconds, and IMG_8213 from 104 to about 50, going by the timings above. Neither should lose anything, because those retries weren't used in the final result.
- **Con:** another page might have been rescued by a late retry. IMG_8214 is close (17 good bars against 20), so it should still get its retries.
- **Leave alone:** the Dragonetti pages, where 7 of 38 retries were used.
- **It worked if:** no score drops on the 14 photos and those two pages are under a minute.

### Suggestion 3: ask Claude again when the page was upside down

If the note reader turns the page a different way from what Claude saw, send Claude the page the right way up.

- **Pro:** should fix IMG_8209's clef, and so its notes. It would also help anyone who uploads a photo upside down.
- **Con:** about 10 more seconds and a fraction of a cent, only on those pages.
- **It worked if:** IMG_8209 opens in bass clef.

### Suggestion 4: don't trust a clef nobody can see

Ask Claude to say when the clef is hidden. Then show a message such as "I couldn't see the clef. Is it bass or treble?" and let the person choose.

- **Pro:** fixes pages like IMG_8211, where no program can know the answer.
- **Con:** one more question for the person. It needs a small change to the page.
- **It worked if:** IMG_8211 asks, and the 12 pages with a clear clef don't.

### Suggestion 5: repair short bars on pages read line by line

The fix that repaired bar 21 of *Always* can't run on these pages, because the line breaks it needs get lost.

- **Pro:** should fix *All by Myself* bars 6 and 30.
- **Con:** adds time, so do suggestion 2 first.
- **Note:** *Always* bar 32 needs its own look. The repair already runs on that page and doesn't catch it.

### Suggestion 6: find the second key on IMG_8210, and the wrong clef on IMG_8213

The app can now hold two keys, but the note reader never sees the second one on IMG_8210. Look at the photo where the key changes and check for sharps or flats there. For IMG_8213, ignore a clef change in the middle of a line unless the clef sign can be seen on the photo.

- **Pro:** fixes two known errors.
- **Con:** a real clef change could be ignored by mistake. The Dragonetti pages have many real ones, so test it there.

### Suggestion 7: make Claude's first try succeed on crowded pages

On a crowded page, start Claude at the lower thinking level it ends up using anyway.

- **Pro:** about 50 seconds and some cost saved on IMG_8207.
- **Con:** Claude may read chords less carefully. Compare the chord scores before keeping it.

### Suggestion 8: show progress instead of making people wait (done December 25, 2026)

The app sends a line every 2 seconds while it reads (`meetthemusic/progress.py`), so the 60-second cutoff no longer applies. The page tells the person at 30 seconds if the reading will be long. At 45 seconds, if parts are being read again, it says how much of the 3 minutes is left and offers **Take a better picture**, which stops the reading. A reading that isn't done in 3 minutes is stopped and a better picture is asked for. It has not been tried on AWS yet.

### Suggestion 9: small chat fixes

- When someone names an interval, refuse to open a different one.
- Stop Claude naming Soggy Notes when the app is about to offer it.
- **Con:** Soggy Notes itself can't play a tritone, so that part needs a change in the Soggy Notes project.

### Suggestion 10: before launch

- Work through the checklist in `PLAN.md`, section 6. Include the check that a visitor can't fake their address, and later the change in section 7.
- Stop two copies of the app from missing calls in the local spending count.
- Test new photos: other phones, other books, worse light. All limits so far come from the same 14.

### Leave for later

- Dragonetti p. 3's fast octaves and top notes, and p. 6's high D. The note reader itself misreads these.
- IMG_8212. Fingering charts aren't songs.

---

## 7. Things I tried that did not work

So nobody spends time on them again.

| Idea | Why not |
|---|---|
| Brighten, crop or straighten every photo | Made some good pages worse (finding 6) |
| Use the note reader's own score for "these staves are joined" | IMG_8213 has single staves and still scored 0.99 |
| Ask Claude a short question about joined staves | It called IMG_8210 "5 joined" and IMG_8213 "4 joined". Both are single |
| Look for a joining line at the left edge only | On curled pages, the shadow of the fold looks like one. Both edges are needed |
| Loosen the limit for joined staves | It didn't help tilted pages and started to misjudge Dragonetti p. 3 |
| Use the note reader's "no sharps or flats" as a vote on the key | It also says that when it sees nothing. It was wrong on IMG_8214 |
| Stop retries after two tries | The fifth try is one of the most useful (finding 1) |

---

## 8. Notes for Claude

### Running the tests

The whole suite. These can run at the same time:

```bash
.venv/bin/python -m pytest -q tests/test_hardening.py
```
```bash
.venv/bin/python -m pytest -q tests/test_soggynotes.py
```
```bash
.venv/bin/python -m pytest -q tests/test_pagecheck.py
```
```bash
.venv/bin/python -m pytest -q tests --ignore=tests/test_hardening.py --ignore=tests/test_soggynotes.py --ignore=tests/test_pagecheck.py
```

All 14 photos (about 10 minutes and 5 cents), then the grades, then what changed since the final stage 1 run:

```bash
.venv/bin/python grading/run.py NEW_NAME ~/Desktop/music-for-app ~/Desktop/music-for-app/old-tests
```
```bash
.venv/bin/python grading/grade.py NEW_NAME
```
```bash
.venv/bin/python grading/compare.py 2026-12-23i-final NEW_NAME
```

The bug list, with the chat (about 8 cents):

```bash
.venv/bin/python grading/bugs.py NEW_NAME --chat
```

### Saved runs, in `.data/grading/`

| Run | What it is |
|---|---|
| `2026-12-23a` | Before stage 1. The baseline |
| `2026-12-23i-final` | The last run of all 14, with the key vote and the first joined-staff check |
| `2026-12-23j-fresh` | IMG_8208, IMG_8212 and Dragonetti p. 6 after the last fix. **Use its IMG_8208, not the one in `i-final`** |
| `2026-12-23g-final` | Has the latest chat replies (`chat.json`) |

These runs and the answer keys (`grading/keys/`) are not in git, because some of the songs are in copyright. They exist only on this computer.

### Where things are in the code

| Topic | Place |
|---|---|
| Photo check, joined staves | `meetthemusic/pagecheck.py`: `check`, `joined_staves` |
| Joined staves and key vote being used | `meetthemusic/main.py`: `_check_joined`, `_settle_key` |
| When to read a page again, and which reading wins | `main.py`: `_check_bar_count`; `lines.py`: `needs_second_look`, `better` |
| Line-by-line reading and its retries (suggestion 2) | `systems.py`: `read_by_systems`, and the loop over `RECUTS` |
| Repair of short bars (suggestion 5) | `systems.py`: `refill_short_bars` |
| Dropping bars, placing chords | `lines.py`: `extra_bars`, `place_chords` |
| Clef, key and time signature | `layout.py`: `apply_layout`, `_two_keys`, `fitting_time` |
| Upside-down check (suggestion 3) | `main.py`: `_is_upside_down`, and `flip_hint` in `analyze_photo`; `omr.py`: `read_music` |
| Claude's page reading and its second try (suggestion 7) | `llm.py`: `vision`; `config.py`: `vision_effort` |
| Chat replies and drafts | `llm.py`: `chat`, `answered`, `between_rounds` |

### Traps

1. **music21 loses the meter.** Keep the parsed score in a variable. With `list(converter.parse(xml).recurse()...)`, Python can throw the score away and the bars forget their time signature. This was the random 3/4 bug.
2. **music21 takes MusicXML text without its `<?xml` first line for a file name.**
3. **One run proves little.** Claude's answers vary. To test a fix, feed the app the exact wrong answer from a saved run by replacing `LLM.vision`. The saved answers are the `model_output` lines with `call: vision`.
4. **Photos are often stored sideways.** Turn them the way the app does (`axis_candidates`, then `rotate`) before measuring anything.
5. **A clef score can fall when the reading improves,** because it counts clef signs. Look at the notes too.
6. **IMG_8208 has tablature** under each staff, and **IMG_8212** is a fingering chart with four joined staves.
7. **The scripts I used to spoil photos and replay readings were temporary** and may be gone. The finished checks are in `tests/`.

### Rules to keep

- After each stage, run all 14 photos. No photo should score lower than in section 2.
- Try each fix on saved readings first, and write down its pros and cons.
- Commit only when asked, on a branch, not on `main`.
- Never put songs, answer keys or readings in git. Exception: the stock songs, including their photos (`web/stock/`).

---

## 9. Decisions for you

1. **Should I push the branch to GitHub and merge it into `main`?** Until it is pushed, the only copy is on this computer.
2. **Is speed or accuracy next?** I suggest suggestion 2 (speed), then 3 to 6 (accuracy). Suggestion 2 is small and makes every later test faster.
3. **When a clef can't be seen, should the app ask the person, or guess and show a warning?** I suggest asking.
</content>
</invoke>
<invoke name="mcp__ccd_turn__update_plan">
<parameter name="advance">true