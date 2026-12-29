from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app


@pytest_asyncio.fixture()
async def flow2_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="flow2-context-regression-key-at-least-32-chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "flow2.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        RATE_LIMIT_MAX_REQUESTS=200,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.asyncio
async def test_budget_followup_keeps_gift_box_format(flow2_app):
    transport = httpx.ASGITransport(app=flow2_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        await client.post("/api/v1/chat/messages", json={"message": "Cho mình xem hộp quà HCYTT"})
        response = await client.post("/api/v1/chat/messages", json={"message": "Ngân sách dưới 200 nghìn, chỉ chọn hộp quà"})
        reply = response.json()["reply"]
        assert response.status_code == 200
        assert "240.000đ" in reply
        assert "hũ lẻ" not in reply.lower()
        assert "37.000đ" not in reply


@pytest.mark.asyncio
async def test_non_yen_budget_followup_stays_in_rong_nho_line(flow2_app):
    transport = httpx.ASGITransport(app=flow2_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        await client.post("/api/v1/chat/messages", json={"message": "Mình ăn chay, không dùng yến, gợi ý rong nho"})
        response = await client.post("/api/v1/chat/messages", json={"message": "Ngân sách dưới 80 nghìn"})
        reply = response.json()["reply"].lower()
        assert response.status_code == 200
        assert "rong nho" in reply
        assert "yến chưng" not in reply


@pytest.mark.asyncio
async def test_no_yen_snack_recommendation_excludes_yen_desserts(flow2_app):
    transport = httpx.ASGITransport(app=flow2_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        response = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Nhà mình ăn chay, gợi ý món ăn vặt không có yến"},
        )
        reply = response.json()["reply"].lower()
        assert response.status_code == 200
        assert "thạch rong nho" in reply
        assert "chè yến" not in reply


@pytest.mark.asyncio
async def test_grandchild_age_switches_to_child_products_and_is_remembered(flow2_app):
    transport = httpx.ASGITransport(app=flow2_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        response = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Ban đầu em chọn quà cho ông bà nhưng giờ đổi sang cho cháu 5 tuổi"},
        )
        reply = response.json()["reply"].lower()
        assert response.status_code == 200
        assert "trẻ em" in reply
        assert "ông bà" not in reply
        assert "240.000đ" not in reply

        response = await client.post("/api/v1/chat/messages", json={"message": "Loại nào có Canxi?"})
        reply = response.json()["reply"].lower()
        assert "canxi" in reply
        assert "mấy tuổi" not in reply


@pytest.mark.asyncio
async def test_sugar_free_multi_product_answer_includes_isomalt(flow2_app):
    transport = httpx.ASGITransport(app=flow2_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        response = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Quà cho ông ngoại lớn tuổi, kiêng ngọt, tầm 300 nghìn"},
        )
        reply = response.json()["reply"].lower()
        assert response.status_code == 200
        assert "isomalt" in reply


@pytest.mark.asyncio
async def test_nearest_price_followup_uses_budget_and_gift_context(flow2_app):
    transport = httpx.ASGITransport(app=flow2_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        await client.post(
            "/api/v1/chat/messages",
            json={"message": "Tìm quà cảm ơn đồng nghiệp nữ khoảng 250.000đ"},
        )
        response = await client.post("/api/v1/chat/messages", json={"message": "Cho mình xem lựa chọn gần 250 nhất"})
        reply = response.json()["reply"]
        assert response.status_code == 200
        assert "250.000đ" in reply
        assert "hộp" in reply.lower()
