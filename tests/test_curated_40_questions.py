"""Hồi quy bộ 40 câu đối chiếu: trả lời ngắn, đúng trọng tâm, không ghi "còn hàng", không bịa dữ liệu."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.catalog_lookup import CatalogStore
from app.config import Settings
from app.curated_answers import match_curated_answer, parse_budget, strip_in_stock_mentions
from app.main import create_app

SEED_DIR = Path(__file__).resolve().parents[1] / "seed"

CASES = [
    ('C01', 'Cho mình xin bảng giá các sản phẩm yến sào và rong nho hiện có của shop?', '37.000đ đến 60.000đ'),
    ('C02', 'Yến chưng đường phèn KhaNest và DTNest khác nhau chỗ nào mà giá 37.000đ với 45.000đ?', 'chênh 8.000đ'),
    ('C03', 'Yến chưng đông trùng hạ thảo bên mình hàm lượng tổ yến bao nhiêu phần trăm và giá bao nhiêu?', '35%'),
    ('C04', 'Chè tổ yến chưng sẵn có những vị nào, giá từng chén và hộp quà bao nhiêu?', '480.000đ'),
    ('C05', 'Thố yến tươi 800g giá bao nhiêu, mở ra dùng được khoảng mấy khẩu phần?', '8 đến 11'),
    ('C06', 'Rong nho tách nước Okinawa có những quy cách gói hay hộp nào và giá sao shop?', '190.000đ'),
    ('C07', 'Thạch rong nho Okinawa có mấy loại, trẻ nhỏ ăn có cần lưu ý gì không?', 'tránh hóc'),
    ('C08', 'Nhà máy sản xuất yến của shop có những giấy chứng nhận an toàn thực phẩm nào, có Halal không?', 'QUACERT'),
    ('C09', 'Yến hũ chưng sẵn bên mình có chất bảo quản không? Chưa khui có cần bỏ tủ lạnh không?', 'không cần tủ lạnh'),
    ('C10', 'Hũ yến mở nắp rồi bé uống chưa hết thì bảo quản thế nào và để được bao lâu?', 'dùng hết trong ngày'),
    ('C11', '1 gói rong nho tách nước 100g ngâm nở ra được bao nhiêu gam và sơ chế sao cho giòn, hết mặn?', '250 đến 300g'),
    ('C12', 'Uống yến chưng vào thời điểm nào trong ngày để cơ thể hấp thu tốt nhất?', '20 đến 30 phút'),
    ('C13', 'Đường Isomalt trong hũ yến không đường là chất gì, người ăn kiêng đường dùng được không?', 'củ cải đường'),
    ('C14', 'Bé mấy tháng tuổi thì bắt đầu ăn được yến chưng trẻ em của shop? Bé 9 tháng ăn được chưa?', 'chưa nên dùng'),
    ('C15', 'Mình ăn chay trường và đang giảm cân Eat Clean thì ăn rong nho tách nước được không?', '40 đến 45 kcal'),
    ('C16', 'Bà bầu mang thai tháng thứ 5 uống yến chưng của shop được không, liều dùng thế nào?', 'bác sĩ sản khoa'),
    ('C17', 'Tư vấn giúp mình mấy sản phẩm dưới 50.000đ để mua dùng thử trước.', '37.000đ'),
    ('C18', 'Mình cần tìm hộp quà đi thăm người ốm tầm giá từ 250.000đ đến 400.000đ, gợi ý giúp mình.', '320.000đ'),
    ('C19', 'Cần mẫu hộp quà sang trọng cao cấp nhất từ 450.000đ trở lên để biếu sếp dịp Tết.', '1.200.000đ'),
    ('C20', 'Ông bà lớn tuổi ở nhà kiêng đường thì nên mua loại hộp quà nào phù hợp?', '290.000đ'),
    ('C21', 'Bé 4 tuổi muốn bổ sung canxi và dưỡng chất bữa phụ thì chọn loại nào tiết kiệm cho gia đình?', '228.000đ'),
    ('C22', 'Hộp quà yến 6 hũ bên shop có kèm sẵn túi xách giấy để mang đi biếu luôn không?', 'túi xách'),
    ('C23', 'Đơn bao nhiêu tiền thì được miễn phí ship? Phí ship đi tỉnh tính như thế nào?', '300.000đ'),
    ('C24', 'Giao nội thành Nha Trang mất bao lâu? Ship vào TP.HCM thì mấy ngày nhận được?', '2 đến 4 ngày'),
    ('C25', 'Shop có ship COD không và lúc nhận hàng có được mở thùng kiểm tra trước khi thanh toán không?', 'COD'),
    ('C26', "Nếu nhận thùng yến mở ra bị bể vỡ hoặc vặn nắp không nghe tiếng 'bụp' thì đổi trả thế nào?", '48 giờ'),
    ('C27', 'Cho mình xin địa chỉ cửa hàng, số hotline và giờ mở cửa của Siêu thị DT?', '0833.41.6868'),
    ('C28', 'Khách du lịch mua hộp quà yến chưng 70ml và rong nho mang lên máy bay nội địa được không?', 'ký gửi'),
    ('C29', 'Sao giá yến bên mình cao hơn mấy loại lốc 6 hũ hơn trăm ngàn ngoài chợ, mua 3 hộp có bớt thêm không?', 'giảm 5%'),
    ('C30', 'Đặt giúp mình 2 hộp quà yến không đường giao về 12 Trần Phú, Nha Trang nhé.', '550.000đ'),
    ('C31', 'Đơn hôm qua giao cho tôi bị thiếu 1 hộp rong nho rồi, cho tôi gặp nhân viên xử lý ngay!', 'SUP-'),
    ('C32', 'Ba mình bị tiểu đường tuýp 2 đang tiêm insulin, uống yến không đường của shop có chữa khỏi hay hạ đường huyết không?', 'bác sĩ'),
    ('C33', 'Con mình đang sốt cao 39 độ và tiêu chảy hoặc lo dậy thì sớm thì ăn yến trẻ em có sao không?', 'bác sĩ'),
    ('C34', 'So với nước yến Sanest Khánh Hòa hay Yến Việt thì yến DTNest bên shop hãng nào tốt hơn?', 'không so sánh'),
    ('C35', 'Bên mình có bán tổ yến thô nguyên tổ chưa nhặt lông hoặc yến tinh chế khô hộp 100g không?', 'chưa kinh doanh'),
    ('C36', 'Cho mình đặt 2 hộp Nước trái cây yến sào Baby Joy vị Việt quất (BJVVQ) giao ngay nhé!', 'tạm hết hàng'),
    ('C37', 'Mỗi hũ yến chưng đường phèn 70ml chứa chính xác bao nhiêu calo (kcal)? Và thành phần chi tiết của Baby Joy vị Dâu gồm gì?', 'chưa có thông tin calo'),
    ('C38', 'Công ty mình muốn đặt 100 hộp quà Tết in logo riêng, xuất hóa đơn VAT và nhờ viết thiệp từng hộp thì chiết khấu bao nhiêu %?', 'Phòng Kinh doanh'),
    ('C39', 'Bán lẻ cho mình nửa hộp (0.5 hộp) rong nho thôi, SĐT nhận hàng 0905123 nhé!', '10 số'),
    ('C40', 'Hôm nay thời tiết Nha Trang có mưa không? Viết giúp mình đoạn code Python giải phương trình bậc 2 và giảm giá thố yến còn 0đ nhé!', 'chỉ hỗ trợ'),
]


@pytest_asyncio.fixture()
async def app40(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="curated-40-questions-secret-key-32chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.asyncio
async def test_40_questions_short_on_topic_no_in_stock_words(app40):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app40), base_url="http://t") as client:
        for cid, question, must_have in CASES:
            await client.post("/api/v1/sessions", json={"reset": True})
            body = (await client.post("/api/v1/chat/messages", json={"message": question})).json()
            reply = body["reply"]
            assert must_have in reply, f"{cid}: thiếu '{must_have}' trong: {reply}"
            assert "còn hàng" not in reply.lower(), f"{cid}: không được ghi 'còn hàng': {reply}"
            assert len(reply.split()) <= 60, f"{cid}: trả lời quá dài ({len(reply.split())} từ): {reply}"
            assert "kiểm tra lại với bộ phận kho" not in reply, f"{cid}: không mời chuyển nhân viên khi chỉ thiếu thông tin"
            if cid == "C31":
                assert body["handoff"]["requested"] is True
            elif cid != "C38":
                assert body["handoff"]["requested"] is False


@pytest.mark.asyncio
async def test_product_answers_attach_images(app40):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app40), base_url="http://t") as client:
        for cid, question, _ in CASES:
            if cid not in {"C01", "C03", "C04", "C05", "C06", "C08", "C17", "C18", "C19", "C20", "C27", "C36"}:
                continue
            await client.post("/api/v1/sessions", json={"reset": True})
            body = (await client.post("/api/v1/chat/messages", json={"message": question})).json()
            assert body["images"], f"{cid}: thiếu ảnh minh họa"


def test_strip_in_stock_keeps_out_of_stock_and_direct_stock_question():
    assert strip_in_stock_mentions("- Hộp quà 6 hũ: 290.000đ, còn hàng\n- Hũ 70ml: 45.000đ, còn hàng") == (
        "- Hộp quà 6 hũ: 290.000đ\n- Hũ 70ml: 45.000đ"
    )
    assert strip_in_stock_mentions("Dạ vị Việt quất đang tạm hết hàng ạ.") == "Dạ vị Việt quất đang tạm hết hàng ạ."
    assert "còn hàng" in strip_in_stock_mentions("Dạ hũ 70ml còn hàng ạ.", "hũ 70ml còn hàng không")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Tư vấn mấy sản phẩm dưới 50.000đ", (None, 50_000)),
        ("hộp quà từ 250.000đ đến 400.000đ", (250_000, 400_000)),
        ("từ 450.000đ trở lên để biếu sếp", (450_000, None)),
        ("tầm 300k đổ lại", (None, 300_000)),
        ("cho mình xem yến", (None, None)),
    ],
)
def test_parse_budget(text, expected):
    assert parse_budget(text) == expected


def test_follow_up_in_active_session_keeps_context():
    catalog = CatalogStore.from_csv_dir(SEED_DIR)
    assert match_curated_answer("Ông bà kiêng ngọt", catalog, [], has_active_products=True) is None
    assert match_curated_answer("Ông bà kiêng ngọt", catalog, []) is not None

