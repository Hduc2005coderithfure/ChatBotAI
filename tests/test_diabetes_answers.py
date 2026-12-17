from pathlib import Path

import pytest

from app.diabetes_answers import match_diabetes_product_answer
from app.sheets_store import LocalCsvSheetsStore


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    store = LocalCsvSheetsStore(seed_dir=Path("seed"), runtime_dir=tmp_path_factory.mktemp("sheets"))
    return store.load_catalog()


@pytest.mark.parametrize(
    "msg",
    [
        "có sản phẩm nào cho người tiểu đường không",
        "ông bà bị tiểu đường dùng loại nào",
        "người bị bệnh tiểu đường ăn yến được không",
        "đại tháo đường ăn được loại nào",
    ],
)
def test_suggests_sugar_free_line(catalog, msg):
    ans = match_diabetes_product_answer(msg, catalog)
    assert ans is not None
    assert "không đường" in ans.reply and "45.000đ" in ans.reply and "290.000đ" in ans.reply
    assert "không thay thế thuốc" in ans.reply
    assert "còn hàng" not in ans.reply
    assert set(ans.product_codes) == {"DT-YKD70", "DT-YKD70HQ"}


def test_gift_question_leads_with_gift_box(catalog):
    ans = match_diabetes_product_answer("mua quà cho ông bị tiểu đường", catalog)
    assert ans is not None and ans.product_codes[0] == "DT-YKD70HQ"


@pytest.mark.parametrize(
    "msg",
    [
        "uống yến không đường có chữa khỏi tiểu đường không",
        "bị tiểu đường uống yến thay thuốc được không",
        "ông bị tiểu đường đang tiêm insulin ăn yến được không",
        "yến có hạ đường huyết cho người tiểu đường không",
        "có yến chưng không",
    ],
)
def test_treatment_or_unrelated_not_matched(catalog, msg):
    assert match_diabetes_product_answer(msg, catalog) is None
