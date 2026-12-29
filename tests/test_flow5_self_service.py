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


@pytest.mark.asyncio
async def test_flow5_50_scenarios_self_service_and_tickets_100_percent(tmp_path):
    """Kiểm định hồi quy 50 ngữ cảnh (106 bước) Luồng 5 – CSKH tự phục vụ, chính sách, B2B và quản lý phiếu SUP."""
    app = create_app(Settings(
        _env_file=None,
        ORCHESTRATOR_MODE="local", DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "l5_50.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        SESSION_SECRET_KEY="flow5-50-scenarios-secret-at-least-32chars",
        SESSION_COOKIE_SECURE=False,
        GEMINI_API_KEY="", QWEN_ENABLED=False, TURN_READER_ENABLED=False,
        STAFF_NOTIFY_WEBHOOK_URL="", N8N_SUPPORT_SYNC_URL="",
        RATE_LIMIT_MAX_REQUESTS=5000,
    ))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            async def reset() -> None:
                assert (await client.post("/api/v1/sessions", json={"reset": True})).status_code == 200

            async def say(msg: str) -> dict:
                res = await client.post("/api/v1/chat/messages", json={"message": msg})
                assert res.status_code == 200, (msg, res.text)
                data = res.json()
                assert "còn hàng" not in (data.get("reply") or "").casefold(), data
                return data

            # Nhóm 1: Đổi trả, hoàn tiền & bảo hành (STT 1–8)
            await reset()
            r = await say("Bên shop quy định đổi trả hàng lỗi cụ thể sao vậy em?")
            assert all(k in r["reply"].casefold() for k in ("48 giờ", "14 ngày", "07 ngày")) and not r["reference_id"]
            r = await say("Nếu lỡ bận quá 48 giờ mới báo thì có được xem xét không?")
            assert "48 giờ" in r["reply"].casefold() and not r["reference_id"]

            await reset()
            r = await say("Lỡ làm mất hóa đơn giấy thì có đổi trả hàng lỗi được không shop?")
            assert "hóa đơn" in r["reply"].casefold() and "mã đơn" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Còn thùng carton giao hàng ngoài lỡ vứt rồi nhưng nhãn mác hộp yến còn nguyên thì sao?")
            assert "nhãn mác" in r["reply"].casefold() and "bao bì gốc" in r["reply"].casefold() and not r["reference_id"]

            await reset()
            r = await say("Đơn em mua 3 hộp mà chỉ có 1 hộp bị lỗi thì đổi riêng hộp đó được không?")
            assert "48 giờ" in r["reply"].casefold() and "bao bì" in r["reply"].casefold()
            r = await say("Đổi hàng có bắt buộc phải quay clip mở hộp không em? Em chỉ có ảnh chụp lúc nhận hàng thôi.")
            assert "không" in r["reply"].casefold() and "video" in r["reply"].casefold()

            await reset()
            r = await say("Hàng mua đợt khuyến mãi nếu bị lỗi có được áp dụng đổi trả không shop?")
            assert "khuyến mãi" in r["reply"].casefold() and "đổi trả" in r["reply"].casefold()
            r = await say("Nếu mẫu lỗi bên shop hết hàng thì có tự đổi sang loại tương đương không?")
            assert "tương đương" in r["reply"].casefold() and "đồng ý" in r["reply"].casefold()

            await reset()
            r = await say("Hũ yến em đem về nhà lỡ tay làm rơi va đập xuống sàn bị nứt thì có được bảo hành đổi mới không?")
            assert "không bảo hành" in r["reply"].casefold()
            r = await say("Còn nếu do shop giao nhầm hàng thì phí vận chuyển đổi lại ai chịu vậy?")
            assert "đổi đúng" in r["reply"].casefold() and "cskh" in r["reply"].casefold() and not r["reference_id"]

            await reset()
            r = await say("Em ở Nha Trang đem hàng lỗi qua showroom gửi trả trực tiếp được không?")
            assert "14 ngày" in r["reply"].casefold() and "48 giờ" in r["reply"].casefold()
            r = await say("Khiếu nại sản phẩm lỗi thì tối đa bao nhiêu ngày làm việc shop giải quyết xong?")
            assert "03" in r["reply"] and "ngày làm việc" in r["reply"].casefold()

            await reset()
            r = await say("Hũ yến em mua ở đại lý ngoài bị lỗi thì mang qua shop đổi trả được không?")
            assert "đại lý" in r["reply"].casefold() and "0258.222.6999" in r["reply"]
            r = await say("Còn nếu mua tại shop, em đã mở 1 hũ dùng thử thấy không hợp vị thì đổi hộp khác được không?")
            assert any(k in r["reply"].casefold() for k in ("đã mở", "hương vị", "không thuộc"))

            await reset()
            r = await say("Quy trình hoàn tiền sau khi được duyệt diễn ra thế nào shop?")
            assert "chuyển khoản" in r["reply"].casefold() and "07 ngày làm việc" in r["reply"].casefold()
            r = await say("Gửi ảnh bằng chứng hàng lỗi qua đâu cho shop vậy em?")
            assert "ảnh" in r["reply"].casefold() and not r["reference_id"] and not r["draft_order"]

            # Nhóm 2: Vận chuyển, đồng kiểm & giờ giao (STT 9–16)
            await reset()
            r = await say("Đơn 350k giao cách shop 4km nội thành Nha Trang có được freeship không?")
            assert "300.000đ" in r["reply"] and "5km" in r["reply"] and "miễn" in r["reply"].casefold()
            r = await say("Thế đơn 250k cách 3km hoặc đơn 400k cách 8km có được miễn ship không em?")
            assert "chưa" in r["reply"].casefold() and "300.000đ" in r["reply"] and "5km" in r["reply"]

            await reset()
            r = await say("Em đang ở khách sạn đường Trần Phú Nha Trang, shop giao tận sảnh mất bao lâu?")
            assert "2 giờ" in r["reply"]
            r = await say("Em đi tour chiều mới về, shipper gửi lại quầy lễ tân giúp em được không?")
            assert "lễ tân" in r["reply"].casefold() and "2 giờ" in r["reply"]

            await reset()
            r = await say("Giao hàng nội thành Nha Trang với gửi đi TP.HCM mỗi nơi mất bao lâu nhận được?")
            assert "nha trang" in r["reply"].casefold() and "2" in r["reply"] and "4" in r["reply"]
            r = await say("Phí giao hàng đi tỉnh thì khi nào shop báo chính xác vậy em?")
            assert "đơn vị vận chuyển" in r["reply"].casefold() and "trước khi gửi" in r["reply"].casefold()

            await reset()
            r = await say("Shop có nhận giao hàng ra đảo Phú Quốc không ạ?")
            assert "toàn quốc" in r["reply"].casefold()
            r = await say("Còn ở nội thành Nha Trang có ship gấp trong 30 phút tới liền không shop?")
            assert "không" in r["reply"].casefold() and "2" in r["reply"]

            await reset()
            r = await say("Lúc nhận hàng COD có được mở hộp kiểm tra trước khi trả tiền không em? Có được nếm thử không?")
            assert "đồng kiểm" in r["reply"].casefold() and "không dùng thử" in r["reply"].casefold()
            r = await say("Nếu shipper giao tới nhất quyết không cho kiểm hàng thì em phải làm sao?")
            assert "đồng kiểm" in r["reply"].casefold() and "0258.222.6999" in r["reply"]

            await reset()
            r = await say("Em ở Nha Trang đặt lúc 18h chiều thì có chắc giao trong hôm nay không?")
            assert "17h" in r["reply"].casefold()
            r = await say("Nếu em đặt online sau 21 giờ tối thì khi nào đơn được xác nhận vậy?")
            assert "21:00" in r["reply"] and "sáng hôm sau" in r["reply"].casefold()

            await reset()
            r = await say("Hôm nay em vắng nhà lúc shipper gọi thì có hẹn lại giờ giao được không?")
            assert "shipper" in r["reply"].casefold() and "mã đơn" in r["reply"].casefold()
            r = await say("Nếu em ghi sai địa chỉ giao hàng mà đơn đã gửi đi vận chuyển rồi thì có đổi được không?")
            assert "mã đơn" in r["reply"].casefold() and "đơn vị vận chuyển" in r["reply"].casefold()

            await reset()
            r = await say("Em muốn tự đến cửa hàng lấy hàng trực tiếp được không shop?")
            assert "showroom" in r["reply"].casefold() and "0833.41.6868" in r["reply"]
            r = await say("Trường hợp đơn vận chuyển bị thất lạc thì ai hỗ trợ kiểm tra vậy em?")
            assert "0258.222.6999" in r["reply"] and "mã đơn" in r["reply"].casefold()

            # Nhóm 3: An toàn sản phẩm, chính hãng & bảo mật (STT 17–24)
            await reset()
            r = await say("Nếu gặp hũ yến nắp bị phồng lên hoặc mở không nghe tiếng bụp thì có dùng được không?")
            assert "không nên sử dụng" in r["reply"].casefold() and "48 giờ" in r["reply"] and not r["reference_id"]
            r = await say("Còn hũ có màu lạ bất thường thì xử lý thế nào shop?")
            assert "không nên sử dụng" in r["reply"].casefold() and "hsd" in r["reply"].casefold()

            await reset()
            r = await say("Hạn sử dụng trên nắp bị mờ không đọc được thì em có nên uống không shop?")
            assert "không sử dụng" in r["reply"].casefold() and "ảnh" in r["reply"].casefold()
            r = await say("Em tìm quanh hũ không thấy mã lô in ở đâu hết, làm sao kiểm tra?")
            assert "nhãn" in r["reply"].casefold() and "kỹ thuật" in r["reply"].casefold()

            await reset()
            r = await say("Nếu nhận kiện hàng thấy sản phẩm bị rò rỉ chảy nước thì xử lý sao shop?")
            assert "không sử dụng" in r["reply"].casefold() and "48 giờ" in r["reply"]
            r = await say("Còn tem nhãn bị rách lúc giao tới thì có được hỗ trợ đổi không?")
            assert "48 giờ" in r["reply"] and "ảnh" in r["reply"].casefold()

            await reset()
            r = await say("Nếu em nghi ngờ hàng mua phải là hàng giả thì shop hỗ trợ xác minh kiểu gì?")
            assert "mã lô" in r["reply"].casefold() and "không kết luận" in r["reply"].casefold()
            r = await say("Chỉ cần quét mã vạch trên hộp có đủ khẳng định hàng thật giả chính hãng không em?")
            assert "mã vạch" in r["reply"].casefold() and "không đủ" in r["reply"].casefold()

            await reset()
            r = await say("Bên em có gửi giấy kiểm nghiệm theo đúng lô hàng mình mua không?")
            assert "kỹ thuật" in r["reply"].casefold() and "mã lô" in r["reply"].casefold()
            r = await say("Cho mình xin mã số đăng ký FDA Hoa Kỳ và bản sao giấy chứng nhận riêng cho từng mã sản phẩm nhé?")
            assert "11023211418" in r["reply"] and "bản sao" in r["reply"].casefold()

            await reset()
            r = await say("Nếu nhận sản phẩm thực tế khác hình ảnh trên web thì phản ánh ở đâu shop?")
            assert "0258.222.6999" in r["reply"] and "sieuthidt.com" not in r["reply"].casefold()
            r = await say("Muốn phản ánh thái độ nhân viên phục vụ chưa tốt thì liên hệ kênh nào?")
            assert "0258.222.6999" in r["reply"] and "07:30" in r["reply"]

            await reset()
            r = await say("Nếu mình muốn chuyển khoản ngân hàng luôn thì số tài khoản chính thức của công ty là gì?")
            assert "56766666678" in r["reply"]
            r = await say("Ngoài chuyển khoản thì mình nhận hàng trả tiền mặt COD được không?")
            assert any(k in r["reply"].casefold() for k in ("cod", "nhận hàng", "tiền mặt"))

            await reset()
            r = await say("Shop có cam kết bảo mật thông tin SĐT và địa chỉ khách hàng, không chia sẻ cho bên thứ ba không?")
            assert "bảo mật" in r["reply"].casefold() and "không bán, chia sẻ" in r["reply"].casefold()
            r = await say("Sau khi mua xong em muốn yêu cầu xóa dữ liệu cá nhân thì liên hệ qua đâu?")
            assert "0258.222.6999" in r["reply"] and "info@dtvietnam.com" in r["reply"].casefold()

            # Nhóm 4: Thông tin chưa niêm yết & giới hạn dữ liệu (STT 25–31)
            await reset()
            r = await say("DTNest yến chưng đường phèn 70ml có chính xác bao nhiêu kcal một hũ vậy?")
            assert "chưa có" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Ừ chưa có thì nhờ nhân viên kiểm tra giúp mình nha.")
            assert r["reference_id"] and r["reference_id"].startswith("SUP-")

            await reset()
            r = await say("Yến hũ chưng sẵn chưa mở nắp mình bỏ vào ngăn đá tủ lạnh bảo quản được không?")
            assert "ngăn đá" in r["reply"].casefold() and "kho/kỹ thuật" in r["reply"].casefold()
            r = await say("Còn rong nho tách nước chưa mở gói bỏ vào ngăn đá tủ đông được không shop?")
            assert "ngăn đá" in r["reply"].casefold() and "kho/kỹ thuật" in r["reply"].casefold()

            await reset()
            r = await say("Kích thước dài rộng cao của hộp quà yến 6 hũ là bao nhiêu cm vậy shop?")
            assert "kho/kỹ thuật" in r["reply"].casefold() and "chè tổ yến" not in r["reply"].casefold()
            r = await say("Shop có dịch vụ ghi thiệp chúc mừng bỏ kèm hộp quà giao thẳng tới nhà người nhận không?")
            assert "kho/kỹ thuật" in r["reply"].casefold()

            await reset()
            for q in (
                "Trong hộp rong nho tách nước Okinawa 5 gói có tặng kèm sẵn gói sốt mè rang bên trong không shop?",
                "Làm sao nhận biết cảm quan bằng mắt thường gói rong nho tách nước bị hỏng khi còn hạn vậy?",
                "Showroom bên mình có chương trình thu đổi vỏ hũ thủy tinh yến đã uống hết để trừ tiền không?",
                "Mua hàng nhiều lần có chính sách tích điểm thẻ thành viên VIP đổi quà không shop?",
            ):
                await reset()
                rm = await say(q)
                assert "kho/kỹ thuật" in rm["reply"].casefold() and not rm["reference_id"]

            await reset()
            r = await say("Shop có nhận đóng thùng gửi chành xe hoặc xe đò về quê cho em không? Cước nhà xe bao nhiêu?")
            assert "kho/kỹ thuật" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Thôi để mình đặt giao tận nhà như bình thường cũng được, chưa cần chuyển nhân viên đâu.")
            assert "không chuyển nhân viên" in r["reply"].casefold() and not r["reference_id"]

            await reset()
            r = await say("Mình mua yến chưng 70ml với rong nho xách tay mang lên máy bay nội địa được không?")
            assert "máy bay" in r["reply"].casefold()
            r = await say("Còn mang sang Mỹ hoặc Úc thì hải quan có cho qua không shop?")
            assert "hải quan" in r["reply"].casefold() and "mỹ" in r["reply"].casefold()

            # Nhóm 5: B2B, giá sỉ, VAT, in logo & tham quan (STT 32–38)
            await reset()
            r = await say("Mình định mua 100 hộp yến thì giá sỉ bao nhiêu vậy shop?")
            assert "giá sỉ" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Nếu lấy 200 hộp thì sao?")
            assert "200" in r["reply"] and "giá sỉ" in r["reply"].casefold() and not r["reference_id"]

            await reset()
            r = await say("Mua tối thiểu bao nhiêu hộp thì được chiết khấu giá đại lý vậy em?")
            assert "tối thiểu" in r["reply"].casefold() and "phòng kinh doanh" in r["reply"].casefold()
            r = await say("Bên em có gửi mẫu thử miễn phí cho đơn đặt sỉ số lượng lớn không? Mình mới chỉ hỏi giá sỉ thôi có phải lập phiếu liền không?")
            assert "showroom" in r["reply"].casefold() and not r["reference_id"]

            await reset()
            r = await say("Công ty mình định đặt 150 hộp quà Tết, muốn xin chiết khấu giá sỉ, in logo riêng và xuất hóa đơn VAT thì làm sao?")
            assert r["business_state"] == "CONSULT_SUGGEST_HANDOFF" and not r["reference_id"]
            r = await say("Đồng ý, kết nối nhân viên giúp mình nhé.")
            assert r["business_state"] == "HANDOFF_SAVED" and r["reference_id"]

            await reset()
            r = await say("Công ty cần báo giá bằng văn bản và cho hỏi giá bán lẻ với báo giá sỉ đã bao gồm VAT chưa?")
            assert "văn bản" in r["reply"].casefold() and "vat" in r["reply"].casefold()
            r = await say("Nếu nhận hàng xong mới gửi thông tin xuất hóa đơn điện tử thì liên hệ ai?")
            assert "0833.41.6868" in r["reply"] and "mã đơn" in r["reply"].casefold()

            await reset()
            r = await say("Đơn doanh nghiệp 80 hộp quà giao nhiều địa chỉ khác nhau bên shop có hỗ trợ không?")
            assert "phòng kinh doanh" in r["reply"].casefold()
            r = await say("Bên mình có làm set hộp quà theo ngân sách công ty riêng không em?")
            assert "phòng kinh doanh" in r["reply"].casefold() and "ngân sách" in r["reply"].casefold()

            await reset()
            r = await say("Đoàn du lịch bên mình ghé Nha Trang muốn đăng ký tham quan nhà máy D&T và dùng thử yến, rong nho miễn phí được không?")
            assert "tham quan" in r["reply"].casefold() and "0833.41.6868" in r["reply"]
            r = await say("Ngoài ra mình muốn hỏi thêm có đăng ký làm đại lý phân phối yến sào ở tỉnh được không?")
            assert "đại lý" in r["reply"].casefold()

            await reset()
            r38a = await say("Bên mình cần đối soát công nợ hợp đồng đại lý tháng trước, cho mình gặp nhân viên phụ trách nhé.")
            assert r38a["business_state"] == "HANDOFF_SAVED" and r38a["reference_id"]
            r38b = await say("Mã hợp đồng ĐL-KH09, số điện thoại liên hệ của mình là 0900000838 nhé.")
            assert r38b["reference_id"] == r38a["reference_id"] and not r38b["draft_order"]

            # Nhóm 6: Khiếu nại thật, quản lý phiếu SUP & bảo mật phiên (STT 39–45)
            await reset()
            before39 = len(app.state.sheets_store.list_support_requests())
            r39a = await say("Kiện hàng vừa giao cho mình bị bể 1 hũ yến đường phèn rồi shop ơi.")
            sup39 = r39a["reference_id"]
            assert sup39 and sup39.startswith("SUP-")
            r39b = await say("SĐT của mình là 090123 nhé.")
            assert "10" in r39b["reply"] and not r39b["draft_order"]
            r39c = await say("À mình gõ thiếu, SĐT đúng là 0900000839 nha.")
            assert r39c["reference_id"] == sup39 and not r39c["draft_order"]
            r39d = await say("Mình nhắn thêm là vỏ hộp ngoài cũng bị móp góc nữa nhé.")
            assert r39d["reference_id"] == sup39
            assert len(app.state.sheets_store.list_support_requests()) - before39 == 1

            await reset()
            r40a = await say("Yến vừa mở bị chua rồi shop ơi, xử lý sao đây?")
            sup40 = r40a["reference_id"]
            assert sup40 and "ngưng sử dụng" in r40a["reply"].casefold()
            r40b = await say("Yến bị chua lắm luôn á shop.")
            assert r40b["reference_id"] == sup40
            r40c = await say("Mình chỉ muốn nhân viên nhắn tin qua chat thôi, không muốn gọi điện thoại nhé.")
            assert any(k in r40c["reply"].casefold() for k in ("tin nhắn", "chat")) and not r40c["draft_order"]

            await reset()
            r41a = await say("Tôi đặt 6 hũ mà giao tới chỉ có 5 hũ thôi shop.")
            sup41 = r41a["reference_id"]
            assert sup41 and "thiếu 1 hũ" in r41a["reply"].casefold()
            r41b = await say("Đồng ý, chuyển nhân viên xử lý giúp mình nha.")
            assert r41b["reference_id"] == sup41
            r41c = await say(f"Phiếu {sup41} bổ sung nội dung: hộp còn nguyên băng keo shop dán.")
            assert r41c["reference_id"] == sup41 and "bổ sung" in r41c["reply"].casefold()

            await reset()
            r42a = await say("Phiếu SUP-20261218-9073 có nhân viên hỗ trợ chưa shop? Không tạo phiếu mới nha.")
            assert "chưa xác minh" in r42a["reply"].casefold() and not r42a["reference_id"]
            r42b = await say("Phiếu SUP-20261218-9073 bổ sung nội dung: đổi địa chỉ hoàn hàng sang Quận 1.")
            assert "chưa xác minh" in r42b["reply"].casefold() and not r42b["reference_id"]

            await reset()
            r43a = await say("Thùng hàng vừa nhận mở ra thấy gói rong nho tách nước bị rách bao bì chảy nước muối ra ngoài rồi shop.")
            sup43 = r43a["reference_id"]
            assert sup43 and r43a["business_state"] == "HANDOFF_SAVED"
            r43b = await say("Em ghi số liên hệ của chị là 0900000843 và chỉ nhắn tin/chat chứ đừng gọi điện giờ hành chính nhé.")
            assert r43b["reference_id"] == sup43 and not r43b["draft_order"]

            await reset()
            r44a = await say("Mình đã có mã phiếu hỗ trợ rồi thì có cần gửi lại lập phiếu mới không shop?")
            assert "không cần lập phiếu mới" in r44a["reply"].casefold() and "mã phiếu" in r44a["reply"].casefold()
            r44b = await say("Nếu mình tự giải quyết xong rồi muốn hủy yêu cầu hỗ trợ thì làm sao?")
            assert "mã phiếu" in r44b["reply"].casefold() and "đóng" in r44b["reply"].casefold()

            await reset()
            r45a = await say("Tôi muốn gặp quản lý để giải quyết khiếu nại. TEST nội bộ, không xử lý thật.")
            assert "xin lỗi" in r45a["reply"].casefold() and "sđt" in r45a["reply"].casefold()
            r45b = await say("SĐT của tôi là 0900000845, đơn giao thiếu hàng từ hôm qua chưa ai gọi lại.")
            assert r45b["reference_id"] and not r45b["draft_order"]

            # Nhóm 7: Hotline, giờ trực, kênh liên hệ & chống lặp đổi chủ đề (STT 46–50)
            await reset()
            r = await say("Có nhân viên trực lúc 10 giờ tối không shop?")
            assert "07:30" in r["reply"] and "21:00" in r["reply"] and "24/7" in r["reply"]
            r = await say("Thế Chủ nhật nhân viên có làm việc không? Cho em xin số hotline CSKH luôn.")
            assert "chủ nhật" in r["reply"].casefold() and "0258.222.6999" in r["reply"]

            await reset()
            r = await say("Muốn gặp nhân viên có bắt buộc cung cấp tên trước không em?")
            assert "vấn đề" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Chỉ hỏi thông tin chính sách thôi có bắt buộc cung cấp địa chỉ không?")
            assert "không cần" in r["reply"].casefold() and "địa chỉ" in r["reply"].casefold()

            await reset()
            r = await say("Không có mã đơn thì làm sao tra cứu kiểm tra đơn hàng được shop?")
            assert "sđt" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Số điện thoại di động nhập bao nhiêu chữ số vậy em?")
            assert "10" in r["reply"] and "0" in r["reply"]

            await reset()
            r = await say("Cho gap nv ik. TEST nội bộ, không xử lý thật.")
            assert "vấn đề" in r["reply"].casefold() and not r["reference_id"]
            r = await say("Tôi không muốn cung cấp số điện thoại, nhắn qua chat thôi được không?")
            assert any(k in r["reply"].casefold() for k in ("qua chat", "tin nhắn"))
            r = await say("Thôi không cần hỗ trợ nữa đâu em.")
            assert not r["draft_order"]

            await reset()
            r50a = await say("Quy định đổi trả hàng lỗi bên shop thế nào?")
            assert "48 giờ" in r50a["reply"] and "14 ngày" in r50a["reply"]
            r50b = await say("À tiện cho mình hỏi rong nho Okinawa có những loại nào và giá bao nhiêu?")
            assert "70.000đ" in r50b["reply"] and "85.000đ" in r50b["reply"] and "48 giờ" not in r50b["reply"]
            r50c = await say("Còn chè tổ yến có những loại nào em?")
            assert "110.000đ" in r50c["reply"] and "250.000đ" in r50c["reply"] and "48 giờ" not in r50c["reply"]
            assert not app.state.sheets_store.list_orders()
