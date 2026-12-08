"""Where to press a box of a scan_form map, learnt from the operations AgentOffice
sends (2026-12-06, docs/linux-agent-screen-profile-design.md §7, P1).

Every operation still presses a box ONCE (nothing is tried out). What its outcome
tells is kept and the next operation on the same place uses it:
  - Ctrl+A spread after the press (failed / select_all_spread): the point missed -
    sure;
  - options.prev_ok false (AgentOffice saw the last value go wrong): the point of
    the last operation on this place missed - sure;
  - the same value sent again for the same place within two operations, the last
    one reported ok: it may have missed - weak (two such make it sure);
  - an operation that went through: the point hit.

A place is a column of a table (the same header, sub-row and part in every row:
what is learnt in one row serves the next) or a box outside tables. Points are
fractions of the box. Kept in memory with the device (one PC), across sessions,
lost when the service restarts (P2 keeps them on disk). Never a value: the value
of the last operation is kept as a short hash, in memory only.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass, field

MAX_PLACES = 2000
NEAR = 0.04            # two points this close (share of the box) are the same point
BOX_TOL = 4            # px: the same box in another scan of the same form
REPEAT_WITHIN = 2      # operations: the same value again this soon is a retry
SURE, WEAK = 1.0, 0.5
INSET = 3              # px kept from a box's sides
AVOID_RIGHT = 20       # px kept from the right of a box this wide or more (a calendar /
AVOID_FROM_W = 60      # drop-down button sits there)
TALL = 22              # px: a box this tall or more holds more than one line of text


@dataclass
class Spot:
    fx: float
    fy: float
    good: float = 0.0
    bad: float = 0.0
    last: str = ""                               # the latest sure word on it: "good" / "bad"

    def avoided(self) -> bool:
        """It surely missed last time: hits in other rows before do not outweigh that
        (live 2026-12-06: the middle hit 3 times, prev_ok false still pressed it)."""
        return self.bad >= SURE and self.last == "bad"

    def missed(self, weight: float) -> None:
        self.bad += weight
        if self.bad >= SURE:
            self.last = "bad"

    def hit(self) -> None:
        self.good += 1
        self.last = "good"


@dataclass
class Place:
    key: tuple
    box: tuple                                   # (x, y, w, h) of the box last seen
    spots: list = field(default_factory=list)
    last: tuple | None = None                    # (fx, fy, row, value hash, op no, ok)

    def spot(self, fx: float, fy: float) -> Spot:
        for s in self.spots:
            if abs(s.fx - fx) <= NEAR and abs(s.fy - fy) <= NEAR:
                return s
        s = Spot(round(fx, 3), round(fy, 3))
        self.spots.append(s)
        return s


def value_hash(value) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]


def place_key(entry: str | None, comp, grids: list) -> tuple:
    """The place of a box: its table column (header box, x, width, sub-row, part,
    how many sub-rows it covers), else the box itself."""
    g = comp.grid
    if g:
        grid = next((x for x in grids if x.get("id") == g.get("id")), None)
        header = tuple(grid["header"]["box"]) if grid else ()
        span = len(g.get("subs") or [g.get("sub", 0)])
        return ("cell", entry or "", header, int(comp.box[0]), int(comp.box[2]),
                int(g.get("sub", 0)), int(g.get("part", 0)), span)
    return ("box", entry or "", comp.shape)


def candidates(box: tuple) -> list:
    """Points of a box to press, as fractions, in order: its middle, then others
    inside it (INSET from its sides, the right AVOID_RIGHT px of a wide box left
    out): lower and upper in a tall box, then left of the middle."""
    _, _, w, h = box
    out = [(0.5, 0.5), (0.5, 0.7)]
    if h >= TALL:
        out.append((0.5, 0.3))
    out.append((0.25, 0.5))
    return [clamp(box, fx, fy) for fx, fy in out]


def clamp(box: tuple, fx: float, fy: float) -> tuple:
    """A point (fractions) moved inside the part of the box that may be pressed."""
    _, _, w, h = box
    right = AVOID_RIGHT if w >= AVOID_FROM_W else 0
    lo_x, hi_x = INSET / w, (w - 1 - INSET - right) / w
    lo_y, hi_y = INSET / h, (h - 1 - INSET) / h
    if (fx, fy) == (0.5, 0.5):
        return fx, fy                            # the middle stays as it always was
    fx = min(max(fx, lo_x), max(lo_x, hi_x))
    fy = min(max(fy, lo_y), max(lo_y, hi_y))
    return round(fx, 3), round(fy, 3)


def offset(box: tuple, fx: float, fy: float) -> tuple:
    """(dx, dy) from the box's top-left corner; the middle as before (w // 2, h // 2)."""
    _, _, w, h = box
    if (fx, fy) == (0.5, 0.5):
        return w // 2, h // 2
    return min(w - 1, max(0, round(fx * w))), min(h - 1, max(0, round(fy * h)))


class Lessons:
    """The places of one PC's forms and what pressing them taught."""

    def __init__(self):
        self._places: OrderedDict = OrderedDict()
        self._ops = 0

    def _find(self, key: tuple, box: tuple, make: bool) -> Place | None:
        if key[0] == "cell":
            place = self._places.get(key)
        else:
            place = next((p for k, p in self._places.items() if k[:3] == key
                          and all(abs(a - b) <= BOX_TOL for a, b in zip(p.box, box))), None)
        if place is None and make:
            k = key if key[0] == "cell" else key + tuple(int(v) for v in box)
            place = Place(k, tuple(box))
            self._places[k] = place
            while len(self._places) > MAX_PLACES:
                self._places.popitem(last=False)
        if place is not None:
            place.box = tuple(box)
            self._places.move_to_end(place.key)
        return place

    def choose(self, key: tuple, box: tuple, row, vhash: str, prev_ok) -> tuple:
        """(fx, fy, why) to press for an operation on this place, after what the
        operation itself says about the last one (prev_ok, the same value again)."""
        self._ops += 1
        place = self._find(key, box, make=True)
        why = ""
        last = place.last
        if last is not None:
            lfx, lfy, lrow, lhash, lop, lok = last
            if prev_ok is False:
                s = place.spot(lfx, lfy)
                if lok:
                    s.good = max(0.0, s.good - 1)
                s.missed(SURE)
                why = "AgentOffice báo lần trước sai (prev_ok false)"
            elif (prev_ok is None and lok and lrow == row and lhash == vhash
                  and self._ops - lop <= REPEAT_WITHIN):
                s = place.spot(lfx, lfy)
                s.good = max(0.0, s.good - 1)
                s.missed(max(WEAK, SURE - s.bad) if s.bad > 0 else WEAK)   # the second: sure
                why = "cùng giá trị gửi lại cho cùng ô"
            place.last = None
        good = sorted((s for s in place.spots if s.good > 0 and not s.avoided()),
                      key=lambda s: -s.good)
        if good:
            return good[0].fx, good[0].fy, why or "điểm đã trúng trước đây"
        for fx, fy in candidates(box):
            s = next((s for s in place.spots if abs(s.fx - fx) <= NEAR and abs(s.fy - fy) <= NEAR),
                     None)
            if s is None or not s.avoided():
                if (fx, fy) != (0.5, 0.5):
                    why = (why + "; " if why else "") + "giữa khung đã trượt -> điểm khác trong khung"
                return fx, fy, why
        return 0.5, 0.5, (why + "; " if why else "") + "mọi điểm đều đã trượt -> giữa khung"

    def outcome(self, key: tuple, box: tuple, fx: float, fy: float, row, vhash: str,
                ok: bool, missed: bool) -> str | None:
        """What the operation pressing (fx, fy) ended with: went through (ok), or the
        press surely missed (missed: Ctrl+A spread). Anything else teaches nothing."""
        place = self._find(key, box, make=True)
        s = place.spot(fx, fy)
        if missed:
            s.missed(SURE)
            place.last = None
            return f"điểm ({fx:.2f}, {fy:.2f}) trượt -> lần sau bấm điểm khác trong khung"
        if ok:
            s.hit()
            place.last = (fx, fy, row, vhash, self._ops, True)
            return None
        place.last = None
        return None

    def count(self) -> int:
        return len(self._places)


__all__ = ["Lessons", "place_key", "candidates", "clamp", "offset", "value_hash"]
