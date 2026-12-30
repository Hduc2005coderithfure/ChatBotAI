"""Khóa trang quản trị bằng tài khoản + mật khẩu (HTTP Basic) khi truy cập qua tunnel.

- Mở trên chính máy chạy server (http://127.0.0.1:8000/admin): không cần đăng nhập.
- Truy cập từ ngoài (link trycloudflare/ngrok): trình duyệt hiện hộp đăng nhập, dùng
  ADMIN_USERNAME / ADMIN_PASSWORD trong .env. Chưa đặt mật khẩu thì từ chối hẳn.
- Chỉ áp cho /admin và /api/v1/admin/*. Webhook Facebook và API chat của khách không đổi.
"""

from __future__ import annotations

import base64
import binascii
import secrets

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.rate_limit import SlidingWindowRateLimiter
from app.system_status_api import FORWARDING_HEADERS, LOOPBACK_HOSTS

PROTECTED_PREFIXES = ("/admin", "/api/v1/admin", "/docs", "/redoc", "/openapi.json")
REALM = 'Basic realm="Quan tri Sieu thi DT", charset="UTF-8"'


def _client_ip_key(request: Request) -> str:
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    x_real = (request.headers.get("x-real-ip") or "").strip()
    if x_real:
        return x_real
    return (request.client.host if request.client else "") or "unknown"


def is_protected_path(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in PROTECTED_PREFIXES)


def is_direct_local_request(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    forwarded = any(request.headers.get(h) for h in FORWARDING_HEADERS)
    return host in LOOPBACK_HOSTS and not forwarded


def _credentials_ok(header: str, username: str, password: str) -> bool:
    if not header.lower().startswith("basic "):
        return False
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    user, sep, pwd = raw.partition(":")
    if not sep:
        return False
    ok_user = secrets.compare_digest(user.encode("utf-8"), username.encode("utf-8"))
    ok_pwd = secrets.compare_digest(pwd.encode("utf-8"), password.encode("utf-8"))
    return ok_user and ok_pwd


def check_admin_access(
    request: Request,
    username: str,
    password: str,
    failure_limiter: SlidingWindowRateLimiter | None = None,
) -> Response | None:
    """Trả None nếu được vào; ngược lại trả phản hồi 401/403/429."""
    if not is_protected_path(request.url.path) or is_direct_local_request(request):
        return None
    if not password:
        return JSONResponse(
            status_code=403,
            content={
                "error_code": "ADMIN_PASSWORD_NOT_SET",
                "message": "Trang quản trị chưa đặt mật khẩu (ADMIN_PASSWORD trong .env) nên chỉ mở được trên máy chạy server.",
            },
        )
    ip_key = _client_ip_key(request)
    if failure_limiter is not None:
        blocked, retry_after = failure_limiter.is_blocked(ip_key)
        if blocked:
            return JSONResponse(
                status_code=429,
                content={
                    "error_code": "ADMIN_LOGIN_RATE_LIMITED",
                    "message": f"Bạn đã nhập sai tài khoản/mật khẩu quá nhiều lần. Vui lòng thử lại sau {retry_after} giây.",
                    "retry_after_seconds": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )
    auth_header = request.headers.get("authorization", "")
    if _credentials_ok(auth_header, username or "admin", password):
        if failure_limiter is not None:
            failure_limiter.reset(ip_key)
        return None
    if auth_header.strip() and failure_limiter is not None:
        blocked, retry_after = failure_limiter.record_hit(ip_key)
        if blocked:
            return JSONResponse(
                status_code=429,
                content={
                    "error_code": "ADMIN_LOGIN_RATE_LIMITED",
                    "message": f"Bạn đã nhập sai tài khoản/mật khẩu quá nhiều lần. Vui lòng thử lại sau {retry_after} giây.",
                    "retry_after_seconds": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )
    return Response(
        status_code=401,
        content="Can dang nhap tai khoan quan tri.",
        headers={"WWW-Authenticate": REALM},
        media_type="text/plain; charset=utf-8",
    )
