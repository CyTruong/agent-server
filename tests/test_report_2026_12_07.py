"""0.6.3 (2026-12-07): run 9 of AgentOffice (report/2026-12-07_f10_cua_so_truoc).

`key` F10 in 受発注同時入力 timed out three times: the model named the greyed menu
window as the one in front (whole-screen reading), its bar measured greyed (140),
the model then named 受発注同時入力 rightly - but that bar too measured under
ACTIVE_CONTRAST (174: Windows 11's small active title), so the first pick stayed.
Now the two bars are compared; a `key` after scan_form knows its window by the map;
bringing a window up gives up with wrong_window before timeout_s; a title bar read
back is read from its left end and a reading like no window's name is not quoted.

The screenshot is the report's own (1280x720 JPEG; the native captures that enlarged
to 1920x1080) and ACTIVE_CONTRAST stays 200, as on the server."""
import asyncio
import json
import time

import pytest

from executor import actions as actions_mod
from executor.actions import ActionStop
from executor.protocol import parse_operation
from test_report_2026_12_06 import STEEL, b1000, choice, run_steel, steel  # noqa: F401
from test_scan_form import ENTRY, env, run, scan_op, window_prompts  # noqa: F401
from fakes import op

RUN9 = "steel_run9_juhacchu_active.jpg"
MENU_TITLE = "Steel Office Sim Ver 0.1 (研修用シミュレーター)"
MENU = [6, 31, 215, 954]                # the model's boxes at 1920 (run 9, 0..1000)
JUHACCHU = [225, 48, 873, 679]


def juhacchu_answer():
    return json.dumps({"tieu_de": "受発注同時入力", "ung_dung": "Steel Office Sim",
                       "bbox_2d": JUHACCHU}, ensure_ascii=False)


def f10():
    return op("key", id="k", value="f10",
              target={"description": "行複写（F10）", "window": "受発注*入力*"})


def test_f10_goes_to_the_active_window_when_the_model_names_the_greyed_menu(steel, capsys):
    """01:31:14 replayed: the model names the menu (greyed), then 受発注同時入力. Its
    title is far stronger than the menu's though under 200: it is the window in front,
    F10 is sent at once - no title bar clicked."""
    pc, models, actions = steel(RUN9, active=200)
    models.windows = [(MENU_TITLE, MENU)]
    models.inactive = juhacchu_answer()
    models.choice = choice("受発注同時入力")
    out = run_steel(actions, f10())
    assert out.status == "ok", out.error
    assert [t for t, _ in pc.inputs()] == ["hotkey"]
    assert out.window_entry == "受発注*入力*"
    assert "đậm hơn rõ rệt" in capsys.readouterr().out


def test_the_window_named_first_stays_when_the_other_is_paler(steel, capsys):
    """Steps 3-5 of run 9: 受発注同時入力 named first (174), the menu second (140):
    受発注 stays and counts as active."""
    pc, models, actions = steel(RUN9, active=200)
    models.windows = [("受発注同時入力", JUHACCHU)]
    models.inactive = json.dumps({"tieu_de": MENU_TITLE, "bbox_2d": MENU}, ensure_ascii=False)
    models.choice = choice("受発注同時入力")
    out = run_steel(actions, f10())
    assert out.status == "ok", out.error
    assert [t for t, _ in pc.inputs()] == ["hotkey"]
    assert "còn mờ hơn" in capsys.readouterr().out


def test_without_the_comparison_run_9_fails_the_old_way(steel, monkeypatch):
    """The same screen with no margin between the two bars counted (as up to 0.6.2):
    受発注 is not taken for the window in front."""
    pc, models, actions = steel(RUN9, active=200)
    monkeypatch.setattr(actions_mod, "CONTRAST_LEAD", 999)
    models.windows = [(MENU_TITLE, MENU)]
    models.inactive = juhacchu_answer()
    models.choice = choice(MENU_TITLE)                       # the menu's own bar, read

    async def look():
        frame = await actions.d.screenshot()
        actions._allowed = STEEL
        return await actions._window(frame)
    win = asyncio.run(look())
    assert win.entry == "Steel Office Sim Ver*" and win.active is not False


# --- a key after scan_form: the window known by the map ----------------------------------

def test_a_key_after_scan_form_knows_its_window_by_the_map(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    assert form and form["map_id"]
    before = window_prompts(models)
    out = run(actions, op("key", id="k", value="f10",
                          target={"description": "行複写", "window": ENTRY}))
    assert out.status == "ok", out.error
    assert window_prompts(models) == before                  # no whole-screen reading
    assert [t for t, _ in pc.inputs()][-1] == "hotkey"


def test_a_map_of_another_session_or_window_is_not_used(env):
    pc, models, screen, actions, _ = env
    run(actions, scan_op())
    actions._fmap = None
    assert actions._window_map(parse_operation(
        op("key", value="f10", session_id="other",
           target={"description": "x", "window": ENTRY}))) is None
    assert actions._window_map(parse_operation(
        op("key", value="f10", target={"description": "x", "window": "更新"}))) is None
    assert actions._window_map(parse_operation(
        op("key", value="f10", target={"description": "x", "window": ENTRY}))) is not None


# --- bringing a window up: no waiting out timeout_s ------------------------------------

def test_bringing_up_gives_up_before_the_timeout_and_says_what_was_clicked(env, monkeypatch):
    pc, models, screen, actions, _ = env
    clicked = []

    async def seen_bar(target, current):
        return (500, 40)

    async def click_raises(target, point):
        clicked.append(point)
        return False

    async def pointed_bar(target, current):
        raise AssertionError("no time left for the pointing model")
    monkeypatch.setattr(actions, "_seen_bar", seen_bar)
    monkeypatch.setattr(actions, "_click_raises", click_raises)
    monkeypatch.setattr(actions, "_pointed_bar", pointed_bar)
    actions._deadline = time.monotonic() + 15                 # enough for one way only
    with pytest.raises(ActionStop) as stop:
        asyncio.run(actions._bring_forward("受発注*入力*", None))
    assert clicked == [(500, 40)]
    assert stop.value.status == "wrong_window"
    assert "only its title bar was clicked" in stop.value.text
    assert "not sent" in actions._note


def test_no_time_at_all_means_nothing_is_clicked(env, monkeypatch):
    pc, models, screen, actions, _ = env

    async def never(*a):
        raise AssertionError("nothing may be tried")
    monkeypatch.setattr(actions, "_seen_bar", never)
    monkeypatch.setattr(actions, "_pointed_bar", never)
    actions._deadline = time.monotonic() + 5
    with pytest.raises(ActionStop) as stop:
        asyncio.run(actions._bring_forward("受発注*入力*", None))
    assert "clicked" not in stop.value.text


# --- a title bar read back: from its left end, strange readings not quoted ------------------

@pytest.mark.parametrize("reading, ok", [("Chức năng", False), ("受発注同時入力", True)])
def test_a_title_bar_is_read_from_its_left_end(env, monkeypatch, reading, ok):
    pc, models, screen, actions, _ = env
    boxes = []

    async def ground(_what):
        return (1052, 65)

    async def snap(point):
        return point

    async def read_region(box, prompt, tag="read"):
        boxes.append(box)
        assert prompt == actions_mod.TITLE_READ_PROMPT
        return reading

    async def look():
        await actions.d.screenshot()
        actions._allowed = ["受発注*入力*", "Steel Office Sim*"]
        return await actions._pointed_bar("受発注*入力*", None)
    monkeypatch.setattr(actions.d, "ground", ground)
    monkeypatch.setattr(actions, "_snap_to_text", snap)
    monkeypatch.setattr(actions.d, "read_region", read_region)
    point, reason = asyncio.run(look())
    x, _, w, _ = boxes[0]
    assert x <= 1052 - 800 and x + w >= 1052 + 200           # the title at x 450-550 is in
    if ok:
        assert point == (1052, 65) and not reason
    else:
        assert point is None and "could not be read" in reason and "Chức" not in reason
