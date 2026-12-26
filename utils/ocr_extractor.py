### utils/ocr_extractor.py
import cv2
import pytesseract
from config import TESSERACT_PATH
from utils.image import read_photo
from utils.text_words import words

# Configure Tesseract path if specified in config
if TESSERACT_PATH:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH

# Tesseract can take minutes over a full-resolution photo with no text in it.
# On the test photos, this size took under 3 seconds each and read as many words.
MAX_SIDE_PX = 2000

# For any image that is still slow, so that one photo cannot hold up a scan.
TIMEOUT_SECONDS = 30

# How sure Tesseract must be of a word, out of 100. It reads "words" into grass
# and gravel too, and is unsure of nearly all of those.
MIN_CONFIDENCE = 60


def shrink(image, max_side=MAX_SIDE_PX):
    """The image with its longest side at most max_side, keeping its shape."""
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_side:
        return image
    size = [max(1, round(side * max_side / longest)) for side in (width, height)]
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


def classify(image_path=None, image=None):
    """The distinct words in an image, in the form a search looks for."""
    try:
        if image is None:
            if image_path is None:
                return []
            image = read_photo(image_path)
            
        if image is None:
            return []

        gray = shrink(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        try:
            found = pytesseract.image_to_data(gray, timeout=TIMEOUT_SECONDS, output_type=pytesseract.Output.DICT)
        except RuntimeError as e:
            # pytesseract stops Tesseract and raises a plain RuntimeError.
            if "timeout" not in str(e).lower():
                raise
            print(f"[OCR WARN] OCR skipped: reading the text took too long (over {TIMEOUT_SECONDS} s).")
            return []

        return words(" ".join(word for word, confidence in zip(found["text"], found["conf"])
                              if float(confidence) >= MIN_CONFIDENCE))
    except Exception as e:
        # Tesseract is a system dependency that pip can't install. 
        # We catch the error so the main pipeline doesn't crash.
        print(f"[OCR WARN] OCR skipped (is Tesseract installed?): {e}")
        return []
