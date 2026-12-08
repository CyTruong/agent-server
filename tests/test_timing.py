"""The time log: one ⏱ summary per operation, a line per slow step, nothing secret."""
import asyncio

import pytest

import llm
from executor import timing
from executor.actions import Actions
from executor.device import Device
from executor.session import Session
from fakes import FakeModels, FakePC, op

START = {"type": "session_start", "v": 2, "session_id": "P", "name": "Nhập tờ khai", "total": 3,
         "allowed_windows": ["Tờ khai nhập khẩu", "Thông báo"], "delay_ms": 0}
SECRET = "Công ty TNHH Thương mại An Phát"


@pytest.fixture
def logged(monkeypatch):
    lines = []
    monkeypatch.setattr(timing, "log", lines.append)
    monkeypatch.setattr(timing, "TIMING_SLOW_S", 2.0)
    monkeypatch.setattr(timing, "TIMING_LOG", "on")
    return lines


def test_summary_adds_kinds_and_exclusive_step_times(logged, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(timing.time, "monotonic", lambda: clock[0])

    async def t():
        tl = timing.start("type")
        with timing.step("_identify"):
            clock[0] += 1.0                       # local work in _identify
            with timing.step("_read_bar"):
                with timing.timed("model", "1 ảnh"):
                    clock[0] += 3.0               # slow -> its own line
            with timing.timed("chụp màn hình"):
                clock[0] += 0.5
        timing.finish(tl, "AgentOffice gửi thao tác này sau 7.0 s")
    asyncio.run(t())
    assert logged[0] == "⏱ chậm: model 3.00 s @_read_bar (1 ảnh)"
    summary = logged[1]
    assert summary.startswith("⏱ type 4.5 s | model 3.0 s/1, chụp màn hình 0.5 s/1, "
                              "xử lý tại chỗ + chờ 1.0 s")
    assert "bước: _read_bar 3.0 s, _identify 1.5 s" in summary
    assert summary.endswith("| AgentOffice gửi thao tác này sau 7.0 s")


def test_every_step_is_logged_with_slow_zero_and_nothing_when_off(logged, monkeypatch):
    async def t():
        tl = timing.start("click")
        with timing.timed("lệnh thiết bị", "click"):
            pass
        timing.finish(tl)
    monkeypatch.setattr(timing, "TIMING_SLOW_S", 0.0)
    asyncio.run(t())
    assert logged[0].startswith("⏱ lệnh thiết bị 0.00 s (click)") and len(logged) == 2
    logged.clear()
    monkeypatch.setattr(timing, "TIMING_LOG", "off")
    asyncio.run(t())
    assert logged == []


def test_work_in_a_child_task_counts_and_background_work_does_not(logged, monkeypatch):
    """Python 3.10 (the server): asyncio.wait_for runs the operation in a new task - it
    must still count. The background role classification detaches itself."""
    monkeypatch.setattr(timing, "TIMING_SLOW_S", 100.0)

    async def inner():
        with timing.step("_skill_type"):
            with timing.timed("model"):
                pass

    async def background():
        timing.detach()
        with timing.timed("model"):
            pass

    async def t():
        tl = timing.start("type")
        await asyncio.ensure_future(inner())
        await asyncio.get_running_loop().create_task(background())
        assert tl.kinds["model"][0] == 1 and "_skill_type" in tl.steps
        timing.finish(tl)
        with timing.timed("model"):              # after the operation: not counted
            pass
        assert tl.kinds["model"][0] == 1
    asyncio.run(t())


def test_ollama_durations_say_where_a_model_call_went(logged, monkeypatch):
    """A long 'nạp model' = Ollama reloaded the model (another num_ctx, or AgentOffice's
    model swapped in); the time log shows it, never the prompt or the answer."""
    monkeypatch.setattr(llm.config, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(timing, "TIMING_SLOW_S", 0.0)

    class Client:
        async def chat(self, **kw):
            return {"message": {"content": SECRET}, "load_duration": 3_100_000_000,
                    "prompt_eval_duration": 2_200_000_000, "eval_duration": 900_000_000,
                    "eval_count": 24, "total_duration": 6_300_000_000}
    monkeypatch.setattr(llm, "client", lambda host=None: Client())

    async def t():
        tl = timing.start("read")
        await llm.chat(model="m", messages=[{"role": "user", "content": SECRET,
                                             "images": [b"a", b"b"]}])
        timing.finish(tl)
    asyncio.run(t())
    line = logged[0]
    assert line.startswith("⏱ model ") and (
        "(2 ảnh, nạp model 3.1 s, ảnh+lời nhắc 2.2 s, sinh 0.9 s/24 token, "
        "Ollama tổng 6.3 s)") in line
    assert all(SECRET not in s for s in logged)


def test_a_failed_model_call_is_timed_too(logged, monkeypatch):
    monkeypatch.setattr(llm.config, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(timing, "TIMING_SLOW_S", 0.0)

    class Client:
        async def chat(self, **kw):
            raise ConnectionError("refused")
    monkeypatch.setattr(llm, "client", lambda host=None: Client())

    async def t():
        tl = timing.start("read")
        with pytest.raises(ConnectionError):
            await llm.chat(model="m", messages=[{"role": "user", "content": "x"}])
        timing.finish(tl)
    asyncio.run(t())
    assert "(lỗi ConnectionError)" in logged[0] and "model" in logged[1]


def test_a_real_operation_logs_its_summary(logged, monkeypatch):
    """Session + Actions on the fake PC: the summary names the operation's steps and
    the device work, and carries no value."""
    FakeModels().install(monkeypatch)
    monkeypatch.setattr(timing, "TIMING_SLOW_S", 100.0)
    pc = FakePC()
    session = Session(Device(pc))
    session.actions = Actions(session.device)
    sent = []

    async def send(msg):
        sent.append(msg)
        return True

    async def t():
        await session.linked(send, {"type": "welcome", "v": 2, "ok": True, "open_session": None})
        await session.handle(START)
        await session.handle(op("type", value=SECRET))
        for _ in range(300):
            if not session.busy:
                break
            await asyncio.sleep(0.01)
        await session.handle(op("key", id="op2", seq=2, value="enter"))
        for _ in range(300):
            if not session.busy:
                break
            await asyncio.sleep(0.01)
    asyncio.run(t())
    summaries = [s for s in logged if s.startswith("⏱ ")]
    assert len(summaries) == 2, logged
    first, second = summaries
    assert first.startswith("⏱ type ") and "chụp màn hình" in first and "lệnh thiết bị" in first
    assert "_skill_type" in first and first.endswith("thao tác đầu của phiên")
    assert second.startswith("⏱ key ") and "AgentOffice gửi thao tác này sau" in second
    assert all(SECRET not in s for s in logged)
