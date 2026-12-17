"""Hồi quy luồng 1 (17/12): chào kèm câu hỏi, khóa đúng dòng khi khách gõ cụt."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.line_context import strip_leading_greeting
from app.main import create_app


@pytest_asyncio.fixture()
async def app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="luong-1-line-context-secret-key-32chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=200,
    )
    a = create_app(settings)
    async with a.router.lifespan_context(a):
        yield a


async def _chat(app, messages):
    out = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        for m in messages:
            out.append((await c.post("/api/v1/chat/messages", json={"message": m})).json()["reply"])
    return out


@pytest.mark.parametrize(
    "msg,expected",
    [
        ("Chào shop, sữa yến cho bé có loại nào?", "sữa yến cho bé có loại nào?"),
        ("Shop ơi, chè yến có những vị nào?", "chè yến có những vị nào?"),
        ("Hi shop, rong nho Okinawa có gói nhỏ không?", "rong nho Okinawa có gói nhỏ không?"),
        ("Chào shop", "Chào shop"),
        ("chào shop ạ", "chào shop ạ"),
        ("Chào bạn, ok", "Chào bạn, ok"),
    ],
)
def test_strip_leading_greeting(msg, expected):
    assert strip_leading_greeting(msg) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "msg,must",
    [
        ("Chào shop, yến chưng KhaNest có những loại nào vậy?", ["KhaNest", "37.000đ"]),
        ("Chào shop, DTNest có yến chưng không đường ko?", ["không đường", "45.000đ", "290.000đ"]),
        ("Chào shop, sữa yến cho bé có loại nào?", ["Sữa yến", "60.000đ", "230.000đ"]),
    ],
)
async def test_greeting_with_question_answers_question(app, msg, must):
    (r,) = await _chat(app, [msg])
    assert "Siêu thị DT chào" not in r
    for m in must:
        assert m in r


@pytest.mark.asyncio
async def test_che_yen_context_kept(app):
    r = await _chat(app, ["Shop ơi, chè yến có những vị nào?", "Rong nho với ngũ vị hả?", "co hop 2 chen hok", "Hộp đó đi"])
    assert "chè" in r[1].lower() and "tách nước" not in r[1]
    assert "Hộp 2 chè yến" in r[2] and "250.000đ" in r[2]
    assert "Hộp 2 chè yến" in r[3] and "Rong nho tách nước" not in r[3]


@pytest.mark.asyncio
async def test_sua_yen_context_kept(app):
    r = await _chat(app, ["Chào shop, sữa yến cho bé có loại nào?", "khay may hu vay", "Có lốc như yến chưng không?", "Khay đi"])
    assert "230.000đ" in r[1]
    assert "chưa có loại lốc" in r[2]
    assert "Sữa yến" in r[3] and "230.000đ" in r[3] and "266.000đ" not in r[3]


@pytest.mark.asyncio
async def test_thach_small_pick(app):
    r = await _chat(app, ["Shop ơi, thạch rong nho có những dạng nào?", "Loại túi lưới á", "Túi đi", "loai nho thui nhe"])
    assert "túi lưới 500gr" in r[3] and "60.000đ" in r[3]
    assert "Rong nho tách nước" not in r[3]


@pytest.mark.asyncio
async def test_sugar_free_has_no_loc(app):
    r = await _chat(app, ["Mình muốn xem yến chưng DTNest", "Lọc không đường thì sao?"])
    assert "chưa có loại lốc" in r[1] and "đường phèn" not in r[1]


@pytest.mark.asyncio
async def test_khasea_has_no_small_pack(app):
    r = await _chat(app, ["Rong nho Okinawa với Khánh Hòa khác loại hả?", "Khánh Hòa có gói nhỏ không?"])
    assert "Khasea" in r[1] and "75.000đ" in r[1] and "Okinawa" not in r[1]


@pytest.mark.asyncio
async def test_baby_joy_flavor_not_seaweed(app):
    (r,) = await _chat(app, ["Nước trái cây yến rong nho vị xoài còn ko ạ?"])
    assert "Baby Joy" in r and "Xoài" in r and "Rong nho tách nước" not in r
    (r2,) = await _chat(app, ["Nước trái cây Baby Joy vị việt quất có không?"])
    assert "tạm hết hàng" in r2
