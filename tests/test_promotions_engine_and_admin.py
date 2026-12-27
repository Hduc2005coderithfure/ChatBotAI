from __future__ import annotations

import csv
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.promotions_engine import PROMO_FIELDNAMES, evaluate_cart_promotions


def _sign_fb_payload(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _build_fb_webhook_event(psid: str, text: str, mid: str) -> bytes:
    payload = {
        "object": "page",
        "entry": [
            {
                "id": "1535832132940876",
                "time": 1796999999000,
                "messaging": [
                    {
                        "sender": {"id": psid},
                        "recipient": {"id": "1535832132940876"},
                        "timestamp": 1796999999000,
                        "message": {"mid": mid, "text": text},
                    }
                ],
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


@pytest.fixture
def promo_app(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="test-promotions-secret-key-32-bytes-ok",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "promo_suite.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        GEMINI_API_KEY="",
        GEMINI_DIRECT_FALLBACK_ENABLED=False,
        QWEN_ENABLED=False,
        FB_APP_SECRET="test_fb_promo_secret",
        FB_VERIFY_TOKEN="test_fb_verify_token",
        FB_PAGE_ACCESS_TOKEN="EAATEST_FAKE_TOKEN_FOR_PROMO_SUITE",
        FB_MERGE_WAIT_SECONDS=0,  # không chờ gộp tin trong kiểm thử
        PUBLIC_BASE_URL="https://demo.sieuthidt.test",
        RATE_LIMIT_MAX_REQUESTS=300,
    )
    return create_app(settings)


async def _chat(client: httpx.AsyncClient, message: str, *, reset: bool = False) -> dict[str, Any]:
    if reset:
        await client.post("/api/v1/sessions", json={"reset": True})
    res = await client.post("/api/v1/chat/messages", json={"message": message})
    assert res.status_code == 200, res.text
    return res.json()


def test_unit_all_four_promo_types_controlled_stacking_and_oos_gift_guard(promo_app, tmp_path: Path) -> None:
    sheets = promo_app.state.sheets_store if hasattr(promo_app.state, "sheets_store") else None
    from app.sheets_store import LocalCsvSheetsStore

    store = sheets or LocalCsvSheetsStore(seed_dir="seed", runtime_dir=tmp_path / "sheets")
    catalog = store.load_catalog()
    promos = store.load_promotions()
    assert len(promos) >= 8

    # 1. PRODUCT_DISCOUNT trên CYH4 (480.000đ < 500k) -> giảm 5% = 24.000đ
    cyh4 = catalog.get_by_code("CYH4")
    assert cyh4 is not None
    res_p = evaluate_cart_promotions(
        [{"product_code": "CYH4", "product_name": cyh4["product_name"], "qty": 1, "unit_price_vnd": 480_000, "line_total_vnd": 480_000}],
        catalog,
        promos,
    )
    assert res_p["discount_vnd"] == 24_000
    assert res_p["subtotal_after_discount_vnd"] == 456_000
    assert res_p["applied_promotions"][0]["promo_id"] == "KM_CHEYEN_THO_VIP"

    # 2. Controlled Stacking: 3 hộp quà DT-YDP70HQ (825k) + 4 gói Rong nho DT-RT100 (280k) = 1.105.000đ + mã DTFOOD10
    # - Non-stackable tốt nhất: KM_DON_1TRIEU (8% = 88.400đ) thắng KM_HOPQUA_COMBO3 (41.250đ + quà 45.000đ = 86.250đ) & KM_DON_500K (30.000đ)
    # - Stackable cộng thêm: KM_RONGNHO_MUA4TANG1 (tặng 1 DT-RT100)
    # - VOUCHER_DTFOOD10 không cộng dồn (quyết định của chủ dự án): 50.000đ thua 88.400đ nên không áp
    ydp_hq = catalog.get_by_code("DT-YDP70HQ")
    rt100 = catalog.get_by_code("DT-RT100")
    assert ydp_hq and rt100
    res_stack = evaluate_cart_promotions(
        [
            {"product_code": "DT-YDP70HQ", "product_name": ydp_hq["product_name"], "qty": 3, "unit_price_vnd": 275_000, "line_total_vnd": 825_000},
            {"product_code": "DT-RT100", "product_name": rt100["product_name"], "qty": 4, "unit_price_vnd": 70_000, "line_total_vnd": 280_000},
        ],
        catalog,
        promos,
        voucher_code="DTFOOD10",
    )
    applied_ids = {a["promo_id"] for a in res_stack["applied_promotions"]}
    assert applied_ids == {"KM_DON_1TRIEU", "KM_RONGNHO_MUA4TANG1"}
    assert res_stack["discount_vnd"] == 88_400
    assert res_stack["subtotal_after_discount_vnd"] == 1_105_000 - 88_400
    assert not res_stack["voucher_code"]
    assert len(res_stack["free_gifts"]) == 1
    assert res_stack["free_gifts"][0]["product_code"] == "DT-RT100"

    # 3. Nhập mã Voucher không cộng dồn (KHACHMOI20 = 20k) nhưng ưu đãi tự động KM_HOPQUA_COMBO3 (86.250đ) lợi hơn -> tự chọn ưu đãi lợi hơn & báo rõ
    res_nonstack_v = evaluate_cart_promotions(
        [{"product_code": "DT-YDP70HQ", "product_name": ydp_hq["product_name"], "qty": 3, "unit_price_vnd": 275_000, "line_total_vnd": 825_000}],
        catalog,
        promos,
        voucher_code="KHACHMOI20",
    )
    assert res_nonstack_v["discount_vnd"] == 41_250
    assert res_nonstack_v["free_gifts"][0]["product_code"] == "DT-YDP70"
    assert res_nonstack_v["voucher_code"] is None
    assert res_nonstack_v["voucher_notice"] and "có lợi hơn" in res_nonstack_v["voucher_notice"]

    # 4. Quà tặng đang tạm hết hàng (BJVVQ in_stock=FALSE) -> tuyệt đối không hứa tặng hàng hết kho
    oos_promo = [
        {
            "promo_id": "KM_OOS_GIFT",
            "title": "Test quà hết hàng",
            "promo_type": "BULK_QTY",
            "discount_kind": "GIFT_ONLY",
            "discount_value": 0,
            "scope_type": "ALL",
            "min_qty": 1,
            "gift_product_code": "BJVVQ",
            "gift_qty": 1,
            "is_active": "TRUE",
        }
    ]
    res_oos_gift = evaluate_cart_promotions(
        [{"product_code": "DT-RT100", "product_name": rt100["product_name"], "qty": 1, "unit_price_vnd": 70_000, "line_total_vnd": 70_000}],
        catalog,
        oos_promo,
    )
    assert res_oos_gift["free_gifts"] == []
    assert res_oos_gift["discount_vnd"] == 0


@pytest.mark.asyncio
async def test_freeship_300k_on_post_discount_subtotal_upsell_and_voucher_flow(promo_app) -> None:
    """
    Kiểm chứng:
    - Mốc Freeship 300.000đ nội thành Nha Trang xét trên tổng tiền SAU GIẢM GIÁ.
    - Upsell tinh tế khi thiếu 1 hộp là chạm mốc Combo 3 hộp quà.
    - Đăng ký mã Voucher trước khi lên đơn, áp mã và gỡ mã trực tiếp trong khung chat.
    """
    async with promo_app.router.lifespan_context(promo_app):
        transport = httpx.ASGITransport(app=promo_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Mua 2 hộp quà DT-YDP70HQ (2 x 290k = 580k) -> hưởng KM_DON_500K (-30k = 550k >= 300k) VÀ có gợi ý Upsell mua thêm 1 hộp mở khóa Combo 3 hộp quà
            await client.post("/api/v1/sessions", json={"reset": True})
            r1 = await _chat(client, "Cho mình đặt 2 hộp DT-YDP70HQ giao tới 15 Trần Phú, Nha Trang")
            d1 = r1["draft_order"]
            assert d1 is not None
            assert d1["subtotal_vnd"] == 580_000
            assert d1["discount_vnd"] == 30_000
            assert d1["subtotal_after_discount_vnd"] == 550_000
            assert "Miễn phí nội thành Nha Trang" in (d1["shipping_fee_note"] or "")
            assert d1["upsell_hint"] and "thêm 1 sản phẩm" in d1["upsell_hint"]

            # 2. Mốc Freeship 300k tính SAU GIẢM GIÁ:
            # Đơn 1 hộp DT-YDP70HQ (290k) + 1 hũ KN-YDP70 (37k) = 327.000đ (>= 300k -> đang Freeship tại Nha Trang)
            r2 = await _chat(
                client,
                "Đặt 1 hộp DT-YDP70HQ và 1 hũ KN-YDP70 giao về 18 Lê Thánh Tôn, Nha Trang",
                reset=True,
            )
            d2 = r2["draft_order"]
            assert d2["subtotal_vnd"] == 327_000
            assert d2["discount_vnd"] == 0
            assert "Miễn phí nội thành Nha Trang" in (d2["shipping_fee_note"] or "")

            # Khi khách nhắn áp mã DTFOOD10 -> giảm 10% (-32.700đ), còn 294.300đ (< 300.000đ) -> chuyển sang ghi chú đơn dưới 300.000đ
            r3 = await _chat(client, "Áp mã DTFOOD10 giúp mình nhé")
            d3 = r3["draft_order"]
            assert d3["voucher_code"] == "DTFOOD10"
            assert d3["discount_vnd"] == 32_700
            assert d3["subtotal_after_discount_vnd"] == 294_300
            assert "đơn dưới 300.000đ" in (d3["shipping_fee_note"] or "")
            assert d3["total_vnd"] == 294_300

            # Khách nhắn gỡ mã giảm giá -> quay lại 327.000đ & khôi phục ghi chú Miễn phí nội thành Nha Trang
            r4 = await _chat(client, "Thôi gỡ mã giảm giá ra giúp mình")
            d4 = r4["draft_order"]
            assert d4["voucher_code"] is None
            assert d4["discount_vnd"] == 0
            assert "Miễn phí nội thành Nha Trang" in (d4["shipping_fee_note"] or "")
            assert d4["total_vnd"] == 327_000

            # 3. Khách nhắn mã không tồn tại -> thông báo rõ ràng, không làm hỏng đơn nháp
            r_fake = await _chat(client, "áp mã GIAM9999")
            assert "GIAM9999" in r_fake["reply"]
            assert "không tồn tại" in r_fake["reply"].lower()
            assert r_fake["draft_order"]["discount_vnd"] == 0

            # 4. Khách gửi mã hợp lệ TRƯỚC khi chọn món -> phiên tự nhớ mã và áp ngay khi khách chọn đủ đơn từ 200k (DT-YDP70HQ = 290k -> giảm 29k còn 261k)
            r_pre = await _chat(client, "Cho mình dùng mã DTFOOD10 trước nhé", reset=True)
            assert "DTFOOD10" in r_pre["reply"]
            r_ord = await _chat(client, "Lấy cho mình 1 hộp DT-YDP70HQ")
            assert r_ord["draft_order"]["voucher_code"] == "DTFOOD10"
            assert r_ord["draft_order"]["discount_vnd"] == 29_000
            assert r_ord["draft_order"]["total_vnd"] == 261_000


@pytest.mark.asyncio
async def test_admin_promotions_crud_toggle_schedule_and_confirm_time_reprice(promo_app) -> None:
    """
    Kiểm chứng luồng Quản trị Tab 5 (/admin) & Chốt đơn an toàn:
    - GET / POST / PATCH toggle / DELETE trên /api/v1/admin/promotions, bảo toàn chuẩn cột CSV.
    - Chính sách hết hạn (end_date < hôm nay) tự động có is_live=False, runtime_status='EXPIRED'.
    - Nếu Admin vừa tắt chương trình khuyến mãi ngay trước lúc khách bấm 'Xác nhận đặt hàng',
      hệ thống chặn chốt giá cũ, trả về PRICE_CHANGED (version + 1) để khách xác nhận lại minh bạch.
    """
    async with promo_app.router.lifespan_context(promo_app):
        transport = httpx.ASGITransport(app=promo_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Kiểm tra HTML /admin có Tab 5 'Khuyến mãi & Giảm giá' và API trả đủ 8 chính sách gốc
            adm_html = await client.get("/admin")
            assert adm_html.status_code == 200
            assert 'data-tab="promotions"' in adm_html.text
            assert 'id="promo-modal"' in adm_html.text

            list_res = await client.get("/api/v1/admin/promotions")
            assert list_res.status_code == 200
            initial_promos = list_res.json()["promotions"]
            assert len(initial_promos) == 8

            # 2. Thêm mới 1 chính sách đã hết hạn -> kiểm tra runtime_status == EXPIRED & không áp vào giỏ
            expired_res = await client.post(
                "/api/v1/admin/promotions",
                json={
                    "promo_id": "KM_TEST_EXPIRED",
                    "title": "Khuyến mãi Tết cũ đã hết hạn",
                    "promo_type": "ORDER_THRESHOLD",
                    "discount_kind": "FIXED_VND",
                    "discount_value": 100000,
                    "scope_type": "ALL",
                    "min_qty": 1,
                    "min_subtotal_vnd": 100000,
                    "is_active": True,
                    "start_date": "2024-01-01",
                    "end_date": "2024-02-01",
                    "public_summary": "Giảm 100k đơn từ 100k (đã hết hạn)",
                },
            )
            assert expired_res.status_code == 200
            exp_obj = expired_res.json()["promotion"]
            assert exp_obj["runtime_status"] == "EXPIRED"
            assert exp_obj["is_live"] is False

            # Xóa chính sách test và kiểm tra cấu trúc cột Promotions.csv không bị lệch
            del_res = await client.delete("/api/v1/admin/promotions/KM_TEST_EXPIRED")
            assert del_res.status_code == 200
            promo_csv_path = promo_app.state.sheets_store.promotions_path
            with promo_csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                assert reader.fieldnames == PROMO_FIELDNAMES
                rows = list(reader)
                assert len(rows) == 8

            # 3. Khách tạo đơn nháp đủ thông tin với 3 hộp DT-YDP70HQ (3 x 290k = 870k -> giảm 5% = 43.500đ + tặng 1 DT-YDP70, còn 826.500đ)
            await client.post("/api/v1/sessions", json={"reset": True})
            r_draft = await _chat(
                client,
                "Cho mình đặt 3 hộp DT-YDP70HQ, mình tên Lê Hoàng Nam, SĐT 0912345678, giao tới 25 Nguyễn Thị Minh Khai, Nha Trang",
            )
            draft = r_draft["draft_order"]
            assert draft["status"] == "READY_TO_CONFIRM"
            assert draft["subtotal_vnd"] == 870_000
            assert draft["discount_vnd"] == 43_500
            assert draft["total_vnd"] == 826_500
            assert draft["free_gifts"][0]["product_code"] == "DT-YDP70"

            # Trước khi khách bấm Xác nhận, Admin tạm dừng KM_HOPQUA_COMBO3 (còn KM_DON_500K giảm 30.000đ -> tổng mới 840.000đ)
            tog = await client.patch(
                "/api/v1/admin/promotions/KM_HOPQUA_COMBO3/toggle",
                json={"is_active": False},
            )
            assert tog.status_code == 200
            assert tog.json()["promotion"]["is_live"] is False

            # Khách bấm Xác nhận với version cũ -> nhận PRICE_CHANGED và bản cập nhật giá mới 840.000đ
            c1 = await client.post(
                "/api/v1/orders/confirm",
                json={"draft_id": draft["draft_id"], "version": draft["version"]},
            )
            assert c1.status_code == 200
            c1_data = c1.json()
            assert c1_data["business_state"] == "PRICE_CHANGED"
            repriced = c1_data["draft_order"]
            assert repriced["version"] == draft["version"] + 1
            assert repriced["discount_vnd"] == 30_000
            assert repriced["free_gifts"] == []
            assert repriced["total_vnd"] == 840_000

            # Khách bấm Xác nhận lần 2 với version mới -> chốt đơn thành công & ghi nhận rõ ưu đãi trong Orders.csv
            c2 = await client.post(
                "/api/v1/orders/confirm",
                json={"draft_id": repriced["draft_id"], "version": repriced["version"]},
            )
            assert c2.status_code == 200
            c2_data = c2.json()
            assert c2_data["business_state"] == "ORDER_CONFIRMED"
            saved_order = promo_app.state.sheets_store.find_order_by_id(c2_data["reference_id"])
            assert saved_order is not None
            assert saved_order["total_vnd"] == "840000"
            assert "[ƯU ĐÃI: Giảm 30.000đ]" in saved_order["items_summary"]


@pytest.mark.asyncio
async def test_promotions_parity_across_web_facebook_and_ahachat_bridge(promo_app) -> None:
    """
    Kiểm chứng đồng bộ 100% tư vấn khuyến mãi & hiển thị ưu đãi đơn nháp trên cả 3 cổng:
    Website (/api/v1/chat/messages), Facebook Graph Webhook (/api/v1/webhooks/facebook) và AhaChat Bridge (/api/v1/webhooks/ahachat).
    """
    sent_fb_messages: list[tuple[str, str]] = []

    def _mock_fb_graph(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            body = json.loads(request.content.decode("utf-8"))
            msg = body.get("message") or {}
            if "text" in msg:
                psid = (body.get("recipient") or {}).get("id", "")
                sent_fb_messages.append((psid, msg["text"]))
        return httpx.Response(200, json={"message_id": "m_promo_ok", "attachment_id": "att_promo_1"})

    async with promo_app.router.lifespan_context(promo_app):
        await promo_app.state.fb_http_client.aclose()
        promo_app.state.fb_http_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_fb_graph))

        transport = httpx.ASGITransport(app=promo_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            promo_q = "Shop hiện đang có chương trình khuyến mãi hay mã giảm giá nào không?"

            # 1. Website
            web_res = await _chat(client, promo_q, reset=True)
            assert "DTFOOD10" in web_res["reply"] or "500.000đ" in web_res["reply"] or "3 Hộp quà" in web_res["reply"]

            # 2. AhaChat Bridge (cho khách lạ trên Fanpage)
            aha_res = await client.post(
                "/api/v1/webhooks/ahachat",
                json={"psid": "aha_stranger_888", "message": promo_q},
            )
            assert aha_res.status_code == 200
            aha_texts = [m["text"] for m in aha_res.json().get("messages", []) if m.get("text")]
            assert aha_texts
            assert "\n".join(aha_texts).strip() == web_res["reply"].strip()

            # 3. Facebook Messenger Webhook đặt 3 hộp quà DT-YDP70HQ -> Thẻ tóm tắt Messenger hiện rõ Quà tặng kèm & Ưu đãi giảm
            psid = "7778889991"
            raw_fb = _build_fb_webhook_event(psid, "Cho mình đặt 3 hộp DT-YDP70HQ", "mid.promo.fb.1")
            sig = _sign_fb_payload("test_fb_promo_secret", raw_fb)
            fb_resp = await client.post(
                "/api/v1/webhooks/facebook",
                content=raw_fb,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
            )
            assert fb_resp.status_code == 200

            import asyncio

            for _ in range(40):
                if any(p == psid for p, _ in sent_fb_messages):
                    break
                await asyncio.sleep(0.05)

            fb_joined = "\n".join(t for p, t in sent_fb_messages if p == psid)
            assert "Quà tặng kèm:" in fb_joined
            assert "Ưu đãi giảm" in fb_joined
            assert "826.500đ" in fb_joined
