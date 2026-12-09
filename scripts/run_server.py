"""
Trình khởi chạy máy chủ FastAPI Siêu thị DT ổn định trên Windows:
1. Tắt chế độ QuickEdit Mode của cửa sổ CMD/Terminal để chuột bấm nhầm vào màn hình đen KHÔNG BAO GIỜ làm treo máy chủ.
2. Cấu hình timeout_keep_alive=5s và timeout_graceful_shutdown=2s tránh kẹt kết nối trình duyệt (Chrome/Edge).
3. Tự động kiểm tra HTTP 200 OK sau khi khởi động và báo trạng thái sẵn sàng rõ ràng.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def disable_windows_quick_edit() -> None:
    """Ngăn cửa sổ Console Windows bị đóng băng (Select/QuickEdit Mode) khi người dùng bấm chuột vào màn hình."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        std_input_handle = -10
        enable_quick_edit = 0x0040
        enable_extended_flags = 0x0080
        handle = kernel32.GetStdHandle(std_input_handle)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            new_mode = (mode.value & ~enable_quick_edit) | enable_extended_flags
            kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


def probe_and_open_browser(host: str, port: int, auto_open: bool) -> None:
    url_health = f"http://{host}:{port}/api/v1/health"
    url_chat = f"http://{host}:{port}/"
    url_admin = f"http://{host}:{port}/admin"
    with httpx.Client(trust_env=False, timeout=2.0) as client:
        for _ in range(40):
            try:
                r = client.get(url_health)
                if r.status_code == 200:
                    print("\n" + "=" * 76, flush=True)
                    print(f"  [OK] MAY CHU DA SAN SANG VA PHAN HOI HTTP 200!", flush=True)
                    print(f"  - Trang Khach hang : {url_chat}", flush=True)
                    print(f"  - Trang Admin      : {url_admin}", flush=True)
                    print("=" * 76 + "\n", flush=True)
                    if auto_open:
                        webbrowser.open(url_chat)
                        time.sleep(0.4)
                        webbrowser.open(url_admin)
                    return
            except Exception:
                time.sleep(0.25)


def free_existing_port_listener(port: int) -> None:
    """Nếu cổng 8000 đang bị giữ bởi phiên máy chủ cũ, tự động giải phóng sạch trước khi chạy bản mới."""
    if sys.platform != "win32":
        return
    try:
        my_pid = os.getpid()
        out = subprocess.check_output(["netstat", "-ano", "-p", "TCP"], text=True, errors="ignore")
        pids: set[int] = set()
        for line in out.splitlines():
            if f":{port}" in line and "LISTENING" in line.upper():
                parts = line.split()
                if parts and parts[-1].isdigit():
                    pid = int(parts[-1])
                    if pid > 0 and pid != my_pid:
                        pids.add(pid)
        for pid in pids:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if pids:
            time.sleep(0.6)
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()

    disable_windows_quick_edit()
    free_existing_port_listener(args.port)
    threading.Thread(
        target=probe_and_open_browser,
        args=(args.host, args.port, args.open_browser),
        daemon=True,
    ).start()

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=False,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=2,
        access_log=True,
    )


if __name__ == "__main__":
    main()
