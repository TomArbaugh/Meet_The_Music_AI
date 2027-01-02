"""The cutting is in the app now (meetthemusic/starts.py); the tests use the same code."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from meetthemusic.starts import Staff, _begin, _comb, _even, _path, _smooth, _thin_lines, find, starts  # noqa: E402, F401
