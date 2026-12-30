"""Luồng 3 (26/12/2026): gợi ý theo ngân sách và người dùng, tối đa 3 mẫu, giá đúng danh mục, kèm lý do từ dữ liệu gốc.

Lỗi gốc: bot đưa món vượt tiền ("dưới 50k" ra hũ 50k), quên điều kiện ở lượt sau, hỏi tiếp thì liệt kê lại danh sách.
Tin đặt hàng (có số lượng mua, SĐT, địa chỉ) phải để luồng 4 xử lý.
"""
import asyncio

import pytest

from app.catalog_lookup import CatalogStore
from app.need_picker import answer_need
from app.turn_reader import tidy_order
from tests.test_luong4_dat_mon_kieu_khac import _chat

CATALOG = CatalogStore.from_csv_dir("seed")
PRICE = {str(p["product_code"]): int(p["price_vnd"]) for p in CATALOG.products}


def _ask(*turns):
    ctx, ans = {}, None
    for t in turns:
        ans = answer_need(t, ctx, CATALOG)
    return ans


@pytest.mark.parametrize("message,low,high", [
    ("Cho mình xem yến hũ lẻ dưới 50k nhé", 0, 49_999),
    ("Chị tìm hộp quà yến 250k đến 400k biếu mẹ", 250_000, 400_000),
    ("Bé 4 tuổi, mua hũ yến chưng thử dưới 50k thôi", 0, 49_999),
])
def test_budget_picks_stay_inside_the_money(message, low, high):
    ans = _ask(message)
    assert ans and 1 <= len(ans.product_codes) <= 3
    assert all(low <= PRICE[c] <= high for c in ans.product_codes)
    assert all(CATALOG.get_by_code(c)["in_stock"] for c in ans.product_codes)


def test_no_sugar_need_only_gets_isomalt_line():
    ans = _ask("Bà ngoại kiêng ngọt, chọn giúp em hũ yến với hộp quà cùng loại")
    assert ans and ans.product_codes and all("không đường" in CATALOG.get_by_code(c)["product_name"] for c in ans.product_codes)


def test_infant_is_told_not_to_use():
    ans = _ask("Bé nhà mình 6 tháng, mua hũ yến nào cho bé?")
    assert ans.rule == "need_infant" and "1 tuổi" in ans.reply and not ans.product_codes


def test_condition_change_keeps_the_rest_of_the_need():
    ans = _ask("Chị có tối đa 300k cho một hộp quà cứng 6 hũ, cho chị xem mẫu nào", "À chị đổi thành dưới 290k hẳn, vẫn phải là hộp quà sáu hũ.")
    assert ans.product_codes == ["KN-YDP70HQ"]


@pytest.mark.parametrize("first,second,rule", [
    ("Bé 5 tuổi hơi biếng ăn, chị xin hai món hũ lẻ khác vị để xem", "Có hũ nào cam kết bé ăn cơm ngon hơn không em?", "need_no_claim"),
    ("Em mang quà sang Úc, muốn xem một hộp yến và một hộp rong nho dưới 350k", "Hộp yến đi qua cửa nhập cảnh được nha?", "need_customs"),
    ("Con mình 3 tuổi, mua theo lốc 6 thì giới thiệu vài dòng cho bé nhé", "Hai lốc KhaNest bằng tiền, tên trên nhãn khác chỗ nào?", "need_vs"),
])
def test_follow_up_questions_are_answered_directly(first, second, rule):
    assert _ask(first, second).rule == rule


@pytest.mark.parametrize("message", [
    "Cuối tuần em về ngoại, mua cho ông bà 2 hũ rời yến tứ vị DTNest 70ml. Gửi 57 Trần Hưng Đạo, Hà Nội ạ.",
    "Gửi 68 Hoa Lan, TP.HCM cho TEST 4B-50, liên hệ 0900004850. Em mua 1 lốc 6 hũ yến bé Taurine + Lysine KhaNest.",
    "đặt 2 hộp quà yến đường phèn biếu sếp",
    "Rong nho có xuống cân không shop?",
])
def test_orders_and_plain_questions_are_left_to_other_layers(message):
    assert _ask(message) is None


def test_need_answer_is_not_rewritten_by_later_layers(tmp_path):
    replies, cart, _, _ = asyncio.run(_chat(tmp_path, ["Bé 5 tuổi nhà chị hơi biếng ăn, chị xin hai món hũ lẻ khác vị để xem cho bữa phụ."]))
    assert "38.000đ" in replies[0] and not cart


ORDER = "TEST 9 cần 1 khay co 6 hũ yến đường phèn DTNest. Giao 171 Tân Sơn Nhì, TP.HCM, máy 0900004839."


@pytest.mark.parametrize("turns,cart,addr", [
    ([ORDER, "Nãy chọn nhầm quy cách rồi: vẫn yến đường phèn DTNest nhưng thay khay bằng 1 hộp quà 6 hũ giùm"], {"DT-YDP70HQ": 1}, "171 Tân Sơn Nhì, TP.HCM"),
    ([ORDER, "Em vừa đổi lịch, ở chỗ cũ vẫn giao đc nhưng phiếu để TEST 87. Ship liên hệ máy 0900004887 hộ."], {"DT-YDP70C": 1}, "171 Tân Sơn Nhì, TP.HCM"),
    (["Em lấy 3 zip rong nho Okinawa 100g và 1 hộp rong nho Khasea. TEST 4 nhận 36 Lê Quý Đôn, TP.HCM, 0900004840.",
      "Rút bớt đúng 1 gói zip Oki, cái hộp Khasea vẫn để nguyên giúp em."], {"DT-RT100": 2, "KS-RN100": 1}, "36 Lê Quý Đôn, TP.HCM"),
    (["TEST 3 nhận 1 hộp thạch mềm rong nho 4 vị Okinawa loại 12 gói, chuyển tới 124 Nguyễn Hữu Cảnh, TP.HCM; máy 090004832."], None, "124 Nguyễn Hữu Cảnh, TP.HCM"),
    (["Gửi 68 Hoa Lan, TP.HCM cho TEST 5, liên hệ 0900004850. Em mua 1 lốc 6 hũ yến bé Taurine + Lysine KhaNest."], {"KN-YKT70L6": 1}, "68 Hoa Lan, TP.HCM"),
])
def test_order_edits_and_addresses_said_loosely(tmp_path, turns, cart, addr):
    replies, got, draft, _ = asyncio.run(_chat(tmp_path, turns))
    assert draft["shipping_address"] == addr
    if cart is None:
        assert "090004832" in replies[-1] and "chưa hợp lệ" in replies[-1]
    else:
        assert got == cart


@pytest.mark.parametrize("message", ["giao về địa chỉ cũ nha", "đổi từ chỗ cũ sang 12 Lê Lợi, Huế"])
def test_real_address_talk_is_not_trimmed(message):
    assert tidy_order(message) == message


def test_snack_single_pick_does_not_repeat_full_list(tmp_path):
    """Khách đòi chọn đúng 1 món ăn vặt thì gợi ý duy nhất 1 món, không lặp lại danh sách 4 món và không tự thêm giỏ."""
    replies, cart, _, _ = asyncio.run(_chat(tmp_path, [
        "cho món ăn vặt có hong",
        "chọn 1 loại ăn vặt lý tưởng nhất",
        "chọn 1 món ăn vặt thôi nhấn mạnh là chỉ chọn duy nhất 1 để giới thiệu cho tôi",
        "chọn 1 loại rẻ nhất thôi",
    ]))
    assert "một số món ăn vặt" in replies[0].lower() and "Chè Yến" in replies[0]
    for single_reply in (replies[1], replies[2]):
        assert "Okinawa - Thạch thanh rong nho 3 vị (15 cây/Hộp)" in single_reply
        assert "77.000đ" in single_reply
        assert "một số món ăn vặt" not in single_reply.lower()
        assert "Chè Yến" not in single_reply
    assert "túi lưới 500gr" in replies[3] and "66.000đ" in replies[3]
    assert "Chè Yến" not in replies[3]
    assert not cart

    # Đối chứng âm: đặt 1 hộp thạch thanh rong nho vẫn lên giỏ bình thường ở Luồng 4
    _, order_cart, _, _ = asyncio.run(_chat(tmp_path, [
        "Cho anh đặt 1 hộp thạch thanh rong nho 3 vị Okinawa",
    ]))
    assert order_cart == {"TTRN": 1}
