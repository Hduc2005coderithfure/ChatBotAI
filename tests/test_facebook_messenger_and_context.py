import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.facebook_messenger import FB_ICE_BREAKERS, setup_messenger_welcome
from app.main import create_app

BASE_DIR = Path(__file__).resolve().parent.parent


@pytest_asyncio.fixture()
async def fb_app(tmp_path: Path):
    sent_to_graph_api: list[dict[str, Any]] = []

    async def mock_graph_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        sent_to_graph_api.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "payload": payload,
            }
        )
        return httpx.Response(200, json={"recipient_id": payload["recipient"]["id"], "message_id": "m_out_1"})

    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="fb-test-secret-key-minimum-32-characters",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "fb_mvp.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        FB_VERIFY_TOKEN="dt_fb_verify_secret_2026",
        FB_PAGE_ACCESS_TOKEN="test_page_token_mock_only",
        FB_APP_SECRET="fb_app_secret_for_hmac_test",
        PUBLIC_BASE_URL="https://chat.sieuthidt.com",
        RATE_LIMIT_MAX_REQUESTS=50,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        mock_fb_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_graph_handler))
        app.state.fb_http_client = mock_fb_client
        app.state.sent_to_graph_api = sent_to_graph_api
        try:
            yield app
        finally:
            await mock_fb_client.aclose()


def _sign_fb_body(body_dict: dict[str, Any], secret: str = "fb_app_secret_for_hmac_test") -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return raw, {"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={sig}"}


@pytest.mark.asyncio
async def test_facebook_webhook_verify_and_signature_guard(fb_app):
    transport = httpx.ASGITransport(app=fb_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Meta GET verification hợp lệ -> trả đúng chuỗi hub.challenge
        ok = await client.get(
            "/api/v1/webhooks/facebook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "dt_fb_verify_secret_2026",
                "hub.challenge": "987654321",
            },
        )
        assert ok.status_code == 200
        assert ok.text == "987654321"

        # 2. Sai verify_token -> chặn 403
        bad = await client.get(
            "/api/v1/webhooks/facebook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong_token",
                "hub.challenge": "987654321",
            },
        )
        assert bad.status_code == 403

        # 3. POST sai chữ ký X-Hub-Signature-256 -> chặn 403
        forged = await client.post(
            "/api/v1/webhooks/facebook",
            content=b'{"object":"page","entry":[]}',
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=deadbeef"},
        )
        assert forged.status_code == 403


@pytest.mark.asyncio
async def test_facebook_echo_ignored_and_persona_slang_multi_turn_context(fb_app):
    sent = fb_app.state.sent_to_graph_api
    transport = httpx.ASGITransport(app=fb_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Tin nhắn echo từ chính Fanpage phải bị bỏ qua để không tạo vòng lặp
        echo_event = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PAGE_DT_01"},
                            "recipient": {"id": "USER_PSID_1"},
                            "message": {"mid": "m_echo_1", "is_echo": True, "text": "Dạ em chào anh/chị"},
                        }
                    ],
                }
            ],
        }
        raw_echo, hdr_echo = _sign_fb_body(echo_event)
        r_echo = await client.post("/api/v1/webhooks/facebook", content=raw_echo, headers=hdr_echo)
        assert r_echo.status_code == 200
        assert r_echo.json()["processed"] == 0
        assert len(sent) == 0

        # 2. Khách Facebook hỏi bằng ngữ cảnh chân dung (biếu ông bà kiêng ngọt) + "300k đổ lại"
        ev1 = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PSID_CUSTOMER_A"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {
                                "mid": "m_cust_a_1",
                                "text": "Shop ơi tư vấn quà biếu ông bà kiêng ngọt tầm 300k đổ lại",
                            },
                        }
                    ],
                }
            ],
        }
        raw1, hdr1 = _sign_fb_body(ev1)
        r1 = await client.post("/api/v1/webhooks/facebook", content=raw1, headers=hdr1)
        assert r1.status_code == 200
        assert r1.json()["processed"] == 1
        # Phải gửi kèm ảnh HTTPS sản phẩm + tin nhắn văn bản gợi ý dòng không đường DT-YKD70 / DT-YKD70HQ
        assert any("attachment" in item["payload"]["message"] for item in sent)
        text_msgs_1 = [
            item["payload"]["message"]["text"]
            for item in sent
            if "text" in item["payload"]["message"]
        ]
        assert any("yến chưng không đường" in t.lower() and "[DT-YKD70" not in t for t in text_msgs_1)

        # 3. Meta retry lại đúng mid "m_cust_a_1" -> chống xử lý trùng
        count_before_retry = len(sent)
        r_dup = await client.post("/api/v1/webhooks/facebook", content=raw1, headers=hdr1)
        assert r_dup.status_code == 200
        assert len(sent) == count_before_retry

        # 4. Lượt nối tiếp dùng từ lóng "sp đầu tiên cách dùng sao shop" -> nhớ đúng sản phẩm của PSID_CUSTOMER_A
        sent.clear()
        ev2 = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PSID_CUSTOMER_A"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {"mid": "m_cust_a_2", "text": "sp đầu tiên cách dùng sao shop?"},
                        }
                    ],
                }
            ],
        }
        raw2, hdr2 = _sign_fb_body(ev2)
        r2 = await client.post("/api/v1/webhooks/facebook", content=raw2, headers=hdr2)
        assert r2.status_code == 200
        text_msgs_2 = [
            item["payload"]["message"]["text"]
            for item in sent
            if "text" in item["payload"]["message"]
        ]
        assert any("yến chưng không đường" in t.lower() and "lắc nhẹ" in t.lower() and "[DT-YKD70" not in t for t in text_msgs_2)


@pytest.mark.asyncio
async def test_facebook_order_draft_quick_reply_confirm_and_n8n_fb_workflow_audit(fb_app):
    sent = fb_app.state.sent_to_graph_api
    sheets = fb_app.state.sheets_store
    transport = httpx.ASGITransport(app=fb_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Khách trên Messenger nhắn đặt hàng -> nhận bản tóm tắt đơn nháp + Quick Reply CONFIRM_ORDER
        order_ev = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PSID_BUYER_99"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {
                                "mid": "m_buy_1",
                                "text": "Cho mình đặt 2 hũ DT-YDT70, tên Phạm Minh Tuấn, SĐT 0905123456, địa chỉ 15 Trần Phú, Nha Trang",
                            },
                        }
                    ],
                }
            ],
        }
        raw_ord, hdr_ord = _sign_fb_body(order_ev)
        res_draft = await client.post("/api/v1/webhooks/facebook", content=raw_ord, headers=hdr_ord)
        assert res_draft.status_code == 200
        assert len(sheets.list_orders()) == 0

        last_msg = [m["payload"]["message"] for m in sent if "text" in m["payload"]["message"]][-1]
        assert "TÓM TẮT ĐƠN NHÁP" in last_msg["text"]
        assert "120.000đ" in last_msg["text"]
        qrs = last_msg.get("quick_replies") or []
        confirm_qr = next((q for q in qrs if q["payload"].startswith("CONFIRM_ORDER|")), None)
        assert confirm_qr is not None

        # 2. Khách bấm nút Quick Reply "✅ Xác nhận đặt hàng" trên Messenger -> chốt đơn thật vào Orders.csv!
        sent.clear()
        confirm_ev = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PSID_BUYER_99"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {
                                "mid": "m_buy_confirm_2",
                                "text": "✅ Xác nhận đặt hàng",
                                "quick_reply": {"payload": confirm_qr["payload"]},
                            },
                        }
                    ],
                }
            ],
        }
        raw_cf, hdr_cf = _sign_fb_body(confirm_ev)
        res_cf = await client.post("/api/v1/webhooks/facebook", content=raw_cf, headers=hdr_cf)
        assert res_cf.status_code == 200

        orders = sheets.list_orders()
        assert len(orders) == 1
        assert orders[0]["customer_phone"] == "0905123456"
        assert orders[0]["total_vnd"] == "120000"
        confirm_texts = [m["payload"]["message"]["text"] for m in sent if "text" in m["payload"]["message"]]
        assert any(orders[0]["order_id"] in t for t in confirm_texts)

    # 3. Kiểm định cấu trúc JSON của workflow n8n dành cho Facebook Messenger
    fb_wf_path = BASE_DIR / "n8n" / "workflow_facebook_messenger.json"
    fb_wf = json.loads(fb_wf_path.read_text(encoding="utf-8"))
    raw_wf = json.dumps(fb_wf)
    assert "AIza" not in raw_wf and "EAA" not in raw_wf

    node_names = {n["name"] for n in fb_wf["nodes"]}
    required_nodes = {
        "Webhook GET Facebook Verify",
        "Webhook POST Facebook Events",
        "Postgres Ensure FB Session",
        "Code Context & Synonym Lookup",
        "AI Agent Consult & Draft",
        "Google Gemini Chat Model",
        "Postgres Chat Memory",
        "Code Build Messenger Payloads",
        "HTTP Send Facebook Message",
    }
    assert required_nodes.issubset(node_names)

    # Mọi kết nối trong connections đều trỏ tới node tồn tại hợp lệ
    for src_name, port_map in fb_wf["connections"].items():
        assert src_name in node_names, f"Missing source node: {src_name}"
        for port_branches in port_map.values():
            for branch in port_branches:
                for edge in branch:
                    assert edge["node"] in node_names, f"Missing target node: {edge['node']}"

    # 4. Kiểm định workflow chạy ngay với Postgres + Gemini đã cấu hình trên máy
    instant_path = BASE_DIR / "n8n" / "workflow_facebook_fanpage_instant.json"
    instant_wf = json.loads(instant_path.read_text(encoding="utf-8"))
    inst_nodes = {n["name"] for n in instant_wf["nodes"]}
    assert "1. Điền Token Fanpage FB" in inst_nodes
    assert "Postgres Load Catalog & Draft" in inst_nodes
    assert "HTTP Send Facebook Message" in inst_nodes
    for src_name, port_map in instant_wf["connections"].items():
        assert src_name in inst_nodes, f"Missing source node in instant wf: {src_name}"
        for port_branches in port_map.values():
            for branch in port_branches:
                for edge in branch:
                    assert edge["node"] in inst_nodes, f"Missing target node in instant wf: {edge['node']}"


@pytest.mark.asyncio
async def test_facebook_text_first_attachment_id_cache_and_admin_two_way_takeover(fb_app):
    from app.facebook_messenger import get_cached_fb_attachment_id, save_cached_fb_attachment_id

    sent = fb_app.state.sent_to_graph_api
    transport = httpx.ASGITransport(app=fb_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Kiểm chứng thứ tự tốc độ: GỬI CHỮ TRƯỚC (item 0 là text) -> GỬI ẢNH SAU (item 1.. là image attachment)
        ev = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PSID_FAST_USER"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {"mid": "m_fast_1", "text": "Tìm hiểu yến chưng đường phèn"},
                        }
                    ],
                }
            ],
        }
        raw, hdr = _sign_fb_body(ev)
        r = await client.post("/api/v1/webhooks/facebook", content=raw, headers=hdr)
        assert r.status_code == 200
        assert len(sent) >= 2
        assert "text" in sent[0]["payload"]["message"]
        assert "attachment" in sent[-1]["payload"]["message"]
        # Mọi tiêu đề nút Quick Reply đều <= 20 ký tự theo quy chuẩn Meta Graph API
        for q in sent[0]["payload"]["message"].get("quick_replies", []):
            assert len(q["title"]) <= 20

        # 2. Kiểm chứng cache attachment_id bền vững bất chấp đổi tên miền tunnel HTTPS
        fake_eaa = "EAATestTokenForCacheVerificationOnly123456"
        save_cached_fb_attachment_id(
            fake_eaa,
            "https://old-tunnel.trycloudflare.com/static/media/products/test_speed.jpg",
            "99887766554433",
        )
        assert (
            get_cached_fb_attachment_id(
                fake_eaa,
                "https://new-tunnel.trycloudflare.com/static/media/products/test_speed.jpg",
            )
            == "99887766554433"
        )

        # 3. Kiểm chứng Tiếp quản hội thoại 2 chiều (/admin <-> Messenger): Admin trả lời trên /admin bắn thẳng sang Graph API
        sessions_resp = await client.get("/api/v1/admin/sessions")
        assert sessions_resp.status_code == 200
        fb_sess_id = next(iter(fb_app.state.fb_session_psids.keys()))
        sent.clear()

        adm_reply = await client.post(
            f"/api/v1/admin/sessions/{fb_sess_id}/reply",
            json={"message": "Dạ nhân viên Siêu thị DT xin hỗ trợ anh/chị trực tiếp ạ!", "enable_takeover": True},
        )
        assert adm_reply.status_code == 200
        assert len(sent) == 1
        assert sent[0]["payload"]["recipient"]["id"] == "PSID_FAST_USER"
        assert "nhân viên Siêu thị DT" in sent[0]["payload"]["message"]["text"]

        # Khi đang bật Tiếp quản (human_takeover=True), khách nhắn thêm trên Messenger -> AI tự nhường quyền không xen vào
        sent.clear()
        ev_tk = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "PSID_FAST_USER"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {"mid": "m_fast_2", "text": "Giao gấp giúp chị về 10 Trần Phú nhé"},
                        }
                    ],
                }
            ],
        }
        raw_tk, hdr_tk = _sign_fb_body(ev_tk)
        r_tk = await client.post("/api/v1/webhooks/facebook", content=raw_tk, headers=hdr_tk)
        assert r_tk.status_code == 200
        assert len(sent) == 0


@pytest.mark.asyncio
async def test_facebook_reset_session_does_not_collide_and_allows_continued_chat(fb_app):
    sent = fb_app.state.sent_to_graph_api
    transport = httpx.ASGITransport(app=fb_app)
    psid = "PSID_RESET_FLOW_USER"

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Khách nhắn lần đầu và yêu cầu gặp nhân viên (tạo trạng thái HANDOFF_SAVED có nút Tạo phiên tư vấn mới)
        ev1 = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": psid},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {"mid": "m_rst_1", "text": "Cho mình gặp nhân viên hỗ trợ"},
                        }
                    ],
                }
            ],
        }
        raw1, hdr1 = _sign_fb_body(ev1)
        r1 = await client.post("/api/v1/webhooks/facebook", content=raw1, headers=hdr1)
        assert r1.status_code == 200
        assert len(sent) >= 1
        first_sid = next(s for s, p in fb_app.state.fb_session_psids.items() if p == psid)

        # 2. Khách bấm nút Quick Reply "🔄 Tạo phiên tư vấn mới" (payload RESET_SESSION)
        sent.clear()
        ev_reset = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": psid},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {
                                "mid": "m_rst_2",
                                "text": "🔄 Tạo phiên tư vấn mới",
                                "quick_reply": {"payload": "RESET_SESSION"},
                            },
                        }
                    ],
                }
            ],
        }
        raw_rst, hdr_rst = _sign_fb_body(ev_reset)
        r_rst = await client.post("/api/v1/webhooks/facebook", content=raw_rst, headers=hdr_rst)
        assert r_rst.status_code == 200
        assert len(sent) == 1
        assert "tạo phiên tư vấn mới" in sent[0]["payload"]["message"]["text"].lower()

        # 3. Khách nhắn tiếp "Alo" ngay sau khi tạo phiên mới -> Bot phải trả lời bình thường trên session mới
        sent.clear()
        ev_alo = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": psid},
                            "recipient": {"id": "PAGE_DT_01"},
                            "message": {"mid": "m_rst_3", "text": "Alo"},
                        }
                    ],
                }
            ],
        }
        raw_alo, hdr_alo = _sign_fb_body(ev_alo)
        r_alo = await client.post("/api/v1/webhooks/facebook", content=raw_alo, headers=hdr_alo)
        assert r_alo.status_code == 200
        assert len(sent) == 1
        assert "siêu thị dt" in sent[0]["payload"]["message"]["text"].lower()

        # 4. Bấm RESET_SESSION lần 2 liên tiếp vẫn không trùng khóa
        sent.clear()
        ev_reset2 = {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": psid},
                            "recipient": {"id": "PAGE_DT_01"},
                            "postback": {"title": "Tạo phiên mới", "payload": "RESET_SESSION"},
                        }
                    ],
                }
            ],
        }
        raw_rst2, hdr_rst2 = _sign_fb_body(ev_reset2)
        r_rst2 = await client.post("/api/v1/webhooks/facebook", content=raw_rst2, headers=hdr_rst2)
        assert r_rst2.status_code == 200
        assert len(sent) == 1

        # Xác nhận lịch sử phiên cũ vẫn được giữ nguyên trạng thái ENDED trên /admin
        sessions_resp = await client.get("/api/v1/admin/sessions")
        assert sessions_resp.status_code == 200
        all_sessions = sessions_resp.json().get("sessions", [])
        ended_old = [s for s in all_sessions if s["session_id"] == first_sid]
        assert len(ended_old) == 1
        assert ended_old[0]["status"] == "ENDED"

        # Phiên cũ vẫn giữ nguyên transcript sau khi token_hash được lưu trữ.
        detail_resp = await client.get(f"/api/v1/admin/sessions/{first_sid}")
        assert detail_resp.status_code == 200
        old_messages = detail_resp.json().get("messages", [])
        assert len(old_messages) >= 2
        assert any(
            item.get("role") == "user"
            and item.get("content") == "Cho mình gặp nhân viên hỗ trợ"
            for item in old_messages
        )


@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.messenger
@pytest.mark.asyncio
async def test_external_facebook_webhook_requires_app_secret_and_valid_signature(tmp_path: Path) -> None:
    """Khi nhận webhook từ mạng ngoài (qua tunnel) với Page Token thật, thiếu FB_APP_SECRET hoặc sai chữ ký phải bị chặn 403."""
    ext_headers = {"cf-connecting-ip": "173.252.87.10", "x-forwarded-for": "173.252.87.10", "Content-Type": "application/json"}
    body_bytes = json.dumps({"object": "page", "entry": []}).encode("utf-8")

    # 1. Thiếu FB_APP_SECRET trên lưu lượng mạng ngoài -> 403 FB_APP_SECRET_REQUIRED
    cfg_no_secret = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="fb-sec-test-secret-key-at-least-32-chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "fb_no_secret.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets_no_secret"),
        FB_PAGE_ACCESS_TOKEN="EAATestExternalToken1234567890",
        FB_APP_SECRET="",
        QWEN_ENABLED=False,
        GEMINI_API_KEY="",
    )
    app1 = create_app(cfg_no_secret)
    async with app1.router.lifespan_context(app1), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app1), base_url="http://testserver"
    ) as c1:
        r_missing = await c1.post("/api/v1/webhooks/facebook", content=body_bytes, headers=ext_headers)
        assert r_missing.status_code == 403
        assert r_missing.json()["error_code"] == "FB_APP_SECRET_REQUIRED"

    # 2. Có FB_APP_SECRET -> chữ ký sai bị 403, chữ ký đúng trả 200
    secret = "meta_prod_secret_999"
    cfg_with_secret = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="fb-sec-test-secret-key-at-least-32-chars",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "fb_with_secret.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets_with_secret"),
        FB_PAGE_ACCESS_TOKEN="EAATestExternalToken1234567890",
        FB_APP_SECRET=secret,
        QWEN_ENABLED=False,
        GEMINI_API_KEY="",
    )
    app2 = create_app(cfg_with_secret)
    async with app2.router.lifespan_context(app2), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app2), base_url="http://testserver"
    ) as c2:
        r_bad = await c2.post(
            "/api/v1/webhooks/facebook",
            content=body_bytes,
            headers={**ext_headers, "X-Hub-Signature-256": "sha256=deadbeef"},
        )
        assert r_bad.status_code == 403
        assert r_bad.json()["error_code"] == "FB_INVALID_SIGNATURE"

        good_sig = "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
        r_good = await c2.post(
            "/api/v1/webhooks/facebook",
            content=body_bytes,
            headers={**ext_headers, "X-Hub-Signature-256": good_sig},
        )
        assert r_good.status_code == 200


def _fb_event(messaging: dict[str, Any]) -> dict[str, Any]:
    return {"object": "page", "entry": [{"id": "PAGE_DT_01", "messaging": [messaging]}]}


@pytest.mark.asyncio
async def test_staff_reply_in_page_inbox_pauses_bot_but_bot_echo_does_not(fb_app):
    sent = fb_app.state.sent_to_graph_api
    transport = httpx.ASGITransport(app=fb_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        async def post(ev: dict[str, Any]) -> httpx.Response:
            raw, hdr = _sign_fb_body(ev)
            return await client.post("/api/v1/webhooks/facebook", content=raw, headers=hdr)

        # Khách B hỏi -> bot trả lời, mọi tin bot gửi đều gắn metadata của bot
        r1 = await post(_fb_event({"sender": {"id": "PSID_B"}, "recipient": {"id": "PAGE_DT_01"}, "message": {"mid": "m_b1", "text": "shop có yến đường phèn không"}}))
        assert r1.status_code == 200 and r1.json()["processed"] == 1
        assert sent and all(s["payload"]["message"].get("metadata") == "dt_bot" for s in sent)

        # Echo của chính tin bot (có metadata) -> không tiếp quản, bot vẫn trả lời tiếp
        await post(_fb_event({"sender": {"id": "PAGE_DT_01"}, "recipient": {"id": "PSID_B"}, "message": {"mid": "m_echo_bot", "is_echo": True, "app_id": 123456, "metadata": "dt_bot", "text": "Dạ có ạ"}}))
        n_before = len(sent)
        r2 = await post(_fb_event({"sender": {"id": "PSID_B"}, "recipient": {"id": "PAGE_DT_01"}, "message": {"mid": "m_b2", "text": "giá bao nhiêu shop"}}))
        assert r2.json()["processed"] == 1 and len(sent) > n_before

        # Công cụ khác (app_id riêng, không metadata) gửi -> cũng không tiếp quản
        await post(_fb_event({"sender": {"id": "PAGE_DT_01"}, "recipient": {"id": "PSID_B"}, "message": {"mid": "m_echo_tool", "is_echo": True, "app_id": 999, "text": "Tin tự động"}}))
        n_before = len(sent)
        await post(_fb_event({"sender": {"id": "PSID_B"}, "recipient": {"id": "PAGE_DT_01"}, "message": {"mid": "m_b3", "text": "có giao Nha Trang không"}}))
        assert len(sent) > n_before

        # Nhân viên gõ trong Hộp thư Page (không app_id, không metadata) -> bật tiếp quản, bot im
        r3 = await post(_fb_event({"sender": {"id": "PAGE_DT_01"}, "recipient": {"id": "PSID_B"}, "message": {"mid": "m_staff", "is_echo": True, "text": "Dạ chị đợi em kiểm tra kho nhé"}}))
        assert r3.status_code == 200 and r3.json()["processed"] == 0
        n_before = len(sent)
        await post(_fb_event({"sender": {"id": "PSID_B"}, "recipient": {"id": "PAGE_DT_01"}, "message": {"mid": "m_b4", "text": "ok em"}}))
        assert len(sent) == n_before


def _get_started_body(psid: str) -> tuple[bytes, dict[str, str]]:
    return _sign_fb_body(
        {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": psid},
                            "recipient": {"id": "PAGE_DT_01"},
                            "postback": {"title": "Bắt đầu", "payload": "GET_STARTED"},
                        }
                    ],
                }
            ],
        }
    )


@pytest.mark.asyncio
async def test_get_started_bot_greets_first_without_fake_customer_message(fb_app):
    sent = fb_app.state.sent_to_graph_api
    transport = httpx.ASGITransport(app=fb_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        raw, hdr = _get_started_body("USER_MOI_MO_CHAT")
        assert (await client.post("/api/v1/webhooks/facebook", content=raw, headers=hdr)).status_code == 200

        assert len(sent) == 1
        message = sent[0]["payload"]["message"]
        assert message["text"].startswith("Siêu thị DT chào anh/chị")
        assert message["quick_replies"]
        assert all(len(q["title"]) <= 20 for q in message["quick_replies"])

        # Khách chưa nhắn gì nên lịch sử chỉ có câu chào của bot, và không có giỏ
        sid = next(s for s, p in fb_app.state.fb_session_psids.items() if p == "USER_MOI_MO_CHAT")
        history = await fb_app.state.storage.get_session_history(sid)
        assert [m["role"] for m in history] == ["assistant"]
        assert await fb_app.state.storage.get_active_draft(sid) is None


@pytest.mark.asyncio
async def test_get_started_stays_silent_when_staff_took_over(fb_app):
    sent = fb_app.state.sent_to_graph_api
    transport = httpx.ASGITransport(app=fb_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        raw, hdr = _get_started_body("USER_CO_NHAN_VIEN")
        await client.post("/api/v1/webhooks/facebook", content=raw, headers=hdr)
        sid = next(s for s, p in fb_app.state.fb_session_psids.items() if p == "USER_CO_NHAN_VIEN")
        await fb_app.state.storage.set_human_takeover(sid, True)
        sent.clear()
        await client.post("/api/v1/webhooks/facebook", content=raw, headers=hdr)
        assert sent == []


@pytest.mark.asyncio
async def test_setup_messenger_welcome_registers_get_started_button():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200 if len(calls) == 1 else 400, json={"result": "success"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        real = Settings(FB_PAGE_ACCESS_TOKEN="EAA_gia_lap", FB_GRAPH_API_VERSION="v21.0")
        assert await setup_messenger_welcome(real, client) is True
        body = json.loads(calls[0].content)
        assert calls[0].url.path == "/v21.0/me/messenger_profile"
        assert body["get_started"] == {"payload": "GET_STARTED"}
        assert len(body["greeting"][0]["text"]) <= 160
        questions = body["ice_breakers"][0]["call_to_actions"]
        assert len(questions) == 3
        assert all(len(q["question"]) <= 80 and q["payload"] == f"ASK|{q['question']}" for q in questions)
        # Facebook từ chối thì báo lỗi trong log, không làm hỏng server
        assert await setup_messenger_welcome(real, client) is False
        # Token thử không được gọi ra ngoài
        assert await setup_messenger_welcome(Settings(FB_PAGE_ACCESS_TOKEN="test_token"), client) is False
        assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("question,expected", list(zip(FB_ICE_BREAKERS, ("Đường phèn", "Hộp quà", "miễn phí ship"))))
async def test_ice_breaker_is_answered_directly(fb_app, question, expected):
    sent = fb_app.state.sent_to_graph_api
    raw, hdr = _sign_fb_body(
        {
            "object": "page",
            "entry": [
                {
                    "id": "PAGE_DT_01",
                    "messaging": [
                        {
                            "sender": {"id": "USER_CHAM_CAU_HOI"},
                            "recipient": {"id": "PAGE_DT_01"},
                            "postback": {"title": question, "payload": f"ASK|{question}"},
                        }
                    ],
                }
            ],
        }
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fb_app), base_url="http://testserver") as client:
        assert (await client.post("/api/v1/webhooks/facebook", content=raw, headers=hdr)).status_code == 200
    assert expected in sent[0]["payload"]["message"]["text"]
    sid = next(s for s, p in fb_app.state.fb_session_psids.items() if p == "USER_CHAM_CAU_HOI")
    assert await fb_app.state.storage.get_active_draft(sid) is None
