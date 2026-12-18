"""Hồi quy cho các lỗi tìm thấy khi duyệt câu hỏi khách thật (đợt 2): thông tin nhận hàng, sức khỏe, đơn cũ, ảnh."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app
from app.mvp_engine import _extract_phone_candidate, _extract_unlabeled_contact, detect_adverse_reaction_report
from app.catalog_lookup import infer_product_line_for_code

TINY_PNG = "data:image/png;base64," + base64.b64encode(
    base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
).decode("ascii")


@pytest_asyncio.fixture()
async def local_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="real-customer-fixes-batch2-secret-32chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=100,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def _contact(resp: dict) -> tuple:
    d = resp.get("draft_order") or {}
    return (d.get("customer_name"), d.get("customer_phone"), d.get("shipping_address"))


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Nguyễn Văn An", ("Nguyễn Văn An", None)),
        ("Nguyễn Văn An, 0912345678, 12 Lê Lợi, Lộc Thọ, Nha Trang", ("Nguyễn Văn An", "12 Lê Lợi, Lộc Thọ, Nha Trang")),
        ("Trần Thị Bích\n0987654321\n45 Lê Lợi Quận 1", ("Trần Thị Bích", "45 Lê Lợi Quận 1")),
        ("DTNest Yến Chưng", (None, None)),
        ("Cảm Ơn Shop", (None, None)),
        ("yến cho bé", (None, None)),
        ("Nguyễn Văn An có ship không?", (None, None)),
    ],
)
def test_unlabeled_contact_parsing(message, expected):
    assert _extract_unlabeled_contact(message) == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Trần Bình, 12345, 5 Hùng Vương Nha Trang", ("Trần Bình", "5 Hùng Vương Nha Trang")),
        ("nguyễn văn tèo 0911222333 ở 10 phan chu trinh đà nẵng", ("nguyễn văn tèo", "10 phan chu trinh đà nẵng")),
        ("giao 12 Lê Lợi Nha Trang, anh Tuấn 0905111222", ("Tuấn", "12 Lê Lợi Nha Trang")),
        ("Nguyễn Văn A, 0912345678, 12 Lê Lợi Hà Nội", ("Nguyễn Văn A", "12 Lê Lợi Hà Nội")),
        ("Test Luong4 Quet, 0900000004, So 1 duong Test, phuong Test, quan Test, TP HCM (don test khong giao)", ("Test Luong4 Quet", "So 1 duong Test, phuong Test, quan Test, TP HCM (don test khong giao)")),
        ("mình tên Test Luong4 Quet, sdt 0900000004", ("Test Luong4 Quet", None)),
    ],
)
def test_customer_contact_variants(message, expected):
    assert _extract_unlabeled_contact(message) == expected


def test_standalone_invalid_phone_candidate_is_reported():
    assert _extract_phone_candidate("12345") == (None, "12345")
    assert _extract_unlabeled_contact("Giao đến số 12345 Hùng Vương Nha Trang") == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase", ["chốt đơn", "chốt", "chốt luôn", "xác nhận", "ok chốt", "đặt luôn", "lên đơn"])
async def test_ready_draft_chat_confirm_phrases_remind_customer_to_press_button(local_app, phrase):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        ready = (await c.post("/api/v1/chat/messages", json={"message": "Nguyễn Văn An, 0912345678, 12 Lê Lợi, Nha Trang"})).json()
        assert ready["business_state"] == "DRAFT_READY"
        response = (await c.post("/api/v1/chat/messages", json={"message": phrase})).json()
    assert response["business_state"] == "DRAFT_READY"
    assert "bấm nút 'Xác nhận đặt hàng'" in response["reply"]


@pytest.mark.asyncio
async def test_contact_before_product_is_held_and_applied_to_new_draft(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        contact = (await c.post("/api/v1/chat/messages", json={"message": "Nguyễn Văn A, 0912345678, 12 Lê Lợi Hà Nội"})).json()
        assert contact["draft_order"] is None
        assert "đã ghi nhận thông tin nhận hàng" in contact["reply"]
        assert "Anh/chị muốn đặt sản phẩm nào, số lượng bao nhiêu ạ?" in contact["reply"]
        order = (await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})).json()
    assert _contact(order) == ("Nguyễn Văn A", "0912345678", "12 Lê Lợi Hà Nội")
    assert order["business_state"] == "DRAFT_READY"


@pytest.mark.asyncio
async def test_contact_only_turn_acknowledges_fields_without_repeating_items(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        response = (await c.post("/api/v1/chat/messages", json={"message": "Nguyễn Văn An"})).json()
    assert "đã ghi nhận tên Nguyễn Văn An" in response["reply"]
    assert "Yến chưng" not in response["reply"]
    assert "số điện thoại" in response["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["đơn còn gì", "xem đơn", "đơn của mình gồm những gì vậy", "tổng bao nhiêu", "có tặng gì không"])
async def test_draft_questions_return_current_cart_summary(local_app, message):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert response["draft_order"]["items"]
    assert "đơn nháp hiện có" in response["reply"]
    assert "Tạm tính" in response["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("message", "qty"), [("lấy 3", 3), ("lấy 2 cái", 2), ("đổi thành 5 hũ", 5)])
async def test_short_quantity_turn_updates_single_item_draft(local_app, message, qty):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert len(response["draft_order"]["items"]) == 1
    assert response["draft_order"]["items"][0]["qty"] == qty


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["đổi thành 5 hũ", "đổi 2 hũ", "à cho mình đổi thành 2 hũ"])
async def test_order_quantity_revision_phrasings_update_existing_item(local_app, message):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert len(response["draft_order"]["items"]) == 1
    assert response["draft_order"]["items"][0]["qty"] == (5 if "5" in message else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "code", "qty"),
    [("2 hũ khanest đường phèn", "KN-YDP70", 2), ("1 hũ dtnest đường phèn", "DT-YDP70", 1),
     ("3 hộp quà tứ vị", "DT-YTV70HQ", 3), ("1 hũ không đường", "DT-YKD70", 1),
     ("2 chục hũ khanest đường phèn", "KN-YDP70", 20)],
)
async def test_product_pack_and_quantity_without_order_verb_creates_order(local_app, message, code, qty):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert [(i["product_code"], i["qty"]) for i in response["draft_order"]["items"]] == [(code, qty)]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["đổi tứ vị", "đổi qua tứ vị nha", "đổi sang tứ vị"])
async def test_switch_product_line_keeps_existing_pack_quantity(local_app, message):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert [(i["product_code"], i["qty"]) for i in response["draft_order"]["items"]] == [("DT-YTV70", 2)]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["1 hũ rẻ nhất", "hũ nào rẻ nhất lấy 1"])
async def test_cheapest_jar_order_is_selected_from_stocked_catalog(local_app, message):
    catalog = local_app.state.sheets_store.load_catalog()
    expected = min((p for p in catalog.products if p.get("in_stock") and p["unit"].lower().startswith("hũ")), key=lambda p: int(p["price_vnd"]))
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert [(i["product_code"], i["qty"]) for i in response["draft_order"]["items"]] == [(expected["product_code"], 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "2 hộp quà yến đường phèn DTNest bao nhiêu tiền",
        "6 hũ yến không đường DTNest có được freeship không",
        "5 hũ khanest đường phèn giá sao",
        "3 lốc yến tứ vị hết nhiêu vậy",
    ],
)
async def test_price_and_shipping_questions_with_quantity_do_not_create_order(local_app, message):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    assert response["draft_order"] is None
    assert "đã ghi nhận" not in response["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "line_hint", "qty", "order"),
    [
        ("hũ nào rẻ nhất", None, None, False),
        ("hũ nào rẻ nhất lấy 5", None, 5, True),
        ("hũ rẻ nhất 3 hũ", None, 3, True),
        ("hũ rẻ nhất cho bé", "yen_tre_em", None, False),
        ("hũ rẻ nhất dòng đông trùng", "yen_dong_trung", None, False),
        ("hũ rẻ nhất không đường", "yen_khong_duong", None, False),
        ("hũ rẻ nhất tứ vị", "yen_duong_phen_tu_vi", None, False),
    ],
)
async def test_cheapest_jar_query_and_requested_line_or_quantity(local_app, message, line_hint, qty, order):
    catalog = local_app.state.sheets_store.load_catalog()
    candidates = [p for p in catalog.products if p.get("in_stock") and p["unit"].lower().startswith("hũ")]
    if line_hint:
        candidates = [p for p in candidates if infer_product_line_for_code(p["product_code"]) == line_hint]
    expected = min(candidates, key=lambda p: int(p["price_vnd"]))
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    if order:
        assert [(i["product_code"], i["qty"]) for i in response["draft_order"]["items"]] == [(expected["product_code"], qty)]
    else:
        assert response["draft_order"] is None
        assert expected["product_name"] in response["reply"]
        assert str(expected["price_vnd"]) in response["reply"].replace(",", "").replace(".", "")


@pytest.mark.asyncio
async def test_child_yen_canxi_selection_is_kept_for_later_pack_choice(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "yến cho bé 5t"})
        await c.post("/api/v1/chat/messages", json={"message": "loại canxi"})
        response = (await c.post("/api/v1/chat/messages", json={"message": "1 lốc"})).json()
    assert len(response["draft_order"]["items"]) == 1
    assert "canxi" in response["draft_order"]["items"][0]["product_name"].lower()
    assert response["draft_order"]["items"][0]["qty"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first_message", ["yến bé bn", "yến bé"])
async def test_child_yen_pack_choice_asks_for_type_when_need_is_unknown(local_app, first_message):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": first_message})
        response = (await c.post("/api/v1/chat/messages", json={"message": "1 lốc"})).json()
    assert response["draft_order"] is None
    assert any(word in response["reply"].lower() for word in ("canxi", "taurine", "dòng nào", "loại nào"))


@pytest.mark.asyncio
async def test_voucher_mentioned_on_draft_is_applied_without_echoing_code(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "đặt 1 hộp chè yến 4 chén"})
        response = (await c.post("/api/v1/chat/messages", json={"message": "mình có mả DTFOOD10"})).json()
    assert response["draft_order"]["voucher_code"]
    assert response["draft_order"]["voucher_code"] not in response["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "expected_name", "expected_phone", "expected_address", "invalid_phone"),
    [
        ("Trần Bình, 12345, 5 Hùng Vương Nha Trang", "Trần Bình", None, "5 Hùng Vương Nha Trang", "12345"),
        ("nguyễn văn tèo 0911222333 ở 10 phan chu trinh đà nẵng", "nguyễn văn tèo", "0911222333", "10 phan chu trinh đà nẵng", None),
        ("giao 12 Lê Lợi Nha Trang, anh Tuấn 0905111222", "Tuấn", "0905111222", "12 Lê Lợi Nha Trang", None),
    ],
)
async def test_contact_variants_update_active_draft(local_app, message, expected_name, expected_phone, expected_address, invalid_phone):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        response = (await c.post("/api/v1/chat/messages", json={"message": message})).json()
    draft = response["draft_order"]
    assert draft["customer_name"] == expected_name
    assert draft["customer_phone"] == expected_phone
    assert draft["shipping_address"] == expected_address
    if invalid_phone:
        assert invalid_phone in response["reply"] and "chưa hợp lệ" in response["reply"]


@pytest.mark.asyncio
async def test_invalid_phone_is_reported_and_test_name_with_digit_is_kept(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hũ DT-YKD70"})
        invalid = (await c.post("/api/v1/chat/messages", json={"message": "12345"})).json()
        assert "12345" in invalid["reply"] and "chưa hợp lệ" in invalid["reply"]

    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "đặt 1 hũ yến đường phèn DTNest"})
        full_contact = "Test Luong4 Quet, 0900000004, So 1 duong Test, phuong Test, quan Test, TP HCM (don test khong giao)"
        ready = (await c.post("/api/v1/chat/messages", json={"message": full_contact})).json()
    assert _contact(ready) == ("Test Luong4 Quet", "0900000004", "So 1 duong Test, phuong Test, quan Test, TP HCM (don test khong giao)")
    assert ready["business_state"] == "DRAFT_READY"


@pytest.mark.asyncio
async def test_empty_draft_is_not_told_to_confirm(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        response = (await c.post("/api/v1/chat/messages", json={"message": "chốt đơn"})).json()
    assert response["draft_order"] is None
    assert "Xác nhận đặt hàng" not in response["reply"]


@pytest.mark.asyncio
async def test_draft_accepts_bare_name_and_combined_contact(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        r = (await c.post("/api/v1/chat/messages", json={"message": "Nguyễn Văn An"})).json()
        assert _contact(r)[0] == "Nguyễn Văn An"
        assert r["business_state"] == "DRAFT_COLLECTING"

    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        r = (
            await c.post(
                "/api/v1/chat/messages", json={"message": "Nguyễn Văn An, 0912345678, 12 Lê Lợi, Lộc Thọ, Nha Trang"}
            )
        ).json()
        assert _contact(r) == ("Nguyễn Văn An", "0912345678", "12 Lê Lợi, Lộc Thọ, Nha Trang")
        assert r["business_state"] == "DRAFT_READY"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Úông xong bị đau bụng dữ dội", "after_use"),
        ("cho bé uống xong bị nổi mẩn đỏ", "after_use"),
        ("sau khi ăn rong nho bị buồn nôn", "after_use"),
        ("Đau bụng quá", "symptom_only"),
        ("bé bị dị ứng hải sản có uống yến được không?", None),
        ("yến chưng giá bao nhiêu", None),
    ],
)
def test_detect_adverse_reaction_report(message, expected):
    assert detect_adverse_reaction_report(message) == expected


@pytest.mark.asyncio
async def test_adverse_reaction_creates_ticket_and_never_sells(local_app):
    sheets = local_app.state.sheets_store
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r = (await c.post("/api/v1/chat/messages", json={"message": "Úông xong bị đau bụng dữ dội"})).json()
    assert r["business_state"] == "HANDOFF_SAVED"
    assert r["handoff"]["saved_to_queue"] is True
    assert "ngưng dùng" in r["reply"] and "giá" not in r["reply"]
    tickets = [t for t in sheets.list_support_requests() if t["trigger_type"] == "HEALTH_ADVERSE_REACTION"]
    assert len(tickets) == 1

    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r1 = (await c.post("/api/v1/chat/messages", json={"message": "Đau bụng quá"})).json()
        assert r1["business_state"] == "CONSULT_SUGGEST_HANDOFF"
        assert "đ/" not in r1["reply"]  # không chào bán sản phẩm
        r2 = (await c.post("/api/v1/chat/messages", json={"message": "đồng ý"})).json()
        assert r2["business_state"] == "HANDOFF_SAVED"


@pytest.mark.asyncio
async def test_customer_asks_about_previous_order(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r0 = (await c.post("/api/v1/chat/messages", json={"message": "bạn có nhớ trước tôi chốt đơn hàng nào không"})).json()
        assert r0["business_state"] == "CONSULT_CLARIFY"
        assert "chưa thấy đơn" in r0["reply"]
        assert not r0["handoff"]["requested"]

        await c.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YKD70"})
        ready = (
            await c.post(
                "/api/v1/chat/messages", json={"message": "Nguyễn Văn An, 0912345678, 12 Lê Lợi, Lộc Thọ, Nha Trang"}
            )
        ).json()
        d = ready["draft_order"]
        conf = (await c.post("/api/v1/orders/confirm", json={"draft_id": d["draft_id"], "version": d["version"]})).json()
        oid = conf["reference_id"]
        r = (await c.post("/api/v1/chat/messages", json={"message": "bạn có nhớ trước tôi chốt đơn hàng nào không"})).json()
    assert oid and oid in r["reply"]
    assert "DT-YKD70" in r["reply"]


@pytest.mark.asyncio
async def test_repeated_unclear_photo_goes_to_staff_instead_of_same_question(local_app):
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r1 = (await c.post("/api/v1/chat/messages", json={"message": "", "image_data_url": TINY_PNG})).json()
        r2 = (await c.post("/api/v1/chat/messages", json={"message": "", "image_data_url": TINY_PNG})).json()
    assert r1["business_state"] == "CONSULT_CLARIFY"
    assert r2["business_state"] == "HANDOFF_SAVED"
    assert r2["reply"] != r1["reply"]
