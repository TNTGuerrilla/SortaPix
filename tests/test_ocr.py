"""Reading text from photos: how large an image Tesseract is given, and what
happens when it takes too long."""
import numpy as np
import pytest

import config
from utils import ocr_extractor


def found(*words):
    """What Tesseract returns: every word, and how sure it is of it. Its rows
    for whole blocks and lines have no word and a confidence of -1."""
    rows = [("", -1), *words]
    return {"text": [word for word, _ in rows], "conf": [confidence for _, confidence in rows]}


def read_words(monkeypatch, *words):
    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_data", lambda image, **options: found(*words))
    return ocr_extractor.classify(image=np.zeros((50, 50, 3), dtype=np.uint8))


@pytest.fixture
def tesseract(monkeypatch):
    """Records what would be sent to Tesseract."""
    calls = []

    def read(image, **options):
        calls.append((image.shape[:2], options))
        return found(("OPEN", 96), ("daily", 91))

    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_data", read)
    return calls


@pytest.mark.parametrize("size, sent", [
    ((2448, 3264), (1500, 2000)),
    ((3264, 2448), (2000, 1500)),
    ((1500, 2000), (1500, 2000)),
    ((300, 400), (300, 400)),
    ((1, 9000), (1, 2000)),
], ids=["landscape", "portrait", "at-the-limit", "small", "very-thin"])
def test_only_large_photos_are_shrunk(tesseract, size, sent):
    words = ocr_extractor.classify(image=np.zeros((*size, 3), dtype=np.uint8))

    assert tesseract[0][0] == sent
    assert sorted(words) == ["daily", "open"]


def test_the_photo_itself_is_left_alone(tesseract):
    photo = np.zeros((2448, 3264, 3), dtype=np.uint8)
    ocr_extractor.classify(image=photo)
    assert photo.shape == (2448, 3264, 3)


def test_a_photo_that_takes_too_long_has_no_text(monkeypatch, capsys):
    def stuck(image, timeout=0, **options):
        assert timeout > 0, "nothing would stop this read"
        raise RuntimeError("Tesseract process timeout")

    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_data", stuck)

    assert ocr_extractor.classify(image=np.zeros((50, 50, 3), dtype=np.uint8)) == []
    printed = capsys.readouterr().out
    assert "too long" in printed
    assert "installed" not in printed


def test_every_word_is_kept(monkeypatch):
    """Only ten were kept, chosen at random."""
    page = [f"word{i:03}" for i in range(200)]
    assert read_words(monkeypatch, *[(word, 90) for word in page]) == page


def test_words_tesseract_is_unsure_of_are_left_out(monkeypatch):
    limit = ocr_extractor.MIN_CONFIDENCE
    assert read_words(monkeypatch, ("sure", limit), ("unsure", limit - 1), ("junk", 0)) == ["sure"]


def test_words_are_stored_the_way_they_are_searched_for(monkeypatch):
    words = read_words(monkeypatch, ('"SALE,', 90), ("sale", 90), ("(12.50)", 90), ("Joe\u2019s", 90),
                       ("Stra\u00dfe:", 90), ("--", 90), ("a", 90), ("of,", 90), ("mon-fri", 90))
    assert words == ["12.50", "joe's", "mon-fri", "sale", "stra\u00dfe"]


@pytest.fixture
def places(tmp_path, monkeypatch):
    """The usual place for Tesseract, and the settings. Nothing is there yet."""
    usual, saved = tmp_path / "usual" / "tesseract.exe", {}
    usual.parent.mkdir()
    monkeypatch.setattr(config, "TESSERACT_USUAL_PLACE", str(usual))
    monkeypatch.setattr(config, "settings", saved)
    monkeypatch.setattr(ocr_extractor.pytesseract.pytesseract, "tesseract_cmd", "tesseract")
    return usual, saved


def test_tesseract_is_found_when_it_was_installed_after_the_settings_were_saved(places, tesseract):
    """The setup wizard saves the settings first, with no path in them."""
    usual, saved = places
    saved["TESSERACT_PATH"] = None
    image = np.zeros((50, 50, 3), dtype=np.uint8)

    ocr_extractor.classify(image=image)
    assert ocr_extractor.pytesseract.pytesseract.tesseract_cmd == "tesseract"  # wherever the system finds it

    usual.touch()
    ocr_extractor.classify(image=image)
    assert ocr_extractor.pytesseract.pytesseract.tesseract_cmd == str(usual), "only found after a restart"


def test_a_chosen_tesseract_is_used_while_it_is_there(places, tmp_path):
    usual, saved = places
    usual.touch()
    chosen = tmp_path / "chosen.exe"
    saved["TESSERACT_PATH"] = str(chosen)
    assert config.find_tesseract() == str(usual)
    chosen.touch()
    assert config.find_tesseract() == str(chosen)
