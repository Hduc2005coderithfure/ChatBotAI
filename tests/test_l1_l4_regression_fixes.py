"""Regression tests for L1-L4 customer reply fixes (Groups 1-5)."""
from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app


def _make_app(tmp_path: Path):
    return create_app(
        Settings(
            _env_file=None,
            ORCHESTRATOR_MODE="local",
            SESSION_SECRET_KEY="x" * 40,
            DATABASE_URL="",
            LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
            LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
            LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
            GEMINI_API_KEY="",
            QWEN_ENABLED=False,
            N8N_WEBHOOK_URL="",
            STAFF_NOTIFY_WEBHOOK_URL="",
            RATE_LIMIT_MAX_REQUESTS=500,
        )
    )


async def _chat(client: httpx.AsyncClient, message: str) -> dict:
    r = await client.post(
        "/api/v1/chat/messages",
        json={"message": message, "client_msg_id": uuid.uuid4().hex[:32]},
    )
    assert r.status_code == 200
    return r.json()


@pytest.mark.asyncio
async def test_group1_allergy_safety_never_pushes_nest(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Yến đông trùng hạ thảo 35% tổ yến giá sao?")
            res = await _chat(cl, "Người từng có tiền sử dị ứng tổ yến thì có uống yến đông trùng hạ thảo 35% được không?")
            low = res["reply"].lower()
            assert "đừng dùng" in low or "không nên" in low
            assert "thích mẫu nào" not in low


@pytest.mark.asyncio
async def test_group1_rong_nho_overnight_soaking_refused(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Rong nho tách nước Okinawa gói zip 100g giá bao nhiêu?")
            res = await _chat(cl, "Mình ngâm cả gói từ tối để qua đêm trong tủ lạnh sáng mai ăn tiếp được không?")
            low = res["reply"].lower()
            assert not low.startswith("dạ được")
            assert "không nên" in low or "30 phút" in low


@pytest.mark.asyncio
async def test_group1_no_false_cart_but_polite_question_order_still_works(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            # 1. Info / comparison / photo / schedule questions must NOT create draft
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Sữa yến trẻ em có những loại nào?")
            r1 = await _chat(cl, "Mua khay màng co 4 hũ sữa yến 230k tiết kiệm được mấy nghìn so với 4 hũ lẻ?")
            assert not (r1.get("draft_order") or {}).get("items")

            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Nước trái cây Baby Joy có mấy vị?")
            r2 = await _chat(cl, "Còn trên bảng dữ liệu vị Dâu BJVD phần thành phần đang ghi thế nào?")
            assert not (r2.get("draft_order") or {}).get("items")
            r2b = await _chat(cl, "Cách uống và bảo quản nước trái cây Baby Joy ngon nhất là gì?")
            assert "Dạ  ạ" not in r2b["reply"]
            assert "lắc" in r2b["reply"].lower()

            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Rong nho Okinawa hộp 5 gói và 12 gói giá sao?")
            r3 = await _chat(cl, "Cho mình xem hình hộp rong nho Okinawa 5 gói 85k và 12 gói 190k nhé")
            assert not (r3.get("draft_order") or {}).get("items")

            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hộp quà yến đông trùng giá bao nhiêu?")
            r4 = await _chat(cl, "Đặt hàng vào tối Chủ nhật thì thứ Hai bên mình giao bình thường chứ?")
            assert not (r4.get("draft_order") or {}).get("items")

            # 2. Polite question-mark order MUST STILL create a draft cart!
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hộp quà yến đường phèn DTNest giá sao?")
            r5 = await _chat(cl, "Cho anh 2 hộp được không?")
            items = (r5.get("draft_order") or {}).get("items") or []
            assert items and items[0]["qty"] == 2


@pytest.mark.asyncio
async def test_group1_no_false_complaints_or_bulk_vat_or_privacy_storage(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})
            r1 = await _chat(cl, "Rong nho tách nước bản chất là thực vật biển thuần chay đúng không shop?")
            assert "VAT" not in r1["reply"] and "Phòng Kinh doanh" not in r1["reply"]

            r2 = await _chat(cl, "Yến trẻ em có phải là thuốc chữa hết hẳn chứng biếng ăn không shop?")
            assert r2["business_state"] != "AWAITING_EXPIRY_PHOTO"

            r3 = await _chat(cl, "Hạn sử dụng hũ yến không đường chưa mở nắp để ở phòng được bao lâu?")
            assert r3["business_state"] != "HANDOFF_SAVED"
            assert "nắp đã hở" not in r3["reply"].lower()

            r4 = await _chat(cl, "Mã DTFOOD10 yêu cầu giá trị đơn hàng tối thiểu từ bao nhiêu mới dùng được?")
            assert r4["business_state"] != "HANDOFF_SAVED"
            assert "giao thiếu" not in r4["reply"].lower()

            r5 = await _chat(cl, "Thông tin họ tên, số điện thoại và địa chỉ đặt hàng của mình được bảo mật thế nào?")
            assert "bảo mật" in r5["reply"].lower()
            assert "ngăn mát" not in r5["reply"].lower()
