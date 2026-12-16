"""scan_form (2026-12-05): where the boxes of a window are, from its picture alone.

No model and no text reading: lines, rectangles, colours. AgentOffice reads the labels
and decides which box is which field (docs/linux-agent-scan-form-design.md §4).

All sizes are native screen pixels (1920x1080 at 100 %). Pure functions on images
(PNG / JPEG bytes or numpy arrays); no I/O.

  detect(png)                 -> Scan: components, grids, fingerprint
  find_window(gray, approx)   -> the window frame and its client area in a picture
  locate(frame, thumb, ...)   -> where a scanned window is now on a (scaled) screenshot
  verify_patch(old, new, ...) -> a box still looks as when scanned (else map_stale)
  form_changes(a, b, ...)     -> what changed outside the boxes an action touches
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import cv2
import numpy as np

# --- lines -----------------------------------------------------------------------
DARK_STEP = 10        # a line pixel is this much darker than a pixel 2 px across it
LINE_H = 10           # px: a horizontal line at least this long (a 13 px check box has one)
LINE_V = 10           # px: a vertical line at least this long
SAT_S, SAT_V = 90, 60  # HSV: a coloured pixel (labels, headers)
# --- boxes -------------------------------------------------------------------------
MIN_W, MIN_H = 8, 8
MAX_H = 80            # taller: a group area, not a box
MAX_W_SHARE = 0.6     # wider than this share of the window: a group area
RECT_FILL = 0.9       # a free region fills its bounding box this much (holes filled)
LIGHT = 245           # an input's inside (median grey) at least this light
DARK = 150            # a filled block's inside at most this dark
GRADIENT = 8          # top vs bottom of a box differ this much: a raised button
SQUARE = (9, 16)      # a check box / radio button side (a 20 px value box is an input)
MAX_COMPONENTS = 400
SEL_H = (8, 30)       # selected text in a field / cell: a block of ONE colour this tall,
SEL_MIN_W = 4         # ... at least this wide (one selected digit: 6 px),
SEL_SOLID = 0.45      # ... this much of it that colour (the rest: the white glyphs),
SEL_EDGE = 0.9        # ... its outermost rows and columns that full (a kanji: 0.2-0.7),
SEL_RING = 2          # ... two opposite sides of it light for this many px,
SEL_FRAME = 6         # ... a border line within this many px above and below it,
SEL_SEED = 30         # ... and its colour on at least this many pixels of the window
SEL_TOL = 12          # max channel difference to the block's colour
# --- tables ------------------------------------------------------------------------
HEADER_SHARE = 0.5    # a table header spans at least this share of the window width
HEADER_BLOCKS = 6
JOIN_GAP = 3          # px between blocks of one header
ROW_LINE_SHARE = 0.5  # a horizontal line across this share of a table splits its rows
PART_LINE_SHARE = 0.7  # a vertical line down this share of a cell splits it
TIER_SHARE = 0.8      # a header tier is covered by its cells across this share of the table
ROW_LINE_DARK = 45    # grey levels under the table body's: a line that ends a row (0.6.7)
SHIFT_MIN = 0.98      # a strip of the table body found in the scan before this well (0.6.8),
SHIFT_UNIQUE = 0.05   # ... this much better than anywhere else (rows that look alike),
SHIFT_VOTES = 2       # ... by at least this many strips agreeing on one shift (±1 px)
SHIFT_SNAP = 4        # px: a row line of the scan before, moved, on a line of this picture
ROW0_TOL = 4          # px: the first row starts this close under the header
SAME_PIXELS = 0.97    # share of a region's pixels within SAME_GREY: "it did not change"
SAME_GREY = 12
CUT_TOL = 2           # px: cuts of one column in different rows at the same place
# --- anchoring / checking -------------------------------------------------------
LOCATE_MIN = 0.8      # template score for "the scanned window is there"
VERIFY_MIN = 0.8      # edge agreement for "the box still looks as scanned"
VERIFY_SEARCH = 6     # px the box may have moved since the window was located
VALUE_SHAPES = frozenset({"input_box", "dropdown", "grid_cell", "small_square", "radio"})
# --- check boxes, option buttons, grey labels, flat buttons (0.6.1, AgentOffice report
# run 4 of 2026-12-06: the 更新 dialog of Steel Office Sim) -------------------------
SCANNER_VERSION = "0.6.5"   # result.form.scanner: the rules changed -> the fingerprint too (0.6.5: labels by borders)
TICK_MARK = (0.04, 0.5)   # light share inside a FILLED square: the white ✓ of a ticked box
TICK_INK = (0.12, 0.6)    # dark share inside a LIGHT box: a drawn ✓ / dot (classic theme)
CLEAR_INK = 0.03          # ... at most this: an empty box
EDGE_ON, EDGE_OFF = 70, 45  # border / fill darker than the background by: >= enabled,
                          # <= disabled (greyed); between: asked (look "unsure")
STRAIGHT = 0.55           # share of a square's sides in its border colour (a circle: ~0.4)
FAINT = 40                # grey text: this much darker than the background (dark text: < 110)
GREY_FILL = 0.6           # ... filling at most this share of its box (a grey bar: all of it)
BUTTON_MIN_H = 22         # a flat grey box this tall with centred text is a button (a status
                          # bar pane - 'NUM', 16 px - is not)


class ScanError(Exception):
    """The window cannot be scanned (empty, too many boxes, unreadable image)."""


@dataclass
class Component:
    shape: str
    box: tuple                    # (x, y, w, h)
    row: int = 0
    id: int = 0
    look: list = field(default_factory=list)
    inner: list = field(default_factory=list)
    grid: dict | None = None
    doubt: list = field(default_factory=list)   # what the pixels left unsure ("state",
                                                # "disabled"): asked of the model, not wired
    role: dict | None = None      # what the vision model says it is (executor/roles.py):
                                  # {"kind", "agrees", "enabled", "checked"}; never in the
                                  # fingerprint

    def wire(self) -> dict:
        out = {"id": self.id, "shape": self.shape, "box": [int(v) for v in self.box],
               "row": self.row}
        if self.look:
            out["look"] = list(self.look)
        if self.inner:
            out["inner"] = list(self.inner)
        if self.grid is not None:
            out["grid"] = dict(self.grid)
        if self.role is not None:
            out["role"] = dict(self.role)
        return out


@dataclass
class Scan:
    components: list
    grids: list
    fingerprint: str
    size: tuple                   # (w, h) of the picture scanned
    notes: list = field(default_factory=list)   # what was doubted / dropped (geometry only)


@dataclass
class Prior:
    """The scan before of the same window (options.map_id): the frame of a form does
    not change while values are typed, so its table header and the parts of its
    cells are known from there when the new picture is ambiguous."""
    gray: np.ndarray              # its client area, grey
    grids: list
    components: list


# --- pictures ------------------------------------------------------------------------

def decode(data) -> np.ndarray:
    """BGR array of PNG / JPEG bytes (or the array itself). Raises ScanError."""
    if isinstance(data, np.ndarray):
        return data if data.ndim == 3 else cv2.cvtColor(data, cv2.COLOR_GRAY2BGR)
    arr = np.frombuffer(data or b"", np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR) if arr.size else None
    if img is None:
        raise ScanError("unreadable image")
    return img


def encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ScanError("cannot encode PNG")
    return buf.tobytes()


def gray_of(data) -> np.ndarray:
    if isinstance(data, np.ndarray) and data.ndim == 2:
        return data
    return cv2.cvtColor(decode(data), cv2.COLOR_BGR2GRAY)


def line_masks(gray: np.ndarray, blocked: np.ndarray | None = None) -> tuple:
    """(horizontal, vertical) masks of thin dark lines: a pixel darker by DARK_STEP
    than one 2 px across, in runs of LINE_H / LINE_V (1 px gaps closed)."""
    g = gray.astype(np.int16)
    pad = np.pad(g, 2, mode="edge")
    up, dn = pad[:-4, 2:-2], pad[4:, 2:-2]
    lf, rt = pad[2:-2, :-4], pad[2:-2, 4:]
    h = ((up - g >= DARK_STEP) | (dn - g >= DARK_STEP)).astype(np.uint8)
    v = ((lf - g >= DARK_STEP) | (rt - g >= DARK_STEP)).astype(np.uint8)
    if blocked is not None:
        h[blocked > 0] = 0
        v[blocked > 0] = 0
    h = cv2.morphologyEx(h, cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8))
    v = cv2.morphologyEx(v, cv2.MORPH_CLOSE, np.ones((3, 1), np.uint8))
    h = cv2.morphologyEx(h, cv2.MORPH_OPEN, np.ones((1, LINE_H), np.uint8))
    v = cv2.morphologyEx(v, cv2.MORPH_OPEN, np.ones((LINE_V, 1), np.uint8))
    return h, v


def _coloured(img: np.ndarray) -> np.ndarray:
    """Large coloured areas (labels, header cells, a selected toggle) - not coloured
    text, whose 1-2 px strokes the opening removes."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    sat = ((hsv[..., 1] > SAT_S) & (hsv[..., 2] > SAT_V)).astype(np.uint8)
    return cv2.morphologyEx(sat, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))


def _background(gray: np.ndarray, comps: list | None = None) -> int:
    """The window's own background grey: the commonest value outside every box (the
    insides of white fields would win otherwise)."""
    keep = np.ones_like(gray, dtype=bool)
    for c in comps or []:
        x, y, w, h = c.box
        keep[y:y + h, x:x + w] = False
    values = gray[keep] if keep.any() else gray.ravel()
    return int(np.argmax(np.bincount(values, minlength=256)))


# --- detect ----------------------------------------------------------------------------

def detect(data, prior: Prior | None = None) -> Scan:
    """Every box of a window's client area (see the module doc). Raises ScanError.
    `prior`: the scan before of the same window - see _grids."""
    img = decode(data)
    h_img, w_img = img.shape[:2]
    if w_img < 40 or h_img < 30:
        raise ScanError(f"window too small ({w_img}x{h_img})")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if int(gray.max()) - int(gray.min()) < 20:
        raise ScanError("the window looks empty (one colour)")
    img = _erase_selections(img, gray)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sat = _coloured(img)
    hl, vl = line_masks(gray, sat)
    comps = _boxes(img, gray, hl, vl, sat)
    comps += _blocks(gray, sat, comps)
    comps += _ticked(gray, sat, comps)
    comps = _dedupe(comps)
    _toggle_groups(gray, comps)
    if prior is not None and prior.gray.shape != gray.shape:
        prior = None                                  # another size: not the same frame
    notes: list = []
    left_out: list = []
    grids, comps = _grids(img, gray, hl, vl, comps, prior, notes, left_out)
    comps += _text_runs(gray, comps, grids + [{"box": list(a)} for a in left_out], sat)
    if not comps:
        raise ScanError("no box found")
    if len(comps) > MAX_COMPONENTS:
        raise ScanError(f"{len(comps)} boxes (over {MAX_COMPONENTS})")
    number(comps)
    return Scan(comps, grids, fingerprint(comps), (w_img, h_img), notes)


def _erase_selections(img: np.ndarray, gray: np.ndarray) -> np.ndarray:
    """The text selected in a field or a table cell (after Enter the software selects
    the next field's value: '00000402', 'チャンネル アナアケ', a lone '0' - white on a
    blue block) painted over with the field's own colour, on a copy. Its edges made
    lines inside the field: the field was lost (live 2026-12-05, 得意先, ミルシート) or,
    in a table, the block became a header tier and the rows moved down by one line
    (AgentOffice run 1, 2026-12-05: ロットNO typed into 注文NO).

    Each colour of the window is looked at on its own: a selection touching the
    focused row's light-blue border and the header's teal is still a block of its
    own colour. A selection is such a block that
      - is SEL_H tall, solid (SEL_SOLID) and full along its outer edge (SEL_EDGE) -
        a coloured kanji is not;
      - is light on two opposite sides (it lies inside a field / cell) - labels and
        option buttons sit on the grey background;
      - has a border line close above and below it (SEL_FRAME): it is inside a
        framed box - a coloured button on a white page is not."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    raw = (hsv[..., 1] > SAT_S) & (hsv[..., 2] > SAT_V)
    if not raw.any():
        return img
    h_img, w_img = gray.shape
    ys, xs = np.nonzero(raw)
    pix = img[ys, xs].astype(np.int16)
    q = pix // 8
    counts = np.bincount((q[:, 0] * 1024 + q[:, 1] * 32 + q[:, 2]).astype(np.int64),
                         minlength=32768)
    seeds = [np.array([c // 1024, c // 32 % 32, c % 32], np.int16)
             for c in np.argsort(-counts) if counts[c] >= SEL_SEED]
    framed = (gray < LIGHT) | raw                     # lines: anything not white (a light
                                                      # 238 grey between sub-rows too)
    r = SEL_RING
    out, done = None, []
    for seed in seeds:
        sel = np.abs(pix - (seed * 8 + 4)).max(axis=1) <= SEL_TOL
        mask = np.zeros((h_img, w_img), np.uint8)
        mask[ys[sel], xs[sel]] = 1
        closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
        for i in range(1, n):
            x, y, w, h, _a = (int(v) for v in stats[i])
            if not (SEL_H[0] <= h <= SEL_H[1]) or w < SEL_MIN_W:
                continue
            if x < SEL_FRAME or y < SEL_FRAME or x + w + r > w_img or y + h + SEL_FRAME > h_img:
                continue
            if (x, y, w, h) in done:
                continue
            block = mask[y:y + h, x:x + w]
            if block.mean() < SEL_SOLID:
                continue                              # coloured text, not a block
            edge = np.concatenate([block[0], block[-1], block[:, 0], block[:, -1]])
            if edge.mean() < SEL_EDGE:
                continue                              # a glyph's outline is not straight
            sides = {"top": (slice(y - r, y), slice(x, x + w)),
                     "bottom": (slice(y + h, y + h + r), slice(x, x + w)),
                     "left": (slice(y, y + h), slice(x - r, x)),
                     "right": (slice(y, y + h), slice(x + w, x + w + r))}
            light = {k: float(np.median(gray[s])) >= LIGHT for k, s in sides.items()}
            pairs = [p for p in (("top", "bottom"), ("left", "right"))
                     if light[p[0]] and light[p[1]]]
            if not pairs:
                continue
            above = framed[y - SEL_FRAME:y, x:x + w].any(axis=0).mean()
            below = framed[y + h:y + h + SEL_FRAME, x:x + w].any(axis=0).mean()
            if above < 0.9 or below < 0.9:
                continue                              # not inside a framed box
            if out is None:
                out = img.copy()
            fill = np.concatenate([img[sides[k]].reshape(-1, 3) for p in pairs for k in p])
            out[y:y + h, x:x + w] = np.median(fill, axis=0).astype(np.uint8)
            done.append((x, y, w, h))
    return img if out is None else out


def _boxes(img, gray, hl, vl, sat) -> list:
    """Regions enclosed by lines (or by coloured blocks) that are rectangles."""
    h_img, w_img = gray.shape
    # Thickened by 1 px: at a corner next to a dark label the border pixel is not
    # darker than both sides and the line breaks (live 2026-12-05) - the inside then
    # leaks into the background.
    walls = cv2.dilate((hl | vl | sat).astype(np.uint8), np.ones((3, 3), np.uint8))
    free = (walls == 0).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(free, connectivity=4)
    out = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if w < MIN_W - 4 or h < MIN_H - 4 or h > MAX_H or w > MAX_W_SHARE * w_img:
            continue
        if x == 0 or y == 0 or x + w >= w_img or y + h >= h_img:
            continue                                 # cut by the picture's edge
        mask = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
        if area < RECT_FILL * w * h:
            # Holes (text) do not count, notches (a button inside) do.
            filled = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            cnts, _ = cv2.findContours(filled, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts or max(cv2.contourArea(c) for c in cnts) < RECT_FILL * w * h:
                continue
        inside = gray[y:y + h, x:x + w][mask > 0]
        med = int(np.median(inside)) if inside.size else 0
        if med <= DARK:
            continue                                 # dark blocks come from _blocks
        # the border line around the region belongs to the box
        box = _snap(gray, (x - 2, y - 2, w + 4, h + 4), med)
        shape, look, inner = _classify(img, gray, box, med)
        doubt: list = []
        if shape in ("small_square", "radio"):
            look, doubt = _toggle_look(gray, box)
        if shape:
            out.append(Component(shape, box, look=look, inner=inner, doubt=doubt))
    return out


def _snap(gray, box, inside: int) -> tuple:
    """Each side of a box moved (±1 px) onto its border line: the darkest line there
    that is darker than the inside."""
    h_img, w_img = gray.shape
    x, y, w, h = box
    x0, y0, x1, y1 = x, y, x + w - 1, y + h - 1

    def col(xx):
        return float(gray[y0 + 2:y1 - 1, xx].mean()) if 0 <= xx < w_img and y1 - y0 > 3 else 999.0

    def row(yy):
        return float(gray[yy, x0 + 2:x1 - 1].mean()) if 0 <= yy < h_img and x1 - x0 > 3 else 999.0
    out = []
    for edge, fn in ((x0, col), (y0, row), (x1, col), (y1, row)):
        best, val = edge, fn(edge)
        for d in (-1, 1):
            v = fn(edge + d)
            if v < val - 1:
                best, val = edge + d, v
        out.append(best if val <= inside - 10 else edge)
    x0, y0, x1, y1 = out
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w_img - 1, x1), min(h_img - 1, y1)
    return (x0, y0, x1 - x0 + 1, y1 - y0 + 1)


def _classify(img, gray, box, med) -> tuple:
    x, y, w, h = box
    core = gray[y + 1:y + h - 1, x + 1:x + w - 1]
    if core.size == 0:
        return None, [], []
    look, inner = [], []
    if SQUARE[0] <= w <= SQUARE[1] and SQUARE[0] <= h <= SQUARE[1] and abs(w - h) <= 3:
        corners = [gray[y, x], gray[y, x + w - 1], gray[y + h - 1, x], gray[y + h - 1, x + w - 1]]
        edge_mid = gray[y, x + w // 2]
        round_ = all(abs(int(c) - int(edge_mid)) > 30 for c in corners)
        # Windows 11 rounds a check box's corners too: a square's sides stay straight
        # in the border's colour over most of their length, a circle's do not.
        if round_ and _straight(gray, box) >= STRAIGHT:
            round_ = False
        return ("radio" if round_ else "small_square"), look, inner
    if h >= 6:
        third = max(1, core.shape[0] // 4)
        top, bottom = float(core[:third].mean()), float(core[-third:].mean())
    else:
        top = bottom = float(core.mean())
    if med >= LIGHT:
        shape = "input_box"
        part = _right_part(gray, box)
        if part == "calendar":
            inner = ["calendar_button"]
            if _clusters(gray, box) >= 3:
                inner = ["date_parts", "calendar_button"]
        elif part == "dropdown":
            shape = "dropdown"
        return shape, look, inner
    if abs(top - bottom) >= GRADIENT:
        return "raised_button", look, inner
    if med >= 200 and h >= BUTTON_MIN_H and _centred_text(gray, box):
        return "raised_button", look, inner        # a flat (Windows 11) button
    if med >= 200:
        return "input_box", ["grey"], inner
    return "raised_button", look, inner


def _straight(gray, box) -> float:
    """Share of the top and left sides of a small box drawn in the colour of their
    middle (min of the two)."""
    x, y, w, h = box
    top = gray[y, x:x + w].astype(int)
    left = gray[y:y + h, x].astype(int)
    return min(float(np.mean(np.abs(top - int(gray[y, x + w // 2])) <= 20)),
               float(np.mean(np.abs(left - int(gray[y + h // 2, x])) <= 20)))


def _ring_bg(gray, box) -> int:
    """The grey just around a box (2 px out): the background it sits on."""
    x, y, w, h = box
    hh, ww = gray.shape
    parts = []
    if y - 2 >= 0:
        parts.append(gray[y - 2, max(0, x):min(ww, x + w)])
    if y + h + 1 < hh:
        parts.append(gray[y + h + 1, max(0, x):min(ww, x + w)])
    if x - 2 >= 0:
        parts.append(gray[max(0, y):min(hh, y + h), x - 2])
    if x + w + 1 < ww:
        parts.append(gray[max(0, y):min(hh, y + h), x + w + 1])
    parts = [p for p in parts if p.size]
    return int(np.median(np.concatenate(parts))) if parts else 240


def _enabled(contrast: int, look: list, doubt: list) -> None:
    if contrast <= EDGE_OFF:
        look.append("disabled")
    elif contrast < EDGE_ON:
        doubt.append("disabled")


def _toggle_look(gray, box) -> tuple:
    """(look, doubt) of a check box / option button with a light inside: "checked"
    (a ✓ or dot drawn in it) or "unchecked", plus "disabled" when its border is
    faint (greyed: 204 on 240, an enabled one 118). What the pixels cannot tell
    goes into doubt (the pixel guess stays in look)."""
    x, y, w, h = box
    look, doubt = [], []
    core = gray[y + 2:y + h - 2, x + 2:x + w - 2]
    if core.size:
        inside = int(np.percentile(core, 90))
        ink = float((core.astype(int) < inside - 60).mean())
        if ink <= CLEAR_INK:
            look.append("unchecked")
        elif TICK_INK[0] <= ink <= TICK_INK[1]:
            look.append("checked")
        else:
            look.append("checked" if ink > TICK_INK[1] else "unchecked")
            doubt.append("state")
    edge = int(np.median(gray[y, x + 3:max(x + 4, x + w - 3)]))
    _enabled(_ring_bg(gray, box) - edge, look, doubt)
    return look, doubt


def _ticked(gray, sat, have: list) -> list:
    """Ticked check boxes drawn FILLED (Windows 11: an accent square with a white
    ✓): no light inside to find as a box, and too small for _blocks - they were
    glued to their label as text (AgentOffice run 4, 出荷票 / Perless…). A square
    blob of SQUARE size, its outer ring all ink, a light mark of TICK_MARK share
    inside (a kanji's outline like 国 is mostly light inside)."""
    hh, ww = gray.shape
    bg = _background(gray, have)
    mask = ((gray.astype(int) < bg - FAINT) | (sat > 0)).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, _a = (int(v) for v in stats[i])
        if not (SQUARE[0] <= w <= SQUARE[1] and SQUARE[0] <= h <= SQUARE[1] and abs(w - h) <= 2):
            continue
        if x < 1 or y < 1 or x + w >= ww or y + h >= hh:
            continue
        reg = lab[y:y + h, x:x + w] == i
        ring = np.concatenate([reg[0, 2:-2], reg[-1, 2:-2], reg[2:-2, 0], reg[2:-2, -1]])
        if ring.size == 0 or ring.mean() < 0.9:
            continue
        fill = int(np.median(gray[y:y + h, x:x + w][reg]))
        core = gray[y + 2:y + h - 2, x + 2:x + w - 2]
        light = float((core.astype(int) >= fill + 60).mean()) if core.size else 0.0
        if not TICK_MARK[0] <= light <= TICK_MARK[1]:
            continue
        box = (x, y, w, h)
        if any(_iou(box, c.box) > 0.5 for c in have):
            continue
        look, doubt = ["checked"], []
        _enabled(_ring_bg(gray, box) - fill, look, doubt)
        out.append(Component("small_square", box, look=look, doubt=doubt))
    return out


def _ink(gray_part: np.ndarray) -> np.ndarray:
    return (gray_part < 110).astype(np.uint8)


def _right_part(gray, box) -> str | None:
    """What sits at the right end inside a light box: 'calendar' (■▾ of a date
    field), 'dropdown' (a ▾ / ⌄ mark), or None."""
    x, y, w, h = box
    if w < 30:
        return None
    zone = gray[y + 2:y + h - 2, x + w - 20:x + w - 2]
    ink = _ink(zone)
    if ink.sum() < 6:
        return None
    n, lab, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    solid = tri = False
    for i in range(1, n):
        cx, cy, cw, ch, area = (int(v) for v in stats[i])
        if 3 <= cw <= 10 and 3 <= ch <= 10 and area >= 0.7 * cw * ch and abs(cw - ch) <= 2:
            solid = True
        if 4 <= cw <= 12 and 2 <= ch <= 8:
            rows = [np.flatnonzero(lab[cy + r, cx:cx + cw] == i) for r in range(ch)]
            spans = [r.max() - r.min() + 1 if r.size else 0 for r in rows]
            if spans[0] >= cw - 1 and spans[-1] <= max(2, cw // 2) and all(
                    a >= b for a, b in zip(spans, spans[1:])):
                tri = True
    if solid:
        return "calendar"
    if tri:
        return "dropdown"
    return None


def _clusters(gray, box) -> int:
    """Groups of glyph columns inside a box, its right 20 px left out."""
    x, y, w, h = box
    # grey placeholder glyphs (年 月 日 of an empty date) count too
    ink = (gray[y + 2:y + h - 2, x + 2:x + w - 20] < 200).astype(np.uint8)
    cols = ink.sum(axis=0) > 0
    count, gap, inside = 0, 99, False
    for c in cols:
        if c:
            if not inside and gap >= 4:
                count += 1
            inside, gap = True, 0
        else:
            inside = False
            gap += 1
    return count


def _blocks(gray, sat, have) -> list:
    """Filled blocks: coloured or dark rectangles (labels, a selected toggle,
    header cells)."""
    h_img, w_img = gray.shape
    dark = ((gray <= DARK) & (sat == 0)).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    out = []
    for mask in (sat, dark):
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            if w < 16 or h < MIN_H + 2 or h > MAX_H or w > MAX_W_SHARE * w_img:
                continue
            if cv2.contourArea(c) < 0.75 * w * h:
                continue
            out.append(Component("filled_block", (x, y, w, h)))
    return out


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def _contains(outer, inner, pad=0) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return (ix >= ox - pad and iy >= oy - pad and ix + iw <= ox + ow + pad
            and iy + ih <= oy + oh + pad)


def _dedupe(comps: list) -> list:
    """One component per rectangle; a box drawn inside another box (the button of a
    date field) is the outer box's `inner`, not a component of its own."""
    comps = sorted(comps, key=lambda c: -c.box[2] * c.box[3])
    keep: list = []
    for c in comps:
        if any(_iou(c.box, k.box) > 0.7 for k in keep):
            continue
        if any(_contains(k.box, c.box, 1) for k in keep):
            continue          # a button inside a field, an icon on a button, text in a block
        keep.append(c)
    return keep


def _centred_text(gray, box) -> bool:
    x, y, w, h = box
    ink = _ink(gray[y + 2:y + h - 2, x + 2:x + w - 2])
    cols = np.flatnonzero(ink.sum(axis=0))
    if cols.size == 0:
        return False
    left, right = cols[0], ink.shape[1] - 1 - cols[-1]
    return left >= 3 and right >= 3 and abs(int(left) - int(right)) <= 4


def _toggle_groups(gray, comps: list) -> None:
    """Option buttons drawn side by side - the selected one dark ('0:不要'), the
    others white with a border like an input ('1:必要', live 2026-12-05): a light
    box right next to a dark block, on its RIGHT, about as wide, with centred text,
    is a button. (An input after its label holds left- or right-aligned text, or
    none; the value box LEFT of a toggle - ミルシート '0' - is left alone.)"""
    dark = [c for c in comps if c.shape == "filled_block"]
    for c in comps:
        if c.shape != "input_box" or c.inner:
            continue
        x, y, w, h = c.box
        for d in dark:
            dx, dy, dw, dh = d.box
            if (0 <= x - (dx + dw) <= 3 and abs(h - dh) <= 3 and abs(y - dy) <= 3
                    and 0.75 * dw <= w <= 1.33 * dw and _centred_text(gray, c.box)
                    and _centred_text(gray, d.box) is not None):
                c.shape = "raised_button"
                break
    # the next ones in a row of options: right of a button just found, alike
    changed = True
    while changed:
        changed = False
        for c in comps:
            if c.shape != "input_box" or c.inner:
                continue
            x, y, w, h = c.box
            for b in comps:
                if b.shape != "raised_button" or b is c:
                    continue
                bx, by, bw, bh = b.box
                if (0 <= x - (bx + bw) <= 3 and abs(h - bh) <= 2 and abs(y - by) <= 2
                        and abs(w - bw) <= 0.25 * bw and _centred_text(gray, c.box)):
                    c.shape, changed = "raised_button", True
                    break


# --- tables ----------------------------------------------------------------------------

def _union(boxes) -> tuple:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return (x0, y0, x1 - x0, y1 - y0)


def _header_clusters(blocks: list, w_img: int) -> list:
    """Groups of filled blocks touching each other (JOIN_GAP) that span the table."""
    n = len(blocks)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        ax, ay, aw, ah = blocks[i].box
        for j in range(i + 1, n):
            bx, by, bw, bh = blocks[j].box
            if (ax - JOIN_GAP <= bx + bw and bx - JOIN_GAP <= ax + aw
                    and ay - JOIN_GAP <= by + bh and by - JOIN_GAP <= ay + ah):
                parent[find(i)] = find(j)
    groups: dict = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(blocks[i])
    out = []
    for g in groups.values():
        box = _union([b.box for b in g])
        if len(g) >= HEADER_BLOCKS and box[2] >= HEADER_SHARE * w_img:
            out.append(g)
    return sorted(out, key=lambda g: _union([b.box for b in g])[1])


def _tiers(cells: list) -> list:
    """The header's rows of cells, top to bottom: [(y0, y1, [cells covering it])]."""
    heights = sorted(c.box[3] for c in cells)
    unit = heights[0]
    tops = sorted({c.box[1] for c in cells if c.box[3] < 1.5 * unit})
    rows: list = []
    for t in tops:
        if rows and t - rows[-1] <= 2:
            continue
        rows.append(t)
    tiers = []
    for i, t in enumerate(rows):
        bottom = rows[i + 1] if i + 1 < len(rows) else max(c.box[1] + c.box[3] for c in cells)
        cover = [c for c in cells if c.box[1] <= t + 2 and c.box[1] + c.box[3] >= bottom - 2]
        tiers.append((t, bottom, sorted(cover, key=lambda c: c.box[0])))
    return tiers


def _same_pixels(a: np.ndarray, b: np.ndarray, box) -> bool:
    """A region of two pictures of the same size did not change (SAME_PIXELS)."""
    x, y, w, h = (int(v) for v in box)
    pa, pb = a[y:y + h, x:x + w], b[y:y + h, x:x + w]
    if pa.size == 0 or pa.shape != pb.shape:
        return False
    return float(np.mean(np.abs(pa.astype(np.int16) - pb) <= SAME_GREY)) >= SAME_PIXELS


def _header_tiers(cells: list) -> tuple:
    """(tiers, cells) of a table header, or (None, why). Every tier of a header spans
    the table (TIER_SHARE, Steel: 97-98 %). A last 'tier' narrower than that is a
    block that touched the header from below - text selected in the first row
    (AgentOffice run 1: one block over 7 %, the rows all one line off) - and its
    blocks go; a narrow tier above the last makes the header doubtful."""
    cells = list(cells)
    while cells:
        tiers = _tiers(cells)
        if not tiers:
            break
        width = _union([c.box for c in cells])[2]
        shares = [sum(c.box[2] for c in t[2]) / max(1, width) for t in tiers]
        if len(tiers) > 1 and shares[-1] < TIER_SHARE:
            top = tiers[-1][0]
            cells = [c for c in cells if c.box[1] < top - 2]
            continue
        if min(shares) < TIER_SHARE:
            return None, f"một tầng tiêu đề chỉ phủ {min(shares):.0%} bề ngang bảng"
        return tiers, cells
    return None, "không còn tầng tiêu đề nào"


def _bands(seps: list, unit: int) -> list:
    """The bands between consecutive lines, each split in sub-rows [(y0, y1)] of
    about one header tier."""
    bands = []
    for a, b in zip(seps, seps[1:]):
        n = max(1, round((b - a) / max(1, unit)))
        bands.append([(a + round(k * (b - a) / n), a + round((k + 1) * (b - a) / n))
                      for k in range(n)])
    return bands


def _within(bands: list, lines: list) -> list:
    """The sub-rows of `bands` grouped by the stretches between `lines` (a sub-row
    goes where its middle is): the rows between the dark lines, each sub-row where
    the faint lines put it."""
    subs = [sb for b in bands for sb in b]
    return [[sb for sb in subs if a <= (sb[0] + sb[1]) / 2 < b] for a, b in zip(lines, lines[1:])]


def _keep(subs: list, unit: int) -> list:
    """Sub-rows under 0.7 tier are left out."""
    return [sb for sb in subs if sb[1] - sb[0] >= unit * 0.7]


def _row_groups(bands: list, t: int, unit: int) -> list | None:
    """[(first sub index, [(y0, y1) of its sub-rows])] per row of a table when the
    lines mark its rows: every band t sub-rows, the first and the last maybe fewer.
    A first band of fewer is the BOTTOM of a row whose top is hidden under the header
    - the table scrolled by part of a row (0.6.7, AgentOffice run 2026-12-10 10:47:
    one notch of 受発注同時入力's 明細 showed the last two tiers of 002 first, and t
    sub-rows counted from the top made every row one tier off). None otherwise.
    Steel's 明細: rows end on a dark line (grey ~153), the tiers of a white row on a
    faint one (~238, none in a shaded row): the dark lines are tried first."""
    by_band = [b for b in (_keep(b, unit) for b in bands) if b]
    counts = [len(b) for b in by_band]
    if (t >= 2 and len(counts) >= 2 and max(counts) == t
            and all(n == t for n in counts[1:-1])):
        return [(t - len(b) if i == 0 else 0, b) for i, b in enumerate(by_band)]
    return None


def _body_shift(before: np.ndarray, now: np.ndarray, x0: int, x1: int, top: int,
                before_bottom: int, bottom: int, unit: int) -> int | None:
    """How far a table's body moved since the scan before (px; + = up, the table
    scrolled down), or None. Strips of the body as it is now, two tiers tall, are
    looked for in the body before: a strip found well (SHIFT_MIN) and nowhere else
    nearly as well (SHIFT_UNIQUE) votes; the rows come in by the scroll match
    nowhere and do not. At least SHIFT_VOTES strips, and two thirds of the voters,
    must agree (a value typed in between spoils a strip or two, not the vote).
    AgentOffice run 2026-12-10 10:37: one notch down, every strip of the rows seen
    before at +80 px with 1.000; the strips of the new rows at most 0.81."""
    ref = before[top:before_bottom, x0:x1].astype(np.float32)
    h = 2 * unit
    if x1 - x0 < 20 or ref.shape[0] < h + 2:
        return None
    n = h * (x1 - x0)
    # the strip's rows against the reference's: matchTemplate's TM_CCOEFF_NORMED
    # (a strip as wide as the reference took cv2 2.4 s per scan, this a few ms)
    c1 = np.concatenate([[0.0], np.cumsum(ref.sum(axis=1, dtype=np.float64))])
    c2 = np.concatenate([[0.0], np.cumsum((ref.astype(np.float64) ** 2).sum(axis=1))])
    places = ref.shape[0] - h + 1
    s1 = c1[h:h + places] - c1[:places]
    var_ref = np.maximum(c2[h:h + places] - c2[:places] - s1 * s1 / n, 1e-6)
    votes = []
    for y in range(top, bottom - h + 1, max(1, unit)):
        strip = now[y:y + h, x0:x1].astype(np.float32)
        if float(strip.std()) < 4:
            continue                              # empty: matches anywhere
        strip -= strip.mean()
        dots = ref @ np.ascontiguousarray(strip.T)   # (reference rows, strip rows)
        num = sum(dots[i:i + places, i].astype(np.float64) for i in range(h))
        res = num / np.sqrt(var_ref * float((strip.astype(np.float64) ** 2).sum()))
        k = int(np.argmax(res))
        best = float(res[k])
        if best < SHIFT_MIN:
            continue
        far = np.abs(np.arange(len(res)) - k) > max(2, unit // 2)
        if far.any() and float(res[far].max()) > best - SHIFT_UNIQUE:
            continue
        votes.append(top + k - y)
    if not votes:
        return None
    dy = max(set(votes), key=lambda v: sum(abs(u - v) <= 1 for u in votes))
    agree = sum(abs(v - dy) <= 1 for v in votes)
    if agree < SHIFT_VOTES or 3 * agree < 2 * len(votes):
        return None
    return dy


def _moved_lines(rows: list, dy: int, seps: list, top: int, bottom: int) -> list | None:
    """The lines that end the rows of a table now, from its rows in the scan before
    moved by `dy` (_body_shift), each on a line of this picture (SHIFT_SNAP); in the
    part the scroll brought in, one row pitch (the scan before's whole rows) after
    the other, again each on a line. [top, ..., bottom], or None: a moved row line
    or a pitch with no line there (the picture does not bear the shift out)."""
    whole = [r["box"][3] for r in rows if not r.get("cut")]
    if not whole:
        return None
    pitch = float(np.median(whole))

    def snap(y):
        near = [s for s in seps if abs(s - y) <= SHIFT_SNAP]
        return min(near, key=lambda s: abs(s - y)) if near else None

    ends = [r["box"][1] + r["box"][3] for r in rows[:-1]]
    if not rows[-1].get("cut"):
        ends.append(rows[-1]["box"][1] + rows[-1]["box"][3])
    lines = []
    for e in ends:
        y = e - dy
        if top + SHIFT_SNAP < y < bottom - SHIFT_SNAP:
            s = snap(y)
            if s is None:
                return None
            lines.append(s)
    if not lines:
        return None
    while lines[-1] + pitch < bottom - SHIFT_SNAP:       # rows come in at the bottom
        s = snap(lines[-1] + pitch)
        if s is None or s <= lines[-1]:
            return None
        lines.append(s)
    while lines[0] - pitch > top + SHIFT_SNAP:           # ... or at the top
        s = snap(lines[0] - pitch)
        if s is None or s >= lines[0]:
            return None
        lines.insert(0, s)
    return [top] + lines + [bottom]


def _flat_rows(bands: list, t: int, unit: int) -> list:
    """t sub-rows from the top (lines under every sub-row, or none: as before 0.6.7)."""
    subs = [sb for b in bands for sb in b]
    return [(0, _keep(subs[r * t:(r + 1) * t], unit)) for r in range((len(subs) + t - 1) // t)]


def _doubt(rows: list, tiers: int, body_top: int) -> str | None:
    """Why the rows of a table do not hold together, or None (the checks AgentOffice
    makes before using a table, §4 of its request of 2026-12-05). The first row may
    be cut too (its top hidden under the header: the table scrolled, 0.6.7)."""
    if not rows:
        return "không có dòng nào"
    if abs(rows[0]["box"][1] - body_top) > ROW0_TOL:
        return f"dòng đầu bắt đầu ở y {rows[0]['box'][1]}, tiêu đề hết ở y {body_top}"
    for row in rows[1:-1] if rows[0].get("cut") else rows[:-1]:
        if row["subs"] != tiers:
            return f"dòng {row['r']} có {row['subs']} dòng con, tiêu đề có {tiers} tầng"
    return None


def _grids(img, gray, hl, vl, comps: list, prior: Prior | None = None,
           notes: list | None = None, left_out: list | None = None) -> tuple:
    """Tables: a header of filled blocks (1-3 tiers), the rows under it. Their cells
    become `grid_cell` components; whatever else was found inside the table goes.

    A table that does not hold together (a narrow header tier, the first row not
    right under the header, a row with fewer sub-rows than tiers) is left out with a
    note in `notes`: none of its cells rather than cells one line off. The parts of
    a cell are decided per column, over all its rows (_column_cuts). With `prior`
    (the same window scanned before): a header whose pixels did not change keeps
    the header box it had, and the parts it had settle a tie. The areas of the
    tables left out go to `left_out` (no text runs are made there either)."""
    notes = notes if notes is not None else []
    left_out = left_out if left_out is not None else []
    h_img, w_img = gray.shape
    bg = _background(gray, comps)
    blocks = [c for c in comps if c.shape == "filled_block"]
    grids, used = [], []
    for g in _header_clusters(blocks, w_img):
        hbox = _union([b.box for b in g])
        if any(_iou(hbox, u) > 0 for u in used):
            continue
        before = None
        if prior is not None:
            for pg in prior.grids:
                pbox = pg["header"]["box"]
                if _iou(hbox, pbox) > 0 and _same_pixels(prior.gray, gray, pbox):
                    before = pg
                    break
        if before is not None:
            inside = [b for b in g if _contains(before["header"]["box"], b.box, 2)]
            if len(inside) < len(g):
                notes.append(f"tiêu đề bảng {before['header']['box']} không đổi so với lần "
                             f"quét trước: bỏ {len(g) - len(inside)} khối dính vào nó")
            g = inside
            if not g:
                continue
        tiers, kept = _header_tiers(g)
        why = None
        if tiers is None:
            why, tiers = kept, _tiers(g)
        else:
            g = kept
        if not tiers:
            continue
        hbox = _union([b.box for b in g])
        hx, hy, hw, hh = hbox
        unit = int(np.median([t[1] - t[0] for t in tiers]))
        body_top = hy + hh
        # the body: down to where the window's own background fills the width
        # (4 such rows in a row: a light grid line between sub-rows is one row)
        body_bottom, run = body_top, 0
        for yy in range(body_top, h_img):
            share = float(np.mean(np.abs(gray[yy, hx:hx + hw].astype(int) - bg) <= 2))
            if share >= 0.6:
                run += 1
                if run >= 4:
                    break
            else:
                run, body_bottom = 0, yy + 1
        if body_bottom - body_top < max(8, unit // 2):
            continue
        area = (hx, hy, hw, body_bottom - hy)
        # row separators: horizontal lines across the table
        seps = [body_top]
        cover = hl[body_top:body_bottom, hx:hx + hw].mean(axis=1)
        for i, share in enumerate(cover):
            yy = body_top + i
            if share >= ROW_LINE_SHARE and yy - seps[-1] >= 4:
                seps.append(yy)
        if body_bottom - seps[-1] >= 4:
            seps.append(body_bottom)
        # rows: between the dark lines, else between any lines, else t sub-rows from
        # the top (_row_groups); each band split in sub-rows of about one header tier
        t = len(tiers)
        body_grey = float(np.median(gray[body_top:body_bottom, hx:hx + hw]))
        dark = [seps[0]] + [yy for yy in seps[1:-1] if any(
            body_grey - float(np.median(gray[y, hx:hx + hw])) >= ROW_LINE_DARK
            for y in range(yy, min(yy + 3, body_bottom)))] + seps[-1:]
        bands = _bands(seps, unit)
        bar = _scrollbar(gray, tiers, body_top, body_bottom)
        by_dark = _row_groups(_within(bands, dark), t, unit)
        groups, shift_why = None, None
        # the same table scanned before (its header where this one is: the header
        # of the focused column changes colour while values are typed - run 10:37,
        # 7 of 35 scans): where its rows went (_body_shift) must say the same as
        # the dark lines - neither can be wrong unnoticed
        same = before if before is not None else next(
            (pg for pg in (prior.grids if prior is not None else [])
             if all(abs(a - b) <= 2 for a, b in zip(pg["header"]["box"], (hx, hy, hw, hh)))),
            None)
        if same is not None and t >= 2 and same.get("rows"):
            bx, by, bw, bh = same["box"]
            dy = _body_shift(prior.gray, gray, hx, bar[0] if bar is not None else hx + hw,
                             body_top, by + bh, body_bottom, unit)
            if dy is not None:
                lines = _moved_lines(same["rows"], dy, seps, body_top, body_bottom)
                moved = _row_groups(_within(bands, lines), t, unit) if lines else None
                if moved is None:
                    shift_why = (f"bảng dịch {dy} px so với lần quét trước nhưng các dòng "
                                 f"cũ dời đi không khớp đường kẻ của ảnh này")
                elif by_dark is not None and by_dark != moved:
                    shift_why = (f"bảng dịch {dy} px so với lần quét trước: chia dòng theo "
                                 f"phép dịch và theo đường kẻ đậm khác nhau")
                else:
                    groups = moved
                    notes.append(f"bảng {[hx, hy]}: dịch {dy} px so với lần quét trước, "
                                 + ("khớp đường kẻ đậm" if by_dark is not None
                                    else "chia dòng theo phép dịch (không đủ đường kẻ đậm)"))
        if groups is None:
            groups = (by_dark
                      or _row_groups(bands, t, unit)
                      or _flat_rows(bands, t, unit))
        rows, layout = [], []
        for r, (first, part) in enumerate(groups):
            if not part:
                break
            y0, y1 = part[0][0], part[-1][1]
            row = {"r": r, "box": [hx, y0, hw, y1 - y0], "subs": len(part)}
            if len(part) < t:
                row["cut"] = True                 # a row partly shown (top or bottom)
            rows.append(row)
            layout += [(r, first + s, sy0, sy1) for s, (sy0, sy1) in enumerate(part)]
        if why is None:
            why = shift_why or _doubt(rows, t, body_top)
        if why is not None:
            notes.append(f"bảng {list(area)}: {why} -> bỏ bảng, không trả ô nào của nó")
            used.append(area)
            left_out.append(area)
            comps = [c for c in comps if not _contains(area, c.box, 2)]
            continue
        gid = f"g{len(grids) + 1}"
        old = _prior_cuts(prior, before["id"]) if before is not None else {}
        cells = []
        for s, tier in enumerate(tiers):
            for c, cell in enumerate(tier[2]):
                cx, _, cw, _ = cell.box
                if bar is not None and cx >= bar[0]:
                    continue
                mine = [(r, sy0, sy1) for r, s2, sy0, sy1 in layout if s2 == s]
                cuts = _column_cuts([_cuts(gray, vl, cx, cw, sy0, sy1) for _, sy0, sy1 in mine],
                                    old.get((s, c)))
                for r, sy0, sy1 in mine:
                    for p, (px0, px1) in enumerate(_spans(cx, cw, cuts)):
                        cells.append(Component("grid_cell", (px0, sy0, px1 - px0, sy1 - sy0),
                                               grid={"id": gid, "r": r, "c": c, "sub": s,
                                                     "part": p}))
        cells = _merge_tall(hl, tiers, layout, cells, bar, notes, gid)
        scroll = bar is not None
        grids.append({"id": gid, "box": list(area),
                      "header": {"box": [hx, hy, hw, hh],
                                 "cells": [list(b.box) for b in sorted(
                                     g, key=lambda b: (b.box[1], b.box[0]))
                                     if bar is None or b.box[0] < bar[0]]},
                      "rows": rows, "scroll": {"vertical": scroll}})
        used.append(area)
        comps = [c for c in comps if not _contains(area, c.box, 2)]
        comps += cells
    return grids, comps


def _sub_line(hl, cx, cw, y) -> bool:
    """A horizontal line across a column (cx, cw) at y (±1 px)."""
    x0, x1 = cx + 3, cx + cw - 3
    if x1 - x0 < 4:
        return False
    return max(float(hl[yy, x0:x1].mean()) for yy in range(max(0, y - 1), min(hl.shape[0], y + 2))
               ) >= ROW_LINE_SHARE


def _merge_tall(hl, tiers, layout, cells, bar, notes, gid) -> list:
    """One cell for the sub-rows of a column under a tall header cell, where most rows
    have no line between those sub-rows while the other columns do (2026-12-06,
    AgentOffice test1 step 20: 行摘要 is one text area two sub-rows high; its upper
    half's middle is the area's top edge - the click missed, Ctrl+A spread). Rows
    where no column shows the line (a shaded row: its lines too light) do not vote.
    The merged cell keeps the top sub-row's grid position, `subs` lists the sub-rows
    it covers; a column whose sub-rows are split differently is left as it is."""
    t = len(tiers)
    if t < 2:
        return cells
    rows_of: dict = {}
    for r, s, sy0, sy1 in layout:
        rows_of.setdefault(r, {})[s] = (sy0, sy1)
    merges: dict = {}                            # (s, c) of the top sub-row -> [(s+k, c'), ...]
    for s in range(t - 1):
        upper, lower = tiers[s][2], tiers[s + 1][2]
        for c, block in enumerate(upper):
            if block not in lower or (bar is not None and block.box[0] >= bar[0]):
                continue
            c2 = lower.index(block)
            others = [b for b in lower if b not in upper]
            if not others:
                continue
            cx, _, cw, _ = block.box
            voters = missing = 0
            for subs in rows_of.values():
                if s + 1 not in subs or s not in subs:
                    continue
                y = subs[s + 1][0]
                seen = sum(_sub_line(hl, b.box[0], b.box[2], y) for b in others)
                if 2 * seen < len(others):
                    continue
                voters += 1
                missing += not _sub_line(hl, cx, cw, y)
            if voters >= 2 and 2 * missing > voters:
                top = next((k for k, v in merges.items() if v and v[-1] == (s, c)), (s, c))
                merges.setdefault(top, []).append((s + 1, c2))
                if top != (s, c):
                    merges.pop((s, c), None)
                notes.append(f"bảng {gid}: cột x {cx} gộp dòng con {s}-{s + 1} "
                             f"(không có vạch ngăn ở {missing}/{voters} dòng)")
    if not merges:
        return cells
    gone = set()
    for (s, c), below in merges.items():
        for r in rows_of:
            top = [k for k in cells if k.grid["r"] == r and k.grid["sub"] == s and k.grid["c"] == c]
            parts = [[k for k in cells if k.grid["r"] == r and k.grid["sub"] == s2
                      and k.grid["c"] == c2] for s2, c2 in below]
            got = [top] + [p for p in parts if p]
            if len(got) < 2:
                continue                          # the last row, partly shown
            spans = [sorted((k.box[0], k.box[2]) for k in g) for g in got]
            if any(sp != spans[0] for sp in spans[1:]):
                continue
            for k in top:
                low = [next(m for m in g if m.box[0] == k.box[0]) for g in got[1:]]
                x, y, w, _ = k.box
                bottom = max(m.box[1] + m.box[3] for m in low)
                k.box = (x, y, w, bottom - y)
                k.grid["subs"] = [s] + [m.grid["sub"] for m in low]
                gone.update(id(m) for m in low)
    return [k for k in cells if id(k) not in gone]


def _prior_cuts(prior: Prior, gid: str) -> dict:
    """(sub, c) -> the cuts between the parts of that column in the scan before (the
    commonest across its rows)."""
    seen: dict = {}
    for k in prior.components:
        g = k.grid or {}
        if g.get("id") == gid:
            seen.setdefault((g["sub"], g["c"], g["r"]), []).append((g["part"], int(k.box[0])))
    votes: dict = {}
    for (s, c, _r), parts in seen.items():
        votes.setdefault((s, c), []).append(tuple(x for p, x in sorted(parts) if p > 0))
    return {key: max(set(v), key=v.count) for key, v in votes.items()}


def _column_cuts(lists: list, prior: tuple | None = None) -> list:
    """The cuts of one column (same header cell, same sub-row): those found at the
    same place (CUT_TOL) in more than half of its rows. The column's own separators
    are in every row; the digits of a value, an X typed over or the edit box of the
    cell being typed in are in one (AgentOffice run 1: 寸法 '150 X 75 X 6.5 X 4405'
    split in 5 by its digits). The scan before counts as one more row and settles a
    tie. All rows of a column get the same parts."""
    voters = [set(v) for v in lists] + ([set(prior)] if prior is not None else [])
    n = len(voters)
    xs = sorted(x for v in voters for x in v)
    groups: list = []
    for x in xs:
        if groups and x - groups[-1][-1] <= CUT_TOL:
            groups[-1].append(x)
        else:
            groups.append([x])
    out = []
    for grp in groups:
        lo, hi = grp[0], grp[-1]
        votes = sum(1 for v in voters if any(lo <= x <= hi for x in v))
        settled = prior is not None and any(lo <= x <= hi for x in prior)
        if 2 * votes > n or (2 * votes == n and settled):
            out.append(int(np.median(grp)))
    return out


def _cuts(gray, vl, cx, cw, y0, y1) -> list:
    """x where one row's cell is split: vertical lines down most of it - or, with no
    line, its X separators (寸法 'X X X': four values, live 2026-12-05)."""
    h = y1 - y0
    if h < 4 or cw < 8:
        return []
    cols = vl[y0 + 1:y1 - 1, cx + 3:cx + cw - 3].mean(axis=0)
    cuts = [cx + 3 + i for i, share in enumerate(cols) if share >= PART_LINE_SHARE]
    if not cuts:
        cuts = _crosses(gray, cx, cw, y0, y1)
    out, last = [], cx
    for x in cuts:
        if x - last >= 6 and cx + cw - x >= 6:
            out.append(x)
            last = x
    return out


def _spans(cx, cw, cuts) -> list:
    """x ranges of a cell between its cuts."""
    edges = [cx] + [x for x in cuts if cx < x < cx + cw] + [cx + cw]
    return list(zip(edges, edges[1:]))


SEP_MAX_W = 10         # px: the widest X separator glyph


def _crosses(gray, cx, cw, y0, y1) -> list:
    """x (centres) of the 'X' glyphs of a cell: its four corners inked, its centre
    inked, the middles of its four sides empty. No digit looks like that - a '5' of
    '6.5' or of '4405' is not a separator (AgentOffice run 1)."""
    ink = (gray[y0 + 1:y1 - 1, cx + 2:cx + cw - 2] < 160).astype(np.uint8)
    cols = ink.sum(axis=0) > 0
    out, i = [], 0
    while i < len(cols):
        if not cols[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(cols) and cols[j + 1]:
            j += 1
        a, b, i = i, j, j + 1
        w = b - a + 1
        if not 5 <= w <= SEP_MAX_W:
            continue
        g = ink[:, a:b + 1]
        on = np.flatnonzero(g.sum(axis=1))
        g = g[on[0]:on[-1] + 1]
        h = g.shape[0]
        if h < 5 or not 0.6 * w <= h <= 2.2 * w:
            continue
        corners = (g[:2, :2], g[:2, -2:], g[-2:, :2], g[-2:, -2:])
        mr, mc = h // 2, w // 2
        centre = g[mr - 1:mr + 2, mc - 1:mc + 2]
        th, tw = max(1, h // 3), max(1, w // 3)
        sides = (g[0, tw:w - tw], g[-1, tw:w - tw], g[th:h - th, 0], g[th:h - th, -1])
        if all(k.any() for k in corners) and centre.any() and not any(k.any() for k in sides):
            out.append(cx + 2 + (a + b) // 2)
    return out


def _scrollbar(gray, tiers, y0, y1) -> tuple | None:
    """The table's vertical scroll bar: a narrow column (under the last header cell)
    whose middle holds one grey down a long run (the thumb or the track). Returns
    its (x0, x1) or None."""
    if y1 - y0 < 30:
        return None
    last = max((c for t in tiers for c in t[2]), key=lambda c: c.box[0] + c.box[2])
    x, _, w, _ = last.box
    if w > 26:
        return None
    col = gray[y0:y1, x + w // 2].astype(int)
    vals, counts = np.unique(col, return_counts=True)
    mode = int(vals[np.argmax(counts)])
    if mode >= 250 and counts.max() < 0.95 * len(col):
        return None
    best = run = 0
    for v in col:
        run = run + 1 if abs(v - mode) <= 3 else 0
        best = max(best, run)
    return (x, x + w) if best >= 0.4 * len(col) and mode < 250 else None


LINE_RUN = 40          # px: a straight run of ink this long is a line, not a letter


def _text_runs(gray, comps: list, grids: list, sat=None) -> list:
    """Plain text outside every box (labels written without a block): its box only."""
    h_img, w_img = gray.shape
    ink = _ink(gray)
    # Long straight lines (a window's border, a frame) are no text: a label 6 px from
    # the window's left border was joined to it and dropped as one tall shape (0.6.5,
    # run 10: 「得意先備考1:」 at the left edge of 受発注同時入力 had no text_run).
    lines = (cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((LINE_RUN, 1), np.uint8))
             | cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, LINE_RUN), np.uint8)))
    ink[lines > 0] = 0
    cover = np.zeros_like(ink)
    for c in comps:
        x, y, w, h = c.box
        cover[max(0, y - 1):y + h + 1, max(0, x - 1):x + w + 1] = 1
    for g in grids:
        x, y, w, h = g["box"]
        cover[y:y + h, x:x + w] = 1
    ink[cover > 0] = 0
    if ink.sum() == 0:
        return []
    joined = cv2.dilate(ink, np.ones((3, 9), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, _ = (int(v) for v in stats[i])
        if 6 <= h <= 30 and w >= 6:
            out.append(Component("text_run", (x + 4, y + 1, max(1, w - 8), max(1, h - 2))))
    # Grey text (the label of a disabled check box: 160 at its darkest on 240) is no
    # ink above: found apart, look "grey" (0.6.1, report run 4: 送品案内書, 現品票…
    # had no text_run, so the server could not tell whose box was whose).
    bg = _background(gray, comps)
    faint = ((gray.astype(int) < bg - FAINT) & (gray >= 110)).astype(np.uint8)
    faint[cover > 0] = 0
    if sat is not None:
        faint[sat > 0] = 0                            # grey text is grey (an icon is not)
    faint[cv2.dilate(joined, np.ones((3, 3), np.uint8)) > 0] = 0
    if faint.any():
        joined_f = cv2.dilate(faint, np.ones((3, 9), np.uint8))
        n, lab, stats, _ = cv2.connectedComponentsWithStats(joined_f, connectivity=8)
        for i in range(1, n):
            x, y, w, h, _ = (int(v) for v in stats[i])
            if not (6 <= h <= 30 and w >= 6 and w <= MAX_W_SHARE * gray.shape[1]):
                continue
            count = int(faint[y:y + h, x:x + w][lab[y:y + h, x:x + w] == i].sum())
            # glyphs leave gaps; a solid grey bar (a scroll bar's thumb) does not
            if count >= 15 and count <= GREY_FILL * w * h:
                out.append(Component("text_run", (x + 4, y + 1, max(1, w - 8), max(1, h - 2)),
                                     look=["grey"]))
    return out


# --- order, identity ------------------------------------------------------------------

def number(comps: list) -> None:
    """Rows top to bottom (same row: centres within half the lower box's height),
    left to right inside a row; ids from 1 in that order."""
    comps.sort(key=lambda c: (c.box[1] + c.box[3] / 2, c.box[0]))
    rows: list = []
    for c in comps:
        cy = c.box[1] + c.box[3] / 2
        if rows:
            row = rows[-1]
            centre = float(np.median([d.box[1] + d.box[3] / 2 for d in row]))
            if abs(cy - centre) <= min(c.box[3], min(d.box[3] for d in row)) / 2:
                row.append(c)
                continue
        rows.append([c])
    ident = 0
    for r, row in enumerate(rows):
        for c in sorted(row, key=lambda d: d.box[0]):
            ident += 1
            c.row, c.id = r, ident
    comps.sort(key=lambda c: c.id)


def fingerprint(comps: list) -> str:
    """Hash of the boxes (shape, box rounded to 4 px), relative to the client area:
    neither where the window is nor what the fields hold changes it."""
    keys = sorted((c.shape, *(int(v) // 4 for v in c.box)) for c in comps)
    return hashlib.sha1(repr(keys).encode()).hexdigest()[:16]


def match_boxes(old: list, new: list, tol: int = 4) -> dict:
    """new id -> old id for boxes of the same shape within `tol` px."""
    pairs, taken = {}, set()
    for c in new:
        for o in old:
            if o.id in taken or o.shape != c.shape:
                continue
            if all(abs(int(a) - int(b)) <= tol for a, b in zip(o.box, c.box)):
                pairs[c.id] = o.id
                taken.add(o.id)
                break
    return pairs


def layout_same(old: list, new: list, share: float = 0.98) -> bool:
    """The same form, a box or two aside (soft fingerprint match, AgentOffice Q4)."""
    if not old or not new:
        return False
    matched = len(match_boxes(old, new))
    return matched >= share * len(old) and matched >= share * len(new)


def keep_ids(old: list, new: list) -> None:
    """New boxes take the ids of the old ones they match; the others get new ids."""
    pairs = match_boxes(old, new)            # new id -> old id
    nxt = max([o.id for o in old] + [0]) + 1
    ids = []
    for c in new:                            # new is in reading order
        if c.id in pairs:
            ids.append(pairs[c.id])
        else:
            ids.append(nxt)
            nxt += 1
    for c, i in zip(new, ids):
        c.id = i
    new.sort(key=lambda c: c.id)


# --- the window in a picture ----------------------------------------------------------

def _steps(gray: np.ndarray) -> tuple:
    """(across x, across y): pixels that differ by 20+ grey from a neighbour on that
    axis - a frame line or the step between a window and what is behind it (2 px
    thick: both sides of it)."""
    g = gray.astype(np.int16)
    sx = np.zeros(g.shape, bool)
    d = np.abs(g[:, 1:] - g[:, :-1]) >= 20
    sx[:, 1:] |= d
    sx[:, :-1] |= d
    sy = np.zeros(g.shape, bool)
    d = np.abs(g[1:] - g[:-1]) >= 20
    sy[1:] |= d
    sy[:-1] |= d
    return sx, sy


def _runs(shares: np.ndarray, lo: int, hi: int, outer: int, need: float = 0.6) -> list:
    """Candidate edges: runs of indices with a share >= need, each by its outer
    index (outer < 0: the lowest)."""
    lo, hi = max(0, lo), min(len(shares), hi)
    out, i = [], lo
    while i < hi:
        if shares[i] >= need:
            j = i
            while j + 1 < hi and shares[j + 1] >= need:
                j += 1
            out.append(i if outer < 0 else j)
            i = j + 1
        else:
            i += 1
    return out[:6] if outer < 0 else out[-6:]


FRAME_NEED = 0.8      # a frame side is a step along this share of its length


def find_window(gray: np.ndarray, approx: tuple, title_y: int | None = None,
                holds: tuple | None = None) -> dict | None:
    """The frame of the window roughly at `approx` (x0, y0, x1, y1) in a picture of
    it with some margin, and its client area (below the title bar: the first row
    not in the title bar's colour). The frame is the rectangle whose four sides are
    each a step along nearly all their length AND stop at the corners - a table's
    border inside spans only part of the window, a longer line behind the window
    (another window's edge) runs on past the corner. Nearest the rough box on a tie.
    `holds` (x, y): only a frame around that point (a click on the title bar: the
    white page inside 出荷票 プレビュー is a rectangle too, 2026-12-06).
    None when no such rectangle is there."""
    h_img, w_img = gray.shape
    x0, y0, x1, y1 = (int(v) for v in approx)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w_img - 1, x1), min(h_img - 1, y1)
    if x1 - x0 < 40 or y1 - y0 < 30:
        return None
    sx, sy = _steps(gray)
    hm = max(40, (x1 - x0) // 6)
    vm = max(30, (y1 - y0) // 6)
    ins_y, ins_x = (y1 - y0) // 20, (x1 - x0) // 20
    cols = sx[y0 + ins_y:y1 - ins_y].mean(axis=0)
    rows = sy[:, x0 + ins_x:x1 - ins_x].mean(axis=1)
    lefts = _runs(cols, x0 - hm, x0 + hm, -1)
    rights = _runs(cols, x1 - hm, x1 + hm, 1)
    if title_y is not None:
        tops = _runs(rows, title_y - 45, title_y - 3, -1)
    else:
        tops = _runs(rows, y0 - vm, y0 + vm, -1)
    bottoms = _runs(rows, y1 - vm, y1 + vm, 1)

    def along(mask, fixed, a, b, vertical):
        a, b = max(0, a), min(mask.shape[0 if vertical else 1], b)
        if b <= a:
            return 0.0
        return float(mask[a:b, fixed].mean() if vertical else mask[fixed, a:b].mean())
    best, best_score = None, None
    for left in lefts:
        for right in rights:
            if right - left < 40:
                continue
            if holds is not None and not (left <= holds[0] <= right):
                continue
            for top in tops:
                for bottom in bottoms:
                    if bottom - top < 30:
                        continue
                    if holds is not None and not (top <= holds[1] <= bottom):
                        continue
                    sides = (along(sx, left, top + 3, bottom - 2, True),
                             along(sx, right, top + 3, bottom - 2, True),
                             along(sy, top, left + 3, right - 2, False),
                             along(sy, bottom, left + 3, right - 2, False))
                    if min(sides) < FRAME_NEED:
                        continue
                    past = (along(sx, left, bottom + 3, bottom + 11, True),
                            along(sx, right, bottom + 3, bottom + 11, True),
                            along(sx, left, top - 11, top - 3, True),
                            along(sx, right, top - 11, top - 3, True),
                            along(sy, top, left - 11, left - 3, False),
                            along(sy, top, right + 3, right + 11, False),
                            along(sy, bottom, left - 11, left - 3, False),
                            along(sy, bottom, right + 3, right + 11, False))
                    dist = abs(left - x0) + abs(right - x1) + abs(top - y0) + abs(bottom - y1)
                    score = sum(sides) - sum(past) - 0.0005 * dist
                    if best_score is None or score > best_score:
                        best, best_score = (left, top, right, bottom), score
    if best is None:
        return None
    left, top, right, bottom = best
    # client area: below the title bar
    inner_l, inner_r = left + 2, right - 1
    bar_bg = int(np.median(gray[top + 3, inner_l:inner_r]))
    client_top = None
    for yy in range(top + 12, min(bottom, top + 90)):
        row = gray[yy, inner_l:inner_r].astype(int)
        if np.mean(np.abs(row - bar_bg) >= 6) >= 0.5:
            client_top = yy
            break
    if client_top is None:
        return None
    # left/top/right/bottom are the OUTER pixels of the frame line (a step is 2 px)
    return {"frame": (left, top, right + 1, bottom + 1),
            "client": (left + 2, client_top, right - 1, bottom - 1)}


# --- the scanned window again -------------------------------------------------------

def locate(frame_gray: np.ndarray, thumb: np.ndarray, near: tuple | None = None,
           reach: int = 260) -> tuple | None:
    """(x, y, score) of the top-left corner of `thumb` (the scanned client area at
    the screenshot's scale) on a screenshot, searched around `near` first, then the
    whole screenshot. None when not found (score < LOCATE_MIN)."""
    fh, fw = frame_gray.shape
    th, tw = thumb.shape
    if th >= fh or tw >= fw or th < 8 or tw < 8:
        return None
    tries = []
    if near is not None:
        nx, ny = int(near[0]), int(near[1])
        x0, y0 = max(0, nx - reach), max(0, ny - reach)
        x1, y1 = min(fw, nx + tw + reach), min(fh, ny + th + reach)
        if x1 - x0 > tw and y1 - y0 > th:
            tries.append((x0, y0, x1, y1))
    tries.append((0, 0, fw, fh))
    for x0, y0, x1, y1 in tries:
        res = cv2.matchTemplate(frame_gray[y0:y1, x0:x1], thumb, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score >= LOCATE_MIN:
            return x0 + loc[0], y0 + loc[1], float(score)
    return None


def _edges(gray: np.ndarray) -> np.ndarray:
    return (cv2.Canny(gray, 50, 150) > 0).astype(np.uint8)


def verify_patch(old: np.ndarray, new: np.ndarray, ignore: np.ndarray | None = None,
                 search: int = VERIFY_SEARCH) -> tuple:
    """Does `new` (a capture `search` px larger on every side) still show `old` (the
    same area when scanned)? Compared by edges - lines, borders, label text - so a
    focus border in another colour or a caret does not count; what `ignore` marks
    (inside value boxes) is left out. Returns (ok, dx, dy, score)."""
    oh, ow = old.shape
    nh, nw = new.shape
    if nh < oh or nw < ow:
        return False, 0, 0, 0.0
    keep = np.ones_like(old, dtype=np.uint8) if ignore is None else (ignore == 0).astype(np.uint8)
    eo = _edges(old) & keep
    kernel = np.ones((3, 3), np.uint8)
    eo_d = cv2.dilate(eo, kernel)
    count_o = int(eo.sum())
    best, best_key = (False, 0, 0, 0.0), None
    sx = (nw - ow) // 2
    sy = (nh - oh) // 2
    for dy in range(-min(search, sy), min(search, nh - oh - sy) + 1):
        for dx in range(-min(search, sx), min(search, nw - ow - sx) + 1):
            part = new[sy + dy:sy + dy + oh, sx + dx:sx + dx + ow]
            if count_o < 15:
                diff = np.abs(part.astype(int) - old.astype(int))[keep > 0]
                score = 1.0 - float(np.mean(diff > 24)) if diff.size else 0.0
                exact = score
            else:
                en = _edges(part) & keep
                count_n = int(en.sum())
                if count_n == 0:
                    continue
                recall = float((eo & cv2.dilate(en, kernel)).sum()) / count_o
                precision = float((en & eo_d).sum()) / count_n
                score = min(recall, precision)
                # edges are compared 1 px loose: the exact overlap breaks a tie
                exact = float((eo & en).sum()) / max(count_o, count_n)
            key = (round(score, 3), exact)
            if best_key is None or key > best_key:
                best, best_key = (score >= VERIFY_MIN, dx, dy, score), key
    return best


def form_changes(before: np.ndarray, after: np.ndarray, area: tuple, skip: list,
                 rings: list) -> tuple | None:
    """What changed inside `area` (x0, y0, x1, y1) between two screenshots (grey,
    same scale) - left out: the `skip` boxes (x0, y0, x1, y1) and a 2 px band along
    the `rings` (borders of the map's boxes: a focus border moving), and thin
    vertical bars (a caret). Returns the changed (x0, y0, x1, y1) or None."""
    if before.shape != after.shape:
        return None
    x0, y0, x1, y1 = (int(v) for v in area)
    a = before[y0:y1, x0:x1].astype(np.int16)
    b = after[y0:y1, x0:x1].astype(np.int16)
    diff = (np.abs(a - b) > 24).astype(np.uint8)
    for sx0, sy0, sx1, sy1 in skip:
        diff[max(0, sy0 - y0):max(0, sy1 - y0), max(0, sx0 - x0):max(0, sx1 - x0)] = 0
    for rx0, ry0, rx1, ry1 in rings:
        rx0, ry0, rx1, ry1 = rx0 - x0, ry0 - y0, rx1 - x0, ry1 - y0
        for yy in (ry0, ry1):
            diff[max(0, yy - 2):max(0, yy + 2), max(0, rx0 - 2):max(0, rx1 + 2)] = 0
        for xx in (rx0, rx1):
            diff[max(0, ry0 - 2):max(0, ry1 + 2), max(0, xx - 2):max(0, xx + 2)] = 0
    if diff.sum() == 0:
        return None
    n, _, stats, _ = cv2.connectedComponentsWithStats(diff, connectivity=8)
    boxes = []
    for i in range(1, n):
        x, y, w, h, area_px = (int(v) for v in stats[i])
        if w <= 3 and h <= 30:
            continue                                  # a caret
        boxes.append((x, y, x + w, y + h, area_px))
    if sum(b[4] for b in boxes) < 20:
        return None
    return (x0 + min(b[0] for b in boxes), y0 + min(b[1] for b in boxes),
            x0 + max(b[2] for b in boxes), y0 + max(b[3] for b in boxes))


# 0.7.0 type_many: a table whose picture moved up / down between two screenshots (it
# scrolled by itself after Enter: run 2026-12-11, 116 px). Mean grey difference at the
# best shift at most MOVE_RATIO of the one without shifting; under MOVE_FLAT at no
# shift nothing moved (a few values changed only).
MOVE_FLAT = 1.0
MOVE_RATIO = 0.5


def vertical_shift(before: np.ndarray, after: np.ndarray, box: tuple, max_dy: int) -> int:
    """How far (px, + = down) the picture inside box (x0, y0, x1, y1) moved between
    two grey screenshots of one scale; 0 = it did not move (values changing in some
    cells is no move: most of the picture is then best matched where it was). Give
    the body of a table, without its header (the header stays: it hides the move).
    Rows that look alike (empty ones) can make the amount off by whole rows on a
    small screenshot; whether it moved (not 0) is what is sure."""
    if before.shape != after.shape:
        return 0
    x0, y0, x1, y1 = (int(v) for v in box)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(before.shape[1], x1), min(before.shape[0], y1)
    a = before[y0:y1, x0:x1:2].astype(np.float32)
    b = after[y0:y1, x0:x1:2].astype(np.float32)
    h = a.shape[0]
    if h < 8 or a.shape[1] < 4:
        return 0
    max_dy = min(int(max_dy), h // 2)

    def cost(dy):
        if dy >= 0:
            return float(np.abs(a[:h - dy] - b[dy:]).mean())
        return float(np.abs(a[-dy:] - b[:h + dy]).mean())
    still = cost(0)
    if still < MOVE_FLAT:
        return 0
    best, low = 0, still
    for dy in range(-max_dy, max_dy + 1):
        if dy:
            c = cost(dy)
            if c < low:
                best, low = dy, c
    return best if best and low <= MOVE_RATIO * still else 0


# --- debug picture ---------------------------------------------------------------------

COLOURS = {"input_box": (0, 0, 255), "dropdown": (0, 120, 255), "small_square": (255, 0, 255),
           "radio": (255, 0, 255), "raised_button": (0, 160, 0), "filled_block": (255, 0, 0),
           "grid_cell": (0, 140, 140), "text_run": (150, 150, 150)}


def debug_image(data, scan: Scan) -> bytes:
    """The picture with every box drawn and numbered (for checking a scan by eye)."""
    img = decode(data).copy()
    for g in scan.grids:
        x, y, w, h = g["header"]["box"]
        cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), (200, 0, 200), 2)
    for c in scan.components:
        x, y, w, h = c.box
        col = COLOURS.get(c.shape, (0, 0, 0))
        cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), col, 1)
        cv2.putText(img, str(c.id), (x + 2, y + min(h - 2, 11)), cv2.FONT_HERSHEY_PLAIN, 0.8, col, 1)
    return encode_png(img)
