"""Pointing with the shared vision model, and the no-reload guarantee."""
import asyncio
import io

from PIL import Image

import pytest

import grounding
from executor.actions import Actions
from executor.device import Device
from executor.protocol import parse_operation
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
    msg = op("type", value="0312345678")
    out = asyncio.run(Actions(Device(pc)).run(parse_operation(msg), ["Tờ khai nhập khẩu"]))
    assert out.status == "ok"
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


# --- a pointing model on another GPU machine (GROUND_HOST) ---------------------

@pytest.mark.parametrize("value, url", [
    ("192.168.1.50", "http://192.168.1.50:11434"),
    ("192.168.1.50:11500", "http://192.168.1.50:11500"),
    ("http://gpu-box", "http://gpu-box:11434"),
    ("https://gpu.example.ts.net:443/", "https://gpu.example.ts.net:443"),
    ("  ", ""),
])
def test_ollama_url_accepts_an_ip(value, url):
    from config import ollama_url
    assert ollama_url(value) == url


def test_pointing_goes_to_the_gpu_machine_and_reading_stays(monkeypatch):
    """GROUND_HOST + UI-TARS: the pointing call goes there with the UI-TARS prompt
    and pixel coordinates; reading still uses the shared model on OLLAMA_HOST."""
    import llm
    from fakes import jpeg
    calls = []

    async def chat(**kw):
        calls.append(kw)
        if kw.get("host") == "http://10.0.0.5:11434":
            return {"message": {"content": "click(start_box='(640,360)')"}}
        return {"message": {"content": "Mã số thuế"}}
    monkeypatch.setattr(llm, "chat", chat)
    for name, value in {"GROUND_HOST": "http://10.0.0.5:11434", "GROUND_MODEL": "ui-tars",
                        "GROUND_IS_TARS": True, "GROUND_COORD": "image",
                        "GROUND_NUM_CTX": 4096}.items():
        monkeypatch.setattr(grounding, name, value)

    class Probe(grounding.GroundingMixin):
        device_id, task_id = "pc", "t"
        raw_frame, scr_w, scr_h = jpeg(), 1920, 1080   # a 1280x720 frame of a 1920x1080 screen

    point = asyncio.run(Probe().ground("nút Ghi", keywords=["Ghi"], window="Tờ khai"))
    assert point == (960, 540)
    tars = calls[0]
    assert tars["host"] == "http://10.0.0.5:11434" and tars["model"] == "ui-tars"
    assert tars["options"]["num_ctx"] == 4096
    assert "click(start_box" in tars["messages"][0]["content"]
    assert "'Ghi'" in tars["messages"][0]["content"]          # UI-TARS keeps the hints
    asyncio.run(Probe().ask([jpeg()], "đọc"))
    assert calls[1].get("host") is None and calls[1]["model"] == grounding.MODEL


def test_one_ollama_client_per_host():
    import llm
    from config import OLLAMA_HOST
    assert llm.client() is llm.client(OLLAMA_HOST)
    assert llm.client("http://10.0.0.5:11434") is llm.client("http://10.0.0.5:11434")
    assert llm.client("http://10.0.0.5:11434") is not llm.client()


def test_model_check_reports_what_is_wrong(monkeypatch):
    import llm

    class Listing:
        def __init__(self, *names):
            self.models = [type("M", (), {"model": n})() for n in names]

    class Client:
        def __init__(self, result):
            self.result = result

        async def list(self):
            if isinstance(self.result, Exception):
                raise self.result
            return self.result
    clients = {"http://a:11434": Client(Listing("ui-tars:latest", "qwen3.5:9b")),
               "http://b:11434": Client(ConnectionError("refused"))}
    monkeypatch.setattr(llm, "client", lambda host=None: clients[host])
    assert asyncio.run(llm.check("http://a:11434", "ui-tars")) is None
    assert asyncio.run(llm.check("http://a:11434", "qwen3.5:9b")) is None
    assert "không có model" in asyncio.run(llm.check("http://a:11434", "other:7b"))
    assert "không kết nối được" in asyncio.run(llm.check("http://b:11434", "ui-tars"))


def test_check_command_points_on_the_sample_screen(monkeypatch, capsys):
    """`agent.py check` passes when the model points inside the sample button."""
    import agent
    import llm
    frame, (x0, y0, x1, y1) = agent.sample_screen()
    cx, cy = (x0 + x1) / 2 * 1000 / 1280, (y0 + y1) / 2 * 1000 / 720

    async def chat(**kw):
        if "title bar" in kw["messages"][0]["content"]:
            return {"message": {"content": "To khai nhap khau"}}
        return {"message": {"content": '{"point_2d": [%d, %d]}' % (cx, cy)}}

    async def check(host, model, timeout=5.0):
        return None
    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "check", check)
    with pytest.raises(SystemExit) as end:
        agent.main(["check"])
    assert end.value.code == 0
    out = capsys.readouterr().out
    assert "đọc chữ thử: OK" in out and "định vị thử: OK" in out


def test_check_command_stops_early_when_the_gpu_machine_is_unreachable(monkeypatch, capsys):
    """No 90 s pointing timeout and no misleading GROUND_COORD hint: it says why."""
    import agent
    import llm
    calls = []

    async def chat(**kw):
        calls.append(kw)
        return {"message": {"content": ""}}

    async def check(host, model, timeout=5.0):
        return f"không kết nối được Ollama {host}: TimeoutError: " if "10.0.0.5" in host else None
    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "check", check)
    monkeypatch.setattr(agent, "GROUND_SHARED", False)
    monkeypatch.setattr(agent, "GROUND_HOST", "http://10.0.0.5:11434")
    with pytest.raises(SystemExit) as end:
        agent.main(["check"])
    out = capsys.readouterr().out
    assert end.value.code == 1 and calls == []
    assert "ACL Tailscale" in out and "bỏ qua định vị thử" in out
    assert "GROUND_COORD" not in out
