import cv2
import numpy as np

# Standard Palette for Nearest Neighbor Mapping
PALETTE = {
    "red": (255, 0, 0),
    "orange": (255, 165, 0),
    "yellow": (255, 255, 0),
    "green": (0, 128, 0),
    "blue": (0, 0, 255),
    "purple": (128, 0, 128),
    "pink": (255, 192, 203),
    "brown": (165, 42, 42),
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "gray": (128, 128, 128),
    "cyan": (0, 255, 255),
    "magenta": (255, 0, 255),
    "teal": (0, 128, 128),
    "beige": (245, 245, 220),
    "gold": (255, 215, 0),
    "silver": (192, 192, 192)
}

def closest_color(bgr_avg):
    """
    Finds the closest color name in the palette for a given BGR tuple 
    using Euclidean distance in RGB space.
    """
    # Convert BGR (OpenCV) to RGB (Palette)
    rgb = bgr_avg[::-1]
    min_dist = float('inf')
    best_name = "mixed"
    
    for name, target_rgb in PALETTE.items():
        # Simple Euclidean distance
        dist = np.sqrt(np.sum((np.array(rgb) - np.array(target_rgb))**2))
        if dist < min_dist:
            min_dist = dist
            best_name = name
            
    return best_name

def analyze(image):
    """
    Pass 1: Ultra-cheap global features.
    Returns a dictionary with 'colors' and 'attributes'.
    """
    if image is None:
        return {"colors": [], "attributes": []}

    h, w = image.shape[:2]
    unique_colors = set()
    attributes = set()

    # --- 1. Region-Based Color Analysis ---
    # We use a 128x128 stride. If image is smaller, it processes the whole thing.
    tile_size = 128
    
    # If image is massive, we can downsample first to save time, 
    # but striding is usually fast enough.
    
    for y in range(0, h, tile_size):
        for x in range(0, w, tile_size):
            # Extract region
            chunk = image[y:y+tile_size, x:x+tile_size]
            if chunk.size == 0: continue
            
            # Calculate mean color of the region
            # axis=0 is columns, axis=1 is rows
            avg_color = chunk.mean(axis=0).mean(axis=0)
            
            # Classify region
            c_name = closest_color(avg_color)
            unique_colors.add(c_name)

    # --- 2. Global Attributes (Brightness, Contrast, Blur) ---
    # Convert to Grayscale for efficiency
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    
    # Blur Detection (Variance of Laplacian)
    # A low variance indicates few edges (blurry). 
    # Thresholds are subjective, but < 100 is a common starting point.
    blur_var = cv2.Laplacian(gray, cv2.CV_64F).var()
    if blur_var < 50: # Very blurry
        attributes.add("blurry")
    
    # Brightness (Mean Luminance)
    mean_brightness = np.mean(gray)
    if mean_brightness < 40:
        attributes.add("dark")
        attributes.add("low_light")
    elif mean_brightness > 220:
        attributes.add("bright")
        attributes.add("overexposed")
        
    # Contrast (Standard Deviation of Luminance)
    # Low std_dev means all pixels are similar gray (low contrast)
    contrast = gray.std()
    if contrast < 15:
        attributes.add("low_contrast")
    elif contrast > 60:
        attributes.add("high_contrast")

    return {
        "colors": list(unique_colors),
        "attributes": list(attributes)
    }
