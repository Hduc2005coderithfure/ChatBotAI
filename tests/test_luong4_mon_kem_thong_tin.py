"""Luồng 4 (25/12/2026): khách gửi món kèm tên, SĐT, địa chỉ trong một tin thì ghi đủ cả món lẫn thông tin nhận.

Lỗi gốc: lời mở đầu trước số lượng ("gửi e", "lên giúp e") không bỏ được nên bot không đọc ra món,
chỉ ghi thông tin nhận rồi hỏi lại "Mình muốn đặt sản phẩm nào".
"""
import tempfile

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.mvp_engine import _extract_item_requests, _split_order_contact, _strip_order_lead
from app.sheets_store import LocalCsvSheetsStore


def _app(tmp_path):
    return create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "t.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sh"), LOCAL_UPLOADS_DIR=str(tmp_path / "up"), GEMINI_API_KEY="", QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))


async def _send(tmp_path, turns):
    app = _app(tmp_path)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        for turn in turns:
            body = (await client.post("/api/v1/chat/messages", json={"message": turn})).json()
    draft = body.get("draft_order") or {}
    return {i["product_code"]: i["qty"] for i in draft.get("items", [])}, draft, body["reply"]


@pytest.mark.parametrize("item,expected", [
    ("gửi e 2 lốc yến phèn KhaNest", "2 lốc yến phèn KhaNest"),
    ("lên giúp e 1 khay màng co yến đường phèn DTNest", "1 khay màng co yến đường phèn DTNest"),
    ("gửi mik 1 hộp Okinawa 240g loại 12 gói", "1 hộp Okinawa 240g loại 12 gói"),
    ("2 hộp quà tứ vị", "2 hộp quà tứ vị"),
    ("hộp yến 2 hũ", "hộp yến 2 hũ"),  # lời trước số có nhắc món: giữ nguyên
])
def test_strip_order_lead_only_drops_words_without_product(item, expected):
    assert _strip_order_lead(item) == expected


def test_split_reads_test_names_and_name_before_address():
    parts = _split_order_contact("gửi anh 2 hộp biếu DTNest đường phèn với 3 hũ lẻ DTNest đông trùng, TEST L4 M09 nhận tại 45 Nguyễn Trãi, Hà Nội, 0900000509")
    assert parts["name"] == "TEST L4 M09"
    assert parts["addr"] == "45 Nguyễn Trãi, Hà Nội"
    assert parts["items"] == ["gửi anh 2 hộp biếu DTNest đường phèn", "3 hũ lẻ DTNest đông trùng"]
    parts = _split_order_contact("gửi anh 2 hộp quà DTNest, TEST 9 địa chỉ 45 Nguyễn Trãi, Hà Nội, 0900000509")
    assert parts["name"] == "TEST 9" and parts["addr"] == "45 Nguyễn Trãi, Hà Nội"
    parts = _split_order_contact("Mình lấy 1 hũ yến đường phèn KhaNest 70ml, giao cho TEST 9, 0900000609, 32 Trần Phú, Khánh Hòa")
    assert parts["name"] == "TEST 9" and parts["phone"] == "0900000609"


@pytest.mark.parametrize("message,expected", [
    ("đặt 1 hộp Okinawa 240g loại 12 gói", [("DT-RH240", 1)]),
    ("đặt 1 hộp okinawa 100g loai 5 goi", [("DT-RH100", 1)]),
    ("đặt 2 túi lưới thạch Okinawa loại 1 kí", [("TTRN1000", 2)]),
    ("đặt 1 hộp thạch mềm 12 gói", [("TM4V", 1)]),
    ("đặt 1 khay màng co yến đường phèn DTNest và 1 zip Okinawa 100g", [("DT-YDP70C", 1), ("DT-RT100", 1)]),
])
def test_weight_and_zip_pick_the_right_pack(message, expected):
    catalog = LocalCsvSheetsStore("seed", tempfile.mkdtemp()).load_catalog()
    found, error = _extract_item_requests(message, catalog, [], False, None)
    assert error is None
    assert [(p["product_code"], q) for p, q in found] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("turns,expected,name", [
    (["gửi e 2 lốc yến phèn KhaNest, tên TEST L4 M06, 0900000506, 18 Trần Phú, Đà Nẵng"], {"KN-YDP70L6": 2}, "TEST L4 M06"),
    (["gửi mik 1 hộp Okinawa 240g loại 12 gói, TEST L4 M10, 0900000510, 33 Lê Duẩn, Đà Nẵng"], {"DT-RH240": 1}, "TEST L4 M10"),
    (["lên giúp e 1 khay màng co yến đường phèn DTNest với 1 zip Okinawa 100g, nhận TEST L4 M07, 0900000507, 65 Lê Lợi, TP.HCM"],
     {"DT-YDP70C": 1, "DT-RT100": 1}, "TEST L4 M07"),
    (["gửi anh 2 hộp biếu DTNest đường phèn với 3 hũ lẻ DTNest đông trùng, TEST L4 M09 nhận tại 45 Nguyễn Trãi, Hà Nội, 0900000509"],
     {"DT-YDP70HQ": 2, "DT-YDT70": 3}, "TEST L4 M09"),
    (["gửi e 2 lốc yến phèn KhaNest, tên Trần Thị Lan, 0905123456, 18 Trần Phú, Đà Nẵng"], {"KN-YDP70L6": 2}, "Trần Thị Lan"),
])
async def test_order_with_contact_in_one_message_keeps_items(tmp_path, turns, expected, name):
    cart, draft, reply = await _send(tmp_path, turns)
    assert cart == expected
    assert draft.get("customer_name") == name
    assert "Mình muốn đặt sản phẩm nào" not in reply


@pytest.mark.asyncio
async def test_gift_box_without_brand_with_purpose_tail_defaults_khanest(tmp_path):
    cart, _, reply = await _send(tmp_path, ["mik lấy 1 hộp yến đg fèn để đem biếu á"])
    assert cart == {"KN-YDP70HQ": 1}
    assert "DTNest" in reply and "290.000đ" in reply
