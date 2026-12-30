"""Hồi quy phiên Admin #086d7636: câu nối tiếp ngắn phải bám đúng dòng sản phẩm đang tư vấn."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.ai_prompt_spec import sanitize_plain_text_reply
from app.catalog_lookup import parse_budget_range
from app.config import Settings
from app.curated_answers import parse_budget
from app.main import create_app


@pytest_asyncio.fixture()
async def appf(tmp_path: Path):
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="followup-context-secret-key-32chars!!",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"),
        LOCAL_UPLOADS_DIR=str(tmp_path / "uploads"),
        GEMINI_API_KEY="",
        QWEN_ENABLED=False,
        RATE_LIMIT_MAX_REQUESTS=1000,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


async def _talk(app, messages: list[str]) -> list[dict]:
    out = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/sessions", json={"reset": True})
        for m in messages:
            out.append((await client.post("/api/v1/chat/messages", json={"message": m})).json())
    return out


@pytest.mark.asyncio
async def test_kids_followups_stay_in_kids_line(appf):
    r = await _talk(appf, ["Tư vấn yến cho trẻ 4 tuổi cho tôi", "còn sản phẩm nào khác tương tự không", "tôi muốn tham khảo thêm", "sản phẩm đâu"])
    for body in r[1:]:
        reply = body["reply"]
        assert "trẻ em" in reply, reply
        assert "đường phèn 70ml" not in reply, reply
        assert "thoải mái trao đổi thêm" not in reply, reply
        assert body["images"], reply
    assert "Sữa yến" in r[1]["reply"]


@pytest.mark.asyncio
async def test_order_one_lock_uses_kids_product(appf):
    r = await _talk(appf, ["Tư vấn yến cho trẻ 4 tuổi cho tôi", "tôi một lốc đi"])
    assert r[1]["draft_order"] is not None
    assert r[1]["draft_order"]["items"][0]["product_code"] == "KN-YKT70L6"


@pytest.mark.asyncio
async def test_gift_more_and_all(appf):
    r = await _talk(appf, ["tôi muốn mua quà biếu ông bà", "CÒn loại nào khác không"])
    assert "không đường" in r[0]["reply"]
    assert "đã giới thiệu hết" not in r[1]["reply"]
    assert "320.000đ" in r[1]["reply"]


@pytest.mark.asyncio
async def test_this_product_detail_and_box_format(appf):
    r = await _talk(appf, ["Ông bà lớn tuổi kiêng đường dùng yến nào", "cho tôi thêm thông tin về sản phẩm này đi", "Có loại hộp nào"])
    assert "Isomalt" in r[1]["reply"] and "Chè" not in r[1]["reply"]
    assert "290.000đ" in r[2]["reply"] and "hết hàng" not in r[2]["reply"]


@pytest.mark.asyncio
async def test_both_and_prices_yen_che(appf):
    r = await _talk(appf, ["Yến chưng và yến chè luôn", "Cả 2"])
    assert "250.000đ" in r[0]["reply"] and "240.000đ" in r[0]["reply"]
    assert "ngoài chuyên môn" not in r[1]["reply"]
    assert "Chè" in r[1]["reply"] and "Hộp quà yến" in r[1]["reply"]


@pytest.mark.parametrize(
    "msg,must,must_not",
    [
        ("Mẹ mình đang mang thai tháng thứ 5, shop có sản phẩm nào?", "bác sĩ", "Hộp quà"),
        ("Mình ăn chay trường, shop có sản phẩm nào?", "rong nho", "Yến chưng"),
        ("Có sản phẩm nào không dùng đường kính không?", "Isomalt", "Thạch"),
        ("muốn mua số lượng lớn", "bao nhiêu", "ngoài chuyên môn"),
        ("Mình muốn mua quà cho sếp.", "380.000đ", "không có bán"),
        ("Tìm sản phẩm dùng cho bé trong khoảng 200.000–300.000đ.", "296.000đ", ": 38.000đ"),
        ("Hộp 240.000đ có gì", "KhaNest Hộp quà yến chưng đường phèn", "kiểm tra lại"),
        ("Mình muốn mua rong nho, không lấy yến", "190.000đ", "Yến chưng"),
        ("Mình kiêng ngọt, nhưng tìm hộp yến đường phèn rẻ nhất nhé.", "240.000đ", "chưa phù hợp"),
        ("Mình muốn sản phẩm ngoài yến, nhưng gợi ý thêm chè tổ yến cũng được.", "thạch rong nho", "còn hàng"),
        ("Sao có 1 dòng yến cho người già thôi hả", "không đường", "1.000đ"),
    ],
)
@pytest.mark.asyncio
async def test_single_question_rules(appf, msg, must, must_not):
    body = (await _talk(appf, [msg]))[0]
    assert must in body["reply"], body["reply"]
    assert must_not not in body["reply"], body["reply"]
    assert body["handoff"]["requested"] is False


@pytest.mark.asyncio
async def test_budget_followup_within_context(appf):
    r = await _talk(appf, ["Mình muốn mua rong nho, không lấy yến", "Có loại nào dưới 100.000đ"])
    assert "Yến" not in r[1]["reply"], r[1]["reply"]
    assert "70.000đ" in r[1]["reply"]


def test_literal_backslash_n_and_line_budget_parse():
    assert sanitize_plain_text_reply("Dạ\\n- A") == "Dạ\n- A"
    assert parse_budget_range("Sao có 1 dòng yến cho người già thôi hả") == (None, None)
    assert parse_budget("khoảng 200.000–300.000đ") == (200000, 300000)


@pytest.mark.parametrize(
    "opener,follow,must,must_not",
    [
        ("Rong nho tách nước có những loại nào", "giá bao nhiêu", "190.000đ", "Anh/chị đang tìm"),
        ("Rong nho tách nước có những loại nào", "thông tin sản phẩm này", "rong nho", "gửi em tên"),
        ("Yến tươi thố 800g", "thông tin sản phẩm này", "thố 800g", "gửi em tên"),
        ("Sữa yến cho bé có không", "tôi lấy 1 lốc đi", "chưa có loại lốc", "đường phèn"),
        ("Chè tổ yến có gì", "tôi lấy 1 lốc đi", "chưa có loại lốc", "đường phèn"),
        ("Yến không đường có loại nào", "có loại nào rẻ hơn không", "37.000đ", "trẻ em"),
        ("Cho tôi xem yến đông trùng hạ thảo", "giá bao nhiêu", "380.000đ", "số mấy"),
        ("Nước trái cây Baby Joy có vị gì", "tất cả đi", "Việt quất", "Yến chưng"),
        ("Thạch rong nho có những loại nào", "có loại hộp nào", "238.000đ", "Rong nho tách nước"),
        ("Yến cho bé 5 tuổi", "có loại hộp nào", "296.000đ", "đường phèn (6"),
    ],
)
@pytest.mark.asyncio
async def test_followups_keep_context_for_every_line(appf, opener, follow, must, must_not):
    r = await _talk(appf, [opener, follow])
    reply = r[1]["reply"]
    assert must.lower() in reply.lower(), reply
    assert must_not not in reply, reply
    assert r[1]["handoff"]["requested"] is False


def _shown_names(body):
    return {im["title"] for im in body["images"] if im.get("category") == "product"}


@pytest.mark.asyncio
async def test_elder_conversation_stays_with_audience_and_no_health_ranking(appf):
    r = await _talk(appf, [
        "có sản phẩm cho ông bà khồn",
        "còn loại khác không",
        "đang hỏi cho ông bà mà",
        "còn khác không",
        "loại cho ông bà mà bổ nhất á",
        "tui tưởng cái gì đông trùng hạ thảo gì bổ nhất chớ",
        "tui hỏi là nó có phải bổ nhất không",
        "dị chốt lại trong tất cả sản phẩm thì cái nào phù hợp với ông bà và là bổ nhất",
    ])
    seen = set()
    for turn in r[:4]:
        text = turn["reply"].lower()
        assert "ông bà" in text
        assert not any(s in text for s in ("rong nho", "thạch", "baby joy", "trẻ em"))
        current = _shown_names(turn)
        assert current and not (seen & current), turn
        seen |= current
        assert not turn["draft_order"]
    for turn in r[4:]:
        text = turn["reply"].lower()
        assert "chưa có căn cứ" in text and "35%" in text and "đông trùng hạ thảo" in text, turn
        assert "60.000đ" in text and "đường phèn" in text
        assert "bồi bổ thể lực tốt nhất" not in text
        assert not any("bé" in q["label"].lower() for q in turn.get("quick_replies", []))
        assert not turn["draft_order"]


@pytest.mark.asyncio
async def test_more_respects_elder_sugar_and_gift_budget(appf):
    r = await _talk(appf, [
        "Tư vấn quà biếu ông bà kiêng ngọt dưới 300k",
        "còn loại khác không",
        "cái nào bổ nhất",
    ])
    for turn in r:
        assert "đông trùng" not in turn["reply"].lower(), turn
        for im in turn["images"]:
            assert "không đường" in im["title"].lower(), turn
    assert "chưa có căn cứ" in r[-1]["reply"].lower()
    assert "290.000đ" in r[-1]["reply"]


@pytest.mark.asyncio
async def test_explicit_recipient_change_is_not_locked_to_elder(appf):
    r = await _talk(appf, ["có sản phẩm cho ông bà không", "Mình mua cho bé", "còn loại khác không"])
    assert "trẻ em" in r[1]["reply"].lower()
    assert "ông bà" not in r[2]["reply"].lower()


@pytest.mark.asyncio
async def test_elder_seen_survives_context_reload(appf):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=appf), base_url="http://t") as c:
        await c.post("/api/v1/sessions", json={"reset": True})
        async def talk(m):
            return (await c.post("/api/v1/chat/messages", json={"message": m})).json()
        a = await talk("có sản phẩm cho ông bà không")
        b = await talk("còn loại khác không")
        appf.state.mvp_engine._session_ctx.clear()
        d = await talk("còn khác không")
        assert _shown_names(d) and not (_shown_names(d) & (_shown_names(a) | _shown_names(b)))


@pytest.mark.asyncio
async def test_elders_in_n8n_mode_do_not_call_model_for_more_or_best(tmp_path, monkeypatch):
    settings = Settings(
        ORCHESTRATOR_MODE="n8n", SESSION_SECRET_KEY="elder-n8n-test-secret-32chars",
        DATABASE_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "c.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "sheets"), GEMINI_API_KEY="",
        QWEN_ENABLED=False, RATE_LIMIT_MAX_REQUESTS=1000,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async def unexpected(*args, **kwargs):
            pytest.fail("Không cần n8n cho câu hỏi nối tiếp đơn giản này")
        monkeypatch.setattr(app.state.n8n_client, "dispatch", unexpected)
        r = await _talk(app, ["có sản phẩm cho ông bà khồn", "còn loại khác không", "tui hỏi nó có phải bổ nhất không"])
        assert all(t["integration_mode"].startswith("curated_answer:elder_") for t in r)
        assert "35%" in r[2]["reply"] and "chưa có căn cứ" in r[2]["reply"]
def test_closing_question_matches_shown_products():
    import csv
    from app.catalog_lookup import _KNOWN_CODES_WITH_LOC, build_friendly_recipient_and_need_question as q

    rows = {r["product_code"]: r for r in csv.DictReader(open(Path(__file__).resolve().parents[1] / "seed" / "Products.csv", encoding="utf-8"))}
    assert _KNOWN_CODES_WITH_LOC == {c for c in rows if c.endswith("L6")}
    gifts = [rows["DT-YDP70HQ"], rows["KN-YDP70HQ"], rows["CYH2"]]
    out = q(gifts, "hộp quà cao cấp tối đa 300.000đ", {"recipient": "be"})
    assert "bé" not in out and "Lốc" not in out
    sugar_free = [rows["DT-YKD70"], rows["DT-YKD70HQ"]]
    out = q(sugar_free, "có", {"recipient": "be", "dietary": "khong_duong"})
    assert "bé" not in out and "Lốc" not in out


def test_adult_age_replaces_child_need():
    from app.catalog_lookup import empty_known_needs, extract_needs_from_message
    needs = extract_needs_from_message("trên 20 tuổi", {**empty_known_needs(), "recipient": "be"})
    assert (needs["recipient"], needs["child_age"]) == ("nguoi_lon", None)


@pytest.mark.asyncio
async def test_adult_age_leaves_kids_line(appf):
    r = await _talk(appf, ["sản phẩm cho trẻ em", "trên 20 tuổi", "anh muốn lốc"])
    assert all("trẻ em" not in b["reply"] for b in r[1:]), r
    assert "lốc" in r[2]["reply"].lower()


@pytest.mark.asyncio
async def test_zip_bag_follows_current_line(appf):
    from app.catalog_lookup import detect_short_format_reply
    assert detect_short_format_reply("túi zip đi") == "goi"
    r = await _talk(appf, ["sản phẩm cho trẻ em", "rong nho ngon k", "túi zip đi"])
    assert "Gói zip 100g" in r[2]["reply"] and "Yến chưng" not in r[2]["reply"], r


@pytest.mark.asyncio
async def test_other_flavor_uses_current_product(appf):
    r = await _talk(appf, ["thạch rong nho có loại nào", "cho anh hộp lớn nhất", "có vị khác không"])
    assert "thạch mềm" in r[2]["reply"].lower() and "sản phẩm nào" not in r[2]["reply"], r
    assert r[2]["business_state"] == "CONSULTING" and "cam" in r[2]["reply"].lower()


@pytest.mark.asyncio
async def test_bank_account_comes_from_policy(appf):
    import re
    pay = next(p for p in appf.state.sheets_store.load_catalog().policies if p["policy_id"] == "POL_PAY_01")
    stk = re.search(r"STK: (\d+)", pay["content"]).group(1)
    r = await _talk(appf, ["cho mình số tài khoản"])
    assert stk in r[0]["reply"]


@pytest.mark.parametrize(
    ("message", "recipient", "child_age"),
    [
        ("chị 30 tuổi mua cho bé 3 tuổi", "be", "3 tuoi"),
        ("mua cho mẹ 70 tuổi", "ong_ba", None),
        ("vợ em bầu 28 tuổi", "ba_bau", None),
        ("người ốm 45 tuổi", "nguoi_om", None),
        ("bé 18 tháng tuổi", "be", "18 thang"),
    ],
)
def test_age_does_not_hide_who_it_is_for(message, recipient, child_age):
    from app.catalog_lookup import extract_needs_from_message
    needs = extract_needs_from_message(message, None)
    assert (needs["recipient"], needs["child_age"]) == (recipient, child_age)


@pytest.mark.asyncio
async def test_parent_age_still_gets_kids_products(appf):
    r = await _talk(appf, ["chị 30 tuổi mua cho bé 3 tuổi"])
    assert "trẻ em" in r[0]["reply"]


@pytest.mark.asyncio
async def test_gift_cheaper_uses_lowest_shown_price_and_stays_boxed(appf):
    """Hỏi quà biếu rồi hỏi rẻ hơn phải lấy mốc thấp nhất vừa gợi ý (190k), không rơi sang chén lẻ 110k."""
    r = await _talk(appf, [
        "có món nào làm quà khong",
        "còn loại khác rẻ hơn không",
    ])
    assert "190.000đ" in r[0]["reply"]
    assert "190.000đ" in r[1]["reply"]
    assert "240.000đ" not in r[1]["reply"]
    assert "Chè Yến" not in r[1]["reply"]
    assert any(p in r[1]["reply"] for p in ("70.000đ", "85.000đ", "95.000đ"))
    assert not r[1]["draft_order"]

    # Đối chứng: hỏi riêng hộp quà yến rẻ hơn vẫn ra KhaNest 240k; phản biện "ở trên có 190 rẻ hơn mà" xác nhận 190k và gợi hộp < 190k
    r2 = await _talk(appf, [
        "có món nào làm quà khong",
        "riêng hộp quà yến có loại nào rẻ hơn không",
        "ủa thấy ở trên có 190 rẻ hơn mà",
    ])
    assert "240.000đ" in r2[1]["reply"]
    assert "190.000đ" in r2[2]["reply"]
    assert "Chè Yến" not in r2[2]["reply"]
    assert any(p in r2[2]["reply"] for p in ("70.000đ", "85.000đ", "95.000đ"))
    assert not r2[2]["draft_order"]
