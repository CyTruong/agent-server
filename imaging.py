"""Small image helpers (Pillow). Every helper fails soft: None / the input."""
from io import BytesIO


def frame_signature(image: bytes, size: tuple = (32, 18)):
    """A tiny grayscale thumbnail used to tell whether the screen changed, or None
    if the image cannot be read."""
    try:
        from PIL import Image
        return Image.open(BytesIO(image)).convert("L").resize(size, Image.BOX).tobytes()
    except Exception:  # noqa: BLE001
        return None


def frames_similar(a: bytes, b: bytes, tolerance: float = 2.5) -> bool:
    """Mean absolute difference of two signatures (0-255 scale) within tolerance.
    A blinking caret or text typed into one field barely moves it; a dialog
    opening or a scrolled page moves it a lot."""
    if not a or not b or len(a) != len(b):
        return False
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a) <= tolerance


def same_screen(a: bytes, b: bytes) -> bool:
    """Two encoded screenshots show (practically) the same screen."""
    return frames_similar(frame_signature(a), frame_signature(b))


CHANGE_GRID = (64, 36)   # cells of ~20x20 px on a 1280x720 frame
CHANGE_LEVEL = 20        # mean grey difference of one cell that counts as a change


def changed_outside(a: bytes, b: bytes, keep: tuple | None = None) -> bool:
    """Whether anything changed between two screenshots outside `keep` (a box in
    0..1 fractions of the frame: x0, y0, x1, y1). Unlike same_screen it looks
    cell by cell, so a small message box or a line of red text beside a field
    counts, while a blinking caret or JPEG noise does not. Unreadable -> True."""
    sa, sb = frame_signature(a, CHANGE_GRID), frame_signature(b, CHANGE_GRID)
    if not sa or not sb or len(sa) != len(sb):
        return True
    cols, rows = CHANGE_GRID
    for i, (x, y) in enumerate(zip(sa, sb)):
        if abs(x - y) <= CHANGE_LEVEL:
            continue
        cx, cy = (i % cols + 0.5) / cols, (i // cols + 0.5) / rows
        if keep and keep[0] <= cx <= keep[2] and keep[1] <= cy <= keep[3]:
            continue
        return True
    return False


def image_size(image: bytes):
    """(width, height) of an encoded image, or None."""
    try:
        from PIL import Image
        return Image.open(BytesIO(image)).size
    except Exception:  # noqa: BLE001
        return None


def crop_image(image: bytes, box: tuple):
    """PNG of the (x0, y0, x1, y1) part of an encoded image, or None."""
    try:
        from PIL import Image
        im = Image.open(BytesIO(image)).convert("RGB")
        x0, y0, x1, y1 = (int(round(v)) for v in box)
        crop = im.crop((max(0, x0), max(0, y0), min(im.width, x1), min(im.height, y1)))
        out = BytesIO()
        crop.save(out, format="PNG")
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def upscale(image: bytes, factor: int = 2) -> bytes:
    """The image enlarged (PNG) so small text is readable; the input on failure."""
    try:
        from PIL import Image
        im = Image.open(BytesIO(image)).convert("RGB")
        im = im.resize((im.width * factor, im.height * factor), Image.LANCZOS)
        out = BytesIO()
        im.save(out, format="PNG")
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return image


def image_mime(image: bytes) -> str:
    if image[:2] == b"\xff\xd8":
        return "image/jpeg"
    if image[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"
