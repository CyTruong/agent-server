"""Console logging, tagged with the device and action being worked on.

Never log a value typed into the software or read back from it (`value`,
`read_back`): the protocol keeps business data out of long-term logs. Log ids,
skills, statuses, sizes and times.
"""
import contextvars
import time

from config import DEBUG

_tag = contextvars.ContextVar("agent_tag", default="")


def set_tag(tag: str) -> None:
    """Tag this asyncio task's log lines (a device id, or device/action)."""
    _tag.set(tag)


def log(msg: str):
    tag = _tag.get()
    print(f"[{time.strftime('%H:%M:%S')}] {f'[{tag}] ' if tag else ''}{msg}", flush=True)


def debug(msg: str):
    if DEBUG:
        log(msg)
