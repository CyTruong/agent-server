"""formscan (scan_form, 2026-12-05): boxes found from the picture alone. The real form
is a native capture of Steel Office Sim's 受発注同時入力 (live 2026-12-05, 1286x725 with
the window frame and 24 px of screen around it): acceptance A1-A5 and A9 of
reports/THIET_KE_scan_form_2026-12-05.md, offline."""
from pathlib import Path

import cv2
import numpy as np
import pytest

import formscan as F

FIXTURE = Path(__file__).parent / "fixtures" / "steel_juhacchu_window.png"
CLIENT = (24, 54, 1262, 702)        # the client area in the fixture (below the title bar)


@pytest.fixture(scope="module")
def window():
    return cv2.imread(str(FIXTURE))


@pytest.fixture(scope="module")
def client(window):
    x0, y0, x1, y1 = CLIENT
    return window[y0:y1, x0:x1].copy()


@pytest.fixture(scope="module")
def scan(client):
    return F.detect(client)


def at(scan, x, y):
    """The smallest box at (x, y) of the client area."""
    hits = [c for c in scan.components
            if c.box[0] <= x < c.box[0] + c.box[2] and c.box[1] <= y < c.box[1] + c.box[3]]
    return min(hits, key=lambda c: c.box[2] * c.box[3]) if hits else None


# --- the window and its client area ----------------------------------------------

def test_the_window_frame_and_client_area_are_found_from_a_rough_box(window):
    gray = cv2.cvtColor(window, cv2.COLOR_BGR2GRAY)
    for rough in [(40, 40, 1240, 690), (5, 10, 1280, 715), (30, 30, 1255, 695)]:
        found = F.find_window(gray, rough)
        assert found["frame"] == (22, 22, 1264, 704)
        assert found["client"] == CLIENT          # inside the 1 px frame, below the title bar


def test_no_clear_frame_gives_none():
    flat = np.full((300, 400), 200, np.uint8)
    assert F.find_window(flat, (50, 50, 350, 250)) is None


# --- A1-A4: the head of the form --------------------------------------------------

def test_code_and_name_of_a_customer_are_two_boxes_on_one_row(scan):
    """A2: 得意先 / 納品先 - the code box left of the name box, both input_box."""
    for y in (104, 126):
        code, name = at(scan, 390, y), at(scan, 520, y)
        assert code.shape == name.shape == "input_box"
        assert code is not name and code.row == name.row
        assert code.box[0] + code.box[2] <= name.box[0]


def test_labels_are_filled_blocks_next_to_their_inputs(scan):
    label, code = at(scan, 300, 104), at(scan, 390, 104)
    assert label.shape == "filled_block" and label.row == code.row
    assert 0 <= code.box[0] - (label.box[0] + label.box[2]) <= 3


def test_option_buttons_are_not_inputs(scan):
    """A3: ミルシート - the value box '0' is an input; '0:不要' (selected, dark) and
    '1:必要' (white with a border, like an input) are not."""
    assert at(scan, 788, 126).shape == "input_box"
    assert at(scan, 828, 126).shape == "filled_block"
    assert at(scan, 885, 126).shape == "raised_button"


def test_a_date_field_is_one_box_with_its_calendar_button(scan):
    """A4: 受注日 (holding 2025 年 10 月 21 日) and an empty 指定納期 (年 月 日 shown)."""
    for x in (430, 850):
        box = at(scan, x, 82)
        assert box.shape == "input_box" and box.box[2] > 140
        assert box.inner == ["date_parts", "calendar_button"]
    # nothing else inside it (not three boxes for 年 / 月 / 日)
    inside = [c for c in scan.components if c is not at(scan, 430, 82)
              and F._contains(at(scan, 430, 82).box, c.box)]
    assert inside == []


def test_the_head_of_the_form_has_its_inputs(scan):
    """A1: the inputs of the rows above the table (受注NO ... 受渡条件 x2)."""
    head = [c for c in scan.components if c.shape == "input_box" and c.box[1] < 185]
    assert len(head) >= 25
    for x, y in [(130, 82), (430, 82), (850, 82), (1100, 82), (390, 104), (520, 104),
                 (800, 104), (1060, 104), (1150, 104), (390, 148), (520, 148),
                 (1150, 148), (1150, 170)]:
        assert at(scan, x, y).shape == "input_box", (x, y)


def test_the_foot_of_the_form_has_its_inputs(scan):
    """備考, 得意先備考1-3 (labels written as plain text, no block)."""
    for x in (300, 600, 900):
        box = at(scan, x, 600)
        assert box.shape == "input_box" and box.box[2] >= 250, x
    assert at(scan, 300, 528).shape == "input_box"


def test_the_toolbar_buttons_are_raised_buttons(scan):
    buttons = [c for c in scan.components if c.shape == "raised_button" and c.box[1] < 10]
    assert len(buttons) >= 20
    assert all(c.row == buttons[0].row for c in buttons)


# --- A5: the table ----------------------------------------------------------------------

def test_the_table_header_rows_and_cells(scan):
    assert len(scan.grids) == 1
    grid = scan.grids[0]
    hx, hy, hw, hh = grid["header"]["box"]
    assert hw > 1100 and 50 <= hh <= 62                      # three tiers of ~19 px
    assert len(grid["header"]["cells"]) >= 30
    rows = grid["rows"]
    assert [r["r"] for r in rows] == [0, 1, 2, 3, 4]       # 001-005 shown
    assert all(r["subs"] == 3 for r in rows[:4])
    assert rows[4].get("cut") is True                       # 005 is cut by the bottom
    assert grid["scroll"]["vertical"] is True


def test_no_grid_cell_lies_in_the_header(scan):
    hx, hy, hw, hh = scan.grids[0]["header"]["box"]
    cells = [c for c in scan.components if c.shape == "grid_cell"]
    assert cells and all(c.box[1] >= hy + hh for c in cells)
    assert all(c.grid["sub"] in (0, 1, 2) for c in cells)


def test_the_size_cell_has_four_parts(scan):
    """寸法 (sub-row 1 of the 商品名 column): four values split by 'X X X'."""
    parts = [c for c in scan.components if c.grid and c.grid["r"] == 0
             and c.grid["sub"] == 1 and c.grid["c"] == 2]
    assert len(parts) == 4
    assert [p.grid["part"] for p in parts] == [0, 1, 2, 3]


def test_the_scroll_bar_is_not_a_column(scan):
    grid = scan.grids[0]
    hx, _, hw, _ = grid["header"]["box"]
    cells = [c for c in scan.components if c.shape == "grid_cell"]
    assert max(c.box[0] + c.box[2] for c in cells) < hx + hw - 10


# --- A9: the same form, the same map ---------------------------------------------

def test_ids_rows_and_fingerprint_are_stable(client, scan):
    again = F.detect(client.copy())
    assert again.fingerprint == scan.fingerprint
    assert [(c.id, c.shape, c.box) for c in again.components] == \
        [(c.id, c.shape, c.box) for c in scan.components]


def test_ids_follow_reading_order(scan):
    keys = [(c.row, c.box[0]) for c in scan.components]
    assert keys == sorted(keys)
    assert [c.id for c in scan.components] == list(range(1, len(scan.components) + 1))


def test_the_fingerprint_ignores_where_the_window_is(window, scan):
    """The window 37 px further right and down: the same client area, the same map."""
    moved = cv2.copyMakeBorder(window, 37, 0, 37, 0, cv2.BORDER_REPLICATE)
    found = F.find_window(cv2.cvtColor(moved, cv2.COLOR_BGR2GRAY), (70, 70, 1290, 730))
    x0, y0, x1, y1 = found["client"]
    assert (x0 - 37, y0 - 37, x1 - 37, y1 - 37) == CLIENT
    assert F.detect(moved[y0:y1, x0:x1]).fingerprint == scan.fingerprint


def test_the_fingerprint_ignores_the_values(client, scan):
    typed = client.copy()
    x, y, w, h = at(scan, 130, 82).box                 # 受注NO: '12345' typed
    cv2.putText(typed, "12345", (x + 4, y + h - 5), cv2.FONT_HERSHEY_PLAIN, 1.0, (0, 0, 0), 1)
    assert F.detect(typed).fingerprint == scan.fingerprint


@pytest.mark.parametrize("name, y", [("steel_juhacchu_client_caret.png", 104),    # 得意先
                                     ("steel_juhacchu_client_caret2.png", 126)])  # 納品先
def test_the_field_with_the_caret_and_its_text_selected_is_still_a_box(scan, name, y):
    """Live 2026-12-05: after Enter the caret moved to the next field - blue border,
    cream inside, its value selected (white on a blue block) - and the field was lost:
    the block's edges made lines inside it. The fixtures are those client areas,
    captured live; the same form, so the same fingerprint as the first capture."""
    caret = F.detect(cv2.imread(str(FIXTURE.parent / name)))
    code = at(caret, 390, y)
    assert code.shape == "input_box" and code.box == at(scan, 390, y).box
    assert not [c for c in caret.components if c is not code
                and F._contains(code.box, c.box)]                  # the selection is no box
    assert caret.fingerprint == scan.fingerprint


def test_only_a_selection_is_painted_over(client):
    """Labels, toggles, coloured text in the table and the window's icon stay."""
    gray = cv2.cvtColor(client, cv2.COLOR_BGR2GRAY)
    assert F._erase_selections(client, gray) is client


def test_soft_match_keeps_ids_when_a_box_or_two_differ(scan):
    old = scan.components
    new = [F.Component(c.shape, c.box, c.row, c.id, list(c.look), list(c.inner), c.grid)
           for c in old if c.id != 30]                     # one box not found this time
    new.append(F.Component("text_run", (5, 640, 30, 10)))  # one new
    F.number(new)
    assert F.layout_same(old, new)
    F.keep_ids(old, new)
    by_box = {c.box: c.id for c in old}
    assert all(by_box[c.box] == c.id for c in new if c.box in by_box)
    assert new[-1].id == max(c.id for c in old) + 1
    assert len({c.id for c in new}) == len(new)


def test_another_form_is_not_the_same_layout(scan):
    other = [F.Component(c.shape, (c.box[0] + 30, c.box[1], c.box[2], c.box[3]), c.row, c.id)
             for c in scan.components]
    assert not F.layout_same(scan.components, other)


# --- errors -----------------------------------------------------------------------------

@pytest.mark.parametrize("img", [np.full((200, 300, 3), 240, np.uint8),
                                 np.full((20, 20, 3), 0, np.uint8)])
def test_an_empty_window_cannot_be_scanned(img):
    with pytest.raises(F.ScanError):
        F.detect(img)


def test_an_unreadable_picture_cannot_be_scanned():
    with pytest.raises(F.ScanError):
        F.detect(b"not an image")


def test_a_check_box_is_a_small_square():
    img = np.full((120, 200, 3), 240, np.uint8)
    cv2.rectangle(img, (20, 20), (32, 32), (120, 120, 120), 1)       # 13 px check box
    cv2.rectangle(img, (21, 21), (31, 31), (255, 255, 255), -1)
    cv2.rectangle(img, (60, 18), (180, 37), (160, 160, 160), 1)       # an input
    cv2.rectangle(img, (61, 19), (179, 36), (255, 255, 255), -1)
    shapes = sorted(c.shape for c in F.detect(img).components)
    assert shapes == ["input_box", "small_square"]


# --- finding the window again, checking a box ------------------------------------------

def test_locate_finds_the_scanned_window_on_a_scaled_screenshot(client):
    k = 1280 / 1920
    thumb = cv2.resize(cv2.cvtColor(client, cv2.COLOR_BGR2GRAY), None, fx=k, fy=k,
                       interpolation=cv2.INTER_AREA)
    screen = np.full((720, 1280), 120, np.uint8)
    screen[50:50 + thumb.shape[0], 200:200 + thumb.shape[1]] = thumb
    x, y, score = F.locate(screen, thumb, (180, 70))
    assert (x, y) == (200, 50) and score > 0.95
    assert F.locate(np.full((720, 1280), 120, np.uint8), thumb) is None


def _patch(img, box, pad):
    x, y, w, h = box
    return cv2.cvtColor(img[y - pad:y + h + pad, x - pad:x + w + pad], cv2.COLOR_BGR2GRAY)


def test_a_box_that_did_not_change_is_verified_and_its_shift_measured(client, scan):
    box = at(scan, 390, 104).box
    old = _patch(client, box, 8)
    ok, dx, dy, score = F.verify_patch(old, _patch(client, box, 14))
    assert ok and (dx, dy) == (0, 0) and score > 0.95
    moved = (box[0] + 3, box[1] - 2, box[2], box[3])        # the capture 3 px off
    ok, dx, dy, _ = F.verify_patch(old, _patch(client, moved, 14))
    assert ok and (dx, dy) == (-3, 2)


def test_a_value_typed_in_the_box_does_not_make_it_stale(client, scan):
    comp = at(scan, 390, 104)
    x, y, w, h = comp.box
    typed = client.copy()
    cv2.rectangle(typed, (x + 3, y + 4), (x + 50, y + h - 5), (0, 0, 0), -1)
    ignore = np.zeros((h + 16, w + 16), np.uint8)
    ignore[9:9 + h - 2, 9:9 + w - 2] = 1
    ok, *_ = F.verify_patch(_patch(client, comp.box, 8), _patch(typed, comp.box, 14), ignore)
    assert ok


def test_a_covered_box_is_stale(client, scan):
    comp = at(scan, 390, 104)
    covered = client.copy()
    x, y, w, h = comp.box
    cv2.rectangle(covered, (x - 30, y - 20), (x + w + 30, y + h + 20), (230, 230, 230), -1)
    cv2.putText(covered, "OK", (x, y + 12), cv2.FONT_HERSHEY_PLAIN, 1.0, (0, 0, 0), 1)
    ok, *_ = F.verify_patch(_patch(client, comp.box, 8), _patch(covered, comp.box, 14))
    assert not ok


def test_form_changes_leave_out_the_box_and_borders():
    a = np.full((300, 400), 240, np.uint8)
    b = a.copy()
    b[50:60, 50:90] = 0                                     # inside the box acted on
    assert F.form_changes(a, b, (0, 0, 400, 300), [(45, 45, 100, 65)], []) is None
    b[100, 200:260] = 90                                    # a focus border moving
    assert F.form_changes(a, b, (0, 0, 400, 300), [(45, 45, 100, 65)],
                          [(200, 100, 260, 120)]) is None
    b[150:170, 300:301] = 0                                  # a caret
    assert F.form_changes(a, b, (0, 0, 400, 300), [(45, 45, 100, 65)],
                          [(200, 100, 260, 120)]) is None
    b[200:215, 100:160] = 0                                  # another field filled in
    assert F.form_changes(a, b, (0, 0, 400, 300), [(45, 45, 100, 65)],
                          [(200, 100, 260, 120)]) == (100, 200, 160, 215)


def test_the_debug_picture_is_a_png(client, scan):
    assert F.debug_image(client, scan)[:4] == bytes([0x89]) + b"PNG"
