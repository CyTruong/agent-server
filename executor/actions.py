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
import re
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from agent_log import log
from config import INPUT_TOOLS, MO_APP
from imaging import (
    changed_box,
    changed_outside,
    field_box,
    image_size,
    mark_point,
    number_icons,
    same_screen,
    taskbar_buttons,
)
from matching import _norm, loosely_contains, value_in, window_allowed
from regions import around
from screen import DeviceError
from typing_input import CannotType, split_for_type

from .protocol import ENCODINGS, JAPANESE, NEEDS_TARGET, SKILLS, Operation, error
from .window import (
    DIALOG_BODY_PROMPT,
    TASKBAR_TOP,
    WINDOW_PROMPT,
    Window,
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
    dialogs: list = field(default_factory=list)
    error: dict | None = None
    frame_before: bytes | None = None
    frame_after: bytes | None = None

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
        self._allowed: list = []
        self._seen: Seen | None = None
        self._out: Outcome | None = None
        self._kind: str | None = None

    async def run(self, op: Operation, allowed: list, processes: list | None = None) -> Outcome:
        """Carry out one operation within op.timeout_s. Never raises except on
        cancellation (the session then reports `stopped`)."""
        out = Outcome()
        self.d.begin(op.id)
        self._allowed, self._seen, self._out, self._kind = list(allowed or []), None, out, None
        self._processes = list(processes or [])
        self.d.guard = None if op.skill == "open_window" else self._guard
        try:
            await asyncio.wait_for(self._run(op, allowed, out), op.timeout_s)
        except asyncio.TimeoutError:
            out.fail("timeout", "timeout", f"over {op.timeout_s:g} s")
        except ActionStop as stop:
            out.fail(stop.status, stop.code, stop.text)
        except CannotType as e:
            # The device's typing mode cannot type this text (set on its web page:
            # Telex / VNI / ASCII). It refused the whole chunk: nothing of it typed.
            out.fail("failed", "value",
                     f"the device cannot type this value in its typing mode ({e})"[:300])
        except DeviceError as e:
            out.fail("device_error", "device_error", str(e))
        finally:
            self.d.guard = None
        if out.status != "ok" and self.d.touched and op.capture != "none" \
                and out.frame_after is None:
            # Something reached the software before it went wrong: show the result.
            try:
                out.frame_after = await asyncio.wait_for(self.d.screenshot(), FINAL_SHOT_TIMEOUT)
            except (asyncio.TimeoutError, DeviceError):
                pass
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
            jp = JAPANESE.search(value)
            if jp:
                # Japanese needs the PC's Japanese IME (or a paste): not done yet.
                raise ActionStop("failed", "value",
                                 f"this machine cannot type Japanese yet: '{jp.group()}' "
                                 f"(U+{ord(jp.group()):04X})")
            try:
                split_for_type(value)
            except ValueError as e:
                raise ActionStop("failed", "value", str(e)) from None
        if k == "type" and opt.get("after_typing", "none") not in ("none", "tab", "enter"):
            raise ActionStop("failed", "options", "after_typing must be none/tab/enter")
        if k == "select" and opt.get("select_by", "open_list") not in ("open_list", "type_text"):
            raise ActionStop("failed", "options", "select_by must be open_list/type_text")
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

    async def _run(self, op: Operation, allowed: list, out: Outcome) -> None:
        self._check(op)
        d = self.d
        if op.skill == "screenshot":
            out.frame_after = await d.screenshot()
            win = await self._window(out.frame_after)
            out.window = win.match(allowed)[1] if win else None
            return
        if op.skill == "open_window":
            await self._open_window(op, out)
            return
        before = await d.screenshot()
        if op.capture == "before_after":
            out.frame_before = before
        win = await self._window(before)
        self._accept(win, before, "")
        acted = await getattr(self, "_skill_" + op.skill)(op, out)
        after = d.raw_frame
        if op.capture != "none":
            out.frame_after = after
        if acted and after is not None:
            # Only the screenshots tell what happened. Unchanged outside the spot the
            # action itself changes -> same window, no new dialog, no model call.
            if changed_outside(before, after, self._expected_change(op, out)):
                win_after = await self._window(after)
                out.window = win_after.match(allowed)[1] if win_after else None
                if win_after and is_new_dialog(win, win_after, d.scr_w * d.scr_h):
                    out.dialogs = [await self._dialog(win_after)]

    def _expected_change(self, op: Operation, out: Outcome) -> tuple | None:
        """Where the action itself changes the screen, as 0..1 fractions: only the
        text typed into the field (`type` without Tab/Enter). Any other change is
        looked at."""
        if op.skill != "type" or op.options.get("after_typing", "none") != "none" \
                or not out.point or not self.d.scr_w:
            return None
        x, y, w, h = self._box(out.point["x"], out.point["y"], 450, 22, 450, 22)
        return self._fractions(x, y, w, h)

    def _fractions(self, x: int, y: int, w: int, h: int) -> tuple:
        sw, sh = self.d.scr_w or 1, self.d.scr_h or 1
        return (x / sw, y / sh, (x + w) / sw, (y + h) / sh)

    # --- the window in front ------------------------------------------------------

    async def _window(self, frame: bytes) -> Window | None:
        """The window in front as the model reads it off a screenshot."""
        win = parse_window(await self.d.ask([frame], WINDOW_PROMPT), self.d.scr_w, self.d.scr_h)
        if win is None:
            log("cửa sổ ở trước: model không đọc được")
        return win

    def _accept(self, win: Window | None, frame: bytes, when: str) -> None:
        """The window in front must be an allowed one; it becomes the last look."""
        entry, name = win.match(self._allowed) if win else (None, None)
        if self._out is not None:
            self._out.window = name
        if not entry:
            raise ActionStop("wrong_window", "wrong_window",
                             f"the window in front{when} is '{(name or '?')[:80]}', not one of "
                             "allowed_windows")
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
            if changed_outside(seen.frame, frame, seen.keep):
                self._accept(await self._window(frame), frame, f" (right before the {tool})")
                seen = self._seen
            else:
                seen.frame, seen.at, seen.stale = frame, now, False
        if tool in POINT_TOOLS:
            x, y = args.get("x", -1), args.get("y", -1)
            if not seen.window.contains(x, y, self._margin()):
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

    async def _read_field(self, op: Operation, sx: int, sy: int) -> str | None:
        """The text inside the field at (sx, sy), read inside the field's own box: its
        border lines found on the latest screenshot. A large editing area without
        borders (Windows 11 Notepad) is read from the point to the right and down;
        anything else falls back to a strip around the point."""
        d = self.d
        box = None
        if d.raw_frame and d.scr_w and d.img_w:
            k = d.img_w / d.scr_w
            found = field_box(d.raw_frame, round(sx * k), round(sy * k),
                              tuple(round(v * k) for v in (600, 200, 900, 400)))
            if found:
                x0, y0, x1, y1 = (round(v / k) for v in found)
                box = (x0 + 1, y0 + 1, max(1, x1 - x0 - 2), max(1, min(700, y1 - y0 - 2)))
        win = self._seen.window if self._seen else None
        if box:
            text = await d.read_region(box, FIELD_TEXT_PROMPT, "field")
        elif self._kind in ("document_area", "other") and win is not None and win.box:
            # A borderless editing area: its text starts at the window's top left,
            # wherever in the area the click went.
            x0, y0, x1, y1 = win.box
            text = await d.read_region((x0, y0, max(1, min(1600, x1 - x0)), max(1, min(800, y1 - y0))),
                                       DOC_TEXT_PROMPT, "field")
        else:
            text = await d.read_region(self._box(sx, sy, 450, 22, 450, 22),
                                       field_prompt(op.description), "field")
        if text is None:
            return None
        text = text.strip()
        return "" if text == EMPTY_MARK or not text else text[:READ_MAX]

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
            if loosely_contains(label, await self._read_label(*hint)):
                log(f"hint {hint} khớp nhãn -> không cần định vị lại")
                out.point = {"x": hint[0], "y": hint[1]}
                return hint[0], hint[1], True
        point = await self.d.ground(op.description, keywords=[label] if label else None,
                                    window=op.window or None)
        if not point:
            raise ActionStop("not_found", "not_found", f"'{op.description}' not found")
        seen = self._seen
        if seen is not None and seen.window.box and not seen.window.contains(*point, self._margin()):
            raise ActionStop("not_found", "outside_window",
                             f"the spot found ({point[0]},{point[1]}) is outside the window "
                             f"'{seen.window.title[:60]}'")
        verified = False
        if label:
            seen_text = await self._read_label(*point)
            if not loosely_contains(label, seen_text):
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

    # --- the skills: each returns whether it touched the software -----------------

    async def _skill_type(self, op: Operation, out: Outcome) -> bool:
        d, value = self.d, op.value
        sx, sy, verified = await self._locate(op, out)
        await self._typeable(sx, sy)
        await d.click(sx, sy)
        await d.hotkey("ctrl+a")
        if value == "":
            await d.key("delete")
        else:
            await d.type_text(value)
        after = op.options.get("after_typing", "none")
        if after in ("tab", "enter"):
            await d.key(after)
        await self._settle()
        out.read_back = await self._read_field(op, sx, sy)
        out.confidence = _confidence(verified, out.read_back)
        return True

    async def _skill_select(self, op: Operation, out: Outcome) -> bool:
        d, value = self.d, op.value
        sx, sy, verified = await self._locate(op, out)
        if op.options.get("select_by", "open_list") == "type_text":
            await self._typeable(sx, sy)
            await d.click(sx, sy)
            await d.hotkey("ctrl+a")
            await d.type_text(value)
            await d.key("enter")
            await self._settle()
        else:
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
        out.read_back = await self._read_field(op, sx, sy)
        out.confidence = _confidence(verified, out.read_back)
        return True

    async def _read_tick(self, op: Operation, sx: int, sy: int) -> bool | None:
        text = await self.d.read_region(self._box(sx, sy, 200, 25, 200, 25),
                                        tick_prompt(op.description), "tick")
        return TICK_ANSWERS.get(first_word(text))

    async def _skill_check(self, op: Operation, out: Outcome) -> bool:
        sx, sy, verified = await self._locate(op, out)
        state = await self._read_tick(op, sx, sy)
        if state is None:
            raise ActionStop("failed", "unreadable", "the state of the box cannot be read")
        acted = False
        if state != op.value:
            await self.d.click(sx, sy)
            await self._settle()
            state = await self._read_tick(op, sx, sy)
            acted = True
        out.read_back = state
        out.confidence = _confidence(verified, state)
        return acted

    async def _skill_click(self, op: Operation, out: Outcome) -> bool:
        sx, sy, verified = await self._locate(op, out)
        await self.d.click(sx, sy, button=2 if op.options.get("click") == "right" else 1)
        await self._settle()
        out.confidence = 0.9 if verified else 0.6
        return True

    async def _skill_key(self, op: Operation, out: Outcome) -> bool:
        tool, args = parse_combo(op.value)
        await self.d.call(tool, args)
        await self._settle()
        return True

    async def _skill_read(self, op: Operation, out: Outcome) -> bool:
        sx, sy, verified = await self._locate(op, out)
        out.read_back = await self._read_field(op, sx, sy)
        out.confidence = _confidence(verified, out.read_back)
        return False

    async def _skill_wait(self, op: Operation, out: Outcome) -> bool:
        """Look again about every second until it shows up; the operation's own
        timeout (timeout_s) ends the wait with `timeout`."""
        frame = self.d.raw_frame
        while True:
            reply = (await self.d.ask([frame], wait_prompt(op.description, op.label)) or "").strip()
            lines = reply.splitlines()
            if lines and first_word(lines[0]) == "CO":
                text = "\n".join(lines[1:]).strip()
                out.read_back = text or None
                out.confidence = 0.8
                return False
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
        wait = op.options.get("wait_s")
        wait = float(wait) if isinstance(wait, (int, float)) and wait > 0 else OPEN_WINDOW_WAIT
        end = time.monotonic() + max(1.0, op.timeout_s - 3)   # timeout_s bounds the whole operation
        exes = [e.strip() for e in (op.options.get("processes") or self._processes)
                if isinstance(e, str) and e.strip()]

        frame = await d.screenshot()
        if op.capture == "before_after":
            out.frame_before = frame
        win = await self._window(frame)
        entry, name = win.match(allowed) if win else (None, None)
        out.window = name
        if entry:
            out.frame_after = frame
            return                                   # already in front: nothing touched
        found, running, seen = await self._find_on_taskbar(op, exes, allowed, frame, end)
        if found:
            point, target = found
            await d.click(*point)
            await self._wait_window(allowed, min(end, time.monotonic() + wait), wait, out, target)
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
                           target: str | None = None) -> None:
        """Until an allowed window is in front (ok) or the deadline (timeout). After a
        taskbar click, several windows on one button show previews: one more click on
        the one with the allowed title."""
        d = self.d
        await self._settle()
        tried_preview = target is None
        while True:
            frame = d.raw_frame
            win = await self._window(frame)
            entry, name = win.match(allowed) if win else (None, None)
            out.window = name
            if entry:
                out.frame_after = frame
                return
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
            win = await self._window(await d.screenshot())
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
