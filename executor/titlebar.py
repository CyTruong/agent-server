"""The title bar of the window in front, read from screenshots only (2026-12-04).

The whole screenshot goes to the model at ~2/3 scale: a title bar's text is ~8 px
high there and Japanese kanji come back misread ('受発注同時入力' -> '受発注即時入力',
'受完/却同時入力'). So the executor also:
  * cuts the title bar out at the screen's own resolution (a region shot) and asks
    the model about THAT strip only, enlarged, giving it the allowed names to choose
    from (choosing among known names is far more reliable than copying kanji);
  * remembers what an accepted window's title bar looks like (pixels, per allowed
    entry) and later recognises it by comparing pixels: the same window draws the
    same pixels, so no reading at all.

Pure image work here (Pillow), no I/O. Templates are kept in memory per machine:
a restart forgets them (they are learnt again on the first look).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from io import BytesIO

from matching import entry_coverage, title_key, window_allowed

TITLE_H = 0.04          # height of a title bar strip, share of the screen (43 px at 1080)
PAD_X, PAD_Y = 48, 8    # strip margin around the model's box (its box is approximate)
BUTTONS_W = 0.09        # right end of a title bar (minimise/maximise/close): not learnt
INK = 60                # a column / row with this much contrast holds part of the title
TEMPLATE_MAX_W = 700    # px of a learnt title kept (icon + text)
BAND_W = 6              # px per column band when comparing
BAND_MAX = 28           # a band may differ this much (0..255) on the same title
PER_ENTRY = 3           # templates kept per allowed entry
CHOICE_MIN = 0.6        # a chosen entry must show this much of its fixed text (entry_coverage)
LINE_PAD = 4            # px kept around the title line shown to the model
LINE_GAP = 2            # blank rows inside one line of text
COL_GAP = 48            # px of blank columns that end the title (before the window's buttons)


def _image(data: bytes, stretch: bool = True):
    from PIL import Image, ImageOps
    im = Image.open(BytesIO(data)).convert("L")
    return ImageOps.autocontrast(im) if stretch else im


OUTER_BAR = 0.022       # an application's own (outer) title bar: the top 24 px at 1080
MASK_LEVEL = 40         # grey distance from the bar's colour that is part of the title


def _mask(data: bytes):
    """The strip as black title shapes on white: whatever differs from the bar's own
    colour by MASK_LEVEL. A learnt bar must match its window both active (dark
    title) and greyed (inactive): a plain grey image, autocontrast or not, did not
    (the icon's colour sets the stretch)."""
    from PIL import Image
    im = Image.open(BytesIO(data)).convert("L")
    hist = im.histogram()
    bg = max(range(256), key=lambda v: hist[v])
    return im.point([0 if abs(v - bg) >= MASK_LEVEL else 255 for v in range(256)])


def _min_top(win_box: tuple, crop_top: int, scr_w: int, scr_h: int) -> int:
    """Rows of a crop (starting at screen row crop_top) to pass over when looking for
    a window's title line: a window narrower than the screen whose box (the model's,
    approximate) starts at the very top lies under its application's OUTER bar, and
    that bar's text is not its title (Steel Office Sim's menu window, live
    2026-12-05: its bar measured 'active' because the outer bar always is)."""
    if not scr_w:
        return 0
    x0, y0, x1, _ = win_box
    outer = round(OUTER_BAR * scr_h)
    if y0 < outer + 6 and (x1 - x0) < 0.9 * scr_w:
        return max(0, outer - crop_top)
    return 0


def strip_box(win_box: tuple, scr_w: int, scr_h: int) -> tuple:
    """(x, y, w, h) on the screen: the top of the window's box, with a margin."""
    x0, y0, x1, _y1 = win_box
    x = max(0, x0 - PAD_X)
    y = max(0, y0 - PAD_Y)
    w = max(16, min(scr_w, x1 + PAD_X) - x)
    h = max(16, min(scr_h, y0 + round(TITLE_H * scr_h) + PAD_Y) - y)
    return x, y, w, h


def bar_part(strip: bytes, origin: tuple, win_box: tuple, scr_h: int,
             stretch: bool = True, scr_w: int = 0) -> bytes | None:
    """The strip cut to the window's title line (icon + title text, a small margin), as
    PNG: what the model is shown. Cut tight so it can be enlarged x3: the whole bar
    of a wide window (1200+ px) could not be, and the toolbar under a short title
    bar is left out. None when it cannot be cut. stretch=False keeps the grey levels
    (to measure the title's contrast: autocontrast would turn a greyed title black)."""
    try:
        im = _image(strip, stretch)
        ox, oy = origin
        x0, y0, x1, _ = win_box
        box = (max(0, x0 - ox), max(0, y0 - oy - LINE_PAD),
               min(im.width, x1 - ox), min(im.height, y0 - oy + round(TITLE_H * scr_h)))
        if box[2] - box[0] < 16 or box[3] - box[1] < 8:
            return None
        part = im.crop(box)
        line = _title_line(part, _min_top(win_box, oy + box[1], scr_w, scr_h))
        if line:
            part = part.crop((max(0, line[0] - LINE_PAD), max(0, line[1] - LINE_PAD),
                              min(part.width, line[2] + LINE_PAD),
                              min(part.height, line[3] + LINE_PAD)))
        out = BytesIO()
        part.save(out, format="PNG")
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def next_line_top(strip: bytes, origin: tuple, win_box: tuple, scr_h: int,
                  scr_w: int = 0) -> int | None:
    """Screen y of the top of the line of text right UNDER the one taken for the
    title (see _title_line skip), or None: where the window's own title line is when
    the model's box began on a row of the window behind it."""
    try:
        im = _image(strip)
        ox, oy = origin
        x0, y0, x1, _ = win_box
        box = (max(0, x0 - ox), max(0, y0 - oy - LINE_PAD),
               min(im.width, x1 - ox), min(im.height, y0 - oy + round(TITLE_H * scr_h)))
        if box[2] - box[0] < 16 or box[3] - box[1] < 8:
            return None
        line = _title_line(im.crop(box), _min_top(win_box, oy + box[1], scr_w, scr_h), skip=1)
        return None if line is None else oy + box[1] + line[1]
    except Exception:  # noqa: BLE001
        return None


def bar_line(strip: bytes, origin: tuple, win_box: tuple, scr_h: int,
             scr_w: int = 0) -> tuple | None:
    """(x0, y0, x1, y1) on the SCREEN of the window's title line (icon + title text),
    or None: where a click brings that window up."""
    try:
        im = _image(strip)
        ox, oy = origin
        x0, y0, x1, _ = win_box
        box = (max(0, x0 - ox), max(0, y0 - oy - LINE_PAD),
               min(im.width, x1 - ox), min(im.height, y0 - oy + round(TITLE_H * scr_h)))
        if box[2] - box[0] < 16 or box[3] - box[1] < 8:
            return None
        line = _title_line(im.crop(box), _min_top(win_box, oy + box[1], scr_w, scr_h))
        if not line:
            return None
        return (ox + box[0] + line[0], oy + box[1] + line[1],
                ox + box[0] + line[2], oy + box[1] + line[3])
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Template:
    image: object        # PIL "L" image of the icon + title text
    ox: int              # its offset from the window box's top left
    oy: int
    title: str           # the title to report when it is seen again
    screen: tuple        # screen size it was learnt on


def _ink_box(im) -> tuple | None:
    """Tight box (in `im`) of the columns / rows that carry contrast."""
    w, h = im.size
    px = im.load()
    cols = [x for x in range(w)
            if max(px[x, y] for y in range(h)) - min(px[x, y] for y in range(h)) >= INK]
    rows = [y for y in range(h)
            if max(px[x, y] for x in range(w)) - min(px[x, y] for x in range(w)) >= INK]
    if not cols or not rows:
        return None
    return cols[0], rows[0], min(cols[-1] + 1, cols[0] + TEMPLATE_MAX_W), rows[-1] + 1


def _title_line(im, min_top: int = 0, skip: int = 0) -> tuple | None:
    """Box of the first line of ink from the top (the title: icon + text), not what
    lies under it (a toolbar inside a tall strip). Rows with a gap of up to
    LINE_GAP px still belong to the line (kanji strokes). skip=1: the line of text
    AFTER that one (0.6.5: a box starting ~20 px too high puts a text row of the
    window behind first - run 10, 「商品名」 read as the title of 「更新」)."""
    w, h = im.size
    px = im.load()
    ink = []
    for y in range(h):          # a vertical border alone (1-2 px a row) is not text
        row = [px[x, y] for x in range(w)]
        base = max(set(row), key=row.count)
        ink.append(sum(1 for v in row if abs(v - base) >= INK) >= ROW_INK_PX)
    def line_from(start: int) -> tuple | None:
        top = next((y for y in range(start, h) if ink[y]), None)
        if top is None:
            return None
        bottom, gap = top, 0
        for y in range(top, h):
            if ink[y]:
                bottom, gap = y, 0
            else:
                gap += 1
                if gap > LINE_GAP:
                    break
        return top, bottom

    found = line_from(min(min_top, h)) or line_from(0)
    if found is None:
        return None
    # A line too short for text (a border, or the bottom of the bar of the window
    # just above: cascaded windows ~20 px apart, 2026-12-06) is passed over when a
    # line of text follows it.
    def text_from(start: int) -> tuple | None:
        found = line_from(start)
        first = found
        while found is not None and found[1] - found[0] + 1 < ROW_MIN_H:
            found = line_from(found[1] + 1)
        return found if found is not None else first

    found = text_from(found[0])
    for _ in range(skip):
        if found is None or found[1] + 1 >= h:
            return None
        nxt = text_from(found[1] + 1)
        if nxt is None or nxt[1] - nxt[0] + 1 < ROW_MIN_H:
            return None
        found = nxt
    if found is None:
        return None
    top, bottom = found
    line = im.crop((0, top, w, bottom + 1))
    lp = line.load()
    values = [lp[x, y] for y in range(line.height) for x in range(w)]
    bg = max(set(values), key=values.count)       # the bar's own colour
    cols = [x for x in range(w)
            if any(abs(lp[x, y] - bg) >= INK for y in range(line.height))]
    if not cols:
        return None
    left = right = cols[0]
    for x in cols[1:]:                    # stop at the first wide gap: the title ends there
        if x - right > COL_GAP:
            break
        right = x
    return left, top, min(right + 1, left + TEMPLATE_MAX_W), bottom + 1


ROW_INK_PX = 6          # a row holds text when this many pixels stand out (a border: 1-2)
ROW_MIN_H = 6           # a text line is at least this tall (a horizontal border is 1-2 px)


def text_rows(data: bytes) -> list:
    """(y0, y1) of the lines of text in an image, top to bottom. Vertical borders
    and horizontal edge lines are not text."""
    try:
        im = _image(data)
    except Exception:  # noqa: BLE001
        return []
    w, h = im.size
    px = im.load()
    ink = []
    for y in range(h):
        row = [px[x, y] for x in range(w)]
        base = max(set(row), key=row.count)
        ink.append(sum(1 for v in row if abs(v - base) >= INK) >= ROW_INK_PX)
    rows, start, end, gap = [], None, 0, 0
    for y in range(h + 1):
        if y < h and ink[y]:
            if start is None:
                start = y
            end, gap = y, 0
        elif start is not None:
            gap += 1
            if gap > LINE_GAP or y == h:
                if end + 1 - start >= ROW_MIN_H:
                    rows.append((start, end + 1))
                start, gap = None, 0
    return rows


ICON_GAP = 5            # px of blank columns between a window's icon and its title text


def bar_contrast(bar: bytes) -> int | None:
    """How strongly the title text stands out of its bar (0..255), the icon left
    out. Windows draws the title of the ACTIVE window dark (light theme) or white
    (dark theme), and greys out the others: Steel Office Sim measured 255 active /
    ~120-140 inactive (2026-12-05). None when there is no text."""
    try:
        from PIL import Image
        im = Image.open(BytesIO(bar)).convert("L")       # no autocontrast: grey must stay grey
    except Exception:  # noqa: BLE001
        return None
    w, h = im.size
    px = im.load()
    values = [px[x, y] for y in range(h) for x in range(w)]
    if not values:
        return None
    bg = max(set(values), key=values.count)
    cols = [x for x in range(w) if any(abs(px[x, y] - bg) >= INK // 2 for y in range(h))]
    if not cols:
        return None
    clusters, start, prev = [], cols[0], cols[0]
    for x in cols[1:]:
        if x - prev > ICON_GAP:
            clusters.append((start, prev + 1))
            start = x
        prev = x
    clusters.append((start, prev + 1))
    if len(clusters) > 1 and clusters[0][1] - clusters[0][0] <= 1.6 * h:
        clusters = clusters[1:]                           # the icon
    x0, x1 = clusters[0][0], clusters[-1][1]
    diffs = sorted(abs(px[x, y] - bg) for y in range(h) for x in range(x0, x1))
    return diffs[int(0.99 * (len(diffs) - 1))]


def _band_diff(a, b) -> float:
    """The worst column band of |a - b| (0..255); a and b have one size."""
    from PIL import Image, ImageChops
    diff = ImageChops.difference(a, b)
    bands = diff.resize((max(1, a.width // BAND_W), 1), resample=Image.BOX)
    return max(bands.tobytes())


class TitleMemory:
    """What the title bars of accepted windows look like, per allowed entry."""

    def __init__(self):
        self._by_entry: dict = {}
        self._places: dict = {}      # entry -> (title, bar point, window box, screen)

    def remember_place(self, entry: str, title: str, point: tuple, box: tuple,
                       screen: tuple) -> None:
        """Where this window's title line was last seen (a click there raises it)."""
        self._places[entry] = (title, tuple(point), tuple(box), tuple(screen))

    def forget_place(self, target: str) -> None:
        """A click on the place remembered for `target` did not raise it."""
        for entry in [e for e, (title, *_rest) in self._places.items()
                      if e == target or window_allowed(title, [target], loose=False)]:
            del self._places[entry]

    def places_for(self, target: str, screen: tuple) -> list:
        """(entry, point, box) of the windows last seen that are `target`."""
        out = []
        for entry, (title, point, box, scr) in self._places.items():
            if scr == tuple(screen) and (entry == target or window_allowed(title, [target],
                                                                           loose=False)):
                out.append((entry, point, box))
        return out

    def has(self, entry: str, screen: tuple) -> bool:
        return any(t.screen == screen for t in self._by_entry.get(entry, []))

    def learn(self, entry: str, title: str, strip: bytes, origin: tuple, win_box: tuple,
              screen: tuple) -> bool:
        """Keep the icon + title text of this window's bar. False when no title text
        could be cut out (an empty bar)."""
        try:
            im = _mask(strip)
        except Exception:  # noqa: BLE001
            return False
        ox, oy = origin
        x0, y0, x1, _ = win_box
        scr_w, scr_h = screen
        bar = (max(0, x0 - ox), max(0, y0 - oy),
               min(im.width, x1 - ox - round(BUTTONS_W * scr_w)),
               min(im.height, y0 - oy + round(TITLE_H * scr_h)))
        if bar[2] - bar[0] < 24 or bar[3] - bar[1] < 8:
            return False
        part = im.crop(bar)
        ink = _title_line(part, _min_top(win_box, oy + bar[1], scr_w, scr_h))
        if ink is None or ink[2] - ink[0] < 12:
            return False
        tpl = part.crop(ink)
        kept = self._by_entry.setdefault(entry, [])
        kept.insert(0, Template(tpl, bar[0] + ink[0] - (x0 - ox), bar[1] + ink[1] - (y0 - oy),
                                title, tuple(screen)))
        del kept[PER_ENTRY:]
        return True

    def find(self, strip: bytes, origin: tuple, win_box: tuple, screen: tuple) -> tuple | None:
        """(entry it was learnt under, title) of a learnt title bar that this strip
        shows, pixel for pixel (a small shift allowed: the model's box moves a
        little), or None. Every learnt bar is tried, whatever list it was learnt
        with (a `wait` learns under its target.window, the session under its
        allowed_windows): the caller decides whether that title is allowed now."""
        try:
            im = _mask(strip)
        except Exception:  # noqa: BLE001
            return None
        ox, oy = origin
        x0, y0 = win_box[0] - ox, win_box[1] - oy
        best = None
        for entry, kept in self._by_entry.items():
            for t in kept:
                if t.screen != tuple(screen):
                    continue
                score = _best_offset(im, t, x0, y0)
                if score is not None and score <= BAND_MAX and (best is None or score < best[0]):
                    best = (score, entry, t.title)
        return (best[1], best[2]) if best else None


def _best_offset(im, t: Template, x0: int, y0: int) -> float | None:
    """Smallest band difference of template t placed around where it should be."""
    tw, th = t.image.size
    best = None
    for dy in range(-PAD_Y, PAD_Y + 1):
        y = y0 + t.oy + dy
        if y < 0 or y + th > im.height:
            continue
        for dx in range(-PAD_X, PAD_X + 1):
            x = x0 + t.ox + dx
            if x < 0 or x + tw > im.width:
                continue
            score = _band_diff(t.image, im.crop((x, y, x + tw, y + th)))
            if best is None or score < best:
                best = score
                if best == 0:
                    return 0.0
    return best


# --- asking the model about the strip ----------------------------------------------

def choice_prompt(allowed: list) -> str:
    names = "\n".join(f"{i}. {e}" for i, e in enumerate(allowed, 1))
    return ("The image is the TITLE BAR of one window (enlarged). Copy its title text exactly, "
            "character by character (Japanese / Vietnamese as shown). Then say which name in "
            "this list it is; '*' in a name stands for any text. Pick a number only when the "
            "title really is that name, else 0.\n" + names +
            '\nAnswer with ONLY JSON: {"title": "...", "choice": <number>}')


def parse_choice(text: str | None, allowed: list) -> tuple:
    """(title, chosen entry or None) from the model's answer to choice_prompt."""
    title, choice = "", None
    raw = text or ""
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        try:
            data = json.loads(raw[start:end + 1])
        except ValueError:
            data = None
        if isinstance(data, dict):
            title = str(data.get("title") or "").strip()[:200]
            n = data.get("choice")
            if isinstance(n, str) and re.fullmatch(r"\d+", n.strip()):
                n = int(n)
            if isinstance(n, int) and 1 <= n <= len(allowed):
                choice = allowed[n - 1]
    if echoed(title, allowed):
        return "", None
    return title, choice


def echoed(title: str, allowed: list) -> bool:
    """The model copied a name of the list instead of reading the bar: live 2026-12-05
    a YouTube window's bar came back as '受発注*入力*' and was taken for that screen.
    A title never has '*' inside it (only Notepad's leading 'unsaved' mark)."""
    t = (title or "").strip()
    if not t:
        return False
    if any(isinstance(e, str) and "*" in e and t == e.strip() for e in allowed):
        return True
    return "*" in t.lstrip("*")


def decide(title: str, choice: str | None, allowed: list) -> str | None:
    """The allowed entry this title bar is, or None. The title as read must match an
    entry (the usual rules); or the model chose an entry AND the reading shows at
    least CHOICE_MIN of that entry's fixed text, in order (one or two kanji misread:
    '受完/却同時入力' for '受発注*入力*' -> 0.6)."""
    entry = window_allowed(title, allowed) if title else None
    if entry:
        return entry
    if choice and entry_coverage(choice, title) >= CHOICE_MIN:
        return choice
    return None


def reported(entry: str, title: str) -> str:
    """The window name to report: the entry itself when it is a plain name (it is
    the real title, exactly), else the title as read."""
    return entry if "*" not in entry else title


__all__ = ["TitleMemory", "strip_box", "bar_part", "next_line_top", "choice_prompt", "parse_choice", "decide",
           "reported", "title_key", "text_rows"]
