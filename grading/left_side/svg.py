"""A photo of a page as an SVG, and that SVG drawn at any size. No outside program: the ink's edge is followed between the pixels (where the light crosses the
paper's own threshold), so edges stay smooth when enlarged. One threshold over the whole photo would lose shadowed corners, so the paper's light is divided out first."""
import cv2
import numpy as np

FINE = 4  # the edge is followed on a grid this much finer than the pixels


def flat(gray):
    """The paper's brightness divided out: paper 255, ink dark."""
    k = np.ones((15, 15), np.uint8)
    paper = cv2.GaussianBlur(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, k), (0, 0), 12)
    return np.clip(gray.astype(np.float32) / np.maximum(paper, 1) * 255, 0, 255).astype(np.uint8)


def trace(gray, level=None):
    """[outline] in pixels of the picture, outer edges and holes alike. Specks of a few pixels are left out."""
    even = flat(gray)
    level = level or cv2.threshold(even, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]
    big = cv2.resize(even, None, fx=FINE, fy=FINE, interpolation=cv2.INTER_CUBIC)
    found, _ = cv2.findContours((big < level).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    out = []
    for c in found:
        if cv2.contourArea(c) < 3 * FINE * FINE:
            continue
        out.append((cv2.approxPolyDP(c, 0.8, True)[:, 0, :].astype(np.float32) + 0.5) / FINE)
    return out


def write(outlines, size, file):
    d = "".join("M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in o) + "Z" for o in outlines)
    w, h = size
    file.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}"><rect width="{w}" height="{h}" fill="#fff"/><path fill-rule="evenodd" d="{d}"/></svg>')


def draw(outlines, size, scale):
    """The SVG at `scale` times its size, with soft edges. Drawn larger and averaged down, as the drawing itself thickens every edge by part of a pixel."""
    w, h, more = round(size[0] * scale), round(size[1] * scale), 4
    page = np.full((h * more, w * more), 255, np.uint8)
    cv2.fillPoly(page, [np.round(o * scale * more * 16 - 8).astype(np.int32) for o in outlines], 0, cv2.LINE_8, 4)
    return cv2.resize(page, (w, h), interpolation=cv2.INTER_AREA)
