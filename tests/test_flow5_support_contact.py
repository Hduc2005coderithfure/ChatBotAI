"""Hồi quy Luồng 5: thông tin liên hệ thuộc phiếu CSKH, không phải giỏ hàng."""
import httpx
import pytest

from app.config import Settings
from app.main import create_app


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local", "n8n"])
async def test_sour_complaint_contact_stays_on_same_ticket(tmp_path, monkeypatch, mode):
    app = create_app(Settings(
        ORCHESTRATOR_MODE=mode, DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        SESSION_SECRET_KEY="flow5-regression-secret-at-least-32-chars",
        GEMINI_API_KEY="", QWEN_ENABLED=False, TURN_READER_ENABLED=False,
        STAFF_NOTIFY_WEBHOOK_URL="",
    ))
    async with app.router.lifespan_context(app):
        async def unexpected(*args, **kwargs):
            pytest.fail("Bổ sung liên hệ CSKH không cần gọi AI/n8n")

        monkeypatch.setattr(app.state.n8n_client, "dispatch", unexpected)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            assert (await client.post("/api/v1/sessions", json={"reset": True})).status_code == 200

            async def talk(message):
                res = await client.post("/api/v1/chat/messages", json={"message": message})
                assert res.status_code == 200, res.text
                return res.json()

            first = await talk("yến bị chua")
            assert first["business_state"] == "HANDOFF_SAVED"
            ticket = first["reference_id"]
            assert ticket.startswith("SUP-")
            assert "ngưng sử dụng" in first["reply"]
            assert (await talk("yến bị chua"))["reference_id"] == ticket

            invalid = await talk("SĐT 090123")
            assert "10 số" in invalid["reply"]
            assert not invalid["draft_order"]

            app.state.mvp_engine._session_ctx.clear()
            saved = await talk("SĐT liên hệ của mình: 0900000003")
            assert saved["business_state"] == "HANDOFF_SAVED"
            assert saved["reference_id"] == ticket
            assert not saved["draft_order"]
            rows = app.state.sheets_store.list_support_requests()
            assert len(rows) == 1
            assert rows[0]["customer_contact"] == "0900000003"
            assert not app.state.sheets_store.list_orders()
