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


def pair(server: str, ma_ghep: str, ten_may: str, ctx: ssl.SSLContext | None = None) -> dict:
    """POST /api/v1/executors/pair. Returns {may_id, khoa_may, ws_url}."""
    body = json.dumps({"ma_ghep": ma_ghep, "ten_may": ten_may,
                       "phien_ban": EXECUTOR_VERSION}).encode("utf-8")
    req = urllib.request.Request(f"{server.rstrip('/')}/api/v1/executors/pair", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        answer = _open(req, ctx)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"ghép máy thất bại: HTTP {e.code} {detail}") from None
    missing = [k for k in ("may_id", "khoa_may", "ws_url") if not answer.get(k)]
    if missing:
        raise RuntimeError(f"câu trả lời ghép máy thiếu {missing}")
    return answer


def _multipart(field: str, filename: str, mime: str, data: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode("ascii")
    return head + data + f"\r\n--{boundary}--\r\n".encode("ascii"), boundary


def upload_image_sync(entry: dict, ctx: ssl.SSLContext | None, phien_id: str, op_id: str,
                      vai: str, data: bytes) -> str:
    if len(data) > IMAGE_MAX:
        raise ValueError(f"ảnh {len(data)} byte vượt 3 MB")
    mime = image_mime(data)
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(mime, "bin")
    body, boundary = _multipart("tep", f"{vai}.{ext}", mime, data)
    query = urllib.parse.urlencode({"phien_id": phien_id, "thao_tac_id": op_id, "vai": vai})
    req = urllib.request.Request(
        f"{api_base(entry)}/api/v1/executors/anh?{query}", data=body, method="POST",
        headers={"Authorization": f"Bearer {entry['khoa_may']}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}"})
    anh_id = _open(req, ctx).get("anh_id")
    if not anh_id:
        raise RuntimeError("server không trả anh_id")
    return str(anh_id)


def uploader(entry: dict, ctx: ssl.SSLContext | None):
    """Async upload(phien_id, op_id, vai, data) -> anh_id, retried twice."""
    async def upload(phien_id: str, op_id: str, vai: str, data: bytes) -> str:
        last = None
        for attempt in range(UPLOAD_RETRIES + 1):
            try:
                return await asyncio.to_thread(upload_image_sync, entry, ctx, phien_id, op_id,
                                               vai, data)
            except ValueError:
                raise
            except Exception as e:  # noqa: BLE001
                last = e
                log(f"tải ảnh '{vai}' lỗi (lần {attempt + 1}): {type(e).__name__}")
                await asyncio.sleep(1 + attempt)
        raise RuntimeError(f"tải ảnh thất bại: {type(last).__name__}: {last}")
    return upload
