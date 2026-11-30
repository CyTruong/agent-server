"""Wires one relay connection (all ESP32 devices) to one AgentOffice link per
paired machine. Each device has its own Device, Session and OfficeClient, so
machines never share screenshots, runs or results."""
from __future__ import annotations

import asyncio
import ssl

import agent_log
from agent_log import log
from relay_client import RelayClient

from .device import Device, DeviceChannel
from .office_client import OfficeClient
from .office_http import uploader
from .session import Session

NOT_CHAT = ("Máy này đang ở chế độ máy thực thi AgentOffice: thao tác do AgentOffice gửi, "
            "không nhận lệnh chat. Phím dừng khẩn cấp: phím D trên thiết bị.")
NOT_PAIRED = ("Thiết bị chưa được ghép với AgentOffice. Trên máy Linux chạy: "
              "python agent.py pair <device_id> <mã ghép>")


class ExecutorHub:
    def __init__(self, relay: RelayClient, devices: dict, office_ssl: ssl.SSLContext | None):
        self.relay = relay
        self.sessions: dict[str, Session] = {}
        self.clients: list[OfficeClient] = []
        for device_id, entry in devices.items():
            device = Device(DeviceChannel(relay, device_id))
            session = Session(device, uploader=uploader(entry, office_ssl))
            self.sessions[device_id] = session
            self.clients.append(OfficeClient(entry, session, office_ssl))
        relay.on_chat = self.on_chat
        relay.on_cancel = self.on_cancel

    async def run(self) -> None:
        tasks = [asyncio.create_task(self.relay.run_forever())]
        tasks += [asyncio.create_task(client.run()) for client in self.clients]
        await asyncio.gather(*tasks)

    async def on_chat(self, msg: dict) -> None:
        device_id = str(msg.get("device_id") or "")
        text = NOT_CHAT if device_id in self.sessions else NOT_PAIRED
        await self.relay.send_ui({"type": "error", "task_id": msg.get("task_id", ""),
                                  "error": text, "device_id": device_id})

    async def on_cancel(self, msg: dict) -> None:
        """Stop on the device page or the emergency-stop key: the observer stops the run."""
        device_id = str(msg.get("device_id") or "")
        session = self.sessions.get(device_id)
        if session is None:
            log(f"cancel từ thiết bị chưa ghép '{device_id}'")
            return
        agent_log.set_tag(device_id)
        await session.observer_stop(str(msg.get("source") or ""))
