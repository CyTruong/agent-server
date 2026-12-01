"""Session rules: runs, retries, stops, and every message checked against the schema."""
import asyncio

import pytest

import executor.session as session_mod
from executor.actions import Outcome
from executor.device import Device
from executor.session import Session
from fakes import FakePC, assert_valid, op, schema_validator, jpeg

VALIDATOR = schema_validator()
START = {"loai": "bat_dau_phien", "v": 1, "phien_id": "P", "ten": "Nhập tờ khai", "tong": 3,
         "cua_so_cho_phep": ["Tờ khai nhập khẩu", "Thông báo"], "nghi_giua_ms": 0}


class StubActions:
    """Actions whose outcome and duration the test chooses."""

    def __init__(self, device):
        self.d = device
        self.runs = []
        self.delay = 0
        self.touch = True
        self.outcome = lambda op: Outcome(doc_lai="ok", do_tin_cay=0.9,
                                          frame_before=jpeg(), frame_after=jpeg())

    async def run(self, op, allowed, tien_trinh=None):
        self.d.begin(op.id)
        self.runs.append(op.id)
        self.d.touched = self.touch
        await asyncio.sleep(self.delay)
        return self.outcome(op)


class Harness:
    def __init__(self):
        self.pc = FakePC()
        self.device = Device(self.pc)
        self.uploads = []

        async def upload(phien_id, op_id, vai, data):
            self.uploads.append((op_id, vai))
            return f"img-{op_id}-{vai}"
        self.session = Session(self.device, uploader=upload)
        self.actions = self.session.actions = StubActions(self.device)
        self.session.may_id = "M1"
        self.sent = []

    async def send(self, msg):
        assert_valid(VALIDATOR, msg)
        self.sent.append(msg)
        return True

    async def link(self, phien_dang_mo=None):
        await self.session.linked(self.send, {"loai": "chao_lai", "v": 1, "ok": True,
                                              "phien_dang_mo": phien_dang_mo})

    async def handle(self, msg):
        assert_valid(VALIDATOR, msg)          # what the server sends must be valid too
        await self.session.handle(msg)

    async def settle(self):
        for _ in range(50):
            if not self.session.busy:
                return
            await asyncio.sleep(0.01)

    def of(self, loai):
        return [m for m in self.sent if m["loai"] == loai]


def go(coro_fn):
    asyncio.run(coro_fn(Harness()))


def test_hello_is_valid_and_reports_the_last_action():
    async def t(h):
        assert_valid(VALIDATOR, h.session.hello())
        assert h.session.hello()["gan_nhat"] is None
        await h.link()
        await h.handle(START)
        await h.handle(op("nhap", gia_tri="x"))
        await h.settle()
        last = h.session.hello()["gan_nhat"]
        assert last == {"phien_id": "P", "thao_tac_id": "op1", "trang_thai": "xong"}
    go(t)


def test_a_run_and_its_action():
    async def t(h):
        await h.link()
        await h.handle(START)
        assert h.of("san_sang") == [{"loai": "san_sang", "v": 1, "phien_id": "P", "ok": True}]
        await h.handle(op("nhap", gia_tri="x"))
        await h.settle()
        assert [m["loai"] for m in h.sent] == ["san_sang", "bat_dau", "ket_qua"]
        result = h.of("ket_qua")[0]
        assert result["trang_thai"] == "ok" and result["da_tac_dong"] is True
        assert result["anh_truoc"] == "img-op1-truoc" and result["anh_sau"] == "img-op1-sau"
        assert any(m["type"] == "progress" for m in h.pc.ui)
    go(t)


def test_an_action_outside_a_run_is_refused_without_touching():
    async def t(h):
        await h.link()
        await h.handle(op("bam", dich={"mo_ta": "nút Ghi"}))
        result = h.of("ket_qua")[0]
        assert result["trang_thai"] == "khong_lam_duoc" and result["loi"]["ma"] == "ngoai_phien"
        assert h.actions.runs == []
    go(t)


def test_a_second_run_is_refused_while_one_is_open():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle({**START, "phien_id": "Q"})
        assert h.of("san_sang")[1]["ok"] is False
        assert h.of("san_sang")[1]["ly_do"] == "Đang chạy phiên khác"
    go(t)


def test_a_repeated_action_id_is_answered_not_redone():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle(op("bam", dich={"mo_ta": "nút Ghi"}))
        await h.settle()
        await h.handle(op("bam", dich={"mo_ta": "nút Ghi"}))
        assert h.actions.runs == ["op1"]
        assert len(h.of("ket_qua")) == 2 and h.of("ket_qua")[0] == h.of("ket_qua")[1]
    go(t)


def test_a_second_action_while_busy_is_refused():
    async def t(h):
        h.actions.delay = 0.2
        await h.link()
        await h.handle(START)
        await h.handle(op("nhap", gia_tri="x"))
        await h.handle(op("nhap", id="op2", gia_tri="y"))
        assert h.of("ket_qua")[0]["loi"]["ma"] == "ban"
        await h.settle()
    go(t)


def test_result_is_resent_until_acknowledged(monkeypatch):
    monkeypatch.setattr(session_mod, "RESEND_AFTER_S", 0)

    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle(op("nhap", gia_tri="x"))
        await h.settle()
        await h.session.resend_due()
        assert len(h.of("ket_qua")) == 2
        await h.handle({"loai": "da_nhan", "v": 1, "id": "op1"})
        await h.session.resend_due()
        assert len(h.of("ket_qua")) == 2
    go(t)


def test_results_owed_are_delivered_after_reconnecting():
    async def t(h):
        await h.link()
        await h.handle(START)
        h.session.unlinked()                     # the link drops mid-action
        await h.handle(op("nhap", gia_tri="x"))
        await h.settle()
        assert h.of("ket_qua") == []
        await h.link(phien_dang_mo={"phien_id": "P"})
        assert h.of("ket_qua")[0]["id"] == "op1"
    go(t)


def test_server_without_the_run_ends_it_here():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.link(phien_dang_mo=None)
        assert h.session.phien is None
        assert ("clip_clear", {}) in h.pc.calls
    go(t)


def test_cancel_stops_the_action_and_the_run():
    async def t(h):
        h.actions.delay = 5
        await h.link()
        await h.handle(START)
        await h.handle(op("bam", dich={"mo_ta": "nút Ghi"}))
        await asyncio.sleep(0.05)
        await h.handle({"loai": "huy", "v": 1, "phien_id": "P", "ly_do": "Người dùng dừng"})
        result, stop = h.of("ket_qua")[0], h.of("dung")[0]
        assert result["trang_thai"] == "da_dung" and result["da_tac_dong"] is True
        assert result["anh_truoc"] is None             # no upload once stopped
        assert stop == {"loai": "dung", "v": 1, "phien_id": "P", "thao_tac_id": "op1",
                        "ly_do": "theo_yeu_cau"}
        assert h.sent.index(result) < h.sent.index(stop)
        assert any(m["type"] == "cancel" for m in h.pc.ui)       # device queue flushed
        await h.handle(op("bam", id="op2", dich={"mo_ta": "nút Ghi"}))
        assert h.of("ket_qua")[1]["loi"]["ma"] == "phien_da_dung"
        await h.handle(START)
        assert h.of("san_sang")[1]["ok"] is False
        await h.handle({**START, "phien_id": "Q"})          # a NEW run may start
        assert h.of("san_sang")[2]["ok"] is True
    go(t)


def test_observer_stop_at_the_machine():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.session.observer_stop("keypad")
        assert h.of("dung")[0]["ly_do"] == "nguoi_quan_sat"
        assert h.of("dung")[0]["thao_tac_id"] is None
    go(t)


def test_observer_stop_while_offline_is_delivered_later():
    async def t(h):
        await h.link()
        await h.handle(START)
        h.session.unlinked()
        await h.session.observer_stop("keypad")
        assert h.of("dung") == []
        await h.link(phien_dang_mo={"phien_id": "P"})
        assert h.of("dung")[0]["ly_do"] == "nguoi_quan_sat"
    go(t)


def test_end_of_run_clears_the_clipboard_and_the_results():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle(op("nhap", gia_tri="x"))
        await h.settle()
        await h.handle({"loai": "ket_thuc_phien", "v": 1, "phien_id": "P", "ket_qua": "xong"})
        assert ("clip_clear", {}) in h.pc.calls
        assert h.session.phien is None and h.session.results == {}
        assert h.session.hello()["gan_nhat"] is None
        assert h.pc.ui[-1]["type"] == "done"
    go(t)


def test_heartbeat_answer_says_whether_busy():
    async def t(h):
        await h.link()
        await h.handle({"loai": "nhip", "v": 1, "t": "2026-11-29T09:00:00+07:00"})
        assert h.of("nhip")[-1] == {"loai": "nhip", "v": 1, "t": "2026-11-29T09:00:00+07:00",
                                    "ban": False}
    go(t)


def test_failed_upload_still_sends_the_result():
    async def t(h):
        async def broken(*a):
            raise RuntimeError("HTTP 500")
        h.session.uploader = broken
        await h.link()
        await h.handle(START)
        await h.handle(op("nhap", gia_tri="x"))
        await h.settle()
        result = h.of("ket_qua")[0]
        assert result["trang_thai"] == "ok" and result["anh_sau"] is None
        assert "HTTP 500" in result["loi_anh"]
    go(t)


@pytest.mark.parametrize("msg", [
    {"loai": "khong_biet", "v": 1},
    {"loai": "thao_tac", "v": 2, "id": "x"},
    {"loai": "thao_tac", "v": 1},
])
def test_unknown_or_bad_messages_are_ignored(msg):
    async def t(h):
        await h.link()
        await h.session.handle(msg)
        assert h.sent == []
    go(t)


def test_hello_before_any_screenshot_sends_no_screen_and_names_the_group():
    """AgentOffice requires rong/cao >= 1 when man_hinh is there: unknown -> null."""
    class NoScreenYet(FakePC):
        frame_sw = frame_sh = 0
    session = Session(Device(NoScreenYet()))
    session.may_id = "M1"
    hello = session.hello()
    assert_valid(VALIDATOR, hello)
    assert hello["man_hinh"] is None
    assert hello["nhom"] == session_mod.EXECUTOR_GROUP and hello["nhom"]
    h = Harness()
    assert h.session.hello()["man_hinh"] == {"rong": 1920, "cao": 1080, "ti_le": None}


def test_pause_and_resume_show_on_the_device_page_only():
    async def t(h):
        await h.link()
        await h.handle(START)
        sent = len(h.sent)
        await h.handle({"loai": "tam_dung", "v": 1, "phien_id": "P",
                        "ly_do": "Ô Mã số thuế\nđọc lại khác", "toi_da_s": 900})
        assert "Chờ người dùng" in h.pc.ui[-1]["message"]
        assert "\n" not in h.pc.ui[-1]["message"]
        await h.handle({"loai": "tiep_tuc", "v": 1, "phien_id": "P"})
        assert h.pc.ui[-1]["message"].startswith("Chạy tiếp")
        await h.handle({"loai": "tam_dung", "v": 1, "phien_id": "OTHER", "ly_do": "x"})
        assert h.pc.ui[-1]["message"].startswith("Chạy tiếp")
        assert len(h.sent) == sent                  # nothing goes back to the server
        await h.handle(op("nhap", gia_tri="x"))      # the run carries on
        await h.settle()
        assert h.of("ket_qua")[0]["trang_thai"] == "ok"
    go(t)
