"""Regression tests for L1-L4 customer reply fixes (Groups 1-5)."""
from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app


def _make_app(tmp_path: Path):
    return create_app(
        Settings(
            _env_file=None,
            ORCHESTRATOR_MODE="local",
            SESSION_SECRET_KEY="x" * 40,
            DATABASE_URL="",
            LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
            LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
            LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
            GEMINI_API_KEY="",
            QWEN_ENABLED=False,
            N8N_WEBHOOK_URL="",
            STAFF_NOTIFY_WEBHOOK_URL="",
            RATE_LIMIT_MAX_REQUESTS=500,
        )
    )


async def _chat(client: httpx.AsyncClient, message: str) -> dict:
    r = await client.post(
        "/api/v1/chat/messages",
        json={"message": message, "client_msg_id": uuid.uuid4().hex[:32]},
    )
    assert r.status_code == 200
    return r.json()


@pytest.mark.asyncio
async def test_group1_allergy_safety_never_pushes_nest(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Yến đông trùng hạ thảo 35% tổ yến giá sao?")
            res = await _chat(cl, "Người từng có tiền sử dị ứng tổ yến thì có uống yến đông trùng hạ thảo 35% được không?")
            low = res["reply"].lower()
            assert "đừng dùng" in low or "không nên" in low
            assert "thích mẫu nào" not in low


@pytest.mark.asyncio
async def test_group1_rong_nho_overnight_soaking_refused(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Rong nho tách nước Okinawa gói zip 100g giá bao nhiêu?")
            res = await _chat(cl, "Mình ngâm cả gói từ tối để qua đêm trong tủ lạnh sáng mai ăn tiếp được không?")
            low = res["reply"].lower()
            assert not low.startswith("dạ được")
            assert "không nên" in low or "30 phút" in low


@pytest.mark.asyncio
async def test_group1_no_false_cart_but_polite_question_order_still_works(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            # 1. Info / comparison / photo / schedule questions must NOT create draft
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Sữa yến trẻ em có những loại nào?")
            r1 = await _chat(cl, "Mua khay màng co 4 hũ sữa yến 230k tiết kiệm được mấy nghìn so với 4 hũ lẻ?")
            assert not (r1.get("draft_order") or {}).get("items")

            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Nước trái cây Baby Joy có mấy vị?")
            r2 = await _chat(cl, "Còn trên bảng dữ liệu vị Dâu BJVD phần thành phần đang ghi thế nào?")
            assert not (r2.get("draft_order") or {}).get("items")
            r2b = await _chat(cl, "Cách uống và bảo quản nước trái cây Baby Joy ngon nhất là gì?")
            assert "Dạ  ạ" not in r2b["reply"]
            assert "lắc" in r2b["reply"].lower()

            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Rong nho Okinawa hộp 5 gói và 12 gói giá sao?")
            r3 = await _chat(cl, "Cho mình xem hình hộp rong nho Okinawa 5 gói 85k và 12 gói 190k nhé")
            assert not (r3.get("draft_order") or {}).get("items")

            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hộp quà yến đông trùng giá bao nhiêu?")
            r4 = await _chat(cl, "Đặt hàng vào tối Chủ nhật thì thứ Hai bên mình giao bình thường chứ?")
            assert not (r4.get("draft_order") or {}).get("items")

            # 2. Polite question-mark order MUST STILL create a draft cart!
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hộp quà yến đường phèn DTNest giá sao?")
            r5 = await _chat(cl, "Cho anh 2 hộp được không?")
            items = (r5.get("draft_order") or {}).get("items") or []
            assert items and items[0]["qty"] == 2


@pytest.mark.asyncio
async def test_group1_no_false_complaints_or_bulk_vat_or_privacy_storage(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})
            r1 = await _chat(cl, "Rong nho tách nước bản chất là thực vật biển thuần chay đúng không shop?")
            assert "VAT" not in r1["reply"] and "Phòng Kinh doanh" not in r1["reply"]

            r2 = await _chat(cl, "Yến trẻ em có phải là thuốc chữa hết hẳn chứng biếng ăn không shop?")
            assert r2["business_state"] != "AWAITING_EXPIRY_PHOTO"

            r3 = await _chat(cl, "Hạn sử dụng hũ yến không đường chưa mở nắp để ở phòng được bao lâu?")
            assert r3["business_state"] != "HANDOFF_SAVED"
            assert "nắp đã hở" not in r3["reply"].lower()

            r4 = await _chat(cl, "Mã DTFOOD10 yêu cầu giá trị đơn hàng tối thiểu từ bao nhiêu mới dùng được?")
            assert r4["business_state"] != "HANDOFF_SAVED"
            assert "giao thiếu" not in r4["reply"].lower()

            r5 = await _chat(cl, "Thông tin họ tên, số điện thoại và địa chỉ đặt hàng của mình được bảo mật thế nào?")
            assert "bảo mật" in r5["reply"].lower()
            assert "ngăn mát" not in r5["reply"].lower()


@pytest.mark.asyncio
async def test_group2_multipart_and_comparisons(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})

            r1 = await _chat(cl, "Mã DT-YDT70HQ giá bao nhiêu và hàm lượng yến mấy %?")
            assert "380.000đ" in r1["reply"] and "35%" in r1["reply"]

            r2 = await _chat(cl, "Mua 1 khay màng co DTNest đường phèn 254k tiết kiệm được bao nhiêu so với 6 hũ lẻ 45k?")
            assert "16.000đ" in r2["reply"]

            r3 = await _chat(cl, "Hộp quà đường phèn KhaNest 240k và DTNest 290k đều có sẵn quai hay túi xách đi biếu chứ?")
            assert "quai" in r3["reply"].lower() or "túi" in r3["reply"].lower()

            r4 = await _chat(cl, "Sản phẩm TPBS Sữa yến dành cho trẻ em của DTNest giá lẻ và giá khay bao nhiêu?")
            assert "60.000đ" in r4["reply"] and "230.000đ" in r4["reply"]

            r5 = await _chat(cl, "Túi lưới thạch thanh 500g và túi lưới 1000g tính theo gam thì giá bằng nhau không?")
            assert "60.000đ" in r5["reply"] and "120.000đ" in r5["reply"]

            r6 = await _chat(cl, "Hộp Okinawa 100g 85k khác Gói zip Okinawa 100g 70k như thế nào?")
            assert "5 gói" in r6["reply"].lower() and "85.000đ" in r6["reply"] and "70.000đ" in r6["reply"]

            r7 = await _chat(cl, "Gói zip rong nho Okinawa 100g giá bao nhiêu và mua mấy gói thì được tặng thêm 1 gói?")
            assert "70.000đ" in r7["reply"] and "4" in r7["reply"]

            r8 = await _chat(cl, "Hũ yến trẻ em DTNest giá mấy tiền và bé 2 tuổi uống liều lượng thế nào?")
            assert "46.000đ" in r8["reply"] and "1/2" in r8["reply"]

            r9 = await _chat(cl, "Sữa yến trẻ em DTNest giá hũ lẻ với khay 4 hũ bao nhiêu và có chứa bột sữa không?")
            assert "60.000đ" in r9["reply"] and "230.000đ" in r9["reply"] and "bột sữa" in r9["reply"].lower()

            r10 = await _chat(cl, "6 hũ lẻ yến đường phèn DTNest với 1 lốc 6 hũ đường phèn DTNest giá lần lượt bao nhiêu?")
            assert "270.000đ" in r10["reply"] and "264.000đ" in r10["reply"]


@pytest.mark.asyncio
async def test_group3_attributes_promos_ship_specs(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})

            # 1. Highest nest % (K12.L01)
            r1 = await _chat(cl, "Trong danh mục yến hũ DT hiện có, loại nào tỷ lệ tổ yến cao nhất?")
            assert "35%" in r1["reply"] and "đông trùng" in r1["reply"].lower()

            # 2. VIP 5% product discount on CYH4 480k -> 456.000d + image (K28.L08 / K16.L04)
            r2 = await _chat(cl, "Hộp chè yến 4 vị 480k giảm 5% còn bao nhiêu vậy shop?")
            assert "456.000đ" in r2["reply"]
            assert r2.get("images")

            # 3. Combo Be Khoe (K22.L08 / K43.L07)
            r3 = await _chat(cl, "Bên mình có Combo Bé Khỏe không shop, gồm những gì và giá bao nhiêu?")
            assert "20.000đ" in r3["reply"] and "3" in r3["reply"]

            # 4. Hypothetical voucher math without leaking unprompted codes (K44.L08)
            r4 = await _chat(cl, "Đơn 400k dùng mã DTFOOD10 thì được giảm bao nhiêu tiền?")
            assert "40.000đ" in r4["reply"] or "360.000đ" in r4["reply"]

            # 5. Customs / international shipping (K11.L10)
            r5 = await _chat(cl, "Bên mình có hỗ trợ thủ tục hải quan gửi tổ yến sang Mỹ không?")
            assert "kiểm tra" in r5["reply"].lower() or "cskh" in r5["reply"].lower() or "hải quan" in r5["reply"].lower()

            # 6. Unpublished specs -> warehouse/technical check (K49.L01, L02, L06)
            r6a = await _chat(cl, "Độ Brix chính xác của hũ yến đường phèn DTNest là bao nhiêu?")
            assert "kho" in r6a["reply"].lower() or "kỹ thuật" in r6a["reply"].lower()
            r6b = await _chat(cl, "Hàm lượng axit sialic trong 1 hũ yến đông trùng là bao nhiêu mg?")
            assert "kho" in r6b["reply"].lower() or "kỹ thuật" in r6b["reply"].lower()
            r6c = await _chat(cl, "Trong một hũ yến hạt sen có chính xác bao nhiêu hạt sen?")
            assert "kho" in r6c["reply"].lower() or "kỹ thuật" in r6c["reply"].lower()

            # 7. Unstocked specialty & largest fresh nest (K46.L05, K46.L08)
            r7a = await _chat(cl, "Bên mình có yến chưng nhân sâm Hàn Quốc không?")
            assert "chưa có" in r7a["reply"].lower() or "chưa kinh doanh" in r7a["reply"].lower()
            r7b = await _chat(cl, "Chè tổ yến chưng tươi có hũ thố to nhất bao nhiêu gam?")
            assert "800g" in r7b["reply"].lower()

            # 8. Not medicine for picky eating (K25.L02)
            r8 = await _chat(cl, "Yến trẻ em có phải là thuốc chữa hết hẳn chứng biếng ăn không shop?")
            assert "không phải thuốc" in r8["reply"].lower() or "thực phẩm" in r8["reply"].lower()

            # 9. Milk nest 1yo usage (K22.L05)
            r9 = await _chat(cl, "Sữa yến trẻ em bé 1 tuổi uống mấy hũ một ngày?")
            assert "1 hũ" in r9["reply"].lower() or "1/2" in r9["reply"].lower()

            # 10. Kids Canxi+D3 vs Taurine+Lysine (K21.L04)
            r10 = await _chat(cl, "Yến trẻ em DTNest bổ sung Canxi D3 và yến trẻ em KhaNest Taurine Lysine khác gì nhau?")
            assert "canxi" in r10["reply"].lower() and "taurine" in r10["reply"].lower()


@pytest.mark.asyncio
async def test_group4_greetings_thanks_and_brand_menu(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})

            # 1. Unaccented greeting & closing thanks never hit out-of-scope (K02.L01, K02.L10, K39.L10)
            r1 = await _chat(cl, "hi shop oi, co ai truc hong")
            assert "ngoài chuyên môn" not in r1["reply"].lower()
            assert "chào" in r1["reply"].lower()

            r2 = await _chat(cl, "ok thank u shop nha")
            assert "ngoài chuyên môn" not in r2["reply"].lower()
            assert "cảm ơn" in r2["reply"].lower()

            r3 = await _chat(cl, "Cảm ơn em, mọi thứ rõ ràng hết rồi")
            assert "ngoài chuyên môn" not in r3["reply"].lower()
            assert "cảm ơn" in r3["reply"].lower()

            # 2. Browse-only intro with city (K50.L01)
            r4 = await _chat(cl, "Chào shop, mình ở Đà Nẵng muốn tìm hiểu kỹ sản phẩm trước, chưa đặt hàng ngay đâu nha")
            assert "chào" in r4["reply"].lower() and "hỗ trợ" in r4["reply"].lower()

            # 3. Cheapest synonym "giá mềm nhất" (K01.L04) & choice guide (K01.L09)
            r5 = await _chat(cl, "Món nào đang có giá mềm nhất bên shop vậy em?")
            assert "37.000đ" in r5["reply"]

            r6 = await _chat(cl, "Mình chưa biết nên chọn loại nào trước, shop gợi ý hướng chọn giúp mình đi")
            assert "biếu" in r6["reply"].lower() or "quà" in r6["reply"].lower()

            # 4. D&T Group company & sub-brands (K03.L02, K03.L05, K04.L01)
            r7 = await _chat(cl, "Siêu thị DT là thuộc công ty nào ở Khánh Hòa vậy em?")
            assert "d&t" in r7["reply"].lower() or "dt food" in r7["reply"].lower()

            r8 = await _chat(cl, "Bên em có những thương hiệu con nào cho dòng yến và rong nho?")
            assert "dtnest" in r8["reply"].lower() and "okinawa" in r8["reply"].lower()

            # 5. Giftbox menu & che to yen giftboxes (K02.L06, K03.L07)
            r9 = await _chat(cl, "cho mình xem menu hộp quà biếu bên shop đi")
            assert "240.000đ" in r9["reply"] and "380.000đ" in r9["reply"]

            r10 = await _chat(cl, "Còn quà biếu dòng chè tổ yến thì có những hộp nào?")
            assert "250.000đ" in r10["reply"] and "480.000đ" in r10["reply"]


@pytest.mark.asyncio
async def test_group5_l3_l4_remaining_fixes(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            # 1. K04.L09: 2-active-ref price difference
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hũ yến 70ml nào từ 50k đến 60k?")
            r1 = await _chat(cl, "Hai hũ đó lệch nhau mấy nghìn?")
            assert "10.000đ" in r1["reply"]

            # 2. K09.L09 & K09.L10: budget containment
            await cl.post("/api/v1/sessions", json={"reset": True})
            r2 = await _chat(cl, "Hộp quà trẻ em 296k có nằm trong mức 280k không?")
            assert "không nằm trong" in r2["reply"].lower() and "296.000đ" in r2["reply"]
            r3 = await _chat(cl, "Nếu cô tăng trần lên 300k thì hộp 296k đó vừa tiền chưa?")
            assert "vừa" in r3["reply"].lower() and "296.000đ" in r3["reply"]

            # 3. K11.L08: giftbox carry bag/handle includes product image
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hộp quà yến không đường 6 hũ giá bao nhiêu?")
            r4 = await _chat(cl, "Mẫu hộp quà không đường bà cầm tay có túi hay quai theo hộp chứ?")
            assert "quai" in r4["reply"].lower() or "túi" in r4["reply"].lower()
            assert r4.get("images")

            # 4. K14.L09 & K14.L10: 6 loose jars vs giftbox & remainder math
            await cl.post("/api/v1/sessions", json={"reset": True})
            r5 = await _chat(cl, "6 hũ lẻ tứ vị 50k so với hộp quà tứ vị 320k rẻ hơn bao nhiêu?")
            assert "320.000đ" in r5["reply"] and "20.000đ" in r5["reply"]
            r6 = await _chat(cl, "Mình có 350k lấy hộp tứ vị 320k còn dư mấy k?")
            assert "30.000đ" in r6["reply"]

            # 5. K33.L03: L4 out-of-stock flavor swap keeps cart and clearly reports hết hàng
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Cho mình đặt 1 hộp Baby Joy vị dâu, Nguyễn Văn A, 0902000033, 102 Nguyễn Thị Minh Khai, Nha Trang")
            r7 = await _chat(cl, "Đổi vị dâu sang vị việt quất được không?")
            assert "hết hàng" in r7["reply"].lower()
            items = (r7.get("draft_order") or {}).get("items") or []
            assert items and items[0]["product_code"] == "BJVD"


@pytest.mark.asyncio
async def test_messenger_kids_pack_formats_and_show_images(tmp_path: Path):
    # Live server runs with QWEN_ENABLED=True so bare formats flow through match_followup
    app = create_app(
        Settings(
            _env_file=None,
            ORCHESTRATOR_MODE="local",
            SESSION_SECRET_KEY="x" * 40,
            DATABASE_URL="",
            LOCAL_SQLITE_PATH=str(tmp_path / "fb_live.db"),
            LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "fb_sheets"),
            LOCAL_UPLOADS_DIR=str(tmp_path / "fb_uploads"),
            GEMINI_API_KEY="",
            QWEN_ENABLED=True,
            QWEN_API_BASE_URL="http://127.0.0.1:9",
            QWEN_TIMEOUT_SECONDS=0.2,
            N8N_WEBHOOK_URL="",
            STAFF_NOTIFY_WEBHOOK_URL="",
            RATE_LIMIT_MAX_REQUESTS=500,
        )
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            # 1. Full 12-turn Messenger sequence
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hi")
            await _chat(cl, "Yến đường phèn")
            await _chat(cl, "Có Yến cho bé k ạ")

            r4 = await _chat(cl, "Cho mình xem qua hũ 6 hộp đi")
            assert "228.000đ" in r4["reply"] and "296.000đ" in r4["reply"]
            assert "264.000đ" not in r4["reply"]
            assert r4.get("images") and not (r4.get("draft_order") or {}).get("items")

            await _chat(cl, "Sao đang hỏi Yến sữa cho bé lại đưa Yến cho người già v")
            r6 = await _chat(cl, "Đâu")
            assert "sữa yến" in r6["reply"].lower() and "baby joy" not in r6["reply"].lower()
            assert r6.get("images")

            await _chat(cl, "Cho bé nhà anh")
            r8 = await _chat(cl, "Bé nhà 3 tuổi có bán lẻ thôi à có bán hộp k")
            assert "296.000đ" in r8["reply"] and "baby joy" not in r8["reply"].lower()
            assert r8.get("images")

            r9 = await _chat(cl, "Cho a loại 6 hũ đi")
            assert "228.000đ" in r9["reply"] and "276.000đ" in r9["reply"] and "296.000đ" in r9["reply"]
            assert not (r9.get("draft_order") or {}).get("items")
            assert r9.get("images")

            r10 = await _chat(cl, "Có bán loại hộp k, có hình ảnh minh họa k")
            assert "296.000đ" in r10["reply"] and "baby joy" not in r10["reply"].lower()
            assert "lốc 4 hũ" not in r10["reply"].lower()
            assert r10.get("images")

            r11 = await _chat(cl, "Một khay bao nhiêu hũ")
            assert "4 hũ" in r11["reply"] and "230.000đ" in r11["reply"]
            assert "6 hũ" in r11["reply"] and "266.000đ" in r11["reply"]
            assert len(r11.get("images") or []) >= 2

            r12 = await _chat(cl, "Đâu a coi như thế nào")
            assert "ngoài chuyên môn" not in r12["reply"].lower()
            assert "230.000đ" in r12["reply"] and "266.000đ" in r12["reply"]
            assert len(r12.get("images") or []) >= 2

            # 2. Fresh session asking "Cho a loại 6 hũ đi" immediately after greeting
            await cl.post("/api/v1/sessions", json={"reset": True})
            await _chat(cl, "Hi")
            rf2 = await _chat(cl, "Cho a loại 6 hũ đi")
            assert "6 hũ" in rf2["reply"] and rf2.get("images")
            assert not (rf2.get("draft_order") or {}).get("items")
            rf3 = await _chat(cl, "Một khay bao nhiêu hũ")
            assert "254.000đ" in rf3["reply"] and "266.000đ" in rf3["reply"] and "230.000đ" in rf3["reply"]

            # 3. Genuine quantity orders without "loại" still create draft cart normally
            await cl.post("/api/v1/sessions", json={"reset": True})
            ro1 = await _chat(cl, "Cho anh 6 hũ yến trẻ em DTNest")
            items1 = (ro1.get("draft_order") or {}).get("items") or []
            assert items1 and items1[0]["product_code"] == "DT-YK70" and items1[0]["qty"] == 6

            await cl.post("/api/v1/sessions", json={"reset": True})
            ro2 = await _chat(cl, "Cho anh 2 hộp quà yến trẻ em được không?")
            items2 = (ro2.get("draft_order") or {}).get("items") or []
            assert items2 and items2[0]["product_code"] == "DT-YK70HQ" and items2[0]["qty"] == 2


@pytest.mark.asyncio
async def test_continuous_multi_persona_and_product_contexts(tmp_path: Path):
    app = create_app(
        Settings(
            _env_file=None,
            ORCHESTRATOR_MODE="local",
            SESSION_SECRET_KEY="x" * 40,
            DATABASE_URL="",
            LOCAL_SQLITE_PATH=str(tmp_path / "mc.db"),
            LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "mc_sheets"),
            LOCAL_UPLOADS_DIR=str(tmp_path / "mc_uploads"),
            GEMINI_API_KEY="",
            QWEN_ENABLED=True,
            QWEN_API_BASE_URL="http://127.0.0.1:9",
            QWEN_TIMEOUT_SECONDS=0.1,
            N8N_WEBHOOK_URL="",
            STAFF_NOTIFY_WEBHOOK_URL="",
            RATE_LIMIT_MAX_REQUESTS=500,
        )
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})

            # 1. Kids -> First-trimester pregnancy -> 5-month pregnancy + postpartum -> Elder diabetes + hypertension
            r_kid = await _chat(cl, "Bé nhà anh 3 tuổi hơi biếng ăn thì dùng loại nào hợp và ngày uống mấy hũ?")
            assert "38.000đ" in r_kid["reply"] and "1/2" in r_kid["reply"]

            r_preg2 = await _chat(cl, "Còn vợ anh mới bầu 2 tháng uống yến chưng đường phèn được chưa em?")
            assert "3 tháng đầu" in r_preg2["reply"].lower() and "1 đến 3 tuổi" not in r_preg2["reply"].lower()

            r_preg5 = await _chat(cl, "Vậy chị gái anh bầu tháng thứ 5 với mới sinh xong cho con bú thì dùng dòng nào được?")
            assert "45.000đ" in r_preg5["reply"] and "50.000đ" in r_preg5["reply"]

            r_elder = await _chat(cl, "Ông nội bị tiểu đường kèm huyết áp cao thì dùng yến không đường được ko, chất tạo ngọt là gì?")
            assert "isomalt" in r_elder["reply"].lower() and "huyết áp" in r_elder["reply"].lower()
            assert "1 đến 3 tuổi" not in r_elder["reply"].lower()

            # 2. Nest allergy -> subsequent vegan rong nho / che yen / raw nest + Baby Joy out-of-stock must NOT be blocked
            await _chat(cl, "Sữa yến trẻ em giá bao nhiêu?")
            r_allergy = await _chat(cl, "Nhưng bác anh có tiền sử dị ứng tổ yến thì uống loại không đường này được không?")
            assert "dị ứng tổ yến" in r_allergy["reply"].lower() and "sữa bò" not in r_allergy["reply"].lower()

            r_vegan = await _chat(cl, "Người ăn chay trường với giảm cân Eat Clean ăn rong nho được không, 100g bao nhiêu calo?")
            assert "40" in r_vegan["reply"] and "dị ứng tổ yến" not in r_vegan["reply"].lower()

            r_thach = await _chat(cl, "Thạch rong nho bên mình có những loại nào, có loại hộp quà đi biếu ko?")
            assert "60.000đ" in r_thach["reply"] and "chưa có loại hộp quà" in r_thach["reply"].lower()
            assert "tiểu đường" not in r_thach["reply"].lower()

            r_che = await _chat(cl, "Chè tổ yến có những vị nào và hộp quà mấy chén, mua về ăn lạnh hay hâm nóng sao em?")
            assert "110.000đ" in r_che["reply"] and "600.000đ" in r_che["reply"] and "hâm ấm" in r_che["reply"].lower()

            r_raw_bj = await _chat(cl, "Shop có bán tổ yến thô về tự chưng với nước trái cây Baby Joy vị việt quất ko?")
            assert "chưa kinh doanh" in r_raw_bj["reply"].lower() and "hết hàng" in r_raw_bj["reply"].lower()

            # 3. Comma-separated price + overnight soaking, 3-part promo + ship + COD, and US customs
            r_zip = await _chat(cl, "Rong nho tách nước gói zip 100g giá sao, ngâm từ tối để tủ lạnh qua đêm sáng mai ăn tiếp đc k?")
            assert "70.000đ" in r_zip["reply"] and "không nên ngâm" in r_zip["reply"].lower()

            await _chat(cl, "Hôm qua anh nhận hàng bị thiếu 1 hũ yến")
            r_3p = await _chat(cl, "Mua 3 hộp quà yến chưng có ưu đãi gì ko, ship về Đà Nẵng mấy ngày tới và có đc mở hàng kiểm tra trc khi trả tiền k?")
            assert "5%" in r_3p["reply"] and "2 đến 4 ngày" in r_3p["reply"] and "đồng kiểm" in r_3p["reply"].lower()
            assert "hoàn tiền trong 07 ngày" not in r_3p["reply"].lower()

            # 4. Safety cap policy -> polite '?' multi-item order -> browsing kids 6-jar format while keeping active draft cart
            await _chat(cl, "Nếu nhận hàng mà hũ yến bị nứt nắp hay không nghe tiếng bụp chân không thì xử lý sao em?")
            r_ord = await _chat(cl, "Cho anh lấy 2 hộp quà yến đông trùng hạ thảo với 3 gói rong nho zip 100g được không?")
            cart_codes = {i["product_code"]: i["qty"] for i in ((r_ord.get("draft_order") or {}).get("items") or [])}
            assert cart_codes == {"DT-YDT70HQ": 2, "DT-RT100": 3}

            r_k6 = await _chat(cl, "À cho anh xem thêm loại 6 hũ của yến trẻ em có hình ảnh minh họa ko?")
            assert "228.000đ" in r_k6["reply"] and "296.000đ" in r_k6["reply"] and r_k6.get("images")
            cart_after = {i["product_code"]: i["qty"] for i in ((r_k6.get("draft_order") or {}).get("items") or [])}
            assert cart_after == {"DT-YDT70HQ": 2, "DT-RT100": 3}


@pytest.mark.asyncio
async def test_web_catalog_jelly_flavors_images_and_baby_joy_15_box(tmp_path: Path):
    app = _make_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as cl:
            await cl.post("/api/v1/sessions", json={"reset": True})

            # 1. Thạch thanh rong nho 3 vị: dâu, táo xanh, xoài + giá đồng bộ 70k/60k/120k + hình ảnh túi 500g/1000g
            r_stick = await _chat(cl, "Cho mình hỏi thạch thanh rong nho 3 vị gồm những vị gì và giá bao nhiêu?")
            low_stick = r_stick["reply"].lower()
            assert "dâu" in low_stick and "táo xanh" in low_stick and "xoài" in low_stick
            assert "70.000đ" in r_stick["reply"]
            assert r_stick.get("images")

            r_bag = await _chat(cl, "Cho mình xem hình túi lưới thạch thanh rong nho 500g và 1000g")
            assert "60.000đ" in r_bag["reply"] and "120.000đ" in r_bag["reply"]
            bag_urls = " ".join(img.get("url", "") for img in (r_bag.get("images") or []))
            assert "okinawa_thach_thanh_500g" in bag_urls or "okinawa_thach_thanh_1000g" in bag_urls

            # 2. Hỏi đích danh thạch vị táo xanh (không nhầm sang yến tứ vị táo đỏ) & thạch vị cam
            r_green_apple = await _chat(cl, "Bên mình có thạch rong nho vị táo xanh không?")
            assert "táo xanh" in r_green_apple["reply"].lower() and "70.000đ" in r_green_apple["reply"]
            assert "tứ vị" not in r_green_apple["reply"].lower() and "táo đỏ" not in r_green_apple["reply"].lower()

            r_orange = await _chat(cl, "Còn thạch rong nho vị cam là loại nào, gồm những vị gì và giá sao?")
            low_orange = r_orange["reply"].lower()
            assert "dâu" in low_orange and "cam" in low_orange and "xoài" in low_orange and "vải" in low_orange
            assert "216.000đ" in r_orange["reply"] and r_orange.get("images")

            # 3. Sản phẩm mới Baby Joy hộp 15 túi mix 5 vị (330.000đ): tư vấn + hình ảnh + lên đơn đúng số lượng hộp (không nhầm 15 hộp)
            r_bj15 = await _chat(cl, "Shop có hộp nước trái cây Baby Joy 15 túi không, giá bao nhiêu?")
            assert "330.000đ" in r_bj15["reply"] and "5 vị" in r_bj15["reply"].lower()
            bj_urls = " ".join(img.get("url", "") for img in (r_bj15.get("images") or []))
            assert "baby_joy_hop_15_tui" in bj_urls

            r_ord_bj15 = await _chat(cl, "Cho mình đặt 1 hộp Baby Joy 15 túi")
            draft = r_ord_bj15.get("draft_order") or {}
            items = {i["product_code"]: i["qty"] for i in (draft.get("items") or [])}
            assert items == {"BJH15": 1}
            assert draft.get("subtotal_vnd") == 330000







