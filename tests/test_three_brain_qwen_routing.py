from __future__ import annotations

import json
from pathlib import Path
import shutil

import httpx
import pytest

from app.config import Settings
from app.gemini_chat import DirectGeminiChatClient
from app.main import create_app
from app.qwen_chat import (
    DirectQwenChatClient,
    resolve_qwen_chat_completions_url,
    strip_qwen_thinking_blocks,
)

BASE_DIR = Path(__file__).resolve().parent.parent


def _prepare_runtime_sheets(tmp_path: Path) -> Path:
    sheets_dir = tmp_path / "sheets"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    for csv_name in ("Products.csv", "Policies_FAQ.csv"):
        shutil.copy2(BASE_DIR / "seed" / csv_name, sheets_dir / csv_name)
    return sheets_dir


def test_qwen_url_resolver_and_thinking_stripper():
    assert (
        resolve_qwen_chat_completions_url("http://192.168.1.50:8001")
        == "http://192.168.1.50:8001/v1/chat/completions"
    )
    assert (
        resolve_qwen_chat_completions_url("http://192.168.1.50:8001/v1/")
        == "http://192.168.1.50:8001/v1/chat/completions"
    )
    assert (
        resolve_qwen_chat_completions_url("https://qwen.company.vn/v1/chat/completions")
        == "https://qwen.company.vn/v1/chat/completions"
    )
    assert (
        resolve_qwen_chat_completions_url("http://127.0.0.1:11434/api/chat")
        == "http://127.0.0.1:11434/api/chat"
    )

    raw_qwen3 = '<think>\nKhách đang hỏi xã giao ăn cơm chưa, không gợi ý yến.\n</think>\n{"intent":"consult","reply":"Dạ em ăn rồi ạ."}'
    assert strip_qwen_thinking_blocks(raw_qwen3) == '{"intent":"consult","reply":"Dạ em ăn rồi ạ."}'


@pytest.mark.asyncio
async def test_three_brain_smart_routing_web_and_facebook_messenger(tmp_path: Path):
    """
    Kiểm chứng trọn vẹn Kiến trúc 3 Bộ não trên cả Website Chat & Facebook Messenger Webhook:
    1. Bộ não 1 (Local Instant): Câu đơn giản ('Chào shop', 'đơn bn đc fs') -> 0 gọi Qwen, 0 gọi Gemini.
    2. Bộ não 2 (Qwen Công ty): Câu ngoài lề Messenger ('trưa nay ăn cơm chưa'), câu nối mạch ('hộp đi', 'Lịch sử rong nho'),
       kể cả khi Qwen3 bọc thẻ <think>...</think> hoặc từ chối response_format lần đầu.
    3. Bộ não 3 (Google Gemini): Câu tư vấn đa điều kiện ('Tư vấn quà biếu ông bà kiêng ngọt dưới 300k') & lên đơn nháp ('Cho mình đặt 1 hộp TTRN').
    """
    sheets_dir = _prepare_runtime_sheets(tmp_path)
    settings = Settings(
        ORCHESTRATOR_MODE="auto",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "three_brains.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(sheets_dir),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="three-brain-routing-secret-key-min-32-chars",
        QWEN_ENABLED=True,
        QWEN_API_BASE_URL="http://qwen.company.local:8001/v1",
        QWEN_API_KEY="company-qwen-token",
        QWEN_MODEL="Qwen2.5-14B-Instruct",
        GEMINI_API_KEY="AIzaSyFakeLiveLookingKeyForUnitTest123456",
        GEMINI_CHAT_MODEL="gemini-2.5-flash",
        FB_APP_SECRET="",
    )

    call_counters = {"qwen": 0, "gemini": 0}
    first_qwen_req = {"rejected_extra_params_once": False}

    def qwen_handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("Authorization") == "Bearer company-qwen-token"
        body = json.loads(req.content.decode("utf-8"))
        # Mô phỏng vLLM nội bộ từ chối response_format/chat_template_kwargs ở lần đầu -> client tự gỡ và gọi lại thành công
        if not first_qwen_req["rejected_extra_params_once"] and "response_format" in body:
            first_qwen_req["rejected_extra_params_once"] = True
            return httpx.Response(400, json={"error": "extra parameters not permitted"})

        call_counters["qwen"] += 1
        user_xml = body["messages"][1]["content"]
        if "ăn cơm chưa" in user_xml.lower():
            payload_obj = {
                "intent": "consult",
                "reply": "Dạ cảm ơn anh/chị, em ăn trưa rồi ạ. Em hỗ trợ mình xem yến sào và rong nho tại Siêu thị DT nhé.",
                "referenced_codes": ["KN-YDP70"],  # Cố tình nhồi mã để kiểm tra hậu kiểm ép về 0 ảnh!
                "referenced_policy_ids": [],
                "draft_proposal": None,
                "handoff_reason": None,
            }
            content_str = f"<think>Câu xã giao ngoài lề</think>\n{json.dumps(payload_obj, ensure_ascii=False)}"
        elif "<tin_nhan_khach>\nhộp đi\n</tin_nhan_khach>" in user_xml.lower():
            # Phải nhận được danh sách hộp thạch TTRN / TM4V nhờ khóa ngữ cảnh active_product_line
            assert "TTRN" in user_xml
            content_str = json.dumps(
                {
                    "intent": "consult",
                    "reply": "Dạ thạch rong nho dạng hộp bên em có hộp 15 cây 70.000đ và hộp thạch mềm 216.000đ ạ.",
                    "referenced_codes": ["TTRN", "TM4V"],
                    "referenced_policy_ids": [],
                    "draft_proposal": None,
                    "handoff_reason": None,
                },
                ensure_ascii=False,
            )
        elif "<tin_nhan_khach>\nthạch rong nho túi lưới\n</tin_nhan_khach>" in user_xml.lower():
            content_str = json.dumps(
                {
                    "intent": "consult",
                    "reply": "Dạ thạch thanh rong nho túi lưới có Túi 500g giá 60.000đ và Túi 1000g giá 120.000đ ạ.",
                    "referenced_codes": ["TTRN500", "TTRN1000"],
                    "referenced_policy_ids": [],
                    "draft_proposal": None,
                    "handoff_reason": None,
                },
                ensure_ascii=False,
            )
        else:
            content_str = json.dumps(
                {
                    "intent": "consult",
                    "reply": "Dạ Qwen nội bộ đang hỗ trợ thông tin nhanh cho anh/chị ạ.",
                    "referenced_codes": [],
                    "referenced_policy_ids": [],
                    "draft_proposal": None,
                    "handoff_reason": None,
                },
                ensure_ascii=False,
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": content_str}}]})

    def gemini_handler(req: httpx.Request) -> httpx.Response:
        call_counters["gemini"] += 1
        body = json.loads(req.content.decode("utf-8"))
        user_xml = body["contents"][0]["parts"][0]["text"]
        if "<tin_nhan_khach>\ncho mình đặt 1 hộp ttrn\n</tin_nhan_khach>" in user_xml.lower():
            out_obj = {
                "intent": "draft_update",
                "reply": "Dạ em đã ghi nhận 1 hộp Thạch thanh rong nho 3 vị (70.000đ). Anh/chị cho em xin tên và SĐT nhé.",
                "referenced_codes": ["TTRN"],
                "referenced_policy_ids": [],
                "draft_proposal": {
                    "customer_name": None,
                    "customer_phone": None,
                    "shipping_address": None,
                    "items": [{"product_code": "TTRN", "qty": 1}],
                },
                "handoff_reason": None,
            }
        elif "<tin_nhan_khach>\ntư vấn quà biếu ông bà kiêng ngọt dưới 300k\n</tin_nhan_khach>" in user_xml.lower():
            out_obj = {
                "intent": "consult",
                "reply": "Dạ em gợi ý Hộp quà yến chưng không đường Isomalt (6 hũ) giá 290.000đ rất hợp biếu ông bà ạ.",
                "referenced_codes": ["DT-YKD70HQ"],
                "referenced_policy_ids": [],
                "draft_proposal": None,
                "handoff_reason": None,
            }
        else:
            out_obj = {
                "intent": "consult",
                "reply": "Dạ Gemini hỗ trợ tư vấn chuyên sâu cho anh/chị ạ.",
                "referenced_codes": [],
                "referenced_policy_ids": [],
                "draft_proposal": None,
                "handoff_reason": None,
            }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps(out_obj, ensure_ascii=False)}]}}]},
        )

    app = create_app(custom_settings=settings)
    async with app.router.lifespan_context(app):
        app.state.qwen_chat = DirectQwenChatClient(
            settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(qwen_handler)),
        )
        app.state.gemini_chat = DirectGeminiChatClient(
            settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(gemini_handler)),
        )

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            h = (await client.get("/api/v1/health")).json()
            assert h["qwen_brain_ready"] is True
            assert h["direct_gemini_fallback_ready"] is True

            await client.post("/api/v1/sessions", json={"reset": True})

            # 1. BỘ NÃO 1 (LOCAL): Câu chào đơn giản -> 0 gọi Qwen, 0 gọi Gemini
            r1 = (await client.post("/api/v1/chat/messages", json={"message": "Chào shop"})).json()
            assert r1["integration_mode"] == "tier1_instant_brain"
            assert call_counters == {"qwen": 0, "gemini": 0}

            # 2. BỘ NÃO 2 (QWEN) QUA FACEBOOK MESSENGER WEBHOOK: Câu xã giao ngoài lề
            fb_payload = {
                "object": "page",
                "entry": [
                    {
                        "id": "PAGE_DT_01",
                        "messaging": [
                            {
                                "sender": {"id": "FB_USER_9988"},
                                "message": {"mid": "m_eat_01", "text": "trưa nay ăn cơm chưa shop"},
                            }
                        ],
                    }
                ],
            }
            fb_res = await client.post(
                "/api/v1/webhooks/facebook",
                json=fb_payload,
                headers={"X-FB-Simulator": "1"},
            )
            assert fb_res.status_code == 200
            assert call_counters["qwen"] == 1
            assert call_counters["gemini"] == 0
            fb_out = fb_res.json()["preview_messages"]
            # Tin nhắn trả về trên Messenger không có thẻ ảnh sản phẩm Yến đính kèm
            assert len(fb_out) == 1
            assert "ăn trưa rồi" in fb_out[0]["message"]["text"]

            # 3. BỘ NÃO 2 (QWEN): Hỏi dòng sản phẩm & nối mạch ngắn "hộp đi"
            r_t1 = (await client.post("/api/v1/chat/messages", json={"message": "Thạch rong nho túi lưới"})).json()
            assert r_t1["integration_mode"] == "qwen_company_api"
            r_t2 = (await client.post("/api/v1/chat/messages", json={"message": "hộp đi"})).json()
            assert r_t2["integration_mode"] == "qwen_company_api"
            assert len(r_t2["images"]) >= 2
            assert call_counters["qwen"] == 3
            assert call_counters["gemini"] == 0

            # 4. BỘ NÃO 3 (GEMINI): Tư vấn phức tạp 3 điều kiện (ông bà + kiêng ngọt + dưới 300k) -> nhảy thẳng sang Gemini!
            r_complex = (
                await client.post(
                    "/api/v1/chat/messages",
                    json={"message": "Tư vấn quà biếu ông bà kiêng ngọt dưới 300k"},
                )
            ).json()
            assert r_complex["integration_mode"] == "gemini_direct_api"
            assert "290.000đ" in r_complex["reply"]
            assert call_counters["gemini"] == 1
            assert call_counters["qwen"] == 3  # Qwen không bị gọi cho ca khó này

            # 5. BỘ NÃO 3 (GEMINI): Đặt hàng lên đơn nháp -> nhảy thẳng sang Gemini + hậu kiểm giá Python
            r_order = (
                await client.post(
                    "/api/v1/chat/messages",
                    json={"message": "Cho mình đặt 1 hộp TTRN"},
                )
            ).json()
            assert r_order["integration_mode"] == "gemini_direct_api"
            assert r_order["draft_order"] is not None
            assert r_order["draft_order"]["subtotal_vnd"] == 70_000
            assert call_counters["gemini"] == 2


@pytest.mark.asyncio
async def test_three_brain_bidirectional_failover_qwen_and_gemini(tmp_path: Path):
    """
    Kiểm chứng dự phòng chéo 2 chiều:
    - Khi Qwen (Não 2) lỗi 503 ở câu trung bình -> Tự động nâng lên Gemini (Não 3) trả lời mượt.
    - Khi Gemini (Não 3) hết quota 429 ở câu tư vấn khó -> Tự động mượn Qwen (Não 2 nội bộ) xử lý thay.
    """
    sheets_dir = _prepare_runtime_sheets(tmp_path)
    settings = Settings(
        ORCHESTRATOR_MODE="auto",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "failover_brains.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(sheets_dir),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="failover-brain-secret-key-min-32-chars",
        QWEN_ENABLED=True,
        QWEN_API_BASE_URL="http://qwen.company.local:8001/v1",
        GEMINI_API_KEY="AIzaSyFakeLiveLookingKeyForUnitTest123456",
    )

    mode_switch = {"qwen_down": True, "gemini_down": False}

    def qwen_handler(_: httpx.Request) -> httpx.Response:
        if mode_switch["qwen_down"]:
            return httpx.Response(503, json={"error": "qwen maintenance"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "consult",
                                    "reply": "Dạ hộp quà yến chưng không đường Isomalt 6 hũ giá 290.000đ phù hợp biếu ông bà ạ.",
                                    "referenced_codes": ["DT-YKD70HQ"],
                                    "referenced_policy_ids": [],
                                    "draft_proposal": None,
                                    "handoff_reason": None,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    def gemini_handler(_: httpx.Request) -> httpx.Response:
        if mode_switch["gemini_down"]:
            return httpx.Response(429, json={"error": "quota exceeded"})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "intent": "consult",
                                            "reply": "Dạ hẹn anh/chị dịp khác nhé, em chỉ hỗ trợ mua sắm yến sào và rong nho tại Siêu thị DT ạ.",
                                            "referenced_codes": [],
                                            "referenced_policy_ids": [],
                                            "draft_proposal": None,
                                            "handoff_reason": None,
                                        },
                                        ensure_ascii=False,
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    app = create_app(custom_settings=settings)
    async with app.router.lifespan_context(app):
        app.state.qwen_chat = DirectQwenChatClient(
            settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(qwen_handler)),
        )
        app.state.gemini_chat = DirectGeminiChatClient(
            settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(gemini_handler)),
        )

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/v1/sessions", json={"reset": True})

            # Ca 1: Qwen đang bảo trì (503) -> câu ngoài lề tự động chuyển lên Gemini trả lời thành công
            r_up = (await client.post("/api/v1/chat/messages", json={"message": "chơi cầu lông không"})).json()
            assert r_up["integration_mode"] == "gemini_direct_api"
            assert r_up["images"] == []

            # Ca 2: Bật lại Qwen, giả lập Gemini hết quota (429) -> câu tư vấn 3 điều kiện tự động mượn Qwen nội bộ gánh thay!
            mode_switch["qwen_down"] = False
            mode_switch["gemini_down"] = True
            r_down = (
                await client.post(
                    "/api/v1/chat/messages",
                    json={"message": "Tư vấn quà biếu ông bà kiêng ngọt dưới 300k"},
                )
            ).json()
            assert r_down["integration_mode"] == "qwen_company_api"
            assert "290.000đ" in r_down["reply"]


@pytest.mark.asyncio
async def test_upbase_gateway_question_payload_and_plain_text_compatibility(tmp_path: Path):
    """
    Kiểm chứng chế độ kết nối cổng thật https://ai.upbase.vn/v1/chat/completions:
    - Gửi đúng body {"question": "..."} siêu gọn < 2100 ký tự kèm ngữ cảnh khóa dòng <san_pham>.
    - Nhận được cả JSON chuẩn lẫn câu chữ tiếng Việt thuần có tiền tố "Trợ lý riêng:" mà vẫn tự gắn ảnh thật.
    """
    sheets_dir = _prepare_runtime_sheets(tmp_path)
    settings = Settings(
        ORCHESTRATOR_MODE="auto",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "upbase_qwen.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(sheets_dir),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="upbase-gateway-secret-key-min-32-chars",
        QWEN_ENABLED=True,
        QWEN_API_BASE_URL="https://ai.upbase.vn/v1/chat/completions",
        QWEN_API_KEY="pai_mock_upbase_client_key_123456",
        QWEN_MODEL="upbase-qwen",
        GEMINI_API_KEY="",
    )

    def upbase_handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("Authorization") == "Bearer pai_mock_upbase_client_key_123456"
        body = json.loads(req.content.decode("utf-8"))
        # Cổng ai.upbase.vn chỉ nhận khóa "question", không có "messages"
        assert "question" in body and "messages" not in body
        q_str = body["question"]
        assert len(q_str) <= 2100
        if "<tin_nhan_khach>\ntrưa nay ăn cơm chưa\n</tin_nhan_khach>" in q_str.lower():
            return httpx.Response(
                200,
                json={"answer": "Trợ lý riêng: Dạ em ăn rồi ạ, anh/chị cần xem yến sào hay rong nho nhắn em nhé."},
            )
        if "<tin_nhan_khach>\nhộp đi\n</tin_nhan_khach>" in q_str.lower():
            assert "TTRN" in q_str
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "Dạ thạch rong nho dạng hộp có loại 15 cây giá 70.000đ và thạch mềm 216.000đ ạ."
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"answer": "Dạ thạch thanh rong nho túi lưới có túi 500g giá 60.000đ và túi 1000g giá 120.000đ ạ."},
        )

    app = create_app(custom_settings=settings)
    async with app.router.lifespan_context(app):
        app.state.qwen_chat = DirectQwenChatClient(
            settings,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(upbase_handler)),
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/v1/sessions", json={"reset": True})

            r_off = (await client.post("/api/v1/chat/messages", json={"message": "trưa nay ăn cơm chưa"})).json()
            assert r_off["integration_mode"] == "qwen_company_api"
            assert not r_off["reply"].startswith("Trợ lý riêng")
            assert r_off["images"] == []

            await client.post("/api/v1/chat/messages", json={"message": "Thạch rong nho túi lưới"})
            r_box = (await client.post("/api/v1/chat/messages", json={"message": "hộp đi"})).json()
            assert r_box["integration_mode"] == "qwen_company_api"
            # Dù Upbase trả về chữ thường không có referenced_codes, hậu kiểm Python vẫn dò giá 70.000đ & 216.000đ gắn ảnh thật!
            assert len(r_box["images"]) >= 2
