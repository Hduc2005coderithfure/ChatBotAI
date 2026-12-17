"""Hồi quy cho các lỗi tìm thấy khi duyệt câu hỏi khách thật (đợt 1)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.catalog_lookup import format_policy_reply
from app.config import Settings
from app.main import create_app
from app.mvp_engine import detect_ambiguous_order_clarification
from app.sanitizer import hide_internal_ai_names
from app.sheets_store import LocalCsvSheetsStore

BASE_DIR = Path(__file__).resolve().parent.parent


def _catalog(tmp_path: Path):
    return LocalCsvSheetsStore(seed_dir=BASE_DIR / "seed", runtime_dir=tmp_path / "sheets").load_catalog()


@pytest_asyncio.fixture()
async def local_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="real-customer-fixes-secret-key-32-chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=100,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


async def _chat(app, messages: list[str]) -> list[dict]:
    out = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        for m in messages:
            out.append((await c.post("/api/v1/chat/messages", json={"message": m})).json())
    return out


def _draft_codes(resp: dict) -> list[tuple[str, int]]:
    return [(i["product_code"], i["qty"]) for i in ((resp.get("draft_order") or {}).get("items") or [])]


@pytest.mark.asyncio
async def test_kieng_duong_order_offers_only_sugar_free_line(local_app):
    (r1, r2) = await _chat(local_app, ["Chốt 1 hủ yến chưng cho ông bà già kiêng đường", "đặt 1 hũ nhé"])
    assert "không đường" in r1["reply"]
    assert "đường phèn" not in r1["reply"]
    assert "DT-YKD70HQ" not in r1["reply"]
    assert _draft_codes(r2) == [("DT-YKD70", 1)]


@pytest.mark.asyncio
async def test_format_reply_picks_from_products_just_offered(local_app):
    (r1, r2) = await _chat(local_app, ["đặt 2 yến cho ông bà kiêng đường", "lấy 2 hộp quà nhé"])
    assert "Isomalt" in r1["reply"] and "đường phèn" not in r1["reply"]
    # Trước đây "hộp quà" bị tìm lại trên toàn catalog và ra nhầm KhaNest đường phèn
    assert _draft_codes(r2) == [("DT-YKD70HQ", 2)]


@pytest.mark.asyncio
async def test_promo_question_is_not_an_order(local_app):
    (r1, r2) = await _chat(
        local_app, ["Cho mình đặt 3 hộp DT-YKD70HQ", "mua sản phẩm nào được ưu đãi mua 3 tặng 2 ko"]
    )
    assert _draft_codes(r1) == [("DT-YKD70HQ", 3)]
    # Câu hỏi khuyến mãi không được tự thêm sản phẩm vào đơn
    assert _draft_codes(r2) == [("DT-YKD70HQ", 3)]
    assert not r2["business_state"].startswith("DRAFT_")


def test_thach_box_not_reasked_when_bot_just_offered_one_box(tmp_path: Path):
    catalog = _catalog(tmp_path)
    kwargs = dict(message="đặt 1 hộp thạch rong nho đi", catalog=catalog, active_product_line="thach_rong_nho")
    # Bot vừa đưa đúng 1 mẫu hộp (TTRN) -> không hỏi lại "loại hộp nào"
    assert detect_ambiguous_order_clarification(last_codes=["TTRN"], **kwargs) is None
    assert detect_ambiguous_order_clarification(last_codes=["TTRN500", "TTRN"], **kwargs) is None
    # Bot đã đưa cả 2 mẫu hộp hoặc chưa đưa mẫu hộp nào -> vẫn hỏi lại
    assert detect_ambiguous_order_clarification(last_codes=["TTRN", "TM4V"], **kwargs) is not None
    assert detect_ambiguous_order_clarification(last_codes=["TTRN500", "TTRN1000"], **kwargs) is not None


def test_near_duplicate_faq_entries_are_not_repeated():
    greet = "Dạ Siêu thị DT chào anh/chị ạ 😊 Bên em chuyên yến chưng sẵn. Hôm nay anh/chị tìm món cho nhà dùng hay đi biếu ạ?"
    reply = format_policy_reply(
        [
            {"content": greet},
            {"content": "- Siêu thị DT chào anh/chị ạ 😊 Bên em chuyên yến chưng sẵn. Hôm nay anh/chị tìm món cho nhà dùng hay đi biếu để em chọn nhanh ạ?"},
        ]
    )
    assert reply.count("chào anh/chị") == 1
    two = format_policy_reply([{"content": "Freeship đơn từ 300.000đ nội thành."}, {"content": "Thanh toán COD hoặc chuyển khoản."}])
    assert "Freeship" in two and "COD" in two


def test_internal_ai_name_hidden_from_customer():
    msg = "Dạ trợ lý AI Gemini hoặc kết nối dữ liệu vừa bận trong giây lát, anh/chị vui lòng thử gửi lại tin nhắn giúp em nhé ạ!"
    out = hide_internal_ai_names(msg)
    assert "Gemini" not in out and "AI" not in out
    assert out.startswith("Dạ hệ thống vừa bận")
    assert hide_internal_ai_names("Dạ yến chưng không đường 45.000đ") == "Dạ yến chưng không đường 45.000đ"
