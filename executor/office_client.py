"""The WebSocket from one machine to AgentOffice (§2): the machine dials out,
authenticates with its key, says `hello` first, answers `ping`, and reconnects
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
    4003: "khoá máy sai hoặc đã bị thu hồi: ghép lại máy (python agent.py pair ...)",
    4008: "server không nhận phiên bản giao thức này (máy gửi v2): cần cập nhật linux-agent "
          "hoặc server cho cùng phiên bản",
}
BAD_FORMAT = 4400
BAD_FORMAT_LIMIT = 3   # 4400 this many times in a row -> stop
BACKOFF_START = 1
BACKOFF_MAX = 30
DEFAULT_PING_S = 15
SCREEN_TIMEOUT_S = 15   # one screenshot to learn the screen size before `hello`
SCREEN_RETRY_S = 10     # ... tried again this often while the PC does not answer


class OfficeClient:
    def __init__(self, entry: dict, session, ssl_ctx: ssl.SSLContext | None = None,
                 connect=websockets.connect):
        self.entry = entry
        self.session = session
        session.machine_id = entry["machine_id"]
        self._ssl = ssl_ctx
        self._connect = connect
        self._ws = None
        self._linked = False   # this connection got welcome ok
        self.ping_s = DEFAULT_PING_S
        self.stopped: str | None = None   # why this client gave up for good

    async def run(self) -> None:
        agent_log.set_tag(self.session.device.device_id)
        backoff, bad_format = BACKOFF_START, 0
        url = self.entry["ws_url"]
        while self.stopped is None:
            if not await self._screen_ready():
                continue
            code, self._linked = None, False
            try:
                kwargs = {"additional_headers": {"Authorization": f"Bearer {self.entry['machine_key']}"},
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

    async def _screen_ready(self) -> bool:
        """Protocol v2 requires `hello.screen`: until the screen size is known (from a
        screenshot) the machine does not connect - it could not act anyway."""
        if self.session.screen_known:
            return True
        try:
            await asyncio.wait_for(self.session.device.screenshot(), SCREEN_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - PC / relay offline: try again later
            log(f"chưa chụp được màn hình ({type(e).__name__}) -> chưa nối AgentOffice, "
                f"thử lại sau {SCREEN_RETRY_S} s")
        if self.session.screen_known:
            return True
        await asyncio.sleep(SCREEN_RETRY_S)
        return False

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
            log(f"gửi '{msg.get('type')}' lỗi: {e}")
            return False

    async def _serve(self, ws) -> None:
        """One connection, until it closes."""
        await ws.send(json.dumps(self.session.hello(), ensure_ascii=False))
        resender = None
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=3 * self.ping_s)
                except asyncio.TimeoutError:
                    log(f"không nhận được gì trong {3 * self.ping_s} s -> coi như mất kết nối")
                    await ws.close()
                    return
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    log("bỏ tin nhắn không phải JSON")
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "welcome":
                    if not msg.get("ok"):
                        log(f"welcome từ chối: {str(msg.get('reason') or msg)[:200]}")
                        await ws.close()
                        return
                    ping = msg.get("ping_s")
                    if isinstance(ping, (int, float)) and ping > 0:
                        self.ping_s = float(ping)
                    self._linked = True
                    log(f"đã nối AgentOffice (machine_id {self.entry['machine_id']}, nhịp {self.ping_s:g} s)")
                    await self.session.linked(self._send, msg)
                    if resender is None:
                        resender = asyncio.create_task(self._resend_loop())
                    continue
                if not self._linked:
                    log(f"bỏ '{msg.get('type')}' trước welcome")
                    continue
                await self.session.handle(msg)
        finally:
            if resender:
                resender.cancel()

    async def _resend_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            await self.session.resend_due()
