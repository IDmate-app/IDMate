"""Opening pictures from outside: the size is checked before they are unpacked, a few kilobytes can be gigabytes of pixels."""
import io

MAX_PIXELS = 50_000_000         # a photo of a phone, or a very long screenshot


def open_image(data, max_pixels=MAX_PIXELS):
    """Pillow image of these bytes, not decoded yet. ValueError if it has too many pixels."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > max_pixels:
        raise ValueError(f"picture of {img.width} x {img.height} pixels is too large")
    return img
