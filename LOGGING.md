# Logs: how to find out why a reading is wrong

Every step the app takes writes one line of JSON. All lines from one photo or one chat message share a `request_id`.

## Where the logs are

| | Development | Production |
|---|---|---|
| Log lines | On screen and in `.data/logs/meetthemusic.jsonl` (10 MB, five older files kept) | CloudWatch |
| Files behind a reading | `.data/readings/<time>-<request id>/`, last 20 readings: the page, every crop, homr's own output, and the music after each step | Not kept |
| What the page did (playback, saving, Soggy Notes) | In the same log, as `browser` lines. Also type `actionLog` in the browser console | Browser console only |

`MT_LOG_DIR` changes the folder. Empty turns the files off. `.data/` is not in git.

## Start here

1. Find the photo's `request_id` in its `upload` line.
2. Read its `reading_report` line. It has all 12 checks and every bar written out.
3. If a bar is wrong, look through the `reading_stage` lines. Each one shows the bars a step changed, before and after, so the first one with the mistake names the step to blame.
4. Open that step's crop and music in the readings folder.

```bash
grep <request id> .data/logs/meetthemusic.jsonl | grep reading_report | python3 -m json.tool
```

Bars are written as `C4:1 E4+G4:0.5 r:0.5`: note, then length in quarter notes. `+` joins a chord, `/` separates voices, `r` is a rest, `x` a hidden rest and `~` a note held over.

## The 12 checks

| Check | In `reading_report` | Other lines that explain it |
|---|---|---|
| 1. Number of measures | `c01_measures`: the app's count, Claude's, and each line's | `bar_count` (`second_look` says why the page was read again), `extra_bars`, `readings_compared`, `bar_count_fixed`, `systems_read`, `system` |
| 2. Notes | `c02_notes`, `bars` | `reading_stage`, `homr_output` |
| 3. Key | `c03_key`: used, Claude's, homr's, and what decided | `printed_layout`, `key_vote` (the note reader and Claude disagreed, and Claude was asked again), `key_decided` |
| 4. Time signature | `c04_time`: used, Claude's, homr's | `time_signature` |
| 5. Clefs and changes | `c05_clefs`: bar, beat and clef for each staff | `printed_layout`, `line_clef` |
| 6. Chords | `c06_chords`: by bar, whether they line up, any not understood | `page_reading`, `chords_by_line` (which printed lines are unsure), `chords_placed`; `vision_cut_off`, `vision_partial` |
| 7. Notes on the right staff | `c07_staves` | `omr_split`, `solo_system`, `piano_system` |
| 8. Sharps and flats | `c08_signs`, and where the key was put back | `homr_output`, `reading_stage` |
| 9. Bars numbered correctly | `c09_bar_numbers` | `systems_order`, `system` |
| 10. Beats in each bar | `c10_beats`: bars that don't add up | `short_bars_reread`, `reread_band`, `bars_tidied` |
| 11. Staves joined | `c11_staves_joined`: Claude's count and the app's | `staves_joined` (Claude's answer and what the photo shows), `staves_found`, `left_line` (how much of each gap the line before the clef fills), `system_groups` (the rows, and whether the left line or the gaps decided) |
| 12. Rests | `c12_rests`: printed, hidden, and empty bars | `reading_stage`, `bars_tidied` |

## Other problems

| Problem | Lines to read |
|---|---|
| Bad photo: blurry, dim, tilted, glare, cut off | `page_check` (every measure, for every photo), `photo_fixed`, `photo_fault` |
| Upside-down photo | `orientation`, `orientation_failed`, `page_axis`, `omr_attempt`, `omr_chosen` |
| Slow reading | `duration_ms` on every step, every homr run (`homr_output`) and every Claude call (`llm_call`). With `MT_READERS_AT_ONCE` set, a homr run's `duration_ms` includes the wait for its turn; `reader_turn` gives the wait and the run apart |
| Claude cut off or failed | `llm_call` (`stop_reason`), `vision`, `chat_error` (`error` and `cause`) |
| Wrong or silent playback | `playback_built`, `chords_placed`, `solo_shift`; in the page `play`, `play_ended` |
| Wrong chat answer | `chat_request`, `guard`, `bars_cited`, `library_search`, `model_output` |
| Soggy Notes set up wrong | `model_output` with `call: guard`, `soggy_notes`, `tool_play`; in the page `soggy_opened`, `soggy_play` |
| Song not saved | in the page `save_failed` |
| Spending and limits | `budget`, `visitor_song_limit`, `visitor_spend_limit`, `rate_limited` |

### The two readings of a page, and a page with a solo line above a piano

These lines say why one such page reads well and another doesn't:

- `whole_page`: whether the first reading was good enough to skip the reading by rows (`enough`), and why not. `staves_missing`: how many more staves the photo shows than were read.
- `best_of_each`: for every row, which reading was taken (`page` or `row`) and what each held, and `agree`, the share of notes the two have in common (0 to 1).
- `score`: the share of the notes that can be trusted, and what it comes from.
- `changes_validated`: the changes of clef, key and time that the note reader detected (bars counted from 0), the lines of the photo Claude was shown, what it saw printed there, and which changes that confirms. `seen` has every look at every line: staff, place, clef, sharps, flats, time. `problem` says why Claude wasn't asked, or why a look failed. It is only there when a change was detected.
- `signature_changes`: the key and time signatures the music ends up with (bar, signature), and the changes that were dropped because they aren't printed or the notes after them don't match.
- `category_scores`: the app's own estimate for every category, what is under `MT_MIN_SCORE` (90) and why, what each look at the lines' beginnings said (clefs, keys, time), and the bars on each line by Claude, by the whole page and by rows. Anything under 90 turns the picture down. Set `MT_MIN_SCORE` to 0 to turn nothing down. `line_starts_failed`: the look couldn't be had, so clef, key and time weren't judged by it.
- `open_anyway`: someone asked in the chat for a picture that was turned down.

### A change asked for in the chat

- `edit_asked`: the message was taken as a request to change the reading. `model_output` with `call: edits` has the edits Claude made of it.
- `edit_made`: what changed, as the person was told. `edit_refused`: why nothing did. `edit_failed`: an error, with its trace.

### A double check

- `double_check_asked`: what the person named, and the clef if they said which one it is.
- `double_check`: what is checked. `double_check_looks`: what each of the three looks at the lines' beginnings said, and what they agree on. `double_check_look_failed`: Claude didn't answer.
- `double_check_compared`: for every row, whether the old or the new reading was kept.
- `double_check_done`: what the person was told for each thing.
- `cut_paths`: the paths the page was cut along, with the share of each that crosses ink. A clean cut is near 0.02, because it crosses the line that joins the staves.
- `solo_line_found`: Claude saw no solo line, but a staff stands above every piano.
- `solo_in_some_rows`: only some rows are printed with a solo; which ones (`solo`). The others get rests in its place.
- `rows_skipped`, `retries_stopped_by_time`: the three minutes were nearly up.
- `bands_cut`: where every system was cut, and whether the note reader saw its solo staff.
- `band_read`: one line for each reading of each band, the retries included: the staves seen in it, the beats and notes of every bar, the wrong bars written out, and `ink_on_edges` (near 0 when the cut runs through white paper, more when it goes through notes).
- `reread_band`: `refused` says why a retry wasn't used.
- `retries_summary`: how each band ended (fixed, no better, never tried) and how many of that part's 10 retries are left.
- `solo_and_piano_compared`: the bars of the solo and the piano, system by system.

Chat questions and replies are logged in full. Visitors appear only as a short hash of their address.

## Grading a set of photos

```bash
.venv/bin/python grading/run.py <name> ~/Desktop/music-for-app
```
```bash
.venv/bin/python grading/grade.py <name>
```
```bash
.venv/bin/python grading/steps.py <name>
```
```bash
.venv/bin/python grading/bugs.py <name> --chat
```

- `run.py` reads the photos and calls Claude (under a cent a photo).
- `grade.py` scores the 12 checks. Add a photo's name to list every wrong bar.
- `steps.py` scores the music after each step, which shows whether a step helped or hurt.
- `compare.py <older> <newer>` lists every grade that moved between two graded runs.
- `bugs.py` tests the bugs in `report.md`. It needs a run with all 14 photos. `--chat` asks Claude 14 questions, three times each (about 8 cents).

Results go to `.data/grading/<name>/`. The answer keys are in `grading/keys/keys.py`. That folder is not in git because some of the songs are in copyright, so it exists only on this computer.
