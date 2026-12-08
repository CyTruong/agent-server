"""Maps of scanned windows (scan_form, 2026-12-05), kept per session in memory only.

A map holds the boxes of one window as they were scanned, the client area's picture
(to check later that a box still looks the same - never written to disk, dropped at
session_end) and where the window was on the screen.
"""
from __future__ import annotations

import uuid
from collections import OrderedDict
from dataclasses import dataclass, field

import cv2
import numpy as np

import formscan

MAPS_PER_SESSION = 16


@dataclass
class FormMap:
    map_id: str
    session_id: str
    entry: str | None             # the allowed_windows entry of the window scanned
    title: str
    fingerprint: str
    components: list              # formscan.Component, ids stable in this map
    grids: list
    client: np.ndarray            # BGR picture of the client area, native pixels
    origin: tuple                 # screen (x, y) of the client area's top-left corner
    frame: tuple                  # screen (x0, y0, x1, y1) of the window frame
    box_source: str = "pixels"    # how the client area was found: pixels / model
    bar: np.ndarray | None = None  # grey picture of the title bar (above the client area)
    bar_at: tuple = (0, 0)        # its top-left corner relative to the client area
    _thumbs: dict = field(default_factory=dict)

    @property
    def size(self) -> tuple:
        h, w = self.client.shape[:2]
        return w, h

    def comp(self, ident) -> formscan.Component | None:
        try:
            ident = int(ident)
        except (TypeError, ValueError):
            return None
        return next((c for c in self.components if c.id == ident), None)

    def thumb(self, k: float) -> np.ndarray:
        """The client area in grey at a screenshot's scale (k = image px / screen px)."""
        key = round(k, 4)
        if key not in self._thumbs:
            gray = cv2.cvtColor(self.client, cv2.COLOR_BGR2GRAY)
            w, h = self.size
            size = (max(8, round(w * k)), max(8, round(h * k)))
            self._thumbs[key] = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
        return self._thumbs[key]

    def moved_to(self, origin: tuple) -> tuple:
        """The window frame on the screen when the client area is at `origin`."""
        dx, dy = origin[0] - self.origin[0], origin[1] - self.origin[1]
        x0, y0, x1, y1 = self.frame
        return (x0 + dx, y0 + dy, x1 + dx, y1 + dy)

    def wire(self) -> dict:
        """`result.form` without the picture's screenshot id (set once uploaded)."""
        w, h = self.size
        return {"map_id": self.map_id, "fingerprint": self.fingerprint,
                "window_box": {"x": int(self.origin[0]), "y": int(self.origin[1]),
                               "w": int(w), "h": int(h)},
                "window_box_source": self.box_source,
                "image": None,
                "components": [c.wire() for c in self.components],
                "grids": self.grids}

    def ignore_mask(self, area: tuple) -> np.ndarray:
        """1 inside the value boxes (their text may change) within `area` (x0, y0,
        x1, y1 of the client area), 0 elsewhere."""
        x0, y0, x1, y1 = area
        mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
        for c in self.components:
            if c.shape not in formscan.VALUE_SHAPES:
                continue
            cx, cy, cw, ch = c.box
            a0, b0 = max(x0, cx + 1), max(y0, cy + 1)
            a1, b1 = min(x1, cx + cw - 1), min(y1, cy + ch - 1)
            if a1 > a0 and b1 > b0:
                mask[b0 - y0:b1 - y0, a0 - x0:a1 - x0] = 1
        return mask


def new_map_id() -> str:
    return "m-" + uuid.uuid4().hex[:10]


class MapStore:
    """Maps by session, the oldest dropped past MAPS_PER_SESSION."""

    def __init__(self):
        self._maps: dict = {}

    def put(self, fmap: FormMap) -> None:
        maps = self._maps.setdefault(fmap.session_id, OrderedDict())
        maps[fmap.map_id] = fmap
        maps.move_to_end(fmap.map_id)
        while len(maps) > MAPS_PER_SESSION:
            maps.popitem(last=False)

    def get(self, session_id: str, map_id) -> FormMap | None:
        if not isinstance(map_id, str):
            return None
        return self._maps.get(session_id, {}).get(map_id)

    def touch(self, fmap: FormMap) -> None:
        """`fmap` was just used (an operation on one of its boxes): the latest."""
        maps = self._maps.get(fmap.session_id)
        if maps is not None and fmap.map_id in maps:
            maps.move_to_end(fmap.map_id)

    def latest(self, session_id: str) -> FormMap | None:
        """The map scanned or used last in the session, or None."""
        maps = self._maps.get(session_id)
        return next(reversed(maps.values())) if maps else None

    def clear(self, session_id: str | None = None) -> None:
        if session_id is None:
            self._maps.clear()
        else:
            self._maps.pop(session_id, None)

    def count(self, session_id: str) -> int:
        return len(self._maps.get(session_id, {}))
