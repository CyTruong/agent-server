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
from executor import window as window_mod

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "executor-protocol.schema.json"
GROUND_PREFIX = grounding.GROUND_PROMPT.split("{")[0]


def desktop(icons=(500, 560, 620, 965), running=(), hover=None, w=1280, h=720) -> bytes:
    """A screenshot with a Windows taskbar along the bottom, icons at these x and the
    'has windows' bar under the `running` ones; `hover` = the (screen x, y) the mouse
    rests on: a preview card shows above that button."""
    im = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([0, int(h * 0.955), w, h], fill=(40, 40, 40))
    for x in icons:
        d.rectangle([x - 12, int(h * 0.955) + 6, x + 12, h - 9], fill=(200, 200, 200))
    for x in running:
        d.rectangle([x - 5, h - 4, x + 5, h - 2], fill=(200, 200, 200))
    if hover and hover[1] >= h * 1.5 * 0.955:            # on the taskbar (1920x1080 screen)
        cx = hover[0] / 1.5
        d.rectangle([cx - 70, h * 0.955 - 110, cx + 70, h * 0.955 - 8], fill=(60, 60, 60))
    out = io.BytesIO()
    im.save(out, format="JPEG")
    return out.getvalue()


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

    def __init__(self, device_id="pc-a"):
        self.device_id = device_id
        self.calls, self.ui = [], []
        self.dialog = False           # the screen shows a dialog
        self.fail = {}                # tool -> exception to raise
        self.on_input = None          # callback(tool, args) after an input
        self.clip_supported = True
        self.frame_for = None         # callable(region) -> JPEG of a full screenshot
        self.region_for = None        # callable([x, y, w, h]) -> image of that region
        self.last_move = None         # where the mouse was last moved to
        self.pasted = []              # text that reached the software
        self.clipboard = ""           # what the PC agent put on the clipboard
        self.clip_short = 0           # characters the clipboard "loses" (a failing PC)
        self.refuse = {}              # tool -> error the device answers with (ok=false)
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
                self._waiter.set_result(self.region_for(region) if self.region_for
                                        else jpeg(max(16, region[2]), max(16, region[3])))
                detail = f"aishot: region {region}"
            else:
                self._waiter.set_result(self.frame_for(None) if self.frame_for
                                        else jpeg(dialog=self.dialog))
                detail = "aishot: 1280x720 JPEG"
        elif tool == "move":
            self.last_move = (args["x"], args["y"])
        elif tool == "clip_clear":
            detail = "clip cleared" if self.clip_supported else "lệnh lạ: clip"
            if self.clip_supported:
                self.clipboard = ""
        elif tool == "clip_set" and tool not in self.refuse:
            self.clipboard = (self.clipboard if args.get("append") else "") + args["text"]
            held = len(self.clipboard.encode("utf-16-le")) // 2 - self.clip_short
            detail = f"clip ok n={held}"
        if tool in self.refuse:                     # the device answers ok=false
            return {"ok": False, "error": self.refuse[tool]}
        if tool == "hotkey" and args.get("combo") == "ctrl+v":   # the paste
            self.pasted.append(self.clipboard)
        if tool in INPUT_TOOLS and self.on_input:
            self.on_input(tool, args)
        return {"ok": True, "result": {"detail": detail}}

    def inputs(self):
        return [c for c in self.calls if c[0] in INPUT_TOOLS]

    def typed(self):
        """What was pasted into the software."""
        return "".join(self.pasted)


class FakeModels:
    """One vision model: points when asked to find an element, otherwise answers
    by the kind of prompt."""

    def __init__(self):
        self.points = [(640, 360)]   # in sent-image pixels (1280x720 -> screen x1.5)
        self.options = []            # (model, num_ctx, think) of every call
        self.label = "Tên người nhập khẩu"
        self.field = ""
        self.title = "Tờ khai nhập khẩu"   # the window in front, as read off the screen
        self.app = ""
        self.win_box = [0, 0, 1000, 1000]   # its box, 0..1000 of the image (Qwen-VL)
        self.windows = []                  # (title, box) answered in turn before `title`
        self.kind = "text_input"           # what is under the red cross
        self.ticks = []
        self.dialog_body = '{"noi_dung": "", "nut": []}'
        self.preview = "KHONG"
        self.icon = "0"                    # the numbered taskbar icon picked
        self.run_text = "notepad"          # what the Run box shows
        self.waits = []
        self.choice = ""                   # answer about a title bar strip (JSON)
        self.confirm = "KHONG"             # "is the field exactly «value»?"
        self.inactive = ""                 # "which window IS active?" (JSON like a window)
        self.toggles = ""                  # unsure check boxes: {"1": {"tick":..,"khoa":..}}
        self.role = '{"kind": "label", "checked": null, "enabled": true}'   # region_kind
        self.calls = []

    def install(self, monkeypatch):
        monkeypatch.setattr(llm, "chat", self.chat)
        monkeypatch.setattr(actions_mod, "SETTLE_DELAY", 0)
        monkeypatch.setattr(actions_mod, "WAIT_POLL", 0.01)
        monkeypatch.setattr(actions_mod, "HOVER_S", 0)
        monkeypatch.setattr(actions_mod, "RUN_DELAY", 0)
        monkeypatch.setattr(actions_mod, "CARET_GAP", 0)
        monkeypatch.setattr(actions_mod, "CARET_WAIT", 0)
        monkeypatch.setattr(actions_mod, "MO_APP", {"notepad.exe": "notepad"})
        monkeypatch.setattr(grounding, "SAVE_IMAGES", False)
        monkeypatch.setattr(actions_mod, "ROLE_KIND", False)   # tests that want it turn it on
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
        if prompt == window_mod.WINDOW_PROMPT:
            title, box, *app = self.windows.pop(0) if self.windows else (self.title, self.win_box)
            text = json.dumps({"tieu_de": title, "ung_dung": app[0] if app else self.app,
                               "bbox_2d": box}, ensure_ascii=False)
        elif prompt == actions_mod.RUN_READ_PROMPT:
            text = self.run_text
        elif prompt == actions_mod.KIND_PROMPT:
            text = self.kind
        elif (prompt.startswith(actions_mod.LABEL_PROMPT[:30])
              or prompt == actions_mod.TITLE_READ_PROMPT):
            # a list: one answer per reading, in turn (the last one stays)
            if isinstance(self.label, list):
                text = self.label.pop(0) if len(self.label) > 1 else self.label[0]
            else:
                text = self.label
        elif "BÊN TRONG phần tử" in prompt or prompt in (actions_mod.FIELD_TEXT_PROMPT,
                                                          actions_mod.DOC_TEXT_PROMPT):
            text = self.field
        elif "đang được chọn/đánh dấu" in prompt:
            text = self.ticks.pop(0) if self.ticks else "KHONG_RO"
        elif prompt == window_mod.DIALOG_BODY_PROMPT:
            text = self.dialog_body
        elif prompt.startswith(actions_mod.ICON_PROMPT[:30]):
            text = self.icon
        elif prompt == actions_mod.PREVIEW_PROMPT:
            text = self.preview.pop(0) if isinstance(self.preview, list) else self.preview
        elif prompt.startswith("The image is the TITLE BAR"):
            text = self.choice.pop(0) if isinstance(self.choice, list) else self.choice
        elif prompt.startswith("This is a Windows screenshot. The window titled"):
            text = self.inactive                       # "which window IS active?"
        elif prompt == actions_mod.TOGGLE_PROMPT:
            text = self.toggles
        elif prompt.startswith("You are given TWO pictures"):     # region_kind
            self.roles_asked = getattr(self, "roles_asked", 0) + 1
            text = self.role(kw["messages"][0]["images"]) if callable(self.role) else self.role
        elif "có đúng NGUYÊN VĂN" in prompt:
            text = self.confirm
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
    assert not errors, f"{msg.get('type')}: {[e.message for e in errors][:3]}"


def op(skill="type", **kw):
    msg = {"type": "operation", "v": 2, "id": kw.pop("id", "op1"), "session_id": kw.pop("session_id", "P"),
           "seq": 1, "total": 1, "skill": skill, "timeout_s": 30, "capture": "before_after",
           "target": kw.pop("target", {"description": "ô nhập Tên người nhập khẩu",
                                   "label": "Tên người nhập khẩu"})}
    msg.update(kw)
    return msg


def words(text):
    return re.findall(r"\w+", text)


def screen_with_bar(pattern, w=1920, h=1080, bar=(300, 40, 1500, 800)):
    """region_for: a native screen with one window whose title bar shows `pattern`
    (a list of block widths standing for the title's glyphs)."""
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = bar
    d.rectangle([x0, y0, x1, y1], outline=0)
    x = x0 + 20
    for i, bw in enumerate(pattern):
        d.rectangle([x, y0 + 10, x + bw, y0 + 24 - (i % 3) * 3], fill=0)
        x += bw + 5
    d.rectangle([x1 - 40, y0 + 12, x1 - 30, y0 + 22], fill=0)     # the close button

    def region_for(region):
        rx, ry, rw, rh = region
        out = io.BytesIO()
        im.crop((rx, ry, rx + rw, ry + rh)).save(out, format="PNG")
        return out.getvalue()
    return region_for
