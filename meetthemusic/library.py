"""The theory library: find the textbook passages that best explain what the user asked.

Hybrid search over kb/omt2.jsonl:
  * keyword ranking (BM25, written here) with a standard stopword list, and
  * meaning ranking (precomputed passage vectors vs. the question's vector), when an embedder is on.
The two rankings are merged with reciprocal rank fusion. With no embedder it is keyword-only.
A short synonym list bridges everyday words ("borrowed chord") to the textbook's terms ("modal mixture").
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from .embeddings import Embedder, LocalEmbedder, OnnxEmbedder, TitanEmbedder, load_vectors
from .logging_setup import log_event

KB_PATH = Path(__file__).resolve().parent.parent / "kb" / "omt2.jsonl"
# Open Music Theory, 2nd edition (all of parts 1-11), from the LibreTexts copy.
KB_FILES = [KB_PATH]
VECTOR_BASE = KB_PATH  # vectors are kb/omt2.vectors.npy and .json
ATTRIBUTION = "Open Music Theory, 2nd edition (CC BY-SA 4.0), https://human.libretexts.org/Bookshelves/Music/Music_Theory/Open_Music_Theory_2e_(Gotham_et_al.)"

STOPWORDS_PATH = KB_PATH.parent / "stopwords_snowball_en.txt"


def _load_stopwords(path: Path = STOPWORDS_PATH) -> frozenset[str]:
    """The standard Snowball English list; contractions are split the way the tokenizer splits them."""
    words: set[str] = set()
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = line.split("|")[0].strip().lower()
            words.update(part for part in entry.split("'") if part)
    except FileNotFoundError:
        log_event("stopwords_missing", logging.WARNING, path=str(path))
    return frozenset(words)


_STOP = _load_stopwords()

RRF_K = 60  # reciprocal rank fusion constant (the usual default)

# Query word (after stemming) -> extra textbook words to search for as well.
_SYNONYMS = {
    "borrow": ["mixture", "modal", "parallel"],
    "secondary": ["applied"],
    "251": ["predominant", "dominant", "tonic"],
    "turnaround": ["blues", "progression"],
    "modulate": ["modulation"],
    "resolve": ["resolution", "tendency"],
    "resolution": ["tendency"],
    "relative": ["minor", "major", "key"],
    "plagal": ["subdominant", "cadence"],
    "picardy": ["mixture", "minor"],
    "sus": ["suspension"],
    "inversion": ["bass", "figured"],
    "scale": ["scales", "degree"],
    "signature": ["key", "sharps", "flats"],
    "tempo": ["meter"],
    "rhythm": ["meter", "rhythmic"],
}


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


# Everyday phrase -> the textbook's term, applied before the words are split.
_PHRASES = [
    (r"secondary (dominant|leading[- ]tone|function|chord)s?", "applied chord"),
    (r"borrowed (chord|harmony)s?|borrowing", "modal mixture"),
    (r"(12|twelve)[- ]?bar", "blues progression"),
    (r"relative (minor|major)", "relative key"),
    (r"(change|changing|switch|switching|move|moving|go|going)\s+(to\s+)?(a\s+)?(new\s+|different\s+)?keys?|key\s+changes?", "modulation"),
    (r"deceptive (cadence|resolution)", "deceptive cadence"),
    (r"half[- ]cadence", "half cadence"),
]


def tokenize(text: str) -> list[str]:
    text = text.lower().replace("♭", "b").replace("♯", "#")
    for pattern, replacement in _PHRASES:
        text = re.sub(pattern, replacement, text)
    words = re.findall(r"[a-z0-9]+", text)
    return [stem(w) for w in words if w not in _STOP and len(w) > 1 and not w.isdigit()]


@dataclass(frozen=True)
class Passage:
    id: str
    page: str
    section: str
    url: str
    text: str


class Library:
    K1, B = 1.4, 0.75

    SEMANTIC_MIN = 0.58   # a meaning-only match must be at least this similar to the question
    SEMANTIC_POOL = 5     # ...and be among the 5 closest passages
    MODEL_WAIT_S = 2.0    # how long a question waits for the model while it is still loading; after that, that question uses keywords only

    def __init__(self, passages: Iterable[Passage], vectors: np.ndarray | None = None, embedder: Embedder | None = None):
        self.passages = list(passages)
        self.vectors = vectors if embedder is not None else None
        self.embedder = embedder if vectors is not None else None
        self._loading: threading.Thread | None = None  # loads the model (load)
        self._tf: list[Counter] = []
        self._len: list[int] = []
        df: Counter = Counter()
        for p in self.passages:
            # The page title and section heading count extra: they say what a passage is about.
            tokens = tokenize(p.page) * 3 + tokenize(p.section) * 3 + tokenize(p.text)
            tf = Counter(tokens)
            self._tf.append(tf)
            self._len.append(len(tokens))
            df.update(tf.keys())
        n = len(self.passages) or 1
        self._idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self._avg = (sum(self._len) / len(self._len)) if self._len else 1

    @classmethod
    def load(cls, path: Path | None = None, embeddings: str = "off", aws_region: str = "us-east-1",
             titan_model: str = "amazon.titan-embed-text-v2:0") -> "Library":
        """Load every file in KB_FILES (or just `path`). `embeddings` is "off" (keyword only), "local"
        (a model on this computer), "onnx" (the same model without PyTorch) or "bedrock" (Titan); each adds meaning search if the vectors are there."""
        passages = []
        for file in [path] if path else KB_FILES:
            try:
                with file.open(encoding="utf-8") as f:
                    for line in f:
                        d = json.loads(line)
                        passages.append(Passage(d["id"], d["page"], d.get("section", ""), d["url"], d["text"]))
            except FileNotFoundError:
                log_event("library_missing", logging.WARNING, path=str(file))
        if embeddings not in ("local", "onnx", "bedrock") or not passages:
            return cls(passages)
        embedder: Embedder = LocalEmbedder() if embeddings == "local" else OnnxEmbedder() if embeddings == "onnx" else TitanEmbedder(titan_model, aws_region)
        if not embedder.available():
            log_event("embeddings_unavailable", logging.WARNING, reason=f"{embeddings} embeddings need a package or model file that is not there")
            return cls(passages)
        vectors = load_vectors(path or VECTOR_BASE, [p.id for p in passages], embedder.name, getattr(embedder, "vector_tag", ""))
        lib = cls(passages, vectors, embedder)
        if lib.vectors is not None:  # load the model in the background so the first question isn't slow
            lib._loading = threading.Thread(target=embedder.warm, daemon=True, name="embedder-warmup")
            lib._loading.start()
        return lib

    def wait_for_model(self, seconds: float) -> bool:
        """Wait until the meaning-search model is loaded, for at most this long. True if nothing is loading any more."""
        if self._loading is not None:
            self._loading.join(seconds)
            if self._loading.is_alive():
                return False
        return True

    def query_terms(self, query: str) -> tuple[list[str], list[str]]:
        """(the words asked about, extra textbook words that may also help)."""
        asked = list(dict.fromkeys(tokenize(query)))
        extra = [x for t in asked for x in _SYNONYMS.get(t, []) if x not in asked]
        return asked, list(dict.fromkeys(extra))

    def _keyword(self, asked: list[str], extra: list[str], min_score: float, min_coverage: float) -> list[int]:
        """Passage numbers, best first. A passage must contain at least `min_coverage` of what was asked
        (weighted by how rare each word is; words the textbook never uses count as rare), which is what
        keeps a question about something the book doesn't cover from returning near-misses."""
        max_idf = max(self._idf.values())
        total = sum(self._idf.get(t, max_idf) for t in asked)
        scored: list[tuple[float, int]] = []
        for i, tf in enumerate(self._tf):
            score, covered = 0.0, 0.0
            for t in asked + extra:
                f = tf.get(t)
                if not f:
                    continue
                norm = f + self.K1 * (1 - self.B + self.B * self._len[i] / self._avg)
                score += self._idf.get(t, 0.0) * f * (self.K1 + 1) / norm
                if t in asked:
                    covered += self._idf.get(t, 0.0)
            if score and covered / total >= min_coverage:
                scored.append((score, i))
        scored.sort(reverse=True)
        if not scored or scored[0][0] < min_score:
            return []
        top = scored[0][0]
        return [i for score, i in scored if score >= top * 0.6]

    def _semantic(self, query: str) -> list[int]:
        """Passage numbers closest in meaning to the question, best first: the closest few above a similarity cutoff."""
        if self.vectors is None or self.embedder is None:
            return []
        if not self.wait_for_model(self.MODEL_WAIT_S):
            log_event("embedding_not_ready", logging.WARNING)
            return []
        try:
            sims = self.vectors @ self.embedder.embed_query(query)
        except Exception as exc:  # a broken embedder must never break chat: fall back to keywords
            log_event("embedding_failed", logging.WARNING, error=str(exc)[:200])
            return []
        return [int(i) for i in np.argsort(-sims)[: self.SEMANTIC_POOL] if sims[i] >= self.SEMANTIC_MIN]

    def search_with_trace(self, query: str, k: int = 3, min_score: float = 6.0, min_coverage: float = 0.6):
        """(up to k passages, {"keyword": [ids], "meaning": [ids]}): what each ranking found, for the logs."""
        asked, extra = self.query_terms(query)
        if not asked or not self.passages:
            return [], {"keyword": [], "meaning": []}
        keyword = self._keyword(asked, extra, min_score, min_coverage)
        meaning = self._semantic(query)
        trace = {"keyword": [self.passages[i].id for i in keyword], "meaning": [self.passages[i].id for i in meaning]}
        fused: dict[int, float] = {}
        for ranking in (keyword, meaning):  # reciprocal rank fusion: a passage both lists like rises to the top
            for rank, i in enumerate(ranking):
                fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        picked, pages = [], set()
        for i in sorted(fused, key=lambda i: -fused[i]):
            p = self.passages[i]
            if len(picked) >= k:
                break
            if p.page in pages and len(picked) >= 2:  # spread across pages once we have two
                continue
            pages.add(p.page)
            picked.append(p)
        return picked, trace

    def search(self, query: str, k: int = 3, min_score: float = 6.0, min_coverage: float = 0.6) -> list[Passage]:
        """Up to k passages that answer the question, or [] when the library has nothing relevant."""
        return self.search_with_trace(query, k, min_score, min_coverage)[0]


def format_library(passages: list[Passage]) -> str:
    """The block handed to the chat model. Empty when nothing relevant was found."""
    if not passages:
        return ""
    body = "\n".join(
        f'<passage page="{p.page}" section="{p.section}">\n{p.text}\n</passage>' for p in passages
    )
    return f"<library source=\"{ATTRIBUTION}\">\n{body}\n</library>"


def nothing_found(looked_for: str) -> str:
    """Said to the chat model when it has no passage, so it doesn't fill the gap from memory."""
    why = f'A search of Open Music Theory for "{looked_for}" found nothing.' if looked_for else "Open Music Theory was not searched for this message."
    return f"<library>{why} So explain no theory in this reply: answer from the analysis, or say the textbook search didn't turn up an answer.</library>"


def sources_of(passages: list[Passage]) -> list[dict[str, str]]:
    """One entry per page, for the 'from Open Music Theory' line under a reply."""
    seen: dict[str, dict[str, str]] = {}
    for p in passages:
        seen.setdefault(p.url, {"title": p.page, "url": p.url})
    return list(seen.values())
