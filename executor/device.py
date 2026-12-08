"""One PC behind an ESP32: what an action can do to it.

Every input goes out exactly once. `touched` turns on BEFORE an input call is
sent, because after a timeout the PC may still have carried it out; that flag
is the protocol's `da_tac_dong`. Right before every call, `guard` (set by the
action being carried out) may refuse it: the window in front is looked at again.
"""
import asyncio

from agent_log import log
from executor import timing
from config import DEVICE_TIMEOUT, INPUT_TOOLS
from grounding import GroundingMixin
from relay_client import RelayClient
from screen import DeviceError, ScreenMixin
from typing_input import InputMixin


class DeviceChannel:
    """The relay as one device sees it: everything is addressed to it."""

    def __init__(self, relay: RelayClient, device_id: str):
        self._relay = relay
        self.device_id = device_id

    @property
    def frame_sw(self) -> int:
        return self._relay.frame_size(self.device_id)[0]

    @property
    def frame_sh(self) -> int:
        return self._relay.frame_size(self.device_id)[1]

    async def send_ui(self, msg: dict):
        await self._relay.send_ui({**msg, "device_id": self.device_id})

    async def call_device(self, tool: str, arguments: dict, task_id: str,
                          timeout: float = 10.0, request_id: str = "") -> dict:
        return await self._relay.call_device(tool, arguments, task_id, timeout=timeout,
                                             request_id=request_id, device_id=self.device_id)

    def arm_frame(self, request_id: str = "") -> asyncio.Future:
        return self._relay.arm_frame(request_id, device_id=self.device_id)


class Device(ScreenMixin, InputMixin, GroundingMixin):
    def __init__(self, channel):
        self.relay = channel
        self.device_id = getattr(channel, "device_id", "")
        self.task_id = ""      # the operation (its id) being worked on
        self.touched = False   # an input reached the software during this action
        self.guard = None      # async (tool, args) run before each call; raises to refuse
        self.raw_frame = None
        self.pointer = None    # screen point the mouse was last sent to (None: not known)
        self.img_w = self.img_h = self.scr_w = self.scr_h = 0

    def begin(self, task_id: str) -> None:
        self.task_id = task_id
        self.touched = False

    def screen_size(self) -> tuple:
        return self.relay.frame_sw, self.relay.frame_sh

    async def call(self, tool: str, args: dict, timeout: float | None = None) -> str:
        """One device call, never retried. Returns the PC's detail text; raises
        DeviceError, or whatever the guard raises (nothing is sent then)."""
        if self.guard is not None:
            await self.guard(tool, args)
        if tool in INPUT_TOOLS:
            self.touched = True
        try:
            with timing.timed("lệnh thiết bị", tool):
                res = await self.relay.call_device(tool, args, self.task_id,
                                                   timeout=max(DEVICE_TIMEOUT, timeout or 0))
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            raise DeviceError(f"{tool}: thiết bị không phản hồi (timeout), không rõ lệnh đã "
                              "chạy chưa") from None
        except Exception as e:  # noqa: BLE001 - relay down
            raise DeviceError(f"{tool}: {e}") from None
        if not res.get("ok"):
            raise DeviceError(f"{tool}: {res.get('error', 'thất bại')}")
        return (res.get("result") or {}).get("detail", "") or ""

    async def click(self, x: int, y: int, button: int = 1) -> None:
        self.pointer = None
        await self.call("click", {"x": int(x), "y": int(y), "button": button})
        self.pointer = (int(x), int(y))

    async def key(self, name: str) -> None:
        await self.call("key", {"name": name})

    async def hotkey(self, combo: str) -> None:
        await self.call("hotkey", {"combo": combo})

    async def move(self, x: int, y: int) -> None:
        self.pointer = None
        await self.call("move", {"x": int(x), "y": int(y)})
        self.pointer = (int(x), int(y))

    async def park(self, x: int, y: int) -> None:
        """Move the mouse off a box just acted on, to a point the caller chose inside
        the same window - without the guard's new look (a move presses nothing; the
        look costs a screenshot and maybe a model call). 0.6.5: the pointer left on a
        box covers its picture (field_shot)."""
        guard, self.guard = self.guard, None
        try:
            await self.move(x, y)
        finally:
            self.guard = guard

    async def clear_clipboard(self) -> bool:
        """Empty the PC clipboard. False when it could not (old firmware/PC agent)."""
        try:
            detail = await self.call("clip_clear", {})
        except DeviceError as e:
            log(f"xoá clipboard lỗi: {e}")
            return False
        if not detail.startswith("clip"):
            log("PC agent chưa hỗ trợ 'clip clear' -> clipboard KHÔNG được xoá")
            return False
        return True

    async def flush(self) -> None:
        """Tell the ESP32 to drop every queued command (a stop must bite there too)."""
        try:
            await self.relay.send_ui({"type": "cancel", "task_id": self.task_id})
        except Exception:  # noqa: BLE001 - best-effort
            pass

    async def status(self, session_id: str, message: str, step: int = 0, total: int = 0,
                     final: bool = False) -> None:
        """Status line on the device's own page (the observer's view at the machine).
        Never carries a value being typed."""
        msg = ({"type": "done", "task_id": session_id, "result": message} if final else
               {"type": "progress", "task_id": session_id, "step": step, "max_steps": total,
                "message": message})
        try:
            await self.relay.send_ui(msg)
        except Exception:  # noqa: BLE001 - best-effort
            pass
