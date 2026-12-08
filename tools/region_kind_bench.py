"""How well the vision model names a region of a window (prompts/region_kind.yaml).

  python tools/region_kind_bench.py prepare OUT     # crops + manifest (needs cv2, formscan)
  python tools/region_kind_bench.py ask OUT [HOST]  # asks the model, writes OUT/answers.jsonl
  python tools/region_kind_bench.py score OUT       # against tests/fixtures/region_kind_truth.yaml

Each region: one call, two pictures (as it is / outlined in red). `ask` needs only the
standard library + PyYAML, so it runs where the model is. No screenshot leaves the
machine it runs on except to that model."""
from __future__ import annotations

import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent
SKILL = HERE / "prompts" / "region_kind.yaml"
TRUTH = HERE / "tests" / "fixtures" / "region_kind_truth.yaml"
FIX = HERE / "tests" / "fixtures"


sys.path.insert(0, str(HERE))
from region_kind import SHAPE_KIND, pictures, prompt_of  # noqa: E402


def load_skill(path: Path = SKILL) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def prepare(out: Path, truth_path: Path = TRUTH, fix: Path = FIX) -> None:
    import cv2
    sys.path.insert(0, str(HERE))
    import formscan as F
    skill, truth = load_skill(), yaml.safe_load(truth_path.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "region_kind.yaml").write_text(SKILL.read_text(encoding="utf-8"), encoding="utf-8")
    rows = []
    for name, labels in truth.items():
        img = cv2.imread(str(fix / name))
        scan = F.detect(img)
        by_id = {c.id: c for c in scan.components}
        items = [(k, by_id.get(int(k))) for k in labels if k != "cells"]
        for point in (labels.get("cells") or {}):
            px, py = (int(v) for v in point.split(","))
            hit = [c for c in scan.components if c.shape == "grid_cell"
                   and c.box[0] <= px < c.box[0] + c.box[2] and c.box[1] <= py < c.box[1] + c.box[3]]
            items.append((point, min(hit, key=lambda c: c.box[2] * c.box[3]) if hit else None))
        for key, comp in items:
            if comp is None:
                print("not found:", name, key)
                continue
            plain, marked = pictures(img, comp.box, skill["crop"])
            stem = f"{Path(name).stem}_{str(key).replace(',', '-')}"
            (out / f"{stem}_a.png").write_bytes(plain)
            (out / f"{stem}_b.png").write_bytes(marked)
            rows.append({"fixture": name, "key": str(key), "stem": stem, "shape": comp.shape,
                         "look": comp.look, "inner": comp.inner, "box": list(comp.box)})
    (out / "manifest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(rows), "regions ->", out)


def ask(out: Path, host: str = "http://127.0.0.1:11435") -> None:
    skill = load_skill(out / "region_kind.yaml")
    prompt = prompt_of(skill)
    rows = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    done = set()
    answers = out / "answers.jsonl"
    if answers.exists():
        done = {json.loads(line)["stem"] for line in answers.read_text(encoding="utf-8").splitlines()}
    with answers.open("a", encoding="utf-8") as f:
        for i, r in enumerate(rows):
            if r["stem"] in done:
                continue
            imgs = [base64.b64encode((out / f"{r['stem']}_{s}.png").read_bytes()).decode()
                    for s in ("a", "b")]
            body = {"model": skill["model"]["name"], "think": skill["model"]["think"],
                    "stream": False, "options": skill["model"]["options"],
                    "messages": [{"role": "user", "content": prompt, "images": imgs}]}
            t = time.time()
            req = urllib.request.Request(host + "/api/chat", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            resp = json.loads(urllib.request.urlopen(req, timeout=300).read())
            text = resp["message"]["content"].strip()
            f.write(json.dumps({"stem": r["stem"], "text": text, "s": round(time.time() - t, 1),
                                "tokens": resp.get("prompt_eval_count")},
                               ensure_ascii=False) + "\n")
            f.flush()
            print(i + 1, len(rows), r["stem"], round(time.time() - t, 1), text.replace("\n", " ")[:90],
                  flush=True)


def parse(text: str) -> dict:
    from region_kind import parse as rk_parse
    return rk_parse(text)


def asked_about(r: dict) -> bool:
    """The hybrid: formscan's shape stands, the model is asked only where pixels are
    weak - a grey flat box, grey text (an icon looks the same), a filled block (a
    caption, or a selected toggle)."""
    look = r.get("look") or []
    return (r["shape"] == "filled_block" or (r["shape"] in ("input_box", "text_run")
                                             and "grey" in look))


def score(out: Path, truth_path: Path = TRUTH) -> None:
    truth = yaml.safe_load(truth_path.read_text(encoding="utf-8"))
    rows = {r["stem"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))}
    got = [json.loads(x) for x in (out / "answers.jsonl").read_text(encoding="utf-8").splitlines()]
    n = ok = base_ok = ok_strict = hybrid_ok = asked = 0
    hybrid_wrong = []
    state = [0, 0]
    enabled = [0, 0]
    secs, wrong, base_wrong = [], [], []
    for a in got:
        r = rows[a["stem"]]
        labels = truth[r["fixture"]]
        t = (labels.get("cells") or {}).get(r["key"]) if "," in r["key"] else labels[int(r["key"])]
        ans = parse(a["text"])
        kind = ans.get("kind")
        accept = {t["kind"], *(t.get("also") or [])}
        n += 1
        secs.append(a["s"])
        ok += kind in accept
        ok_strict += kind == t["kind"]
        base = SHAPE_KIND.get(r["shape"])
        if base == "text_input" and "calendar_button" in (r.get("inner") or []):
            base = "date_input"
        base_ok += base in accept
        unsure = asked_about(r)
        asked += unsure
        hybrid_ok += (kind if unsure else base) in accept
        if (kind if unsure else base) not in accept:
            hybrid_wrong.append(f"{r['stem']}: hybrid {kind if unsure else base} / truth {t['kind']}")
        if base not in accept:
            base_wrong.append(f"{r['stem']}: formscan {r['shape']}{r['look']} / truth {t['kind']}")
        if kind not in accept:
            wrong.append(f"{r['stem']}: model {kind} / truth {t['kind']} (formscan {r['shape']})")
        if "checked" in t:
            state[1] += 1
            state[0] += ans.get("checked") == t["checked"]
        if "enabled" in t:
            enabled[1] += 1
            enabled[0] += ans.get("enabled") == t["enabled"]
    print(f"regions {n}; model kind {ok}/{n} ({ok / n:.0%}), strict {ok_strict}/{n}; "
          f"formscan shape {base_ok}/{n} ({base_ok / n:.0%}); "
          f"hybrid {hybrid_ok}/{n} ({hybrid_ok / n:.0%}, model asked {asked})")
    print(f"checked {state[0]}/{state[1]}; enabled {enabled[0]}/{enabled[1]}; "
          f"time {sum(secs):.0f} s, {sum(secs) / max(1, n):.1f} s/region")
    print("model wrong:")
    for w in wrong:
        print("  ", w)
    print("hybrid wrong:")
    for w in hybrid_wrong:
        print("  ", w)
    print("formscan wrong:")
    for w in base_wrong:
        print("  ", w)


if __name__ == "__main__":
    cmd, out = sys.argv[1], Path(sys.argv[2])
    more = [Path(a) for a in sys.argv[3:]]
    {"prepare": lambda: prepare(out, *more),        # [TRUTH [FIXTURE_DIR]]
     "ask": lambda: ask(out, *sys.argv[3:4]),       # [OLLAMA_HOST]
     "score": lambda: score(out, *more)}[cmd]()     # [TRUTH]
