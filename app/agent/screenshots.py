"""Screenshot capture, encoding, thumbnailing, and pixel difference utilities."""
import base64
import io
from pathlib import Path

from PIL import Image, ImageChops

from app.config import JPEG_QUALITY, MODEL_HEIGHT, MODEL_WIDTH


def capture_screenshot(page):
    """Capture viewport as JPEG bytes, retrying briefly if Chromium is mid-navigation."""
    for attempt in range(3):
        try:
            return page.screenshot(type="jpeg", quality=JPEG_QUALITY)
        except TypeError:
            return page.screenshot()
        except Exception:
            if attempt == 2:
                raise
            try:
                page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
            page.wait_for_timeout(250)


def encode_for_model(raw_bytes):
    """Resize screenshot to MODEL_WIDTH x MODEL_HEIGHT JPEG and return base64 string."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        if img.size != (MODEL_WIDTH, MODEL_HEIGHT) or img.format != "JPEG":
            buf = io.BytesIO()
            resized = img.convert("RGB").resize((MODEL_WIDTH, MODEL_HEIGHT), Image.Resampling.LANCZOS)
            resized.save(buf, format="JPEG", quality=JPEG_QUALITY)
            raw_bytes = buf.getvalue()
    return base64.b64encode(raw_bytes).decode()


def to_thumb(image) -> Image.Image | None:
    """Convert bytes, path, or PIL Image to a 64x64 grayscale thumbnail."""
    if image is None:
        return None
    if isinstance(image, Image.Image):
        img = image
    elif isinstance(image, (bytes, bytearray)):
        img = Image.open(io.BytesIO(image))
    elif isinstance(image, (str, Path)):
        img = Image.open(image)
    else:
        return None
    return img.convert("L").resize((64, 64))


def screenshot_diff(img_a, img_b) -> float | None:
    """Mean pixel difference (0-255) on 64x64 grayscale thumbnails."""
    thumb_a = to_thumb(img_a)
    thumb_b = to_thumb(img_b)
    if thumb_a is None or thumb_b is None:
        return None
    diff_bytes = ImageChops.difference(thumb_a, thumb_b).tobytes()
    return sum(diff_bytes) / len(diff_bytes)
