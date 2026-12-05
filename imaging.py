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


def changed_cells(a: bytes, b: bytes) -> list | None:
    """Centres (0..1 fractions) of the CHANGE_GRID cells that differ between two
    screenshots, or None when one cannot be read."""
    sa, sb = frame_signature(a, CHANGE_GRID), frame_signature(b, CHANGE_GRID)
    if not sa or not sb or len(sa) != len(sb):
        return None
    cols, rows = CHANGE_GRID
    return [((i % cols + 0.5) / cols, (i // cols + 0.5) / rows)
            for i, (x, y) in enumerate(zip(sa, sb)) if abs(x - y) > CHANGE_LEVEL]


LINE_LEVEL = 18     # grey difference from the field's background that counts as ink
LINE_FILL = 0.9     # share of the field's height a left / right border must cover
LINE_RUN = 48       # unbroken ink (px) through the point's column that makes a top / bottom border
LINE_GAP = 2        # px of JPEG noise tolerated inside such a run
CARET_BG = 10       # grey distance from the field's background that is still background
CARET_FRAC = 0.15   # share of background past a bar that makes it a caret, not a border


def field_box(image: bytes, px: int, py: int, reach: tuple = (600, 200, 900, 400)):
    """The box (x0, y0, x1, y1) of the field around (px, py) in image pixels, found
    from its four border lines, or None. reach = how far to look (left, up, right,
    down). Text inside the field does not stop it: a top / bottom border is a long
    unbroken stretch through the point's column (glyphs have gaps between them), a
    left / right border covers the field's whole height."""
    try:
        from PIL import Image
        im = Image.open(BytesIO(image)).convert("L")
    except Exception:  # noqa: BLE001
        return None
    w, h = im.size
    if not (0 <= px < w and 0 <= py < h):
        return None
    pix = im.load()
    patch = sorted(pix[x, y] for x in range(max(0, px - 7), min(w, px + 8))
                   for y in range(max(0, py - 3), min(h, py + 4)))
    bg = max(set(v // 8 for v in patch), key=[v // 8 for v in patch].count) * 8 + 4

    def ink(v):
        return abs(v - bg) > LINE_LEVEL

    def reach_along(y, step):
        x, gap = px, 0
        while 0 <= x + step < w and gap <= LINE_GAP:
            x += step
            gap = 0 if ink(pix[x, y]) else gap + 1
        return x - step * gap

    def row_line(y):
        return ink(pix[px, y]) and reach_along(y, 1) - reach_along(y, -1) >= LINE_RUN

    left, up, right, down = reach
    top = next((y for y in range(py - 1, max(-1, py - up - 1), -1) if row_line(y)), None)
    bottom = next((y for y in range(py + 1, min(h, py + down + 1)) if row_line(y)), None)
    y0 = top + 1 if top is not None else max(0, py - up)
    y1 = bottom - 1 if bottom is not None else min(h - 1, py + down)
    rows = range(y0 + 1, y1) if y1 - y0 > 2 else range(py, py + 1)

    def col_line(x):
        return sum(ink(pix[x, y]) for y in rows) >= LINE_FILL * len(rows)

    def caret_like(x, step):
        """A full-height bar INSIDE the field (a text caret), not its border: the top
        and bottom borders run on past it, and past it is still the field's own
        background. (A border with a label button right next to it: the borders may
        run on into the button, but past it is the button's colour.)"""
        if top is None or bottom is None:
            return False
        for k in (2, 3, 4):
            xx = x + step * k
            if not 0 <= xx < w or not (ink(pix[xx, top]) and ink(pix[xx, bottom])):
                return False
        mids = [pix[x + step * k, y] for k in range(2, 11) if 0 <= x + step * k < w for y in rows]
        # measured 2026-12-05 (1280 JPEG): past the caret after 'TEST-B' 47 % of the
        # field's background, past the real border (a label button) 0 %
        return bool(mids) and sum(abs(v - bg) <= CARET_BG for v in mids) >= CARET_FRAC * len(mids)

    lft = next((x for x in range(px - 1, max(-1, px - left - 1), -1)
                if col_line(x) and not caret_like(x, -1)), None)
    rgt = next((x for x in range(px + 1, min(w, px + right + 1))
                if col_line(x) and not caret_like(x, 1)), None)
    if None in (top, bottom, lft, rgt):   # a field has all four; lines around a label do not
        return None
    x0, x1 = lft + 1, rgt - 1
    if x1 - x0 < 8 or y1 - y0 < 6:
        return None
    return x0, y0, x1, y1


def taskbar_buttons(image: bytes, top: float = 0.955, level: int = 28,
                    width: tuple = (0.008, 0.03)) -> list:
    """(x centre, running) of the buttons on a Windows taskbar along the bottom of a
    screenshot, x in image pixels: runs of columns that differ from the bar's own
    colour, as wide as an icon (a share of the image width). The search box and the
    clock are wider or narrower and drop out. `running`: the small bar Windows draws
    under the icon of a program that has windows. [] when unreadable."""
    try:
        from PIL import Image
        im = Image.open(BytesIO(image)).convert("L")
    except Exception:  # noqa: BLE001
        return []
    w, h = im.size
    y0, y1 = int(h * top) + 3, h - 3
    if y1 - y0 < 6:
        return []
    pix = im.load()
    rows = range(y0, y1)
    bar = sorted(pix[x, y] for x in range(0, w, 7) for y in rows)[len(rows) * w // 14]
    busy = [sum(abs(pix[x, y] - bar) > level for y in rows) >= 3 for x in range(w)]
    marks = range(int(h * 0.99), h)          # the running indicator sits below the icon

    def running(cx):
        return any(abs(pix[x, y] - bar) > level for x in range(max(0, int(cx) - 4),
                                                                min(w, int(cx) + 5)) for y in marks)
    out, start = [], None
    lo, hi = width[0] * w, width[1] * w
    for x, b in enumerate(busy + [False]):
        if b and start is None:
            start = x
        elif not b and start is not None:
            if lo <= x - start <= hi:
                cx = (start + x - 1) / 2
                out.append((cx, running(cx)))
            start = None
    return out


def number_icons(image: bytes, xs: list, scale: int = 3):
    """PNG of a taskbar strip enlarged `scale` times with a red number under each icon
    at the given x (pixels of `image`), 1 first; None on failure."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.open(BytesIO(image)).convert("RGB")
        im = im.resize((im.width * scale, im.height * scale), Image.LANCZOS)
        canvas = Image.new("RGB", (im.width, im.height + 20 * scale), "white")
        canvas.paste(im, (0, 0))
        d = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.truetype("arialbd.ttf", 11 * scale)
        except OSError:
            font = ImageFont.load_default()
        for i, x in enumerate(xs, 1):
            d.text((x * scale - 4 * scale, im.height + 3 * scale), str(i), font=font, fill="red")
        out = BytesIO()
        canvas.save(out, format="PNG")
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def changed_box(a: bytes, b: bytes, region: tuple, level: int = 30):
    """Box (x0, y0, x1, y1), image pixels, of what differs between two screenshots of
    the same size inside region (x0, y0, x1, y1); None when nothing does."""
    try:
        from PIL import Image, ImageChops
        ia = Image.open(BytesIO(a)).convert("L")
        ib = Image.open(BytesIO(b)).convert("L")
        if ia.size != ib.size:
            return None
        x0, y0, x1, y1 = (int(round(v)) for v in region)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(ia.width, x1), min(ia.height, y1)
        if x1 <= x0 or y1 <= y0:
            return None
        diff = ImageChops.difference(ia.crop((x0, y0, x1, y1)), ib.crop((x0, y0, x1, y1)))
        box = diff.point(lambda v: 255 if v > level else 0).getbbox()
        return (box[0] + x0, box[1] + y0, box[2] + x0, box[3] + y0) if box else None
    except Exception:  # noqa: BLE001
        return None


def mark_point(image: bytes, x: float, y: float):
    """PNG of the image with a red cross at (x, y) (what the model is asked about),
    or None."""
    try:
        from PIL import Image, ImageDraw
        im = Image.open(BytesIO(image)).convert("RGB")
        d = ImageDraw.Draw(im)
        d.line([x - 14, y, x + 14, y], fill=(255, 0, 0), width=3)
        d.line([x, y - 14, x, y + 14], fill=(255, 0, 0), width=3)
        d.ellipse([x - 9, y - 9, x + 9, y + 9], outline=(255, 0, 0), width=2)
        out = BytesIO()
        im.save(out, format="PNG")
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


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


READ_MAX_W = 2400   # px: a crop is not enlarged past this width


def for_reading(image: bytes, native: bool) -> bytes:
    """A region shot made ready for the model to read its text. A native-resolution
    crop keeps every pixel, but small UI text (a title bar, a field: kanji ~12 px)
    is still small for the model: enlarged x3 under 40 px high, x2 under 160 px. A
    crop cut from the scaled full screenshot (older PC agent) is enlarged x2."""
    if not native:
        return upscale(image)
    size = image_size(image)
    if not size:
        return image
    w, h = size
    factor = 3 if h < 40 else 2 if h < 160 else 1
    while factor > 1 and w * factor > READ_MAX_W:
        factor -= 1
    return upscale(image, factor) if factor > 1 else image


def image_mime(image: bytes) -> str:
    if image[:2] == b"\xff\xd8":
        return "image/jpeg"
    if image[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"
