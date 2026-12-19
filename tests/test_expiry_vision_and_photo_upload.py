"""
Kiểm thử toàn diện luồng Nhận diện Hạn sử dụng (NSX / HSD) & Kiểm định Hình ảnh Sản phẩm qua Google Gemini Vision:
1. Lượt 1 (Văn bản phản ánh hết hạn / cận date): Chặn trước FAQ Tier 1, không gắn nút bán hàng, hướng dẫn bấm nút Ảnh chụp NSX/HSD.
2. Lượt 2 (Tải ảnh lên qua nút 📷):
   - Kịch bản (1) Đã quá hạn -> Cảnh báo không dùng, tạo phiếu SUP-... kèm link /uploads/..., cam kết đổi 1-1 / hoàn tiền 100%, lượt 3 nhận SĐT cập nhật vào phiếu.
   - Kịch bản (2) Sắp hết hạn (<= 30 ngày) -> Báo rõ số ngày còn lại, tạo phiếu SUP-... hỗ trợ đổi lô mới.
   - Kịch bản (3) Còn hạn xa (> 30 ngày, khách nhìn nhầm NSX sang HSD) -> Nêu rõ cả NSX & HSD trấn an khách, không tạo phiếu lỗi giả.
   - Kịch bản (4) Ảnh mờ / lóa nắp hoặc bao bì hãng khác -> Nhắc chụp rõ lại vùng NSX/HSD hoặc báo lệch thương hiệu.
3. Đa năng nút 📷 ngoài luồng HSD: Ảnh vỡ/hư hỏng tạo phiếu khiếu nại có bằng chứng; ảnh sản phẩm báo đúng giá Products.csv.
4. Kiểm thử trực tiếp client `analyze_customer_image_with_gemini` qua `httpx.MockTransport` và lưu trữ `user_images` bền vững.
"""

from __future__ import annotations

import base64
import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from app.catalog_lookup import CatalogStore
from app.config import Settings
from app.main import create_app
from app.vision_inspector import analyze_customer_image_with_gemini

BASE_DIR = Path(__file__).resolve().parent.parent

# Ảnh PNG 1x1 hợp lệ (đúng chữ ký nhị phân \x89PNG\r\n\x1a\n) dùng cho kiểm thử tải ảnh
TINY_VALID_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)
TINY_VALID_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(TINY_VALID_PNG_BYTES).decode("ascii")


@pytest_asyncio.fixture()
async def vision_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="vision-expiry-test-secret-key-min-32-chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "vision_test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        GEMINI_API_KEY="test-mock-key",
        RATE_LIMIT_MAX_REQUESTS=300,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(custom_settings=settings)
    async with app.router.lifespan_context(app):
        app.state.mvp_engine.today_provider = lambda: date(2026, 12, 9)
        yield app


@pytest.mark.asyncio
async def test_turn1_expiry_complaint_requests_photo_without_sales_buttons_and_preserves_general_faqs(vision_app):
    transport = httpx.ASGITransport(app=vision_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        # Đúng câu thực tế trên ảnh chụp màn hình của người dùng
        r1 = await client.post(
            "/api/v1/chat/messages",
            json={"message": "hạn sử dụng hết từ ngày 5.12.2026 cơ hết hạn lâu rồi"},
        )
        assert r1.status_code == 200
        body = r1.json()
        assert body["business_state"] == "AWAITING_EXPIRY_PHOTO"
        assert "12 đến 24 tháng" not in body["reply"]
        assert "chưa sử dụng" in body["reply"].lower()
        assert "nsx / hsd" in body["reply"].lower()
        assert "đổi mới 1-1" in body["reply"].lower()

        # Tuyệt đối không chèn các nút gạ mua hàng khi khách đang phản ánh hàng hết hạn
        qrs = body["quick_replies"]
        assert len(qrs) == 2
        assert qrs[0]["action"] == "open_image_picker"
        assert all("Đặt " not in opt["label"] for opt in qrs)

        # Kiểm tra không hồi quy với câu hỏi FAQ hạn sử dụng chung & cách nhận biết rong nho hỏng
        await client.post("/api/v1/sessions", json={"reset": True})
        r_faq = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Hạn sử dụng yến hũ bao lâu, chưa khui có cần bỏ tủ lạnh ko?"},
        )
        assert r_faq.status_code == 200
        assert r_faq.json()["business_state"] != "AWAITING_EXPIRY_PHOTO"
        assert "12 đến 24 tháng" in r_faq.json()["reply"]

        await client.post("/api/v1/sessions", json={"reset": True})
        r_spoil = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Làm sao nhận biết rong nho bị hỏng hoặc quá hạn không nên ăn nữa?"},
        )
        assert r_spoil.status_code == 200
        assert r_spoil.json()["business_state"] != "AWAITING_EXPIRY_PHOTO"


@pytest.mark.asyncio
async def test_expired_photo_creates_priority_ticket_saves_evidence_and_accepts_followup_phone(vision_app):
    def fake_expired_vision(**_: Any) -> dict[str, Any]:
        return {
            "vision_status": "ok",
            "is_dt_product": True,
            "matched_product_code": "DT-YDP70",
            "detected_product_label": "DTNest Yến chưng đường phèn 70ml",
            "date_visibility": "clear",
            "mfg_date_raw": "05.12.2024",
            "mfg_date_iso": "2024-12-05",
            "exp_date_raw": "05.12.2026",
            "exp_date_iso": "2026-12-05",
            "damage_detected": False,
            "damage_summary": "",
        }

    vision_app.state.mvp_engine.vision_analyzer = fake_expired_vision
    transport = httpx.ASGITransport(app=vision_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        # Lượt 1: Khách báo sản phẩm hết hạn
        r1 = await client.post("/api/v1/chat/messages", json={"message": "Shop ơi hũ yến này hết hạn rồi"})
        assert r1.json()["business_state"] == "AWAITING_EXPIRY_PHOTO"

        # Lượt 2: Khách chỉ bấm nút 📷 gửi ảnh nắp hũ (không cần gõ thêm chữ)
        r2 = await client.post(
            "/api/v1/chat/messages",
            json={
                "message": "",
                "image_data_url": TINY_VALID_PNG_DATA_URL,
                "image_name": "nap_hu_yen.png",
            },
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["business_state"] == "HANDOFF_SAVED"
        assert b2["reference_id"] and b2["reference_id"].startswith("SUP-")
        assert "05/12/2026" in b2["reply"]
        assert "quá hạn 4 ngày" in b2["reply"]
        assert "tuyệt đối không sử dụng" in b2["reply"].lower()
        assert "đổi mới 1-1" in b2["reply"].lower()
        assert len(b2["user_images"]) == 1
        uploaded_url = b2["user_images"][0]["url"]
        assert uploaded_url.startswith("/uploads/cust_")

        # Ảnh đối chứng tải được thật qua đường dẫn tĩnh /uploads/...
        img_resp = await client.get(uploaded_url)
        assert img_resp.status_code == 200
        assert img_resp.content == TINY_VALID_PNG_BYTES

        # Kiểm tra lịch sử phiên lưu bền vững ảnh khách gửi trên message role='user'
        sess_resp = await client.get("/api/v1/sessions/current")
        user_msgs_with_img = [
            m for m in sess_resp.json()["messages"] if m["role"] == "user" and len(m.get("images") or []) > 0
        ]
        assert len(user_msgs_with_img) == 1
        assert user_msgs_with_img[0]["images"][0]["url"] == uploaded_url

        # Lượt 3: Khách nhắn bổ sung SĐT để CSKH gọi lại -> cập nhật trực tiếp vào phiếu SUP-...
        sup_id = b2["reference_id"]
        r3 = await client.post("/api/v1/chat/messages", json={"message": "SĐT liên hệ của mình: 0905123456"})
        assert r3.status_code == 200
        assert sup_id in r3.json()["reply"]
        assert "0905123456" in r3.json()["reply"]

        supports = vision_app.state.sheets_store.list_support_requests()
        matched_sup = next(s for s in supports if s["support_id"] == sup_id)
        assert matched_sup["trigger_type"] == "EXPIRED_PRODUCT_PHOTO"
        assert uploaded_url in matched_sup["reason_summary"]
        assert matched_sup["customer_contact"] == "0905123456"


@pytest.mark.asyncio
async def test_near_expiry_valid_date_and_blurry_photo_outcomes(vision_app):
    transport = httpx.ASGITransport(app=vision_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # --- Kịch bản (2): CẬN DATE (còn 11 ngày) ---
        vision_app.state.mvp_engine.vision_analyzer = lambda **_: {
            "vision_status": "ok",
            "is_dt_product": True,
            "matched_product_code": "DT-RT100",
            "detected_product_label": "Rong nho Okinawa 100g",
            "date_visibility": "clear",
            "mfg_date_raw": "20/12/2025",
            "mfg_date_iso": "2025-12-20",
            "exp_date_raw": "20/12/2026",
            "exp_date_iso": "2026-12-20",
            "damage_detected": False,
            "damage_summary": "",
        }
        await client.post("/api/v1/sessions", json={"reset": True})
        r_near = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Sao gói rong nho này cận date quá shop", "image_data_url": TINY_VALID_PNG_DATA_URL},
        )
        b_near = r_near.json()
        assert b_near["business_state"] == "HANDOFF_SAVED"
        assert "20/12/2026" in b_near["reply"]
        assert "còn 11 ngày" in b_near["reply"]
        assert "đổi sang lô sản xuất mới" in b_near["reply"]

        # --- Kịch bản (3): CÒN HẠN XA (khách đọc nhầm NSX 05/12/2026 thành HSD, thực tế HSD 05/12/2028) ---
        support_count_before = len(vision_app.state.sheets_store.list_support_requests())
        vision_app.state.mvp_engine.vision_analyzer = lambda **_: {
            "vision_status": "ok",
            "is_dt_product": True,
            "matched_product_code": "DT-YKD70",
            "detected_product_label": "DTNest Yến chưng không đường 70ml",
            "date_visibility": "clear",
            "mfg_date_raw": "05.12.2026",
            "mfg_date_iso": "2026-12-05",
            "exp_date_raw": "05.12.2028",
            "exp_date_iso": "2028-12-05",
            "damage_detected": False,
            "damage_summary": "",
        }
        await client.post("/api/v1/sessions", json={"reset": True})
        await client.post("/api/v1/chat/messages", json={"message": "hạn sử dụng hết từ ngày 5.12.2026 rồi"})
        r_valid = await client.post(
            "/api/v1/chat/messages",
            json={"message": "", "image_data_url": TINY_VALID_PNG_DATA_URL},
        )
        b_valid = r_valid.json()
        assert b_valid["business_state"] == "CONSULTING"
        assert "NSX: 05/12/2026" in b_valid["reply"]
        assert "HSD: 05/12/2028" in b_valid["reply"]
        assert "yên tâm sử dụng" in b_valid["reply"].lower()
        assert len(vision_app.state.sheets_store.list_support_requests()) == support_count_before

        # --- Kịch bản (4): ẢNH MỜ / LÓA SÁNG CHƯA ĐỌC ĐƯỢC NSX-HSD ---
        vision_app.state.mvp_engine.vision_analyzer = lambda **_: {
            "vision_status": "ok",
            "is_dt_product": True,
            "matched_product_code": None,
            "detected_product_label": "Hũ yến",
            "date_visibility": "blurry_or_missing",
            "mfg_date_raw": "",
            "mfg_date_iso": None,
            "exp_date_raw": "",
            "exp_date_iso": None,
            "damage_detected": False,
            "damage_summary": "",
        }
        await client.post("/api/v1/sessions", json={"reset": True})
        await client.post("/api/v1/chat/messages", json={"message": "Hũ yến bị quá hạn rồi"})
        r_blur = await client.post(
            "/api/v1/chat/messages",
            json={"message": "", "image_data_url": TINY_VALID_PNG_DATA_URL},
        )
        b_blur = r_blur.json()
        assert b_blur["business_state"] == "AWAITING_EXPIRY_PHOTO"
        assert "chưa nhìn rõ" in b_blur["reply"].lower()
        assert "chụp cận cảnh" in b_blur["reply"].lower()


@pytest.mark.asyncio
async def test_damage_photo_and_product_recognition_photo_outside_expiry_flow(vision_app):
    transport = httpx.ASGITransport(app=vision_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # (a) Ảnh sản phẩm bị bể nắp chảy nước khi vận chuyển
        vision_app.state.mvp_engine.vision_analyzer = lambda **_: {
            "vision_status": "ok",
            "is_dt_product": True,
            "matched_product_code": "DT-YDT70",
            "detected_product_label": "DTNest Yến đông trùng",
            "date_visibility": "blurry_or_missing",
            "mfg_date_raw": "",
            "mfg_date_iso": None,
            "exp_date_raw": "",
            "exp_date_iso": None,
            "damage_detected": True,
            "damage_summary": "nứt vỡ cổ hũ thủy tinh và rỉ nước yến ra ngoài",
        }
        await client.post("/api/v1/sessions", json={"reset": True})
        r_dmg = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Mở thùng ra bị như thế này đây shop", "image_data_url": TINY_VALID_PNG_DATA_URL},
        )
        b_dmg = r_dmg.json()
        assert b_dmg["business_state"] == "HANDOFF_SAVED"
        assert b_dmg["reference_id"].startswith("SUP-")
        assert "nứt vỡ cổ hũ thủy tinh" in b_dmg["reply"]
        assert "đổi mới 1-1" in b_dmg["reply"].lower()

        # (b) Khách chụp ảnh Hộp quà yến không đường DT-YKD70HQ hỏi giá -> báo đúng 290.000đ từ Products.csv
        vision_app.state.mvp_engine.vision_analyzer = lambda **_: {
            "vision_status": "ok",
            "is_dt_product": True,
            "matched_product_code": "DT-YKD70HQ",
            "detected_product_label": "Hộp quà yến không đường",
            "date_visibility": "blurry_or_missing",
            "mfg_date_raw": "",
            "mfg_date_iso": None,
            "exp_date_raw": "",
            "exp_date_iso": None,
            "damage_detected": False,
            "damage_summary": "",
        }
        await client.post("/api/v1/sessions", json={"reset": True})
        r_prod = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Hộp này giá bao nhiêu vậy shop?", "image_data_url": TINY_VALID_PNG_DATA_URL},
        )
        b_prod = r_prod.json()
        assert b_prod["business_state"] == "CONSULTING"
        assert "DTNest - Hộp quà yến chưng không đường (6 hũ)" in b_prod["reply"]
        assert "290.000đ" in b_prod["reply"]
        assert len(b_prod["images"]) >= 1


@pytest.mark.asyncio
async def test_gemini_vision_rest_client_with_mock_transport():
    catalog = CatalogStore.from_csv_dir(BASE_DIR / "seed")

    # 1. Khi chưa điền GEMINI_API_KEY -> trả về trạng thái no_api_key an toàn
    no_key_res = await analyze_customer_image_with_gemini(
        image_bytes=TINY_VALID_PNG_BYTES,
        mime_type="image/png",
        catalog=catalog,
        api_key="",
    )
    assert no_key_res["vision_status"] == "no_api_key"

    # 2. Gọi qua MockTransport mô phỏng phản hồi Gemini 2.5 Flash chuẩn (cả khóa AIza... và AQ....)
    captured_requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append((str(request.url), dict(request.headers)))
        req_json = json.loads(request.content.decode("utf-8"))
        inline_part = req_json["contents"][0]["parts"][1]
        inline_obj = inline_part.get("inlineData") or inline_part.get("inline_data") or {}
        assert (inline_obj.get("mimeType") or inline_obj.get("mime_type")) == "image/png"
        gemini_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "is_dt_product": True,
                                        "matched_product_code": "DT-YDP70",
                                        "detected_product_label": "DTNest Yến chưng đường phèn",
                                        "date_visibility": "clear",
                                        "mfg_date_raw": "05.12.2024",
                                        "mfg_date_iso": "2024-12-05",
                                        "exp_date_raw": "05.12.2026",
                                        "exp_date_iso": "2026-12-05",
                                        "damage_detected": False,
                                        "damage_summary": "",
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        return httpx.Response(200, json=gemini_payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        res = await analyze_customer_image_with_gemini(
            image_bytes=TINY_VALID_PNG_BYTES,
            mime_type="image/png",
            catalog=catalog,
            api_key="AIzaSyTestFakeKeyForUnitCheck",
            model="gemini-2.5-flash",
            awaiting_expiry_photo=True,
            http_client=mock_http,
        )
        res_aq = await analyze_customer_image_with_gemini(
            image_bytes=TINY_VALID_PNG_BYTES,
            mime_type="image/png",
            catalog=catalog,
            api_key="AQ.TestAIStudioExpressFakeKey",
            model="gemini-flash-latest",
            awaiting_expiry_photo=True,
            http_client=mock_http,
        )
    assert "generativelanguage.googleapis.com" in captured_requests[0][0]
    assert captured_requests[0][1].get("x-goog-api-key") == "AIzaSyTestFakeKeyForUnitCheck"
    assert "generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent" in captured_requests[1][0]
    assert captured_requests[1][1].get("x-goog-api-key") == "AQ.TestAIStudioExpressFakeKey"
    assert res["vision_status"] == "ok"
    assert res_aq["vision_status"] == "ok"
    assert res["matched_product_code"] == "DT-YDP70"
    assert res["exp_date_iso"] == "2026-12-05"
    assert res["mfg_date_iso"] == "2024-12-05"
