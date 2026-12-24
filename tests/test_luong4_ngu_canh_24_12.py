"""Luồng 4 (24/12/2026): hiểu đúng món khách đặt, giữ giỏ khi khách nhắc lại, câu hỏi không làm đổi giỏ."""
import httpx
import pytest

from app.catalog_lookup import CatalogStore, normalize_vn
from app.config import Settings
from app.main import create_app


def _app(tmp_path):
    return create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "t.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sh"), LOCAL_UPLOADS_DIR=str(tmp_path / "up"), GEMINI_API_KEY="", QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))


async def _chat(tmp_path, turns):
    app = _app(tmp_path)
    replies = []
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        for turn in turns:
            body = (await client.post("/api/v1/chat/messages", json={"message": turn})).json()
            replies.append(body["reply"])
    cart = {i["product_code"]: i["qty"] for i in (body.get("draft_order") or {}).get("items", [])}
    return cart, replies


def test_faq_one_word_title_and_short_keyword_do_not_match_inside_other_words():
    """Mục FAQ tiêu đề "hú", từ khóa "hu" không được khớp vào "chưa", "như", "hũ" rồi làm bot chào lại giữa phiên."""
    catalog = CatalogStore.from_csv_dir("seed")
    catalog.policies.append({
        "policy_id": "POL_TEST_HU", "topic": "greeting", "title": "hú", "keywords": "hu", "content": "Dạ em chào bạn ạ",
        "updated_at": "", "image_urls": "", "priority_tier": "1", "hit_count": "0",
    })
    for question in ("chưa mở thì để ngoài được bao lâu nhỉ", "vậy cứ lấy như lúc nãy nhé", "lấy 2 hũ cái đó nha"):
        hits = [p["policy_id"] for _, _, p in catalog.search_policies_scored(question)]
        assert "POL_TEST_HU" not in hits, question


def test_typos_of_brand_and_line_are_read_as_the_real_names():
    assert normalize_vn("khanet duog fen") == "khanest duong phen"
    assert normalize_vn("khay dg phen dtnes") == "khay duong phen dtnest"
    assert normalize_vn("đường phèn") == "duong phen"


@pytest.mark.asyncio
@pytest.mark.parametrize("turns,expected", [
    # Dòng 2: khách nhắc lại đơn cũ thì giữ giỏ, không đọc số lượng thành món mới
    (["lấy mình 2 hũ tứ vị DTNest với 1 hũ đông trùng cùng hãng", "ok lấy ba hũ như mình nói đầu tiên nha"], {"DT-YTV70": 2, "DT-YDT70": 1}),
    (["lấy mình 2 hũ tứ vị DTNest", "mình nhận hàng trả tiền được chứ", "vậy cứ lấy như lúc nãy nhé"], {"DT-YTV70": 2}),
    # Dòng 3: "bỏ ngoài / bỏ tủ lạnh" là hỏi bảo quản, không phải bỏ món
    (["lấy mình 2 hũ tứ vị DTNest với 1 hũ đông trùng cùng hãng", "tứ vị chưa mở bỏ ngoài được ko"], {"DT-YTV70": 2, "DT-YDT70": 1}),
    (["lấy mình 2 hũ tứ vị DTNest với 1 hũ đông trùng cùng hãng", "đông trùng mở rồi bỏ tủ lạnh được mấy tiếng"], {"DT-YTV70": 2, "DT-YDT70": 1}),
    # Dòng 4: hiểu đúng món
    (["cho chị 2 hộp yến đường phèn để biếu"], {"KN-YDP70HQ": 2}),
    (["lấy cho mình 2 hũ đường phèn nha", "loại 45k"], {"DT-YDP70": 2}),
    (["lấy cho mình 2 hũ đường phèn nha", "lấy loại 37 nghìn"], {"KN-YDP70": 2}),
    (["khanet duog fen hu le bn 1 hu", "lấy 2 hũ cái đó nha"], {"KN-YDP70": 2}),
    (["cho em 1 túi thạch rong nho nửa ký, 2 chén chè yến rong nho"], {"TTRN500": 1, "CYRN": 2}),
    (["mình lấy 1 hộp quà yến đường phèn với 4 hũ lẻ DTNest đường phèn, cả hai đều DTNest nhé"], {"DT-YDP70HQ": 1, "DT-YDP70": 4}),
    (["hũ lẻ DTNest đường phèn với không đường giá sao shop", "lấy chị 3 hũ loại 45k nha"], {}),
    (["hũ lẻ DTNest đường phèn với không đường giá sao shop", "lấy chị 3 hũ loại 45k nha", "không đường nha, cho ba chị"], {"DT-YKD70": 3}),
    # Hộp chè 2 chén vẫn là hộp, 2 chén lẻ là chén
    (["3 hộp chè 2 chén"], {"CYH2": 3}),
    (["đặt 2 chén chè ngũ vị"], {"CYNV": 2}),
    # Dòng 5: đổi ý, phủ định
    (["lấy mình 1 hộp quà KhaNest đường phèn", "KhaNest đường phèn có lốc 6 hũ ko em", "không, loại lốc kia nha", "lốc đó lấy 2 cái luôn"], {"KN-YDP70L6": 2}),
    (["cho chị 2 hộp yến đường phèn để biếu", "à đổi sang DTNest giùm chị", "đừng đổi sang lốc nha, chị lấy đi biếu"], {"DT-YDP70HQ": 2}),
    (["lấy 3 hũ lẻ đông trùng DTNest với 1 chén chè ngũ vị", "à nhầm, ý mình là tứ vị, chè thì đúng rồi"], {"DT-YTV70": 3, "CYNV": 1}),
    (["lấy 3 hũ lẻ đông trùng DTNest với 1 chén chè ngũ vị", "chè ngũ vị mình chưa lấy nữa nha"], {"DT-YDT70": 3}),
    (["lấy mình 2 khay màng co đường phèn DTNest nha", "không lấy khay đâu, đổi loại 6 hũ kia đi", "lốc xách tay ấy, vẫn 2"], {"DT-YDP70L6": 2}),
    (["lấy mình 2 khay màng co đường phèn DTNest nha", "không lấy khay đâu, đổi loại 6 hũ kia đi", "lốc xách tay ấy, vẫn 2",
      "à thêm 1 hũ lẻ cùng hãng cùng vị nha", "hũ lẻ thêm lúc nãy bỏ nha em"], {"DT-YDP70L6": 2}),
    (["lấy mình 2 hộp rong nho Okinawa 100g 5 gói với 2 hộp rong nho Khasea nha",
      "đổi 2 hộp Khasea thành 2 gói zip Okinawa 100g đi, với thêm 1 chén chè yến rong nho và 1 chén chè ngũ vị",
      "thôi bỏ 2 chén lẻ đi, đổi thành 1 hộp 2 chè yến đi biếu cho đẹp"], {"DT-RH100": 2, "DT-RT100": 2, "CYH2": 1}),
    (["cho e 1 lốc yến trẻ em KhaNest Taurine Lysine với 1 lốc trẻ em DTNest", "thôi bỏ hết giỏ giúp mình đi, để hỏi bác sĩ xong rồi mua sau"], {}),
    (["đặt 2 hũ yến đường phèn DTNest", "à không, đổi sang yến tứ vị"], {"DT-YTV70": 2}),
], ids=[
    "nhu-minh-noi-dau-tien", "nhu-luc-nay", "bo-ngoai-la-hoi-bao-quan", "bo-tu-lanh-la-hoi-bao-quan", "de-bieu-ghi-khanest",
    "chon-theo-gia-45k", "chon-theo-gia-37-nghin", "go-sai-ten-hang", "nua-ky-la-tui-500g", "voi-va-ca-hai-deu-dtnest",
    "gia-trung-thi-hoi-lai", "gia-trung-khach-chon-loai", "hop-che-2-chen", "chen-le-ngu-vi",
    "khong-loai-loc-kia", "dung-doi-sang-loc", "nham-y-minh-la-tu-vi", "chua-lay-nua-la-bo", "doi-loai-6-hu-kia",
    "bo-hu-le-them-luc-nay", "bo-2-chen-le", "bo-het-gio", "a-khong-doi-sang-tu-vi",
])


async def test_cart_follows_what_the_customer_means(tmp_path, turns, expected):
    cart, replies = await _chat(tmp_path, turns)
    assert cart == expected, replies[-1]
    assert not any("em chào" in r.lower() for r in replies[1:]), replies


@pytest.mark.asyncio
async def test_price_question_for_two_items_lists_both_prices(tmp_path):
    cart, replies = await _chat(tmp_path, ["hũ lẻ DTNest đường phèn với không đường giá sao shop"])
    assert cart == {}
    assert "Yến đường phèn DTNest" in replies[0] and "Yến không đường DTNest" in replies[0], replies[0]


@pytest.mark.asyncio
async def test_same_price_pick_asks_which_one(tmp_path):
    _, replies = await _chat(tmp_path, ["hũ lẻ DTNest đường phèn với không đường giá sao shop", "lấy chị 3 hũ loại 45k nha"])
    assert "đường phèn" in replies[-1] and "không đường" in replies[-1] and "loại nào" in replies[-1], replies[-1]


@pytest.mark.asyncio
async def test_storage_question_with_bo_gets_storage_answer(tmp_path):
    _, replies = await _chat(tmp_path, ["lấy mình 2 hũ tứ vị DTNest với 1 hũ đông trùng cùng hãng", "tứ vị chưa mở bỏ ngoài được ko"])
    assert "khô thoáng" in replies[-1], replies[-1]

@pytest.mark.asyncio
async def test_read_back_cart_when_customer_asks(tmp_path):
    cart, replies = await _chat(tmp_path, ["lấy 3 hũ lẻ đông trùng DTNest với 1 chén chè ngũ vị", "đọc lại giỏ giúp mình, sợ nhầm vị"])
    assert cart == {"DT-YDT70": 3, "CYNV": 1}
    assert "đông trùng" in replies[-1] and "Ngũ vị" in replies[-1], replies[-1]


# ---- Đơn đã chốt, đơn đã giao, tin trùng (luồng 4 dòng 6–9) ----
import csv
import json
from pathlib import Path


class _Shop:
    """Phiên chat thật qua API: nhắn, xác nhận đơn, đổi trạng thái đơn như admin."""

    def __init__(self, client, sheets_dir: Path):
        self.client, self.sheets_dir, self.draft, self.session_id = client, sheets_dir, None, None

    async def say(self, text: str) -> str:
        body = (await self.client.post("/api/v1/chat/messages", json={"message": text})).json()
        self.session_id = body.get("session_id") or self.session_id
        if body.get("draft_order"):
            self.draft = body["draft_order"]
        if "xác nhận cập nhật" in str(body.get("reply")):
            body = (await self.client.post("/api/v1/chat/messages", json={"message": "đúng rồi"})).json()
        return str(body.get("reply"))

    async def confirm(self) -> str:
        r = await self.client.post("/api/v1/orders/confirm", json={"draft_id": self.draft["draft_id"], "version": int(self.draft.get("version") or 1)})
        assert r.status_code == 200, r.text
        self.draft = None
        return str(r.json().get("reply"))

    def rows(self, name: str) -> list[dict]:
        p = self.sheets_dir / name
        return [r for r in csv.DictReader(p.open(encoding="utf-8-sig"))] if p.exists() else []

    def order(self) -> dict:
        return [r for r in self.rows("Orders.csv") if r.get("session_id") == self.session_id][-1]

    def order_items(self) -> dict:
        return {i["product_code"]: int(i["qty"]) for i in json.loads(self.order().get("items_json") or "[]")}

    def tickets(self) -> int:
        return len([r for r in self.rows("Support.csv") if r.get("session_id") == self.session_id])

    async def set_status(self, status: str) -> None:
        r = await self.client.patch(f"/api/v1/admin/orders/{self.order()['order_id']}", json={"order_status": status})
        assert r.status_code == 200, r.text


async def _with_shop(tmp_path, steps):
    app = _app(tmp_path)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        sid = (await client.post("/api/v1/sessions", json={"reset": True})).json().get("session_id")
        shop = _Shop(client, tmp_path / "sh")
        shop.session_id = sid
        return await steps(shop)


@pytest.mark.asyncio
async def test_confirmed_order_quantity_phone_and_address_changes(tmp_path):
    async def steps(shop):
        await shop.say("cho mình 2 hộp quà yến tứ vị DTNest, Test Nguyễn Nam, 0900000451, 18 Hùng Vương, Nha Trang")
        await shop.confirm()
        await shop.say("shop ơi đổi thành 3 hộp giúp mình nha, sẵn mua biếu luôn")
        assert shop.order_items() == {"DT-YTV70HQ": 3}
        reply = await shop.say("ủa nãy nhắn sai số điện thoại, số đúng là 0900000499 nha shop")
        assert "giao nhầm" not in reply and shop.order()["customer_phone"] == "0900000499", reply
        assert shop.tickets() == 0
        await shop.say("mình nhập nhầm địa chỉ và số nhận, đổi sang 99 Hùng Vương, Nha Trang, sđt 0900000498 nha")
        assert shop.order()["customer_phone"] == "0900000498" and "99 Hùng Vương" in shop.order()["shipping_address"]
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_confirmed_order_add_and_remove_items(tmp_path):
    async def steps(shop):
        await shop.say("lấy 1 hộp 4 chén chè yến cao cấp với 1 hộp thạch thanh 15 cây, Test Nguyễn Dũng, 0900004213, 50 Hùng Vương, Nha Trang")
        await shop.confirm()
        await shop.say("bỏ hộp thạch thanh ra luôn đi shop, giữ lại hộp chè yến 4 chén thôi")
        assert shop.order_items() == {"CYH4": 1}
        await shop.say("à quên, thêm 1 lốc trẻ em KhaNest canxi vào đơn vừa rồi giúp mình với")
        assert shop.order_items() == {"CYH4": 1, "KN-YKC70L6": 1}
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_shipped_order_change_is_locked_and_late_damage_explains_48h(tmp_path):
    async def steps(shop):
        await shop.say("cho mình 2 hộp quà yến đường phèn DTNest, gửi Test Nguyễn Quân, 0900000456, 30 Yersin, Nha Trang")
        await shop.confirm()
        await shop.set_status("SHIPPING")
        reply = await shop.say("shop ơi đổi giúp sang vị khác, chuyển sang tứ vị được không?")
        assert "xuất kho" in reply and shop.order_items() == {"DT-YDP70HQ": 2}, reply
        await shop.set_status("COMPLETED")
        before = shop.tickets()
        reply = await shop.say("shop ơi mình nhận hàng 3 ngày rồi mới mở ra thấy bể 1 hũ, đổi giúp mình được không?")
        assert "48 giờ" in reply and "không nhận khiếu nại" in reply and "nhân viên tư vấn" in reply and not shop.draft, reply
        assert shop.tickets() == before + 1
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_two_complaints_in_one_session_share_one_ticket_and_keep_phone(tmp_path):
    async def steps(shop):
        reply = await shop.say("shop ơi hôm qua nhận hàng rồi, mình đặt hộp quà yến đông trùng mà mở ra thấy bị bể 1 hũ rồi")
        assert "48 giờ" in reply and len(reply.split()) < 60, reply
        await shop.say("mà có 1 hũ khác mình vặn mở nắp không nghe tiếng bụp luôn, có uống được không shop?")
        reply = await shop.say("mình tên Test Nguyễn Hà, sđt 0900004215, báo nhân viên gọi lại gấp giúp mình nha")
        assert "số điện thoại" not in reply, reply
        reply = await shop.say("ok mình chờ nhân viên gọi")
        assert "chuyển nhân viên xử lý ngay" not in reply, reply
        assert shop.tickets() == 1
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_resent_order_asks_before_adding_and_plain_ok_after_confirm(tmp_path):
    async def steps(shop):
        await shop.say("lấy mình 1 hộp quà yến tứ vị DTNest")
        reply = await shop.say("lấy mình 1 hộp quà yến tứ vị DTNest")
        assert "thêm 1 hộp nữa thành 2 hộp" in reply and {i["product_code"]: i["qty"] for i in shop.draft["items"]} == {"DT-YTV70HQ": 1}, reply
        await shop.say("có, thêm 1 hộp nữa")
        assert {i["product_code"]: i["qty"] for i in shop.draft["items"]} == {"DT-YTV70HQ": 2}
        await shop.say("lấy 1 hộp quà yến tứ vị với 1 hộp rong nho Okinawa 100g 5 gói. Test Nguyễn Hùng, 0900004219, 28 Lê Lợi, Nha Trang")
        assert shop.draft.get("customer_name") == "Test Nguyễn Hùng"
        await shop.confirm()
        reply = await shop.say("xong chưa shop, có bị lên 5 đơn không đó?")
        assert "chỉ có 1 đơn" in reply, reply
        reply = await shop.say("ok")
        assert "giá" not in reply and "cảm ơn" in reply, reply
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_keyboard_mash_asks_again(tmp_path):
    cart, replies = await _chat(tmp_path, ["cho mình 2 gói rong nho Okinawa 100g zip", "asdfgh"])
    assert cart == {"DT-RT100": 2} and "chưa hiểu" in replies[-1], replies[-1]


def test_gemini_reply_with_fake_stock_out_or_clock_promise_is_rejected():
    """Dòng 11: AI báo hết hàng món đang bán hoặc hứa giờ giao cụ thể thì bỏ, dùng lớp tại máy."""
    from app.gemini_chat import contradicts_catalog

    catalog = CatalogStore.from_csv_dir("seed")
    assert contradicts_catalog("Dạ yến đường phèn bên em đang tạm hết hàng ạ.", catalog)
    assert contradicts_catalog("Dạ shop giao kịp 7h tối nay cho mình ạ.", catalog)
    assert not contradicts_catalog("Dạ nội thành Nha Trang giao khoảng 2 đến 4 giờ ạ.", catalog)
    sold_out = next(p for p in catalog.products if not p.get("in_stock"))
    assert not contradicts_catalog(f"Dạ {sold_out['product_name']} hiện tạm hết hàng ạ.", catalog)


@pytest.mark.asyncio
async def test_price_in_order_of_pack_kinds_then_pick_by_position(tmp_path):
    cart, replies = await _chat(tmp_path, [
        "shop báo giá theo thứ tự cho mình nha, khay rồi tới lốc đường phèn DTNest",
        "lấy 1 cái thứ 2 nha",
        "cái đầu tiên lấy thêm 2 luôn",
    ])
    assert "254.000đ" in replies[0] and "264.000đ" in replies[0], replies[0]
    assert cart == {"DT-YDP70L6": 1, "DT-YDP70C": 2}


@pytest.mark.asyncio
async def test_ok_with_later_reorder_confirms_cancel(tmp_path):
    async def steps(shop):
        await shop.say("lấy mình 2 lốc yến đường phèn KhaNest, Test Nguyễn Phúc, 0900000455, 25 Lý Tự Trọng, Nha Trang")
        await shop.confirm()
        assert "hủy đơn" in await shop.say("thôi nhà còn nhiều yến quá, hủy đơn giúp mình nha shop")
        reply = await shop.say("ok cảm ơn shop nhiều, để đợt sau mình đặt lại")
        assert "đã hủy" in reply and shop.order()["order_status"] == "CANCELLED", reply
    await _with_shop(tmp_path, steps)


def test_cart_combo_and_storage_questions_are_shop_questions():
    """Câu hỏi về giỏ, combo, hàng chưa mở không bị coi là ngoài lề (trước đây bot đáp "em khỏe re" hoặc từ chối)."""
    from app.ai_prompt_spec import classify_message_domain

    for text in ("giỏ này có tính combo bé khỏe không", "chưa mở thì để ngoài được bao lâu nhỉ", "hai khay có đủ mốc giảm 30k không"):
        assert classify_message_domain(text) == "in_domain", text


@pytest.mark.asyncio
@pytest.mark.parametrize("turns,cart,needles", [
    (["lấy 2 hộp Okinawa 100g loại 5 gói với 2 gói zip Okinawa 100g nha", "mua hai hộp hai gói vậy có được tặng gì ko"],
     {"DT-RH100": 2, "DT-RT100": 2}, ["tặng 1", "Gói zip 100g"]),
    (["cho anh 2 khay đường phèn DTNest", "hai khay có đủ mốc giảm 30k không"], {"DT-YDP70C": 2}, ["giảm 30.000đ", "478.000đ"]),
    (["cho chị 2 hũ lẻ KhaNest canxi và 1 khay 4 hũ sữa yến DTNest", "giỏ này có tính combo bé khỏe không"],
     {"KN-YKC70": 2, "DT-STK70C4": 1}, ["Combo Bé Khỏe", "20.000đ"]),
    (["lấy 2 hộp quà yến đường phèn DTNest", "có combo quà biếu không"], {"DT-YDP70HQ": 2}, ["chưa đủ điều kiện Combo Quà Biếu"]),
    (["lấy 2 hộp Okinawa 100g loại 5 gói với 2 gói zip Okinawa 100g nha", "chưa mở thì để ngoài được bao lâu nhỉ"],
     {"DT-RH100": 2, "DT-RT100": 2}, ["6 tháng", "12 tháng"]),
    (["cho mình 2 hộp yến đường phèn để biếu nha", "hũ chưa khui thì date được mấy tháng"], {"KN-YDP70HQ": 2}, ["12 đến 24 tháng"]),
    (["lấy 2 hộp rong nho 240g 12 gói", "mở kiện kiểm có đúng hộp 12 gói được chứ"], {"DT-RH240": 2}, ["đồng kiểm", "đủ số lượng"]),
    (["cho mình 2 hộp quà yến tứ vị DTNest", "gửi đi tỉnh có bọc hộp cho khỏi móp không em"], {"DT-YTV70HQ": 2}, ["chống sốc"]),
])
async def test_side_questions_with_a_cart_answer_the_question_and_keep_the_cart(tmp_path, turns, cart, needles):
    got, replies = await _chat(tmp_path, turns)
    assert got == cart, got
    assert all(x in replies[-1] for x in needles), replies[-1]


@pytest.mark.asyncio
async def test_shipping_fee_request_does_not_overwrite_the_address(tmp_path):
    async def steps(shop):
        await shop.say("lấy 1 hộp quà yến đường phèn DTNest với 1 chén chè ngũ vị, giao Test Nguyễn Tâm, 0900000424, 24 Nguyễn Văn Cừ, Cần Thơ nha")
        reply = await shop.say("giao xuống Cần Thơ shop báo ship trước giúp nha")
        assert "báo trước" in reply and shop.draft.get("shipping_address", "").startswith("24 Nguyễn Văn Cừ"), (reply, shop.draft.get("shipping_address"))
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
@pytest.mark.parametrize("turns,needles", [
    (["dtnes cho e 1 lốc yến trẻ em với 2 khay màng co đường phèn", "thêm 1 khay 4 hũ sữa yến trẻ em DTNest nữa nha", "khay sữa yến đó nhiêu tiền á"],
     ["Sữa yến dành cho trẻ em (4 hũ)", "230.000đ"]),
    (["cho mình 2 hộp quà yến đường phèn DTNest và 1 lốc trẻ em DTNest", "2 hộp quà đó bao nhiêu tiền"], ["Hộp quà yến chưng đường phèn", "580.000đ"]),
    (["cho mình 2 hộp quà yến đường phèn DTNest và 1 lốc trẻ em DTNest", "lốc đó giá sao"], ["Lốc yến chưng dành cho trẻ em", "276.000đ"]),
    (["hũ lẻ DTNest đường phèn với không đường giá sao shop", "lấy chị 3 hũ loại 45k nha", "không đường nha, cho ba chị",
      "thêm 1 hũ loại đường phèn vừa báo nữa", "ktra giùm chị loại nào 3 hũ ấy"], ["3 hũ trong đơn là DTNest - Yến chưng không đường 70ml"]),
])
async def test_asking_about_one_item_in_the_cart_names_that_item(tmp_path, turns, needles):
    _, replies = await _chat(tmp_path, turns)
    assert all(x in replies[-1] for x in needles), replies[-1]


@pytest.mark.asyncio
async def test_contact_info_after_a_voucher_and_a_shipping_question_is_confirmed(tmp_path):
    _, replies = await _chat(tmp_path, ["lấy chị 3 hộp quà DTNest đường phèn", "chị có mã DTFOOD10, cộng thêm với combo được không",
                                        "gửi đi tỉnh có bọc hộp cho khỏi móp không em", "chị gửi Test Nguyễn Nga, 0900000417, 38 Lê Duẩn, Đà Nẵng nha"])
    assert "Test Nguyễn Nga" in replies[-1] and "38 Lê Duẩn" in replies[-1] and "Lưu ý ưu đãi" not in replies[-1], replies[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("order,ask,needle", [
    ("đặt 2 hộp rong nho Okinawa 100g 5 gói, gửi Test Nguyễn Ngọc, 0900000453, 12 Trần Phú, Nha Trang", "đơn này phí ship sao shop?", "dưới 300.000đ"),
    ("lấy 2 hộp quà DTNest đường phèn, gửi Test Lan, 0900000111, 5 Lê Duẩn, Đà Nẵng", "phí ship đơn của mình bao nhiêu vậy", "giao về Đà Nẵng"),
    ("lấy 2 hộp quà DTNest đường phèn, gửi Test Lan, 0900000111, 5 Lê Thánh Tôn, Nha Trang", "đơn này ship bao nhiêu", "miễn phí giao nội thành Nha Trang"),
])
async def test_ship_fee_of_a_confirmed_order_uses_its_total_and_address(tmp_path, order, ask, needle):
    async def steps(shop):
        await shop.say(order)
        await shop.confirm()
        reply = await shop.say(ask)
        assert needle in reply and "bổ sung" not in reply, reply
    await _with_shop(tmp_path, steps)


async def _confirmed_gift_box(shop):
    await shop.say("Cho mình đặt 1 DTNest - Hộp quà yến chưng không đường (6 hũ)")
    await shop.say("Tên: Test Sửa Đơn, SĐT: 0900000111, Địa chỉ: 1 Hùng Vương, Nha Trang")
    await shop.confirm()


def _session_order_rows(shop) -> int:
    return len([r for r in shop.rows("Orders.csv") if r.get("session_id") == shop.session_id])


@pytest.mark.asyncio
@pytest.mark.parametrize("change,then,items", [
    ("cho mình đổi đơn thành 2 hộp nhé", "ok", {"DT-YKD70HQ": 2}),
    ("Cho mình đổi đơn vừa đặt thành 2 hộp nhé", "ok", {"DT-YKD70HQ": 2}),
    ("thêm 1 hộp nữa vào đơn nhé", "ok", {"DT-YKD70HQ": 2}),
    # Khách chỉ nói vị: giữ hãng DTNest và quy cách hộp quà của đơn, không đổi sang hũ lẻ KhaNest
    ("Tôi muốn đổi thành yến có đường", None, {"DT-YDP70HQ": 1}),
])
async def test_changing_a_confirmed_order_updates_that_order_not_a_new_one(tmp_path, change, then, items):
    async def steps(shop):
        await _confirmed_gift_box(shop)
        await shop.say(change)
        if then:
            await shop.say(then)
        assert shop.order_items() == items
        assert _session_order_rows(shop) == 1
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_address_change_with_giao_thanh_keeps_only_the_address(tmp_path):
    async def steps(shop):
        await _confirmed_gift_box(shop)
        await shop.say("Đổi địa chỉ giao thành 5 Hùng Vương, Nha Trang giúp mình")
        assert shop.order()["shipping_address"] == "5 Hùng Vương, Nha Trang"
        assert _session_order_rows(shop) == 1
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_same_item_right_after_confirm_asks_change_old_order_or_new_one(tmp_path):
    async def steps(shop):
        await _confirmed_gift_box(shop)
        reply = await shop.say("lấy 2 hộp nhé")
        assert "đổi đơn này thành 2 x" in reply and "đặt thêm một đơn mới" in reply, reply
        assert shop.draft is None
        # Đã hỏi khách một lần ("đổi đơn này hay đặt đơn mới"), khách chọn đổi thì áp luôn, không hỏi xác nhận lần hai
        body = (await shop.client.post("/api/v1/chat/messages", json={"message": "Đổi đơn luôn"})).json()
        assert "xác nhận" not in body["reply"].lower(), body["reply"]
        assert shop.order_items() == {"DT-YKD70HQ": 2}
        assert _session_order_rows(shop) == 1
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_choosing_a_new_order_after_the_question_makes_a_second_order(tmp_path):
    async def steps(shop):
        await _confirmed_gift_box(shop)
        await shop.say("lấy 2 hộp nhé")
        reply = await shop.say("Đặt thêm đơn mới")
        assert "dùng lại thông tin nhận hàng" in reply, reply
        await shop.confirm()
        assert _session_order_rows(shop) == 2
        assert shop.order_items() == {"DT-YKD70HQ": 2}
    await _with_shop(tmp_path, steps)


# Sửa các câu còn chấm Tạm/Lỗi sau lần chấm 5 (25/12/2026)
@pytest.mark.asyncio
@pytest.mark.parametrize("turns,must,must_not", [
    # Số giờ dùng sau khi mở theo đúng hướng dẫn của món: tứ vị 48 giờ, đông trùng 24–48 giờ
    (["lấy mình 2 hũ tứ vị DTNest với 1 hũ đông trùng cùng hãng", "tứ vị chưa mở bỏ ngoài được ko"], ["48 giờ"], ["trong 24 giờ"]),
    (["lấy mình 2 hũ tứ vị DTNest với 1 hũ đông trùng cùng hãng", "còn đông trùng mở rồi để ngăn mát được mấy tiếng"], ["24 đến 48 giờ"], []),
    # Trả tiền khi nhận: nói rõ được đồng kiểm cùng shipper
    (["cho mình 2 hộp yến đường phèn để biếu nha", "mình nhận hàng trả tiền được chứ"], ["đồng kiểm"], []),
    # Khách chốt giữ giỏ thì vẫn xin thông tin nhận hàng
    (["cho anh 2 khay màng co đường phèn DTNest", "hai khay có đủ mốc giảm 30k không", "vậy cứ để nguyên hai khay cho anh"], ["họ tên"], []),
    # Hỏi giá món đã có trong giỏ: trả lời giá, không hỏi lại số lượng, không nhắc lại giỏ
    (["cho mình 1 gói zip rong nho Okinawa 100g", "1 hũ đường phèn DTNest nữa", "goi do 70k dung k"], ["70.000đ/gói"], ["lấy mấy", "Đơn mình đang có"]),
    # Hỏi giá món vừa bỏ khỏi giỏ
    (["cho mình 1 hộp quà đường phèn DTNest", "bỏ hộp quà đi, lấy 2 hũ đường phèn DTNest", "cái hộp quà lúc nãy bao nhiêu tiền"], ["290.000đ/hộp"], ["gợi ý", "Đơn mình hiện có"]),
    # Hai quy cách trong giỏ cùng 6 hũ
    (["shop báo giá theo thứ tự cho mình nha, khay rồi tới lốc đường phèn DTNest", "lấy 1 cái thứ 2 nha", "cái đầu tiên lấy thêm 2 luôn", "lốc với khay đều 6 hũ hả"],
     ["lốc và khay đều 6 hũ"], ["món nào"]),
    # Gửi đủ thông tin nhận hàng: không chèn gợi ý mua thêm, không lặp số tiền sau giảm
    (["Lấy 2 lốc đường phèn KhaNest, gửi Test Nguyễn Nam, 0900000416, 12 Trần Phú, Nha Trang nha"], ["Xác nhận đặt hàng"], ["Gợi ý ưu đãi"]),
    (["cho mình 2 hộp quà yến tứ vị DTNest", "Test Nguyễn Nam, 0900000451, 18 Hùng Vương, Nha Trang"], ["Giảm 30.000đ"], ["tạm tính sau giảm"]),
    # Đi tỉnh: phí ship tính theo đơn vị vận chuyển
    (["lấy 1 hộp quà yến đường phèn DTNest", "giao xuống Cần Thơ shop báo ship trước giúp nha"], ["đơn vị vận chuyển"], []),
    # Không còn hứa gọi lại trong 15–30 phút
    (["shop ơi mình mới nhận hàng mở ra thấy hũ bị bể 1 hũ rồi"], ["14 ngày", "07 ngày"], ["30 phút"]),
    (["mình mới nhận lốc yến mà kiểm lại thấy thiếu 1 hũ shop ơi"], ["giao bù"], ["món bị thiếu"]),
    # Vòng 7 (25/12/2026)
    (["hũ lẻ DTNest đường phèn với không đường giá sao shop"], ["45.000đ"], ["mấy phần"]),
    (["shop báo giá theo thứ tự cho mình nha, khay rồi tới lốc đường phèn DTNest"], ["254.000đ", "264.000đ"], ["mấy phần"]),
    (["cho mình 1 gói zip rong nho Okinawa 100g", "khanet duog fen hu le bn 1 hu"], ["37.000đ/hũ"], ["lấy mấy", "mua cho"]),
    (["cho em 1 túi thạch rong nho nửa ký, 2 chén chè yến rong nho", "vậy baby joy xoài nhiu 1 hộp"], ["Vị Xoài", "300.000đ"], ["Vị Dâu", "Vị Vải"]),
    (["baby joy vị việt quất còn ko"], ["tạm hết hàng", "Vị Dâu"], ["còn hàng không ạ", "Mình có muốn chọn"]),
    (["cho mình 3 hộp quà yến đường phèn DTNest", "3 hộp được ưu đãi gì em"], ["5%", "từ 870.000đ"], []),
    (["cho anh 2 khay màng co đường phèn DTNest", "hai khay có đủ mốc giảm 30k không"], ["từ 508.000đ còn 478.000đ"], []),
    (["lấy 2 hũ yến đường phèn DTNest", "Đơn này có được tặng quà?"], ["chưa đủ điều kiện ưu đãi"], ["gợi ý các mẫu"]),
    (["lấy 2 hũ yến đường phèn DTNest", "Có xóa hết giỏ hàng được không?"], ["bỏ hết giỏ", "x2"], ["đã bỏ hết món"]),
    (["lấy 1 hũ yến đường phèn DTNest", "Mình đặt đường phèn, không phải tứ vị nhé"], [], ["tứ vị 70ml x1"]),
    (["lấy chị 3 hộp quà DTNest đường phèn", "chị gửi Test Nguyễn Nga, 0900000417, 38 Lê Duẩn, Đà Nẵng nha"], ["chị Test Nguyễn Nga"], ["2 đến 4 ngày", "bạn"]),
    (["cho mình 1 hũ yến đường phèn DTNest, 2 hũ không đường DTNest", "1 hũ không đường nữa", "ktra giùm chị loại nào 3 hũ ấy"], ["không đường", "Ngoài ra đơn còn", "đường phèn 70ml x1"], []),
])
async def test_remaining_luong4_replies(tmp_path, turns, must, must_not):
    _, replies = await _chat(tmp_path, turns)
    last = replies[-1]
    for text in must:
        assert text in last, (text, last)
    for text in must_not:
        assert text not in last, (text, last)


@pytest.mark.asyncio
async def test_order_status_says_not_shipped_and_cancel_thanks(tmp_path):
    async def steps(shop):
        await shop.say("cho mình 2 lốc yến đường phèn KhaNest, Test Nguyễn Phúc, 0900000455, 25 Lý Tự Trọng, Nha Trang")
        await shop.confirm()
        reply = await shop.say("đơn mình tới đâu rồi shop, chừng nào giao?")
        assert "chưa giao" in reply, reply
        await shop.say("thôi nhà còn nhiều yến quá, hủy đơn giúp mình nha shop")
        reply = await shop.say("ok cảm ơn shop nhiều, để đợt sau mình đặt lại")
        assert "hủy thành công" in reply and "cảm ơn" in reply, reply
    await _with_shop(tmp_path, steps)


@pytest.mark.asyncio
async def test_cancel_while_shipping_mentions_return_fee(tmp_path):
    async def steps(shop):
        await shop.say("cho mình 2 hộp quà yến đường phèn DTNest, gửi Test Nguyễn Quân, 0900000456, 30 Yersin, Nha Trang")
        await shop.confirm()
        await shop.set_status("SHIPPING")
        reply = await shop.say("vậy hủy đơn giúp mình luôn đi")
        assert "xuất kho" in reply and "phí hoàn hàng" in reply, reply
    await _with_shop(tmp_path, steps)
