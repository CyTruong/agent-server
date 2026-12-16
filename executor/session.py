"""One machine's side of the protocol (v2): its session, its operations and results.

Rules carried out here (docs/EXECUTOR_PROTOCOL.md, names of docs/linux-agent-protocol-v2.md):
  * one operation at a time, only inside a session opened by session_start + ready;
  * an operation id already done is never done again: its stored result is resent;
  * a result is sent again every 10 s until `ack`, and after a reconnect;
  * cancel / the observer's stop: the operation in progress ends as `stopped`, then
    the `stopped` message; after a stop only a NEW session can start;
  * session_end: clipboard cleared, the session's results forgotten.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import agent_log
from agent_log import log
from config import EXECUTOR_GROUP, EXECUTOR_VERSION

from . import timing
from .actions import Actions, Outcome
from .protocol import (
    ENCODINGS,
    RESEND_AFTER_S,
    SKILLS,
    V,
    Operation,
    ProtocolError,
    error,
    message,
    parse_operation,
    result,
)

Uploader = Callable[[str, str, str, bytes], Awaitable[str]]


@dataclass
class Run:
    """An open session (`session_start`)."""
    id: str
    name: str
    total: int
    allowed_windows: list
    delay_ms: int
    processes: list = field(default_factory=list)   # the software's .exe names (open_window)


class Session:
    def __init__(self, device, uploader: Uploader | None = None, actions: Actions | None = None):
        self.device = device
        self.actions = actions or Actions(device)
        self.uploader = uploader
        self.machine_id = ""
        self._send: Callable[[dict], Awaitable[bool]] | None = None   # set while linked
        self.run: Run | None = None
        self.stopped = False                 # the session was stopped; only a new one may start
        self.results: dict[str, dict] = {}   # results of this session's operations, by id
        self.outbox: dict[str, list] = {}    # id -> [result, sent_at] waiting for ack
        self.pending: list[dict] = []        # `stopped` not delivered yet (link down)
        self.current: Operation | None = None
        self._task: asyncio.Task | None = None
        self.last: dict | None = None
        self._last_end = 0.0
        self._arrived = 0.0       # when the operation being worked on came in (time log)
        self.version_refused = False         # the server said this protocol version is not served

    # --- link to AgentOffice ----------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def screen_known(self) -> bool:
        w, h = self.device.screen_size()
        return bool(w and h)

    def hello(self) -> dict:
        """`screen` is required in v2 (width / height >= 1, `scale` a number or absent):
        the client says hello only once the screen size is known (screen_known)."""
        w, h = self.device.screen_size()
        screen = {"width": int(w), "height": int(h)} if w and h else None
        return message("hello", machine_id=self.machine_id, version=EXECUTOR_VERSION,
                       group=EXECUTOR_GROUP, skills=list(SKILLS), encodings=list(ENCODINGS),
                       screen=screen, last=self.last)

    async def linked(self, send: Callable[[dict], Awaitable[bool]], welcome: dict) -> None:
        """welcome ok: drop a session the server no longer has, then deliver what is owed."""
        self._send = send
        open_run = welcome.get("open_session")
        open_id = open_run.get("session_id") if isinstance(open_run, dict) else None
        if self.run and open_id != self.run.id:
            log(f"server không còn mở phiên {self.run.id} -> kết thúc phía máy")
            await self._end_run()
        for item in self.outbox.values():
            await self._emit(item[0])
            item[1] = time.monotonic()
        while self.pending and await self._emit(self.pending[0]):
            self.pending.pop(0)

    def unlinked(self) -> None:
        self._send = None

    async def _emit(self, msg: dict) -> bool:
        if self._send is None:
            return False
        return await self._send(msg)

    async def resend_due(self) -> None:
        """Called every second while linked: results still without `ack`."""
        now = time.monotonic()
        for item in list(self.outbox.values()):
            if now - item[1] >= RESEND_AFTER_S:
                item[1] = now
                await self._emit(item[0])

    async def _deliver(self, res: dict) -> None:
        self.outbox[res["id"]] = [res, time.monotonic()]
        await self._emit(res)

    async def shutdown(self, reason: str) -> None:
        """The link is gone for good (key revoked, replaced, unsupported version):
        stop touching the PC."""
        log(f"dừng máy thực thi: {reason}")
        if self.busy:
            self._task.cancel()
            await asyncio.wait({self._task})
        if self.run:
            await self._end_run()

    # --- inbound ----------------------------------------------------------------

    async def handle(self, msg: dict) -> None:
        if msg.get("v") != V:
            log(f"bỏ tin nhắn phiên bản {msg.get('v')!r} ({msg.get('type')!r})")
            return
        kind = msg.get("type")
        handler = {
            "ping": self._on_ping,
            "session_start": self._on_session_start,
            "operation": self._on_operation,
            "ack": self._on_ack,
            "cancel": self._on_cancel,
            "session_end": self._on_session_end,
            "protocol_error": self._on_protocol_error,
            "pause": self._on_pause,
            "resume": self._on_resume,
        }.get(kind)
        if handler is None:
            log(f"bỏ qua tin nhắn lạ: {kind!r}")
            return
        await handler(msg)

    async def _on_ping(self, msg: dict) -> None:
        await self._emit(message("ping", t=str(msg.get("t") or ""), busy=self.busy))

    async def _on_protocol_error(self, msg: dict) -> None:
        code = msg.get("code")
        log(f"server báo lỗi giao thức: {code} {str(msg.get('message'))[:200]}")
        if code == "version":
            # The server closes with 4008 right after: the client then stops for good.
            self.version_refused = True
            log(f"server không nhận giao thức v{V} -> cần cập nhật linux-agent "
                "(hoặc server) cho cùng phiên bản")

    async def _on_ack(self, msg: dict) -> None:
        self.outbox.pop(str(msg.get("id") or ""), None)

    async def _on_session_start(self, msg: dict) -> None:
        sid = msg.get("session_id")
        if not isinstance(sid, str) or not sid:
            log("session_start thiếu session_id")
            return
        allowed = [w for w in msg.get("allowed_windows") or [] if isinstance(w, str) and w.strip()]
        reason = None
        if self.run and self.run.id == sid:
            reason = "The session was stopped; a new session is needed" if self.stopped else None
        elif self.run and not self.stopped:
            reason = "Another session is running"
        elif not allowed:
            reason = "allowed_windows is missing"
        else:
            if self.run:                        # an old, stopped session
                await self._end_run()
            delay = msg.get("delay_ms")
            self.run = Run(id=sid, name=str(msg.get("name") or "")[:120],
                           total=int(msg.get("total") or 0), allowed_windows=allowed,
                           delay_ms=int(delay) if isinstance(delay, (int, float)) else 0,
                           processes=[p for p in msg.get("processes") or []
                                      if isinstance(p, str) and p.strip()])
            self.stopped, self.results = False, {}
            log(f"mở phiên {sid}: {self.run.total} thao tác, cửa sổ {allowed}")
            await self.device.status(sid, f"Phiên: {self.run.name}", 0, self.run.total)
        if reason:
            await self._emit(message("ready", session_id=sid, ok=False, reason=reason))
        else:
            await self._emit(message("ready", session_id=sid, ok=True))

    async def _on_operation(self, msg: dict) -> None:
        try:
            op = parse_operation(msg)
        except ProtocolError as e:
            log(f"bỏ operation: {e}")
            return
        if op.id in self.results:                 # done already: never again
            log(f"thao tác {op.id} đã làm -> gửi lại kết quả cũ")
            await self._deliver(self.results[op.id])
            return
        if self.current and self.current.id == op.id:
            return                                # still on it; its result will come
        refusal = None
        if not self.run or op.session_id != self.run.id:
            refusal = error("outside_session", "no open session with this session_id")
        elif self.stopped:
            refusal = error("session_stopped", "the session was stopped; a new session is needed")
        elif self.busy:
            refusal = error("busy", "another operation is in progress")
        if refusal:
            log(f"từ chối thao tác {op.id}: {refusal['code']}")
            await self._deliver(result(op.id, op.session_id, "failed", error=refusal))
            return
        self.current = op
        self.last = {"session_id": op.session_id, "operation_id": op.id, "state": "in_progress"}
        self._arrived = time.monotonic()
        self._task = asyncio.create_task(self._perform(op, self.run))

    async def _on_cancel(self, msg: dict) -> None:
        if self.run and msg.get("session_id") == self.run.id and not self.stopped:
            await self._stop("requested", str(msg.get("reason") or ""))

    async def _on_pause(self, msg: dict) -> None:
        """AgentOffice asks the user on the web: the screen stays as it is; the
        observer at the machine sees why (the reason as received, in English)."""
        if not self.run or msg.get("session_id") != self.run.id:
            return
        log(f"phiên {self.run.id} tạm dừng: chờ người dùng trên AgentOffice")
        reason = " ".join(str(msg.get("reason") or "").split())
        await self.device.status(self.run.id, (reason or "Paused")[:160])

    async def _on_resume(self, msg: dict) -> None:
        if not self.run or msg.get("session_id") != self.run.id:
            return
        log(f"phiên {self.run.id} chạy tiếp")
        await self.device.status(self.run.id, f"Chạy tiếp: {self.run.name}"[:160])

    async def _on_session_end(self, msg: dict) -> None:
        if not self.run or msg.get("session_id") != self.run.id:
            log(f"session_end cho phiên không mở: {msg.get('session_id')!r}")
            return
        if self.busy:
            self._task.cancel()
            await asyncio.wait({self._task})
        log(f"kết thúc phiên {self.run.id}: {msg.get('result')}")
        await self._end_run(f"Kết thúc phiên: {msg.get('result') or ''}".strip())

    # --- from the machine --------------------------------------------------------

    async def observer_stop(self, source: str = "") -> None:
        """Stop pressed at the machine (device page or emergency-stop key)."""
        if self.run and not self.stopped:
            log(f"người quan sát dừng phiên ({source or 'thiết bị'})")
            await self._stop("observer")

    # --- carrying out an operation ------------------------------------------------

    async def _perform(self, op: Operation, run: Run) -> None:
        agent_log.set_tag(f"{self.device.device_id}/{op.seq or op.id[:8]}")
        tl = timing.start(op.skill)
        # How long AgentOffice took to send this operation after the last result went
        # out (its planning, the model on its side, a person deciding...).
        gap = (self._arrived - self._last_end) if self._last_end and self._arrived else None
        await self._emit(message("started", id=op.id))
        wait = run.delay_ms / 1000 - (time.monotonic() - self._last_end)
        started = time.monotonic()
        cancelled = False
        try:
            if self._last_end and wait > 0:
                with timing.step("chờ delay_ms"):
                    await asyncio.sleep(wait)
            with timing.step("báo trạng thái"):
                await self.device.status(run.id, f"Bước {op.seq}/{op.total or run.total}: "
                                         f"{op.skill} {op.description}"[:160], op.seq,
                                         op.total or run.total)
            log(f"thao tác {op.skill} bắt đầu")
            outcome = await self.actions.run(op, run.allowed_windows, run.processes)
        except asyncio.CancelledError:
            # Stopped (cancel, the observer, session_end): the result is still owed.
            task = asyncio.current_task()
            if task is not None and hasattr(task, "uncancel"):
                task.uncancel()
            outcome = Outcome().fail("stopped", "stopped", "stopped in the middle of the operation")
            cancelled = True
        elapsed = int((time.monotonic() - started) * 1000)
        with timing.step("gửi ảnh + kết quả"):
            res = await self._result(op, outcome, elapsed, upload=not cancelled)
        log(f"thao tác {op.skill} -> {res['status']} (acted={res['acted']}, {elapsed} ms)")
        timing.finish(tl, f"AgentOffice gửi thao tác này sau {gap:.1f} s" if gap is not None
                      else "thao tác đầu của phiên")
        self.results[op.id] = res
        self.last = {"session_id": op.session_id, "operation_id": op.id, "state": "done"}
        self.current = None
        self._last_end = time.monotonic()
        await self._deliver(res)

    async def _result(self, op: Operation, out: Outcome, elapsed: int, upload: bool) -> dict:
        shots, failures = {}, []
        for role, frame in (("before", out.frame_before), ("after", out.frame_after)):
            if frame is None or not upload or self.uploader is None:
                continue
            try:
                with timing.timed("tải ảnh lên", role):
                    shots[role] = await self.uploader(op.session_id, op.id, role, frame)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the operation result still goes out
                failures.append(f"{role}: {e}")
        out.frame_before = out.frame_after = None   # the machine keeps no screenshots
        extra = await self._component_shots(op, out, upload, failures)
        return result(op.id, op.session_id, out.status, acted=self.device.touched,
                      read_back=out.read_back, confidence=out.confidence, point=out.point,
                      window=out.window, dialogs=out.dialogs,
                      shot_before=shots.get("before"), shot_after=shots.get("after"),
                      duration_ms=elapsed, error=out.error,
                      shot_error="; ".join(failures)[:300] or None,
                      window_source=out.window_source if out.window else None,
                      window_entry=out.window_entry,
                      read_back_source=out.read_back_source if out.read_back is not None else None,
                      extra=extra)

    async def _component_shots(self, op: Operation, out: Outcome, upload: bool,
                               failures: list) -> dict:
        """scan_form / target.component (2026-12-05): the client area's picture
        (role=form -> form.image) and the boxes' pictures (role=field -> field_shot,
        also_shots), uploaded; the result fields that go with them."""
        async def send(role, data):
            if data is None or not upload or self.uploader is None:
                return None
            try:
                with timing.timed("tải ảnh lên", role):
                    return await self.uploader(op.session_id, op.id, role, data)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the operation result still goes out
                failures.append(f"{role}: {e}")
                return None
        extra: dict = {}
        if out.form is not None:
            form = dict(out.form)
            form["image"] = await send("form", out.form_png)
            extra["form"] = form
        if out.field_png is not None:
            extra["field_shot"] = await send("field", out.field_png)
        if out.also_pngs:
            shots = {}
            for ident, data in out.also_pngs.items():
                shot = await send("field", data)
                if shot:
                    shots[str(ident)] = shot
            extra["also_shots"] = shots
        if out.also_missing:
            extra["also_shots_missing"] = list(out.also_missing)
        if out.form_changed is not None:
            extra["form_changed"] = out.form_changed
            extra["changed_box"] = out.changed_box
        if out.cells is not None:
            # type_many (0.7.0): each cell with its own picture
            cells = []
            for i, rec in enumerate(out.cells):
                rec = dict(rec)
                rec["field_shot"] = await send("field", out.cell_pngs.get(i))
                cells.append(rec)
            extra["cells"] = cells
            extra["cells_done"] = out.cells_done or 0
            extra["cells_stop"] = out.cells_stop
        out.form_png = out.field_png = None
        out.also_pngs, out.cell_pngs = {}, {}
        return extra

    async def _stop(self, reason: str, note: str = "") -> None:
        run, self.stopped = self.run, True
        op_id = self.current.id if self.current else None
        await self.device.flush()
        if self.busy:
            self._task.cancel()
            await asyncio.wait({self._task})     # sends its result (stopped)
        stopped = message("stopped", session_id=run.id, operation_id=op_id, reason=reason)
        if not await self._emit(stopped):
            self.pending.append(stopped)
        await self.device.status(run.id, (note or "Đã dừng phiên")[:160], final=True)

    async def _end_run(self, note: str = "Kết thúc phiên") -> None:
        sid = self.run.id if self.run else ""
        await self.device.clear_clipboard()
        maps = getattr(self.actions, "maps", None)
        if maps is not None:
            maps.clear(sid)                   # scan_form maps hold pictures of the screen
        self.outbox = {k: v for k, v in self.outbox.items() if v[0].get("session_id") != sid}
        self.pending = [m for m in self.pending if m.get("session_id") != sid]
        self.results, self.run, self.stopped = {}, None, False
        self.current, self.last = None, None
        await self.device.status(sid, note, final=True)
