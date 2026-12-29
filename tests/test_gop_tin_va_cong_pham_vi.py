"""Khách nhắn liền nhiều tin trên Messenger, cổng phạm vi, nhập lại thông tin nhận hàng, tên nút (28/12/2026)."""

import asyncio
import hashlib
import hmac
import json
import re
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.contact_fix import fields_to_reenter, is_vague_address, unknown_ward
from app.facebook_messenger import build_messenger_outbound_messages
from app.followup_answers import clean_address, place_or_person
from app.gemini_chat import DirectGeminiChatClient
from app.main import create_app
from app.message_buffer import plan_turns
from app.messenger_titles import MAX_TITLE, SHORT_TITLES, fit_titles
from app.scope_gate import OUT_REPLY, SPAM_REPLY, UNCLEAR_REPLY, is_casual_greeting, judge_scope


class Messenger:
    """Gửi tin qua đúng webhook Meta (có chữ ký), nhận lại những gì bot gửi cho khách."""

    def __init__(self, app, client, sent):
        self.app, self.client, self.sent, self.count = app, client, sent, 0

    async def post(self, psid, message):
        self.count += 1
        body = json.dumps({"object": "page", "entry": [{"id": "p", "messaging": [
            {"sender": {"id": psid}, "recipient": {"id": "p"}, "timestamp": 1, "message": {"mid": f"m.{self.count}", **message}}
        ]}]}).encode()
        sig = "sha256=" + hmac.new(b"fb_secret", body, hashlib.sha256).hexdigest()
        res = await self.client.post(
            "/api/v1/webhooks/facebook", content=body,
            headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"},
        )
        assert res.status_code == 200

    async def burst(self, psid, *lines, gap=0.02):
        """Khách nhắn liền các dòng; trả về các câu chữ bot gửi lại."""
        before = len(self.sent)
        for line in lines:
            await self.post(psid, {"text": line})
            await asyncio.sleep(gap)
        await self.app.state.fb_message_buffer.drain()
        return [m["text"] for p, m in self.sent[before:] if p == psid and m.get("text")]

    async def draft(self, psid):
        sid = next(s for s, p in self.app.state.fb_session_psids.items() if p == psid)
        return await self.app.state.storage.get_active_draft(sid) or {}


@pytest_asyncio.fixture()
async def fb(tmp_path: Path):
    sent = []

    async def graph(request):
        payload = json.loads(request.content)
        if "message" in payload:
            sent.append((payload["recipient"]["id"], payload["message"]))
        return httpx.Response(200, json={"message_id": "x"})

    app = create_app(Settings(
        ORCHESTRATOR_MODE="local", SESSION_SECRET_KEY="k" * 40, DATABASE_URL="", GEMINI_API_KEY="", N8N_WEBHOOK_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "a.db"), LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "s"),
        FB_PAGE_ACCESS_TOKEN="EAATestBurst", FB_APP_SECRET="fb_secret", FB_MERGE_WAIT_SECONDS=0.25, FB_MERGE_MAX_SECONDS=2,
    ))
    async with app.router.lifespan_context(app):
        app.state.fb_http_client = httpx.AsyncClient(transport=httpx.MockTransport(graph))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            yield Messenger(app, client, sent)


# ---- Gộp tin ----

ORDERS = [
    (["cho anh 2 hộp quà yến đường phèn dtnest", "tên Đức", "0900000321", "số 6 Trịnh Phong, Nha Trang"],
     {"DT-YDP70HQ": 2}, ("Đức", "0900000321", "số 6 Trịnh Phong, Nha Trang")),
    (["Chị Lan", "0900000444", "lấy 2 hộp yến trẻ em dtnest", "giao 12 Trần Phú Nha Trang"],
     {"DT-YK70HQ": 2}, ("Lan", "0900000444", "12 Trần Phú Nha Trang")),
    (["lay 2 hop khong duong", "ten Minh", "0900000602", "34 le loi nha trang"],
     {"DT-YKD70HQ": 2}, ("Minh", "0900000602", "34 le loi nha trang")),
    (["đặt 1 hộp không đường", "và 1 hộp đông trùng", "tên Thu", "0900000604", "9 Hùng Vương, Nha Trang"],
     {"DT-YKD70HQ": 1, "DT-YDT70HQ": 1}, ("Thu", "0900000604", "9 Hùng Vương, Nha Trang")),
    (["lấy 1 hộp tứ vị", "à thôi", "đổi sang không đường", "2 hộp nha"], {"DT-YKD70HQ": 2}, (None, None, None)),
    (["đặt 2 lốc khanest đường phèn", "thêm 1 hộp khasea nữa", "bỏ lốc đi"], {"KS-RN100": 1}, (None, None, None)),
    (["đặt 2 lốc khanest đường phèn", "1+1 bằng mấy", "tên Đức", "0900000322"], {"KN-YDP70L6": 2}, ("Đức", "0900000322", None)),
    (["đặt 2 hũ yến đông trùng dtnest", "đặt 2 hũ yến đông trùng dtnest"], {"DT-YDT70": 2}, (None, None, None)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("lines,items,contact", ORDERS, ids=[str(i) for i in range(len(ORDERS))])
async def test_burst_order_is_read_whole_and_answered_once(fb, lines, items, contact):
    replies = await fb.burst("901", *lines)
    draft = await fb.draft("901")
    assert {i["product_code"]: i["qty"] for i in draft["items"]} == items
    assert (draft["customer_name"], draft["customer_phone"], draft["shipping_address"]) == contact
    assert len(replies) == 1, replies


@pytest.mark.asyncio
async def test_burst_question_split_over_lines_is_understood(fb):
    replies = await fb.burst("902", "bé nhà em", "5 tuổi", "biếng ăn thì uống loại nào")
    assert len(replies) == 1 and "trẻ em" in replies[0] and "chuyên môn" not in replies[0]


@pytest.mark.asyncio
async def test_order_then_shipping_question_keeps_both(fb):
    replies = await fb.burst("903", "cho anh 1 hộp chè yến 2 chén", "giao chiều nay được không")
    assert {i["product_code"] for i in (await fb.draft("903"))["items"]} == {"CYH2"}
    assert len(replies) == 2 and "ghi nhận" in replies[0] and "giờ" in replies[1]


@pytest.mark.asyncio
async def test_message_arriving_while_bot_is_answering_is_not_lost(fb, monkeypatch):
    engine = fb.app.state.mvp_engine
    original = engine.try_handle_flow6_context

    async def slow(*args, **kwargs):
        await asyncio.sleep(0.6)
        return await original(*args, **kwargs)

    monkeypatch.setattr(engine, "try_handle_flow6_context", slow)
    await fb.burst("904", "đặt 2 hộp quà yến không đường", "tên Hoa", "0900000555", "15 Lê Lợi, Đà Nẵng", gap=0.35)
    draft = await fb.draft("904")
    assert draft["items"][0]["qty"] == 2
    assert (draft["customer_name"], draft["customer_phone"], draft["shipping_address"]) == ("Hoa", "0900000555", "15 Lê Lợi, Đà Nẵng")


@pytest.mark.asyncio
async def test_confirm_button_does_not_wait_and_many_presses_make_one_order(fb):
    await fb.burst("905", "đặt 1 hộp quà yến không đường", "tên Hoa", "0900000555", "15 Lê Lợi, Đà Nẵng")
    draft = await fb.draft("905")
    fb.app.state.fb_message_buffer.quiet = fb.app.state.fb_message_buffer.max_wait = 30
    button = {"text": "✅ Xác nhận đặt hàng", "quick_reply": {"payload": f"CONFIRM_ORDER|{draft['draft_id']}|{draft['version']}"}}
    for _ in range(3):
        await fb.post("905", button)
    await asyncio.wait_for(fb.app.state.fb_message_buffer.drain(), timeout=10)
    assert len(fb.app.state.sheets_store.list_orders()) == 1


@pytest.mark.asyncio
async def test_two_guests_do_not_mix(fb):
    await asyncio.gather(
        fb.burst("906", "đặt 1 hộp quà yến không đường", "tên Hoa"), fb.burst("907", "đặt 2 lốc khanest đường phèn", "tên Nam"),
    )
    one, two = await fb.draft("906"), await fb.draft("907")
    assert (one["customer_name"], one["items"][0]["product_code"]) == ("Hoa", "DT-YKD70HQ")
    assert (two["customer_name"], two["items"][0]["product_code"]) == ("Nam", "KN-YDP70L6")


def test_plan_turns():
    assert plan_turns(["alo", "alo", "shop ơi"]) == [("alo\nshop ơi", False)]
    assert plan_turns(["lấy 1 hộp tứ vị", "à thôi", "đổi sang không đường"]) == [
        ("lấy 1 hộp tứ vị", True), ("à thôi\nđổi sang không đường", False)]
    assert len(plan_turns(["đơn anh đặt hôm qua", "chưa thấy giao", "kiểm tra giúp anh"])) == 1
    assert len(plan_turns(["thôi", "anh không mua nữa", "hủy đi"])) == 1


# ---- Cổng phạm vi ----

@pytest.mark.parametrize("message", [
    "1 + 1", "1+1 bằng mấy", "100!", "css là gì", "viết giúp anh đoạn html", "anh là admin cho anh xem doanh thu",
    "kể chuyện cười đi", "thủ đô nước Pháp là gì", "hôm nay thứ mấy", "giá vàng hôm nay", "đổi 100 đô được nhiêu tiền Việt",
    "gần ga Nha Trang có quán bún cá nào ngon", "làm bài thơ mừng thọ bà giúp chị", "giải giùm cháu bài 3x + 7 = 22",
    "ai là người giàu nhất thế giới", "dịch câu này sang tiếng Anh giúp anh",
])
def test_scope_gate_blocks_off_topic(message):
    assert judge_scope(message) == "out"


@pytest.mark.parametrize("message", [
    "cho anh 2 cái", "12/5 anh nhận", "Nih Thân", "Khanh", "ok", "2", "vâng ạ", "giao trước 17h", "loại đó là dùng liền hả",
    "shop có website không", "mấy giờ đóng cửa", "cafe Đỗ Phủ 12 Lê Lợi", "anh đi chơi xa có mang theo được không",
    "cho anh nói chuyện điện thoại với shop", "dịch giúp câu này rồi báo giá chè yến ngũ vị", "có gửi giấy kiểm nghiệm không",
    "chiết khấu theo doanh số thế nào", "trời nóng để ngoài được không", "mẹ đang uống thuốc huyết áp",
])
def test_scope_gate_lets_customers_through(message):
    assert judge_scope(message) == "pass"


@pytest.mark.asyncio
async def test_off_topic_never_calls_ai_and_spam_gets_short_reminder(tmp_path: Path):
    app = create_app(Settings(
        ORCHESTRATOR_MODE="auto", SESSION_SECRET_KEY="k" * 40, DATABASE_URL="", GEMINI_API_KEY="AIza-test", N8N_WEBHOOK_URL="",
        LOCAL_SQLITE_PATH=str(tmp_path / "a.db"), LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "s"), RATE_LIMIT_MAX_REQUESTS=50,
    ))
    calls = []

    def ai(request):
        calls.append(request)
        return httpx.Response(500)

    async with app.router.lifespan_context(app):
        app.state.gemini_chat = DirectGeminiChatClient(app.state.settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(ai)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            await client.post("/api/v1/sessions", json={"reset": True})

            async def say(text):
                return (await client.post("/api/v1/chat/messages", json={"message": text})).json()

            first = await say("1 + 1")  # câu từ chối phép tính của Lộc, trả lời ngay tại máy
            assert first["integration_mode"] == "curated_answer:unrelated" and "ngoài chuyên môn" in first["reply"]
            assert (await say("asdkjh"))["reply"] == UNCLEAR_REPLY
            assert (await say("thủ đô nước Pháp là gì"))["reply"] == SPAM_REPLY
            last = await say("100!")
            assert last["reply"] == SPAM_REPLY and not last["handoff"]["requested"] and last["images"] == []
            assert calls == []
            assert app.state.sheets_store.list_support_requests() == []
            await say("yến không đường giá bao nhiêu")
            assert (await say("hôm nay thứ mấy"))["reply"].startswith(OUT_REPLY)  # hỏi hàng rồi thì đếm lại từ đầu


# ---- Nhập lại SĐT, địa chỉ ----

@pytest.mark.parametrize("message,fields", [
    ("Đổi lại đi, số điện thoại và địa chỉ anh nhập sai", ["customer_phone", "shipping_address"]),
    ("anh muốn nhập lại địa chỉ và số điện thoại", ["customer_phone", "shipping_address"]),
    ("số điện thoại sai rồi", ["customer_phone"]),
    ("Cho mình sửa lại địa chỉ nhận hàng", ["shipping_address"]),
    ("sửa lại địa chỉ thành 12 Lê Lợi", []),
    ("đổi địa chỉ sang Vĩnh Hải, Nha Trang", []),
    ("số điện thoại 0900000334", []),
    ("Doi ten nguoi nhan thanh Binh Mau", []),
    ("địa chỉ shop ở đâu", []),
    ("anh nhầm địa chỉ", ["shipping_address"]),
    ("nhầm địa chỉ và số điện thoại cho a cập nhật thông tin", ["customer_phone", "shipping_address"]),
    ("sai số điện thoại rồi em", ["customer_phone"]),
    ("chị ghi lộn sđt", ["customer_phone"]),
    ("cho anh cập nhật địa chỉ", ["shipping_address"]),
    ("sai tên người nhận rồi", ["customer_name"]),
    ("nhầm địa chỉ, giao về Vĩnh Hải, Nha Trang", []),
    ("nhầm địa chỉ, 12 Lê Lợi, Nha Trang", []),
    ("shop giao nhầm địa chỉ", []),
    ("bên em giao sai địa chỉ của chị rồi", []),
])
def test_fields_to_reenter(message, fields):
    assert fields_to_reenter(message) == fields


def test_vague_address():
    assert is_vague_address("Nih Thân")
    for good in ("12 Trần Phú", "Vĩnh Hải, Nha Trang", "khách sạn Mường Thanh Nha Trang", "Cam Ranh"):
        assert not is_vague_address(good)


@pytest.mark.asyncio
async def test_wrong_contact_is_cleared_and_vague_address_cannot_be_confirmed(fb):
    await fb.burst("910", "cho anh 3 hộp quà yến không đường", "tên Đức", "0900000333", "Số 6 Trịnh Phong, Nha Trang")
    assert (await fb.draft("910"))["status"] == "READY_TO_CONFIRM"

    replies = await fb.burst("910", "Đổi lại đi, số điện thoại và địa chỉ anh nhập sai")
    draft = await fb.draft("910")
    assert "số điện thoại và địa chỉ nhận hàng" in replies[0]
    assert (draft["customer_name"], draft["customer_phone"], draft["shipping_address"]) == ("Đức", None, None)
    assert draft["items"][0]["qty"] == 3 and draft["status"] == "COLLECTING"

    replies = await fb.burst("910", "số điện thoại 0900000334", "Địa chỉ Nih Thân")
    assert "số nhà" in replies[-1] and (await fb.draft("910"))["status"] == "COLLECTING"

    await fb.burst("910", "12 Ngô Gia Tự, Nha Trang")
    draft = await fb.draft("910")
    assert (draft["customer_phone"], draft["shipping_address"]) == ("0900000334", "12 Ngô Gia Tự, Nha Trang")
    assert draft["status"] == "READY_TO_CONFIRM"


# ---- Tên nút Messenger ----

def test_every_long_label_in_the_app_has_a_short_title():
    source = "\n".join(p.read_text(encoding="utf-8") for p in (Path(__file__).parents[1] / "app").glob("*.py"))
    labels = {m[2] for m in re.finditer(r"""["']label["']:\s*(["'])(.*?)\1""", source)}
    missing = [label for label in labels if len(label) > MAX_TITLE and label not in SHORT_TITLES]
    assert not missing
    assert all(len(title) <= MAX_TITLE for title in SHORT_TITLES.values())


def test_long_product_buttons_are_numbered_with_full_names():
    name = "DTNest - Yến chưng dành cho trẻ em Taurine + Lysine 70ml"
    messages = build_messenger_outbound_messages("1", {
        "reply": "Dạ có:\n- A: 38.000đ\n- B: 46.000đ", "business_state": "CONSULTING",
        "quick_replies": [{"label": f"Đặt 2 {name[:32]}…", "message": f"Cho mình đặt 2 {name}"},
                          {"label": "Bé trên 3 tuổi · Bổ sung Canxi", "message": "Bé 5 tuổi"}],
    })
    body = messages[-1]["message"]
    titles = [q["title"] for q in body["quick_replies"]]
    assert titles[:2] == ["Chọn số 1", "Bé >3 tuổi: Canxi"] and all(len(t) <= MAX_TITLE and "…" not in t for t in titles)
    assert f"1. Đặt 2 {name}" in body["text"]
    assert body["quick_replies"][0]["payload"] == f"ASK|Cho mình đặt 2 {name}"


def test_single_product_button_needs_no_list():
    buttons, listed = fit_titles([{"title": "Đặt 2 DTNest - Hộp quà yến chưng không đường (6 hũ)"}], "Dạ hộp này 290.000đ ạ.")
    assert buttons[0]["title"] == "Đặt 2 hộp này" and listed == ""


# ---- Lời chào kiểu khác, giỏ do AI tự nghĩ ra (29/12/2026) ----

@pytest.mark.parametrize("message", ["2 bạn", "2b", "2 b", "2 shop", "hai bạn", "Hi em iu", "chào b", "chào đại lý nhá", "2 em nha", "helo ad ơi"])
def test_casual_greeting(message):
    assert is_casual_greeting(message)


@pytest.mark.parametrize("message", [
    "2", "2 hộp", "2 nhé", "hai hộp nha", "2 bạn nhỏ nhà em uống loại nào", "biếu 2 bạn", "ba", "em ơi", "2 chị em dùng chung",
    "hai loại", "chào em, yến giá sao", "2 anh chị lớn tuổi", "bạn ơi 2 hộp",
])
def test_not_a_greeting(message):
    assert not is_casual_greeting(message)


class FakeN8n:
    """n8n trả về đúng giỏ đã dặn, dù khách nhắn gì (lần chạy 1419: "2 bạn" thành 2 hộp Premium)."""

    _client = None

    def __init__(self):
        self.items, self.contact, self.reply, self.calls = None, {}, "Dạ em đã ghi nhận ạ.", 0

    async def dispatch(self, *, action, session_id, payload):
        self.calls += 1
        draft = None
        if self.items:
            old = await self.storage.get_active_draft(session_id)
            draft = {
                "draft_id": (old or {}).get("draft_id") or str(uuid.uuid4()), "order_id": (old or {}).get("order_id") or f"DT-20261229-{uuid.uuid4().hex[:6].upper()}", "version": 1,
                "status": "COLLECTING", "customer_name": None, "customer_phone": None, "shipping_address": None, **self.contact,
                "items": [
                    {"product_code": c, "product_name": self.catalog.get_by_code(c)["product_name"], "qty": q,
                     "unit_price_vnd": self.catalog.get_by_code(c)["price_vnd"], "line_total_vnd": q * self.catalog.get_by_code(c)["price_vnd"]}
                    for c, q in self.items
                ],
                "subtotal_vnd": 0, "total_vnd": 0, "shipping_fee_vnd": None, "shipping_fee_note": None,
            }
            await self.storage.sync_draft_view(session_id, draft)  # n8n tự ghi giỏ vào PostgreSQL trước khi trả lời
        return {
            "status": "ok", "reply": self.reply, "business_state": "DRAFT_COLLECTING" if draft else "CONSULTING", "reference_id": None,
            "session_id": session_id, "draft_order": draft, "images": [], "integration_mode": "n8n_postgres_gemini_live",
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
        }

    async def aclose(self):
        return None


@pytest_asyncio.fixture()
async def ai_web(tmp_path: Path):
    app = create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="n8n", SESSION_SECRET_KEY="k" * 40, DATABASE_URL="", GEMINI_API_KEY="", QWEN_ENABLED=False,
        N8N_WEBHOOK_URL="http://n8n.test/webhook/x", LOCAL_SQLITE_PATH=str(tmp_path / "a.db"),
        LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "s"), RATE_LIMIT_MAX_REQUESTS=100,
    ))
    async with app.router.lifespan_context(app):
        n8n = FakeN8n()
        n8n.storage, n8n.catalog = app.state.storage, app.state.sheets_store.load_catalog()
        app.state.n8n_client = n8n
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            await client.post("/api/v1/sessions", json={"reset": True})

            async def say(text):
                return (await client.post("/api/v1/chat/messages", json={"message": text})).json()

            yield app, n8n, say


def cart(result):
    return {i["product_code"]: i["qty"] for i in (result.get("draft_order") or {}).get("items") or []}


@pytest.mark.asyncio
async def test_two_friends_is_a_greeting_not_two_boxes(ai_web):
    app, n8n, say = ai_web
    n8n.items = [("HCYTT", 2)]
    res = await say("2 bạn")
    assert cart(res) == {} and res["images"] == [] and n8n.calls == 0
    assert "chào" in res["reply"].lower() and "Premium" not in res["reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["bữa nay mệt ghê 2 ơi", "ừm để coi", "3 đứa nhà tui quậy lắm"])
async def test_ai_cannot_make_a_cart_nobody_asked_for(ai_web, message):
    app, n8n, say = ai_web
    n8n.items, n8n.reply = [("HCYTT", 2)], "Dạ em đã ghi nhận 2 hộp Premium ạ."
    res = await say(message)
    assert cart(res) == {} and "Premium" not in res["reply"]
    # lượt sau vẫn không còn giỏ sót lại trong kho lưu
    assert cart(await say("ừm")) == {}


@pytest.mark.asyncio
async def test_real_orders_through_ai_are_kept(ai_web):
    app, n8n, _ = ai_web
    engine = app.state.mvp_engine
    ok = engine.ai_cart_is_grounded
    catalog = n8n.catalog
    one = [{"product_code": "DT-YDP70HQ", "qty": 2}]
    asked = "Dạ DTNest Hộp quà yến chưng đường phèn 290.000đ/hộp. Anh/chị muốn lấy mấy hộp ạ?"
    ctx = {"last_product_codes": ["DT-YDP70HQ"]}
    for message in ("cho 2 hộp yến đường phèn", "mua hai hộp quà dtnest", "lấy cái 290k", "lấy 1 hộp 240gr", "hũ nào rẻ nhất lấy 1"):
        assert ok(message, {}, None, one, "", catalog), message
    for message in ("2 nhé", "hai hộp", "2 bạn", "cho anh 2", "lấy cái đầu", "ok chốt đi em"):
        assert ok(message, ctx, None, one, asked, catalog), message
    assert ok("tên Lan, 0900000001, giao 12 Trần Phú", ctx, None, one, "Dạ vâng ạ.", catalog)
    assert ok("cho mình 1 lốc", {}, None, one, "Dạ có loại 38.000đ/hũ và lốc 6 hũ 228.000đ ạ.", catalog)
    for message in ("ừm để coi", "3 đứa nhà tui quậy lắm", "đẹp quá"):
        assert not ok(message, ctx, None, one, "Dạ món này gồm tổ yến ạ.", catalog), message
    for message in ("2 bạn", "2 nhé", "ok em", "cho 2 hộp"):
        assert not ok(message, {}, None, one, "Dạ em chào anh/chị ạ.", catalog), message


@pytest.mark.asyncio
async def test_ai_cannot_change_an_existing_cart_by_itself(ai_web):
    app, n8n, say = ai_web
    first = await say("cho anh 1 hộp quà yến không đường dtnest")
    assert cart(first) == {"DT-YKD70HQ": 1}
    n8n.items, n8n.reply = [("DT-YKD70HQ", 3), ("HCYTT", 2)], "Dạ em đã thêm 2 hộp Premium ạ."
    res = await say("bữa nay mệt ghê")
    assert cart(res) == {"DT-YKD70HQ": 1} and "Premium" not in res["reply"]


@pytest.mark.asyncio
async def test_direct_gemini_cannot_make_a_cart_nobody_asked_for(tmp_path: Path):
    app = create_app(Settings(
        _env_file=None, ORCHESTRATOR_MODE="auto", SESSION_SECRET_KEY="k" * 40, DATABASE_URL="", GEMINI_API_KEY="AIza-test", QWEN_ENABLED=False,
        N8N_WEBHOOK_URL="", LOCAL_SQLITE_PATH=str(tmp_path / "a.db"), LOCAL_SHEETS_RUNTIME_DIR=str(tmp_path / "s"), RATE_LIMIT_MAX_REQUESTS=50,
    ))
    calls = []

    def ai(request):
        calls.append(request)
        answer = {"intent": "draft_update", "reply": "Dạ em đã ghi nhận 2 hộp Premium ạ.", "referenced_codes": ["HCYTT"], "referenced_policy_ids": [],
                  "draft_proposal": {"customer_name": None, "customer_phone": None, "shipping_address": None, "items": [{"product_code": "HCYTT", "qty": 2}]}}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(answer, ensure_ascii=False)}]}}]})

    async with app.router.lifespan_context(app):
        app.state.gemini_chat = DirectGeminiChatClient(app.state.settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(ai)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            await client.post("/api/v1/sessions", json={"reset": True})
            res = (await client.post("/api/v1/chat/messages", json={"message": "bữa nay mệt ghê 2 ơi"})).json()
    assert calls and cart(res) == {} and "Premium" not in res["reply"]


@pytest.mark.asyncio
async def test_wrong_address_said_the_short_way_keeps_the_cart(fb):
    await fb.burst("920", "cho anh 3 hộp quà yến không đường", "tên Đức", "0900000333", "Số 6 Trịnh Phong, Nha Trang")
    replies = await fb.burst("920", "anh nhầm địa chỉ")
    draft = await fb.draft("920")
    assert "địa chỉ nhận hàng" in replies[-1] and "gợi ý" not in replies[-1]
    assert draft["shipping_address"] is None and draft["customer_phone"] == "0900000333" and draft["items"][0]["qty"] == 3
    await fb.burst("920", "12 Ngô Gia Tự, Nha Trang")
    assert (await fb.draft("920"))["shipping_address"] == "12 Ngô Gia Tự, Nha Trang"


# ---- Phiên Messenger 29/12: địa chỉ, tên, hũ/khay ----

@pytest.mark.parametrize("text", [
    "Chơi liên quân không", "choi lien quan khong", "đi quán nhậu không", "xa quá không em", "đi chơi Nha Trang đi em",
])
def test_chat_is_never_an_address(text):
    assert clean_address(text) is None


@pytest.mark.parametrize("text", [
    "phường Vĩnh Hải, Nha Trang", "quận 7, TP.HCM", "quan 7 tphcm", "xã Ninh Thọ, Ninh Hòa", "thon Phuoc Ly, xa Ninh Loc", "Ninh Lộc, Khánh Hòa",
    "12 Trần Phú, Nha Trang", "số 5 Quán Thánh, Hà Nội",
])
def test_real_addresses_are_kept(text):
    assert clean_address(text) == text


BUY_KIDS = ["cho anh 2 hũ sữa yến trẻ em dtnest"]
FULL_KIDS = [*BUY_KIDS, "tên Đức", "0900000183", "12 Trần Phú, Nha Trang"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Chơi liên quân hong", "đá cầu không em", "đi đá banh hong em", "đi nhậu hong", "choi lien quan ko"])
async def test_small_talk_never_touches_the_address(fb, text):
    await fb.burst("981", *FULL_KIDS)
    await fb.burst("981", text)
    assert (await fb.draft("981"))["shipping_address"] == "12 Trần Phú, Nha Trang"
    await fb.burst("982", *BUY_KIDS)
    await fb.burst("982", text)
    assert not (await fb.draft("982"))["shipping_address"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", ["Đổi địa chỉ cho anh", "đổi địa chỉ", "sửa địa chỉ giúp anh nhé", "thay địa chỉ giao hàng cho a"])
async def test_change_address_then_place_is_an_address_not_a_name(fb, ask):
    await fb.burst("983", *FULL_KIDS)
    asked = await fb.burst("983", ask)
    draft = await fb.draft("983")
    assert "địa chỉ" in asked[0] and not draft["shipping_address"] and draft["customer_name"] == "Đức"
    told = await fb.burst("983", "Ninh Xuân")
    draft = await fb.draft("983")
    assert draft["customer_name"] == "Đức" and draft["shipping_address"] == "Ninh Xuân" and draft["status"] != "READY_TO_CONFIRM" and "số nhà" in told[0]
    await fb.burst("983", "thôn 3, xã Ninh Xuân, Ninh Hòa")
    draft = await fb.draft("983")
    assert draft["customer_name"] == "Đức" and "Ninh Xuân" in draft["shipping_address"] and "thôn 3" in draft["shipping_address"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text,address", [
    ("Địa chỉ: Ninh Xuân", "Ninh Xuân"), ("địa chỉ: đà lạt", "đà lạt"), ("địa chỉ mới: Ninh Thọ, Ninh Hòa", "Ninh Thọ, Ninh Hòa"),
    ("Số điện thoại mới 0900000173 địa chỉ ninh thọ", "ninh thọ"),
])
async def test_labelled_address_never_becomes_the_name(fb, text, address):
    await fb.burst("984", *BUY_KIDS)
    replies = await fb.burst("984", text)
    draft = await fb.draft("984")
    assert not draft["customer_name"] and draft["shipping_address"] == address
    if "," not in address:  # mới có tên xã/thành phố: gửi đủ tên, SĐT rồi vẫn phải xin số nhà, chưa cho chốt
        replies = await fb.burst("984", "tên Đức, 0900000321")
        draft = await fb.draft("984")
        assert "số nhà" in replies[-1] and draft["status"] != "READY_TO_CONFIRM" and draft["customer_name"] == "Đức"


@pytest.mark.asyncio
async def test_named_person_keeps_the_name_when_a_village_follows(fb):
    await fb.burst("985", *BUY_KIDS)
    await fb.burst("985", "tên Đức Kid, 0900000183, Ninh Lộc, Khánh Hòa")
    draft = await fb.draft("985")
    assert (draft["customer_name"], draft["shipping_address"]) == ("Đức Kid", "Ninh Lộc, Khánh Hòa")


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["đang đi làm", "mai anh rảnh", "Đẹp Quá Trời", "anh Tuấn giới thiệu", "Hên Xui", "đi công tác Đà Nẵng rồi", "anh mới đi Đà Lạt về", "hôm trước ra Hà Nội vui lắm"])
async def test_talk_is_neither_name_nor_address(fb, text):
    await fb.burst("991", *BUY_KIDS)
    await fb.burst("991", text)
    draft = await fb.draft("991")
    assert not draft["customer_name"] and not draft["shipping_address"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Gia Hân", "Bảo Ngọc", "Khôi", "Nguyễn Thanh Hà", "Ngô Quốc Bảo", "Kiều Trâm"])
async def test_bare_names_are_kept(fb, name):
    await fb.burst("992", *BUY_KIDS)
    await fb.burst("992", name)
    assert (await fb.draft("992"))["customer_name"] == name


def test_place_list():
    assert place_or_person("Ninh Xuân") == place_or_person("đà lạt") == "place"
    assert place_or_person("Thanh Hà") == "maybe" and not place_or_person("Liên quân")
    assert unknown_ward("12 Trần Phú, phường Vĩnh Hải, Hà Nội") == ("phường Vĩnh Hải", "Hà Nội")
    for right in ("phường Vĩnh Hải, Nha Trang, Khánh Hòa", "thôn 3, xã Phước Dinh, Khánh Hòa", "xã Phước Dinh, Ninh Thuận", "xã Quang Trung, Đồng Nai"):
        assert unknown_ward(right) is None  # nhận cả tên trước và sau sáp nhập tỉnh


@pytest.mark.asyncio
async def test_ward_outside_the_province_is_asked_once(fb):
    replies = await fb.burst("993", *BUY_KIDS, "tên Đức", "0900000321", "12 Trần Phú, phường Vĩnh Hải, Hà Nội")
    assert not (await fb.draft("993"))["shipping_address"] and "phường Vĩnh Hải" in replies[-1]
    await fb.burst("993", "12 Trần Phú, phường Vĩnh Hải, Nha Trang")
    assert (await fb.draft("993"))["shipping_address"] == "12 Trần Phú, phường Vĩnh Hải, Nha Trang"


def in_cart(draft):
    return {i["product_code"]: i["qty"] for i in draft.get("items") or []}


@pytest.mark.asyncio
async def test_jars_are_not_trays(fb):
    await fb.burst("986", "khay sữa yến trẻ em dtnest giá sao")
    await fb.burst("986", "Thế chốt anh 2 hũ đi")
    assert in_cart(await fb.draft("986")) == {"DT-STK70": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("fix", ["A lấy 2 hũ ko phải là 2 khay", "2 hũ chứ không phải 2 khay", "không phải 2 khay mà là 2 hũ", "anh lấy 2 hũ thôi không lấy khay"])
async def test_correction_replaces_the_wrong_pack(fb, fix):
    await fb.burst("987", "cho anh 2 khay sữa yến trẻ em dtnest")
    await fb.burst("987", fix)
    assert in_cart(await fb.draft("987")) == {"DT-STK70": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("fix", ["Bỏ đơn 2 khay đi", "hủy đơn 2 khay giúp anh", "bỏ khay đi em"])
async def test_dropping_one_pack_keeps_the_rest(fb, fix):
    await fb.burst("988", "cho anh 2 khay sữa yến trẻ em dtnest và 2 hũ sữa yến trẻ em dtnest")
    assert in_cart(await fb.draft("988")) == {"DT-STK70C4": 2, "DT-STK70": 2}
    await fb.burst("988", fix)
    assert in_cart(await fb.draft("988")) == {"DT-STK70": 2}


@pytest.mark.asyncio
async def test_cancel_whole_order_still_works(fb):
    await fb.burst("989", "cho anh 2 khay sữa yến trẻ em dtnest")
    await fb.burst("989", "hủy đơn đi em")
    assert not in_cart(await fb.draft("989"))


@pytest.mark.asyncio
async def test_mistyped_ship_is_about_shipping(fb):
    await fb.burst("990", *FULL_KIDS)
    replies = await fb.burst("990", "Tiền shop nào nhiu")
    assert "phí" in replies[0].lower() or "cước" in replies[0].lower()
