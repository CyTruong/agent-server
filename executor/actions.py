"""The skills of the protocol (§5.2), one action at a time, from screenshots only.

The executor knows the PC only through screenshots read by the vision model (no UI
Automation). Every action that touches the software runs the same way:
  1. options are checked before anything is touched (unsupported / failed);
  2. a fresh screenshot; the model names the window in front and its box, which must
     be one the session allows (else wrong_window and nothing is touched);
  3. the element is located: the hinted point (`target.hint`) if its label reads back,
     else the pointing model; with a label (`target.label`) the spot is read back and
     must show it;
     before typing, the spot must look like a place where text goes (not a button,
     a label, a menu...);
  4. RIGHT BEFORE EVERY mouse / keyboard input (the guard): the window in front is
     still the allowed one and a click point lies inside it - looked at again when the
     last look is older than GUARD_MAX_AGE or a click came in between;
  5. the value is read back inside the field's own box; a new window in front after
     the action (a dialog) is listed - never closed.

Whether the value is RIGHT is AgentOffice's call, not this module's.
"""
from __future__ import annotations

import asyncio
from io import BytesIO
import re
import time
import unicodedata
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Any

import formscan
import numpy as np
from agent_log import log
from config import (
    INPUT_TOOLS,
    MO_APP,
    ROLE_KIND,
    WINDOW_MEMORY,
    WINDOW_READ_W,
    WINDOW_TRUST_AFTER,
    WINDOWS_DIR,
)
from imaging import (
    CHANGE_GRID,
    changed_box,
    changed_cells,
    changed_outside,
    field_box,
    for_reading,
    image_size,
    mark_point,
    number_icons,
    same_screen,
    taskbar_buttons,
)
from matching import (
    _norm,
    entry_coverage,
    label_is,
    loosely_contains,
    title_key,
    value_in,
    window_allowed,
)
from regions import around
from screen import DeviceError
from typing_input import split_for_type

from . import roles as roles_mod
from . import timing
from .formmap import FormMap, MapStore, new_map_id
from . import lessons as learn
from .protocol import (
    ALSO_SHOOT_MAX,
    COMPONENT_SKILLS,
    ENCODINGS,
    NEEDS_TARGET,
    RESCAN_WAYS,
    SCROLL_STEPS_MAX,
    SCROLL_WAYS,
    SKILLS,
    STOP_IF_CHANGED_MAX,
    TYPE_MANY_MAX,
    Operation,
    error,
)
from .titlebar import (
    TITLE_H,
    CHOICE_MIN,
    TitleMemory,
    bar_contrast,
    bar_line,
    LINE_PAD,
    bar_part,
    choice_prompt,
    decide,
    next_line_top,
    parse_choice,
    strip_box,
    text_rows,
)
from .winmemory import (
    LOOK_MAX_AGE,
    SMALL_CHANGE,
    STRIKES_MAX,
    Look,
    WindowMemory,
    same_native,
    what_moved,
    window_key,
)
from .window import (
    DIALOG_BODY_PROMPT,
    SAME_WINDOW_IOU,
    TASKBAR_TOP,
    WINDOW_PROMPT,
    Window,
    dash_entries,
    encloses,
    inactive_prompt,
    iou,
    is_new_dialog,
    parse_dialog,
    parse_window,
)

SETTLE_SHOTS = 4        # screenshots at most while waiting for the screen to settle
SETTLE_DELAY = 0.4      # seconds between them
WAIT_POLL = 1.0         # `wait`: seconds between looks
LIST_SCROLLS = 4        # `select`: wheel steps down the open list before giving up
FINAL_SHOT_TIMEOUT = 15.0
GUARD_MAX_AGE = 3.0     # seconds a look at the window in front stays good for an input
GUARDED_TOOLS = INPUT_TOOLS | {"move"}
POINT_TOOLS = ("click", "move")
WINDOW_MARGIN = 0.02    # share of the screen a click may sit outside the model's window box
READ_MAX = 2000         # characters of read_back (a multi-line editing area)
TASKBAR_TRAY = 0.85     # open_window: right of this share of the width is the system tray
HOVER_S = 1.2           # open_window: time for the taskbar preview to show
MAX_HOVERS = 5          # open_window: taskbar buttons hovered at most (~2.5 s each)
MAX_HOVERS_UNSURE = 4   # open_window: ... when the model did not find the program's icon
RUN_TITLES = ["Run", "Chạy"]   # Windows' Run box (Win+R), English / Vietnamese
RUN_LOOKS, RUN_DELAY = 4, 0.6  # open_window: looks for the Run box after Win+R, seconds apart
OPEN_WINDOW_WAIT = 20   # open_window: default options.wait_s

KEY_NAMES = frozenset({"enter", "tab", "esc", "escape", "backspace", "delete", "del", "space",
                       "up", "down", "left", "right", "home", "end"})
MODIFIERS = frozenset({"ctrl", "control", "alt", "shift"})
FORBIDDEN_KEYS = frozenset({"win", "meta", "windows", "lwin", "rwin"})

# --- prompts for the vision model (it is never told the expected value) --------
# A title bar read back around a point: as wide to the left as to find a title at the
# bar's left end, and a prompt that leaves the language to the picture (LABEL_PROMPT
# asks for Vietnamese accents: an empty bar came back as 'Chức năng', run 9).
BAR_READ_LEFT, BAR_READ_RIGHT = 900, 300
TITLE_READ_PROMPT = ("Copy EXACTLY every piece of text visible in the image, in whatever language "
                     "it is written (Japanese, English, Vietnamese...), top to bottom, one line "
                     "each. No explanation, no added words. No text at all: answer nothing.")
READ_QUOTE_MIN = 0.3      # a reading this close to some window name is quoted in a reason
LABEL_PROMPT = ("Chép lại NGUYÊN VĂN mọi chữ nhìn thấy trong ảnh, đúng dấu tiếng Việt, theo thứ "
                "tự từ trên xuống, mỗi dòng một dòng. Không giải thích, không thêm chữ.")
EMPTY_MARK = "(trống)"
FIELD_TEXT_PROMPT = ("Ảnh là phần bên trong một ô nhập / ô chọn của phần mềm. Chép NGUYÊN VĂN chữ "
                     "trong ảnh, đúng dấu, không sửa chính tả, không giải thích. Không có chữ thì "
                     f"trả về đúng: {EMPTY_MARK}")
DOC_TEXT_PROMPT = ("Ảnh là một cửa sổ có vùng soạn thảo văn bản. Chép NGUYÊN VĂN chữ đang có "
                   "TRONG VÙNG SOẠN THẢO (phần trang để gõ chữ), giữ xuống dòng, đúng dấu, không sửa "
                   "chính tả, không giải thích. KHÔNG chép tiêu đề, tab, menu, thanh công cụ, thanh "
                   f"trạng thái. Vùng soạn thảo trống thì trả về đúng: {EMPTY_MARK}")
KIND_PROMPT = ("Crop of a Windows screen with a red cross. What kind of UI element is directly "
               "under the red cross? Answer with ONLY one word from this list: text_input (a box "
               "where text is typed, empty or filled), document_area (a large text editing area "
               "like Notepad's page), combo_box, button, label (static text), checkbox, menu, "
               "list_item, link, tab, other.")
# Measured 2026-12-01 (qwen3.5:9b, real screens): inputs come back as text_input /
# document_area / combo_box, sometimes "other" (the middle of an empty page); buttons,
# menus and a web page's text come back as these - the only answers that stop typing.
NOT_TYPEABLE = frozenset({"button", "label", "checkbox", "menu", "list_item", "link", "tab"})
PREVIEW_PROMPT = ("Ảnh là ô xem trước (thumbnail) của cửa sổ, hiện khi rê chuột vào một nút trên "
                  "thanh tác vụ Windows. Chép NGUYÊN VĂN dòng tiêu đề cửa sổ ở trên cùng của ô (cạnh "
                  "biểu tượng nhỏ). Có nhiều ô thì mỗi tiêu đề một dòng. Không có ô xem trước thì "
                  "trả về: KHONG")
ICON_PROMPT = ("Đây là các biểu tượng trên thanh tác vụ Windows, mỗi biểu tượng có số đỏ bên dưới. "
               "Biểu tượng nào là ứng dụng '{what}'? Trả lời CHỈ một số; không có thì trả lời 0.")
PREVIEW_W, PREVIEW_H = 0.13, 0.17   # open_window: crop read for a preview card (share of screen)
RUN_READ_PROMPT = ("Ảnh là hộp thoại Run (Chạy) của Windows. Chép NGUYÊN VĂN chữ đang có trong ô "
                   "nhập Open (Mở), không thêm gì, không giải thích. Ô trống thì trả về đúng: "
                   f"{EMPTY_MARK}")
TICK_ANSWERS = {"CO": True, "KHONG": False}


def field_prompt(mo_ta: str) -> str:
    return (f"Ảnh cắt quanh phần tử '{mo_ta}' trên một phần mềm (phần tử nằm ở GIỮA ảnh). "
            "Chép NGUYÊN VĂN chữ đang hiển thị BÊN TRONG phần tử đó (ô nhập: chữ trong ô; ô "
            "chọn: mục đang chọn), đúng dấu, không sửa chính tả, không chép nhãn nằm ngoài ô. "
            f"Phần tử không có chữ thì trả về đúng: {EMPTY_MARK}")


def tick_prompt(mo_ta: str) -> str:
    return (f"Ảnh cắt quanh '{mo_ta}' (ô đánh dấu hoặc nút chọn, ở GIỮA ảnh). Nó đang được "
            "chọn/đánh dấu không? Chỉ trả lời một từ: CO hoặc KHONG. Không nhìn rõ thì trả "
            "lời: KHONG_RO")


def confirm_prompt(value: str) -> str:
    """Asked only after a reading that is close to `value` but not equal: small text
    (kanji) is misread more often than it is wrong (2026-12-04)."""
    return ("Ảnh là phần bên trong một ô nhập / ô chọn của phần mềm (đã phóng to). Chữ trong ô "
            f"có đúng NGUYÊN VĂN, từng ký tự, là «{value}» không? Chỉ trả lời một từ: CO hoặc "
            "KHONG.")


CONFIRM_FROM = 0.5      # a reading this close to the typed value is asked about again


def same_text(a: str | None, b: str | None) -> bool:
    """Equal once full / half width and spaces are set aside (accents count); a date
    written another way is the same date ('2025/10/21' = '2025 年 10 月 21 日')."""
    def fold(s):
        return " ".join(unicodedata.normalize("NFKC", s or "").split())
    if fold(a) == fold(b):
        return True
    da, db = as_date(a), as_date(b)
    return da is not None and da == db


DATE_RE = re.compile(r"^\D*?(\d{4})\s*[/\-.年]\s*(\d{1,2})\s*[/\-.月]\s*(\d{1,2})\s*日?\D*$")


def as_date(text: str | None) -> tuple | None:
    """(year, month, day) of a text that is only a date: 2025/10/21, 2025-10-21,
    2025.10.21, 2025年10月21日, 2025 年 10 月 21 日 (a date field split in parts)."""
    m = DATE_RE.match(unicodedata.normalize("NFKC", text or ""))
    if not m:
        return None
    y, mo, d = (int(v) for v in m.groups())
    return (y, mo, d) if 1 <= mo <= 12 and 1 <= d <= 31 else None


def _blank(text: str | None) -> bool:
    """No letter or digit read at all."""
    return not any(ch.isalnum() for ch in (text or "").replace(EMPTY_MARK, ""))


CLEAR_WITH = ("select_all", "line", "none")   # options.clear_with (2026-12-05)
# Skills that act inside target.window: it is brought to the front first. Not `wait`
# (it waits for that window to come) nor `read` (looks only).
BRING_FORWARD = frozenset({"click", "type", "select", "check", "key", "type_many"})
# Skills whose first click lands on the element itself: that click brings its window up
# (checked right after); `key` has no element: the target's title bar is clicked first.
SWITCH_BY_ELEMENT = frozenset({"click", "type", "select", "check"})
ACTIVE_CONTRAST = 200     # a title bar's text this strong: the active window (titlebar.bar_contrast)
# Under ACTIVE_CONTRAST two windows are compared: the one whose title text is this much
# stronger is the active one. Windows 11 draws the active 受発注同時入力's small title
# ~174 natively, the greyed menu ~140 (run 9, 2026-12-07): both under 200, so the
# model's first pick won, wrong half the time.
CONTRAST_LEAD = 20
# s a way of bringing target.window up takes (click + a new look, ~10-15 s; the pointing
# model + reading back + that, ~20 s): with less left of timeout_s it is not tried,
# wrong_window is answered at once (run 9: a `key` ran out its 30 s instead).
BRING_WAY_S = {"seen": 12, "pointed": 20}
WAS_THERE = 0.85        # edges of a window's area alike before / after: it was on screen already
SAME_TITLE = 0.6         # titles this alike (SequenceMatcher on _norm) name one window
SAME_BAR_PX = 6           # two title lines this close are one (cascaded windows: ~20 px apart)
SAME_LINE_PX = 12         # P1 shadow: title lines this close in y (cascaded: 20-30 px apart)
SAME_BOX_IOU = 0.5        # ... with boxes overlapping this much (side by side: ~0) are one
TOGGLE_MAX = 12          # scan_form: unsure check boxes asked about in one picture, at most
TOGGLE_ZOOM = 3         # ... each enlarged this much
TOGGLE_PROMPT = (
    "Ảnh gồm các mảnh nhỏ cắt từ một cửa sổ Windows, mỗi mảnh có SỐ màu đỏ ở trên. Mỗi mảnh "
    "là một ô tick (check box) hoặc nút chọn tròn (radio), kèm chữ bên phải nó. Với mỗi số, "
    "cho biết: tick = ô đang được tick/chọn (có dấu ✓ hoặc chấm bên trong, hay ô tô đậm có dấu "
    "✓), khoa = ô bị mờ/khoá (viền và chữ xám nhạt, không bấm được). Trả về DUY NHẤT một JSON "
    'dạng {"1": {"tick": true, "khoa": false}, "2": {...}}; không chắc thì để null.')
TITLE_REACH = 0.15        # share of the screen above a window's box where its title bar may be
                          # (the model's box can leave the bar out: report 2026-12-06 3.A)
SNAP_W, SNAP_H = 200, 36
# type / select: when the point found fails these checks and the operation names its
# label, the input right of that label is looked for instead.
LABEL_FALLBACK = frozenset({"label_mismatch", "not_an_input", "outside_window", "not_found"})
FIELD_SEARCH = 700        # px right of a label within which its input is looked for
FIELD_BACK = 300          # ... and left of the point (it may land past the label)
FIELD_LIGHT = 190         # an input's inside is light (median grey); a label button is not
FIELD_MAX_H = 0.06        # an input box is at most this tall (share of the screen)
CARET_GAP = 0.55          # s between two looks at a field: its caret is off in one of them
LABEL_LEFT = 260          # px left of a field read for its label
FIELD_TRIES = 3           # boxes right of a label checked for being its field
FIELD_MIN_W = 0.02        # ... and at least this wide (38 px at 1920: not a gap between glyphs)   # px around a title-bar point looked at for its line of text
SELECT_SETTLE = 0.3     # s between Ctrl+A and the screenshot that checks what it selected
SPREAD_CELLS = 6        # changed cells outside the field after Ctrl+A: it selected the window
ROW_HALF = 0.011        # half a form row, share of the screen height (12 px at 1080)
# scan_form / target.component (2026-12-05)
SCAN_MARGIN_MODEL = 60  # px captured around the model's window box (it is off by tens of px)
SCAN_MARGIN_MAP = 16    # ... around a window found by its scanned picture
# when the frame's lines are not all inside that, once more with a wider margin: live
# 2026-12-05 the model's box of 受発注同時入力 was 74 px short of the right edge
SCAN_MARGIN_WIDE = 200
SCAN_WIDE_SHARE = 0.2   # ... or this share of the box's longer side, if more
STRICT_LOCATE = 0.9     # the scanned picture matches this well: the window is known, no model
COMPONENT_MARGIN = 8    # px around a box compared with the scan before it is pressed
SHOT_PAD = 4            # px around a box in its picture (field_shot)
# 0.6.5 (run 10): the mouse left on a box is moved off it before its picture, to a
# blank point of the map (no box, no table: nothing lights up under it) this far away;
PARK_STEPS = (30, 60, 100, 160)
PARK_CLEAR = 4          # px kept between the point and any box
# and the blinking text caret (~0.5 s on, ~0.5 s off) is left out of the picture of a
# field just typed into: a second picture CARET_WAIT s later, the one without it sent.
CARET_WAIT = 0.55
# 0.6.7 `scroll` (AgentOffice 2026-12-10, the 明細 table of 受発注同時入力 longer than the
# screen): the wheel turned with the mouse over target.component, then this long for
# the table to be drawn again before the screenshot after.
SCROLL_SETTLE = 0.3
CARET_W = 4             # px: the two pictures differ only in a strip this narrow...
CARET_H = 0.4           # ...and at least this share of the picture's height tall
SHOT_UNION_PX = 300_000  # boxes this close together are captured in one shot
TICK_INK = 0.12         # share of dark pixels inside a check box / radio: it is set
TITLE_PART = 400        # px of a title bar, from its left, where the title text is
# 0.7.0: a title bar on the screenshot the same as when it was checked natively (then
# no new capture): at most STRIP_PIXELS_MAX pixels differ by over STRIP_PIXEL levels,
# and STRIP_MEAN on average
STRIP_PIXEL, STRIP_PIXELS_MAX, STRIP_MEAN = 40, 2, 3.0
# type_many (0.7.0): a table moved more than this (px) is looked for after each cell;
# a box named in options.stop_if_changed changed when this many of its pixels did
MOVE_MAX = 200
WATCH_PIXELS = 3
REGION_ROW_MIN = 12     # ... at least (px)


def wait_prompt(mo_ta: str, nhan: str) -> str:
    what = mo_ta + (f" (có chữ '{nhan}')" if nhan else "")
    return (f"Trên màn hình có thấy: {what} không? Nếu CÓ: dòng đầu viết CO, các dòng sau "
            "chép nguyên văn chữ của nó. Nếu KHÔNG: chỉ viết KHONG.")


class ActionStop(Exception):
    """Ends an action early with a protocol status."""

    def __init__(self, status: str, code: str, text: str):
        super().__init__(text)
        self.status, self.code, self.text = status, code, text


@dataclass
class Outcome:
    status: str = "ok"
    read_back: Any = None
    confidence: float | None = None
    point: dict | None = None
    window: str | None = None
    window_source: str | None = None   # vision / titlebar / template (2026-12-04)
    window_entry: str | None = None    # the allowed_windows entry it matched
    read_back_source: str | None = None   # vision / confirmed
    dialogs: list = field(default_factory=list)
    error: dict | None = None
    frame_before: bytes | None = None
    frame_after: bytes | None = None
    # scan_form / target.component (2026-12-05): pictures uploaded by the session
    form: dict | None = None           # result.form (image set once uploaded)
    form_png: bytes | None = None      # the client area, native pixels
    field_png: bytes | None = None     # the box acted on, native, 4 px margin
    also_pngs: dict = field(default_factory=dict)   # id -> picture (options.also_shoot)
    also_missing: list = field(default_factory=list)  # also_shoot ids not in the map
    form_changed: bool | None = None
    changed_box: list | None = None    # [x, y, w, h] relative to the client area
    # type_many (0.7.0): one record per cell (result.cells), their pictures by index
    cells: list | None = None
    cell_pngs: dict = field(default_factory=dict)
    cells_done: int | None = None
    cells_stop: dict | None = None     # where and why the cells stopped (null: all done)

    def fail(self, status: str, code: str, text: str) -> "Outcome":
        self.status, self.error = status, error(code, text)
        return self


@dataclass
class Seen:
    """The last look at the window in front that found it allowed."""
    frame: bytes
    window: Window
    at: float
    keep: tuple | None = None   # where the last click may change the screen (0..1 box)
    stale: bool = False         # a click came after this look


def parse_combo(combo) -> tuple | None:
    """(tool, args) for a `key` value, or None when it is not allowed/known.
    The Windows key and ctrl+alt+del are refused."""
    if not isinstance(combo, str):
        return None
    parts = [p for p in combo.lower().replace(" ", "").split("+") if p]
    if not parts or len(parts) > 4 or any(p in FORBIDDEN_KEYS for p in parts):
        return None
    if {"ctrl", "alt"} <= set(parts) and parts[-1] in ("del", "delete"):
        return None
    *mods, last = parts
    if any(m not in MODIFIERS for m in mods):
        return None
    known = (last in KEY_NAMES or re.fullmatch(r"[a-z0-9]", last)
             or re.fullmatch(r"f([1-9]|1[0-2])", last))
    if not known:
        return None
    if not mods and last in KEY_NAMES:
        return "key", {"name": last}
    return "hotkey", {"combo": "+".join(parts)}


def first_word(text: str | None) -> str:
    """'Có.' -> 'CO', 'KHONG_RO' -> 'KHONG_RO' (accents dropped, upper case)."""
    words = (text or "").strip().split()
    return re.sub(r"[^A-Z_]", "", _norm(words[0]).upper()) if words else ""


def exe_name(exe: str) -> str:
    """'notepad.exe' -> 'Notepad', 'C:\\x\\ECUS5VNACCS.exe' -> 'ECUS5VNACCS'."""
    base = re.split(r"[\\/]", str(exe or ""))[-1]
    base = re.sub(r"\.exe$", "", base, flags=re.IGNORECASE)
    return base[:1].upper() + base[1:] if base.islower() else base


PREVIEW_MIN = 12        # a cut preview title must keep at least this much to count
PREVIEW_SIMILAR = 0.85  # ... and be this close to the beginning of an allowed entry


def preview_matches(title: str, allowed: list) -> bool:
    """A window title read on a taskbar preview names an allowed window. Previews cut
    long titles ("Gõ dòng chữ xin chào CY và..."): a cut title of 12+ characters that
    begins an allowed entry also counts."""
    if window_allowed(title, allowed):
        return True
    title = title.strip().lstrip("*").strip()          # "*" = unsaved document
    if window_allowed(title, allowed):
        return True
    cut = re.sub(r"(\.\.\.|…)\s*$", "", title).strip()
    have = _norm(cut)
    if cut == title or len(have) < PREVIEW_MIN:
        return False
    # The beginning of an entry, a misread letter allowed ("G6 dòng" for "Gõ dòng").
    return any(isinstance(e, str) and SequenceMatcher(None, have, _norm(e)[:len(have)]).ratio()
               >= PREVIEW_SIMILAR for e in allowed)


def same_command(seen: str | None, command: str) -> bool:
    """The Run box shows `command` (read by the model): equal once quotes, case and
    spaces are set aside. Anything more or less -> False (Enter is not pressed)."""
    def fold(s):
        return " ".join(str(s or "").replace('"', " ").replace("`", " ").lower().split())
    lines = [fold(line) for line in str(seen or "").splitlines() if line.strip()]
    return bool(lines) and lines[0] == fold(command)


def caret_free(first: bytes, second: bytes) -> bytes:
    """Of two pictures of one field taken CARET_WAIT s apart, the one without the
    blinking text caret: when they differ only in a thin upright strip (the caret),
    the lighter one there; any other difference -> the later picture (the field was
    still changing). Run 10: 「三菱／1」 with the caret after the 1 read as 「三菱／」."""
    try:
        a, b = formscan.gray_of(first), formscan.gray_of(second)
    except Exception:  # noqa: BLE001
        return second
    if a.shape != b.shape:
        return second
    diff = np.abs(a.astype(int) - b.astype(int)) > 60
    if not diff.any():
        return first
    ys, xs = np.nonzero(diff)
    if xs.max() - xs.min() + 1 > CARET_W or ys.max() - ys.min() + 1 < CARET_H * a.shape[0]:
        return second
    strip = (slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))
    return first if a[strip].mean() > b[strip].mean() else second


def same_strip(a, b) -> bool:
    """Two greys of one title bar off two screenshots are the same picture: JPEG noise
    only (a few levels), no glyph turned grey (~100 levels on the text)."""
    if a is None or b is None or a.shape != b.shape:
        return False
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return int((diff > STRIP_PIXEL).sum()) <= STRIP_PIXELS_MAX and float(diff.mean()) <= STRIP_MEAN


def parse_toggles(text: str | None, count: int) -> dict:
    """number -> (tick, locked), each True / False / None, from the answer to
    TOGGLE_PROMPT; {} when it is not JSON."""
    import json
    if not text:
        return {}
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():
        try:
            n = int(str(k).strip())
        except ValueError:
            continue
        if not 1 <= n <= count or not isinstance(v, dict):
            continue
        tick, locked = v.get("tick"), v.get("khoa")
        out[n] = (tick if isinstance(tick, bool) else None,
                  locked if isinstance(locked, bool) else None)
    return out


class Steps:
    """Seconds spent per step of one operation, for the log."""

    def __init__(self):
        self._at = time.monotonic()
        self._done: list = []

    def mark(self, name: str) -> None:
        now = time.monotonic()
        self._done.append((name, now - self._at))
        self._at = now

    def __str__(self) -> str:
        return ", ".join(f"{n} {s:.1f} s" for n, s in self._done) or "-"


def window_image(frame: bytes) -> bytes:
    """The screenshot shown to the model when it names the window in front, enlarged
    to WINDOW_READ_W wide (the PC sends 1280x720). No new capture: the same pixels,
    more of the model's image tokens per glyph. Measured 2026-12-07 on the 4 screens
    of the reports of 2026-12-06 (qwen3.5:9b, num_ctx 8192): 1280 -> 3/4 right (the
    cascaded windows named wrong), 1920 -> 4/4; ~2.6 s more per reading (1049 ->
    2209 prompt tokens). Thinking was worse (2-3/4) and 15-150 s: not used.
    Again on 8 screens (run 9 of 2026-12-07 added): the first reading 6/8 at 1280
    and 6/8 at 1920, wrong on different screens; the reading asked again (which
    window IS active) 4/4 right at 1920 where the first was wrong, 3/4 at 1280 -
    so both stay at 1920, the two bars' contrasts deciding (CONTRAST_LEAD)."""
    if not WINDOW_READ_W:
        return frame
    try:
        from PIL import Image
        im = Image.open(BytesIO(frame))
        if im.width >= WINDOW_READ_W:
            return frame
        h = round(im.height * WINDOW_READ_W / im.width)
        out = BytesIO()
        im.convert("RGB").resize((WINDOW_READ_W, h), Image.BICUBIC).save(out, format="JPEG",
                                                                        quality=90)
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return frame


def _confidence(verified: bool, text) -> float:
    if text is None:
        return 0.0
    return 0.9 if verified else 0.6


@timing.steps_of
class Actions:
    def __init__(self, device):
        self.d = device
        # Title bars seen on this machine (kept with the device: across operations).
        if not isinstance(getattr(device, "titles", None), TitleMemory):
            device.titles = TitleMemory()
        self.titles = device.titles
        # P1 (0.7.1): the window last confirmed in front + per window the shadow counts
        # (kept with the device: across operations and sessions)
        if not isinstance(getattr(device, "winmem", None), WindowMemory):
            device.winmem = WindowMemory(WINDOWS_DIR or None, getattr(device, "device_id", ""),
                                         WINDOW_TRUST_AFTER)
        self.winmem = device.winmem
        self._note = ""          # why the operation is still waiting (for a timeout)
        self._started = False    # the options passed: the operation began
        self._allowed: list = []
        self._seen: Seen | None = None
        self._out: Outcome | None = None
        self._kind: str | None = None
        self._switch_to: str | None = None   # target.window an element's click brings up
        self._switch_clicked = False         # ... that click went out (check the window)
        self._switch_from: str | None = None  # the entry in front before that click
        self._greyed: Window | None = None    # a window named in front but greyed (last look)
        self._field_frame: bytes | None = None  # screenshot of the field before it was clicked
        self._caret: tuple | None = None        # (origin, comp, time) of a field picture
                                                # that still needs its caret check
        # map_id -> (origin, grey strip off the screenshot) of the title bar last checked
        # natively and found active (0.7.0: the same strip again needs no capture)
        self._bars_ok: dict = {}
        self._batch: list = []                  # type_many: (box, cell request) in order
        self._watch: list = []                  # type_many: boxes of options.stop_if_changed
        # scan_form maps, by session (kept with the device; dropped at session_end)
        if not isinstance(getattr(device, "maps", None), MapStore):
            device.maps = MapStore()
        self.maps = device.maps
        self._fmap: FormMap | None = None       # the map of target.component / scan_form
        self._wmap: FormMap | None = None       # the session's latest map of target.window
                                                # (an operation without a component)
        self._deadline = 0.0                    # time.monotonic() when timeout_s runs out
        self._comp: formscan.Component | None = None   # the box acted on
        self._comp_origin: tuple | None = None  # where the client area is now (screen)
        self._comp_before: bytes | None = None  # the screenshot before the first input
        self._comp_patch: tuple | None = None   # the box's native capture (picture, x, y)
        # where boxes of the maps are pressed, learnt from the operations (2026-12-06):
        # kept with the device across sessions, in memory only
        if not isinstance(getattr(device, "lessons", None), learn.Lessons):
            device.lessons = learn.Lessons()
        self.lessons = device.lessons
        self._lesson: tuple | None = None       # (key, box, fx, fy, row, value hash) pressed

    async def run(self, op: Operation, allowed: list, processes: list | None = None) -> Outcome:
        """Carry out one operation within op.timeout_s. Never raises except on
        cancellation (the session then reports `stopped`)."""
        out = Outcome()
        self.d.begin(op.id)
        self._allowed, self._seen, self._out, self._kind = list(allowed or []), None, out, None
        self._processes = list(processes or [])
        self._note, self._started = "", False
        self._switch_to, self._switch_clicked = None, False
        self._greyed = None
        self._field_frame = None
        self._fmap = self._comp = self._comp_origin = self._comp_before = None
        self._wmap = None
        self._comp_patch = None
        self._caret = None
        self._lesson = None
        self._batch, self._watch = [], []
        self._deadline = time.monotonic() + op.timeout_s
        self.d.guard = None if op.skill == "open_window" else self._guard
        try:
            await asyncio.wait_for(self._run(op, allowed, out), op.timeout_s)
        except asyncio.TimeoutError:
            out.fail("timeout", "timeout",
                     f"over {op.timeout_s:g} s" + (f": {self._note}" if self._note else ""))
        except ActionStop as stop:
            out.fail(stop.status, stop.code, stop.text)
        except DeviceError as e:
            out.fail("device_error", "device_error", str(e))
        finally:
            self.d.guard = None
        self._learn(out)
        if out.status != "ok" and op.capture != "none" and out.frame_after is None                 and self._started:
            # Show what the screen looks like now: after something reached the
            # software, and also when nothing did (a wait that timed out) - the
            # person deciding what to do next needs the picture. Not for an
            # operation refused before it began (options checked).
            try:
                out.frame_after = await asyncio.wait_for(self.d.screenshot(), FINAL_SHOT_TIMEOUT)
            except (asyncio.TimeoutError, DeviceError):
                out.frame_after = self.d.raw_frame
        if op.capture == "none":
            out.frame_before = out.frame_after = None
        return out

    # --- the common frame ------------------------------------------------------

    def _check(self, op: Operation) -> None:
        """Refuse what cannot be done BEFORE anything is touched."""
        k, value, opt = op.skill, op.value, op.options
        if k not in SKILLS:
            raise ActionStop("unsupported", "skill", f"skill '{k}' is not supported")
        if k in NEEDS_TARGET and not op.description:
            raise ActionStop("failed", "missing_target", "target.description is missing")
        if k in ("type", "select"):
            if not isinstance(value, str) or (k == "select" and not value.strip()):
                raise ActionStop("failed", "value", "value must be a string")
            if "\n" in value or "\r" in value:
                raise ActionStop("failed", "multiline",
                                 "multi-line values are not supported (Enter may press the "
                                 "default button)")
            if opt.get("encoding", "unicode") not in ENCODINGS:
                raise ActionStop("unsupported", "encoding",
                                 f"encoding '{opt.get('encoding')}' is not supported (unicode only)")
            try:
                split_for_type(value)
            except ValueError as e:
                raise ActionStop("failed", "value", str(e)) from None
        if k == "type" and opt.get("after_typing", "none") not in ("none", "tab", "enter"):
            raise ActionStop("failed", "options", "after_typing must be none/tab/enter")
        if k == "select" and opt.get("select_by", "open_list") not in ("open_list", "type_text"):
            raise ActionStop("failed", "options", "select_by must be open_list/type_text")
        if k == "type" or (k == "select" and opt.get("select_by") == "type_text"):
            how = opt.get("clear_with", "select_all")
            if how not in CLEAR_WITH:
                raise ActionStop("failed", "options", "clear_with must be select_all/line/none")
            if how == "none" and value == "":
                raise ActionStop("failed", "options",
                                 "clear_with none cannot empty a field (value \"\")")
        if k == "check" and not isinstance(value, bool):
            raise ActionStop("failed", "value", "the value of check must be true/false")
        if k == "click":
            how = opt.get("click", "single")
            if how == "double":
                raise ActionStop("unsupported", "click",
                                 "double click is not supported (two commands through the relay "
                                 "are too slow to make a double click)")
            if how not in ("single", "right"):
                raise ActionStop("failed", "options", "click must be single/double/right")
        if k == "key" and parse_combo(value) is None:
            raise ActionStop("unsupported", "key", f"key combination '{value}' is not supported "
                             "or not allowed")
        if k == "move_pointer" and op.component is None:
            raise ActionStop("failed", "missing_target", "move_pointer needs target.component")
        if k == "scroll":
            if op.component is None:
                raise ActionStop("failed", "missing_target", "scroll needs target.component")
            if value not in SCROLL_WAYS:
                raise ActionStop("failed", "value", "the value of scroll must be down/up")
            steps = opt.get("steps", 1)
            if (not isinstance(steps, int) or isinstance(steps, bool)
                    or not 1 <= steps <= SCROLL_STEPS_MAX):
                raise ActionStop("failed", "options",
                                 f"steps must be a whole number 1..{SCROLL_STEPS_MAX}")
        if k == "type_many":
            self._check_cells(op)
        if k == "scan_form":
            if not op.window:
                raise ActionStop("failed", "missing_target", "scan_form needs target.window")
            if opt.get("map_id") is not None and not isinstance(opt.get("map_id"), str):
                raise ActionStop("failed", "options", "map_id must be a string or null")
        comp = op.component
        if comp is not None:
            # Before anything is touched: the box must be one of this session's maps.
            fmap = self.maps.get(op.session_id, comp.get("map_id"))
            if fmap is None:
                raise ActionStop("not_found", "no_such_component",
                                 f"no map '{str(comp.get('map_id'))[:40]}' in this session")
            box = fmap.comp(comp.get("id"))
            if box is None:
                raise ActionStop("not_found", "no_such_component",
                                 f"map '{fmap.map_id}' has no box {comp.get('id')!r}")
            sent = comp.get("box")
            if (isinstance(sent, list) and len(sent) == 4
                    and all(isinstance(v, (int, float)) for v in sent)
                    and any(abs(int(a) - int(b)) > 4 for a, b in zip(sent, box.box))):
                raise ActionStop("not_found", "no_such_component",
                                 f"box {box.id} of map '{fmap.map_id}' is {list(box.box)}, not "
                                 f"{list(sent)}")
            also = opt.get("also_shoot")
            if also is not None and not isinstance(also, list):
                raise ActionStop("failed", "options", "also_shoot must be a list of box ids")
            if opt.get("prev_ok") is not None and not isinstance(opt.get("prev_ok"), bool):
                raise ActionStop("failed", "options", "prev_ok must be true/false")
            self._fmap, self._comp = fmap, box
            self.maps.touch(fmap)

    def _check_cells(self, op: Operation) -> None:
        """type_many: every cell is checked as a `type` on a target.component would
        be, all before anything is touched; the boxes are kept in self._batch."""
        opt = op.options
        if not op.window:
            raise ActionStop("failed", "missing_target", "type_many needs target.window")
        if opt.get("encoding", "unicode") not in ENCODINGS:
            raise ActionStop("unsupported", "encoding",
                             f"encoding '{opt.get('encoding')}' is not supported (unicode only)")
        if opt.get("rescan", "on_change") not in RESCAN_WAYS:
            raise ActionStop("failed", "options", "rescan must be on_change/always/never")
        fmap = self.maps.get(op.session_id, opt.get("map_id"))
        if fmap is None:
            raise ActionStop("not_found", "no_such_component",
                             f"no map '{str(opt.get('map_id'))[:40]}' in this session")
        cells = opt.get("cells")
        if not isinstance(cells, list) or not 1 <= len(cells) <= TYPE_MANY_MAX:
            raise ActionStop("failed", "options", f"cells must be a list of 1..{TYPE_MANY_MAX}")
        batch, seen = [], set()
        for i, cell in enumerate(cells):
            where = f"cells[{i}]"
            if not isinstance(cell, dict):
                raise ActionStop("failed", "options", f"{where} must be an object")
            box = fmap.comp(cell.get("id"))
            if box is None:
                raise ActionStop("not_found", "no_such_component",
                                 f"{where}: map '{fmap.map_id}' has no box {cell.get('id')!r}")
            if box.id in seen:
                raise ActionStop("failed", "options", f"{where}: box {box.id} is there twice")
            seen.add(box.id)
            sent = cell.get("box")
            if (isinstance(sent, list) and len(sent) == 4
                    and all(isinstance(v, (int, float)) for v in sent)
                    and any(abs(int(a) - int(b)) > 4 for a, b in zip(sent, box.box))):
                raise ActionStop("not_found", "no_such_component",
                                 f"{where}: box {box.id} is {list(box.box)}, not {list(sent)}")
            value = cell.get("value")
            if not isinstance(value, str):
                raise ActionStop("failed", "value", f"{where}: value must be a string")
            if "\n" in value or "\r" in value:
                raise ActionStop("failed", "multiline", f"{where}: multi-line values are not "
                                 "supported (Enter may press the default button)")
            try:
                split_for_type(value)
            except ValueError as e:
                raise ActionStop("failed", "value", f"{where}: {e}") from None
            if cell.get("after_typing", "none") not in ("none", "tab", "enter"):
                raise ActionStop("failed", "options", f"{where}: after_typing must be none/tab/enter")
            how = cell.get("clear_with", "select_all")
            if how not in CLEAR_WITH:
                raise ActionStop("failed", "options",
                                 f"{where}: clear_with must be select_all/line/none")
            if how == "none" and value == "":
                raise ActionStop("failed", "options",
                                 f"{where}: clear_with none cannot empty a field (value \"\")")
            if cell.get("prev_ok") is not None and not isinstance(cell.get("prev_ok"), bool):
                raise ActionStop("failed", "options", f"{where}: prev_ok must be true/false")
            batch.append((box, cell))
        watch = opt.get("stop_if_changed") or []
        if not isinstance(watch, list) or len(watch) > STOP_IF_CHANGED_MAX:
            raise ActionStop("failed", "options",
                             f"stop_if_changed must be a list of at most {STOP_IF_CHANGED_MAX} box ids")
        boxes = []
        for ident in watch:
            box = fmap.comp(ident)
            if box is None:
                raise ActionStop("not_found", "no_such_component",
                                 f"stop_if_changed: map '{fmap.map_id}' has no box {ident!r}")
            boxes.append(box)
        self._fmap, self._batch, self._watch = fmap, batch, boxes
        self.maps.touch(fmap)

    async def _run(self, op: Operation, allowed: list, out: Outcome) -> None:
        self._check(op)
        self._started = True
        d = self.d
        if op.skill == "scan_form":
            await self._scan_form(op, out)
            return
        if op.skill == "screenshot":
            out.frame_after = await d.screenshot()
            win = await self._window(out.frame_after)
            self._report(win, allowed)
            return
        self._wmap = self._window_map(op)
        if op.skill == "open_window":
            await self._open_window(op, out)
            return
        before = await d.screenshot()
        if op.capture == "before_after":
            out.frame_before = before
        win = await self._window(before)
        self._accept(win, before, "")
        if op.skill in BRING_FORWARD and op.window and not self._is_target(win, op.window):
            # Another allowed window is in front (Steel Office Sim: the menu and each
            # screen are separate windows). An element's own click brings its window
            # up: the point must then lie OUTSIDE the window in front, and the window
            # is checked to be target.window right after that click, before any key.
            # `key` has no element: the target's title bar is clicked first.
            if op.skill in SWITCH_BY_ELEMENT:
                self._switch_to = op.window
                self._switch_from = win.match(self._allowed)[0]
                log("target.window chưa ở trước: lần bấm vào phần tử sẽ đưa nó lên, kiểm tra ngay sau")
            else:
                await self._bring_forward(op.window, win)
                before = d.raw_frame
                win = self._seen.window
        acted = await getattr(self, "_skill_" + op.skill)(op, out)
        if self._switch_to and self._switch_clicked:
            # Nothing after the click looked at the window (a plain click): look now.
            frame = await d.screenshot()
            self._accept(await self._window(frame), frame, " (after the click)")
            win = self._seen.window
        after = d.raw_frame
        if op.capture != "none":
            out.frame_after = after
        if acted and after is not None and op.skill != "type_many":   # checked per cell
            # Only the screenshots tell what happened. Unchanged outside the spot the
            # action itself changes -> same window, no new dialog, no model call.
            expected = self._expected_change(op, out)
            if changed_outside(before, after, expected):
                win_after = await self._window(after)
                self._report(win_after, allowed)
                if (win_after and is_new_dialog(win, win_after, d.scr_w * d.scr_h, allowed)
                        and not self._was_there(before, after, win_after)):
                    out.dialogs = [await self._dialog(win_after)]
            else:
                self._advance_look(after, expected)    # P1: the next operation's look
        await self._caret_picture(out)

    def _was_there(self, before: bytes | None, after: bytes, win: Window) -> bool:
        """The window now in front was already on the screen, unchanged, before the
        action: a window uncovered (the one under the window just closed) is no new
        dialog - only its title turned active (report 2026-12-06 3.C: Steel Office
        Sim's menu reported in `dialogs` after the last screen was closed)."""
        if before is None or not win.box or not self.d.scr_w:
            return False
        try:
            import cv2
            a, b = formscan.gray_of(before), formscan.gray_of(after)
        except Exception:  # noqa: BLE001
            return False
        if a.shape != b.shape:
            return False
        k = a.shape[1] / self.d.scr_w
        x0, y0, x1, y1 = (int(round(v * k)) for v in win.box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(a.shape[1], x1), min(a.shape[0], y1)
        if x1 - x0 < 20 or y1 - y0 < 20:
            return False
        ea = (cv2.Canny(a[y0:y1, x0:x1], 50, 150) > 0).astype(np.uint8)
        eb = (cv2.Canny(b[y0:y1, x0:x1], 50, 150) > 0).astype(np.uint8)
        if ea.sum() < 50 or eb.sum() < 50:
            return False
        kernel = np.ones((3, 3), np.uint8)
        recall = float((eb & cv2.dilate(ea, kernel)).sum()) / float(eb.sum())
        precision = float((ea & cv2.dilate(eb, kernel)).sum()) / float(ea.sum())
        same = min(recall, precision)
        if same >= WAS_THERE:
            log(f"cửa sổ lên trước đã có sẵn trên màn hình trước thao tác (giống {same:.2f}) "
                "-> không phải hộp thoại mới")
            return True
        return False

    def _expected_change(self, op: Operation, out: Outcome) -> tuple | None:
        """Where the action itself changes the screen, as 0..1 fractions: only the
        text typed into the field (`type` without Tab/Enter). Any other change is
        looked at. A box of a scan_form map: that box and the also_shoot boxes."""
        if self._comp is not None and self._comp_origin and self.d.scr_w:
            ox, oy = self._comp_origin
            table = self._table_of(self._comp) if op.skill == "scroll" else None
            if table is not None:
                # the wheel redraws the whole table (its header too, in some grids)
                x, y, w, h = table
                return self._fractions(ox + x - 6, oy + y - 6, w + 12, h + 12)
            boxes = [self._comp] + [c for c in (self._fmap.comp(i) for i in
                                                (op.options.get("also_shoot") or [])) if c]
            x0 = min(ox + c.box[0] for c in boxes) - 6
            y0 = min(oy + c.box[1] for c in boxes) - 6
            x1 = max(ox + c.box[0] + c.box[2] for c in boxes) + 6
            y1 = max(oy + c.box[1] + c.box[3] for c in boxes) + 6
            return self._fractions(x0, y0, x1 - x0, y1 - y0)
        if op.skill != "type" or op.options.get("after_typing", "none") != "none" \
                or not out.point or not self.d.scr_w:
            return None
        x, y, w, h = self._box(out.point["x"], out.point["y"], 450, 22, 450, 22)
        return self._fractions(x, y, w, h)

    def _table_of(self, comp) -> tuple | None:
        """The box (client pixels) of the table a cell of the map belongs to, or None."""
        gid = (comp.grid or {}).get("id")
        if gid is None or self._fmap is None:
            return None
        for g in self._fmap.grids:
            box = g.get("box") if isinstance(g, dict) else None
            if g.get("id") == gid and isinstance(box, (list, tuple)) and len(box) == 4:
                return tuple(int(v) for v in box)
        return None

    def _fractions(self, x: int, y: int, w: int, h: int) -> tuple:
        sw, sh = self.d.scr_w or 1, self.d.scr_h or 1
        return (x / sw, y / sh, (x + w) / sw, (y + h) / sh)

    # --- the window in front ------------------------------------------------------

    async def _window(self, frame: bytes, allowed: list | None = None) -> Window | None:
        """The window in front. The model reads the whole screenshot (which window,
        its box, a first reading of the title); then the title bar is always looked
        at closer (titlebar.py) - a whole-screen reading can name the window BEHIND
        (two title bars glued, 2026-12-04), so it never decides alone and a bar is
        learnt only from its own reading:
          1. its pixels match a title bar learnt before -> that entry (no reading);
          2. else the model reads the bar cut out at full resolution, choosing among
             the allowed names; an accepted bar is learnt.
        Without a box or a native region shot (older PC agent): the first reading.
        Only the TITLE decides, never the application name glued to it: every frame
        of one application shares that name (run 3 of 2026-12-04: a misread
        '受完/時間計上入力 - Steel Office Sim…' matched '*Steel Office Sim*' and the
        bar was never looked at). The "<tab> - <app>" form counts only for entries
        written that way ("* - Notepad").
        With a scan_form map at hand (target.component, scan_form again, or the
        session's latest map of target.window - _window_map): first the map's own
        picture (_window_by_map) - no model when it is there and active.
        P1 (0.7.1): then the window last CONFIRMED in front, when nothing is new on the
        screen since (_window_unchanged, executor/winmemory.py) - no model once that
        window has agreed with the model TRUST_AFTER times in a row (shadow before)."""
        d = self.d
        fmap = self._fmap or self._wmap
        if fmap is not None and (allowed is None or (fmap is self._wmap and fmap.entry in allowed)):
            win = await self._window_by_map(frame, fmap)
            if win is not None:
                self._keep_look(frame, win)
                return win
        names = [e for e in (self._allowed if allowed is None else allowed)
                 if isinstance(e, str) and e.strip()]
        fast = await self._window_unchanged(frame, names)
        if fast is not None and fast[1]:
            return fast[0]
        win = parse_window(await d.ask([window_image(frame)], WINDOW_PROMPT), d.scr_w, d.scr_h)
        if win is None:
            log("cửa sổ ở trước: model không đọc được")
        else:
            win = await self._identify(frame, win, names, retry=True)
        if fast is not None:
            self._shadow(fast[0], fast[2], win)
        self._keep_look(frame, win)
        return win

    # --- P1: the window in front when nothing is new on the screen (winmemory.py) -----

    async def _window_unchanged(self, frame: bytes | None, allowed: list) -> tuple | None:
        """(the window last confirmed in front, whether that answer is trusted, its
        key) when NOTHING is new on the screen since that confirmation: this
        screenshot is that one pixel for pixel (winmemory.quiet - a window or dialog
        that came up, anywhere, changes pixels) and its title bar strip, captured
        AGAIN at native resolution, is the strip captured then (winmemory.same_native
        - a window that lost the focus draws its title pale; anything over the bar
        covers it). None: the model looks, as before."""
        d, mem = self.d, self.winmem
        look = mem.look
        if not WINDOW_MEMORY or look is None or not frame or not d.scr_w:
            return None
        screen = (d.scr_w, d.scr_h)
        if look.screen != screen or time.monotonic() - look.at > LOOK_MAX_AGE:
            mem.look = None
            return None
        if mem.disabled(look.key, screen):
            return None
        moved = what_moved(look.frame, frame)
        if moved is not None:
            if moved["pixels"] is not None and moved["pixels"] <= SMALL_CHANGE:
                # a near miss, kept in the log to see what keeps a screen from being quiet
                log(f"cửa sổ ở trước: màn hình khác lần xác nhận trước ở một vùng nhỏ "
                    f"({moved['pixels']} điểm ảnh, vùng {list(moved['box'])} trên ảnh chụp) "
                    "-> hỏi model")
            return None
        shot, native = await d.capture_region(*look.region)
        if shot is None or not native or not same_native(look.strip, shot):
            log("cửa sổ ở trước: màn hình như lần xác nhận trước nhưng thanh tiêu đề (ảnh gốc) "
                "đã khác -> hỏi model")
            return None
        win = replace(look.window, source="template", active=True, bar_shot=(look.region, shot))
        win.entry = (look.window.entry if look.window.entry in allowed
                     else self._title_entry(win, allowed))
        trusted = mem.trusted(look.key, screen)
        if trusted:
            look.frame, look.at = frame, time.monotonic()
            log(f"cửa sổ ở trước: màn hình không đổi từ lần xác nhận trước, thanh tiêu đề y hệt "
                f"-> vẫn là '{win.title[:40]}', không gọi model")
        else:
            done = mem.counts(look.key, screen).get("agree", 0)
            log(f"cửa sổ ở trước (P1 chạy thử {done}/{mem.trust_after}): màn hình không đổi -> "
                f"bộ nhớ nói vẫn là '{win.title[:40]}'; vẫn hỏi model để đối chiếu")
        return win, trusted, look.key

    def _shadow(self, fast: Window, key: str, win: Window | None) -> None:
        """P1 in shadow: the memory's answer `fast` against the model's look `win`
        (which is the one used). Agreements in a row make the memory trusted for that
        window; a disagreement starts the count again and forgets the look."""
        mem, screen = self.winmem, (self.d.scr_w, self.d.scr_h)
        same = self._same_answer(fast, win)
        if same is None:
            log("P1 chạy thử: model không cho câu trả lời rõ (không đọc được / không đo được "
                "tiêu đề) -> không tính lần này")
            return
        if same:
            n = mem.agree(key, screen)
            log(f"P1 chạy thử: model cũng nói '{fast.title[:40]}' đang ở trước "
                f"({min(n, mem.trust_after)}/{mem.trust_after})"
                + (" -> từ giờ cửa sổ này không gọi model khi màn hình không đổi"
                   if n == mem.trust_after else ""))
            return
        strikes = mem.disagree(key, screen)
        log(f"P1 chạy thử: LỆCH - bộ nhớ nói '{fast.title[:40]}', model nói "
            f"'{(win.title if win else '?')[:40]}' (active={win.active if win else None}) -> "
            f"đếm lại từ đầu, lệch lần {strikes}/{STRIKES_MAX}"
            + (" -> TẮT P1 cho cửa sổ này" if strikes >= STRIKES_MAX else ""))

    @staticmethod
    def _same_answer(fast: Window, win: Window | None) -> bool | None:
        """Whether the model's look names, as the window in front, the window the
        memory named. None: nothing to compare with (nothing read, no box, or the
        model's window not settled active / greyed)."""
        if win is None or not win.box:
            return None
        # one title (or one entry: a title misread) AND the same title line - two
        # cascaded windows (~20-30 px apart) are two windows even with one title
        same_title = bool(title_key(fast.title)) and title_key(fast.title) == title_key(win.title)
        if fast.bar_point and win.bar_point:
            # x is not compared: a map's bar point sits at a third of the bar, a read
            # title line's in its middle; the boxes overlapping tells side by side apart
            close = (abs(fast.bar_point[1] - win.bar_point[1]) <= SAME_LINE_PX
                     and iou(fast.box, win.box) >= SAME_BOX_IOU)
            same = close and (same_title or bool(fast.entry and fast.entry == win.entry))
        else:
            same = same_title
        if win.active is False:
            return False if same else None      # that very window, drawn greyed
        if win.active is None:
            return None
        return same

    def _keep_look(self, frame: bytes | None, win: Window | None) -> None:
        """A look that CONFIRMED the window in front - its box, an allowed entry, its
        title bar read or matched by pixels, drawn active, its strip captured at native
        resolution - is the one the next screenshots are compared with (P1). Anything
        less leaves the earlier look (a screen like ITS screenshot still shows that
        window in front)."""
        d, mem = self.d, self.winmem
        if (not WINDOW_MEMORY or win is None or not frame or not d.scr_w or not win.box
                or not win.entry or win.active is not True or win.bar_shot is None
                or win.source not in ("titlebar", "template")):
            return
        region, shot = win.bar_shot
        try:
            strip = formscan.gray_of(shot)
        except Exception:  # noqa: BLE001 - unreadable
            return
        mem.look = Look(frame, replace(win, bar_shot=None), tuple(int(v) for v in region), strip,
                        (d.scr_w, d.scr_h), time.monotonic(), window_key(win))

    def _advance_look(self, frame: bytes | None, keep: tuple | None) -> None:
        """Our own step changed the screen only where it acts (`keep`, 0..1 box: the
        box typed into): the window confirmed in front still is, its look moves on to
        this screenshot. A change anywhere else leaves the look where it was - the
        next look then asks the model."""
        look = self.winmem.look
        if look is None or not frame or frame is look.frame:
            return
        moved = what_moved(look.frame, frame, keep)
        if moved is None:
            look.frame, look.at = frame, time.monotonic()
            return
        where = (f" ({moved['pixels']} điểm ảnh, vùng {list(moved['box'])} trên ảnh chụp)"
                 if moved["pixels"] is not None and moved["pixels"] <= SMALL_CHANGE else "")
        log(f"P1: màn hình đổi ngoài chỗ vừa thao tác{where} -> lần nhìn sau hỏi model")

    async def _identify(self, frame: bytes, win: Window, allowed: list,
                        retry: bool, beat: int | None = None) -> Window:
        """The title bar of the window the model named, looked at closely (see
        _window). Its text contrast tells whether it is the ACTIVE window: two
        windows side by side (Steel Office Sim's menu and a screen) were named the
        wrong way round - the one named had a greyed title (live 2026-12-05). Then
        the model is asked once more which window is active; that other window
        replaces it when its own bar shows an active title: over ACTIVE_CONTRAST,
        or CONTRAST_LEAD stronger than the first one's (`beat`; Windows 11 draws a
        small active title ~174, run 9 of 2026-12-07)."""
        d = self.d
        if not win.box or not allowed or not d.scr_w:
            return win
        screen = (d.scr_w, d.scr_h)
        box = strip_box(win.box, *screen)
        strip, native = await d.capture_region(*box)
        if strip is None or not native:
            return win
        win.bar_shot = (box, strip)          # P1: what its bar looked like (natively)
        origin = box[:2]
        bar = bar_part(strip, origin, win.box, d.scr_h, scr_w=d.scr_w)
        line = bar_line(strip, origin, win.box, d.scr_h, scr_w=d.scr_w)
        if line:
            win.bar_point = ((line[0] + line[2]) // 2, (line[1] + line[3]) // 2)
        raw = bar_part(strip, origin, win.box, d.scr_h, stretch=False, scr_w=d.scr_w)
        contrast = bar_contrast(raw) if raw else None
        win.contrast = contrast
        stronger = (contrast is not None and beat is not None
                    and contrast >= beat + CONTRAST_LEAD)
        if contrast is not None and contrast < ACTIVE_CONTRAST and not stronger:
            if not retry:
                win.active = False
                return win
            log(f"cửa sổ ở trước: thanh tiêu đề trông KHÔNG hoạt động (tương phản {contrast}) "
                "-> hỏi lại cửa sổ nào đang hoạt động")
            other = parse_window(await d.ask([window_image(frame)], inactive_prompt(win.title)),
                                 d.scr_w, d.scr_h)
            if other is not None and other.box:
                if encloses(other.box, win.box):
                    # The application's outer frame (always active for Windows): the
                    # window named is one of its inner windows, and a greyed one.
                    if (await self._contrast_of(other) or 0) >= ACTIVE_CONTRAST:
                        win.active = False
                        log("cửa sổ ở trước: cửa sổ đã gọi tên là khung con đang mờ")
                elif not self._same_window(other, win):
                    again = await self._identify(frame, other, allowed, retry=False,
                                                 beat=contrast)
                    if again.active and not self._same_bar(again, win):
                        log("cửa sổ ở trước: đã thấy cửa sổ đang hoạt động"
                            + (f" (tương phản {again.contrast} so với {contrast})"
                               if again.contrast is not None else ""))
                        win.active = False
                        self._greyed = win        # where it is, if it must be raised
                        return again
                    weaker = (again.contrast is not None
                              and contrast - again.contrast >= CONTRAST_LEAD)
                    if weaker:
                        # The model's second pick is drawn clearly paler: the first
                        # one is the active window after all (174 against 140).
                        win.active = True
                        log(f"cửa sổ ở trước: cửa sổ model chỉ lần hai còn mờ hơn (tương phản "
                            f"{again.contrast} so với {contrast}) -> giữ cửa sổ đã gọi tên")
                    elif iou(other.box, win.box) >= SAME_WINDOW_IOU:
                        # Cascaded windows (~20 px apart, boxes overlapping > 90 %): the
                        # model names ANOTHER window as the active one and this one's
                        # bar is greyed - two signals agree, it is not in front even
                        # when that other bar could not be measured (0.6.1, report
                        # 2026-12-06 3.B: a click aimed at 受発注同時入力 closed
                        # 加工指示入力 in front of it). (One greyed measure alone is
                        # not enough: the active 受発注 window measures 174.)
                        win.active = False
                        self._greyed = win
                        log("cửa sổ ở trước: model chỉ một cửa sổ KHÁC chồng lên cửa sổ này "
                            "-> cửa sổ đã gọi tên coi là KHÔNG ở trước")
        elif contrast is not None:
            win.active = True
            if stronger:
                log(f"cửa sổ ở trước: tiêu đề đậm hơn rõ rệt cửa sổ kia (tương phản {contrast} "
                    f"so với {beat}) -> cửa sổ đang hoạt động")
        found = self.titles.find(strip, origin, win.box, screen)
        if found:
            key, title = found
            win.title, win.source = title, "template"
            win.entry = key if key in allowed else self._title_entry(win, allowed)
            log("cửa sổ ở trước: nhận ra thanh tiêu đề đã gặp (so điểm ảnh)"
                + ("" if win.entry else " - không thuộc danh sách"))
            self._remember_place(win, screen)
            return win
        if bar is None:
            win.entry = window_allowed(win.title, allowed, loose=False)
            return win
        title, entry = await self._read_bar(win, bar, allowed)
        if not entry:
            moved = await self._read_line_under(win, strip, origin, allowed)
            if moved is not None:
                title, entry = moved
        if title:
            win.title, win.source = title, "titlebar"
        if entry:
            win.entry, win.source = entry, "titlebar"
            self.titles.learn(entry, win.match([entry])[1] or title, strip, origin, win.box, screen)
            self._remember_place(win, screen)
            log("cửa sổ ở trước: đọc thanh tiêu đề ở độ phân giải gốc -> khớp danh sách")
        return win

    async def _read_bar(self, win: Window, bar: bytes, allowed: list) -> tuple:
        """(title as read, allowed entry or None) of one cut-out title line."""
        d = self.d
        d.save_debug("titlebar", bar)
        title, choice = parse_choice(await d.ask([for_reading(bar, True)], choice_prompt(allowed)),
                                     allowed)
        entry = decide(title, choice, allowed)
        if not entry and title:
            entry = self._title_entry(replace(win, title=title), allowed)
        return title, entry

    async def _read_line_under(self, win: Window, strip: bytes, origin: tuple,
                               allowed: list) -> tuple | None:
        """The line read off the bar is no allowed window: the model's box may begin on
        a row of text of the window BEHIND (run 10 of 2026-12-07: the 「更新」 dialog
        right under the column headers of 受発注同時入力 - '名品名' read three `wait`s in
        a row). The next line of text down is read once; when it is an allowed window,
        the box's top moves there (title bar point, contrast and the learnt bar follow).
        (title, entry) then, else None."""
        d = self.d
        top = next_line_top(strip, origin, win.box, d.scr_h, scr_w=d.scr_w)
        if top is None:
            return None
        box = (win.box[0], max(0, top - LINE_PAD), win.box[2], win.box[3])
        if box[3] - box[1] < 20:
            return None
        bar = bar_part(strip, origin, box, d.scr_h, scr_w=d.scr_w)
        if bar is None:
            return None
        title, entry = await self._read_bar(win, bar, allowed)
        if not entry:
            log("cửa sổ ở trước: dòng chữ kế dưới cũng không phải cửa sổ trong danh sách")
            return None
        win.box = box
        line = bar_line(strip, origin, box, d.scr_h, scr_w=d.scr_w)
        if line:
            win.bar_point = ((line[0] + line[2]) // 2, (line[1] + line[3]) // 2)
        raw = bar_part(strip, origin, box, d.scr_h, stretch=False, scr_w=d.scr_w)
        if raw:
            win.contrast = bar_contrast(raw)
        log("cửa sổ ở trước: dòng chữ đầu là của cửa sổ phía sau -> dòng kế dưới là thanh tiêu "
            f"đề, khớp danh sách (đỉnh khung {win.box[1]})")
        return title, entry

    @staticmethod
    def _same_window(a: Window, b: Window) -> bool:
        """The model's second answer names the window of its first (boxes nearly the
        same and titles alike - a whole-screen reading of kanji varies: '受発注即時入力'
        for '受発注同時入力')."""
        if iou(a.box, b.box) < SAME_WINDOW_IOU:
            return False
        ta, tb = _norm(a.title), _norm(b.title)
        return bool(ta and tb) and SequenceMatcher(None, ta, tb).ratio() >= SAME_TITLE

    @staticmethod
    def _same_bar(a: Window, b: Window) -> bool:
        """Two readings found the same title line (one window, not two)."""
        if not a.bar_point or not b.bar_point:
            return False
        return (abs(a.bar_point[0] - b.bar_point[0]) <= SAME_BAR_PX
                and abs(a.bar_point[1] - b.bar_point[1]) <= SAME_BAR_PX)

    def _remember_place(self, win: Window, screen: tuple) -> None:
        if win.entry and win.bar_point and win.box:
            self.titles.remember_place(win.entry, win.title, win.bar_point, win.box, screen)

    async def _bar_names(self, win: Window, target: str) -> bool:
        """The title bar of `win` (seen greyed) names target.window: the whole-screen
        reading first, else its bar - by the shape of a learnt bar, else read closely
        (a whole-screen reading of greyed kanji is the least reliable of all)."""
        if win.match([target])[0]:
            return True
        d = self.d
        screen = (d.scr_w, d.scr_h)
        sbox = strip_box(win.box, *screen)
        strip, native = await d.capture_region(*sbox)
        if strip is None or not native:
            return False
        found = self.titles.find(strip, sbox[:2], win.box, screen)
        if found:
            return found[0] == target or bool(window_allowed(found[1], [target], loose=False))
        bar = bar_part(strip, sbox[:2], win.box, d.scr_h, scr_w=d.scr_w)
        if bar is None:
            return False
        title, choice = parse_choice(await d.ask([for_reading(bar, True)], choice_prompt([target])),
                                     [target])
        if decide(title, choice, [target]):
            self.titles.learn(target, title or target, strip, sbox[:2], win.box, screen)
            return True
        return False

    async def _known_bar(self, target: str) -> tuple | None:
        """The title-line point of target.window where it was last seen, when its bar
        is still there (pixels of the learnt bar, at the same place), else None. The
        pointing model lands title bars off (live 2026-12-05: on the toolbar)."""
        d = self.d
        screen = (d.scr_w, d.scr_h)
        for entry, point, box in self.titles.places_for(target, screen):
            sbox = strip_box(box, *screen)
            strip, native = await d.capture_region(*sbox)
            if strip is None or not native:
                continue
            found = self.titles.find(strip, sbox[:2], box, screen)
            if found and (found[0] == entry or window_allowed(found[1], [target], loose=False)):
                log("target.window: thanh tiêu đề vẫn ở chỗ đã thấy -> bấm vào đó")
                return point
        return None

    async def _target_bar_active(self, target: str) -> Window | None:
        """For `wait`: target.window's learnt title bar still where it was last seen and
        drawn active (over ACTIVE_CONTRAST) - the window in front, known by its pixels,
        no model (0.6.5; run 10: each look cost ~12 s and three model calls). None:
        look the usual way."""
        d = self.d
        screen = (d.scr_w, d.scr_h)
        for entry, point, box in self.titles.places_for(target, screen):
            sbox = strip_box(box, *screen)
            strip, native = await d.capture_region(*sbox)
            if strip is None or not native:
                continue
            found = self.titles.find(strip, sbox[:2], box, screen)
            if not found or not (found[0] == entry
                                 or window_allowed(found[1], [target], loose=False)):
                continue
            raw = bar_part(strip, sbox[:2], box, d.scr_h, stretch=False, scr_w=d.scr_w)
            contrast = bar_contrast(raw) if raw else None
            if contrast is None or contrast < ACTIVE_CONTRAST:
                return None
            log(f"wait: thanh tiêu đề đã học của '{target[:40]}' vẫn ở chỗ cũ và đang hoạt động "
                f"(tương phản {contrast}) -> không gọi model")
            return Window(title=found[1], box=box, entry=found[0], source="template",
                          active=True, bar_point=point, contrast=contrast,
                          bar_shot=(sbox, strip))
        return None

    async def _contrast_of(self, win: Window) -> int | None:
        """The title-text contrast of a window's bar (titlebar.bar_contrast)."""
        d = self.d
        box = strip_box(win.box, d.scr_w, d.scr_h)
        strip, native = await d.capture_region(*box)
        if strip is None or not native:
            return None
        raw = bar_part(strip, box[:2], win.box, d.scr_h, stretch=False, scr_w=d.scr_w)
        return bar_contrast(raw) if raw else None

    async def _line_active(self, point: tuple, beat: int | None = None) -> bool:
        """The line of title text at `point` is drawn as the active window's: over
        ACTIVE_CONTRAST, or CONTRAST_LEAD stronger than `beat` (the other window's)."""
        d = self.d
        half = max(REGION_ROW_MIN, round(ROW_HALF * (d.scr_h or 1080)))
        image, native = await d.capture_region(*self._box(point[0], point[1], 200, half, 500, half))
        if image is None or not native:
            return False
        contrast = bar_contrast(image) or 0
        return contrast >= ACTIVE_CONTRAST or (beat is not None and contrast >= beat + CONTRAST_LEAD)

    def _raised(self, target: str) -> Window:
        """The window brought up when the model cannot name it (side by side, it keeps
        naming the other, now greyed): known by its entry only, no box."""
        name = " ".join(target.replace("*", " ").split()) or target
        entry = target if target in self._allowed else window_allowed(name, self._allowed)
        return Window(name, entry=entry, source="titlebar", active=True)

    @staticmethod
    def _title_entry(win: Window, allowed: list) -> str | None:
        """The entry a title (read off the bar) is, exactly: the title itself, or
        "<tab> - <app>" for an entry written that way."""
        entry = window_allowed(win.title, allowed, loose=False)
        if not entry and win.composite:
            entry = window_allowed(win.composite, dash_entries(allowed), loose=False)
        return entry

    @staticmethod
    def _is_target(win: Window | None, target: str) -> bool:
        """The window in front is the operation's own target.window (and its title is
        not greyed: then another window is the active one)."""
        return bool(win and win.active is not False and win.match([target])[0])

    async def _bring_forward(self, target: str, current: Window | None) -> None:
        """Bring target.window to the front when another allowed window is there.
        Windows drawn inside one application (Steel Office Sim: the menu, each
        screen) share one taskbar button: the target's own title line is clicked and
        the window in front checked again. Where that line is, in turn:
          1. the target seen greyed on the last look (its bar measured), or where its
             learnt bar was last seen and still is;
          2. else / when that click did not raise it: the pointing model, the point
             moved onto its line of text and read back (it must name the target).
        A remembered place can be the application's OUTER bar, whose name a pattern
        like 'Steel Office Sim*' matches too (live 2026-12-05): hence the second way.
        Raises wrong_window when it cannot be done."""
        log("đưa cửa sổ target.window lên trước (bấm thanh tiêu đề của nó)")
        reason, tried = "", []
        for way in ("seen", "pointed"):
            if self._deadline and self._deadline - time.monotonic() < BRING_WAY_S[way]:
                log(f"không đủ thời gian cho cách '{way}' -> trả wrong_window ngay")
                break
            if way == "seen":
                point = await self._seen_bar(target, current)
            else:
                point, reason = await self._pointed_bar(target, current)
            if point is None or any(abs(point[0] - p[0]) + abs(point[1] - p[1]) < 12
                                    for p in tried):
                continue
            tried.append(point)
            # What a timeout from here on would say: the click below went out, the
            # operation's own input did not (run 9: `acted: true` read as "F10 sent").
            self._note = (f"only the title bar of '{target[:40]}' was clicked (to bring it up); "
                          "the operation's own input was not sent")
            if await self._click_raises(target, point):
                self._note = ""
                return
            if way == "seen":
                self.titles.forget_place(target)
            reason = (f"clicked the title bar of '{target}', but the window in front is "
                      f"'{(self._out.window if self._out else None) or '?'}'"
                      + self._contrasts())
        if tried:
            reason = (reason or f"the window '{target}' is not in front") + (
                "; only its title bar was clicked, the operation's own input was not sent")
        raise ActionStop("wrong_window", "target_window",
                         reason or f"the window '{target}' is not in front and its title bar "
                         "was not found")

    def _contrasts(self) -> str:
        """' (title contrast A; greyed B)' of the last look, for a reason."""
        seen = self._seen.window if self._seen else None
        greyed = self._greyed
        parts = []
        if seen is not None and seen.contrast is not None:
            parts.append(f"title contrast {seen.contrast}")
        if greyed is not None and greyed is not seen and greyed.contrast is not None:
            parts.append(f"other window {greyed.contrast}")
        return f" ({'; '.join(parts)})" if parts else ""

    async def _seen_bar(self, target: str, current: Window | None) -> tuple | None:
        for w in (current, self._greyed):
            if (w is not None and w.active is False and w.bar_point and w.box
                    and await self._bar_names(w, target)):
                log("target.window: chính là cửa sổ đang mờ -> bấm dòng tiêu đề của nó")
                return w.bar_point
        return await self._known_bar(target)

    async def _pointed_bar(self, target: str, current: Window | None) -> tuple:
        """(point or None, why not) from the pointing model, checked."""
        d = self.d
        name = " ".join(target.replace("*", " ").split()) or target
        point = await d.ground(f"the title bar of the window titled '{name}' (the bar with its "
                               "title text at the top of that window)")
        if not point:
            return None, f"the window '{target}' is not in front and its title bar was not found"
        point = await self._snap_to_text(point)
        if (current is not None and current.box and current.active is not False
                and current.contains(*point)):
            return None, (f"the window '{target}' is not in front; the title bar found lies "
                          "inside the window in front")
        half = max(REGION_ROW_MIN, round(ROW_HALF * (d.scr_h or 1080)))
        # A title sits at the LEFT of its bar: the point can land in the empty middle
        # (run 9: (1052,65), the title at x 450-550, outside the old 200 px to the left).
        text = await d.read_region(self._box(point[0], point[1], BAR_READ_LEFT, half,
                                             BAR_READ_RIGHT, half),
                                   TITLE_READ_PROMPT, "titlebar")
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if not any(window_allowed(line, [target]) or entry_coverage(target, line) >= CHOICE_MIN
                   for line in lines):
            known = [e for e in self._allowed + [target] if isinstance(e, str)]
            if any(entry_coverage(e, line) >= READ_QUOTE_MIN for e in known for line in lines):
                return None, (f"the window '{target}' is not in front; the bar found reads "
                              f"'{' / '.join(lines)[:60]}'")
            # nothing in common with any window name: not a reading worth quoting
            # (run 9: 'Chức năng', a word that is nowhere on the screen)
            return None, (f"the window '{target}' is not in front; the title bar found "
                          "could not be read")
        return point, ""

    async def _click_raises(self, target: str, point: tuple) -> bool:
        """Click a title line; whether target.window is then the window in front."""
        d = self.d
        guard, d.guard = d.guard, None     # outside the window in front, on purpose
        try:
            await d.click(*point)
        finally:
            d.guard = guard
        frame = await self._settle()
        win = await self._window(frame)
        if (not self._is_target(win, target) and win is not None and win.active is False
                and await self._line_active(point, win.contrast)):
            # Side by side the model keeps naming the other window, greyed now: the
            # title clicked is drawn active - that is the window in front. (Only with
            # the other greyed: the application's outer bar is always drawn active.)
            log("thanh tiêu đề vừa bấm đang hoạt động -> target.window đã lên trước")
            win = self._raised(target)
        self._accept(win, frame, " (after bringing target.window up)")
        return self._is_target(win, target)

    async def _snap_to_text(self, point: tuple) -> tuple:
        """The pointing model lands a title bar's point some px off (live 2026-12-05:
        y=28 between the application's outer bar at y~11 and the menu window's bar at
        y~39, a click there brought nothing up). The point is moved onto the nearest
        line of text, found on a native capture around it; unchanged when none is."""
        d = self.d
        px, py = point
        x, y, w, h = self._box(px, py, SNAP_W, SNAP_H, SNAP_W, SNAP_H)
        image, native = await d.capture_region(x, y, w, h)
        if image is None or not native:
            return point
        rows = text_rows(image)
        if not rows:
            return point
        size = image_size(image) or (w, h)
        k = h / size[1] if size[1] else 1.0
        centres = [y + (a + b) / 2 * k for a, b in rows]
        best = min(centres, key=lambda c: abs(c - py))
        return px, round(best)

    def _report(self, win: Window | None, allowed: list) -> tuple:
        """Record what the window in front is called (and how it was known) in the
        outcome; returns (matched entry or None, name)."""
        entry, name = win.match(allowed) if win else (None, None)
        if self._out is not None:
            self._out.window = name
            self._out.window_source = win.source if win else None
            self._out.window_entry = entry
        return entry, name

    def _accept(self, win: Window | None, frame: bytes, when: str) -> None:
        """The window in front must be an allowed one; it becomes the last look."""
        entry, name = self._report(win, self._allowed)
        if not entry:
            raise ActionStop("wrong_window", "wrong_window",
                             f"the window in front{when} is '{(name or '?')[:80]}', not one of "
                             "allowed_windows")
        if self._switch_to and self._switch_clicked:
            if (not self._is_target(win, self._switch_to) and win.active is False
                    and entry == self._switch_from):
                # The window in front before the click is greyed now: the click brought
                # its own window up, which the model does not name (side by side).
                log("cửa sổ trước lần bấm giờ mờ đi -> target.window đã lên trước")
                win = self._raised(self._switch_to)
                self._report(win, self._allowed)
            if not self._is_target(win, self._switch_to):
                raise ActionStop("wrong_window", "target_window",
                                 f"clicked inside target.window '{self._switch_to[:60]}', but the "
                                 f"window in front{when} is '{(name or '?')[:60]}'")
            log("target.window đã lên trước sau lần bấm")
            self._switch_to, self._switch_clicked = None, False
        self._seen = Seen(frame, win, time.monotonic())

    async def _guard(self, tool: str, args: dict) -> None:
        """Called by the device RIGHT BEFORE every mouse / keyboard input. The window in
        front must still be the allowed one, and a click inside its box. A new look is
        a screenshot; the model reads it only when the screen changed since the last
        good look (outside the spot the last click itself changes)."""
        if tool not in GUARDED_TOOLS:
            return
        seen = self._seen
        if seen is None:
            raise ActionStop("wrong_window", "wrong_window", "the window in front was not checked")
        now = time.monotonic()
        # A mouse input always gets a new look: a window can come to the front at any
        # moment of the seconds spent locating. Keys right after a look reuse it.
        if tool in POINT_TOOLS or seen.stale or now - seen.at > GUARD_MAX_AGE:
            seen = await self._look(await self.d.screenshot(), tool, now)
        if tool in POINT_TOOLS:
            x, y = args.get("x", -1), args.get("y", -1)
            inside = await self._inside(seen.window, x, y)
            if self._switch_to and not self._switch_clicked and tool == "click":
                if inside:
                    raise ActionStop("not_found", "outside_window",
                                     f"point ({x},{y}) lies in the window in front "
                                     f"'{seen.window.title[:40]}', not in target.window "
                                     f"'{self._switch_to[:40]}'")
                self._switch_clicked = True          # on before the click goes out
            elif not inside:
                raise ActionStop("not_found", "outside_window",
                                 f"point ({x},{y}) is outside the window '{seen.window.title[:60]}' "
                                 f"(box {list(seen.window.box)})"
                                 if seen.window.box else "the window's box is unknown")
        if tool == "click":
            seen.stale = True
            seen.keep = self._fractions(*self._box(args["x"], args["y"], 500, 120, 1200, 240))

    async def _look(self, frame: bytes, tool: str, at: float) -> Seen:
        """A new look at the window in front from `frame` (a screenshot started at `at`,
        monotonic): the model reads it only when the screen changed since the last good
        look, outside the spot the last click itself changes. After the click meant to
        bring target.window up, always read: two windows side by side change little on
        screen when they swap."""
        seen = self._seen
        if changed_outside(seen.frame, frame, seen.keep) or self._switch_clicked:
            self._accept(await self._window(frame), frame, f" (right before the {tool})")
            return self._seen
        seen.frame, seen.at, seen.stale = frame, at, False
        return seen

    def _margin(self) -> float:
        return WINDOW_MARGIN * max(self.d.scr_w, self.d.scr_h)

    async def _inside(self, win: Window, x: int, y: int) -> bool:
        """The point lies in the window: its box (+ margin), or - above that box -
        on its own title bar, the box the model drew having left the bar out (the ×
        of 出荷票 プレビュー refused twice as outside_window, report 2026-12-06 3.A).
        Then the window's real frame is found on a native capture (formscan.
        find_window, its top searched just above the point) and replaces the box."""
        if win.contains(x, y, self._margin()):
            return True
        d = self.d
        if not win.box or not d.scr_w:
            return False
        x0, y0, x1, y1 = (int(v) for v in win.box)
        m = self._margin()
        if not (x0 - m <= x <= x1 + m and y0 - TITLE_REACH * d.scr_h <= y < y0):
            return False
        # as wide as scan_form's second try: the model's box can be 50+ px in
        pad = max(SCAN_MARGIN_WIDE, round(SCAN_WIDE_SHARE * max(x1 - x0, y1 - y0)))
        rx0, ry0 = max(0, x0 - pad), max(0, y - SCAN_MARGIN_MODEL)
        rx1, ry1 = min(d.scr_w, x1 + pad), min(d.scr_h, y1 + pad)
        data = await d.capture_native(rx0, ry0, rx1 - rx0, ry1 - ry0)
        if data is None:
            return False
        try:
            gray = formscan.gray_of(data)
        except Exception:  # noqa: BLE001
            return False
        found = formscan.find_window(gray, (x0 - rx0, y0 - ry0, x1 - rx0, y1 - ry0),
                                     title_y=y - ry0, holds=(x - rx0, y - ry0))
        if not found:
            log(f"điểm ({x},{y}) trên khung model {list(win.box)}: không thấy mép cửa sổ ở đó")
            return False
        fx0, fy0, fx1, fy1 = found["frame"]
        cy0 = fy0 + round(TITLE_H * d.scr_h)     # the title bar: the frame's top rows
        if not (fx0 <= x - rx0 < fx1 and fy0 <= y - ry0 < cy0):
            log(f"điểm ({x},{y}) không nằm trên thanh tiêu đề của khung "
                f"{[rx0 + fx0, ry0 + fy0, rx0 + fx1, ry0 + fy1]}")
            return False
        # That bar must be drawn ACTIVE: the title bar of a window behind, just above
        # the one in front, is greyed.
        band = gray[fy0 + 1:cy0, fx0 + 2:min(fx1 - 2, fx0 + 2 + TITLE_PART)]
        contrast = bar_contrast(formscan.encode_png(band)) if band.size else None
        if contrast is None or contrast < ACTIVE_CONTRAST:
            log(f"điểm ({x},{y}) trên một thanh tiêu đề KHÔNG hoạt động (tương phản {contrast})")
            return False
        win.box = (rx0 + fx0, ry0 + fy0, rx0 + fx1, ry0 + fy1)
        log(f"điểm ({x},{y}) nằm trên thanh tiêu đề của cửa sổ (khung model thiếu phần trên) "
            f"-> khung theo mép thật {list(win.box)}")
        return True

    # --- locating and reading -------------------------------------------------------

    def _box(self, sx: int, sy: int, left: int, up: int, right: int, down: int) -> tuple:
        return around(sx, sy, left, up, right, down, self.d.scr_w, self.d.scr_h)

    async def _read_label(self, sx: int, sy: int) -> str | None:
        """Text around a point, wide to the left and above where labels sit."""
        return await self.d.read_region(self._box(sx, sy, 720, 60, 240, 40), LABEL_PROMPT, "label")

    async def _label_at(self, op: Operation, sx: int, sy: int) -> tuple:
        """(whether the label of the element at (sx, sy) is op.label, text read).
        click / check: the text around the point (a button's own text may sit under
        its icon). type / select: a field's label is read in the band of the point's
        OWN ROW, to its left: forms put rows ~22 px apart and a taller band showed
        the label of the next row - '得意先' passed at a point on the '受注日' row
        (2026-12-04, run 3). Nothing at all to the left on that row (a label above
        its field, web forms): the band just above."""
        label = op.label
        if op.skill not in ("type", "select"):
            text = await self._read_label(sx, sy)
            return loosely_contains(label, text), text
        half = max(REGION_ROW_MIN, round(ROW_HALF * (self.d.scr_h or 1080)))
        left_edge = await self._field_left(sx, sy)
        if left_edge is not None:
            # Only what lies just left of THIS field: a wider band holds the labels of
            # the other fields on the row ('得意先' typed into '得意先備考2', 2026-12-05).
            box = self._left_of(left_edge, sy)
        else:
            box = self._box(sx, sy, 720, half, 40, half)
        text = await self.d.read_region(box, LABEL_PROMPT, "label")
        if label_is(label, text):
            return True, text
        if _blank(text):
            above = await self.d.read_region(self._box(sx, sy - 2 * half - 2, 600, half, 240, half),
                                             LABEL_PROMPT, "label")
            if label_is(label, above):
                return True, above
        return False, text

    async def _field_box_at(self, sx: int, sy: int, reach: tuple, extra_shot: bool = False,
                            one_line: bool = True) -> tuple | None:
        """The bordered field around (sx, sy) in SCREEN pixels, or None. A focused
        field's blinking caret (a full-height bar) can be taken for its left border,
        making the box narrower (2026-12-05: 'TEST-B|' read as the empty strip right
        of the caret): the box is looked for on every screenshot at hand - and one
        more ~0.55 s later when asked - and the widest is kept (a caret only ever
        narrows it; it blinks ~0.5 s on, ~0.5 s off)."""
        d = self.d
        if not (d.img_w and d.scr_w):
            return None
        k = d.img_w / d.scr_w
        frames = [f for f in (self._field_frame, self._seen.frame if self._seen else None,
                              d.raw_frame) if f]
        if extra_shot:
            await asyncio.sleep(CARET_GAP)
            frames.append(await d.screenshot())
        best = None
        for frame in dict.fromkeys(frames):        # each distinct screenshot once
            found = field_box(frame, round(sx * k), round(sy * k),
                              tuple(round(v * k) for v in reach))
            if not found:
                continue
            x0, y0, x1, y1 = (v / k for v in found)
            if one_line and (y1 - y0 > FIELD_MAX_H * (d.scr_h or 1080)
                             or x1 - x0 < FIELD_MIN_W * d.scr_w):
                continue
            if best is None or x1 - x0 > best[2] - best[0]:
                best = (x0, y0, x1, y1)
        return best

    async def _field_left(self, sx: int, sy: int) -> int | None:
        """The left edge (screen x) of the bordered field around (sx, sy), or None."""
        box = await self._field_box_at(sx, sy, (900, 30, 900, 30))
        return round(box[0]) if box else None

    async def _typeable(self, sx: int, sy: int) -> None:
        """Before typing: the spot must look like a place where text goes. The model
        names what is under a red cross on a crop around it."""
        x, y, w, h = self._box(sx, sy, 300, 120, 300, 120)
        image, _native = await self.d.capture_region(x, y, w, h)
        kind = None
        if image is not None:
            iw, ih = image_size(image) or (w, h)
            marked = mark_point(image, (sx - x) * iw / w, (sy - y) * ih / h)
            if marked is not None:
                self.d.save_debug("kind", marked)
                answer = (await self.d.ask([marked], KIND_PROMPT) or "").strip().lower()
                kind = re.sub(r"[^a-z_]", "", answer.split()[0]) if answer.split() else None
        self._kind = kind
        log(f"loại phần tử ở điểm định bấm: {kind or '?'}")
        if not kind or kind in NOT_TYPEABLE:
            raise ActionStop("not_found", "not_an_input",
                             f"the spot found looks like '{kind or '?'}', not a text input")

    async def _read_field(self, op: Operation, sx: int, sy: int,
                          expect: str | None = None) -> str | None:
        """The text inside the field at (sx, sy), read inside the field's own box: its
        border lines found on the latest screenshot. A large editing area without
        borders (Windows 11 Notepad) is read from the point to the right and down;
        anything else falls back to a strip around the point.
        `expect` = the value just entered. A reading close to it but not equal (small
        kanji misread) is asked about once more on the same picture: "is it exactly
        «value»?". Yes -> the value, read_back_source "confirmed". A reading far from
        it (empty, another text) is reported as read: the model is never asked to
        agree with a value it did not nearly read itself."""
        d = self.d
        box = None
        # The border on several screenshots, the widest kept: a focused field's caret
        # was taken for its left border ('TEST-B|' read as empty, 2026-12-05).
        found = await self._field_box_at(sx, sy, (600, 200, 900, 400), extra_shot=True,
                                         one_line=False)
        if found:
            x0, y0, x1, y1 = (round(v) for v in found)
            box = (x0 + 1, y0 + 1, max(1, x1 - x0 - 2), max(1, min(700, y1 - y0 - 2)))
        win = self._seen.window if self._seen else None
        confirmable = True
        if box:
            image, prompt = await d.region_image(box, "field"), FIELD_TEXT_PROMPT
        elif self._kind in ("document_area", "other") and win is not None and win.box:
            # A borderless editing area: its text starts at the window's top left,
            # wherever in the area the click went.
            x0, y0, x1, y1 = win.box
            image = await d.region_image((x0, y0, max(1, min(1600, x1 - x0)),
                                          max(1, min(800, y1 - y0))), "field")
            prompt, confirmable = DOC_TEXT_PROMPT, False
        else:
            image = await d.region_image(self._box(sx, sy, 450, 22, 450, 22), "field")
            prompt = field_prompt(op.description)
        if image is None:
            return None
        text = await d.ask([image], prompt)
        if text is None:
            return None
        text = text.strip()
        text = "" if text.lower() == EMPTY_MARK or not text else text[:READ_MAX]
        if expect and text.endswith(("|", "│")) and not expect.endswith(("|", "│")):
            text = text[:-1].rstrip()             # the caret, read as a character
        if self._out is not None:
            self._out.read_back_source = "vision"
        if expect and same_text(text, expect):
            return expect          # read the same, full / half width aside ('／' '/')
        if (expect and text and confirmable and not same_text(text, expect)
                and SequenceMatcher(None, unicodedata.normalize("NFKC", text),
                                    unicodedata.normalize("NFKC", expect)).ratio() >= CONFIRM_FROM):
            if first_word(await d.ask([image], confirm_prompt(expect))) == "CO":
                log("đọc lại: chữ đọc được gần đúng, model xác nhận ô chứa đúng giá trị")
                if self._out is not None:
                    self._out.read_back_source = "confirmed"
                return expect
        return text

    async def _dialog(self, win: Window) -> dict:
        """A new window in front: its title, message and buttons, read inside its box."""
        x0, y0, x1, y1 = win.box
        text = await self.d.read_region((x0, y0, max(1, x1 - x0), max(1, y1 - y0)),
                                        DIALOG_BODY_PROMPT, "dialog")
        return parse_dialog(text, win.title)

    async def _locate(self, op: Operation, out: Outcome) -> tuple:
        """(x, y, verified) in screen pixels. Raises ActionStop not_found.
        The description (English when the server wrote it) is what the pointing model
        looks for; the label (the software's own text, any language) is what the spot
        must then read back."""
        label, hint = op.label, op.hint()
        if hint and label:
            if (await self._label_at(op, *hint))[0]:
                log(f"hint {hint} khớp nhãn -> không cần định vị lại")
                out.point = {"x": hint[0], "y": hint[1]}
                return hint[0], hint[1], True
        point = await self.d.ground(op.description, keywords=[label] if label else None,
                                    window=op.window or None)
        if not point:
            raise ActionStop("not_found", "not_found", f"'{op.description}' not found")
        seen = self._seen
        if seen is not None and seen.window.box:
            inside = await self._inside(seen.window, *point)
            if self._switch_to and inside:
                # target.window is not in front: its element cannot lie inside the
                # window that is (it would be hidden under it).
                raise ActionStop("not_found", "outside_window",
                                 f"the spot found ({point[0]},{point[1]}) lies in the window in "
                                 f"front '{seen.window.title[:40]}', not in target.window "
                                 f"'{self._switch_to[:40]}'")
            if not self._switch_to and not inside:
                raise ActionStop("not_found", "outside_window",
                                 f"the spot found ({point[0]},{point[1]}) is outside the window "
                                 f"'{seen.window.title[:60]}' (box {list(seen.window.box)})")
        verified = False
        if label:
            ok, seen_text = await self._label_at(op, *point)
            if not ok:
                shown = " / ".join(line.strip() for line in (seen_text or "").splitlines()[:2])
                raise ActionStop("not_found", "label_mismatch",
                                 f"the spot found reads '{shown[:80] or '?'}', not the label "
                                 f"'{label}'")
            verified = True
        out.point = {"x": point[0], "y": point[1]}
        return point[0], point[1], verified

    async def _settle(self) -> bytes:
        """Screenshots until two in a row look the same (or SETTLE_SHOTS). The first
        one at once (0.6.9, 2026-12-12: -0.4 s a type / key / click): a screenshot itself
        takes ~0.6 s, and two in a row the same still ends the wait."""
        prev = None
        for i in range(SETTLE_SHOTS):
            if i:
                await asyncio.sleep(SETTLE_DELAY)
            frame = await self.d.screenshot()
            if prev is not None and same_screen(prev, frame):
                return frame
            prev = frame
        return prev

    # --- scan_form maps (2026-12-05) -------------------------------------------------

    def _locate_map(self, frame: bytes | None, strict: bool = False,
                    fmap: FormMap | None = None) -> tuple | None:
        """Screen (x, y) of the map's client area on a screenshot: its scanned picture
        found there (template match at the screenshot's scale, ±1.5 px), or None."""
        d = self.d
        own = fmap is None or fmap is self._fmap
        fmap = fmap or self._fmap
        if fmap is None or not frame or not (d.img_w and d.scr_w):
            return None
        k = d.img_w / d.scr_w
        try:
            gray = formscan.gray_of(frame)
        except formscan.ScanError:
            return None
        near = (self._comp_origin if own else None) or fmap.origin
        found = formscan.locate(gray, fmap.thumb(k), (near[0] * k, near[1] * k))
        if found is None or (strict and found[2] < STRICT_LOCATE):
            return None
        return round(found[0] / k), round(found[1] / k)

    def _window_map(self, op: Operation) -> FormMap | None:
        """For an operation without target.component on target.window (`key` F10 in
        受発注同時入力, run 9 of 2026-12-07): the session's latest map, when it is a map
        of that window - its window is then known by its picture as for a component
        (_window_by_map), not by the model's whole-screen reading."""
        if self._fmap is not None or not op.window or not op.session_id or (
                op.skill not in BRING_FORWARD and op.skill != "open_window"):
            return None
        fmap = self.maps.latest(op.session_id)
        if fmap is None or fmap.bar is None:
            return None
        if fmap.entry == op.window or window_allowed(fmap.title, [op.window], loose=False):
            return fmap
        return None

    async def _window_by_map(self, frame: bytes, fmap: FormMap | None = None) -> Window | None:
        """The window in front known from a scan_form map, without the model: the
        scanned picture is on the screenshot (strictly), the title bar above it is
        the one scanned (edges, native) and drawn ACTIVE (title text contrast). Else
        None - the model looks (something may cover it, a dialog may be up)."""
        d = self.d
        own = fmap is None or fmap is self._fmap
        fmap = fmap or self._fmap
        if fmap.bar is None or fmap.entry not in self._allowed:
            return None
        origin = self._locate_map(frame, strict=True, fmap=fmap)
        if origin is None:
            return None
        bh, bw = fmap.bar.shape
        bx, by = origin[0] + fmap.bar_at[0], origin[1] + fmap.bar_at[1]
        pad = 3
        if bx - pad < 0 or by - pad < 0 or bx + bw + pad > d.scr_w or by + bh + pad > d.scr_h:
            return None
        win = Window(fmap.title, box=fmap.moved_to(origin), entry=fmap.entry,
                     source="template", active=True,
                     bar_point=(bx + bw // 3, by + bh // 2))
        strip = self._bar_strip(frame, bx, by, bw, bh)
        known = self._bars_ok.get(fmap.map_id)
        if strip is not None and known is not None and known[0] == origin \
                and same_strip(known[1], strip):
            # 0.7.0 (2026-12-16): the bar on this screenshot is pixel for pixel the one
            # checked natively last time (same place, drawn active): no new capture.
            # A greyed title (another window active) differs by ~100 grey levels on the
            # text even on the 1280x720 screenshot (measured: darkest 0 vs 137).
            if own:
                self._comp_origin = self._comp_origin or origin
            win.bar_shot = known[2]
            log("cửa sổ ở trước: nhận ra bằng ảnh đã quét, thanh tiêu đề y như lần kiểm tra "
                "trước -> không chụp lại" + ("" if own else f" (bản đồ {fmap.map_id})"))
            return win
        self._bars_ok.pop(fmap.map_id, None)
        image, native = await d.capture_region(bx - pad, by - pad, bw + 2 * pad, bh + 2 * pad)
        if image is None or not native:
            return None
        bar = formscan.gray_of(image)
        if bar.shape != (bh + 2 * pad, bw + 2 * pad):
            return None
        same, dx, dy, _ = formscan.verify_patch(fmap.bar, bar, search=pad)
        if not same:
            return None
        # the title text sits at the left: measured there (on the whole bar it is
        # too few pixels for bar_contrast's percentile)
        contrast = bar_contrast(formscan.encode_png(bar[pad + dy:pad + dy + bh,
                                                        pad + dx:pad + dx + min(bw, TITLE_PART)]))
        if contrast is None or contrast < ACTIVE_CONTRAST:
            return None
        win.bar_shot = ((bx - pad, by - pad, bw + 2 * pad, bh + 2 * pad), image)
        if strip is not None:
            if len(self._bars_ok) >= 64:          # maps of old sessions
                self._bars_ok.clear()
            self._bars_ok[fmap.map_id] = (origin, strip, win.bar_shot)
        if own:
            self._comp_origin = self._comp_origin or origin
        log("cửa sổ ở trước: nhận ra bằng ảnh đã quét (scan_form) + thanh tiêu đề, không gọi model"
            + ("" if own else f" (bản đồ {fmap.map_id} của thao tác trước)"))
        return win

    def _bar_strip(self, frame: bytes, bx: int, by: int, bw: int, bh: int):
        """The title bar (screen box) as it is on a screenshot, grey, or None."""
        d = self.d
        if not frame or not (d.img_w and d.scr_w):
            return None
        k = d.img_w / d.scr_w
        try:
            gray = formscan.gray_of(frame)
        except formscan.ScanError:
            return None
        x0, y0 = round(bx * k), round(by * k)
        x1, y1 = round((bx + bw) * k), round((by + bh) * k)
        if x0 < 0 or y0 < 0 or x1 > gray.shape[1] or y1 > gray.shape[0] or x1 - x0 < 8 or y1 - y0 < 4:
            return None
        return gray[y0:y1, x0:x1].copy()

    async def _target_point(self, op: Operation, out: Outcome, typing: bool = False) -> tuple:
        """(x, y, verified): the box of target.component, else located as before."""
        if self._comp is not None:
            return await self._component_point(op, out)
        if typing:
            return await self._input_point(op, out)
        return await self._locate(op, out)

    async def _component_point(self, op: Operation, out: Outcome) -> tuple:
        """The middle of target.component's box, once it is checked to look as when
        it was scanned: the map's picture is found on the latest screenshot, then the
        box with COMPONENT_MARGIN px around it is captured at native resolution and
        compared by its edges (borders, the label next to it; the insides of value
        boxes left out). Not so -> not_found / map_stale, nothing pressed."""
        d, fmap, comp = self.d, self._fmap, self._comp
        frame = d.raw_frame
        origin = self._locate_map(frame)
        if origin is None:
            raise ActionStop("not_found", "map_stale",
                             f"the window of map '{fmap.map_id}' is not on the screen as scanned "
                             "(moved away, covered or changed)")
        cw, ch = fmap.size
        x, y, w, h = comp.box
        m, s = COMPONENT_MARGIN, formscan.VERIFY_SEARCH
        ax0, ay0 = max(0, x - m), max(0, y - m)
        ax1, ay1 = min(cw, x + w + m), min(ch, y + h + m)
        rx, ry = origin[0] + ax0 - s, origin[1] + ay0 - s
        rw, rh = ax1 - ax0 + 2 * s, ay1 - ay0 + 2 * s
        if rx < 0 or ry < 0 or rx + rw > d.scr_w or ry + rh > d.scr_h:
            raise ActionStop("not_found", "map_stale", f"box {comp.id} is off the screen now")
        image, native = await d.capture_region(rx, ry, rw, rh)
        new = formscan.gray_of(image) if image is not None and native else None
        if new is None or new.shape != (rh, rw):
            raise ActionStop("not_found", "map_stale", f"box {comp.id} could not be captured")
        import cv2
        old = cv2.cvtColor(fmap.client[ay0:ay1, ax0:ax1], cv2.COLOR_BGR2GRAY)
        ok, dx, dy, score = formscan.verify_patch(old, new, fmap.ignore_mask((ax0, ay0, ax1, ay1)))
        if not ok:
            raise ActionStop("not_found", "map_stale",
                             f"box {comp.id} no longer looks as scanned (match {score:.2f})")
        self._comp_origin = (origin[0] + dx, origin[1] + dy)
        self._comp_before = frame
        self._comp_patch = (new, rx + dx + s, ry + dy + s)   # picture, its screen x / y
        px, py = self._press_offset(op, comp)
        sx = self._comp_origin[0] + x + px
        sy = self._comp_origin[1] + y + py
        seen = self._seen
        if seen is not None and seen.window.box:
            inside = await self._inside(seen.window, sx, sy)
            if self._switch_to and inside:
                raise ActionStop("not_found", "outside_window",
                                 f"box {comp.id} ({sx},{sy}) lies in the window in front "
                                 f"'{seen.window.title[:40]}', not in target.window "
                                 f"'{self._switch_to[:40]}'")
            if not self._switch_to and not inside:
                raise ActionStop("not_found", "outside_window",
                                 f"box {comp.id} ({sx},{sy}) is outside the window "
                                 f"'{seen.window.title[:60]}' (box {list(seen.window.box)})")
        where = "giữa khung" if (px, py) == (w // 2, h // 2) else f"điểm ({px}, {py}) trong khung"
        log(f"khung {comp.id} ({comp.shape}) còn như lúc quét (khớp {score:.2f}) -> {where}")
        out.point = {"x": sx, "y": sy}
        return sx, sy, True

    @staticmethod
    def _learns(op: Operation) -> bool:
        """The operations whose press is learnt from: those that click a box to type
        into it (their Ctrl+A tells a miss)."""
        return op.skill == "type" or (op.skill == "select"
                                      and op.options.get("select_by") == "type_text")

    def _press_offset(self, op: Operation, comp) -> tuple:
        """(dx, dy) in the box to press: its middle, or what the operations before
        on the same place taught (executor/lessons.py)."""
        x, y, w, h = comp.box
        if not self._learns(op):
            return w // 2, h // 2
        fmap = self._fmap
        key = learn.place_key(fmap.entry, comp, fmap.grids)
        row = (comp.grid or {}).get("r")
        vhash = learn.value_hash(op.value)
        fx, fy, why = self.lessons.choose(key, comp.box, row, vhash, op.options.get("prev_ok"))
        if why:
            log(f"học từ lệnh trước: {why} -> bấm ({fx:.2f}, {fy:.2f}) của khung {comp.id}")
        self._lesson = (key, tuple(comp.box), fx, fy, row, vhash)
        return learn.offset(comp.box, fx, fy)

    def _learn(self, out: Outcome) -> None:
        """What the operation's press taught: it went through, or Ctrl+A spread (the
        press missed). Any other end (the box moved, a timeout...) teaches nothing."""
        if self._lesson is None:
            return
        key, box, fx, fy, row, vhash = self._lesson
        self._lesson = None
        code = (out.error or {}).get("code")
        note = self.lessons.outcome(key, box, fx, fy, row, vhash, ok=out.status == "ok",
                                    missed=code == "select_all_spread")
        if note:
            log(f"học: {note}")

    def _tick_from_patch(self) -> bool | None:
        """A check box / radio of the map is set: dark pixels inside it."""
        comp = self._comp
        patch = getattr(self, "_comp_patch", None)
        if comp is None or patch is None or comp.shape not in ("small_square", "radio"):
            return None
        new, px, py = patch
        x, y, w, h = comp.box
        ox, oy = self._comp_origin
        a0, b0 = ox + x - px + 2, oy + y - py + 2
        inner = new[b0:b0 + h - 4, a0:a0 + w - 4]
        if inner.size == 0:
            return None
        return float((inner < 110).mean()) >= TICK_INK

    async def _component_shots(self, op: Operation, out: Outcome, acted: bool) -> None:
        """After an action on target.component: the box's picture (field_shot) and
        the also_shoot boxes', native, SHOT_PAD px around; whether anything else in
        the window changed (form_changed / changed_box). read_back stays null -
        AgentOffice reads the picture."""
        d, fmap, comp = self.d, self._fmap, self._comp
        origin = self._comp_origin
        again = self._locate_map(d.raw_frame)
        if again and abs(again[0] - origin[0]) + abs(again[1] - origin[1]) > 3:
            origin = again                       # the window moved (±1.5 px from here)
        also = []
        for ident in (op.options.get("also_shoot") or [])[:ALSO_SHOOT_MAX]:
            c = fmap.comp(ident)
            if c is None:
                out.also_missing.append(ident)
            elif c is not comp and c not in also:
                also.append(c)
        await self._pointer_off(origin, [comp] + also)
        pictures = await self._box_pictures(origin, [comp] + also)
        if comp.id not in pictures:
            pictures.update(await self._box_pictures(origin, [comp]))   # once more
        if acted and op.skill in ("type", "select") and comp.id in pictures:
            # The second picture (caret) is taken by _caret_picture at the end of _run:
            # the window check after the action fills the CARET_WAIT (0.6.9).
            self._caret = (origin, comp, time.monotonic())
        out.field_png = pictures.get(comp.id)
        out.also_pngs = {str(c.id): pictures[c.id] for c in also if c.id in pictures}
        out.read_back = None
        if acted:
            out.form_changed, out.changed_box = self._changes(origin, [comp] + also)

    async def _caret_picture(self, out: Outcome) -> None:
        """The field just typed into pictured once more, CARET_WAIT s after the first
        picture at least; field_shot = the one without the blinking caret. Only
        screenshots / region captures lie between the two: no input."""
        pending, self._caret = self._caret, None
        if pending is None or not out.field_png:
            return
        origin, comp, first = pending
        rest = CARET_WAIT - (time.monotonic() - first)
        if rest > 0:
            await asyncio.sleep(rest)
        again = await self._box_pictures(origin, [comp])
        if comp.id in again:
            out.field_png = caret_free(out.field_png, again[comp.id])

    def _park_point(self, origin: tuple, boxes: list) -> tuple | None:
        """A screen point near `boxes` (client-area boxes of the map at `origin`) on
        the map's blank background - inside the client area, PARK_CLEAR px from every
        box and table - or None when there is none close by."""
        fmap, d = self._fmap, self.d
        cw, ch = fmap.size
        taken = [c.box for c in fmap.components] + [g["box"] for g in fmap.grids
                                                     if isinstance(g, dict) and g.get("box")]
        x0 = min(b.box[0] for b in boxes)
        y0 = min(b.box[1] for b in boxes)
        x1 = max(b.box[0] + b.box[2] for b in boxes)
        y1 = max(b.box[1] + b.box[3] for b in boxes)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        m = PARK_CLEAR
        for step in PARK_STEPS:
            for px, py in ((cx, y1 + step), (x1 + step, cy), (cx, y0 - step), (x0 - step, cy)):
                if not (m <= px < cw - m and m <= py < ch - m):
                    continue
                if any(bx - m <= px < bx + bw + m and by - m <= py < by + bh + m
                       for bx, by, bw, bh in taken):
                    continue
                sx, sy = origin[0] + px, origin[1] + py
                if 0 <= sx < d.scr_w and 0 <= sy < d.scr_h:
                    return sx, sy
        return None

    async def _pointer_off(self, origin: tuple, boxes: list) -> bool:
        """The mouse, where this machine last sent it, moved off `boxes` before their
        pictures are taken (field_shot, AgentOffice reads them): no click. False when
        it is not on them, or no blank point is near."""
        d = self.d
        if d.pointer is None:
            return False
        px, py = d.pointer
        on = any(origin[0] + b.box[0] - SHOT_PAD <= px <= origin[0] + b.box[0] + b.box[2] + SHOT_PAD
                 and origin[1] + b.box[1] - SHOT_PAD <= py <= origin[1] + b.box[1] + b.box[3] + SHOT_PAD
                 for b in boxes)
        if not on:
            return False
        point = self._park_point(origin, boxes)
        if point is None:
            log("chuột đang trên khung, không có chỗ trống gần đó -> để nguyên")
            return False
        await d.park(*point)
        log(f"dời chuột khỏi khung sang chỗ trống {point} (không bấm)")
        return True

    def _part_sides(self, comp) -> tuple:
        """(left, right) px added beside a box in its picture: SHOT_PAD for a box with
        borders. A part of a split table cell (寸法 '150 X 75 X 6.5 X 4405') has no
        border towards the next part, and the cut is the middle of the separator X:
        drawn 4 px IN on a side with a neighbour part, or the picture holds the next
        part's digits / half an X (AgentOffice run 1: '.5 X  4405'; live 0.5.1: '< 4405');
        0 on the cell's own border side."""
        g = comp.grid or {}
        if not g:
            return SHOT_PAD, SHOT_PAD
        key = (g.get("id"), g.get("r"), g.get("c"), g.get("sub"))
        parts = {(k.grid or {}).get("part", 0) for k in (self._fmap.components if self._fmap else [])
                 if k.grid and (k.grid["id"], k.grid["r"], k.grid["c"], k.grid["sub"]) == key}
        p = g.get("part", 0)
        if p == 0 and not any(q > 0 for q in parts):
            return SHOT_PAD, SHOT_PAD                       # a whole cell
        return (-SHOT_PAD if p > 0 else 0), (-SHOT_PAD if p + 1 in parts else 0)

    async def _box_pictures(self, origin: tuple, comps: list) -> dict:
        """id -> PNG of each box at native resolution (with SHOT_PAD px around, see
        _part_sides for the parts of a split cell); boxes close together come from
        one capture."""
        from PIL import Image
        d = self.d
        rects = {}
        for c in comps:
            x, y, w, h = c.box
            left, right = self._part_sides(c)
            rects[c.id] = (max(0, origin[0] + x - left), max(0, origin[1] + y - SHOT_PAD),
                           min(d.scr_w, origin[0] + x + w + right),
                           min(d.scr_h, origin[1] + y + h + SHOT_PAD))

        def union(ids):
            return (min(rects[i][0] for i in ids), min(rects[i][1] for i in ids),
                    max(rects[i][2] for i in ids), max(rects[i][3] for i in ids))
        ids = list(rects)
        ux0, uy0, ux1, uy1 = union(ids)
        groups = [ids] if (ux1 - ux0) * (uy1 - uy0) <= SHOT_UNION_PX else [[i] for i in ids]
        out = {}
        for group in groups:
            gx0, gy0, gx1, gy1 = union(group)
            w, h = max(16, gx1 - gx0), max(16, gy1 - gy0)
            image, native = await d.capture_region(gx0, gy0, w, h)
            if image is None or not native:
                continue
            try:
                whole = Image.open(BytesIO(image)).convert("RGB")
            except Exception:  # noqa: BLE001
                continue
            if whole.size != (w, h):
                whole = whole.resize((w, h))
            for i in group:
                x0, y0, x1, y1 = rects[i]
                buf = BytesIO()
                whole.crop((x0 - gx0, y0 - gy0, x1 - gx0, y1 - gy0)).save(buf, format="PNG")
                out[i] = buf.getvalue()
        return out

    def _changes(self, origin: tuple, skip: list) -> tuple:
        """(form_changed, changed_box) between the screenshot before the first input
        and the last one, inside the client area: the boxes acted on / pictured left
        out, and the borders of every value box (a focus border moving after Tab)."""
        d, fmap = self.d, self._fmap
        before, after = self._comp_before, d.raw_frame
        if not before or not after or not (d.img_w and d.scr_w):
            return None, None
        try:
            a, b = formscan.gray_of(before), formscan.gray_of(after)
        except formscan.ScanError:
            return None, None
        k = d.img_w / d.scr_w
        cw, ch = fmap.size

        def scaled(c, pad=0):
            x, y, w, h = c.box
            return (round((origin[0] + x - pad) * k), round((origin[1] + y - pad) * k),
                    round((origin[0] + x + w + pad) * k), round((origin[1] + y + h + pad) * k))
        area = (max(0, round(origin[0] * k)), max(0, round(origin[1] * k)),
                min(a.shape[1], round((origin[0] + cw) * k)), min(a.shape[0], round((origin[1] + ch) * k)))
        found = formscan.form_changes(a, b, area, [scaled(c, 4) for c in skip],
                                      [scaled(c) for c in fmap.components
                                       if c.shape in formscan.VALUE_SHAPES])
        if found is None:
            return False, None
        x0, y0, x1, y1 = found
        return True, [round(x0 / k) - origin[0], round(y0 / k) - origin[1],
                      round((x1 - x0) / k), round((y1 - y0) / k)]

    async def _scan_form(self, op: Operation, out: Outcome) -> None:
        """scan_form: every box of target.window, from its picture at native
        resolution (formscan.detect - no model, no text). Nothing is touched.
          1. the window in front must be target.window (else wrong_window);
          2. its frame: the earlier map's picture (options.map_id) found on the
             screenshot, else the model's box - captured with a margin in bands, the
             frame's lines found there (formscan.find_window), the client area below
             its title bar cut out;
          3. the boxes; the same form as options.map_id's (fingerprint, or 98 % of the
             boxes within 4 px) keeps that map_id, its fingerprint and the ids. That
             map's scan is also the `prior` of formscan.detect: a table header whose
             pixels did not change keeps its box, its columns keep their parts.
        Anything that cannot be scanned -> failed / scan_failed (AgentOffice then works
        that window the old way)."""
        d = self.d
        started = time.monotonic()
        prev = self.maps.get(op.session_id, op.options.get("map_id"))
        self._fmap = prev
        frame = await d.screenshot()
        out.frame_after = frame
        if op.capture == "before_after":
            out.frame_before = frame
        win = await self._window(frame)
        self._accept(win, frame, "")
        if not self._is_target(win, op.window):
            raise ActionStop("wrong_window", "target_window",
                             f"the window in front is '{(out.window or '?')[:60]}', not "
                             f"target.window '{op.window[:60]}'")
        if not win.box:
            raise ActionStop("failed", "scan_failed", "the window's box is not known")
        by_map = prev is not None and win.source == "template" and self._comp_origin is not None
        x0, y0, x1, y1 = (int(v) for v in win.box)
        wide = max(SCAN_MARGIN_WIDE, round(SCAN_WIDE_SHARE * max(x1 - x0, y1 - y0)))
        margins = [SCAN_MARGIN_MAP if by_map else SCAN_MARGIN_MODEL, wide]
        try:
            import cv2
            for margin in margins:
                rx0, ry0 = max(0, x0 - margin), max(0, y0 - margin)
                rx1, ry1 = min(d.scr_w, x1 + margin), min(d.scr_h, y1 + margin)
                data = await d.capture_native(rx0, ry0, rx1 - rx0, ry1 - ry0)
                if data is None:
                    raise ActionStop("failed", "scan_failed",
                                     "the window could not be captured at native resolution")
                img = formscan.decode(data)
                gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                title_y = win.bar_point[1] - ry0 if win.bar_point else None
                rough = (x0 - rx0, y0 - ry0, x1 - rx0, y1 - ry0)
                found = formscan.find_window(gray, rough, title_y)
                if found or (rx0, ry0, rx1, ry1) == (0, 0, d.scr_w, d.scr_h):
                    break
                log(f"scan_form: mép cửa sổ không nằm trọn trong lề {margin} px -> chụp lại "
                    f"rộng hơn")
            if found:
                cx0, cy0, cx1, cy1 = found["client"]
                fx0, fy0, fx1, fy1 = found["frame"]
                source = "pixels"
            else:
                log("scan_form: không thấy rõ mép cửa sổ -> dùng khung của model")
                cx0, cy0 = max(0, rough[0]), max(0, rough[1])
                cx1, cy1 = min(img.shape[1], rough[2]), min(img.shape[0], rough[3])
                fx0, fy0, fx1, fy1 = cx0, cy0, cx1, cy1
                source = "model"
            client = img[cy0:cy1, cx0:cx1].copy()
            bar = gray[fy0 + 1:cy0, fx0 + 2:fx1 - 2].copy() if cy0 - fy0 >= 10 else None
            prior = None
            if prev is not None and prev.client.shape == client.shape:
                prior = formscan.Prior(cv2.cvtColor(prev.client, cv2.COLOR_BGR2GRAY),
                                       prev.grids, prev.components)
            scan = formscan.detect(client, prior)
            for note in scan.notes:
                log(f"scan_form: {note}")
            await self._confirm_toggles(client, scan.components)
        except formscan.ScanError as e:
            raise ActionStop("failed", "scan_failed", str(e)) from None
        origin = (rx0 + cx0, ry0 + cy0)
        frame_box = (rx0 + fx0, ry0 + fy0, rx0 + fx1, ry0 + fy1)
        map_id, fingerprint = new_map_id(), scan.fingerprint
        if prev is not None and (scan.fingerprint == prev.fingerprint
                                 or formscan.layout_same(prev.components, scan.components)):
            formscan.keep_ids(prev.components, scan.components)
            map_id, fingerprint = prev.map_id, prev.fingerprint
            log("scan_form: cùng form với bản đồ trước -> giữ map_id, số khung")
        roles = self._roles(fingerprint, client, scan.components)
        entry = win.match(self._allowed)[0]
        fmap = FormMap(map_id, op.session_id, entry, win.title, fingerprint, scan.components,
                       scan.grids, client, origin, frame_box, source,
                       bar=bar if source == "pixels" else None,
                       bar_at=(fx0 + 2 - cx0, fy0 + 1 - cy0))
        self.maps.put(fmap)
        out.form = fmap.wire()
        out.form["scanner"] = formscan.SCANNER_VERSION
        if roles is not None:
            out.form["roles"] = roles
        out.form_png = formscan.encode_png(client)
        out.confidence = 0.9 if source == "pixels" else 0.6
        d.save_debug("scan_form", formscan.debug_image(client, scan))
        log(f"scan_form: {len(scan.components)} khung, {len(scan.grids)} bảng, vùng khách "
            f"{client.shape[1]}x{client.shape[0]} ({source}), "
            f"{round((time.monotonic() - started) * 1000)} ms")

    def _roles(self, fingerprint: str, client, comps: list) -> dict | None:
        """Each box's `role` as far as the vision model has said it for this screen
        (executor/roles.py); the boxes not asked about yet are asked about in the
        background - scan_form never waits. `form.roles`: {"done", "total",
        "pending"} (pending: the background work is on)."""
        if not ROLE_KIND:
            return None
        store = roles_mod.store()
        done, missing = store.apply(fingerprint, comps)
        total = sum(1 for c in comps if c.shape not in roles_mod.SKIP_SHAPES)
        if missing:
            try:
                started = store.schedule(fingerprint, client, missing)
            except Exception as e:  # noqa: BLE001 - never fails the scan
                log(f"scan_form: không chạy được phần hỏi vai trò khung: {e}")
                started = False
            if started:
                log(f"scan_form: vai trò khung: {done}/{total} đã biết, hỏi model {len(missing)} "
                    "khung ở nền (không chờ)")
        doubt = sum(1 for c in comps if c.role and not c.role["agrees"])
        if done and (doubt or not missing):
            log(f"scan_form: vai trò khung: {done}/{total} đã biết, {doubt} khác bộ quét")
        return {"done": done, "total": total, "pending": store.busy(fingerprint),
                "skill": f"region_kind v{store.skill.get('version', 0)}"}

    async def _confirm_toggles(self, client, comps: list) -> None:
        """The check boxes / option buttons whose state the pixels left unsure
        (formscan: Component.doubt) - each cut out with the text right of it,
        enlarged, numbered, all in ONE picture - and the model asked a closed
        question about them: ticked? greyed? Its answer replaces the pixels' guess;
        no answer leaves the guess with look "unsure". Sure boxes are never asked
        (0.6.1: the model is slow and shared; pixels decide what they can)."""
        doubts = [c for c in comps if c.doubt][:TOGGLE_MAX]
        if not doubts:
            return
        import cv2
        tiles = []
        hh, ww = client.shape[:2]
        for n, c in enumerate(doubts, 1):
            x, y, w, h = c.box
            part = client[max(0, y - 4):min(hh, y + h + 4), max(0, x - 4):min(ww, x + w + 60)]
            part = cv2.resize(part, None, fx=TOGGLE_ZOOM, fy=TOGGLE_ZOOM,
                              interpolation=cv2.INTER_CUBIC)
            tile = np.full((part.shape[0] + 34, max(part.shape[1], 120), 3), 255, np.uint8)
            cv2.putText(tile, str(n), (4, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 220), 2)
            tile[34:34 + part.shape[0], :part.shape[1]] = part
            tiles.append(tile)
        width = max(t.shape[1] for t in tiles)
        sheet = np.full((sum(t.shape[0] + 12 for t in tiles), width, 3), 255, np.uint8)
        yy = 0
        for t in tiles:
            sheet[yy:yy + t.shape[0], :t.shape[1]] = t
            yy += t.shape[0] + 12
        answer = parse_toggles(await self.d.ask([formscan.encode_png(sheet)], TOGGLE_PROMPT),
                               len(doubts))
        asked = []
        for n, c in enumerate(doubts, 1):
            tick, locked = answer.get(n, (None, None))
            if "state" in c.doubt:
                if tick is None:
                    c.look.append("unsure")
                else:
                    c.look = [v for v in c.look if v not in ("checked", "unchecked")]
                    c.look.insert(0, "checked" if tick else "unchecked")
            if "disabled" in c.doubt:
                if locked is None:
                    if "unsure" not in c.look:
                        c.look.append("unsure")
                elif locked and "disabled" not in c.look:
                    c.look.append("disabled")
                elif not locked:
                    c.look = [v for v in c.look if v != "disabled"]
            asked.append(f"{c.shape} {list(c.box)}: {'/'.join(c.doubt)}")
            c.doubt = []
        log(f"scan_form: hỏi model {len(asked)} ô tick không chắc theo điểm ảnh: {'; '.join(asked)}")

    # --- the skills: each returns whether it touched the software -----------------

    async def _clear(self, op: Operation, sx: int, sy: int, emptying: bool) -> None:
        """Remove the field's old text the way options.clear_with says (2026-12-05),
        the field just clicked:
          select_all (default) - Ctrl+A, then a screenshot: when the selection went
              outside the field (the click was not in an input: Ctrl+A selected the
              whole window - Notepad 2026-12-01, Steel Office Sim 2026-12-04), the
              same spot is clicked again to drop it and NOTHING is pasted
              (failed / select_all_spread). No Esc: in a business form Esc may close
              the screen or press Cancel;
          line - Home, Shift+End, Delete: never reaches outside a one-line field;
          none - nothing removed: the value goes in at the caret.
        emptying (value ""): the selection is deleted."""
        d = self.d
        how = op.options.get("clear_with", "select_all")
        if how == "none":
            return
        if how == "line":
            await d.key("home")
            await d.hotkey("shift+end")
            await d.key("delete")
            return
        at = time.monotonic()
        before = await d.screenshot()
        if d.guard is not None and self._seen is not None:
            # This screenshot is also the guard's look right before Ctrl+A: the click
            # just made the last look stale, and the guard took one more screenshot
            # here (0.6.9, 2026-12-12: -0.57 s a type). Same checks, same moment.
            await self._look(before, "hotkey", at)
        await d.hotkey("ctrl+a")
        await asyncio.sleep(SELECT_SETTLE)
        after = await d.screenshot()
        outside = self._spread(before, after, sx, sy)
        if outside >= SPREAD_CELLS:
            log(f"Ctrl+A bôi chọn ra ngoài ô ({outside} ô lưới đổi) -> bỏ chọn, không dán")
            guard, d.guard = d.guard, None      # the same spot, approved a moment ago
            try:
                await d.click(sx, sy)
            finally:
                d.guard = guard
            raise ActionStop("failed", "select_all_spread",
                             "Ctrl+A selected outside the field; nothing pasted")
        if emptying:
            await d.key("delete")

    def _spread(self, before: bytes, after: bytes, sx: int, sy: int) -> int:
        """How many grid cells changed between two screenshots outside the field at
        (sx, sy) (its border box, else a band around the point; a large editing area:
        its window), above the taskbar (its clock may tick)."""
        cells = changed_cells(before, after)
        if cells is None:
            return SPREAD_CELLS            # unreadable: do not paste blind
        keep = self._field_keep(before, sx, sy)
        return sum(1 for cx, cy in cells if cy < TASKBAR_TOP
                   and not (keep[0] <= cx <= keep[2] and keep[1] <= cy <= keep[3]))

    def _field_keep(self, frame: bytes, sx: int, sy: int) -> tuple:
        """Where selecting the field's own text may change the screen, as 0..1
        fractions, padded by one grid cell."""
        d = self.d
        sw, sh = d.scr_w or 1, d.scr_h or 1
        if self._comp is not None and self._comp_origin:
            # the box of the map: exactly where Ctrl+A may change the screen
            x, y, w, h = self._comp.box
            ox, oy = self._comp_origin
            px, py = 1 / CHANGE_GRID[0], 1 / CHANGE_GRID[1]
            return ((ox + x) / sw - px, (oy + y) / sh - py,
                    (ox + x + w) / sw + px, (oy + y + h) / sh + py)
        win = self._seen.window if self._seen else None
        if self._kind == "document_area" and win is not None and win.box:
            x0, y0, x1, y1 = win.box
        else:
            found = None
            if d.img_w and d.scr_w:
                k = d.img_w / d.scr_w
                found = field_box(frame, round(sx * k), round(sy * k),
                                  tuple(round(v * k) for v in (600, 40, 900, 40)))
            if found:
                x0, y0, x1, y1 = (v / k for v in found)
            else:
                x, y, w, h = self._box(sx, sy, 450, 22, 450, 22)
                x0, y0, x1, y1 = x, y, x + w, y + h
        px, py = 1 / CHANGE_GRID[0], 1 / CHANGE_GRID[1]
        return (x0 / sw - px, y0 / sh - py, x1 / sw + px, y1 / sh + py)

    async def _input_point(self, op: Operation, out: Outcome) -> tuple:
        """(x, y, verified) of the input to type into: the point found for the
        description, checked (its row's label, its kind); when that check fails and
        the operation names the label, the input right of that label on its row."""
        try:
            sx, sy, verified = await self._locate(op, out)
            await self._typeable(sx, sy)
            return sx, sy, verified
        except ActionStop as stop:
            if not op.label or stop.code not in LABEL_FALLBACK:
                raise
            found = await self._field_by_label(op)
            if found is None:
                raise
            sx, sy = found
            out.point = {"x": sx, "y": sy}
            await self._typeable(sx, sy)
            return sx, sy, True

    async def _field_by_label(self, op: Operation) -> tuple | None:
        """The input right of op.label on the same row (2026-12-05: pointed at from a
        Japanese description, the model landed on the label's button, another row or
        outside the window; pointed at the LABEL it does better). The bordered boxes
        on the row of that point, nearest first, are checked: the one whose own label
        (just left of it) IS op.label."""
        d = self.d
        point = await d.ground(f"the text label '{op.label}' of an input field")
        if not point:
            return None
        seen = self._seen
        for box in self._fields_from(*point)[:FIELD_TRIES]:
            # The label must stand just left of THIS box: the label's own button (the
            # point may land on it) has none, and the next field's is another
            # (2026-12-05: the point fell inside the code field of 得意先, which was
            # skipped, and the customer NAME field right of it was typed into).
            text = await d.read_region(self._left_of(box[0], point[1]), LABEL_PROMPT, "label")
            if not label_is(op.label, text):
                continue
            found = (round(box[0] + min(40, (box[2] - box[0]) / 3)), round((box[1] + box[3]) / 2))
            if seen is not None and seen.window.box:
                inside = seen.window.contains(*found, self._margin())
                if inside == bool(self._switch_to):      # the same rule as _locate
                    return None
            log(f"tìm ô theo nhãn: ô ngay sau nhãn, cùng hàng ({found[0]},{found[1]})")
            return found
        log("tìm ô theo nhãn: không thấy ô có viền ngay sau nhãn")
        return None

    def _fields_from(self, lx: int, ly: int) -> list:
        """Bordered boxes on the row of (lx, ly), nearest the point first (the point
        for a label lands on it, in the field next to it, or one field further:
        2026-12-05), in SCREEN pixels (x0, y0, x1, y1), from the latest screenshot."""
        d = self.d
        if not (d.raw_frame and d.img_w and d.scr_w):
            return []
        k = d.img_w / d.scr_w
        px, py = round(lx * k), round(ly * k)
        reach = tuple(round(v * k) for v in (400, 30, 900, 30))
        boxes: list = []
        try:
            from PIL import Image
            grey = Image.open(BytesIO(d.raw_frame)).convert("L")
        except Exception:  # noqa: BLE001
            return []
        for step in range(-round(FIELD_BACK * k), round(FIELD_SEARCH * k), 3):
            if not 0 <= px + step < d.img_w:
                continue
            box = field_box(d.raw_frame, px + step, py, reach)
            if not box or any(abs(box[0] - b[0]) <= 2 for b in boxes):
                continue
            x0, y0, x1, y1 = (v / k for v in box)
            if (y1 - y0 > FIELD_MAX_H * (d.scr_h or 1080) or not (y0 <= ly <= y1 + 4)
                    or x1 - x0 < FIELD_MIN_W * (d.scr_w or 1920)):
                continue                           # too tall, another row, or a gap in text
            inner = sorted(grey.crop((box[0] + 2, box[1] + 2, max(box[0] + 3, box[2] - 1),
                                      max(box[1] + 3, box[3] - 1))).tobytes())
            if inner[len(inner) // 2] < FIELD_LIGHT:
                continue                           # a coloured button (a label), not an input
            boxes.append(box)
        boxes.sort(key=lambda b: 0 if b[0] <= px <= b[2] else min(abs(b[0] - px), abs(b[2] - px)))
        return [tuple(v / k for v in b) for b in boxes]

    def _left_of(self, x0: float, sy: int) -> tuple:
        """The strip just left of a field's left edge, one row high: its label."""
        half = max(REGION_ROW_MIN, round(ROW_HALF * (self.d.scr_h or 1080)))
        left = max(0, round(x0) - LABEL_LEFT)
        return left, max(0, sy - half), max(16, round(x0) + 4 - left), 2 * half

    async def _skill_type(self, op: Operation, out: Outcome) -> bool:
        d, value = self.d, op.value
        steps = Steps()          # how long each step took (report 2026-12-06: 24 s a type)
        try:
            sx, sy, verified = await self._target_point(op, out, typing=True)
            steps.mark("tìm ô")
            self._field_frame = d.raw_frame        # the field without the focus: no caret
            await d.click(sx, sy)
            steps.mark("bấm")
            await self._clear(op, sx, sy, emptying=value == "")
            steps.mark("xoá")
            if value != "":
                await d.type_text(value)
                steps.mark("dán")
            after = op.options.get("after_typing", "none")
            if after in ("tab", "enter"):
                await d.key(after)
                steps.mark("phím")
            await self._settle()
            steps.mark("chờ màn hình")
            if self._comp is not None:
                await self._component_shots(op, out, acted=True)
                steps.mark("chụp ô")
                out.confidence = 0.9
                return True
            out.read_back = await self._read_field(op, sx, sy, expect=value or None)
            steps.mark("đọc lại")
            out.confidence = _confidence(verified, out.read_back)
            return True
        finally:
            log(f"type: thời gian từng bước: {steps}")

    # --- type_many (0.7.0, 2026-12-16) -------------------------------------------------

    async def _skill_type_many(self, op: Operation, out: Outcome) -> bool:
        """Several boxes of one map typed into, in order, each the way `type` does it
        (the box checked against the scan, click, the old text removed, paste,
        after_typing, the screen settled) - the guard still looks before every input.
        After each cell, before the next one:
          1. anything changed outside the cell -> the window in front (by the map's
             title bar): a new dialog or another window -> stop (`dialog` / `window`);
          2. a table of the batch moved (it scrolled by itself) -> stop (`table_moved`):
             the next box may now show another row;
          3. a box of options.stop_if_changed changed -> stop (`watched_changed`).
        Other changes (values filled in, totals) are only reported per cell. Then
        the form is scanned again (options.rescan) and result.form is the new map."""
        d, fmap = self.d, self._fmap
        out.cells = [{"id": box.id, "status": "not_done"} for box, _ in self._batch]
        out.cells_done, out.cells_stop = 0, None
        grids = self._batch_tables()
        acted = False
        for i, (box, cell) in enumerate(self._batch):
            rec = out.cells[i]
            sub = replace(op, skill="type", value=cell["value"],
                          options={k: cell[k] for k in ("after_typing", "clear_with", "prev_ok")
                                   if k in cell},
                          target=dict(op.target, component={"map_id": fmap.map_id, "id": box.id,
                                                            "box": list(box.box)}))
            self._comp, self._comp_patch, self._comp_before = box, None, None
            steps = Steps()
            try:
                sx, sy, _ = await self._component_point(sub, out)
                steps.mark("tìm ô")
                rec["point"] = dict(out.point)
                before = self._comp_before
                self._field_frame = d.raw_frame
                rec["status"] = "started"
                acted = True
                await d.click(sx, sy)
                await self._clear(sub, sx, sy, emptying=sub.value == "")
                if sub.value != "":
                    await d.type_text(sub.value)
                after_key = sub.options.get("after_typing", "none")
                if after_key in ("tab", "enter"):
                    await d.key(after_key)
                steps.mark("nhập")
                after = await self._settle()
                steps.mark("chờ màn hình")
            except ActionStop as stop:
                rec["status"] = "failed"
                rec["error"] = error(stop.code, stop.text)
                out.cells_stop = {"at": i, "reason": "error"}
                log(f"type_many: ô {i + 1}/{len(self._batch)} (khung {box.id}) dừng: {stop.code}")
                await self._cells_end(op, out, rescan=stop.code == "map_stale")
                raise
            self._learn(Outcome())                    # the press went through
            rec["status"] = "done"
            out.cells_done = i + 1
            origin = self._comp_origin
            pictures = await self._box_pictures(origin, [box])
            first = time.monotonic()
            rec["form_changed"], rec["changed_box"] = self._changes(origin, [box])
            reason = await self._after_cell(op, out, box, before, after, origin, grids)
            if after_key == "none" and box.id in pictures:
                # the caret stays in the box: a second picture CARET_WAIT later
                rest = CARET_WAIT - (time.monotonic() - first)
                if rest > 0:
                    await asyncio.sleep(rest)
                again = await self._box_pictures(origin, [box])
                if box.id in again:
                    pictures[box.id] = caret_free(pictures[box.id], again[box.id])
            if box.id in pictures:
                out.cell_pngs[i] = pictures[box.id]
            steps.mark("chụp ô + kiểm tra")
            log(f"type_many: ô {i + 1}/{len(self._batch)} (khung {box.id}): {steps}")
            if reason:
                out.cells_stop = {"at": i + 1, "reason": reason}
                break
        await self._cells_end(op, out, rescan=None)
        return acted

    def _batch_tables(self) -> list:
        """Body boxes (client pixels x0, y0, x1, y1) of the tables the batch's cells
        are in: below their header, which does not move when the rows scroll."""
        ids = {(box.grid or {}).get("id") for box, _ in self._batch} - {None}
        out = []
        for g in self._fmap.grids if self._fmap else []:
            if not isinstance(g, dict) or g.get("id") not in ids or not g.get("box"):
                continue
            x, y, w, h = (int(v) for v in g["box"])
            head = (g.get("header") or {}).get("box")
            top = int(head[1] + head[3]) if head else y
            if y + h - top >= 20:
                out.append((g.get("id"), (x, top, x + w, y + h)))
        return out

    async def _after_cell(self, op: Operation, out: Outcome, box, before: bytes | None,
                          after: bytes, origin: tuple, grids: list) -> str | None:
        """The checks after one cell of type_many; the reason to stop, or None."""
        d = self.d
        x, y, w, h = box.box
        expected = self._fractions(origin[0] + x - 6, origin[1] + y - 6, w + 12, h + 12)
        seen = self._seen
        if before is not None and changed_outside(before, after, expected):
            win_after = await self._window(after)
            self._report(win_after, self._allowed)
            if (win_after and is_new_dialog(seen.window if seen else None, win_after,
                                            d.scr_w * d.scr_h, self._allowed)
                    and not self._was_there(before, after, win_after)):
                out.dialogs = [await self._dialog(win_after)]
                log("type_many: có hộp thoại mới sau ô này -> dừng, không nhập ô kế tiếp")
                return "dialog"
            if not self._is_target(win_after, op.window):
                log(f"type_many: cửa sổ ở trước giờ là '{(out.window or '?')[:60]}' -> dừng")
                return "window"
            self._seen = Seen(after, win_after, time.monotonic())
        else:
            if seen is not None:
                seen.frame, seen.at, seen.stale = after, time.monotonic(), False
            self._advance_look(after, expected)        # P1
        if before is not None and grids and d.img_w and d.scr_w:
            k = d.img_w / d.scr_w
            try:
                a, b = formscan.gray_of(before), formscan.gray_of(after)
            except formscan.ScanError:
                a = b = None
            for gid, (x0, y0, x1, y1) in grids if a is not None else []:
                scaled = tuple(round(v * k) for v in (origin[0] + x0, origin[1] + y0,
                                                      origin[0] + x1, origin[1] + y1))
                dy = formscan.vertical_shift(a, b, scaled, round(MOVE_MAX * k))
                if dy:
                    log(f"type_many: bảng {gid} dịch ~{round(dy / k)} px sau ô này -> dừng "
                        "(ô kế tiếp có thể đã là dòng khác)")
                    return "table_moved"
        for watched in self._watch:
            if self._box_changed(before, after, origin, watched):
                log(f"type_many: khung {watched.id} (stop_if_changed) đã đổi -> dừng")
                return "watched_changed"
        return None

    def _box_changed(self, before: bytes | None, after: bytes, origin: tuple, box) -> bool:
        """A box of the map looks different on two screenshots (its own pixels)."""
        d = self.d
        if before is None or not (d.img_w and d.scr_w):
            return False
        k = d.img_w / d.scr_w
        try:
            a, b = formscan.gray_of(before), formscan.gray_of(after)
        except formscan.ScanError:
            return False
        if a.shape != b.shape:
            return True
        x, y, w, h = box.box
        x0, y0 = round((origin[0] + x) * k), round((origin[1] + y) * k)
        x1, y1 = round((origin[0] + x + w) * k), round((origin[1] + y + h) * k)
        diff = np.abs(a[y0:y1, x0:x1].astype(np.int16) - b[y0:y1, x0:x1].astype(np.int16))
        return int((diff > STRIP_PIXEL).sum()) >= WATCH_PIXELS

    async def _cells_end(self, op: Operation, out: Outcome, rescan: bool | None) -> None:
        """type_many is over (all done or stopped): form_changed / changed_box over all
        the cells, and the form scanned again when options.rescan says so - not when a
        dialog or another window is in front."""
        boxes = [c["changed_box"] for c in out.cells if c.get("changed_box")]
        if any(c.get("form_changed") for c in out.cells):
            out.form_changed = True
            if boxes:
                x0 = min(b[0] for b in boxes)
                y0 = min(b[1] for b in boxes)
                x1 = max(b[0] + b[2] for b in boxes)
                y1 = max(b[1] + b[3] for b in boxes)
                out.changed_box = [x0, y0, x1 - x0, y1 - y0]
        elif out.cells_done:
            out.form_changed, out.changed_box = False, None
        how = op.options.get("rescan", "on_change")
        reason = (out.cells_stop or {}).get("reason")
        if how == "never" or reason in ("dialog", "window"):
            return
        if rescan is None:
            rescan = how == "always" or bool(out.form_changed) or reason in ("table_moved",
                                                                              "watched_changed")
        if not rescan:
            return
        log("type_many: quét lại form để gửi bản đồ mới")
        keep = out.frame_before
        self._comp = self._comp_origin = self._comp_patch = None
        try:
            await self._scan_form(replace(op, skill="scan_form", capture="after",
                                          options={"map_id": self._fmap.map_id}), out)
        except (ActionStop, DeviceError) as e:
            log(f"type_many: quét lại không được ({getattr(e, 'code', e)}) -> không gửi bản đồ mới")
            out.form = out.form_png = None
        finally:
            out.frame_before = keep

    async def _skill_select(self, op: Operation, out: Outcome) -> bool:
        d, value = self.d, op.value
        if op.options.get("select_by", "open_list") == "type_text":
            sx, sy, verified = await self._target_point(op, out, typing=True)
            self._field_frame = d.raw_frame
            await d.click(sx, sy)
            await self._clear(op, sx, sy, emptying=False)
            await d.type_text(value)
            await d.key("enter")
            await self._settle()
        else:
            sx, sy, verified = await self._target_point(op, out)
            await d.click(sx, sy)
            await self._settle()
            item = None
            for step in range(LIST_SCROLLS + 1):
                point = await d.ground(f"item '{value}' in the open drop-down list", [value])
                if point and value_in(value, await d.read_region(
                        self._box(point[0], point[1], 300, 18, 300, 18), LABEL_PROMPT, "item")):
                    item = point
                    break
                if step < LIST_SCROLLS:
                    await d.move(sx, sy + 60)     # the wheel scrolls what is under the cursor
                    await d.call("scroll", {"amount": -3})
                    await self._settle()
            if item is None:
                await d.key("esc")
                await self._settle()
                raise ActionStop("failed", "no_such_item", "the list has no such item")
            await d.click(*item)
            await self._settle()
        if self._comp is not None:
            await self._component_shots(op, out, acted=True)
            out.confidence = 0.9
            return True
        out.read_back = await self._read_field(op, sx, sy, expect=value)
        out.confidence = _confidence(verified, out.read_back)
        return True

    async def _read_tick(self, op: Operation, sx: int, sy: int) -> bool | None:
        text = await self.d.read_region(self._box(sx, sy, 200, 25, 200, 25),
                                        tick_prompt(op.description), "tick")
        return TICK_ANSWERS.get(first_word(text))

    async def _skill_check(self, op: Operation, out: Outcome) -> bool:
        sx, sy, verified = await self._target_point(op, out)
        state = self._tick_from_patch() if self._comp is not None else None
        if state is None:
            state = await self._read_tick(op, sx, sy)
        if state is None:
            raise ActionStop("failed", "unreadable", "the state of the box cannot be read")
        acted = False
        if state != op.value:
            await self.d.click(sx, sy)
            await self._settle()
            if self._comp is not None:
                await self._component_shots(op, out, acted=True)
                out.confidence = 0.9
                return True
            state = await self._read_tick(op, sx, sy)
            acted = True
        elif self._comp is not None:
            await self._component_shots(op, out, acted=False)
            out.confidence = 0.9
            return False
        out.read_back = state
        out.confidence = _confidence(verified, state)
        return acted

    async def _skill_click(self, op: Operation, out: Outcome) -> bool:
        sx, sy, verified = await self._target_point(op, out)
        await self.d.click(sx, sy, button=2 if op.options.get("click") == "right" else 1)
        await self._settle()
        if self._comp is not None:
            await self._component_shots(op, out, acted=True)
        out.confidence = 0.9 if verified else 0.6
        return True

    async def _skill_key(self, op: Operation, out: Outcome) -> bool:
        tool, args = parse_combo(op.value)
        await self.d.call(tool, args)
        await self._settle()
        return True

    async def _skill_read(self, op: Operation, out: Outcome) -> bool:
        sx, sy, verified = await self._target_point(op, out)
        if self._comp is not None:
            await self._component_shots(op, out, acted=False)
            out.confidence = 0.9
            return False
        out.read_back = await self._read_field(op, sx, sy)
        out.confidence = _confidence(verified, out.read_back)
        return False

    def _already_in_front(self, op: Operation) -> bool:
        """The look every operation takes before its skill already found target.window
        in front (and drawn active): a `wait` is over at once, no second look."""
        seen = self._seen
        if not op.window or seen is None or seen.frame is not self.d.raw_frame:
            return False
        return self._is_target(seen.window, op.window)

    async def _skill_move_pointer(self, op: Operation, out: Outcome) -> bool:
        """The mouse moved off target.component to a blank point of its map close by -
        no click, no scroll, no window raised (0.6.5, asked by AgentOffice: a pointer
        over the box covers its text when the box is read again). acted stays false."""
        d, fmap, comp = self.d, self._fmap, self._comp
        origin = self._locate_map(d.raw_frame)
        if origin is None:
            raise ActionStop("not_found", "map_stale",
                             f"the window of map '{fmap.map_id}' is not on the screen as scanned "
                             "(moved away, covered or changed)")
        point = self._park_point(origin, [comp])
        if point is None:
            raise ActionStop("failed", "no_blank_point",
                             f"no blank point of map '{fmap.map_id}' near box {comp.id}")
        await d.move(*point)
        out.point = {"x": point[0], "y": point[1]}
        out.confidence = 0.9
        return False

    async def _skill_scroll(self, op: Operation, out: Outcome) -> bool:
        """The mouse wheel turned options.steps notches (value down / up) with the mouse
        over the middle of target.component - a cell of a table (0.6.7, asked by
        AgentOffice 2026-12-10: the 明細 table of 受発注同時入力 shows 4 rows, a slip can
        have 28). No click, no key, no window raised: a click could move the grid's
        current row and F10 would copy the wrong one. The mouse then goes to a blank
        point of the map close by (nothing lit up under it in the scan_form that follows).
        form_changed: whether the window's picture changed (the table moved). Whether
        it moved FAR ENOUGH is AgentOffice's call (it scans again and reads the rows)."""
        d, fmap, comp = self.d, self._fmap, self._comp
        before = d.raw_frame
        origin = self._locate_map(before)
        if origin is None:
            raise ActionStop("not_found", "map_stale",
                             f"the window of map '{fmap.map_id}' is not on the screen as scanned "
                             "(moved away, covered or changed)")
        x, y, w, h = comp.box
        sx, sy = origin[0] + x + w // 2, origin[1] + y + h // 2
        if not (0 <= sx < d.scr_w and 0 <= sy < d.scr_h):
            raise ActionStop("not_found", "map_stale", f"box {comp.id} is off the screen now")
        self._comp_origin, self._comp_before = origin, before
        steps = int(op.options.get("steps", 1))
        await d.move(sx, sy)                 # the wheel scrolls what is under the mouse
        await d.call("scroll", {"amount": -steps if op.value == "down" else steps})
        out.point = {"x": sx, "y": sy}
        await asyncio.sleep(SCROLL_SETTLE)
        point = self._park_point(origin, [comp])
        if point is not None:
            await d.park(*point)
        await d.screenshot()
        out.form_changed, out.changed_box = self._changes(origin, [])
        log(f"scroll: {op.value} {steps} nấc tại ô {comp.id} ({sx},{sy}); "
            + ("cửa sổ đã đổi" if out.form_changed else
               "cửa sổ không đổi (bảng không cuộn?)" if out.form_changed is False else
               "không so được ảnh trước/sau"))
        out.confidence = 0.9
        return True

    async def _skill_wait(self, op: Operation, out: Outcome) -> bool:
        """Look again about every second until it shows up; the operation's own
        timeout (timeout_s) ends the wait with `timeout`, saying what was seen last.
        With target.window: done as soon as the window in front IS that window (its
        title bar looked at closely: titlebar.py). The description is not asked about
        then - a model reading the description's kanji off the whole screen kept
        answering NO in front of the right window (2026-12-04). Without: the model
        looks for the description on the screen."""
        if self._already_in_front(op):
            out.confidence = 0.9
            return False
        frame = self.d.raw_frame
        # The session's names AND target.window, as open_window asks (0.6.5): a list of
        # one name made the model answer that name for a strip showing other text
        # (run 10: the look before the wait read 「更新」 with the session's names, the
        # wait's own look - target.window alone - read '名品名', three times).
        names = list(self._allowed)
        if op.window and op.window not in names:
            names.append(op.window)
        while True:
            if op.window:
                win = await self._target_bar_active(op.window)
                if win is None:
                    win = await self._window(frame, names)
                else:
                    self._keep_look(frame, win)
                entry, name = self._report(win, names)
                if entry and self._is_target(win, op.window):
                    out.confidence = 0.8 if win.source == "vision" else 0.9
                    return False
                where = (f" (its title read at the top of box {list(win.box)})"
                         if win is not None and win.box else "")
                self._note = (f"the window in front is '{(name or '?')[:60]}'{where}, not "
                              f"target.window '{op.window[:60]}'")
            else:
                reply = (await self.d.ask([frame], wait_prompt(op.description, op.label))
                         or "").strip()
                lines = reply.splitlines()
                if lines and first_word(lines[0]) == "CO":
                    text = "\n".join(lines[1:]).strip()
                    out.read_back = text or None
                    out.confidence = 0.8
                    return False
                self._note = (f"'{op.description[:60]}' is not seen on the screen (the model "
                              "answers no)")
            await asyncio.sleep(WAIT_POLL)
            frame = await self.d.screenshot()

    # --- open_window: bring the software's window to the front --------------------------

    async def _open_window(self, op: Operation, out: Outcome) -> None:
        """Screenshots, the mouse and Win+R (no window API):
          1. an allowed window already in front -> ok, nothing touched;
          2. a window of the program is open: its taskbar button is hovered and clicked
             only when the preview shows an allowed window title;
          3. the program is not running and its .exe is in MO_APP (set on this machine,
             never sent by AgentOffice): started with Win+R, each step checked on a
             screenshot. Anything else -> not_found."""
        d = self.d
        allowed = list(self._allowed)
        if op.window and op.window not in allowed:
            allowed.append(op.window)
        self._allowed = allowed
        wait = op.options.get("wait_s")
        wait = float(wait) if isinstance(wait, (int, float)) and wait > 0 else OPEN_WINDOW_WAIT
        end = time.monotonic() + max(1.0, op.timeout_s - 3)   # timeout_s bounds the whole operation
        exes = [e.strip() for e in (op.options.get("processes") or self._processes)
                if isinstance(e, str) and e.strip()]

        frame = await d.screenshot()
        if op.capture == "before_after":
            out.frame_before = frame
        win = await self._window(frame, allowed)
        entry, name = self._report(win, allowed)
        if entry and (not op.window or self._is_target(win, op.window)):
            out.frame_after = frame
            return                                   # already in front: nothing touched
        if entry:
            # The software is in front, another of its windows (2026-12-04 run 3:
            # '受発注同時入力' in front of a target 'Steel Office Sim*' was taken as ok).
            await self._bring_forward(op.window, win)
            self._report(self._seen.window, allowed)
            out.frame_after = d.raw_frame
            return
        found, running, seen = await self._find_on_taskbar(op, exes, allowed, frame, end)
        if found:
            point, target = found
            await d.click(*point)
            win = await self._wait_window(allowed, min(end, time.monotonic() + wait), wait, out,
                                          target)
            if op.window and not self._is_target(win, op.window):
                self._seen = Seen(d.raw_frame, win, time.monotonic())
                await self._bring_forward(op.window, win)
                self._report(self._seen.window, allowed)
                out.frame_after = d.raw_frame
            return
        what = ", ".join(dict.fromkeys(exe_name(e) for e in exes)) or op.window or "?"
        seen_note = f" (seen: {', '.join(dict.fromkeys(seen))[:120]})" if seen else ""
        if running:      # open with another title: never start a second copy
            raise ActionStop("not_found", "no_allowed_window",
                             f"'{what}' is running but none of its windows matches "
                             "allowed_windows" + seen_note)
        command = next((MO_APP[e.lower()] for e in exes if e.lower() in MO_APP), None)
        if command is None:
            raise ActionStop("not_found", "not_in_allowlist",
                             f"no '{what}' window is open, and the program is not in this "
                             "machine's list of programs it may start (MO_APP)" + seen_note)
        await self._launch(command, allowed, end, wait, out)

    async def _wait_window(self, allowed: list, deadline: float, wait: float, out: Outcome,
                           target: str | None = None) -> Window:
        """Until an allowed window is in front (ok: that window) or the deadline
        (timeout). After a taskbar click, several windows on one button show
        previews: one more click on the one with the allowed title."""
        d = self.d
        await self._settle()
        tried_preview = target is None
        while True:
            frame = d.raw_frame
            win = await self._window(frame, allowed)
            entry, name = self._report(win, allowed)
            if entry:
                out.frame_after = frame
                return win
            if time.monotonic() >= deadline:
                out.frame_after = frame
                raise ActionStop("timeout", "timeout",
                                 f"after {wait:g} s the window in front is still "
                                 f"'{(name or '?')[:60]}'")
            if not tried_preview:
                tried_preview = True
                p2 = await d.ground(f"the preview card of the window '{target}' above the taskbar")
                if p2 and p2[1] >= 0.4 * d.scr_h:
                    await d.click(*p2)
                    await self._settle()
                    continue
            await asyncio.sleep(1.0)
            await d.screenshot()

    async def _launch(self, command: str, allowed: list, end: float, wait: float,
                      out: Outcome) -> None:
        """Start a program with Win+R. `command` comes from MO_APP only. Nothing is
        typed unless the Run box is seen in front; Enter only after the box is read
        back showing exactly `command`; Esc closes the box otherwise."""
        d = self.d
        log(f"open_window: mở chương trình bằng Win+R ('{command}')")
        await d.hotkey("win+r")
        run = None
        for _ in range(RUN_LOOKS):
            await asyncio.sleep(RUN_DELAY)
            win = await self._window(await d.screenshot(), RUN_TITLES)
            if win and win.match(RUN_TITLES)[0]:
                run = win
                break
        if run is None:
            raise ActionStop("failed", "run_box_failed",
                             "Win+R was pressed but no Run box came to the front; nothing typed")
        await d.hotkey("ctrl+a")
        await d.type_text(command)
        await asyncio.sleep(RUN_DELAY)
        await d.screenshot()
        box = run.box or (0, round(0.55 * d.scr_h), round(0.4 * d.scr_w), round(TASKBAR_TOP * d.scr_h))
        x0, y0, x1, y1 = box
        seen = await d.read_region((x0, y0, max(1, x1 - x0), max(1, y1 - y0)), RUN_READ_PROMPT, "run")
        if not same_command(seen, command):
            await d.key("esc")
            raise ActionStop("failed", "run_command_mismatch",
                             "the Run box does not show the intended command; closed it, "
                             "nothing started")
        await d.key("enter")
        await self._wait_window(allowed, min(end, time.monotonic() + wait), wait, out)

    async def _find_on_taskbar(self, op: Operation, exes: list, allowed: list, frame: bytes,
                               deadline: float) -> tuple:
        """(found, running, titles seen). found = (button point, window title) of the
        taskbar button whose hover preview shows an allowed window, or None. running =
        a preview showed a window of the program (its name in the title) but none with
        an allowed title.
        The buttons are found on the screenshot (image processing); the model picks the
        program's icon on a numbered, enlarged crop of the taskbar (measured live: 6/6
        right; pointing on the whole screen was 5 buttons off). Only buttons of RUNNING
        programs are hovered (a pinned-only one would start a program when clicked): the
        picked one first, then the others; only what the preview SAYS decides."""
        d = self.d
        what = (", ".join(dict.fromkeys(exe_name(e) for e in exes))
                or op.window or op.description or allowed[0])
        k = d.scr_w / (d.img_w or d.scr_w)
        bar_top = round(TASKBAR_TOP * d.scr_h)
        bar_y = round((1 + TASKBAR_TOP) / 2 * d.scr_h)
        buttons = [(round(x * k), on) for x, on in taskbar_buttons(frame)
                   if x * k < TASKBAR_TRAY * d.scr_w]
        pick = await self._pick_icon(buttons, what, bar_top)
        picked = next((on for x, on in buttons if x == pick), None)
        if picked is False:
            log(f"open_window: '{what}' có trên thanh tác vụ nhưng chưa chạy")
            return None, False, []
        xs = [x for x, on in sorted(buttons, key=lambda b: (b[0] != pick, b[0])) if on]
        # The model also "picks" an icon for a program that is not on the taskbar at all
        # (measured live: Paint -> a browser's button), so a running pick proves nothing.
        # The program counts as running only when a preview title names it.
        names = [_norm(exe_name(e)) for e in exes if exe_name(e)]
        limit = MAX_HOVERS if pick is not None else MAX_HOVERS_UNSURE
        seen_titles, named = [], False
        for x in xs[:limit]:
            if time.monotonic() >= deadline:
                break
            await d.move(x, bar_y)                   # hover: the preview names the windows
            await asyncio.sleep(HOVER_S)
            titles = await self._read_preview(frame, x, bar_top)
            if titles is None:
                continue
            target = next((t for t in titles if preview_matches(t, allowed)), None)
            if not target and titles and x == pick and any("*" in str(e) for e in allowed):
                # A pattern like "* - Notepad": the preview cuts long titles before
                # the program's name, so it cannot show the match. The model picked
                # this button as the program's and it has a window: click it - the
                # window in front is checked against the pattern afterwards.
                target = titles[0]
                log(f"open_window: nút chương trình ở x={x} có cửa sổ (mẫu '*': kiểm lại sau khi bấm)")
            if target:
                log(f"open_window: nút thanh tác vụ ở x={x} có cửa sổ được phép")
                return ((x, bar_y), target), True, seen_titles
            seen_titles += titles
            named = named or any(n and n in _norm(t) for t in titles for n in names)
        return None, named, seen_titles

    async def _pick_icon(self, buttons: list, what: str, bar_top: int) -> int | None:
        """x of the taskbar button the model names as `what` on a numbered crop of the
        taskbar, or None."""
        if not buttons:
            return None
        d = self.d
        x0 = max(0, buttons[0][0] - 40)
        x1 = min(d.scr_w, buttons[-1][0] + 40)
        strip, _native = await d.capture_region(x0, bar_top, x1 - x0, d.scr_h - bar_top)
        if strip is None:
            return None
        iw = (image_size(strip) or (x1 - x0, 0))[0]
        numbered = number_icons(strip, [(x - x0) * iw / (x1 - x0) for x, _ in buttons])
        if numbered is None:
            return None
        self.d.save_debug("taskbar", numbered)
        answer = await d.ask([numbered], ICON_PROMPT.format(what=what))
        m = re.search(r"\d+", answer or "")
        n = int(m.group()) if m else 0
        if not 1 <= n <= len(buttons):
            log(f"open_window: model không chọn được biểu tượng '{what}'")
            return None
        log(f"open_window: model chọn biểu tượng số {n} (x={buttons[n - 1][0]})")
        return buttons[n - 1][0]

    async def _read_preview(self, base: bytes, x: int, bar_top: int) -> list | None:
        """Window titles on the preview that hovering the button at x brought up, or None
        when no preview showed (no model call then). Whether one showed: the screen
        changed since `base` in a narrow column right above the button. What it says: the
        model reads a card-sized crop there (measured on Windows 11: 217 x 156 px on a
        1080 p screen, 14 px above the taskbar) - not everything that changed, which
        would bring in whatever else moves on the screen."""
        d = self.d
        shot = await d.screenshot()
        k = (d.img_w or d.scr_w) / d.scr_w
        probe = ((x - 0.02 * d.scr_w) * k, (bar_top - 0.08 * d.scr_h) * k,
                 (x + 0.02 * d.scr_w) * k, (bar_top - 6) * k)
        if not changed_box(base, shot, probe):
            return None
        w, h = round(PREVIEW_W * d.scr_w), round(PREVIEW_H * d.scr_h)
        x0 = min(max(0, x - w // 2), d.scr_w - w)
        text = await d.read_region((x0, bar_top - h, w, h - 4), PREVIEW_PROMPT, "preview")
        titles = [line.strip(" -•\t'\"") for line in (text or "").splitlines()]
        return [t for t in titles if t and first_word(t) != "KHONG"]
