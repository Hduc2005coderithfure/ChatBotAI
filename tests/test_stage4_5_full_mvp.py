import asyncio
import json
from pathlib import Path
import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app

BASE_DIR = Path(__file__).resolve().parent.parent


@pytest_asyncio.fixture()
async def full_mvp_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="full-mvp-test-secret-key-at-least-32-chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "mvp.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        RATE_LIMIT_MAX_REQUESTS=50,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.asyncio
async def test_draft_collection_bad_phone_unconfirmed_zero_rows_and_cross_session_forbidden(full_mvp_app):
    sheets = full_mvp_app.state.sheets_store
    transport = httpx.ASGITransport(app=full_mvp_app)

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_a,
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_b,
    ):
        await client_a.post("/api/v1/sessions", json={"reset": False})
        await client_b.post("/api/v1/sessions", json={"reset": False})

        # 1. Số lượng <= 0 bị từ chối
        bad_qty = await client_a.post("/api/v1/chat/messages", json={"message": "Đặt 0 hũ DT-YDT70"})
        assert "nguyên dương" in bad_qty.json()["reply"].lower()
        assert len(sheets.list_orders()) == 0

        # 2. Lượt 1: Đặt 2 hũ DT-YDT70 (60.000đ x 2 = 120.000đ) -> lưu nháp COLLECTING + trả kèm ảnh sản phẩm
        r1 = await client_a.post("/api/v1/chat/messages", json={"message": "Cho mình đặt 2 hũ DT-YDT70"})
        d1 = r1.json()["draft_order"]
        assert r1.json()["business_state"] == "DRAFT_COLLECTING"
        assert d1["status"] == "COLLECTING"
        assert d1["subtotal_vnd"] == 120_000
        assert d1["items"][0]["image_url"].startswith("/static/media/")
        assert len(sheets.list_orders()) == 0

        # 3. Lượt 2: Nhập tên + SĐT sai 6 chữ số -> cảnh báo SĐT, không cho confirm
        r2 = await client_a.post(
            "/api/v1/chat/messages",
            json={"message": "Tên Nguyễn Văn An, SĐT 090123"},
        )
        assert r2.json()["business_state"] == "DRAFT_COLLECTING"
        assert "10 chữ số" in r2.json()["reply"]
        premature = await client_a.post(
            "/api/v1/orders/confirm",
            json={"draft_id": d1["draft_id"], "version": r2.json()["draft_order"]["version"]},
        )
        assert premature.status_code == 422
        assert len(sheets.list_orders()) == 0

        # 4. Lượt 3: Cung cấp SĐT đúng 10 số + địa chỉ -> lên READY_TO_CONFIRM, Orders vẫn 0 dòng!
        r3 = await client_a.post(
            "/api/v1/chat/messages",
            json={"message": "SĐT 0901234567, địa chỉ 123 Nguyễn Văn Cừ, Quận 5, TP.HCM"},
        )
        draft_ready = r3.json()["draft_order"]
        assert r3.json()["business_state"] == "DRAFT_READY"
        assert draft_ready["status"] == "READY_TO_CONFIRM"
        assert draft_ready["order_id"].startswith("DT-")
        assert len(sheets.list_orders()) == 0

        # 5. Nhắn chữ "Ok chốt đơn luôn" trong khung chat KHÔNG ĐƯỢC tự ghi Orders
        chat_confirm = await client_a.post(
            "/api/v1/chat/messages",
            json={"message": "Ok chốt đơn luôn"},
        )
        assert chat_confirm.json()["business_state"] == "DRAFT_READY"
        assert len(sheets.list_orders()) == 0

        # 6. Phiên của Khách B cố tình gọi confirm vào draft_id của Khách A -> bị chặn 403 FORBIDDEN!
        hijack = await client_b.post(
            "/api/v1/orders/confirm",
            json={"draft_id": draft_ready["draft_id"], "version": draft_ready["version"]},
        )
        assert hijack.status_code == 403
        assert hijack.json()["error_code"] == "DRAFT_FORBIDDEN"
        assert len(sheets.list_orders()) == 0

        # 7. F5 tải lại trang của Khách A khôi phục nguyên vẹn lịch sử, hình ảnh và draft_order
        reloaded = (await client_a.get("/api/v1/sessions/current")).json()
        assert reloaded["draft_order"]["draft_id"] == draft_ready["draft_id"]
        assert reloaded["draft_order"]["status"] == "READY_TO_CONFIRM"


@pytest.mark.asyncio
async def test_price_change_reconfirm_and_concurrent_double_click_writes_single_row(full_mvp_app):
    sheets = full_mvp_app.state.sheets_store
    engine = full_mvp_app.state.mvp_engine
    transport = httpx.ASGITransport(app=full_mvp_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})
        r = await client.post(
            "/api/v1/chat/messages",
            json={
                "message": "Đặt 2 hũ DT-YDT70, tên Trần Thị Bích, SĐT 0912345678, giao đến 45 Lê Lợi, Quận 1, TP.HCM"
            },
        )
        draft_v1 = r.json()["draft_order"]
        stable_order_id = draft_v1["order_id"]
        assert draft_v1["total_vnd"] == 120_000

        # 1. Đổi giá DT-YDT70 trên bảng Products từ 60000 -> 65000 ngay trước lúc khách bấm xác nhận
        assert sheets.update_product_price_for_demo("DT-YDT70", 65_000) is True

        c_price = await client.post(
            "/api/v1/orders/confirm",
            json={"draft_id": draft_v1["draft_id"], "version": draft_v1["version"]},
        )
        assert c_price.status_code == 200
        body_price = c_price.json()
        assert body_price["business_state"] == "PRICE_CHANGED"
        assert body_price["reference_id"] is None
        assert len(sheets.list_orders()) == 0

        draft_v2 = body_price["draft_order"]
        assert draft_v2["version"] == draft_v1["version"] + 1
        assert draft_v2["total_vnd"] == 130_000
        assert draft_v2["order_id"] == stable_order_id

        # 2. Khách bấm đúp "Xác nhận đặt hàng" 2 lần ĐỒNG THỜI
        engine.confirm_artificial_delay_seconds = 0.08
        try:
            res1, res2 = await asyncio.gather(
                client.post(
                    "/api/v1/orders/confirm",
                    json={"draft_id": draft_v2["draft_id"], "version": draft_v2["version"]},
                ),
                client.post(
                    "/api/v1/orders/confirm",
                    json={"draft_id": draft_v2["draft_id"], "version": draft_v2["version"]},
                ),
            )
        finally:
            engine.confirm_artificial_delay_seconds = 0.0

        codes = sorted([res1.status_code, res2.status_code])
        assert codes in ([200, 409], [200, 200])

        res3 = await client.post(
            "/api/v1/orders/confirm",
            json={"draft_id": draft_v2["draft_id"], "version": draft_v2["version"]},
        )
        assert res3.status_code == 200
        assert res3.json()["business_state"] == "ORDER_CONFIRMED"
        assert res3.json()["reference_id"] == stable_order_id

        orders = sheets.list_orders()
        assert len(orders) == 1
        assert orders[0]["order_id"] == stable_order_id
        assert orders[0]["customer_phone"] == "0912345678"
        assert orders[0]["total_vnd"] == "130000"


@pytest.mark.asyncio
async def test_retry_after_sheets_write_timeout_never_duplicates_order(full_mvp_app):
    sheets = full_mvp_app.state.sheets_store
    transport = httpx.ASGITransport(app=full_mvp_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})
        r = await client.post(
            "/api/v1/chat/messages",
            json={
                "message": "Đặt 3 hũ KN-YDP70, tên Lê Hoàng Nam, SĐT 0987654321, địa chỉ 88 Võ Văn Tần, Quận 3, TP.HCM"
            },
        )
        draft = r.json()["draft_order"]
        oid = draft["order_id"]

        sheets.simulate_order_write_mode = "timeout_before_write"
        t1 = await client.post(
            "/api/v1/orders/confirm",
            json={"draft_id": draft["draft_id"], "version": draft["version"]},
        )
        assert t1.status_code == 200
        assert t1.json()["business_state"] == "ORDER_PENDING_VERIFY"
        assert t1.json()["reference_id"] is None
        assert len(sheets.list_orders()) == 0

        sheets.simulate_order_write_mode = "timeout_after_write"
        t2 = await client.post(
            "/api/v1/orders/confirm",
            json={"draft_id": draft["draft_id"], "version": draft["version"]},
        )
        assert t2.status_code == 200
        assert t2.json()["business_state"] == "ORDER_PENDING_VERIFY"
        assert t2.json()["reference_id"] is None
        assert len(sheets.list_orders()) == 1

        sheets.simulate_order_write_mode = "normal"
        t3 = await client.post(
            "/api/v1/orders/confirm",
            json={"draft_id": draft["draft_id"], "version": draft["version"]},
        )
        assert t3.status_code == 200
        assert t3.json()["business_state"] == "ORDER_CONFIRMED"
        assert t3.json()["reference_id"] == oid
        assert len(sheets.list_orders()) == 1


@pytest.mark.asyncio
async def test_support_handoff_saves_queue_even_when_notification_fails_and_audit_workflow(full_mvp_app):
    sheets = full_mvp_app.state.sheets_store
    engine = full_mvp_app.state.mvp_engine
    transport = httpx.ASGITransport(app=full_mvp_app)

    def broken_notifier(_ticket: dict) -> bool:
        raise RuntimeError("Telegram Notification Webhook 500 Error")

    engine.staff_notifier = broken_notifier

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        q_miss = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Thành phần của nước trái cây yến sào BJVD là gì?"},
        )
        assert q_miss.json()["business_state"] == "CONSULT_MISSING_FIELD"

        consent = await client.post("/api/v1/chat/messages", json={"message": "Đồng ý"})
        c_body = consent.json()
        assert c_body["status"] == "ok"
        assert c_body["business_state"] == "HANDOFF_SAVED"
        assert c_body["handoff"]["requested"] is True
        assert c_body["handoff"]["saved_to_queue"] is True
        assert c_body["handoff"]["staff_notified"] is False

        complaint = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Mình muốn khiếu nại đơn hôm qua giao sai hàng"},
        )
        assert complaint.json()["handoff"]["saved_to_queue"] is True
        assert complaint.json()["handoff"]["staff_notified"] is False

        support_rows = sheets.list_support_requests()
        assert len(support_rows) == 2
        assert support_rows[0]["trigger_type"] == "MISSING_DATA_ACCEPTED"
        assert support_rows[0]["notify_status"] == "FAILED"
        assert support_rows[1]["trigger_type"] == "COMPLAINT"
        assert support_rows[1]["status"] == "NEW"

    wf_path = BASE_DIR / "n8n" / "workflow_website_mvp.json"
    wf = json.loads(wf_path.read_text(encoding="utf-8"))
    assert len(wf["nodes"]) == 40
    raw = json.dumps(wf)
    assert "AIza" not in raw and "replace_me" not in raw and "dev-internal-n8n-token" not in raw


@pytest.mark.asyncio
async def test_visual_images_for_products_factory_process_certificates_campus_and_visitors(full_mvp_app):
    transport = httpx.ASGITransport(app=full_mvp_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        # 1. Hỏi chi tiết 1 mã sản phẩm -> trả bộ sưu tập ảnh DSLR thật & phục vụ HTTP 200
        r_prod = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Cho mình xem thông tin và hình ảnh của Hộp quà chè yến HCYTT"},
        )
        prod_imgs = r_prod.json()["images"]
        assert len(prod_imgs) >= 2
        img_http = await client.get(prod_imgs[0]["url"])
        assert img_http.status_code == 200
        assert img_http.headers["content-type"].startswith("image/")

        # 2. Hỏi quy trình sản xuất yến sào 5 công đoạn -> trả ảnh thực tế nhà máy
        r_proc = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Quy trình sản xuất yến sào 5 công đoạn tại Nhà máy D&T như thế nào?"},
        )
        assert len(r_proc.json()["images"]) >= 4
        assert "5 công đoạn" in r_proc.json()["reply"].lower() or "goldseal" in r_proc.json()["reply"].lower()

        # 3. Hỏi chứng nhận ISO, HACCP, Hữu cơ -> trả bộ ảnh giấy chứng nhận thực tế
        r_cert = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Nhà máy có chứng nhận ISO, HACCP, ATTP và Hữu cơ nào?"},
        )
        assert len(r_cert.json()["images"]) >= 4
        assert "iso 22000" in r_cert.json()["reply"].lower() and "quacert" in r_cert.json()["reply"].lower()

        # 4. Hỏi khách tham quan & khuôn viên nhà máy -> trả ảnh thực tế và lưu giữ qua F5
        r_tour = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Khách tham quan nhà máy và dùng thử tại Siêu thị DT như thế nào?"},
        )
        assert len(r_tour.json()["images"]) >= 4

        reloaded = (await client.get("/api/v1/sessions/current")).json()
        assistant_msgs = [m for m in reloaded["messages"] if m["role"] == "assistant"]
        assert any(len(m["images"]) >= 4 for m in assistant_msgs)
