"""The machine's WebSocket against a fake AgentOffice (a real local server): the
example run of §9, close codes, reconnecting, and HTTP pairing/upload."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from websockets.asyncio.server import serve

import executor.office_client as oc
from executor import office_http
from executor.device import Device
from executor.office_client import OfficeClient
from executor.session import Session
from fakes import FakeModels, FakePC, assert_valid, schema_validator

VALIDATOR = schema_validator()
KEY = "ex_secret_machine_key_0123456789"


def entry(port):
    return {"machine_id": "M1", "machine_key": KEY, "ws_url": f"ws://127.0.0.1:{port}/api/v1/executors/ws",
            "server": f"http://127.0.0.1:{port}"}


class Office:
    """Records what the machine sends; `script(ws)` drives one connection."""

    def __init__(self, script):
        self.script = script
        self.connections = 0
        self.received = []
        self.auth = []

    async def handler(self, ws):
        self.connections += 1
        self.auth.append(ws.request.headers.get("Authorization"))
        await self.script(self, ws)

    async def recv(self, ws, loai=None):
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
            assert_valid(VALIDATOR, msg)
            self.received.append(msg)
            if loai is None or msg["type"] == loai:
                return msg

    async def send(self, ws, msg):
        assert_valid(VALIDATOR, msg)
        await ws.send(json.dumps(msg, ensure_ascii=False))


async def run_client(office, session, timeout=20):
    async with serve(office.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = OfficeClient(entry(port), session)
        await asyncio.wait_for(client.run(), timeout)
        return client


@pytest.fixture(autouse=True)
def fast_reconnect(monkeypatch):
    monkeypatch.setattr(oc, "BACKOFF_START", 0.01)


def test_example_run_from_the_protocol(monkeypatch):
    """§9: two fields, the Ghi button (a dialog appears), OK on the dialog."""
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    uploads = []

    async def upload(phien_id, op_id, vai, data):
        uploads.append((op_id, vai))
        return f"{op_id}-{vai}"
    session = Session(Device(pc), uploader=upload)

    steps = [
        ("type", {"description": "ô Tên người nhập khẩu", "label": "Tên người nhập khẩu"},
         "Công ty TNHH An Phát"),
        ("type", {"description": "ô Mã số thuế", "label": "Mã số thuế"}, "0312345678"),
        ("click", {"description": "nút Ghi", "label": "Ghi"}, None),
        ("click", {"description": "nút OK trong hộp thoại Thông báo", "label": "OK"}, None),
    ]
    labels = {"Tên người nhập khẩu": "Công ty TNHH An Phát", "Mã số thuế": "0312345678"}

    async def script(office, ws):
        chao = await office.recv(ws)
        assert chao["type"] == "hello" and chao["machine_id"] == "M1" and chao["last"] is None
        await office.send(ws, {"type": "welcome", "v": 2, "ok": True, "ping_s": 15,
                               "open_session": None})
        await office.send(ws, {"type": "session_start", "v": 2, "session_id": "P", "name": "INV-XM-01",
                               "total": 4, "allowed_windows": ["Tờ khai nhập khẩu", "Thông báo"],
                               "delay_ms": 0})
        assert (await office.recv(ws, "ready"))["ok"] is True
        results = []
        for stt, (skill, dich, value) in enumerate(steps, 1):
            models.label = dich["label"]
            models.field = labels.get(dich["label"], "")
            if stt == 3:      # pressing Ghi opens the dialog: a small window in front
                def dialog_opens(tool, args):
                    pc.dialog = True
                    models.title, models.win_box = "Thông báo", [250, 250, 750, 750]
                pc.on_input = dialog_opens
                models.dialog_body = '{"noi_dung": "Ghi thành công", "nut": ["OK"]}'
            if stt == 4:      # OK closes it: the main window is back in front
                def dialog_closes(tool, args):
                    pc.dialog = False
                    models.title, models.win_box = "Tờ khai nhập khẩu", [0, 0, 1000, 1000]
                pc.on_input = dialog_closes
            msg = {"type": "operation", "v": 2, "id": f"op{stt}", "session_id": "P", "seq": stt,
                   "total": 4, "skill": skill, "target": dich, "timeout_s": 60,
                   "capture": "before_after"}
            if value is not None:
                msg["value"] = value
            await office.send(ws, msg)
            assert (await office.recv(ws, "started"))["id"] == f"op{stt}"
            result = await office.recv(ws, "result")
            results.append(result)
            await office.send(ws, {"type": "ack", "v": 2, "id": result["id"]})
        await office.send(ws, {"type": "session_end", "v": 2, "session_id": "P", "result": "done"})
        office.results = results
        await asyncio.sleep(0.2)
        await ws.close(4001, "test over")

    office = Office(script)
    client = asyncio.run(run_client(office, session))
    assert client.stopped and office.auth == [f"Bearer {KEY}"]
    r1, r2, r3, r4 = office.results
    assert r1["status"] == "ok" and r1["read_back"] == "Công ty TNHH An Phát"
    assert r2["read_back"] == "0312345678"
    assert r3["acted"] is True
    assert r3["dialogs"] == [{"title": "Thông báo", "text": "Ghi thành công", "buttons": ["OK"]}]
    assert r4["dialogs"] == []
    assert pc.typed() == "Công ty TNHH An Phát0312345678"
    assert [t for t, _ in pc.inputs()].count("click") == 4
    assert ("op1", "before") in uploads and ("op4", "after") in uploads
    assert ("clip_clear", {}) in pc.calls


def test_revoked_key_stops_for_good():
    session = Session(Device(FakePC()))

    async def script(office, ws):
        await office.recv(ws, "hello")
        await ws.close(4003, "revoked")

    office = Office(script)
    client = asyncio.run(run_client(office, session))
    assert office.connections == 1 and "ghép lại" in client.stopped


def test_dropped_link_reconnects_and_says_hello_again():
    session = Session(Device(FakePC()))

    async def script(office, ws):
        await office.recv(ws, "hello")
        if office.connections < 3:
            await ws.close(1011, "restart")
        else:
            await ws.close(4001, "replaced")

    office = Office(script)
    client = asyncio.run(run_client(office, session))
    assert office.connections == 3
    assert [m["type"] for m in office.received] == ["hello", "hello", "hello"]
    assert "thay thế" in client.stopped


def test_repeated_bad_format_closes_stop(monkeypatch):
    session = Session(Device(FakePC()))

    async def script(office, ws):
        await office.recv(ws, "hello")
        await ws.close(4400, "bad")

    office = Office(script)
    client = asyncio.run(run_client(office, session))
    assert office.connections == oc.BAD_FORMAT_LIMIT and "4400" in client.stopped


def test_silence_counts_as_a_lost_link(monkeypatch):
    session = Session(Device(FakePC()))

    async def script(office, ws):
        await office.recv(ws, "hello")
        if office.connections == 1:
            await office.send(ws, {"type": "welcome", "v": 2, "ok": True, "ping_s": 1,
                                   "open_session": None})
            await asyncio.sleep(5)            # no heartbeat for 3 x nhip_s
        else:
            await ws.close(4001, "done")

    office = Office(script)
    asyncio.run(run_client(office, session))
    assert office.connections == 2


def test_heartbeat_is_answered():
    session = Session(Device(FakePC()))

    async def script(office, ws):
        await office.recv(ws, "hello")
        await office.send(ws, {"type": "welcome", "v": 2, "ok": True, "ping_s": 15,
                               "open_session": None})
        await office.send(ws, {"type": "ping", "v": 2, "t": "2026-11-29T09:00:00+07:00"})
        reply = await office.recv(ws, "ping")
        assert reply["t"] == "2026-11-29T09:00:00+07:00" and reply["busy"] is False
        await ws.close(4001, "done")

    office = Office(script)
    asyncio.run(run_client(office, session))
    assert any(m["type"] == "ping" for m in office.received)


# --- HTTP: pairing and upload ------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Handler.seen.append((self.path, dict(self.headers), body))
        if self.path.startswith("/api/v1/executors/pair"):
            answer = {"machine_id": "M9", "machine_key": KEY, "ws_url": "wss://office/api/v1/executors/ws"}
        else:
            answer = {"screenshot_id": "A1"}
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def http_server():
    _Handler.seen = []
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_pair_and_upload(http_server):
    answer = office_http.pair(http_server, "K7Q2-M9XA", "May-01")
    assert answer["machine_id"] == "M9"
    path, headers, body = _Handler.seen[0]
    sent = json.loads(body)
    assert set(sent) == {"pair_code", "machine_name", "version"}
    assert sent["pair_code"] == "K7Q2-M9XA" and sent["machine_name"] == "May-01" and sent["version"]

    from fakes import jpeg
    shot = office_http.upload_image_sync({"machine_key": KEY, "server": http_server, "ws_url": ""},
                                         None, "P", "op1", "after", jpeg())
    assert shot == "A1"
    path, headers, body = _Handler.seen[1]
    assert path == "/api/v1/executors/screenshots?session_id=P&operation_id=op1&role=after"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert b'name="file"' in body and b"image/jpeg" in body


def test_api_base_from_the_ws_url():
    assert office_http.api_base({"ws_url": "wss://office.example:8443/api/v1/executors/ws"}) == \
        "https://office.example:8443"


def test_no_hello_until_the_screen_size_is_known(monkeypatch):
    """v2: `hello.screen` is required. While no screenshot came back the machine does
    not connect; once one does, its first hello carries the screen."""
    monkeypatch.setattr(oc, "SCREEN_RETRY_S", 0.05)

    class NoScreenYet(FakePC):
        frame_sw = frame_sh = 0
    pc = NoScreenYet()
    session = Session(Device(pc))
    tries = []

    async def screenshot():                 # the PC answers from the third try on
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError("PC offline")
        pc.frame_sw, pc.frame_sh = 1600, 900
        return b""
    session.device.screenshot = screenshot

    async def script(office, ws):
        hello = await office.recv(ws, "hello")
        assert hello["screen"] == {"width": 1600, "height": 900}
        await ws.close(4001)

    office = Office(script)
    client = asyncio.run(run_client(office, session))
    assert len(tries) == 3 and office.connections == 1 and client.stopped
