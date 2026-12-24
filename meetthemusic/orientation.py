"""Find which way is up, without a model.

Staff lines are many parallel lines. Within small tiles of the page (small enough that page
curl barely bends them), they make the row profile spiky. Comparing row vs column spikiness
tells horizontal staves (upright or upside down) from vertical ones (sideways). Tested on 8
phone photos with curl and shadow: upright pages score 1.6–4.4, a sideways page 0.23.
Upside-down (180°) can't be told this way; the OMR stage compares both readings.
"""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from .logging_setup import log_event

UPRIGHT_ABOVE = 1.25
SIDEWAYS_BELOW = 0.8


def line_ratio(img: Image.Image, long_side: int = 1000, tiles: int = 6) -> float:
    """Row-vs-column line strength. >1: staves run horizontally; <1: vertically."""
    small = img.convert("L")
    small.thumbnail((long_side, long_side))
    binary = cv2.adaptiveThreshold(
        np.asarray(small), 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15
    ).astype(np.float32) / 255
    h, w = binary.shape
    th, tw = h // tiles, w // tiles
    rows = cols = 0.0
    for i in range(tiles):
        for j in range(tiles):
            tile = binary[i * th : (i + 1) * th, j * tw : (j + 1) * tw]
            if tile.mean() < 0.02:  # blank margin: no information
                continue
            rows += float(np.var(tile.mean(axis=1)))
            cols += float(np.var(tile.mean(axis=0)))
    return rows / cols if cols else 1.0


def axis_candidates(img: Image.Image) -> list[int]:
    """Rotations (CCW degrees) worth reading: [0], [90], or both when the page is ambiguous."""
    ratio = line_ratio(img)
    axes = [0] if ratio >= UPRIGHT_ABOVE else [90] if ratio <= SIDEWAYS_BELOW else [0, 90]
    log_event("page_axis", ratio=round(float(ratio), 3), rotations=axes)
    return axes


def rotate(img: Image.Image, degrees: int) -> Image.Image:
    degrees %= 360
    return img if degrees == 0 else img.rotate(degrees, expand=True)
