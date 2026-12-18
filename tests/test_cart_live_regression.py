"""Hồi quy hội thoại thật 17/12: lựa chọn, hỏi quy cách và sửa đơn nháp."""
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app


@pytest_asyncio.fixture
async def shop(tmp_path: Path):
    app = create_app(Settings(
        ORCHESTRATOR_MODE="local", DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "cart.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), GEMINI_API_KEY="", QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=100, SESSION_SECRET_KEY="cart-regression-test-secret-32chars",
    ))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            await c.post("/api/v1/sessions", json={"reset": True})
            yield c


async def say(c, msg):
    r = await c.post("/api/v1/chat/messages", json={"message": msg})
    assert r.status_code == 200, r.text
    return r.json()


def items(r):
    return {i["product_code"]: i["qty"] for i in (r.get("draft_order") or {}).get("items", [])}


@pytest.mark.asyncio
async def test_spoken_catalog_attributes_choose_exact_variant(shop):
    cases = [
        ("đặt 1 hũ yến đường phèn DTNest", {"DT-YDP70": 1}),
        ("mua 2 hũ yến đường phèn KhaNest", {"KN-YDP70": 2}),
        ("lấy 1 hộp quà yến tứ vị", {"DT-YTV70HQ": 1}),
        ("lay 2 hop qua yen dong trung", {"DT-YDT70HQ": 2}),
        ("đặt 1 hộp chè yến 4 chén", {"CYH4": 1}),
        ("mua 3 hũ yến trẻ em DTNest", {"DT-YK70": 3}),
        ("lấy 1 hộp rong nho 240gr", {"DT-RH240": 1}),
    ]
    for message, expected in cases:
        await shop.post("/api/v1/sessions", json={"reset": True})
        result = await say(shop, message)
        assert items(result) == expected, (message, result)


@pytest.mark.asyncio
async def test_multi_item_order_resolves_each_brand_line_and_format(shop):
    result = await say(
        shop,
        "cho mình 2 hộp quà yến đông trùng, 1 thố yến tươi 800g và 3 hũ yến trẻ em DTNest",
    )
    assert items(result) == {"DT-YDT70HQ": 2, "DT-YT800": 1, "DT-YK70": 3}, result

    await shop.post("/api/v1/sessions", json={"reset": True})
    result = await say(
        shop,
        "đặt 1 lốc yến đường phèn KhaNest và 1 hộp thạch rong nho 3 vị",
    )
    assert items(result) == {"KN-YDP70L6": 1, "TTRN": 1}, result


@pytest.mark.asyncio
async def test_spelled_quantity_and_messenger_slang_resolve_order(shop):
    result = await say(shop, "cho em hai chục hủ yến đường phèn KhaNest")
    assert items(result) == {"KN-YDP70": 20}, result

    await shop.post("/api/v1/sessions", json={"reset": True})
    result = await say(shop, "đặt 1 lốt yến đp kn")
    assert items(result) == {"KN-YDP70L6": 1}, result

    await shop.post("/api/v1/sessions", json={"reset": True})
    result = await say(shop, "đặt 1 hộp quà yến đông trùng DTNest")
    assert items(result) == {"DT-YDT70HQ": 1}, result

    await shop.post("/api/v1/sessions", json={"reset": True})
    result = await say(
        shop,
        "2 hộp quà đông trùng + 1 thố 800g + 3 hũ trẻ em DTNest",
    )
    assert items(result) == {"DT-YDT70HQ": 2, "DT-YT800": 1, "DT-YK70": 3}, result

    await shop.post("/api/v1/sessions", json={"reset": True})
    result = await say(
        shop,
        "cho mik 2 hôp quà yến đông chùng, 1 thố yến tưi 800g và 3 hủ yến trẻ em DTNest",
    )
    assert items(result) == {"DT-YDT70HQ": 2, "DT-YT800": 1, "DT-YK70": 3}, result

    await shop.post("/api/v1/sessions", json={"reset": True})
    result = await say(
        shop,
        "lấy 1 thố, thêm 2 hộp quà đông trùng và 3 hũ yến trẻ em DTNest",
    )
    assert items(result) == {"DT-YT800": 1, "DT-YDT70HQ": 2, "DT-YK70": 3}, result


@pytest.mark.asyncio
async def test_unbranded_jar_variant_asks_customer_to_choose_brand(shop):
    result = await say(shop, "2 hũ yến đường phèn")
    assert result["draft_order"] is None
    assert "KhaNest" in result["reply"] and "DTNest" in result["reply"]
    assert "37.000" in result["reply"] and "45.000" in result["reply"]


@pytest.mark.asyncio
async def test_followup_jar_order_keeps_explicit_brand_from_context(shop):
    await say(shop, "yến chưng đường phèn DTNest giá bao nhiêu")
    result = await say(shop, "lấy cho mình 2 hũ")
    assert items(result) == {"DT-YDP70": 2}, result


@pytest.mark.asyncio
async def test_short_variant_change_replaces_existing_line_and_keeps_quantity(shop):
    await say(shop, "đặt 2 hũ yến đường phèn DTNest")
    result = await say(shop, "thôi đổi qua tứ vị")
    assert items(result) == {"DT-YTV70": 2}, result


@pytest.mark.asyncio
async def test_switching_product_line_replaces_existing_quantity(shop):
    await say(shop, "đặt 2 hũ yến đường phèn DTNest")
    result = await say(shop, "à không, đổi sang yến tứ vị")
    assert items(result) == {"DT-YTV70": 2}, result


@pytest.mark.asyncio
async def test_actual_conversation(shop):
    a = await say(shop, "có loại nào ăn vui vui hong")
    assert "thạch" in a["reply"].lower() and "chè" in a["reply"].lower()
    assert len(a["images"]) >= 2
    a = await say(shop, "ăn vui vui á kiểu dai dai")
    assert all(x in a["reply"] for x in ("60.000", "70.000", "120.000"))
    a = await say(shop, "Cho mình xin bảng giá các sản phẩm yến sào và rong nho hiện có của shop?")
    assert "Chè" in a["reply"] and "Thạch" in a["reply"]
    a = await say(shop, "Cho mình đặt 2 DTNest - Yến chưng đường phèn 70ml")
    assert items(a) == {"DT-YDP70": 2}, a
    assert a["draft_order"]["subtotal_vnd"] == 90000
    a = await say(shop, "cho tôi thêm 2 phần thạch rong nho")
    assert items(a) == {"DT-YDP70": 2}
    assert "70.000" in a["reply"] and len(a["images"]) >= 2
    a = await say(shop, "lấy cái 70k á")
    assert items(a) == {"DT-YDP70": 2, "TTRN": 2}
    a = await say(shop, "lấy 1 hợp yến sữa cho trẻ em nữa")
    assert items(a) == {"DT-YDP70": 2, "TTRN": 2}
    assert "Sữa yến" in a["reply"] and "60.000" in a["reply"]
    a = await say(shop, "1 hũ thôi k lấy 1 lốc")
    assert items(a) == {"DT-YDP70": 2, "TTRN": 2, "DT-STK70": 1}
    version = a["draft_order"]["version"]
    a = await say(shop, "có loại trẻ em nào bán hũ không")
    assert items(a) == {"DT-YDP70": 2, "TTRN": 2, "DT-STK70": 1}
    assert a["draft_order"]["version"] == version


@pytest.mark.asyncio
async def test_remove_existing_wrong_pack_and_recheck(shop):
    await say(shop, "đặt 2 hũ DT-YDP70")
    await say(shop, "thêm 2 hộp TTRN")
    await say(shop, "thêm 1 lốc KN-YKT70L6")
    old = await say(shop, "thêm 1 hũ KN-YKT70")
    assert old["draft_order"]["subtotal_vnd"] == 496000, old
    a = await say(shop, "bỏ cái lốc ik hết tiền rồi")
    assert items(a) == {"DT-YDP70": 2, "TTRN": 2, "KN-YKT70": 1}, a
    assert a["draft_order"]["subtotal_vnd"] == 268000
    total = a["draft_order"]["total_vnd"]
    assert total == 268000 - a["draft_order"]["discount_vnd"]
    assert not any("KN-YKT70L6" in str(i) for i in a["images"])
    a = await say(shop, "ủa thấy trên đơn còn kìa")
    assert "Lốc" not in a["reply"] and a["draft_order"]["total_vnd"] == total
    assert items(a) == {"DT-YDP70": 2, "TTRN": 2, "KN-YKT70": 1}


@pytest.mark.asyncio
async def test_replace_pack_keeps_other_items(shop):
    await say(shop, "đặt 2 hũ DT-YDP70")
    await say(shop, "thêm 1 lốc KN-YKT70L6")
    a = await say(shop, "1 hũ thôi k lấy 1 lốc")
    assert items(a) == {"DT-YDP70": 2, "KN-YKT70": 1}, a
    assert a["draft_order"]["subtotal_vnd"] == 128000


@pytest.mark.asyncio
async def test_ambiguous_remove_does_not_guess(shop):
    await say(shop, "đặt 1 lốc KN-YKT70L6")
    await say(shop, "thêm 1 lốc KN-YDP70L6")
    a = await say(shop, "bỏ cái lốc đi")
    assert items(a) == {"KN-YKT70L6": 1, "KN-YDP70L6": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    "Bỏ sản phẩm sữa yến ra khỏi đơn",
    "ủa đang kêu bỏ món sữa yến ra khỏi đơn mà",
    "bỏ yến sữa đi",
    "xoa DT-STK70",
    "không lấy sữa yến nữa",
])
async def test_remove_milk_by_spoken_name(shop, message):
    await say(shop, "đặt 2 hũ DT-YDP70")
    await say(shop, "thêm 2 hộp TTRN")
    before = await say(shop, "thêm 1 hũ DT-STK70")
    assert before["draft_order"]["subtotal_vnd"] == 290000
    after = await say(shop, message)
    assert items(after) == {"DT-YDP70": 2, "TTRN": 2}, after
    assert after["draft_order"]["subtotal_vnd"] == 230000
    assert after["draft_order"]["total_vnd"] == 230000 - after["draft_order"]["discount_vnd"]
    assert after["draft_order"]["version"] > before["draft_order"]["version"]
    assert not any("DT-STK70" in str(im) for im in after["images"])
    again = await say(shop, "vẫn còn trên đơn kìa")
    assert items(again) == items(after)
    assert again["draft_order"]["version"] == after["draft_order"]["version"]
    assert "sữa yến" not in again["reply"].lower()


@pytest.mark.asyncio
async def test_pending_remove_is_not_product_consultation(shop):
    await say(shop, "đặt 2 hũ DT-YDP70")
    before = await say(shop, "thêm 1 hũ DT-STK70")
    a = await say(shop, "bỏ cái hũ đi")
    assert items(a) == items(before)
    assert a["draft_order"]["version"] == before["draft_order"]["version"]
    a = await say(shop, "sữa yến ấy")
    assert items(a) == {"DT-YDP70": 2}
    assert a["draft_order"]["subtotal_vnd"] == 90000


@pytest.mark.asyncio
async def test_remove_quantity_does_not_delete_entire_line(shop):
    await say(shop, "đặt 2 hộp TTRN")
    a = await say(shop, "bỏ 1 hộp thạch rong nho")
    assert items(a) == {"TTRN": 1}
    assert a["draft_order"]["subtotal_vnd"] == 70000


@pytest.mark.asyncio
async def test_wrong_product_name_does_not_remove_other_product(shop):
    await say(shop, "đặt 2 hũ DT-YDP70")
    a = await say(shop, "bỏ hũ sữa yến")
    assert items(a) == {"DT-YDP70": 2}


@pytest.mark.asyncio
async def test_named_order_numbered_line_has_verified_total(shop):
    a = await say(shop, "4. Cho mình đặt 2 DTNest - Yến chưng đường phèn 70ml")
    assert items(a) == {"DT-YDP70": 2}
    assert "90.000đ" in a["reply"], a
    assert a["integration_mode"] == "local_mvp_engine"


@pytest.mark.asyncio
async def test_removal_questions_or_negation_do_not_mutate(shop):
    before = await say(shop, "đặt 2 hũ DT-YDP70")
    a = await say(shop, "bỏ hũ yến được không?")
    assert items(a) == items(before)
    assert a["draft_order"]["version"] == before["draft_order"]["version"]
    a = await say(shop, "đừng bỏ hũ yến")
    assert items(a) == items(before)
    assert a["draft_order"]["version"] == before["draft_order"]["version"]


@pytest.mark.asyncio
async def test_n8n_mode_cart_edit_bypasses_model_even_after_context_reload(tmp_path, monkeypatch):
    app = create_app(Settings(
        ORCHESTRATOR_MODE="n8n", DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "cart.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), GEMINI_API_KEY="", QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=100, SESSION_SECRET_KEY="cart-regression-test-secret-32chars",
    ))
    async with app.router.lifespan_context(app):
        async def unexpected_dispatch(*args, **kwargs):
            pytest.fail("Thao tác đơn rõ ràng không được gửi sang n8n")
        monkeypatch.setattr(app.state.n8n_client, "dispatch", unexpected_dispatch)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            await c.post("/api/v1/sessions", json={"reset": True})
            await say(c, "4. Cho mình đặt 2 DTNest - Yến chưng đường phèn 70ml")
            await say(c, "lấy 1 hũ sữa yến cho trẻ em")
            before = await say(c, "bỏ cái hũ")
            assert items(before) == {"DT-YDP70": 2, "DT-STK70": 1}
            app.state.mvp_engine._session_ctx.clear()
            after = await say(c, "sữa yến ấy")
            assert items(after) == {"DT-YDP70": 2}
            assert after["draft_order"]["subtotal_vnd"] == 90000


@pytest.mark.asyncio
async def test_luong4_followups_quantity_voucher_delivery_and_phone(shop):
    """Luồng 4 đợt sửa tiếp 18/12: thêm/đổi số lượng, mã khi có đơn, giao gấp, SĐT sai, 2 chục."""
    a = await say(shop, "lấy 2 hộp quà yến đường phèn DTNest")
    assert items(a) == {"DT-YDP70HQ": 2}
    a = await say(shop, "mua thêm 1 hộp nữa thì sao")  # báo giá và hỏi lại, chưa đổi đơn
    assert items(a) == {"DT-YDP70HQ": 2} and "826.500" in a["reply"] and "ngoài chuyên môn" not in a["reply"]
    a = await say(shop, "ok")
    assert items(a) == {"DT-YDP70HQ": 3}

    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "đặt 2 hũ yến không đường DTNest")
    a = await say(shop, "à thôi đổi thành 5 hũ")
    assert items(a) == {"DT-YKD70": 5} and "225.000" in a["reply"]
    a = await say(shop, "giao trong 1 tiếng được không")
    assert "2–4 giờ" in a["reply"] and "ngoài chuyên môn" not in a["reply"]
    a = await say(shop, "Nguyen Van Test, 555, 1 duong Test, Nha Trang")
    assert "chưa hợp lệ" in a["reply"]
    a = await say(shop, "đơn mình đủ chưa")
    assert "thiếu" in a["reply"] and "ngoài chuyên môn" not in a["reply"]
    a = await say(shop, "hôm nay đá bóng ai thắng")
    assert "45.000" not in a["reply"]

    await shop.post("/api/v1/sessions", json={"reset": True})
    a = await say(shop, "đặt 1 hộp chè yến 4 chén")
    a = await say(shop, "mình có mã DTFOOD10")
    assert "DTFOOD10" not in a["reply"] and "ngoài chuyên môn" not in a["reply"]
    assert a["draft_order"]["discount_vnd"] == 72000


@pytest.mark.asyncio
async def test_luong4_remember_brand_variant_and_cheapest_jar(shop):
    a = await say(shop, "2 chục hũ khanest đp")
    assert items(a) == {"KN-YDP70": 20}
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "dtnest đường phèn bn")
    a = await say(shop, "2 hũ")
    assert items(a) == {"DT-YDP70": 2}
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "yến trẻ em KhaNest có mấy loại")
    await say(shop, "loại canxi giá sao")
    a = await say(shop, "cho mình 1 lốc")
    assert items(a) == {"KN-YKC70L6": 1}
    await shop.post("/api/v1/sessions", json={"reset": True})
    a = await say(shop, "hũ nào rẻ nhất lấy 5")
    assert items(a) == {"KN-YDP70": 5}
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "2 hũ dtnest đp")
    a = await say(shop, "đổi tứ vị")
    assert items(a) == {"DT-YTV70": 2}
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "baby joy việt quất còn không")
    a = await say(shop, "vậy lấy vị dâu 2 hộp")
    assert sum(items(a).values()) == 2
    await shop.post("/api/v1/sessions", json={"reset": True})
    a = await say(shop, "có 300k mua quà biếu sếp nên lấy gì")
    assert "290.000" in a["reply"] and "320.000" not in a["reply"]
    a = await say(shop, "2 hộp quà yến đường phèn DTNest bao nhiêu tiền")
    assert items(a) == {}


@pytest.mark.asyncio
async def test_luong4_add_quantity_budget_box_and_names_with_anh(shop):
    await say(shop, "đặt 2 hũ yến không đường DTNest")
    a = await say(shop, "thêm 3 hũ nữa")
    assert items(a) == {"DT-YKD70": 5}
    a = await say(shop, "Lan Anh, 0912345678, 12 Lê Lợi Nha Trang")
    assert a["draft_order"]["customer_name"] == "Lan Anh"
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "có 250k mua quà cho mẹ")
    a = await say(shop, "lấy 1 hộp")
    assert items(a) == {} and "hộp quà" in a["reply"]
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "đặt 2 hũ yến không đường DTNest")
    a = await say(shop, "Lan Anh")
    assert a["draft_order"]["customer_name"] == "Lan Anh"

# --- Luồng 4: câu viết tắt, sai chính tả và câu ngắn quanh đơn đang có ---
@pytest.mark.asyncio
@pytest.mark.parametrize("turns,expected", [
    (["đặc 2 hủ dtnest đường phèng"], {"DT-YDP70": 2}),
    (["cho mik hai chụt hủ khanest đường phèng"], {"KN-YDP70": 20}),
    (["muốn bé cao lớn thì yến nào", "lấy 1 lốc canxi"], {"KN-YKC70L6": 1}),
    (["3 hộp tứ vị"], {"DT-YTV70HQ": 3}),
    (["lấy 2 hộp khanest"], {"KN-YDP70HQ": 2}),
    (["1 gói rong nho 100g", "thêm 1 gói"], {"DT-RT100": 2}),
    (["2 lốc tứ vị + 1 hộp rong nho 100g"], {"DT-YTV70L6": 2, "DT-RH100": 1}),
    (["lấy 2 hũ canxi 1 hũ taurine"], {"KN-YKC70": 2, "KN-YKT70": 1}),
    (["cho 2 hũ khanest với 1 hũ dtnest đường phèn"], {"KN-YDP70": 2, "DT-YDP70": 1}),
    (["1 lốc KhaNest đường phèn, 1 hộp thạch 3 vị", "thôi bỏ hộp thạch ra"], {"KN-YDP70L6": 1}),
    (["lấy 2 hq đông trùng, 1 thố yến tươi, 3 hũ yến bé DTNest nha"], {"DT-YDT70HQ": 2, "DT-YT800": 1, "DT-YK70": 3}),
    (["2 hũ DTNest", "đổi tứ vị"], {"DT-YTV70": 2}),
    (["đặt hai hộp quà ko đường", "thêm 1 hộp"], {"DT-YKD70HQ": 3}),
    (["mình lấy 4 hũ không đường", "bớt 1 hũ"], {"DT-YKD70": 3}),
    (["đặt 2 lốc đường phèn khanest", "đổi qua dtnest"], {"DT-YDP70L6": 2}),
    (["lấy 1 hộp quà đường phèn DTNest", "đổi sang tứ vị"], {"DT-YTV70HQ": 1}),
    (["lấy 2 hũ đường phèn", "dtnest"], {"DT-YDP70": 2}),
    (["3 đông trùng", "hộp quà"], {"DT-YDT70HQ": 3}),
    (["đặt 2 hũ yến tứ vị", "sửa sl thành 3 nha"], {"DT-YTV70": 3}),
    (["đặt 0 hũ yến tứ vị", "vậy -2 hũ"], {}),
    (["mua 2 lốc không đường"], {}),
    (["3 hộp tứ vị bao nhiêu"], {}),
])
async def test_luong4_short_orders(shop, turns, expected):
    for text in turns:
        result = await say(shop, text)
    assert items(result) == expected, result


@pytest.mark.asyncio
async def test_luong4_unclear_item_is_asked_not_dropped(shop):
    result = await say(shop, "2 hộp đông trùng, 1 thố, 3 hũ trẻ em")
    assert items(result) == {"DT-YDT70HQ": 2, "DT-YT800": 1}
    assert "3 hũ trẻ em" in result["reply"] and "Canxi" in result["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize("question,needles", [
    ("đơn còn gì", ["x2", "90.000đ"]),
    ("tổng nhiêu vậy", ["90.000đ"]),
    ("có tặn gì ko shop", ["chưa có quà tặng"]),
    ("chốc đơn", ["họ tên", "số điện thoại", "địa chỉ"]),
    ("giao liền?", ["2–4 giờ"]),
    ("khi nào giao", ["2–4 giờ"]),
    ("yến đông trùng uống lúc nào tốt", ["1-2 hũ/ngày"]),
    ("thời tiết hôm nay thế nào", ["ngoài chuyên môn"]),
    ("viết giúp mình đoạn code python", ["ngoài chuyên môn"]),
])
async def test_luong4_questions_with_open_draft(shop, question, needles):
    await say(shop, "đặt 2 hũ yến không đường DTNest")
    result = await say(shop, question)
    assert items(result) == {"DT-YKD70": 2}
    assert all(n in result["reply"] for n in needles), result["reply"]


@pytest.mark.asyncio
async def test_luong4_phone_with_letters_is_rejected(shop):
    await say(shop, "đặt 1 hộp chè yến 2 chén")
    result = await say(shop, "Nguyen Van An, 090abc1234, 1 Le Loi, Nha Trang")
    assert "chưa hợp lệ" in result["reply"]
    assert not result["draft_order"].get("customer_phone")


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["quà biếu 300k", "300k quà biếu", "tầm 300 nghìn biếu sếp chọn gì"])
async def test_luong4_gift_budget_is_respected(shop, text):
    reply = (await say(shop, text))["reply"]
    assert "290.000đ" in reply and "320.000đ" not in reply and "380.000đ" not in reply
