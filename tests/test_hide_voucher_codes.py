"""Quy tắc của chủ shop: không tiết lộ mã giảm giá (voucher) cho khách."""
from app.promotions_engine import build_promotions_consultation_reply, format_promotions_xml_block

PROMOS = [
    {"promo_id": "KM_DON_500K", "title": "Đơn từ 500k", "promo_type": "ORDER_THRESHOLD", "discount_kind": "FIXED_VND",
     "discount_value": 30000, "max_discount_vnd": 30000, "scope_type": "ALL", "target_values": "", "min_qty": 1,
     "min_subtotal_vnd": 500000, "voucher_code": "", "gift_product_code": "", "gift_qty": 0, "stackable": False,
     "is_active": True, "start_date": "", "end_date": "", "public_summary": "Đơn từ 500.000đ giảm 30.000đ"},
    {"promo_id": "VOUCHER_X", "title": "Mã X", "promo_type": "VOUCHER", "discount_kind": "PERCENT",
     "discount_value": 10, "max_discount_vnd": 50000, "scope_type": "ALL", "target_values": "", "min_qty": 1,
     "min_subtotal_vnd": 200000, "voucher_code": "SECRETX10", "gift_product_code": "", "gift_qty": 0, "stackable": True,
     "is_active": True, "start_date": "", "end_date": "", "public_summary": "Nhập mã SECRETX10 giảm 10%"},
]


def test_consultation_reply_never_shows_voucher_code():
    for q in ("có mã giảm giá không", "ưu đãi gì", "voucher"):
        reply = build_promotions_consultation_reply(q, PROMOS) or ""
        assert "SECRETX10" not in reply
        assert "Đơn từ 500.000đ" in reply


def test_only_vouchers_gives_neutral_reply():
    reply = build_promotions_consultation_reply("có mã giảm giá không", [PROMOS[1]]) or ""
    assert "SECRETX10" not in reply and "ưu đãi theo đơn hàng" in reply


def test_llm_promotion_block_hides_voucher():
    xml = format_promotions_xml_block(PROMOS)
    assert "SECRETX10" not in xml and "KM_DON_500K" in xml
