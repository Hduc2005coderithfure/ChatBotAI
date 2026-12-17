"""Trang /admin: trên máy chạy server vào thẳng; qua đường hầm phải nhập tài khoản/mật khẩu."""

import base64
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app

TUNNEL = {"cf-connecting-ip": "203.0.113.7", "x-forwarded-for": "203.0.113.7"}


def _basic(user: str, password: str) -> dict:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _settings(tmp_path: Path, **extra) -> Settings:
    return Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="admin-login-secret-key-minimum-32-characters",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "admin_login.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY="",
        GEMINI_DIRECT_FALLBACK_ENABLED=False,
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=60,
        RATE_LIMIT_WINDOW_SECONDS=60,
        **extra,
    )


@pytest_asyncio.fixture()
async def app_with_login(tmp_path: Path):
    app = create_app(_settings(tmp_path, ADMIN_USERNAME="quanly", ADMIN_PASSWORD="mat-khau-thu-ê"))
    async with app.router.lifespan_context(app):
        yield app


@pytest_asyncio.fixture()
async def app_without_login(tmp_path: Path):
    app = create_app(_settings(tmp_path, ADMIN_USERNAME="", ADMIN_PASSWORD=""))
    async with app.router.lifespan_context(app):
        yield app


async def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.mark.asyncio
async def test_local_machine_opens_admin_without_password(app_with_login):
    async with await _client(app_with_login) as c:
        assert (await c.get("/admin")).status_code == 200
        assert (await c.get("/api/v1/admin/overview")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/admin", "/static/admin.html", "/api/v1/admin/overview", "/api/v1/admin/sessions"])
async def test_tunnel_without_password_gets_401(app_with_login, path):
    async with await _client(app_with_login) as c:
        r = await c.get(path, headers=TUNNEL)
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Basic")
        assert "sessions" not in r.text


@pytest.mark.asyncio
async def test_tunnel_wrong_password_rejected(app_with_login):
    async with await _client(app_with_login) as c:
        r = await c.get("/api/v1/admin/overview", headers={**TUNNEL, **_basic("quanly", "sai")})
        assert r.status_code == 401
        r = await c.get("/api/v1/admin/overview", headers={**TUNNEL, "Authorization": "Basic !!!khong-hop-le"})
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_tunnel_correct_password_opens_admin(app_with_login):
    async with await _client(app_with_login) as c:
        auth = {**TUNNEL, **_basic("quanly", "mat-khau-thu-ê")}
        assert (await c.get("/admin", headers=auth)).status_code == 200
        assert (await c.get("/api/v1/admin/overview", headers=auth)).status_code == 200


@pytest.mark.asyncio
async def test_customer_chat_and_webhook_stay_open_through_tunnel(app_with_login):
    async with await _client(app_with_login) as c:
        assert (await c.get("/", headers=TUNNEL)).status_code == 200
        r = await c.post("/api/v1/sessions", json={"reset": True}, headers=TUNNEL)
        assert r.status_code == 200
        assert (await c.get("/api/v1/health", headers=TUNNEL)).status_code == 200


@pytest.mark.asyncio
async def test_admin_locked_from_outside_when_no_password_set(app_without_login):
    async with await _client(app_without_login) as c:
        r = await c.get("/api/v1/admin/overview", headers={**TUNNEL, **_basic("", "")})
        assert r.status_code == 403
        assert r.json()["error_code"] == "ADMIN_LOCKED"
        assert (await c.get("/admin")).status_code == 200
