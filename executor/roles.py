"""What each box of a scanned screen IS, said by the vision model in the background
(region_kind, 2026-12-07) and kept per fingerprint, on disk.

scan_form never waits for the model: a screen seen for the first time is answered at
once with what is known (nothing), and the boxes are asked about one by one in the
background - a call only when no operation is asking the model (llm.chat_idle). The
next scans of that screen (the same fingerprint) carry each box's `role`:
    {"kind": ..., "agrees": <formscan's shape says the same>, "enabled": ..., "checked": ...}
`shape` and the fingerprint never depend on it. Table cells are not asked (a cell of a
table is what the grid says).

Measured (prompts/region_kind.yaml): 98 % on the screens the prompt was tuned on, 74 %
on others; where it agrees with the pixels it was right 164 of 165 times - `agrees`
false is the place to look twice.

Kept in ROLES_DIR/<fingerprint>.json (with the skill's version and the model: another
version or model asks again). Only box positions and kinds - no text, no picture."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import llm
import region_kind as rk
from agent_log import log

MATCH_PX = 4            # a box this close to a known one (another scan) is that box
SAVE_EVERY = 10         # answers between two writes to disk
MAX_FAILS = 3           # model calls failing in a row: the background work stops
SKIP_SHAPES = frozenset({"grid_cell"})


def _near(a, b) -> bool:
    return all(abs(int(x) - int(y)) <= MATCH_PX for x, y in zip(a, b))


class RoleStore:
    """The answers by fingerprint (memory + ROLES_DIR), and the background work."""

    def __init__(self, folder: str | os.PathLike | None, model: str, num_ctx: int,
                 skill_path: str | None = None):
        self.folder = Path(folder) if folder else None
        self.model, self.num_ctx = model, num_ctx
        self.skill_path = skill_path or str(rk.SKILL_PATH)
        self._known: dict = {}           # fingerprint -> list of {"box", "kind", ...}
        self._running: dict = {}         # fingerprint -> asyncio.Task
        self._lock: asyncio.Lock | None = None

    # --- the answers -------------------------------------------------------------
    @property
    def skill(self) -> dict:
        return rk.load_skill(self.skill_path)

    def _stamp(self) -> dict:
        return {"skill": int(self.skill.get("version", 0)), "model": self.model}

    def _path(self, fingerprint: str) -> Path | None:
        safe = "".join(ch for ch in fingerprint if ch.isalnum())[:40]
        return self.folder / f"{safe}.json" if self.folder and safe else None

    def known(self, fingerprint: str) -> list:
        if fingerprint not in self._known:
            entries = []
            path = self._path(fingerprint)
            if path and path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if {k: data.get(k) for k in ("skill", "model")} == self._stamp():
                        entries = [e for e in data.get("entries") or []
                                   if isinstance(e, dict) and isinstance(e.get("box"), list)]
                except (OSError, ValueError):
                    entries = []
            self._known[fingerprint] = entries
        return self._known[fingerprint]

    def _save(self, fingerprint: str) -> None:
        path = self._path(fingerprint)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({**self._stamp(), "fingerprint": fingerprint,
                                       "entries": self._known.get(fingerprint, [])},
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            log(f"vai trò khung: không ghi được {path.name}: {e}")

    def apply(self, fingerprint: str, comps: list) -> tuple:
        """Set `role` on the boxes already answered for; (how many, the boxes still to
        ask about)."""
        entries = self.known(fingerprint)
        done, missing = 0, []
        for c in comps:
            if c.shape in SKIP_SHAPES:
                continue
            hit = next((e for e in entries if _near(e["box"], c.box)), None)
            if hit is None:
                missing.append(c)
                continue
            if hit.get("kind") is None:
                continue                  # asked, no usable answer: not asked again
            c.role = {"kind": hit["kind"], "agrees": rk.agrees(hit["kind"], c.shape, c.inner),
                      "enabled": hit.get("enabled"), "checked": hit.get("checked")}
            done += 1
        return done, missing

    # --- the background work -------------------------------------------------------
    def busy(self, fingerprint: str) -> bool:
        task = self._running.get(fingerprint)
        return task is not None and not task.done()

    def schedule(self, fingerprint: str, client, comps: list) -> bool:
        """Ask about `comps` (on `client`, the BGR picture they were found on) in the
        background; False when that screen is being asked about already."""
        if self.busy(fingerprint) or not comps:
            return False
        boxes = [tuple(int(v) for v in c.box) for c in comps]
        picture = client.copy()
        self._running[fingerprint] = asyncio.get_running_loop().create_task(
            self.classify(fingerprint, picture, boxes))
        return True

    async def ask_one(self, picture, box) -> dict:
        skill = self.skill
        plain, marked = rk.pictures(picture, box, skill["crop"])
        options = {**(skill.get("model") or {}).get("options", {}), "num_ctx": self.num_ctx}
        resp = await llm.chat_idle(model=self.model,
                                   think=bool((skill.get("model") or {}).get("think", False)),
                                   options=options,
                                   messages=[{"role": "user", "content": rk.prompt_of(skill),
                                              "images": [plain, marked]}])
        return rk.parse((resp["message"].get("content") or ""), skill["kinds"])

    async def classify(self, fingerprint: str, picture, boxes: list) -> int:
        """Each box asked about in turn (the answers kept as they come); the number
        answered."""
        from . import timing
        timing.detach()          # background: not the operation's time
        if self._lock is None:
            self._lock = asyncio.Lock()
        started, answered, fails = time.monotonic(), 0, 0
        log(f"vai trò khung (nền): hỏi model {len(boxes)} khung của màn {fingerprint[:8]}")
        async with self._lock:                    # one screen at a time
            entries = self.known(fingerprint)
            for n, box in enumerate(boxes, 1):
                if any(_near(e["box"], box) for e in entries):
                    continue
                try:
                    ans = await self.ask_one(picture, box)
                    fails = 0
                except asyncio.CancelledError:
                    self._save(fingerprint)
                    raise
                except Exception as e:  # noqa: BLE001 - timeout, Ollama down
                    fails += 1
                    log(f"vai trò khung (nền): model lỗi ({type(e).__name__})")
                    if fails >= MAX_FAILS:
                        log("vai trò khung (nền): dừng - model lỗi nhiều lần liền")
                        break
                    continue
                entries.append({"box": list(box), **ans})
                answered += 1
                if answered % SAVE_EVERY == 0:
                    self._save(fingerprint)
            self._save(fingerprint)
        log(f"vai trò khung (nền): xong {answered}/{len(boxes)} khung của màn {fingerprint[:8]}, "
            f"{round(time.monotonic() - started)} s")
        return answered


STORE: RoleStore | None = None


def store() -> RoleStore:
    """The process's store (ROLES_DIR, the reading model)."""
    global STORE
    if STORE is None:
        from config import MODEL, NUM_CTX, ROLES_DIR
        STORE = RoleStore(ROLES_DIR, MODEL, NUM_CTX)
    return STORE
