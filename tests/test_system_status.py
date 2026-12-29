"""Kiểm thử trang /status và API kiểm tra hệ thống."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.gemini_chat import DirectGeminiChatClient
from app.main import create_app
from app.qwen_chat import DirectQwenChatClient

FAKE_GEMINI_KEY = "AIzaSyStatusPageSecretValue_DoNotLeak123"
FAKE_FB_TOKEN = "EAAStatusPageSecretToken_DoNotLeak"


@pytest_asyncio.fixture()
async def status_app(tmp_path: Path):
    settings = Settings(
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "status.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY=FAKE_GEMINI_KEY,
        FB_PAGE_ACCESS_TOKEN=FAKE_FB_TOKEN,
        FB_APP_SECRET="",
        QWEN_API_BASE_URL="",
        PUBLIC_BASE_URL="",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")


@pytest.mark.asyncio
async def test_status_page_and_report_without_network(status_app):
    async with _client(status_app) as client:
        page = await client.get("/status")
        assert page.status_code == 200
        assert "Kiểm tra hệ thống" in page.text

        res = await client.get("/api/v1/system/status", params={"live": "false"})
        assert res.status_code == 200
        data = res.json()

    assert data["live"] is False
    items = {it["id"]: it for g in data["groups"] for it in g["items"]}
    assert items["brain1"]["status"] == "ok"
    assert items["database"]["status"] == "ok"
    assert items["products"]["status"] == "ok"
    assert items["golden_cases"]["status"] == "ok"
    assert items["prompt_sync"]["status"] == "ok"
    assert items["qwen"]["status"] == "off"
    assert items["gemini_chat"]["status"] == "ok"
    assert items["fb_token"]["status"] == "ok"
    assert items["fb_signature"]["status"] == "warn"
    assert items["public_url"]["status"] == "off"
    assert sum(data["summary"].values()) == len(items)

    # Không bao giờ lộ khóa bí mật ra trang
    assert FAKE_GEMINI_KEY not in res.text
    assert FAKE_FB_TOKEN not in res.text


@pytest.mark.asyncio
async def test_status_is_local_only(status_app):
    async with _client(status_app) as client:
        for path in ("/status", "/api/v1/system/status?live=false"):
            via_tunnel = await client.get(path, headers={"X-Forwarded-For": "203.0.113.9"})
            assert via_tunnel.status_code == 403
            via_cloudflare = await client.get(path, headers={"CF-Connecting-IP": "203.0.113.9"})
            assert via_cloudflare.status_code == 403
        blocked_test = await client.post("/api/v1/system/tests/brain1", headers={"X-Forwarded-For": "203.0.113.9"})
        assert blocked_test.status_code == 403


@pytest.mark.asyncio
async def test_smoke_tests_brain1_messenger_and_evaluate(status_app):
    async with _client(status_app) as client:
        brain1 = (await client.post("/api/v1/system/tests/brain1", json={"message": "Yến chưng đường phèn giá bao nhiêu?"})).json()
        assert brain1["passed"] is True
        assert brain1["reply"]

        messenger = (await client.post("/api/v1/system/tests/messenger", json={})).json()
        assert messenger["passed"] is True, messenger
        assert messenger["reply"]

        evaluate = (await client.post("/api/v1/system/tests/evaluate")).json()
        assert evaluate["status"] in ("ok", "warn")
        assert "/" in evaluate["summary"] and "câu" in evaluate["summary"]

        qwen = (await client.post("/api/v1/system/tests/qwen", json={})).json()
        assert qwen["status"] == "off"

        unknown = await client.post("/api/v1/system/tests/khong_co")
        assert unknown.status_code == 404

    # Giả lập Messenger không gửi gì ra Facebook
    assert not getattr(status_app.state, "sent_to_graph_api", [])


# ---------------------------------------------------------------------------
# Nút chạy thử Qwen/Gemini phải đi đúng đường khách thật & circuit breaker Qwen
# ---------------------------------------------------------------------------

MILK_QUESTION = "Sữa yến cho bé"
QWEN_TEST_BASE = "http://qwen.test/v1"


def _milk_answer(prompt_text: str) -> dict:
    """Trả lời giả lập: chỉ nêu đúng sản phẩm khi prompt có dữ liệu catalog, nếu không thì 'bịa' như lỗi cũ."""
    if "DT-STK70" in prompt_text:
        return {
            "intent": "consult",
            "reply": (
                "Dạ sữa yến cho bé hiện có DTNest - TPBS Sữa yến dành cho trẻ em 70ml giá 60.000đ "
                "và Khay màng co TPBS Sữa yến dành cho trẻ em (4 hũ) giá 230.000đ ạ."
            ),
            "referenced_codes": ["DT-STK70", "DT-STK70C4"],
            "referenced_policy_ids": [],
            "draft_proposal": None,
            "handoff_reason": None,
        }
    return {
        "intent": "consult",
        "reply": "Dạ shop chưa kinh doanh sữa yến cho bé, em gợi ý DTNest Kids hũ 70ml giá 35.000đ ạ.",
        "referenced_codes": [],
        "referenced_policy_ids": [],
        "draft_proposal": None,
        "handoff_reason": None,
    }


class _TimeoutTransport(httpx.AsyncHTTPTransport):
    """Transport thật (để bật circuit breaker) nhưng luôn quá thời gian chờ, đếm số lần gọi mạng."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        raise httpx.ReadTimeout("Qwen quá thời gian chờ", request=request)


def _qwen_settings(tmp_path: Path, **extra) -> Settings:
    return Settings(
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "status_qwen.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets_qwen"),
        GEMINI_API_KEY=FAKE_GEMINI_KEY,
        FB_APP_SECRET="",
        QWEN_ENABLED=True,
        QWEN_API_BASE_URL=QWEN_TEST_BASE,
        QWEN_MODEL="qwen-test",
        QWEN_CIRCUIT_BREAKER_SECONDS=45.0,
        **extra,
    )


@pytest.mark.asyncio
async def test_status_llm_tests_use_catalog_like_real_customer(tmp_path: Path):
    settings = _qwen_settings(tmp_path)
    prompts: dict[str, str] = {}

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        prompts["gemini"] = body
        out = _milk_answer(body)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(out, ensure_ascii=False)}]}}]})

    def qwen_handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        prompts["qwen"] = body
        out = _milk_answer(body)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)}}]})

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        app.state.gemini_chat = DirectGeminiChatClient(settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(gemini_handler)))
        app.state.qwen_chat = DirectQwenChatClient(settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(qwen_handler)))
        async with _client(app) as client:
            gemini = (await client.post("/api/v1/system/tests/gemini", json={"message": MILK_QUESTION})).json()
            qwen = (await client.post("/api/v1/system/tests/qwen", json={"message": MILK_QUESTION})).json()

    for brain, res in (("gemini", gemini), ("qwen", qwen)):
        # Prompt gửi đi phải có dữ liệu sản phẩm thật từ catalog
        assert "DT-STK70" in prompts[brain], brain
        assert "DT-STK70C4" in prompts[brain], brain
        assert res["passed"] is True, res
        assert res["details"]["business_state"]
        assert "Sữa yến dành cho trẻ em 70ml" in res["reply"]
        assert "(4 hũ)" in res["reply"]
        assert "DTNest Kids" not in res["reply"]
        assert "35.000" not in res["reply"]


@pytest.mark.asyncio
async def test_qwen_timeout_opens_circuit_breaker_and_status_shows_it(tmp_path: Path):
    settings = _qwen_settings(tmp_path)
    transport = _TimeoutTransport()
    qwen = DirectQwenChatClient(settings, http_client=httpx.AsyncClient(transport=transport))

    result = await qwen._call_qwen_json(system_prompt="sys", user_xml_prompt="<tin_nhan_khach>Xin chào</tin_nhan_khach>", user_message="Xin chào")
    assert result is None
    assert transport.calls == 1
    assert qwen.is_circuit_open() is True
    assert 0 < qwen.circuit_seconds_remaining() <= 45

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        app.state.qwen_chat = qwen
        async with _client(app) as client:
            data = (await client.get("/api/v1/system/status", params={"live": "false"})).json()
    item = {it["id"]: it for g in data["groups"] for it in g["items"]}["qwen"]
    assert item["status"] == "warn"
    assert "đang tạm ngắt, còn" in item["detail"]
    assert 0 < item["circuit_seconds"] <= 45
    await qwen.close()


@pytest.mark.asyncio
async def test_next_question_skips_qwen_network_while_breaker_open(tmp_path: Path):
    settings = _qwen_settings(tmp_path)
    transport = _TimeoutTransport()
    qwen = DirectQwenChatClient(settings, http_client=httpx.AsyncClient(transport=transport))

    assert await qwen._call_qwen_json(system_prompt="sys", user_xml_prompt="<tin_nhan_khach>Câu 1</tin_nhan_khach>", user_message="Câu 1") is None
    assert transport.calls == 1

    # Câu kế tiếp trong thời gian ngắt: trả None ngay để chuyển Gemini, không gọi mạng
    assert await qwen._call_qwen_json(system_prompt="sys", user_xml_prompt="<tin_nhan_khach>Câu 2</tin_nhan_khach>", user_message="Câu 2") is None
    assert transport.calls == 1

    # Hết thời gian ngắt thì được gọi lại
    qwen.reset_circuit()
    assert qwen.circuit_seconds_remaining() == 0
    await qwen._call_qwen_json(system_prompt="sys", user_xml_prompt="<tin_nhan_khach>Câu 3</tin_nhan_khach>", user_message="Câu 3")
    assert transport.calls == 2
    await qwen.close()


@pytest.mark.smoke
@pytest.mark.asyncio
async def test_status_reports_brain_metrics_catalog_sync_and_production_warnings(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="test-session-secret-key-at-least-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "status_ops.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets_ops"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=True,
        QWEN_API_BASE_URL="http://qwen.test/v1",
        QWEN_TIMEOUT_SECONDS=45.0,
        PUBLIC_BASE_URL="https://demo-temp.trycloudflare.com",
        SESSION_COOKIE_SECURE=False,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app), _client(app) as client:
        # Gửi 1 lượt chat Local để đo brain_metrics
        await client.post("/api/v1/sessions", json={"reset": True})
        chat_r = await client.post("/api/v1/chat/messages", json={"message": "Chào shop, yến đường phèn giá sao?"})
        assert chat_r.status_code == 200

        st = (await client.get("/api/v1/system/status", params={"live": "false"})).json()
        items = {it["id"]: it for g in st["groups"] for it in g["items"]}
        assert st["brain_metrics"]["total_turns"] >= 1
        assert st["brain_metrics"]["local_hits"] >= 1
        assert st["brain_metrics"]["local_hit_rate_pct"] == 100.0
        assert items["brain_routing_metrics"]["status"] == "ok"
        assert items["catalog_sync"]["status"] == "ok"
        assert items["session_cookie_secure"]["status"] == "warn"
        assert items["public_url"]["status"] == "warn"
        assert "trycloudflare" in items["public_url"]["detail"].lower()
        assert items["qwen"]["status"] == "warn"
        assert "45s" in items["qwen"]["detail"]

        # Kiểm tra /api/v1/health cũng phản ánh brain_metrics
        health = (await client.get("/api/v1/health")).json()
        assert health["brain_metrics"]["local_hits"] >= 1
