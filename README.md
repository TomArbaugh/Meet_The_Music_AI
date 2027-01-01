# Meet the Music

Photograph a page of sheet music. Meet the Music reads the notes (homr) and chord symbols (Claude vision), analyzes key and harmony (music21), plays it back in the browser, and talks it through with you (Claude).

See [PLAN.md](PLAN.md) for architecture, costs and phases, and [spike/FINDINGS.md](spike/FINDINGS.md) for how well the music reader did on real photos.

## Run it locally

```bash
/opt/homebrew/bin/python3.14 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/homr --init          # downloads the music-reading models (~160 MB), once
.venv/bin/uvicorn meetthemusic.main:app --port 8001 --reload
```

Open http://127.0.0.1:8001. Keep the same address: saved pieces are stored per address in your browser.

Without Claude (`MT_LLM_PROVIDER=none`, or `ollama` with a model that can't see images), reading, analysis and playback work, but no chord symbols, titles or page layout are read, so no chords play. http://127.0.0.1:8001/api/health shows which model the running server uses.

## Turn on Claude

Copy `.env.example` to `.env`, then choose one:

- **Anthropic API (easiest for local development):** sign in with `ant auth login` (Anthropic's CLI, using a Claude Console account, which is separate from claude.ai), or set `ANTHROPIC_API_KEY`. Then set `MT_LLM_PROVIDER=anthropic`.
- **Amazon Bedrock (for deployment):** configure AWS credentials (`aws configure`, or an IAM role in AWS). Enable the Claude models in the Bedrock console. Then set `MT_LLM_PROVIDER=bedrock` and `MT_AWS_REGION`.

Restart the server after you change `.env`.

## Playback

- **Bar controls:** play the whole piece, or bars *n*–*k*, from the now-playing bar at the bottom of the page.
- **Typed commands:** in chat, type `play measure 5`, `play bars 9-12`, `play the 3rd bar` or `play from bar 8 to the end`. These play instantly and don't use Claude.
- **Ask Claude:** other requests ("let me hear the bridge") go to Claude, which can start playback with its `play_measures` tool.
- **The photographed page:** click the small picture to open it, and click it again to zoom.
- **Piano parts:** the chat sees every staff, with the beat each note starts on, so it can answer about the piano under a solo or the left hand.
- **Less than a bar:** asking about an interval is enough for Soggy Notes to be offered; nobody has to ask to hear it. A few notes or one chord from the piece ("play the interval in bar 24") are offered in Soggy Notes instead, through the `open_soggy_notes` tool. The app works out the interval from the notes. Three or more notes are played one by one against the lowest (the root), listed that way in the reply, with the mode they fit best. A plain seventh chord plays as its mode's arpeggio (major 7 is Ionian, 7 is Mixolydian, minor 7 is Dorian, minor 7♭5 is Locrian; the relative or natural minor is Aeolian), all together or one note at a time. An octave or a tritone isn't opened; the reply offers the measure instead. The reply comes first and ends by asking whether to open Soggy Notes (the first time it says what that is); it opens on the button or a typed yes, and stops the song.
- **Modes in the piece:** each measure takes its mode from the root of the chord on its downbeat, if every note of that chord is in the key (F-7 in Eb is F Dorian); other chords are listed as not in the key. A measure with no new chord keeps the one before. A page without chord symbols goes by each bar's longest-sounding note. Every answer about the modes of a piece says they are high-level estimates.

The playback voice is a small electric-piano synth. It plays what the app *read*, so hearing it is also a quick way to catch misread notes.

## What the chat may say

Facts about the piece come from the reading, and theory comes only from the library above. When the library has nothing on a question, the chat says so and doesn't answer from memory. This is a rule in the prompt (`meetthemusic/prompts.py`), backed by a note in each request saying whether anything was found; replies aren't checked by a second model.

## Length of chat replies

A reply runs to 2,000 tokens (`MT_MAX_REPLY_TOKENS`, about 8,000 characters or 1,500 words), then finishes its sentence. No sentence may be longer than 1,000 tokens (`MT_MAX_SENTENCE_TOKENS`). Replies are shown a whole sentence at a time, so one never stops in the middle. Only visible words count, not Claude's hidden thinking.

## Reading details

- **Order of tries.** The whole page is read at once. Then it is cut into its rows and each row is read on its own. The music is put together from both: for every row, and in it for the solo and the piano apart, the better reading is taken (`meetthemusic/best.py`). Better means it lost no notes, more of its bars add up, it has the expected number of bars, then it has more notes. A one-staff page whose bars all add up, and whose bar count matches Claude's, isn't read a second time. The 3-minute limit covers all of it; if the time runs short, what has been read so far is used.
- **Solo and piano pages.** A page with a solo staff above the piano is cut into the solo and the piano of every system. The cut is a path that goes under the lowest notes of one staff and over the highest notes of the next, worked out from the ink on the page (`meetthemusic/cuts.py`). If a solo staff can't be seen, a straight cut along the tilt of the staves is used. A solo and a piano with the same number of bars are always preferred, so they don't drift apart.
- **Which way up.** Before the full reading, Claude takes a quick look at a small copy of the page and says whether it is upside down. If it is, the page is turned first, so the clef, key and chords are read the right way up. If the full reading disagrees, the note reader tries the page both ways up.
- **Time signature.** What the bars add up to comes first: the time signature the most bars fill is used, whichever reader named it, or neither. Adding up can't tell 4/4 from 2/2 (both hold four quarter notes), so there Claude's reading of the page decides. The note reader often takes a printed 4/4 for 2/2, so without Claude such a page is taken as 4/4.
- **How long chords last.** Three chords in a 4/4 bar last 2, 1 and 1 beats. Any other number of chords, or another meter, shares the bar evenly. A bar with no chord printed plays the chord before it again.
- **Plain letters: chords or note names.** Beginners' music prints the name of every note (E E E, E G C D). A plain letter counts as a major chord only when the page also has a fuller chord name (G7, Am, C/E). On a page with nothing but plain letters they are taken as note names and left out, and the person is told (`meetthemusic/readings.py`). So a song whose only chords are plain letters (C, F, G) shows none; the chat can put them in ("the chord in bar 9 is C").
- **A solo part in another tuning.** On a solo-and-piano page, a solo printed in another key than the piano (a bass in solo tuning, a clarinet) is played back at the pitch it sounds. The shift comes from the two key signatures, and is used only if it is also the shift that makes most of the solo's notes match the piano's. The notes stay as printed, and the chat is told.
- **Bars start together.** In playback every bar starts at the same moment in all parts. When one part fills the time signature and another was read too long, the long one is squeezed into the bar, so nobody waits in silence for it. Gaps and stray tied notes the note reader leaves among a piano's voices are taken out first when that makes the bar fit exactly (`meetthemusic/barfix.py`). Ending brackets on a page with no repeat sign are removed.
- **Clefs.** The page's clef is imposed on the opening clef only; later clef changes stay as read. When lines are read one at a time and Claude says the page prints its clef on the first line only (fake-book style), a line that shows no clef carries on with the clef the line before ended in.
- **Sharps and flats of the key.** On single-line pages the note reader gives a real natural and a forgotten flat the same plain mark, so `meetthemusic/key_signs.py` works in three steps: scan the page for signs printed just left of a note, put the key signature on every plain note, then give back the naturals that step erased (the note with the sign, the same note later in its bar, and a note held over the bar line). If the key changes partway through a page read one line at a time, this is not done.
- **Bars that don't add up.** A band whose bars don't fit the time signature is cut again a little differently and read again; a new reading is kept only if it has the same number of bars and fewer bad ones. On a single-line page a short bar has its line cut out a few ways and read again; a reading is used only if the bar adds up, keeps every note it had, and the rest of the line reads the same. Any short bar still left gets a hidden rest at its end so the next bar starts in place; bars that are too long are counted and reported.
- **Only the first song.** If the photo holds more than one piece, only the first is read. Claude numbers the lines of music and says on which line the second song starts; the photo is cut just above it before any note is read, and the page says "Only the first song was read". A cut is made only when two of Claude's answers agree, so an unsure answer leaves the page whole. Turn it off with `MT_FIRST_SONG_ONLY=false` (`meetthemusic/songs.py`).
- **Re-reads are capped.** A row whose bars don't add up, and a short bar, are read again a few ways. The piano, the solo and the lines of a one-staff page each get at most 10 re-reads for the whole song (`MT_MAX_RETRIES`), and a photo never gets more than 30 in all (`MT_MAX_RETRIES_TOTAL`). First readings are never limited (`meetthemusic/retries.py`).
- **Changes of key and time partway** (`meetthemusic/changes.py`). A written change has to be there, and the notes after it have to match; otherwise nothing changes. When the note reader detects one, Claude is shown that whole line of the photo, enlarged, and says which signatures are printed on it, without being told what was detected (`row_signs`). The same one has to be there. Then most bars up to the next sign must add up to the new time, or most of the notes that the two keys treat differently must be as the new key has them. Claude isn't asked when no change was detected. 4/4 and 2/2, or 3/4 and 6/8, have bars of the same length, so the notes can't confirm a change between them and none is made. Each line is looked at three times, in three picture sizes, and two must show the sign: at one size Claude can miscount the sharps every time. Clef changes are looked up the same way; no notes can confirm a clef, so the printed sign alone decides. When the lines can't be found on the photo, or Claude can't be asked, no key or time change is made and the clefs stay as they were read.
- **A poor reading is turned down.** Every category a reading is graded on, except chords and notes on the right staff, gets a score (`meetthemusic/confidence.py`). If any is under 90 (`MT_MIN_SCORE`), the page says "I'm sorry, this picture cannot be read". Nobody can grade a new photo, so these are the app's own estimates, from comparing its readings with each other, with Claude's count of the bars, and with the enlarged beginnings of the lines. A category with nothing to compare isn't counted, and a mistake that both readings make alike isn't noticed. A low score for the rests alone doesn't turn a page down when the beats add up (90 or more).
- **Why, and opening it anyway.** The reading comes along with the refusal (`{"error": ..., "reading": ...}`) and waits, closed, in the browser. Asked why, the chat explains what fell short, from the app's reasons only (`analysis.turned_down`, covered by the signature). If the person asks for it in the chat, it opens with nothing read again, and they are told what is likely wrong. Neither the page nor the chat brings this up.
- **Printed words are kept.** The words erased from the page for the note reader (title, composer, dates, margin notes) are stored in the analysis as `printed_text` so the chat can answer history questions from them.
- **Errors** show only a short type; the detail goes to the log. Notes about how a page was read (`warnings`, such as "Extra bars left out") are for us: they are in the log and the API's answer, but not on the page, and the chat isn't given them.
- **Track bar.** The playback bar shows how far through the song you are; drag it to move, or set the start before pressing play.

## Changes asked for in the chat

A person can have the reading changed by saying what it should be ("bar 30 ends with a quarter rest", "the key has two flats", "delete bar 5"). It works on a page that was turned down too, and opens it. There is no button or box for it, and the chat never brings it up; asked outright whether it is possible, it says yes.

- The guard notices such a message (`edit_request`), `/api/chat` answers with an `edit` event, and the page sends the signed song to `POST /api/edit`.
- Claude gets every bar in words and returns a list of edits: notes, chords, key, time, clef, a bar added or taken out. If the request leaves something open it asks instead (`EDIT_SYSTEM`).
- `meetthemusic/edits.py` checks and applies them. An edit names a bar and a staff, and nothing else changes. More beats than the bar has room for, a bar that isn't there, or a chord that can't be read is refused, and then nothing changes. The reply is worked out from the music before and after, not from what Claude says it did.
- The analysis, playback and signatures are made afresh. What the person settled (a new key, say) leaves the list of doubtful things.

## Double check

When someone asks in the chat to have the page checked or read again, the app does that. It is never offered. If they named something, only that is checked; otherwise all 12 things a reading is graded on (`meetthemusic/recheck.py`, `POST /api/recheck`), on the copy of the page the browser kept:

- **Clefs, key, time signature:** Claude looks three times at the enlarged beginnings of the lines. A time signature counts only on the first line that shows a clef, so a page number beside the title isn't taken for one. Something changes only when all three answers agree. A clef the person names ("it should be bass") is taken as said on a page with one staff to a row. Notes under a clef that was wrong are renamed to match. About 10 seconds.
- **Chords:** Claude reads the page twice more. A bar's chords change only where both new readings agree.
- **Everything else:** the whole photo is read again, and a row is replaced only when the new reading of it is clearly better (more bars add up, or the old one had lost many notes). This takes as long as a new photo, has the same three-minute limit, and counts as one of the visitor's 30 songs.

The reply says, for everything that was checked, what changed or that nothing did. A double check is never turned down for a low score. Stock songs aren't checked again. The music comes back from the browser with its own signature (`signing.sign_music`); a song saved before this existed has none, so its photo is read afresh.

## Logs and grading

Every step writes a log line, and in development the files behind each reading are kept in `.data/readings/`. [LOGGING.md](LOGGING.md) shows how to trace a wrong note to the step that made it, and how to grade a set of photos.

## Phoenix (a public demo, and private copies)

[Phoenix](https://arize.com/docs/phoenix) shows every Claude call in a chat with its full prompt, reply, tokens and time. `phoenix.meetthemusic.live` is a read-only copy holding chats we picked: anyone can look, nobody can add, change or delete. **Visitors' chats are never sent to it**; production refuses to start with `MT_PHOENIX_URL` set. A visitor can ask for a private copy of their own (below).

1. **Record:** `deploy/phoenix/record.sh` opens the app at `http://localhost:8002` and a Phoenix at `http://localhost:6006`, both on this computer only (needs Docker). Each photo, recheck, edit or chat message becomes one trace (`meetthemusic/tracing.py`). Photos are left out.
2. **Pick:** in that Phoenix, delete the chats you don't want.
3. **Publish:** `deploy/phoenix/setup.sh phoenix.meetthemusic.live` lists what is left, asks, and puts it on a 2 GB Lightsail server, `phoenix-2gb` ($12 a month), with HTTPS. The full prompts can be read by everyone. Run it again to replace the chats.
4. **Link to it:** `OBSERVABILITY_URL=https://phoenix.meetthemusic.live deploy/deploy.sh you@example.com` shows **Check Observability** on the live site. Later deploys keep it; `OBSERVABILITY_URL=` takes it off.

- **Read-only** is Phoenix's `--read-only`, a hidden option, so check that it still refuses changes before moving to a new version. Caddy also blocks everything but the pages and `/graphql`. The chats are inside the image (`deploy/phoenix/Dockerfile`), so a restart always gives the same ones.
- **Links on Phoenix's pages** (**Try Meet the Music**, **Back to TomArbaugh.com**) come from `deploy/phoenix/button.html`, which also makes Phoenix show all dates instead of the last 7 days.
- **The notice** by the upload box and the chat is about the app's own log, which keeps the AI's replies for 30 days (Logs, below).
- **Remove it:** deploy with `OBSERVABILITY_URL=`, then delete the server `phoenix-2gb` and its fixed address `phoenix-address` in Lightsail (an address left without a server costs money).

### Private copies

**Trace my chats** gives a visitor a Phoenix of their own. From then on their chats and corrections (never photos) are sent to it, with what they type, and nobody else's are. `deploy/phoenix/private/keeper.py` runs on the same server, at port 8443, and starts one Phoenix process per visitor, each with its own folder.

- **Who can see it:** only the browser that asked, which holds the key. Other visitors can't; whoever runs the server could.
- **Looking only:** the keeper lets through reading, and refuses every change, Phoenix's API and its playground. The copies have no way out to the internet.
- **Deleted after 31 minutes without use**, folder and all. Use is a chat, or a real click, key press, touch or scroll in a Phoenix tab that is being looked at (`private/use.html`). An open tab, a reload and Phoenix's own refreshing don't count. Every copy ends after 4 hours.
- **Two at a time**, for anyone: two computers on the same internet connection can each have one. About 430 MB each. For more: a bigger server (`PHOENIX_SIZE=medium_3_0`, another `PHOENIX_NAME`) and higher `COPIES` and `mem_limit` in `compose.yaml`.
- **Turn it on:** `deploy/phoenix/setup.sh` makes the server and the key (`/meetthemusic/phoenix-key`), then `PRIVATE_PHOENIX_URL=https://phoenix.meetthemusic.live:8443 deploy/deploy.sh you@example.com`. Later deploys keep it; `PRIVATE_PHOENIX_URL=` takes the button off.
- Deleting a copy doesn't touch the app's own log (Logs, below).

## Theory library

Chat can look up explanations in a built-in library of [Open Music Theory, 2nd edition](https://human.libretexts.org/Bookshelves/Music/Music_Theory/Open_Music_Theory_2e_(Gotham_et_al.)) (CC BY-SA 4.0): 1,145 passages from 125 pages in `kb/omt2.jsonl`, covering parts 1-11 including the Jazz part (chord symbols, ii–V–I, substitutions, chord-scale theory, voicings, swing, blues). The Anthology, Workbook and Ear Training appendix are left out. Credits, license terms and the exact version are in [kb/SOURCES.md](kb/SOURCES.md).

- A question like "what's a borrowed chord?" finds the best passages (keyword ranking in `meetthemusic/library.py`), gives them to the model, and shows "Read more in Open Music Theory" links under the reply.
- Search is hybrid: keyword ranking (BM25) using the standard Snowball English stopword list (`kb/stopwords_snowball_en.txt`), plus meaning-based ranking, merged by reciprocal rank fusion. Development and the live site use the same model (BAAI/bge-base-en-v1.5) and the same passage vectors (`kb/omt2.vectors.npy`), run two ways: `MT_EMBEDDINGS=local` in development (needs `sentence-transformers`, which brings PyTorch, about 1 GB; not in requirements.txt) and `MT_EMBEDDINGS=onnx` on the live site (onnxruntime, with the model baked into the image by `scripts/fetch_search_model.py`). With `off`, search is keyword-only. Rebuild the vectors with `python scripts/build_embeddings.py` when a file in `kb/` changes. Amazon Titan can take the model's place behind the same small interface in `meetthemusic/embeddings.py`.
- Reworded search: the on-topic check (which already runs on every message) also returns whether the question needs a theory lookup and a short search phrase in textbook words (for example "modal mixture borrowed chord"), using the last two turns to resolve follow-ups like "why?". That phrase is what gets searched, so nothing extra is billed. If the model gives no phrase (check off or unavailable), the question itself is searched.
- Bars: when a question names bars ("bar 3", "bars 5-8", "m. 4", "the last bar"), `meetthemusic/bars.py` counts them against the piece and gives the model exactly what is in them (notes, chords), or says the bar isn't in this reading. The bar phrase is also left out of the theory search.
- No examples: the chat prompt tells the model not to give, quote or point to the book's examples; examples come from the analysis of the piece or the model's own knowledge.
- Photo check: before any note is read, and before any model is paid for, `meetthemusic/pagecheck.py` finds the staves and measures the photo. It puts right what it can, and only on a page that shows that fault: a page leaning 4 degrees or more is turned straight, a dim one is lit evenly, and a faint, far one is cropped from the full-size photo. If the photo is too blurry, has no staff lines to be seen, has heavy glare, or cuts off the side of the page, it answers `RETAKE_PHOTO` with what to do. The page has no way around it (the form field `anyway=true` skips the check, for tests). Turn it off with `MT_CHECK_PHOTOS=false`.
- Page preparation: before the music reader sees a page, `meetthemusic/prepare.py` paints over printed words (titles, lyrics, credits, other languages) found by a local text finder (RapidOCR), keeping the words in `meetthemusic/music_terms.txt` (crescendo, ritardando...), numbers, and anything it isn't sure is a word. Nothing is cropped or resized. Turn it off with `MT_PREPARE_PAGES=false`. The reader itself runs through `meetthemusic/homr_run.py`, which carries the clef and key signature from the first staff to staves that print none.
- Known weakness: questions that aren't about theory ("play bars 2-3", "what chord is in bar 3") can still pull in a loosely related passage, because the search has no hand-written rules for them. `tests/retrieval_cases.py` holds the test questions.
- To rebuild the library: save the pages with `.venv/bin/python -I scripts/fetch_libretexts.py <empty folder>` (about 12 minutes: LibreTexts asks for one request every 5 seconds), then `.venv/bin/python -I scripts/build_library.py <that folder> kb/omt2.jsonl`, then `.venv/bin/python scripts/build_embeddings.py`.

## Tests

```bash
.venv/bin/python -m pytest
```

## Layout

| Path | What it does |
|---|---|
| `meetthemusic/main.py` | API: `/api/analyze`, `/api/chat` (Server-Sent Events), `/api/health`; request IDs, rate limit, error envelope |
| `meetthemusic/validation.py` | Upload checks (type by content, size, dimensions, decompression bombs); strips metadata |
| `meetthemusic/orientation.py` | Detects sideways photos from staff-line patterns |
| `meetthemusic/omr.py` | Runs homr; reads both orientations when unsure and keeps the better reading |
| `meetthemusic/analysis.py` | music21: key, meter, Roman numerals, reading-quality score, playback timings |
| `meetthemusic/llm.py` | Claude (Anthropic API or Bedrock): vision, topic guard, chat with `play_measures` tool |
| `meetthemusic/prompts.py` | All prompts and the tool definition |
| `meetthemusic/tracing.py` | Records Claude calls in Phoenix, without photos: in development every request, live only the chats of a visitor with a private copy |
| `meetthemusic/signing.py` | HMAC-signs analyses so the browser can't alter the "facts" sent back to chat |
| `web/` | Static front end: IndexedDB storage, score view (OpenSheetMusicDisplay), synth, chat |

Logs are one JSON object per line, each with a `request_id` that also appears in error messages shown to the user.
# Meet_The_Music_AI

## Production (AWS)

`MT_ENV=production` switches the app to its production rules (see `.env.example`): Bedrock only (Amazon Nova Lite for chat, the topic check and chord reading; Titan Text Embeddings V2 for meaning search), a fixed `MT_SIGNING_SECRET`, security headers, no `/docs`, and the caller's address taken from CloudFront's `x-viewer-ip`. Development (the default) is unchanged.

- **Image:** `docker build --platform linux/arm64 -t meetthemusic .` (about 2.5 GB; it bakes in the homr, OCR and meaning-search models, because Lambda's disk is read-only). It runs the normal FastAPI app under the AWS Lambda Web Adapter, which streams chat replies.
- **Stack:** `deploy/template.yaml`: one Lambda (3,008 MB, the most a new AWS account may use, arm64; it runs one note reader at a time, `MT_READERS_AT_ONCE=1`, because four run out of memory) behind a CloudFront distribution (HTTPS, nothing cached), a log group, a Bedrock-only IAM policy, a monthly budget alert and an error alarm. CloudFront signs every request to the function (Origin Access Control) and Lambda refuses all others, so the raw Lambda address can't be used to skip CloudFront and there is no shared secret to leak. The browser sends the SHA-256 of every body (`post()` in `web/app.js`), which the signature needs. A small CloudFront function writes the visitor's real address into `x-viewer-ip`, over anything the visitor sent, and the per-visitor limits use that.
- **Model for now: Claude Haiku through the Claude API** (`MT_LLM_PROVIDER=anthropic`, the stack's default `LlmProvider`), because this AWS account's Bedrock limits are zero. Switch to Bedrock Nova Lite later with `LLM_PROVIDER=converse deploy/deploy.sh ...` once those limits are raised.
- **Monthly spending cap ($9):** `meetthemusic/budget.py` turns each call's tokens into dollars (prices in the settings, Haiku 5.5) and keeps the month's total in a DynamoDB table (a JSON file with a lock in development). Within $0.25 of the cap the app refuses new questions with a clear message until the 1st; photo reading, playback and the library keep working. Production refuses to start with the paid API and no cap. Also set a spend limit on the workspace in the Anthropic Console: that is the hard stop, this is the app's own guard.
- **No Claude API key:** the live site signs in to Claude as its own AWS role, `meetthemusic-app` (workload identity federation, `meetthemusic/identity.py`). AWS signs a five-minute token that says who the function is, and Anthropic trades it for a short-lived access token if it matches the rule in the Claude Console. The role may ask for tokens for Anthropic only. `deploy/deploy.sh` asks for the four IDs (rule, service account, organization, workspace) the first time; they aren't secret.
- **Lambda cap ($15 a month):** AWS has no such setting, so `LambdaCap` in `deploy/template.yaml` adds up the month's billed time and requests every 5 minutes. At $14 (the figures run a few minutes late) it sets the app's concurrency to 0: the whole site stops, with AWS's own error page, and Lambda charges nothing more. It comes back on the 1st (UTC), or within 5 minutes of deploying a higher `LAMBDA_CAP_USD`. An email says when it stops and when it is back; confirm AWS's subscription email once to get them. It covers this app's Lambda only, and assumes nothing else in the account uses Lambda's free allowance.
- **Kept awake:** a scheduled visit to `/api/health?load=1` every 5 minutes keeps one copy of the app running with its search model loaded, because waking it takes about 5 seconds and loading the model can take 15 or more. A question that arrives while the model is still loading waits 2 seconds for it, then uses keywords only (`embedding_not_ready` in the log). A deploy, or several visitors at once, still starts a new copy.
- **Per-visitor limits:** each visitor (the hashed address of their connection) gets 30 songs and $0.50 of model use per UTC day, whichever runs out first (`MT_VISITOR_MAX_SONGS`, `MT_VISITOR_MAX_USD`; production requires both). Counts are kept in the same DynamoDB table and expire on their own. When a limit is reached the app says so and when it resets; songs already saved in the browser keep working. Several people behind one network address share one allowance.
- **Songs stay in the browser:** every analyzed song is saved in the browser's own storage, so switching between songs never contacts the server, and choosing a page that is already saved (same file bytes) opens the saved copy instead of uploading again, so it doesn't use up a song. Photos over about 4.5 MB are shrunk in the browser before they go up (the hosted limit is 5 MB because Lambda refuses request bodies over 6 MB).
- **Request size caps:** `/api/analyze` refuses anything over the upload limit (`MT_MAX_UPLOAD_MB`, plus form overhead) before reading it, and every other `/api` request over `MT_MAX_REQUEST_KB` (1024).
- **Encrypted secrets:** the signing secret lives in Parameter Store as a SecureString parameter (encrypted with the AWS-managed key) under `/meetthemusic/`; the function reads them itself at start-up (`MT_SECRETS_PREFIX`).
- **Photo text is vetted:** titles and chord symbols read from a photo are trimmed, limited in number and length, and chord symbols must look like chord names. Marks that don't are left out, and the person is told which, with the forms the app understands.
- **Logs:** every model output is logged as it was produced: the topic check's verdict, the photo reading, and each chat reply as it was sent (including replies the visitor stopped). Provider error text is logged but not sent to browsers in production.
- **Score viewer is ours:** OpenSheetMusicDisplay 3.0.0 is served from `web/vendor/` (no third-party script host); the security policy allows scripts from this site only, and CloudFront caches and compresses `/vendor/*`. The HTTPS-only header (HSTS, 2 years) covers this exact address only, not subdomains.
- **Fonts are ours too:** Shrikhand, Righteous and DM Sans (SIL Open Font License) are served from `web/fonts/`; the page makes no request to Google, and the security policy allows fonts and styles from this site only.
- **Stock songs:** the "Try our stock" button lists a few public-domain tunes (`meetthemusic/stock.py`: Can't Help Lovin' Dat Man, Limehouse Blues, Ode to Joy, Frère Jacques). Each is a page the app read itself, with its picture in `web/stock/` and the reading in `meetthemusic/stock_songs/`. A song gets in only with more than 93 in every category, by the app's own estimate and against a typed answer key. Opening one makes no model call and doesn't count as one of the visitor's songs.
- **Claude reads the layout, the note reader reads the notes:** the photo-reading model first reads the clef, key signature, time signature and number of staves per system printed on the page. The note reader (homr) is told when the page has one staff per system, so it doesn't pair staves into grand staves. On single-line pages, the clef and key signature the note reader finds printed at the start of the music are used, and Claude's are used when it finds none. On other pages, where the note reader's key signature differs from what Claude read from the photo, Claude's is used (for the time signature see "Reading details") and the page lists what was changed (`meetthemusic/layout.py`); the clef is imposed only on single-staff pages, because a piano page has a different clef on each staff. Asking Claude to transcribe a page from scratch was tried and gave wrong pitches in almost every bar, so that is not done. It needs a model that can see images, so it doesn't apply with the local model.
- **Bar count check and the system-by-system fall back:** Claude also counts the bars on the page. If the first reading finds a different number (and the page has one staff per system), the page is read again one system at a time (`meetthemusic/systems.py`): homr finds the staves, the page is cut into one crop per staff with white space around it and numbered 1..N from the top, homr reads each crop alone, and the readings are put back together in number order into one part. Before the result is shown the order is checked: every number used once, each reading came from the crop that carries its number (homr's own log names the file it processed), the crops run top to bottom, and the bars run on without a gap. A crop with no bar that fills the time signature Claude read (such as a title's ruled lines) is left out and listed. It costs one extra homr run to find the staves plus one per system (about 15 seconds on a 32-bar page), so it runs only when the count is wrong, and the result is kept only if it is closer to Claude's count. When Claude says the page has one staff per system, homr's grouping of staves into grand staves and its layout repair are skipped, and any pair it fused is split back into two staves.
- **Topic check fails closed:** if the checking model errors, the chat stops with that error and nothing reaches the chat model. A check that returns no verdict counts as off topic.
- **Dependencies:** `requirements.lock` pins every package (made with `pip freeze` inside the tested image); the Lambda adapter is pinned by digest. A scan (`pip-audit`) of the lock on 2026-12-21 found one issue: Pillow 13.0.0 `ImageMath` integer divide/modulo (GHSA-rr9w-vmjp-9cg9, moderate, no fixed release yet). The app doesn't use `ImageMath`.
- **Old images are deleted:** the deploy script sets an ECR rule that keeps only the newest image, so there is no previous image to roll back to; redeploy an older commit to go back.
- **Hybrid search:** the stack's `Embeddings` is `onnx`, the development model without PyTorch, so nothing is sent out and it needs no Bedrock. `EMBEDDINGS=off deploy/deploy.sh ...` goes back to keywords only.
- **Region:** this AWS account's organization policy blocks Lambda, ECR and CloudFormation outside us-east-2, so the stack is deployed in us-east-2 and calls Bedrock in us-east-1 (`BedrockRegion`; `MT_AWS_REGION` is the Bedrock region).
- **Deploy:** `deploy/deploy.sh you@example.com` builds the image, pushes it to ECR and runs the stack. It asks before creating anything, and keeps the signing secret in Parameter Store so it stays the same between deploys. Then run `python3 deploy/check_live.py <address>`: it checks on the live site that the function refuses direct visits and that nobody can fake their address. A custom domain needs an ACM certificate made in us-east-1 that covers the name and its `www`: pass `DOMAIN_NAME` (without `www`) and `CERTIFICATE_ARN` once, and later deploys keep them. Then point both names at the CloudFront domain the script prints (an ALIAS record for the name itself, a CNAME for `www`). `www` is sent on to the name without it.
- **Long readings:** CloudFront gives up after 60 seconds of silence, not 60 seconds in all. The page asks for the reading with `stream=true`, and the app sends a line of JSON every 2 seconds until the result is ready (`meetthemusic/progress.py`), so the connection stays open. A reading that isn't done in 3 minutes is stopped, and the person is asked for a better picture (`LONGEST_READING_S` in `main.py`). The page tells the person at 30 seconds if the reading will be a long one, and at 45 seconds, if parts are being read again, offers **Take a better picture**, which stops it. Not yet tried on AWS: Lambda may finish a stopped reading out of sight, because it isn't told that the browser has gone.
- **Titan instead (optional, `EMBEDDINGS=bedrock`):** run `python scripts/build_embeddings.py --titan` once (needs Bedrock access) and commit `kb/omt2.titan.vectors.*` before building the image. Without them it searches by keyword only and logs `embeddings_missing`.
- **Soggy Notes pop-up:** the guard spots a request to hear an interval or mode and the server sends the chat an `ear` event with a checked address. The Soggy Notes ignores pages that aren't on its `VITE_ALLOWED_PARENT_ORIGINS` list (default: meetthemusic.live and tomarbaugh.com), so add the production address there. `http://localhost:8001` is not on that list, so without that setting the pop-up opens but does not start playing by itself. The page loads out of sight when the reply offers it, because Safari and DuckDuckGo allow sound only straight after a click: the click on **Open Soggy Notes** then starts it at once.
