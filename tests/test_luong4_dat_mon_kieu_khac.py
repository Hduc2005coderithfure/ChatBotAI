"""Luồng 4 (25/12/2026): khách đặt món kiểu nói khác, gửi tên trước món, dặn cách giao; bước nhận đơn ở lại bộ não tại máy.

Lỗi gốc từ bộ 50 câu lạ chạy trên hệ thống thật:
- "hai hũ", "cặp hộp", "một túi … loại ký", "Dành/Cột cho mình…", "Em cần…" không đọc ra món.
- Gửi tên trước khi chọn món thì bot báo "kiểm tra lại với bộ phận kho".
- Lời dặn giao ("gửi chú bảo vệ", "trước 17h vắng") bị bỏ qua, không ghi vào đơn.
- Gemini trả lời ở bước nhận đơn: mời chốt khi chưa đọc lại đơn, bỏ mất tên người nhận.
"""
import csv

import httpx
import pytest

from app.brain_tiers import must_stay_on_local_brain
from app.catalog_lookup import fix_order_typos
from app.config import Settings
from app.main import create_app
from app.mvp_engine import _split_order_contact, delivery_note_in


def _app(tmp_path):
    return create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "t.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sh"), LOCAL_UPLOADS_DIR=str(tmp_path / "up"), GEMINI_API_KEY="", QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))


async def _chat(tmp_path, turns, confirm=False):
    app = _app(tmp_path)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        replies, draft = [], {}
        for turn in turns:
            body = (await client.post("/api/v1/chat/messages", json={"message": turn})).json()
            replies.append(str(body.get("reply")))
            draft = body.get("draft_order") or draft
        order = None
        if confirm:
            r = await client.post("/api/v1/orders/confirm", json={"draft_id": draft["draft_id"], "version": int(draft.get("version") or 1)})
            assert r.status_code == 200, r.text
            rows = list(csv.DictReader((tmp_path / "sh" / "Orders.csv").open(encoding="utf-8-sig")))
            order = rows[-1]
    return replies, {i["product_code"]: i["qty"] for i in (draft or {}).get("items", [])}, draft, order


@pytest.mark.parametrize("message,expected", [
    ("Dành mình hai hũ lẻ yến không đường DTNest", "lấy cho mình 2 hũ lẻ yến không đường DTNest"),
    ("Cột cho chị một túi lưới thạch Okinawa loại ký nhé.", "lấy cho chị 1 túi lưới thạch Okinawa loại 1kg nhé."),
    ("Em cần cặp hộp rong nho Khasea", "Em lấy 2 hộp rong nho Khasea"),
    ("2 hũ lẻ 70ml đông trùng DTNest cho mình", "lấy 2 hũ lẻ 70ml đông trùng DTNest cho mình"),
    ("Năm nay mua quà gì", "Năm nay mua quà gì"),  # "năm" không đứng trước quy cách: giữ nguyên
    ("hộp đôi chè yến", "hộp chè yến 2 chén"),  # tên hộp 2 chén trong danh mục, không phải 2 phần
])
def test_spoken_quantities_and_order_verbs_become_plain_orders(message, expected):
    assert fix_order_typos(message) == expected


def test_question_with_number_word_is_not_turned_into_an_order():
    assert not fix_order_typos("Một hũ dùng mấy ngày?").lower().startswith("lấy")


@pytest.mark.parametrize("message,draft,ctx,expected", [
    ("lấy 2 hộp quà yến đường phèn", None, {}, True),
    ("cho mình 3 hũ tứ vị", None, {}, True),
    ("TEST 4B-07, 0900004807", None, {}, True),
    ("12 Lý Thường Kiệt, phường Phước Tiến, Nha Trang", None, {}, True),
    ("ok", {"items": [{"product_code": "KN-YDP70", "qty": 1}]}, {}, True),
    ("đúng rồi", None, {"pending_post_order_confirm": {"kind": "CANCEL"}}, True),
    ("yến cho bà bầu loại nào tốt?", None, {}, False),
    ("tư vấn giúp mình 2 hộp quà biếu sếp", None, {}, False),
    ("mình muốn gặp nhân viên", None, {}, False),  # chuyển nhân viên là luồng 5: không đổi tuyến
    ("bé 3 tuổi ăn được không", None, {}, False),
])
def test_order_taking_turns_stay_on_local_brain(message, draft, ctx, expected):
    assert must_stay_on_local_brain(message, active_draft=draft, ctx=ctx) is expected


@pytest.mark.parametrize("message,name,phone,addr", [
    ("Baby Joy xoài một hộp ạ; phiếu TEST 4B-17, về 104 Phan Đăng Lưu, TP.HCM.", "TEST 4B-17", None, "104 Phan Đăng Lưu, TP.HCM"),
    ("e lấy 1 hộp quà KhaNest. 101 Phố Huế, Hà Nội là nhà em, 0900004822 là đt", None, "0900004822", "101 Phố Huế, Hà Nội"),
    ("TEST 4B-25 / gọi 0900004825 / 214 Khâm Thiên, Hà Nội; hũ Taurine + Lysine 70ml × 2", "TEST 4B-25", "0900004825", "214 Khâm Thiên, Hà Nội"),
])
def test_contact_fields_are_split_from_items(message, name, phone, addr):
    parts = _split_order_contact(message, None)
    assert parts["name"] == name and parts["phone"] == phone and parts["addr"] == addr
    assert parts["items"]


@pytest.mark.parametrize("message,expected", [
    ("Mình họp suốt, gửi chú trực bảo vệ hộ mình là được 🛡️", "Mình họp suốt, gửi chú trực bảo vệ hộ mình là được"),
    ("Trước 17h mình vắng, canh qua sau mốc đó hộ nhé.", "Trước 17h mình vắng, canh qua sau mốc đó"),
    ("Giao buổi sáng được không?", None),
    ("Shop mở cửa mấy giờ", None),
    ("lấy 2 hũ giao buổi chiều", None),  # có món: để luồng đặt hàng đọc
])
def test_delivery_note_is_read_only_from_instructions(message, expected):
    assert delivery_note_in(message) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("message,expected", [
    ("Dành mình hai hũ lẻ yến không đường DTNest, lấy đúng loại 70ml 📦", {"DT-YKD70": 2}),
    ("Cột cho chị một túi lưới thạch thanh rong nho Okinawa loại ký nhé.", {"TTRN1000": 1}),
    ("2 hũ lẻ 70ml đông trùng hạ thảo DTNest cho mình, đừng xếp vô lốc.", {"DT-YDT70": 2}),
    ("Em cần cặp hộp rong nho tách nước Khasea, tính giùm hai hộp.", {"KS-RN100": 2}),
])
async def test_spoken_orders_fill_the_cart(tmp_path, message, expected):
    replies, cart, _, _ = await _chat(tmp_path, [message])
    assert cart == expected, replies[-1]
    assert "kiểm tra lại với bộ phận kho" not in replies[-1]


@pytest.mark.asyncio
async def test_name_sent_before_items_is_kept_and_bot_asks_for_the_product(tmp_path):
    replies, cart, draft, _ = await _chat(tmp_path, ["Mình gửi trước tên để lát khỏi gõ lại nha, TEST 4B-07.", "2 hũ yến đường phèn KhaNest nha"])
    assert "TEST 4B-07" in replies[0] and "sản phẩm" in replies[0]
    assert "bộ phận kho" not in replies[0]
    assert cart == {"KN-YDP70": 2} and draft["customer_name"] == "TEST 4B-07"


@pytest.mark.asyncio
async def test_delivery_note_is_recorded_asks_missing_fields_and_lands_on_the_order(tmp_path):
    replies, cart, _, order = await _chat(tmp_path, [
        "lấy 1 hộp quà DTNest đường phèn",
        "Mình họp suốt, gửi chú trực bảo vệ hộ mình là được 🛡️",
        "TEST 4B-15, 0900004815, 12 Lý Thường Kiệt, Hà Nội",
    ], confirm=True)
    assert "ghi chú giao hàng" in replies[1] and "số điện thoại" in replies[1]
    assert cart == {"DT-YDP70HQ": 1}
    assert "bảo vệ" in order["delivery_note"]
