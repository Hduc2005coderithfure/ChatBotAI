import asyncio
import json
from pathlib import Path
import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app
from scripts.mock_n8n_stage2_server import mock_n8n_app


@pytest_asyncio.fixture()
async def test_env(tmp_path: Path):
    """
    Khởi tạo FastAPI gắn với SQLite tạm và nối trực tiếp qua HTTP Transport tới
    Mock n8n Webhook Simulator (kiểm tra trọn vòng HTTP POST + Header Auth).
    """
    sqlite_file = tmp_path / "test_stage2.db"
    settings = Settings(
        ORCHESTRATOR_MODE="n8n",
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(sqlite_file),
        N8N_WEBHOOK_URL="http://mock-n8n.internal/webhook/website-mvp",
        N8N_WEBHOOK_SECRET="dev-internal-n8n-token",
        RATE_LIMIT_MAX_REQUESTS=5,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        # Gắn transport của mock_n8n_app vào n8n_client để test HTTP thật trong bộ nhớ
        await app.state.n8n_client.close()
        app.state.n8n_client._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock_n8n_app),
            timeout=5.0,
        )
        yield app


@pytest.mark.asyncio
async def test_health_and_end_to_end_chat_loop(test_env):
    transport = httpx.ASGITransport(app=test_env)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        health = await client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # 1. Tạo phiên mới
        sess_res = await client.post("/api/v1/sessions", json={"reset": False})
        assert sess_res.status_code == 200
        sess_data = sess_res.json()
        assert sess_data["is_new"] is True
        session_id = sess_data["session_id"]

        # 2. Gửi tin nhắn đi trọn vòng FastAPI -> Webhook POST -> FastAPI
        chat_res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Xin chào Siêu thị DT", "client_msg_id": "msg-001"},
        )
        assert chat_res.status_code == 200
        body = chat_res.json()
        assert body["status"] == "ok"
        assert "Xin chào Siêu thị DT" in body["reply"]
        assert body["handoff"]["requested"] is False
        assert body["session_id"] == session_id
        assert body["reference_id"].startswith("REQ-")

        # 3. Giả lập F5 tải lại trang -> Khôi phục lịch sử hội thoại trong cùng phiên
        reload_res = await client.get("/api/v1/sessions/current")
        assert reload_res.status_code == 200
        reload_data = reload_res.json()
        assert reload_data["session_id"] == session_id
        assert len(reload_data["messages"]) == 2
        assert reload_data["messages"][0]["role"] == "user"
        assert reload_data["messages"][0]["content"] == "Xin chào Siêu thị DT"
        assert reload_data["messages"][1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_two_sessions_isolated_and_reset_creates_clean_session(test_env):
    transport = httpx.ASGITransport(app=test_env)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_a,
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_b,
    ):
        sa = (await client_a.post("/api/v1/sessions", json={"reset": False})).json()["session_id"]
        sb = (await client_b.post("/api/v1/sessions", json={"reset": False})).json()["session_id"]
        assert sa != sb

        await client_a.post("/api/v1/chat/messages", json={"message": "Tin nhắn riêng của khách A"})
        await client_b.post("/api/v1/chat/messages", json={"message": "Tin nhắn riêng của khách B"})

        hist_a = (await client_a.get("/api/v1/sessions/current")).json()["messages"]
        hist_b = (await client_b.get("/api/v1/sessions/current")).json()["messages"]

        assert any("khách A" in m["content"] for m in hist_a)
        assert not any("khách B" in m["content"] for m in hist_a)
        assert any("khách B" in m["content"] for m in hist_b)
        assert not any("khách A" in m["content"] for m in hist_b)

        # Khách A bấm "Bắt đầu phiên mới"
        reset_a = (await client_a.post("/api/v1/sessions", json={"reset": True})).json()
        assert reset_a["session_id"] != sa
        assert reset_a["messages"] == []


@pytest.mark.asyncio
async def test_post_order_address_change_updates_existing_order_before_n8n(test_env):
    n8n_requests: list[dict] = []

    class RecordingAsyncTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(await request.aread())
            n8n_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "reply": "Đã đồng bộ đơn hàng.",
                    "business_state": "ORDER_SYNCED",
                    "session_id": body["session_id"],
                },
                request=request,
            )

    await test_env.state.n8n_client.close()
    test_env.state.n8n_client._client = httpx.AsyncClient(transport=RecordingAsyncTransport())
    transport = httpx.ASGITransport(app=test_env)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        session_id = (await client.post("/api/v1/sessions", json={"reset": False})).json()["session_id"]
        order_id = "DT-20261216-A1B2C3"
        await test_env.state.storage.upsert_confirmed_order_record(
            {
                "order_id": order_id,
                "created_at": "2026-12-16T00:00:00+07:00",
                "session_id": session_id,
                "draft_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "channel": "WEB",
                "customer_name": "Khách kiểm thử",
                "customer_phone": "0900000000",
                "shipping_address": "Khánh Vĩnh, Khánh Hòa",
                "items_summary": "DT-YDT70 x 1",
                "items_json": "[]",
                "subtotal_vnd": 60000,
                "shipping_fee_vnd": "CAN_XAC_NHAN",
                "total_vnd": 60000,
                "payment_method": "COD",
                "order_status": "NEW",
            }
        )

        change = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Đổi địa chỉ sang 123 đường Lê Lợi, Long Thành"},
        )
        assert change.status_code == 200
        assert change.json()["business_state"] == "POST_ORDER_AWAIT_CONFIRM"
        assert change.json()["reference_id"] == order_id

        confirm = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Xác nhận đổi"},
        )
        assert confirm.status_code == 200
        assert confirm.json()["business_state"] == "POST_ORDER_UPDATED"
        assert confirm.json()["reference_id"] == order_id

        updated = await test_env.state.storage.get_confirmed_order_by_id(order_id)
        session_orders = await test_env.state.storage.list_session_confirmed_orders(session_id)
        assert updated["shipping_address"] == "123 đường Lê Lợi, Long Thành"
        assert len(session_orders) == 1
        assert [request["action"] for request in n8n_requests] == ["sync_order_update"]
        assert n8n_requests[0]["order_row"]["order_id"] == order_id
        assert n8n_requests[0]["order_row"]["shipping_address"] == "123 đường Lê Lợi, Long Thành"


@pytest.mark.asyncio
async def test_validation_rate_limit_and_internal_auth_error(tmp_path: Path, test_env):
    transport = httpx.ASGITransport(app=test_env)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Chưa có phiên -> 401
        no_sess = await client.post("/api/v1/chat/messages", json={"message": "Alo"})
        assert no_sess.status_code == 401

        await client.post("/api/v1/sessions", json={"reset": False})

        # Tin nhắn rỗng / toàn khoảng trắng -> 422
        empty_res = await client.post("/api/v1/chat/messages", json={"message": "    "})
        assert empty_res.status_code == 422
        assert empty_res.json()["error_code"] == "VALIDATION_ERROR"

        # Tin nhắn > 1000 ký tự -> 422
        long_res = await client.post("/api/v1/chat/messages", json={"message": "a" * 1001})
        assert long_res.status_code == 422

        # Gửi vượt ngưỡng 5 request / 60s -> 429 RATE_LIMITED
        statuses = []
        for idx in range(6):
            r = await client.post("/api/v1/chat/messages", json={"message": f"Câu số {idx}"})
            statuses.append(r.status_code)
        assert 429 in statuses

    # Sai X-Internal-Token giữa FastAPI và n8n -> 502 UPSTREAM_AUTH_FAILED
    bad_settings = Settings(
        ORCHESTRATOR_MODE="n8n",
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "bad_auth.db"),
        N8N_WEBHOOK_URL="http://mock-n8n.internal/webhook/website-mvp",
        N8N_WEBHOOK_SECRET="wrong-secret-token",
    )
    bad_app = create_app(bad_settings)
    async with bad_app.router.lifespan_context(bad_app):
        await bad_app.state.n8n_client.close()
        bad_app.state.n8n_client._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock_n8n_app),
            timeout=5.0,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bad_app), base_url="http://testserver"
        ) as bad_client:
            await bad_client.post("/api/v1/sessions", json={"reset": False})
            err_res = await bad_client.post("/api/v1/chat/messages", json={"message": "Kiểm tra token sai"})
            assert err_res.status_code == 502
            assert err_res.json()["error_code"] == "UPSTREAM_AUTH_FAILED"


@pytest.mark.asyncio
async def test_frontend_serving_handoff_and_upstream_timeout(tmp_path: Path, test_env):
    transport = httpx.ASGITransport(app=test_env)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Phục vụ giao diện Website tiếng Việt & static files
        index_res = await client.get("/")
        assert index_res.status_code == 200
        assert "Siêu thị DT" in index_res.text

        css_res = await client.get("/static/css/styles.css")
        js_res = await client.get("/static/js/app.js")
        assert css_res.status_code == 200
        assert js_res.status_code == 200

        # Kiểm tra nhánh chuyển nhân viên (handoff)
        await client.post("/api/v1/sessions", json={"reset": False})
        handoff_res = await client.post(
            "/api/v1/support/handoff",
            json={"reason": "Cần hỏi xuất hóa đơn VAT", "contact_phone": "0901234567"},
        )
        assert handoff_res.status_code == 200
        hbody = handoff_res.json()
        assert hbody["status"] == "ok"
        assert hbody["handoff"]["requested"] is True
        assert hbody["handoff"]["support_id"].startswith("SUP-S2-")

    # Kiểm tra timeout (504 UPSTREAM_TIMEOUT) khi n8n phản hồi quá hạn
    async def slow_handler(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return httpx.Response(200, json={"status": "ok", "reply": "Quá trễ"})

    timeout_settings = Settings(
        ORCHESTRATOR_MODE="n8n",
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "timeout_test.db"),
        N8N_WEBHOOK_URL="http://slow-n8n.internal/webhook/website-mvp",
        N8N_WEBHOOK_SECRET="dev-internal-n8n-token",
        N8N_CONNECT_TIMEOUT_SECONDS=0.02,
        N8N_READ_TIMEOUT_SECONDS=0.05,
    )
    slow_app = create_app(timeout_settings)
    async with slow_app.router.lifespan_context(slow_app):
        await slow_app.state.n8n_client.close()
        slow_app.state.n8n_client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(slow_handler),
            timeout=0.05,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=slow_app), base_url="http://testserver"
        ) as slow_client:
            await slow_client.post("/api/v1/sessions", json={"reset": False})
            t_res = await slow_client.post("/api/v1/chat/messages", json={"message": "Thử timeout"})
            assert t_res.status_code == 504
            assert t_res.json()["error_code"] == "UPSTREAM_TIMEOUT"



@pytest.mark.asyncio
@pytest.mark.parametrize("yes_msg", ["ừ hủy đơn đi", "đồng ý"])
async def test_cancel_confirmed_order_syncs_sheet_row(test_env, yes_msg):
    """Hủy đơn đã chốt (kể cả câu đồng ý có chữ "hủy" đi qua nhánh hủy tất định) phải gửi sync_order_update để Sheet ghi CANCELLED."""
    n8n_requests: list[dict] = []

    class RecordingAsyncTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(await request.aread())
            n8n_requests.append(body)
            return httpx.Response(200, json={"status": "ok", "reply": "ok", "business_state": "ORDER_SYNCED", "session_id": body["session_id"]}, request=request)

    await test_env.state.n8n_client.close()
    test_env.state.n8n_client._client = httpx.AsyncClient(transport=RecordingAsyncTransport())
    transport = httpx.ASGITransport(app=test_env)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        session_id = (await client.post("/api/v1/sessions", json={"reset": False})).json()["session_id"]
        order_id = "DT-20261225-C4C4C4"
        await test_env.state.storage.upsert_confirmed_order_record(
            {
                "order_id": order_id, "created_at": "2026-12-25T00:00:00+07:00", "session_id": session_id,
                "draft_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "channel": "WEB", "customer_name": "Khách kiểm thử",
                "customer_phone": "0900000000", "shipping_address": "12 Trần Phú, Nha Trang", "items_summary": "DT-YDT70 x 1",
                "items_json": "[]", "subtotal_vnd": 60000, "shipping_fee_vnd": "CAN_XAC_NHAN", "total_vnd": 60000,
                "payment_method": "COD", "order_status": "NEW",
            }
        )
        ask = await client.post("/api/v1/chat/messages", json={"message": "hủy đơn giúp mình nha"})
        assert ask.json()["business_state"] == "POST_ORDER_AWAIT_CONFIRM"
        done = await client.post("/api/v1/chat/messages", json={"message": yes_msg})
        assert done.json()["business_state"] == "POST_ORDER_UPDATED"
        assert (await test_env.state.storage.get_confirmed_order_by_id(order_id))["order_status"] == "CANCELLED"
        syncs = [r for r in n8n_requests if r.get("action") == "sync_order_update"]
        assert len(syncs) == 1 and syncs[0]["order_row"]["order_status"] == "CANCELLED"
        assert syncs[0]["session_id"] == session_id
