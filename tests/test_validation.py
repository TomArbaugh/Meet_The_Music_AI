import io

import pytest
from PIL import Image

from meetthemusic.config import Settings
from meetthemusic.errors import AppError, ErrorCode
from meetthemusic.orientation import axis_candidates, rotate
from meetthemusic.validation import check_declared_type, validate_and_normalize

from .helpers import png_bytes, staff_image

S = Settings(llm_provider="none")


def code_of(data: bytes, settings: Settings = S) -> ErrorCode:
    with pytest.raises(AppError) as exc:
        validate_and_normalize(data, settings)
    return exc.value.code


def test_rejects_empty():
    assert code_of(b"") == ErrorCode.INVALID_IMAGE


def test_rejects_non_image_bytes():
    assert code_of(b"%PDF-1.7 not an image at all" * 10) == ErrorCode.INVALID_IMAGE


def test_rejects_image_header_with_garbage_body():
    assert code_of(b"\x89PNG\r\n\x1a\n" + b"\x00garbage" * 100) == ErrorCode.INVALID_IMAGE


def test_rejects_oversized_upload():
    tiny_limit = Settings(llm_provider="none", max_upload_mb=0.001)
    assert code_of(png_bytes(staff_image()), tiny_limit) == ErrorCode.IMAGE_TOO_LARGE


def test_rejects_too_small():
    assert code_of(png_bytes(Image.new("RGB", (300, 200), "white"))) == ErrorCode.IMAGE_TOO_SMALL


def test_rejects_decompression_bomb():
    bomb_guard = Settings(llm_provider="none", max_pixels=100_000)
    assert code_of(png_bytes(staff_image(1000, 1000)), bomb_guard) == ErrorCode.IMAGE_TOO_LARGE


def test_normalizes_rotation_flag_size_and_metadata():
    data = png_bytes(staff_image(3000, 2000), exif_orientation=6)  # "rotate 90° clockwise to view"
    norm = validate_and_normalize(data, S)
    assert norm.image.size[1] > norm.image.size[0]  # now portrait: the flag was applied
    assert max(norm.image.size) <= S.work_long_side_px
    assert not norm.image.info and not norm.image.getexif()
    assert norm.original_format == "PNG" and len(norm.sha256) == 64


def test_orientation_detects_sideways_staves():
    page = staff_image()
    assert axis_candidates(page) == [0]
    assert axis_candidates(rotate(page, 90)) == [90]
    assert axis_candidates(rotate(page, 180)) == [0]


def _encode(fmt: str) -> bytes:
    import io

    buf = io.BytesIO()
    staff_image().save(buf, format=fmt)
    return buf.getvalue()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "TIFF", "BMP", "GIF", "AVIF"])
def test_accepts_raster_image_formats(fmt):
    norm = validate_and_normalize(_encode(fmt), S)
    assert norm.original_format == fmt and norm.image.mode == "RGB"


def test_rejects_svg_bytes():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2000" height="2000"><script>alert(1)</script></svg>'
    assert code_of(svg) == ErrorCode.INVALID_IMAGE


@pytest.mark.parametrize(
    "ctype, name",
    [("application/pdf", "score.pdf"), ("text/plain", "notes.txt"), ("image/svg+xml", "logo.svg"),
     ("image/jpeg", "score.pdf"), ("application/octet-stream", "music.exe"), ("video/mp4", "clip.mp4")],
)
def test_rejects_declared_non_images(ctype, name):
    with pytest.raises(AppError) as exc:
        check_declared_type(ctype, name)
    assert exc.value.code == ErrorCode.INVALID_IMAGE and "Only image files" in exc.value.message


@pytest.mark.parametrize(
    "ctype, name",
    [("image/jpeg", "page.jpg"), ("image/heic", "IMG_8207.HEIC"), ("", "IMG_8207.heic"),
     ("application/octet-stream", "scan.tiff"), ("image/png", "no_extension")],
)
def test_allows_declared_images(ctype, name):
    check_declared_type(ctype, name)


def test_accepts_a_phone_photo_with_a_second_picture_behind_it():
    """Some phones save a JPEG with a depth or brightness picture after the photo; Pillow calls it MPO."""
    buf = io.BytesIO()
    Image.new("RGB", (1200, 1600), "white").save(buf, "MPO", save_all=True, append_images=[Image.new("RGB", (300, 400), "black")])
    norm = validate_and_normalize(buf.getvalue(), S)
    assert norm.image.size == (1200, 1600) and norm.image.getpixel((5, 5)) == (255, 255, 255)
