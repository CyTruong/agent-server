"""Live test driver (stop the service first: systemctl --user stop linux-agent; run from the
agent-server folder so .env is read): runs operations on one paired device through the relay, with the
executor's own Actions (no AgentOffice). Usage: python live_driver.py ops.json outdir
ops.json = {"device": "test1", "allowed": [...], "ops": [{"name": ..., "op": {...}}]}
scan_form (2026-12-05): one session id for the whole run (maps belong to a session); an op
may name a box of an earlier scan by a point of its client area:
  {"name": "type_code", "component": {"scan": "scan1", "at": [390, 104]},
   "also_at": [[520, 104]], "op": {"skill": "type", ...}}
To run a copy of the code (not the service's): set -a; . <agent-server>/.env; set +a, then
python <copy>/tools/live_driver.py ... (the copy's own modules are imported first)."""
import asyncio
import json
import os
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import AGENT_TOKEN, CA_FILE, EXECUTOR_VERSION, RELAY_URL  # noqa: E402
from executor.actions import Actions  # noqa: E402
from executor.device import Device, DeviceChannel  # noqa: E402
from executor.protocol import parse_operation  # noqa: E402
from relay_client import RelayClient  # noqa: E402


async def main(spec_path: str, outdir: str) -> None:
    spec = json.load(open(spec_path, encoding="utf-8"))
    os.makedirs(outdir, exist_ok=True)
    relay = RelayClient(RELAY_URL, AGENT_TOKEN, CA_FILE)
    pump = asyncio.create_task(relay.run_forever())
    for _ in range(100):
        if relay.connected:
            break
        await asyncio.sleep(0.2)
    device = Device(DeviceChannel(relay, spec["device"]))
    actions = Actions(device)
    print(f"linux-agent {EXECUTOR_VERSION}, device {spec['device']}")
    await device.screenshot()
    only = set(sys.argv[3].split(",")) if len(sys.argv) > 3 else None
    session_id = str(uuid.uuid4())
    forms = {}                                    # scan name -> form

    def comp_at(form, x, y):
        hits = [c for c in form["components"] if c["box"][0] <= x < c["box"][0] + c["box"][2]
                and c["box"][1] <= y < c["box"][1] + c["box"][3]]
        return min(hits, key=lambda c: c["box"][2] * c["box"][3]) if hits else None

    def save(name, data):
        if data:
            ext = "jpg" if data[:2] == bytes([0xFF, 0xD8]) else "png"
            with open(os.path.join(outdir, f"{name}.{ext}"), "wb") as f:
                f.write(data)
    for i, item in enumerate(spec["ops"], 1):
        if only and item["name"] not in only:
            continue
        if "raw_click" in item:                      # test set-up: a plain device click
            device.begin("setup")
            await device.click(*item["raw_click"])
            await asyncio.sleep(1.0)
            print(f"\n### {i} {item['name']}: raw click {item['raw_click']}")
            continue
        msg = {"type": "operation", "v": 2, "id": str(uuid.uuid4()), "session_id": session_id,
               "seq": i, "total": len(spec["ops"]), "timeout_s": 90, "capture": "after"}
        msg.update(json.loads(json.dumps(item["op"])))
        if "component" in item:
            ref = item["component"]
            form = forms.get(ref["scan"])
            comp = comp_at(form, *ref["at"]) if form else None
            if comp is None:
                print(f"\n### {i} {item['name']}: no box at {ref['at']} in {ref['scan']}")
                continue
            msg["target"]["component"] = {"map_id": form["map_id"], "id": comp["id"],
                                          "box": comp["box"]}
            also = [comp_at(form, *p) for p in item.get("also_at", [])]
            if also:
                msg.setdefault("options", {})["also_shoot"] = [c["id"] for c in also if c]
            print(f"   box {comp['id']} {comp['shape']} {comp['box']}")
        if "map_of" in item and item["map_of"] in forms:
            msg.setdefault("options", {})["map_id"] = forms[item["map_of"]]["map_id"]
        t = time.time()
        out = await actions.run(parse_operation(msg), spec["allowed"])
        keep = {k: getattr(out, k) for k in ("status", "error", "window", "window_source",
                                             "window_entry", "read_back", "read_back_source",
                                             "confidence", "point", "dialogs", "form_changed",
                                             "changed_box")}
        keep["touched"] = device.touched
        if out.form is not None:
            forms[item["name"]] = out.form
            form = out.form
            shapes = {}
            for c in form["components"]:
                shapes[c["shape"]] = shapes.get(c["shape"], 0) + 1
            keep["form"] = {"map_id": form["map_id"], "fingerprint": form["fingerprint"],
                            "window_box": form["window_box"],
                            "window_box_source": form.get("window_box_source"),
                            "components": len(form["components"]), "shapes": shapes,
                            "grids": [{"rows": len(g["rows"]), "header_cells": len(g["header"]["cells"]),
                                       "scroll": g["scroll"]} for g in form["grids"]]}
            with open(os.path.join(outdir, f"{i:02d}_{item['name']}_form.json"), "w",
                      encoding="utf-8") as f:
                json.dump(form, f, ensure_ascii=False, indent=1)
            save(f"{i:02d}_{item['name']}_client", out.form_png)
            try:
                import formscan
                from executor.formmap import FormMap  # noqa: F401
                comps = [formscan.Component(c["shape"], tuple(c["box"]), c.get("row", 0), c["id"])
                         for c in form["components"]]
                scan = formscan.Scan(comps, form["grids"], form["fingerprint"], (0, 0))
                save(f"{i:02d}_{item['name']}_debug", formscan.debug_image(out.form_png, scan))
            except Exception as e:  # noqa: BLE001
                print(f"debug image: {e}")
        for key in ("field_png", "form_changed", "changed_box", "also_missing"):
            val = getattr(out, key)
            if key == "field_png":
                keep["field_shot"] = bool(val)
                save(f"{i:02d}_{item['name']}_field", val)
            elif val not in (None, []):
                keep[key] = val
        for ident, data in (out.also_pngs or {}).items():
            save(f"{i:02d}_{item['name']}_also_{ident}", data)
        keep["seconds"] = round(time.time() - t, 1)
        print(f"\n### {i} {item['name']}\n" + json.dumps(keep, ensure_ascii=False, indent=1))
        if out.frame_after:
            ext = "jpg" if out.frame_after[:2] == b"\xff\xd8" else "png"
            with open(os.path.join(outdir, f"{i:02d}_{item['name']}.{ext}"), "wb") as f:
                f.write(out.frame_after)
        sys.stdout.flush()
    pump.cancel()


asyncio.run(main(sys.argv[1], sys.argv[2]))
