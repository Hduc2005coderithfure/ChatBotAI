"""Kiểm thử trang /status và API kiểm tra hệ thống."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app

FAKE_GEMINI_KEY = "AIzaSyStatusPageSecretValue_DoNotLeak123"
FAKE_FB_TOKEN = "EAAStatusPageSecretToken_DoNotLeak"


@pytest_asyncio.fixture()
async def status_app(tmp_path: Path):
    settings = Settings(
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "status.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY=FAKE_GEMINI_KEY,
        FB_PAGE_ACCESS_TOKEN=FAKE_FB_TOKEN,
        FB_APP_SECRET="",
        QWEN_API_BASE_URL="",
        PUBLIC_BASE_URL="",  # Isolate the offline check from local tunnel settings.
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")


@pytest.mark.asyncio
async def test_status_page_and_report_without_network(status_app):
    async with _client(status_app) as client:
        page = await client.get("/status")
        assert page.status_code == 200
        assert "Kiểm tra hệ thống" in page.text

        res = await client.get("/api/v1/system/status", params={"live": "false"})
        assert res.status_code == 200
        data = res.json()

    assert data["live"] is False
    items = {it["id"]: it for g in data["groups"] for it in g["items"]}
    assert items["brain1"]["status"] == "ok"
    assert items["database"]["status"] == "ok"
    assert items["products"]["status"] == "ok"
    assert items["golden_cases"]["status"] == "ok"
    assert items["prompt_sync"]["status"] == "ok"
    assert items["qwen"]["status"] == "off"
    assert items["gemini_chat"]["status"] == "ok"
    assert items["fb_token"]["status"] == "ok"
    assert items["fb_signature"]["status"] == "warn"
    assert items["public_url"]["status"] == "off"
    assert sum(data["summary"].values()) == len(items)

    # Không bao giờ lộ khóa bí mật ra trang
    assert FAKE_GEMINI_KEY not in res.text
    assert FAKE_FB_TOKEN not in res.text


@pytest.mark.asyncio
async def test_status_is_local_only(status_app):
    async with _client(status_app) as client:
        for path in ("/status", "/api/v1/system/status?live=false"):
            via_tunnel = await client.get(path, headers={"X-Forwarded-For": "203.0.113.9"})
            assert via_tunnel.status_code == 403
            via_cloudflare = await client.get(path, headers={"CF-Connecting-IP": "203.0.113.9"})
            assert via_cloudflare.status_code == 403
        blocked_test = await client.post("/api/v1/system/tests/brain1", headers={"X-Forwarded-For": "203.0.113.9"})
        assert blocked_test.status_code == 403


@pytest.mark.asyncio
async def test_smoke_tests_brain1_messenger_and_evaluate(status_app):
    async with _client(status_app) as client:
        brain1 = (await client.post("/api/v1/system/tests/brain1", json={"message": "Yến chưng đường phèn giá bao nhiêu?"})).json()
        assert brain1["passed"] is True
        assert brain1["reply"]

        messenger = (await client.post("/api/v1/system/tests/messenger", json={})).json()
        assert messenger["passed"] is True, messenger
        assert messenger["reply"]

        evaluate = (await client.post("/api/v1/system/tests/evaluate")).json()
        assert evaluate["status"] in ("ok", "warn")
        assert "/10" in evaluate["summary"]

        qwen = (await client.post("/api/v1/system/tests/qwen", json={})).json()
        assert qwen["status"] == "off"

        unknown = await client.post("/api/v1/system/tests/khong_co")
        assert unknown.status_code == 404

    # Giả lập Messenger không gửi gì ra Facebook
    assert not getattr(status_app.state, "sent_to_graph_api", [])
