"""Executor for AgentOffice: carries out its actions on PCs driven by Momo devices.

    AgentOffice ──WSS (one per machine)──► this agent ──relay WSS──► ESP32 ──► PC
                                             │
                                             └─ Ollama: one vision model (where + read)

AgentOffice decides what to do; this agent does ONE action at a time (nhap, chon,
tick, bam, phim, doc, cho, chup) and reports what it saw. Protocol:
docs/EXECUTOR_PROTOCOL.md. Settings: .env.example.

    python agent.py                               run every paired device
    python agent.py pair <device_id> <pair_code> [--ten TEN] [--server URL]
    python agent.py list
    python agent.py check                          models reachable + a pointing test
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
    GROUND_HOST,
    GROUND_MODEL,
    GROUND_NUM_CTX,
    GROUND_SHARED,
    GROUND_STYLE,
    LLM_PLACE,
    LLM_PROVIDER,
    MODAL_STARTUP_TEST,
    MODEL,
    NUM_CTX,
    OLLAMA_HOST,
    OFFICE_CA_FILE,
    OFFICE_URL,
    RELAY_URL,
)
from executor.keystore import KeyStore


def office_ssl() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=OFFICE_CA_FILE or None)


async def check_models() -> tuple:
    """Print which model runs where, and warn (without stopping) when an Ollama is
    unreachable or lacks its model. (reading ok, pointing ok)."""
    import llm

    if LLM_PROVIDER == "modal":
        print(f"[agent] đọc chữ: {MODEL} @ {LLM_PLACE} (OpenAI API; ảnh chụp màn hình gửi tới Modal)")
    else:
        print(f"[agent] đọc chữ: {MODEL} @ {LLM_PLACE} (ctx {NUM_CTX})")
    if GROUND_SHARED:
        print("[agent] định vị: cùng model trên")
    else:
        print(f"[agent] định vị: {GROUND_MODEL} @ {GROUND_HOST} "
              f"(kiểu {GROUND_STYLE}, ctx {GROUND_NUM_CTX})")
    reading = await llm.check(OLLAMA_HOST, MODEL)
    pointing = reading if GROUND_SHARED else await llm.check(GROUND_HOST, GROUND_MODEL)
    for problem in dict.fromkeys(filter(None, (reading, pointing))):
        print(f"[agent] CẢNH BÁO: {problem}")
    if pointing and not GROUND_SHARED and "không kết nối được" in pointing:
        print(f"[agent] -> máy định vị {GROUND_HOST} không trả lời: Ollama ở đó có chạy không, "
              "cổng có mở cho máy này không (firewall, ACL Tailscale)? Thao tác cần định vị "
              "sẽ khong_thay cho tới khi nối được (hoặc để trống GROUND_HOST/GROUND_MODEL "
              "để dùng chung model đọc chữ).")
    return reading is None, pointing is None


def sample_screen() -> tuple:
    """A 1280x720 test screen (JPEG) with a "Ghi" button at a known place:
    (image, (x0, y0, x1, y1) of the button)."""
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=22)
    except TypeError:   # Pillow < 10.1
        font = ImageFont.load_default()
    d.rectangle([0, 0, 1280, 30], fill=(0, 90, 160))
    d.text((10, 4), "To khai nhap khau", font=font, fill="white")
    for i, label in enumerate(["Ma so thue", "Ten nguoi nhap khau", "Dia chi"]):
        y = 90 + i * 60
        d.text((40, y + 6), label, font=font, fill="black")
        d.rectangle([300, y, 900, y + 36], fill="white", outline=(120, 120, 120))
    box = (820, 600, 980, 648)
    for x0, name in ((480, "Huy"), (650, "In"), (box[0], "Ghi")):
        d.rectangle([x0, 600, x0 + 160, 648], fill=(225, 225, 225), outline=(90, 90, 90))
        d.text((x0 + 60, 612), name, font=font, fill="black")
    out = BytesIO()
    im.save(out, format="JPEG", quality=90)
    return out.getvalue(), box


SAMPLE_TITLE = "To khai nhap khau"   # the title bar text of sample_screen()
READ_TEST_PROMPT = ("Read the text in the blue title bar at the very top of the image. "
                    "Answer with that text only, nothing else.")


async def model_selftest(tag: str = "[check]") -> bool:
    """One reading and one pointing call on sample_screen() (made up: no business data,
    so its answers may be printed). True when both are right."""
    import time

    from grounding import GroundingMixin

    class Probe(GroundingMixin):
        device_id, task_id = "check", "check"

        def __init__(self, frame):
            self.raw_frame, self.scr_w, self.scr_h = frame, 1280, 720

    frame, (x0, y0, x1, y1) = sample_screen()
    probe = Probe(frame)
    started = time.monotonic()
    text = await probe.ask([frame], READ_TEST_PROMPT)
    took = time.monotonic() - started
    read_ok = bool(text) and SAMPLE_TITLE.lower() in " ".join(text.lower().split())
    if read_ok:
        print(f"{tag} đọc chữ thử: OK, đọc được '{SAMPLE_TITLE}' ({took:.1f} s, gồm cả nạp "
              "model nếu là lần đầu)")
    else:
        got = (f"trả lời '{' '.join(text.split())[:60]}'" if text else
               "không trả lời (xem log 'model đọc ảnh lỗi' ở trên)")
        print(f"{tag} đọc chữ thử: SAI, chờ '{SAMPLE_TITLE}', model {got} ({took:.1f} s)")

    started = time.monotonic()
    point = await probe.ground("nút Ghi", keywords=["Ghi"])
    took = time.monotonic() - started
    point_ok = bool(point) and x0 <= point[0] <= x1 and y0 <= point[1] <= y1
    if point_ok:
        print(f"{tag} định vị thử: OK, điểm {point} nằm trong nút Ghi {x0, y0, x1, y1} "
              f"({took:.1f} s)")
    else:
        hint = ("model không trả điểm nào: xem log 'định vị:' ở trên, GROUND_MODEL và "
                "GROUND_STYLE (tars / qwen)" if point is None else
                "điểm lệch theo tỉ lệ (vd. luôn dồn về góc trên trái): đổi GROUND_COORD "
                "(image <-> norm1000)")
        print(f"{tag} định vị thử: SAI, điểm {point}, nút Ghi ở {x0, y0, x1, y1} "
              f"({took:.1f} s). Gợi ý: {hint}.")
    return read_ok and point_ok


async def modal_startup_test() -> bool:
    """agent.py run with LLM_PROVIDER=modal: the self-test in the background, so the
    machines connect to AgentOffice at once while a cold Modal container loads."""
    print(f"[modal] gọi thử {MODEL} trên ảnh mẫu (máy Modal nguội thì chờ nạp model)...")
    try:
        ok = await model_selftest("[modal]")
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - never stops the agent
        print(f"[modal] gọi thử lỗi: {type(e).__name__}: {str(e)[:160]}")
        ok = False
    print("[modal] gọi thử: OK - Modal sẵn sàng" if ok else
          "[modal] CẢNH BÁO: gọi thử Modal KHÔNG đạt - thao tác cần model sẽ lỗi/sai; xem các "
          "dòng [modal] ở trên (MODAL_URL, MODAL_MODEL, token, GROUND_COORD)")
    return ok


def cmd_check() -> None:
    """Models reachable, then one reading and one pointing test on a sample screen."""

    async def main():
        reading_ok, pointing_ok = await check_models()
        if not pointing_ok:
            print("[check] bỏ qua định vị thử: model định vị chưa sẵn sàng (xem CẢNH BÁO ở trên).")
            raise SystemExit(1)
        ok = await model_selftest("[check]")
        raise SystemExit(0 if ok and reading_ok else 1)

    asyncio.run(main())


def cmd_run(store: KeyStore) -> None:
    from executor.hub import ExecutorHub
    from relay_client import RelayClient

    if not RELAY_URL or not AGENT_TOKEN:
        raise SystemExit("Thiếu RELAY_URL hoặc AGENT_TOKEN trong .env")
    devices = store.devices()
    if not devices:
        raise SystemExit("Chưa ghép máy nào: python agent.py pair <device_id> <pair_code>")

    async def main():
        hub = ExecutorHub(RelayClient(RELAY_URL, AGENT_TOKEN, CA_FILE), devices, office_ssl())
        print(f"[agent] relay={RELAY_URL}")
        await check_models()
        test = (asyncio.create_task(modal_startup_test())
                if LLM_PROVIDER == "modal" and MODAL_STARTUP_TEST else None)
        for device_id, entry in devices.items():
            print(f"[agent] máy '{device_id}' -> machine_id {entry['machine_id']} ({entry['ws_url']})")
        try:
            await hub.run()
        finally:
            if test is not None and not test.done():
                test.cancel()

    asyncio.run(main())


def cmd_pair(store: KeyStore, args) -> None:
    from executor.office_http import pair

    server = args.server or OFFICE_URL
    if not server:
        raise SystemExit("Cần --server https://... hoặc OFFICE_URL trong .env")
    answer = pair(server, args.pair_code, args.ten or args.device_id, office_ssl())
    entry = store.add(args.device_id, answer, server, args.ten or args.device_id)
    print(f"Đã ghép '{args.device_id}': machine_id {entry['machine_id']}, ws {entry['ws_url']}")
    print(f"Khoá máy lưu ở {store.path} (chỉ chủ sở hữu đọc được).")


def cmd_list(store: KeyStore) -> None:
    devices = store.devices()
    if not devices:
        print("Chưa ghép máy nào.")
    for device_id, entry in devices.items():
        print(f"{device_id}\tmachine_id={entry['machine_id']}\tten={entry.get('machine_name', '')}\t"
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
    p.add_argument("pair_code", help="mã ghép 8 ký tự tạo trên trang 'Máy thực thi'")
    p.add_argument("--ten", help="tên máy hiện trên AgentOffice (mặc định = device_id)")
    p.add_argument("--server", help="https://... của AgentOffice (mặc định OFFICE_URL)")
    sub.add_parser("list", help="liệt kê các máy đã ghép")
    sub.add_parser("check", help="kiểm tra Ollama / model và định vị thử trên ảnh mẫu")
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
    elif args.cmd == "check":
        cmd_check()
    elif args.cmd == "unpair":
        print("Đã xoá." if store.remove(args.device_id) else "Không có máy này.")


if __name__ == "__main__":
    main(sys.argv[1:])
