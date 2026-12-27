"""Only the first song on a page: the photo is cut above the second song's title or first staff, before any note is read.

A photo can hold more than one piece (a page of exercises, or two songs on one sheet). Claude is shown the photo with every line of
music numbered at the left, and says on which line the second song starts. The photo is then cut just below the end of the first
song, so Claude's full reading and the note reader only ever see that song.

  staves_on(img)          the main page's staves, found on a small copy and scaled back to the photo's own pixels
  lines_of(page)          the lines of music, top to bottom: staves that sit level with each other form one line
  numbered(img, page)     the photo with a red number for each line, in a strip added at the left (no music is covered)
  cut_after(img, lines, n)  the photo cropped to end just below line n, before line n + 1 starts
"""
from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from . import pagecheck
from .pagecheck import Page, Staff

FIND_AT = 1500  # the long side the staves are looked for at: enough to find every staff on the test photos
RED = (220, 0, 0)
NUMBER_STAFF = 1.6  # the numbers are about this many staff heights tall
CUT_BELOW = 1.0  # the cut goes this many staff heights below the line it ends with ...
CLEAR_OF_NEXT = 0.25  # ... but never closer than this many staff heights to the next line


def staves_on(img: Image.Image) -> Page | None:
    """The main page's staves in img's own pixels, or None if no staves are found. `page.staves` is only the main page's, top to bottom;
    `page.beside` is a neighbouring page."""
    small = pagecheck._sized(img, FIND_AT)
    page = pagecheck.find_page(pagecheck._gray(small))
    if page is None:
        return None
    sx, sy = img.width / small.width, img.height / small.height

    def scaled(s: Staff) -> Staff:
        return Staff(round(s.left * sx), round(s.top * sy), round(s.right * sx), round(s.bottom * sy))

    return Page(
        space=(page.space * (sx + sy) / 2),
        staves=[scaled(s) for s in page.staves],
        beside=[scaled(s) for s in page.beside],
    )


def lines_of(page: Page) -> list[tuple[int, int]]:
    """The numbered lines of music, as (top, bottom), top to bottom. Two staves whose vertical centres are within half a staff height of
    each other are one line: one printed line can be found as two pieces, such as a coda beside the last line."""
    ordered = sorted(page.staves, key=lambda s: (s.top + s.bottom) / 2)
    groups: list[list[Staff]] = []
    for s in ordered:
        if groups:
            last = groups[-1][-1]
            near = 0.5 * max(s.bottom - s.top, last.bottom - last.top)
            if abs((s.top + s.bottom) / 2 - (last.top + last.bottom) / 2) <= near:
                groups[-1].append(s)
                continue
        groups.append([s])
    return [(min(s.top for s in g), max(s.bottom for s in g)) for g in groups]


def numbered(img: Image.Image, page: Page) -> Image.Image:
    """A copy of the photo with a red number 1..N for each line of music, and a short red tick at each staff's top. The numbers are drawn
    in a strip added at the left, so the photo's own pixels, music included, are all still there."""
    lines = lines_of(page)
    space = max(page.space, 4.0)
    strip = int(round(6 * space))  # room for the numbers, which can have two digits
    out = Image.new("RGB", (img.width + strip, img.height), (255, 255, 255))
    out.paste(img.convert("RGB"), (strip, 0))
    draw = ImageDraw.Draw(out)
    font = _font(int(round(NUMBER_STAFF * space * 2)))
    edge = strip - 2  # the strip's right edge: the numbers and the ticks sit against the music
    for s in page.staves:
        draw.line([(edge - 0.8 * space, s.top), (edge, s.top)], fill=RED, width=max(2, int(space // 6)))
    for n, (top, bottom) in enumerate(lines, start=1):
        draw.text((edge - 1.2 * space, (top + bottom) / 2), str(n), fill=RED, font=font, anchor="rm")
    return out


def cut_after(img: Image.Image, lines: list[tuple[int, int]], n: int) -> Image.Image:
    """The photo, full width, cut so that it ends below line n (1-based) and before line n + 1 starts. The cut sits about one staff height
    below line n, so ledger lines, lyrics and fingerings stay in; it never goes past a quarter staff height above the next line (a title
    printed between the two may be left out where there is room), and never above line n's bottom."""
    top, bottom = lines[n - 1]
    height = max(1, bottom - top)
    limit = img.height if n >= len(lines) else lines[n][0] - CLEAR_OF_NEXT * height
    cut = min(bottom + CUT_BELOW * height, limit)
    cut = min(max(cut, bottom), img.height)
    return img.crop((0, 0, img.width, int(round(cut))))


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)  # Pillow 10.1 and later: a font that scales
    except TypeError:
        return ImageFont.load_default()
