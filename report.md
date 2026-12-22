# Meet the Music: reading accuracy report

**Date:** December 22, 2026

**Keywords:** Computer vision, RAG, Cloud Hosted

- **Computer vision:** a photo of sheet music becomes notes the app can analyze and play. homr reads the notes, Claude Haiku reads the page layout and chord symbols, and a local text finder removes printed words that would confuse the note reader.
- **RAG (retrieval-augmented generation):** the chat answers from the piece's own analysis and from a searchable library of 1,145 passages from *Open Music Theory*, and links to its sources.
- **Cloud hosted:** built to run on AWS (Lambda behind CloudFront), with a deploy script and stack template in `deploy/`. It is **not deployed yet**; every result here comes from the app running locally.

## Summary

Between the last two tests, right notes on the four single-line songs rose from **81% to 99%**. Two of them, *Can't Help Lovin'* and *Limehouse Blues*, now have every printed note right. The two Dragonetti pages did not change, because the fix applies only to single-line pages. Dragonetti page 6 was already at 97–98%; page 3 is still the weakest page.

## The last two tests

### How they were run

- The same six phone photos went through the whole app each time, the way a visitor's upload would.
- Each result was compared with an answer key written by eye from enlarged photos: 1,233 notes in 245 bars, counting each part of a piano page separately.
- Before the second scoring, the key was rechecked against the photos on all six pages. Nothing needed changing.

Three things were measured:

- **Right notes:** printed notes the app read at the right pitch, in the right bar.
- **Right notes and rhythm:** the same, and also at the right time and length.
- **Perfect bars:** every note right, with nothing missing or added.

### Results

| Page and part | Right notes | Right notes and rhythm | Perfect bars |
|---|---|---|---|
| *Can't Help Lovin'* | 74% → **100%** | 71% → **100%** | 16 → **26** of 26 |
| *Limehouse Blues* | 59% → **100%** | 59% → **100%** | 7 → **32** of 32 |
| *Always* | 94% → **98%** | 89% → **92%** | 28 → **30** of 32 |
| *All by Myself* | 99% → 99% | 96% → 96% | 30 → 30 of 32 |
| Dragonetti p. 6, solo bass | 97% → 97% | 96% → 96% | 18 → 18 of 22 |
| Dragonetti p. 6, piano right hand | 98% → 98% | 94% → 94% | 17 → 17 of 22 |
| Dragonetti p. 6, piano left hand | 97% → 97% | 97% → 97% | 19 → 19 of 22 |
| Dragonetti p. 3, solo bass | 88% → 88% | 84% → 84% | 10 → 10 of 19 |
| Dragonetti p. 3, piano right hand | 66% → 66% | 60% → 60% | 7 → 7 of 19 |
| Dragonetti p. 3, piano left hand | 77% → 77% | 41% → 41% | 11 → 11 of 19 |
| **Four single-line songs together** | **81% → 99%** | **78% → 97%** | **81 → 118 of 122** |
| **All six pages together** | **86% → 91%** | **80% → 86%** | **163 → 200 of 245** |

### Reading time

Two photos were read at once.

| Page | First test | Second test |
|---|---|---|
| *Always* | 24 s | 25 s |
| *Limehouse Blues* | 59 s | 57 s |
| *Can't Help Lovin'* | 64 s | 62 s |
| *All by Myself* | 74 s | 65 s |
| Dragonetti p. 6 | 67 s | 65 s |
| Dragonetti p. 3 | 78 s | 92 s |

### What the first test showed

On *Can't Help Lovin'*, 99% of the notes were on the right line or space, but only 74% were the right pitch. On *Limehouse Blues* it was 94% against 59%. The app was finding the notes and losing their flats, for two reasons:

1. **Forgotten key signature.** These songs print the key signature on the first line only, and homr forgot it on later lines.
2. **Wrong key signature.** Claude read five flats on *Limehouse Blues*. The page has four, and homr had read four correctly, but Claude's reading was the one used.

The first problem could not be fixed by simply adding the flats back. homr marks a real natural and a forgotten flat the same way, so that would have erased every real natural.

## Changes made between the two tests

1. **Scan for signs first.** homr's image step already marks where sharps, flats and naturals are printed. The app checks the space just left of each note for one. On the four single-line pages this was right for all 359 notes checked: 37 with a sign and 322 without.
2. **Put the key back.** The key's sharps or flats are applied to every plain note.
3. **Restore the naturals that step erased.** This covers the note with the sign, the same note later in that bar, and a note held over the bar line, including into the next line.
4. **Use the clef and key homr finds printed** at the start of a single-line page. Claude's reading is used only when homr finds none, as on *All by Myself*.
5. **Carry them through line-by-line reading.** When a page that prints its clef and key once is read one line at a time, every line now opens with them.

Steps 1–3 are in `meetthemusic/key_signs.py`. The automated tests were extended to cover all five changes: 284 pass, and 7 known weak spots in library search still fail as expected.

## Dragonetti: what the app can do now

The Dragonetti pages are the hardest in the set: a solo double bass written high above its staff, over a two-staff piano part, photographed on curved paper.

### It works out that the bass is in a different tuning

The solo bass part is printed in one sharp (D major) while the piano is in three (A major). That is not a mistake. The part is written for a bass in **solo tuning**, which sounds a whole step higher than it is written. Played as printed, the soloist would be a whole step flat against the piano throughout.

The app now finds this on its own, with no extra AI call, from two clues that must agree:

- **The key signatures.** Two more sharps in the piano means the solo sounds a whole step higher.
- **The notes.** It tries all 12 possible shifts and finds the one where the solo best matches what the piano is playing at that moment.

Both clues gave a whole step on both pages. The bass is played at its true pitch, the written notes stay as printed, and the chat is told, so it can explain the difference.

### It reads three staves as one piece of music

Each line of the score is a *system*: the solo staff plus the piano's *grand staff* (right and left hand).

- homr tended to miss the solo staff, because of its many ledger lines, or mix it into the piano.
- The app now cuts each system into solo and piano along slanted lines that follow the tilt of the photographed page. It reads each on its own and puts them back together.
- Each system's solo must have the same number of bars as its piano, so the parts can't drift apart. All 19 bars of page 3 and all 22 of page 6 line up in all three parts.
- A cut that accidentally takes in a neighbouring staff is rejected.

### It follows clef changes in the middle of the music

The bass part moves into treble clef for its highest notes and back again, and both piano hands change clef too. The app sets only the opening clef and lets later changes stand.

- **Page 6:** all 7 clef changes that affect notes on the page were followed.
- **Page 3:** 4 of 6 were followed. It missed the solo's move to treble in bar 1 and the right hand's move to bass in bar 3, and the notes after those are wrong.

### Key signatures and key changes

- **Two keys at once:** the solo keeps its own key signature and the piano keeps its own, instead of one being forced onto both.
- **Notes outside the key:** both pages are full of added sharps and naturals. Nearly all are right on page 6. Page 3 still has errors.
- **A new key signature partway through:** neither Dragonetti page has one, so this has not been tested on them. On single-line pages the code follows a new key inside a line, which is covered by an automated test but not yet by a real photo. If a page read one line at a time changes key, the sharps-and-flats fix is skipped.

### It keeps the players together

- **Every bar starts at the same moment in all parts.** A bar misread as too long in one hand no longer pushes the rest of that hand late.
- **Short bars get a hidden rest** at the end, so the next bar starts in the right place.
- **Bars that don't add up are read again** from a slightly different cut. The new reading is kept only if it is better.
- **Triplets and fast runs** come through well on page 6, where 96% of the solo's notes have both the right pitch and the right rhythm.

### It handles the photo itself

- An upside-down page is spotted and turned before anything else is read.
- Printed words are removed before the notes are read, and kept so the chat can answer questions about the piece's history.
- If Claude and homr disagree on the time signature, the one the bars actually add up to is used.

## What still needs work

- **Dragonetti page 3.** The right hand loses the top note of many repeated chords, the fast octave passage in bars 3–5 is badly misread, and the solo's F♯ is missed on its first two lines.
- **Dragonetti page 6.** The solo's high D is read as C in bars 1, 17 and 20, and the C♯ after it in bar 17 loses its sharp.
- **The key fix does not cover solo-and-piano pages.** The missing F♯s on page 3 are the kind of error it was built for.
- ***Limehouse Blues*** shows 34 bars instead of 32. All 32 real bars are right, but there are two extra ones.
- ***Always*** drops the first note of bar 21 and misreads bar 32. ***All by Myself*** drops the first note of bar 6 and has a timing slip in bar 30.
- **Speed.** CloudFront waits at most 60 seconds for an answer, and five of the six photos took about that long or longer here. This needs solving before going live.

## How far to trust these numbers

Six photos is a small test, each was scored once per test, and the fixes were developed on these same pages. The results show the fixes work here. New pages may score lower, so the next useful test is a set of photos the app has never seen.
