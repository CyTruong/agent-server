"""Typing chunks, relay frames per device, the key store, the hub and the CLI."""
import asyncio
import base64
import io
import json
import os
import ssl
import unicodedata

import pytest
from PIL import Image

import agent
from executor.hub import NOT_CHAT, NOT_PAIRED, ExecutorHub
from executor.keystore import KeyStore
from relay_client import RelayClient
from typing_input import CLIP_MAX_BYTES, split_for_type


# --- typing -------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "ngắn",
    "Công ty TNHH Thương mại Dịch vụ Xuất nhập khẩu Hoàng Long Phát - chi nhánh Hà Nội số 2",
    "x" * 300,
    "Tiếng Việt có dấu " * 12,
    "emoji 👍🏽 và 👨‍👩‍👧 " * 6,
])
def test_chunks_reproduce_the_text(text):
    """The device types each chunk key by key (sent as JSON: spaces kept). A chunk is
    cut after a word, so a Vietnamese word's tone key stays with it."""
    chunks = split_for_type(text)
    assert "".join(chunks) == unicodedata.normalize("NFC", text)
    assert all(len(c.encode("utf-8")) <= CLIP_MAX_BYTES for c in chunks)
    words = unicodedata.normalize("NFC", text).split()
    if all(len(w.encode("utf-8")) <= CLIP_MAX_BYTES for w in words):
        assert all(c[-1].isspace() for c in chunks[:-1])   # cut only between words


# --- relay: frames and sizes are kept per device ------------------------------------------

def frame(device_id, sw=1920, request_id=""):
    out = io.BytesIO()
    Image.new("RGB", (2, 2)).save(out, format="JPEG")
    return json.dumps({"type": "frame", "device_id": device_id, "sw": sw, "sh": 1080,
                       "request_id": request_id,
                       "image": base64.b64encode(out.getvalue()).decode()})


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.setattr(ssl, "create_default_context", lambda **k: None)
    return RelayClient("wss://x", "token", "ca.pem")


def test_a_frame_only_reaches_its_device(relay):
    async def go():
        a, b = relay.arm_frame("ra", device_id="pc-a"), relay.arm_frame("rb", device_id="pc-b")
        await relay._dispatch(frame("pc-b", sw=1366))
        assert b.result() and not a.done()
        assert relay.frame_size("pc-b") == (1366, 1080) and relay.frame_size("pc-a") == (0, 0)
        await relay._dispatch(frame("pc-a"))
        assert a.result()
    asyncio.run(go())


def test_stale_tagged_frame_is_ignored(relay):
    async def go():
        waiter = relay.arm_frame("new", device_id="pc-a")
        await relay._dispatch(frame("pc-a", request_id="old"))
        assert not waiter.done()
        await relay._dispatch(frame("pc-a", request_id="new"))
        assert waiter.result()
    asyncio.run(go())


def test_device_call_is_addressed(relay):
    class Socket:
        def __init__(self):
            self.sent = []

        async def send(self, data):
            self.sent.append(json.loads(data))

    async def go():
        relay._ws = Socket()
        task = asyncio.create_task(relay.call_device("click", {"x": 1, "y": 2}, "op1",
                                                     timeout=1, device_id="pc-b"))
        await asyncio.sleep(0)
        call = relay._ws.sent[0]
        assert call["device_id"] == "pc-b" and call["tool"] == "click"
        await relay._dispatch(json.dumps({"type": "device_result", "request_id": call["request_id"],
                                          "ok": True}))
        assert (await task)["ok"]
    asyncio.run(go())


# --- key store ------------------------------------------------------------------------------

ANSWER = {"machine_id": "M1", "machine_key": "ex_secret", "ws_url": "wss://office/ws"}


def test_key_store_round_trip(tmp_path):
    store = KeyStore(tmp_path / "keys.json")
    assert store.devices() == {}
    store.add("pc-a", ANSWER, "https://office/", "May-01")
    entry = store.devices()["pc-a"]
    assert entry["machine_id"] == "M1" and entry["server"] == "https://office"
    if os.name == "posix":
        assert (os.stat(store.path).st_mode & 0o777) == 0o600
    with pytest.raises(ValueError):
        store.add("pc-b", ANSWER, "https://office", "May-02")     # same machine twice
    with pytest.raises(ValueError):
        store.add("bad id!", {**ANSWER, "machine_id": "M2"}, "https://office", "x")
    assert store.remove("pc-a") and not store.remove("pc-a")


def test_cli_list_and_unpair(tmp_path, monkeypatch, capsys):
    path = tmp_path / "keys.json"
    KeyStore(path).add("pc-a", ANSWER, "https://office", "May-01")
    monkeypatch.setattr(agent, "EXECUTOR_KEYS", str(path))
    agent.main(["list"])
    out = capsys.readouterr().out
    assert "pc-a" in out and "M1" in out and "ex_secret" not in out
    agent.main(["unpair", "pc-a"])
    assert KeyStore(path).devices() == {}



def test_keystore_reads_a_file_written_before_v2(tmp_path):
    """Keys stored under the v1 names stay usable: no new pairing for protocol v2."""
    import json
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"devices": {"pc-a": {
        "may_id": "M1", "khoa_may": "ex_secret", "ws_url": "wss://office/ws",
        "server": "https://office", "ten_may": "May-01", "paired_at": 1}}}), encoding="utf-8")
    entry = KeyStore(path).devices()["pc-a"]
    assert entry["machine_id"] == "M1" and entry["machine_key"] == "ex_secret"
    assert entry["machine_name"] == "May-01" and "khoa_may" not in entry

# --- hub -------------------------------------------------------------------------------------

def test_hub_routes_stops_and_refuses_chat(relay):
    sent = []

    async def send_ui(msg):
        sent.append(msg)
    relay.send_ui = send_ui
    hub = ExecutorHub(relay, {"pc-a": {**ANSWER, "server": "https://office"}}, None)
    stops = []

    async def observer_stop(source=""):
        stops.append(source)
    hub.sessions["pc-a"].observer_stop = observer_stop

    async def go():
        await relay.on_cancel({"type": "cancel", "device_id": "pc-a", "source": "keypad"})
        await relay.on_cancel({"type": "cancel", "device_id": "pc-x"})
        await relay.on_chat({"type": "chat", "device_id": "pc-a", "task_id": "t1", "text": "hi"})
        await relay.on_chat({"type": "chat", "device_id": "pc-x", "task_id": "t2", "text": "hi"})
    asyncio.run(go())
    assert stops == ["keypad"]
    assert sent[0]["error"] == NOT_CHAT and sent[0]["device_id"] == "pc-a"
    assert sent[1]["error"] == NOT_PAIRED


def test_hub_learns_screen_sizes_before_greeting(relay):
    """The first `chao` must carry man_hinh (AgentOffice keys its goi_y by it); a
    device that is offline is skipped without holding up the others."""
    relay._ws = object()                                  # "connected"

    async def call_device(tool, args, task_id, timeout=10.0, request_id="", device_id=""):
        assert tool == "screenshot"                       # nothing that touches the PC
        if device_id == "pc-b":
            raise asyncio.TimeoutError()
        await relay._dispatch(frame(device_id, sw=1366, request_id=request_id))
        return {"ok": True, "result": {"detail": "aishot"}}
    relay.call_device = call_device
    entry = {**ANSWER, "server": "https://office"}
    hub = ExecutorHub(relay, {"pc-a": entry, "pc-b": {**entry, "machine_id": "m2"}}, None)
    asyncio.run(hub.learn_screens())
    assert hub.sessions["pc-a"].hello()["screen"] == {"width": 1366, "height": 1080}
    assert not hub.sessions["pc-b"].screen_known
