"""Where an element is, and what the screen says. There is no OCR.

One vision model (OLLAMA_MODEL, e.g. qwen3.5:9b) does both:
  * `ground` points at an element on the last screenshot;
  * `ask` / `read_region` read text: labels, values, window titles, dialogs,
    from captures at native resolution when the PC can make them.

Every call uses the same model, num_ctx and think=false, so when that model is
the one AgentOffice keeps loaded, Ollama never reloads it. GROUND_MODEL (+
GROUND_HOST) can name a separate pointing model (UI-TARS), ideally on another GPU
machine: then pointing goes there and reading stays on the shared model.
"""
import asyncio
import json
import os
import re
import time
from io import BytesIO

import llm
from agent_log import log
from config import (
    GROUND_COORD,
    GROUND_FULLRES,
    GROUND_HOST,
    GROUND_IS_TARS,
    GROUND_MAX_SIDE,
    GROUND_MODEL,
    GROUND_NUM_CTX,
    GROUND_TIMEOUT,
    IMAGE_DIR,
    MODEL,
    NUM_CTX,
    SAVE_IMAGES,
)
from imaging import for_reading

GROUND_PROMPT = (
    "Find the UI element: {target}. Answer with ONLY JSON: {{\"point_2d\": [x, y]}} "
    "giving the center of that element. If it is not visible answer {{\"point_2d\": null}}.")
TARS_PROMPT = (
    "You are a precise GUI grounding model. Look at the screenshot and find "
    "the single UI element the user wants to interact with. Respond with ONLY "
    "a click action and nothing else.\n\n"
    "Output format: click(start_box='(x,y)') where x and y are pixel "
    "coordinates in the image.\n\n"
    "Element to click: {target}")


READ_MIN = 24   # px: the smallest side of a region captured for reading (device: >= 16)


def min_region(box: tuple, scr_w: int = 0, scr_h: int = 0) -> tuple:
    """(x, y, w, h) with w and h at least READ_MIN, grown around the centre and kept
    on the screen when its size is known."""
    x, y, w, h = (int(round(v)) for v in box)

    def grow(start, size, limit):
        if size >= READ_MIN:
            return start, size
        start -= (READ_MIN - size) // 2
        if limit:
            start = min(start, limit - READ_MIN)
        return max(0, start), READ_MIN
    x, w = grow(x, w, scr_w)
    y, h = grow(y, h, scr_h)
    return x, y, w, h


def parse_point(text: str | None) -> tuple | None:
    """(x, y) in the model's own coordinates, or None when it found nothing.
    Understands {"point_2d": [x, y]}, {"bbox_2d": [x1, y1, x2, y2]} (centre),
    UI-TARS click(start_box='(x,y)') and, failing those, the first numbers."""
    if not text:
        return None
    for key, size in (("point_2d", 2), ("bbox_2d", 4)):
        m = re.search(r'"%s"\s*:\s*(null|\[[^\]]*\])' % key, text)
        if m:
            if m.group(1) == "null":
                return None
            try:
                vals = [float(v) for v in json.loads(m.group(1))]
            except (ValueError, TypeError):
                return None
            if len(vals) < size:
                return None
            if size == 4:
                return (vals[0] + vals[2]) / 2, (vals[1] + vals[3]) / 2
            return vals[0], vals[1]
    if re.search(r"\bnull\b|not visible|không thấy", text, re.IGNORECASE):
        return None
    vals = [float(n) for n in re.findall(r"-?\d+\.?\d*", text)]
    if len(vals) >= 4 and "start_box" not in text:
        return (vals[0] + vals[2]) / 2, (vals[1] + vals[3]) / 2
    if len(vals) >= 2:
        return vals[0], vals[1]
    return None


class GroundingMixin:
    """Needs self.raw_frame / scr_w / scr_h (ScreenMixin), self.capture_region,
    self.device_id and self.task_id."""

    _ground_ok = True   # cleared if the pointing model is missing this session

    def save_debug(self, tag: str, data: bytes | None) -> None:
        """Keep an image for inspection; off by default (SAVE_IMAGES) because
        screenshots hold business data."""
        if not SAVE_IMAGES or not data:
            return
        try:
            safe = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{self.device_id}_{self.task_id}_{tag}")[:60]
            os.makedirs(IMAGE_DIR, exist_ok=True)
            ext = "jpg" if data[:2] == b"\xff\xd8" else "png"
            with open(os.path.join(IMAGE_DIR, f"{time.strftime('%H%M%S')}_{safe}.{ext}"), "wb") as f:
                f.write(data)
        except Exception as e:  # noqa: BLE001
            log(f"lưu ảnh debug lỗi: {e}")

    # --- reading (vision model) ------------------------------------------------

    async def ask(self, images: list, prompt: str) -> str | None:
        """The vision model's answer about one or more images, or None on failure.
        The answer is screen content: it is never logged."""
        try:
            resp = await llm.chat(model=MODEL, think=False,
                                  options={"num_ctx": NUM_CTX, "temperature": 0},
                                  messages=[{"role": "user", "content": prompt,
                                             "images": images}])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"model đọc ảnh lỗi: {e}")
            return None
        text = (resp["message"].get("content") or "").strip()
        log(f"model đọc ảnh: {len(text)} ký tự")
        return text

    async def region_image(self, box: tuple, tag: str = "read") -> bytes | None:
        """Capture (x, y, w, h), ready for the model to read (see for_reading). A box
        thinner than READ_MIN px is widened around its centre first: the device
        refuses regions under 16 px ("region too small": the inside of an 18 px date
        field, 2026-12-04 run 3, came back as no read-back at all)."""
        image, native = await self.capture_region(*min_region(box, self.scr_w, self.scr_h))
        if image is None:
            return None
        self.save_debug(tag, image)
        return for_reading(image, native)

    async def read_region(self, box: tuple, prompt: str, tag: str = "read") -> str | None:
        """Capture (x, y, w, h) and let the vision model answer `prompt` about it."""
        image = await self.region_image(box, tag)
        return None if image is None else await self.ask([image], prompt)

    # --- pointing ------------------------------------------------------------------

    async def ground(self, target: str, keywords: list | None = None,
                     window: str | None = None) -> tuple | None:
        """The pointing model looks at the last screenshot and returns the click
        point for `target` in SCREEN pixels, or None. The point is only a guess:
        callers verify it by reading the label there."""
        if not (self._ground_ok and self.raw_frame and self.scr_w):
            return None
        try:
            from PIL import Image
            im = Image.open(BytesIO(self.raw_frame)).convert("RGB")
        except Exception as e:  # noqa: BLE001
            log(f"định vị: ảnh lỗi ({e})")
            return None
        ow, oh = im.size
        if GROUND_FULLRES:
            sw, sh = self.scr_w, self.scr_h
            if (ow, oh) != (sw, sh):
                im = im.resize((sw, sh))
        else:
            scale = min(1.0, GROUND_MAX_SIDE / max(ow, oh)) if max(ow, oh) else 1.0
            sw, sh = max(1, round(ow * scale)), max(1, round(oh * scale))
            if scale < 1.0:
                im = im.resize((sw, sh))
        buf = BytesIO()
        im.save(buf, format="PNG")

        if GROUND_IS_TARS:
            # Protocol v2 §7: the description is English, the label is the software's
            # own text (Vietnamese, Japanese...) copied as on screen: two separate parts.
            what = target
            texts = [k for k in keywords or [] if k]
            if texts:
                what += "\nThe text shown on or next to it must be: " + ", ".join(
                    f"'{k}'" for k in texts)
            if window:
                what += f"\nIt is inside the window titled: '{window}'"
            prompt = TARS_PROMPT.format(target=what)
        else:
            # Qwen-VL: the description alone. Measured on a form: adding the label
            # text as a hint ("label 'Mã số thuế'") makes it point at the LABEL
            # instead of the input box beside it (2/6 vs 6/6). The label is still
            # used afterwards, to verify the point by reading it back.
            prompt = GROUND_PROMPT.format(target=target)
        try:
            resp = await llm.chat(
                timeout=GROUND_TIMEOUT, host=GROUND_HOST, model=GROUND_MODEL, think=False,
                options={"num_ctx": GROUND_NUM_CTX, "temperature": 0},
                messages=[{"role": "user", "content": prompt, "images": [buf.getvalue()]}])
            txt = (resp["message"].get("content") or "").strip()
        except asyncio.TimeoutError:
            log("định vị: timeout")
            return None
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            low = str(e).lower()
            if "not found" in low or "no such model" in low or "try pulling" in low:
                self._ground_ok = False
                log(f"định vị: model '{GROUND_MODEL}' chưa có trong Ollama {GROUND_HOST} "
                    "-> không định vị được")
            else:
                log(f"định vị: lỗi ({e})")
            return None

        point = parse_point(txt)
        if point is None:
            log("định vị: model không thấy phần tử")
            return None
        cx, cy = point
        if GROUND_COORD == "norm1000":
            sx, sy = round(cx / 1000.0 * self.scr_w), round(cy / 1000.0 * self.scr_h)
        else:
            sx, sy = round(cx * self.scr_w / sw), round(cy * self.scr_h / sh)
        sx, sy = max(0, min(self.scr_w - 1, sx)), max(0, min(self.scr_h - 1, sy))
        log(f"định vị: pt=({cx:.0f},{cy:.0f}) {GROUND_COORD} gửi={sw}x{sh} -> màn hình({sx},{sy})")
        return sx, sy
