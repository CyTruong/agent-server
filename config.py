"""All environment-driven settings. Import this first: it loads .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).lower() in ("1", "true", "yes")


HERE = Path(__file__).resolve().parent

# --- relay (ESP32 devices) ----------------------------------------------------
RELAY_URL = os.environ.get("RELAY_URL", "")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")
CA_FILE = os.environ.get("CA_FILE", "certs/ca.pem")
# One device_call (device -> PC -> result). The firmware gives up after 8 s.
DEVICE_TIMEOUT = float(os.environ.get("DEVICE_CALL_TIMEOUT", "10"))
# Screenshots have no side effect, so they are retried this many extra times.
MAX_RETRIES = int(os.environ.get("MAX_RETRIES_PER_TOOL", "2"))

# --- AgentOffice ----------------------------------------------------------------
# Server used by `python agent.py pair ...` (https://... ; the pairing answer
# gives the WebSocket URL). Images are uploaded to the same server.
OFFICE_URL = os.environ.get("OFFICE_URL", "")
# Private CA for AgentOffice; empty = the system trust store (public cert,
# Tailscale HTTPS).
OFFICE_CA_FILE = os.environ.get("OFFICE_CA_FILE", "")
# Machine keys (khoa_may) of the paired devices. A secret: written 0600.
EXECUTOR_KEYS = os.environ.get("EXECUTOR_KEYS", str(HERE / "executor_keys.json"))
EXECUTOR_VERSION = "0.1.0"

# --- models (Ollama) ------------------------------------------------------------
# ONE vision model reads text (labels, values, window titles, dialogs) AND points
# at elements. It can be the model AgentOffice already keeps loaded: Ollama
# reloads a model when a call asks for another num_ctx, so every call here uses
# exactly OLLAMA_NUM_CTX (and think=false) - set both to what AgentOffice uses.
MODEL = os.environ.get("OLLAMA_MODEL", "qwen3.5:9b")
LLM_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT", "180"))
NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))
# Optional separate pointing model (e.g. UI-TARS). Empty = MODEL: nothing to swap.
# A separate model on a 12 GB GPU evicts MODEL on every swap (slow, and it makes
# AgentOffice reload too).
GROUND_MODEL = os.environ.get("GROUND_MODEL", "").strip() or MODEL
GROUND_IS_TARS = "tars" in GROUND_MODEL.lower()
GROUND_NUM_CTX = (NUM_CTX if GROUND_MODEL == MODEL
                  else int(os.environ.get("GROUND_NUM_CTX", "4096")))
GROUND_TIMEOUT = float(os.environ.get("GROUND_TIMEOUT", "90"))
# Longest side of the screenshot sent for pointing (fewer image tokens).
GROUND_MAX_SIDE = int(os.environ.get("GROUND_MAX_SIDE", "1288"))
GROUND_FULLRES = _flag("GROUND_FULLRES", "false")
# How the model gives coordinates: 'norm1000' = 0..1000 of the image (Qwen-VL),
# 'image' = pixels of the sent image (UI-TARS-1.5), 'auto' = by model family.
GROUND_COORD = os.environ.get("GROUND_COORD", "auto").lower()
if GROUND_COORD == "auto":
    GROUND_COORD = "image" if GROUND_IS_TARS else "norm1000"

# --- debugging --------------------------------------------------------------------
# Screenshots hold business data and the protocol says the machine keeps none,
# so saving them is off unless you are debugging.
SAVE_IMAGES = _flag("SAVE_IMAGES", "false")
IMAGE_DIR = os.environ.get("IMAGE_DIR", "debug_images")
DEBUG = _flag("AGENT_DEBUG", "false")

# Device calls that reach the software (a click, key, wheel or paste): once one
# has been sent, the action counts as `da_tac_dong` and is never repeated.
INPUT_TOOLS = frozenset({"click", "scroll", "type", "key", "hotkey"})
