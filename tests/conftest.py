import os

# Tests never load the local embedding model, even when .env turns it on for development.
os.environ["MT_EMBEDDINGS"] = "off"
# Tests write no log files.
os.environ["MT_LOG_DIR"] = ""
# Most tests upload a blank page and fake its reading. tests/test_pagecheck.py turns the photo check back on.
os.environ["MT_CHECK_PHOTOS"] = "false"

import pytest


@pytest.fixture(autouse=True)
def fresh_rate_limit():
    """All tests come from one address, so without this they share the 30 messages a minute of one visitor."""
    from meetthemusic import main
    main._hits.clear()
