"""All environment-driven settings. Import this first: it loads .env."""
import os
import socket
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
# Machine keys (machine_key) of the paired devices. A secret: written 0600.
EXECUTOR_KEYS = os.environ.get("EXECUTOR_KEYS", str(HERE / "executor_keys.json"))
EXECUTOR_VERSION = "0.6.5"
# `hello.group`: the machines of one linux-agent share its GPU, so AgentOffice runs one
# run at a time per group. Default: this host's name (same for every paired device).
EXECUTOR_GROUP = (os.environ.get("EXECUTOR_GROUP", "").strip() or socket.gethostname())[:128]


def parse_apps(value: str) -> dict:
    """MO_APP "notepad.exe=notepad; ECUS5VNACCS.exe=\"C:\\ECUS5\\ECUS5VNACCS.exe\"" ->
    {"notepad.exe": "notepad", ...}: the .exe name (lower case) -> what is typed into
    Windows' Run box (Win+R) to start it. Entries that are not "<name>.exe=<command>",
    or whose command holds a line break or is over 200 characters, are dropped."""
    out = {}
    for part in (value or "").split(";"):
        name, sep, command = part.partition("=")
        name, command = name.strip().lower(), command.strip()
        if (sep and name.endswith(".exe") and 0 < len(command) <= 200
                and "\n" not in command and "\r" not in command):
            out[name] = command
    return out


# mo_cua_so: programs this machine may START with Win+R when no window of them is open.
# Set HERE, never sent by AgentOffice (it only names the .exe in tien_trinh): the Run
# box runs any command, so what is typed comes from this list alone. Empty = never start.
MO_APP = parse_apps(os.environ.get("MO_APP", "notepad.exe=notepad"))
# Typing: the device types text key by key; how Vietnamese becomes keys (Telex / VNI /
# none) is set on the DEVICE's web page ("Kiểu gõ"), not here.

# --- models (Ollama) ------------------------------------------------------------
# ONE vision model reads text (labels, values, window titles, dialogs) AND points
# at elements. It can be the model AgentOffice already keeps loaded: Ollama
# reloads a model when a call asks for another num_ctx, so every call here uses
# exactly OLLAMA_NUM_CTX (and think=false) - set both to what AgentOffice uses.
MODEL = os.environ.get("OLLAMA_MODEL", "qwen3.5:9b")
LLM_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT", "180"))
NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))
# Width the screenshot is enlarged to when the model names the window in front (the
# PC sends 1280x720; 0 = as sent). 1920: 4/4 vs 3/4 on the reports' screens, +2.6 s.
WINDOW_READ_W = int(os.environ.get("WINDOW_READ_W", "1920"))


def ollama_url(value: str, default_port: int = 11434) -> str:
    """'192.168.1.50' / '192.168.1.50:11434' / 'http://gpu-box:11434' -> a full URL."""
    value = value.strip().rstrip("/")
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    scheme, rest = value.split("://", 1)
    host = rest.split("/", 1)[0]
    if ":" not in host.split("]")[-1]:      # no port given (IPv6 literals in [...])
        rest = host + f":{default_port}" + rest[len(host):]
    return f"{scheme}://{rest}"


OLLAMA_HOST = ollama_url(os.environ.get("OLLAMA_HOST", "")) or "http://localhost:11434"
# Optional separate pointing model (e.g. UI-TARS), best on ANOTHER GPU machine:
# GROUND_HOST = its Ollama (IP, IP:port or URL). Empty GROUND_HOST = OLLAMA_HOST;
# empty GROUND_MODEL = MODEL. A second model on the shared 12 GB GPU evicts
# AgentOffice's model on every swap.
GROUND_HOST = ollama_url(os.environ.get("GROUND_HOST", "")) or OLLAMA_HOST
GROUND_MODEL = os.environ.get("GROUND_MODEL", "").strip() or MODEL
GROUND_SHARED = GROUND_MODEL == MODEL and GROUND_HOST == OLLAMA_HOST
# Prompt + answer format: 'tars' = click(start_box='(x,y)'), 'qwen' = {"point_2d"}.
GROUND_STYLE = os.environ.get("GROUND_STYLE", "auto").strip().lower()
if GROUND_STYLE not in ("tars", "qwen"):
    GROUND_STYLE = "tars" if "tars" in GROUND_MODEL.lower() else "qwen"
GROUND_IS_TARS = GROUND_STYLE == "tars"
# Same model on the same Ollama: same num_ctx, or Ollama reloads it.
GROUND_NUM_CTX = (NUM_CTX if GROUND_SHARED
                  else int(os.environ.get("GROUND_NUM_CTX", "4096")))
# Includes loading the model the first time and the network to GROUND_HOST.
GROUND_TIMEOUT = float(os.environ.get("GROUND_TIMEOUT", "90"))
# Longest side of the screenshot sent for pointing (fewer image tokens).
GROUND_MAX_SIDE = int(os.environ.get("GROUND_MAX_SIDE", "1288"))
GROUND_FULLRES = _flag("GROUND_FULLRES", "false")
# How the model gives coordinates: 'norm1000' = 0..1000 of the image (Qwen-VL),
# 'image' = pixels of the sent image (UI-TARS-1.5), 'auto' = by GROUND_STYLE.
GROUND_COORD = os.environ.get("GROUND_COORD", "auto").lower()
if GROUND_COORD == "auto":
    GROUND_COORD = "image" if GROUND_IS_TARS else "norm1000"

# --- debugging --------------------------------------------------------------------
# Screenshots hold business data and the protocol says the machine keeps none,
# so saving them is off unless you are debugging.
SAVE_IMAGES = _flag("SAVE_IMAGES", "false")
# scan_form: what each box IS, said by the vision model in the background and kept per
# screen (executor/roles.py, prompts/region_kind.yaml; 0.6.4). Box positions and kinds
# only - never text or pictures.
ROLE_KIND = _flag("ROLE_KIND", "true")
ROLES_DIR = os.environ.get("ROLES_DIR", str(HERE / "data" / "roles"))
IMAGE_DIR = os.environ.get("IMAGE_DIR", "debug_images")
DEBUG = _flag("AGENT_DEBUG", "false")

# Device calls that reach the software (a click, key, wheel or paste): once one
# has been sent, the action counts as `da_tac_dong` and is never repeated.
INPUT_TOOLS = frozenset({"click", "scroll", "type", "key", "hotkey"})
