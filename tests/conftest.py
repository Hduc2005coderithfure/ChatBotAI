"""Cấu hình chung cho pytest.

Mọi test chạy với thư mục CSV runtime tạm, để không ghi vào `data/sheets/`
thật và không chép ngược dữ liệu test sang `seed/`.
Test nào tự truyền LOCAL_SHEETS_RUNTIME_DIR vào Settings vẫn dùng giá trị của nó.

Mọi test cũng bỏ qua file .env của máy đang chạy: kết quả test không phụ thuộc cấu hình thật
(bật/tắt Qwen, link HTTPS, model Gemini...) và không bao giờ đụng tới database/khóa API thật.
"""

import pytest

from app.config import Settings


@pytest.fixture(autouse=True)
def _isolate_runtime_sheets_dir(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("LOCAL_SHEETS_RUNTIME_DIR", str(tmp_path_factory.mktemp("runtime_sheets")))


@pytest.fixture(autouse=True)
def _ignore_local_env_file(monkeypatch):
    monkeypatch.setitem(Settings.model_config, "env_file", None)
