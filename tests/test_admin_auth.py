"""Trang quản trị: máy chủ mở thẳng được; qua tunnel phải nhập tài khoản + mật khẩu."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app

TUNNEL = {"cf-connecting-ip": "203.0.113.7", "x-forwarded-for": "203.0.113.7"}


def _basic(user: str, pwd: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pwd}".encode()).decode()}


def _settings(tmp_path: Path, password: str) -> Settings:
    return Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="admin-auth-secret-key-32-characters-x",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "a.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=100,
        ADMIN_USERNAME="quanly",
        ADMIN_PASSWORD=password,
    )


@pytest_asyncio.fixture()
async def client_with_pw(tmp_path: Path):
    app = create_app(_settings(tmp_path, "matkhau-test"))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as c:
        yield c


@pytest.mark.asyncio
async def test_local_machine_needs_no_login(client_with_pw):
    assert (await client_with_pw.get("/api/v1/admin/sessions")).status_code == 200
    assert (await client_with_pw.get("/admin")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/admin", "/api/v1/admin/sessions", "/api/v1/admin/overview"])
async def test_tunnel_requires_login(client_with_pw, path):
    r = await client_with_pw.get(path, headers=TUNNEL)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic")
    r_bad = await client_with_pw.get(path, headers={**TUNNEL, **_basic("quanly", "sai")})
    assert r_bad.status_code == 401


@pytest.mark.asyncio
async def test_tunnel_with_correct_login(client_with_pw):
    r = await client_with_pw.get("/api/v1/admin/sessions", headers={**TUNNEL, **_basic("quanly", "matkhau-test")})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_customer_chat_and_webhook_stay_open(client_with_pw):
    assert (await client_with_pw.post("/api/v1/sessions", json={"reset": True}, headers=TUNNEL)).status_code == 200
    r = await client_with_pw.post("/api/v1/chat/messages", json={"message": "chào shop"}, headers=TUNNEL)
    assert r.status_code == 200
    assert (await client_with_pw.get("/admin-khong-ton-tai", headers=TUNNEL)).status_code != 401


@pytest.mark.asyncio
async def test_no_password_blocks_tunnel(tmp_path: Path):
    app = create_app(_settings(tmp_path, ""))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as c:
        for path in ("/api/v1/admin/sessions", "/admin", "/docs", "/redoc", "/openapi.json"):
            assert (await c.get(path, headers=TUNNEL)).status_code == 403, path
        assert (await c.get("/api/v1/admin/sessions")).status_code == 200
        assert (await c.get("/docs")).status_code == 200
        assert (await c.get("/openapi.json")).status_code == 200
        assert (await c.get("/api/v1/health", headers=TUNNEL)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_api_docs_protected_over_tunnel_with_password(client_with_pw, path):
    assert (await client_with_pw.get(path, headers=TUNNEL)).status_code == 401
    assert (await client_with_pw.get(path, headers={**TUNNEL, **_basic("quanly", "matkhau-test")})).status_code == 200


@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.asyncio
async def test_tunnel_bruteforce_login_is_rate_limited(tmp_path: Path):
    app = create_app(_settings(tmp_path, "matkhau-chuan"))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as c:
        attacker_headers = {"cf-connecting-ip": "198.51.100.44", "x-forwarded-for": "198.51.100.44"}
        # 4 lần nhập sai đầu trả 401
        for i in range(4):
            r = await c.get("/api/v1/admin/sessions", headers={**attacker_headers, **_basic("quanly", f"sai-{i}")})
            assert r.status_code == 401
        # Lần nhập sai thứ 5 chạm ngưỡng -> bị khóa 429 kèm Retry-After
        r_lock = await c.get("/api/v1/admin/sessions", headers={**attacker_headers, **_basic("quanly", "sai-5")})
        assert r_lock.status_code == 429
        assert r_lock.json()["error_code"] == "ADMIN_LOGIN_RATE_LIMITED"
        assert int(r_lock.headers.get("retry-after", "0")) >= 1

        # Kể cả nhập đúng ngay lúc đang bị khóa vẫn bị chặn 429 từ cùng IP
        r_still_locked = await c.get(
            "/api/v1/admin/sessions",
            headers={**attacker_headers, **_basic("quanly", "matkhau-chuan")},
        )
        assert r_still_locked.status_code == 429

        # IP khác vẫn đăng nhập bình thường
        other_ip = {"cf-connecting-ip": "198.51.100.99", "x-forwarded-for": "198.51.100.99"}
        r_ok = await c.get("/api/v1/admin/sessions", headers={**other_ip, **_basic("quanly", "matkhau-chuan")})
        assert r_ok.status_code == 200
