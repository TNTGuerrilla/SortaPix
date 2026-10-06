import psutil

def get_available_memory():
    return psutil.virtual_memory().available

def estimate_image_ram(img):
    h, w, c = img.shape
    return h * w * c

def can_process_image(img, buffer=250 * 1024 * 1024):
    return get_available_memory() > estimate_image_ram(img) + buffer