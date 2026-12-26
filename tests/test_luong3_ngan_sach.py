"""Luồng 3 (25/12/2026, chạy thật lần 2): bộ đọc ngân sách hiểu sai cách khách nói tiền.

- "dưới 5 chục một hũ" bị đọc là dưới 5.000đ.
- "Mình có 100 tới 200 nghìn", "để 100–200k" (không có chữ "từ/tầm") bị đọc là dưới 100.000đ.
- "từ 1 đến 3 tuổi", "dưới 6 tháng" bị đọc là khoảng giá.
"""
import pytest

from app.curated_answers import parse_budget


@pytest.mark.parametrize("message,expected", [
    ("Tầm dưới 5 chục một hũ, cho chị xem loại nguyên bản", (None, 50_000)),
    ("Mình có 100 tới 200 nghìn, muốn thử một chén chè yến thôi", (100_000, 200_000)),
    ("Chị để 100–200k mua rong nho", (100_000, 200_000)),
    ("Ngân sách từ 250k đến 400k", (250_000, 400_000)),
    ("dưới 300k", (None, 300_000)),
    ("tầm 300 nghìn biếu sếp", (None, 300_000)),
])
def test_spoken_budgets_are_read_right(message, expected):
    assert parse_budget(message) == expected


@pytest.mark.parametrize("message", [
    "Nếu chị chọn yến trẻ em DTNest thì trên hướng dẫn ghi từ 1 đến 3 tuổi thế nào?",
    "Bé dưới 6 tháng dùng được không",
    "từ 2 đến 3 hộp",
    "mua 2-3 hũ",
])
def test_ages_and_counts_are_not_budgets(message):
    assert parse_budget(message) == (None, None)


@pytest.mark.anyio
async def test_asking_to_pick_some_jars_does_not_fill_the_cart(tmp_path):
    from tests.test_luong4_dat_mon_kieu_khac import _chat
    replies, cart, _, _ = await _chat(tmp_path, ["Ví còn 49k, em lựa cho anh mấy hũ yến lẻ dưới 50k để anh chọn một hũ nha."])
    assert cart == {}, replies[-1]
    assert "37.000đ" in replies[-1]  # có gợi ý hũ dưới 50.000đ


@pytest.mark.parametrize("message,expected", [
    ("Nếu chị chọn yến trẻ em DTNest thì trên hướng dẫn ghi từ 1 đến 3 tuổi thế nào?", (None, None)),
    ("bé 5 tuổi dưới 50k", (None, 50_000)),
    ("từ 200k đến 300k", (200_000, 300_000)),
])
def test_catalog_budget_reader_skips_ages(message, expected):
    from app.catalog_lookup import parse_budget_range
    assert parse_budget_range(message) == expected
