"""0.6.7 (2026-12-10): `scroll` - the mouse wheel over a cell of a table
(report/2026-12-10_cuon_bang: the 明細 table of 受発注同時入力 shows 4 rows, a slip
can have 28). The mouse goes to the middle of target.component, the wheel turns
options.steps notches; no click, no key, no window raised."""
import pytest

from config import INPUT_TOOLS
from executor.protocol import SKILLS, parse_operation
from test_scan_form import ENTRY, component_op, env, run, scan_op, VALIDATOR  # noqa: F401
from test_report_2026_12_08 import inside, moves
from fakes import assert_valid, op


def table_cell(form):
    """A cell of the form's first table (any box with a grid), else skip."""
    cells = [c for c in form["components"] if c.get("grid")]
    if not cells:
        pytest.skip("the fixture's scan has no table cell")
    return cells[0]


def scroll_op(form, comp, way="down", **kw):
    return component_op("scroll", form, comp, value=way, capture=kw.pop("capture", "after"), **kw)


def wheel(pc):
    return [a for t, a in pc.calls if t == "scroll"]


def test_scroll_is_announced_and_valid_by_the_schema():
    assert "scroll" in SKILLS
    msg = op("scroll", id="s", value="down", options={"steps": 1},
             target={"description": "the table", "window": ENTRY,
                     "component": {"map_id": "m1", "id": 3, "box": [5, 302, 63, 19]}})
    assert_valid(VALIDATOR, msg)
    assert list(VALIDATOR.iter_errors({**msg, "value": "left"}))
    assert parse_operation(msg).component is not None


@pytest.mark.parametrize("way, steps, amount", [("down", None, -1), ("up", 3, 3), ("down", 20, -20)])
def test_scroll_turns_the_wheel_over_the_cell_and_clicks_nothing(env, way, steps, amount):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cell = table_cell(form)
    pc.calls.clear()
    kw = {"options": {"steps": steps}} if steps else {}
    out = run(actions, scroll_op(form, cell, way, **kw))
    assert out.status == "ok", out.error
    assert wheel(pc) == [{"amount": amount}]
    assert [t for t, _ in pc.inputs()] == ["scroll"]          # no click, no key
    origin = screen.client_origin()
    x, y, w, h = cell["box"]
    assert out.point == {"x": origin[0] + x + w // 2, "y": origin[1] + y + h // 2}
    # the wheel went out with the mouse on the cell; then the mouse left it
    names = [t for t, _ in pc.calls if t in ("move", "scroll")]
    assert names[names.index("scroll") - 1] == "move"
    assert moves(pc)[names.index("scroll") - 1] == out.point
    last = moves(pc)[-1]
    if len(moves(pc)) > 1:
        assert not inside(cell["box"], origin, (last["x"], last["y"]), pad=0)
    assert actions.d.touched
    assert out.form_changed is False             # the fake screen does not scroll
    assert out.frame_after is not None


@pytest.mark.parametrize("msg_kw, code", [
    ({"value": "left"}, "value"),
    ({"value": None}, "value"),
    ({"value": "down", "options": {"steps": 0}}, "options"),
    ({"value": "down", "options": {"steps": 21}}, "options"),
    ({"value": "down", "options": {"steps": 1.5}}, "options"),
    ({"value": "down", "options": {"steps": True}}, "options"),
])
def test_bad_scroll_touches_nothing(env, msg_kw, code):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cell = table_cell(form)
    pc.calls.clear()
    out = run(actions, component_op("scroll", form, cell, **msg_kw))
    assert out.status == "failed" and out.error["code"] == code
    assert pc.inputs() == [] and moves(pc) == []


def test_scroll_needs_a_component(env):
    pc, models, screen, actions, _ = env
    out = run(actions, op("scroll", id="s", value="down",
                          target={"description": "the table", "window": ENTRY}))
    assert out.status == "failed" and out.error["code"] == "missing_target"
    assert pc.inputs() == []


def test_scroll_on_a_window_moved_away_is_map_stale(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cell = table_cell(form)
    screen.covers.append((0, 0, 1920, 1080))     # the window is no longer to be seen
    pc.calls.clear()
    out = run(actions, scroll_op(form, cell))
    assert out.status in ("not_found", "wrong_window"), out.error
    assert pc.inputs() == []
    assert "scroll" in INPUT_TOOLS


def test_a_table_that_moves_is_form_changed_and_needs_no_model(env):
    """The wheel redraws the table only: form_changed true, changed_box inside the
    table, and the window is not read again by the model (an expected change)."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    cell = table_cell(form)
    grid = next(g for g in form["grids"] if g["id"] == cell["grid"]["id"])
    gx, gy, gw, gh = grid["box"]
    ox, oy = screen.client_origin()
    plain = pc.on_input

    def on_input(tool, args):
        plain(tool, args)
        if tool == "scroll":       # rows drawn elsewhere: a grey band across the table body
            screen.covers.append((ox + gx + 10, oy + gy + gh // 2, ox + gx + gw - 10,
                                  oy + gy + gh // 2 + 12))
    pc.on_input = on_input
    pc.calls.clear()
    asked = len(models.calls)
    out = run(actions, scroll_op(form, cell, "down"))
    assert out.status == "ok", out.error
    assert out.form_changed is True
    x, y, w, h = out.changed_box
    assert gx - 6 <= x and x + w <= gx + gw + 6 and gy - 6 <= y and y + h <= gy + gh + 6
    assert len(models.calls) == asked, models.calls[asked:]
    assert out.dialogs == []
