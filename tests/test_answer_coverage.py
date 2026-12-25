"""Câu trả lời viết sẵn chỉ được dùng khi đáp đủ mọi ý khách hỏi (chạy thật 25/12/2026, luồng 2)."""
import pytest

from app.answer_coverage import asked_aspects, curated_covers_question, missing_aspects


@pytest.mark.parametrize("message,reply,gap", [
    ("Cho chị coi giá mua thử một hũ đường phèn KhaNest, ghi luôn dung tích hũ nhé.", "Dạ mỗi hũ 70ml ạ.", {"price"}),
    ("Dòng KhaNest cho trẻ có canxi, 1 hũ lẽ thì giá và ml sao ạ?", "Dạ mỗi hũ 70ml ạ.", {"price"}),
    ("Khay co đường phèn DTNest với lốc quai xách nhìn đều sáu hũ, shop báo giá riêng giúp mình?",
     "Dạ DTNest - Khay màng co yến chưng đường phèn (6 hũ) giá 254.000đ/khay ạ.", {"price"}),
    ("Nhà chị có bé hai tuổi, hũ yến chưng trẻ em DTNest 70 ml thì mỗi ngày dùng chừng nào theo nhãn vậy?",
     "Dạ có DTNest - Yến chưng dành cho trẻ em 70ml giá 46.000đ/hũ ạ. Mình lấy mấy hũ?", {"dose"}),
    ("Hũ tứ vị DTNest còn niêm phong thì chị để kệ đồ khô được không, hay mua về phải làm lạnh liền?",
     "Dạ có ạ, hàng bên em đóng gói niêm phong, bọc chống sốc. Mình được mở kiện kiểm tra trước khi trả tiền ạ.", {"storage"}),
    ("Hộp thạch mềm Okinawa 4 vị chưa xé giữ ở nơi dưới bao nhiêu độ hả em?",
     "Dạ Okinawa - Thạch mềm rong nho 4 vị (12 gói/Hộp) giá 216.000đ/hộp ạ.", {"storage"}),
    ("Còn hũ DTNest yến chưng trẻ em 70 ml thì phần trăm có bằng hũ nguyên bản không, có thêm những chất gì?",
     "Dạ DTNest - Yến chưng dành cho trẻ em 70ml có 25% tổ yến ạ.", {"ingredients"}),
    ("Hũ DTNest đường phèn 70 ml chưa khui thì hạn tính theo tháng thường khoảng bao lâu shop nhỉ?",
     "Dạ bảo quản nơi khô ráo thoáng mát; sau khi mở nắp giữ lạnh 4-8°C ạ.", {"expiry"}),
])
def test_partial_answers_are_flagged(message, reply, gap):
    assert missing_aspects(message, reply) == gap
    assert not curated_covers_question(message, reply, "plain")


@pytest.mark.parametrize("message,reply", [
    ("giá hũ yến đường phèn DTNest bao nhiêu", "Dạ DTNest - Yến chưng đường phèn 70ml giá 45.000đ/hũ ạ."),
    ("Cho chị coi giá mua thử một hũ đường phèn KhaNest, ghi luôn dung tích hũ nhé.", "Dạ KhaNest - Yến chưng đường phèn 70ml giá 37.000đ/hũ, mỗi hũ 70ml ạ."),
    ("Hộp rong nho Khasea tính theo hộp hay theo gói lẻ, báo mình giá niêm yết", "Dạ Khasea - Rong nho tách nước Khánh Hòa giá 75.000đ/hộp ạ."),
    ("Khay với lốc đường phèn DTNest giá sao", "Dạ khay 6 hũ 254.000đ, lốc 6 hũ 264.000đ ạ."),
    ("hũ yến chưa mở bảo quản thế nào", "Dạ mình bảo quản nơi khô ráo, thoáng mát, tránh ánh nắng ạ."),
    ("hạn sử dụng bao lâu", "Dạ hạn dùng 24 tháng kể từ ngày sản xuất ạ."),
    ("shop ơi", "Dạ em chào anh/chị ạ."),
])
def test_full_answers_pass(message, reply):
    assert curated_covers_question(message, reply, "plain")


def test_complaint_promo_and_missing_data_answers_are_not_checked():
    msg = "hũ mình mua hết hạn rồi, date bao lâu vậy"
    assert curated_covers_question(msg, "Dạ em xin lỗi ạ. Mình gửi ảnh NSX/HSD giúp em nhé.", "flow5_expiry_photo")
    assert curated_covers_question("giá hộp quà bao nhiêu", "Dạ thông tin này em xin phép kiểm tra lại ạ", "plain", "CONSULT_MISSING_FIELD")


def test_ham_luong_is_not_a_reheating_question():
    msg = "Yến chưng đông trùng hạ thảo bên mình hàm lượng tổ yến bao nhiêu phần trăm và giá bao nhiêu?"
    assert asked_aspects(msg) == {"percent", "price"}
    assert "dose" in asked_aspects("chén ngũ vị này hâm nhẹ có được không")


def test_price_complaint_or_haggle_is_not_a_price_question():
    assert "price" not in asked_aspects("Sao giá yến bên mình cao hơn mấy loại lốc 6 hũ ngoài chợ, mua 3 hộp có bớt thêm không?")
    assert "price" in asked_aspects("hộp quà đắt quá, giá bao nhiêu vậy")


def test_six_jars_in_a_box_is_not_a_second_format():
    assert asked_aspects("giá hộp quà DTNest 6 hũ bao nhiêu") == {"price"}
    assert curated_covers_question("giá hộp quà DTNest 6 hũ bao nhiêu", "Dạ hộp quà 6 hũ giá 290.000đ ạ.", "plain")


# ---- Câu viết sẵn nói về món nào thì kèm ảnh món đó (chạy thật 25/12: 35 câu luồng 2 thiếu ảnh) ----
import httpx

from app.config import Settings
from app.main import create_app


@pytest.mark.asyncio
@pytest.mark.parametrize("message,has_images", [
    ("Cho chị coi giá mua thử một hũ đường phèn KhaNest, ghi luôn dung tích hũ nhé.", True),
    ("Khay bó màng yến trẻ em DTNest shop ghi bao nhiêu hũ với bao nhiêu tiền?", True),  # tên trong câu bỏ "(6 hũ)"
    ("Hũ DTNest đường phèn 70 ml chưa khui thì bảo quản sao", True),
    ("mình muốn gặp nhân viên", False),
])
async def test_product_answers_carry_product_photos(tmp_path, message, has_images):
    app = create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="x" * 40, DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "t.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sh"), LOCAL_UPLOADS_DIR=str(tmp_path / "up"), GEMINI_API_KEY="", QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        body = (await client.post("/api/v1/chat/messages", json={"message": message})).json()
    assert bool(body.get("images")) is has_images, body["reply"]
