"""The eight skills of the protocol (§5.2), one action at a time.

Every action that touches the software runs the same way:
  1. options are checked before anything is touched (khong_ho_tro / khong_lam_duoc);
  2. a fresh screenshot, and the window in front must be one the session allows
     (else cua_so_sai and nothing is touched);
  3. the element is located: the hinted point (`goi_y`) if its label reads back,
     else the pointing model; with a label (`nhan`) the spot is read back and must show it;
  4. the input goes out once; the screen is left to settle;
  5. the value is read back as seen, and new dialogs are listed - never closed.

Whether the value is RIGHT is AgentOffice's call, not this module's.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any

from agent_log import log
from imaging import changed_outside, same_screen
from matching import _norm, loosely_contains, value_in, window_allowed
from regions import around
from screen import DeviceError
from typing_input import split_for_type

from .protocol import BANG_MA, KY_NANG, NEEDS_TARGET, ThaoTac, loi

SETTLE_SHOTS = 4        # screenshots at most while waiting for the screen to settle
SETTLE_DELAY = 0.4      # seconds between them
WAIT_POLL = 1.0         # `cho`: seconds between looks
LIST_SCROLLS = 4        # `chon`: wheel steps down the open list before giving up
FINAL_SHOT_TIMEOUT = 15.0

KEY_NAMES = frozenset({"enter", "tab", "esc", "escape", "backspace", "delete", "del", "space",
                       "up", "down", "left", "right", "home", "end"})
MODIFIERS = frozenset({"ctrl", "control", "alt", "shift"})
FORBIDDEN_KEYS = frozenset({"win", "meta", "windows", "lwin", "rwin"})

# --- prompts for the vision model (it is never told the expected value) --------
TITLE_PROMPT = ("Ảnh chụp màn hình Windows. Chép NGUYÊN VĂN tiêu đề của cửa sổ hoặc hộp thoại "
                "đang ở TRƯỚC (đang hoạt động, nằm trên cùng). Chỉ trả về tiêu đề, không giải "
                "thích.")
LABEL_PROMPT = ("Chép lại NGUYÊN VĂN mọi chữ nhìn thấy trong ảnh, đúng dấu tiếng Việt, theo thứ "
                "tự từ trên xuống, mỗi dòng một dòng. Không giải thích, không thêm chữ.")
EMPTY_MARK = "(trống)"
TICK_ANSWERS = {"CO": True, "KHONG": False}


def field_prompt(mo_ta: str) -> str:
    return (f"Ảnh cắt quanh phần tử '{mo_ta}' trên một phần mềm (phần tử nằm ở GIỮA ảnh). "
            "Chép NGUYÊN VĂN chữ đang hiển thị BÊN TRONG phần tử đó (ô nhập: chữ trong ô; ô "
            "chọn: mục đang chọn), đúng dấu, không sửa chính tả, không chép nhãn nằm ngoài ô. "
            f"Phần tử không có chữ thì trả về đúng: {EMPTY_MARK}")


def tick_prompt(mo_ta: str) -> str:
    return (f"Ảnh cắt quanh '{mo_ta}' (ô đánh dấu hoặc nút chọn, ở GIỮA ảnh). Nó đang được "
            "chọn/đánh dấu không? Chỉ trả lời một từ: CO hoặc KHONG. Không nhìn rõ thì trả "
            "lời: KHONG_RO")


def wait_prompt(mo_ta: str, nhan: str) -> str:
    what = mo_ta + (f" (có chữ '{nhan}')" if nhan else "")
    return (f"Trên màn hình có thấy: {what} không? Nếu CÓ: dòng đầu viết CO, các dòng sau "
            "chép nguyên văn chữ của nó. Nếu KHÔNG: chỉ viết KHONG.")


DIALOG_PROMPT = (
    "Ảnh 1 là màn hình TRƯỚC, ảnh 2 là màn hình SAU một thao tác trên phần mềm. Liệt kê mọi "
    "hộp thoại / cửa sổ / thông báo MỚI xuất hiện ở ảnh 2 mà ảnh 1 không có (kể cả dòng "
    "thông báo lỗi màu đỏ cạnh ô). Trả về DUY NHẤT một mảng JSON, mỗi phần tử dạng "
    '{"tieu_de": "...", "noi_dung": "...", "nut": ["..."]}, chép nguyên văn chữ. '
    "Không có gì mới thì trả về []."
)


class ActionStop(Exception):
    """Ends an action early with a protocol status."""

    def __init__(self, trang_thai: str, ma: str, mo_ta: str):
        super().__init__(mo_ta)
        self.trang_thai, self.ma, self.mo_ta = trang_thai, ma, mo_ta


@dataclass
class Outcome:
    trang_thai: str = "ok"
    doc_lai: Any = None
    do_tin_cay: float | None = None
    toa_do: dict | None = None
    cua_so: str | None = None
    hop_thoai: list = field(default_factory=list)
    loi: dict | None = None
    frame_before: bytes | None = None
    frame_after: bytes | None = None

    def fail(self, trang_thai: str, ma: str, mo_ta: str) -> "Outcome":
        self.trang_thai, self.loi = trang_thai, loi(ma, mo_ta)
        return self


def parse_combo(combo) -> tuple | None:
    """(tool, args) for a `phim` value, or None when it is not allowed/known.
    The Windows key and ctrl+alt+del are refused."""
    if not isinstance(combo, str):
        return None
    parts = [p for p in combo.lower().replace(" ", "").split("+") if p]
    if not parts or len(parts) > 4 or any(p in FORBIDDEN_KEYS for p in parts):
        return None
    if {"ctrl", "alt"} <= set(parts) and parts[-1] in ("del", "delete"):
        return None
    *mods, last = parts
    if any(m not in MODIFIERS for m in mods):
        return None
    known = (last in KEY_NAMES or re.fullmatch(r"[a-z0-9]", last)
             or re.fullmatch(r"f([1-9]|1[0-2])", last))
    if not known:
        return None
    if not mods and last in KEY_NAMES:
        return "key", {"name": last}
    return "hotkey", {"combo": "+".join(parts)}


def parse_dialogs(text: str | None) -> list:
    """The JSON list the vision model returned, cleaned; [] when unreadable."""
    if not text:
        return []
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        items = json.loads(text[start:end + 1])
    except ValueError:
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        buttons = item.get("nut") if isinstance(item.get("nut"), list) else []
        out.append({"tieu_de": str(item.get("tieu_de") or "")[:200],
                    "noi_dung": str(item.get("noi_dung") or "")[:500],
                    "nut": [str(b)[:40] for b in buttons[:6]]})
    return out[:5]


def first_word(text: str | None) -> str:
    """'Có.' -> 'CO', 'KHONG_RO' -> 'KHONG_RO' (accents dropped, upper case)."""
    words = (text or "").strip().split()
    return re.sub(r"[^A-Z_]", "", _norm(words[0]).upper()) if words else ""


def _confidence(verified: bool, text) -> float:
    if text is None:
        return 0.0
    return 0.9 if verified else 0.6


class Actions:
    def __init__(self, device):
        self.d = device

    async def run(self, op: ThaoTac, allowed: list) -> Outcome:
        """Carry out one action within op.het_han_s. Never raises except on
        cancellation (the session then reports da_dung)."""
        out = Outcome()
        self.d.begin(op.id)
        try:
            await asyncio.wait_for(self._run(op, allowed, out), op.het_han_s)
        except asyncio.TimeoutError:
            out.fail("het_gio", "het_gio", f"quá {op.het_han_s:g} s")
        except ActionStop as stop:
            out.fail(stop.trang_thai, stop.ma, stop.mo_ta)
        except DeviceError as e:
            out.fail("loi_thiet_bi", "loi_thiet_bi", str(e))
        if out.trang_thai != "ok" and self.d.touched and op.chup != "khong" \
                and out.frame_after is None:
            # Something reached the software before it went wrong: show the result.
            try:
                out.frame_after = await asyncio.wait_for(self.d.screenshot(), FINAL_SHOT_TIMEOUT)
            except (asyncio.TimeoutError, DeviceError):
                pass
        if op.chup == "khong":
            out.frame_before = out.frame_after = None
        return out

    # --- the common frame ------------------------------------------------------

    def _check(self, op: ThaoTac) -> None:
        """Refuse what cannot be done BEFORE anything is touched."""
        k, value, opt = op.ky_nang, op.gia_tri, op.tuy_chon
        if k not in KY_NANG:
            raise ActionStop("khong_ho_tro", "ky_nang", f"kỹ năng '{k}' không hỗ trợ")
        if k in NEEDS_TARGET and not op.mo_ta:
            raise ActionStop("khong_lam_duoc", "thieu_dich", "thiếu dich.mo_ta")
        if k in ("nhap", "chon"):
            if not isinstance(value, str) or (k == "chon" and not value.strip()):
                raise ActionStop("khong_lam_duoc", "gia_tri", "gia_tri phải là chuỗi")
            if "\n" in value or "\r" in value:
                raise ActionStop("khong_lam_duoc", "nhieu_dong",
                                 "giá trị nhiều dòng chưa hỗ trợ (Enter có thể bấm nút mặc định)")
            if opt.get("bang_ma", "unicode") not in BANG_MA:
                raise ActionStop("khong_ho_tro", "bang_ma",
                                 f"bảng mã '{opt.get('bang_ma')}' không hỗ trợ (chỉ unicode)")
            try:
                split_for_type(value)
            except ValueError as e:
                raise ActionStop("khong_lam_duoc", "gia_tri", str(e)) from None
        if k == "nhap" and opt.get("sau_khi_nhap", "khong") not in ("khong", "tab", "enter"):
            raise ActionStop("khong_lam_duoc", "tuy_chon", "sau_khi_nhap phải là khong/tab/enter")
        if k == "chon" and opt.get("cach_chon", "mo_danh_sach") not in ("mo_danh_sach", "go_chu"):
            raise ActionStop("khong_lam_duoc", "tuy_chon", "cach_chon phải là mo_danh_sach/go_chu")
        if k == "tick" and not isinstance(value, bool):
            raise ActionStop("khong_lam_duoc", "gia_tri", "gia_tri của tick phải là true/false")
        if k == "bam":
            kieu = opt.get("kieu_bam", "don")
            if kieu == "doi":
                raise ActionStop("khong_ho_tro", "kieu_bam",
                                 "bấm đúp chưa hỗ trợ (hai lệnh qua relay quá chậm để thành double-click)")
            if kieu not in ("don", "phai"):
                raise ActionStop("khong_lam_duoc", "tuy_chon", "kieu_bam phải là don/doi/phai")
        if k == "phim" and parse_combo(value) is None:
            raise ActionStop("khong_ho_tro", "phim", f"tổ hợp phím '{value}' không hỗ trợ hoặc bị cấm")

    async def _run(self, op: ThaoTac, allowed: list, out: Outcome) -> None:
        self._check(op)
        d = self.d
        if op.ky_nang == "chup":
            out.frame_after = await d.screenshot()
            out.cua_so = await self._title(out.frame_after)
            return
        before = await d.screenshot()
        if op.chup == "truoc_sau":
            out.frame_before = before
        title = await self._title(before)
        out.cua_so = title
        if not window_allowed(title, allowed):
            raise ActionStop("cua_so_sai", "cua_so_sai",
                             f"cửa sổ ở trước là '{(title or '?')[:80]}', không thuộc "
                             "cua_so_cho_phep")
        acted = await getattr(self, "_" + op.ky_nang)(op, out)
        after = d.raw_frame
        if op.chup != "khong":
            out.frame_after = after
        if acted and after is not None:
            changed = changed_outside(before, after, self._expected_change(op, out))
            # The PC's own title is cheap: always look. Reading it off the screen
            # costs a model call: only when something changed.
            title_after = await (self._title(after) if changed else d.foreground_title())
            if title_after is not None:
                out.cua_so = title_after
            if changed or _norm(title or "") != _norm(out.cua_so or ""):
                out.hop_thoai = parse_dialogs(await d.ask([before, after], DIALOG_PROMPT))

    def _expected_change(self, op: ThaoTac, out: Outcome) -> tuple | None:
        """Where the action itself changes the screen, as 0..1 fractions: only the
        text typed into the field (nhap without Tab/Enter). Validation messages
        mostly come on leaving the field, so any other change is looked at."""
        if op.ky_nang != "nhap" or op.tuy_chon.get("sau_khi_nhap", "khong") != "khong" \
                or not out.toa_do or not self.d.scr_w:
            return None
        x, y, w, h = self._box(out.toa_do["x"], out.toa_do["y"], 450, 22, 450, 22)
        sw, sh = self.d.scr_w, self.d.scr_h
        return (x / sw, y / sh, (x + w) / sw, (y + h) / sh)

    async def _title(self, frame: bytes) -> str | None:
        native = await self.d.foreground_title()
        if native is not None:
            return native
        lines = (await self.d.ask([frame], TITLE_PROMPT) or "").strip().splitlines()
        return lines[0].strip(" '\"`*") or None if lines else None

    async def _settle(self) -> bytes:
        """Screenshots until two in a row look the same (or SETTLE_SHOTS)."""
        prev = None
        for _ in range(SETTLE_SHOTS):
            await asyncio.sleep(SETTLE_DELAY)
            frame = await self.d.screenshot()
            if prev is not None and same_screen(prev, frame):
                return frame
            prev = frame
        return prev

    # --- locating and reading -------------------------------------------------------

    def _box(self, sx: int, sy: int, left: int, up: int, right: int, down: int) -> tuple:
        return around(sx, sy, left, up, right, down, self.d.scr_w, self.d.scr_h)

    async def _read_label(self, sx: int, sy: int) -> str | None:
        """Text around a point, wide to the left and above where labels sit."""
        return await self.d.read_region(self._box(sx, sy, 560, 60, 240, 40), LABEL_PROMPT, "label")

    async def _read_field(self, op: ThaoTac, sx: int, sy: int) -> str | None:
        text = await self.d.read_region(self._box(sx, sy, 450, 22, 450, 22),
                                        field_prompt(op.mo_ta), "field")
        if text is None:
            return None
        text = text.strip()
        return "" if text == EMPTY_MARK or not text else text

    async def _locate(self, op: ThaoTac, out: Outcome) -> tuple:
        """(x, y, verified) in screen pixels. Raises ActionStop khong_thay."""
        nhan, hint = op.nhan, op.goi_y()
        if hint and nhan:
            if loosely_contains(nhan, await self._read_label(*hint)):
                log(f"goi_y {hint} khớp nhãn -> không cần định vị lại")
                out.toa_do = {"x": hint[0], "y": hint[1]}
                return hint[0], hint[1], True
        point = await self.d.ground(op.mo_ta, keywords=[nhan] if nhan else None,
                                         window=op.dich.get("cua_so") or None)
        if not point:
            raise ActionStop("khong_thay", "khong_thay", f"không tìm thấy '{op.mo_ta}'")
        verified = False
        if nhan:
            seen = await self._read_label(*point)
            if not loosely_contains(nhan, seen):
                shown = " / ".join(line.strip() for line in (seen or "").splitlines()[:2])
                raise ActionStop("khong_thay", "nhan_khong_khop",
                                 f"chỗ tìm được ghi '{shown[:80] or '?'}', không có nhãn '{nhan}'")
            verified = True
        out.toa_do = {"x": point[0], "y": point[1]}
        return point[0], point[1], verified

    # --- the skills: each returns whether it touched the software -----------------

    async def _nhap(self, op: ThaoTac, out: Outcome) -> bool:
        d, value = self.d, op.gia_tri
        sx, sy, verified = await self._locate(op, out)
        await d.click(sx, sy)
        await d.hotkey("ctrl+a")
        if value == "":
            await d.key("delete")
        else:
            await d.type_text(value)
        after = op.tuy_chon.get("sau_khi_nhap", "khong")
        if after in ("tab", "enter"):
            await d.key(after)
        await self._settle()
        out.doc_lai = await self._read_field(op, sx, sy)
        out.do_tin_cay = _confidence(verified, out.doc_lai)
        return True

    async def _chon(self, op: ThaoTac, out: Outcome) -> bool:
        d, value = self.d, op.gia_tri
        sx, sy, verified = await self._locate(op, out)
        if op.tuy_chon.get("cach_chon", "mo_danh_sach") == "go_chu":
            await d.click(sx, sy)
            await d.hotkey("ctrl+a")
            await d.type_text(value)
            await d.key("enter")
            await self._settle()
        else:
            await d.click(sx, sy)
            await self._settle()
            item = None
            for step in range(LIST_SCROLLS + 1):
                point = await d.ground(f"mục '{value}' trong danh sách đang mở", [value])
                if point and value_in(value, await d.read_region(
                        self._box(point[0], point[1], 300, 18, 300, 18), LABEL_PROMPT, "item")):
                    item = point
                    break
                if step < LIST_SCROLLS:
                    await d.move(sx, sy + 60)     # the wheel scrolls what is under the cursor
                    await d.call("scroll", {"amount": -3})
                    await self._settle()
            if item is None:
                await d.key("esc")
                await self._settle()
                raise ActionStop("khong_lam_duoc", "khong_co_muc", "danh sách không có mục cần chọn")
            await d.click(*item)
            await self._settle()
        out.doc_lai = await self._read_field(op, sx, sy)
        out.do_tin_cay = _confidence(verified, out.doc_lai)
        return True

    async def _read_tick(self, op: ThaoTac, sx: int, sy: int) -> bool | None:
        text = await self.d.read_region(self._box(sx, sy, 200, 25, 200, 25),
                                        tick_prompt(op.mo_ta), "tick")
        return TICK_ANSWERS.get(first_word(text))

    async def _tick(self, op: ThaoTac, out: Outcome) -> bool:
        sx, sy, verified = await self._locate(op, out)
        state = await self._read_tick(op, sx, sy)
        if state is None:
            raise ActionStop("khong_lam_duoc", "khong_doc_duoc", "không đọc được trạng thái ô")
        acted = False
        if state != op.gia_tri:
            await self.d.click(sx, sy)
            await self._settle()
            state = await self._read_tick(op, sx, sy)
            acted = True
        out.doc_lai = state
        out.do_tin_cay = _confidence(verified, state)
        return acted

    async def _bam(self, op: ThaoTac, out: Outcome) -> bool:
        sx, sy, verified = await self._locate(op, out)
        await self.d.click(sx, sy, button=2 if op.tuy_chon.get("kieu_bam") == "phai" else 1)
        await self._settle()
        out.do_tin_cay = 0.9 if verified else 0.6
        return True

    async def _phim(self, op: ThaoTac, out: Outcome) -> bool:
        tool, args = parse_combo(op.gia_tri)
        await self.d.call(tool, args)
        await self._settle()
        return True

    async def _doc(self, op: ThaoTac, out: Outcome) -> bool:
        sx, sy, verified = await self._locate(op, out)
        out.doc_lai = await self._read_field(op, sx, sy)
        out.do_tin_cay = _confidence(verified, out.doc_lai)
        return False

    async def _cho(self, op: ThaoTac, out: Outcome) -> bool:
        """Look again about every second until it shows up; the action's own
        timeout (het_han_s) ends the wait with het_gio."""
        frame = self.d.raw_frame
        while True:
            reply = (await self.d.ask([frame], wait_prompt(op.mo_ta, op.nhan)) or "").strip()
            lines = reply.splitlines()
            if lines and first_word(lines[0]) == "CO":
                text = "\n".join(lines[1:]).strip()
                out.doc_lai = text or None
                out.do_tin_cay = 0.8
                return False
            await asyncio.sleep(WAIT_POLL)
            frame = await self.d.screenshot()
