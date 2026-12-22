"""
Kiểm tra nhanh tình trạng hệ thống Chatbot Siêu thị DT ngay trong PowerShell (không cần bật server).

Cách chạy:
    .\\.venv\\Scripts\\python.exe scripts\\check_system.py
    .\\.venv\\Scripts\\python.exe scripts\\check_system.py --khong-ket-noi   (chỉ đọc cấu hình .env, không gọi mạng)

Mã thoát: 0 nếu không có mục nào "Lỗi", 1 nếu có ít nhất một mục lỗi.
Xem đầy đủ và chạy thử từng chức năng tại http://127.0.0.1:8000/status khi server đang chạy.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.config import Settings  # noqa: E402
from app.sheets_store import LocalCsvSheetsStore  # noqa: E402
from app.storage import build_storage  # noqa: E402
from app.system_check import collect_system_status  # noqa: E402

ICONS = {"ok": "[ OK ]", "warn": "[CHÚ Ý]", "error": "[ LỖI ]", "off": "[ TẮT ]"}
COLORS = {"ok": "\033[32m", "warn": "\033[33m", "error": "\033[31m", "off": "\033[90m"}
RESET = "\033[0m"


def _use_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.name == "nt":
        os.system("")  # bật chế độ màu ANSI cho cửa sổ console Windows 10+
    return sys.stdout.isatty()


async def _run(live: bool, sync_seed: bool = False) -> int:
    # Chạy từ thư mục gốc dự án để .env và các đường dẫn tương đối như data/ đúng như khi bật server
    os.chdir(BASE_DIR)
    settings = Settings()
    db_path = settings.LOCAL_SQLITE_PATH
    if not Path(db_path).is_absolute():
        db_path = str(BASE_DIR / db_path)
    sheets_dir = settings.LOCAL_SHEETS_RUNTIME_DIR
    if not Path(sheets_dir).is_absolute():
        sheets_dir = str(BASE_DIR / sheets_dir)

    storage = build_storage(settings.DATABASE_URL, db_path)
    try:
        await storage.init()
    except Exception as exc:  # noqa: BLE001
        print(f"Không khởi tạo được cơ sở dữ liệu: {type(exc).__name__}: {exc}")
        storage = None
    sheets = LocalCsvSheetsStore(seed_dir=BASE_DIR / "seed", runtime_dir=sheets_dir)
    if sync_seed:
        sync_rep = sheets.sync_seed_to_runtime()
        print(f"Đã đồng bộ nguồn gốc seed/ -> data/sheets/: in_sync={sync_rep['in_sync']} (total_diffs={sync_rep['total_diffs']})")
        if storage is not None and hasattr(storage, "sync_all_catalog_to_pg"):
            try:
                await storage.sync_all_catalog_to_pg(sheets.list_products_raw(), sheets.list_policies_raw())
                if hasattr(storage, "sync_all_promotions_to_pg"):
                    await storage.sync_all_promotions_to_pg(sheets.list_promotions_raw())
            except Exception as exc:  # noqa: BLE001
                print(f"Cảnh báo đồng bộ PostgreSQL: {type(exc).__name__}: {exc}")

    try:
        report = await collect_system_status(settings=settings, storage=storage, sheets_store=sheets, live=live)
    finally:
        if storage is not None:
            await storage.close()

    color = _use_color()
    print("=" * 78)
    print(" KIỂM TRA HỆ THỐNG CHATBOT SIÊU THỊ DT")
    print(" " + ("Đã thử kết nối thật" if live else "Chỉ đọc cấu hình, chưa thử kết nối"))
    print("=" * 78)
    for group in report["groups"]:
        print(f"\n■ {group['title']}")
        for it in group["items"]:
            icon = ICONS[it["status"]]
            if color:
                icon = f"{COLORS[it['status']]}{icon}{RESET}"
            print(f"  {icon} {it['name']}")
            print(f"           {it['detail']}")
            if it["fix"]:
                print(f"           → Cách xử lý: {it['fix']}")

    s = report["summary"]
    print("\n" + "-" * 78)
    print(f" Tổng: {s['ok']} hoạt động · {s['warn']} cần chú ý · {s['error']} lỗi · {s['off']} chưa bật")
    print(" Chạy thử từng chức năng: bật server rồi mở http://127.0.0.1:8000/status")
    print("-" * 78)
    return 1 if s["error"] else 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Kiểm tra tình trạng hệ thống Chatbot Siêu thị DT")
    parser.add_argument("--khong-ket-noi", action="store_true", help="Chỉ đọc cấu hình .env, không gọi mạng")
    parser.add_argument("--dong-bo-seed", action="store_true", help="Đồng bộ một chiều từ seed/*.csv sang data/sheets/*.csv (và PostgreSQL nếu bật)")
    args = parser.parse_args()
    return asyncio.run(_run(live=not args.khong_ket_noi, sync_seed=args.dong_bo_seed))


if __name__ == "__main__":
    raise SystemExit(main())
