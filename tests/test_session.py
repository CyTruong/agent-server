"""Session rules: runs, retries, stops, and every message checked against the schema."""
import asyncio

import pytest

import executor.session as session_mod
from executor.actions import Outcome
from executor.device import Device
from executor.session import Session
from fakes import FakePC, assert_valid, op, schema_validator, jpeg

VALIDATOR = schema_validator()
START = {"type": "session_start", "v": 2, "session_id": "P", "name": "Nhập tờ khai", "total": 3,
         "allowed_windows": ["Tờ khai nhập khẩu", "Thông báo"], "delay_ms": 0}


class StubActions:
    """Actions whose outcome and duration the test chooses."""

    def __init__(self, device):
        self.d = device
        self.runs = []
        self.delay = 0
        self.touch = True
        self.outcome = lambda op: Outcome(read_back="ok", confidence=0.9,
                                          frame_before=jpeg(), frame_after=jpeg())

    async def run(self, op, allowed, processes=None):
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

        async def upload(session_id, op_id, role, data):
            self.uploads.append((op_id, role))
            return f"img-{op_id}-{role}"
        self.session = Session(self.device, uploader=upload)
        self.actions = self.session.actions = StubActions(self.device)
        self.session.machine_id = "M1"
        self.sent = []

    async def send(self, msg):
        assert_valid(VALIDATOR, msg)
        self.sent.append(msg)
        return True

    async def link(self, open_session=None):
        await self.session.linked(self.send, {"type": "welcome", "v": 2, "ok": True,
                                              "open_session": open_session})

    async def handle(self, msg):
        assert_valid(VALIDATOR, msg)          # what the server sends must be valid too
        await self.session.handle(msg)

    async def settle(self):
        for _ in range(50):
            if not self.session.busy:
                return
            await asyncio.sleep(0.01)

    def of(self, kind):
        return [m for m in self.sent if m["type"] == kind]


def go(coro_fn):
    asyncio.run(coro_fn(Harness()))


def test_hello_is_valid_and_reports_the_last_action():
    async def t(h):
        assert_valid(VALIDATOR, h.session.hello())
        assert h.session.hello()["last"] is None
        await h.link()
        await h.handle(START)
        await h.handle(op("type", value="x"))
        await h.settle()
        last = h.session.hello()["last"]
        assert last == {"session_id": "P", "operation_id": "op1", "state": "done"}
    go(t)


def test_a_run_and_its_action():
    async def t(h):
        await h.link()
        await h.handle(START)
        assert h.of("ready") == [{"type": "ready", "v": 2, "session_id": "P", "ok": True}]
        await h.handle(op("type", value="x"))
        await h.settle()
        assert [m["type"] for m in h.sent] == ["ready", "started", "result"]
        result = h.of("result")[0]
        assert result["status"] == "ok" and result["acted"] is True
        assert result["shot_before"] == "img-op1-before" and result["shot_after"] == "img-op1-after"
        assert any(m["type"] == "progress" for m in h.pc.ui)
    go(t)


def test_an_action_outside_a_run_is_refused_without_touching():
    async def t(h):
        await h.link()
        await h.handle(op("click", target={"description": "nút Ghi"}))
        result = h.of("result")[0]
        assert result["status"] == "failed" and result["error"]["code"] == "outside_session"
        assert h.actions.runs == []
    go(t)


def test_a_second_run_is_refused_while_one_is_open():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle({**START, "session_id": "Q"})
        assert h.of("ready")[1]["ok"] is False
        assert h.of("ready")[1]["reason"] == "Another session is running"
    go(t)


def test_a_repeated_action_id_is_answered_not_redone():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle(op("click", target={"description": "nút Ghi"}))
        await h.settle()
        await h.handle(op("click", target={"description": "nút Ghi"}))
        assert h.actions.runs == ["op1"]
        assert len(h.of("result")) == 2 and h.of("result")[0] == h.of("result")[1]
    go(t)


def test_a_second_action_while_busy_is_refused():
    async def t(h):
        h.actions.delay = 0.2
        await h.link()
        await h.handle(START)
        await h.handle(op("type", value="x"))
        await h.handle(op("type", id="op2", value="y"))
        assert h.of("result")[0]["error"]["code"] == "busy"
        await h.settle()
    go(t)


def test_result_is_resent_until_acknowledged(monkeypatch):
    monkeypatch.setattr(session_mod, "RESEND_AFTER_S", 0)

    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle(op("type", value="x"))
        await h.settle()
        await h.session.resend_due()
        assert len(h.of("result")) == 2
        await h.handle({"type": "ack", "v": 2, "id": "op1"})
        await h.session.resend_due()
        assert len(h.of("result")) == 2
    go(t)


def test_results_owed_are_delivered_after_reconnecting():
    async def t(h):
        await h.link()
        await h.handle(START)
        h.session.unlinked()                     # the link drops mid-action
        await h.handle(op("type", value="x"))
        await h.settle()
        assert h.of("result") == []
        await h.link(open_session={"session_id": "P"})
        assert h.of("result")[0]["id"] == "op1"
    go(t)


def test_server_without_the_run_ends_it_here():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.link(open_session=None)
        assert h.session.run is None
        assert ("clip_clear", {}) in h.pc.calls
    go(t)


def test_cancel_stops_the_action_and_the_run():
    async def t(h):
        h.actions.delay = 5
        await h.link()
        await h.handle(START)
        await h.handle(op("click", target={"description": "nút Ghi"}))
        await asyncio.sleep(0.05)
        await h.handle({"type": "cancel", "v": 2, "session_id": "P",
                        "reason": "Stopped by the user on the web"})
        result, stop = h.of("result")[0], h.of("stopped")[0]
        assert result["status"] == "stopped" and result["acted"] is True
        assert result["shot_before"] is None             # no upload once stopped
        assert stop == {"type": "stopped", "v": 2, "session_id": "P", "operation_id": "op1",
                        "reason": "requested"}
        assert h.sent.index(result) < h.sent.index(stop)
        assert any(m["type"] == "cancel" for m in h.pc.ui)       # device queue flushed
        assert h.pc.ui[-1]["result"] == "Stopped by the user on the web"   # shown as received
        await h.handle(op("click", id="op2", target={"description": "nút Ghi"}))
        assert h.of("result")[1]["error"]["code"] == "session_stopped"
        await h.handle(START)
        assert h.of("ready")[1]["ok"] is False
        await h.handle({**START, "session_id": "Q"})          # a NEW run may start
        assert h.of("ready")[2]["ok"] is True
    go(t)


def test_observer_stop_at_the_machine():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.session.observer_stop("keypad")
        assert h.of("stopped")[0]["reason"] == "observer"
        assert h.of("stopped")[0]["operation_id"] is None
    go(t)


def test_observer_stop_while_offline_is_delivered_later():
    async def t(h):
        await h.link()
        await h.handle(START)
        h.session.unlinked()
        await h.session.observer_stop("keypad")
        assert h.of("stopped") == []
        await h.link(open_session={"session_id": "P"})
        assert h.of("stopped")[0]["reason"] == "observer"
    go(t)


def test_end_of_run_clears_the_clipboard_and_the_results():
    async def t(h):
        await h.link()
        await h.handle(START)
        await h.handle(op("type", value="x"))
        await h.settle()
        await h.handle({"type": "session_end", "v": 2, "session_id": "P", "result": "done"})
        assert ("clip_clear", {}) in h.pc.calls
        assert h.session.run is None and h.session.results == {}
        assert h.session.hello()["last"] is None
        assert h.pc.ui[-1]["type"] == "done"
    go(t)


def test_heartbeat_answer_says_whether_busy():
    async def t(h):
        await h.link()
        await h.handle({"type": "ping", "v": 2, "t": "2026-11-29T09:00:00+07:00"})
        await h.session.handle({"type": "ping", "v": 2})          # no t: answered with ""
        assert h.of("ping")[-1]["t"] == ""
        h.sent.pop()
        assert h.of("ping")[-1] == {"type": "ping", "v": 2, "t": "2026-11-29T09:00:00+07:00",
                                    "busy": False}
    go(t)


def test_failed_upload_still_sends_the_result():
    async def t(h):
        async def broken(*a):
            raise RuntimeError("HTTP 500")
        h.session.uploader = broken
        await h.link()
        await h.handle(START)
        await h.handle(op("type", value="x"))
        await h.settle()
        result = h.of("result")[0]
        assert result["status"] == "ok" and result["shot_after"] is None
        assert "HTTP 500" in result["shot_error"]
    go(t)


@pytest.mark.parametrize("msg", [
    {"type": "khong_biet", "v": 2},
    {"type": "operation", "v": 3, "id": "x", "session_id": "P", "skill": "type"},
    {"type": "operation", "v": 2},
    {"loai": "thao_tac", "v": 1, "id": "x", "phien_id": "P", "ky_nang": "nhap"},   # v1
    {"type": "operation", "v": 1, "id": "x", "session_id": "P", "skill": "type"},
])
def test_unknown_or_bad_messages_are_ignored(msg):
    async def t(h):
        await h.link()
        await h.session.handle(msg)
        assert h.sent == [] and h.actions.runs == []
    go(t)


def test_protocol_error_version_is_noted():
    async def t(h):
        await h.link()
        await h.handle({"type": "protocol_error", "v": 2, "code": "version",
                        "message": "Unsupported protocol version", "message_type": "hello"})
        assert h.session.version_refused and h.sent == []
    go(t)


def test_hello_carries_the_screen_and_names_the_group():
    """v2: `screen` is required (width/height >= 1, scale a number or absent)."""
    h = Harness()
    hello = h.session.hello()
    assert_valid(VALIDATOR, hello)
    assert hello["screen"] == {"width": 1920, "height": 1080}
    assert hello["group"] == session_mod.EXECUTOR_GROUP and hello["group"]

    class NoScreenYet(FakePC):
        frame_sw = frame_sh = 0
    session = Session(Device(NoScreenYet()))
    assert not session.screen_known          # the client does not say hello yet


def test_pause_and_resume_show_on_the_device_page_only():
    async def t(h):
        await h.link()
        await h.handle(START)
        sent = len(h.sent)
        await h.handle({"type": "pause", "v": 2, "session_id": "P",
                        "reason": "Waiting for the user's answer on the web\n(step 2)",
                        "max_wait_s": 900})
        assert h.pc.ui[-1]["message"] == "Waiting for the user's answer on the web (step 2)"
        await h.handle({"type": "resume", "v": 2, "session_id": "P"})
        assert h.pc.ui[-1]["message"].startswith("Chạy tiếp")
        await h.handle({"type": "pause", "v": 2, "session_id": "OTHER", "reason": "x"})
        assert h.pc.ui[-1]["message"].startswith("Chạy tiếp")
        assert len(h.sent) == sent                  # nothing goes back to the server
        await h.handle(op("type", value="x"))      # the run carries on
        await h.settle()
        assert h.of("result")[0]["status"] == "ok"
    go(t)


def test_null_target_fields_of_the_official_schema_are_accepted():
    """The v2 schema allows target / label / window / hint / value to be null."""
    from executor.protocol import parse_operation
    msg = op("click", target={"description": "button Ghi", "label": None, "window": None,
                              "hint": None})
    assert_valid(VALIDATOR, msg)
    o = parse_operation(msg)
    assert o.label == "" and o.window == "" and o.hint() is None and o.description == "button Ghi"
    o = parse_operation(op("screenshot", target=None, value=None))
    assert o.target == {} and o.description == "" and o.value is None
