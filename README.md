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

Chat can look up explanations in a built-in library of [Open Music Theory](https://openmusictheory.github.io/) (CC BY-SA 4.0): 537 passages from 113 pages in `kb/omt.jsonl`. Credits, license terms and the exact version are in [kb/SOURCES.md](kb/SOURCES.md).

- A question like "what's a borrowed chord?" finds the best passages (keyword ranking in `meetthemusic/library.py`), gives them to the model, and shows "Read more in Open Music Theory" links under the reply.
- Search is hybrid: keyword ranking (BM25) using the standard Snowball English stopword list (`kb/stopwords_snowball_en.txt`), plus meaning-based ranking, merged by reciprocal rank fusion. The meaning part is **development only**: set `MT_EMBEDDINGS=local` and install `sentence-transformers` (PyTorch, about 1 GB; not in requirements.txt). It uses a cached local model (BAAI/bge-base-en-v1.5), and the passage vectors are `kb/omt.vectors.npy`. Without it, search is keyword-only. Rebuild the vectors with `python scripts/build_embeddings.py` when `kb/omt.jsonl` changes. Production would swap in a hosted embedding model (for example Amazon Titan) behind the same small interface in `meetthemusic/embeddings.py`.
- Bars: when a question names bars ("bar 3", "bars 5-8", "m. 4", "the last bar"), `meetthemusic/bars.py` counts them against the piece and gives the model exactly what is in them (notes, chords), or says the bar isn't in this reading. The bar phrase is also left out of the theory search.
- Known weakness: questions that aren't about theory ("play bars 2-3", "what chord is in bar 3") can still pull in a loosely related passage, because the search has no hand-written rules for them. `tests/retrieval_cases.py` holds the test questions.
- To rebuild the library from a fresh copy of the book's Markdown files: `.venv/bin/python -I scripts/build_library.py <folder> kb/omt.jsonl`.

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
