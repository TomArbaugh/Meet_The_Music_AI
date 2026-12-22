# Meet the Music: Planning Doc

A RAG app: the user photographs sheet music, the app reads it into structured data, checks it against a music theory source of truth, and talks about it with the user.

*Drafted 2026-12-19. Prices are list prices found that day. Check them in the [AWS Pricing Calculator](https://calculator.aws/) before you commit.*

---

## 1. Recommended architecture (cheap now, scales later)

```
Browser (static site on S3 + CloudFront)
  │  stores the photo + parsed MusicXML locally (IndexedDB): no server-side image storage
  │
  ▼
API Gateway (HTTP API) ──► Lambda (container image, Python, ARM)
                              ├─ 1. Validate input (type, size, dimensions, rate limit)
                              ├─ 2. OMR: photo → MusicXML   (homr / oemer)
                              ├─ 3. Analyze: MusicXML → facts (music21: key, chords, roman numerals, errors)
                              ├─ 4. Retrieve: theory passages from the vector index
                              ├─ 5. Guardrails: input check → Bedrock (Claude) → output check
                              └─ 6. Structured JSON logs → CloudWatch
```

**Why Lambda rather than ECS or EC2 to start:** it scales to zero. With almost no users you pay close to nothing, and the free tier (400,000 GB-seconds a month) covers thousands of OMR runs. ECS Fargate and EC2 bill 24/7 even when idle (see §3). Build the backend as **one container image**, so it can move to ECS Fargate unchanged when traffic justifies it.

**"Store it in the client":** the photo and its parsed MusicXML live in the browser. The server is stateless: it receives the image, returns MusicXML plus the analysis, and keeps nothing. That's cheaper, simpler and more private. Server-side history can come later (S3 + DynamoDB) if you add accounts.

---

## 2. Sourcing: what to use for each component

### 2.1 Computer vision for sheet music (OMR)

| Option | Language | License | Strengths | Weaknesses |
|---|---|---|---|---|
| **[homr](https://github.com/liebharc/homr)** ✅ *recommended* | Python | AGPL-3.0 | Built for **camera photos** (your use case), outputs MusicXML, pip-installable | Pitch and rhythm only: no dynamics or articulations yet |
| [oemer](https://pypi.org/project/oemer/) | Python | MIT | End-to-end, ONNX runtime, permissive license | Older; weaker on skewed phone photos |
| [Audiveris](https://github.com/Audiveris/audiveris) | Java | AGPL-3.0 | Most mature and complete (v5.11, Jul 2026) | Best with clean scans, not photos; needs a JVM (bigger, slower cold starts) |
| Claude vision (Bedrock) | — | — | No extra infra; good at reading short excerpts | Not a precise transcriber for long or dense scores; costs tokens per image |

**Plan:** homr as the main reader. Claude vision as an optional **cross-check** ("does this transcription look right for this image?") and as a fallback when homr's confidence is low. Get Audiveris only from GitHub or Flathub: its README warns that audiveris.com and audiveris.net are unrelated scam sites.

> ⚠️ **License note:** homr and Audiveris are AGPL. That's fine for a personal project. If you ever run it as a commercial service, AGPL requires you to publish your source code. oemer (MIT) is the escape hatch.

### 2.2 Music theory "source of truth"

Use two layers. The deterministic layer is the actual source of truth; the RAG layer explains it.

1. **Deterministic engine: [music21](https://web.mit.edu/music21/)** (MIT, BSD license). It parses MusicXML and computes facts: key estimate, chord identities, Roman numeral analysis, intervals, meter and voice-leading checks (parallel fifths and so on). Claude receives these as **facts to explain, not things to guess**. This is the main defence against hallucinated theory.
2. **Knowledge base for retrieval:** curated text the model cites:
   - [Open Music Theory](https://viva.pressbooks.pub/openmusictheory/) (CC BY-SA, a free college-level textbook): the main corpus
   - Your own glossary and rules file (YAML or JSON) for definitions you want stated exactly
   - Optional: public-domain treatises (e.g. Fux, *Gradus ad Parnassum*) for counterpoint
   - Keep the attribution and license file for each source in `/kb/sources.md`

**Embeddings:** Amazon Titan Text Embeddings V2 on Bedrock (about $0.02 per 1M tokens; indexing a whole textbook costs a few cents, once).
**Vector store (cheapest first):**
- **v1:** a LanceDB or FAISS index file built offline and baked into the container image. $0, no service to run. Fine for a corpus that changes rarely.
- **Scale:** Amazon S3 Vectors (pay per query and GB, still pennies), or OpenSearch Serverless / RDS pgvector when you need frequent updates (these cost $$ a month, so wait).

### 2.3 LLM: Claude on Amazon Bedrock

Call it through the Anthropic SDK's Bedrock client (`AnthropicBedrockMantle`), using the **global** inference profile (regional endpoints cost about 10% more).

| Model | Input / Output per 1M tokens | Est. cost per chat turn* | ~300 turns/month |
|---|---|---|---|
| Claude Opus 5.5 (most capable, default) | $4 / $20 | ~$0.036 | ~$11 |
| Claude Sonnet 5.5 | $2 / $10 | ~$0.018 | ~$5 |
| Claude Haiku 5.5 | $0.10 / $0.50 | ~$0.001 | ~$0.30 |

\*Assumes ~6k input tokens (system prompt + music21 analysis + retrieved passages + history) and ~600 output tokens. Prompt caching the system prompt and knowledge-base context cuts input costs a lot on multi-turn chats. Bedrock's own page didn't show the 5.5 rates when checked (2026-12-19); the figures are Anthropic's list prices, which third-party Bedrock guides match. Bedrock also cut Sonnet 5.5 cache reads by 50% from October 7, 2026.

**Choosing a model is your call.** All three can handle this. A common pattern is Haiku 5.5 as the cheap on-topic classifier (guardrail) with Opus or Sonnet for the conversation itself.

### 2.4 Guardrails (keeping the conversation on track)

Layered, cheapest first:
1. **System prompt scope:** "You discuss the uploaded music and music theory only. Ground claims in the provided analysis and cited passages; say so when unsure."
2. **On-topic classifier:** a tiny Haiku 5.5 call (or Bedrock Guardrails *denied topics*) on each user message. Off-topic messages get a polite redirect and never reach the main model.
3. **Amazon Bedrock Guardrails:** content filters, prompt-attack (jailbreak) detection, PII masking, and *contextual grounding checks* that flag answers not supported by the retrieved sources. $0.10–0.15 per 1,000 text units (1,000 characters each); well under $1 a month at personal volume.
4. **Grounding rule in code:** facts about the piece (key, chords, notes) come **only** from music21 output, never from the model's guess.
5. **Cost guards:** `max_tokens` caps, a conversation length cap, per-IP rate limiting (API Gateway throttling), and an **AWS Budgets alarm** (e.g. alert at $10/month).

### 2.5 Input validation

- **Images:** check magic bytes (not just the extension); allow JPEG, PNG, HEIC and WebP; max 10 MB; min 800 px on the short side, max 6000 px; strip EXIF (location privacy); re-encode with Pillow (this neutralizes malformed files); reject decompression bombs (`Image.MAX_IMAGE_PIXELS`).
- **Chat text:** Pydantic models on every request; length cap (e.g. 2,000 chars); strip control characters; reject unknown fields.
- **MusicXML coming back from the client** (when they resend it on later turns): size cap, a safe XML parser (`defusedxml`, which blocks XXE attacks), and schema-level sanity checks before music21 touches it.
- **Client side:** mirror the same checks in the browser for fast feedback. The server checks stay authoritative.

### 2.6 Error handling

- One error envelope for every response: `{ "error": { "code": "OMR_LOW_CONFIDENCE", "message": "...", "request_id": "..." } }`
- Typed error codes: `INVALID_IMAGE`, `IMAGE_TOO_LARGE`, `OMR_FAILED`, `OMR_LOW_CONFIDENCE`, `ANALYSIS_FAILED`, `OFF_TOPIC`, `GUARDRAIL_BLOCKED`, `MODEL_THROTTLED`, `MODEL_REFUSAL`, `INTERNAL`.
- **Graceful degradation:** if OMR fails, offer "retake the photo" tips (lighting, flatness, crop) or fall back to Claude vision. If retrieval fails, answer from the music21 analysis alone and say so.
- **Bedrock errors:** catch the SDK's typed exceptions most-specific-first (throttling → retry with backoff, which the SDK does by default; validation → a 400 to the user; refusal stop reason → a friendly message).
- Timeouts on each stage (OMR ≤ 60 s, LLM streaming) and a Lambda dead-letter queue for crashes.

### 2.7 Logs of everything

- **Structured JSON logs** (AWS Lambda Powertools for Python) with a `request_id` threaded through every stage: validation result, OMR duration and confidence, music21 summary, retrieved document IDs, guardrail verdicts, model ID, token usage, cost estimate, latency and errors.
- **CloudWatch Logs:** 5 GB a month of ingestion free, then about $0.50/GB. Set **retention to 30–90 days** so storage doesn't grow forever.
- **Bedrock model invocation logging** (turn it on in the console) records full prompts and responses to S3 or CloudWatch.
- **X-Ray / OpenTelemetry tracing** for per-stage timing (free tier covers personal use).
- **CloudWatch dashboard and alarms:** error rate, p95 latency, daily token spend.
- **Privacy:** don't log raw images. Log hashes and dimensions instead. Redact PII from chat text before logging (Bedrock Guardrails can mask it).

---

## 3. Pricing summary

Prices checked 2026-12-19, US East (N. Virginia). ✅ = read on AWS's own pricing page; ☑️ = AWS's worked examples or blog rather than its rate table; ⚠️ = third-party sources only.

### Unit prices

| Service | Price | Free tier | Source |
|---|---|---|---|
| Claude Opus 5.5 on Bedrock (global) | $4 in / $20 out per 1M tokens | none | ⚠️ matches Anthropic's list price |
| Claude Sonnet 5.5 on Bedrock (global) | $2 / $10 per 1M | none | ⚠️ |
| Claude Haiku 5.5 on Bedrock (global) | $0.10 / $0.50 per 1M | none | ⚠️ |
| Bedrock regional (in-country) endpoints | about +10% | | ⚠️ |
| Bedrock Guardrails: content filters, denied topics | $0.15 per 1,000 text units (1 unit = up to 1,000 characters) | | ✅ |
| Guardrails: contextual grounding, PII filters | $0.10 per 1,000 text units | | ✅ |
| Guardrails: word filters, regex PII | free | | ✅ |
| Titan Text Embeddings V2 | $0.02 per 1M tokens | | ☑️ AWS blog |
| Lambda requests | $0.20 per 1M | 1M requests + 400k GB-s a month, always | ✅ |
| Lambda compute, Arm | ~$0.0000133 per GB-s (x86 is $0.0000167) | | ⚠️ x86 ✅ |
| API Gateway HTTP API | $1.00 per 1M requests (first 300M) | 1M a month for 12 months | ☑️ |
| CloudFront flat-rate Free plan | $0: 1M requests and 100 GB a month, with WAF, DDoS protection and DNS | | ✅ |
| S3 Vectors (RAG index) | $0.06 per GB-month, $0.20 per GB written, $2.50 per 1M queries | | ☑️ |
| ECR private storage | $0.10 per GB-month | 500 MB for 12 months | ☑️ |
| CloudWatch Logs | $0.50 per GB ingested, $0.03 per GB-month stored | 5 GB a month | ☑️ |
| Fargate Linux/Arm | ~$0.0324 per vCPU-hour, ~$0.0036 per GB-hour | | ☑️ |

### What one use costs (Claude Opus 5.5)

| Action | Tokens (approx.) | Cost |
|---|---|---|
| Analyze a photo: Claude vision reads chord symbols | ~3k in, ~3k out (effort high) | ~$0.07 |
| Topic guard (Haiku 5.5) per message | ~600 in, ~50 out | ~$0.0001 |
| One chat turn | ~6k in, ~600 out | ~$0.036 (less with prompt caching) |
| homr on Lambda (both orientations, ~6 GB × 20 s) | | ~$0.0016, free within the free tier |

### Personal scale (~100 photos and ~300 chat turns a month)

| Item | Monthly |
|---|---|
| S3 + CloudFront Free plan (front end) | $0 |
| API Gateway HTTP API | $0 (≈ $0.001 after the first year) |
| Lambda (~12k GB-s) | $0 (free tier) |
| ECR (~2.5 GB container image) | ~$0.25 |
| Claude: vision on 100 photos | ~$7 (Opus) / ~$3.50 (Sonnet) / ~$0.20 (Haiku) |
| Claude: 300 chat turns + guard | ~$11 (Opus) / ~$5.50 (Sonnet) / ~$0.30 (Haiku) |
| Bedrock Guardrails, if added on top of the Haiku guard | ~$0.50 |
| RAG: Titan embeddings + S3 Vectors | < $0.10 |
| CloudWatch Logs (well under 5 GB) | $0 |
| Domain + Route 53 (optional) | ~$1–1.50 |
| **Total** | **≈ $1–20 a month; ~$18 on Opus, ~$9 on Sonnet, ~$1 on Haiku. Almost all of it is Claude.** |

### Why not ECS or EC2 on day one (always-on costs)

| Option | Approx. monthly idle cost |
|---|---|
| Fargate Arm, 0.5 vCPU / 2 GB, 24/7 | ~$17 (+ $3.65 for a public IPv4 address) |
| + Application Load Balancer | +~$16–20 |
| EC2 t4g.small, 24/7 | ~$12 + storage |
| **Lambda** | **$0 when idle** |

### If it takes off (~10k users, ~50k photos and ~300k turns a month)

- **Claude** dominates: ~$14k a month all-Opus, ~$7k all-Sonnet, ~$400 all-Haiku, before caching. Levers: prompt caching (cache reads cost a fraction of input), Sonnet or Haiku for the chord reading if accuracy holds, and Opus only for deep questions.
- **Compute:** Lambda at ~6M GB-s is ~$80 a month. Past that, move OMR to Fargate Spot behind an SQS queue.
- **Edge:** CloudFront Pro plan ($15 a month) or pay-as-you-go. Add Cognito for accounts (free up to 10k monthly active users on its Lite tier) and DynamoDB for saved sessions.
- **Guardrails:** ~$150–250 a month at this volume if Bedrock Guardrails runs on every turn.

---

## 4. Phased plan

**Phase 0: Spikes (1 weekend).** Prove the risky parts locally before you touch AWS.
- Run homr on 10–20 of your own phone photos. Measure accuracy and runtime. Try oemer side by side.
- Load the output in music21 and print key, chords and a Roman numeral analysis.
- One Bedrock call: "Explain this analysis." Confirm model access in your AWS account and region.

> ✅ **Phase 0 done (2026-12-19). See [spike/FINDINGS.md](spike/FINDINGS.md).** homr reads clean photos well. Phase 1 adds three stages: orientation correction, chord-symbol extraction with Claude vision, and a measure-duration confidence score.

**Phase 1: Local MVP.**
- FastAPI backend: `/analyze` (image → MusicXML + analysis) and `/chat` (streaming).
- Minimal web UI: upload or camera capture, score preview (OpenSheetMusicDisplay renders MusicXML in the browser), chat panel.
- Input validation, error envelope and structured logging from day one.

> ✅ **Library replaced with the full 2nd edition (2026-12-20).** The 1st edition and the jazz-only file were deleted; `kb/omt2.jsonl` now holds parts 1-11 of Open Music Theory 2e from the LibreTexts copy (1,145 passages, 125 pages; built by `scripts/fetch_libretexts.py` + `scripts/build_library.py`). The chat prompt has a rule against giving examples taken from the passages. With the whole book, stray words in non-theory messages match more often (keyword 12/22 right page, 7/15 non-theory wrongly answered; hybrid 14/22 and 9/15, same question lists as below), so the model's lookup decision matters more. The next note describes the earlier, jazz-only step.
>
> ✅ **Jazz chapters added (2026-12-20).** The 1st edition of Open Music Theory has no jazz harmony, so the 9 sections of Part 6 "Jazz" from the 2nd edition (CC BY-SA 4.0) were added from the LibreTexts copy: 70 passages, `kb/omt2_jazz.jsonl`, built by `scripts/build_library_html.py`. Library is now 607 passages; credits in `kb/SOURCES.md`. Tritone substitution, ii–V–I, chord symbols, chord-scale theory, voicings, swing and blues now find the right page; very specific chord strings (Db7 after D-7, E-7b5 A7b9 D-7) still depend on how well the model rewrites the question.

> ✅ **Hybrid search added (2026-12-20), development only.** Keyword ranking (standard Snowball stopwords) + meaning ranking (local bge-base-en-v1.5, `MT_EMBEDDINGS=local`) merged by reciprocal rank fusion, with no hand-written rules. On 23 theory questions (12 loosely worded, 10 written afterwards, 1 mixed) it found the right page 19 times at a 0.58 similarity cutoff, against 13 for keyword alone; but it also answered 7 of 16 non-theory or this-piece questions ("play bars 2-3", "what chord is in bar 3") with loosely related passages, against 3 of 16 for keyword alone. A higher cutoff trades hits for fewer false answers (0.66: 17 right, 4 wrong). Production plan: Titan Text Embeddings V2 on Bedrock (no PyTorch) once the account's limits are lifted; decide the cutoff or a relevance check then.

> ✅ **Model-reworded search (2026-12-20).** The guard call also returns `lookup` and `search_query`; retrieval searches that phrase, or nothing when `lookup` is false. Local Qwen 2.5 7B on the same 39 questions: right page 15/23 with hybrid search (14 keyword-only), non-theory questions wrongly answered 1/16 (was 5/16 on the raw message with hybrid at 0.58). Fewer hits than the raw message (19/23) because a small model sometimes narrows the phrase too far; a stronger model should do better, so re-measure once Haiku or another Bedrock model is available.

> ✅ **Theory library v1 done (2026-12-20).** Used the original Open Music Theory edition from its public GitHub repository (the Pressbooks site blocks scripted access), not the Pressbooks edition named in §2.2. Retrieval is keyword ranking over 537 passages in `kb/omt.jsonl`, with no vector index or embeddings, so it costs nothing and works with every model. Gap: no jazz harmony. Details and license: `kb/SOURCES.md`.

> ✅ **Phase 1 done (2026-12-19).** Local app with the full pipeline (validation → orientation → homr → Claude vision → music21), chat with a topic guard and signed analyses, JSON logs, browser playback (whole piece, bar *n*, bars *n*–*k*, from controls or chat), and the jam-band look; image-only uploads. 72 tests. Claude itself is wired in but not yet exercised against a real account: no credentials on this machine.

**Phase 2: RAG + guardrails.**
- Ingest Open Music Theory into the vector index (chunk, embed with Titan V2, store in LanceDB).
- Retrieval with citations in answers; on-topic classifier; Bedrock Guardrails configured.
- A small eval set: 20 images with known answers and 30 questions (on-topic, off-topic, jailbreak attempts).

**Phase 3: Deploy to AWS.**
- Infrastructure as code (AWS CDK in Python, or Terraform).
- Lambda container (ARM) + API Gateway + S3/CloudFront + CloudWatch + Budgets alarm.
- Turn on Bedrock invocation logging; set log retention.

**Phase 4: Polish and scale-readiness.**
- Claude-vision cross-check for low-confidence OMR; user corrections to notes in the UI.
- Accounts and saved history (Cognito + DynamoDB) if wanted.
- An SQS + Fargate path for OMR, behind a feature flag.

---

## 5. Open decisions

1. **Language:** Python is recommended (homr, oemer and music21 are all Python). A TypeScript frontend works either way.
2. **Chat model:** Opus 5.5 (best explanations), Sonnet 5.5 (balanced), or Haiku 5.5 (cheapest). This is your call; cost per turn is in §2.3.
3. **AGPL OK?** If you might ever go commercial and closed-source, plan around oemer (MIT) instead of homr or Audiveris.
4. **AWS region:** pick one where Claude 5.5 models are on Bedrock (us-east-1 or us-west-2 are safe bets) and use the global inference profile.
5. **Accounts in v1?** Recommended: no. Ship anonymous with rate limits, and add Cognito later.

## 6. Checklist for the first deploy

Before:
- [ ] `ant auth login` (own terminal), then switch the dev app to Haiku and test it.
- [ ] Put a $9 spend limit on the workspace in the Anthropic Console (the hard stop; the app's own $9 cap is a guard).
- [ ] Make a Claude API key for this app in its own workspace; `deploy/deploy.sh` asks for it with hidden typing.
- [ ] Add the production address to Soggy Notes' `VITE_ALLOWED_PARENT_ORIGINS`.

After:
- [ ] **Audit finding 8: check that a visitor can't fake their address.** The per-visitor limits and the rate limit use the
      `CloudFront-Viewer-Address` header. Send a request to the site with your own `CloudFront-Viewer-Address: 1.2.3.4:1`
      header and look in the logs (`http_request`, field `client`) to see that it is the real address, not the fake one.
      If it is the fake one, switch the app to the standard `X-Forwarded-For` header (last entry) instead.
- [ ] Confirm photos over about 5 MB are shrunk by the browser or refused cleanly (Lambda refuses bodies over 6 MB).
- [ ] Try the limits with a throwaway browser: 30 songs, then the message; $0.50 of chat, then the message.
- [ ] Check the Anthropic Console shows the same spend the app's own count says.

## 7. Later: replace the shared origin secret with CloudFront signing (OAC)

Why: today CloudFront sends a shared secret (`x-origin-secret`) that must sit in plain text in the distribution settings. Anyone
with CloudFront read access can see it, and with it could call the function directly and fake visitor addresses. With Origin
Access Control (OAC) CloudFront signs each request with AWS IAM instead, so there is no shared value to leak.

Do this once the app has real traffic or after the first deploy is stable. Checked in AWS's docs on 2026-12-22.

- [ ] Template: set the function URL `AuthType` to `AWS_IAM` (not `NONE`); remove `UrlInvoke` (the public-principal permission).
- [ ] Template: add `AWS::CloudFront::OriginAccessControl` (`OriginAccessControlOriginType: lambda`, `SigningBehavior: always`, `SigningProtocol: sigv4`) and attach it to the origin.
- [ ] Template: add two `AWS::Lambda::Permission` resources for principal `cloudfront.amazonaws.com`, scoped by `SourceArn` to this distribution: `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction`. (Circular reference to sort out: the distribution needs the function URL, the permission needs the distribution's ARN. Permissions go in after the distribution.)
- [ ] **Big catch:** for POST and PUT, CloudFront requires the browser to send `x-amz-content-sha256` (the SHA-256 of the request body). Lambda doesn't accept unsigned payloads. So `web/app.js` must hash every upload and chat body (`crypto.subtle`; the hash for photos is already computed for dedupe, but the shrunk file must be hashed, not the original) and send the header. Streaming responses should still work; test it.
- [ ] Remove `MT_ORIGIN_SECRET`, the `OriginSecret` stack parameter, the `origin-secret` parameter in `deploy.sh` and the secret check in `main.py` (or keep it as a second layer).
- [ ] Verify: a direct request to the function URL (no signing) is refused with 403; the site works through CloudFront for GET, upload and streamed chat; the audit-8 address check (section 6) still passes.
- [ ] Keep the origin-secret setup as the fallback if hashing request bodies turns out to be a problem.

## 8. Score viewer served by us (done 2026-12-22)

OpenSheetMusicDisplay 3.0.0 (BSD-3-Clause) is in `web/vendor/`, from npm's tarball (hash checked against the registry). The page
loads it from our own address; the security policy no longer allows scripts from any other site. CloudFront has a `/vendor/*`
rule that caches and compresses it. To update: download the new version, check its hash, change the file name (it carries the
version), update `index.html` and the pinned hash in `tests/test_hardening.py`.
- [ ] After the first deploy, check in the logs that `/vendor/` requests reach the function about once per edge location, not once per visit.

## 9. Notes from 2026-12-22

- **Soggy Notes pop-up in development:** its dev server (Vite) sends `/api` calls to a Java backend on port 8080 (`ScaleServer`). When that isn't running, Vite answers 500 and the scales and harmonies don't load. Start the backend from the Soggy Notes project (see its Readme) before testing the pop-up locally. In production it needs its own deployment (`VITE_API_URL`).
- **The photos in `music for app/` are not public domain** (modern editions: *Here's That Rainy Day* 1953 and *High Society* in a fake-book edition, a bass-tab page, a double-bass method with Japanese text, *Red Sails in the Sunset* 1935). Even where the tune is old (Verdi, Simandl), the printed edition adds fingerings, bowings and translations. Don't ship them.
- [ ] Idea, needs the owner's OK to download: add real page *photos or scans* as stock from clearly public-domain scans (Wikimedia Commons, IMSLP), so the photo reader can be demoed too.

## Sources

- [AWS Fargate pricing](https://aws.amazon.com/fargate/pricing/) · [Fargate hidden costs (cloudburn)](https://cloudburn.io/blog/aws-fargate-pricing)
- [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) · [Sonnet 5.5 on Bedrock (aggregator)](https://futureagi.com/models/bedrock/anthropic-claude-sonnet-5-5/) · [Haiku 5.5 on Bedrock (aggregator)](https://futureagi.com/models/bedrock/anthropic-claude-haiku-5-5/)
- [homr](https://github.com/liebharc/homr) · [oemer](https://pypi.org/project/oemer/0.1.6) · [Audiveris](https://github.com/Audiveris/audiveris) · [Audiveris (Wikipedia)](https://en.wikipedia.org/wiki/Audiveris)
