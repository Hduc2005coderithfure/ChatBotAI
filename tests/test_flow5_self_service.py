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


def test_flow5_test_note_is_not_an_independent_question():
    from app.followup_answers import split_multi_questions

    question = "Tôi nhận hàng hôm qua, giờ đổi lại được không?"
    for suffix in (" TEST nội bộ.", " TEST nội bộ, không xử lý thật.", "\nTEST nội bộ."):
        assert split_multi_questions(question + suffix) == []
    genuine = "Yến đường phèn giá bao nhiêu? Rong nho có loại nào?"
    assert len(split_multi_questions(genuine)) == 2


@pytest.mark.asyncio
async def test_flow5_manager_complaint_apology_and_no_promo_link_on_discrepancy(tmp_path):
    app = create_app(Settings(
        ORCHESTRATOR_MODE="local", DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="flow5-self-service-secret-32chars", GEMINI_API_KEY="", QWEN_ENABLED=False,
        TURN_READER_ENABLED=False, STAFF_NOTIFY_WEBHOOK_URL="", N8N_SUPPORT_SYNC_URL="",
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            await client.post("/api/v1/sessions", json={"reset": True})
            r33 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Tôi muốn gặp quản lý để giải quyết khiếu nại. TEST nội bộ, không xử lý thật."},
            )).json()
            assert "xin lỗi" in r33["reply"].casefold()
            assert "quản lý/cskh" in r33["reply"].casefold()
            assert "vấn đề" in r33["reply"].casefold() and "sđt" in r33["reply"].casefold()
            assert not r33["handoff"]["requested"]

            await client.post("/api/v1/sessions", json={"reset": True})
            r75 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Nếu sản phẩm khác hình ảnh trên website thì phản ánh ở đâu?"},
            )).json()
            assert "0258.222.6999" in r75["reply"]
            assert "sieuthidt.com" not in r75["reply"]

            # Bổ sung chi tiết trực tiếp trong cùng phiên không tạo phiếu trùng
            await client.post("/api/v1/sessions", json={"reset": True})
            t1 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Kiện hàng vừa giao cho mình bị bể 1 hũ yến đường phèn rồi shop ơi. (TEST nội bộ, không xử lý thật)"},
            )).json()
            sup_id = t1["reference_id"]
            assert sup_id
            t2 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Số điện thoại của mình là 0912345678 nhé."},
            )).json()
            assert t2["reference_id"] == sup_id
            t3 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Mình nhắn thêm là vỏ hộp ngoài cũng bị móp góc nữa nhé. TEST nội bộ."},
            )).json()
            assert t3["reference_id"] == sup_id
            assert "không tạo phiếu mới" in t3["reply"]

            # Đồng ý kết nối nhân viên sau câu đề xuất B2B tạo phiếu ngay
            await client.post("/api/v1/sessions", json={"reset": True})
            b1 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Công ty mình định đặt 150 hộp quà Tết, muốn xin chiết khấu giá sỉ, in logo riêng và xuất hóa đơn VAT thì làm sao?"},
            )).json()
            assert b1["business_state"] == "CONSULT_SUGGEST_HANDOFF"
            b2 = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Đồng ý, kết nối nhân viên giúp mình. TEST nội bộ, không xử lý thật."},
            )).json()
            assert b2["business_state"] == "HANDOFF_SAVED" and b2["reference_id"]

            # Hỏi bảo quản ngăn đá hũ yến chưa mở không trả lời nhầm sang hũ đã mở ngăn mát, hỏi kích thước hộp 6 hũ không gán nhầm Chè tổ yến
            await client.post("/api/v1/sessions", json={"reset": True})
            fz = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Yến hũ chưng sẵn chưa mở nắp mình bỏ vào ngăn đá tủ lạnh bảo quản được không?"},
            )).json()
            assert "ngăn đá" in fz["reply"].casefold()
            assert fz["business_state"] in ("CONSULT_MISSING_FIELD", "CONSULT_SUGGEST_HANDOFF")

            dim = (await client.post(
                "/api/v1/chat/messages",
                json={"message": "Kích thước dài rộng cao của hộp quà yến 6 hũ là bao nhiêu cm vậy shop?"},
            )).json()
            assert "chè tổ yến" not in dim["reply"].casefold()


@pytest.mark.asyncio
async def test_flow5_batch2_policies_missing_fields_and_ticket_updates(tmp_path):
    app = create_app(Settings(
        _env_file=None,
        ORCHESTRATOR_MODE="local", DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "test.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="flow5-self-service-secret-32chars", GEMINI_API_KEY="", QWEN_ENABLED=False,
        TURN_READER_ENABLED=False, STAFF_NOTIFY_WEBHOOK_URL="", N8N_SUPPORT_SYNC_URL="",
        RATE_LIMIT_MAX_REQUESTS=1000,
    ))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            async def talk(msg: str, reset: bool = True):
                if reset:
                    await client.post("/api/v1/sessions", json={"reset": True})
                res = await client.post("/api/v1/chat/messages", json={"message": msg})
                assert res.status_code == 200
                return res.json()

            r139 = await talk("Nếu mình muốn chuyển khoản ngân hàng luôn thì số tài khoản chính thức của công ty là gì?")
            assert "56766666678" in r139["reply"]

            r142 = await talk("Hũ yến mình mua đem về nhà sơ ý làm rơi va đập xuống sàn bị nứt thì có được shop bảo hành đổi mới không?")
            assert "không bảo hành" in r142["reply"].casefold()

            r146 = await talk("Đoàn du lịch bên mình ghé Nha Trang muốn đăng ký tham quan nhà máy D&T và dùng thử yến, rong nho miễn phí được không?")
            assert "tham quan" in r146["reply"].casefold() and "300.000" not in r146["reply"]

            r148 = await talk("Cho mình xin mã số đăng ký FDA Hoa Kỳ và bản sao giấy chứng nhận riêng cho từng mã sản phẩm nhé?")
            assert "11023211418" in r148["reply"] and "bản sao" in r148["reply"].casefold()

            r151 = await talk("Thôi để mình đặt giao tận nhà như bình thường cũng được, chưa cần chuyển nhân viên đâu.")
            assert "không chuyển nhân viên" in r151["reply"].casefold()

            for q in (
                "Trong hộp rong nho tách nước Okinawa 5 gói có tặng kèm sẵn gói sốt mè rang bên trong không shop?",
                "Bên showroom Siêu thị DT có chương trình thu đổi vỏ hũ thủy tinh yến đã uống hết để trừ tiền mua mới không?",
                "Mua hàng nhiều lần ở Siêu thị DT có chính sách tích điểm thẻ thành viên VIP đổi quà không shop?",
                "Làm sao nhận biết cảm quan bằng mắt thường gói rong nho tách nước bị hỏng khi còn hạn vậy shop?",
            ):
                rm = await talk(q)
                assert rm["business_state"] in ("CONSULT_MISSING_FIELD", "CONSULT_SUGGEST_HANDOFF"), (q, rm)

            r156 = await talk("Thùng hàng vừa nhận mở ra thấy gói rong nho tách nước bị rách bao bì chảy nước muối ra ngoài rồi shop. TEST nội bộ, không xử lý thật.")
            assert r156["business_state"] == "HANDOFF_SAVED" and r156["reference_id"]
            r157 = await talk("Em ghi số liên hệ của chị là 0935123456 và chỉ nhắn Zalo/chat chứ đừng gọi điện giờ hành chính nhé. TEST nội bộ.", reset=False)
            assert r157["reference_id"] == r156["reference_id"]
            assert not r157["draft_order"]

            r164 = await talk("khieu nai san pham loi thi toi da bao nhieu ngay lam viec shop giai quyet xong")
            assert "03 ngày làm việc" in r164["reply"] and not r164["reference_id"]

            r165 = await talk("Shop mở cửa từ mấy giờ đến mấy giờ và đặt hàng đi tỉnh thì bao lâu nhận được vậy?")
            assert "07:30" in r165["reply"] and ("2 đến 4 ngày làm việc" in r165["reply"] or "2–4 ngày làm việc" in r165["reply"])

            r166 = await talk("Bên mình cần đối soát công nợ hợp đồng đại lý tháng trước, cho mình gặp nhân viên phụ trách nhé. TEST nội bộ, không xử lý thật.")
            assert r166["business_state"] == "HANDOFF_SAVED" and r166["reference_id"]
            r167 = await talk("Mã hợp đồng ĐL-KH09, số điện thoại liên hệ của mình là 0977888999 nhé. TEST nội bộ.", reset=False)
            assert r167["reference_id"] == r166["reference_id"]
