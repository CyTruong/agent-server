"""0.7.1 (2026-12-21) P1: the window in front known without the model when NOTHING is
new on the screen since it was confirmed (executor/winmemory.py).

What must never happen: the memory answering "the same window" while a new window
lies over it, or after it lost the focus. Every such screen must go to the model.
The screenshots are the reports' own (1280x720 JPEG; the native captures that
enlarged to 1920x1080, as in test_report_2026_12_06); ACTIVE_CONTRAST 150 there."""
import asyncio
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from executor import actions as actions_mod
from executor import window as window_mod
from executor import winmemory as wm
from executor.actions import Actions
from executor.device import Device
from executor.protocol import parse_operation
from executor.window import Window
from fakes import FakeModels, FakePC, op
from test_report_2026_12_06 import STEEL, b1000, choice
from test_scan_form import env  # noqa: F401

FIX = Path(__file__).parent / "fixtures"
RUN9 = "steel_run9_juhacchu_active.jpg"           # 受発注同時入力 active, the menu greyed beside
JUHACCHU = [225, 48, 873, 679]                     # the model's box (0..1000)
TITLE_1280 = (307, 38, 397, 53)                    # 受発注's title text on the screenshot
TITLE_1920 = (455, 52, 600, 84)                    # ... natively


class Screen:
    """The PC's screen: a 1280x720 screenshot and its native 1920x1080 picture, both
    changeable (a dialog drawn on both; a change only the native capture shows)."""

    def __init__(self, name):
        self.set(cv2.imread(str(FIX / name)))

    def set(self, img):
        self.img = img.copy()
        self.big = cv2.resize(img, (1920, 1080), interpolation=cv2.INTER_CUBIC)

    def frame(self, _):
        return cv2.imencode(".jpg", self.img)[1].tobytes()

    def region(self, r):
        x, y, w, h = r
        return cv2.imencode(".png", self.big[y:y + h, x:x + w])[1].tobytes()

    def draw_window(self, x0, y0, x1, y1):
        """A window (1280 coordinates) on both pictures: white, a border, a dark title
        bar with text blocks, two buttons."""
        img = self.img.copy()
        cv2.rectangle(img, (x0, y0), (x1, y1), (255, 255, 255), -1)
        cv2.rectangle(img, (x0, y0), (x1, y1), (60, 60, 60), 1)
        cv2.rectangle(img, (x0 + 1, y0 + 1), (x1 - 1, y0 + 20), (230, 230, 230), -1)
        for i in range(4):
            cv2.rectangle(img, (x0 + 8 + i * 14, y0 + 6), (x0 + 18 + i * 14, y0 + 15), (0, 0, 0), -1)
        cv2.rectangle(img, (x1 - 60, y1 - 22), (x1 - 10, y1 - 8), (90, 90, 90), 1)
        self.set(img)


@pytest.fixture
def live(monkeypatch):
    def make(name=RUN9):
        screen = Screen(name)
        pc = FakePC()
        pc.frame_for, pc.region_for = screen.frame, screen.region
        models = FakeModels().install(monkeypatch)
        monkeypatch.setattr(actions_mod, "ACTIVE_CONTRAST", 150)
        models.title, models.win_box = "受発注同時入力", JUHACCHU
        models.choice = choice("受発注同時入力")
        return pc, models, screen, Actions(Device(pc))
    return make


def window_asks(models):
    return sum(1 for _, p in models.calls if p == window_mod.WINDOW_PROMPT[:40])


def look(actions):
    async def go():
        frame = await actions.d.screenshot()
        actions._allowed = STEEL
        return await actions._window(frame)
    return asyncio.run(go())


def trusted(pc, models, screen, actions):
    """Looks until the memory is trusted for 受発注 (1 confirmation + 3 in shadow)."""
    for _ in range(4):
        win = look(actions)
        assert win.entry == "受発注*入力*" and win.active is True
    assert window_asks(models) == 4
    return win


# --- shadow first, then no model ---------------------------------------------------------

def test_the_model_is_still_asked_until_it_agreed_three_times(live, capsys):
    pc, models, screen, actions = live()
    for n in range(1, 5):
        win = look(actions)
        assert window_asks(models) == n                      # shadow: the model each time
        assert win.entry == "受発注*入力*"
    out = capsys.readouterr().out
    assert "P1 chạy thử 0/3" in out and "(3/3) -> từ giờ cửa sổ này không gọi model" in out
    win = look(actions)
    assert window_asks(models) == 4                          # trusted: no model
    assert win.entry == "受発注*入力*" and win.active is True and win.source == "template"
    assert win.box == actions.winmem.look.window.box
    assert "không gọi model" in capsys.readouterr().out


def test_operations_in_a_row_use_the_memory_once_trusted(live):
    """`key` F10 five times on an unchanged screen: the look before each key, and the
    screenshot after it moves the confirmed look on (nothing changed elsewhere)."""
    pc, models, screen, actions = live()
    for i in range(6):
        out = asyncio.run(actions.run(parse_operation(op(
            "key", id=f"k{i}", value="f10",
            target={"description": "行複写", "window": "受発注*入力*"})), STEEL))
        assert out.status == "ok", out.error
    assert window_asks(models) == 4
    assert [t for t, _ in pc.inputs()] == ["hotkey"] * 6


# --- a new window over it: always the model ---------------------------------------------

@pytest.mark.parametrize("box", [
    (520, 260, 900, 480),        # a dialog over the form
    (1040, 600, 1180, 660),      # a small box far from the title bar
    (330, 30, 600, 70),          # a window over the title bar only
])
def test_a_new_window_anywhere_sends_the_look_to_the_model(live, box, capsys):
    pc, models, screen, actions = live()
    trusted(pc, models, screen, actions)
    capsys.readouterr()
    screen.draw_window(*box)
    models.title, models.win_box = "更新", b1000(*box)
    models.choice = json.dumps({"title": "更新", "choice": 0}, ensure_ascii=False)
    win = look(actions)
    assert window_asks(models) == 5                          # the model looked
    assert "thanh tiêu đề y hệt" not in capsys.readouterr().out
    assert win.entry != "受発注*入力*"                        # not the window under it


def test_the_title_turning_pale_on_the_screenshot_is_a_change(live):
    """Another window took the focus (no window drawn over this one): the title's
    glyphs turn grey (0 -> ~137 on the screenshot)."""
    pc, models, screen, actions = live()
    trusted(pc, models, screen, actions)
    img = screen.img.copy()
    x0, y0, x1, y1 = TITLE_1280
    part = img[y0:y1, x0:x1]
    part[part < 110] = 137
    screen.set(img)
    look(actions)
    assert window_asks(models) == 5


def test_a_change_only_the_native_bar_shows_still_goes_to_the_model(live, capsys):
    """The screenshot is pixel for pixel the confirmed one, but the bar captured
    natively is not (its title drawn pale): the second signal stops the memory."""
    pc, models, screen, actions = live()
    trusted(pc, models, screen, actions)
    x0, y0, x1, y1 = TITLE_1920
    part = screen.big[y0:y1, x0:x1]
    part[part < 100] = 133
    look(actions)
    assert window_asks(models) == 5
    assert "thanh tiêu đề (ảnh gốc) đã khác" in capsys.readouterr().out


def test_the_screen_back_as_it_was_is_the_same_window_again(live):
    """A dialog came and went (the screen pixel for pixel as confirmed): no model."""
    pc, models, screen, actions = live()
    trusted(pc, models, screen, actions)
    clean = screen.img.copy()
    screen.draw_window(520, 260, 900, 480)
    models.title, models.win_box = "更新", b1000(520, 260, 900, 480)
    models.choice = json.dumps({"title": "更新", "choice": 0}, ensure_ascii=False)
    look(actions)                                            # unknown title: not confirmed
    assert window_asks(models) == 5
    screen.set(clean)
    win = look(actions)
    assert window_asks(models) == 5 and win.entry == "受発注*入力*"


def test_a_small_change_is_logged_with_where_it_was(live, capsys):
    pc, models, screen, actions = live()
    trusted(pc, models, screen, actions)
    img = screen.img.copy()
    cv2.putText(img, "8", (1000, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 1)
    screen.set(img)
    capsys.readouterr()
    look(actions)
    assert window_asks(models) == 5
    out = capsys.readouterr().out
    assert "ở một vùng nhỏ" in out and "trên ảnh chụp" in out


def test_a_window_looked_at_wrong_is_never_kept(live):
    """A look that did not confirm an active window (no box, unknown title, greyed)
    leaves no look for the memory."""
    pc, models, screen, actions = live()
    models.win_box = None
    models.windows = [("受発注同時入力", None)]
    look(actions)
    assert actions.winmem.look is None


# --- disagreements ----------------------------------------------------------------------

def disagree_once(models, actions):
    """The model's look now reads another allowed window at the same place."""
    actions.titles._by_entry.clear()                         # read the bar again
    models.choice = choice("加工指示入力")
    win = look(actions)
    models.choice = choice("受発注同時入力")
    return win


def test_a_disagreement_starts_the_count_again_and_forgets_the_look(live, capsys):
    pc, models, screen, actions = live()
    look(actions)
    look(actions)                                            # 1 agreement
    win = disagree_once(models, actions)
    assert win.entry == "加工指示入力*"                       # the model's answer is used
    key = wm.window_key(Window("受発注同時入力", entry="受発注*入力*"))
    counts = actions.winmem.counts(key, (1920, 1080))
    assert counts["agree"] == 0 and counts["strikes"] == 1
    assert "LỆCH" in capsys.readouterr().out
    assert actions.winmem.look.window.entry == "加工指示入力*"   # the model's look


def test_three_disagreements_turn_the_memory_off_for_that_window(live):
    pc, models, screen, actions = live()
    for _ in range(wm.STRIKES_MAX):
        actions.titles._by_entry.clear()
        look(actions)                                        # confirmed: 受発注
        disagree_once(models, actions)
    actions.titles._by_entry.clear()
    look(actions)
    asked = window_asks(models)
    for _ in range(5):
        look(actions)
    assert window_asks(models) == asked + 5                  # never trusted again
    key = wm.window_key(Window("受発注同時入力", entry="受発注*入力*"))
    assert actions.winmem.disabled(key, (1920, 1080))


def test_cascaded_windows_with_one_entry_are_two_windows():
    a = Window("受発注同時入力", entry="受発注*入力*", box=(432, 52, 1676, 733),
               bar_point=(520, 66), active=True)
    b = Window("受発注照会入力", entry="受発注*入力*", box=(462, 82, 1706, 763),
               bar_point=(550, 96), active=True)
    assert Actions._same_answer(a, b) is False
    b2 = Window("受発注即時入力", entry="受発注*入力*", box=(430, 50, 1680, 735),
                bar_point=(530, 68), active=True)                # a misread, the same line
    assert Actions._same_answer(a, b2) is True
    by_map = Window("受発注同時入力", entry="受発注*入力*", box=(434, 50, 1674, 735),
                    bar_point=(847, 66), active=True)            # a third of the bar
    assert Actions._same_answer(by_map, a) is True
    beside = Window("受発注同時入力", entry="受発注*入力*", box=(0, 52, 420, 733),
                    bar_point=(100, 66), active=True)            # side by side, one title
    assert Actions._same_answer(a, beside) is False
    greyed = Window("受発注同時入力", entry="受発注*入力*", box=a.box, bar_point=a.bar_point,
                    active=False)
    assert Actions._same_answer(a, greyed) is False
    assert Actions._same_answer(a, None) is None


def test_a_window_known_by_its_map_agrees_with_the_model_later(env, capsys):
    """The look confirmed by a scan_form map (its bar point at a third of the bar),
    then operations without a map: the model's look (the title line's middle) is the
    same window - no false disagreement - and after three the model is not asked."""
    from test_scan_form import CODE_AT, comp_at, component_op, run, scan_op, window_prompts
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    out = run(actions, component_op("read", form, comp_at(form, *CODE_AT)))
    assert out.status == "ok" and out.window_source == "template"
    capsys.readouterr()
    asked = window_prompts(models)
    for i in range(5):
        out = run(actions, op("screenshot", id=f"s{i}", capture="after",
                              target={"description": "the screen"}))
        assert out.status == "ok" and out.window_entry == "受発注*入力*", out.error
    log = capsys.readouterr().out
    assert "LỆCH" not in log and "model cũng nói" in log
    assert window_prompts(models) == asked + 3


# --- the confirmed look moves on with our own steps only -------------------------------

def test_typing_moves_the_look_on_a_change_elsewhere_does_not(live):
    pc, models, screen, actions = live()
    look(actions)
    first = actions.winmem.look.frame
    img = screen.img.copy()
    cv2.putText(img, "123", (700, 300), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    screen.set(img)
    typed = screen.frame(None)
    keep = (680 / 1280, 280 / 720, 760 / 1280, 310 / 720)
    actions._advance_look(typed, keep)
    assert actions.winmem.look.frame is typed
    img = screen.img.copy()
    cv2.putText(img, "456", (900, 500), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    screen.set(img)
    other = screen.frame(None)
    actions._advance_look(other, keep)
    assert actions.winmem.look.frame is typed and typed is not first


def test_another_screen_size_forgets_the_look(live):
    pc, models, screen, actions = live()
    look(actions)
    actions.winmem.look.screen = (2560, 1440)
    look(actions)
    assert window_asks(models) == 2


def test_off_switch(live, monkeypatch):
    pc, models, screen, actions = live()
    monkeypatch.setattr(actions_mod, "WINDOW_MEMORY", False)
    for _ in range(6):
        look(actions)
    assert window_asks(models) == 6 and actions.winmem.look is None


# --- the two pixel checks on the reports' screenshots -----------------------------------

def jpg(name):
    return (FIX / name).read_bytes()


def test_quiet_on_real_screens():
    run9 = jpg(RUN9)
    assert wm.quiet(run9, run9)
    # windows swapped, uncovered, a dialog on top: never quiet
    assert not wm.quiet(jpg("steel_cascade_juhacchu_front.jpg"), jpg("steel_cascade_kakou_front.jpg"))
    assert not wm.quiet(run9, jpg("steel_menu_only.jpg"))
    assert not wm.quiet(run9, jpg("steel_run10_koshin_wait.jpg"))


def test_quiet_lets_a_caret_and_the_clock_pass_and_nothing_else():
    img = cv2.imread(str(FIX / RUN9))
    base = cv2.imencode(".jpg", img)[1].tobytes()

    def with_(draw):
        im = img.copy()
        draw(im)
        return cv2.imencode(".jpg", im)[1].tobytes()
    caret = with_(lambda im: cv2.line(im, (700, 300), (700, 312), (0, 0, 0), 1))
    clock = with_(lambda im: cv2.putText(im, "12:35", (1200, 712), cv2.FONT_HERSHEY_SIMPLEX,
                                         0.35, (255, 255, 255), 1))
    word = with_(lambda im: cv2.putText(im, "OK", (700, 300), cv2.FONT_HERSHEY_SIMPLEX,
                                        0.4, (0, 0, 0), 1))
    tiny = with_(lambda im: cv2.rectangle(im, (900, 400), (930, 412), (0, 0, 0), 1))
    assert wm.quiet(base, caret)
    assert wm.quiet(base, clock)
    assert not wm.quiet(base, word)
    assert not wm.quiet(base, tiny)
    assert wm.quiet(base, word, keep=(680 / 1280, 280 / 720, 740 / 1280, 310 / 720))
    assert not wm.quiet(base, b"not an image")


def test_same_native():
    big = cv2.resize(cv2.imread(str(FIX / RUN9), 0), (1920, 1080))
    strip = big[44:103, 384:1700].copy()
    png = cv2.imencode(".png", strip)[1].tobytes()
    assert wm.same_native(strip, png)
    pale = strip.copy()
    pale[pale < 100] = 133
    assert not wm.same_native(strip, cv2.imencode(".png", pale)[1].tobytes())
    covered = strip.copy()
    covered[10:40, 60:300] = 90                              # a window's edge over the title
    assert not wm.same_native(strip, cv2.imencode(".png", covered)[1].tobytes())
    assert not wm.same_native(strip, cv2.imencode(".png", strip[:, :-4])[1].tobytes())


# --- the counts on disk ------------------------------------------------------------------

def test_the_counts_follow_the_entry_not_the_order_number():
    a = Window("受発注同時入力 [受注NO 00129481]", entry="受発注*入力*")
    b = Window("受発注同時入力 [受注NO 00129999]", entry="受発注*入力*")
    assert wm.window_key(a) == wm.window_key(b)
    assert wm.window_key(Window("更新", entry="更新")) != wm.window_key(a)


def test_counts_are_kept_per_machine_and_screen_without_titles(tmp_path):
    mem = wm.WindowMemory(tmp_path, "test1", trust_after=3)
    key = wm.window_key(Window("受発注同時入力", entry="受発注*入力*"))
    for _ in range(3):
        mem.agree(key, (1920, 1080))
    assert mem.trusted(key, (1920, 1080))
    again = wm.WindowMemory(tmp_path, "test1", trust_after=3)
    assert again.trusted(key, (1920, 1080))
    assert not again.trusted(key, (1280, 720))               # another screen size
    assert not wm.WindowMemory(tmp_path, "test2").trusted(key, (1920, 1080))
    text = (tmp_path / "test1_1920x1080.json").read_text(encoding="utf-8")
    assert "受発注" not in text and "入力" not in json.loads(text)["windows"].__repr__()
    again.disagree(key, (1920, 1080))
    assert not wm.WindowMemory(tmp_path, "test1").trusted(key, (1920, 1080))
