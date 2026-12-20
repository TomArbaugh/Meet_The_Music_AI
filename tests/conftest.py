import os

# Tests never load the local embedding model, even when .env turns it on for development.
os.environ["MT_EMBEDDINGS"] = "off"
