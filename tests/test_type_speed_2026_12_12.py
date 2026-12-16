"""0.6.9 (2026-12-12): `type` shorter (run 81674a23: 98 types, 10.2 s each, 66 % of the
executor's time), the same checks:
A. The screenshot select_all takes before Ctrl+A is also the guard's look before that
   key: no second screenshot right after it.
B. The second picture of the field (the blinking caret) is taken after the window
   check that follows the action, which fills CARET_WAIT, not after a bare sleep.
C. _settle takes its first screenshot at once."""
import asyncio
import time
from types import SimpleNamespace

import cv2

from executor import actions as actions_mod
from executor.actions import Actions
from test_scan_form import CLIENT, CODE_AT, comp_at, component_op, env, run, scan_op  # noqa: F401


def field_rect(screen, comp):
    ox, oy = screen.client_origin()
    x, y, w, h = comp["box"]
    return [ox + x - 4, oy + y - 4, w + 8, h + 8]


def full_shots(calls):
    return [i for i, (t, a) in enumerate(calls) if t == "screenshot" and not a.get("region")]


def test_one_screenshot_between_the_click_and_ctrl_a(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    pc.calls.clear()
    out = run(actions, component_op("type", form, comp_at(form, *CODE_AT), value="00000402"))
    assert out.status == "ok", out.error
    calls = pc.calls
    click = next(i for i, (t, _) in enumerate(calls) if t == "click")
    ctrl_a = next(i for i, (t, a) in enumerate(calls) if t == "hotkey" and a.get("combo") == "ctrl+a")
    assert len([i for i in full_shots(calls) if click < i < ctrl_a]) == 1
    assert pc.typed() == "00000402"


def test_a_window_in_front_after_the_click_still_stops_before_ctrl_a(env, monkeypatch):
    """The screenshot shared with select_all is a real look: another window in front
    there stops the type before Ctrl+A, as the guard's own screenshot did."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form

    def other_window(tool, args):
        if tool == "click":
            screen.focus = (args["x"], args["y"])
            screen.covers.append((200, 150, 1700, 900))
            models.title, models.choice = "Chat", '{"title": "Chat", "choice": 1}'
    pc.on_input = other_window
    out = run(actions, component_op("type", form, comp_at(form, *CODE_AT), value="00000402"))
    assert out.status == "wrong_window", (out.status, out.error)
    assert not any(t == "hotkey" and a.get("combo") == "ctrl+a" for t, a in pc.calls)
    assert pc.pasted == []


def test_the_caret_picture_comes_after_the_window_check(env, monkeypatch):
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)

    def elsewhere():                       # the form changes away from the field
        h, w = screen.window.shape[:2]
        cv2.rectangle(screen.window, (w - 200, h - 120), (w - 60, h - 60), (0, 0, 160), -1)
    hooks.append(elsewhere)
    window = actions._window

    async def spy(frame, *a, **kw):
        pc.calls.append(("_window", {}))
        return await window(frame, *a, **kw)
    monkeypatch.setattr(actions, "_window", spy)
    monkeypatch.setattr(actions_mod, "CARET_WAIT", 0.3)
    times = []
    region = pc.region_for

    def timed(r):
        if list(r) == field_rect(screen, code):
            times.append(time.monotonic())
        return region(r)
    pc.region_for = timed
    pc.calls.clear()
    out = run(actions, component_op("type", form, code, value="00000402"))
    assert out.status == "ok", out.error
    assert out.form_changed is True and out.field_png
    rect = field_rect(screen, code)
    pictures = [i for i, (t, a) in enumerate(pc.calls) if t == "screenshot" and a.get("region") == rect]
    assert len(pictures) == 2
    checks = [i for i, (t, _) in enumerate(pc.calls) if t == "_window"]
    assert any(pictures[0] < i < pictures[1] for i in checks)
    assert pictures[1] == len(pc.calls) - 1                  # the last thing of the op
    assert times[1] - times[0] >= 0.3 - 0.01                 # still CARET_WAIT apart


def test_a_read_takes_one_picture(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    pc.calls.clear()
    out = run(actions, component_op("read", form, code))
    assert out.status == "ok" and out.field_png
    rect = field_rect(screen, code)
    assert sum(1 for t, a in pc.calls if t == "screenshot" and a.get("region") == rect) == 1


def test_settle_takes_its_first_screenshot_at_once(monkeypatch):
    sleeps, frames = [], iter([b"a", b"b", b"b"])

    async def sleep(s):
        sleeps.append(s)

    async def screenshot():
        return next(frames)
    monkeypatch.setattr(actions_mod.asyncio, "sleep", sleep)
    monkeypatch.setattr(actions_mod, "same_screen", lambda a, b: a == b)
    fake = SimpleNamespace(d=SimpleNamespace(screenshot=screenshot))
    assert asyncio.run(Actions._settle(fake)) == b"b"
    assert sleeps == [actions_mod.SETTLE_DELAY] * 2          # 3 shots, no sleep before the first
