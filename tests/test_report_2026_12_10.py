"""0.6.8 (2026-12-10): AgentOffice run 10:37 (受発注同時入力, 明細 of 28 rows).

After one wheel notch the table showed the last two tiers of row 002 first; scan_form
grouped 3 sub-rows from the top, so every row was one tier off (its 区分 cell was
another row's middle tier) and AgentOffice scrolled down / up for ten minutes. Rows
are now split on the DARK lines (grey ~153; the tiers of a white row end on faint
~238 lines, a shaded row has none) and a first row whose top is under the header is
`cut`, holding the LAST tiers.

The pictures are the run's own form.image (client area, native)."""
from pathlib import Path

import cv2
import pytest

import formscan

FIX = Path(__file__).parent / "fixtures"


def scan(name):
    sc = formscan.detect(cv2.imread(str(FIX / name)), None)
    assert len(sc.grids) == 1, sc.notes
    return sc, sc.grids[0]


def first_column(sc):
    """(r, sub) -> y0 of the 区分 cells."""
    return {(c.grid["r"], c.grid["sub"]): c.box[1] for c in sc.components
            if c.grid and c.grid["c"] == 0 and c.grid["part"] == 0}


def test_scrolled_table_rows_follow_the_dark_lines():
    sc, grid = scan("steel_run20261210_scrolled.png")
    rows = grid["rows"]
    assert [(r["box"][1], r["subs"], r.get("cut", False)) for r in rows] == [
        (246, 2, True), (280, 3, False), (338, 3, False), (397, 3, False), (454, 3, False)]
    col = first_column(sc)
    # the cut row holds tiers 1-2 of 002 (its 区分 number is under the header)
    assert (0, 0) not in col and (0, 1) in col and (0, 2) in col
    # the 区分 numbers 003 / 004 / 005 / 006 (their text at y ~290 / 348 / 406 / 464)
    for r, text_y in zip(range(1, 5), (290, 348, 406, 464)):
        y0 = col[(r, 0)]
        assert y0 <= text_y - 4 and text_y + 4 <= y0 + 20, (r, y0)


def test_table_not_scrolled_is_split_as_before():
    sc, grid = scan("steel_run20261210_before_scroll.png")
    assert [(r["box"][1], r["subs"], r.get("cut", False)) for r in grid["rows"]] == [
        (246, 3, False), (302, 3, False), (360, 3, False), (418, 3, False), (477, 2, True)]
    col = first_column(sc)
    assert (0, 0) in col and (4, 0) in col and (4, 2) not in col


@pytest.mark.parametrize("bands, t, want", [
    ([[1, 2], [1, 2, 3], [1, 2, 3]], 3, [1, 0, 0]),         # top cut
    ([[1, 2, 3], [1, 2, 3], [1]], 3, [0, 0, 0]),            # bottom cut
    ([[1], [1], [1], [1]], 3, None),                       # a line under every tier
    ([[1, 2, 3], [1, 2], [1, 2, 3]], 3, None),               # a short band in the middle
])
def test_row_groups(bands, t, want):
    unit = 19
    as_subs = [[(100 + 19 * k, 119 + 19 * k) for k in b] for b in bands]
    got = formscan._row_groups(as_subs, t, unit)
    assert (got and [first for first, _ in got]) == want or (got is None and want is None)


# --- 0.6.8: the rows checked against the scan before (where the table moved) --------

def prior_of(name, prior=None):
    img = cv2.imread(str(FIX / name))
    sc = formscan.detect(img, prior)
    return formscan.Prior(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), sc.grids, sc.components)


def rows_of(grid):
    return [(r["box"][1], r["subs"], r.get("cut", False)) for r in grid["rows"]]


SCROLLED = [(246, 2, True), (280, 3, False), (338, 3, False), (397, 3, False), (454, 3, False)]
NOT_SCROLLED = [(246, 3, False), (302, 3, False), (360, 3, False), (418, 3, False),
                (477, 2, True)]


def test_body_shift_is_one_notch():
    before = prior_of("steel_run20261210_before_scroll.png")
    now = cv2.cvtColor(cv2.imread(str(FIX / "steel_run20261210_scrolled.png")),
                       cv2.COLOR_BGR2GRAY)
    g = before.grids[0]
    hx, hy, hw, hh = g["header"]["box"]
    bx, by, bw, bh = g["box"]
    assert formscan._body_shift(before.gray, now, hx, hx + hw - 20, hy + hh, by + bh,
                                by + bh, 19) == 80
    # the same picture: no move
    assert formscan._body_shift(before.gray, before.gray, hx, hx + hw - 20, hy + hh,
                                by + bh, by + bh, 19) == 0


def test_scrolled_down_rows_agree_with_the_shift():
    prior = prior_of("steel_run20261210_before_scroll.png")
    sc = formscan.detect(cv2.imread(str(FIX / "steel_run20261210_scrolled.png")), prior)
    assert len(sc.grids) == 1, sc.notes
    assert rows_of(sc.grids[0]) == SCROLLED
    assert any("dịch 80 px" in n and "khớp đường kẻ đậm" in n for n in sc.notes), sc.notes


def test_scrolled_up_rows_come_in_at_the_top():
    prior = prior_of("steel_run20261210_scrolled.png",
                     prior_of("steel_run20261210_before_scroll.png"))
    sc = formscan.detect(cv2.imread(str(FIX / "steel_run20261210_before_scroll.png")), prior)
    assert len(sc.grids) == 1, sc.notes
    assert rows_of(sc.grids[0]) == NOT_SCROLLED
    assert any("dịch -80 px" in n for n in sc.notes), sc.notes


def test_shift_alone_when_the_dark_lines_are_not_seen(monkeypatch):
    prior = prior_of("steel_run20261210_before_scroll.png")
    monkeypatch.setattr(formscan, "ROW_LINE_DARK", 300)        # no line is dark enough
    sc = formscan.detect(cv2.imread(str(FIX / "steel_run20261210_scrolled.png")), prior)
    assert len(sc.grids) == 1, sc.notes
    assert rows_of(sc.grids[0]) == SCROLLED
    assert any("chia dòng theo phép dịch" in n for n in sc.notes), sc.notes


def test_a_wrong_scan_before_is_caught():
    """The rows of the scan before one tier off: moved, they end on the faint tier
    lines, not on the dark ones -> the table is left out, not split wrong."""
    prior = prior_of("steel_run20261210_before_scroll.png")
    for r in prior.grids[0]["rows"]:
        r["box"][1] += 19
    sc = formscan.detect(cv2.imread(str(FIX / "steel_run20261210_scrolled.png")), prior)
    assert sc.grids == []
    assert any("khác nhau" in n or "không khớp" in n for n in sc.notes), sc.notes
    assert any("bỏ bảng" in n for n in sc.notes), sc.notes
