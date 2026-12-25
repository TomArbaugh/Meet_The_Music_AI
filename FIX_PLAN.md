# Reading test and next fixes

**Updated:** December 23, 2026. Stage 1 and a check of the photo itself are built. Stages 2 and 3 are not started. Stage 1 is committed on the branch `reading-fixes-stage-1`.

## Scores on the 12 checks, before and after stage 1

Percent correct. One number means no change. A dash means the page has nothing to check, or I had no answer key for it.

| Photo | 1 Bars | 2 Notes | 3 Key | 4 Time | 5 Clefs | 6 Chords | 7 Staff | 8 ♯/♭ | 9 Bar numbers | 10 Beats | 11 Staves joined | 12 Rests | Seconds |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| *Can't Help Lovin'* | 100 | 100 | 100 | 100 | 100 | 98 | – | 100 | 100 | 100 | 100 | 100 | 99 → 52 |
| *Always* | 100 | 99 | 100 | 100 | 100 | 100 | – | 100 | 97 | 100 | 100 | 83 | 65 → 40 |
| *All by Myself* | 100 | 99 | 100 | 100 | 100 | 98 → **100** | – | 100 | 100 | 94 | 100 | 75 | 79 → 50 |
| *Limehouse Blues* | 94 → **100** | 100 | 100 | 100 | 100 | 12 → **100** | – | 100 | 25 → **100** | 100 | 100 | 100 | 58 → 54 |
| Dragonetti p. 6 | 100 | 97 | 100 | 100 | 91 | – | 100 | 100 | 100 | 91 | 100 | 95 | 88 → 70 |
| Dragonetti p. 3 | 100 | 76 | 75 | 100 | 56 | – | 99 | 98 | 88 | 68 | 100 | 83 | 153 → 111 |
| IMG_8207 | 99 → **100** | 100 | 100 | 0 → **100** | 100 | 0 → **69** | – | 100 | 41 → **100** | 98 | 100 | 92 | 118 → 214 |
| IMG_8208 | 92 → **100** | 85 → **99** | 100 | 100 | 100 | 20 → **90** | – | 100 | 15 → **100** | 77 → **92** | 100 | 83 → **100** | 70 → 78 |
| IMG_8209 | 78 | 96 | – | 100 | 0 | – | – | – | – | 59 | 100 | – | 29 → 204 |
| IMG_8210 | 100 | 94 | 50 | 100 | 100 | – | – | 94 | 91 | 91 | 100 | 92 | 140 → 75 |
| IMG_8211 | 96 | 95 | – | 100 | 0 | – | – | – | – | 94 | 100 | – | 43 → 54 |
| IMG_8212 | 97 | 49 | 100 | – | 100 | – | 100 | 87 | 45 | 60 | 0 | – | 23 → 38 |
| IMG_8213 | 98 | 24 → **89** | 100 | 100 | 50 → **33** | – | – | 82 → **100** | 0 | 60 → **88** | 100 | 82 → **83** | 25 → 104 |
| IMG_8214 | 85 → **91** | 80 → **87** | 100 | 100 | 100 | 12 → **79** | – | 100 | 0 → **15** | 33 → **49** | 100 | 53 → **59** | 188 → 147 |

Bars that are perfect in every way: 442 before, 464 after, on the 12 photos whose notes I could grade.

**The one score that went down** is clefs on IMG_8213. The page is all bass clef. Before, everything from its fifth bar on was under a wrong clef. Now only two bars are. The score counts clef signs, and going back to bass adds one, so a better reading scores lower. The notes on that page went from 24% to 89%.

**How far to trust this**

- I wrote the answer keys by eye from the photos.
- IMG_8209 and IMG_8211 are graded on counts only. A page fold hides the clef and key.
- IMG_8213 is graded on its lower piece only: notes, key, time and clefs. Both columns were graded this way. The key and time rules changed during stage 1, because the fold hides the key of the excerpts at the top.
- The "after" numbers are from one run of all 14 photos, except IMG_8208. In that run Claude took its tablature for a second staff, and it scored 69 on bars and 33 on clefs. I fixed that and read it again, and those are the scores shown. IMG_8212 and Dragonetti p. 6 were read again too and came out the same. The other 11 were not reread after that last fix.
- Readings vary, because Claude's do. Chords on IMG_8207 came out between 60% and 69% over four readings.
- IMG_8210's first time of 140 seconds included a stalled connection.

## Bugs from report.md, graded separately

These results are from the first run, before stage 1. Bugs that are now fixed are listed in [report.md](report.md).

### Listed as fixed

I could test 35 of the 36, and 30 passed. These five did not:

| Bug | Result | What happens |
|---|---|---|
| B to B♭ set up as B to C | **Fails every time** (7 tries) | "Play the interval from B to Bb" still opens B to C. The topic check guesses "minor 2 from B" and that guess is used, though Claude's own request has the right notes |
| Bars missed or counted wrong | 4 of 9 pages right | See fixes 1 and 2 |
| Upside-down photos | 2 of 3 right | IMG_8209's notes were turned, but Claude's clef came from the upside-down picture |
| No chords on the jazz tunes | 5 of 7 pages play | IMG_8207 lost its chords, and IMG_8214's could not be lined up |
| Dotted half called a half | 5 of 6 answers right | The length is right, but the chat miscounts notes because chord symbols are in its note list |

Not testable here: Soggy Notes starting by itself in the real DuckDuckGo browser.

### Listed as not fixed yet

All were confirmed still there, except the ones below.

| Bug | Result |
|---|---|
| Key change partway through a page | Works on IMG_8207, fails on IMG_8210 |
| Claude repeats the Soggy Notes offer | About 1 offer in 3 or 4 |
| Spending count with two copies running | Confirmed under heavy load: only 70 of 120 calls counted |
| Live soggynotes.com, and the two security steps for launch | Not testable here |

### New, not in report.md

- **Chords land in the wrong bar** when the bar count is off, though the names are right (IMG_8214: 43 of 43 names, 5 in the right bar).
- **A good reading can be replaced by a worse one** (IMG_8208).
- **Claude's page reading can hit its length limit.** IMG_8207 lost all 113 chords after 70 seconds.
- **Most line re-reads are wasted time.** Only 17 of 128 were used. On IMG_8210, Claude counted 55 bars instead of 88, so the app spent 88 seconds re-reading and then kept the first reading anyway.
- **Two drafts of a chat reply run together,** often repeating sentences (about 1 reply in 7).
- **Bars read too long on single-line pages also play too long** (six pages).
- **G°maj7 is silent.**

## Stage 1: what was built, and what each fix costs

Every fix was replayed on the readings saved from earlier runs before it was kept.

| Fix | For | Against |
|---|---|---|
| Check the photo first | Tilts of 4° or more, dim light and faint pages are put right. A photo that can't be read is sent back before it costs anything. On spoiled copies of *Limehouse Blues*, a page tilted 15° went from 0% to 100% of its notes | Under a second per photo. It can be wrong, so there is a "Read it anyway" button. The fixes run only on a page with that fault, because brightening or cropping every page made some good ones worse |
| Keep the better reading | IMG_8213's notes 24% → 89% | IMG_8209 takes 204 seconds instead of 29, for a second reading that is then refused |
| Drop bars that aren't on the page | *Limehouse Blues* and IMG_8208 have the right number of bars | It relies on Claude's count for each line, so it only removes a bar that is empty, or short and doesn't add up |
| Place chords by printed line | Chords in the right bar: *Limehouse Blues* 12% → 100%, IMG_8214 12% → 79% | If a line's count is off, chords on that line can still be a bar out. The app says so |
| Ask Claude again when it runs out of room | IMG_8207 has its chords and 2/2 back | That page takes 214 seconds instead of 118, because the first try is wasted |
| Keep a second key partway down | Needed once pages are read line by line, or IMG_8207 loses its second key | Only on single-staff pages, and only when each key covers at least two lines |
| Vote on the key | Claude misread IMG_8210's key in 3 of 7 readings. The vote was in place for two of those, and put the key right both times | One more short question to Claude and a second reading of the notes, 10 to 20 seconds, only when the two readers disagree |
| Look for joined staves on the photo | Fixes IMG_8212 and IMG_8208 when Claude miscounts the staves | It can miss IMG_8212's groups if the photo is tilted 2°. Then Claude's answer stands, as before. In 112 tries it never joined single staves or split joined ones |
| Same time signature every time | A page in 4/4 and 3/4 sometimes came out in 3/4 only, at random | None found |
| Chat: notes named by the person, one draft, chord symbols kept out of the note list | B to B♭ is right, and no two drafts ran together in 42 replies | None found |
| Chord spellings | C7alt, C(♭5) and G°maj7 play | None found |

## The plan

Each stage should end with a new graded run of all 14 photos, and no photo should score lower than in the table above.

### Stage 2: reading accuracy

6. **Repair short bars on pages read line by line.** Keep the line starts so the repair that fixed *Always* can run. *All by Myself bars 6 and 30.* *Always* bar 32 needs its own look, because the repair already runs there.
7. **Clefs.** If the page was turned after Claude read it, ask Claude for the clef again. Don't force a clef on a page where none can be seen. Then follow clef changes on single-line pages. *IMG_8209, IMG_8211, IMG_8213.*
8. **Keys by section, and on solo-and-piano pages.** Apply each key signature from where it is printed. *IMG_8210 and Dragonetti p. 3.* The page now remembers two keys on single-staff pages, so what is left is seeing IMG_8210's second key.

### Stage 3: before going live

9. **No 60-second cutoff (built December 25, 2026).** The app sends a line every 2 seconds while it reads, so the connection stays open. The page says at 30 seconds if a reading will be long, and at 45 seconds offers "Take a better picture" if parts are being read again. Still to do: try it on AWS. Two waits can also be cut: stop the line-by-line reading early when it is clearly losing (IMG_8209), and start Claude at a lower effort on dense pages (IMG_8207).
10. **Lock the local spending file** so two copies can't miss calls.
11. **The two security steps** in `PLAN.md`, sections 6 and 7, and a check of perfect 4ths and 5ths on the live soggynotes.com.

### Leave for later

- **Dragonetti p. 3's fast octaves and top notes, and p. 6's high D.** These are homr's own misreadings. Try enlarged crops after stage 2.
- **Fingering charts** (IMG_8212). They aren't songs.
- **Soggy Notes tritones, octaves and flat names.** Those changes belong in the Soggy Notes project. Until then, the chat should refuse to open a perfect 4th when asked for a tritone, which it did in 1 of 3 tries.
- **Repeated Soggy Notes offers.** Claude still names it just before the app does.
- **Theory slips and book search.** Chat fix 4 removes one cause. Test again afterward.

How to repeat the test: see [LOGGING.md](LOGGING.md).
