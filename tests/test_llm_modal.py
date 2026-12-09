"""LLM_PROVIDER=modal: the model on a Modal endpoint (OpenAI-compatible API) instead of
Ollama. A fake HTTP server (httpx.MockTransport) stands for Modal."""
import asyncio
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

import config
import llm
import llm_modal

URL = "https://ws--momo-llm-serve.modal.run"
MODEL = "Qwen/Qwen3-VL-8B-Instruct"
JPEG = b"\xff\xd8\xff\xe0" + b"jpegdata"
PNG = b"\x89PNG\r\n\x1a\n" + b"pngdata"
SECRET_PROMPT = "Giá trị trong ô: 三菱／1"


@pytest.fixture
def modal(monkeypatch):
    """Provider = modal, a fake server; returns (requests seen, set_handler)."""
    for name, value in {"LLM_PROVIDER": "modal", "MODAL_URL": URL, "MODAL_MODEL": MODEL,
                        "MODAL_TOKEN_ID": "wk-id", "MODAL_TOKEN_SECRET": "ws-secret",
                        "MODAL_AUTH": "headers", "MODAL_API_KEY": "", "MODAL_TIMEOUT": 5.0,
                        "MODAL_MAX_TOKENS": 0}.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(llm_modal, "RETRY_WAITS", (0.0,))
    monkeypatch.setattr(llm_modal, "_clients", {})
    seen: list[httpx.Request] = []
    state = {"handler": None}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return state["handler"](request)
    monkeypatch.setattr(llm_modal, "TRANSPORT", httpx.MockTransport(handle))
    return seen, lambda h: state.__setitem__("handler", h)


def answer(text="Mã số thuế", status=200):
    return httpx.Response(status, json={
        "model": MODEL, "choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": text}}]})


def ask(**kw):
    kw.setdefault("model", MODEL)
    kw.setdefault("think", False)
    kw.setdefault("options", {"num_ctx": 8192, "temperature": 0})
    kw.setdefault("messages", [{"role": "user", "content": "đọc", "images": [JPEG]}])
    return asyncio.run(llm.chat(**kw))


# --- the request ---------------------------------------------------------------------

def test_ollama_message_becomes_openai_with_pictures_first():
    body = llm_modal.payload(MODEL, [{"role": "user", "content": "đọc",
                                      "images": [JPEG, base64.b64encode(PNG).decode()]}],
                             think=False, options={"num_ctx": 8192, "temperature": 0,
                                                   "num_predict": 64})
    parts = body["messages"][0]["content"]
    assert [p["type"] for p in parts] == ["image_url", "image_url", "text"]
    assert parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert base64.b64decode(parts[0]["image_url"]["url"].split(",", 1)[1]) == JPEG
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert parts[2]["text"] == "đọc"
    assert body["temperature"] == 0 and body["max_tokens"] == 64
    assert "num_ctx" not in json.dumps(body) and body["stream"] is False
    assert body["chat_template_kwargs"] == {"enable_thinking": False, "thinking": False}


def test_text_only_message_stays_a_string(monkeypatch):
    monkeypatch.setattr(config, "MODAL_MAX_TOKENS", 300)
    body = llm_modal.payload(MODEL, [{"role": "user", "content": "chào"}])
    assert body["messages"] == [{"role": "user", "content": "chào"}]
    assert body["max_tokens"] == 300


@pytest.mark.parametrize("think", [True, "high", None, False])
def test_thinking_is_never_turned_on(modal, think):
    """Whatever the caller asks (roles.py passes the skill's `think`), every call sent
    to Modal asks the template to skip thinking."""
    seen, handler = modal
    handler(lambda r: answer())
    ask(think=think)
    assert json.loads(seen[0].content)["chat_template_kwargs"] == {
        "enable_thinking": False, "thinking": False}


@pytest.mark.parametrize("message", [
    {"role": "assistant", "content": "<think>\nnhãn bên trái là...\n</think>\n\nMã số thuế"},
    {"role": "assistant", "content": "Mã số thuế", "reasoning_content": "nhãn bên trái là..."},
])
def test_thinking_left_by_the_server_is_dropped_and_reported(modal, monkeypatch, message):
    seen, handler = modal
    logged = []
    monkeypatch.setattr(llm_modal, "_warned_thinking", False)
    monkeypatch.setattr("agent_log.log", logged.append)
    handler(lambda r: httpx.Response(200, json={"choices": [{"message": message}]}))
    assert ask()["message"]["content"] == "Mã số thuế"
    assert len(logged) == 1 and "nhãn bên trái" not in logged[0]


@pytest.mark.parametrize("auth,api_key,want", [
    ("headers", "", {"modal-key": "wk-id", "modal-secret": "ws-secret"}),
    ("bearer", "", {"authorization": "Bearer wk-id.ws-secret"}),
    ("bearer", "sk-vllm", {"authorization": "Bearer sk-vllm", "modal-key": "wk-id",
                           "modal-secret": "ws-secret"}),
])
def test_auth_headers(modal, monkeypatch, auth, api_key, want):
    seen, handler = modal
    monkeypatch.setattr(config, "MODAL_AUTH", auth)
    monkeypatch.setattr(config, "MODAL_API_KEY", api_key)
    handler(lambda r: answer())
    ask()
    got = {k: v for k, v in seen[0].headers.items()
           if k in ("authorization", "modal-key", "modal-secret")}
    assert got == want


# --- the call --------------------------------------------------------------------------

def test_chat_goes_to_modal_whatever_the_host_and_answers_like_ollama(modal):
    seen, handler = modal
    handler(lambda r: answer("Tờ khai"))
    resp = ask(host="http://10.0.0.5:11434")
    assert resp["message"]["content"] == "Tờ khai"
    assert str(seen[0].url) == URL + "/v1/chat/completions"
    assert json.loads(seen[0].content)["model"] == MODEL


def test_cold_endpoint_503_is_retried_until_it_answers(modal):
    seen, handler = modal
    replies = iter([httpx.Response(503, text="no containers"), httpx.Response(429), answer("OK")])
    handler(lambda r: next(replies))
    assert ask()["message"]["content"] == "OK"
    assert len(seen) == 3


def test_long_call_303_is_followed_with_get(modal):
    seen, handler = modal

    def h(r: httpx.Request):
        if r.method == "POST":
            return httpx.Response(303, headers={"location": URL + "/v1/chat/completions?__modal_function_call_id=fc-1"})
        return answer("xong")
    handler(h)
    assert ask()["message"]["content"] == "xong"
    assert [r.method for r in seen] == ["POST", "GET"]
    assert seen[1].headers["modal-key"] == "wk-id"   # same host: auth kept


def test_refusal_raises_without_the_prompt(modal):
    seen, handler = modal
    handler(lambda r: httpx.Response(401, text="modal-http: invalid credentials"))
    with pytest.raises(llm_modal.ModalError) as e:
        ask(messages=[{"role": "user", "content": SECRET_PROMPT, "images": [JPEG]}])
    assert e.value.status == 401 and "invalid credentials" in str(e.value)
    assert "三菱" not in str(e.value) and "ws-secret" not in str(e.value)


def test_endpoint_never_ready_ends_at_the_timeout(modal, monkeypatch):
    seen, handler = modal
    monkeypatch.setattr(config, "MODAL_TIMEOUT", 0.2)
    monkeypatch.setattr(llm_modal, "RETRY_WAITS", (0.05,))
    handler(lambda r: httpx.Response(503))
    with pytest.raises(asyncio.TimeoutError):
        ask(timeout=0.1)


def test_unreachable_endpoint_gives_up_after_a_few_tries(modal):
    seen, handler = modal

    def h(r):
        raise httpx.ConnectError("dns", request=r)
    handler(h)
    with pytest.raises(llm_modal.ModalError, match="không kết nối được"):
        ask()
    assert len(seen) == llm_modal.NET_TRIES


def test_reading_through_grounding_uses_modal(modal):
    import grounding
    seen, handler = modal
    handler(lambda r: answer("Mã số thuế"))

    class Probe(grounding.GroundingMixin):
        device_id, task_id = "pc", "t"
    assert asyncio.run(Probe().ask([JPEG], "đọc nhãn")) == "Mã số thuế"
    assert len(seen) == 1


# --- start-up check ---------------------------------------------------------------------

@pytest.mark.parametrize("reply,problem", [
    (httpx.Response(200, json={"data": [{"id": MODEL}]}), None),
    (httpx.Response(200, json={"data": [{"id": "llm"}]}), "không phục vụ model"),
    (httpx.Response(401), "từ chối (401)"),
    (httpx.Response(503), "đang khởi động"),
])
def test_check(modal, reply, problem):
    seen, handler = modal
    handler(lambda r: reply)
    got = asyncio.run(llm.check("ignored", MODEL))
    assert (got is None) if problem is None else (problem in got)
    assert str(seen[0].url) == URL + "/v1/models"


# --- configuration ------------------------------------------------------------------------

def _config_in_child(env: dict) -> subprocess.CompletedProcess:
    here = Path(__file__).resolve().parent.parent
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith(("MODAL_", "LLM_", "OLLAMA_", "GROUND_"))}
    clean.update({"MODAL_URL": "", "MODAL_MODEL": "", "MODAL_TOKEN_ID": "",
                  "MODAL_TOKEN_SECRET": "", "GROUND_HOST": "", "GROUND_MODEL": "",
                  "MODAL_AUTH": "headers", "LLM_PROVIDER": "ollama",
                  # The Vietnamese error text must reach us as UTF-8 (Windows: cp1252).
                  "PYTHONIOENCODING": "utf-8"})
    clean.update(env)
    code = ("import config as c; print(c.LLM_PROVIDER, c.MODEL, c.GROUND_MODEL, "
            "c.GROUND_SHARED, c.LLM_PLACE)")
    return subprocess.run([sys.executable, "-c", code], cwd=here, env=clean,
                          capture_output=True, text=True, encoding="utf-8")


def test_config_modal_uses_one_model_for_everything():
    r = _config_in_child({"LLM_PROVIDER": "modal", "MODAL_URL": URL + "/", "MODAL_MODEL": MODEL,
                          "GROUND_HOST": "10.0.0.5", "GROUND_MODEL": "ui-tars"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["modal", MODEL, MODEL, "True", "Modal", URL]


@pytest.mark.parametrize("env,error", [
    ({"LLM_PROVIDER": "modal", "MODAL_MODEL": MODEL}, "MODAL_URL"),
    ({"LLM_PROVIDER": "modal", "MODAL_URL": URL}, "MODAL_MODEL"),
    ({"LLM_PROVIDER": "modal", "MODAL_URL": URL, "MODAL_MODEL": MODEL,
      "MODAL_TOKEN_ID": "wk-id"}, "MODAL_TOKEN_SECRET"),
    ({"LLM_PROVIDER": "openai"}, "LLM_PROVIDER"),
])
def test_config_refuses_an_incomplete_modal_setup(env, error):
    r = _config_in_child(env)
    assert r.returncode != 0 and error in r.stderr


def test_default_stays_ollama():
    r = _config_in_child({})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[0] == "ollama"


# --- the start-up test (agent.py run with LLM_PROVIDER=modal) ----------------------------

def _sample_server(title="To khai nhap khau", point=True):
    """A Modal model that reads the sample screen's title and points at its "Ghi" button."""
    import agent
    _, (x0, y0, x1, y1) = agent.sample_screen()
    cx, cy = (x0 + x1) / 2 * 1000 / 1280, (y0 + y1) / 2 * 1000 / 720

    def h(r: httpx.Request):
        body = json.loads(r.content)
        text = body["messages"][0]["content"][-1]["text"]
        if "title bar" in text:
            return answer(title)
        return answer('{"point_2d": [%d, %d]}' % (cx, cy) if point else "không thấy")
    return h


def test_startup_test_reads_and_points_through_modal(modal, capsys):
    import agent
    seen, handler = modal
    handler(_sample_server())
    assert asyncio.run(agent.modal_startup_test()) is True
    out = capsys.readouterr().out
    assert "[modal] đọc chữ thử: OK" in out and "[modal] định vị thử: OK" in out
    assert "Modal sẵn sàng" in out
    assert len(seen) == 2 and all(str(r.url).endswith("/v1/chat/completions") for r in seen)


@pytest.mark.parametrize("handler_of,expect", [
    (lambda: _sample_server(title="Hello"), "đọc chữ thử: SAI"),
    (lambda: _sample_server(point=False), "định vị thử: SAI"),
    (lambda: (lambda r: httpx.Response(401, text="invalid credentials")), "không trả lời"),
])
def test_startup_test_failure_is_a_warning_not_a_stop(modal, capsys, handler_of, expect):
    import agent
    seen, handler = modal
    handler(handler_of())
    assert asyncio.run(agent.modal_startup_test()) is False
    out = capsys.readouterr().out
    assert expect in out and "CẢNH BÁO: gọi thử Modal KHÔNG đạt" in out


@pytest.mark.parametrize("provider,startup_test,runs", [
    ("modal", True, True), ("modal", False, False), ("ollama", True, False)])
def test_run_starts_the_test_in_the_background_only_with_modal(monkeypatch, provider,
                                                               startup_test, runs):
    """The machines connect at once (hub.run is not held up); the test runs beside it."""
    import agent
    import executor.hub
    import relay_client
    events = []

    async def fake_test():
        events.append("test")
        return True

    async def no_check():
        return True, True

    class Hub:
        def __init__(self, *a, **k):
            pass

        async def run(self):
            events.append("hub")
            await asyncio.sleep(0.05)

    class Store:
        def devices(self):
            return {"test1": {"machine_id": "m", "ws_url": "ws://x"}}

    monkeypatch.setattr(agent, "LLM_PROVIDER", provider)
    monkeypatch.setattr(agent, "MODAL_STARTUP_TEST", startup_test)
    monkeypatch.setattr(agent, "RELAY_URL", "wss://relay")
    monkeypatch.setattr(agent, "AGENT_TOKEN", "t")
    monkeypatch.setattr(agent, "modal_startup_test", fake_test)
    monkeypatch.setattr(agent, "check_models", no_check)
    monkeypatch.setattr(executor.hub, "ExecutorHub", Hub)
    monkeypatch.setattr(relay_client, "RelayClient", lambda *a: None)
    agent.cmd_run(Store())
    assert events == (["hub", "test"] if runs else ["hub"])
