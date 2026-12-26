"""P1 (0.7.1, 2026-12-21): the window in front known WITHOUT the model when nothing is
new on the screen since that window was last confirmed in front.

Every look at the window in front (`Actions._window`) asked the model about the whole
screenshot (~4-10 s; more when the title is drawn pale - Steel's 更新 dialog, 174 -
and it is asked a second time). Most looks of a run see the screen exactly as the
last confirmed look left it: the next operation on the same window, a `wait` /
`scan_form` / `read` right after a window came up. Then the answer is that window,
when ALL of these hold (any one missing -> the model looks, as before):
  1. the new screenshot is the confirmed one pixel for pixel (`quiet`: grey levels,
     JPEG noise and a blinking caret aside, the taskbar left out for its clock). A
     window or dialog that comes up - small, or far from the window, or only over
     its bar - changes pixels, so a new window on top never passes;
  2. the window's title bar strip, captured AGAIN at native resolution, is the strip
     captured when it was confirmed (`same_native`). A window that lost the focus
     draws its title pale (Steel 255 / 174 -> ~133), anything over the bar covers
     it; the strip is compared to ITS OWN confirmed picture, not to a threshold;
  3. that confirmation found it ACTIVE: the model + the bar read at full resolution
     + the title's contrast (or a scan_form map's picture + its bar), at this screen
     size, less than LOOK_MAX_AGE ago. A guess (no box, no bar, contrast unknown) is
     never kept.
A step of our own (text typed into a box) moves the confirmed picture forward only
when the screen changed nowhere else (`advance`, the same `quiet` outside that box).

Per window the shortcut starts in SHADOW mode: the model is still asked and ITS
answer used; the two are compared and logged. After TRUST_AFTER agreements in a row
the shortcut answers alone. A disagreement sets the count back to 0 and forgets the
look; STRIKES_MAX of them turn the shortcut off for that window. The counts are kept
on disk per machine and screen size (WINDOWS_DIR) - the window's title hashed: no
text, no picture.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import formscan
from agent_log import log
from matching import title_key

LOOK_MAX_AGE = 1800.0     # s a confirmed look is good for (nothing changed meanwhile)
QUIET_LEVEL = 24          # grey levels a screenshot pixel may move without counting
TASKBAR_TOP = 0.955       # rows below this share of the height are the taskbar (its clock)
CARET_MAX_W = 4           # px (screenshot) a changed blob may be wide and still be a caret
CARET_MAX_H = 0.05        # ... and this share of the screenshot's height tall
CARET_BLOBS = 2           # caret-like blobs tolerated (on in one picture, off in the other)
NATIVE_PIXEL = 24         # a native strip pixel that moved this much changed
NATIVE_PIXELS_MAX = 3     # ... this many may (a PNG of the same pixels: 0)
NATIVE_MEAN = 1.0         # mean grey difference allowed over the strip
SMALL_CHANGE = 1500       # screenshot pixels: a change this small is logged (what it was)
TRUST_AFTER = 3           # agreements with the model in a row before the shortcut answers
STRIKES_MAX = 3           # disagreements that turn the shortcut off for a window


@dataclass
class Look:
    """The window last confirmed in front, and the pictures that confirmed it."""
    frame: bytes              # screenshot it was confirmed on (moved on by `advance`)
    window: object            # the Window, as confirmed (a copy)
    region: tuple             # (x, y, w, h) on the screen: its title bar strip
    strip: np.ndarray         # that strip, grey, native resolution, at confirmation
    screen: tuple             # (w, h) of the screen then
    at: float                 # time.monotonic() of the last time it held
    key: str                  # window_key


def window_key(win) -> str:
    """The name a window's shadow counts are kept under: its allowed_windows entry (a
    pattern like '受発注*入力*' covers that screen whatever order number its title
    shows: '受発注同時入力 [受注NO 00129481]'), else its title."""
    entry = getattr(win, "entry", None)
    return title_key(entry) if entry else title_key(getattr(win, "title", "") or "")


def _gray(data):
    try:
        return formscan.gray_of(data)
    except Exception:  # noqa: BLE001 - unreadable
        return None


def quiet(a: bytes | None, b: bytes | None, keep: tuple | None = None) -> bool:
    """Nothing changed between two screenshots, outside `keep` (0..1 box: x0, y0, x1,
    y1) and the taskbar: no pixel moved over QUIET_LEVEL grey levels, a blinking caret
    aside (at most CARET_BLOBS blobs, each CARET_MAX_W px wide and short). Stricter
    than imaging.changed_outside (cells of 20x20 px, mean 20 levels): a title turning
    pale moves its glyphs ~40-140 levels, a small window a whole block. Unreadable,
    another size -> False."""
    return what_moved(a, b, keep) is None


def what_moved(a: bytes | None, b: bytes | None, keep: tuple | None = None) -> dict | None:
    """None when `quiet`, else what changed (for the log): {"pixels": n, "box": (x, y,
    w, h) on the screenshot} - or {"pixels": None} when the two cannot be compared."""
    ga, gb = _gray(a), _gray(b)
    if ga is None or gb is None or ga.shape != gb.shape:
        return {"pixels": None, "box": None}
    h, w = ga.shape
    moved = np.abs(ga.astype(np.int16) - gb.astype(np.int16)) > QUIET_LEVEL
    moved[int(TASKBAR_TOP * h):, :] = False
    if keep:
        x0, y0 = max(0, int(keep[0] * w)), max(0, int(keep[1] * h))
        x1, y1 = min(w, int(np.ceil(keep[2] * w))), min(h, int(np.ceil(keep[3] * h)))
        if x1 > x0 and y1 > y0:
            moved[y0:y1, x0:x1] = False
    if not moved.any():
        return None
    import cv2
    _, _, stats, _ = cv2.connectedComponentsWithStats(moved.astype(np.uint8), connectivity=8)
    blobs = stats[1:]
    if len(blobs) <= CARET_BLOBS and all(bw <= CARET_MAX_W and bh <= CARET_MAX_H * h
                                         for _, _, bw, bh, _ in blobs):
        return None                                       # a blinking caret
    ys, xs = np.nonzero(moved)
    return {"pixels": int(moved.sum()),
            "box": (int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1),
                    int(ys.max() - ys.min() + 1))}


def same_native(then: np.ndarray | None, shot) -> bool:
    """A native capture of a title bar strip is the one captured at confirmation:
    the same size, at most NATIVE_PIXELS_MAX pixels moved over NATIVE_PIXEL levels."""
    now = _gray(shot)
    if then is None or now is None or then.shape != now.shape:
        return False
    diff = np.abs(then.astype(np.int16) - now.astype(np.int16))
    return int((diff > NATIVE_PIXEL).sum()) <= NATIVE_PIXELS_MAX and float(diff.mean()) <= NATIVE_MEAN


class WindowMemory:
    """One machine's: the last confirmed look, and per window the shadow counts."""

    def __init__(self, folder: str | os.PathLike | None, device_id: str = "",
                 trust_after: int = TRUST_AFTER):
        self.folder = Path(folder) if folder else None
        self.device = re.sub(r"[^A-Za-z0-9_.-]", "_", device_id or "pc")[:40] or "pc"
        self.trust_after = max(1, int(trust_after))
        self.look: Look | None = None
        self._counts: dict = {}          # screen -> {key hash -> counts}

    # --- the counts, on disk --------------------------------------------------------
    @staticmethod
    def _hash(key: str) -> str:
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]

    def _path(self, screen: tuple) -> Path | None:
        if self.folder is None:
            return None
        return self.folder / f"{self.device}_{int(screen[0])}x{int(screen[1])}.json"

    def _table(self, screen: tuple) -> dict:
        screen = (int(screen[0]), int(screen[1]))
        if screen not in self._counts:
            table = {}
            path = self._path(screen)
            if path is not None and path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    table = {k: v for k, v in (data.get("windows") or {}).items()
                             if isinstance(v, dict)}
                except (OSError, ValueError):
                    table = {}
            self._counts[screen] = table
        return self._counts[screen]

    def _save(self, screen: tuple) -> None:
        path = self._path(screen)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "windows": self._table(screen)}),
                           encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            log(f"P1: không ghi được {path.name}: {e}")

    def counts(self, key: str, screen: tuple) -> dict:
        return self._table(screen).setdefault(self._hash(key), {"agree": 0, "strikes": 0})

    def trusted(self, key: str, screen: tuple) -> bool:
        c = self.counts(key, screen)
        return c.get("strikes", 0) < STRIKES_MAX and c.get("agree", 0) >= self.trust_after

    def disabled(self, key: str, screen: tuple) -> bool:
        return self.counts(key, screen).get("strikes", 0) >= STRIKES_MAX

    def agree(self, key: str, screen: tuple) -> int:
        """One more agreement with the model; the count in a row."""
        c = self.counts(key, screen)
        c["agree"] = int(c.get("agree", 0)) + 1
        c["day"] = time.strftime("%Y-%m-%d", time.gmtime())
        if c["agree"] <= self.trust_after:
            self._save(screen)           # past trust nothing new to keep
        return c["agree"]

    def disagree(self, key: str, screen: tuple) -> int:
        """The model said otherwise: the count starts again; the strikes so far."""
        c = self.counts(key, screen)
        c["agree"] = 0
        c["strikes"] = int(c.get("strikes", 0)) + 1
        c["day"] = time.strftime("%Y-%m-%d", time.gmtime())
        self._save(screen)
        self.look = None
        return c["strikes"]


__all__ = ["Look", "WindowMemory", "quiet", "what_moved", "same_native", "window_key",
           "LOOK_MAX_AGE", "STRIKES_MAX"]
