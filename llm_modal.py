"""Model calls to Modal (modal.com): an OpenAI-compatible chat API (vLLM, SGLang...)
behind a Modal web endpoint. Takes the same arguments as ollama's chat and answers
in the same shape ({"message": {"content": ...}}), so callers do not change.

Modal specifics handled here:
- proxy auth: Modal-Key / Modal-Secret headers, or Authorization: Bearer <id>.<secret>;
- a request running past 150 s is answered with 303 + Location (the result URL):
  followed with GET (httpx follow_redirects);
- no warm container: 503 (or 502/504 while it boots), and 429 when rate limited:
  retried with back-off until the caller's timeout (llm.chat bounds the whole call).

The answer and the prompt are screen content: neither is ever logged, and no error
message carries them (only the HTTP status and the server's short reason)."""
import asyncio
import base64
import re

import httpx

import config

# Thinking is never on: every call asks the chat template to skip it, whatever the caller
# says (Qwen3: enable_thinking; DeepSeek-style templates: thinking). Unknown template
# variables are ignored by the templates, so both are always sent.
NO_THINK = {"enable_thinking": False, "thinking": False}
THINK_BLOCK = re.compile(r"^\s*<think>.*?</think>\s*", re.S)

RETRY_STATUS = {429, 502, 503, 504}
RETRY_WAITS = (1.0, 2.0, 4.0, 8.0, 15.0)   # s between tries; the last repeats
NET_TRIES = 3                              # connection errors in a row before giving up
CONNECT_TIMEOUT = 20.0
CHECK_TIMEOUT = 20.0

_clients: dict[int, httpx.AsyncClient] = {}   # one per event loop
TRANSPORT: httpx.AsyncBaseTransport | None = None   # tests: an httpx.MockTransport


class ModalError(RuntimeError):
    """The endpoint refused the call (status + its short reason, never the prompt)."""

    def __init__(self, status: int, reason: str):
        super().__init__(f"Modal HTTP {status}: {reason}" if reason else f"Modal HTTP {status}")
        self.status = status


def base_url(url: str | None = None) -> str:
    url = (url if url is not None else config.MODAL_URL).rstrip("/")
    return url if url.endswith("/v1") else url + "/v1"


def headers() -> dict:
    """Authentication headers. The values are secrets: never log them."""
    h: dict[str, str] = {}
    tid, secret = config.MODAL_TOKEN_ID, config.MODAL_TOKEN_SECRET
    if config.MODAL_API_KEY:
        h["Authorization"] = f"Bearer {config.MODAL_API_KEY}"
        if tid and secret:
            h["Modal-Key"], h["Modal-Secret"] = tid, secret
    elif tid and secret:
        if config.MODAL_AUTH == "bearer":
            h["Authorization"] = f"Bearer {tid}.{secret}"
        else:
            h["Modal-Key"], h["Modal-Secret"] = tid, secret
    return h


def client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    c = _clients.get(id(loop))
    if c is None or c.is_closed:
        for key in [k for k, v in _clients.items() if v.is_closed]:
            _clients.pop(key, None)
        c = httpx.AsyncClient(
            base_url=base_url(), headers=headers(), follow_redirects=True, transport=TRANSPORT,
            timeout=httpx.Timeout(max(config.MODAL_TIMEOUT, 160.0) + 10.0,
                                  connect=CONNECT_TIMEOUT))
        _clients[id(loop)] = c
    return c


def _mime(raw: bytes) -> str:
    if raw[:2] == b"\xff\xd8":
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "image/png"


def image_part(image) -> dict:
    """An ollama image (bytes, or a base64 string) as an OpenAI image_url part."""
    if isinstance(image, (bytes, bytearray, memoryview)):
        raw = bytes(image)
    elif isinstance(image, str):
        raw = base64.b64decode(image)
    else:
        raise TypeError(f"ảnh kiểu {type(image).__name__} không gửi được")
    url = f"data:{_mime(raw)};base64,{base64.b64encode(raw).decode('ascii')}"
    return {"type": "image_url", "image_url": {"url": url}}


def to_openai(messages: list) -> list:
    """ollama messages ({"role", "content", "images"}) -> OpenAI chat messages; the
    pictures come first, then the text (as Ollama lays them out for Qwen-VL)."""
    out = []
    for m in messages:
        images = m.get("images") or []
        text = m.get("content") or ""
        if images:
            content = [image_part(i) for i in images]
            if text:
                content.append({"type": "text", "text": text})
            out.append({"role": m.get("role", "user"), "content": content})
        else:
            out.append({"role": m.get("role", "user"), "content": text})
    return out


def payload(model: str, messages: list, think=None, options: dict | None = None) -> dict:
    """The OpenAI request. `think` is accepted (ollama's argument) but never turns
    thinking on."""
    body: dict = {"model": model, "messages": to_openai(messages), "stream": False}
    opts = options or {}
    for ours, theirs in (("temperature", "temperature"), ("top_p", "top_p"),
                         ("top_k", "top_k"), ("seed", "seed"), ("stop", "stop"),
                         ("num_predict", "max_tokens")):
        if opts.get(ours) is not None:
            body[theirs] = opts[ours]
    if "max_tokens" not in body and config.MODAL_MAX_TOKENS > 0:
        body["max_tokens"] = config.MODAL_MAX_TOKENS
    body["chat_template_kwargs"] = dict(NO_THINK)   # `think` is ignored: never on
    return body   # num_ctx: the server's (vLLM --max-model-len), not per call


def _reason(resp: httpx.Response) -> str:
    """The server's short reason for a refusal (OpenAI error.message / modal-http text)."""
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else err) or data.get("detail") or ""
    except Exception:  # noqa: BLE001 - not JSON
        msg = resp.text
    return " ".join(str(msg).split())[:160]


def _wait(resp: httpx.Response | None, attempt: int) -> float:
    try:
        after = float(resp.headers.get("retry-after", "")) if resp is not None else 0.0
    except ValueError:
        after = 0.0
    return min(60.0, after) if after > 0 else RETRY_WAITS[min(attempt, len(RETRY_WAITS) - 1)]


async def chat(*, model: str, messages: list, think=None, options: dict | None = None,
               stream: bool = False, **_ignored) -> dict:
    """One chat call; retries while the endpoint is cold/busy. Unbounded by itself:
    llm.chat wraps it in a timeout. ollama-only arguments (format, keep_alive...) are
    ignored."""
    if stream:
        raise ValueError("Modal: stream không hỗ trợ")
    body = payload(model, messages, think, options)
    attempt = net_fails = 0
    while True:
        try:
            resp = await client().post("/chat/completions", json=body)
        except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError) as e:
            net_fails += 1
            if net_fails >= NET_TRIES:
                raise ModalError(0, f"không kết nối được ({type(e).__name__})") from None
            await asyncio.sleep(_wait(None, attempt))
            attempt += 1
            continue
        net_fails = 0
        if resp.status_code in RETRY_STATUS:
            await asyncio.sleep(_wait(resp, attempt))
            attempt += 1
            continue
        if resp.status_code >= 400:
            raise ModalError(resp.status_code, _reason(resp))
        try:
            data = resp.json()
            choice = data["choices"][0]
            message = choice.get("message") or {}
            text = message.get("content") or ""
        except Exception:  # noqa: BLE001 - not the OpenAI shape
            raise ModalError(resp.status_code, "câu trả lời không đúng dạng OpenAI") from None
        text = _without_thinking(text, message)
        return {"model": data.get("model", model), "done": True,
                "done_reason": choice.get("finish_reason"),
                "message": {"role": "assistant", "content": text}}


def _without_thinking(text: str, message: dict) -> str:
    """The answer alone: a <think> block the server left in it is dropped, and a server
    that thought anyway (reasoning_content) is reported - never what it thought."""
    stripped = THINK_BLOCK.sub("", text, count=1)
    if stripped != text or message.get("reasoning_content") or message.get("reasoning"):
        global _warned_thinking
        if not _warned_thinking:
            _warned_thinking = True
            from agent_log import log
            log("Modal: server vẫn trả phần suy nghĩ dù đã tắt thinking -> đã bỏ phần đó; "
                "kiểm tra template / --reasoning-parser của model trên Modal")
    return stripped


_warned_thinking = False


async def check(model: str, timeout: float = CHECK_TIMEOUT) -> str | None:
    """None when the endpoint answers and serves `model`, else what is wrong (for the
    start-up log; a cold endpoint is only a note). Never raises."""
    where = f"Modal {config.MODAL_URL}"
    try:
        resp = await asyncio.wait_for(client().get("/models"), timeout=timeout)
    except asyncio.TimeoutError:
        return f"{where} chưa trả lời sau {timeout:.0f} s (máy đang khởi động?) - lần gọi đầu sẽ chờ"
    except Exception as e:  # noqa: BLE001
        return f"không kết nối được {where}: {type(e).__name__}: {str(e)[:120]}"
    if resp.status_code in (401, 403):
        return f"{where} từ chối ({resp.status_code}): thiếu/sai MODAL_TOKEN_ID/SECRET hoặc MODAL_API_KEY"
    if resp.status_code in RETRY_STATUS:
        return f"{where} đang khởi động ({resp.status_code}) - lần gọi đầu sẽ chờ tới MODAL_TIMEOUT"
    if resp.status_code >= 400:
        return f"{where} lỗi {resp.status_code}: {_reason(resp)}"
    try:
        names = {m.get("id") for m in resp.json().get("data", []) if isinstance(m, dict)}
    except Exception:  # noqa: BLE001
        return f"{where}: /v1/models không đúng dạng OpenAI"
    names.discard(None)
    if model not in names:
        return f"{where} không phục vụ model '{model}' (có: {', '.join(sorted(names)) or 'không có'})"
    return None
