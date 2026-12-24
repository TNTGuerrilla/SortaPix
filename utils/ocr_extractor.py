### utils/ocr_extractor.py
import cv2
import pytesseract
from config import TESSERACT_PATH

# Configure Tesseract path if specified in config
if TESSERACT_PATH:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH

# Tesseract can take minutes over a full-resolution photo with no text in it.
# On the test photos, this size took under 3 seconds each and read as many words.
MAX_SIDE_PX = 2000

# For any image that is still slow, so that one photo cannot hold up a scan.
TIMEOUT_SECONDS = 30


def shrink(image, max_side=MAX_SIDE_PX):
    """The image with its longest side at most max_side, keeping its shape."""
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_side:
        return image
    size = [max(1, round(side * max_side / longest)) for side in (width, height)]
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


def classify(image_path=None, image=None):
    try:
        if image is None:
            if image_path is None:
                return []
            image = cv2.imread(image_path)
            
        if image is None:
            return []

        gray = shrink(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        try:
            text = pytesseract.image_to_string(gray, timeout=TIMEOUT_SECONDS)
        except RuntimeError as e:
            # pytesseract stops Tesseract and raises a plain RuntimeError.
            if "timeout" not in str(e).lower():
                raise
            print(f"[OCR WARN] OCR skipped: reading the text took too long (over {TIMEOUT_SECONDS} s).")
            return []

        # Filter tokens
        words = [word.strip().lower() for word in text.split() if len(word) >= 3]
        return list(set(words))[:10]  # Limit to top 10 words
    except Exception as e:
        # Tesseract is a system dependency that pip can't install. 
        # We catch the error so the main pipeline doesn't crash.
        print(f"[OCR WARN] OCR skipped (is Tesseract installed?): {e}")
        return []
