"""Hồi quy cho các lỗi tìm thấy khi duyệt câu hỏi khách thật (đợt 2): thông tin nhận hàng, sức khỏe, đơn cũ, ảnh."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app
from app.mvp_engine import _extract_unlabeled_contact, detect_adverse_reaction_report

TINY_PNG = "data:image/png;base64," + base64.b64encode(
    base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
).decode("ascii")


@pytest_asyncio.fixture()
async def local_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="real-customer-fixes-batch2-secret-32chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=100,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def _contact(resp: dict) -> tuple:
    d = resp.get("draft_order") or {}
    return (d.get("customer_name"), d.get("customer_phone"), d.get("shipping_address"))


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Nguyễn Văn An", ("Nguyễn Văn An", None)),
        ("Nguyễn Văn An, 0912345678, 12 Lê Lợi, Lộc Thọ, Nha Trang", ("Nguyễn Văn An", "12 Lê Lợi, Lộc Thọ, Nha Trang")),
        ("Trần Thị Bích\n0987654321\n45 Lê Lợi Quận 1", ("Trần Thị Bích", "45 Lê Lợi Quận 1")),
        ("DTNest Yến Chưng", (None, None)),
        ("Cảm Ơn Shop", (None, None)),
        ("yến cho bé", (None, None)),
        ("Nguyễn Văn An có ship không?", (None, None)),
    ],
)
def test_unlabeled_contact_parsing(message, expected):
    assert _extract_unlabeled_contact(message) == expected


@pytest.mark.asyncio
async def test_draft_accepts_bare_name_and_combined_contact(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        r = (await c.post("/api/v1/chat/messages", json={"message": "Nguyễn Văn An"})).json()
        assert _contact(r)[0] == "Nguyễn Văn An"
        assert r["business_state"] == "DRAFT_COLLECTING"

    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        r = (
            await c.post(
                "/api/v1/chat/messages", json={"message": "Nguyễn Văn An, 0912345678, 12 Lê Lợi, Lộc Thọ, Nha Trang"}
            )
        ).json()
        assert _contact(r) == ("Nguyễn Văn An", "0912345678", "12 Lê Lợi, Lộc Thọ, Nha Trang")
        assert r["business_state"] == "DRAFT_READY"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Úông xong bị đau bụng dữ dội", "after_use"),
        ("cho bé uống xong bị nổi mẩn đỏ", "after_use"),
        ("sau khi ăn rong nho bị buồn nôn", "after_use"),
        ("Đau bụng quá", "symptom_only"),
        ("bé bị dị ứng hải sản có uống yến được không?", None),
        ("yến chưng giá bao nhiêu", None),
    ],
)
def test_detect_adverse_reaction_report(message, expected):
    assert detect_adverse_reaction_report(message) == expected


@pytest.mark.asyncio
async def test_adverse_reaction_creates_ticket_and_never_sells(local_app):
    sheets = local_app.state.sheets_store
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r = (await c.post("/api/v1/chat/messages", json={"message": "Úông xong bị đau bụng dữ dội"})).json()
    assert r["business_state"] == "HANDOFF_SAVED"
    assert r["handoff"]["saved_to_queue"] is True
    assert "ngưng dùng" in r["reply"] and "giá" not in r["reply"]
    tickets = [t for t in sheets.list_support_requests() if t["trigger_type"] == "HEALTH_ADVERSE_REACTION"]
    assert len(tickets) == 1

    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r1 = (await c.post("/api/v1/chat/messages", json={"message": "Đau bụng quá"})).json()
        assert r1["business_state"] == "CONSULT_SUGGEST_HANDOFF"
        assert "đ/" not in r1["reply"]  # không chào bán sản phẩm
        r2 = (await c.post("/api/v1/chat/messages", json={"message": "đồng ý"})).json()
        assert r2["business_state"] == "HANDOFF_SAVED"


@pytest.mark.asyncio
async def test_customer_asks_about_previous_order(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r0 = (await c.post("/api/v1/chat/messages", json={"message": "bạn có nhớ trước tôi chốt đơn hàng nào không"})).json()
        assert r0["business_state"] == "CONSULT_CLARIFY"
        assert "chưa thấy đơn" in r0["reply"]
        assert not r0["handoff"]["requested"]

        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        ready = (
            await c.post(
                "/api/v1/chat/messages", json={"message": "Nguyễn Văn An, 0912345678, 12 Lê Lợi, Lộc Thọ, Nha Trang"}
            )
        ).json()
        d = ready["draft_order"]
        conf = (await c.post("/api/v1/orders/confirm", json={"draft_id": d["draft_id"], "version": d["version"]})).json()
        oid = conf["reference_id"]
        r = (await c.post("/api/v1/chat/messages", json={"message": "bạn có nhớ trước tôi chốt đơn hàng nào không"})).json()
    assert oid and oid in r["reply"]
    assert "DT-YKD70" in r["reply"]


@pytest.mark.asyncio
async def test_repeated_unclear_photo_goes_to_staff_instead_of_same_question(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r1 = (await c.post("/api/v1/chat/messages", json={"message": "", "image_data_url": TINY_PNG})).json()
        r2 = (await c.post("/api/v1/chat/messages", json={"message": "", "image_data_url": TINY_PNG})).json()
    assert r1["business_state"] == "CONSULT_CLARIFY"
    assert r2["business_state"] == "HANDOFF_SAVED"
    assert r2["reply"] != r1["reply"]
