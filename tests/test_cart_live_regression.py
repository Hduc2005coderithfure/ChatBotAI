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
    assert "2 đến 4 giờ" in a["reply"] and "ngoài chuyên môn" not in a["reply"]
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
    assert a["draft_order"]["discount_vnd"] == 48000  # DTFOOD10 không cộng dồn: lấy mức lợi hơn (48.000đ > 24.000đ)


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


@pytest.mark.asyncio
async def test_boxed_orders_never_downgrade_to_single_jar_or_bag(shop):
    """Khách nói hộp/lốc/khay thì đơn phải đúng hộp/lốc/khay, không hạ xuống hũ lẻ hay gói zip."""
    cases = [
        ("yến đường phèn KhaNest loại hộp, mình đặt 3 hộp", {"KN-YDP70HQ": 3}),
        ("đặt 2 hộp yến đường phèn dtnest", {"DT-YDP70HQ": 2}),
        ("đặt 2 hộp yến đông trùng", {"DT-YDT70HQ": 2}),
        ("đặt 1 hộp yến tứ vị", {"DT-YTV70HQ": 1}),
        ("đặt 2 hộp 6 hũ yến không đường", {"DT-YKD70HQ": 2}),
        ("đặt 2 hộp yến trẻ em", {"DT-YK70HQ": 2}),
        ("đặt 2 lốc yến trẻ em dtnest", {"DT-YK70L6": 2}),
        ("đặt 2 khay yến trẻ em dtnest", {"DT-YK70C": 2}),
        ("đặt 2 khay yến đường phèn dtnest", {"DT-YDP70C": 2}),
        ("đặt 2 hộp 12 gói rong nho", {"DT-RH240": 2}),
        ("đặt 2 hộp rong nho 5 gói", {"DT-RH100": 2}),
        ("đặt 3 hộp rong nho khasea", {"KS-RN100": 3}),
        ("đặt 2 hộp yến đường phèn khanest và 1 hộp 12 gói rong nho", {"KN-YDP70HQ": 2, "DT-RH240": 1}),
        # Hũ lẻ, gói lẻ vẫn như cũ
        ("đặt 5 hũ yến không đường", {"DT-YKD70": 5}),
        ("đặt 12 gói rong nho", {"DT-RT100": 12}),
        ("đặt 6 hũ yến không đường đóng hộp", {"DT-YKD70": 6}),
    ]
    for message, expected in cases:
        await shop.post("/api/v1/sessions", json={"reset": True})
        result = await say(shop, message)
        assert items(result) == expected, (message, result["reply"])


@pytest.mark.asyncio
async def test_boxed_order_asks_when_unclear_then_keeps_quantity(shop):
    cases = [
        ("đặt 2 hũ yến đường phèn", "loại dtnest đi", {"DT-YDP70": 2}),
        ("đặt 2 lốc yến trẻ em", "canxi", {"KN-YKC70L6": 2}),
        ("đặt 2 hộp rong nho", "loại 12 gói", {"DT-RH240": 2}),
        ("đặt 2 hộp rong nho", "240g nhé", {"DT-RH240": 2}),
    ]
    for order, choice, expected in cases:
        await shop.post("/api/v1/sessions", json={"reset": True})
        asked = await say(shop, order)
        assert items(asked) == {} and "muốn chọn" in asked["reply"], (order, asked["reply"])
        assert items(await say(shop, choice)) == expected, (order, choice)

    # Hộp quà chỉ khác hãng: ghi luôn KhaNest, khách muốn DTNest thì đổi
    await shop.post("/api/v1/sessions", json={"reset": True})
    boxed = await say(shop, "đặt 2 hộp yến đường phèn")
    assert items(boxed) == {"KN-YDP70HQ": 2} and "290.000đ" in boxed["reply"]
    assert items(await say(shop, "đổi sang DTNest")) == {"DT-YDP70HQ": 2}

    # Cách đặt khác (cho mình, mình lấy, thêm, chỉ nói số lượng, viết tắt) cũng ghi luôn KhaNest (duc chốt 22/12/2026)
    for order in (
        "cho mình 2 hộp yến đường phèn",
        "mình lấy 2 hộp yến đường phèn",
        "cho chị 2 hộp yến đường phèn nhé",
        "thêm 2 hộp yến đường phèn",
        "2 hộp yến đường phèn",
        "cho mik 2 hop yen dg phen",
    ):
        await shop.post("/api/v1/sessions", json={"reset": True})
        boxed = await say(shop, order)
        assert items(boxed) == {"KN-YDP70HQ": 2} and "290.000đ" in boxed["reply"], (order, boxed["reply"])
    # Hỏi giá thì chỉ báo giá, chưa ghi giỏ
    await shop.post("/api/v1/sessions", json={"reset": True})
    assert items(await say(shop, "2 hộp yến đường phèn bao nhiêu")) == {}

    # Khách hỏi sang chuyện khác thì lệnh đặt chờ bị bỏ, không tự lên đơn về sau
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "đặt 2 hũ yến đường phèn")
    await say(shop, "giá sao")
    assert items(await say(shop, "khanest")) == {}


@pytest.mark.asyncio
async def test_missing_pack_is_told_and_rong_nho_context_box(shop):
    r = await say(shop, "đặt 2 lốc yến không đường")
    assert items(r) == {} and "chưa có loại lốc" in r["reply"] and "290.000đ" in r["reply"]
    await shop.post("/api/v1/sessions", json={"reset": True})
    await say(shop, "rong nho giá sao")
    assert items(await say(shop, "đặt 2 hộp 12 gói")) == {"DT-RH240": 2}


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
    ("giao liền?", ["2 đến 4 giờ"]),
    ("khi nào giao", ["2 đến 4 giờ"]),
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message,expected,name,phone,address",
    [
        ("đặt 2 hũ yến không đường DTNest giao 12 Lê Lợi, phường Bến Nghé, quận 1, TP HCM", {"DT-YKD70": 2}, None, None, "12 Lê Lợi, phường Bến Nghé, quận 1, TP HCM"),
        ("đặt 2 hũ yến không đường và 1 hộp yến tứ vị giao 12/3 Lê Lợi Nha Trang, tên Lan, sđt 0900000004", {"DT-YKD70": 2, "DT-YTV70HQ": 1}, "Lan", "0900000004", "12/3 Lê Lợi Nha Trang"),
        ("tên Lan, 0900000004, 12 Lê Lợi Nha Trang, đặt 2 hũ yến không đường và 1 hộp yến tứ vị", {"DT-YKD70": 2, "DT-YTV70HQ": 1}, "Lan", "0900000004", "12 Lê Lợi Nha Trang"),
        ("đặt 1 hộp 12 gói rong nho, giao 5 Trần Phú Nha Trang nhé", {"DT-RH240": 1}, None, None, "5 Trần Phú Nha Trang"),
        ("đặt 2 hũ yến không đường giao 2 giờ chiều nay", {"DT-YKD70": 2}, None, None, None),
    ],
)
async def test_contact_written_inside_order_message(shop, message, expected, name, phone, address):
    r = await say(shop, message)
    draft = r["draft_order"]
    assert items(r) == expected, r["reply"]
    assert (draft.get("customer_name"), draft.get("customer_phone"), draft.get("shipping_address")) == (name, phone, address)


@pytest.mark.asyncio
async def test_remove_the_only_item_without_asking_again(shop):
    for text in ("bỏ đi", "bỏ món đó đi"):
        await shop.post("/api/v1/sessions", json={"reset": True})
        await say(shop, "đặt 2 hũ yến không đường DTNest")
        r = await say(shop, text)
        assert items(r) == {} and "đã bỏ" in r["reply"], r["reply"]


@pytest.mark.asyncio
async def test_price_of_several_products_in_one_question(shop):
    r = await say(shop, "hộp quà tứ vị và rong nho 240g giá bao nhiêu")
    assert "320.000đ" in r["reply"] and "190.000đ" in r["reply"] and "70.000đ" not in r["reply"]
    r = await say(shop, "yến đường phèn khanest với đông trùng giá sao")
    assert "37.000đ" in r["reply"] and "60.000đ" in r["reply"] and "45.000đ" not in r["reply"]


@pytest.mark.asyncio
async def test_damaged_goods_report_is_not_an_order_or_baby_question(shop):
    for text in ("hôm qua mua 2 hũ bị bể", "hom qua mua 2 hu bi be", "hàng giao tới bị bể 1 hũ", "yến bị vỡ rồi shop ơi"):
        await shop.post("/api/v1/sessions", json={"reset": True})
        r = await say(shop, text)
        assert r["handoff"]["support_id"] and items(r) == {}, (text, r["reply"])
    for text in ("hũ yến bị bể có được đổi không", "hàng bị vỡ thì sao", "yến cho bé bị biếng ăn"):
        await shop.post("/api/v1/sessions", json={"reset": True})
        r = await say(shop, text)
        assert not r["handoff"]["support_id"], (text, r["reply"])


@pytest.mark.asyncio
async def test_dtnest_for_kid_is_remembered(shop):
    for turns in (["yến dtnest cho bé 4 tuổi", "tôi một lốc đi"], ["bé 4 tuổi", "dtnest đi", "tôi một lốc đi"]):
        await shop.post("/api/v1/sessions", json={"reset": True})
        for text in turns:
            r = await say(shop, text)
        assert items(r) == {"DT-YK70L6": 1}, (turns, r["reply"])
    await shop.post("/api/v1/sessions", json={"reset": True})
    assert "chưa nên" in (await say(shop, "yến dtnest cho bé 8 tháng"))["reply"]


@pytest.mark.asyncio
async def test_typed_voucher_is_remembered_when_asking_discount(shop):
    for amount, must in (("300k", "30.000đ"), ("1 triệu", "80.000đ"), ("100k", "200.000đ")):  # DTFOOD10 không cộng dồn với ưu đãi đơn 1 triệu
        await shop.post("/api/v1/sessions", json={"reset": True})
        await say(shop, "mình có mã DTFOOD10")
        r = (await say(shop, f"đơn {amount} giảm bao nhiêu"))["reply"]
        assert must in r and "DTFOOD10" not in r and "500.000đ" not in r, (amount, r)
    await shop.post("/api/v1/sessions", json={"reset": True})
    assert "mã" not in (await say(shop, "đơn 300k giảm bao nhiêu"))["reply"]


@pytest.mark.asyncio
async def test_store_location_question(shop):
    r = (await say(shop, "Siêu thị DT ở đâu"))["reply"]
    assert "Thôn Đắc Lộc, Phường Bắc Nha Trang" in r and "Baby Joy" not in r


@pytest.mark.asyncio
async def test_change_quantity_right_after_confirm(shop):
    d = (await say(shop, "đặt 1 hũ yến không đường DTNest, tên Lan, 0900000004, 12 Lê Lợi Nha Trang"))["draft_order"]
    c = await shop.post("/api/v1/orders/confirm", json={"draft_id": d["draft_id"], "version": d["version"]})
    assert c.status_code == 200, c.text
    r = (await say(shop, "ơ mình muốn đổi thành 2 hũ được không"))["reply"]
    assert "tên sản phẩm hoặc hương vị" not in r and "90.000đ" in r, r


# ---------- Luồng 5: chốt đơn (duc duyệt 100 câu ngày 18/12) ----------
def who(r):
    d = r.get("draft_order") or {}
    return d.get("customer_name"), d.get("customer_phone"), d.get("shipping_address")


async def confirm(c, r):
    d = r["draft_order"]
    res = await c.post("/api/v1/orders/confirm", json={"draft_id": d["draft_id"], "version": d["version"]})
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.parametrize("message,code,expected", [
    ("Lấy 2 hũ yến không đường DTNest cho An Mẫu", {"DT-YKD70": 2}, ("An Mẫu", None, None)),
    ("Cho mình 1 hũ yến không đường DTNest, giao Số 11 đường Kiểm Thử, Nha Trang, số 0900000001.", {"DT-YKD70": 1}, (None, "0900000001", "Số 11 đường Kiểm Thử, Nha Trang")),
    ("Giao Số 12 đường Kiểm Thử, Hà Nội, 1 hũ DTNest đường phèn", {"DT-YDP70": 1}, (None, None, "Số 12 đường Kiểm Thử, Hà Nội")),
    ("0900000002, giao So 12 duong Kiem Thu, Ha Noi, Cho minh 1 hu yen duong phen DTNest.", {"DT-YDP70": 1}, (None, "0900000002", "So 12 duong Kiem Thu, Ha Noi")),
    ("cho mik 1 hủ yến đường phèn DTNest, Bình Mẫu, Số 12 đường Kiểm Thử, Hà Nội ak", {"DT-YDP70": 1}, ("Bình Mẫu", None, "Số 12 đường Kiểm Thử, Hà Nội")),
    ("Cho minh 1 hu yen duong phen KhaNest, Chi Mau, 0900000003, So 13 duong Kiem Thu, Da Nang.", {"KN-YDP70": 1}, ("Chi Mau", "0900000003", "So 13 duong Kiem Thu, Da Nang")),
    ("Số 16 đường Kiểm Thử, Hải Phòng, 0900000006, Lan Mẫu, Cho mình 1 gói zip rong nho Okinawa 100g.", {"DT-RT100": 1}, ("Lan Mẫu", "0900000006", "Số 16 đường Kiểm Thử, Hải Phòng")),
    ("Lấy 2 hũ yến tứ vị DTNest, à 1 hũ thôi, Dũng Mẫu", {"DT-YTV70": 1}, ("Dũng Mẫu", None, None)),
    ("Lấy hũ đông trùng DTNest, Hà Mẫu 0900000005 ak", {"DT-YDT70": 1}, ("Hà Mẫu", "0900000005", None)),
    ("Lay 1 hop rong nho Okinawa 5 goi va 1 hu yen khong duong DTNest, Minh Mau 0900000007", {"DT-RH100": 1, "DT-YKD70": 1}, ("Minh Mau", "0900000007", None)),
    ("Lấy hộp rong nho Okinawa 5 gói và hũ đông trùng DTNest, bỏ hũ đông trùng nhé", {"DT-RH100": 1}, (None, None, None)),
    ("nguyễn văn nam, 0912345678, 25 trần phú, nha trang, đặt 2 hũ dtnest không đường", {"DT-YKD70": 2}, ("nguyễn văn nam", "0912345678", "25 trần phú, nha trang")),
    ("1 hũ đường phèn DTNest, 2 hũ tứ vị DTNest, Lê Minh Anh 0977000111, thôn 3 xã Vĩnh Phương, Nha Trang", {"DT-YDP70": 1, "DT-YTV70": 2}, ("Lê Minh Anh", "0977000111", "thôn 3 xã Vĩnh Phương, Nha Trang")),
])
@pytest.mark.asyncio
async def test_order_sentence_keeps_item_name_phone_address_apart(shop, message, code, expected):
    r = await say(shop, message)
    assert items(r) == code, r["reply"]
    assert who(r) == expected


@pytest.mark.asyncio
async def test_wrong_phone_in_order_sentence_is_reported_and_other_fields_kept(shop):
    r = await say(shop, "Cho mình 1 hũ yến không đường DTNest, An Mẫu, 09001, Số 11 đường Kiểm Thử, Nha Trang.")
    assert "chưa hợp lệ" in r["reply"] and who(r) == ("An Mẫu", None, "Số 11 đường Kiểm Thử, Nha Trang")


@pytest.mark.parametrize("edit,expected", [
    ("Đổi tên người nhận thành Bình Mẫu", ("Bình Mẫu", "0900000001", "Số 11 đường Kiểm Thử, Nha Trang")),
    ("Doi ten nguoi nhan thanh Binh Mau", ("Binh Mau", "0900000001", "Số 11 đường Kiểm Thử, Nha Trang")),
    ("Sđt nhận hàng đổi sang 0900000002", ("Chi Mẫu", "0900000002", "Số 11 đường Kiểm Thử, Nha Trang")),
    ("Giao qua Số 36 đường Mẫu, Đà Lạt thay địa chỉ cũ nhé", ("Chi Mẫu", "0900000001", "Số 36 đường Mẫu, Đà Lạt")),
    ("ship 1 tiếng ko", ("Chi Mẫu", "0900000001", "Số 11 đường Kiểm Thử, Nha Trang")),
])
@pytest.mark.asyncio
async def test_edit_one_contact_field_keeps_the_others(shop, edit, expected):
    await say(shop, "Cho mình 1 hũ yến không đường DTNest")
    await say(shop, "Chi Mẫu, 0900000001, Số 11 đường Kiểm Thử, Nha Trang")
    await say(shop, edit)
    assert who(await say(shop, "xem đơn")) == expected


@pytest.mark.asyncio
async def test_address_in_any_province_completes_the_order(shop):
    for msg in ("Cho mình 1 hũ yến đông trùng DTNest", "Số 15 đường Kiểm Thử, Cần Thơ", "Hà Mẫu"):
        await say(shop, msg)
    r = await say(shop, "0900000005")
    assert r["business_state"] == "DRAFT_READY" and "Số 15 đường Kiểm Thử, Cần Thơ" in r["reply"]


@pytest.mark.asyncio
async def test_only_take_one_changes_quantity(shop):
    await say(shop, "Lấy 2 hộp rong nho Okinawa 5 gói")
    await say(shop, "Minh Mẫu, 0900000007, Số 17 đường Kiểm Thử, Đà Lạt")
    assert items(await say(shop, "Chỉ lấy 1 thôi")) == {"DT-RH100": 1}


@pytest.mark.parametrize("message,total", [
    ("Lấy 1 lốc yến tứ vị DTNest 6 hũ, áp DTFOOD10 ak", 270000),
    ("Đặt lốc yến đường phèn KhaNest 6 hũ với KHACHMOI20", 196000),
    ("1 gói zip rong nho Okinawa 100g, áp KHACHMOI20", 70000),
])
@pytest.mark.asyncio
async def test_voucher_in_order_sentence_is_applied_and_never_named(shop, message, total):
    r = await say(shop, message)
    assert r["draft_order"]["total_vnd"] == total, r["reply"]
    assert "DTFOOD10" not in r["reply"] and "KHACHMOI20" not in r["reply"]
    r = await say(shop, "Phúc Mẫu, 0900000009, Số 19 đường Kiểm Thử, Quy Nhơn")
    assert r["draft_order"]["total_vnd"] == total and "DTFOOD10" not in r["reply"] and "KHACHMOI20" not in r["reply"]


@pytest.mark.asyncio
async def test_typing_a_phone_never_reveals_another_customer(shop):
    await say(shop, "Cho mình 1 hũ yến không đường DTNest")
    r = await say(shop, "An Mẫu, 0900000001, Số 11 đường Kiểm Thử, Nha Trang")
    await confirm(shop, r)
    # Người khác, trình duyệt khác, chỉ biết số điện thoại
    async with httpx.AsyncClient(transport=shop._transport, base_url="http://test") as other:
        await other.post("/api/v1/sessions", json={"reset": True})
        await say(other, "Cho mình 1 hũ yến tứ vị DTNest")
        r = await say(other, "0900000001")
        assert who(r) == (None, "0900000001", None)
        assert "An Mẫu" not in r["reply"] and "Kiểm Thử" not in r["reply"]
        # Kể cả khi đặt xong bằng số đó cũng không xem được đơn của người trước
        r = await say(other, "Kẻ Lạ, Số 99 đường Khác, Huế")
        await confirm(other, r)
        r = await say(other, "kiểm tra đơn vừa chốt")
        assert "An Mẫu" not in r["reply"] and "không đường" not in r["reply"]


@pytest.mark.asyncio
async def test_same_messenger_account_still_gets_saved_contact(shop):
    engine = shop._transport.app.state.mvp_engine

    async def start():
        await shop.post("/api/v1/sessions", json={"reset": True})
        sid = (await say(shop, "chào shop"))["session_id"]
        (await engine._load_ctx(sid))["fb_psid"] = "psid-test-1"

    await start()
    await say(shop, "Cho mình 1 hũ yến không đường DTNest")
    await confirm(shop, await say(shop, "An Mẫu, 0900000001, Số 11 đường Kiểm Thử, Nha Trang"))
    await start()
    r = await say(shop, "Cho mình 1 hũ yến tứ vị DTNest")
    assert "An Mẫu" in r["reply"] and "Đây có phải là thông tin của anh/chị" in r["reply"]


@pytest.mark.asyncio
async def test_after_confirm_tracking_change_and_cancel_hide_internal_codes(shop):
    await say(shop, "Cho mình 1 hũ yến tứ vị DTNest")
    await confirm(shop, await say(shop, "Dũng Mẫu, 0900000004, Số 14 đường Kiểm Thử, Huế"))
    r = await say(shop, "Đơn giao tới đâu rồi?")
    assert "Huế" in r["reply"] and "2 đến 4 ngày" in r["reply"]
    r = await say(shop, "Đổi đơn thành 2 hũ yến tứ vị DTNest")
    assert r["business_state"] == "POST_ORDER_AWAIT_CONFIRM" and "100.000đ" in r["reply"] and "DT-YTV70" not in r["reply"]
    await say(shop, "Giữ nguyên đơn cũ")
    r = await say(shop, "Hủy đơn vừa xác nhận")
    assert r["business_state"] == "POST_ORDER_AWAIT_CONFIRM" and "50.000đ" in r["reply"] and "DT-YTV70" not in r["reply"]


@pytest.mark.parametrize("message,needle", [
    ("Toi co don dat hom qua, giao toi dau roi ak", "mã đơn"),
    ("hàng của mình giao chưa", "mã đơn"),
    ("Một lốc yến đường phèn KhaNest 6 hũ hết bao nhiêu tiền hàng?", "216.000đ"),
    ("Tôi muốn 1 hộp quà yến không đường DTNest, đã chốt chưa?", "chưa chốt"),
])
@pytest.mark.asyncio
async def test_short_order_questions(shop, message, needle):
    r = await say(shop, message)
    assert needle in r["reply"] and len(r["reply"].split()) < 60


@pytest.mark.asyncio
async def test_compound_edit_100g_empty_cart_reset_and_dual_intent_images(shop):
    """Hồi quy 3 lỗi E2E 30/12: sửa gộp bớt+đổi có '100g', xóa món cuối không hiện nút điền SĐT, và đủ ảnh DTNest ở câu 2 ý."""
    # 1. Sửa gộp: bớt 1 hộp quà KhaNest + đổi gói zip 100g sang 2 hộp rong nho 100g 5 gói
    r1 = await say(shop, "thôi lấy 2 hộp quà KhaNest đường phèn 6 hũ với 1 gói zip rong nho Okinawa 100g")
    assert items(r1) == {"KN-YDP70HQ": 2, "DT-RT100": 1}
    r2 = await say(shop, "bớt 1 hộp quà KhaNest, đổi gói zip rong nho thành 2 hộp rong nho 100g 5 gói giúp anh")
    assert items(r2) == {"KN-YDP70HQ": 1, "DT-RH100": 2}, r2["reply"]
    assert r2["draft_order"]["subtotal_vnd"] == 410000
    assert r2["draft_order"]["discount_vnd"] == 0

    # 2. Xóa hết món cuối cùng: chuyển về CONSULTING, draft_order=None, không hiện nút "Điền nhanh Họ tên, SĐT và Địa chỉ"
    await shop.post("/api/v1/sessions", json={"reset": True})
    r_add = await say(shop, "ok đặt 2 hũ DTNest đường phèn đi")
    assert items(r_add) == {"DT-YDP70": 2} and r_add["business_state"] == "DRAFT_COLLECTING"
    r_del = await say(shop, "bỏ 2 hũ DTNest đường phèn luôn đi")
    assert items(r_del) == {}
    assert r_del["business_state"] == "CONSULTING"
    assert not any("Điền nhanh" in str(q.get("label") or "") for q in (r_del.get("quick_replies") or []))

    # 3. Câu hỏi 2 ý: phải kèm ảnh DTNest đường phèn 70ml khách hỏi giá trực tiếp, và không tạo giỏ
    await shop.post("/api/v1/sessions", json={"reset": True})
    r_dual = await say(shop, "Yến đường phèn có mấy loại? 2 hũ DTNest đường phèn bao nhiêu tiền?")
    assert items(r_dual) == {}
    titles = [str(im.get("title") or "") for im in (r_dual.get("images") or [])]
    assert any("DTNest - Yến chưng đường phèn 70ml" in t for t in titles), titles
