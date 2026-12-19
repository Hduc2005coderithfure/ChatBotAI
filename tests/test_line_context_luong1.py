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


# ===== Test 100 câu luồng 1 (18/12): câu đã duyệt và các cách hỏi khác =====

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "turns,must,must_not",
    [
        # Câu chung
        (["Hi shop, hôm nay shop có mở cửa không?"], ["07:30 đến 21:00"], []),
        (["Chào em, chị mới biết shop lần đầu, shop mình bán gì vậy em?"], ["Yến chưng hũ", "Rong nho"], ["Vị Dâu"]),
        (["Cho mình xem menu"], ["Yến chưng hũ", "Chè yến"], ["ngoài chuyên môn"]),
        (["gia sao shop"], ["37.000đ/hũ"], ["ngoài chuyên môn"]),
        (["Em là người thật hay robot vậy?"], ["trợ lý AI"], []),
        (["Sản phẩm nào rẻ nhất shop?"], ["37.000đ"], []),
        (["Món nào đắt nhất bên mình vậy?"], ["1.200.000đ"], []),
        (["mình chưa biết mua gì hết, shop gợi ý đi"], ["Nhà dùng", "Đi biếu"], ["nhân viên"]),
        (["iens chung co may loai z"], ["Không đường", "Tứ vị", "Đông trùng"], []),
        (["Có loại nào dưới 50k không?"], ["37.000đ", "38.000đ", "46.000đ"], []),
        (["tầm 300k thì có gì?"], ["290.000đ", "300.000đ", "320.000đ"], []),
        (["Baby Joy có mấy vị?"], ["4 vị", "Việt quất đang tạm hết"], []),
        (["Thôi để mình xem thêm đã nhé"], ["thoải mái"], ["gia đình"]),
        # Trả lời đúng ý hỏi
        (["khay với lốc khác gì nhau?"], ["màng co", "264.000đ"], ["trẻ em"]),
        (["loại nào nhiều yến nhất?"], ["35%"], ["KhaNest"]),
        (["Yến chưng uống lạnh hay uống nóng ngon hơn?"], ["uống lạnh"], []),
        (["rong nho la gi vay shop"], ["rong biển"], []),
        (["mua lốc có rẻ hơn mua lẻ không?"], ["6.000đ", "16.000đ"], []),
        (["Mua lốc đông trùng có rẻ hơn mua lẻ không"], ["bằng giá mua lẻ", "360.000đ"], ["6.000đ."]),
        # Nhớ ngữ cảnh
        (["yến đường phèn có mấy loại?", "loại 6 hũ á"], ["216.000đ", "254.000đ"], ["37.000đ"]),
        (["yen dong trung ha thao gia bn", "hop qua mau gi v shop"], ["xanh hoàng gia"], []),
        (["Có yến cho bé không?", "loại canxi á", "loại kia thì sao?"], ["Taurine"], []),
        (["Yến tứ vị là gồm những vị gì?", "có hộp quà không?", "giá bao nhiêu?"], ["320.000đ"], ["50.000đ"]),
        (["Yến tươi thố 800g là sao shop?", "dùng được mấy lần?"], ["8 đến 11 lần"], ["1.200.000đ"]),
        (["Rong nho có mấy loại?", "hộp 12 gói thì sao"], ["190.000đ"], ["85.000đ"]),
        (["shop co rog nho hok", "bn 1 hop v"], ["85.000đ", "190.000đ"], ["Thạch"]),
        (["Thạch rong nho loại mềm có không?", "mấy vị vậy shop?", "còn loại túi lưới thì sao?", "túi lớn đi"], ["120.000đ"], ["60.000đ"]),
        (["Cho mình xem rong nho", "thôi cho xem yến đi", "hộp đi"], ["240.000đ", "380.000đ"], ["Rong nho"]),
        (["Chè yến có những vị nào?", "hộp 4 chén bao nhiêu?"], ["480.000đ"], ["250.000đ", "600.000đ"]),
        (["Cho xem yến đông trùng", "thế loại không đường thì sao?", "hai loại đó loại nào nhiều yến hơn?"], ["35%", "30%"], ["Chè"]),
        (["Có hộp quà yến nào đẹp không?", "loại nào sang hơn?", "cho xem cái màu đỏ"], ["240.000đ", "đỏ"], []),
        (["Cho mình xem hộp quà yến", "cái nào rẻ nhất"], ["240.000đ"], ["110.000đ"]),
    ],
)
async def test_luong1_100_cau(app, turns, must, must_not):
    last = (await _chat(app, turns))[-1]
    for m in must:
        assert m in last, last
    for m in must_not:
        assert m not in last, last


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "turns,must,must_not",
    [
        # Khách đã nêu loại, đối tượng hoặc số lượng: luật chung phải nhường
        (["hộp quà đông trùng giá bao nhiêu"], ["380.000đ"], ["240.000đ"]),
        (["hộp quà không đường cho người tiểu đường xem giá"], ["290.000đ"], ["đường phèn"]),
        (["Cho mình xem hộp quà cho bé"], ["trẻ em"], ["380.000đ"]),
        (["con mình 3 tuổi dùng loại nào, gợi ý đi"], ["trẻ em"], ["Nhà dùng"]),
        (["rong nho uống nóng được không"], [], ["lắc nhẹ"]),
        (["Cho mình xem rong nho", "có hộp nào màu đỏ không"], [], ["KhaNest"]),
        (["Cho mình xem rong nho", "loại nào bán chạy nhất"], [], ["tứ vị"]),
        (["Cho mình xem thạch mềm", "thạch thanh có mấy vị"], ["3 vị"], ["216.000đ"]),
        (["Cho mình đặt vài hộp quà yến chưng đường phèn nhé"], ["số lượng"], []),
        (["yến đường phèn loại nào rẻ nhất"], ["rẻ nhất là KhaNest", "37.000đ"], ["290.000đ"]),
        (["6 hũ yến không đường DTNest có được freeship không"], ["ship"], []),
        (["ai vậy shop, ai ship cho mình"], ["giao"], ["trợ lý AI"]),
    ],
)
async def test_luong1_general_rules_yield_to_specifics(app, turns, must, must_not):
    last = (await _chat(app, turns))[-1]
    for m in must:
        assert m in last, last
    for m in must_not:
        assert m not in last, last
