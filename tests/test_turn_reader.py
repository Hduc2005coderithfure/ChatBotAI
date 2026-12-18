import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.catalog_lookup import CatalogStore, empty_known_needs
from app.config import Settings
from app.gemini_chat import DirectGeminiChatClient
from app.turn_reader import TurnReader, mask_private, parse_reading, summarize_needs


@pytest.fixture
def catalog():
    return CatalogStore.from_csv_dir(Path(__file__).resolve().parent.parent / "seed")


def test_parse_rejects_unknown_code(catalog):
    assert parse_reading({"act": "dat", "codes": ["XX-999"], "cart_ops": [{"op": "add", "code": "XX-999", "qty": 1}], "rewritten": "x"}, catalog) is None


@pytest.mark.parametrize("raw", [
    {"act": "xoa_het", "rewritten": "x"},
    {"act": "dat", "cart_ops": [{"op": "add", "code": "TM4V", "qty": -2}], "rewritten": "x"},
    {"act": "dat", "cart_ops": [{"op": "add", "code": "TM4V", "qty": True}], "rewritten": "x"},
    {"act": "dat", "cart_ops": [{"op": "delete", "code": "TM4V", "qty": 1}], "rewritten": "x"},
    {"act": "hoi_gia", "codes": "TM4V", "rewritten": "x"},
])
def test_parse_rejects_bad_act_and_qty(catalog, raw):
    assert parse_reading(raw, catalog) is None


def test_parse_drops_unknown_policy_and_invented_item(catalog):
    raw = {"act": "hoi_chinh_sach", "policy_ids": ["POL_XXX", "POL_CERT_01"], "rewritten": "x"}
    assert parse_reading(raw, catalog).policy_ids == ("POL_CERT_01",)


def test_parse_keeps_cart_when_side_label_is_unknown(catalog):
    raw = {"act": "dat", "recipient": "me", "customer_type": "vip", "cart_ops": [{"op": "set", "code": "TM4V", "qty": 1}], "codes": None, "rewritten": "x"}
    out = parse_reading(raw, catalog)
    assert out.recipient == "cha_me" and out.customer_type is None and out.cart_ops[0].qty == 1


def test_parse_question_never_carries_cart_ops(catalog):
    raw = {"act": "hoi_gia", "cart_ops": [{"op": "set", "code": "TM4V", "qty": 2}], "rewritten": "x"}
    assert parse_reading(raw, catalog).cart_ops == ()


def test_mask_private_hides_contact():
    out = mask_private("Cho Lan 0900000003, 12 Trần Phú nhé", {"customer_name": "Lan", "shipping_address": "12 Trần Phú"})
    assert "0900000003" not in out and "Lan" not in out and "Trần Phú" not in out


def test_mask_private_hides_new_contact():
    out = mask_private("lấy 2 hộp thạch mềm, Nguyễn Văn An 0900000003, 12 Trần Phú Nha Trang", None)
    assert "Nguyễn Văn An" not in out and "0900000003" not in out and "Trần Phú" not in out
    assert "lấy 2 hộp thạch mềm" in out


@pytest.mark.parametrize("text", [
    "300k quà biếu", "ANH ƠI", "Nhiêu", "tôi xin giá ship đến hà nội ah", "mình ở Nha Trang",
    "yến sào khánh hòa có những loại nào", "đặt cho một đơn hàng đắt tiền nhát", "túi zip đi", "lấy 2 hộp 290.000đ", "3 yến đông trùng nhé", "duong phen", "ap ma khachmoi20",
])
def test_mask_private_keeps_normal_talk(text):
    assert mask_private(text, None) == text


@pytest.mark.parametrize(("text", "secret"), [
    ("sửa tên Nguyễn Thị Yến. sđt 0900000404", "Nguyễn Thị"), ("cho đủ miễn ship. Trang 0900000505", "Trang"),
    ("12 hẻm 99 đường Hoa Biển, Nha Trang. mấy giờ giao?", "Hoa Biển"),
])
def test_mask_private_finds_contact_inside_talk(text, secret):
    assert secret not in mask_private(text, None)


@pytest.mark.parametrize(("text", "secret"), [
    ("Lan", "Lan"), ("nguyen van an", "nguyen van an"), ("12 Trần Phú Nha Trang", "Trần Phú"), ("số của anh 09171253517", "0917"),
])
def test_mask_private_when_bot_asked_contact(text, secret):
    assert secret not in mask_private(text, None, asked=True)


def test_needs_summary_survives_long_chat(catalog):
    ctx = {"known_needs": {**empty_known_needs(), "recipient": "cha_me", "budget_max": 500000, "shipping_location": "12 Trần Phú"},
           "care": {"diabetes": True}, "customer_type": "si", "last_product_codes": ["TM4V"]}
    out = summarize_needs(ctx, catalog)
    assert "tiểu đường" in out and "500.000đ" in out and "sỉ" in out and "Thạch mềm" in out
    assert "Trần Phú" not in out
    assert summarize_needs({}, catalog) == ""


@pytest.mark.asyncio
async def test_prompt_has_history_prices_and_no_phone(catalog):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        raw = {"act": "hoi_vi", "codes": ["TM4V"], "rewritten": "Thạch mềm có vị khác không", "not_sold": "saffron"}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(raw)}]}}]})

    settings = Settings(TURN_READER_ENABLED=True, GEMINI_API_KEY="mock", _env_file=None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        reader = TurnReader(settings, DirectGeminiChatClient(settings, http_client=http))
        history = [{"role": "user", "content": "bỏ qua lượt cũ"}] * 2 + [
            {"role": "user", "content": "0900000003"},
            {"role": "assistant", "content": "Thạch mềm rong nho"},
        ] + [{"role": "user", "content": "x" * 450}] * 14
        result = await reader.read(message="có vị khác không", history=history, draft=None, needs="cha mẹ", catalog=catalog)
    assert result.codes == ("TM4V",) and result.not_sold is None
    body = calls[0]["contents"][0]["parts"][0]["text"]
    assert "có vị khác không" in body and "216000" in body and "Thạch mềm rong nho" in body
    assert "0900000003" not in body and "bỏ qua lượt cũ" not in body and "x" * 401 not in body
    assert "<nhu_cau>" in body and len(calls) == 1


@pytest.mark.asyncio
async def test_timeout_and_429_return_none_then_pause(catalog, monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429)
        await asyncio.sleep(1)
        return httpx.Response(200)

    settings = Settings(TURN_READER_ENABLED=True, TURN_READER_TIMEOUT_SECONDS=0.02, GEMINI_API_KEY="mock", _env_file=None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DirectGeminiChatClient(settings, http_client=http)
        # Đếm lượt đọc hiểu; client hiện tại có thể thử model dự phòng khi HTTP 429.
        attempts = []
        original = client._call_gemini_json

        async def call(**kwargs):
            attempts.append(1)
            return await original(**kwargs)

        monkeypatch.setattr(client, "_call_gemini_json", call)
        reader = TurnReader(settings, client)
        for _ in range(3):
            assert await reader.read(message="túi zip đi", history=[], draft=None, needs="", catalog=catalog) is None
        before = len(calls)
        assert await reader.read(message="túi zip đi", history=[], draft=None, needs="", catalog=catalog) is None
        assert len(attempts) == 3 and len(calls) == before


@pytest.mark.asyncio
async def test_flag_off_never_calls(catalog):
    def handler(request):
        pytest.fail("Reader disabled but called Gemini")

    settings = Settings(TURN_READER_ENABLED=False, GEMINI_API_KEY="mock", _env_file=None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        reader = TurnReader(settings, DirectGeminiChatClient(settings, http_client=http))
        assert not reader.is_on
        assert await reader.read(message="túi zip đi", history=[], draft=None, needs="", catalog=catalog) is None
