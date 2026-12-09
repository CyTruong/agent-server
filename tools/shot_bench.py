"""Screenshot speed test, no AgentOffice: connects to the relay as the agent and asks
one device for screenshots only (no click, no key, nothing typed), then prints how
long each took. Run it before and after an update of the image path to compare.

Run from the agent-server folder so .env is read (RELAY_URL, AGENT_TOKEN, CA_FILE):
    python tools/shot_bench.py <device_id> [count]      (default 5)
Stop the service first (systemctl --user stop linux-agent) and make sure no
AgentOffice session is running on that PC; start the service again afterwards.
Images are not saved; only sizes and times are printed."""
import asyncio
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import AGENT_TOKEN, CA_FILE, EXECUTOR_VERSION, RELAY_URL  # noqa: E402
from executor.device import Device, DeviceChannel  # noqa: E402
from relay_client import RelayClient  # noqa: E402
from screen import DeviceError  # noqa: E402

# (label, region or None): a full screen, a field-sized region, a scan_form band.
KINDS = [
    ("toàn màn hình", None),
    ("vùng nhỏ 300x40", (100, 100, 300, 40)),
    ("dải 1274x357", (0, 100, 1274, 357)),
]


async def main(device_id: str, count: int) -> None:
    relay = RelayClient(RELAY_URL, AGENT_TOKEN, CA_FILE)
    pump = asyncio.create_task(relay.run_forever())
    for _ in range(100):
        if relay.connected:
            break
        await asyncio.sleep(0.2)
    if not relay.connected:
        print("không kết nối được relay")
        return
    device = Device(DeviceChannel(relay, device_id))
    device.begin("shot-bench")
    print(f"linux-agent {EXECUTOR_VERSION}, thiết bị {device_id}, {count} lần mỗi loại\n")
    try:
        for label, region in KINDS:
            times, sizes, fails = [], [], 0
            for _ in range(count):
                t0 = time.perf_counter()
                try:
                    if region is None:
                        image = await device.screenshot()
                    else:
                        image, _native = await device.capture_region(*region)
                except DeviceError as e:
                    image = None
                    print(f"  lỗi: {e}")
                dt = time.perf_counter() - t0
                if image:
                    times.append(dt)
                    sizes.append(len(image))
                else:
                    fails += 1
            if times:
                print(f"{label:18s} trung vị {statistics.median(times):5.2f} s | "
                      f"nhanh nhất {min(times):5.2f} | chậm nhất {max(times):5.2f} | "
                      f"ảnh ~{statistics.median(sizes) / 1024:4.0f} KB | lỗi {fails}")
            else:
                print(f"{label:18s} không lần nào có ảnh (lỗi {fails})")
    finally:
        pump.cancel()
        try:
            await pump
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5))
