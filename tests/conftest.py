"""Cấu hình chung cho pytest.

Mọi test chạy với thư mục CSV runtime tạm, để không ghi vào `data/sheets/`
thật và không chép ngược dữ liệu test sang `seed/`.
Test nào tự truyền LOCAL_SHEETS_RUNTIME_DIR vào Settings vẫn dùng giá trị của nó.
"""

import pytest


@pytest.fixture(autouse=True)
def _isolate_runtime_sheets_dir(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("LOCAL_SHEETS_RUNTIME_DIR", str(tmp_path_factory.mktemp("runtime_sheets")))
