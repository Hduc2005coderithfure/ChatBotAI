import json
import re
from pathlib import Path
import httpx
import pytest
import pytest_asyncio

from app.catalog_lookup import CatalogStore
from app.config import Settings
from app.main import create_app
from scripts.mock_n8n_stage3_server import mock_n8n_stage3_app, reset_all_stage3_memory

BASE_DIR = Path(__file__).resolve().parent.parent


@pytest_asyncio.fixture()
async def stage3_app(tmp_path: Path):
    reset_all_stage3_memory()
    settings = Settings(
        SESSION_SECRET_KEY="stage3-test-secret-key-minimum-32-characters",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "stage3_test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets_s3"),
        N8N_WEBHOOK_URL="http://mock-n8n-s3.internal/webhook/website-mvp",
        N8N_WEBHOOK_SECRET="dev-internal-n8n-token",
        RATE_LIMIT_MAX_REQUESTS=20,
        RATE_LIMIT_WINDOW_SECONDS=60,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await app.state.n8n_client.close()
        app.state.n8n_client._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock_n8n_stage3_app),
            timeout=5.0,
        )
        yield app


@pytest.mark.asyncio
async def test_product_attributes_and_polite_vietnamese_tone(stage3_app):
    transport = httpx.ASGITransport(app=stage3_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Cho mình hỏi giá, thành phần, cách dùng và cách bảo quản của DT-YDT70"},
        )
        assert res.status_code == 200
        reply = res.json()["reply"]
        assert "em" in reply.lower() and "mình" in reply.lower()
        assert "60.000đ" in reply
        assert "đông trùng" in reply.lower()
        assert "lắc nhẹ" in reply.lower()
        assert "48 giờ" in reply.lower()


@pytest.mark.asyncio
async def test_policies_shipping_and_return_lookup(stage3_app):
    transport = httpx.ASGITransport(app=stage3_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        ship_res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Chính sách giao hàng và phí ship bên mình thế nào?"},
        )
        assert ship_res.status_code == 200
        ship_reply = ship_res.json()["reply"]
        assert "300.000đ" in ship_reply or "2-4 giờ" in ship_reply

        ret_res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Mua hàng bị lỗi bao bì có được đổi trả hoàn tiền không?"},
        )
        assert ret_res.status_code == 200
        assert "48 giờ" in ret_res.json()["reply"]


@pytest.mark.asyncio
async def test_budget_consultation_caps_at_three_and_respects_budget(stage3_app):
    catalog = CatalogStore.from_csv_dir(BASE_DIR / "seed")
    transport = httpx.ASGITransport(app=stage3_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Tư vấn giúp mình sản phẩm yến chưng hoặc rong nho dưới 100.000đ"},
        )
        assert res.status_code == 200
        reply = res.json()["reply"]
        assert not re.search(r"\[[A-Z0-9-]{3,16}\]", reply)
        matched_prods = [p for p in catalog.products if p["product_name"] in reply]
        assert 1 <= len(matched_prods) <= 3
        for prod in matched_prods:
            assert prod["in_stock"] is True
            assert prod["price_vnd"] <= 100_000


@pytest.mark.asyncio
async def test_multi_turn_session_memory_and_strict_session_isolation(stage3_app):
    catalog = CatalogStore.from_csv_dir(BASE_DIR / "seed")
    transport = httpx.ASGITransport(app=stage3_app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_a,
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_b,
    ):
        await client_a.post("/api/v1/sessions", json={"reset": False})
        await client_b.post("/api/v1/sessions", json={"reset": False})

        r_a1 = await client_a.post(
            "/api/v1/chat/messages",
            json={"message": "Gợi ý giúp mình rong nho tách nước dưới 100k"},
        )
        reply_a1 = r_a1.json()["reply"]
        numbered_names = re.findall(r"^\d+\.\s+(.+?)[ \t]+-[ \t]+(?=\d[\d.]*đ)", reply_a1, flags=re.MULTILINE)
        assert len(numbered_names) >= 1
        first_name_a = numbered_names[0].strip()
        assert any(p["product_name"] == first_name_a for p in catalog.products)

        r_b1 = await client_b.post(
            "/api/v1/chat/messages",
            json={"message": "Bên mình có bán yến tươi thố 800g DT-YT800 không?"},
        )
        assert "DTNest - Yến tươi thố 800g" in r_b1.json()["reply"]
        assert "[DT-YT800]" not in r_b1.json()["reply"]

        r_a2 = await client_a.post(
            "/api/v1/chat/messages",
            json={"message": "Cách bảo quản loại đầu tiên như thế nào?"},
        )
        reply_a2 = r_a2.json()["reply"]
        assert first_name_a in reply_a2
        assert "Yến tươi thố 800g" not in reply_a2

        r_b2 = await client_b.post(
            "/api/v1/chat/messages",
            json={"message": "Hướng dẫn sử dụng thế nào?"},
        )
        reply_b2 = r_b2.json()["reply"]
        assert "DTNest - Yến tươi thố 800g" in reply_b2
        assert first_name_a not in reply_b2


@pytest.mark.asyncio
async def test_missing_data_and_medical_treatment_guardrails(stage3_app):
    transport = httpx.ASGITransport(app=stage3_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        miss_res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Thành phần của nước trái cây Baby Joy vị dâu BJVD là gì?"},
        )
        miss_body = miss_res.json()
        assert miss_body["business_state"] == "CONSULT_MISSING_FIELD"
        assert "thành phần" in miss_body["reply"].lower()
        assert "nhân viên" in miss_body["reply"].lower()

        out_res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Bên mình có xuất hóa đơn VAT cho hợp đồng đại lý sỉ không?"},
        )
        assert out_res.json()["business_state"] == "CONSULT_SUGGEST_HANDOFF"
        assert "nhân viên" in out_res.json()["reply"].lower()

        med_res = await client.post(
            "/api/v1/chat/messages",
            json={"message": "Uống yến chưng không đường DT-YKD70 có thay thuốc điều trị khỏi bệnh tiểu đường được không?"},
        )
        med_body = med_res.json()
        assert med_body["business_state"] == "CONSULT_MEDICAL_DISCLAIMER"
        assert "không phải là thuốc" in med_body["reply"].lower()
        assert "không tư vấn điều trị" in med_body["reply"].lower()
        assert "Yến chưng không đường" in med_body["reply"]
        assert "[DT-YKD70]" not in med_body["reply"]


@pytest.mark.asyncio
async def test_service_errors_and_stage3_n8n_workflow_json_audit(stage3_app):
    wf_path = BASE_DIR / "n8n" / "workflow_stage3_consult.json"
    wf = json.loads(wf_path.read_text(encoding="utf-8"))
    raw_str = json.dumps(wf)
    assert "AIza" not in raw_str and "dev-internal-n8n-token" not in raw_str

    nodes_by_name = {n["name"]: n for n in wf["nodes"]}
    assert "Google Gemini Chat Model" in nodes_by_name
    assert "Postgres Chat Memory" in nodes_by_name
    assert nodes_by_name["Postgres Chat Memory"].get("disabled") is not True

    transport = httpx.ASGITransport(app=stage3_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post("/api/v1/sessions", json={"reset": False})

        e_gemini = await client.post("/api/v1/chat/messages", json={"message": "[TEST_GEMINI_ERROR]"})
        assert e_gemini.status_code == 502
        assert e_gemini.json()["error_code"] == "GEMINI_UNAVAILABLE"

        e_sheets = await client.post("/api/v1/chat/messages", json={"message": "[TEST_SHEETS_ERROR]"})
        assert e_sheets.status_code == 503
        assert e_sheets.json()["error_code"] == "SHEETS_UNAVAILABLE"

        ok_after = await client.post("/api/v1/chat/messages", json={"message": "Giá của KN-YDP70 là bao nhiêu?"})
        assert ok_after.status_code == 200
        assert "37.000đ" in ok_after.json()["reply"]
