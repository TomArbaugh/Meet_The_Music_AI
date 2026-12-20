"""Shared test fixtures built in code (no copyrighted music in the repo)."""
import io

from music21 import key, meter, note, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter
from PIL import Image, ImageDraw


def scale_musicxml(wrong_measure: bool = False) -> str:
    """Four 4/4 measures of a C major line; optionally one measure a beat too long."""
    part = stream.Part()
    pitches = [["C4", "D4", "E4", "F4"], ["G4", "A4", "B4", "C5"], ["C5", "G4", "E4", "C4"], ["D4", "G4", "B4", "C5"]]
    for i, group in enumerate(pitches, start=1):
        m = stream.Measure(number=i)
        if i == 1:
            m.insert(0, meter.TimeSignature("4/4"))
            m.insert(0, key.KeySignature(0))
        notes = group + ["D5"] if (wrong_measure and i == 2) else group
        for p in notes:
            m.append(note.Note(p, quarterLength=1))
        part.append(m)
    score = stream.Score([part])
    return GeneralObjectExporter(score).parse().decode()


def staff_image(width: int = 1600, height: int = 1200) -> Image.Image:
    """White page with horizontal five-line staves, like printed music."""
    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    for top in range(100, height - 150, 180):
        for line in range(5):
            y = top + line * 16
            d.line([(80, y), (width - 80, y)], fill="black", width=2)
        for x in range(150, width - 100, 90):  # noteheads
            d.ellipse([x, top + 20, x + 16, top + 32], fill="black")
    return img


def png_bytes(img: Image.Image, exif_orientation: int | None = None) -> bytes:
    buf = io.BytesIO()
    if exif_orientation:
        exif = Image.Exif()
        exif[274] = exif_orientation
        img.save(buf, format="PNG", exif=exif)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()
