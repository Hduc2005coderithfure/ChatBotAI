"""Khóa trang quản trị bằng tài khoản/mật khẩu (HTTP Basic) khi truy cập từ máy khác.

- Truy cập trực tiếp trên máy chạy server (127.0.0.1, không qua đường hầm): vào thẳng như trước.
- Truy cập qua Cloudflare/ngrok hoặc từ máy khác: phải nhập ADMIN_USERNAME / ADMIN_PASSWORD
  (đặt trong .env). Chưa đặt mật khẩu thì trang quản trị bị chặn hoàn toàn từ bên ngoài.

Chỉ áp cho /admin và /api/v1/admin/*; trang chat khách và webhook Facebook không bị ảnh hưởng.
"""

from __future__ import annotations

import base64
import binascii
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse

from app.system_status_api import FORWARDING_HEADERS, LOOPBACK_HOSTS

ADMIN_PAGE_PATHS = ("/admin", "/admin/", "/static/admin.html")
ADMIN_API_PREFIX = "/api/v1/admin"
REALM = 'Basic realm="Quan tri Sieu thi DT", charset="UTF-8"'


def is_admin_path(path: str) -> bool:
    return path in ADMIN_PAGE_PATHS or path == ADMIN_API_PREFIX or path.startswith(ADMIN_API_PREFIX + "/")


def is_direct_local_request(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    forwarded = any(request.headers.get(h) for h in FORWARDING_HEADERS)
    return host in LOOPBACK_HOSTS and not forwarded


def _basic_credentials(request: Request) -> tuple[str, str] | None:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "basic" or not token:
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    user, sep, password = decoded.partition(":")
    if not sep:
        return None
    return user, password


def check_admin_access(request: Request, username: str, password: str) -> JSONResponse | None:
    """Trả None nếu được vào; ngược lại trả response 401/403 để middleware gửi về."""
    if is_direct_local_request(request):
        return None
    username = (username or "").strip()
    if not username or not password:
        return JSONResponse(
            status_code=403,
            content={
                "error_code": "ADMIN_LOCKED",
                "message": "Trang quản trị chưa đặt tài khoản. Điền ADMIN_USERNAME và ADMIN_PASSWORD trong .env rồi khởi động lại server.",
            },
        )
    creds = _basic_credentials(request)
    if creds is not None:
        ok_user = secrets.compare_digest(creds[0].encode("utf-8"), username.encode("utf-8"))
        ok_pass = secrets.compare_digest(creds[1].encode("utf-8"), password.encode("utf-8"))
        if ok_user and ok_pass:
            return None
    return JSONResponse(
        status_code=401,
        content={"error_code": "ADMIN_AUTH_REQUIRED", "message": "Vui lòng đăng nhập tài khoản quản trị."},
        headers={"WWW-Authenticate": REALM},
    )
