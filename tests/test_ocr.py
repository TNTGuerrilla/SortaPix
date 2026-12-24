"""Reading text from photos: how large an image Tesseract is given, and what
happens when it takes too long."""
import numpy as np
import pytest

from utils import ocr_extractor


@pytest.fixture
def tesseract(monkeypatch):
    """Records what would be sent to Tesseract."""
    calls = []

    def read(image, **options):
        calls.append((image.shape[:2], options))
        return "OPEN daily"

    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_string", read)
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

    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_string", stuck)

    assert ocr_extractor.classify(image=np.zeros((50, 50, 3), dtype=np.uint8)) == []
    printed = capsys.readouterr().out
    assert "too long" in printed
    assert "installed" not in printed
