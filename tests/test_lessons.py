"""Learning where to press a box from the operations themselves (0.6.0, 2026-12-06,
docs/linux-agent-screen-profile-design.md §6.3 + §7): one press per operation; a
press that missed (Ctrl+A spread, prev_ok false, the same value sent again) moves
the next operation on that place to another point inside the box. And the sub-rows
of 行摘要 merged into one cell (AgentOffice test1 step 20)."""
import cv2
import pytest

import formscan as F
from executor import actions as actions_mod
from executor import lessons as L
from fakes import assert_valid
from test_scan_form import (CLIENT, VALIDATOR, _session, comp_at, component_op, env,  # noqa: F401
                            run, scan_op)
from executor.protocol import parse_operation
import asyncio

GYO = (1013, 246, 202, 18)          # 行摘要, row 1, upper sub-row as 0.5.1 cut it


# --- C1: one cell for the sub-rows of 行摘要 ---------------------------------------------

def test_the_sub_rows_of_a_column_with_no_line_between_are_one_cell():
    scan = F.detect(cv2.imread("tests/fixtures/steel_juhacchu_client_caret.png"))
    cells = {(k.grid["r"], k.grid["c"], k.grid["sub"], k.grid["part"]): k
             for k in scan.components if k.grid}
    top = cells[(0, 10, 0, 0)]
    assert top.box == (1013, 246, 202, 37) and top.grid["subs"] == [0, 1]
    assert (0, 10, 1, 0) not in cells                         # no lower half any more
    assert 255 <= top.box[1] + top.box[3] // 2 <= 274        # the middle in the text area
    assert all(cells[(r, 10, 0, 0)].grid["subs"] == [0, 1] for r in range(4))
    assert any("gộp dòng con 0-1" in n for n in scan.notes)


def test_columns_with_their_lines_are_not_merged():
    scan = F.detect(cv2.imread("tests/fixtures/steel_run1_buoc14_sunpo_filled.png"))
    merged = {k.grid["c"] for k in scan.components if k.grid and "subs" in k.grid}
    assert merged == {10}
    cells = {(k.grid["r"], k.grid["c"], k.grid["sub"], k.grid["part"]) for k in scan.components
             if k.grid}
    assert {(0, 1, 0, 0), (0, 1, 1, 0), (0, 1, 2, 0)} <= cells           # 商品/ロットNO/注文NO
    assert {(0, 2, 1, p) for p in range(4)} <= cells                     # 寸法: 4 parts


# --- the points of a box -------------------------------------------------------------------

def test_the_other_points_stay_inside_the_box():
    for box in [GYO, (69, 246, 103, 18), (1013, 246, 202, 37), (777, 116, 22, 20)]:
        x, y, w, h = box
        for fx, fy in L.candidates(box):
            dx, dy = L.offset(box, fx, fy)
            assert 0 <= dx < w and 0 <= dy < h
            if (fx, fy) != (0.5, 0.5):
                assert L.INSET <= dx and L.INSET <= dy <= h - 1 - L.INSET
                if w >= L.AVOID_FROM_W:
                    assert dx <= w - 1 - L.INSET - L.AVOID_RIGHT
    assert L.offset(GYO, 0.5, 0.5) == (101, 9)              # the middle as before
    assert GYO[1] + L.offset(GYO, *L.candidates(GYO)[1])[1] == 259   # inside 255-274


def key_of(entry="E"):
    comp = F.Component("grid_cell", GYO, grid={"id": "g1", "r": 1, "c": 10, "sub": 0, "part": 0})
    return L.place_key(entry, comp, [{"id": "g1", "header": {"box": [5, 189, 1228, 57]}}])


def test_a_miss_moves_the_next_press_and_a_hit_is_kept():
    m, key = L.Lessons(), key_of()
    fx, fy, why = m.choose(key, GYO, 1, "h", None)
    assert (fx, fy, why) == (0.5, 0.5, "")
    assert "trượt" in m.outcome(key, GYO, fx, fy, 1, "h", ok=False, missed=True)
    fx, fy, why = m.choose(key, GYO, 1, "h", None)            # AgentOffice tries again
    assert (fx, fy) == L.candidates(GYO)[1] and "điểm khác" in why
    m.outcome(key, GYO, fx, fy, 1, "h", ok=True, missed=False)
    assert m.choose(key, GYO, 2, "k", None)[:2] == (fx, fy)  # the next row: the same column


def test_other_ends_teach_nothing():
    m, key = L.Lessons(), key_of()
    m.choose(key, GYO, 1, "h", None)
    m.outcome(key, GYO, 0.5, 0.5, 1, "h", ok=False, missed=False)     # map_stale, timeout...
    assert m.choose(key, GYO, 1, "h", None)[:2] == (0.5, 0.5)


def test_prev_ok_false_drops_the_point_that_went_wrong():
    m, key = L.Lessons(), key_of()
    m.choose(key, GYO, 1, "h", None)
    m.outcome(key, GYO, 0.5, 0.5, 1, "h", ok=True, missed=False)
    fx, fy, why = m.choose(key, GYO, 1, "h", False)
    assert (fx, fy) != (0.5, 0.5) and "prev_ok" in why


@pytest.mark.parametrize("how", ["prev_ok", "spread"])
def test_a_sure_miss_outweighs_hits_before(how):
    """Live 2026-12-06: the middle of 行摘要 hit 3 times (rows 1, 2, 2 again), then
    prev_ok false still pressed the middle. A sure miss is the latest word on it."""
    m, key = L.Lessons(), key_of()
    for row, vh in [(1, "a"), (2, "b"), (2, "c")]:
        fx, fy, _ = m.choose(key, GYO, row, vh, None)
        m.outcome(key, GYO, fx, fy, row, vh, ok=True, missed=False)
    if how == "prev_ok":
        fx, fy, why = m.choose(key, GYO, 2, "d", False)
    else:
        fx, fy, _ = m.choose(key, GYO, 3, "d", None)
        m.outcome(key, GYO, fx, fy, 3, "d", ok=False, missed=True)
        fx, fy, why = m.choose(key, GYO, 3, "d", None)
    assert (fx, fy) == L.candidates(GYO)[1]
    m.outcome(key, GYO, fx, fy, 3, "d", ok=True, missed=False)
    assert m.choose(key, GYO, 4, "e", None)[:2] == (fx, fy)      # the next row: the new point


def test_the_same_value_again_twice_drops_the_point():
    m, key = L.Lessons(), key_of()
    for _ in range(2):
        fx, fy, _ = m.choose(key, GYO, 1, "h", None)
        assert (fx, fy) == (0.5, 0.5)                          # once is not enough
        m.outcome(key, GYO, fx, fy, 1, "h", ok=True, missed=False)
    fx, fy, why = m.choose(key, GYO, 1, "h", None)
    assert (fx, fy) != (0.5, 0.5) and "gửi lại" in why


def test_another_value_or_row_is_no_retry():
    m, key = L.Lessons(), key_of()
    for row, vh in [(1, "a"), (1, "b"), (2, "b"), (3, "b")]:
        fx, fy, why = m.choose(key, GYO, row, vh, None)
        assert (fx, fy, why) == (0.5, 0.5, "điểm đã trúng trước đây" if why else "")
        m.outcome(key, GYO, fx, fy, row, vh, ok=True, missed=False)


def test_places_are_kept_apart():
    a = key_of("受発注*入力*")
    assert a != key_of("other window")
    box = F.Component("input_box", (377, 50, 64, 20))
    k = L.place_key("E", box, [])
    m = L.Lessons()
    m.choose(k, box.box, None, "h", None)
    m.outcome(k, box.box, 0.5, 0.5, None, "h", ok=False, missed=True)
    assert m.choose(k, (379, 51, 64, 20), None, "h", None)[:2] != (0.5, 0.5)   # moved 2 px
    assert m.choose(k, (600, 50, 64, 20), None, "h", None)[:2] == (0.5, 0.5)   # another box


# --- through the executor --------------------------------------------------------------------

def gyo_cell(form, r):
    return next(c for c in form["components"] if (c.get("grid") or {}).get("c") == 10
                and c["grid"]["r"] == r and c["grid"]["sub"] == 0)


def test_the_merged_cell_comes_back_in_the_form_and_is_valid(env):
    pc, models, screen, actions, _ = env
    session = _session(actions, [])
    msg = scan_op()
    out = run(actions, msg)
    res = asyncio.run(session._result(parse_operation(msg), out, 900, upload=True))
    assert_valid(VALIDATOR, res)
    cell = gyo_cell(res["form"], 0)
    assert cell["grid"]["subs"] == [0, 1] and cell["box"][3] == 37


def test_a_retry_after_select_all_spread_presses_another_point(env, monkeypatch):
    """Step 20 replayed on an unmerged cell: the middle of the upper half misses (Ctrl+A
    spreads), AgentOffice sends the same operation again -> a lower point of the same
    box; the next row of the column is pressed there at once."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cell = comp_at(form, 69 + 50, 246 + 9)                     # 商品, row 1: a one-line cell
    ox, oy = screen.client_origin()
    x, y, w, h = cell["box"]
    middle = (ox + x + w // 2, oy + y + h // 2)
    monkeypatch.setattr(actions_mod.Actions, "_spread",
                        lambda self, a, b, sx, sy: 40 if (sx, sy) == middle else 0)
    out = run(actions, component_op("type", form, cell, value="x"))
    assert out.error["code"] == "select_all_spread" and pc.typed() == ""
    out = run(actions, component_op("type", form, cell, value="x", id="t2"))
    assert out.status == "ok", out.error
    click = (out.point["x"], out.point["y"])
    assert click != middle
    assert ox + x <= click[0] < ox + x + w and oy + y <= click[1] < oy + y + h
    nxt = next(c for c in form["components"] if c.get("grid") == dict(cell["grid"], r=1))
    out = run(actions, component_op("type", form, nxt, value="y", id="t3"))
    nx, ny, nw, nh = nxt["box"]
    assert out.status == "ok" and out.point["y"] - (oy + ny) == click[1] - (oy + y)


def test_prev_ok_must_be_a_boolean(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    out = run(actions, component_op("type", form, gyo_cell(form, 0), value="x",
                                    options={"prev_ok": "no"}))
    assert out.status == "failed" and out.error["code"] == "options" and pc.inputs() == []


def test_a_click_or_read_is_not_moved(env, monkeypatch):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cell = gyo_cell(form, 0)
    ox, oy = screen.client_origin()
    x, y, w, h = cell["box"]
    out = run(actions, component_op("click", form, cell, options={"prev_ok": False}))
    assert (out.point["x"], out.point["y"]) == (ox + x + w // 2, oy + y + h // 2)
