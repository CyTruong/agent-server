"""AgentOffice over HTTPS: pairing a machine (§2.1) and uploading screenshots (§6).
Blocking stdlib calls, run in a thread by the async callers."""
from __future__ import annotations

import asyncio
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid

from agent_log import log
from config import EXECUTOR_VERSION
from imaging import image_mime

IMAGE_MAX = 3 * 1024 * 1024
UPLOAD_RETRIES = 2      # "đã thử lại 2 lần"
HTTP_TIMEOUT = 20


def api_base(entry: dict) -> str:
    """https://host[:port] of the server a machine was paired with."""
    if entry.get("server"):
        return entry["server"].rstrip("/")
    parts = urllib.parse.urlsplit(entry["ws_url"])
    scheme = {"wss": "https", "ws": "http"}.get(parts.scheme, parts.scheme)
    return f"{scheme}://{parts.netloc}"


def _open(req: urllib.request.Request, ctx: ssl.SSLContext | None) -> dict:
    kwargs = {"timeout": HTTP_TIMEOUT}
    if req.full_url.startswith("https://"):
        kwargs["context"] = ctx or ssl.create_default_context()
    with urllib.request.urlopen(req, **kwargs) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def pair(server: str, pair_code: str, machine_name: str, ctx: ssl.SSLContext | None = None) -> dict:
    """POST /api/v1/executors/pair. Returns {machine_id, machine_key, ws_url}."""
    body = json.dumps({"pair_code": pair_code, "machine_name": machine_name,
                       "version": EXECUTOR_VERSION}).encode("utf-8")
    req = urllib.request.Request(f"{server.rstrip('/')}/api/v1/executors/pair", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        answer = _open(req, ctx)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"ghép máy thất bại: HTTP {e.code} {detail}") from None
    missing = [k for k in ("machine_id", "machine_key", "ws_url") if not answer.get(k)]
    if missing:
        raise RuntimeError(f"câu trả lời ghép máy thiếu {missing}")
    return answer


def _multipart(field: str, filename: str, mime: str, data: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode("ascii")
    return head + data + f"\r\n--{boundary}--\r\n".encode("ascii"), boundary


def upload_image_sync(entry: dict, ctx: ssl.SSLContext | None, session_id: str, op_id: str,
                      role: str, data: bytes) -> str:
    """POST /api/v1/executors/screenshots?session_id=&operation_id=&role=before|after,
    multipart field "file". Returns the screenshot_id."""
    if len(data) > IMAGE_MAX:
        raise ValueError(f"ảnh {len(data)} byte vượt 3 MB")
    mime = image_mime(data)
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(mime, "bin")
    body, boundary = _multipart("file", f"{role}.{ext}", mime, data)
    query = urllib.parse.urlencode({"session_id": session_id, "operation_id": op_id, "role": role})
    req = urllib.request.Request(
        f"{api_base(entry)}/api/v1/executors/screenshots?{query}", data=body, method="POST",
        headers={"Authorization": f"Bearer {entry['machine_key']}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}"})
    shot_id = _open(req, ctx).get("screenshot_id")
    if not shot_id:
        raise RuntimeError("server không trả screenshot_id")
    return str(shot_id)


def uploader(entry: dict, ctx: ssl.SSLContext | None):
    """Async upload(session_id, op_id, role, data) -> screenshot_id, retried twice."""
    async def upload(session_id: str, op_id: str, role: str, data: bytes) -> str:
        last = None
        for attempt in range(UPLOAD_RETRIES + 1):
            try:
                return await asyncio.to_thread(upload_image_sync, entry, ctx, session_id, op_id,
                                               role, data)
            except ValueError:
                raise
            except Exception as e:  # noqa: BLE001
                last = e
                log(f"tải ảnh '{role}' lỗi (lần {attempt + 1}): {type(e).__name__}")
                await asyncio.sleep(1 + attempt)
        raise RuntimeError(f"tải ảnh thất bại: {type(last).__name__}: {last}")
    return upload
