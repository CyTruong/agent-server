"""Machine keys of the paired devices, one JSON file:

    {"devices": {"<device_id>": {"may_id", "khoa_may", "ws_url", "server",
                                 "ten_may", "paired_at"}}}

The protocol asks for the Windows secret store; this executor runs on Linux, so
the file is written owner-only (0600). Never log `khoa_may`.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


DEVICE_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


class KeyStore:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)

    def devices(self) -> dict:
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        devices = data.get("devices") if isinstance(data, dict) else None
        return devices if isinstance(devices, dict) else {}

    def _write(self, devices: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"devices": devices}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def add(self, device_id: str, answer: dict, server: str, ten_may: str) -> dict:
        if not device_id or not set(device_id) <= DEVICE_ID_CHARS or len(device_id) > 32:
            raise ValueError("device_id chỉ gồm chữ, số, - và _ (tối đa 32), như trong relay")
        devices = self.devices()
        for other, entry in devices.items():
            if other != device_id and entry.get("may_id") == answer["may_id"]:
                raise ValueError(f"may_id này đã gắn với thiết bị '{other}'")
        devices[device_id] = {"may_id": answer["may_id"], "khoa_may": answer["khoa_may"],
                              "ws_url": answer["ws_url"], "server": server.rstrip("/"),
                              "ten_may": ten_may, "paired_at": int(time.time())}
        self._write(devices)
        return devices[device_id]

    def remove(self, device_id: str) -> bool:
        devices = self.devices()
        if device_id not in devices:
            return False
        del devices[device_id]
        self._write(devices)
        return True
