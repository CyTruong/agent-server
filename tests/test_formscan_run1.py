"""AgentOffice's first real run with scan_form (2026-12-05, linux-agent 0.5.0, Steel
Office Sim 受発注同時入力): three ways the values shown in a form broke its frame
(reports/YEU_CAU_sua_scan_form_lan_chay_1_2026-12-05.md). The fixtures are the client
areas that run scanned.

  1. text selected in the first table row became a 4th header tier: the rows one line
     down, ロットNO typed into 注文NO;
  2. 寸法 '150 X 75 X 6.5 X 4405' split by its digits, the 4th part's picture held
     '.5 X  4405';
  3. one selected digit (ミルシート '0') and its field was lost.
"""
from pathlib import Path

import cv2
import numpy as np
import pytest

import formscan as F

FIX = Path(__file__).parent / "fixtures"
SELECTION = (176, 248, 87, 15)            # 'チャンネル アナアケ' selected in 商品名, row 001


def load(name):
    return cv2.imread(str(FIX / name))


@pytest.fixture(scope="module")
def empty():
    return load("steel_juhacchu_client_caret.png")


@pytest.fixture(scope="module")
def buoc10():
    return load("steel_run1_buoc10_mill_sheet.png")


@pytest.fixture(scope="module")
def buoc13():
    return load("steel_run1_buoc13_selection_in_table.png")


@pytest.fixture(scope="module")
def buoc14():
    return load("steel_run1_buoc14_sunpo_filled.png")


@pytest.fixture
def no_erasing(monkeypatch):
    """The selection left in the picture: what the other guards do alone."""
    monkeypatch.setattr(F, "_erase_selections", lambda img, gray: img)


def cells(scan):
    return {(k.grid["r"], k.grid["c"], k.grid["sub"], k.grid["part"]): tuple(k.box)
            for k in scan.components if k.grid}


def doubts(scan):
    """The notes of a scan but the merged sub-rows (C1, 2026-12-06)."""
    return [n for n in scan.notes if "gộp dòng con" not in n]


def erased(img):
    """The box of what _erase_selections painted over, or None."""
    out = F._erase_selections(img, cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    ys, xs = np.nonzero((out != img).any(axis=2))
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)


def assert_table_right(scan):
    """AgentOffice's acceptance for issue 1: 3 tiers, 34 header cells, the first row
    right under the header with 3 sub-rows; ロットNO of row 1 where it is."""
    g = scan.grids[0]
    assert g["header"]["box"] == [5, 189, 1228, 57]
    assert len(g["header"]["cells"]) == 34
    assert g["rows"][0]["box"][1] == 246 and g["rows"][0]["subs"] == 3
    assert all(r["subs"] == 3 for r in g["rows"][:-1])
    c = cells(scan)
    assert c[(0, 1, 0, 0)] == (69, 246, 103, 18)        # 商品
    assert c[(0, 1, 1, 0)] == (69, 264, 103, 19)        # ロットNO
    assert c[(0, 1, 2, 0)] == (69, 283, 103, 19)        # 注文NO


# --- 1. a selection in the first table row -----------------------------------------

def test_a_selection_under_the_header_is_no_header_tier(buoc13):
    scan = F.detect(buoc13)
    assert_table_right(scan)
    assert doubts(scan) == []


def test_a_selection_in_a_table_cell_is_painted_over(buoc13):
    """It touches the focused row's light-blue border, which touches the teal header:
    looked at colour by colour it is still a block of its own."""
    assert erased(buoc13) == SELECTION


def test_a_narrow_last_tier_goes_even_if_the_selection_stays(buoc13, no_erasing):
    scan = F.detect(buoc13)
    assert_table_right(scan)


@pytest.mark.parametrize("cell", [(69, 246, 103, 18),      # 商品
                                  (423, 246, 149, 18),     # 形状
                                  (631, 246, 73, 18)],     # 受注数
                         ids=["shohin", "keijo", "juchusu"])
def test_a_selection_in_another_cell_of_the_first_row(buoc13, cell):
    """AgentOffice's variants: the same block moved to other cells right under the header."""
    img = buoc13.copy()
    x, y, w, h = SELECTION
    block = buoc13[y:y + h, x:x + w].copy()
    img[y:y + h, x:x + w] = 255                              # the cell's own white
    cx, _, cw, _ = cell
    bw = min(w, cw - 8)
    img[y:y + h, cx + 3:cx + 3 + bw] = block[:, :bw]
    assert erased(img) == (cx + 3, y, bw, h)
    assert_table_right(F.detect(img))


def test_a_narrow_tier_above_the_last_makes_the_header_doubtful():
    blocks = [F.Component("filled_block", (0, 0, 1000, 18)),
              F.Component("filled_block", (0, 18, 100, 18)),
              F.Component("filled_block", (0, 36, 1000, 18))]
    tiers, why = F._header_tiers(blocks)
    assert tiers is None and "10%" in why
    two = [F.Component("filled_block", (0, 0, 1000, 18)), F.Component("filled_block", (0, 18, 1000, 18))]
    tiers, kept = F._header_tiers(two + [F.Component("filled_block", (200, 36, 80, 18))])
    assert len(tiers) == 2 and kept == two                 # a block hanging under it goes


def test_rows_that_do_not_hold_together_are_doubted():
    row = {"r": 0, "box": [5, 246, 1228, 56], "subs": 3}
    assert F._doubt([row, dict(row, r=1, subs=1, cut=True)], 3, 246) is None
    assert "y 264" in F._doubt([dict(row, box=[5, 264, 1228, 56])], 3, 246)
    assert "2 dòng con" in F._doubt([dict(row, subs=2), dict(row, r=1)], 3, 246)
    assert F._doubt([], 3, 246)


def test_a_doubtful_table_is_left_out_whole_with_a_note(buoc13, no_erasing, monkeypatch):
    """Rather no cell of the table than cells one line off: AgentOffice scans again."""
    monkeypatch.setattr(F, "_doubt", lambda rows, tiers, top: "thử")
    scan = F.detect(buoc13)
    assert scan.grids == [] and not any(k.grid for k in scan.components)
    assert not any(189 <= k.box[1] and k.box[1] + k.box[3] <= 515 and 5 <= k.box[0]
                   and k.box[0] + k.box[2] <= 1233 for k in scan.components)
    assert any("bỏ bảng" in n for n in scan.notes)


# --- 2. the parts of 寸法 -------------------------------------------------------------

def test_the_size_cell_keeps_its_four_parts_once_filled(buoc14):
    c = cells(F.detect(buoc14))
    parts = [c[(0, 2, 1, p)] for p in range(4)]
    assert (0, 2, 1, 4) not in c
    assert [p[0] for p in parts] == [173, 229, 290, 351]
    assert parts[3] == (351, 264, 71, 19)
    rows = {k[0] for k in c}
    assert all([c[(r, 2, 1, p)][0] for p in range(4)] == [173, 229, 290, 351]
               and (r, 2, 1, 4) not in c for r in rows)


def test_the_cell_being_typed_in_is_not_split_by_its_edit_box(buoc14):
    """発注NO of row 001 had the caret: the edit box's sides are vertical lines in
    that one row only."""
    c = cells(F.detect(buoc14))
    assert c[(0, 2, 2, 0)] == (173, 283, 71, 19) and (0, 2, 2, 1) not in c


def test_only_x_glyphs_are_separators(buoc14):
    gray = cv2.cvtColor(buoc14, cv2.COLOR_BGR2GRAY)
    assert F._crosses(gray, 173, 249, 264, 283) == [229, 290, 351]     # '150 X 75 X 6.5 X'
    assert F._crosses(gray, 173, 249, 322, 341) == [229, 290, 351]     # '    X    X    X'
    assert F._crosses(gray, 173, 30, 264, 283) == []                   # '150'
    digits = np.full((19, 60), 255, np.uint8)
    for i, ch in enumerate("4805"):
        cv2.putText(digits, ch, (2 + 14 * i, 15), cv2.FONT_HERSHEY_PLAIN, 1.0, 0, 1)
    assert F._crosses(digits, 0, 60, 0, 19) == []
    cross = np.full((19, 40), 255, np.uint8)
    cv2.putText(cross, "X", (14, 15), cv2.FONT_HERSHEY_PLAIN, 1.0, 0, 1)
    assert len(F._crosses(cross, 0, 40, 0, 19)) == 1


def test_a_column_keeps_the_cuts_most_of_its_rows_have():
    filled, empty_row = [212, 279, 340, 401], [229, 290, 351]
    assert F._column_cuts([filled, empty_row, empty_row, [230, 290, 352]]) == [229, 290, 351]
    assert F._column_cuts([filled]) == filled                     # one row: its own
    assert F._column_cuts([[212, 279], [229]]) == []              # two that disagree: none


# --- 3. one selected digit ----------------------------------------------------------------

def test_one_selected_digit_is_painted_over_and_its_field_found(buoc10):
    assert erased(buoc10) == (785, 120, 6, 12)
    scan = F.detect(buoc10)
    assert any(k.shape == "input_box" and k.box == (777, 116, 22, 20) for k in scan.components)


def test_a_coloured_button_on_a_white_page_is_no_selection():
    """A selection lies inside a framed box: a border close above and below it."""
    page = np.full((120, 240, 3), 255, np.uint8)
    cv2.rectangle(page, (60, 50), (150, 65), (204, 102, 51), -1)
    cv2.putText(page, "OK", (90, 63), cv2.FONT_HERSHEY_PLAIN, 0.9, (255, 255, 255), 1)
    assert erased(page) is None
    cv2.rectangle(page, (55, 46), (200, 69), (128, 128, 128), 1)   # now in a field
    assert erased(page) == (60, 50, 91, 16)


def test_the_selected_option_button_is_no_selection(buoc10):
    """'0:不要' (white on dark blue, on the grey background) stays a filled block."""
    scan = F.detect(buoc10)
    assert any(k.shape == "filled_block" and abs(k.box[0] - 800) <= 4 and k.box[1] == 116
               for k in scan.components)


# --- D. the scan before -----------------------------------------------------------------

def prior_of(img):
    scan = F.detect(img)
    return F.Prior(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), scan.grids, scan.components)


def test_the_parts_of_the_scan_before(empty):
    assert F._prior_cuts(prior_of(empty), "g1")[(1, 2)] == (229, 290, 351)


def test_the_scan_before_settles_a_tie():
    assert F._column_cuts([[212, 279, 340, 401]], (229, 290, 351)) == [229, 290, 351]
    assert F._column_cuts([[229, 290, 351]], (229, 290, 351)) == [229, 290, 351]


def test_a_header_that_did_not_change_keeps_its_box(empty, buoc13, no_erasing, monkeypatch):
    """The selection left, the tier rule off: the header box of the scan before (same
    pixels) alone keeps the block hanging under it out."""
    monkeypatch.setattr(F, "TIER_SHARE", 0.0)
    assert F.detect(buoc13).grids[0]["rows"][0]["box"][1] == 264         # wrong alone
    scan = F.detect(buoc13, prior_of(empty))
    assert_table_right(scan)
    assert any("lần quét trước" in n for n in scan.notes)


def test_a_header_that_changed_is_not_taken_from_the_scan_before(empty, buoc13, no_erasing,
                                                                 monkeypatch):
    monkeypatch.setattr(F, "TIER_SHARE", 0.0)
    other = empty.copy()
    other[200:240, 300:900] = (40, 120, 40)                # the header looks otherwise
    scan = F.detect(buoc13, prior_of(other))
    assert scan.grids[0]["rows"][0]["box"][1] == 264 and doubts(scan) == []
    small = F.Prior(np.zeros((10, 10), np.uint8), [], [])  # another size: not used
    assert F.detect(buoc13, small).grids[0]["rows"][0]["box"][1] == 264


def test_a_filled_form_scanned_after_the_empty_one_keeps_the_layout(empty, buoc14):
    before = F.detect(empty)
    after = F.detect(buoc14, prior_of(empty))
    assert F.layout_same(before.components, after.components)
