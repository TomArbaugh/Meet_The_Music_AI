import numpy as np
from PIL import Image

from meetthemusic import prepare as P


def test_words_in_any_language_are_erased():
    assert P.should_erase("WHAT A WONDERFUL WORLD", 0.99)
    assert P.should_erase("what a won-der-ful", 0.99)
    assert P.should_erase("運指表", 0.95)
    assert not P.should_erase("運指表", 0.8)  # a doubtful read is left alone: erasing music is worse than leaving a title


def test_music_terms_are_kept():
    assert not P.should_erase("crescendo", 0.99)
    assert not P.should_erase("rit.", 0.9)
    assert not P.should_erase("Ritardando molto", 0.9)  # one music word keeps the whole box
    assert not P.should_erase("a tempo", 0.9)


def test_chord_symbols_are_kept_but_capitalised_words_are_not():
    for chord in ("Fmaj7", "A-7", "Bbmaj7", "E-7b5 A7b9 D-7", "G-7C7", "Db7", "F6", "Fmuj7 E-7b5A", "C9sus4", "Bb7"):
        assert not P.should_erase(chord, 0.9), chord
    for words in ("BOB THIELE", "GEORGE DAVID WEISS/BOB THIELE", "WHAT A WONDERFUL WORLD", "Dad", "Bad day", "Copyright 1967"):
        assert P.should_erase(words, 0.9), words


def test_numbers_single_letters_and_doubtful_text_are_kept():
    assert not P.should_erase("3", 0.99)  # triplet number
    assert not P.should_erase("346", 0.99)
    assert not P.should_erase("F", 0.99)
    assert not P.should_erase("lyrics", 0.3)  # the finder isn't sure it's a word


def test_the_terms_file_has_the_words_the_user_named():
    terms = P.music_terms()
    assert {"crescendo", "ritardando", "diminuendo", "dolce"} <= terms and "#" not in "".join(terms)


def test_a_failing_text_finder_leaves_the_page_unchanged(monkeypatch):
    monkeypatch.setattr(P, "_find_text", lambda img: (_ for _ in ()).throw(RuntimeError("boom")))
    img = Image.new("RGB", (40, 30), "white")
    assert P.erase_words(img) is img


def test_erase_paints_only_the_word_boxes(monkeypatch):
    img = Image.new("RGB", (100, 60), "white")
    arr = np.array(img); arr[20:30, 10:50] = 0; arr[45:55, 60:90] = 0  # two dark blocks
    img = Image.fromarray(arr)
    box = np.array([[10, 20], [50, 20], [50, 30], [10, 30]])
    monkeypatch.setattr(P, "_find_text", lambda i: [(box, "hello world", 0.95)])
    out = np.array(P.erase_words(img))
    assert out[20:30, 10:50].min() == 255  # the word is gone
    assert out[45:55, 60:90].max() == 0  # the other mark is untouched
