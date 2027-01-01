"""The look over a photo before any note is read: what gets fixed, what gets a note, and what is sent back."""
import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFilter

from meetthemusic import main, pagecheck
from meetthemusic.omr import OmrResult
from meetthemusic.pagecheck import PhotoFault, check, find_page, lean
from tests.helpers import png_bytes, scale_musicxml

DESK = (70, 60, 50)


def photo(width=1800, height=2400, page=(200, 150, 1650, 2250), space=16, paper=205, staves=8, desk=DESK) -> Image.Image:
    """A page of music lying on a desk."""
    img = Image.new("RGB", (width, height), desk)
    d = ImageDraw.Draw(img)
    d.rectangle(page, fill=(paper, paper - 5, paper - 15))
    left, top, right, bottom = page
    for i in range(staves):
        y0 = top + 12 * space + i * (bottom - top - 16 * space) // staves
        for line in range(5):
            d.line([(left + 5 * space, y0 + line * space), (right - 5 * space, y0 + line * space)], fill=(25, 25, 25), width=max(1, space // 6))
        for x in range(left + 9 * space, right - 7 * space, 5 * space):
            d.ellipse([x, y0 + 2 * space, x + int(1.3 * space), y0 + 3 * space], fill=(20, 20, 20))
            d.line([(x + int(1.2 * space), y0 - space, ), (x + int(1.2 * space), y0 + int(2.5 * space))], fill=(20, 20, 20), width=max(1, space // 7))
    return img


def kinds(pairs):
    return [k for k, _ in pairs]


def test_a_good_photo_is_left_exactly_as_it_is():
    img = photo()
    done = check(img)
    assert done.image is img and not done.fixed and not done.notes


def test_staves_are_counted_and_the_desk_is_not_one():
    page = find_page(np.asarray(photo().convert("L")))
    assert len(page.staves) == 8 and not page.beside and abs(page.space - 16) <= 1


def test_the_page_beside_is_told_from_the_page_that_was_photographed():
    img = photo(page=(500, 150, 1750, 2250))
    img.paste(photo(width=430, page=(0, 150, 420, 2250), space=16), (0, 0))
    page = find_page(np.asarray(img.convert("L")))
    assert len(page.staves) == 8 and len(page.beside) == 8 and min(s.left for s in page.staves) > 500


@pytest.mark.parametrize("degrees", [-15, -6, 6, 15])
def test_a_tilted_page_is_turned_straight(degrees):
    img = photo().rotate(degrees, Image.Resampling.BICUBIC, fillcolor=DESK)
    done = check(img)
    assert kinds(done.fixed) == ["Photo turned straight"] and abs(lean(np.asarray(done.image.convert("L")))) < 0.7


def test_a_slight_lean_is_left_alone():
    img = photo().rotate(2.5, Image.Resampling.BICUBIC, fillcolor=DESK)
    assert check(img).image is img  # the note reader copes, and turning such pages made some of them read worse


def test_a_sideways_page_comes_back_sideways():
    """Everything after the check finds the way up itself."""
    img = photo().rotate(6, Image.Resampling.BICUBIC, fillcolor=DESK).rotate(90, expand=True)
    done = check(img)
    assert kinds(done.fixed) == ["Photo turned straight"] and done.image.width > done.image.height


def test_a_dim_photo_is_lit_evenly():
    dim = Image.fromarray((np.asarray(photo()) * 0.3).astype(np.uint8))
    done = check(dim)
    assert kinds(done.fixed) == ["Light evened out"]
    assert np.median(np.asarray(done.image.convert("L"))) > 200


def test_a_soft_far_photo_is_cropped_from_the_full_size_one_and_gets_a_note():
    full = photo(3600, 4800, page=(300, 300, 2100, 2500), space=20).filter(ImageFilter.GaussianBlur(3.2))
    small = full.resize((1800, 2400), Image.Resampling.LANCZOS)
    done = check(small, full)
    assert kinds(done.fixed) == ["Photo cropped to the music"] and any("soft" in k for k in kinds(done.notes))
    before, after = (find_page(np.asarray(i.convert("L"))) for i in (small, done.image))
    assert len(after.staves) == len(before.staves) and after.space > 1.3 * before.space


@pytest.mark.parametrize("spoil, says", [
    (lambda i: i.filter(ImageFilter.GaussianBlur(3)), "blurry"),
    (lambda i: i.filter(ImageFilter.GaussianBlur(9)), "No staff lines"),
    (lambda i: Image.new("RGB", i.size, "white"), "No staff lines"),
    (lambda i: i.crop((400, 0, 1800, 2400)), "cut off"),
])
def test_what_cannot_be_put_right_is_sent_back_unless_the_person_insists(spoil, says):
    img = spoil(photo())
    with pytest.raises(PhotoFault, match=says):
        check(img)
    assert any(says in k for k in kinds(check(img, insist=True).notes))


def _glare(img, size=1.0):
    a = np.asarray(img).astype(np.float32)
    y, x = np.mgrid[: a.shape[0], : a.shape[1]]
    return Image.fromarray(np.clip(a + 420 * np.exp(-(((x - 900) / (500 * size)) ** 2 + ((y - 1100) / (700 * size)) ** 2))[..., None], 0, 255).astype(np.uint8))


def test_glare_over_the_music_is_sent_back():
    with pytest.raises(PhotoFault, match="Glare"):
        check(_glare(photo()))


def test_a_little_glare_is_only_a_note():
    assert kinds(check(_glare(photo(), 0.3)).notes) == ["There is some glare on the music"]


def test_a_white_scan_is_not_glare():
    img = photo(page=(0, 0, 1800, 2400), paper=255)
    assert check(img).image is img


def test_a_tight_screenshot_of_one_line_is_not_a_cut_off_page():
    img = photo(1600, 500, page=(-80, -40, 1680, 540), staves=1, paper=255)
    assert find_page(np.asarray(img.convert("L"))) is not None
    check(img)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main.settings, "check_photos", True)
    read = []

    def fake_read(img, settings, hint=None, **kw):
        read.append(img)
        return OmrResult(musicxml=scale_musicxml(), rotation=0, staffs=1, upright_image=img)

    monkeypatch.setattr(main, "read_music", fake_read)
    monkeypatch.setattr(main.settings, "llm_provider", "none")
    monkeypatch.setattr(main.budget, "count_song", lambda: read.append("counted"))
    return TestClient(main.app), read


def _send(client, img, **data):
    return client.post("/api/analyze", files={"image": ("p.png", png_bytes(img), "image/png")}, data=data)


def test_a_photo_that_must_be_retaken_costs_nothing_and_says_what_to_do(client):
    c, read = client
    blurred = photo().filter(ImageFilter.GaussianBlur(9))
    r = _send(c, blurred)
    err = r.json()["error"]
    assert r.status_code == 422 and err["code"] == "RETAKE_PHOTO" and "Retake it closer" in err["message"] and read == []
    r = _send(c, blurred, anyway="true")
    assert r.status_code == 200 and read[0] == "counted" and any("No staff lines" in w for w in r.json()["analysis"]["warnings"])


def test_the_fixed_photo_is_the_one_that_is_read(client):
    c, read = client
    r = _send(c, photo().rotate(8, Image.Resampling.BICUBIC, fillcolor=DESK))
    assert r.status_code == 200 and "Photo turned straight" in r.json()["analysis"]["warnings"]
    assert abs(lean(np.asarray(read[1].convert("L")))) < 0.7


def systems_page(size, groups=2, both=True, shadow=False) -> Image.Image:
    """Staves in groups, held together by a line at both ends (or only on the left), and maybe the shadow of a fold down the left side."""
    img, space = Image.new("RGB", (1800, 2400), (205, 200, 190)), 14
    d = ImageDraw.Draw(img)
    for i in range(size * groups):
        y0 = 150 + i * 13 * space + (i // size) * 8 * space
        for line in range(5):
            d.line([(150, y0 + line * space), (1650, y0 + line * space)], fill=(25, 25, 25), width=2)
        if (i + 1) % size:
            for x in (150, 1650) if both else (150,):
                d.line([(x, y0), (x, y0 + 17 * space)], fill=(25, 25, 25), width=3)
    if shadow:
        d.line([(145, 0), (145, 2400)], fill=(25, 25, 25), width=6)
    return img


def test_joined_staves_are_counted_by_the_line_at_their_left():
    assert pagecheck.joined_staves(systems_page(4)) == 4 and pagecheck.joined_staves(systems_page(2, 5)) == 2
    assert pagecheck.joined_staves(systems_page(3, 3, both=False)) == 3  # a solo line above a piano is often not joined to it at the right


def test_staves_with_nothing_between_them_are_single():
    assert pagecheck.joined_staves(photo()) == 1


def test_staves_that_are_not_surely_joined_are_left_to_claude():
    assert pagecheck.joined_staves(systems_page(4, shadow=True)) is None  # the shadow of a fold runs past every staff
    assert pagecheck.joined_staves(systems_page(4, 1)) is None  # one group is not a pattern
    assert pagecheck.joined_staves(Image.new("RGB", (900, 900), "white")) is None
