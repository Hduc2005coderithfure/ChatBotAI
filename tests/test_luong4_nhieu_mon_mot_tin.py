"""Luồng 4 (25/12/2026, chạy thật lần 2): tin gửi kèm món và thông tin nhận hàng bị đọc sai.

Lỗi gốc từ bộ 50 câu lạ (L4b) trên hệ thống thật:
- "hộp đôi chè yến (1 rong nho, 1 ngũ vị)" bị ghi thành 1 chén lẻ ngũ vị; chữ trong ngoặc lọt vào địa chỉ.
- "Hồng Yến là người ra lấy gói, … gửi 186 Lạch Tray" bị bỏ mất địa chỉ (tên người có chữ "Yến").
- "Điện thoại mình để ở tin này nè 📱 09…" khi đã có giỏ thì bot trả "ngoài chuyên môn".
- "… DTNest 70ml + 1 túi lưới thạch … 1kg", "… 1 chén + rong nho Okinawa zip 100g hai gói": thiếu món thứ hai.
- "lấy loại sáu hũ, ý mình là khay màng co, ghi 1 khay" bị ghi 6 hũ lẻ; "TP.HCM với món …" làm mất TP.HCM.
"""
import pytest

from app.catalog_lookup import canon_che_box, fix_order_typos
from app.mvp_engine import _canon_item, _has_product_word, _split_order_contact
from tests.test_luong4_dat_mon_kieu_khac import _chat


@pytest.mark.parametrize("message,expected", [
    ("lấy 1 hộp đôi chè yến DTNest (1 rong nho, 1 ngũ vị)", "lấy 1 hộp chè yến 2 chén DTNest"),
    ("lấy hộp đôi chè yến dt nest 1 rong nho 1 ngũ vị.", "lấy hộp chè yến 2 chén dt nest."),
    ("1 hộp 2 chè yến cao cấp", "1 hộp chè yến 2 chén"),
    ("chè yến ngũ vị 1 chén", "chè yến ngũ vị 1 chén"),
])
def test_che_box_names_are_read_as_the_box(message, expected):
    assert canon_che_box(message) == expected


def test_che_box_is_fixed_even_when_the_message_has_a_phone():
    assert "hộp chè yến 2 chén" in fix_order_typos("Em lấy 1 hộp đôi chè yến DTNest về 49 Phan Đình Phùng, Hà Nội, máy 0900004807")


@pytest.mark.parametrize("message,addr,items", [
    ("Em lấy đúng 1 hộp đôi chè yến DTNest (1 rong nho, 1 ngũ vị) về 49 Phan Đình Phùng, Hà Nội, máy 0900004807 ạ.",
     "49 Phan Đình Phùng, Hà Nội", ["Em lấy đúng 1 hộp đôi chè yến DTNest (1 rong nho, 1 ngũ vị)"]),
    ("TEST 4B-30 nha máy 0900004830 giao 86 Dương Bá Trạc, TP.HCM với món yến trẻ em DTNest mình lấy loại sáu hũ, ý mình là khay màng co, ghi 1 khay giúp.",
     "86 Dương Bá Trạc, TP.HCM", ["1 khay món yến trẻ em DTNest mình"]),
    ("Gửi 82 Cộng Hòa, TP.HCM 📍 TEST 4B-28, 0900004828. Giỏ có chè yến ngũ vị DTNest 1 chén + rong nho Okinawa zip 100g hai gói nha.",
     "82 Cộng Hòa, TP.HCM", ["Giỏ có chè yến ngũ vị DTNest 1 chén", "rong nho Okinawa zip 100g hai gói"]),
])
def test_items_and_address_in_one_message_are_split_apart(message, addr, items):
    parts = _split_order_contact(message)
    assert parts["addr"] == addr
    assert parts["items"] == items


def test_taurine_plus_lysine_stays_one_product_name():
    parts = _split_order_contact("TEST 4B-25 / 0900004825 / 214 Khâm Thiên, Hà Nội; món là KhaNest yến bé Taurine + Lysine hũ 70ml × 2.")
    assert len(parts["items"]) == 1 and "Taurine + Lysine" in parts["items"][0]


@pytest.mark.parametrize("text,expected", [
    ("Hồng Yến là người ra lấy 1 gói", False),
    ("Hải Phòng", False),
    ("cho mình yến", True),
    ("Yến Chưng DTNest", True),
])
def test_person_names_are_not_product_words(text, expected):
    assert _has_product_word(text) is expected


@pytest.mark.parametrize("item,expected", [
    ("rong nho Okinawa zip 100g hai gói", "2 gói rong nho Okinawa zip 100g"),
    ("hộp rong nho Okinawa 100g 5 gói", "hộp rong nho Okinawa 100g 5 gói"),  # 5 gói là quy cách hộp
    ("chè yến ngũ vị DTNest 1 chén", "1 chén chè yến ngũ vị DTNest"),
])
def test_spelled_trailing_quantity_is_the_order_quantity(item, expected):
    assert _canon_item(item) == expected


@pytest.mark.anyio
@pytest.mark.parametrize("turns,cart,name,phone,addr", [
    (["Mình gửi trước tên để lát khỏi gõ lại nha, TEST 4B-07.",
      "Em lấy đúng 1 hộp đôi chè yến DTNest (1 rong nho, 1 ngũ vị) về 49 Phan Đình Phùng, Hà Nội, máy 0900004807 ạ."],
     {"CYH2": 1}, "TEST 4B-07", "0900004807", "Phan Đình Phùng, Hà Nội"),
    (["Dành mình hai hũ lẻ yến không đường DTNest, lấy đúng loại 70ml",
      "Hồng Yến là người ra lấy gói, trên kiện in TEST 4B-01 nhé. Đt 0900004801; gửi 186 Lạch Tray, Hải Phòng."],
     {"DT-YKD70": 2}, "TEST 4B-01", "0900004801", "186 Lạch Tray, Hải Phòng"),
    (["Mẹ sn tuần này á, lấy giùm hộp quà DTNest loại không đường 6 hũ, 1 hộp; số của người nhận 0900004821.",
      "Bên giao để tên TEST 4B-21 rồi gửi 207 Phan Xích Long, TP.HCM nghen."],
     {"DT-YKD70HQ": 1}, "TEST 4B-21", "0900004821", "Phan Xích Long, TP.HCM"),
    (["Trên thùng đề TEST 4B-31 nha; về 173 Mai Hắc Đế, Hà Nội. Món mình cần là hộp quà DTNest đường phèn 6 hũ, 1 hộp.",
      "Điện thoại mình để ở tin này nè 📱 0900004831."],
     {"DT-YDP70HQ": 1}, "TEST 4B-31", "0900004831", "173 Mai Hắc Đế, Hà Nội"),
    (["ĐIỂM GIAO = 25 Tạ Hiện, Hà Nội\nMÁY NHẬN = 0900004827\nNGƯỜI KÝ = TEST 4B-27\n"
      "GIỎ = 1 hũ lẻ yến ko đường DTNest 70ml + 1 túi lưới thạch thanh rong nho Okinawa 1kg"],
     {"DT-YKD70": 1, "TTRN1000": 1}, "TEST 4B-27", "0900004827", "25 Tạ Hiện, Hà Nội"),
    (["Gửi 82 Cộng Hòa, TP.HCM 📍 TEST 4B-28, 0900004828. Giỏ có chè yến ngũ vị DTNest 1 chén + rong nho Okinawa zip 100g hai gói nha."],
     {"CYNV": 1, "DT-RT100": 2}, "TEST 4B-28", "0900004828", "82 Cộng Hòa, TP.HCM"),
    (["TEST 4B-30 nha máy 0900004830 giao 86 Dương Bá Trạc, TP.HCM với món yến trẻ em DTNest mình lấy loại sáu hũ, ý mình là khay màng co, ghi 1 khay giúp."],
     {"DT-YK70C": 1}, "TEST 4B-30", "0900004830", "86 Dương Bá Trạc, TP.HCM"),
])
async def test_order_with_contact_in_one_message_keeps_every_part(tmp_path, turns, cart, name, phone, addr):
    replies, got, draft, order = await _chat(tmp_path, turns, confirm=True)
    assert got == cart, replies[-1]
    assert order["customer_name"] == name
    assert order["customer_phone"] == phone
    assert addr in order["shipping_address"], order["shipping_address"]
