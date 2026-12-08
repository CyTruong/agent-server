"""Where the time of one operation goes - for the log only.

Each operation gets a Timeline (session._perform). Inside it:
- the slow primitives record themselves: model calls (llm.chat), screenshots and region
  captures (screen.py), device commands (Device.call), uploads (session);
- every async method of Actions is a *step* (phase): its exclusive wall time (minus the
  steps it called) is added up, so local work (image processing, waits) shows too.

Log lines (tag [device/seq] as usual):
  ⏱ chậm: model 6.4 s @_identify (nạp model 3.1 s, ảnh+lời nhắc 2.2 s, sinh 1.1 s/24 token)
      one primitive over TIMING_SLOW_S (every primitive with TIMING_SLOW_S=0);
  ⏱ type 14.2 s | model 9.8 s/5, chụp màn hình 1.9 s/4, ... | bước: _identify 6.1 s, ...
      once per operation, plus the time AgentOffice took before sending it.
Only names, counts and times: never a value, a prompt, an answer or a title.

Background work started during an operation (the role classification of scan_form)
calls detach() first: its time is not the operation's.
"""
import contextvars
import functools
import inspect
import time
from collections import defaultdict
from contextlib import contextmanager

from agent_log import log
from config import TIMING_LOG, TIMING_SLOW_S

_timeline: contextvars.ContextVar["Timeline | None"] = contextvars.ContextVar(
    "timing_timeline", default=None)
_frame: contextvars.ContextVar["_Frame | None"] = contextvars.ContextVar(
    "timing_frame", default=None)

TOP_STEPS = 6        # steps listed in the summary


class _Frame:
    __slots__ = ("name", "start", "children", "parent")

    def __init__(self, name: str, parent: "_Frame | None"):
        self.name, self.start, self.children, self.parent = name, time.monotonic(), 0.0, parent


class Timeline:
    def __init__(self, label: str):
        self.label = label
        self.start = time.monotonic()
        self.kinds: dict[str, list] = defaultdict(lambda: [0, 0.0])    # kind -> [n, s]
        self.steps: dict[str, float] = defaultdict(float)              # step -> exclusive s
        self.closed = False

    def mine(self) -> bool:
        return not self.closed

    def add(self, kind: str, seconds: float) -> None:
        k = self.kinds[kind]
        k[0] += 1
        k[1] += seconds

    def summary(self, extra: str = "") -> str:
        total = time.monotonic() - self.start
        kinds = sorted(self.kinds.items(), key=lambda kv: -kv[1][1])
        used = sum(v[1] for _, v in kinds)
        parts = [f"{k} {v[1]:.1f} s/{v[0]}" for k, v in kinds]
        parts.append(f"xử lý tại chỗ + chờ {max(0.0, total - used):.1f} s")
        line = f"⏱ {self.label} {total:.1f} s | " + ", ".join(parts)
        steps = sorted(((n, s) for n, s in self.steps.items() if s >= 0.05), key=lambda kv: -kv[1])
        if steps:
            line += " | bước: " + ", ".join(f"{n} {s:.1f} s" for n, s in steps[:TOP_STEPS])
        return line + (f" | {extra}" if extra else "")


def detach() -> None:
    """Background work (its own task, a copy of the operation's context): nothing it
    does counts for the operation."""
    _timeline.set(None)
    _frame.set(None)


def enabled() -> bool:
    return TIMING_LOG != "off"


def start(label: str) -> Timeline | None:
    """A new timeline for the operation run by this task."""
    if not enabled():
        return None
    tl = Timeline(label)
    _timeline.set(tl)
    _frame.set(None)
    return tl


def finish(tl: Timeline | None, extra: str = "") -> None:
    """The operation's one summary line."""
    if tl is None or tl.closed:
        return
    log(tl.summary(extra))
    tl.closed = True
    _timeline.set(None)


def record(kind: str, seconds: float, detail: str = "") -> None:
    """One primitive (model call, screenshot...) of the operation. Logged by itself
    when slow (or always with TIMING_SLOW_S=0)."""
    tl = _timeline.get()
    if tl is None or not tl.mine():
        return
    tl.add(kind, seconds)
    if seconds >= TIMING_SLOW_S:
        frame = _frame.get()
        where = f" @{frame.name}" if frame else ""
        log(f"⏱ {'chậm: ' if TIMING_SLOW_S > 0 else ''}{kind} {seconds:.2f} s{where}"
            + (f" ({detail})" if detail else ""))


@contextmanager
def timed(kind: str, detail: str = ""):
    """with timed("chụp màn hình"): await ...  - records the block as one primitive."""
    t0 = time.monotonic()
    try:
        yield
    finally:
        record(kind, time.monotonic() - t0, detail)


@contextmanager
def step(name: str):
    """A named part of the operation: its exclusive time goes to `name`."""
    tl = _timeline.get()
    if tl is None or not tl.mine():
        yield
        return
    parent = _frame.get()
    frame = _Frame(name, parent)
    token = _frame.set(frame)
    try:
        yield
    finally:
        wall = time.monotonic() - frame.start
        tl.steps[name] += max(0.0, wall - frame.children)
        if parent is not None:
            parent.children += wall
        try:
            _frame.reset(token)
        except ValueError:      # reset from another context: leave it
            _frame.set(parent)


def steps_of(cls):
    """Class decorator: every async method becomes a step named after it."""
    for name, fn in list(vars(cls).items()):
        if inspect.iscoroutinefunction(fn) and not name.startswith("__"):
            setattr(cls, name, _as_step(fn, name))
    return cls


def _as_step(fn, name: str):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        with step(name):
            return await fn(*args, **kwargs)
    wrapper.__timing_step__ = True
    return wrapper


def ollama_detail(resp) -> str:
    """Where an Ollama call spent its time, from the durations it reports (ns):
    a long 'nạp model' = the model was reloaded (another num_ctx or model, or evicted
    by AgentOffice); wall time far above the sum = waiting in Ollama's queue."""
    def get(key):
        try:
            value = resp.get(key) if isinstance(resp, dict) else getattr(resp, key, None)
        except Exception:  # noqa: BLE001
            value = None
        return (value or 0) / 1e9 if isinstance(value, (int, float)) else 0.0
    load, prompt, gen, total = (get("load_duration"), get("prompt_eval_duration"),
                                get("eval_duration"), get("total_duration"))
    if not total:
        return ""
    count = resp.get("eval_count") if isinstance(resp, dict) else getattr(resp, "eval_count", None)
    bits = []
    if load >= 0.05:
        bits.append(f"nạp model {load:.1f} s")
    bits.append(f"ảnh+lời nhắc {prompt:.1f} s")
    bits.append(f"sinh {gen:.1f} s" + (f"/{count} token" if count else ""))
    bits.append(f"Ollama tổng {total:.1f} s")
    return ", ".join(bits)
