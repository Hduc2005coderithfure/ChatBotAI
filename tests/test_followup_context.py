"""Hồi quy phiên Admin #086d7636: câu nối tiếp ngắn phải bám đúng dòng sản phẩm đang tư vấn."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.ai_prompt_spec import sanitize_plain_text_reply
from app.catalog_lookup import parse_budget_range
from app.config import Settings
from app.curated_answers import parse_budget
from app.main import create_app


@pytest_asyncio.fixture()
async def appf(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="followup-context-secret-key-32chars!!",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


async def _talk(app, messages: list[str]) -> list[dict]:
    out = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        for m in messages:
            out.append((await client.post("/api/v1/chat/messages", json={"message": m})).json())
    return out


@pytest.mark.asyncio
async def test_kids_followups_stay_in_kids_line(appf):
    r = await _talk(appf, ["Tư vấn yến cho trẻ 4 tuổi cho tôi", "còn sản phẩm nào khác tương tự không", "tôi muốn tham khảo thêm", "sản phẩm đâu"])
    for body in r[1:]:
        reply = body["reply"]
        assert "trẻ em" in reply, reply
        assert "đường phèn 70ml" not in reply, reply
        assert "thoải mái trao đổi thêm" not in reply, reply
        assert body["images"], reply
    assert "Sữa yến" in r[1]["reply"]


@pytest.mark.asyncio
async def test_order_one_lock_uses_kids_product(appf):
    r = await _talk(appf, ["Tư vấn yến cho trẻ 4 tuổi cho tôi", "tôi một lốc đi"])
    assert r[1]["draft_order"] is not None
    assert r[1]["draft_order"]["items"][0]["product_code"] == "KN-YKT70L6"


@pytest.mark.asyncio
async def test_gift_more_and_all(appf):
    r = await _talk(appf, ["tôi muốn mua quà biếu ông bà", "CÒn loại nào khác không"])
    assert "không đường" in r[0]["reply"]
    assert "đã giới thiệu hết" not in r[1]["reply"]
    assert "320.000đ" in r[1]["reply"]


@pytest.mark.asyncio
async def test_this_product_detail_and_box_format(appf):
    r = await _talk(appf, ["Ông bà lớn tuổi kiêng đường dùng yến nào", "cho tôi thêm thông tin về sản phẩm này đi", "Có loại hộp nào"])
    assert "Isomalt" in r[1]["reply"] and "Chè" not in r[1]["reply"]
    assert "290.000đ" in r[2]["reply"] and "hết hàng" not in r[2]["reply"]


@pytest.mark.asyncio
async def test_both_and_prices_yen_che(appf):
    r = await _talk(appf, ["Yến chưng và yến chè luôn", "Cả 2"])
    assert "250.000đ" in r[0]["reply"] and "240.000đ" in r[0]["reply"]
    assert "ngoài chuyên môn" not in r[1]["reply"]
    assert "Chè" in r[1]["reply"] and "Hộp quà yến" in r[1]["reply"]


@pytest.mark.parametrize(
    "msg,must,must_not",
    [
        ("Mẹ mình đang mang thai tháng thứ 5, shop có sản phẩm nào?", "bác sĩ", "Hộp quà"),
        ("Mình ăn chay trường, shop có sản phẩm nào?", "rong nho", "Yến chưng"),
        ("Có sản phẩm nào không dùng đường kính không?", "Isomalt", "Thạch"),
        ("muốn mua số lượng lớn", "bao nhiêu", "ngoài chuyên môn"),
        ("Mình muốn mua quà cho sếp.", "380.000đ", "không có bán"),
        ("Tìm sản phẩm dùng cho bé trong khoảng 200.000–300.000đ.", "296.000đ", "38.000đ"),
        ("Hộp 240.000đ có gì", "KhaNest Hộp quà yến chưng đường phèn", "kiểm tra lại"),
        ("Mình muốn mua rong nho, không lấy yến", "190.000đ", "Yến chưng"),
        ("Mình kiêng ngọt, nhưng tìm hộp yến đường phèn rẻ nhất nhé.", "240.000đ", "chưa phù hợp"),
        ("Mình muốn sản phẩm ngoài yến, nhưng gợi ý thêm chè tổ yến cũng được.", "thạch rong nho", "còn hàng"),
        ("Sao có 1 dòng yến cho người già thôi hả", "không đường", "1.000đ"),
    ],
)
@pytest.mark.asyncio
async def test_single_question_rules(appf, msg, must, must_not):
    body = (await _talk(appf, [msg]))[0]
    assert must in body["reply"], body["reply"]
    assert must_not not in body["reply"], body["reply"]
    assert body["handoff"]["requested"] is False


@pytest.mark.asyncio
async def test_budget_followup_within_context(appf):
    r = await _talk(appf, ["Mình muốn mua rong nho, không lấy yến", "Có loại nào dưới 100.000đ"])
    assert "Yến" not in r[1]["reply"], r[1]["reply"]
    assert "70.000đ" in r[1]["reply"]


def test_literal_backslash_n_and_line_budget_parse():
    assert sanitize_plain_text_reply("Dạ\\n- A") == "Dạ\n- A"
    assert parse_budget_range("Sao có 1 dòng yến cho người già thôi hả") == (None, None)
    assert parse_budget("khoảng 200.000–300.000đ") == (200000, 300000)


@pytest.mark.parametrize(
    "opener,follow,must,must_not",
    [
        ("Rong nho tách nước có những loại nào", "giá bao nhiêu", "190.000đ", "Anh/chị đang tìm"),
        ("Rong nho tách nước có những loại nào", "thông tin sản phẩm này", "rong nho", "gửi em tên"),
        ("Yến tươi thố 800g", "thông tin sản phẩm này", "thố 800g", "gửi em tên"),
        ("Sữa yến cho bé có không", "tôi lấy 1 lốc đi", "chưa có loại lốc", "đường phèn"),
        ("Chè tổ yến có gì", "tôi lấy 1 lốc đi", "chưa có loại lốc", "đường phèn"),
        ("Yến không đường có loại nào", "có loại nào rẻ hơn không", "37.000đ", "trẻ em"),
        ("Cho tôi xem yến đông trùng hạ thảo", "giá bao nhiêu", "380.000đ", "số mấy"),
        ("Nước trái cây Baby Joy có vị gì", "tất cả đi", "Việt quất", "Yến chưng"),
        ("Thạch rong nho có những loại nào", "có loại hộp nào", "216.000đ", "Rong nho tách nước"),
        ("Yến cho bé 5 tuổi", "có loại hộp nào", "296.000đ", "đường phèn (6"),
    ],
)
@pytest.mark.asyncio
async def test_followups_keep_context_for_every_line(appf, opener, follow, must, must_not):
    r = await _talk(appf, [opener, follow])
    reply = r[1]["reply"]
    assert must.lower() in reply.lower(), reply
    assert must_not not in reply, reply
    assert r[1]["handoff"]["requested"] is False


def test_closing_question_matches_shown_products():
    import csv
    from app.catalog_lookup import _KNOWN_CODES_WITH_LOC, build_friendly_recipient_and_need_question as q

    rows = {r["product_code"]: r for r in csv.DictReader(open(Path(__file__).resolve().parents[1] / "seed" / "Products.csv", encoding="utf-8"))}
    assert _KNOWN_CODES_WITH_LOC == {c for c in rows if c.endswith("L6")}
    gifts = [rows["DT-YDP70HQ"], rows["KN-YDP70HQ"], rows["CYH2"]]
    out = q(gifts, "hộp quà cao cấp tối đa 300.000đ", {"recipient": "be"})
    assert "bé" not in out and "Lốc" not in out
    sugar_free = [rows["DT-YKD70"], rows["DT-YKD70HQ"]]
    out = q(sugar_free, "có", {"recipient": "be", "dietary": "khong_duong"})
    assert "bé" not in out and "Lốc" not in out
