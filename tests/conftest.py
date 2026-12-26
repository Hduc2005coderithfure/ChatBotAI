"""Cấu hình chung cho pytest.

Mọi test chạy với thư mục CSV runtime tạm, để không ghi vào `data/sheets/`
thật và không chép ngược dữ liệu test sang `seed/`.
Test nào tự truyền LOCAL_SHEETS_RUNTIME_DIR vào Settings vẫn dùng giá trị của nó.

Mọi test cũng bỏ qua file .env của máy đang chạy: kết quả test không phụ thuộc cấu hình thật
(bật/tắt Qwen, link HTTPS, model Gemini...) và không bao giờ đụng tới database/khóa API thật.
"""

import os
import re
import sqlite3

import pytest

from app.config import Settings

# Chạy nhanh hơn, không đổi kết quả:
# - Bot có hơn 512 mẫu regex nên bộ đệm mặc định của Python bị đầy, mỗi câu lại biên dịch lại từ đầu (hơn nửa thời gian test).
# - SQLite của test nằm trong thư mục tạm, không cần chờ ghi xuống đĩa sau mỗi lượt.
if hasattr(re, "_MAXCACHE"):
    re._MAXCACHE = 50_000
_real_connect = sqlite3.connect


def _fast_connect(*args, **kwargs):
    conn = _real_connect(*args, **kwargs)
    conn.execute("PRAGMA synchronous=OFF")
    return conn


sqlite3.connect = _fast_connect


def pytest_collection_modifyitems(config, items):
    """DT_PHAN="2/6": chỉ chạy phần thứ 2 trong 6 phần (scripts/chay_test.py mở 6 phần cùng lúc)."""
    part = os.environ.get("DT_PHAN")
    if part:
        k, n = (int(x) for x in part.split("/"))
        skipped = [it for i, it in enumerate(items) if i % n != k - 1]
        items[:] = [it for i, it in enumerate(items) if i % n == k - 1]
        config.hook.pytest_deselected(items=skipped)


@pytest.fixture(autouse=True)
def _isolate_runtime_sheets_dir(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("LOCAL_SHEETS_RUNTIME_DIR", str(tmp_path_factory.mktemp("runtime_sheets")))


@pytest.fixture(autouse=True)
def _ignore_local_env_file(monkeypatch):
    monkeypatch.setitem(Settings.model_config, "env_file", None)
