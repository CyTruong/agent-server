"""Japanese window titles and values read from screenshots only (report 2026-12-04,
Steel Office Sim): the title bar looked at closely, learnt title bars, wait on
target.window, read_back confirmed."""
import asyncio
import io

import pytest
from PIL import Image

from executor.actions import Actions
from executor.device import Device
from executor.protocol import parse_operation, result
from executor.titlebar import TitleMemory, decide, parse_choice
from fakes import FakeModels, FakePC, assert_valid, op, schema_validator, screen_with_bar
from matching import entry_coverage, title_key, window_allowed

STEEL = ["Steel Office Sim*", "受発注*入力*", "更新", "出荷票*プレビュー*"]
BOX = [156.25, 1000 * 40 / 1080, 781.25, 1000 * 800 / 1080]     # (300,40)-(1500,800) on 1920x1080
ORDER = [14, 14, 14, 14, 14, 14, 14]                               # "受発注同時入力"
OTHER = [14, 30, 14, 8, 14, 22]


@pytest.fixture
def env(monkeypatch):
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    models.win_box = BOX
    return pc, models, Actions(Device(pc))


def run(actions, msg, allowed):
    return asyncio.run(actions.run(parse_operation(msg), allowed))


def asked_bar(models):
    return sum(1 for _, p in models.calls if p.startswith("The image is the TITLE BAR"))


# --- matching ------------------------------------------------------------------------

def test_title_key_sets_spaces_and_brackets_aside():
    a = title_key("Steel Office Sim Ver.0.1 (研修用シミュレーター)")
    assert a == title_key("Steel Office Sim Ver.0.1（研修用シミュレーター）")
    assert a == title_key("Steel Office Sim Ver 0.1(研修用シミュレーター)")
    assert window_allowed("Steel Office Sim Ver0.1（研修用シミュレーター）",
                          ["Steel Office Sim Ver.0.1 (研修用シミュレーター)"])
    assert window_allowed("Notepad++", ["* - Notepad"]) is None       # punctuation of a pattern counts


def test_strict_window_match_has_no_near_spelling():
    assert window_allowed("受発注即時入力", ["受発注同時入力"]) == "受発注同時入力"   # 85 % rule
    assert window_allowed("受発注即時入力", ["受発注同時入力"], loose=False) is None


def test_entry_coverage_and_decide():
    assert entry_coverage("受発注*入力*", "受完/却同時入力") == pytest.approx(0.6)
    assert decide("受完/却同時入力", "受発注*入力*", STEEL) == "受発注*入力*"
    assert decide("加工指示", "受発注*入力*", STEEL) is None            # chosen, but nothing like it
    assert decide("受発注同時入力", None, STEEL) == "受発注*入力*"       # read right: no choice needed
    assert parse_choice('{"title": "受発注同時入力", "choice": "2"}', STEEL) == ("受発注同時入力", STEEL[1])
    assert parse_choice('{"title": "x", "choice": 9}', STEEL) == ("x", None)
    assert parse_choice("garbage", STEEL) == ("", None)


def test_a_name_of_the_list_copied_back_is_no_reading():
    """Live 2026-12-05: YouTube in front, the bar 'read' as the pattern itself."""
    assert parse_choice('{"title": "受発注*入力*", "choice": 2}', STEEL) == ("", None)
    assert parse_choice('{"title": "受発注*入力", "choice": 2}', STEEL) == ("", None)
    assert parse_choice('{"title": "Steel Office Sim*", "choice": 1}', STEEL) == ("", None)
    # Notepad's leading 'unsaved' mark is a real title
    assert parse_choice('{"title": "*memo.txt - Notepad", "choice": 1}',
                        ["* - Notepad"]) == ("*memo.txt - Notepad", "* - Notepad")


def test_a_copied_pattern_does_not_accept_another_window(env):
    pc, models, actions = env
    pc.region_for = screen_with_bar(OTHER)
    models.title = "YouTube - Brave"
    models.choice = '{"title": "受発注*入力*", "choice": 2}'
    out = run(actions, op("scan_form", target={"description": "受発注同時入力",
                                               "window": "受発注*入力*"}), STEEL)
    assert out.status == "wrong_window" and pc.inputs() == []


# --- learnt title bars ------------------------------------------------------------------

def _strip(pattern, shift=0):
    region_for = screen_with_bar(pattern, bar=(300 + shift, 40, 1500 + shift, 800))
    return region_for([252, 32, 1296, 59])


def test_a_learnt_title_bar_is_recognised_by_its_pixels():
    mem, screen, box = TitleMemory(), (1920, 1080), (300, 40, 1500, 800)
    assert mem.learn("受発注同時入力", "受発注同時入力", _strip(ORDER), (252, 32), box, screen)
    # the model's box moved a little: still found
    assert mem.find(_strip(ORDER, 6), (252, 32), (306, 40, 1506, 800),
                    screen) == ("受発注同時入力", "受発注同時入力")
    assert mem.find(_strip(OTHER), (252, 32), box, screen) is None
    assert mem.find(_strip(ORDER), (252, 32), box, (1280, 720)) is None


def test_one_glyph_of_difference_is_another_title():
    mem, screen, box = TitleMemory(), (1920, 1080), (300, 40, 1500, 800)
    mem.learn("受発注同時入力", "受発注同時入力", _strip(ORDER), (252, 32), box, screen)
    one_off = list(ORDER)
    one_off[3] = 8                                                   # 同 -> 即
    assert mem.find(_strip(one_off), (252, 32), box, screen) is None


def test_an_empty_bar_is_not_learnt():
    blank = io.BytesIO()
    Image.new("L", (1296, 59), 255).save(blank, format="PNG")
    assert not TitleMemory().learn("x", "x", blank.getvalue(), (252, 32), (300, 40, 1500, 800),
                                   (1920, 1080))


# --- the incident of 2026-12-04, end to end --------------------------------------------

def test_misread_title_is_corrected_from_the_title_bar(env):
    """Run 2: the whole screenshot reads '受完/却同時入力' (and the app name was glued on):
    the bar read at full resolution, choosing among the allowed names, says it is
    '受発注*入力*' -> ok; the title is reported without the glued app name."""
    pc, models, actions = env
    pc.region_for = screen_with_bar(ORDER)
    models.title, models.app = "受完/却同時入力", "Steel Office Sim Ver 0.1 (研修用シミュレーター)"
    models.choice = '{"title": "受発注同時入力", "choice": 2}'
    out = run(actions, op("click", target={"description": "受注日"}), STEEL)
    assert out.status == "ok"
    assert out.window == "受発注同時入力" and out.window_entry == "受発注*入力*"
    assert out.window_source in ("titlebar", "template")
    assert "Steel Office Sim" not in out.window


def test_a_wrong_window_stays_wrong(env):
    pc, models, actions = env
    pc.region_for = screen_with_bar(OTHER)
    models.title, models.app = "加工指示", "Steel Office Sim"
    models.choice = '{"title": "加工指示", "choice": 2}'               # the model picks anyway
    out = run(actions, op("click", target={"description": "受注日"}), STEEL)
    assert out.status == "wrong_window" and pc.inputs() == []
    assert out.window == "加工指示"


def test_second_look_needs_no_reading(env):
    """Once accepted, the bar is recognised by its pixels: a misread whole-screen
    title costs no question about the bar."""
    pc, models, actions = env
    pc.region_for = screen_with_bar(ORDER)
    allowed = ["受発注同時入力"]
    models.title = "受発注同時入力"
    models.choice = '{"title": "受発注同時入力", "choice": 1}'          # the bar read once: learnt
    assert run(actions, op("screenshot", target={}), allowed).window == "受発注同時入力"
    assert asked_bar(models) == 1
    models.title = "受完/却同時入力"                                    # misread later
    out = run(actions, op("screenshot", target={}), allowed)
    assert out.window == "受発注同時入力" and out.window_source == "template"
    assert asked_bar(models) == 1                                     # no new question


def test_wait_for_target_window_ends_when_it_is_in_front(env):
    """Run 1: the description's kanji were looked for on the whole screen for 40 s.
    With target.window the window in front decides, its bar looked at closely."""
    pc, models, actions = env
    pc.region_for = screen_with_bar(ORDER)
    models.windows = [("Steel Office Sim Ver.0.1（研修用シミュレーター）", BOX)]
    models.title = "受発注即時入力"
    models.choice = '{"title": "受発注同時入力", "choice": 1}'
    out = run(actions, op("wait", target={"description": "受発注同時入力のウィンドウ",
                                          "window": "受発注同時入力"}, timeout_s=5),
              ["Steel Office Sim*", "受発注同時入力"])
    assert out.status == "ok" and out.window == "受発注同時入力"
    assert not any(p.startswith("Trên màn hình có thấy") for _, p in models.calls)


def test_wait_timeout_says_why_and_shows_the_screen(env):
    pc, models, actions = env
    models.title = "Tờ khai nhập khẩu"
    out = run(actions, op("wait", target={"description": "hộp thoại Thông báo",
                                          "window": "Thông báo"}, timeout_s=1),
              ["Tờ khai nhập khẩu", "Thông báo"])
    assert out.status == "timeout"
    assert "Tờ khai nhập khẩu" in out.error["message"] and "Thông báo" in out.error["message"]
    assert out.frame_after                                          # nothing touched, still a picture


# --- read_back -----------------------------------------------------------------------------

def test_a_near_reading_is_confirmed_on_the_same_picture(env):
    pc, models, actions = env
    models.title = "受発注同時入力"
    models.field, models.confirm = "受発注即時入力", "CO"               # 同 misread as 即
    out = run(actions, op("type", value="受発注同時入力", target={"description": "連絡事項"}),
              ["受発注同時入力"])
    assert out.status == "ok" and out.read_back == "受発注同時入力"
    assert out.read_back_source == "confirmed"


def test_a_reading_equal_but_for_width_is_the_value(env):
    pc, models, actions = env
    models.title = "受発注同時入力"
    models.field = "三菱/１"                                         # '／' '1' read half / full width
    out = run(actions, op("type", value="三菱／1", target={"description": "行摘要"}),
              ["受発注同時入力"])
    assert out.read_back == "三菱／1" and out.read_back_source == "vision"
    assert not any("có đúng NGUYÊN VĂN" in p for _, p in models.calls)


def test_a_far_reading_is_never_confirmed(env):
    pc, models, actions = env
    models.title = "受発注同時入力"
    models.field, models.confirm = "", "CO"                         # empty field: never "agreed"
    out = run(actions, op("type", value="三菱／1", target={"description": "行摘要"}),
              ["受発注同時入力"])
    assert out.read_back == "" and out.read_back_source == "vision"
    assert not any("có đúng NGUYÊN VĂN" in p for _, p in models.calls)


def test_a_denied_confirmation_keeps_the_reading(env):
    pc, models, actions = env
    models.title = "受発注同時入力"
    models.field = "三菱／7"
    out = run(actions, op("type", value="三菱／1", target={"description": "行摘要"}),
              ["受発注同時入力"])
    assert out.read_back == "三菱／7" and out.read_back_source == "vision"


def test_new_result_fields_fit_the_schema():
    msg = result("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002",
                 "ok", window="受発注同時入力", window_source="template",
                 window_entry="受発注*入力*", read_back="x", read_back_source="confirmed")
    assert msg["window_source"] == "template" and msg["read_back_source"] == "confirmed"
    assert_valid(schema_validator(), msg)
    assert "window_source" not in result("00000000-0000-0000-0000-000000000001",
                                         "00000000-0000-0000-0000-000000000002", "ok")
