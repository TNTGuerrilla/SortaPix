### utils/ocr_extractor.py
import cv2
import pytesseract
from config import TESSERACT_PATH

# Configure Tesseract path if specified in config
if TESSERACT_PATH:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH

def classify(image_path=None, image=None):
    try:
        if image is None:
            if image_path is None:
                return []
            image = cv2.imread(image_path)
            
        if image is None:
            return []

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        text = pytesseract.image_to_string(gray)

        # Filter tokens
        words = [word.strip().lower() for word in text.split() if len(word) >= 3]
        return list(set(words))[:10]  # Limit to top 10 words
    except Exception as e:
        # Tesseract is a system dependency that pip can't install. 
        # We catch the error so the main pipeline doesn't crash.
        print(f"[OCR WARN] OCR skipped (is Tesseract installed?): {e}")
        return []
