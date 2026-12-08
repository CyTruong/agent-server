"""region_kind (2026-12-07): what one box found by formscan IS, said by the vision
model (the skill prompts/region_kind.yaml). One call per box, two pictures of the
same place - as it is, and with the box outlined in red.

Pure functions (no I/O but reading the skill file): the pictures, the prompt, the
answer parsed, and whether it agrees with formscan's shape. Used by executor/roles.py
(scan_form, in the background) and tools/region_kind_bench.py (accuracy)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

SKILL_PATH = Path(__file__).resolve().parent / "prompts" / "region_kind.yaml"

# formscan's shape in the skill's words (the pixels' own answer)
SHAPE_KIND = {"raised_button": "button", "input_box": "text_input", "dropdown": "dropdown",
              "small_square": "checkbox", "radio": "option_button", "filled_block": "label",
              "text_run": "label", "grid_cell": "table_cell"}
# answers counted as the same when comparing with the pixels: both are ticked/chosen
# (the pixels cannot tell a round radio from a Windows 11 check box reliably)
SAME = {"checkbox": "toggle", "option_button": "toggle"}


@lru_cache(maxsize=4)
def load_skill(path: str = str(SKILL_PATH)) -> dict:
    import yaml
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def prompt_of(skill: dict) -> str:
    kinds = "\n".join(f"  - {k}: {v}" for k, v in skill["kinds"].items())
    return skill["prompt"].format(kinds=kinds)


def pictures(img, box, crop: dict) -> tuple:
    """(plain, marked) PNG bytes of `box` (x, y, w, h) on `img` (BGR) with
    crop.context_px around it, enlarged crop.zoom times (more for a small part)."""
    import cv2
    h_img, w_img = img.shape[:2]
    x, y, w, h = (int(v) for v in box)
    c = crop["context_px"]
    x0, y0 = max(0, x - c), max(0, y - c)
    x1, y1 = min(w_img, x + w + c), min(h_img, y + h + c)
    part = img[y0:y1, x0:x1]
    z = max(crop["zoom"], crop.get("min_side", 0) / max(1, min(part.shape[:2])))
    big = cv2.resize(part, None, fx=z, fy=z, interpolation=cv2.INTER_CUBIC)
    m = crop["mark"]
    g, t = m["gap"], m["thickness"]
    marked = big.copy()
    p0 = (round((x - x0) * z) - g - t // 2, round((y - y0) * z) - g - t // 2)
    p1 = (round((x + w - x0) * z) + g + t // 2 - 1, round((y + h - y0) * z) + g + t // 2 - 1)
    cv2.rectangle(marked, p0, p1, tuple(int(v) for v in m["color_bgr"]), t)
    return cv2.imencode(".png", big)[1].tobytes(), cv2.imencode(".png", marked)[1].tobytes()


def parse(text: str | None, kinds=None) -> dict:
    """{"kind", "checked", "enabled"} of the model's answer; kind None when it is not
    one of `kinds` (or no JSON at all)."""
    text = text or ""
    raw = text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    kind = data.get("kind")
    if not isinstance(kind, str) or (kinds is not None and kind not in kinds):
        kind = None

    def flag(v):
        return v if isinstance(v, bool) else None
    return {"kind": kind, "checked": flag(data.get("checked")), "enabled": flag(data.get("enabled"))}


def pixel_kind(shape: str, inner=()) -> str | None:
    """formscan's shape in the skill's words (a light box with a calendar button: a
    date)."""
    kind = SHAPE_KIND.get(shape)
    if kind == "text_input" and "calendar_button" in (inner or ()):
        kind = "date_input"
    return kind


def agrees(kind: str | None, shape: str, inner=()) -> bool:
    """The model's kind says what the pixels said."""
    base = pixel_kind(shape, inner)
    if kind is None or base is None:
        return False
    return kind == base or (kind in SAME and SAME.get(kind) == SAME.get(base))
