"""Messages of the executor protocol v2 (docs/linux-agent-protocol-v2.md: v1 of
docs/EXECUTOR_PROTOCOL.md with every wire name in English;
docs/executor-protocol.schema.json). Pure data, no I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

V = 2

# Skills this machine carries out (sent in `hello.skills`).
SKILLS = ("type", "select", "click", "check", "key", "read", "wait", "screenshot", "open_window",
          "scan_form", "move_pointer", "scroll", "type_many")
# Skills that act on a box of a scan_form map when the target names one
# (target.component, 2026-12-05).
COMPONENT_SKILLS = ("type", "select", "check", "click", "read", "move_pointer", "scroll")
# scroll (0.6.7, asked by AgentOffice 2026-12-10): value and options.steps.
SCROLL_WAYS = ("down", "up")
SCROLL_STEPS_MAX = 20
ALSO_SHOOT_MAX = 5
# type_many (0.7.0, 2026-12-16): several boxes of one scan_form map typed into in one
# operation (options.cells), each checked as a `type` is; one look at the end.
TYPE_MANY_MAX = 20
RESCAN_WAYS = ("on_change", "always", "never")
STOP_IF_CHANGED_MAX = 20
# Once one of these has touched the software it is never repeated (§5.2).
NOT_REPEATABLE = ("click", "key", "scroll")
# Skills that need `target.description`.
NEEDS_TARGET = ("type", "select", "click", "check", "read", "wait")
ENCODINGS = ("unicode",)

STATUSES = ("ok", "not_found", "failed", "timeout", "wrong_window", "stopped",
            "device_error", "unsupported")
STOP_REASONS = ("observer", "requested", "device_error", "window_lost")

TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 30, 1, 300
CAPTURE_VALUES = ("before_after", "after", "none")
RESEND_AFTER_S = 10   # a result without `ack` is sent again after this long
MAX_MESSAGE = 256 * 1024

class ProtocolError(ValueError):
    """A message that cannot be answered (no id to answer to)."""


def message(kind: str, **fields) -> dict:
    return {"type": kind, "v": V, **fields}


@dataclass
class Operation:
    id: str
    session_id: str
    skill: str
    seq: int = 0
    total: int = 0
    target: dict = field(default_factory=dict)
    value: Any = None
    options: dict = field(default_factory=dict)
    timeout_s: float = TIMEOUT_DEFAULT
    capture: str = "before_after"

    @property
    def description(self) -> str:
        """What to look for, in English when the server wrote it ("input field <label>")."""
        return str(self.target.get("description") or "").strip()

    @property
    def label(self) -> str:
        """The text the element shows, exactly as on the screen (any language)."""
        return str(self.target.get("label") or "").strip()

    @property
    def window(self) -> str:
        return str(self.target.get("window") or "").strip()

    @property
    def component(self) -> dict | None:
        """target.component {map_id, id, box} for the skills that take it, else None."""
        comp = self.target.get("component")
        if self.skill in COMPONENT_SKILLS and isinstance(comp, dict):
            return comp
        return None

    def hint(self) -> tuple | None:
        """The hinted point (screen pixels) if it is well formed."""
        hint = self.target.get("hint")
        if isinstance(hint, dict):
            x, y = hint.get("x"), hint.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and x >= 0 and y >= 0:
                return int(x), int(y)
        return None


def _int(value, default=0) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def parse_operation(msg: dict) -> Operation:
    """An `operation` as received. Unknown fields are ignored. Raises ProtocolError
    only when there is no id; anything else wrong is reported in the result."""
    op_id = msg.get("id")
    if not isinstance(op_id, str) or not op_id:
        raise ProtocolError("operation without id")
    timeout = msg.get("timeout_s", TIMEOUT_DEFAULT)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
        timeout = TIMEOUT_DEFAULT
    capture = msg.get("capture") if msg.get("capture") in CAPTURE_VALUES else "before_after"
    return Operation(
        id=op_id,
        session_id=str(msg.get("session_id") or ""),
        skill=str(msg.get("skill") or ""),
        seq=_int(msg.get("seq")),
        total=_int(msg.get("total")),
        target=msg.get("target") if isinstance(msg.get("target"), dict) else {},
        value=msg.get("value"),
        options=msg.get("options") if isinstance(msg.get("options"), dict) else {},
        timeout_s=float(min(TIMEOUT_MAX, max(TIMEOUT_MIN, timeout))),
        capture=capture,
    )


def result(op_id: str, session_id: str, status: str, *, acted: bool = False,
           read_back: Any = None, confidence: float | None = None, point: dict | None = None,
           window: str | None = None, dialogs: list | None = None,
           shot_before: str | None = None, shot_after: str | None = None, duration_ms: int = 0,
           error: dict | None = None, shot_error: str | None = None,
           window_source: str | None = None, window_entry: str | None = None,
           read_back_source: str | None = None, extra: dict | None = None) -> dict:
    """window_source / window_entry / read_back_source are this machine's additions
    (2026-12-04; the schema allows extra fields): how `window` was known (vision =
    read off the whole screenshot, titlebar = the title bar read at full resolution,
    template = recognised by its pixels), which allowed_windows entry it matched, and
    whether read_back was only read (vision) or confirmed equal to the value
    (confirmed). Left out when unknown."""
    assert status in STATUSES, status
    out = message("result", id=op_id, session_id=session_id, status=status,
                  acted=bool(acted), read_back=read_back, confidence=confidence,
                  point=point, window=window, dialogs=list(dialogs or []),
                  shot_before=shot_before, shot_after=shot_after, duration_ms=int(duration_ms),
                  error=error)
    if shot_error:
        out["shot_error"] = shot_error
    for key, val in (("window_source", window_source), ("window_entry", window_entry),
                     ("read_back_source", read_back_source)):
        if val:
            out[key] = val
    # scan_form / target.component (2026-12-05): form, field_shot, also_shots,
    # form_changed, changed_box (+ this machine's also_shots_missing) - only when set
    for key, val in (extra or {}).items():
        if val is not None or key in ("changed_box", "cells_stop"):   # null: nothing else
                                                                     # changed / all done
            out[key] = val
    return out


def error(code: str, text: str) -> dict:
    return {"code": code, "message": text}
