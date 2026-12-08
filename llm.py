"""The single gateway to Ollama: every call gets a timeout, so a stuck model can
never hang a task. Reading goes to OLLAMA_HOST; pointing may go to another
machine (GROUND_HOST), so there is one client per host."""
import asyncio

import ollama

from config import LLM_TIMEOUT, OLLAMA_HOST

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
    try:
        return await asyncio.wait_for(client(host).chat(**kwargs), timeout=timeout)
    finally:
        _busy -= 1


async def chat_idle(**kwargs):
    """chat() for background work (executor/roles.py): it waits until no other call
    is in flight, so an operation waits at most one background call (~1.5 s) - the
    GPU is shared with AgentOffice."""
    while _busy:
        await asyncio.sleep(IDLE_POLL)
    return await chat(**kwargs)


async def check(host: str, model: str, timeout: float = 5.0) -> str | None:
    """None when `host` answers and has `model`, else what is wrong (for the start-up
    log). Never raises."""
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
