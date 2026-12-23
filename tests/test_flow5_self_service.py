"""Bộ QA gốc Luồng 5: giữ nguyên câu hỏi và phiên hội thoại, không gọi dịch vụ thật."""
import json
from pathlib import Path
import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.sheets_store import LocalCsvSheetsStore

CASES = json.loads((Path(__file__).parent / "fixtures" / "flow5_100.json").read_text(encoding="utf-8"))

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local", "n8n"])
async def test_flow5_100_real_api_turns(tmp_path, monkeypatch, mode):
    app = create_app(Settings(
        ORCHESTRATOR_MODE=mode, DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="flow5-self-service-secret-32chars", GEMINI_API_KEY="", QWEN_ENABLED=False,
        TURN_READER_ENABLED=False, STAFF_NOTIFY_WEBHOOK_URL="", N8N_SUPPORT_SYNC_URL="",
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))
    async with app.router.lifespan_context(app):
        async def unexpected(*args, **kwargs):
            pytest.fail("Self-service Flow 5 should not call LLM/n8n for these known questions")
        monkeypatch.setattr(app.state.n8n_client, "dispatch", unexpected)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            prev = {}
            for case in CASES:
                if case["reset"]:
                    assert (await client.post("/api/v1/sessions", json={"reset": True})).status_code == 200
                before = len(app.state.sheets_store.list_support_requests())
                response = await client.post("/api/v1/chat/messages", json={"message": case["question"]})
                assert response.status_code == 200, case
                result = response.json()
                assert result["integration_mode"].startswith("curated_answer:flow5_"), (case, result)
                assert not result["draft_order"], case
                if case.get("state"):
                    assert result["business_state"] == case["state"], (case, result)
                assert len(result["reply"].split()) <= 100, case
                assert all(m.casefold() in result["reply"].casefold() for m in case["contains"]), (case, result["reply"])
                assert len(app.state.sheets_store.list_support_requests()) - before == case["new_ticket"], case
                if case["row"] == 12:
                    assert result["reference_id"] == prev["reference_id"]
                prev = result
            assert not app.state.sheets_store.list_orders()

def test_support_outbox_preserves_id_and_unacked_updates(tmp_path):
    seed = Path(__file__).resolve().parents[1] / "seed"
    store = LocalCsvSheetsStore(seed, tmp_path, support_sync_enabled=True)
    row = store.append_support_row({"support_id": "SUP-20261220-ABCD", "session_id": "s1", "status": "NEW"})
    assert store.pending_support_sync() == [row]
    store.update_support_contact(row["support_id"], "0900000003", "Bổ sung")
    # Old ack must not discard a more recent update.
    store.acknowledge_support_sync(row)
    fresh = store.pending_support_sync()[0]
    assert fresh["support_id"] == row["support_id"]
    assert fresh["customer_contact"] == "0900000003"
    assert len(store.list_support_requests()) == 1
    # Restart, then acknowledge only the exact latest snapshot.
    store = LocalCsvSheetsStore(seed, tmp_path, support_sync_enabled=True)
    assert store.pending_support_sync() == [fresh]
    store.acknowledge_support_sync(fresh)
    assert not store.pending_support_sync()


@pytest.mark.asyncio
async def test_flow5_existing_ticket_supplement_and_policy_precision(tmp_path, monkeypatch):
    app = create_app(Settings(
        ORCHESTRATOR_MODE="local", DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="flow5-self-service-secret-32chars", GEMINI_API_KEY="", QWEN_ENABLED=False,
        TURN_READER_ENABLED=False, STAFF_NOTIFY_WEBHOOK_URL="", N8N_SUPPORT_SYNC_URL="",
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))
    async with app.router.lifespan_context(app):
        async def unexpected(*args, **kwargs):
            pytest.fail("Known policy and existing ticket need no external AI")
        monkeypatch.setattr(app.state.n8n_client, "dispatch", unexpected)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            async def talk(message):
                res = await client.post("/api/v1/chat/messages", json={"message": message})
                assert res.status_code == 200
                return res.json()
            await client.post("/api/v1/sessions", json={"reset": True})
            for message, required in [
                ("Quy định đổi trả của shop là gì?", ("1-1", "kể từ lúc nhận", "kể từ khi nhận yêu cầu")),
                ("Có nhân viên trực lúc 10 giờ tối không?", ("ngoài giờ trực", "24/7")),
                ("Shipper không cho kiểm hàng, tôi phải làm sao?", ("đồng kiểm", "0258.222.6999")),
            ]:
                reply = await talk(message)
                assert all(phrase in reply["reply"] for phrase in required), reply
                assert not reply["handoff"]["requested"]
                assert not reply["draft_order"]
            first = await talk("Hôm qua giao yến mà bị bể 2 hũ. (TEST nội bộ, không xử lý thật)")
            ticket = first["reference_id"]
            assert ticket
            updated = await talk(f"Phiếu {ticket} bổ sung nội dung: vỏ hộp bị móp.")
            assert updated["reference_id"] == ticket
            assert "đã bổ sung" in updated["reply"]
            rows = app.state.sheets_store.list_support_requests()
            assert len(rows) == 1
            assert "vỏ hộp bị móp" in rows[0]["reason_summary"]
            await client.post("/api/v1/sessions", json={"reset": True})
            denied = await talk(f"Phiếu {ticket} bổ sung nội dung: ghi nhầm.")
            assert "chưa xác minh" in denied["reply"]
            assert "ghi nhầm" not in app.state.sheets_store.list_support_requests()[0]["reason_summary"]
            assert not app.state.sheets_store.list_orders()
