"""Screen capture through the relay: full screenshots and native-resolution regions.
Everything the executor knows about the PC comes from these images.

A screenshot is a `device_call screenshot`; the image itself comes back as a
separate `frame` message (armed BEFORE the call, since the frame can arrive
before the device_result). Since 2026-12-09 the PC uploads it straight to the
relay (one-time ticket the relay puts on the call); the ESP32 only passes the
ticket on. The frame message is unchanged.
"""
import asyncio
import math
from io import BytesIO

from agent_log import log
from executor import timing
from config import DEVICE_TIMEOUT, MAX_RETRIES
from imaging import crop_image, image_size
from relay_client import new_request_id

FRAME_TIMEOUT = 12.0   # device_result -> frame: the PC encodes and uploads to the relay
# capture_native: the PC agent sends a region at native resolution as PNG only up to
# 921 600 px and 170 KB (else smaller / JPEG). Measured 2026-12-05 on a 1286x725 form:
# 1 shot -> 1279x721 JPEG; 2 bands of ~365 rows -> PNG 50-60 KB, 0.8 s each.
BAND_PX = 500_000
MAX_BANDS = 8
PNG_MAGIC = bytes([0x89]) + b'PNG'


class DeviceError(Exception):
    """The relay, the ESP32 or the PC agent failed (protocol: loi_thiet_bi)."""


class ScreenMixin:
    """Needs self.relay (a DeviceChannel) and self.task_id."""

    raw_frame: bytes | None = None
    last_region_detail = ""
    img_w = img_h = 0   # size of the last screenshot (a scaled JPEG)
    scr_w = scr_h = 0   # real screen size the PC reported with it

    async def screenshot(self) -> bytes:
        """A fresh full screenshot (JPEG). Has no side effect, so it is retried.
        Raises DeviceError."""
        with timing.timed("chụp màn hình"):
            return await self._screenshot()

    async def _screenshot(self) -> bytes:
        last = "không chụp được màn hình"
        for attempt in range(MAX_RETRIES + 1):
            request_id = new_request_id()
            waiter = self.relay.arm_frame(request_id)
            try:
                res = await self.relay.call_device("screenshot", {}, self.task_id,
                                                   timeout=DEVICE_TIMEOUT, request_id=request_id)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                last = "chụp màn hình: thiết bị không phản hồi (timeout)"
                continue
            except Exception as e:  # noqa: BLE001 - relay down
                last = f"chụp màn hình: {e}"
                continue
            if not res.get("ok"):
                last = f"chụp màn hình: {res.get('error', 'thất bại')}"
                continue
            try:
                image = await asyncio.wait_for(waiter, FRAME_TIMEOUT)
            except asyncio.TimeoutError:
                image = None
            size = image_size(image) if image else None
            if size:
                self.raw_frame = image
                self.img_w, self.img_h = size
                self.scr_w = self.relay.frame_sw or size[0]
                self.scr_h = self.relay.frame_sh or size[1]
                return image
            last = "chụp màn hình: không nhận được ảnh (PC agent đang chạy?)"
            log(f"screenshot lần {attempt + 1}: {last}")
        raise DeviceError(last)

    async def capture_region(self, x: int, y: int, w: int, h: int) -> tuple:
        """One screen rectangle. Returns (image, native): native is False when an
        older PC agent sent the full (scaled) screen and it was cropped here.
        (None, False) on failure. Does not replace raw_frame."""
        with timing.timed("chụp vùng", f"{w}x{h}"):
            return await self._capture_region(x, y, w, h)

    async def _capture_region(self, x: int, y: int, w: int, h: int) -> tuple:
        request_id = new_request_id()
        try:
            waiter = self.relay.arm_frame(request_id)
            res = await self.relay.call_device("screenshot", {"region": [x, y, w, h]},
                                               self.task_id, timeout=DEVICE_TIMEOUT,
                                               request_id=request_id)
            if not res.get("ok"):
                log(f"chụp vùng lỗi: {res.get('error', '?')}")
                return None, False
            image = await asyncio.wait_for(waiter, FRAME_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - timeout, relay down
            log(f"chụp vùng lỗi: {type(e).__name__}: {e}")
            return None, False
        size = image_size(image) if image else None
        if not size:
            return None, False
        detail = (res.get("result") or {}).get("detail", "") or ""
        self.last_region_detail = detail
        if "region" in detail:
            return image, True
        scale = size[0] / (self.relay.frame_sw or size[0])
        crop = crop_image(image, (x * scale, y * scale, (x + w) * scale, (y + h) * scale))
        return crop, False

    async def capture_native(self, x: int, y: int, w: int, h: int) -> bytes | None:
        """One screen rectangle at native resolution as PNG, captured in horizontal
        bands and put back together (scan_form). A band that comes back scaled or as
        JPEG is split in two and captured again. None on failure."""
        from PIL import Image
        if w < 16 or h < 16:
            return None
        bands = max(1, math.ceil(w * h / BAND_PX))
        todo = []
        step = math.ceil(h / bands)
        for i in range(bands):
            by = y + i * step
            bh = min(step, y + h - by)
            if bh > 0:
                todo.append((by, bh))
        pieces = []
        while todo:
            by, bh = todo.pop(0)
            image, native = await self.capture_region(x, by, w, max(16, bh))
            if image is None or not native:
                return None
            size = image_size(image)
            exact = size == (w, max(16, bh)) and image[:4] == PNG_MAGIC
            if not exact:
                if bh < 32 or len(pieces) + len(todo) + 2 > MAX_BANDS:
                    if size != (w, max(16, bh)):
                        log(f"chụp vùng gốc: dải {w}x{bh} bị thu nhỏ ({size})")
                        return None
                else:
                    half = bh // 2
                    todo[:0] = [(by, half), (by + half, bh - half)]
                    continue
            pieces.append((by, bh, image))
        whole = Image.new("RGB", (w, h))
        for by, bh, image in pieces:
            part = Image.open(BytesIO(image)).convert("RGB")
            whole.paste(part.crop((0, 0, w, bh)), (0, by - y))
        out = BytesIO()
        whole.save(out, format="PNG")
        return out.getvalue()
