"""The single gateway to the model: every call gets a timeout, so a stuck model can
never hang a task. Ollama (default): reading goes to OLLAMA_HOST; pointing may go to
another machine (GROUND_HOST), so there is one client per host. LLM_PROVIDER=modal:
every call goes to the Modal endpoint (llm_modal.py), whatever the host."""
import asyncio
import time

import ollama

import config
from config import LLM_TIMEOUT, OLLAMA_HOST
from executor import timing

_clients: dict[str, ollama.AsyncClient] = {}


def client(host: str | None = None) -> ollama.AsyncClient:
    host = host or OLLAMA_HOST
    if host not in _clients:
        _clients[host] = ollama.AsyncClient(host=host)
    return _clients[host]


_busy = 0          # chat() calls in flight (the operations' own)
IDLE_POLL = 0.3   # s between two looks while waiting for them to end


async def chat(*, timeout: float = LLM_TIMEOUT, host: str | None = None, **kwargs):
    """ollama chat on `host` (default OLLAMA_HOST) bounded by `timeout`; raises
    asyncio.TimeoutError when exceeded."""
    global _busy
    _busy += 1
    started = time.monotonic()
    resp, outcome = None, ""
    try:
        if config.LLM_PROVIDER == "modal":
            import llm_modal
            # a cold container loads the model first: never less than MODAL_TIMEOUT
            resp = await asyncio.wait_for(llm_modal.chat(**kwargs),
                                          timeout=max(timeout, config.MODAL_TIMEOUT))
        else:
            resp = await asyncio.wait_for(client(host).chat(**kwargs), timeout=timeout)
        return resp
    except asyncio.TimeoutError:
        outcome = "timeout"
        raise
    except asyncio.CancelledError:
        outcome = "bị dừng"
        raise
    except Exception as e:  # noqa: BLE001 - recorded, then raised as before
        outcome = f"lỗi {type(e).__name__}"
        raise
    finally:
        _busy -= 1
        timing.record("model", time.monotonic() - started, _call_detail(kwargs, resp, outcome))


def _call_detail(kwargs: dict, resp, outcome: str) -> str:
    """Sizes and times of one call for the time log - never the prompt or the answer."""
    images = sum(len(m.get("images") or []) for m in kwargs.get("messages") or []
                 if isinstance(m, dict))
    bits = [f"{images} ảnh"] if images else []
    if config.LLM_PROVIDER == "modal":
        bits.append("Modal")
    if outcome:
        bits.append(outcome)
    elif resp is not None:
        spent = timing.ollama_detail(resp)
        if spent:
            bits.append(spent)
    return ", ".join(bits)


async def chat_idle(**kwargs):
    """chat() for background work (executor/roles.py): it waits until no other call
    is in flight, so an operation waits at most one background call (~1.5 s) - the
    GPU is shared with AgentOffice."""
    while _busy:
        await asyncio.sleep(IDLE_POLL)
    return await chat(**kwargs)


async def check(host: str, model: str, timeout: float = 5.0) -> str | None:
    """None when `host` answers and has `model`, else what is wrong (for the start-up
    log). Never raises. LLM_PROVIDER=modal: the Modal endpoint, whatever the host."""
    if config.LLM_PROVIDER == "modal":
        import llm_modal
        return await llm_modal.check(model)
    try:
        listing = await asyncio.wait_for(client(host).list(), timeout=timeout)
    except Exception as e:  # noqa: BLE001 - unreachable, refused, TLS...
        return f"không kết nối được Ollama {host}: {type(e).__name__}: {str(e)[:120]}"
    models = listing.get("models") if isinstance(listing, dict) else getattr(listing, "models", None)
    names = set()
    for m in models or []:
        name = m.get("model") or m.get("name") if isinstance(m, dict) else getattr(m, "model", None)
        if name:
            names.add(name)
    wanted = {model, model + ":latest"} if ":" not in model else {model}
    if not names & wanted:
        return f"Ollama {host} không có model '{model}' (có: {', '.join(sorted(names)) or 'không có'})"
    return None
