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

# Bug list: past and present

**Added:** December 23, 2026

This list comes from the project's history and from testing up to today. It is newer than the report above, so where the two differ, go by this list: the missing first note in bar 21 of *Always*, for example, is now fixed. The accuracy scores above have not been measured again since these fixes.

Songs already saved in the browser keep the reading they were saved with. To get a reading or playback fix on one, press **Delete** and add the photo again.

## Fixed

### Reading the page

| Bug | How it was fixed |
|---|---|
| Notes lost their flats and sharps on lines after the first, because homr forgot the key signature | The app looks for a printed sign beside each note, applies the key to the plain notes, then restores the real naturals (single-line pages only) |
| *Limehouse Blues* was read with five flats instead of four | On single-line pages, the clef and key homr finds printed are used before Claude's |
| *Can't Help Lovin'* came out in 2/2 instead of 4/4 | What the bars add up to now comes first. 2/2 is used only when Claude sees it on the page |
| Bars were missed or counted wrong | When the count differs from Claude's on a single-line page, the page is read one line at a time and put back together in order |
| Single-line pages were paired up as if they were piano music | Claude says how many staves are joined, and homr's pairing is switched off when there is only one |
| The solo staff on the Dragonetti pages was missed or mixed into the piano | Each system is cut into solo and piano along the tilt of the page, and each is read on its own |
| Upside-down photos were misread | A quick check turns the page over before the full reading |
| The key was guessed as the relative minor or major by mistake | The printed key signature narrows it to two keys. The first chord, then the last note, decides between them |
| *Always* bar 21 lost its first note, a half-note D | When a bar comes up short, its line is cut a few ways and read again. A new reading is used only if the bar adds up and the rest of the line still matches |
| False first and second ending brackets were drawn in *Always* | Ending brackets are removed when the page has no repeat sign |
| *Limehouse Blues* showed 34 bars instead of 32 | Bars that aren't on the page are dropped where one printed line meets the next |
| Chords landed in the wrong bar when the bar count was off | Chords are matched to their printed line first, then to the bar |
| A good reading could be replaced by a worse one | The two readings are compared by how many bars add up. Claude's bar count only breaks a near tie |
| A long page could lose all its chords when Claude's reading ran out of room | Claude is asked again with more room. If that is cut off too, the lines that arrived are used |
| A second key partway down a single-line page was replaced by the first | A second key is kept when at least two lines on each side agree |
| Claude sometimes read the wrong key at the top of a page | If the note reader found a different key, Claude is asked about the key alone, and two votes out of three win |
| Claude sometimes took joined staves for single ones, or tablature for a second staff | The app looks on the photo for the lines that join staves |
| A page in both 4/4 and 3/4 was sometimes shown in 3/4 only, at random | The app was losing track of the meter while counting. It now gives the same answer every time |
| Bad photos were read anyway, with poor results | The photo is checked first. It is straightened, brightened or cropped if that is needed, and you are asked for a new one if it can't be read |

### Playback

| Bug | How it was fixed |
|---|---|
| No chords played on the jazz tunes | The server was using a local model that can't see photos, so it is now set to Claude. The chords box also says "no chords read" when there are none |
| Chords under a whole note held over from the bar before were silent (*All by Myself*) | Chord lengths now come from the bars as written. Joining the held notes had left the bar with no length |
| Chords stopped at the bar line when the next bar had none printed (*Always*, bar 22) | A chord now carries on until the next one is printed |
| Some chord spellings were silent, such as Cmaj9, C6/9 and Cm(maj7), and C+7 was misread as C♯7 | More spellings are understood |
| C7alt and G°maj7 were silent, and C(♭5) played the wrong notes | These spellings are now understood |
| Three chords in a 4/4 bar were split evenly | They now last 2, 1 and 1 beats |
| A bar read too long or too short pushed the rest of that part out of time | Every bar starts together in all parts, and short bars get a hidden rest |
| The end of the solo's run in Dragonetti page 6 came 2 beats late, leaving a silence | The piano's first two bars had gaps and a tied note that aren't on the page. These are removed when that makes the bar fit. Any bar still too long is squeezed to the right length |
| The solo bass played a whole step flat against the piano | The app works out the tuning from the two key signatures and the notes, and plays the bass at its true pitch |

### Chat

| Bug | How it was fixed |
|---|---|
| E♭ major was shown as "E- major", which reads as E minor | Flats are now written with a "b" everywhere |
| Replies stopped mid-sentence | Claude's hidden thinking was using up the limit, so it no longer counts. A reply that reaches the limit finishes its sentence |
| "E♭7" was shown as "E♭" | The page was removing octave numbers and took the 7 with them. It now keeps 6, 7 and 9 |
| Keys were spelled D♯ major instead of E♭ major | Keys and notes keep their proper spelling |
| "D minor" was counted as D major when naming modes | Minor keys are counted in their relative major |
| Claude explained theory from its own memory | It is told to use only *Open Music Theory*, and to say so when the book has no answer |
| The chat took back correct answers, or couldn't say where a mode was used | The app works out the modes bar by bar from the chords, and tells Claude those answers are right |
| The chat could not see the piano part, or a piano page's left hand | It now gets every staff, with the beat each note starts on |
| A dotted half was sometimes called a half note | Note lengths are spelled out in words for the bars you name |
| Mode answers sounded more certain than they are | They now say they are high-level estimates |
| Two drafts of a reply ran together | A reply that is already whole ends there, and separate parts start on a new paragraph |

### Soggy Notes and the page

| Bug | How it was fixed |
|---|---|
| Perfect 4ths and 5ths never played | One line in Soggy Notes was dropping them. It is fixed in that project's code (see "Not fixed yet" for the live site) |
| The song kept playing over Soggy Notes, and one request played three times | Only one thing can play per reply, and opening Soggy Notes stops the song. The repeats most likely came from Claude asking to play several times |
| Asking for B to B♭ set up B to C, and "play the relative minor" played A minor | The app works out intervals from the notes, and chords and minor keys from your own words |
| Soggy Notes did not play by itself in DuckDuckGo | It loads in the background and starts on your click, which those browsers allow. Tested in the same browser engine, not in DuckDuckGo itself |
| Soggy Notes was offered only if you asked to hear something | Asking about an interval is now enough |
| The Soggy Notes window came up empty | Its local servers had stopped, so they were restarted. This was not a code bug and can happen again |
| The chat box locked in private windows | A song that can't be saved no longer stops the page |
| On a phone, the top buttons ran off the screen | They now wrap onto a second row |

## Not fixed yet

### Reading the page

- ***All by Myself*, bars 6 and 30.** Bar 6 still loses its first note, which comes back as a rest, and bar 30 is still a beat short. The fix for *Always* doesn't run here, because this page is read one line at a time and the line breaks it needs are lost.
- ***Always*, bar 32.** The last bar still has the wrong note and length.
- **Dragonetti page 6, solo.** The high D is still read as C in bars 1, 17 and 20, and the C♯ in bar 17 still loses its sharp.
- **Dragonetti page 6, piano.** The right hand of bar 1 is still read too long, so some of its inner notes play slightly off the beat.
- **Dragonetti page 3.** This is still the weakest page. It misses some clef changes, loses top notes in repeated chords, and misreads the fast octaves in bars 3–5.
- **Missing sharps and flats on solo-and-piano pages.** The key fix covers single-line pages only.
- **A key change partway through a page.** It works on IMG_8207 but not on IMG_8210, where the second key is missed.
- **Chord symbols can change between readings.** One reading of *Can't Help Lovin'* had B♭7 in bar 3, and another had B♭-7.
- **2/2 without Claude.** A true 2/2 page is shown as 4/4 when Claude is switched off.

### Playback and chat

- **Bars read too long on single-line pages also play too long.**
- **Theory answers can still slip.** Claude is told to use only the textbook, but nothing checks each reply against it.
- **Book search misses some questions.** Seven known weak spots are marked in the tests, and loosely related "Read more" links can appear.
- **Repeated offers.** Claude sometimes mentions Soggy Notes just before the app makes its own offer.

### Soggy Notes

- **Tritones and octaves can't be played there.** Asked for a tritone, the chat usually opens a chord that contains one, but in 1 of 3 tries it set up F♯ to B, a perfect 4th.
- **Its keyboard shows sharps only,** so E♭ is labeled D♯.
- **The live soggynotes.com may still skip perfect 4ths and 5ths.** The fix is on GitHub, but it hasn't been confirmed on the live site.

### Speed, cost and going live

- **Slow readings.** CloudFront waits at most 60 seconds, and some pages take about that long. Re-reading short bars adds more time: about 30 seconds for *Always*, measured with two photos being read at once.
- **The local spending count can miss a call.** This can happen when two copies of the app run at once on the same computer. The hosted version is designed to use a database that avoids this.
- **Two security steps wait for the first deploy.** One is checking that a visitor can't fake their address to get around the daily limits. The other is replacing the shared secret between CloudFront and the app with signed requests. Both are in `PLAN.md`, sections 6 and 7.
