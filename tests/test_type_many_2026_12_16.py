"""0.7.0 (2026-12-16): less time per cell.

A. The title bar of a map's window, pixel for pixel the one checked natively last
   time on the screenshot already taken, is not captured again (run 81674a23: 3-4
   captures of it per `type`, 0.4 s each; the bar was identical on 58/59 shots).
B. `type_many`: several boxes of one map typed into in one operation, each checked
   as `type` checks it; stops on a dialog, another window, a table that moved, or a
   box named in stop_if_changed; the form scanned again at the end."""
import asyncio
from pathlib import Path

import cv2
import numpy as np
import pytest

import formscan
from executor import actions as actions_mod
from executor.actions import same_strip
from executor.protocol import SKILLS, parse_operation
from fakes import assert_valid, op
from test_scan_form import (CLIENT, ENTRY, FRAME, VALIDATOR, _session, comp_at, env,  # noqa: F401
                            run, scan_op, window_prompts)

FIX = Path(__file__).parent / "fixtures"
CELLS_AT = [(390, 104), (390, 126), (390, 148)]   # 得意先 / 納品先 / 保管場所 codes (client px)


def many_op(form, cells, **options):
    return op("type_many", id=options.pop("id", "m1"), capture="after",
              target={"description": "header codes of 受発注同時入力", "window": ENTRY},
              options={"map_id": form["map_id"], "cells": cells, **options})


def cell(form, at, value, **kw):
    c = comp_at(form, *at)
    return {"id": c["id"], "box": c["box"], "value": value, **kw}


def bar_captures(pc, screen):
    """Native captures of the title bar of the window (its row, full width)."""
    top = screen.at[1] + FRAME[1]
    return [a["region"] for t, a in pc.calls if t == "screenshot" and a.get("region")
            and abs(a["region"][1] + 3 - (top + 1)) <= 2 and a["region"][3] < 40]


# --- A: the title bar off the screenshot -----------------------------------------------

def test_an_active_and_a_greyed_title_are_not_the_same_strip():
    """The 1280x720 screenshots of the reports: 受発注同時入力 active (run 9) and behind
    「更新」 (run 10). Its title text: darkest 0 vs 137."""
    active = cv2.imread(str(FIX / "steel_run9_juhacchu_active.jpg"), 0)[38:53, 307:397]
    greyed = cv2.imread(str(FIX / "steel_run10_koshin_wait.jpg"), 0)[25:40, 292:382]
    assert same_strip(active, active.copy())
    assert not same_strip(active, greyed)
    noisy = np.clip(active.astype(int) + np.random.default_rng(1).integers(-3, 4, active.shape),
                    0, 255).astype(np.uint8)
    assert same_strip(active, noisy)                         # JPEG noise is no change


def test_the_same_bar_is_not_captured_again(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CELLS_AT[0])
    from test_scan_form import component_op
    out = run(actions, component_op("read", form, code))
    assert out.status == "ok"
    first = len(bar_captures(pc, screen))
    pc.calls.clear()
    out = run(actions, component_op("read", form, code, id="r2"))
    assert out.status == "ok" and out.window_source == "template"
    assert first >= 1 and bar_captures(pc, screen) == []


def test_a_greyed_bar_after_a_good_look_is_looked_at_again(env):
    """The bar learnt as active, then greyed (another window active): the strip on
    the screenshot differs, the bar is captured, its contrast fails, the model looks."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    from test_scan_form import component_op
    run(actions, component_op("read", form, comp_at(form, *CELLS_AT[0])))
    asked = window_prompts(models)
    bar = screen.window[FRAME[1] + 1:CLIENT[1], FRAME[0] + 2:FRAME[2] - 2]
    bar[bar < 100] = 160
    pc.calls.clear()
    run(actions, component_op("read", form, comp_at(form, *CELLS_AT[0]), id="r3"))
    assert window_prompts(models) > asked
    assert bar_captures(pc, screen)


# --- B: type_many --------------------------------------------------------------------------

def test_type_many_is_announced():
    assert "type_many" in SKILLS


def test_cells_are_typed_in_order_with_one_look_at_the_end(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cells = [cell(form, CELLS_AT[0], "00000402", after_typing="enter"),
             cell(form, CELLS_AT[1], "00000065", after_typing="enter"),
             cell(form, CELLS_AT[2], "00000003")]
    pc.calls.clear()
    out = run(actions, many_op(form, cells))
    assert out.status == "ok", out.error
    assert pc.typed() == "00000402" + "00000065" + "00000003"
    assert [c["status"] for c in out.cells] == ["done"] * 3 and out.cells_done == 3
    assert out.cells_stop is None
    assert sorted(out.cell_pngs) == [0, 1, 2]
    clicks = [a for t, a in pc.inputs() if t == "click"]
    assert len(clicks) == 3 and len({(c["x"], c["y"]) for c in clicks}) == 3
    keys = [a.get("name") for t, a in pc.inputs() if t == "key"]
    assert keys == ["enter", "enter"]
    assert out.form is None                     # nothing changed outside the cells: no scan


def test_the_result_is_valid_and_carries_each_cells_picture(env):
    pc, models, screen, actions, _ = env
    uploads = []
    session = _session(actions, uploads)
    form = run(actions, scan_op()).form
    msg = many_op(form, [cell(form, CELLS_AT[0], "1"), cell(form, CELLS_AT[1], "2")], id="m9")
    out = run(actions, msg)
    res = asyncio.run(session._result(parse_operation(msg), out, 900, upload=True))
    assert_valid(VALIDATOR, res)
    assert res["cells_done"] == 2 and res["cells_stop"] is None
    assert all(c["field_shot"] for c in res["cells"])
    assert [r for r, i in uploads if i == "m9"].count("field") == 2


def test_a_change_outside_the_cells_sends_the_form_again(env):
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    name = comp_at(form, 520, 104)

    def fill_name():
        x, y, w, h = name["box"]
        cx, cy = CLIENT[0] + x, CLIENT[1] + y
        cv2.rectangle(screen.window, (cx + 4, cy + 5), (cx + 90, cy + h - 6), (90, 40, 0), -1)
    hooks.append(fill_name)
    out = run(actions, many_op(form, [cell(form, CELLS_AT[0], "00000402")]))
    assert out.status == "ok", out.error
    assert out.cells[0]["form_changed"] is True and out.form_changed is True
    assert out.form is not None and out.form["map_id"] == form["map_id"]
    assert out.form_png is not None


def test_rescan_never_sends_no_form(env):
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    hooks.append(lambda: cv2.rectangle(screen.window, (600, 140), (700, 150), (0, 0, 0), -1))
    out = run(actions, many_op(form, [cell(form, CELLS_AT[0], "1")], rescan="never"))
    assert out.status == "ok" and out.form is None


def test_a_box_of_stop_if_changed_stops_the_cells(env):
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    name = comp_at(form, 520, 104)

    def fill_name():
        x, y, w, h = name["box"]
        cx, cy = CLIENT[0] + x, CLIENT[1] + y
        cv2.rectangle(screen.window, (cx + 4, cy + 5), (cx + 90, cy + h - 6), (90, 40, 0), -1)
    hooks.append(fill_name)
    cells = [cell(form, CELLS_AT[0], "00000402"), cell(form, CELLS_AT[1], "00000065")]
    out = run(actions, many_op(form, cells, stop_if_changed=[name["id"]]))
    assert out.status == "ok"
    assert out.cells_stop == {"at": 1, "reason": "watched_changed"}
    assert [c["status"] for c in out.cells] == ["done", "not_done"]
    assert pc.typed() == "00000402" and out.form is not None


def test_a_table_that_scrolled_by_itself_stops_the_cells(env):
    """Run 2026-12-11: the 明細 table moved 116 px after Enter. The next box of the
    map may then hold another row: nothing more is typed, the form is scanned again."""
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    g = form["grids"][0]
    hx, hy, hw, hh = g["header"]["box"]
    x, y, w, h = g["box"]
    body = (CLIENT[1] + hy + hh, CLIENT[1] + y + h)
    first = comp_at(form, 120, hy + hh + 8)
    second = comp_at(form, 120, hy + hh + 8 + 58)

    def scroll():
        if pc.typed().endswith("A1"):
            top, bottom = body
            part = screen.window[top:bottom, CLIENT[0] + x:CLIENT[0] + x + w]
            part[:] = np.roll(part, -40, axis=0)
    hooks.append(scroll)
    cells = [{"id": first["id"], "value": "A1", "after_typing": "enter"},
             {"id": second["id"], "value": "B2"}]
    out = run(actions, many_op(form, cells))
    assert out.status == "ok", out.error
    assert out.cells_stop == {"at": 1, "reason": "table_moved"}
    assert pc.typed() == "A1" and out.form is not None


def test_a_dialog_after_a_cell_stops_before_the_next_input(env):
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form

    def dialog():
        # a message box takes the focus: Windows greys the form's own title
        bar = screen.window[FRAME[1] + 1:CLIENT[1], FRAME[0] + 2:FRAME[2] - 2]
        bar[bar < 100] = 160
        screen.covers.append((700, 400, 1100, 600))
        models.title, models.win_box = "確認", [365, 370, 573, 556]
        models.choice = '{"title": "確認", "choice": 1}'
        models.dialog_body = '{"noi_dung": "コードがありません", "nut": ["OK"]}'
    hooks.append(dialog)
    cells = [cell(form, CELLS_AT[0], "99999999", after_typing="enter"),
             cell(form, CELLS_AT[1], "00000065")]
    out = run(actions, many_op(form, cells))
    assert out.cells_stop == {"at": 1, "reason": "dialog"}, (out.status, out.error, out.cells_stop)
    assert out.dialogs and pc.typed() == "99999999"
    assert out.form is None                      # not scanned with a dialog in front
    assert [c["status"] for c in out.cells] == ["done", "not_done"]


def test_an_error_in_a_cell_reports_the_cells_done(env, monkeypatch):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    spread = iter([0, 40])
    monkeypatch.setattr(actions_mod.Actions, "_spread", lambda self, a, b, sx, sy: next(spread))
    cells = [cell(form, CELLS_AT[0], "1"), cell(form, CELLS_AT[1], "2"), cell(form, CELLS_AT[2], "3")]
    out = run(actions, many_op(form, cells))
    assert out.status == "failed" and out.error["code"] == "select_all_spread"
    assert [c["status"] for c in out.cells] == ["done", "failed", "not_done"]
    assert out.cells_stop == {"at": 1, "reason": "error"} and out.cells_done == 1
    assert pc.typed() == "1"


@pytest.mark.parametrize("change, code", [
    (lambda cs, f: cs.append(dict(cs[0])), "options"),                       # a box twice
    (lambda cs, f: cs[1].update(id=99999), "no_such_component"),
    (lambda cs, f: cs[1].update(value=5), "value"),
    (lambda cs, f: cs[1].update(value="a\nb"), "multiline"),
    (lambda cs, f: cs[1].update(after_typing="esc"), "options"),
    (lambda cs, f: cs.clear(), "options"),
])
def test_a_wrong_cell_is_refused_before_anything(env, change, code):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cells = [cell(form, CELLS_AT[0], "1"), cell(form, CELLS_AT[1], "2")]
    change(cells, form)
    pc.calls.clear()
    out = run(actions, many_op(form, cells))
    assert out.error and out.error["code"] == code
    assert pc.inputs() == []


def test_vertical_shift_on_the_scroll_of_run_2026_12_10():
    """The 明細 body before / after one notch (80 px natively); a value filled in
    (run 1 step 14) is no move."""
    a = cv2.imread(str(FIX / "steel_run20261210_before_scroll.png"), 0)
    b = cv2.imread(str(FIX / "steel_run20261210_scrolled.png"), 0)
    body = (5, 246, 1233, 515)
    assert formscan.vertical_shift(a, b, body, 160) == -80
    assert formscan.vertical_shift(b, a, body, 160) == 80
    assert formscan.vertical_shift(a, a, body, 160) == 0
    k = 2 / 3                                            # as on a 1280x720 screenshot
    sa, sb = (cv2.resize(i, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) for i in (a, b))
    assert formscan.vertical_shift(sa, sb, tuple(round(v * k) for v in body), 107) != 0
    c = cv2.imread(str(FIX / "steel_run1_buoc13_selection_in_table.png"), 0)
    d = cv2.imread(str(FIX / "steel_run1_buoc14_sunpo_filled.png"), 0)
    assert formscan.vertical_shift(c, d, (5, 246, 1233, 515), 160) == 0
