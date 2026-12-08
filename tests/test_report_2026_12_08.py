"""0.6.5 (2026-12-08): run 10 of AgentOffice (report/2026-12-08_run10_cho_cua_so).

A. `wait` for 「更新」 timed out three times, the window in front reported as '名品名':
   the model's box began ~20 px above the dialog, on the column headers of
   受発注同時入力 behind it, and the title line cut out was that row (「商品名」). Now
   the line under it is read when the first is no allowed window; `wait` asks with
   the session's names (a list of one name made the model answer that name for any
   strip), and knows a learnt bar again by its pixels.
B. The mouse left on a box is moved off it before its picture (field_shot), the
   blinking text caret is left out of it, and `move_pointer` moves the mouse off a
   box on AgentOffice's request.
C. 「得意先備考1:」 6 px from the window's left border had no text_run: its ink was
   joined to the border line.

The screenshots are the report's own (1280x720 JPEG; native captures = that x1.5)."""
import asyncio
import io
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

import formscan
import llm
from executor import actions as actions_mod
from executor.actions import caret_free
from executor.protocol import parse_operation
from executor.titlebar import bar_line, next_line_top, strip_box
from test_report_2026_12_06 import STEEL, b1000, steel  # noqa: F401
from test_scan_form import CODE_AT, comp_at, component_op, env, run, scan_op  # noqa: F401
from fakes import op

FIX = Path(__file__).parent / "fixtures"
WAIT_SHOT = "steel_run10_koshin_wait.jpg"
NAMES = STEEL + ["更新"]
KOSHIN = (693, 259, 1223, 553)           # the 「更新」 dialog on the 1920x1080 screen
HIGH = (693, 237, 1223, 553)             # the model's box, 22 px too high (on 「商品名」's row)


def big(name):
    img = cv2.imread(str(FIX / name))
    return cv2.resize(img, (1920, 1080), interpolation=cv2.INTER_CUBIC)


def strip_of(screen, box):
    x, y, w, h = strip_box(box, 1920, 1080)
    return cv2.imencode(".png", screen[y:y + h, x:x + w])[1].tobytes(), (x, y)


def on_1280(box):
    return b1000(*(round(v / 1.5) for v in box))


def bar_answer(title):
    return json.dumps({"title": title, "choice": 0}, ensure_ascii=False)


def wait_op(timeout=2):
    return op("wait", id="w", timeout_s=timeout, capture="after",
              target={"description": "「計上して発行 (F1)」ボタンのある「更新」ダイアログが開いている",
                      "window": "更新"})


def run_wait(actions, msg):
    return asyncio.run(actions.run(parse_operation(msg), NAMES))


def prompts(models, monkeypatch):
    """Every prompt the model is sent (whole)."""
    seen = []
    chat = models.chat

    async def spy(**kw):
        seen.append(kw["messages"][0]["content"])
        return await chat(**kw)
    monkeypatch.setattr(llm, "chat", spy)
    return seen


# --- A: the title line of a window behind ---------------------------------------------

def test_a_box_too_high_puts_the_row_behind_first_and_the_title_line_next():
    """Pixels only: from the box 22 px too high, the first line of text is not 「更新」's
    title line; the line under it is (where the right box finds it)."""
    screen = big(WAIT_SHOT)
    strip, origin = strip_of(screen, HIGH)
    first = bar_line(strip, origin, HIGH, 1080, scr_w=1920)
    strip_ok, origin_ok = strip_of(screen, KOSHIN)
    title = bar_line(strip_ok, origin_ok, KOSHIN, 1080, scr_w=1920)
    assert first and title and first[3] < title[1]           # another row, above the bar
    top = next_line_top(strip, origin, HIGH, 1080, scr_w=1920)
    assert top is not None and abs(top - title[1]) <= 2


def test_wait_reads_the_line_under_a_row_of_the_window_behind(steel, monkeypatch, capsys):
    """18:16:58 replayed: the box from the whole-screen reading starts on 「商品名」's row;
    that line reads '名品名' - the line under it is read and is 「更新」: the wait is over
    (run 10: three timeouts, then the operator skipped the step)."""
    pc, models, actions = steel(WAIT_SHOT, active=150)
    models.title, models.win_box = "更新", on_1280(HIGH)
    models.choice = [bar_answer("名品名"), bar_answer("更新")]
    out = run_wait(actions, wait_op())
    assert out.status == "ok", out.error
    assert out.window == "更新" and out.window_entry == "更新"
    assert "dòng kế dưới là thanh tiêu đề" in capsys.readouterr().out
    assert pc.inputs() == []


def test_the_bar_is_learnt_on_the_title_line_and_known_again_without_the_model(steel, monkeypatch):
    """After that wait, 「更新」 is known by the learnt bar's pixels at its place (drawn
    active) - what each further look of a wait tries first: no model call."""
    pc, models, actions = steel(WAIT_SHOT, active=150)
    models.title, models.win_box = "更新", on_1280(HIGH)
    models.choice = [bar_answer("名品名"), bar_answer("更新")]
    assert run_wait(actions, wait_op()).status == "ok"
    asked = len(models.calls)
    win = asyncio.run(actions._target_bar_active("更新"))
    assert win is not None and win.entry == "更新" and win.active
    assert abs(win.box[1] - HIGH[1]) >= 15                   # the box moved to the title line
    assert len(models.calls) == asked
    monkeypatch.setattr(actions_mod, "ACTIVE_CONTRAST", 255)  # drawn greyed: not taken
    assert asyncio.run(actions._target_bar_active("更新")) is None


def test_a_wait_whose_window_is_already_in_front_looks_once(steel, monkeypatch):
    """The look before the skill found 「更新」 in front: the wait is over, no second
    whole-screen reading."""
    pc, models, actions = steel(WAIT_SHOT, active=150)
    seen = prompts(models, monkeypatch)
    models.title, models.win_box = "更新", on_1280(KOSHIN)
    models.choice = bar_answer("更新")
    assert run_wait(actions, wait_op()).status == "ok"
    from executor.window import WINDOW_PROMPT
    assert sum(1 for p in seen if p == WINDOW_PROMPT) == 1


def test_wait_asks_with_the_session_names(steel, monkeypatch):
    """The title bar question lists the session's windows and target.window, as
    open_window's does - not target.window alone."""
    pc, models, actions = steel(WAIT_SHOT, active=150)
    monkeypatch.setattr(actions_mod.Actions, "_already_in_front", lambda self, op: False)
    monkeypatch.setattr(actions.titles, "find", lambda *a, **k: None)
    seen = prompts(models, monkeypatch)
    models.title, models.win_box = "更新", on_1280(KOSHIN)
    models.choice = bar_answer("更新")
    assert run_wait(actions, wait_op()).status == "ok"
    bar_prompts = [p for p in seen if p.startswith("The image is the TITLE BAR")]
    assert len(bar_prompts) >= 2 and all(name in bar_prompts[-1] for name in NAMES)


def test_wait_without_the_second_line_times_out_saying_where_it_read(steel, monkeypatch):
    """As up to 0.6.4: only the first line read -> timeout, the window in front called
    '名品名'. The message now says where the title was read."""
    pc, models, actions = steel(WAIT_SHOT, active=150)

    async def no_second(*a, **k):
        return None
    monkeypatch.setattr(actions, "_read_line_under", no_second)
    models.title, models.win_box = "更新", on_1280(HIGH)
    # the look before the wait reads 「更新」 (run 10: with the session's names), the
    # wait's own looks '名品名'
    models.choice = [bar_answer("更新")] + [bar_answer("名品名")] * 5000
    monkeypatch.setattr(actions, "_target_bar_active", no_second)
    monkeypatch.setattr(actions.titles, "find", lambda *a, **k: None)
    monkeypatch.setattr(actions_mod.Actions, "_already_in_front", lambda self, op: False)
    out = run_wait(actions, wait_op(timeout=1))
    assert out.status == "timeout"
    assert "'名品名'" in out.error["message"] and "top of box" in out.error["message"]


def test_another_allowed_window_in_front_does_not_end_the_wait(steel, monkeypatch):
    """With the session's names asked, a match on ANOTHER allowed window is no
    success: the wait goes on until target.window is in front."""
    pc, models, actions = steel(WAIT_SHOT, active=150)
    models.title, models.win_box = "受発注同時入力", b1000(410, 35, 1100, 470)
    models.choice = bar_answer("受発注同時入力")
    out = run_wait(actions, wait_op(timeout=1))
    assert out.status == "timeout"
    assert out.window_entry == "受発注*入力*"


# --- B: the pointer and the caret out of the box's picture -------------------------------

def field(caret=False, text="三菱/1"):
    im = Image.new("L", (210, 45), 255)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 209, 44], outline=120)
    d.rectangle([8, 14, 60, 30], fill=30)                  # the text
    if text != "三菱/1":
        d.rectangle([70, 14, 120, 30], fill=30)
    if caret:
        d.line([64, 8, 64, 37], fill=0)                    # the caret right after it
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def test_of_two_pictures_the_one_without_the_caret_is_kept():
    shown, hidden = field(caret=True), field()
    assert caret_free(shown, hidden) == hidden
    assert caret_free(hidden, shown) == hidden
    assert caret_free(hidden, hidden) == hidden


def test_any_other_difference_keeps_the_later_picture():
    """More than a thin upright strip changed: the field was still changing."""
    old, new = field(), field(text="三菱/12")
    assert caret_free(old, new) == new


def test_the_caret_of_the_report_is_told_apart():
    """The report's own picture (「三菱／1」 + caret): with the caret's column painted
    out, that picture is the one kept."""
    shot = cv2.imread(str(FIX / "steel_run10_caret_cell.png"), cv2.IMREAD_GRAYSCALE)
    dark = (shot < 128).sum(axis=0)
    rows = shot.shape[0]
    tall = [x for x in range(30, shot.shape[1]) if dark[x] >= 0.33 * rows]
    assert tall, "no caret column found"
    x = tall[-1]                                   # the caret: right of the 「1」
    clean = shot.copy()
    clean[:, x] = shot[:, x + 6]                   # the empty field right of it
    with_caret = cv2.imencode(".png", shot)[1].tobytes()
    without = cv2.imencode(".png", clean)[1].tobytes()
    assert caret_free(with_caret, without) == without


def moves(pc):
    return [a for t, a in pc.calls if t == "move"]


def inside(box, origin, point, pad=4):
    x, y, w, h = box
    return (origin[0] + x - pad <= point[0] <= origin[0] + x + w + pad
            and origin[1] + y - pad <= point[1] <= origin[1] + y + h + pad)


def test_after_typing_the_mouse_is_moved_off_to_a_blank_point(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    out = run(actions, component_op("type", form, code, value="00000402"))
    assert out.status == "ok", out.error
    origin = screen.client_origin()
    parked = moves(pc)
    assert len(parked) == 1
    point = (parked[0]["x"], parked[0]["y"])
    assert not any(inside(c["box"], origin, point, pad=0) for c in form["components"])
    assert not inside(code["box"], origin, point)
    calls = [t for t, _ in pc.calls]
    assert calls.index("move") > max(i for i, t in enumerate(calls) if t == "click")
    assert not out.acted if hasattr(out, "acted") else True


def test_a_read_with_the_mouse_elsewhere_moves_nothing(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    out = run(actions, component_op("read", form, code))
    assert out.status == "ok", out.error
    assert moves(pc) == []


def test_move_pointer_moves_off_the_box_and_touches_nothing(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    out = run(actions, component_op("move_pointer", form, code, capture="none"))
    assert out.status == "ok", out.error
    assert pc.inputs() == [] and not actions.d.touched
    point = (out.point["x"], out.point["y"])
    assert moves(pc) == [{"x": point[0], "y": point[1]}]
    origin = screen.client_origin()
    assert not any(inside(c["box"], origin, point, pad=0) for c in form["components"])


def test_move_pointer_needs_a_component(env):
    pc, models, screen, actions, _ = env
    out = run(actions, op("move_pointer", id="m", target={"description": "x", "window": "受発注*入力*"}))
    assert out.status == "failed" and out.error["code"] == "missing_target"
    assert pc.calls == [] or moves(pc) == []


# --- C: a label at the window's left border ---------------------------------------------

def test_a_label_next_to_the_window_border_is_a_text_run():
    img = cv2.imread(str(FIX / "steel_run10_biko1_left.jpg"))
    img = cv2.resize(img, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
    scan = formscan.detect(img, None)
    row = [c for c in scan.components if 880 <= c.box[1] <= 900]
    labels = [c for c in row if c.shape == "text_run"]
    boxes = [c for c in row if c.shape == "input_box"]
    assert len(boxes) == 3 and len(labels) == 3
    first = min(labels, key=lambda c: c.box[0])
    assert first.box[0] < 40 and first.box[0] + first.box[2] < min(b.box[0] for b in boxes)


@pytest.mark.parametrize("name", ["steel_run1_buoc14_sunpo_filled.png", "steel_koshin_dialog.png"])
def test_no_long_line_is_taken_for_text(name):
    """Borders and frames removed before letters are joined: no text_run is long and
    thin (a line), on the screens scanned before."""
    img = cv2.imread(str(FIX / name))
    scan = formscan.detect(img, None)
    for c in scan.components:
        if c.shape == "text_run":
            x, y, w, h = c.box
            assert not (w > 60 and h <= 2) and not (h > 60 and w <= 2)
