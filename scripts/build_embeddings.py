"""Make the passage vectors that hybrid search uses.

    python scripts/build_embeddings.py          # development: local model, nothing is sent anywhere
    python scripts/build_embeddings.py --titan  # production: Amazon Titan Text Embeddings V2 on Bedrock (needs AWS access)

Writes kb/omt2.vectors.* (local) or kb/omt2.titan.vectors.* (Titan). Run it again whenever a file in kb/
changes (the app ignores vectors that don't match the passages). Titan costs a few cents for the whole book.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meetthemusic.config import get_settings  # noqa: E402
from meetthemusic.embeddings import LocalEmbedder, TitanEmbedder, passage_text, save_vectors  # noqa: E402
from meetthemusic.library import KB_FILES, VECTOR_BASE  # noqa: E402


def main() -> None:
    rows = [json.loads(line) for file in KB_FILES for line in file.open(encoding="utf-8")]
    if "--titan" in sys.argv:
        s = get_settings()
        embedder = TitanEmbedder(s.titan_embed_model, s.aws_region)
    else:
        embedder = LocalEmbedder()
    vectors = embedder.embed_passages([passage_text(r["page"], r.get("section", ""), r["text"]) for r in rows])
    save_vectors(VECTOR_BASE, [r["id"] for r in rows], vectors, embedder.name, getattr(embedder, "vector_tag", ""))
    print(f"{len(rows)} passages -> {vectors.shape} with {embedder.name}")


if __name__ == "__main__":
    main()
