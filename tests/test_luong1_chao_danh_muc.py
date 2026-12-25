"""Luồng 1 (25/12/2026): lời chào nói kiểu khác và câu hỏi danh mục nói kiểu khác.

Lỗi gốc: bot chỉ nhận lời chào khớp đúng từng chữ trong danh sách ("chào shop", "alo shop"),
nên "Hii nhà DT 👋", "chào buổi sáng nha shop dt" bị trả lời "ngoài chuyên môn";
câu hỏi danh mục cũng chỉ nhận vài cụm cố định.
"""
import httpx
import pytest

from app.ai_prompt_spec import is_greeting_message
from app.config import Settings
from app.line_context import strip_leading_greeting
from app.main import create_app


@pytest.mark.parametrize("message", [
    "Hii nhà DT 👋",
    "chao buoi sang nha shop dt",
    "Em ơi ới, chào bên mình nè",
    "Xin chao, em nhan hoi ti nhen",
    "Alo alo, shop oi?",
    "hello mn",
    "em chào chị ạ",
])
def test_greetings_in_many_forms(message):
    assert is_greeting_message(message)


@pytest.mark.parametrize("message", [
    "shop ơi cho hỏi giá yến",
    "chào shop, có yến đường phèn không",
    "chào nhé shop",
    "thôi chào nhé",
    "chao nhe tam biet",
    "chào bạn, mình muốn hỏi về yến sào",
])
def test_not_a_bare_greeting(message):
    assert not is_greeting_message(message)


def test_greeting_prefix_still_stripped_before_a_real_question():
    assert strip_leading_greeting("Chào shop, sữa yến cho bé có loại nào?") == "sữa yến cho bé có loại nào?"
    assert strip_leading_greeting("Xin chao, em nhan hoi ti nhen") == "Xin chao, em nhan hoi ti nhen"


async def _first_reply(tmp_path, message):
    app = create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "t.db"), LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sh"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "up"), GEMINI_API_KEY="", QWEN_ENABLED=False, RATE_LIMIT_MAX_REQUESTS=1000,
    ))
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        return (await client.post("/api/v1/chat/messages", json={"message": message})).json()["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["Hii nhà DT 👋", "chao buoi sang nha shop dt", "Xin chao, em nhan hoi ti nhen"])
async def test_greeting_gets_the_shop_greeting(tmp_path, message):
    reply = await _first_reply(tmp_path, message)
    assert "chào" in reply.lower() and "ngoài chuyên môn" not in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    "Trang này bán mấy nhóm đồ gì vậy em?",
    "Siêu thị DT chuyên đồ ăn uống gì, kể theo nhóm dễ xem nha",
    "Shop tóm tắt mặt hàng chính cho chị lướt qua với",
])
async def test_catalog_question_lists_product_groups(tmp_path, message):
    reply = await _first_reply(tmp_path, message)
    assert "Yến chưng hũ" in reply and "Rong nho" in reply and "Hộp quà yến" in reply
