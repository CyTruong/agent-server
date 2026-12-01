"""One machine's side of the protocol: its run (phien), its actions and results.

Rules carried out here (docs/EXECUTOR_PROTOCOL.md):
  * one action at a time, only inside a run opened by bat_dau_phien + san_sang;
  * an action id already done is never done again: its stored ket_qua is resent;
  * a ket_qua is sent again every 10 s until da_nhan, and after a reconnect;
  * huy / the observer's stop: the action in progress ends as da_dung, then `dung`;
    after a stop only a NEW run can start;
  * ket_thuc_phien: clipboard cleared, the run's results forgotten.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

import agent_log
from agent_log import log
from config import EXECUTOR_GROUP, EXECUTOR_VERSION

from .actions import Actions, Outcome
from .protocol import (
    BANG_MA,
    KY_NANG,
    RESEND_AFTER_S,
    V,
    ProtocolError,
    ThaoTac,
    ket_qua,
    loi,
    message,
    parse_thao_tac,
)

Uploader = Callable[[str, str, str, bytes], Awaitable[str]]


@dataclass
class Phien:
    id: str
    ten: str
    tong: int
    cua_so_cho_phep: list
    nghi_giua_ms: int
    tien_trinh: list = None   # the software's .exe names (mo_cua_so looks for them)


class Session:
    def __init__(self, device, uploader: Uploader | None = None, actions: Actions | None = None):
        self.device = device
        self.actions = actions or Actions(device)
        self.uploader = uploader
        self.may_id = ""
        self._send: Callable[[dict], Awaitable[bool]] | None = None   # set while linked
        self.phien: Phien | None = None
        self.stopped = False                 # the run was stopped; only a new one may start
        self.results: dict[str, dict] = {}   # ket_qua of this run's actions, by id
        self.outbox: dict[str, list] = {}    # id -> [ket_qua, sent_at] waiting for da_nhan
        self.pending: list[dict] = []        # `dung` not delivered yet (link down)
        self.current: ThaoTac | None = None
        self._task: asyncio.Task | None = None
        self.gan_nhat: dict | None = None
        self._last_end = 0.0

    # --- link to AgentOffice ----------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def hello(self) -> dict:
        w, h = self.device.screen_size()
        # Unknown until the first screenshot: then the whole man_hinh is null
        # (AgentOffice requires rong/cao >= 1 when the object is there).
        screen = {"rong": int(w), "cao": int(h), "ti_le": None} if w and h else None
        return message("chao", may_id=self.may_id, phien_ban=EXECUTOR_VERSION,
                       nhom=EXECUTOR_GROUP, ky_nang=list(KY_NANG), bang_ma=list(BANG_MA),
                       man_hinh=screen, gan_nhat=self.gan_nhat)

    async def linked(self, send: Callable[[dict], Awaitable[bool]], chao_lai: dict) -> None:
        """chao_lai ok: drop a run the server no longer has, then deliver what is owed."""
        self._send = send
        open_run = chao_lai.get("phien_dang_mo")
        open_id = open_run.get("phien_id") if isinstance(open_run, dict) else None
        if self.phien and open_id != self.phien.id:
            log(f"server không còn mở phiên {self.phien.id} -> kết thúc phía máy")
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
        """Called every second while linked: ket_qua still without da_nhan."""
        now = time.monotonic()
        for item in list(self.outbox.values()):
            if now - item[1] >= RESEND_AFTER_S:
                item[1] = now
                await self._emit(item[0])

    async def _deliver(self, result: dict) -> None:
        self.outbox[result["id"]] = [result, time.monotonic()]
        await self._emit(result)

    async def shutdown(self, reason: str) -> None:
        """The link is gone for good (key revoked, replaced, unsupported version):
        stop touching the PC."""
        log(f"dừng máy thực thi: {reason}")
        if self.busy:
            self._task.cancel()
            await asyncio.wait({self._task})
        if self.phien:
            await self._end_run()

    # --- inbound ----------------------------------------------------------------

    async def handle(self, msg: dict) -> None:
        if msg.get("v") != V:
            log(f"bỏ tin nhắn phiên bản {msg.get('v')!r} ({msg.get('loai')!r})")
            return
        loai = msg.get("loai")
        handler = {
            "nhip": self._on_nhip,
            "bat_dau_phien": self._on_bat_dau_phien,
            "thao_tac": self._on_thao_tac,
            "da_nhan": self._on_da_nhan,
            "huy": self._on_huy,
            "ket_thuc_phien": self._on_ket_thuc_phien,
            "loi_giao_thuc": self._on_loi_giao_thuc,
            "tam_dung": self._on_tam_dung,
            "tiep_tuc": self._on_tiep_tuc,
        }.get(loai)
        if handler is None:
            log(f"bỏ qua tin nhắn lạ: {loai!r}")
            return
        await handler(msg)

    async def _on_nhip(self, msg: dict) -> None:
        await self._emit(message("nhip", t=msg.get("t"), ban=self.busy))

    async def _on_loi_giao_thuc(self, msg: dict) -> None:
        log(f"server báo lỗi giao thức: {msg.get('ma')} {str(msg.get('mo_ta'))[:200]}")

    async def _on_da_nhan(self, msg: dict) -> None:
        self.outbox.pop(str(msg.get("id") or ""), None)

    async def _on_bat_dau_phien(self, msg: dict) -> None:
        pid = msg.get("phien_id")
        if not isinstance(pid, str) or not pid:
            log("bat_dau_phien thiếu phien_id")
            return
        allowed = [w for w in msg.get("cua_so_cho_phep") or [] if isinstance(w, str) and w.strip()]
        reason = None
        if self.phien and self.phien.id == pid:
            reason = "Phiên đã dừng, cần mở phiên mới" if self.stopped else None
        elif self.phien and not self.stopped:
            reason = "Đang chạy phiên khác"
        elif not allowed:
            reason = "Thiếu cua_so_cho_phep"
        else:
            if self.phien:                      # an old, stopped run
                await self._end_run()
            nghi = msg.get("nghi_giua_ms")
            self.phien = Phien(id=pid, ten=str(msg.get("ten") or "")[:120],
                               tong=int(msg.get("tong") or 0), cua_so_cho_phep=allowed,
                               nghi_giua_ms=int(nghi) if isinstance(nghi, (int, float)) else 0,
                               tien_trinh=[t for t in msg.get("tien_trinh") or []
                                           if isinstance(t, str) and t.strip()])
            self.stopped, self.results = False, {}
            log(f"mở phiên {pid}: {self.phien.tong} thao tác, cửa sổ {allowed}")
            await self.device.status(pid, f"Phiên: {self.phien.ten}", 0, self.phien.tong)
        if reason:
            await self._emit(message("san_sang", phien_id=pid, ok=False, ly_do=reason))
        else:
            await self._emit(message("san_sang", phien_id=pid, ok=True))

    async def _on_thao_tac(self, msg: dict) -> None:
        try:
            op = parse_thao_tac(msg)
        except ProtocolError as e:
            log(f"bỏ thao_tac: {e}")
            return
        if op.id in self.results:                 # done already: never again
            log(f"thao tác {op.id} đã làm -> gửi lại kết quả cũ")
            await self._deliver(self.results[op.id])
            return
        if self.current and self.current.id == op.id:
            return                                # still on it; its result will come
        refusal = None
        if not self.phien or op.phien_id != self.phien.id:
            refusal = loi("ngoai_phien", "không có phiên đang mở với phien_id này")
        elif self.stopped:
            refusal = loi("phien_da_dung", "phiên đã dừng; cần mở phiên mới")
        elif self.busy:
            refusal = loi("ban", "đang làm thao tác khác")
        if refusal:
            log(f"từ chối thao tác {op.id}: {refusal['ma']}")
            await self._deliver(ket_qua(op.id, op.phien_id, "khong_lam_duoc", loi=refusal))
            return
        self.current = op
        self.gan_nhat = {"phien_id": op.phien_id, "thao_tac_id": op.id, "trang_thai": "dang_lam"}
        self._task = asyncio.create_task(self._perform(op, self.phien))

    async def _on_huy(self, msg: dict) -> None:
        if self.phien and msg.get("phien_id") == self.phien.id and not self.stopped:
            await self._stop("theo_yeu_cau")

    async def _on_tam_dung(self, msg: dict) -> None:
        """AgentOffice asks the user on the web (AgentOffice extension): the screen
        stays as it is; the observer at the machine sees why."""
        if not self.phien or msg.get("phien_id") != self.phien.id:
            return
        log(f"phiên {self.phien.id} tạm dừng: chờ người dùng trên AgentOffice")
        reason = " ".join(str(msg.get("ly_do") or "").split())
        await self.device.status(self.phien.id, f"Chờ người dùng trả lời trên AgentOffice: "
                                 f"{reason}"[:160])

    async def _on_tiep_tuc(self, msg: dict) -> None:
        if not self.phien or msg.get("phien_id") != self.phien.id:
            return
        log(f"phiên {self.phien.id} chạy tiếp")
        await self.device.status(self.phien.id, f"Chạy tiếp: {self.phien.ten}"[:160])

    async def _on_ket_thuc_phien(self, msg: dict) -> None:
        if not self.phien or msg.get("phien_id") != self.phien.id:
            log(f"ket_thuc_phien cho phiên không mở: {msg.get('phien_id')!r}")
            return
        if self.busy:
            self._task.cancel()
            await asyncio.wait({self._task})
        log(f"kết thúc phiên {self.phien.id}: {msg.get('ket_qua')}")
        await self._end_run(f"Kết thúc phiên: {msg.get('ket_qua') or ''}".strip())

    # --- from the machine --------------------------------------------------------

    async def observer_stop(self, source: str = "") -> None:
        """Stop pressed at the machine (device page or emergency-stop key)."""
        if self.phien and not self.stopped:
            log(f"người quan sát dừng phiên ({source or 'thiết bị'})")
            await self._stop("nguoi_quan_sat")

    # --- carrying out an action ------------------------------------------------------

    async def _perform(self, op: ThaoTac, phien: Phien) -> None:
        agent_log.set_tag(f"{self.device.device_id}/{op.stt or op.id[:8]}")
        await self._emit(message("bat_dau", id=op.id))
        wait = phien.nghi_giua_ms / 1000 - (time.monotonic() - self._last_end)
        started = time.monotonic()
        cancelled = False
        try:
            if self._last_end and wait > 0:
                await asyncio.sleep(wait)
            await self.device.status(phien.id, f"Bước {op.stt}/{op.tong or phien.tong}: "
                                     f"{op.ky_nang} {op.mo_ta}"[:160], op.stt, op.tong or phien.tong)
            log(f"thao tác {op.ky_nang} bắt đầu")
            outcome = await self.actions.run(op, phien.cua_so_cho_phep, phien.tien_trinh)
        except asyncio.CancelledError:
            # Stopped (huy, the observer, ket_thuc_phien): the result is still owed.
            task = asyncio.current_task()
            if task is not None and hasattr(task, "uncancel"):
                task.uncancel()
            outcome = Outcome().fail("da_dung", "da_dung", "bị dừng giữa chừng")
            cancelled = True
        elapsed = int((time.monotonic() - started) * 1000)
        result = await self._result(op, outcome, elapsed, upload=not cancelled)
        log(f"thao tác {op.ky_nang} -> {result['trang_thai']} "
            f"(da_tac_dong={result['da_tac_dong']}, {elapsed} ms)")
        self.results[op.id] = result
        self.gan_nhat = {"phien_id": op.phien_id, "thao_tac_id": op.id, "trang_thai": "xong"}
        self.current = None
        self._last_end = time.monotonic()
        await self._deliver(result)

    async def _result(self, op: ThaoTac, out: Outcome, elapsed: int, upload: bool) -> dict:
        images, failures = {}, []
        for vai, frame in (("truoc", out.frame_before), ("sau", out.frame_after)):
            if frame is None or not upload or self.uploader is None:
                continue
            try:
                images[vai] = await self.uploader(op.phien_id, op.id, vai, frame)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the action result still goes out
                failures.append(f"{vai}: {e}")
        out.frame_before = out.frame_after = None   # the machine keeps no screenshots
        return ket_qua(op.id, op.phien_id, out.trang_thai, da_tac_dong=self.device.touched,
                       doc_lai=out.doc_lai, do_tin_cay=out.do_tin_cay, toa_do=out.toa_do,
                       cua_so=out.cua_so, hop_thoai=out.hop_thoai,
                       anh_truoc=images.get("truoc"), anh_sau=images.get("sau"),
                       thoi_gian_ms=elapsed, loi=out.loi,
                       loi_anh="; ".join(failures)[:300] or None)

    async def _stop(self, ly_do: str) -> None:
        phien, self.stopped = self.phien, True
        op_id = self.current.id if self.current else None
        await self.device.flush()
        if self.busy:
            self._task.cancel()
            await asyncio.wait({self._task})     # sends its ket_qua (da_dung)
        dung = message("dung", phien_id=phien.id, thao_tac_id=op_id, ly_do=ly_do)
        if not await self._emit(dung):
            self.pending.append(dung)
        await self.device.status(phien.id, "Đã dừng phiên", final=True)

    async def _end_run(self, note: str = "Kết thúc phiên") -> None:
        pid = self.phien.id if self.phien else ""
        await self.device.clear_clipboard()
        self.outbox = {k: v for k, v in self.outbox.items() if v[0].get("phien_id") != pid}
        self.pending = [m for m in self.pending if m.get("phien_id") != pid]
        self.results, self.phien, self.stopped = {}, None, False
        self.current, self.gan_nhat = None, None
        await self.device.status(pid, note, final=True)
