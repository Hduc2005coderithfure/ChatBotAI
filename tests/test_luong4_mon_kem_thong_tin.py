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


@pytest.mark.parametrize("message,name,addr", [
    # tỉnh/thành đứng riêng là địa chỉ, không phải tên người nhận
    ("Đặt 2 chén chè yến ngũ vị DTNest, TEST 4-25, 0900004025, 33 Hồng Bàng, Nha Trang, Khánh Hòa.", "TEST 4-25", "33 Hồng Bàng, Nha Trang, Khánh Hòa"),
    # tên có chữ trùng món sau nhãn "người nhận"
    ("Lấy giùm mình 1 lốc yến tứ vị DTNest, người nhận Ngọc Yến, 0900004002, địa chỉ 55 Lê Hồng Phong, Nha Trang, Khánh Hòa.", "Ngọc Yến", "55 Lê Hồng Phong, Nha Trang, Khánh Hòa"),
    # "Phan" viết hoa là tên đường, không phải "phần"
    ("Cho mình đặt 2 hũ lẻ yến đường phèn KhaNest, tên TEST 4-07, SĐT 0900004007, giao 49 Phan Đình Phùng, Nha Trang, Khánh Hòa.", "TEST 4-07", "49 Phan Đình Phùng, Nha Trang, Khánh Hòa"),
    # "TP. Huế" không bị cắt câu
    ("Mình lấy 1 hộp quà yến đông trùng hạ thảo DTNest tặng thầy, số điện thoại 0900004024, địa chỉ 108 Phan Bội Châu, TP. Huế, Thừa Thiên Huế.", None, "108 Phan Bội Châu, TP. Huế, Thừa Thiên Huế"),
    # tên thử ở giữa câu, có nhãn và lời đệm
    ("Ghi tên nhận hàng TEST 4-20 giúp mình nha.", "TEST 4-20", None),
    # địa chỉ bắt đầu bằng chung cư, dính sau món
    ("Đặt 1 hộp quà yến đông trùng hạ thảo DTNest giao về Chung cư Mường Thanh Viễn Triều, tầng 5 phòng 502, Nha Trang, Khánh Hòa.", None, "Chung cư Mường Thanh Viễn Triều, tầng 5 phòng 502, Nha Trang, Khánh Hòa"),
])
def test_split_never_takes_places_as_names(message, name, addr):
    out = _split_order_contact(message)
    assert out["name"] == name and out["addr"] == addr, out


@pytest.mark.asyncio
async def test_phone_only_message_does_not_record_garbage_name_or_address(tmp_path):
    _, _, reply = await _send(tmp_path, ["Số 0900000621, giao một đợt vào thứ Sáu tuần tới tại Nha Trang nhé."])
    assert "SĐT 0900000621" in reply and "địa chỉ" not in reply and "tên " not in reply


@pytest.mark.parametrize("message,expected", [
    ("đặt 1 hũ sữa yến trẻ em DTNest", "DT-STK70"),  # sữa yến, không phải yến chưng trẻ em
    ("đặt 1 khay 4 hũ sữa yến trẻ em DTNest", "DT-STK70C4"),
    ("đặt 2 hũ yến trẻ em DTNest", "DT-YK70"),
    ("đặt 1 hộp chè yến cao cấp Premium 4 chén DTNest", "HCYTT"),  # Premium là hộp HCYTT
    ("đặt 1 hộp chè yến cao cấp 4 chén DTNest", "CYH4"),
])
def test_milk_and_premium_pick_the_right_product(message, expected):
    cat = LocalCsvSheetsStore("seed", tempfile.mkdtemp()).load_catalog()
    found, err = _extract_item_requests(message, cat, [], False, None)
    assert err is None and [p["product_code"] for p, _ in found] == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("turns,expected,name", [
    # câu đặt 3 món có sữa yến kèm thông tin nhận: ghi đủ 3 món
    (["Đặt giúp chị 1 hũ sữa yến trẻ em DTNest, 1 hộp thạch thanh rong nho Okinawa 3 vị và 1 túi lưới thạch thanh rong nho 1kg; người nhận TEST 4-28, SĐT 0900004028, địa chỉ 12 Đống Đa, Nha Trang, Khánh Hòa."],
     {"DT-STK70": 1, "TTRN": 1, "TTRN1000": 1}, "TEST 4-28"),
    # tên gõ thường không dấu sau nhãn "ten"
    (["cho minh dat 2 hu le yen dong trung ha thao dtnest", "ten tran quoc bao, sdt 0900004006, dia chi 42 Le Thanh Ton, Nha Trang, Khanh Hoa"],
     {"DT-YDT70": 2}, "tran quoc bao"),
    # đơn đang có, khách gửi riêng tên thử
    (["Đặt 1 hộp quà yến tứ vị DTNest làm quà cưới nha shop, sđt 0900004022, giao 93 Phan Chu Trinh, Nha Trang, Khánh Hòa.", "Tên người nhận TEST 4-22 nhé."],
     {"DT-YTV70HQ": 1}, "TEST 4-22"),
    # "ở 19 …" là địa chỉ, "anh Tư" là tên
    (["Đặt 1 khay màng co yến đường phèn DTNest nhé shop.", "Gửi anh Tư, số 0900004005, ở 19 Bùi Thị Xuân, TP. Quy Nhơn, Bình Định."],
     {"DT-YDP70C": 1}, "Tư"),
])
async def test_names_and_items_kept_in_harder_messages(tmp_path, turns, expected, name):
    cart, draft, _ = await _send(tmp_path, turns)
    assert cart == expected and draft.get("customer_name") == name, (cart, draft.get("customer_name"))


def test_address_cleanup_and_phone_length_notice():
    from app.followup_answers import clean_address
    from app.mvp_engine import _split_order_contact

    assert clean_address("14 Lý Nam Đế, Nha Trang, Khánh Hòa, liên hệ qua mail test436@gmail.com") == "14 Lý Nam Đế, Nha Trang, Khánh Hòa"
    assert clean_address("145 Cách Mạng Tháng 8, Quận 3, TP.HCM giúp chị nhé, chị gửi cho người thân") == "145 Cách Mạng Tháng 8, Quận 3, TP.HCM"
    short = _split_order_contact("Lấy 1 khay 6 hũ yến trẻ em DTNest, tên TEST 4-32, sđt 090000432, địa chỉ 58 Hoàng Diệu, Nha Trang, Khánh Hòa.")
    assert short and short["bad_phone"] == "090000432" and not short["phone"]
    long_ = _split_order_contact("Đặt 1 hộp quà yến trẻ em DTNest, người nhận TEST 4-33, địa chỉ 81 Nguyễn Công Trứ, Đắk Lắk, đt 09000040339.")
    assert long_ and long_["bad_phone"] == "09000040339" and not long_["phone"]


def test_wrong_length_phone_says_too_few_or_too_many_digits(tmp_path):
    import asyncio, httpx
    from app.config import Settings
    from app.main import create_app

    app = create_app(Settings(_env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="",
                              LOCAL_SQLITE_PATH=str(tmp_path / "a.db"), LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "s"), LOCAL_UPLOADS_DIR=str(tmp_path / "u"),
                              GEMINI_API_KEY="", QWEN_ENABLED=False, N8N_WEBHOOK_URL="", RATE_LIMIT_MAX_REQUESTS=99999))

    async def run(msg):
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            await c.post("/api/v1/sessions", json={"reset": True})
            return (await c.post("/api/v1/chat/messages", json={"message": msg})).json()

    few = asyncio.run(run("Lấy 1 khay 6 hũ yến trẻ em DTNest, tên TEST 4-32, sđt 090000432, địa chỉ 58 Hoàng Diệu, Nha Trang, Khánh Hòa."))
    assert "thiếu số" in few["reply"] and not (few["draft_order"] or {}).get("customer_phone")
    many = asyncio.run(run("Đặt 1 hộp quà yến trẻ em DTNest, người nhận TEST 4-33, địa chỉ 81 Nguyễn Công Trứ, Đắk Lắk, đt 09000040339."))
    assert "thừa số" in many["reply"] and not (many["draft_order"] or {}).get("customer_phone")


def test_street_named_after_province_is_still_nha_trang():
    from app.catalog_lookup import extract_shipping_location_info as loc

    assert loc("31 Thái Nguyên, Nha Trang, Khánh Hòa")["zone"] == "nha_trang_local"
    assert loc("12 Đà Nẵng, Vĩnh Hải, Nha Trang")["zone"] == "nha_trang_local"
    assert loc("31 Thái Nguyên, Phường Tân Thịnh, TP Thái Nguyên")["zone"] == "provincial"
    assert loc("204 Ba Tháng Hai, Quận 10, TP.HCM")["label"] == "Quận 10, TP. Hồ Chí Minh"  # số quận không phải số nhà


def test_dash_splits_item_from_address():
    from app.mvp_engine import _split_order_contact

    out = _split_order_contact("Tên TEST 4-30, SĐT 0900004030, giao về 204 Ba Tháng Hai, Quận 10, TP.HCM nhé shop — cho mình lấy 1 thố yến tươi 800g DTNest.")
    assert out["items"] == ["cho mình lấy 1 thố yến tươi 800g DTNest"] and out["addr"].startswith("204 Ba Tháng Hai, Quận 10, TP.HCM")


@pytest.mark.asyncio
async def test_two_edits_in_one_message_and_far_address_note(tmp_path):
    first = "Cho em 1 hộp Baby Joy vị dâu với 2 hộp thạch thanh rong nho Okinawa 3 vị, tên TEST 4-41, SĐT 0900004041, 44 Ngô Gia Tự, Nha Trang, Khánh Hòa."
    cart, _, _ = await _send(tmp_path / "a", [first, "Đổi Baby Joy dâu sang vị xoài, với bớt 1 hộp thạch thanh còn 1 hộp thôi nha shop."])
    assert cart == {"BJVX": 1, "TTRN": 1}
    cart, _, _ = await _send(tmp_path / "b", [first, "Đổi Baby Joy dâu sang vị xoài nha shop."])
    assert cart == {"BJVX": 1, "TTRN": 2}
    _, draft, reply = await _send(tmp_path / "c", [
        "Cho chị đặt 1 hộp quà yến đường phèn DTNest, tên TEST 4-38, SĐT 0900004038, giao 28 Hùng Vương, Nha Trang, Khánh Hòa.",
        "Đổi địa chỉ giao về 145 Cách Mạng Tháng 8, Quận 3, TP.HCM giúp chị nhé, chị gửi cho người thân.",
    ])
    import unicodedata
    assert unicodedata.normalize("NFC", draft["shipping_address"]) == "145 Cách Mạng Tháng 8, Quận 3, TP.HCM"
    assert "ngoài nội thành Nha Trang" in reply and "cước vận chuyển" in reply


@pytest.mark.asyncio
async def test_gibberish_long_and_fast_messages_remind_missing_address(tmp_path):
    first = "Cho mình lấy 3 hũ lẻ yến trẻ em DTNest, tên TEST 4-46, SĐT 0900004046."
    cart, _, reply = await _send(tmp_path / "a", [first, "asdfghjkl ;;; 99999 @@@ ??? ..."])
    assert cart == {"DT-YK70": 3} and "địa chỉ nhận hàng" in reply
    for limit, extra, code in ((1000, "a" * 1200, 422), (2, "shop ơi kiểm tra đơn lẹ giúp em với", 429)):
        app = create_app(Settings(
            _env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / f"{code}.db"),
            LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / f"sh{code}"), LOCAL_UPLOADS_DIR=str(tmp_path / f"up{code}"), GEMINI_API_KEY="", QWEN_ENABLED=False,
            RATE_LIMIT_MAX_REQUESTS=limit,
        ))
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            await client.post("/api/v1/sessions", json={"reset": True})
            await client.post("/api/v1/chat/messages", json={"message": first})
            if code == 429:
                await client.post("/api/v1/chat/messages", json={"message": "ok"})
            res = await client.post("/api/v1/chat/messages", json={"message": extra})
            body = res.json()
            assert res.status_code == code and "vẫn giữ nguyên" in body["message"] and "địa chỉ nhận hàng" in body["message"], body
