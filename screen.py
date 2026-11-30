"""Screen capture through the relay: full screenshots, native-resolution regions
and the title of the window in front.

A screenshot is a `device_call screenshot`; the image itself comes back as a
separate `frame` message (armed BEFORE the call, since the frame can arrive
before the device_result).
"""
import asyncio

from agent_log import log
from config import DEVICE_TIMEOUT, MAX_RETRIES
from imaging import crop_image, image_size
from relay_client import new_request_id

FRAME_TIMEOUT = 12.0   # device_result -> frame: the PC encodes and uploads a JPEG


class DeviceError(Exception):
    """The relay, the ESP32 or the PC agent failed (protocol: loi_thiet_bi)."""


class ScreenMixin:
    """Needs self.relay (a DeviceChannel) and self.task_id."""

    raw_frame: bytes | None = None
    img_w = img_h = 0   # size of the last screenshot (a scaled JPEG)
    scr_w = scr_h = 0   # real screen size the PC reported with it
    _native_title = None   # None = not tried yet, False = the PC agent cannot

    async def screenshot(self) -> bytes:
        """A fresh full screenshot (JPEG). Has no side effect, so it is retried.
        Raises DeviceError."""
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
        if "region" in detail:
            return image, True
        scale = size[0] / (self.relay.frame_sw or size[0])
        crop = crop_image(image, (x * scale, y * scale, (x + w) * scale, (y + h) * scale))
        return crop, False

    async def foreground_title(self) -> str | None:
        """Title of the window in front as the PC reports it ("uia title"), or None
        when the PC agent does not support it (then the caller reads the screen)."""
        if self._native_title is False:
            return None
        try:
            res = await self.relay.call_device("uia", {"query": "title"}, self.task_id,
                                               timeout=DEVICE_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"uia title lỗi: {e}")
            return None
        detail = ((res.get("result") or {}).get("detail", "") or "") if res.get("ok") else ""
        if detail.startswith("TITLE"):
            self._native_title = True
            return detail[len("TITLE"):].strip()
        if self._native_title is None:
            log("PC agent chưa hỗ trợ 'uia title' -> đọc tiêu đề cửa sổ bằng model")
        self._native_title = False
        return None
