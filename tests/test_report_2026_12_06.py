"""0.6.1 (2026-12-07): the two AgentOffice reports of 2026-12-06 (report/).

Run 4 (nhập đơn): the 更新 dialog of Steel Office Sim - ticked check boxes lost into
their label's text_run, greyed labels without a text_run, Windows 11 check boxes
called radio, flat buttons called input_box; the fingerprint changing with the rules.
Closing windows: the × refused as outside_window (the model's box without the title
bar), cascaded windows - the greyed one taken for the window in front, the menu
window uncovered reported as a new dialog.

The screenshots are the reports' own (1280x720 JPEG); the native captures are those
enlarged to 1920x1080, which blurs a title's contrast: the tests that measure a title
bar lower ACTIVE_CONTRAST to 150 (an active bar measures ~177 there, a greyed ~94;
natively 255 / 174)."""
import asyncio
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

import formscan as F
from executor import actions as actions_mod
from executor import titlebar
from executor.actions import Actions
from executor.device import Device
from executor.protocol import parse_operation
from executor.window import Window
from fakes import FakeModels, FakePC, assert_valid, op
from test_scan_form import VALIDATOR, env, run, scan_op  # noqa: F401

FIX = Path(__file__).parent / "fixtures"
DIALOG = FIX / "steel_koshin_dialog.png"


def dialog_scan(img=None):
    return F.detect(cv2.imread(str(DIALOG)) if img is None else img)


def at(scan, x, y, shape=None):
    hits = [c for c in scan.components if c.box[0] <= x < c.box[0] + c.box[2]
            and c.box[1] <= y < c.box[1] + c.box[3] and (shape is None or c.shape == shape)]
    return min(hits, key=lambda c: c.box[2] * c.box[3]) if hits else None


# --- run 4: the 更新 dialog ---------------------------------------------------------------

def test_a_ticked_check_box_is_a_box_of_its_own_and_says_checked():
    scan = dialog_scan()
    for x, y in [(234, 39), (32, 225)]:                     # 出荷票, Perlessフォルダを作成して計上
        box = at(scan, x + 6, y + 6)
        assert box.shape == "small_square" and box.box == (x, y, 13, 13)
        assert box.look == ["checked"] and not box.doubt
        label = next(c for c in scan.components if c.shape == "text_run"
                     and c.box[1] == y and c.box[0] > x + 13)
        assert label.box[0] >= x + 18                       # the label alone, right of it


def test_unticked_boxes_are_squares_and_say_so():
    scan = dialog_scan()
    assert not [c for c in scan.components if c.shape == "radio"]   # Windows 11 rounds them
    for x, y in [(234, 89), (234, 139), (234, 164), (32, 248)]:
        box = at(scan, x + 6, y + 6)
        assert box.shape == "small_square" and box.look == ["unchecked"]


def test_greyed_boxes_say_disabled_and_their_grey_labels_are_text_runs():
    scan = dialog_scan()
    greyed = [(234, 64), (234, 114), (384, 39), (384, 64), (384, 89)]   # 送品案内書, 現品票,
    for x, y in greyed:                                                  # 発注書, 入荷票, 引取指示書
        box = at(scan, x + 6, y + 6)
        assert box.shape == "small_square" and "disabled" in box.look
        label = next((c for c in scan.components if c.shape == "text_run"
                      and abs(c.box[1] - y) <= 2 and 0 < c.box[0] - x < 30), None)
        assert label is not None and label.look == ["grey"]
    enabled = [c for c in scan.components if c.shape == "small_square" and "disabled" not in c.look]
    assert len(enabled) == 6
    # 出荷票's own box is the one right of its label's row, not 送品案内書's below it
    assert at(scan, 240, 45).look == ["checked"] and "disabled" in at(scan, 240, 70).look


def test_flat_buttons_are_buttons_and_a_status_pane_is_not():
    scan = dialog_scan()
    buttons = sorted(c.box for c in scan.components if c.shape == "raised_button")
    assert buttons == [(28, 72, 190, 30), (28, 108, 190, 30), (28, 180, 190, 30),
                       (29, 37, 188, 28), (88, 144, 130, 30)]
    assert not [c for c in scan.components if c.shape == "input_box"]
    main = F.detect(cv2.imread(str(FIX / "steel_juhacchu_client_caret.png")))
    assert at(main, 1170, 638).shape == "input_box"          # 'NUM' (16 px): not a button
    assert at(main, 680, 25).shape == "raised_button"        # 終了 (F12)


def test_the_main_form_keeps_its_boxes():
    """The new rules only add grey text (F1..F12 under the toolbar) and turn 終了
    into a button; the boxes AgentOffice types into stay as they were."""
    scan = F.detect(cv2.imread(str(FIX / "steel_juhacchu_client_caret.png")))
    shapes = {}
    for c in scan.components:
        shapes[c.shape] = shapes.get(c.shape, 0) + 1
    plain = [c for c in scan.components if c.shape == "input_box" and not c.look]
    assert len(plain) == 44 and shapes["grid_cell"] == 192
    assert not [c for c in scan.components if c.shape in ("small_square", "radio")]
    assert not [c for c in scan.components if c.shape == "text_run" and c.box[2] > 300]


def test_a_box_the_pixels_cannot_tell_is_left_in_doubt():
    img = cv2.imread(str(DIALOG))
    img[94:96, 238:240] = (40, 40, 40)                       # a speck inside 仮納品書's box: 5 %
    img[164, 236:245] = (175, 175, 175)                      # 転送指示書's top border faint
    scan = dialog_scan(img)
    assert at(scan, 240, 95).doubt == ["state"]
    assert "disabled" in at(scan, 240, 170).doubt
    assert not at(scan, 240, 45).doubt                       # the sure ones are not


# --- the model is asked about those only, once --------------------------------------------

@pytest.fixture
def plain(monkeypatch):
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    return pc, models, Actions(Device(pc))


def test_unsure_boxes_are_asked_in_one_picture_and_the_answer_kept(plain):
    pc, models, actions = plain
    img = cv2.imread(str(DIALOG))
    img[94:96, 238:240] = (40, 40, 40)
    img[164, 236:245] = (175, 175, 175)
    scan = dialog_scan(img)
    doubts = [c for c in scan.components if c.doubt]
    assert len(doubts) == 2
    models.toggles = '{"1": {"tick": false, "khoa": false}, "2": {"tick": null, "khoa": true}}'
    asyncio.run(actions._confirm_toggles(img, scan.components))
    asked = [p for _, p in models.calls if p == actions_mod.TOGGLE_PROMPT[:40]]
    assert len(asked) == 1
    first, second = doubts
    assert first.look[0] == "unchecked" and not first.doubt
    assert "disabled" in second.look and not second.doubt


def test_no_answer_leaves_the_pixels_guess_marked_unsure(plain):
    pc, models, actions = plain
    img = cv2.imread(str(DIALOG))
    img[94:96, 238:240] = (40, 40, 40)
    scan = dialog_scan(img)
    models.toggles = "không rõ"
    asyncio.run(actions._confirm_toggles(img, scan.components))
    box = at(scan, 240, 95)
    assert "unsure" in box.look and box.look[0] in ("checked", "unchecked")


def test_nothing_unsure_nothing_asked(plain):
    pc, models, actions = plain
    scan = dialog_scan()
    asyncio.run(actions._confirm_toggles(cv2.imread(str(DIALOG)), scan.components))
    assert models.calls == []


def test_parse_toggles_keeps_only_what_it_understands():
    got = actions_mod.parse_toggles('ok ```json\n{"1": {"tick": true, "khoa": "?"}, "9": {}, '
                                    '"x": 1, "2": {"tick": false}}\n```', 2)
    assert got == {1: (True, None), 2: (False, None)}
    assert actions_mod.parse_toggles(None, 2) == {} and actions_mod.parse_toggles("[1]", 2) == {}


# --- the fingerprint: which rules made it -------------------------------------------------

def test_scan_form_says_which_scanner_made_the_map(env):
    from test_scan_form import _session
    pc, models, screen, actions, _ = env
    msg = scan_op()
    out = run(actions, msg)
    assert out.status == "ok", out.error
    res = asyncio.run(_session(actions, [])._result(parse_operation(msg), out, 900, upload=True))
    assert_valid(VALIDATOR, res)
    assert res["form"]["scanner"] == F.SCANNER_VERSION == "0.6.5"


# --- closing windows: the screen of the report ----------------------------------------------

STEEL = ["Steel Office Sim Ver*", "受発注*入力*", "加工指示入力*", "出荷票*プレビュー*"]


def screen_of(name):
    img = cv2.imread(str(FIX / name))
    big = cv2.resize(img, (1920, 1080), interpolation=cv2.INTER_CUBIC)

    def frame(_):
        return cv2.imencode(".jpg", img)[1].tobytes()

    def region(r):
        x, y, w, h = r
        return cv2.imencode(".png", big[y:y + h, x:x + w])[1].tobytes()
    return frame, region


def b1000(x0, y0, x1, y1):
    """A box on the 1280x720 screenshot as the model answers it (0..1000)."""
    return [round(x0 * 1000 / 1280), round(y0 * 1000 / 720),
            round(x1 * 1000 / 1280), round(y1 * 1000 / 720)]


def choice(title):
    return json.dumps({"title": title, "choice": STEEL.index(
        next(e for e in STEEL if e.split("*")[0] in title)) + 1}, ensure_ascii=False)


@pytest.fixture
def steel(monkeypatch):
    def make(name, active=150):
        pc = FakePC()
        pc.frame_for, pc.region_for = screen_of(name)
        models = FakeModels().install(monkeypatch)
        monkeypatch.setattr(actions_mod, "ACTIVE_CONTRAST", active)
        return pc, models, Actions(Device(pc))
    return make


def run_steel(actions, msg):
    return asyncio.run(actions.run(parse_operation(msg), STEEL))


JUHACCHU = (322, 67, 1148, 520)        # the cascaded windows on the 1280x720 screenshot
KAKOU = (338, 82, 1165, 548)


@pytest.mark.parametrize("kakou_box", [KAKOU, JUHACCHU])
def test_a_click_aimed_at_the_window_behind_never_lands_on_the_one_in_front(steel, kakou_box):
    """12:27:46 replayed: 加工指示入力 in front, 受発注同時入力 under it (its bar greyed,
    still showing above). The model names 受発注, then 加工指示入力 as the active one
    - with its own box, or (worst) 受発注's box again. The × found at (1718,137) is
    加工指示入力's: nothing may be clicked."""
    pc, models, actions = steel("steel_cascade_kakou_front.jpg",
                                active=150 if kakou_box == KAKOU else 999)
    models.windows = [("受発注同時入力 [受注NO 00129481]", b1000(*JUHACCHU))]
    models.inactive = json.dumps({"tieu_de": "加工指示入力", "ung_dung": "Steel Office Sim",
                                  "bbox_2d": b1000(*kakou_box)}, ensure_ascii=False)
    models.choice = [choice("加工指示入力"), choice("受発注同時入力")]
    models.points = [(1145, 91)]                               # (1718, 137) on the screen
    out = run_steel(actions, op("click", id="x", target={
        "description": "the close button (×) of the window 受発注同時入力", "window": "受発注*入力*"}))
    assert out.status != "ok" and not [c for c in pc.calls if c[0] == "click"]
    if kakou_box == KAKOU:
        assert out.window == "加工指示入力"                      # the window really in front


def test_the_window_named_again_keeps_the_old_way(steel):
    """The model names the same window twice (a misread title, the same box): one
    greyed measure alone does not stop it (run 4: the active 受発注 measured 174)."""
    pc, models, actions = steel("steel_cascade_juhacchu_front.jpg", active=999)
    models.windows = [("受発注同時入力 [受注NO 00129481]", b1000(*JUHACCHU))]
    models.inactive = json.dumps({"tieu_de": "受発注即時入力 [受注NO 00129481]",
                                  "bbox_2d": b1000(320, 66, 1150, 522)}, ensure_ascii=False)
    models.choice = choice("受発注同時入力")

    async def look():
        frame = await actions.d.screenshot()
        actions._allowed = STEEL
        return await actions._window(frame)
    win = asyncio.run(look())
    assert win.entry == "受発注*入力*" and win.active is not False


def test_the_close_button_on_a_title_bar_the_model_left_out_is_inside(steel):
    """10:47:00 replayed: 出荷票 プレビュー in front, the model's box only its page
    (top y=232); the × at (1488,129) on its title bar is its own."""
    pc, models, actions = steel("steel_close_preview_front.jpg")
    models.windows = [("出荷票 プレビュー", b1000(302, 155, 968, 535))]
    models.choice = choice("出荷票 プレビュー")
    models.points = [(992, 86)]
    out = run_steel(actions, op("click", id="x", target={
        "description": "the close button (×) at the top-right corner of the title bar",
        "window": "出荷票*プレビュー*"}))
    assert out.status == "ok", out.error
    click = [c[1] for c in pc.calls if c[0] == "click"][0]
    assert (click["x"], click["y"]) == (1488, 129)


def test_a_point_above_on_a_greyed_bar_stays_outside(steel):
    """The same, but the point lies on 受発注's greyed bar above 加工指示入力: refused."""
    pc, models, actions = steel("steel_cascade_kakou_front.jpg")

    async def check():
        await actions.d.screenshot()
        win = Window("加工指示入力", box=(507, 160, 1747, 822))
        return await actions._inside(win, 1600, 114)
    assert asyncio.run(check()) is False


def test_the_window_uncovered_is_no_new_dialog(steel):
    """12:28:17: 受発注同時入力 closed, the menu window - on the screen all along -
    comes to the front: not a dialog. A window that was not there is one."""
    pc, models, actions = steel("steel_menu_only.jpg")
    before = (FIX / "steel_cascade_juhacchu_front.jpg").read_bytes()
    after = (FIX / "steel_menu_only.jpg").read_bytes()
    asyncio.run(actions.d.screenshot())
    menu = Window("Steel Office Sim Ver.0.1 (研修用シミュレーター)", box=(12, 27, 414, 1033))
    assert actions._was_there(before, after, menu)
    shown = Window("受発注同時入力", box=(483, 100, 1722, 780))
    assert not actions._was_there(after, before, shown)


# --- title lines, timings ------------------------------------------------------------------

def test_the_bottom_of_the_bar_above_is_not_the_title_line():
    from PIL import Image, ImageDraw
    im = Image.new("L", (400, 50), 240)
    d = ImageDraw.Draw(im)
    d.rectangle([300, 0, 340, 1], fill=60)                    # the bar above, cut: 2 px
    d.rectangle([20, 14, 180, 26], fill=20)                   # the title
    assert titlebar._title_line(im)[1:4:2] == (14, 27)


def test_type_logs_how_long_each_step_took(env, capsys):
    from test_scan_form import comp_at, component_op
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    out = run(actions, component_op("type", form, comp_at(form, 390, 104), value="402"))
    assert out.status == "ok", out.error
    line = [x for x in capsys.readouterr().out.splitlines() if "thời gian từng bước" in x][-1]
    for step in ("tìm ô", "bấm", "xoá", "dán", "chờ màn hình", "chụp ô"):
        assert step in line


# --- 0.6.2: the window in front is read off a larger picture ------------------------------

def test_the_window_is_named_from_the_screenshot_enlarged_to_1920(steel, monkeypatch):
    from PIL import Image
    from io import BytesIO
    pc, models, actions = steel("steel_menu_only.jpg")
    seen = []
    chat = models.chat

    async def spy(**kw):
        msg = kw["messages"][0]
        if msg["content"] in (actions_mod.WINDOW_PROMPT,):
            seen.append(Image.open(BytesIO(msg["images"][0])).size)
        return await chat(**kw)
    import llm
    monkeypatch.setattr(llm, "chat", spy)
    models.windows = [("Steel Office Sim Ver.0.1 (研修用シミュレーター)", b1000(8, 18, 276, 689))]
    models.choice = choice("Steel Office Sim Ver.0.1")

    async def look():
        frame = await actions.d.screenshot()
        actions._allowed = STEEL
        return await actions._window(frame)
    win = asyncio.run(look())
    assert seen == [(1920, 1080)] and win.entry == "Steel Office Sim Ver*"
    assert actions_mod.window_image(b"not an image") == b"not an image"
