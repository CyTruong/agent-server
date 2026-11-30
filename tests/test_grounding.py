"""Pointing with the shared vision model, and the no-reload guarantee."""
import asyncio
import io

from PIL import Image

import pytest

import grounding
from executor.actions import Actions
from executor.device import Device
from executor.protocol import parse_thao_tac
from fakes import FakeModels, FakePC, op
from grounding import parse_point


@pytest.mark.parametrize("text, point", [
    ('```json\n[{"point_2d": [381, 150], "label": "ô Mã số 2"}]\n```', (381, 150)),
    ('{"point_2d": [12.5, 40]}', (12.5, 40)),
    ('{"bbox_2d": [10, 20, 30, 40], "label": "nút 3"}', (20, 30)),
    ("click(start_box='(640,360)')", (640, 360)),
    ('{"point_2d": null}', None),
    ("The element is not visible.", None),
    ("", None),
    (None, None),
    ('{"point_2d": [5]}', None),
])
def test_parse_point(text, point):
    assert parse_point(text) == point


def test_every_call_uses_the_shared_model_settings(monkeypatch):
    """Ollama reloads a model when a call asks for another num_ctx: one action
    (pointing, label check, read-back, dialogs) must use the same model,
    num_ctx and think=false throughout, so AgentOffice's copy stays loaded."""
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    models.field = "0312345678"
    msg = op("nhap", gia_tri="0312345678")
    out = asyncio.run(Actions(Device(pc)).run(parse_thao_tac(msg), ["Tờ khai nhập khẩu"]))
    assert out.trang_thai == "ok"
    assert len(models.options) >= 3
    assert {o for o in models.options} == {(grounding.MODEL, grounding.NUM_CTX, False)}
    assert grounding.GROUND_MODEL == grounding.MODEL
    assert grounding.GROUND_COORD == "norm1000"


# --- what changed on screen (decides whether to look for new dialogs) ---------

def _form(dialog=False, typed=False, red=False):
    from PIL import ImageDraw
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    d = ImageDraw.Draw(im)
    d.rectangle([260, 100, 720, 128], fill="white", outline=(120, 120, 120))
    if typed:
        d.text((266, 106), "Cong ty TNHH Thuong mai An Phat", fill="black")
    if red:   # under the NEXT field, as it shows once the field is left
        d.text((266, 200), "Ma so thue khong hop le", fill=(220, 0, 0))
    if dialog:   # a small white message box on a light window: ~5 % of the screen
        d.rectangle([480, 280, 800, 416], fill="white", outline="black")
        d.rectangle([480, 280, 800, 300], fill=(0, 90, 160))
        d.text((500, 340), "Ghi thanh cong", fill="black")
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=85)
    return out.getvalue()


FIELD = (0.15, 0.12, 0.75, 0.2)   # around the field the text went into


def test_small_message_box_counts_as_a_change():
    from imaging import changed_outside, same_screen
    assert same_screen(_form(), _form(dialog=True))       # the old test missed it
    assert changed_outside(_form(), _form(dialog=True))


def test_typed_text_in_the_field_is_expected_but_red_text_elsewhere_is_not():
    """Known limit: a change on the same row within 450 px of the field centre is
    taken for the typed text. Only `nhap` without Tab/Enter has this blind spot;
    validation mostly fires on leaving the field, which the next action sees."""
    from imaging import changed_outside
    assert not changed_outside(_form(), _form(), FIELD)
    assert not changed_outside(_form(), _form(typed=True), FIELD)
    assert changed_outside(_form(), _form(typed=True))
    assert changed_outside(_form(), _form(typed=True, red=True), FIELD)
