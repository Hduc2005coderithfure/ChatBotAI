"""Câu hỏi giảm giá: trả lời ngắn, đúng ý, không lộ mã giảm giá (dữ liệu seed/Promotions.csv)."""
import tempfile

import pytest

from app.promo_answers import match_promo_answer, parse_money_vnd
from app.sheets_store import LocalCsvSheetsStore


@pytest.fixture(scope="module")
def data():
    s = LocalCsvSheetsStore("seed", tempfile.mkdtemp())
    return s.load_catalog(), s.load_promotions()


def ask(data, msg, ctx=None):
    cat, promos = data
    ans = match_promo_answer(msg, cat, ctx or {}, promos)
    return ans.reply if ans else None


@pytest.mark.parametrize("q", ["có mã giảm giá không", "ma giam gia la gi", "mã nào lợi nhất", "có giảm giá ko", "mua nhiều có ưu đãi gì"])
def test_never_reveals_voucher_codes(data, q):
    r = ask(data, q)
    assert r and "DTFOOD10" not in r and "KHACHMOI20" not in r


def test_order_amount(data):
    assert "giảm 30.000đ" in ask(data, "đơn 600k có ưu đãi gì không")
    assert "96.000đ" in ask(data, "đơn 1tr2 giảm bao nhiêu")
    assert "cần thêm 250.000đ" in ask(data, "đơn 250k có mã gì")


def test_typed_code_is_explained(data):
    assert "giảm 10%" in ask(data, "dtfood10 la sao")


def test_stacking_uses_standard_missing_reply(data):
    assert "xin phép kiểm tra lại" in ask(data, "có dùng 2 mã cùng lúc đc ko")


def test_product_specific(data):
    assert "1.140.000đ" in ask(data, "thố yến tươi 800g có giảm không")
    assert "tặng ngay 1 Gói zip" in ask(data, "mua 4 gói rong nho có được tặng gì không")


def test_context_followup_kids(data):
    r = ask(data, "mua 3 hộp thì có giảm k", {"last_product_codes": ["KN-YKT70"]})
    assert "20.000đ" in r


def test_orders_and_other_questions_pass_through(data):
    assert ask(data, "cho mình đặt 3 hộp quà yến đường phèn") is None
    assert ask(data, "rong nho giá sao") is None
    assert ask(data, "có freeship không") is None


def test_parse_money():
    assert parse_money_vnd("don 1tr2") == 1_200_000
    assert parse_money_vnd("don 520k") == 520_000
    assert parse_money_vnd("don 600.000d") == 600_000


def test_more_phrasings(data):
    assert "không có trên hệ thống" in ask(data, "mã ABC123 dùng được ko")
    assert "xin phép kiểm tra lại" in ask(data, "mua hộp quà có tặng thiệp ko")
    assert "xin phép kiểm tra lại" in ask(data, "khuyến mãi tới khi nào")
    assert "mọi khách" in ask(data, "khách cũ có giảm thêm ko")
    assert ask(data, "có discount ko shop")
    assert "456.000đ" in ask(data, "hộp chè yến cao cấp 4 chén có giảm ko")
    assert ask(data, "Hello, how much is the sugar-free gift box") is None


def test_question_bank_no_off_topic_or_leaked_codes(data):
    """Bộ 25 hội thoại giảm giá (tests/fixtures/cau_hoi_giam_gia.json): câu hỏi giảm giá không bị coi là ngoài lề, không lộ mã."""
    import json
    from pathlib import Path

    bank = json.loads(Path(__file__).parent.joinpath("fixtures", "cau_hoi_giam_gia.json").read_text(encoding="utf-8"))
    assert len(bank) == 25
    for turns in bank.values():
        for q in turns:
            r = ask(data, q) or ""
            assert "ngoài chuyên môn" not in r
            if "dtfood10" not in q.lower():
                assert "DTFOOD10" not in r
            if "khachmoi20" not in q.lower():
                assert "KHACHMOI20" not in r
