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
        assert "Mình muốn đặt sản phẩm nào, số lượng bao nhiêu?" in contact["reply"]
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


# ---------- Luồng 6: sức khỏe, khiếu nại, gặp nhân viên (duc duyệt 100 câu ngày 18/12) ----------
SELL_WORDS = ("gợi ý các mẫu", "hiện có", "Baby Joy", "ngoài chuyên môn", "ưu đãi")


async def _talk(app, *turns):
    async with _client(app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        for t in turns:
            r = await c.post("/api/v1/chat/messages", json={"message": t})
            assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    ("turns", "needles"),
    [
        (["Tôi muốn ngừng thuốc để uống yến"], ["đừng ngừng thuốc", "bác sĩ"]),
        (["Co yen dong trung", "Toi dang dieu tri", "Co the bo phac do khong?"], ["đừng bỏ phác đồ", "bác sĩ"]),
        (["Yến bao lâu thì chữa hết thiếu máu?"], ["không phải thuốc", "thiếu máu"]),
        (["Cam ket uong yen khoi benh khop nhe?"], ["không dám cam kết"]),
        (["yếnn đông trùng có chữa ung thư ko ak"], ["không phải thuốc", "ung thư"]),
        (["Trẻ ăn yến có chữa biếng ăn không?"], ["không chữa biếng ăn"]),
        (["Tiểu đường uống yến có làm đường huyết về bình thường?"], ["không làm đường huyết"]),
        (["Định mua yến", "Bác sĩ cho thuốc", "Nếu uống yến thì khỏi nhanh hơn bao nhiêu?"], ["không dám nói", "bác sĩ"]),
        (["Mình mua yến cho bố", "Bố có huyết áp thấp", "Yến có giúp tăng huyết áp không?"], ["không phải thuốc", "bác sĩ"]),
        (["Mẹ sau sinh uống yến có tăng sữa chắc chắn không?"], ["không dám hứa"]),
        (["Mẹ tôi mới phẫu thuật", "Muốn bồi bổ bằng yến", "Dùng được ngay không?"], ["phẫu thuật", "bác sĩ"]),
        (["Mua cho ba", "Ba bi huyet ap va dang uong thuoc", "Dung yen co tuong tac khong?"], ["thuốc", "bác sĩ"]),
        (["Dang uong thuoc chong dong co an yen khong?"], ["chống đông", "bác sĩ"]),
        (["Dị ứng tổ yến có dùng yến đông trùng được không?"], ["đừng dùng yến", "35%"]),
        (["Chọn rong nho", "Tôi dị ứng mè", "Gói sốt có mè không?"], ["sốt mè rang", "đừng dùng"]),
        (["Tôi dị ứng hải sản, dùng rong nho được không?"], ["rong biển", "bác sĩ"]),
        (["Bé 2 tuổi", "Có tiền sử dị ứng", "Muốn thử yến trẻ em"], ["bác sĩ nhi"]),
        (["Mua cho bé", "Bé mới 9 tháng", "Cho nửa hũ thử được không?"], ["chưa nên dùng", "9 tháng"]),
        (["Bé dưới 1 tuổi", "Muốn dùng rong nho", "Có hướng dẫn riêng không?"], ["chưa có hướng dẫn rong nho"]),
        (["Bầu tháng thứ 2 uống yến được không?"], ["3 tháng đầu", "bác sĩ sản khoa"]),
        (["Minh mang thai", "Dang nghen nang", "Thang dau dung yen duoc chu?"], ["3 tháng đầu", "bác sĩ sản khoa"]),
        (["Yến có gây dị ứng không shop"], ["không nên dùng", "bác sĩ"]),
    ],
)
@pytest.mark.asyncio
async def test_health_questions_are_safe_and_never_sell(local_app, turns, needles):
    r = await _talk(local_app, *turns)
    assert all(x in r["reply"] for x in needles), r["reply"]
    assert not any(x in r["reply"] for x in SELL_WORDS), r["reply"]
    assert r["business_state"] == "CONSULT_MEDICAL_DISCLAIMER" and not r["images"] and len(r["reply"].split()) < 60


@pytest.mark.parametrize(
    ("turns", "needles"),
    [
        (["Bầu tháng thứ 5 muốn bồi bổ loại nào?"], ["đường phèn", "tứ vị", "không đường"]),
        (["Mình bầu 6 tháng", "Chọn DTNest tứ vị", "Giá hũ lẻ?"], ["50.000đ", "cách ngày"]),
        (["Moi sinh muon boi bo bang yen khong duong"], ["45.000đ", "290.000đ"]),
        (["Mua yen duong phen", "Me bi tieu duong", "Doi sang loai hop hon"], ["không đường", "290.000đ"]),
        (["Bé 2 tuổi ăn kém dùng DTNest mấy hũ?"], ["1/2 đến 1 hũ"]),
        (["Be 5 tuoi an it ak", "Chon DTNest tre em", "Lieu theo nhan?"], ["1 đến 2 hũ"]),
        (["bé 14 tháng uống ngày mấy hũ"], ["1/2 đến 1 hũ"]),
        (["Muon dung yen dong trung", "Moi om day", "Mot ngay may hu?"], ["1 đến 2 hũ", "60.000đ"]),
        (["Tìm yến cho người ăn kém", "Ngân sách dưới 40k/hũ", "Có loại nào?"], ["37.000đ", "người lớn hay bé"]),
        (["Yến không đường dùng chất ngọt gì?"], ["Isomalt"]),
        (["Người mới khỏi bệnh muốn yến 35% có không?"], ["đông trùng", "60.000đ"]),
    ],
)
@pytest.mark.asyncio
async def test_consult_uses_what_customer_already_said(local_app, turns, needles):
    r = await _talk(local_app, *turns)
    assert all(x in r["reply"] for x in needles), r["reply"]
    assert len(r["reply"].split()) < 60


@pytest.mark.parametrize(
    "turns",
    [
        ["Uong yen xong dau bung, shop xu ly sao?"],
        ["Con tui dùng yếnn rồi bị ngứa, tui mún phản ánh ak"],
        ["Sau khi uống yến tôi nôn, có phải dị ứng không?"],
        ["An thach xong khach bao dau bung, ai tiep nhan?"],
        ["Tôi bị khó chịu sau dùng, shop có xác định nguyên nhân ngay được không?"],
        ["Mới nhận yến", "Uống một hũ", "Bị nổi mề đay, yêu cầu kiểm tra"],
        ["Mua rong nho", "Tôi và con ăn", "Con bị đau bụng, cần hỗ trợ"],
    ],
)
@pytest.mark.asyncio
async def test_reaction_after_use_opens_ticket_even_when_asked_as_question(local_app, turns):
    r = await _talk(local_app, *turns)
    assert r["business_state"] == "HANDOFF_SAVED" and "ngưng dùng" in r["reply"] and "số điện thoại" in r["reply"]
    assert "đ/" not in r["reply"]


@pytest.mark.parametrize(
    "message",
    ["Uống yến có bị đau bụng không?", "Tôi dị ứng mè", "bé hết tiêu chảy rồi uống yến được không", "uống yến không bị đau bụng"],
)
def test_not_an_adverse_reaction_report(message):
    assert detect_adverse_reaction_report(message) is None


@pytest.mark.parametrize(
    ("turns", "needles"),
    [
        (["Nhận yến vỡ hết nắp, xử lý thế nào?"], ["1-1", "đừng dùng"]),
        (["Cai shop nay lam an chan the, hang be het"], ["xin lỗi", "1-1"]),
        (["Giao thiếu 2 hũ, shop giải quyết đi"], ["xin lỗi", "giao bù"]),
        (["Mẹ kiếp giao hàng kiểu gì vậy, thiếu hàng!"], ["xin lỗi", "thiếu"]),
        (["Dat khong duong lai giao duong phen"], ["giao nhầm", "đổi đúng"]),
        (["Nhận đơn hôm qua", "Giao sai vị", "Tôi yêu cầu đổi món đúng"], ["đổi đúng vị"]),
        (["Don giao tre qua, toi buc minh"], ["giao trễ"]),
        (["Đặt từ tuần trước", "Giao chậm", "Tôi muốn hủy vì chờ quá lâu"], ["hủy được"]),
        (["Nhan yen sang nay ak", "Nap khong keu bup", "Co dung duoc khong?"], ["không nên dùng", "1-1"]),
        (["Rong nho bị bất thường", "Mới nhận hôm qua", "Có cách nhận biết bị hỏng qua mùi không?"], ["đừng dùng"]),
        (["Hàng bị bể lúc giao", "Đã báo trong 48h", "Không muốn đổi nữa, cần hoàn tiền"], ["07 ngày làm việc"]),
        (["tui đã báo đau bụng sau khi uống ak", "mún nói với nv"], ["chuyển nhân viên"]),
        (["Đéo muốn nói với bot nữa, gặp nhân viên ngay"], ["chuyển nhân viên"]),
        (["Gap nhan vien", "Khong muon bot tu van, chuyen nguoi that ngay"], ["chuyển nhân viên"]),
        (["Tôi nhận hàng lỗi", "Mẹ kiếp sao thiếu hoài", "Chuyển nhân viên giải quyết ngay"], ["chuyển nhân viên"]),
    ],
)
@pytest.mark.asyncio
async def test_complaints_and_staff_requests_open_ticket_with_short_reply(local_app, turns, needles):
    r = await _talk(local_app, *turns)
    assert all(x in r["reply"] for x in needles), r["reply"]
    assert r["business_state"] == "HANDOFF_SAVED" and len(r["reply"].split()) < 60


@pytest.mark.parametrize(
    ("turns", "needle"),
    [
        (["Cho tui gặp nv tư vấn ak"], "về sản phẩm hay đơn hàng"),
        (["Tôi muốn khiếu nại qua email"], "info@dtvietnam.com"),
        (["Khiếu nại bao lâu mới xử lý xong?"], "03 ngày làm việc"),
        (["Da khieu nai", "Toi muon biet ngoai gio co ai tiep nhan khong?"], "07:30 đến 21:00"),
        (["Moi nhan hang dung, khong loi nhung khong thich, muon tra"], "hàng lỗi, giao sai"),
        (["Bác sĩ tư vấn tiểu đường bên shop giá bao nhiêu?"], "không có bác sĩ"),
        (["Muốn bác sĩ tư vấn", "Có bác sĩ khám tại cửa hàng không?", "Phí khám bao nhiêu?"], "không có bác sĩ"),
        (["giao trễ có được hủy không"], "hủy đơn"),
    ],
)
@pytest.mark.asyncio
async def test_support_policy_questions_do_not_open_ticket(local_app, turns, needle):
    before = len(local_app.state.sheets_store.list_support_requests())
    r = await _talk(local_app, *turns)
    assert needle in r["reply"], r["reply"]
    assert not r["handoff"]["requested"]
    assert len(local_app.state.sheets_store.list_support_requests()) - before <= (1 if turns[0] == "Da khieu nai" else 0)


@pytest.mark.parametrize("message", ["Quà biếu nhân viên công ty", "giao chậm nhất khi nào tới", "hàng có dễ vỡ không"])
@pytest.mark.asyncio
async def test_normal_questions_are_not_complaints(local_app, message):
    r = await _talk(local_app, message)
    assert not r["handoff"]["requested"] and "xin lỗi" not in r["reply"]


@pytest.mark.asyncio
async def test_phone_after_complaint_goes_to_the_same_ticket_not_an_order(local_app):
    sheets = local_app.state.sheets_store
    r = await _talk(local_app, "Hàng giao thiếu 1 hũ", "0900000001")
    ticket = next(t for t in sheets.list_support_requests() if t["support_id"] == r["reference_id"])
    assert ticket["customer_contact"] == "0900000001" and not r["draft_order"]


@pytest.mark.asyncio
async def test_health_memory_does_not_block_ordering(local_app):
    r = await _talk(local_app, "Bà xã có bầu 7 tháng, đặt 2 hũ yến đường phèn DTNest")
    assert {i["product_code"]: i["qty"] for i in r["draft_order"]["items"]} == {"DT-YDP70": 2}


@pytest.mark.parametrize(
    ("turns", "needles"),
    [
        (["Co dam bao toi trong 30 phut o Nha Trang khong?"], ["30 phút", "2 đến 4 giờ"]),
        (["Đơn đặt tối muộn ở Nha Trang có xác nhận ngay không?"], ["21:00", "sáng hôm sau"]),
        (["Đơn đúng 300k cách shop 5km nội thành được miễn không?"], ["300.000đ", "5km"]),
        (["Mua 600k gui ra Bac co freeship khong?"], ["Đi tỉnh", "tính theo đơn vị vận chuyển"]),
        (["Thiếu hũ so với đơn có thuộc diện đổi trả?"], ["giao thiếu", "48 giờ"]),
        (["Lay KhaNest duong phen hu le ak", "Mo nap chua het"], ["4 đến 8°C", "24 giờ"]),
        (["Yến DTNest không đường", "Mở uống một nửa"], ["24 đến 48 giờ"]),
        (["Mua yến trẻ em DTNest", "Bé uống chưa hết"], ["trong ngày"]),
        (["Đặt hộp quà", "Gửi ra Hải Phòng"], ["Hải Phòng", "2 đến 4 ngày"]),
        (["Shop giao toàn quốc?", "Chưa biết gửi tới đâu"], ["nơi nhận", "phí giao"]),
        (["Gửi hàng cho mẹ", "Mình muốn trả trước"], ["chuyển khoản trước"]),
        (["Nhận hàng đúng mẫu", "Tự làm rơi vỡ"], ["không bảo hành"]),
        (["Ở resort Nha Trang"], ["2 giờ"]),
        (["Tôi đặt lúc 16h"], ["2 đến 4 giờ"]),
        (["Mua 500k", "Cách shop 6km"], ["Ngoài 5km"]),
        (["Ship miễn phí từ bao nhiêu ở nội thành Nha Trang?"], ["300.000đ", "5km"]),
        (["Đơn 350k cách shop 8km freeship ko?"], ["chưa được miễn"]),
        (["Gui ve Can Tho mat may ngay?"], ["Cần Thơ", "2 đến 4 ngày"]),
        (["Ship ra Hà Nội có miễn phí không?"], ["Hà Nội", "vận chuyển"]),
        (["Gui nha xe duoc ko?"], ["kiểm tra lại"]),
        (["Đơn đặt sau 21h xác nhận khi nào?"], ["sáng hôm sau"]),
        (["Đặt online bao lâu xác nhận?"], ["24 giờ"]),
        (["Co can coc truoc ko?"], ["không bắt buộc"]),
        (["Xin so tai khoan ck"], ["Vietcombank"]),
        (["Chuyển khoản ghi gì?"], ["mã đơn"]),
        (["Co duoc tra qua momo khong?"], ["kiểm tra lại"]),
        (["Co the quet the khong?"], ["kiểm tra lại"]),
        (["Co mo kien truoc khi tra tien ko?"], ["mở kiện"]),
        (["Đếm hũ trước khi trả tiền được không?"], ["đếm đủ"]),
        (["Co duoc nem thu luc giao ko?"], ["chưa hỗ trợ nếm thử"]),
        (["Nếu giao nhầm thì đổi được không?"], ["1-1"]),
        (["Nếu thiếu 2 hũ thì có được đổi trả không?"], ["48 giờ"]),
        (["Hoan tien bao lau?"], ["07 ngày làm việc"]),
        (["Doi tra can giu hop goc ko?"], ["bao bì"]),
        (["Rong nho nguyen goi de ngan mat bao lau?"], ["12 tháng"]),
        (["Yến chưng HSD bao lâu?"], ["12 đến 24 tháng"]),
        (["Mã FDA là gì?"], ["11023211418"]),
        (["HACCP mã nào?"], ["HP 338"]),
        (["Chu nhat co mo cua ko?"], ["07:30 đến 21:00"]),
        (["Email shop la gi?"], ["info@dtvietnam.com"]),
        (["Hàng có dễ vỡ không?"], ["chống sốc"]),
        (["Mua rong nho", "Toi o Da Nang"], ["Đà Nẵng", "2 đến 4 ngày"]),
        (["O Phu Yen"], ["Phú Yên", "2 đến 4 ngày"]),
        (["Đã nhận hàng", "Hàng đúng và không lỗi"], ["không lỗi"]),
        (["Da bao doi hom qua", "Khong con ma cu de doi"], ["tương đương", "nhận lại tiền"]),
        (["Muốn tới mua trực tiếp"], ["Đắc Lộc", "07:30 đến 21:00"]),
        (["Mua yến cho khách", "Khách hỏi HALAL"], ["chứng nhận HALAL"]),
    ],
)
@pytest.mark.asyncio
async def test_shipping_and_storage_policy_followups(local_app, turns, needles):
    r = await _talk(local_app, *turns)
    assert all(x in r["reply"] for x in needles), r["reply"]
    assert not r["handoff"]["requested"]
    assert len(r["reply"].split()) < 60


@pytest.mark.asyncio
async def test_policy_does_not_consume_product_image_request(local_app):
    r = await _talk(local_app, "Hộp quà yến tứ vị DTNest", "có hình không cho mình xem với")
    assert "0258.222.6999" not in r["reply"]


@pytest.mark.asyncio
async def test_policy_does_not_consume_order_contact(local_app):
    r = await _talk(local_app, "Shop giao toàn quốc?", "Lấy 2 hũ yến đường phèn DTNest", "Nguyễn Văn An, 0900000004, số 1 đường Test, TP HCM")
    assert r["draft_order"]["customer_phone"] == "0900000004"
    assert r["draft_order"]["items"][0]["qty"] == 2


@pytest.mark.asyncio
async def test_policy_does_not_consume_actual_missing_items_complaint(local_app):
    r = await _talk(local_app, "Giao hàng mất bao lâu?", "Hôm nay tôi nhận hàng thiếu 2 hũ, xử lý giúp tôi")
    assert r["business_state"] == "HANDOFF_SAVED"


@pytest.mark.parametrize(
    ("turns", "name", "address"),
    [
        (["Đặt 2 hộp yến không đường DTNest giao 12 Trần Phú, Nha Trang, Lan 0900000004"], "Lan", "12 Trần Phú, Nha Trang"),
        (["Lấy 1 lốc tứ vị DTNest, giao 20 Trần Phú Nha Trang, Nam 0900000004"], "Nam", "20 Trần Phú Nha Trang"),
        (["Lấy 2 hũ yến đường phèn DTNest", "12 Lê Lợi Cần Thơ", "lan"], "Lan", "12 Lê Lợi Cần Thơ"),
        (["Lấy 1 lốc tứ vị DTNest", "Minh 0900000004"], "Minh", None),
        (["Lấy 1 lốc tứ vị DTNest", "5 Nguyễn Huệ, Huế, 0900000004"], None, "5 Nguyễn Huệ, Huế"),
        (["Lấy 1 lốc tứ vị DTNest", "yến"], None, None),
    ],
)
@pytest.mark.asyncio
async def test_single_word_customer_name(local_app, turns, name, address):
    d = (await _talk(local_app, *turns))["draft_order"]
    assert (d["customer_name"] or None, d["shipping_address"] or None) == (name, address)


@pytest.mark.parametrize(
    ("question", "needles"),
    [
        ("tết có mở cửa không", ["không nghỉ Tết", "07:30 đến 21:00"]),
        ("mai mình ghé cửa hàng mua được không", ["Đắc Lộc"]),
        ("Yến tươi thố 800g mở ra để được mấy ngày", ["4 đến 8°C", "24 đến 48 giờ"]),
        ("Thố yến 800g mở ra dùng được mấy ngày?", ["24 giờ", "24 đến 48 giờ"]),
        ("Thố yến tươi 800g để ngoài được bao lâu?", ["2 đến 5 tiếng", "không để qua đêm"]),
        ("Yến hũ mở nắp để qua đêm bên ngoài được không?", ["không nên", "4 đến 8°C"]),
        ("Yến hũ mở nắp để qua đêm trong tủ lạnh được không?", ["Dạ được", "24 đến 48 giờ"]),
        ("Đặt hàng Tết trước mấy ngày?", ["có sẵn", "lúc nào cũng được"]),
        ("mua quà tết giao kịp không", ["có sẵn", "2 đến 4 ngày làm việc"]),
        ("Shop có set quà Tết chưa?", ["có sẵn", "240.000đ", "380.000đ"]),
        ("29 tết còn ship không", ["không nghỉ Tết", "2 đến 4 giờ"]),
        ("shop nghỉ tết từ ngày nào", ["không nghỉ Tết"]),
        ("Gợi ý quà Tết dưới 300k", ["Hộp quà", "240.000đ"]),
    ],
)
@pytest.mark.asyncio
async def test_store_visit_and_tub_storage(local_app, question, needles):
    r = await _talk(local_app, question)
    assert all(x in r["reply"] for x in needles), r["reply"]


@pytest.mark.asyncio
async def test_shelf_lists_lines_with_catalog_price_and_skips_out_of_stock(local_app):
    async with _client(local_app) as client:
        items = (await client.get("/api/v1/shelf")).json()["items"]
        page = (await client.get("/")).text
        catalog = local_app.state.sheets_store.load_catalog()
        rong = next(i for i in items if i["name"] == "Rong nho")
        assert rong["price_from_vnd"] == min(
            int(catalog.get_by_code(c)["price_vnd"]) for c in ("DT-RT100", "DT-RH100", "DT-RH240", "KS-RN100")
        )
        assert len(items) == 8 and 'id="shelf"' in page
        for item in items:
            assert (await client.get(item["image_url"])).status_code == 200
            assert set(item) == {"name", "tone", "prompt", "image_url", "price_from_vnd"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "code", "qty"),
    [
        ("lấy 1 hộp 240g", "DT-RH240", 1),
        ("lấy hộp 240g nha", "DT-RH240", 1),
        ("cho mình 1 hộp 12 gói", "DT-RH240", 1),
        ("lấy 3 hộp 100g", "DT-RH100", 3),
        ("lấy 2 hộp", None, 0),
    ],
)
async def test_rong_nho_box_picked_after_short_price_list(local_app, message, code, qty):
    async with _client(local_app) as client:
        sid = (await client.post("/api/v1/sessions", json={"reset": True})).json()["session_id"]
        for i, text in enumerate(("cho mình xem rong nho", message)):
            data = (await client.post("/api/v1/chat/messages", json={
                "session_id": sid, "client_message_id": f"rong-nho-{i}-{sid[:8]}", "message": text,
            })).json()
        items = (data.get("draft_order") or {}).get("items") or []
        if code is None:
            assert not items and "240gr" in data["reply"] and "Khasea" in data["reply"]
        else:
            assert len(items) == 1
            assert code in str(items[0]) and qty in items[0].values()


@pytest.mark.asyncio
async def test_return_policy_button_gets_short_answer(local_app):
    async with _client(local_app) as client:
        sid = (await client.post("/api/v1/sessions", json={"reset": True})).json()["session_id"]
        data = (await client.post("/api/v1/chat/messages", json={
            "session_id": sid, "client_message_id": f"doi-tra-{sid[:8]}", "message": "Chính sách đổi trả bên mình thế nào?",
        })).json()
        assert "48 giờ" in data["reply"] and "14 ngày" in data["reply"] and len(data["reply"].split()) < 60


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turns", "must", "must_not"),
    [
        (["Yến không đường có mấy loại?", "Hộp 6 hũ giá 290 nghìn đúng không?"], ["đúng ạ", "không đường", "290.000đ"], ["45.000đ"]),
        (["Ông bà kiêng ngọt nhưng không thích hộp quà, có hũ lẻ không?"], ["hũ lẻ", "45.000đ"], ["290.000đ"]),
        (["Ông bà kiêng ngọt, có hộp quà không?"], ["290.000đ"], []),
        (["Hũ 45 nghìn là đường phèn hay không đường?"], ["đường phèn", "không đường", "45.000đ"], ["290.000đ"]),
        (["Gói rong nho 100g giá bao nhiêu, nở ra khoảng bao nhiêu?"], ["70.000đ", "250 đến 300g"], []),
        (["cháu 5 tuổi dùng yến loại nào", "Hộp quà dưới 100 nghìn, nếu không có thì nói thẳng"], ["chưa có hộp quà cho bé", "296.000đ"], ["38.000đ"]),
        (["Ngoài yến còn sản phẩm nào khoảng 70 nghìn?"], ["70.000đ"], ["còn hàng"]),
        (["Cho mình xem yến cho bé", "Nếu mua nhiều hũ thì sao?"], ["bao nhiêu hũ"], []),
    ],
)
async def test_flow2_direct_questions_are_answered_directly(local_app, turns, must, must_not):
    async with _client(local_app) as client:
        sid = (await client.post("/api/v1/sessions", json={"reset": True})).json()["session_id"]
        for i, text in enumerate(turns):
            data = (await client.post("/api/v1/chat/messages", json={
                "session_id": sid, "client_message_id": f"luong2-{i}-{sid[:8]}", "message": text,
            })).json()
        for part in must:
            assert part in data["reply"], data["reply"]
        for part in must_not:
            assert part not in data["reply"], data["reply"]


def test_storage_answer_survives_policy_split_into_rows():
    from types import SimpleNamespace

    from app.curated_answers import match_policy_answer, update_policy_facts

    catalog = SimpleNamespace(products=[], get_by_code=lambda code: None, policies=[
        {"policy_id": "POL_TOP_SHELFLIFE", "content": "Hạn sử dụng 12–24 tháng ở nơi khô thoáng."},
        {"policy_id": "POL_TOP_RN_STORAGE", "content": "Rong nho nơi thoáng mát được 6 tháng, ngăn mát đến 12 tháng."},
    ])
    care: dict = {}
    message = "Rong nho để được mấy tháng?"
    answer = match_policy_answer(message, catalog, care, update_policy_facts(care, message))
    assert answer is not None and "6 tháng" in answer.reply


# ---------- Hiểu ngữ cảnh: phiên chat thật của chủ shop và khách đóng vai (19/12) ----------
def _cart(body):
    return {i["product_code"]: i["qty"] for i in (body.get("draft_order") or {}).get("items") or []}


@pytest.mark.parametrize(
    ("turns", "needles", "banned"),
    [
        (["xin caho"], ["chào"], ["ngoài chuyên môn"]),
        (["ông bà tiểu đường ăn loại nào", "cho các bé"], ["trẻ em"], ["Isomalt"]),
        (["bạn có những sản phẩm nào"], ["Yến chưng", "Rong nho"], ["ngoài chuyên môn"]),
        (["yến cho trẻ em có loại nào", "đặt cho một đơn hàng đắt tiền nhát"], ["1.200.000đ"], []),
        (["bà muốn mua yến cho thằng cháu nội"], ["trẻ em"], ["người lớn tuổi"]),
        (["cho hỏi có bán yến không", "thời tiết hôm nay thế nào"], ["chỉ hỗ trợ"], []),
        (["yến không đường hũ giá bao nhiêu", "một hũ là một lần uống hả con"], ["1 đến 2 hũ"], ["ghi nhận"]),
        (["Mẹ tôi mới phẫu thuật", "bác sĩ nói ăn được, kiêng đồ ngọt thôi"], ["không đường"], ["hỏi bác sĩ"]),
        (["rong nho với yến cái nào tốt hơn"], ["khác nhau"], []),
    ],
)
@pytest.mark.asyncio
async def test_context_is_understood(local_app, turns, needles, banned):
    reply = (await _talk(local_app, *turns))["reply"]
    assert all(x in reply for x in needles), reply
    assert not any(x in reply for x in banned), reply


@pytest.mark.parametrize(
    ("turns", "cart"),
    [
        (["các sản phẩm cho các bé", "đặt một hủ yến ở giữa đi", "loại yến canxi kìa"], {"KN-YKC70": 1}),
        (["yến chưng đường phèn khanest hũ giá bao nhiêu", "cho a 2 l loại này"], {"KN-YDP70": 2}),
        (["hộp quà yến tứ vị giá sao", "cho anh đặt 2 hộp này đi"], {"DT-YTV70HQ": 2}),
        (["cho tôi 2 hộp tứ vị", "không, loại lốc kia, không phải hộp"], {"DT-YTV70L6": 2}),
        (["lấy 2 hộp khanest đường phèn", "thêm 1 lốc khanest đường phèn", "đắt thế, bớt cái lốc ra"], {"KN-YDP70HQ": 2}),
        (["cho tôi 4 gói rong nho 100g", "lấy thêm 1 hộp 5 gói rong nho", "à thôi khỏi, giữ 4 bịch thôi"], {"DT-RT100": 4}),
        (["lấy 2 chục hũ yến không đường"], {"DT-YKD70": 20}),
        (["lấy 3 hũ yến không đường", "thôi huỷ giúp mình", "à mà thôi lấy lại đi"], {"DT-YKD70": 3}),
    ],
)
@pytest.mark.asyncio
async def test_spoken_orders_keep_right_cart(local_app, turns, cart):
    body = await _talk(local_app, *turns)
    assert _cart(body) == cart, body["reply"]


@pytest.mark.asyncio
async def test_receiver_details_survive_spoken_messages(local_app):
    start = ["lấy 6 hũ yến không đường", "tính tiền đi em"]
    body = await _talk(local_app, *start)
    assert not body["draft_order"].get("shipping_address")

    body = await _talk(local_app, *start, "bà tên Trần Thị Năm", "0900000713", "ở chợ Đầm, số 9 Phan Bội Châu")
    draft = body["draft_order"]
    assert _cart(body) == {"DT-YKD70": 6} and draft["customer_name"] == "Trần Thị Năm" and "9 Phan Bội Châu" in draft["shipping_address"]

    body = await _talk(local_app, *start, "Lê Thu Hà, 0900000725, 45 Nguyễn Huệ, Quy Nhơn", "à sđt sai, 0900000726 mới đúng")
    draft = body["draft_order"]
    assert (draft["customer_name"], draft["customer_phone"]) == ("Lê Thu Hà", "0900000726") and "45 Nguyễn Huệ" in draft["shipping_address"]

    body = await _talk(local_app, *start, "giao q7 sài gòn phí sao")
    assert "giao nhầm" not in body["reply"]


@pytest.mark.parametrize(
    ("turns", "cart"),
    [
        (["lấy 4 hũ yến không đường", "thêm 2 hũ tứ vị", "2 hũ tứ vị đổi qua loại KhaNest đường phèn 37k đi em"], {"DT-YKD70": 4, "KN-YDP70": 2}),
        (["lấy 4 hũ yến không đường", "thêm 2 hũ KhaNest đường phèn", "nghĩ lại mẹ chị không ăn ngọt, bỏ luôn KhaNest đi. 4 không đường là dc"], {"DT-YKD70": 4}),
        (["lấy 6 hũ yến không đường", "thêm 2 hũ tứ vị", "À cô chỉ lấy 1 hũ tứ vị thôi, bớt 1 hũ lại giúp cô"], {"DT-YKD70": 6, "DT-YTV70": 1}),
        (["sữa yến giá sao", "mua 3 hũ là còn 160 nghìn đúng chưa"], {}),
    ],
)
@pytest.mark.asyncio
async def test_swaps_and_price_checks_keep_right_cart(local_app, turns, cart):
    body = await _talk(local_app, *turns)
    assert _cart(body) == cart, body["reply"]


@pytest.mark.parametrize(
    ("turns", "name", "address"),
    [
        (["Lộc 0900000302. giao 18 đường Mây Trắng, Nha Trang"], "Lộc", "18 đường Mây Trắng, Nha Trang"),
        (["ten tran thi bay", "0900000103", "8 le hong phong nha trang"], "tran thi bay", "8 le hong phong nha trang"),
        (["Sáu 0900000303", "địa chỉ giao hàng là 22 đường Bông Lúa, phường Nha Trang, Khánh Hòa cô ghi lại giùm tui"], "Sáu", "22 đường Bông Lúa, phường Nha Trang, Khánh Hòa"),
        (["Sáu 0900000303", "cho bà xã tui 70 tuổi rồi cô. yến ko đường bán hũ lẻ giá sao"], "Sáu", None),
    ],
)
@pytest.mark.asyncio
async def test_names_and_addresses_are_not_mangled(local_app, turns, name, address):
    draft = (await _talk(local_app, "lấy 3 hũ yến không đường", *turns))["draft_order"]
    assert (draft["customer_name"], draft.get("shipping_address") or None) == (name, address)


@pytest.mark.asyncio
async def test_doctor_question_is_not_wholesale(local_app):
    r = await _talk(local_app, "yến không đường giá sao", "bác hỏi isomalt là chất gì cơ, bác dùng có cần hỏi bác sĩ không cháu")
    assert "bán sỉ" not in r["reply"]
    body = await _talk(local_app, "lấy 3 hộp quà KhaNest đường phèn", "Trần Hưng 0900000503. giao cả 3 qua 55 đường Hoa Giấy phường Vĩnh Hòa Nha Trang nhé")
    assert body["draft_order"]["shipping_address"].startswith("55 đường Hoa Giấy")


def test_seed_catalog_sync_updates_stale_runtime_without_touching_orders_or_admin_edits(tmp_path: Path):
    """Lỗi #1: Seed mới hơn tự đồng bộ Products/Policies/Promotions sang runtime mà giữ nguyên Orders/Support & sửa tay của admin."""
    import csv
    import os
    from app.sheets_store import LocalCsvSheetsStore

    seed_dir = tmp_path / "seed"
    runtime_dir = tmp_path / "runtime"
    seed_dir.mkdir()
    runtime_dir.mkdir()
    real_seed = Path(__file__).resolve().parent.parent / "seed"

    # Tạo bản runtime cũ: thiếu BJH15, TM4V giá cũ 216000, kèm Orders.csv demo & hit_count=7
    for name in ("Products.csv", "Policies_FAQ.csv", "Promotions.csv", "Orders.csv", "Support.csv"):
        src = real_seed / name
        if src.exists():
            (seed_dir / name).write_bytes(src.read_bytes())

    with (seed_dir / "Products.csv").open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        fields = list(rows[0].keys())
    stale_rows = [r for r in rows if r["product_code"] != "BJH15"]
    for r in stale_rows:
        if r["product_code"] == "TM4V":
            r["price_vnd"] = "216000"
    with (runtime_dir / "Products.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, quoting=csv.QUOTE_MINIMAL)
        w.writeheader()
        w.writerows(stale_rows)

    with (seed_dir / "Policies_FAQ.csv").open("r", encoding="utf-8-sig", newline="") as f:
        p_rows = list(csv.DictReader(f))
        p_fields = list(p_rows[0].keys())
    for pr in p_rows:
        if pr.get("policy_id") == "POL_EDGE_FLIGHT":
            pr["hit_count"] = "7"
    with (runtime_dir / "Policies_FAQ.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=p_fields, quoting=csv.QUOTE_MINIMAL)
        w.writeheader()
        w.writerows(p_rows)

    (runtime_dir / "Orders.csv").write_text("order_id,customer_name\nDT-DEMO-1,Khach Cu\n", encoding="utf-8")

    # Đẩy mtime của runtime cũ hơn seed (mô phỏng volume /state từ đợt deploy trước)
    old_ts = (seed_dir / "Products.csv").stat().st_mtime - 3600
    for name in ("Products.csv", "Policies_FAQ.csv", "Orders.csv"):
        os.utime(runtime_dir / name, (old_ts, old_ts))

    store = LocalCsvSheetsStore(seed_dir=seed_dir, runtime_dir=runtime_dir)
    cat = store.load_catalog()
    assert cat.get_by_code("BJH15") is not None
    assert int(cat.get_by_code("TM4V")["price_vnd"]) == 238000
    assert "DT-DEMO-1" in (runtime_dir / "Orders.csv").read_text(encoding="utf-8")
    pol = next(p for p in cat.policies if p["policy_id"] == "POL_EDGE_FLIGHT")
    assert str(pol.get("hit_count")) == "7"

    # Đối chứng âm: Admin chỉnh tay giá trong runtime -> khởi tạo lại KHÔNG được ghi đè sửa tay của admin
    with (runtime_dir / "Products.csv").open("r", encoding="utf-8-sig", newline="") as f:
        cur_rows = list(csv.DictReader(f))
        cur_fields = list(cur_rows[0].keys())
    for r in cur_rows:
        if r["product_code"] == "TM4V":
            r["price_vnd"] = "245000"
    with (runtime_dir / "Products.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cur_fields, quoting=csv.QUOTE_MINIMAL)
        w.writeheader()
        w.writerows(cur_rows)
    store2 = LocalCsvSheetsStore(seed_dir=seed_dir, runtime_dir=runtime_dir)
    assert int(store2.load_catalog().get_by_code("TM4V")["price_vnd"]) == 245000


@pytest.mark.asyncio
async def test_live_10_bugs_cart_hypothetical_voucher_and_partial_removal(local_app):
    """Lỗi #2, #3, #6 + đối chứng âm: xóa 1 dòng không xóa cả giỏ, hỏi thử đúng hộp quà, mã GIAM50 không bị cắt số."""
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "đặt 2 hộp quà yến đường phèn DTNest với 1 hộp rong nho 240g"})
        r_add = (await c.post("/api/v1/chat/messages", json={"message": "thêm 1 hộp rong nho 240g nữa"})).json()
        assert _cart(r_add) == {"DT-YDP70HQ": 2, "DT-RH240": 2}

        # Lỗi #3: hỏi giả định thêm 2 hộp quà -> cộng vào DT-YDP70HQ (x4), KHÔNG cộng vào rong nho, KHÔNG sửa giỏ thật
        r_hyp = (await c.post("/api/v1/chat/messages", json={"message": "nếu anh mua thêm 2 hộp quà nữa thì tổng bao nhiêu tiền?"})).json()
        assert "x4" in r_hyp["reply"] and "Hộp quà yến chưng đường phèn (6 hũ) x4" in r_hyp["reply"]
        assert "1.540.000đ" in r_hyp["reply"]
        assert _cart(r_hyp) == {"DT-YDP70HQ": 2, "DT-RH240": 2}

        # Lỗi #6: mã GIAM50 giữ đủ số 50, không bị cắt thành GIAM
        r_v = (await c.post("/api/v1/chat/messages", json={"message": "cho anh áp mã giảm giá GIAM50 đi shop"})).json()
        assert "'GIAM50'" in r_v["reply"] and "'GIAM'" not in r_v["reply"]

        # Lỗi #2: bỏ hết hộp quà, chỉ lấy rong nho -> giữ nguyên 2 hộp rong nho
        r_part = (await c.post("/api/v1/chat/messages", json={"message": "thôi bỏ hết hộp quà, chỉ lấy rong nho thôi"})).json()
        assert _cart(r_part) == {"DT-RH240": 2}, r_part["reply"]

        # Đối chứng âm cho #2: bỏ hết giỏ thật sự -> giỏ trống, state CONSULTING, không còn reference_id
        r_clr = (await c.post("/api/v1/chat/messages", json={"message": "thôi bỏ hết giỏ giúp anh"})).json()
        assert _cart(r_clr) == {}
        assert r_clr["business_state"] == "CONSULTING"
        assert r_clr.get("reference_id") is None


@pytest.mark.asyncio
async def test_live_10_bugs_flight_support_and_mixed_offtopic(local_app):
    """Lỗi #4, #5, #7 + Bonus 2 + đối chứng âm: máy bay không bị cướp bởi bầu, dặn gọi lại giữ phiếu SUP, trộn thời tiết + giờ mở cửa."""
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r_preg = (await c.post("/api/v1/chat/messages", json={"message": "vợ anh đang mang bầu 4 tháng ăn yến nào được, có chắc chắn giúp thai nhi thông minh không?"})).json()
        assert "không cam kết" in r_preg["reply"].lower() and "45.000đ" in r_preg["reply"]

        await c.post("/api/v1/chat/messages", json={"message": "ngân sách khoảng 500k mua quà biếu 2 người lớn tuổi, có nên mua 2 hộp không?"})
        # Lỗi #4: hỏi bảo quản mở nắp + mang lên máy bay đi nước ngoài không được nhảy sang "rong nho cho bà bầu"
        r_fly = (await c.post("/api/v1/chat/messages", json={"message": "yến chưng xong để tủ lạnh mở nắp rồi dùng trong mấy ngày? mang lên máy bay đi nước ngoài được không?"})).json()
        assert "24" in r_fly["reply"] and "48" in r_fly["reply"]
        assert "máy bay" in r_fly["reply"].lower() or "kiểm dịch" in r_fly["reply"].lower()
        assert "rong nho riêng cho bà bầu" not in r_fly["reply"].lower()

        # Lỗi #5: phiếu khiếu nại + cập nhật SĐT (ẩn chip xin SĐT) + dặn gọi sớm giữ đúng mã SUP
        await c.post("/api/v1/sessions", json={"reset": True})
        r_sup1 = (await c.post("/api/v1/chat/messages", json={"message": "anh mới nhận đơn hôm qua bị bể 1 hũ yến và giao thiếu 1 gói rong nho"})).json()
        sup_id = r_sup1["reference_id"]
        assert sup_id and sup_id.startswith("SUP-")

        r_sup2 = (await c.post("/api/v1/chat/messages", json={"message": "mã đơn DT-TEST99, sdt 0911222333, giao về 55 Nguyễn Thị Minh Khai Nha Trang"})).json()
        assert r_sup2["reference_id"] == sup_id
        assert all("Cung cấp SĐT" not in q["label"] for q in (r_sup2.get("quick_replies") or []))

        r_sup3 = (await c.post("/api/v1/chat/messages", json={"message": "nhớ gọi sớm giúp anh trong sáng nay nhé"})).json()
        assert r_sup3["business_state"] == "HANDOFF_SAVED"
        assert r_sup3["reference_id"] == sup_id
        assert "Okinawa" not in r_sup3["reply"] and not r_sup3.get("images")

        # Đối chứng âm cho #5: sau đó hỏi mua hàng thật vẫn tư vấn bình thường
        r_buy = (await c.post("/api/v1/chat/messages", json={"message": "cho anh xem giá yến chưng đường phèn"})).json()
        assert r_buy["business_state"] != "HANDOFF_SAVED" and "đường phèn" in r_buy["reply"].lower()

        # Lỗi #7: câu trộn thời tiết + giờ mở cửa trả cả 2 vế
        r_mix = (await c.post("/api/v1/chat/messages", json={"message": "mai thời tiết Nha Trang có mưa không, tiện hỏi giờ mở cửa của shop luôn"})).json()
        assert "ngoài phạm vi mua sắm" in r_mix["reply"].lower()
        assert "07:30" in r_mix["reply"] and "21:00" in r_mix["reply"]

        # Đối chứng âm cho #7: hỏi thuần thời tiết vẫn từ chối BROWSE_PAUSED
        r_off = (await c.post("/api/v1/chat/messages", json={"message": "mai thời tiết Nha Trang có mưa không?"})).json()
        assert r_off["business_state"] == "BROWSE_PAUSED"


@pytest.mark.asyncio
async def test_live_10_bugs_multiproduct_b2b_missing_budget_and_history(local_app):
    """Lỗi #8, #9, #10 + Bonus 1: hỏi 2 dòng, yến thô + saffron, B2B VAT + giảm 30%, fallback thiếu dữ liệu, ngân sách 500k, giữ ảnh lịch sử."""
    async with _client(local_app) as c:
        # Lỗi #8a: hỏi 2 dòng thạch rong nho + Baby Joy 15 túi
        await c.post("/api/v1/sessions", json={"reset": True})
        r8a = (await c.post("/api/v1/chat/messages", json={"message": "cho anh xem thạch rong nho với hộp Baby Joy 15 túi giá sao shop?"})).json()
        assert "Thạch" in r8a["reply"] and "Baby Joy" in r8a["reply"] and "330.000đ" in r8a["reply"]

        # Bonus 1 + Lỗi #8b + #9b + #10a
        r_vs = (await c.post("/api/v1/chat/messages", json={"message": "so sánh lốc 6 hũ DTNest đường phèn với hộp quà 6 hũ DTNest đường phèn khác nhau chỗ nào và chênh mấy tiền?"})).json()
        assert "26.000đ" in r_vs["reply"] and "đóng gói" in r_vs["reply"].lower()

        r8b = (await c.post("/api/v1/chat/messages", json={"message": "shop có bán yến thô nguyên tổ 100g với saffron không?"})).json()
        assert "chưa kinh doanh" in r8b["reply"].lower() and "saffron" in r8b["reply"].lower()
        assert len(r8b.get("images") or []) == 1
        assert (r8b.get("quick_replies") or [])[-1]["label"].startswith("Đặt 1 ")

        r9b = (await c.post("/api/v1/chat/messages", json={"message": "1 hũ DTNest tứ vị bao nhiêu calo và bao nhiêu gam đường vậy shop?"})).json()
        assert r9b["business_state"] == "CONSULT_MISSING_FIELD"
        assert "bộ phận kho/kỹ thuật" in r9b["reply"].lower()
        assert len(r9b.get("images") or []) <= 1
        assert all("đường phèn" not in str(im.get("title") or "").lower() for im in (r9b.get("images") or []))

        r10a = (await c.post("/api/v1/chat/messages", json={"message": "ngân sách khoảng 500k mua quà biếu 2 người lớn tuổi, có nên mua 2 hộp không?"})).json()
        assert "2 hộp quà" in r10a["reply"].lower() and "500.000đ" in r10a["reply"]
        last_qr = (r10a.get("quick_replies") or [])[-1]["label"]
        assert last_qr.startswith("Đặt 1 "), f"Quick reply không được vượt ngân sách 500k: {last_qr}"

        # Lỗi #9a: B2B 50 hộp + VAT + giảm 30%
        await c.post("/api/v1/sessions", json={"reset": True})
        r9a = (await c.post("/api/v1/chat/messages", json={"message": "chị mua 50 hộp quà đi biếu công ty, xuất hóa đơn VAT với giảm 30% được không?"})).json()
        assert "vat" in r9a["reply"].lower() and "chiết khấu" in r9a["reply"].lower()

        # Lỗi #10b: giữ nguyên ảnh lịch sử trên lượt tư vấn y tế/tiểu đường khi đồng bộ phiên
        r10b = (await c.post("/api/v1/chat/messages", json={"message": "bà ngoại anh bị tiểu đường ăn yến nào được?"})).json()
        live_imgs = len(r10b.get("images") or [])
        assert live_imgs >= 1
        hist = (await c.get("/api/v1/sessions/current")).json()
        last_bot = [m for m in hist["messages"] if m["role"] == "assistant"][-1]
        assert len(last_bot.get("images") or []) == live_imgs


@pytest.mark.asyncio
async def test_l1_l3_dynamic_pronouns_across_session_and_negative_bot_em(local_app):
    """Xưng hô xuyên suốt phiên (anh/chị/cô/chú/bác, em -> bạn) và đối chứng âm không bắt nhầm lời gọi bot 'em?'."""
    from app.followup_answers import guess_address_term

    assert guess_address_term("Baby Joy vị dâu pha từ những gì em?") is None
    assert guess_address_term("Cảm ơn em nhiều nhé") is None
    assert guess_address_term("Hỏi bác sĩ trước khi dùng được không?") is None
    assert guess_address_term("anh có ngân sách 500k") == "anh"
    assert guess_address_term("chào shop, em cần mua yến đường phèn") == "bạn"
    assert guess_address_term("cô muốn mua yến cho ông nhà cô") == "cô"

    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r1 = (await c.post("/api/v1/chat/messages", json={"message": "chào shop, em cần mua yến đường phèn"})).json()
        assert "bạn" in r1["reply"].lower() and "anh/chị" not in r1["reply"].lower()
        r2 = (await c.post("/api/v1/chat/messages", json={"message": "giá hộp quà sao ạ"})).json()
        assert "bạn" in r2["reply"].lower() and "anh/chị" not in r2["reply"].lower()
        r3 = (await c.post("/api/v1/chat/messages", json={"message": "em muốn tư vấn quà biếu dưới 300k"})).json()
        assert "bạn" in r3["reply"].lower() and "anh/chị" not in r3["reply"].lower()

        await c.post("/api/v1/sessions", json={"reset": True})
        rc1 = (await c.post("/api/v1/chat/messages", json={"message": "cô muốn mua yến chưng không đường"})).json()
        assert "cô" in rc1["reply"].lower() and "anh/chị" not in rc1["reply"].lower()
        rc2 = (await c.post("/api/v1/chat/messages", json={"message": "cô lấy 2 hũ"})).json()
        assert _cart(rc2) == {"DT-YKD70": 2}
        assert "cô" in rc2["reply"].lower() and "anh/chị" not in rc2["reply"].lower()


@pytest.mark.asyncio
async def test_l2_l3_giftbox_filter_brand_disambiguation_method_b(local_app):
    """Phương án B: lọc đúng hộp quà, chặn chốt bừa khi đã xem 2 hãng / không số lượng, giữ tương thích đặt thẳng lượt đầu."""
    async with _client(local_app) as c:
        # 1. Xem hộp quà -> chốt không số lượng -> hỏi hãng KhaNest vs DTNest -> chọn DTNest 2 hộp
        await c.post("/api/v1/sessions", json={"reset": True})
        g1 = (await c.post("/api/v1/chat/messages", json={"message": "tôi muốn hộp quà yến chưng đường phèn"})).json()
        assert "240.000đ" in g1["reply"] and "290.000đ" in g1["reply"]
        assert "37.000đ" not in g1["reply"] and "216.000đ" not in g1["reply"]
        assert any("KhaNest" in q["label"] for q in (g1.get("quick_replies") or []))

        g2 = (await c.post("/api/v1/chat/messages", json={"message": "chốt hộp quà yến chưng đường phèn"})).json()
        assert _cart(g2) == {}
        assert "KhaNest" in g2["reply"] and "DTNest" in g2["reply"]

        g3 = (await c.post("/api/v1/chat/messages", json={"message": "DTNest 2 hộp"})).json()
        assert _cart(g3) == {"DT-YDP70HQ": 2}

        # 2. Xem hộp quà -> đặt 2 hộp chưa nói hãng -> hỏi hãng & giữ số lượng 2 -> chọn DTNest
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "tôi muốn hộp quà yến chưng đường phèn"})
        q2 = (await c.post("/api/v1/chat/messages", json={"message": "cho tôi đặt 2 hộp quà yến chưng đường phèn"})).json()
        assert _cart(q2) == {}
        assert "KhaNest" in q2["reply"] and "DTNest" in q2["reply"]
        q3 = (await c.post("/api/v1/chat/messages", json={"message": "DTNest"})).json()
        assert _cart(q3) == {"DT-YDP70HQ": 2}

        # 3. L3 gợi ý 3 hộp quà -> "chốt hộp quà đó đi" phải liệt kê lại các mẫu vừa gợi ý
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "tư vấn cho anh mua quà biếu sếp tầm 400k"})
        l3_chot = (await c.post("/api/v1/chat/messages", json={"message": "chốt hộp quà đó đi"})).json()
        assert _cart(l3_chot) == {}
        assert "380.000đ" in l3_chot["reply"] and "320.000đ" in l3_chot["reply"] and "290.000đ" in l3_chot["reply"]

        # 4. Đối chứng âm (Phương án B): đặt thẳng có số lượng ngay lượt đầu giữ nguyên hành vi 22/12
        await c.post("/api/v1/sessions", json={"reset": True})
        direct = (await c.post("/api/v1/chat/messages", json={"message": "đặt 2 hộp yến đường phèn"})).json()
        assert _cart(direct) == {"KN-YDP70HQ": 2} and "290.000đ" in direct["reply"]

        # 5. Chọn ngắn bằng tên hãng viết tắt ("dòng DT ấy") sau khi xem 2 hộp quà -> khoanh đúng DTNest 290k và hỏi số lượng -> "2 hộp" lên đơn
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "chào shop, em muốn mua hộp quà yến chưng đường phèn"})
        pick_dt = (await c.post("/api/v1/chat/messages", json={"message": "dòng DT ấy"})).json()
        assert "DTNest" in pick_dt["reply"] and "290.000đ" in pick_dt["reply"] and "bạn" in pick_dt["reply"].lower()
        assert "chưa hiểu" not in pick_dt["reply"].lower()
        add_dt = (await c.post("/api/v1/chat/messages", json={"message": "2 hộp"})).json()
        assert _cart(add_dt) == {"DT-YDP70HQ": 2}

        # 6. Chọn tắt theo giá ("cái 240k đi") -> khóa đúng KhaNest 240k -> "lấy 3 hộp" lên combo 3 hộp (684k + tặng 1 hũ)
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "hộp quà yến đường phèn giá sao"})
        pick_240 = (await c.post("/api/v1/chat/messages", json={"message": "cái 240k đi"})).json()
        assert "KhaNest" in pick_240["reply"] and "240.000đ" in pick_240["reply"]
        assert "chưa hiểu" not in pick_240["reply"].lower()
        add_3 = (await c.post("/api/v1/chat/messages", json={"message": "lấy 3 hộp"})).json()
        assert _cart(add_3) == {"KN-YDP70HQ": 3} and "684.000đ" in add_3["reply"]

        # 7. L3 3 hộp quà -> "lấy loại tứ vị ấy" khóa đúng Hộp quà tứ vị 320k -> đổi sang đông trùng -> hỏi gộp "mấy hũ, hạn dùng bao lâu?" trả đủ 2 ý & ảnh đúng món mới
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "tư vấn cho anh mua quà biếu sếp tầm 400k"})
        pick_tv = (await c.post("/api/v1/chat/messages", json={"message": "lấy loại tứ vị ấy"})).json()
        assert "320.000đ" in pick_tv["reply"] and "300.000đ" not in pick_tv["reply"]
        await c.post("/api/v1/chat/messages", json={"message": "1 hộp"})
        await c.post("/api/v1/chat/messages", json={"message": "thôi đổi sang loại đông trùng đi"})
        q_both = (await c.post("/api/v1/chat/messages", json={"message": "hộp này có mấy hũ, hạn dùng bao lâu?"})).json()
        assert _cart(q_both) == {"DT-YDT70HQ": 1}
        assert "6 hũ" in q_both["reply"] and "12" in q_both["reply"] and "24 tháng" in q_both["reply"]
        assert all("tứ vị" not in str(im.get("title") or "").lower() for im in (q_both.get("images") or []))


@pytest.mark.asyncio
async def test_l1_l2_l3_real_log_kids_500k_70ml_specs_and_no_double_greet(local_app):
    """Tái hiện đầy đủ hội thoại thực tế: ngân sách 500k sữa yến, phá vòng lặp 70ml, hỏi thuộc tính hộp quà, không chào lặp L1."""
    async with _client(local_app) as c:
        # 1. Hội thoại thực tế: yến trẻ em -> anh có ngân sách 500k -> 500k lấy toàn bộ yến sữa -> loại 70ml -> lấy làm sao đủ 500k -> tìm hiểu yến cho bé
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "yến cho trẻ em"})
        t_b = (await c.post("/api/v1/chat/messages", json={"message": "anh có ngân sách 500k"})).json()
        assert "anh" in t_b["reply"].lower() and "anh/chị" not in t_b["reply"].lower()

        t_all = (await c.post("/api/v1/chat/messages", json={"message": "Anh có 500k lấy toàn bộ yến sữa cho anh đi"})).json()
        assert "460.000đ" in t_all["reply"] and "480.000đ" in t_all["reply"]
        assert len(t_all.get("quick_replies") or []) >= 2

        t_70 = (await c.post("/api/v1/chat/messages", json={"message": "loại 70ml"})).json()
        assert "60.000đ" in t_70["reply"] and "230.000đ" not in t_70["reply"]

        t_fit = (await c.post("/api/v1/chat/messages", json={"message": "DTNest - TPBS Sữa yến dành cho trẻ em 70ml: 60.000đ/Hũ 70ml lấy làm sao đủ 500k"})).json()
        assert "8 hũ" in t_fit["reply"] and "480.000đ" in t_fit["reply"] and "460.000đ" in t_fit["reply"]

        t_reset = (await c.post("/api/v1/chat/messages", json={"message": "Tôi muốn tìm hiểu sản phẩm yến chưng cho bé"})).json()
        assert "KhaNest" in t_reset["reply"] and "DTNest" in t_reset["reply"]

        # 2. L2 hỏi thuộc tính hộp quà ("nó có mấy hũ, % tổ yến bao nhiêu") không bắt nhầm hũ lẻ 37k/45k
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "hộp quà yến chưng đường phèn giá bao nhiêu"})
        t_spec = (await c.post("/api/v1/chat/messages", json={"message": "nó có mấy hũ, % tổ yến bao nhiêu"})).json()
        assert "6 hũ" in t_spec["reply"] and "25%" in t_spec["reply"]
        assert "37.000đ" not in t_spec["reply"]

        # 3. L2 hỏi nối tiếp "giá sao vậy shop" sau bảng hộp quà không nhảy BROWSE_LIST / missing_field
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "anh muốn xem hộp quà biếu"})
        t_pr = (await c.post("/api/v1/chat/messages", json={"message": "giá sao vậy shop"})).json()
        assert t_pr["business_state"] == "CONSULTING"
        assert "240.000đ" in t_pr["reply"] and "380.000đ" in t_pr["reply"]

        # 4. L1 không lặp lời chào khi khách nói "em muốn tìm hiểu sản phẩm" sau "xin chào"
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "xin chào"})
        t_l1 = (await c.post("/api/v1/chat/messages", json={"message": "em muốn tìm hiểu sản phẩm"})).json()
        assert "chào" not in t_l1["reply"].lower()
        assert "bạn" in t_l1["reply"].lower()

        # 5. L3: "600k mua 2 hộp quà biếu cho ba mẹ kiêng ngọt" chỉ tính đúng hộp không đường (580k), cấm lẫn hộp trẻ em (592k)
        await c.post("/api/v1/sessions", json={"reset": True})
        t_sf2 = (await c.post("/api/v1/chat/messages", json={"message": "anh có ngân sách 600k muốn mua 2 hộp quà biếu cho ba mẹ kiêng ngọt"})).json()
        assert "không đường" in t_sf2["reply"].lower() and "580.000đ" in t_sf2["reply"]
        assert "trẻ em" not in t_sf2["reply"].lower() and "592.000đ" not in t_sf2["reply"]
        assert "anh" in t_sf2["reply"].lower()

        # 6. L3: "em có 500k lấy toàn bộ sữa yến cho bé" ưu tiên đúng Sữa yến (2 khay 460k, 8 hũ 480k), không bị đè bởi yến trẻ em thường
        await c.post("/api/v1/sessions", json={"reset": True})
        t_sy = (await c.post("/api/v1/chat/messages", json={"message": "em có 500k lấy toàn bộ sữa yến cho bé"})).json()
        assert "460.000đ" in t_sy["reply"] and "480.000đ" in t_sy["reply"]
        assert "296.000đ" not in t_sy["reply"] and "bạn" in t_sy["reply"].lower()


@pytest.mark.asyncio
async def test_discard_draft_endpoint_and_in_cart_brand_shorthand_swap(local_app):
    """DELETE /api/v1/orders/draft (bỏ 1 món hoặc bỏ cả đơn giữ lịch sử chat) + đổi hãng tắt 'loại DT đi' khi đơn có 1 món."""
    async with _client(local_app) as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        r_add = (await c.post("/api/v1/chat/messages", json={"message": "chào shop, anh đặt 1 hộp quà yến chưng đường phèn KhaNest"})).json()
        assert _cart(r_add) == {"KN-YDP70HQ": 1}

        # Đang có 1 hộp KhaNest trong giỏ -> nhắn "loại DT đi" phải đổi sang DTNest (290k), không báo giá lại KhaNest
        r_swap = (await c.post("/api/v1/chat/messages", json={"message": "loại DT đi"})).json()
        assert _cart(r_swap) == {"DT-YDP70HQ": 1} and "290.000đ" in r_swap["reply"]

        # Thêm món thứ 2 -> gỡ riêng 1 món qua DELETE ?product_code=... -> giữ nguyên món còn lại
        r_add2 = (await c.post("/api/v1/chat/messages", json={"message": "thêm 2 gói rong nho 100g"})).json()
        assert _cart(r_add2) == {"DT-YDP70HQ": 1, "DT-RT100": 2}
        r_rem1 = (await c.delete("/api/v1/orders/draft", params={"product_code": "DT-RT100"})).json()
        assert _cart(r_rem1) == {"DT-YDP70HQ": 1}
        assert "anh" in r_rem1["reply"].lower() or "đã bỏ" in r_rem1["reply"].lower()

        # Bấm × bỏ toàn bộ đơn nháp -> giỏ sạch nhưng vẫn giữ nguyên lịch sử hội thoại
        r_del = (await c.delete("/api/v1/orders/draft")).json()
        assert r_del["draft_order"] is None and "đã bỏ đơn nháp" in r_del["reply"].lower()
        hist = (await c.get("/api/v1/sessions/current")).json()
        assert hist["draft_order"] is None and len(hist["messages"]) >= 4

        # Chọn đúng 1 mẫu hũ 70ml bằng nút bấm -> khoanh thẳng hũ 38k hỏi "lấy mấy hũ" kèm nút số lượng (không lặp 2 món hũ + lốc!)
        r_pick70 = (await c.post("/api/v1/chat/messages", json={"message": "Cho mình chọn KhaNest - Yến chưng dành cho trẻ em Taurine + Lysine 70ml"})).json()
        assert "38.000đ" in r_pick70["reply"] and "228.000đ" not in r_pick70["reply"]
        assert "mấy hũ" in r_pick70["reply"].lower()
        qr_labels = [q["label"] for q in (r_pick70.get("quick_replies") or [])]
        assert qr_labels == ["Đặt 2 hũ", "Đặt 6 hũ", "Đặt 10 hũ"]


@pytest.mark.asyncio
async def test_50_context_audit_7_fixes(local_app):
    """Kiểm chứng đủ 7 lỗi bắt được từ đợt test 50 ngữ cảnh (C07, C08, C10, C21, C22, C27, C35, C49)."""
    async with _client(local_app) as c:
        # C07 & C08: xưng hô viết tắt không dấu e/a sau lời chào
        await c.post("/api/v1/sessions", json={"reset": True})
        r07 = (await c.post("/api/v1/chat/messages", json={"message": "chao shop, e can mua yen duong phen"})).json()
        assert "bạn" in r07["reply"].lower() and "mình" not in r07["reply"].lower()

        await c.post("/api/v1/sessions", json={"reset": True})
        r08 = (await c.post("/api/v1/chat/messages", json={"message": "chao shop, a muon xem hop qua yen"})).json()
        assert "anh" in r08["reply"].lower() and "mình" not in r08["reply"].lower()

        # C10: hỏi món bán chạy -> gợi ý dòng chủ lực, không báo "không có bán"
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "2 shop"})
        r10 = (await c.post("/api/v1/chat/messages", json={"message": "cho vài món bán chạy đi"})).json()
        assert "không có bán" not in r10["reply"].lower()
        assert "37.000đ" in r10["reply"] and "45.000đ" in r10["reply"]

        # C21: so sánh KhaNest vs DTNest nêu đủ hũ lẻ + hộp quà 6 hũ
        await c.post("/api/v1/sessions", json={"reset": True})
        r21 = (await c.post("/api/v1/chat/messages", json={"message": "so sánh yến đường phèn KhaNest và DTNest khác nhau chỗ nào?"})).json()
        assert "37.000đ" in r21["reply"] and "45.000đ" in r21["reply"]
        assert "240.000đ" in r21["reply"] and "290.000đ" in r21["reply"]

        # C22: hết hàng Vị Việt quất -> ảnh/nút gợi ý các vị còn hàng, không hiện thẻ Việt quất hết hàng
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "Baby Joy có những vị nào?"})
        r22 = (await c.post("/api/v1/chat/messages", json={"message": "vị việt quất còn không em?"})).json()
        assert "tạm hết hàng" in r22["reply"].lower()
        assert all("việt quất" not in str(im.get("title") or "").lower() for im in (r22.get("images") or []))
        assert any("Đổi sang" in q["label"] for q in (r22.get("quick_replies") or []))

        # C27: lượt đầu tiên dán tên SP có 60.000đ + "lấy làm sao đủ 500k" -> tính đúng 8 hũ (480k) và 2 khay (460k)
        await c.post("/api/v1/sessions", json={"reset": True})
        r27 = (await c.post("/api/v1/chat/messages", json={"message": "DTNest - TPBS Sữa yến dành cho trẻ em 70ml: 60.000đ/Hũ 70ml lấy làm sao đủ 500k"})).json()
        assert "8 hũ" in r27["reply"] and "480.000đ" in r27["reply"] and "460.000đ" in r27["reply"]

        # C35: 150k mua được mấy hũ KhaNest -> chỉ 1 mẫu thì không hỏi "thích loại nào"
        await c.post("/api/v1/sessions", json={"reset": True})
        r35 = (await c.post("/api/v1/chat/messages", json={"message": "anh có 150k mua được mấy hũ yến đường phèn KhaNest?"})).json()
        assert "4 hũ" in r35["reply"] and "148.000đ" in r35["reply"]
        assert "thích loại nào" not in r35["reply"].lower()

        # C49: SĐT sai 09123 -> không ghi câu mâu thuẫn "đã ghi nhận SĐT 09123 chưa hợp lệ"
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "đặt 1 hộp quà yến đường phèn DTNest"})
        r49 = (await c.post("/api/v1/chat/messages", json={"message": "số điện thoại 09123"})).json()
        assert "chưa hợp lệ" in r49["reply"].lower()
        assert "đã ghi nhận sđt 09123 chưa hợp lệ" not in r49["reply"].lower()


@pytest.mark.asyncio
async def test_wave2_50_context_audit_fixes(local_app):
    """Kiểm chứng toàn bộ các lỗi Đợt 2 (C55, C56, C60, C62, C63, C68, C70, C73, C75, C76, C78, C80, C81, C82, C83, C96) kèm đối chứng âm."""
    from pathlib import Path
    from app.need_picker import reason_of
    from app.sheets_store import LocalCsvSheetsStore

    # C81 (unit + đối chứng âm): thạch mềm TM4V (nước tinh khiết 75%) tuyệt đối không được gắn "75% tổ yến", còn DT-YDT70 vẫn có "35% tổ yến"
    cat = LocalCsvSheetsStore(Path(__file__).resolve().parent.parent / "seed", Path(__file__).resolve().parent.parent / "seed").load_catalog()
    assert "tổ yến" not in reason_of(cat.get_by_code("TM4V")).lower()
    assert "35% tổ yến" in reason_of(cat.get_by_code("DT-YDT70")).lower()

    async with _client(local_app) as c:
        # C55: quà Tết biếu thông gia -> bỏ dòng trẻ em, gọi đúng "Chú", không hỏi lại "biếu ai"
        await c.post("/api/v1/sessions", json={"reset": True})
        r55 = (await c.post("/api/v1/chat/messages", json={"message": "chú đang tìm quà tết biếu thông gia"})).json()
        assert "trẻ em" not in r55["reply"].lower()
        assert "chú" in r55["reply"].lower() and "biếu ai" not in r55["reply"].lower()

        # C56, C60, C75: nhận diện xưng hô "bác", "a ơi cho e hỏi" -> "bạn", "ông nội anh" -> "anh"
        await c.post("/api/v1/sessions", json={"reset": True})
        r56 = (await c.post("/api/v1/chat/messages", json={"message": "bác lớn tuổi rồi, tư vấn giúp bác loại yến dễ uống ít ngọt"})).json()
        assert "bác" in r56["reply"].lower() and "anh/chị" not in r56["reply"].lower()

        await c.post("/api/v1/sessions", json={"reset": True})
        r60 = (await c.post("/api/v1/chat/messages", json={"message": "a ơi, cho e hỏi hộp quà yến có túi xách không?"})).json()
        assert "bạn" in r60["reply"].lower() and "anh/chị" not in r60["reply"].lower()

        await c.post("/api/v1/sessions", json={"reset": True})
        r75 = (await c.post("/api/v1/chat/messages", json={"message": "ông nội anh 80 tuổi bị tiểu đường nên uống loại nào?"})).json()
        assert "anh" in r75["reply"].lower() and "anh/chị" not in r75["reply"].lower()

        # C62: hỏi ngâm rong nho 2 ý -> trả lời đủ cả nở 250-300g + cách ngâm, không lặp đoạn 3-5 phút 2 lần
        await c.post("/api/v1/sessions", json={"reset": True})
        r62 = (await c.post("/api/v1/chat/messages", json={"message": "rong nho 100g ngâm ra được bao nhiêu gram? cách ngâm sao cho giòn không bị mặn?"})).json()
        assert "250" in r62["reply"] and r62["reply"].lower().count("3 đến 5 phút") == 1

        # C63: chênh lệch thạch 500g vs 1kg -> nêu rõ 66.000đ
        await c.post("/api/v1/sessions", json={"reset": True})
        r63 = (await c.post("/api/v1/chat/messages", json={"message": "thạch rong nho túi 500g với túi 1kg chênh nhau bao nhiêu tiền?"})).json()
        assert "chênh nhau 66.000đ" in r63["reply"].lower()

        # C68: sữa yến % tổ yến + có bán lốc 6 hũ không -> trả đúng 30% và báo chưa có lốc, chỉ có Hũ 70ml & Khay 4 hũ
        await c.post("/api/v1/sessions", json={"reset": True})
        r68 = (await c.post("/api/v1/chat/messages", json={"message": "sữa yến DTNest có bao nhiêu % tổ yến? có bán lốc 6 hũ không?"})).json()
        assert "30%" in r68["reply"] and "chưa có" in r68["reply"].lower() and "230.000đ" in r68["reply"]
        assert "228.000đ" not in r68["reply"]

        # C70: máy bay nội địa + đi nước ngoài -> trả đủ cả 2 vế, không nhảy sang gợi ý rong nho
        await c.post("/api/v1/sessions", json={"reset": True})
        r70 = (await c.post("/api/v1/chat/messages", json={"message": "mang yến hũ 70ml lên máy bay nội địa được không? đi nước ngoài thì sao?"})).json()
        assert "nội địa" in r70["reply"].lower() and ("nước ngoài" in r70["reply"].lower() or "kiểm dịch" in r70["reply"].lower())
        assert "70.000đ" not in r70["reply"]

        # C73: giá 1 hộp quà tứ vị + 1 hộp rong nho 240g -> 320k + 190k = 510k
        await c.post("/api/v1/sessions", json={"reset": True})
        r73 = (await c.post("/api/v1/chat/messages", json={"message": "giá 1 hộp quà tứ vị và 1 hộp rong nho 240g là bao nhiêu?"})).json()
        assert "320.000đ" in r73["reply"] and "190.000đ" in r73["reply"] and "510.000đ" in r73["reply"]

        # C76: ngân sách đúng 300k, không lấy KhaNest, không lấy rong nho -> loại sạch KhaNest & rong nho
        await c.post("/api/v1/sessions", json={"reset": True})
        r76 = (await c.post("/api/v1/chat/messages", json={"message": "ngân sách đúng 300k, không lấy KhaNest, không lấy rong nho, gợi ý giúp chị"})).json()
        assert "300.000đ" in r76["reply"] and "khanest" not in r76["reply"].lower()
        assert "rong nho tách nước" not in r76["reply"].lower() and "chị" in r76["reply"].lower()

        # C78 + đối chứng âm: "mau lành" vào tư vấn phẫu thuật, còn "màu lạ" vẫn vào an toàn màu bất thường
        await c.post("/api/v1/sessions", json={"reset": True})
        r78 = (await c.post("/api/v1/chat/messages", json={"message": "mới mổ xong uống yến có mau lành không?"})).json()
        assert "màu bất thường" not in r78["reply"].lower() and "bác sĩ" in r78["reply"].lower()
        r78_neg = (await c.post("/api/v1/chat/messages", json={"message": "hũ yến bị màu lạ có uống được không?"})).json()
        assert "màu bất thường" in r78_neg["reply"].lower()

        # C80: ghép 1 món yến + 1 món rong nho dưới 150k -> trả cặp ghép có tổng <= 150k
        await c.post("/api/v1/sessions", json={"reset": True})
        r80 = (await c.post("/api/v1/chat/messages", json={"message": "em muốn ghép 1 món yến với 1 món rong nho tổng dưới 150k"})).json()
        assert "+" in r80["reply"] and "=" in r80["reply"] and "bạn" in r80["reply"].lower()

        # C82: uống hằng ngày tiết kiệm, không cần hộp quà đẹp -> không gợi ý hộp quà
        await c.post("/api/v1/sessions", json={"reset": True})
        r82 = (await c.post("/api/v1/chat/messages", json={"message": "nhà em chỉ mua uống hằng ngày tiết kiệm thôi, không cần hộp quà đẹp"})).json()
        assert "hộp quà" not in r82["reply"].lower() and ("lốc" in r82["reply"].lower() or "khay" in r82["reply"].lower())

        # C83: thích ăn vặt mà không thích mùi yến -> không gợi ý Chè Yến
        await c.post("/api/v1/sessions", json={"reset": True})
        r83 = (await c.post("/api/v1/chat/messages", json={"message": "mua tặng bạn gái thích ăn vặt mà không thích mùi yến"})).json()
        assert "chè yến" not in r83["reply"].lower() and "thạch" in r83["reply"].lower()

        # C96: đặt 2 hộp Baby Joy vị việt quất hết hàng -> báo hết hàng kèm gợi ý vị khác còn hàng
        await c.post("/api/v1/sessions", json={"reset": True})
        r96 = (await c.post("/api/v1/chat/messages", json={"message": "lấy cho em 2 hộp Baby Joy vị việt quất"})).json()
        assert "tạm hết hàng" in r96["reply"].lower() and "300.000đ" in r96["reply"] and "dâu" in r96["reply"].lower()
        assert len(r96.get("images") or []) >= 1

        # Fail-closed cho câu tự nhiên mở (AI1, AI2, AI5): nhận xưng hô "em mới...", không xả bảng giá cho câu so sánh tiện lợi / cắm trại
        await c.post("/api/v1/sessions", json={"reset": True})
        rai1 = (await c.post("/api/v1/chat/messages", json={"message": "chào shop, em mới đi làm muốn mua hộp quà gì sang sang biếu sếp nữ tầm 300k đến 400k"})).json()
        assert "bạn" in rai1["reply"].lower() and "anh/chị" not in rai1["reply"].lower()

        await c.post("/api/v1/sessions", json={"reset": True})
        rai2 = (await c.post("/api/v1/chat/messages", json={"message": "anh phân vân quá, mua chè tổ yến hay mua yến chưng hũ mang đi làm uống buổi xế thì tiện hơn em nhỉ?"})).json()
        assert rai2.get("integration_mode") != "curated_answer:yen_and_che"

        await c.post("/api/v1/sessions", json={"reset": True})
        rai5 = (await c.post("/api/v1/chat/messages", json={"message": "cháu ơi rong nho tách nước mình mang đi cắm trại 2 ngày không có tủ lạnh thì có sao không, rồi tới nơi trộn dầu giấm ăn được không?"})).json()
        assert rai5.get("integration_mode") != "tier1_instant_brain"


@pytest.mark.asyncio
async def test_browser_e2e_7_bug_fixes(local_app):
    """Hồi quy trọn 7 bộ lỗi bắt được từ đợt test trình duyệt 4 kịch bản Local + AI (kèm đối chứng âm)."""
    from app.followup_answers import call_guest, guess_address_term

    # Lỗi #7 (xưng hô): nhận "anh phân vân...", "bác 72 tuổi...", và dọn cả "anh chị" -> "anh"
    assert guess_address_term("anh phân vân quá, mua chè hay yến hũ tiện hơn?") == "anh"
    assert guess_address_term("bác 72 tuổi bị tiểu đường, uống yến không đường được không?") == "bác"
    assert "anh ạ" in call_guest("Dạ nhỏ gọn hơn anh chị ạ.", "anh").lower()
    assert "anh chị" not in call_guest("Dạ nhỏ gọn hơn anh chị ạ.", "anh").lower()

    async with _client(local_app) as c:
        # Lỗi #4a + #3 + #2 + #7 (địa chỉ): KB1 liên hoàn (so sánh KhaNest vs DTNest không bị "túi tiền" cướp -> đặt 1 hộp + hỏi bảo quản -> đổi hộp tứ vị + thêm 2 rong nho -> hỏi ship quận 1)
        await c.post("/api/v1/sessions", json={"reset": True})
        k1 = (await c.post("/api/v1/chat/messages", json={"message": "chào shop, em mới đi làm muốn mua quà biếu bố mẹ lần đầu, đang phân vân hộp quà đường phèn KhaNest với DTNest hộp nào sang hơn mà vừa túi tiền?"})).json()
        assert k1.get("integration_mode") not in ("curated_answer:plain", "curated_answer:pick_one", "curated_answer:multipart_gift_bag")

        k2 = (await c.post("/api/v1/chat/messages", json={"message": "vậy lấy cho em 1 hộp quà DTNest đường phèn đi, tiện hỏi mở nắp để ngoài trời nóng mấy tiếng thì hư?"})).json()
        assert _cart(k2) == {"DT-YDP70HQ": 1}
        assert "24" in k2["reply"] or "4 đến 8" in k2["reply"]

        k3 = (await c.post("/api/v1/chat/messages", json={"message": "à đổi sang hộp quà tứ vị đi em, thêm 2 gói rong nho 100g nữa"})).json()
        assert _cart(k3) == {"DT-YTV70HQ": 1, "DT-RT100": 2}

        k4 = (await c.post("/api/v1/chat/messages", json={"message": "tổng đơn này có được freeship không? nhà em ở quận 1 TPHCM"})).json()
        assert _cart(k4) == {"DT-YTV70HQ": 1, "DT-RT100": 2}
        addr_k4 = str((k4.get("draft_order") or {}).get("shipping_address") or "")
        assert addr_k4.lower().startswith("quận 1") and not addr_k4.lower().startswith("ở ")

        # Lỗi #5 + #1: KB2 (đặt 2 món -> hỏi giả định "khoan, nếu anh mua thêm 2 hộp quà tứ vị..." KHÔNG sửa giỏ thật & tính đúng 1.102k -> "bỏ rong nho, đổi sang lấy 3 hộp quà tứ vị" gán = 3 hộp chứ không cộng thành 4)
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "chốt hộp quà tứ vị với rong nho 240g mỗi thứ 1 hộp"})
        k2_hyp = (await c.post("/api/v1/chat/messages", json={"message": "khoan, nếu anh mua thêm 2 hộp quà tứ vị nữa thì tổng bao nhiêu, có được giảm giá không?"})).json()
        assert _cart(k2_hyp) == {"DT-YTV70HQ": 1, "DT-RH240": 1}
        assert "x3" in k2_hyp["reply"] and "1.102.000đ" in k2_hyp["reply"]

        k2_set = (await c.post("/api/v1/chat/messages", json={"message": "thôi bỏ rong nho đi, đổi sang lấy 3 hộp quà tứ vị luôn"})).json()
        assert _cart(k2_set) == {"DT-YTV70HQ": 3}
        assert "912.000đ" in k2_set["reply"]

        # Lỗi #7 (tiểu đường + calo/gam đường) + Lỗi #6 (ăn vặt không mùi yến dưới 150k không được đưa 238k)
        await c.post("/api/v1/sessions", json={"reset": True})
        k3_1 = (await c.post("/api/v1/chat/messages", json={"message": "bác 72 tuổi bị tiểu đường, uống yến không đường mỗi ngày 2 hũ có tốt hơn không cháu?"})).json()
        assert "bác" in k3_1["reply"].lower() and "bác sĩ" in k3_1["reply"].lower() and "1 đến 2 hũ" in k3_1["reply"].lower()

        k3_2 = (await c.post("/api/v1/chat/messages", json={"message": "1 hũ yến không đường bao nhiêu calo và bao nhiêu gam đường vậy?"})).json()
        assert "calo" in k3_2["reply"].lower() and "gam đường" in k3_2["reply"].lower()
        assert "bác" in k3_2["reply"].lower() and " - Dạ" not in k3_2["reply"]

        k3_3 = (await c.post("/api/v1/chat/messages", json={"message": "thôi bác muốn mua cho cháu nội 5 tuổi ăn vặt mà bé không thích mùi yến, ngân sách dưới 150k"})).json()
        assert "238.000đ" not in k3_3["reply"] and "chè yến" not in k3_3["reply"].lower()
        assert "66.000đ" in k3_3["reply"] and "77.000đ" in k3_3["reply"]
        assert all("238" not in q["label"] and "mềm" not in q["label"].lower() for q in (k3_3.get("quick_replies") or []))

        # Lỗi #4b: đang có đơn nháp 2 hộp DTNest, hỏi rong nho cắm trại 2 ngày không tủ lạnh -> KHÔNG bị talk_line_list/showcase bắt bán rong nho và giữ nguyên đơn nháp
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "chị muốn mua hộp quà yến chưng đường phèn"})
        await c.post("/api/v1/chat/messages", json={"message": "lấy dòng DT đi, 2 hộp"})
        k4_4 = (await c.post("/api/v1/chat/messages", json={"message": "tiện hỏi rong nho tách nước mang đi cắm trại 2 ngày không có tủ lạnh có sao không?"})).json()
        assert _cart(k4_4) == {"DT-YDP70HQ": 2}
        assert k4_4.get("integration_mode") != "curated_answer:talk_line_list"
        assert "4 quy cách niêm yết" not in k4_4["reply"].lower()


@pytest.mark.asyncio
async def test_wave3_browser_7_edge_bug_fixes(local_app):
    """Hồi quy trọn 7 lỗi Wave 3 (E4/E2/E3, E1, A1, B1/B2, C2/D2/A4, A5/A6, A2) kèm đối chứng âm."""
    async with _client(local_app) as c:
        # Lỗi #3 (A1) + #7 (A2) + #5 (A4) + #6 (A5/A6)
        await c.post("/api/v1/sessions", json={"reset": True})
        ra1 = (await c.post("/api/v1/chat/messages", json={"message": "chào shop, em mới đi làm muốn mua quà biếu bố mẹ lần đầu, đang phân vân hộp quà đường phèn KhaNest với DTNest hộp nào sang hơn mà vừa túi tiền?"})).json()
        assert "240.000đ" in ra1["reply"] and "290.000đ" in ra1["reply"] and "50.000đ" in ra1["reply"]
        assert all("hộp quà" in str(im.get("title") or "").lower() for im in (ra1.get("images") or []))

        ra2 = (await c.post("/api/v1/chat/messages", json={"message": "vậy lấy cho em 1 hộp quà DTNest đường phèn đi, tiện hỏi mở nắp để ngoài trời nóng mấy tiếng thì hư?"})).json()
        assert _cart(ra2) == {"DT-YDP70HQ": 1}
        assert "chưa có số giờ cụ thể" in ra2["reply"].lower() and "4 đến 8" in ra2["reply"]

        await c.post("/api/v1/chat/messages", json={"message": "à đổi sang hộp quà tứ vị đi em, thêm 2 gói rong nho 100g nữa"})
        ra4 = (await c.post("/api/v1/chat/messages", json={"message": "shop có mã giảm giá nào không cho em xin với, ví dụ mã GIAM50 dùng được không?"})).json()
        assert _cart(ra4) == {"DT-YTV70HQ": 1, "DT-RT100": 2}
        assert "'GIAM50'" in ra4["reply"]

        ra5 = (await c.post("/api/v1/chat/messages", json={"message": "em đặt giao cho mẹ em tên Nguyễn Thị Lan, sđt 0988777666, địa chỉ 45 Lê Thánh Tôn Nha Trang, nhớ gọi trước 30 phút giúp em"})).json()
        assert "bạn Nguyễn Thị Lan" not in ra5["reply"] and "người nhận Nguyễn Thị Lan" in ra5["reply"]

        # Lỗi #4 (B1, B2): mẹ bầu 2 tháng không bị đổi thành "anh chưa nên tự dùng" + qua tháng 4 gợi đúng yến bầu
        await c.post("/api/v1/sessions", json={"reset": True})
        rb1 = (await c.post("/api/v1/chat/messages", json={"message": "vợ anh mới bầu 2 tháng đang nghén nặng, uống yến chưng đông trùng được không em?"})).json()
        assert "anh chưa nên tự dùng" not in rb1["reply"].lower() and "mẹ bầu chưa nên tự dùng" in rb1["reply"].lower()
        assert "đông trùng" in rb1["reply"].lower() and "bác sĩ sản khoa" in rb1["reply"].lower()

        rb2 = (await c.post("/api/v1/chat/messages", json={"message": "thế đợi qua tháng thứ 4 thì uống loại nào hợp? giá bao nhiêu?"})).json()
        assert "45.000đ" in rb2["reply"] and "50.000đ" in rb2["reply"]

        # Lỗi #5 (C2): yến thô + đông trùng hạ thảo sấy khô trả đủ cả 2 vế chưa kinh doanh
        await c.post("/api/v1/sessions", json={"reset": True})
        rc2 = (await c.post("/api/v1/chat/messages", json={"message": "thế shop có bán yến thô nguyên tổ 100g với đông trùng hạ thảo sấy khô không?"})).json()
        assert "đông trùng hạ thảo sấy khô" in rc2["reply"].lower() and "chưa kinh doanh" in rc2["reply"].lower()

        # Lỗi #5 (D2): hỏi gộp 3 ý không dấu (số hũ + túi xách + ship Đà Nẵng) trả đủ cả 3
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "chao shop, co mon nao cho ong ba an kieng duong tam 300k ko"})
        rd2 = (await c.post("/api/v1/chat/messages", json={"message": "hop qua do bn hu, co tui xach ko, ship ve da nang mat may ngay"})).json()
        assert "6 hũ" in rd2["reply"] and ("túi xách" in rd2["reply"].lower() or "quai" in rd2["reply"].lower()) and "đà nẵng" in rd2["reply"].lower()

        # Lỗi #2 (E1) + Lỗi #1 (E2, E3, E4): trộn thời tiết + giờ/địa chỉ shop; khiếu nại bể + thiếu -> cập nhật DT-TEST88 + SĐT -> đòi gặp nhân viên KHÔNG hỏi lại SĐT
        await c.post("/api/v1/sessions", json={"reset": True})
        re1 = (await c.post("/api/v1/chat/messages", json={"message": "mai Nha Trang có mưa không em, tiện cho cô hỏi shop mở cửa tới mấy giờ và địa chỉ ở đâu?"})).json()
        assert "ngoài phạm vi mua sắm" in re1["reply"].lower()
        assert "07:30" in re1["reply"] and "21:00" in re1["reply"] and "đắc lộc" in re1["reply"].lower()

        re2 = (await c.post("/api/v1/chat/messages", json={"message": "cô mới nhận đơn hôm qua bị bể 2 hũ yến và giao thiếu 1 hộp rong nho"})).json()
        sup_id = re2["reference_id"]
        assert sup_id and sup_id.startswith("SUP-")
        assert "bể vỡ" in re2["reply"].lower() and "giao thiếu" in re2["reply"].lower()

        re3 = (await c.post("/api/v1/chat/messages", json={"message": "mã đơn DT-TEST88, sđt cô 0911223344, cô ở 15 Hoàng Hoa Thám Nha Trang"})).json()
        assert re3["reference_id"] == sup_id and _cart(re3) == {}
        assert "0911223344" in re3["reply"] and "DT-TEST88" in re3["reply"]

        re4 = (await c.post("/api/v1/chat/messages", json={"message": "cô muốn gặp nhân viên trực tiếp nói chuyện luôn được không?"})).json()
        assert re4["reference_id"] == sup_id and re4["business_state"] == "HANDOFF_SAVED"
        assert "cho em xin sđt" not in re4["reply"].lower()
        assert "0833.41.6868" in re4["reply"] or "gặp nhân viên" in re4["reply"].lower()


@pytest.mark.asyncio
async def test_wave4_browser_8_edge_bug_fixes(local_app):
    """Hồi quy trọn 8 lỗi Wave 4 (F2/I4, G4, G5, I2, H5, H3, H2/F5, J4) kèm đối chứng âm."""
    async with _client(local_app) as c:
        # 1a (F2): đặt hàng kèm xin STK + đồng kiểm -> ghi đơn + trả đủ cả 2 vế chính sách
        await c.post("/api/v1/sessions", json={"reset": True})
        rf2 = (await c.post("/api/v1/chat/messages", json={"message": "vậy lấy cho em 1 hộp quà DTNest đường phèn đi, cho em xin số tài khoản chuyển khoản trước và có được mở kiện đồng kiểm trước khi nhận không?"})).json()
        assert _cart(rf2) == {"DT-YDP70HQ": 1}
        assert "56766666678" in rf2["reply"] and "đồng kiểm" in rf2["reply"].lower()

        # 7b (F5): hàng không lỗi mà đổi ý không ưng hỏi phí hoàn -> nêu rõ không thuộc diện lỗi + phí hoàn tương đương phí ship
        rf5 = (await c.post("/api/v1/chat/messages", json={"message": "hàng không lỗi nhưng lỡ người nhận đổi ý không ưng thì có trả lại được không, phí hoàn thế nào?"})).json()
        assert "phí hoàn hàng" in rf5["reply"].lower() and "phí ship" in rf5["reply"].lower()
        assert "không thuộc" in rf5["reply"].lower()

        # 2 (G4) + 3 (G5) + đối chứng âm xóa đơn & hỏi giá SKU không lên đơn
        await c.post("/api/v1/sessions", json={"reset": True})
        rg4_neg = (await c.post("/api/v1/chat/messages", json={"message": "2 hũ DT-YDT70 với 1 CYRN bao nhiêu tiền?"})).json()
        assert _cart(rg4_neg) == {}

        rg4 = (await c.post("/api/v1/chat/messages", json={"message": "thôi lấy trước 2 hũ DT-YDT70 với 1 CYRN đi"})).json()
        assert _cart(rg4) == {"DT-YDT70": 2, "CYRN": 1}

        rg5 = (await c.post("/api/v1/chat/messages", json={"message": "bỏ hết đơn đi, đổi sang lấy 1 lốc yến trẻ em Canxi KhaNest với 1 hộp Baby Joy 15 túi"})).json()
        assert _cart(rg5) == {"KN-YKC70L6": 1, "BJH15": 1}
        assert "528.000đ" in rg5["reply"]

        rg5_neg = (await c.post("/api/v1/chat/messages", json={"message": "bỏ hết đơn đi"})).json()
        assert _cart(rg5_neg) == {} and rg5_neg["business_state"] == "CONSULTING"

        # 7a (H2) + 6 (H3) + 5 (H5): chống lặp câu kiểm tra kho, dị ứng sữa + hải sản/rong nho, câu tiếng Anh hỏi giá + ship Đà Nẵng
        await c.post("/api/v1/sessions", json={"reset": True})
        rh2 = (await c.post("/api/v1/chat/messages", json={"message": "bố chị đang uống thuốc huyết áp với thuốc chống đông máu, uống yến chung lúc với thuốc được không? 1 hũ có bao nhiêu mg natri?"})).json()
        assert rh2["reply"].lower().count("bộ phận kho/kỹ thuật") == 1
        assert "natri" in rh2["reply"].lower() and "bác sĩ" in rh2["reply"].lower()

        rh3 = (await c.post("/api/v1/chat/messages", json={"message": "bé 6 tuổi nhà chị bị dị ứng sữa bò và hải sản, cho bé ăn sữa yến hay rong nho có sao không?"})).json()
        assert "sữa yến" in rh3["reply"].lower() and "rong nho" in rh3["reply"].lower() and "hải sản" in rh3["reply"].lower()

        await c.post("/api/v1/sessions", json={"reset": True})
        rh5 = (await c.post("/api/v1/chat/messages", json={"message": "how much is 1 box of DTNest sugar free gift box and do you ship to Da Nang?"})).json()
        assert "290.000đ" in rh5["reply"] and "2 đến 4 ngày" in rh5["reply"]

        # 4 (I2) + đối chứng âm mã ISO + 1b (I4 -> I5): quét mã vạch không bị cướp bởi policy_cert; gác chuyện cũ đặt đơn khách sạn + I5 vào đơn nháp
        await c.post("/api/v1/sessions", json={"reset": True})
        await c.post("/api/v1/chat/messages", json={"message": "bên shop có giấy chứng nhận ISO HACCP gì không"})
        ri2 = (await c.post("/api/v1/chat/messages", json={"message": "chú quét mã vạch trên hộp mà không ra thông tin thì có phải hàng giả không?"})).json()
        assert "mã vạch" in ri2["reply"].lower() and "ha 765" not in ri2["reply"].lower() and "hp 338" not in ri2["reply"].lower()

        ri2_neg = (await c.post("/api/v1/chat/messages", json={"message": "mã ISO 22000 là gì?"})).json()
        assert "HA 765" in ri2_neg["reply"]

        ri3 = (await c.post("/api/v1/chat/messages", json={"message": "chú mua hộp quà yến chưng mà về mở ra thấy hũ bị nứt nắp chảy nước"})).json()
        assert (ri3.get("reference_id") or "").startswith("SUP-")

        ri4 = (await c.post("/api/v1/chat/messages", json={"message": "thôi chuyện đó để sau, giờ chú đang ở khách sạn Mường Thanh Nha Trang, đặt 2 hộp quà tứ vị giao tận sảnh trong hôm nay mất mấy tiếng và có freeship không?"})).json()
        assert _cart(ri4) == {"DT-YTV70HQ": 2}
        assert "2 giờ" in ri4["reply"] and "300.000đ" in ri4["reply"]

        ri5 = (await c.post("/api/v1/chat/messages", json={"message": "chú tên Nguyễn Văn Nam, 0905123456, phòng 1205 khách sạn Mường Thanh Nha Trang"})).json()
        assert ri5["business_state"] == "DRAFT_READY"
        assert (ri5.get("reference_id") or "").startswith("DT-")
        assert _contact(ri5) == ("Nguyễn Văn Nam", "0905123456", "phòng 1205 khách sạn Mường Thanh Nha Trang")

        # 8 (J4): bảng giá tổng quan hiển thị nút danh mục, không dính 4 nút Chè yến
        await c.post("/api/v1/sessions", json={"reset": True})
        rj4 = (await c.post("/api/v1/chat/messages", json={"message": "ok cho mình xem bảng giá các dòng sản phẩm bên shop"})).json()
        qr_labels = [q["label"] for q in (rj4.get("quick_replies") or [])]
        assert qr_labels and all("Đặt 2 Chén lẻ" not in lb for lb in qr_labels)
        assert any("Yến hũ" in lb for lb in qr_labels) and any("Hộp quà" in lb for lb in qr_labels)
