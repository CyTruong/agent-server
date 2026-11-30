"""Test doubles: a PC behind the relay, and the two vision models."""
import asyncio
import io
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw

import grounding
import llm
from config import INPUT_TOOLS
from executor import actions as actions_mod

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "executor-protocol.schema.json"
GROUND_PREFIX = grounding.GROUND_PROMPT.split("{")[0]


def jpeg(w=1280, h=720, dialog=False, shade=255) -> bytes:
    im = Image.new("RGB", (w, h), (shade, shade, shade))
    if dialog:
        ImageDraw.Draw(im).rectangle([w // 4, h // 4, 3 * w // 4, 3 * h // 4], fill=(0, 0, 0))
    out = io.BytesIO()
    im.save(out, format="JPEG")
    return out.getvalue()


class FakePC:
    """The relay + ESP32 + PC agent, as a Device sees them (a DeviceChannel)."""
    frame_sw, frame_sh = 1920, 1080

    def __init__(self, device_id="pc-a", title="Tờ khai nhập khẩu"):
        self.device_id = device_id
        self.title = title            # None: an old PC agent without "uia title"
        self.calls, self.ui = [], []
        self.dialog = False           # the screen shows a dialog
        self.fail = {}                # tool -> exception to raise
        self.on_input = None          # callback(tool, args) after an input
        self.clip_supported = True
        self._waiter = None

    def arm_frame(self, request_id=""):
        self._waiter = asyncio.get_running_loop().create_future()
        return self._waiter

    async def send_ui(self, msg):
        self.ui.append(msg)

    async def call_device(self, tool, args, task_id, timeout=10.0, request_id=""):
        self.calls.append((tool, dict(args)))
        if tool in self.fail:
            raise self.fail[tool]
        detail = ""
        if tool == "screenshot":
            region = args.get("region")
            if region:
                self._waiter.set_result(jpeg(max(16, region[2]), max(16, region[3])))
                detail = f"aishot: region {region}"
            else:
                self._waiter.set_result(jpeg(dialog=self.dialog))
                detail = "aishot: 1280x720 JPEG"
        elif tool == "uia" and args.get("query") == "title":
            detail = f"TITLE {self.title}" if self.title is not None else "none"
        elif tool == "clip_clear":
            detail = "clip cleared" if self.clip_supported else "lệnh lạ: clip"
        elif tool in INPUT_TOOLS and self.on_input:
            self.on_input(tool, args)
        return {"ok": True, "result": {"detail": detail}}

    def inputs(self):
        return [c for c in self.calls if c[0] in INPUT_TOOLS]

    def typed(self):
        return "".join(a["text"] for t, a in self.calls if t == "type")


class FakeModels:
    """One vision model: points when asked to find an element, otherwise answers
    by the kind of prompt."""

    def __init__(self):
        self.points = [(640, 360)]   # in sent-image pixels (1280x720 -> screen x1.5)
        self.options = []            # (model, num_ctx, think) of every call
        self.label = "Tên người nhập khẩu"
        self.field = ""
        self.title = "Tờ khai nhập khẩu"
        self.ticks = []
        self.dialogs = "[]"
        self.waits = []
        self.calls = []

    def install(self, monkeypatch):
        monkeypatch.setattr(llm, "chat", self.chat)
        monkeypatch.setattr(actions_mod, "SETTLE_DELAY", 0)
        monkeypatch.setattr(actions_mod, "WAIT_POLL", 0.01)
        monkeypatch.setattr(grounding, "SAVE_IMAGES", False)
        return self

    async def chat(self, **kw):
        model = kw["model"]
        prompt = kw["messages"][0]["content"]
        self.calls.append((model, prompt[:40]))
        self.options.append((model, kw.get("options", {}).get("num_ctx"), kw.get("think")))
        if prompt.startswith(GROUND_PREFIX):
            if not self.points:
                return {"message": {"content": '{"point_2d": null}'}}
            x, y = self.points.pop(0) if len(self.points) > 1 else self.points[0]
            # Qwen-VL answers in 0..1000 of the image it was sent (1280x720 here).
            return {"message": {"content": '```json\n[{"point_2d": [%s, %s], "label": "x"}]\n```'
                                           % (x * 1000 / 1280, y * 1000 / 720)}}
        if prompt.startswith(actions_mod.TITLE_PROMPT[:30]):
            text = self.title
        elif prompt.startswith(actions_mod.LABEL_PROMPT[:30]):
            text = self.label
        elif "BÊN TRONG phần tử" in prompt:
            text = self.field
        elif "đang được chọn/đánh dấu" in prompt:
            text = self.ticks.pop(0) if self.ticks else "KHONG_RO"
        elif prompt.startswith(actions_mod.DIALOG_PROMPT[:20]):
            text = self.dialogs
        elif prompt.startswith("Trên màn hình có thấy"):
            text = self.waits.pop(0) if self.waits else "KHONG"
        else:
            text = ""
        return {"message": {"content": text}}


def tars_count(models):
    """How many times the pointing model was asked."""
    return sum(1 for _, p in models.calls if p.startswith(GROUND_PREFIX))


def schema_validator():
    import jsonschema
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def def_validator(name):
    """Validator for one $defs entry (e.g. the HTTP bodies)."""
    import jsonschema
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    schema["anyOf"] = [{"$ref": f"#/$defs/{name}"}]
    return jsonschema.Draft202012Validator(schema)


def assert_valid(validator, msg):
    errors = sorted(validator.iter_errors(msg), key=lambda e: e.path)
    assert not errors, f"{msg.get('loai')}: {[e.message for e in errors][:3]}"


def op(ky_nang="nhap", **kw):
    msg = {"loai": "thao_tac", "v": 1, "id": kw.pop("id", "op1"), "phien_id": kw.pop("phien_id", "P"),
           "stt": 1, "tong": 1, "ky_nang": ky_nang,
           "dich": kw.pop("dich", {"mo_ta": "ô nhập Tên người nhập khẩu",
                                   "nhan": "Tên người nhập khẩu"})}
    msg.update(kw)
    return msg


def words(text):
    return re.findall(r"\w+", text)
