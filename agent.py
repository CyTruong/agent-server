"""Executor for AgentOffice: carries out its actions on PCs driven by Momo devices.

    AgentOffice ──WSS (one per machine)──► this agent ──relay WSS──► ESP32 ──► PC
                                             │
                                             └─ Ollama: one vision model (where + read)

AgentOffice decides what to do; this agent does ONE action at a time (nhap, chon,
tick, bam, phim, doc, cho, chup) and reports what it saw. Protocol:
docs/EXECUTOR_PROTOCOL.md. Settings: .env.example.

    python agent.py                               run every paired device
    python agent.py pair <device_id> <ma_ghep> [--ten TEN] [--server URL]
    python agent.py list
    python agent.py unpair <device_id>
"""
import argparse
import asyncio
import ssl
import sys

from config import (
    AGENT_TOKEN,
    CA_FILE,
    EXECUTOR_KEYS,
    GROUND_MODEL,
    MODEL,
    NUM_CTX,
    OFFICE_CA_FILE,
    OFFICE_URL,
    RELAY_URL,
)
from executor.keystore import KeyStore


def office_ssl() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=OFFICE_CA_FILE or None)


def cmd_run(store: KeyStore) -> None:
    from executor.hub import ExecutorHub
    from relay_client import RelayClient

    if not RELAY_URL or not AGENT_TOKEN:
        raise SystemExit("Thiếu RELAY_URL hoặc AGENT_TOKEN trong .env")
    devices = store.devices()
    if not devices:
        raise SystemExit("Chưa ghép máy nào: python agent.py pair <device_id> <ma_ghep>")

    async def main():
        hub = ExecutorHub(RelayClient(RELAY_URL, AGENT_TOKEN, CA_FILE), devices, office_ssl())
        print(f"[agent] relay={RELAY_URL} | đọc chữ: {MODEL} | định vị: {GROUND_MODEL} (ctx {NUM_CTX})")
        for device_id, entry in devices.items():
            print(f"[agent] máy '{device_id}' -> may_id {entry['may_id']} ({entry['ws_url']})")
        await hub.run()

    asyncio.run(main())


def cmd_pair(store: KeyStore, args) -> None:
    from executor.office_http import pair

    server = args.server or OFFICE_URL
    if not server:
        raise SystemExit("Cần --server https://... hoặc OFFICE_URL trong .env")
    answer = pair(server, args.ma_ghep, args.ten or args.device_id, office_ssl())
    entry = store.add(args.device_id, answer, server, args.ten or args.device_id)
    print(f"Đã ghép '{args.device_id}': may_id {entry['may_id']}, ws {entry['ws_url']}")
    print(f"Khoá máy lưu ở {store.path} (chỉ chủ sở hữu đọc được).")


def cmd_list(store: KeyStore) -> None:
    devices = store.devices()
    if not devices:
        print("Chưa ghép máy nào.")
    for device_id, entry in devices.items():
        print(f"{device_id}\tmay_id={entry['may_id']}\tten={entry.get('ten_may', '')}\t"
              f"ws={entry['ws_url']}")


def main(argv=None) -> None:
    for stream in (sys.stdout, sys.stderr):   # Vietnamese on a non-UTF-8 console
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("run", help="chạy (mặc định)")
    p = sub.add_parser("pair", help="ghép một thiết bị với AgentOffice bằng mã ghép")
    p.add_argument("device_id", help="id của thiết bị trong relay (DEVICES=id:token)")
    p.add_argument("ma_ghep", help="mã ghép 8 ký tự tạo trên trang 'Máy thực thi'")
    p.add_argument("--ten", help="tên máy hiện trên AgentOffice (mặc định = device_id)")
    p.add_argument("--server", help="https://... của AgentOffice (mặc định OFFICE_URL)")
    sub.add_parser("list", help="liệt kê các máy đã ghép")
    p = sub.add_parser("unpair", help="xoá khoá của một máy (thu hồi trên web nữa)")
    p.add_argument("device_id")
    args = parser.parse_args(argv)
    store = KeyStore(EXECUTOR_KEYS)
    if args.cmd in (None, "run"):
        cmd_run(store)
    elif args.cmd == "pair":
        cmd_pair(store, args)
    elif args.cmd == "list":
        cmd_list(store)
    elif args.cmd == "unpair":
        print("Đã xoá." if store.remove(args.device_id) else "Không có máy này.")


if __name__ == "__main__":
    main(sys.argv[1:])
