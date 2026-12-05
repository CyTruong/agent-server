"""scan_form and target.component through the executor (2026-12-05): a 1920x1080 screen
holding the real 受発注同時入力 capture (tests/fixtures), the PC behind the relay faked.
Acceptance A6-A8 of reports/THIET_KE_scan_form_2026-12-05.md offline, plus the
protocol (docs/agentoffice-tra-loi-scan-form-2026-12-05.md)."""
import asyncio
import io
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import formscan
from executor import actions as actions_mod
from executor.actions import Actions
from executor.device import Device
from executor.protocol import SKILLS, parse_operation
from executor.session import Run, Session
from executor.window import WINDOW_PROMPT
from fakes import FakeModels, FakePC, assert_valid, op, schema_validator, tars_count

FIXTURE = Path(__file__).parent / "fixtures" / "steel_juhacchu_window.png"
ENTRY = "受発注*入力*"
ALLOWED = [ENTRY]
FRAME = (22, 22, 1264, 704)          # the window frame in the fixture
CLIENT = (24, 54, 1262, 702)         # its client area
CODE_AT, NAME_AT = (390, 104), (520, 104)   # 得意先 code / name, client pixels
VALIDATOR = schema_validator()


class Screen:
    """The PC's screen: a desktop, the window at `at`, things drawn over it."""

    def __init__(self, at=(300, 120)):
        self.window = cv2.imread(str(FIXTURE))
        self.at = at
        self.covers = []                      # (x0, y0, x1, y1) grey boxes on top
        self.focus = None

    def picture(self) -> np.ndarray:
        img = np.full((1080, 1920, 3), (150, 110, 80), np.uint8)
        x, y = self.at
        h, w = self.window.shape[:2]
        img[y:y + h, x:x + w] = self.window
        for x0, y0, x1, y1 in self.covers:
            cv2.rectangle(img, (x0, y0), (x1, y1), (225, 225, 225), -1)
            cv2.rectangle(img, (x0, y0), (x1, y1), (60, 60, 60), 1)
            cv2.putText(img, "Dialog", (x0 + 10, y0 + 20), cv2.FONT_HERSHEY_PLAIN, 1.0, (0, 0, 0), 1)
        return img

    def frame(self, region=None) -> bytes:
        small = cv2.resize(self.picture(), (1280, 720), interpolation=cv2.INTER_AREA)
        return cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()

    def region(self, r) -> bytes:
        x, y, w, h = r
        return cv2.imencode(".png", self.picture()[y:y + h, x:x + w])[1].tobytes()

    def client_origin(self) -> tuple:
        return self.at[0] + CLIENT[0], self.at[1] + CLIENT[1]

    def model_box(self, off=0) -> list:
        """The window's box as the model answers it (0..1000), `off` px too wide."""
        x0, y0, x1, y1 = FRAME
        ax, ay = self.at
        return [round((ax + x0 - off) * 1000 / 1920), round((ay + y0 - off) * 1000 / 1080),
                round((ax + x1 + off) * 1000 / 1920), round((ay + y1 + off) * 1000 / 1080)]

    def type_into_focus(self):
        """What a paste does: dark glyphs inside the field clicked."""
        fx, fy = self.focus
        x, y = fx - self.at[0], fy - self.at[1]
        cv2.rectangle(self.window, (x - 30, y - 4), (x + 4, y + 4), (0, 0, 0), -1)


@pytest.fixture
def env(monkeypatch):
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    screen = Screen()
    pc.frame_for = screen.frame
    pc.region_for = screen.region
    models.title, models.win_box = "受発注同時入力", screen.model_box(off=20)
    models.choice = json.dumps({"title": "受発注同時入力", "choice": 1}, ensure_ascii=False)

    def on_input(tool, args):
        if tool == "click":
            screen.focus = (args["x"], args["y"])
        if tool == "hotkey" and args.get("combo") == "ctrl+v":
            screen.type_into_focus()
            for hook in screen_hooks:
                hook()
    screen_hooks = []
    pc.on_input = on_input
    return pc, models, screen, Actions(Device(pc)), screen_hooks


def run(actions, msg):
    return asyncio.run(actions.run(parse_operation(msg), ALLOWED))


def scan_op(**options):
    return op("scan_form", id="scan", target={"description": "the 受発注同時入力 window",
                                              "window": ENTRY},
              options=options, capture="after")


def comp_at(form, x, y):
    hits = [c for c in form["components"]
            if c["box"][0] <= x < c["box"][0] + c["box"][2]
            and c["box"][1] <= y < c["box"][1] + c["box"][3]]
    return min(hits, key=lambda c: c["box"][2] * c["box"][3])


def component_op(skill, form, comp, **kw):
    target = {"description": "得意先 code box", "window": ENTRY,
              "component": {"map_id": form["map_id"], "id": comp["id"], "box": comp["box"]}}
    return op(skill, id=kw.pop("id", "t1"), target=target, **kw)


def window_prompts(models):
    return sum(1 for _, p in models.calls if p == WINDOW_PROMPT[:40])


def model_kinds(models):
    return {p[:12] for _, p in models.calls}


# --- scan_form -------------------------------------------------------------------------

def test_scan_form_maps_the_window_and_touches_nothing(env):
    pc, models, screen, actions, _ = env
    out = run(actions, scan_op())
    assert out.status == "ok", out.error
    assert pc.inputs() == [] and not actions.d.touched
    form = out.form
    assert form["map_id"].startswith("m-") and len(form["fingerprint"]) == 16
    ox, oy = screen.client_origin()
    assert form["window_box"] == {"x": ox, "y": oy, "w": CLIENT[2] - CLIENT[0],
                                  "h": CLIENT[3] - CLIENT[1]}
    assert form["window_box_source"] == "pixels"
    assert len(form["components"]) > 200 and len(form["grids"]) == 1
    image = Image.open(io.BytesIO(out.form_png))
    assert image.format == "PNG" and image.size == (CLIENT[2] - CLIENT[0], CLIENT[3] - CLIENT[1])
    assert out.window == "受発注同時入力" and tars_count(models) == 0


def test_scan_form_captures_in_bands_at_native_resolution(env):
    pc, models, screen, actions, _ = env
    out = run(actions, scan_op())
    shots = [a["region"] for t, a in pc.calls if t == "screenshot" and a.get("region")]
    wide = [r for r in shots if r[2] > 1200]
    assert len(wide) >= 2 and all(r[2] * r[3] <= 921_600 for r in wide)
    assert out.status == "ok"


def test_a_model_box_short_of_the_edge_is_captured_again_wider(env):
    """Live 2026-12-05: the model's box ended 74 px before the window's right edge, so
    the 60 px margin missed it and the map was cut from the model's box."""
    pc, models, screen, actions, _ = env
    x0, y0, x1, y1 = FRAME
    ax, ay = screen.at
    models.win_box = [round((ax + x0 - 15) * 1000 / 1920), round((ay + y0 - 5) * 1000 / 1080),
                      round((ax + x1 - 74) * 1000 / 1920), round((ay + y1 - 9) * 1000 / 1080)]
    out = run(actions, scan_op())
    assert out.status == "ok", out.error
    assert out.form["window_box_source"] == "pixels"
    ox, oy = screen.client_origin()
    assert (out.form["window_box"]["x"], out.form["window_box"]["y"]) == (ox, oy)
    assert out.form["window_box"]["w"] == CLIENT[2] - CLIENT[0]


def test_a_band_sent_as_jpeg_is_split_and_captured_again(env):
    pc, models, screen, actions, _ = env

    def region(r):
        x, y, w, h = r
        part = screen.picture()[y:y + h, x:x + w]
        if w * h > 300_000:                                   # "too big": the PC sends JPEG
            return cv2.imencode(".jpg", part)[1].tobytes()
        return cv2.imencode(".png", part)[1].tobytes()
    pc.region_for = region
    out = run(actions, scan_op())
    assert out.status == "ok"
    whole = formscan.decode(out.form_png)
    x0, y0 = screen.client_origin()
    expect = screen.picture()[y0:y0 + whole.shape[0], x0:x0 + whole.shape[1]]
    assert np.array_equal(whole, expect)


def test_scanning_the_same_form_again_keeps_the_map_without_the_model(env):
    """A9 / quick rescan: options.map_id -> the same map_id, fingerprint and ids; the
    window is known from the scanned picture and its title bar (no model)."""
    pc, models, screen, actions, _ = env
    first = run(actions, scan_op()).form
    asked = window_prompts(models)
    second = run(actions, scan_op(map_id=first["map_id"])).form
    assert second["map_id"] == first["map_id"]
    assert second["fingerprint"] == first["fingerprint"]
    assert [(c["id"], c["box"]) for c in second["components"]] == \
        [(c["id"], c["box"]) for c in first["components"]]
    assert window_prompts(models) == asked


def test_the_window_moved_keeps_the_map_with_its_new_place(env):
    pc, models, screen, actions, _ = env
    first = run(actions, scan_op()).form
    screen.at = (400, 170)
    models.win_box = screen.model_box(off=20)
    second = run(actions, scan_op(map_id=first["map_id"])).form
    assert second["map_id"] == first["map_id"]
    assert (second["window_box"]["x"] - first["window_box"]["x"],
            second["window_box"]["y"] - first["window_box"]["y"]) == (100, 50)


def test_without_map_id_a_new_map_is_made(env):
    pc, models, screen, actions, _ = env
    a = run(actions, scan_op()).form
    b = run(actions, scan_op()).form
    assert a["map_id"] != b["map_id"] and a["fingerprint"] == b["fingerprint"]


def test_scan_form_of_another_window_is_wrong_window(env):
    pc, models, screen, actions, _ = env
    msg = scan_op()
    msg["target"]["window"] = "更新"
    out = asyncio.run(actions.run(parse_operation(msg), [ENTRY, "更新"]))
    assert out.status == "wrong_window" and out.form is None and pc.inputs() == []


def test_a_window_with_nothing_to_scan_is_scan_failed(env):
    pc, models, screen, actions, _ = env
    screen.window[:] = (240, 240, 240)                  # nothing at all on it
    out = run(actions, scan_op())
    assert out.status == "failed" and out.error["code"] == "scan_failed"
    assert pc.inputs() == []


def test_scan_form_needs_target_window(env):
    pc, models, screen, actions, _ = env
    msg = scan_op()
    del msg["target"]["window"]
    out = run(actions, msg)
    assert out.status == "failed" and out.error["code"] == "missing_target"
    assert pc.calls == []


# --- target.component ----------------------------------------------------------------

def test_typing_into_a_box_of_the_map(env):
    """No pointing model, no label reading: the box's middle is clicked; its picture
    comes back (field_shot), read_back stays null."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    before = len(models.calls)
    out = run(actions, component_op("type", form, code, value="00000402"))
    assert out.status == "ok", out.error
    ox, oy = screen.client_origin()
    x, y, w, h = code["box"]
    clicks = [a for t, a in pc.inputs() if t == "click"]
    assert (clicks[0]["x"], clicks[0]["y"]) == (ox + x + w // 2, oy + y + h // 2)
    assert pc.typed() == "00000402"
    assert out.read_back is None and out.field_png is not None
    shot = Image.open(io.BytesIO(out.field_png))
    assert shot.size == (w + 8, h + 8)
    assert out.form_changed is False and out.changed_box is None
    assert len(models.calls) == before                 # not one model call
    assert out.point == {"x": ox + x + w // 2, "y": oy + y + h // 2}


def test_the_window_moved_100_px_still_hits_the_box(env):
    """A7: the window dragged after the scan - the old component lands in the box."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    screen.at = (screen.at[0] + 100, screen.at[1] + 60)
    models.win_box = screen.model_box()
    out = run(actions, component_op("type", form, code, value="00000402"))
    assert out.status == "ok", out.error
    ox, oy = screen.client_origin()
    x, y, w, h = code["box"]
    click = next(a for t, a in pc.inputs() if t == "click")
    assert (click["x"], click["y"]) == (ox + x + w // 2, oy + y + h // 2)


def test_a_covered_box_is_map_stale_and_nothing_is_pressed(env):
    """A7: another window over the box -> map_stale, not one input."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    ox, oy = screen.client_origin()
    x, y, w, h = code["box"]
    screen.covers.append((ox + x - 40, oy + y - 30, ox + x + w + 120, oy + y + h + 60))
    out = run(actions, component_op("type", form, code, value="00000402"))
    assert out.status == "not_found" and out.error["code"] == "map_stale"
    assert pc.inputs() == [] and not actions.d.touched


def test_the_window_gone_is_map_stale(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = comp_at(form, *CODE_AT)
    screen.window = np.full_like(screen.window, 200)         # another screen now
    out = run(actions, component_op("click", form, code))
    assert out.status in ("not_found", "wrong_window")
    assert pc.inputs() == []


@pytest.mark.parametrize("change", ["map", "id", "box"])
def test_an_unknown_component_is_refused_before_anything(env, change):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    code = dict(comp_at(form, *CODE_AT))
    msg = component_op("type", form, code, value="x")
    comp = msg["target"]["component"]
    if change == "map":
        comp["map_id"] = "m-unknown"
    elif change == "id":
        comp["id"] = 9999
    else:
        comp["box"] = [comp["box"][0] + 30] + comp["box"][1:]
    calls = len(pc.calls)
    out = run(actions, msg)
    assert out.status == "not_found" and out.error["code"] == "no_such_component"
    assert len(pc.calls) == calls                          # not even a screenshot


def test_a_map_of_another_session_is_unknown(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    msg = component_op("type", form, comp_at(form, *CODE_AT), value="x", session_id="Q")
    out = run(actions, msg)
    assert out.error["code"] == "no_such_component"


def test_also_shoot_returns_the_name_box_and_keeps_it_out_of_form_changed(env):
    """A8: the code typed, the software fills the name in: its picture comes back."""
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    code, name = comp_at(form, *CODE_AT), comp_at(form, *NAME_AT)

    def fill_name():
        x, y, w, h = name["box"]
        cx, cy = CLIENT[0] + x, CLIENT[1] + y
        cv2.rectangle(screen.window, (cx + 4, cy + 5), (cx + 90, cy + h - 6), (90, 40, 0), -1)
    hooks.append(fill_name)
    out = run(actions, component_op("type", form, code, value="00000402",
                                    options={"also_shoot": [name["id"], 9999]}))
    assert out.status == "ok", out.error
    assert set(out.also_pngs) == {str(name["id"])}
    assert out.also_missing == [9999]
    assert out.form_changed is False


def test_a_change_elsewhere_is_reported_with_its_box(env):
    pc, models, screen, actions, hooks = env
    form = run(actions, scan_op()).form
    code, name = comp_at(form, *CODE_AT), comp_at(form, *NAME_AT)

    def fill_name():
        x, y, w, h = name["box"]
        cx, cy = CLIENT[0] + x, CLIENT[1] + y
        cv2.rectangle(screen.window, (cx + 4, cy + 5), (cx + 90, cy + h - 6), (90, 40, 0), -1)
    hooks.append(fill_name)
    out = run(actions, component_op("type", form, code, value="00000402"))
    assert out.status == "ok" and out.form_changed is True
    x, y, w, h = out.changed_box
    nx, ny, nw, nh = name["box"]
    assert abs(x - (nx + 4)) <= 3 and abs(y - (ny + 5)) <= 3 and 80 <= w <= 92


def test_read_a_box_touches_nothing(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    out = run(actions, component_op("read", form, comp_at(form, *CODE_AT)))
    assert out.status == "ok" and pc.inputs() == []
    assert out.field_png is not None and out.read_back is None and out.form_changed is None


def test_the_picture_of_a_part_of_a_cell_holds_no_neighbour(env):
    """AgentOffice run 1: the 4th part of 寸法 came back as '.5 X  4405' - its 4 px pad
    took the next part's digits (no border between parts); live 0.5.1 with no pad:
    '< 4405' (the cut is the middle of the X). Drawn 4 px in on a side with a
    neighbour part, not padded on the cell's own border; a whole cell is padded."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form

    def part(p):
        return next(c for c in form["components"] if (c.get("grid") or {}).get("part") == p
                    and c["grid"]["r"] == 0 and c["grid"]["c"] == 2 and c["grid"]["sub"] == 1)
    for p, inset in ((0, 4), (1, 8), (3, 4)):          # first, middle, last part
        box = part(p)["box"]
        out = run(actions, component_op("read", form, part(p)))
        assert out.status == "ok"
        assert Image.open(io.BytesIO(out.field_png)).size == (box[2] - inset, box[3] + 8)
    lot = next(c for c in form["components"]
               if (c.get("grid") or {}).get("c") == 1 and c["grid"]["sub"] == 1)
    out = run(actions, component_op("read", form, lot))
    assert Image.open(io.BytesIO(out.field_png)).size == (lot["box"][2] + 8, lot["box"][3] + 8)


def test_click_a_button_of_the_map(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    button = comp_at(form, 885, 126)                        # 1:必要
    assert button["shape"] == "raised_button"
    out = run(actions, component_op("click", form, button))
    assert out.status == "ok"
    assert [t for t, _ in pc.inputs()] == ["click"]


def test_select_by_type_text_on_a_box(env):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    out = run(actions, component_op("select", form, comp_at(form, *CODE_AT), value="1番",
                                    options={"select_by": "type_text"}))
    assert out.status == "ok" and pc.typed() == "1番" and out.field_png is not None


def test_select_all_spreading_still_pastes_nothing(env, monkeypatch):
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    monkeypatch.setattr(actions_mod.Actions, "_spread", lambda self, a, b, sx, sy: 40)
    out = run(actions, component_op("type", form, comp_at(form, *CODE_AT), value="x"))
    assert out.status == "failed" and out.error["code"] == "select_all_spread"
    assert pc.typed() == ""


def test_the_old_way_is_unchanged_without_a_component(env):
    """Q5: an operation without target.component locates as before (model)."""
    pc, models, screen, actions, _ = env
    run(actions, scan_op())
    models.label = "得意先"
    out = run(actions, op("type", value="1", target={"description": "得意先", "label": "得意先",
                                                    "window": ENTRY}))
    assert tars_count(models) >= 1
    assert out.field_png is None and out.form is None


# --- the protocol ------------------------------------------------------------------------

def test_hello_offers_scan_form():
    assert "scan_form" in SKILLS


def _session(actions, uploads):
    async def uploader(session_id, op_id, role, data):
        uploads.append((role, op_id))
        return f"shot-{len(uploads)}"
    return Session(actions.d, uploader=uploader, actions=actions)


def test_results_carry_the_form_and_the_pictures_and_are_valid(env):
    pc, models, screen, actions, _ = env
    uploads = []
    session = _session(actions, uploads)
    scan_msg = scan_op()
    out = run(actions, scan_msg)
    res = asyncio.run(session._result(parse_operation(scan_msg), out, 1200, upload=True))
    assert_valid(VALIDATOR, res)
    assert res["form"]["image"] and ("form", "scan") in uploads
    assert res["acted"] is False
    form = res["form"]
    msg = component_op("type", form, comp_at(form, *CODE_AT), value="00000402", id="t9",
                       options={"also_shoot": [comp_at(form, *NAME_AT)["id"]]})
    out = run(actions, msg)
    res = asyncio.run(session._result(parse_operation(msg), out, 900, upload=True))
    assert_valid(VALIDATOR, res)
    assert res["field_shot"] and res["read_back"] is None
    assert list(res["also_shots"]) == [str(comp_at(form, *NAME_AT)["id"])]
    assert res["form_changed"] is False and res["changed_box"] is None
    assert [r for r, i in uploads if i == "t9"].count("field") == 2


def test_errors_are_valid_results(env):
    pc, models, screen, actions, _ = env
    session = _session(actions, [])
    form = run(actions, scan_op()).form
    msg = component_op("type", form, dict(comp_at(form, *CODE_AT), id=9999), value="x")
    out = run(actions, msg)
    res = asyncio.run(session._result(parse_operation(msg), out, 5, upload=True))
    assert_valid(VALIDATOR, res)
    assert res["error"]["code"] == "no_such_component" and "form" not in res


def test_session_end_drops_the_maps(env):
    pc, models, screen, actions, _ = env
    run(actions, scan_op())
    assert actions.maps.count("P") == 1
    session = _session(actions, [])
    session.run = Run("P", "n", 1, ALLOWED, 0)
    asyncio.run(session._end_run())
    assert actions.maps.count("P") == 0


def test_a_greyed_title_bar_sends_the_look_back_to_the_model(env):
    """Another window active (its own title drawn, this one greyed): the scanned
    picture alone does not say the window is in front - the model looks again."""
    pc, models, screen, actions, _ = env
    form = run(actions, scan_op()).form
    asked = window_prompts(models)
    bar = screen.window[FRAME[1] + 1:CLIENT[1], FRAME[0] + 2:FRAME[2] - 2]
    bar[bar < 100] = 160                                   # the title text greyed
    run(actions, component_op("read", form, comp_at(form, *CODE_AT)))
    assert window_prompts(models) > asked
