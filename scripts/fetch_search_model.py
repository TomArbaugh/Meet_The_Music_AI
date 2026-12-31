"""Run while the container image is built: fetch the model that finds textbook passages by meaning (meetthemusic/embeddings.py).

    python scripts/fetch_search_model.py [folder, default models/bge]

It is the model development uses, as its makers publish it for onnxruntime. The version and the checksums are fixed, so it can't change under us.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

BASE = "https://huggingface.co/BAAI/bge-base-en-v1.5/resolve/a5beb1e3e68b9ab74eb54cfd186867f64f240e1a/"
FILES = {
    "onnx/model.onnx": "9bc579acdba21c253c62a9bf866891355a63ffa3442b52c8a37d75b2ccb91848",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "models/bge")
    folder.mkdir(parents=True, exist_ok=True)
    for path, wanted in FILES.items():
        target, digest = folder / Path(path).name, hashlib.sha256()
        part = target.with_suffix(".part")
        with urllib.request.urlopen(BASE + path, timeout=60) as response, part.open("wb") as out:
            while block := response.read(1 << 20):
                digest.update(block)
                out.write(block)
        if digest.hexdigest() != wanted:
            part.unlink()
            sys.exit(f"{path} isn't the file we expect (its checksum is {digest.hexdigest()}).")
        part.replace(target)
        print(f"{target}: {target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
