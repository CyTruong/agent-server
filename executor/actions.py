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
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

import formscan
from agent_log import log
from config import INPUT_TOOLS, MO_APP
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
    value_in,
    window_allowed,
)
from regions import around
from screen import DeviceError
from typing_input import split_for_type

from .formmap import FormMap, MapStore, new_map_id
from .protocol import (
    ALSO_SHOOT_MAX,
    COMPONENT_SKILLS,
    ENCODINGS,
    NEEDS_TARGET,
    SKILLS,
    Operation,
    error,
)
from .titlebar import (
    CHOICE_MIN,
    TitleMemory,
    bar_contrast,
    bar_line,
    bar_part,
    choice_prompt,
    decide,
    parse_choice,
    strip_box,
    text_rows,
)
from .window import (
    DIALOG_BODY_PROMPT,
    TASKBAR_TOP,
    SAME_WINDOW_IOU,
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
BRING_FORWARD = frozenset({"click", "type", "select", "check", "key"})
# Skills whose first click lands on the element itself: that click brings its window up
# (checked right after); `key` has no element: the target's title bar is clicked first.
SWITCH_BY_ELEMENT = frozenset({"click", "type", "select", "check"})
ACTIVE_CONTRAST = 200     # a title bar's text this strong: the active window (titlebar.bar_contrast)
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
SHOT_UNION_PX = 300_000  # boxes this close together are captured in one shot
TICK_INK = 0.12         # share of dark pixels inside a check box / radio: it is set
TITLE_PART = 400        # px of a title bar, from its left, where the title text is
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


def _confidence(verified: bool, text) -> float:
    if text is None:
        return 0.0
    return 0.9 if verified else 0.6


class Actions:
    def __init__(self, device):
        self.d = device
        # Title bars seen on this machine (kept with the device: across operations).
        if not isinstance(getattr(device, "titles", None), TitleMemory):
            device.titles = TitleMemory()
        self.titles = device.titles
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
        # scan_form maps, by session (kept with the device; dropped at session_end)
        if not isinstance(getattr(device, "maps", None), MapStore):
            device.maps = MapStore()
        self.maps = device.maps
        self._fmap: FormMap | None = None       # the map of target.component / scan_form
        self._comp: formscan.Component | None = None   # the box acted on
        self._comp_origin: tuple | None = None  # where the client area is now (screen)
        self._comp_before: bytes | None = None  # the screenshot before the first input
        self._comp_patch: tuple | None = None   # the box's native capture (picture, x, y)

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
        self._comp_patch = None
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
            self._fmap, self._comp = fmap, box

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
        if acted and after is not None:
            # Only the screenshots tell what happened. Unchanged outside the spot the
            # action itself changes -> same window, no new dialog, no model call.
            if changed_outside(before, after, self._expected_change(op, out)):
                win_after = await self._window(after)
                self._report(win_after, allowed)
                if win_after and is_new_dialog(win, win_after, d.scr_w * d.scr_h, allowed):
                    out.dialogs = [await self._dialog(win_after)]

    def _expected_change(self, op: Operation, out: Outcome) -> tuple | None:
        """Where the action itself changes the screen, as 0..1 fractions: only the
        text typed into the field (`type` without Tab/Enter). Any other change is
        looked at. A box of a scan_form map: that box and the also_shoot boxes."""
        if self._comp is not None and self._comp_origin and self.d.scr_w:
            ox, oy = self._comp_origin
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
        With a scan_form map at hand (target.component, scan_form again): first the
        map's own picture (_window_by_map) - no model when it is there and active."""
        d = self.d
        if self._fmap is not None and allowed is None:
            win = await self._window_by_map(frame)
            if win is not None:
                return win
        win = parse_window(await d.ask([frame], WINDOW_PROMPT), d.scr_w, d.scr_h)
        if win is None:
            log("cửa sổ ở trước: model không đọc được")
            return None
        allowed = [e for e in (self._allowed if allowed is None else allowed)
                   if isinstance(e, str) and e.strip()]
        return await self._identify(frame, win, allowed, retry=True)

    async def _identify(self, frame: bytes, win: Window, allowed: list,
                        retry: bool) -> Window:
        """The title bar of the window the model named, looked at closely (see
        _window). Its text contrast tells whether it is the ACTIVE window: two
        windows side by side (Steel Office Sim's menu and a screen) were named the
        wrong way round - the one named had a greyed title (live 2026-12-05). Then
        the model is asked once more which window is active; that other window
        replaces it only when its own bar shows an active title."""
        d = self.d
        if not win.box or not allowed or not d.scr_w:
            return win
        screen = (d.scr_w, d.scr_h)
        box = strip_box(win.box, *screen)
        strip, native = await d.capture_region(*box)
        if strip is None or not native:
            return win
        origin = box[:2]
        bar = bar_part(strip, origin, win.box, d.scr_h, scr_w=d.scr_w)
        line = bar_line(strip, origin, win.box, d.scr_h, scr_w=d.scr_w)
        if line:
            win.bar_point = ((line[0] + line[2]) // 2, (line[1] + line[3]) // 2)
        raw = bar_part(strip, origin, win.box, d.scr_h, stretch=False, scr_w=d.scr_w)
        contrast = bar_contrast(raw) if raw else None
        if contrast is not None and contrast < ACTIVE_CONTRAST:
            if not retry:
                win.active = False
                return win
            log(f"cửa sổ ở trước: thanh tiêu đề trông KHÔNG hoạt động (tương phản {contrast}) "
                "-> hỏi lại cửa sổ nào đang hoạt động")
            other = parse_window(await d.ask([frame], inactive_prompt(win.title)), d.scr_w, d.scr_h)
            if other is not None and other.box:
                if encloses(other.box, win.box):
                    # The application's outer frame (always active for Windows): the
                    # window named is one of its inner windows, and a greyed one.
                    if (await self._contrast_of(other) or 0) >= ACTIVE_CONTRAST:
                        win.active = False
                        log("cửa sổ ở trước: cửa sổ đã gọi tên là khung con đang mờ")
                elif iou(other.box, win.box) < SAME_WINDOW_IOU:
                    again = await self._identify(frame, other, allowed, retry=False)
                    if again.active:
                        log("cửa sổ ở trước: đã thấy cửa sổ đang hoạt động")
                        win.active = False
                        self._greyed = win        # where it is, if it must be raised
                        return again
        elif contrast is not None:
            win.active = True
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
        d.save_debug("titlebar", bar)
        title, choice = parse_choice(await d.ask([for_reading(bar, True)], choice_prompt(allowed)),
                                     allowed)
        if title:
            win.title, win.source = title, "titlebar"
        entry = decide(title, choice, allowed) or (self._title_entry(win, allowed) if title else None)
        if entry:
            win.entry, win.source = entry, "titlebar"
            self.titles.learn(entry, win.match([entry])[1] or title, strip, origin, win.box, screen)
            self._remember_place(win, screen)
            log("cửa sổ ở trước: đọc thanh tiêu đề ở độ phân giải gốc -> khớp danh sách")
        return win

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

    async def _contrast_of(self, win: Window) -> int | None:
        """The title-text contrast of a window's bar (titlebar.bar_contrast)."""
        d = self.d
        box = strip_box(win.box, d.scr_w, d.scr_h)
        strip, native = await d.capture_region(*box)
        if strip is None or not native:
            return None
        raw = bar_part(strip, box[:2], win.box, d.scr_h, stretch=False, scr_w=d.scr_w)
        return bar_contrast(raw) if raw else None

    async def _line_active(self, point: tuple) -> bool:
        """The line of title text at `point` is drawn as the active window's."""
        d = self.d
        half = max(REGION_ROW_MIN, round(ROW_HALF * (d.scr_h or 1080)))
        image, native = await d.capture_region(*self._box(point[0], point[1], 200, half, 500, half))
        if image is None or not native:
            return False
        return (bar_contrast(image) or 0) >= ACTIVE_CONTRAST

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
            if way == "seen":
                point = await self._seen_bar(target, current)
            else:
                point, reason = await self._pointed_bar(target, current)
            if point is None or any(abs(point[0] - p[0]) + abs(point[1] - p[1]) < 12
                                    for p in tried):
                continue
            tried.append(point)
            if await self._click_raises(target, point):
                return
            if way == "seen":
                self.titles.forget_place(target)
            reason = (f"clicked the title bar of '{target}', but the window in front is "
                      f"'{(self._out.window if self._out else None) or '?'}'")
        raise ActionStop("wrong_window", "target_window",
                         reason or f"the window '{target}' is not in front and its title bar "
                         "was not found")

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
        text = await d.read_region(self._box(point[0], point[1], 200, half, 500, half),
                                   LABEL_PROMPT, "titlebar")
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if not any(window_allowed(line, [target]) or entry_coverage(target, line) >= CHOICE_MIN
                   for line in lines):
            return None, (f"the window '{target}' is not in front; the bar found reads "
                          f"'{' / '.join(lines)[:60] or '?'}'")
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
                and await self._line_active(point)):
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
            frame = await self.d.screenshot()
            # After the click meant to bring target.window up, always a new look: two
            # windows side by side change little on screen when they swap.
            if changed_outside(seen.frame, frame, seen.keep) or self._switch_clicked:
                self._accept(await self._window(frame), frame, f" (right before the {tool})")
                seen = self._seen
            else:
                seen.frame, seen.at, seen.stale = frame, now, False
        if tool in POINT_TOOLS:
            x, y = args.get("x", -1), args.get("y", -1)
            inside = seen.window.contains(x, y, self._margin())
            if self._switch_to and not self._switch_clicked and tool == "click":
                if inside:
                    raise ActionStop("not_found", "outside_window",
                                     f"point ({x},{y}) lies in the window in front "
                                     f"'{seen.window.title[:40]}', not in target.window "
                                     f"'{self._switch_to[:40]}'")
                self._switch_clicked = True          # on before the click goes out
            elif not inside:
                raise ActionStop("not_found", "outside_window",
                                 f"point ({x},{y}) is outside the window '{seen.window.title[:60]}'"
                                 if seen.window.box else "the window's box is unknown")
        if tool == "click":
            seen.stale = True
            seen.keep = self._fractions(*self._box(args["x"], args["y"], 500, 120, 1200, 240))

    def _margin(self) -> float:
        return WINDOW_MARGIN * max(self.d.scr_w, self.d.scr_h)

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
            inside = seen.window.contains(*point, self._margin())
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
                                 f"'{seen.window.title[:60]}'")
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
        """Screenshots until two in a row look the same (or SETTLE_SHOTS)."""
        prev = None
        for _ in range(SETTLE_SHOTS):
            await asyncio.sleep(SETTLE_DELAY)
            frame = await self.d.screenshot()
            if prev is not None and same_screen(prev, frame):
                return frame
            prev = frame
        return prev

    # --- scan_form maps (2026-12-05) -------------------------------------------------

    def _locate_map(self, frame: bytes | None, strict: bool = False) -> tuple | None:
        """Screen (x, y) of the map's client area on a screenshot: its scanned picture
        found there (template match at the screenshot's scale, ±1.5 px), or None."""
        d, fmap = self.d, self._fmap
        if fmap is None or not frame or not (d.img_w and d.scr_w):
            return None
        k = d.img_w / d.scr_w
        try:
            gray = formscan.gray_of(frame)
        except formscan.ScanError:
            return None
        near = self._comp_origin or fmap.origin
        found = formscan.locate(gray, fmap.thumb(k), (near[0] * k, near[1] * k))
        if found is None or (strict and found[2] < STRICT_LOCATE):
            return None
        return round(found[0] / k), round(found[1] / k)

    async def _window_by_map(self, frame: bytes) -> Window | None:
        """The window in front known from a scan_form map, without the model: the
        scanned picture is on the screenshot (strictly), the title bar above it is
        the one scanned (edges, native) and drawn ACTIVE (title text contrast). Else
        None - the model looks (something may cover it, a dialog may be up)."""
        d, fmap = self.d, self._fmap
        if fmap.bar is None or fmap.entry not in self._allowed:
            return None
        origin = self._locate_map(frame, strict=True)
        if origin is None:
            return None
        bh, bw = fmap.bar.shape
        bx, by = origin[0] + fmap.bar_at[0], origin[1] + fmap.bar_at[1]
        pad = 3
        if bx - pad < 0 or by - pad < 0 or bx + bw + pad > d.scr_w or by + bh + pad > d.scr_h:
            return None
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
        win = Window(fmap.title, box=fmap.moved_to(origin), entry=fmap.entry,
                     source="template", active=True,
                     bar_point=(bx + bw // 3, by + bh // 2))
        self._comp_origin = self._comp_origin or origin
        log("cửa sổ ở trước: nhận ra bằng ảnh đã quét (scan_form) + thanh tiêu đề, không gọi model")
        return win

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
        sx = self._comp_origin[0] + x + w // 2
        sy = self._comp_origin[1] + y + h // 2
        seen = self._seen
        if seen is not None and seen.window.box:
            inside = seen.window.contains(sx, sy, self._margin())
            if self._switch_to and inside:
                raise ActionStop("not_found", "outside_window",
                                 f"box {comp.id} ({sx},{sy}) lies in the window in front "
                                 f"'{seen.window.title[:40]}', not in target.window "
                                 f"'{self._switch_to[:40]}'")
            if not self._switch_to and not inside:
                raise ActionStop("not_found", "outside_window",
                                 f"box {comp.id} ({sx},{sy}) is outside the window "
                                 f"'{seen.window.title[:60]}'")
        log(f"khung {comp.id} ({comp.shape}) còn như lúc quét (khớp {score:.2f}) -> giữa khung")
        out.point = {"x": sx, "y": sy}
        return sx, sy, True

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
        pictures = await self._box_pictures(origin, [comp] + also)
        if comp.id not in pictures:
            pictures.update(await self._box_pictures(origin, [comp]))   # once more
        out.field_png = pictures.get(comp.id)
        out.also_pngs = {str(c.id): pictures[c.id] for c in also if c.id in pictures}
        out.read_back = None
        if acted:
            out.form_changed, out.changed_box = self._changes(origin, [comp] + also)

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
        entry = win.match(self._allowed)[0]
        fmap = FormMap(map_id, op.session_id, entry, win.title, fingerprint, scan.components,
                       scan.grids, client, origin, frame_box, source,
                       bar=bar if source == "pixels" else None,
                       bar_at=(fx0 + 2 - cx0, fy0 + 1 - cy0))
        self.maps.put(fmap)
        out.form = fmap.wire()
        out.form_png = formscan.encode_png(client)
        out.confidence = 0.9 if source == "pixels" else 0.6
        d.save_debug("scan_form", formscan.debug_image(client, scan))
        log(f"scan_form: {len(scan.components)} khung, {len(scan.grids)} bảng, vùng khách "
            f"{client.shape[1]}x{client.shape[0]} ({source}), "
            f"{round((time.monotonic() - started) * 1000)} ms")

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
        before = await d.screenshot()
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
        sx, sy, verified = await self._target_point(op, out, typing=True)
        self._field_frame = d.raw_frame        # the field without the focus: no caret
        await d.click(sx, sy)
        await self._clear(op, sx, sy, emptying=value == "")
        if value != "":
            await d.type_text(value)
        after = op.options.get("after_typing", "none")
        if after in ("tab", "enter"):
            await d.key(after)
        await self._settle()
        if self._comp is not None:
            await self._component_shots(op, out, acted=True)
            out.confidence = 0.9
            return True
        out.read_back = await self._read_field(op, sx, sy, expect=value or None)
        out.confidence = _confidence(verified, out.read_back)
        return True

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

    async def _skill_wait(self, op: Operation, out: Outcome) -> bool:
        """Look again about every second until it shows up; the operation's own
        timeout (timeout_s) ends the wait with `timeout`, saying what was seen last.
        With target.window: done as soon as the window in front IS that window (its
        title bar looked at closely: titlebar.py). The description is not asked about
        then - a model reading the description's kanji off the whole screen kept
        answering NO in front of the right window (2026-12-04). Without: the model
        looks for the description on the screen."""
        frame = self.d.raw_frame
        while True:
            if op.window:
                win = await self._window(frame, [op.window])
                entry, name = self._report(win, [op.window])
                if entry:
                    out.confidence = 0.8 if win.source == "vision" else 0.9
                    return False
                self._note = (f"the window in front is '{(name or '?')[:60]}', not "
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
