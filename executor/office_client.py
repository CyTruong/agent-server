"""The WebSocket from one machine to AgentOffice (§2): the machine dials out,
authenticates with its key, says `chao` first, answers `nhip`, and reconnects
with a growing wait (1, 2, 4 ... 30 s, plus 0-1 s) until a close code says not to.
"""
from __future__ import annotations

import asyncio
import json
import random
import ssl

import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

import agent_log
from agent_log import log

from .protocol import MAX_MESSAGE

# Close codes after which this process must not reconnect.
FINAL_CLOSES = {
    4001: "một kết nối mới của cùng máy đã thay thế kết nối này",
    4003: "khoa_may sai hoặc đã bị thu hồi: ghép lại máy (python agent.py pair ...)",
    4008: "phiên bản giao thức không được hỗ trợ: cần cập nhật phần mềm",
}
BAD_FORMAT = 4400
BAD_FORMAT_LIMIT = 3   # 4400 this many times in a row -> stop
BACKOFF_START = 1
BACKOFF_MAX = 30
DEFAULT_NHIP_S = 15


class OfficeClient:
    def __init__(self, entry: dict, session, ssl_ctx: ssl.SSLContext | None = None,
                 connect=websockets.connect):
        self.entry = entry
        self.session = session
        session.may_id = entry["may_id"]
        self._ssl = ssl_ctx
        self._connect = connect
        self._ws = None
        self._linked = False   # this connection got chao_lai ok
        self.nhip_s = DEFAULT_NHIP_S
        self.stopped: str | None = None   # why this client gave up for good

    async def run(self) -> None:
        agent_log.set_tag(self.session.device.device_id)
        backoff, bad_format = BACKOFF_START, 0
        url = self.entry["ws_url"]
        while self.stopped is None:
            code, self._linked = None, False
            try:
                kwargs = {"additional_headers": {"Authorization": f"Bearer {self.entry['khoa_may']}"},
                          "max_size": MAX_MESSAGE, "ping_interval": None, "open_timeout": 15}
                if url.startswith("wss://"):
                    kwargs["ssl"] = self._ssl or ssl.create_default_context()
                async with self._connect(url, **kwargs) as ws:
                    self._ws = ws
                    await self._serve(ws)
            except ConnectionClosed as e:
                code = e.rcvd.code if e.rcvd else None
                log(f"AgentOffice đóng kết nối (mã {code})")
            except InvalidStatus as e:
                status = getattr(e.response, "status_code", 0)
                log(f"AgentOffice từ chối kết nối: HTTP {status}")
                if status in (401, 403):
                    code = 4003
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - network: keep trying
                log(f"không kết nối được AgentOffice: {type(e).__name__}: {e}")
            finally:
                self._ws = None
                self.session.unlinked()
            linked = self._linked
            if code in FINAL_CLOSES:
                self.stopped = FINAL_CLOSES[code]
                await self.session.shutdown(f"mã {code}: {self.stopped}")
                break
            if code == BAD_FORMAT:
                bad_format += 1
                if bad_format >= BAD_FORMAT_LIMIT:
                    self.stopped = "AgentOffice báo tin nhắn sai định dạng nhiều lần (4400)"
                    await self.session.shutdown(self.stopped)
                    break
            elif linked:
                bad_format = 0
            if linked:
                backoff = BACKOFF_START
            delay = backoff + random.random() * BACKOFF_START
            log(f"kết nối lại AgentOffice sau {delay:.1f} s")
            await asyncio.sleep(delay)
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _send(self, msg: dict) -> bool:
        ws = self._ws
        if ws is None:
            return False
        try:
            await ws.send(json.dumps(msg, ensure_ascii=False))
            return True
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - closing socket
            log(f"gửi '{msg.get('loai')}' lỗi: {e}")
            return False

    async def _serve(self, ws) -> None:
        """One connection, until it closes."""
        await ws.send(json.dumps(self.session.hello(), ensure_ascii=False))
        resender = None
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=3 * self.nhip_s)
                except asyncio.TimeoutError:
                    log(f"không nhận được gì trong {3 * self.nhip_s} s -> coi như mất kết nối")
                    await ws.close()
                    return
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    log("bỏ tin nhắn không phải JSON")
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("loai") == "chao_lai":
                    if not msg.get("ok"):
                        log(f"chao_lai từ chối: {str(msg.get('ly_do') or msg)[:200]}")
                        await ws.close()
                        return
                    nhip = msg.get("nhip_s")
                    if isinstance(nhip, (int, float)) and nhip > 0:
                        self.nhip_s = float(nhip)
                    self._linked = True
                    log(f"đã nối AgentOffice (may_id {self.entry['may_id']}, nhịp {self.nhip_s:g} s)")
                    await self.session.linked(self._send, msg)
                    if resender is None:
                        resender = asyncio.create_task(self._resend_loop())
                    continue
                if not self._linked:
                    log(f"bỏ '{msg.get('loai')}' trước chao_lai")
                    continue
                await self.session.handle(msg)
        finally:
            if resender:
                resender.cancel()

    async def _resend_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            await self.session.resend_due()
