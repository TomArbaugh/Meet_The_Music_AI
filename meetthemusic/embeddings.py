"""Meaning-based search support: turn text into vectors, and load the precomputed passage vectors.

The passage vectors are made ahead of time (scripts/build_embeddings.py) and stored beside the
library in kb/. Only the *question* is embedded while the app runs. The model that does it sits
behind a tiny interface (name, embed_query, embed_passages), so the local development model
here can later be swapped for a hosted one such as Amazon Titan without touching the search code.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol

import numpy as np

from .logging_setup import log_event

LOCAL_MODEL = "BAAI/bge-base-en-v1.5"
ONNX_DIR = Path(__file__).resolve().parent.parent / "models" / "bge"  # scripts/fetch_search_model.py
# bge models work best when a *question* is marked as one (passages are embedded as-is).
LOCAL_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder(Protocol):
    name: str

    def embed_query(self, text: str) -> np.ndarray: ...

    def embed_passages(self, texts: list[str]) -> np.ndarray: ...


def passage_text(page: str, section: str, text: str) -> str:
    """What gets embedded for a passage: the title and section say what it is about."""
    return f"{page}. {section}. {text}" if section else f"{page}. {text}"


class LocalEmbedder:
    """sentence-transformers on this computer, from the model cache only (no download, nothing sent out).

    For development and testing. It needs PyTorch (about 1 GB), so it is not in requirements.txt.
    """

    name = LOCAL_MODEL

    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        return importlib.util.find_spec("sentence_transformers") is not None

    def warm(self) -> None:
        with self._lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer  # heavy import: only when used

                self._model = SentenceTransformer(LOCAL_MODEL, device="cpu", local_files_only=True)

    def embed_query(self, text: str) -> np.ndarray:
        self.warm()
        return np.asarray(self._model.encode([LOCAL_QUERY_PREFIX + text], normalize_embeddings=True)[0], dtype="float32")

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        self.warm()
        vectors = self._model.encode(texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False)
        return np.asarray(vectors, dtype="float32")


class OnnxEmbedder:
    """The same model as LocalEmbedder without PyTorch, run by onnxruntime, which the image has anyway (production).

    Same model, so it has the same name and uses the same passage vectors.
    """

    name = LOCAL_MODEL
    MAX_TOKENS = 512  # the most the model can read

    def __init__(self, folder: Path = ONNX_DIR) -> None:
        self.folder = folder
        self._session = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        return (importlib.util.find_spec("onnxruntime") is not None and importlib.util.find_spec("tokenizers") is not None
                and (self.folder / "model.onnx").is_file() and (self.folder / "tokenizer.json").is_file())

    def warm(self) -> None:
        with self._lock:
            if self._session is None:
                import onnxruntime
                from tokenizers import Tokenizer

                options = onnxruntime.SessionOptions()
                options.enable_cpu_mem_arena = False  # give memory back after each question: the note reader needs it
                options.intra_op_num_threads = 2
                tokenizer = Tokenizer.from_file(str(self.folder / "tokenizer.json"))
                tokenizer.no_padding()
                tokenizer.enable_truncation(self.MAX_TOKENS)
                self._tokenizer = tokenizer
                self._session = onnxruntime.InferenceSession(str(self.folder / "model.onnx"), options, providers=["CPUExecutionProvider"])

    def _embed(self, text: str) -> np.ndarray:
        self.warm()
        encoded = self._tokenizer.encode(text)
        inputs = {"input_ids": encoded.ids, "attention_mask": encoded.attention_mask, "token_type_ids": encoded.type_ids}
        hidden = self._session.run(["last_hidden_state"], {k: np.asarray([v], dtype="int64") for k, v in inputs.items()})[0]
        vector = hidden[0, 0]  # bge's meaning of a text is its first token
        return np.asarray(vector / np.linalg.norm(vector), dtype="float32")

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed(LOCAL_QUERY_PREFIX + text)

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        return np.vstack([self._embed(t) for t in texts])


class TitanEmbedder:
    """Amazon Titan Text Embeddings V2 on Bedrock (production, instead of OnnxEmbedder). One request per text; vectors are normalized,
    so a dot product is a cosine similarity, same as the local model."""

    DIMENSIONS = 1024
    vector_tag = "titan"

    def __init__(self, model_id: str, region: str) -> None:
        import boto3  # only needed here, so development without AWS never imports it
        from botocore.config import Config

        self.name = model_id
        self._client = boto3.client("bedrock-runtime", region_name=region, config=Config(retries={"max_attempts": 4, "mode": "standard"}, read_timeout=20))

    def _embed(self, text: str) -> np.ndarray:
        body = json.dumps({"inputText": text[:20000], "dimensions": self.DIMENSIONS, "normalize": True})
        response = self._client.invoke_model(modelId=self.name, body=body, contentType="application/json", accept="application/json")
        return np.asarray(json.loads(response["body"].read())["embedding"], dtype="float32")

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed(text)

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        with ThreadPoolExecutor(max_workers=8) as pool:
            return np.vstack(list(pool.map(self._embed, texts)))

    def warm(self) -> None:  # nothing to load
        return None

    @staticmethod
    def available() -> bool:
        return importlib.util.find_spec("boto3") is not None


def vector_paths(kb_path: Path, tag: str = "") -> tuple[Path, Path]:
    """Where the passage vectors live. The local development model uses kb/omt2.vectors.*; Titan uses kb/omt2.titan.vectors.*."""
    stem = f"{kb_path.stem}.{tag}" if tag else kb_path.stem
    return kb_path.with_name(stem + ".vectors.npy"), kb_path.with_name(stem + ".vectors.json")


def save_vectors(kb_path: Path, ids: list[str], vectors: np.ndarray, model: str, tag: str = "") -> None:
    npy, meta = vector_paths(kb_path, tag)
    np.save(npy, vectors.astype("float32"))
    meta.write_text(json.dumps({"model": model, "dim": int(vectors.shape[1]), "ids": ids}), encoding="utf-8")


def load_vectors(kb_path: Path, ids: list[str], model: str, tag: str = "") -> np.ndarray | None:
    """The stored vectors, or None unless they were made by `model` for exactly these passages."""
    npy, meta = vector_paths(kb_path, tag)
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
        vectors = np.load(npy)
    except (FileNotFoundError, ValueError, OSError):
        log_event("embeddings_missing", logging.WARNING, path=str(npy))
        return None
    if info.get("model") != model or info.get("ids") != ids or vectors.shape[0] != len(ids):
        log_event("embeddings_stale", logging.WARNING, stored_model=info.get("model"), wanted_model=model)
        return None
    return vectors
