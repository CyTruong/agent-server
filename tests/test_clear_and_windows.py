"""Requests of 2026-12-05 (reports/YEU_CAU_cach_xoa_o_2026-12-05.md, after run 3 of the
Steel Office Sim report): how a field is cleared (options.clear_with), Ctrl+A that
selects the whole window, labels on the point's own row, date fields read back,
target.window brought to the front, the application name never deciding the window."""
import asyncio

import pytest

from executor.actions import Actions, as_date, same_text
from executor.device import Device
from executor.protocol import parse_operation
from executor.window import Window, is_new_dialog
from fakes import FakeModels, FakePC, jpeg, op
from grounding import min_region

STEEL = ["Steel Office Sim*", "*Steel Office Sim*", "受発注*入力*", "更新", "出荷票*プレビュー*"]
STEEL_TITLE = "Steel Office Sim Ver.0.1 (研修用シミュレーター)"
ORDER_BOX = [227, 54, 871, 682]      # 受発注同時入力 on 1920x1080: (435,58)-(1673,737)
MENU_BOX = [0, 23, 208, 954]         # the menu window: (0,25)-(400,1030)


@pytest.fixture
def env(monkeypatch):
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    return pc, models, Actions(Device(pc))


def run(actions, msg, allowed):
    return asyncio.run(actions.run(parse_operation(msg), allowed))


def typing_op(value="00000402", **options):
    return op("type", value=value, options=options,
              target={"description": "得意先の入力欄", "label": "得意先"})


def keys(pc):
    return [(t, a.get("name") or a.get("combo")) for t, a in pc.inputs() if t in ("key", "hotkey")]


# --- options.clear_with --------------------------------------------------------------------

@pytest.mark.parametrize("options, value", [({"clear_with": "abc"}, "x"),
                                            ({"clear_with": "none"}, "")])
def test_a_wrong_clear_with_is_refused_before_anything(env, options, value):
    pc, models, actions = env
    out = run(actions, typing_op(value, **options), ["Tờ khai nhập khẩu"])
    assert out.status == "failed" and out.error["code"] == "options"
    assert pc.inputs() == []


def test_clear_with_line_never_selects_the_window(env):
    pc, models, actions = env
    models.label = "得意先"
    out = run(actions, typing_op(clear_with="line"), ["Tờ khai nhập khẩu"])
    assert out.status == "ok" and pc.typed() == "00000402"
    assert keys(pc)[:3] == [("key", "home"), ("hotkey", "shift+end"), ("key", "delete")]
    assert ("hotkey", "ctrl+a") not in keys(pc)


def test_clear_with_none_pastes_at_the_caret(env):
    pc, models, actions = env
    models.label = "得意先"
    out = run(actions, typing_op(clear_with="none"), ["Tờ khai nhập khẩu"])
    assert out.status == "ok" and pc.typed() == "00000402"
    assert not any(k in keys(pc) for k in [("hotkey", "ctrl+a"), ("key", "home"),
                                           ("key", "delete")])


def test_select_all_inside_the_field_pastes(env):
    pc, models, actions = env
    models.label = "得意先"
    out = run(actions, typing_op(clear_with="select_all"), ["Tờ khai nhập khẩu"])
    assert out.status == "ok" and pc.typed() == "00000402"
    assert ("hotkey", "ctrl+a") in keys(pc)


def test_select_all_that_spreads_over_the_window_pastes_nothing(env):
    """Run 3 step 5: the click was not in an input, Ctrl+A selected the whole
    application. The screenshot right after Ctrl+A shows it: the same spot is
    clicked again, nothing pasted, failed / select_all_spread."""
    pc, models, actions = env
    models.label = "得意先"
    state = {"selected": False}

    def on_input(tool, args):
        if tool == "hotkey" and args.get("combo") == "ctrl+a":
            state["selected"] = True
    pc.on_input = on_input
    pc.frame_for = lambda region: jpeg(shade=150 if state["selected"] else 255)
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "failed" and out.error["code"] == "select_all_spread"
    assert pc.pasted == [] and not any(t == "clip_set" for t, _ in pc.calls)
    clicks = [a for t, a in pc.inputs() if t == "click"]
    assert len(clicks) == 2 and clicks[0] == clicks[1]          # clicked again to drop it
    assert out.frame_after                                        # the picture for the person


# --- labels on the point's own row -----------------------------------------------------------

def test_a_label_of_the_next_row_does_not_pass(env):
    """Run 3 step 5: the point was on the 受注日 row; the band read 60 px up / 40 px
    down showed 得意先 of the next row. Now only the point's own row counts."""
    pc, models, actions = env
    models.label = "受注NO リピート 受注日"                         # the row of the point
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "not_found" and out.error["code"] == "label_mismatch"
    assert pc.inputs() == []
    reads = [a["region"] for t, a in pc.calls if t == "screenshot" and a.get("region")]
    assert all(r[3] <= 30 for r in reads[-1:])                  # a band one row high


def test_a_label_above_its_field_still_passes(env):
    """Web forms put the label ABOVE the field: nothing on the row -> the band above."""
    pc, models, actions = env
    models.label = ["", "得意先"]
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "ok" and pc.typed() == "00000402"


def test_text_on_the_row_but_not_the_label_does_not_look_above(env):
    pc, models, actions = env
    models.label = ["受注日", "得意先"]                              # above would say yes
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "not_found" and pc.inputs() == []


# --- date fields -----------------------------------------------------------------------------

def test_dates_written_two_ways_are_the_same_value():
    assert same_text("2025 年 10 月 21 日", "2025/10/21")
    assert same_text("2025年10月21日 ▾", "2025-10-21")
    assert not same_text("2025 年 10 月 12 日", "2025/10/21")
    assert as_date("年 月 日") is None and as_date("2025/13/01") is None
    assert as_date("00000402") is None


def test_a_date_field_reads_back_as_the_value(env):
    pc, models, actions = env
    models.label = "受注日"
    models.field = "2025 年 10 月 21 日"
    out = run(actions, op("type", value="2025/10/21", options={"after_typing": "enter"},
                          target={"description": "受注日", "label": "受注日"}),
              ["Tờ khai nhập khẩu"])
    assert out.status == "ok" and out.read_back == "2025/10/21"


def test_a_thin_region_is_widened_for_the_device():
    assert min_region((100, 200, 300, 14), 1920, 1080) == (100, 195, 300, 24)
    assert min_region((0, 1075, 10, 4), 1920, 1080) == (0, 1056, 24, 24)
    assert min_region((5, 5, 40, 30)) == (5, 5, 40, 30)


def test_no_region_under_the_device_minimum_is_asked_for(env):
    pc, models, actions = env
    models.label = "受注日"
    run(actions, op("type", value="2025/10/21",
                    target={"description": "受注日", "label": "受注日"}), ["Tờ khai nhập khẩu"])
    regions = [a["region"] for t, a in pc.calls if t == "screenshot" and a.get("region")]
    assert regions and all(r[2] >= 16 and r[3] >= 16 for r in regions)


# --- the window: its title decides, never the application name ------------------------------

def test_the_application_name_never_matches_a_pattern_by_itself():
    """Run 3: '受完/時間計上入力' + app 'Steel Office Sim Ver 0.1 (…)' was glued and
    matched '*Steel Office Sim*'."""
    w = Window("受完/時間計上入力", "Steel Office Sim Ver 0.1 (研修用シミュレーター)", (435, 58, 1673, 737))
    assert w.match(STEEL)[0] is None
    assert Window("Untitled", "Notepad").match(["* - Notepad"]) == ("* - Notepad",
                                                                     "Untitled - Notepad")
    assert Window(STEEL_TITLE, "Steel Office Sim").match(STEEL)[0] == "Steel Office Sim*"


def test_the_same_allowed_window_is_not_a_dialog():
    before = Window("受発注同時入力", box=(435, 58, 1673, 737))
    after = Window("受発注同時入力", box=(500, 300, 900, 600))      # the model's box moved
    assert is_new_dialog(before, after, 1920 * 1080)               # without the list
    assert not is_new_dialog(before, after, 1920 * 1080, ["受発注*入力*"])
    dialog = Window("確認", box=(800, 400, 1100, 600))
    assert is_new_dialog(before, dialog, 1920 * 1080, ["受発注*入力*", "確認"])


# --- target.window brought to the front ----------------------------------------------------------

def _steel(models, points):
    models.windows = [("受発注同時入力", ORDER_BOX)]              # in front at first
    models.title, models.win_box = STEEL_TITLE, MENU_BOX          # after the bar is clicked
    models.points = points


def test_click_in_a_window_behind_brings_it_up(env):
    """Run 3 step 1: 受注 was found at (202,160) in the menu window, behind
    受発注同時入力, and refused as 'outside the window'. With target.window not in
    front, the element's own click brings its window up (checked right after)."""
    pc, models, actions = env
    _steel(models, [(55, 130)])                                   # 受注, in the menu window
    models.label = "受 注"
    out = run(actions, op("click", target={"description": "左メニューの「受 注」", "label": "受 注",
                                           "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "ok", out.error
    assert [(a["x"], a["y"]) for t, a in pc.inputs() if t == "click"] == [(82, 195)]
    assert out.window_entry == "Steel Office Sim*"


def test_after_that_click_another_window_in_front_stops_it(env):
    pc, models, actions = env
    _steel(models, [(55, 130)])
    models.title, models.win_box = "受発注同時入力", ORDER_BOX       # it did not come up
    models.label = "受 注"
    out = run(actions, op("click", target={"description": "「受 注」", "label": "受 注",
                                           "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "wrong_window" and out.error["code"] == "target_window"


def test_typing_into_a_window_behind_checks_it_before_any_key(env):
    """The field's click brings its window up; Ctrl+A / the paste only once the window
    in front IS target.window."""
    pc, models, actions = env
    _steel(models, [(55, 130)])
    models.title, models.win_box = "受発注同時入力", ORDER_BOX       # still in front after
    models.label = "得意先"
    out = run(actions, op("type", value="00000402", target={"description": "得意先", "label": "得意先",
                                                            "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "wrong_window" and out.error["code"] == "target_window"
    assert [t for t, _ in pc.inputs()] == ["click"] and pc.pasted == []


def test_an_element_inside_the_window_in_front_is_not_the_targets(env):
    pc, models, actions = env
    _steel(models, [(640, 360)])                                  # inside 受発注同時入力
    models.label = "受 注"
    out = run(actions, op("click", target={"description": "「受 注」", "label": "受 注",
                                           "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "not_found" and out.error["code"] == "outside_window"
    assert pc.inputs() == []


def test_key_clicks_the_target_title_bar_first(env):
    pc, models, actions = env
    _steel(models, [(100, 16)])                                   # the menu window's bar
    models.label = STEEL_TITLE
    out = run(actions, op("key", value="f5", target={"description": "画面",
                                                    "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "ok", out.error
    assert [t for t, _ in pc.inputs()] == ["click", "hotkey"]


def test_a_bar_that_reads_otherwise_is_not_clicked(env):
    pc, models, actions = env
    _steel(models, [(100, 16)])
    models.label = "更新"
    out = run(actions, op("key", value="f5", target={"description": "画面",
                                                    "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "wrong_window" and out.error["code"] == "target_window"
    assert pc.inputs() == []


def test_a_bar_found_inside_the_window_in_front_is_not_clicked(env):
    pc, models, actions = env
    _steel(models, [(640, 360)])                                  # inside 受発注同時入力
    models.label = STEEL_TITLE
    out = run(actions, op("key", value="f5", target={"description": "画面",
                                                    "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "wrong_window" and pc.inputs() == []


def test_the_title_bar_point_is_moved_onto_its_line_of_text(env):
    """Live 2026-12-05: the model pointed at y=28, between the application's own bar
    (text ~y 11) and the menu window's bar (text ~y 39)."""
    import io
    from PIL import Image, ImageDraw
    pc, models, actions = env
    screen = Image.new("L", (1920, 1080), 255)
    draw = ImageDraw.Draw(screen)
    for x in range(10, 300, 12):
        draw.rectangle([x, 4, x + 8, 18], fill=0)                 # the outer bar's text
        draw.rectangle([x, 32, x + 8, 46], fill=0)                # the menu window's text

    def region_for(region):
        rx, ry, rw, rh = region
        out = io.BytesIO()
        screen.crop((rx, ry, rx + rw, ry + rh)).save(out, format="PNG")
        return out.getvalue()
    pc.region_for = region_for
    actions.d.scr_w, actions.d.scr_h = 1920, 1080
    x, y = asyncio.run(actions._snap_to_text((198, 28)))
    assert x == 198 and 38 <= y <= 41


def test_open_window_brings_up_the_target_not_any_allowed_window(env):
    """Run 3: target 'Steel Office Sim*', 受発注同時入力 in front, answered ok."""
    pc, models, actions = env
    _steel(models, [(100, 16)])
    models.label = STEEL_TITLE
    out = run(actions, op("open_window", target={"description": "Steel Office Sim",
                                                 "window": "Steel Office Sim*"},
                          options={"processes": ["SteelOfficeSim.exe"]}), STEEL)
    assert out.status == "ok", out.error
    assert [(a["x"], a["y"]) for t, a in pc.inputs() if t == "click"] == [(150, 24)]
    assert out.window_entry == "Steel Office Sim*"


def test_wait_and_read_do_not_bring_a_window_up(env):
    pc, models, actions = env
    _steel(models, [(640, 360)])
    models.windows = [("受発注同時入力", ORDER_BOX)] * 3
    models.title, models.win_box = "受発注同時入力", ORDER_BOX
    models.field = "x"
    out = run(actions, op("read", target={"description": "受注日", "window": "Steel Office Sim*"}),
              STEEL)
    assert pc.inputs() == [] and out.status == "ok"


# --- which window is active: the title's contrast (live 2026-12-05) ------------------------

def _two_windows(active):
    """region_for: Steel Office Sim's menu window (0,25)-(400,1030) and the order
    window (435,58)-(1673,737) side by side; the `active` one has a black title, the
    other a grey one."""
    import io
    from PIL import Image, ImageDraw
    screen = Image.new("L", (1920, 1080), 240)
    draw = ImageDraw.Draw(screen)
    for i in range(8):                                   # the application's own title: active
        draw.rectangle([28 + i * 14, 5, 38 + i * 14, 17], fill=0)
    for name, (x0, y0, x1, y1), glyphs in (("menu", (0, 25, 400, 1030), 18),
                                          ("order", (435, 58, 1673, 737), 7)):
        draw.rectangle([x0, y0, x1, y1], outline=120)
        ink = 0 if name == active else 140
        draw.ellipse([x0 + 8, y0 + 8, x0 + 20, y0 + 20], fill=60)          # the icon
        gx = x0 + 28
        for i in range(glyphs):                           # each window its own "text"
            gw = (10, 4, 7)[i % 3] if name == "menu" else (6, 11)[i % 2]
            draw.rectangle([gx, y0 + 8, gx + gw, y0 + 20 - (i % 2) * 4], fill=ink)
            gx += gw + 4

    def region_for(region):
        rx, ry, rw, rh = region
        out = io.BytesIO()
        screen.crop((rx, ry, rx + rw, ry + rh)).save(out, format="PNG")
        return out.getvalue()
    return region_for


def test_a_greyed_title_is_not_the_window_in_front(env):
    """The model named the big order window while the menu window beside it was the
    active one (its greyed title gave it away): asked again, the menu window."""
    import json
    pc, models, actions = env
    pc.region_for = _two_windows(active="menu")
    models.title, models.win_box = "受発注同時入力", ORDER_BOX
    models.inactive = json.dumps({"tieu_de": STEEL_TITLE, "bbox_2d": MENU_BOX}, ensure_ascii=False)
    models.choice = json.dumps({"title": STEEL_TITLE, "choice": 1}, ensure_ascii=False)
    out = run(actions, op("screenshot", target={}), STEEL)
    assert out.window == STEEL_TITLE and out.window_entry == "Steel Office Sim*"


def test_a_dark_title_is_kept_without_asking_again(env):
    pc, models, actions = env
    pc.region_for = _two_windows(active="order")
    models.title, models.win_box = "受発注同時入力", ORDER_BOX
    models.choice = '{"title": "受発注同時入力", "choice": 3}'
    out = run(actions, op("screenshot", target={}), STEEL)
    assert out.window_entry == "受発注*入力*"
    assert not any(p.startswith("This is a Windows screenshot. The window titled")
                   for _, p in models.calls)


def test_when_no_other_window_is_active_the_first_one_stays(env):
    """An application drawing its titles low-contrast: asked again, the model names the
    same window -> kept, as before this check existed."""
    import json
    pc, models, actions = env
    pc.region_for = _two_windows(active="none")
    models.title, models.win_box = "受発注同時入力", ORDER_BOX
    models.inactive = json.dumps({"tieu_de": "受発注同時入力", "bbox_2d": ORDER_BOX}, ensure_ascii=False)
    models.choice = '{"title": "受発注同時入力", "choice": 3}'
    out = run(actions, op("screenshot", target={}), STEEL)
    assert out.window_entry == "受発注*入力*"


OUTER_BOX = [0, 0, 1000, 963]        # the application's own frame, around both windows


def _side_by_side(pc, models, active):
    """Both windows side by side; a click makes the window under it the active one.
    The model always names the big order window first, and, asked which one is
    active, the application's outer frame (both seen live 2026-12-05)."""
    import json
    state = {"active": active}

    def on_input(tool, args):
        if tool == "click":
            state["active"] = "menu" if args["x"] < 420 else "order"
    pc.on_input = on_input
    pc.region_for = lambda region: _two_windows(state["active"])(region)
    models.title, models.win_box = "受発注同時入力", ORDER_BOX
    models.inactive = json.dumps({"tieu_de": "Steel Office Sim", "bbox_2d": OUTER_BOX})
    return state


def test_open_window_clicks_the_greyed_target_on_its_own_title(env):
    """Run 3 / live: 受発注同時入力 named in front but greyed (the menu active):
    open_window for it was answered ok. Now its own title is clicked, then checked."""
    import json
    pc, models, actions = env
    state = _side_by_side(pc, models, active="menu")
    models.choice = json.dumps({"title": "受発注同時入力", "choice": 3})
    out = run(actions, op("open_window", target={"description": "受発注同時入力",
                                                 "window": "受発注*入力*"},
                          options={"processes": ["x.exe"]}), STEEL)
    assert out.status == "ok", out.error
    clicks = [(a["x"], a["y"]) for t, a in pc.inputs() if t == "click"]
    assert len(clicks) == 1 and 435 < clicks[0][0] < 700 and 60 < clicks[0][1] < 85
    assert state["active"] == "order"


def test_click_in_the_menu_beside_is_confirmed_by_the_greyed_window(env):
    """The click on 受注 brings the menu window up; the model still names the order
    window, whose title is greyed now -> the menu window is the one in front."""
    pc, models, actions = env
    state = _side_by_side(pc, models, active="order")
    models.choice = '{"title": "受発注同時入力", "choice": 3}'
    models.points = [(55, 130)]
    models.label = "受 注"
    out = run(actions, op("click", target={"description": "受注", "label": "受 注",
                                           "window": "Steel Office Sim*"}), STEEL)
    assert out.status == "ok", out.error
    assert state["active"] == "menu" and out.window_entry == "Steel Office Sim*"


def test_a_window_seen_before_is_raised_on_its_known_title(env):
    """Live 2026-12-05: asked for 受発注同時入力's title bar, the model pointed at its
    toolbar. A window seen before is raised by clicking its title line where it was,
    once its learnt bar is seen still there - no pointing."""
    import json
    from fakes import tars_count
    pc, models, actions = env
    state = _side_by_side(pc, models, active="order")
    models.choice = json.dumps({"title": "受発注同時入力", "choice": 3})
    assert run(actions, op("screenshot", target={}), STEEL).window_entry == "受発注*入力*"
    state["active"] = "menu"                                      # the user clicked the menu
    models.title, models.win_box = STEEL_TITLE, MENU_BOX
    models.choice = json.dumps({"title": STEEL_TITLE, "choice": 1}, ensure_ascii=False)
    models.inactive = json.dumps({"tieu_de": "受発注同時入力", "bbox_2d": ORDER_BOX})
    out = run(actions, op("open_window", target={"description": "受発注同時入力",
                                                 "window": "受発注*入力*"},
                          options={"processes": ["x.exe"]}), STEEL)
    assert out.status == "ok", out.error
    assert state["active"] == "order" and tars_count(models) == 0


def test_first_sight_a_greyed_target_is_raised_on_the_title_measured(env):
    """Never seen before: the model names 受発注同時入力 (greyed), then the menu window
    as the active one. Raising 受発注同時入力 clicks the title line measured on that
    first look - no pointing."""
    import json
    from fakes import tars_count
    pc, models, actions = env
    state = _side_by_side(pc, models, active="menu")
    models.inactive = json.dumps({"tieu_de": STEEL_TITLE, "bbox_2d": MENU_BOX}, ensure_ascii=False)
    models.choice = [json.dumps({"title": STEEL_TITLE, "choice": 1}, ensure_ascii=False),
                     json.dumps({"title": "受発注同時入力", "choice": 3})]
    out = run(actions, op("open_window", target={"description": "受発注同時入力",
                                                 "window": "受発注*入力*"},
                          options={"processes": ["x.exe"]}), STEEL)
    assert out.status == "ok", out.error
    assert state["active"] == "order" and tars_count(models) == 0


def test_a_greyed_target_misread_on_the_whole_screen_is_known_by_its_bar(env):
    """Live 2026-12-05: the greyed order window's kanji read off the whole screen did
    not match '受発注*入力*'; its own bar, read closely, does."""
    import json
    from fakes import tars_count
    pc, models, actions = env
    state = _side_by_side(pc, models, active="menu")
    models.title = "受完/却同時入力"
    models.inactive = json.dumps({"tieu_de": STEEL_TITLE, "bbox_2d": MENU_BOX}, ensure_ascii=False)
    models.choice = [json.dumps({"title": STEEL_TITLE, "choice": 1}, ensure_ascii=False),
                     json.dumps({"title": "受発注同時入力", "choice": 1})]
    out = run(actions, op("open_window", target={"description": "受発注同時入力",
                                                 "window": "受発注*入力*"},
                          options={"processes": ["x.exe"]}), STEEL)
    assert out.status == "ok", out.error
    assert state["active"] == "order" and tars_count(models) == 0


def test_spaces_that_only_space_out_a_label_are_set_aside():
    from matching import loosely_contains
    assert loosely_contains("受 注", "販売管理 受注 売上 請求")
    assert loosely_contains("受　注", "受注")
    assert not loosely_contains("受 注", "売上 請求")


def test_a_remembered_place_that_raises_nothing_gives_way_to_pointing(env):
    """Live 2026-12-05: the place remembered for 'Steel Office Sim*' was the
    application's OUTER bar (that pattern names it too); clicking it raised nothing.
    The pointing model's bar, read back, is tried next; the bad place is dropped."""
    import json
    pc, models, actions = env
    state = _side_by_side(pc, models, active="order")

    def on_input(tool, args):
        if tool == "click" and args["y"] >= 22:            # the outer bar raises nothing
            state["active"] = "menu" if args["x"] < 420 else "order"
    pc.on_input = on_input
    actions.titles.remember_place("Steel Office Sim*", "Steel Office Sim", (60, 11),
                                  (0, 0, 400, 1030), (1920, 1080))
    actions.titles.learn("Steel Office Sim*", "Steel Office Sim",
                         _two_windows("order")([0, 0, 496, 59]), (0, 0), (0, 0, 400, 1030),
                         (1920, 1080))
    models.choice = [json.dumps({"title": "受発注同時入力", "choice": 3}),
                     json.dumps({"title": STEEL_TITLE, "choice": 1}, ensure_ascii=False)]
    models.inactive = json.dumps({"tieu_de": STEEL_TITLE, "bbox_2d": MENU_BOX}, ensure_ascii=False)
    models.points = [(100, 26)]                                     # the menu window's bar
    models.label = STEEL_TITLE
    out = run(actions, op("open_window", target={"description": "menu",
                                                 "window": "Steel Office Sim*"},
                          options={"processes": ["x.exe"]}), STEEL)
    clicks = [(a["x"], a["y"]) for t, a in pc.inputs() if t == "click"]
    assert out.status == "ok", (out.error, clicks)
    assert clicks[0] == (60, 11) and len(clicks) == 2 and state["active"] == "menu"
    places = actions.titles.places_for("Steel Office Sim*", (1920, 1080))
    assert all(point != (60, 11) for _, point, _ in places)       # the bad place is gone


def test_the_outer_application_bar_is_not_an_inner_windows_title():
    """Live 2026-12-05: the model boxed the menu window from y=0; its 'title line' was
    then the application's outer bar, always drawn active."""
    from executor.titlebar import bar_line, strip_box
    region_for = _two_windows("order")
    for box in ((0, 0, 400, 1030), (0, 25, 400, 1030)):
        x, y, w, h = strip_box(box, 1920, 1080)
        line = bar_line(region_for([x, y, w, h]), (x, y), box, 1080, scr_w=1920)
        assert line and line[1] >= 25, line                     # the menu's own title
    x, y, w, h = strip_box((0, 0, 1920, 1040), 1920, 1080)        # a maximized window
    line = bar_line(region_for([x, y, w, h]), (x, y), (0, 0, 1920, 1040), 1080, scr_w=1920)
    assert line and line[1] < 22                                  # keeps its own top line


def _form_frame():
    """A 1280x720 screenshot: label 得意先 (a filled button) and its bordered input to
    the right on the same row, like Steel Office Sim's order screen."""
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    draw = ImageDraw.Draw(im)
    draw.rectangle([465, 122, 527, 136], fill=(150, 120, 220))          # the label's button
    draw.rectangle([530, 121, 600, 137], fill=(255, 255, 255), outline=(90, 90, 90))
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=90)
    return out.getvalue()


def test_the_input_right_of_its_label_when_the_point_found_fails(env):
    """Live 2026-12-05 (test 3 of the request): from '得意先の入力欄' the model pointed
    at another row; the row check refused it. Pointed at the LABEL 得意先, the input
    right of it on its row is typed into."""
    pc, models, actions = env
    frame = _form_frame()
    pc.frame_for = lambda region: frame
    models.points = [(300, 300), (497, 129)]          # a wrong spot, then the label
    # the wrong spot's row; left of the input (its label; the label's own coloured
    # button is not taken for an input); then the input's row when typing
    models.label = ["受注日", "得意先"]
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "ok", out.error
    click = [(a["x"], a["y"]) for t, a in pc.inputs() if t == "click"][0]
    assert 795 <= click[0] <= 860 and 182 <= click[1] <= 205       # inside the input
    assert pc.typed() == "00000402"


def test_no_input_right_of_the_label_keeps_the_first_refusal(env):
    pc, models, actions = env
    pc.frame_for = lambda region: jpeg()
    models.points = [(300, 300), (497, 129)]
    models.label = ["受注日", "得意先"]
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "not_found" and out.error["code"] == "label_mismatch"
    assert pc.inputs() == []


def test_a_longer_label_that_begins_with_it_is_another_field(env):
    """Live 2026-12-05: '得意先' was typed into the field of '得意先備考2' (the row read
    '得意先備考2:', which CONTAINS 得意先) and reported ok."""
    pc, models, actions = env
    models.label = "得意先備考1: 得意先備考2:"
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "not_found" and pc.inputs() == []


def test_the_label_is_read_just_left_of_the_field(env):
    """With the field's border found, only the strip left of it is read - not the
    labels of the other fields on the row."""
    pc, models, actions = env
    frame = _form_frame()
    pc.frame_for = lambda region: frame
    models.points = [(560, 129)]                          # inside the input
    models.label = "得意先"
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "ok", out.error
    reads = [a["region"] for t, a in pc.calls if t == "screenshot" and a.get("region")]
    label_read = [r for r in reads if r[3] <= 30][0]
    assert label_read[0] + label_read[2] <= 800 and label_read[2] <= 270   # ends at the field


def test_label_is_whole_label_only():
    from matching import label_is
    assert not label_is("得意先", "得意先備考1: 得意先備考2:")
    assert label_is("得意先", "受注日 得意先")
    assert label_is("受 注", "販売管理 受 注 売上")
    assert not label_is("受注", "受注NO リピート")


def _caret_frame(caret: bool) -> bytes:
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    draw = ImageDraw.Draw(im)
    draw.rectangle([340, 390, 560, 404], fill=(255, 252, 235), outline=(90, 90, 90))  # the field
    for x in range(344, 380, 6):
        draw.rectangle([x, 393, x + 3, 401], fill=(20, 20, 20))                       # 'TEST-B'
    if caret:
        draw.line([(383, 392), (383, 402)], fill=(0, 0, 0), width=1)                   # the caret
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=90)
    return out.getvalue()


def test_a_text_caret_is_not_the_fields_left_border(env):
    """Live 2026-12-05: with the caret showing after 'TEST-B', the field's box was
    found starting at the caret and the empty strip right of it was read back. The
    box is looked for on two screenshots ~0.5 s apart; the widest is the field."""
    from imaging import field_box
    pc, models, actions = env
    on, off = _caret_frame(True), _caret_frame(False)
    assert field_box(on, 400, 397)[0] <= 342                        # not fooled by the caret
    actions.d.raw_frame, actions.d.img_w, actions.d.scr_w, actions.d.scr_h = on, 1280, 1920, 1080
    pc.frame_for = lambda region: off                               # the next look: caret off
    box = asyncio.run(actions._field_box_at(600, 595, (600, 200, 900, 400), extra_shot=True,
                                            one_line=False))
    assert box is not None and box[0] <= 342 * 1.5 and box[2] >= 557 * 1.5


def test_the_caret_and_a_capitalised_empty_mark_are_not_read_back(env):
    pc, models, actions = env
    models.label = "備考"
    models.field = "TEST-B|"
    out = run(actions, op("type", value="TEST-B", target={"description": "備考", "label": "備考"}),
              ["Tờ khai nhập khẩu"])
    assert out.read_back == "TEST-B"
    models.field = "(Trống)"
    out = run(actions, op("type", value="TEST-B", target={"description": "備考", "label": "備考"}),
              ["Tờ khai nhập khẩu"])
    assert out.read_back == ""


def test_a_border_right_next_to_a_label_button_is_still_the_border():
    """Steel Office Sim: '備考' is a coloured button right against its field."""
    import io
    from PIL import Image, ImageDraw
    from imaging import field_box
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    draw = ImageDraw.Draw(im)
    draw.rectangle([280, 389, 338, 405], fill=(150, 120, 220))                     # the label
    draw.rectangle([340, 390, 560, 404], fill=(255, 252, 235), outline=(90, 90, 90))
    for x in range(344, 380, 6):
        draw.rectangle([x, 393, x + 3, 401], fill=(20, 20, 20))
    draw.line([(383, 392), (383, 402)], fill=(0, 0, 0), width=1)                   # caret on
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=90)
    box = field_box(out.getvalue(), 400, 397)
    assert box is not None and 339 <= box[0] <= 342 and box[2] >= 557


def test_the_field_under_the_label_point_counts_the_next_does_not(env):
    """Live 2026-12-05: pointed at the label 得意先, the point fell INSIDE its code
    field; that field was skipped and the customer NAME field right of it typed into.
    Each box is checked by the label just left of it."""
    import io
    from PIL import Image, ImageDraw
    pc, models, actions = env
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    draw = ImageDraw.Draw(im)
    draw.rectangle([465, 122, 527, 136], fill=(60, 140, 90))                   # 得意先
    draw.rectangle([530, 121, 580, 137], fill=(255, 255, 255), outline=(90, 90, 90))  # code
    draw.rectangle([582, 121, 700, 137], fill=(255, 255, 255), outline=(90, 90, 90))  # name
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=90)
    frame = out.getvalue()
    pc.frame_for = lambda region: frame
    models.points = [(300, 300), (540, 129)]          # a wrong spot; the 'label', in the code field
    models.label = ["受注日", "得意先", "得意先", "得意先"]
    out = run(actions, typing_op(), ["Tờ khai nhập khẩu"])
    assert out.status == "ok", out.error
    click = [(a["x"], a["y"]) for t, a in pc.inputs() if t == "click"][0]
    assert 795 <= click[0] <= 870                     # the code field, not the name field
