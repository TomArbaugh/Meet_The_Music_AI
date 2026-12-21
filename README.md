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

Without Claude, reading, analysis and playback all work, but chord symbols and chat are off.

## Turn on Claude

Copy `.env.example` to `.env`, then choose one:

- **Anthropic API (easiest for local development):** sign in with `ant auth login` (Anthropic's CLI, using a Claude Console account, which is separate from claude.ai), or set `ANTHROPIC_API_KEY`. Then set `MT_LLM_PROVIDER=anthropic`.
- **Amazon Bedrock (for deployment):** configure AWS credentials (`aws configure`, or an IAM role in AWS). Enable the Claude models in the Bedrock console. Then set `MT_LLM_PROVIDER=bedrock` and `MT_AWS_REGION`.

Restart the server after you change `.env`.

## Playback

- **Bar controls:** play the whole piece, or bars *n*–*k*, from the now-playing bar at the bottom of the page.
- **Typed commands:** in chat, type `play measure 5`, `play bars 9-12`, `play the 3rd bar` or `play from bar 8 to the end`. These play instantly and don't use Claude.
- **Ask Claude:** other requests ("let me hear the bridge") go to Claude, which can start playback with its `play_measures` tool.

The playback voice is a small electric-piano synth. It plays what the app *read*, so hearing it is also a quick way to catch misread notes.

## Theory library

Chat can look up explanations in a built-in library of [Open Music Theory, 2nd edition](https://human.libretexts.org/Bookshelves/Music/Music_Theory/Open_Music_Theory_2e_(Gotham_et_al.)) (CC BY-SA 4.0): 1,145 passages from 125 pages in `kb/omt2.jsonl`, covering parts 1-11 including the Jazz part (chord symbols, ii–V–I, substitutions, chord-scale theory, voicings, swing, blues). The Anthology, Workbook and Ear Training appendix are left out. Credits, license terms and the exact version are in [kb/SOURCES.md](kb/SOURCES.md).

- A question like "what's a borrowed chord?" finds the best passages (keyword ranking in `meetthemusic/library.py`), gives them to the model, and shows "Read more in Open Music Theory" links under the reply.
- Search is hybrid: keyword ranking (BM25) using the standard Snowball English stopword list (`kb/stopwords_snowball_en.txt`), plus meaning-based ranking, merged by reciprocal rank fusion. The meaning part is **development only**: set `MT_EMBEDDINGS=local` and install `sentence-transformers` (PyTorch, about 1 GB; not in requirements.txt). It uses a cached local model (BAAI/bge-base-en-v1.5), and the passage vectors are `kb/omt2.vectors.npy`. Without it, search is keyword-only. Rebuild the vectors with `python scripts/build_embeddings.py` when a file in `kb/` changes. Production would swap in a hosted embedding model (for example Amazon Titan) behind the same small interface in `meetthemusic/embeddings.py`.
- Reworded search: the on-topic check (which already runs on every message) also returns whether the question needs a theory lookup and a short search phrase in textbook words (for example "modal mixture borrowed chord"), using the last two turns to resolve follow-ups like "why?". That phrase is what gets searched, so nothing extra is billed. If the model gives no phrase (check off or unavailable), the question itself is searched.
- Bars: when a question names bars ("bar 3", "bars 5-8", "m. 4", "the last bar"), `meetthemusic/bars.py` counts them against the piece and gives the model exactly what is in them (notes, chords), or says the bar isn't in this reading. The bar phrase is also left out of the theory search.
- No examples: the chat prompt tells the model not to give, quote or point to the book's examples; examples come from the analysis of the piece or the model's own knowledge.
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
| `meetthemusic/signing.py` | HMAC-signs analyses so the browser can't alter the "facts" sent back to chat |
| `web/` | Static front end: IndexedDB storage, score view (OpenSheetMusicDisplay), synth, chat |

Logs are one JSON object per line, each with a `request_id` that also appears in error messages shown to the user.
# Meet_The_Music_AI

## Production (AWS)

`MT_ENV=production` switches the app to its production rules (see `.env.example`): Bedrock only (Amazon Nova Lite for chat, the topic check and chord reading; Titan Text Embeddings V2 for meaning search), a fixed `MT_SIGNING_SECRET`, security headers, no `/docs`, and the caller's address taken from the proxy's `x-forwarded-for`. Development (the default) is unchanged.

- **Image:** `docker build --platform linux/arm64 -t meetthemusic .` (about 1.75 GB; it bakes in the homr and OCR models, because Lambda's disk is read-only). It runs the normal FastAPI app under the AWS Lambda Web Adapter, which streams chat replies.
- **Stack:** `deploy/template.yaml`: one Lambda (6 GB, arm64) behind a CloudFront distribution (HTTPS, nothing cached), a log group, a Bedrock-only IAM policy, a monthly budget alert and an error alarm. CloudFront adds a secret header (`x-origin-secret`) and the app refuses every request without it, so the raw Lambda address can't be used to skip CloudFront; CloudFront's viewer-address header is what the per-visitor rate limit uses.
- **Model for now: Claude Haiku through the Claude API** (`MT_LLM_PROVIDER=anthropic`, the stack's default `LlmProvider`), because this AWS account's Bedrock limits are zero. Switch to Bedrock Nova Lite later with `LLM_PROVIDER=converse EMBEDDINGS=bedrock deploy/deploy.sh ...` once those limits are raised.
- **Monthly spending cap ($9):** `meetthemusic/budget.py` turns each call's tokens into dollars (prices in the settings, Haiku 5.5) and keeps the month's total in a DynamoDB table (a JSON file in development). Within $0.25 of the cap the app refuses new questions with a clear message until the 1st; photo reading, playback and the library keep working. Production refuses to start with the paid API and no cap. Also set a spend limit on the workspace in the Anthropic Console: that is the hard stop, this is the app's own guard.
- **API key:** `deploy/deploy.sh` asks for it with hidden typing (or reads `ANTHROPIC_API_KEY` from your shell) and passes it as a hidden stack parameter, which ends up in the function's environment settings. Use a key made for this app in its own workspace.
- **Old images are deleted:** the deploy script sets an ECR rule that keeps only the newest image, so there is no previous image to roll back to; redeploy an older commit to go back.
- **Keyword search only for now:** Titan meaning search needs Bedrock, so the stack's `Embeddings` is `off` until then.
- **Region:** this AWS account's organization policy blocks Lambda, ECR and CloudFormation outside us-east-2, so the stack is deployed in us-east-2 and calls Bedrock in us-east-1 (`BedrockRegion`; `MT_AWS_REGION` is the Bedrock region).
- **Deploy:** `deploy/deploy.sh you@example.com` builds the image, pushes it to ECR and runs the stack. It asks before creating anything, and keeps its two secrets in `deploy/.secrets` (git-ignored) so they stay the same between deploys. A custom domain needs an ACM certificate made in us-east-1: pass `DOMAIN_NAME` and `CERTIFICATE_ARN`, then point a CNAME at the CloudFront domain the script prints.
- **Known limit:** CloudFront waits at most 60 seconds for the app to start answering. Reading a photo takes 20-40 seconds on a 6 GB Lambda, so a slow or cold start could time out; the fix is a higher CloudFront quota or uploading the photo some other way.
- **Meaning search in production:** run `python scripts/build_embeddings.py --titan` once (needs Bedrock access) and commit `kb/omt2.titan.vectors.*` before building the image. Until then production searches by keyword only and logs `embeddings_missing`.
- **Soggy Notes pop-up:** the guard spots a request to hear an interval or mode and the server sends the chat an `ear` event with a checked address. The Soggy Notes ignores pages that aren't on its `VITE_ALLOWED_PARENT_ORIGINS` list (default: meetthemusic.live and tomarbaugh.com), so add the production address there. `http://localhost:8001` is not on that list, so locally the pop-up opens but does not start playing by itself.
