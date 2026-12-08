"""0.6.4 (2026-12-07): scan_form's boxes get a `role` - what the vision model says each
one is (region_kind) - asked in the background and kept per screen on disk."""
import asyncio
import json

import pytest

import llm
import region_kind as rk
from executor import actions as actions_mod
from executor import roles as roles_mod
from executor.protocol import parse_operation
from fakes import assert_valid
from test_scan_form import ALLOWED, VALIDATOR, env, scan_op  # noqa: F401


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = roles_mod.RoleStore(tmp_path / "roles", "qwen3.5:9b", 8192)
    monkeypatch.setattr(roles_mod, "STORE", s)
    monkeypatch.setattr(actions_mod, "ROLE_KIND", True)
    monkeypatch.setattr(llm, "IDLE_POLL", 0.01)
    return s


def scan_twice(actions, store):
    """Scan, let the background work end, scan again - in one event loop."""
    async def go():
        first = await actions.run(parse_operation(scan_op()), ALLOWED)
        fp = first.form["fingerprint"]
        task = store._running.get(fp)
        if task is not None:
            await task
        second = await actions.run(parse_operation(scan_op(map_id=first.form["map_id"])), ALLOWED)
        return first, second
    return asyncio.run(go())


def test_the_first_scan_does_not_wait_and_the_next_one_carries_the_roles(env, store):
    pc, models, screen, actions, _ = env
    models.role = '{"kind": "text_input", "checked": null, "enabled": true}'
    first, second = scan_twice(actions, store)
    assert first.status == "ok" and second.status == "ok"
    r1, r2 = first.form["roles"], second.form["roles"]
    assert r1["done"] == 0 and r1["total"] > 50 and r1["pending"] is True
    assert not any("role" in c for c in first.form["components"])
    assert r2["done"] == r2["total"] == r1["total"] and r2["pending"] is False
    assert r2["skill"] == f"region_kind v{rk.load_skill()['version']}"
    comps = second.form["components"]
    inputs = [c for c in comps if c["shape"] == "input_box"]
    dated = [c for c in inputs if "calendar_button" in c.get("inner", [])]
    plain = [c for c in inputs if c not in dated]
    assert plain and all(c["role"] == {"kind": "text_input", "agrees": True, "enabled": True,
                                       "checked": None} for c in plain)
    # a box with a calendar button is a date_input to formscan: "text_input" disagrees
    assert all(c["role"]["kind"] == "text_input" and c["role"]["agrees"] is False for c in dated)
    buttons = [c for c in comps if c["shape"] == "raised_button"]
    assert buttons and all(c["role"]["agrees"] is False for c in buttons)   # model said input
    assert not any("role" in c for c in comps if c["shape"] == "grid_cell")
    assert models.roles_asked == r1["total"]                # each box asked once
    assert first.form["fingerprint"] == second.form["fingerprint"]
    msg = {"type": "result", "v": 2, "id": "scan", "session_id": "P", "status": "ok",
           "acted": False, "form": second.form}
    errors = [e.message for e in VALIDATOR.iter_errors(msg) if "role" in str(e.path)]
    assert not errors


def test_the_answers_are_kept_on_disk_for_the_next_start(env, store, tmp_path):
    pc, models, screen, actions, _ = env
    models.role = '{"kind": "label", "checked": null, "enabled": true}'
    first, _ = scan_twice(actions, store)
    fp = first.form["fingerprint"]
    saved = json.loads((tmp_path / "roles" / f"{fp}.json").read_text(encoding="utf-8"))
    assert saved["model"] == "qwen3.5:9b" and len(saved["entries"]) == first.form["roles"]["total"]
    assert set(saved["entries"][0]) == {"box", "kind", "checked", "enabled"}    # no text
    again = roles_mod.RoleStore(tmp_path / "roles", "qwen3.5:9b", 8192)
    assert len(again.known(fp)) == len(saved["entries"])
    other = roles_mod.RoleStore(tmp_path / "roles", "another-model", 8192)
    assert other.known(fp) == []                            # another model: asked again


def test_off_means_no_roles_and_no_model_call(env, store, monkeypatch):
    pc, models, screen, actions, _ = env
    monkeypatch.setattr(actions_mod, "ROLE_KIND", False)
    out = asyncio.run(actions.run(parse_operation(scan_op()), ALLOWED))
    assert out.status == "ok" and "roles" not in out.form
    assert getattr(models, "roles_asked", 0) == 0


def test_a_failing_model_stops_the_background_work_and_never_the_scan(env, store, monkeypatch):
    pc, models, screen, actions, _ = env
    calls = []

    async def broken(**kw):
        calls.append(1)
        raise RuntimeError("ollama down")
    monkeypatch.setattr(llm, "chat_idle", broken)
    first, second = scan_twice(actions, store)
    assert first.status == "ok" and second.status == "ok"
    assert len(calls) <= 2 * roles_mod.MAX_FAILS


def test_background_calls_wait_for_the_operations_own(monkeypatch):
    order = []

    async def slow(**kw):
        order.append(kw["who"])
        await asyncio.sleep(0.05)
        return {"message": {"content": ""}}
    monkeypatch.setattr(llm, "IDLE_POLL", 0.005)
    monkeypatch.setattr(llm, "client", lambda host=None: type("C", (), {"chat": staticmethod(slow)})())

    async def go():
        fg = asyncio.ensure_future(llm.chat(who="operation"))
        await asyncio.sleep(0.01)
        bg = asyncio.ensure_future(llm.chat_idle(who="background"))
        await asyncio.sleep(0.01)
        assert order == ["operation"]                         # still waiting
        await asyncio.gather(fg, bg)
    asyncio.run(go())
    assert order == ["operation", "background"]


def test_agreement_with_the_pixels():
    assert rk.agrees("button", "raised_button")
    assert rk.agrees("date_input", "input_box", ["calendar_button"])
    assert not rk.agrees("text_input", "input_box", ["calendar_button"])
    assert rk.agrees("option_button", "small_square")            # both toggles
    assert not rk.agrees("table_cell", "input_box")              # a printed cell (preview)
    assert not rk.agrees(None, "text_run")
    assert rk.parse('```json {"kind": "icon", "checked": null, "enabled": false}```',
                    rk.load_skill()["kinds"]) == {"kind": "icon", "checked": None, "enabled": False}
    assert rk.parse('{"kind": "window"}', rk.load_skill()["kinds"])["kind"] is None
