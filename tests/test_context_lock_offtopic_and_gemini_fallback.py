"""
Bộ kiểm thử hồi quy toàn diện bao phủ toàn bộ các lỗi thực chiến từ 4 cuộc hội thoại gần nhất
(#1ada0023, #c92f20ed, #7671a8c8, #698ee706) và kiến trúc 3 lớp có Direct Gemini API dự phòng khi n8n tắt.
"""

from __future__ import annotations

import json
from pathlib import Path
import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.gemini_chat import DirectGeminiChatClient
from app.main import create_app


@pytest_asyncio.fixture()
async def local_safe_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="test-context-lock-key-minimum-32-bytes-long",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "context_lock.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        RATE_LIMIT_MAX_REQUESTS=120,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.asyncio
async def test_conv1_ambiguous_orders_context_lock_colleague_and_cancel_draft(local_safe_app):
    """Kiểm chứng trọn mạch Hội thoại #1 (#1ada0023): đặt mơ hồ, khóa Thạch rong nho, biếu đồng nghiệp, sạch địa chỉ, hủy đơn."""
    transport = httpx.ASGITransport(app=local_safe_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        # 1. 'm lay 2 yen' -> KHÔNG tự đoán KN-YDP70 vào đơn nháp, phải hỏi làm rõ
        r_ambig = await client.post("/api/v1/chat/messages", json={"message": "m lay 2 yen"})
        assert r_ambig.status_code == 200
        b_ambig = r_ambig.json()
        assert b_ambig["draft_order"] is None
        assert "hũ lẻ" in b_ambig["reply"].lower() and "hộp quà" in b_ambig["reply"].lower()

        # 2. 'yến hộp' và 'tôi muốn yến hộp quà tặng' -> chỉ trả Hộp quà, KHÔNG trả hũ lẻ 37k/38k
        for q in ("yến hộp", "tôi muốn yến hộp quà tặng"):
            r_gift = await client.post("/api/v1/chat/messages", json={"message": q})
            rep_g = r_gift.json()["reply"]
            assert "Hộp" in rep_g
            assert "37.000đ" not in rep_g and "38.000đ" not in rep_g

        # 3. Xem Thạch rong nho -> 'hộp đi' / 'hop' khóa chặt trong Thạch rong nho, KHÔNG nhảy sang DTNest Yến!
        r_thach = await client.post("/api/v1/chat/messages", json={"message": "Thạch rong nho túi lưới"})
        assert "Thạch" in r_thach.json()["reply"]

        for short_q in ("hộp đi", "hop"):
            r_hop = await client.post("/api/v1/chat/messages", json={"message": short_q})
            rep_hop = r_hop.json()["reply"]
            assert "Thạch" in rep_hop, f"Mất ngữ cảnh trên '{short_q}': {rep_hop}"
            assert "70.000đ" in rep_hop or "216.000đ" in rep_hop
            assert "DTNest" not in rep_hop and "Yến chưng" not in rep_hop

        # 4. 'đặt 1 hộp thạch rong nho đi' -> KHÔNG thêm nhầm Rong nho tách nước (DT-RT100), hỏi chọn 70k vs 216k
        r_ord_thach = await client.post("/api/v1/chat/messages", json={"message": "đặt 1 hộp thạch rong nho đi"})
        b_ord_thach = r_ord_thach.json()
        assert b_ord_thach["draft_order"] is None
        assert "Rong nho tách nước" not in b_ord_thach["reply"]
        assert "70.000đ" in b_ord_thach["reply"] and "216.000đ" in b_ord_thach["reply"]

        # 5. 'Biếu nhân viên' / 'biếu đồng nghiệp' -> hộp 240k-320k, KHÔNG hỏi lại 'ông bà, cha mẹ hay các bé'
        for q_col in ("Biếu nhân viên", "biếu đồng nghiệp"):
            r_col = await client.post("/api/v1/chat/messages", json={"message": q_col})
            rep_col = r_col.json()["reply"]
            assert "240.000đ" in rep_col or "250.000đ" in rep_col or "290.000đ" in rep_col
            assert "ông bà, cha mẹ" not in rep_col.lower()

        # 6. Tạo 1 đơn nháp thật rồi test hỏi ship -> điền địa chỉ sạch -> hủy ship / hủy đơn
        r_real_ord = await client.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 1 hộp TTRN"})
        assert r_real_ord.json()["draft_order"] is not None
        assert r_real_ord.json()["draft_order"]["items"][0]["product_code"] == "TTRN"

        r_ship = await client.post("/api/v1/chat/messages", json={"message": "ship cho tôi"})
        assert "địa chỉ" in r_ship.json()["reply"].lower()

        r_addr = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Địa chỉ nhận hàng của mình ở: Hưng yên"},
        )
        b_addr = r_addr.json()
        assert b_addr["draft_order"] is not None
        saved_addr = b_addr["draft_order"]["shipping_address"] or ""
        assert "của mình ở" not in saved_addr.lower()
        assert "hưng yên" in saved_addr.lower()
        assert "2 đến 4 ngày" in b_addr["reply"]

        # 7. 'tôi hủy ship' -> xóa sạch đơn nháp ngay lập tức!
        r_cancel = await client.post("/api/v1/chat/messages", json={"message": "tôi hủy ship"})
        b_cancel = r_cancel.json()
        assert b_cancel["draft_order"] is None
        assert "đã hủy đơn" in b_cancel["reply"].lower()
        assert "37.000đ" not in b_cancel["reply"]

        # Tạo lại đơn nháp khác và test 'tôi không muốn lấy đơn nữa' -> cũng hủy sạch!
        await client.post("/api/v1/chat/messages", json={"message": "Đặt 1 hộp KN-YDP70HQ"})
        r_cancel2 = await client.post("/api/v1/chat/messages", json={"message": "tôi không muốn lấy đơn nữa"})
        b_cancel2 = r_cancel2.json()
        assert b_cancel2["draft_order"] is None
        assert "đã hủy đơn" in b_cancel2["reply"].lower()
        assert "KhaNest" not in b_cancel2["reply"]


@pytest.mark.asyncio
async def test_conv2_and_conv3_filters_offtopic_greeting_and_budget_format_lock(local_safe_app):
    """Kiểm chứng Hội thoại #2 (#c92f20ed) & #3 (#7671a8c8): lời chào gọn, kiêng ngọt, ngoài yến, ngoài lề 0 SP, khóa hộp quà dưới 300k."""
    transport = httpx.ASGITransport(app=local_safe_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        # 1. Lời chào gọn 2 câu, không lặp chào 2 lần
        r_greet = await client.post("/api/v1/chat/messages", json={"message": "Chào shop"})
        rep_greet = r_greet.json()["reply"]
        assert rep_greet.lower().count("chào anh/chị") == 1  # shop gọi khách anh/chị, không gọi "bạn"
        assert len(rep_greet.split()) <= 55

        # 2. 'Tư vấn quà biếu ông bà kiêng ngọt dưới 300k' -> CHỈ gợi Isomalt (290k), CẤM chèn đường phèn / chè yến!
        r_sf = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Tư vấn quà biếu ông bà kiêng ngọt dưới 300k"},
        )
        rep_sf = r_sf.json()["reply"]
        assert "290.000đ" in rep_sf and "không đường" in rep_sf.lower()
        assert "240.000đ" not in rep_sf and "250.000đ" not in rep_sf and "đường phèn" not in rep_sf.lower()

        # 3. Xem Hộp quà 600k (HCYTT) -> hỏi 'ngân sách dưới 300k' -> giữ định dạng Hộp quà dưới 300k, KHÔNG tụt về hũ lẻ 37k
        await client.post("/api/v1/chat/messages", json={"message": "Cho mình xem HCYTT"})
        r_b300 = await client.post("/api/v1/chat/messages", json={"message": "ngân sách dưới 300k"})
        rep_b300 = r_b300.json()["reply"]
        assert "37.000đ" not in rep_b300
        assert "240.000đ" in rep_b300 or "250.000đ" in rep_b300 or "290.000đ" in rep_b300

        # 4. 'gợi ý tôi thêm sản phẩm khác ngoài yến' -> CHỈ ra Rong nho / Thạch rong nho, 0 sản phẩm Yến
        r_non_yen = await client.post(
            "/api/v1/chat/messages",
            json={"message": "gợi ý tôi thêm sản phẩm khác ngoài yến"},
        )
        rep_ny = r_non_yen.json()["reply"]
        assert "rong nho" in rep_ny.lower()
        assert "KhaNest" not in rep_ny and "DTNest" not in rep_ny

        # 5. Câu ngoài lề / xã giao -> 0 sản phẩm Yến, 0 ảnh, không làm mất ngữ cảnh trước đó
        await client.post("/api/v1/chat/messages", json={"message": "Thạch rong nho túi lưới"})
        for off_q in ("ăn cơm chưa", "good night", "đánh cầu lông đi", "có bán vợt cầu lông không"):
            r_off = await client.post("/api/v1/chat/messages", json={"message": off_q})
            b_off = r_off.json()
            assert b_off["images"] == [], f"Lộ ảnh trên '{off_q}'"
            assert "37.000đ" not in b_off["reply"] and "38.000đ" not in b_off["reply"] and "KhaNest" not in b_off["reply"]
            assert "kho dữ liệu" not in b_off["reply"].lower() and "hệ thống tự động" not in b_off["reply"].lower()

        # Sau 4 câu đùa/ngoài lề, quay lại gõ 'hộp đi' vẫn khóa đúng Thạch rong nho!
        r_back = await client.post("/api/v1/chat/messages", json={"message": "hộp đi"})
        assert "Thạch" in r_back.json()["reply"] and "DTNest" not in r_back.json()["reply"]


@pytest.mark.asyncio
async def test_conv4_history_rongnho_photo_request_and_sensitive_complaints(local_safe_app):
    """Kiểm chứng Hội thoại #4 (#698ee706): lịch sử rong nho, gửi hình, quá 48h mềm -> bức xúc chuyển CSKH, chua/tanh."""
    transport = httpx.ASGITransport(app=local_safe_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        # 1. Lịch sử rong nho -> vùng nuôi 80ha Ninh Hòa (KHÔNG ra bảng giá hay hồ sơ thành lập D&T 2012)
        for q_hist in ("Lịch sử rong nho", "Lịch sử hình thành rong nho"):
            r_h = await client.post("/api/v1/chat/messages", json={"message": q_hist})
            rep_h = r_h.json()["reply"]
            assert "80 ha" in rep_h and "Ninh Hòa" in rep_h
            assert "4201522606" not in rep_h

        # 2. Xem DT-YTV70HQ -> 'gửi hình xem nào' -> trả ảnh thật, KHÔNG bảo 'chưa hỗ trợ gửi ảnh'
        await client.post("/api/v1/chat/messages", json={"message": "Cho mình xem DT-YTV70HQ"})
        r_img = await client.post("/api/v1/chat/messages", json={"message": "gửi hình xem nào"})
        b_img = r_img.json()
        assert len(b_img["images"]) >= 1
        assert "chưa hỗ trợ gửi" not in b_img["reply"].lower()

        # 3. Khiếu nại quá 48h (duc chốt 25/12/2026): nói rõ sau 48 giờ không nhận khiếu nại, chuyển nhân viên tư vấn ngay
        r_late1 = await client.post("/api/v1/chat/messages", json={"message": "Vỡ từ 5 ngày trước rồi"})
        b_late1 = r_late1.json()
        assert b_late1["business_state"] == "HANDOFF_SAVED" and b_late1["reference_id"].startswith("SUP-")
        assert "48 giờ" in b_late1["reply"] and "nhân viên tư vấn" in b_late1["reply"]
        assert "lần sau" not in b_late1["reply"].lower()
        assert "hệ thống" not in b_late1["reply"].lower()

        r_late2 = await client.post("/api/v1/chat/messages", json={"message": "không được, sản phẩm bên bạn bị lỗi"})
        b_late2 = r_late2.json()
        assert b_late2["business_state"] == "HANDOFF_SAVED"
        assert b_late2["reference_id"] and b_late2["reference_id"].startswith("SUP-")

        # 4. Phản ánh hàng chua/tanh -> dặn ngưng sử dụng & tạo phiếu CSKH ưu tiên
        r_sour = await client.post("/api/v1/chat/messages", json={"message": "chua quá, còn tanh nữa"})
        b_sour = r_sour.json()
        assert b_sour["business_state"] == "HANDOFF_SAVED"
        assert "ngưng sử dụng" in b_sour["reply"].lower()
        assert b_sour["reference_id"].startswith("SUP-")


@pytest.mark.asyncio
async def test_three_tier_n8n_down_falls_back_to_direct_gemini_with_offtopic_guard(tmp_path: Path):
    """Kiểm chứng kiến trúc 3 lớp: khi n8n ConnectError -> tự động gọi DirectGeminiChatClient + ép 0 SP cho câu ngoài lề."""
    settings = Settings(
        ORCHESTRATOR_MODE="n8n",
        SESSION_SECRET_KEY="test-direct-gemini-fallback-key-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "direct_gem.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        N8N_WEBHOOK_URL="http://127.0.0.1:5678/webhook/website-mvp",
        GEMINI_API_KEY="test-injected-gemini-key",
        GEMINI_DIRECT_FALLBACK_ENABLED=True,
        RATE_LIMIT_MAX_REQUESTS=60,
    )
    app = create_app(settings)

    captured_gemini_payloads: list[dict] = []

    def _mock_n8n_down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    def _mock_gemini_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_gemini_payloads.append(body)
        user_txt = body["contents"][0]["parts"][0]["text"]
        if "chơi cầu lông" in user_txt.lower():
            # Cố tình trả về mã KN-YDP70 để kiểm chứng lớp hậu kiểm Python cưỡng bức xóa sạch referenced_codes & ảnh!
            fake_json = {
                "intent": "consult",
                "reply": "Dạ em chỉ hỗ trợ tư vấn mua sắm tại Siêu thị DT thôi ạ. Anh/chị cần xem yến chưng hay rong nho thì nhắn em nhé.",
                "referenced_codes": ["KN-YDP70"],
                "referenced_policy_ids": [],
                "draft_proposal": None,
                "handoff_reason": None,
            }
        else:
            fake_json = {
                "intent": "consult",
                "reply": "Dạ theo kho dữ liệu tự động của Siêu thị DT, em gợi ý hộp quà yến không đường 290.000đ cho bố vợ anh ạ.",
                "referenced_codes": ["DT-YKD70HQ"],
                "referenced_policy_ids": [],
                "draft_proposal": None,
                "handoff_reason": None,
            }
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(fake_json, ensure_ascii=False)}]}}
                ]
            },
        )

    async with app.router.lifespan_context(app):
        # Giả lập n8n đang tắt (ConnectError) trên chế độ ORCHESTRATOR_MODE="n8n" -> phải tự rơi sang DirectGeminiChatClient!
        await app.state.n8n_client.close()
        app.state.n8n_client._client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_n8n_down))
        await app.state.gemini_chat.close()
        app.state.gemini_chat = DirectGeminiChatClient(
            app.state.settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_gemini_handler)),
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await client.post("/api/v1/sessions", json={"reset": False})

            # 1. Đặt ngữ cảnh trước là Thạch rong nho
            await client.post("/api/v1/chat/messages", json={"message": "Thạch rong nho túi lưới"})

            # 2. Câu ngoài lề 'Chơi cầu lông không' -> gọi Direct Gemini API, KHÔNG truyền <san_pham>, 0 ảnh SP!
            r_off = await client.post("/api/v1/chat/messages", json={"message": "Chơi cầu lông không"})
            assert r_off.status_code == 200
            b_off = r_off.json()
            assert b_off["integration_mode"] == "gemini_direct_api"
            assert b_off["images"] == []
            off_xml = captured_gemini_payloads[-1]["contents"][0]["parts"][0]["text"]
            assert "Chơi cầu lông không" in off_xml
            assert "<san_pham>" not in off_xml

            # 3. Câu tư vấn mở ('Mình muốn mua quà gọn nhẹ biếu nhạc phụ') -> gọi Direct Gemini API, tự gọt chữ 'kho dữ liệu tự động' & gắn ảnh DT-YKD70HQ!
            r_open = await client.post(
                "/api/v1/chat/messages",
                json={"message": "Mình muốn mua mấy xị quà mang về quê biếu nhạc phụ gọn nhẹ"},
            )
            assert r_open.status_code == 200
            b_open = r_open.json()
            assert b_open["integration_mode"] == "gemini_direct_api"
            assert "kho dữ liệu tự động" not in b_open["reply"].lower()
            assert len(b_open["images"]) >= 1


@pytest.mark.asyncio
async def test_n8n_busy_fallback_reply_switches_to_direct_gemini(tmp_path: Path):
    """n8n trả HTTP 200 kèm câu 'vừa bận trong giây lát' (Gemini 429/Postgres lỗi) -> phải rơi sang Gemini trực tiếp, không báo bận cho khách."""
    settings = Settings(
        ORCHESTRATOR_MODE="n8n",
        SESSION_SECRET_KEY="test-n8n-busy-fallback-key-32-bytes!!",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "busy.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        N8N_WEBHOOK_URL="http://127.0.0.1:5678/webhook/website-mvp",
        GEMINI_API_KEY="test-injected-gemini-key",
        GEMINI_DIRECT_FALLBACK_ENABLED=True,
        RATE_LIMIT_MAX_REQUESTS=60,
    )
    app = create_app(settings)

    def _mock_n8n_busy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "reply": "Dạ hệ thống bên em vừa bận trong giây lát, anh/chị vui lòng thử gửi lại tin nhắn giúp em nhé ạ!",
                "business_state": "CONSULTING",
                "integration_mode": "n8n_postgres_gemini_live",
            },
        )

    def _mock_gemini_handler(request: httpx.Request) -> httpx.Response:
        fake_json = {
            "intent": "consult",
            "reply": "Dạ em gợi ý hộp quà yến không đường 290.000đ cho bố vợ anh ạ.",
            "referenced_codes": ["DT-YKD70HQ"],
            "referenced_policy_ids": [],
            "draft_proposal": None,
            "handoff_reason": None,
        }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps(fake_json, ensure_ascii=False)}]}}]},
        )

    async with app.router.lifespan_context(app):
        await app.state.n8n_client.close()
        app.state.n8n_client._client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_n8n_busy))
        await app.state.gemini_chat.close()
        app.state.gemini_chat = DirectGeminiChatClient(
            app.state.settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_gemini_handler)),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await client.post("/api/v1/sessions", json={"reset": False})
            r = await client.post(
                "/api/v1/chat/messages",
                json={"message": "Mình muốn mua mấy xị quà mang về quê biếu nhạc phụ gọn nhẹ"},
            )
            assert r.status_code == 200
            body = r.json()
            assert "vừa bận trong giây lát" not in body["reply"]
            assert body["integration_mode"] == "gemini_direct_api"

            # Nhóm phải thấy cảnh báo n8n nghẽn ở /api/v1/admin/alerts (admin gọi từ máy chạy server nên không cần mật khẩu).
            alerts = await client.get("/api/v1/admin/alerts")
            assert alerts.status_code == 200
            data = alerts.json()
            assert data["total"] >= 1
            assert data["by_source"].get("n8n", 0) >= 1
            assert data["items"][0]["source"] == "n8n"
            assert data["items"][0]["code"] == "UPSTREAM_ERROR"


def _seed_catalog():
    import csv

    from app.catalog_lookup import CatalogStore

    rows = list(csv.DictReader(open(Path(__file__).resolve().parents[1] / "seed" / "Products.csv", encoding="utf-8")))
    for r in rows:
        r["price_vnd"], r["in_stock"] = int(r["price_vnd"]), r["in_stock"] == "TRUE"
    return CatalogStore(products=rows)


def test_gemini_sees_full_catalog_and_wrong_claims_are_caught():
    """Gemini chỉ thấy 6 món nên hay nói "KhaNest chỉ có đường phèn": đưa đủ danh mục và bỏ câu nói sai."""
    from app.gemini_chat import contradicts_catalog, full_catalog_block

    catalog = _seed_catalog()
    block = full_catalog_block(catalog)
    assert "(45 mã" in block and "KN-YKC70 |" in block and "BJVVQ" in block and "BJH15" in block and "HẾT HÀNG" in block
    assert contradicts_catalog("Dạ KhaNest chỉ có dòng đường phèn ạ.", catalog)
    assert contradicts_catalog("Dạ dòng không đường chưa có loại hũ lẻ ạ.", catalog)
    assert contradicts_catalog("- KhaNest - Yến chưng đường phèn 70ml: 40.000đ", catalog)
    assert contradicts_catalog("DT-YDP70 giá 50.000đ ạ", catalog)
    assert not contradicts_catalog("- KhaNest - Yến chưng đường phèn 70ml: 37.000đ/hũ", catalog)
    assert not contradicts_catalog("2 hộp KhaNest - Hộp quà yến chưng đường phèn (6 hũ) là 480.000đ", catalog)
    assert not contradicts_catalog("Dạ đơn từ 300.000đ được miễn phí giao nội thành ạ.", catalog)
    # Hứa gọi lại sau N phút: không có trong chính sách (bỏ ngày 25/12/2026)
    assert contradicts_catalog("Dạ nhân viên sẽ gọi lại cho anh/chị trong 15–30 phút ạ.", catalog)
    assert not contradicts_catalog("Dạ nhân viên sẽ liên hệ mình trong giờ làm việc (07:30–21:00) ạ.", catalog)


@pytest.mark.asyncio
async def test_gemini_wrong_catalog_claim_falls_back_to_local(tmp_path: Path):
    """Gemini trả "KhaNest chỉ có đường phèn": không gửi câu đó cho khách, dùng lớp tại máy."""
    settings = Settings(
        _env_file=None,
        ORCHESTRATOR_MODE="n8n",
        SESSION_SECRET_KEY="test-gemini-wrong-claim-key-32-bytes!!",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "claim.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        N8N_WEBHOOK_URL="http://127.0.0.1:5678/webhook/website-mvp",
        GEMINI_API_KEY="test-injected-gemini-key",
        GEMINI_DIRECT_FALLBACK_ENABLED=True,
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=60,
    )
    app = create_app(settings)

    def _n8n_down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("n8n tắt")

    seen_prompt: list[str] = []

    def _gemini_wrong(request: httpx.Request) -> httpx.Response:
        seen_prompt.append(request.content.decode("utf-8"))
        fake_json = {"intent": "consult", "reply": "Dạ KhaNest chỉ có dòng yến đường phèn thôi ạ.", "referenced_codes": [],
                     "referenced_policy_ids": [], "draft_proposal": None, "handoff_reason": None}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(fake_json, ensure_ascii=False)}]}}]})

    async with app.router.lifespan_context(app):
        await app.state.n8n_client.close()
        app.state.n8n_client._client = httpx.AsyncClient(transport=httpx.MockTransport(_n8n_down))
        await app.state.gemini_chat.close()
        app.state.gemini_chat = DirectGeminiChatClient(app.state.settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(_gemini_wrong)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            await client.post("/api/v1/sessions", json={"reset": True})
            for text in ("Mình muốn mua mấy xị quà mang về quê biếu nhạc phụ gọn nhẹ", "KhaNest có những loại nào vậy"):
                if text.startswith("KhaNest"):
                    assert "DANH MỤC ĐẦY ĐỦ (45 mã" in seen_prompt[-1]
                body = (await client.post("/api/v1/chat/messages", json={"message": text})).json()
                assert "chỉ có dòng yến đường phèn" not in body["reply"], body["reply"]
                assert body["integration_mode"] != "gemini_direct_api", body
