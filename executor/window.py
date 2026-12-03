"""The window in front, as the vision model reads it off a screenshot.

The executor knows the PC only through screenshots (no UI Automation): the model
names the window in front (its title bar text, or the selected tab where the title
bar shows tabs: Windows 11 Notepad, browsers), the application, and its box. Pure
data here, no I/O.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from matching import _norm, window_allowed

WINDOW_PROMPT = (
    "This is a Windows screenshot. Identify the window or dialog that is in FRONT (active, on top "
    "of the others). Answer with ONLY JSON: {\"tieu_de\": \"...\", \"ung_dung\": \"...\", "
    "\"bbox_2d\": [x1, y1, x2, y2]}. tieu_de: the text of its title bar copied exactly (keep "
    "Vietnamese accents); if the title bar shows tabs instead of a title (web browsers, Windows 11 "
    "Notepad) use the selected tab's text, then ' - ' and the application name, the way Windows "
    "titles the window (e.g. 'Untitled - Notepad'). ung_dung: the application name. bbox_2d: the "
    "box of that whole window or dialog.")


@dataclass
class Window:
    title: str                  # title bar text, or the selected tab
    app: str = ""               # application name as the model sees it
    box: tuple | None = None    # (x0, y0, x1, y1) in screen pixels

    @property
    def names(self) -> list:
        """What it may be called: the title as read, and Windows' "<title> - <app>"
        when the title bar does not show the application (Notepad: tab "Untitled",
        Windows title "Untitled - Notepad")."""
        out = [self.title]
        if self.app and _norm(self.app) not in _norm(self.title):
            out.append(f"{self.title} - {self.app}")
        return [n for n in out if n.strip()]

    def match(self, allowed: list) -> tuple:
        """(entry of `allowed` it matches or None, the name to report as cua_so)."""
        for name in self.names:
            entry = window_allowed(name, allowed)
            if entry:
                return entry, name
        return None, (self.names[-1] if self.names else None)

    @property
    def area(self) -> float:
        if not self.box:
            return 0.0
        return max(0, self.box[2] - self.box[0]) * max(0, self.box[3] - self.box[1])

    def contains(self, x: float, y: float, margin: float = 0) -> bool:
        if not self.box:
            return False
        x0, y0, x1, y1 = self.box
        return x0 - margin <= x <= x1 + margin and y0 - margin <= y <= y1 + margin


def _json(text: str | None) -> dict | None:
    if not text:
        return None
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


MAXIMIZED_WIDTH = 0.97   # a box this wide from the top edge is a maximized window
TASKBAR_TOP = 0.955      # where the Windows taskbar starts (48 px of 1080)


def parse_window(text: str | None, scr_w: int, scr_h: int) -> Window | None:
    """The model's answer to WINDOW_PROMPT; bbox_2d is in 0..1000 of the image sent
    (Qwen-VL) and comes back in screen pixels. None when there is no title.
    On a flat UI the model often ends a maximized window's box where the content
    seems to end (measured: 81 % of the height on a form whose buttons sit lower),
    so a box spanning the whole width from the top is taken down to the taskbar."""
    data = _json(text)
    if data is None:
        line = (text or "").strip().splitlines()
        title = line[0].strip(" '\"`*") if line else ""
        return Window(title) if title else None
    title = str(data.get("tieu_de") or "").strip()
    if not title:
        return None
    box = None
    raw = data.get("bbox_2d")
    if isinstance(raw, list) and len(raw) >= 4:
        try:
            x0, y0, x1, y1 = (float(v) for v in raw[:4])
        except (TypeError, ValueError):
            x0 = None
        if x0 is not None and x1 > x0 and y1 > y0:
            box = (round(x0 / 1000 * scr_w), round(y0 / 1000 * scr_h),
                   round(x1 / 1000 * scr_w), round(y1 / 1000 * scr_h))
            if (x1 - x0) >= MAXIMIZED_WIDTH * 1000 and y0 <= 20:
                box = (0, 0, scr_w, max(box[3], round(TASKBAR_TOP * scr_h)))
    return Window(title[:200], str(data.get("ung_dung") or "").strip()[:80], box)


def iou(a: tuple | None, b: tuple | None) -> float:
    if not a or not b:
        return 0.0
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


SAME_WINDOW_IOU = 0.9
SMALL_WINDOW = 0.5    # share of the screen under which a window is "dialog sized"


def is_new_dialog(before: Window | None, after: Window, screen_area: float) -> bool:
    """Whether the window in front after an action is a NEW window (a dialog): it
    sits elsewhere and is not larger than the one before (closing a dialog brings
    back the bigger main window: not new), or it is dialog sized, in the same
    place, with another title (one message box replaced by another). The same
    window whose title changed (Notepad names its tab after the first line) is
    not new."""
    if not after.box:
        return False
    if before is None or not before.box:
        return after.area < SMALL_WINDOW * screen_area
    overlap = iou(before.box, after.box)
    if overlap < SAME_WINDOW_IOU:
        return after.area <= 1.1 * before.area
    return (after.area < SMALL_WINDOW * screen_area
            and _norm(after.title) != _norm(before.title))


DIALOG_BODY_PROMPT = (
    "Ảnh là một hộp thoại / cửa sổ thông báo của phần mềm. Trả về DUY NHẤT một JSON "
    '{"noi_dung": "...", "nut": ["..."]}: noi_dung = chép nguyên văn chữ thông báo trong hộp '
    "thoại (không gồm tiêu đề và chữ trên nút), nut = chữ trên từng nút, theo thứ tự từ trái "
    "sang phải. Không có nút thì nut = [].")


def parse_dialog(text: str | None, title: str) -> dict:
    """One `dialogs` entry from the model's answer about a dialog's picture (the
    model answers in the JSON keys of DIALOG_BODY_PROMPT; the entry uses v2 names)."""
    data = _json(text) or {}
    buttons = data.get("nut") if isinstance(data.get("nut"), list) else []
    body = data.get("noi_dung")
    if not isinstance(body, str):
        body = "" if data else re.sub(r"\s+", " ", text or "").strip()
    return {"title": title[:200], "text": body[:500],
            "buttons": [str(b)[:40] for b in buttons[:6] if str(b).strip()]}
