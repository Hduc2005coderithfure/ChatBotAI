"""
Cổng tích hợp Fanpage Facebook Messenger (Meta Graph API) cho Siêu thị DT (D&T Group):
- Xác minh Webhook Meta (GET hub.mode=subscribe & hub.verify_token).
- Kiểm tra chữ ký bảo mật X-Hub-Signature-256 (khi cấu hình FB_APP_SECRET).
- Chống lặp vô hạn (bỏ qua message.is_echo, delivery, read).
- Ánh xạ cố định mỗi khách hàng Facebook (PSID) sang một session_id (UUID) riêng biệt để nhớ lịch sử chat & đơn nháp.
- Định dạng phản hồi tối ưu cho màn hình điện thoại Messenger: hiển thị tóm tắt đơn nháp trực tiếp trong tin nhắn,
  gắn nút bấm nhanh Quick Replies (Xác nhận đặt hàng, Gặp nhân viên, Gợi ý sản phẩm) và gửi ảnh sản phẩm qua HTTPS.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.messenger_titles import fit_titles
from app.config import Settings
from app.catalog_lookup import normalize_vn
from app.mvp_engine import format_vnd
from app.sanitizer import hash_session_token, short_session_id

logger = logging.getLogger("chatbot_dt.facebook")

FB_MAX_TEXT_LEN = 1900
# Gắn vào mọi tin bot gửi; Meta trả lại trong message_echoes để phân biệt tin của bot với tin nhân viên gõ.
FB_BOT_ECHO_METADATA = "dt_bot"
# Tin nhân viên gõ trong Hộp thư Page / Meta Business Suite có app_id này hoặc không có app_id.
FB_PAGE_INBOX_APP_IDS = {"", "263902037430900"}
FB_ATTACHMENT_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "fb_attachment_cache.json"
_ATT_CACHE_LOCK = threading.Lock()
_ATT_MEM_CACHE: dict[str, str] | None = None


def _normalize_image_cache_key(token: str, image_url: str) -> str:
    """Tạo khóa cache bền vững theo (Fanpage Token, Đường dẫn ảnh tĩnh) bất chấp tên miền tunnel đổi mới."""
    tok_fp = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()[:12]
    raw = (image_url or "").strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        path_part = parsed.path or raw
    else:
        path_part = raw
    return f"{tok_fp}:{path_part}"


def _load_attachment_cache() -> dict[str, str]:
    global _ATT_MEM_CACHE
    with _ATT_CACHE_LOCK:
        if _ATT_MEM_CACHE is not None:
            return dict(_ATT_MEM_CACHE)
        if FB_ATTACHMENT_CACHE_PATH.exists():
            try:
                data = json.loads(FB_ATTACHMENT_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    _ATT_MEM_CACHE = {str(k): str(v) for k, v in data.items() if k and v}
                    return dict(_ATT_MEM_CACHE)
            except Exception:
                pass
        _ATT_MEM_CACHE = {}
        return {}


def get_cached_fb_attachment_id(token: str, image_url: str) -> str | None:
    if not token or not image_url:
        return None
    cache = _load_attachment_cache()
    return cache.get(_normalize_image_cache_key(token, image_url))


def save_cached_fb_attachment_id(token: str, image_url: str, attachment_id: str | None) -> None:
    global _ATT_MEM_CACHE
    att_id = (attachment_id or "").strip()
    if not token or not image_url or not att_id:
        return
    key = _normalize_image_cache_key(token, image_url)
    with _ATT_CACHE_LOCK:
        if _ATT_MEM_CACHE is None:
            _ATT_MEM_CACHE = {}
            if FB_ATTACHMENT_CACHE_PATH.exists():
                try:
                    raw = json.loads(FB_ATTACHMENT_CACHE_PATH.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        _ATT_MEM_CACHE = {str(k): str(v) for k, v in raw.items() if k and v}
                except Exception:
                    _ATT_MEM_CACHE = {}
        if _ATT_MEM_CACHE.get(key) == att_id:
            return
        _ATT_MEM_CACHE[key] = att_id
        try:
            FB_ATTACHMENT_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            FB_ATTACHMENT_CACHE_PATH.write_text(
                json.dumps(_ATT_MEM_CACHE, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


def drop_cached_fb_attachment_id(token: str, image_url: str) -> None:
    global _ATT_MEM_CACHE
    if not token or not image_url:
        return
    key = _normalize_image_cache_key(token, image_url)
    with _ATT_CACHE_LOCK:
        if _ATT_MEM_CACHE and key in _ATT_MEM_CACHE:
            _ATT_MEM_CACHE.pop(key, None)
            try:
                FB_ATTACHMENT_CACHE_PATH.write_text(
                    json.dumps(_ATT_MEM_CACHE, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass


# Hiện trên màn hình chờ khi khách mới mở khung chat (Facebook giới hạn 160 ký tự)
FB_WELCOME_TEXT = "Siêu thị DT chào anh/chị ạ. Bên em có yến chưng sẵn, hộp quà yến và rong nho Khánh Hòa. Anh/chị cần tìm món nào ạ?"
# Câu khách định hỏi, hiện sẵn để khách chạm là gửi (Facebook cho tối đa 4 câu, mỗi câu 80 ký tự)
FB_ICE_BREAKERS = ("Shop có những loại yến nào?", "Tư vấn giúp mình hộp quà biếu", "Phí giao hàng thế nào?")


def verify_fb_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
    *,
    require_secret: bool = False,
) -> bool:
    """Xác thực chữ ký HMAC-SHA256 từ Meta (X-Hub-Signature-256: sha256=...)."""
    secret = (app_secret or "").strip()
    if not secret:
        return not require_secret
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.split("=", 1)[1].strip()
    return hmac.compare_digest(expected, provided)


def parse_facebook_webhook_events(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Trích xuất danh sách sự kiện tương tác thực của khách hàng từ payload Meta Messenger.
    Bỏ qua tin nhắn echo của chính Fanpage, sự kiện đã xem (read) và đã nhận (delivery).
    """
    if payload.get("object") != "page":
        return []

    events: list[dict[str, Any]] = []
    for entry in payload.get("entry") or []:
        page_id = str(entry.get("id") or "")
        for messaging in entry.get("messaging") or []:
            sender_id = str((messaging.get("sender") or {}).get("id") or "").strip()
            if not sender_id:
                continue

            msg = messaging.get("message")
            postback = messaging.get("postback")

            # 1. Bỏ qua tin nhắn do chính Fanpage gửi đi (chống vòng lặp vô tận)
            if isinstance(msg, dict):
                if msg.get("is_echo"):
                    # Nhân viên tự trả lời khách trong Hộp thư Page -> báo để bot tạm dừng (tiếp quản);
                    # tin do bot (có metadata) hoặc công cụ khác (app_id riêng) gửi thì bỏ qua.
                    customer_id = str((messaging.get("recipient") or {}).get("id") or "").strip()
                    if (
                        customer_id
                        and customer_id != page_id
                        and str(msg.get("metadata") or "") != FB_BOT_ECHO_METADATA
                        and str(msg.get("app_id") or "") in FB_PAGE_INBOX_APP_IDS
                    ):
                        events.append(
                            {
                                "psid": customer_id,
                                "page_id": page_id,
                                "mid": str(msg.get("mid") or "").strip() or None,
                                "kind": "staff_echo",
                                "text": str(msg.get("text") or "").strip(),
                                "payload": None,
                                "image_urls": [],
                            }
                        )
                    continue
                mid = str(msg.get("mid") or "").strip() or None
                qr = msg.get("quick_reply")
                if isinstance(qr, dict) and qr.get("payload"):
                    events.append(
                        {
                            "psid": sender_id,
                            "page_id": page_id,
                            "mid": mid,
                            "kind": "payload",
                            "payload": str(qr["payload"]).strip(),
                            "text": str(msg.get("text") or "").strip(),
                        }
                    )
                    continue

                raw_atts = msg.get("attachments") if isinstance(msg.get("attachments"), list) else []
                image_urls = [
                    str((att.get("payload") or {}).get("url") or "").strip()
                    for att in raw_atts
                    if isinstance(att, dict)
                    and att.get("type") == "image"
                    and str((att.get("payload") or {}).get("url") or "").strip()
                ]

                text = str(msg.get("text") or "").strip()
                if text:
                    events.append(
                        {
                            "psid": sender_id,
                            "page_id": page_id,
                            "mid": mid,
                            "kind": "text",
                            "text": text,
                            "payload": None,
                            "image_urls": image_urls,
                        }
                    )
                elif any(str((att.get("payload") or {}).get("sticker_id") or "") in FB_LIKE_STICKERS for att in raw_atts if isinstance(att, dict)):
                    # Nút like của Messenger đến dưới dạng ảnh nhãn dán: coi như khách nhắn "👍"
                    events.append({"psid": sender_id, "page_id": page_id, "mid": mid, "kind": "text", "text": "👍", "payload": None, "image_urls": []})
                elif raw_atts:
                    events.append(
                        {
                            "psid": sender_id,
                            "page_id": page_id,
                            "mid": mid,
                            "kind": "image_attachment" if image_urls else "attachment_only",
                            "text": "",
                            "payload": None,
                            "image_urls": image_urls,
                        }
                    )

            # 2. Sự kiện khách bấm nút Postback (Get Started / Persistent Menu / Button Template)
            elif isinstance(postback, dict) and postback.get("payload"):
                events.append(
                    {
                        "psid": sender_id,
                        "page_id": page_id,
                        "mid": None,
                        "kind": "payload",
                        "payload": str(postback["payload"]).strip(),
                        "text": str(postback.get("title") or "").strip(),
                    }
                )

    return events


_PSID_SESSION_LOCKS: dict[str, asyncio.Lock] = {}


def _get_psid_lock(psid: str) -> asyncio.Lock:
    lock = _PSID_SESSION_LOCKS.get(psid)
    if lock is None:
        lock = asyncio.Lock()
        if len(_PSID_SESSION_LOCKS) > 2048:
            _PSID_SESSION_LOCKS.clear()
        _PSID_SESSION_LOCKS[psid] = lock
    return lock


async def _bind_psid_to_session_context(storage: Any, session_id: str, psid: str) -> None:
    if not psid or not hasattr(storage, "load_session_context") or not hasattr(storage, "save_session_context"):
        return
    try:
        cur_sctx = await storage.load_session_context(session_id)
        if isinstance(cur_sctx, dict) and cur_sctx.get("fb_psid") != psid:
            cur_sctx["fb_psid"] = psid
            await storage.save_session_context(session_id, cur_sctx)
    except Exception:
        pass


async def ensure_facebook_session(
    storage: Any,
    psid: str,
    secret_key: str,
    *,
    reset: bool = False,
) -> str:
    """Ánh xạ ổn định 1 khách hàng Facebook (PSID) sang 1 session_id UUID trong kho lưu trữ."""
    token_hash = hash_session_token(f"fb_psid:{psid}", secret_key)
    async with _get_psid_lock(psid):
        if reset:
            await storage.end_session_by_token_hash(token_hash)
        else:
            existing = await storage.get_session_by_token_hash(token_hash)
            if existing:
                sid_existing = str(existing["session_id"])
                await _bind_psid_to_session_context(storage, sid_existing, psid)
                return sid_existing
            # Dọn/lưu trữ phiên ENDED còn tồn đọng cùng token_hash để tránh trùng UNIQUE constraint
            await storage.end_session_by_token_hash(token_hash)
        session_id = await storage.create_session(token_hash)
        await _bind_psid_to_session_context(storage, session_id, psid)
    logger.info("Khởi tạo phiên Facebook Messenger | psid=%s sess=%s", psid[:8], short_session_id(session_id))
    return session_id


FB_LIKE_STICKERS = {"369239263222822", "369239343222814", "369239383222810"}
_CONFIRM_ASK = "Nhắn 'ok' hoặc bấm like là em chốt đơn"
_AGREE_RE = re.compile(
    r"(?:(?:da|vang|uh|u|um|ok|oke|okie|okela|dong y|duoc|dung roi|dung|chuan|chuan roi|nhat tri|chot|chot don|chot luon|dat luon|xac nhan|len don|like)\b ?)+"
    r"(?:(?:di|nha|nhe|a|em|e|shop|luon|roi|ban|minh|giup|gium) ?)*"
)


def is_messenger_agree(text: str) -> bool:
    """Khách đồng ý chốt: bấm like, "ok", "đồng ý", "đúng rồi"... Có thêm nội dung khác thì không tính."""
    raw = str(text or "").strip()
    if raw and not re.sub(r"[\s👍👌\U0001F3FB-\U0001F3FF\uFE0F]", "", raw):
        return True
    n = re.sub(r"[^a-z0-9 ]+", " ", normalize_vn(raw))
    return "?" not in raw and bool(_AGREE_RE.fullmatch(re.sub(r"\s+", " ", n).strip()))


def last_reply_asked_confirm(history: list[dict[str, Any]]) -> bool:
    """Chỉ chốt khi câu bot ngay trước là câu đưa đơn đủ thông tin và hỏi chốt."""
    last = next((t for t in reversed(history or []) if t.get("role") == "assistant"), None)
    return bool(last) and (str(last.get("business_state") or "") in ("DRAFT_READY", "READY_TO_CONFIRM", "PRICE_CHANGED") or "Xác nhận đặt hàng" in str(last.get("content") or ""))


def _format_draft_summary_for_messenger(draft: dict[str, Any]) -> str:
    """Hiển thị thẻ tóm tắt đơn nháp trực tiếp bằng văn bản rõ ràng trên Messenger."""
    lines = [f"📋 TÓM TẮT ĐƠN NHÁP (v{draft.get('version', 1)}):"]
    items = draft.get("items") or []
    if items:
        for it in items:
            lines.append(
                f"• {it['product_name']}: "
                f"{it['qty']} x {format_vnd(int(it['unit_price_vnd']))} = {format_vnd(int(it['line_total_vnd']))}"
            )
    else:
        lines.append("• Sản phẩm: (Chưa chọn)")

    lines.append(f"• Người nhận: {draft.get('customer_name') or '(Chưa có)'}")
    lines.append(f"• SĐT: {draft.get('customer_phone') or '(Chưa có)'}")
    lines.append(f"• Địa chỉ: {draft.get('shipping_address') or '(Chưa có)'}")
    free_gifts = draft.get("free_gifts") or []
    for fg in free_gifts:
        lines.append(f"• Quà tặng kèm: {fg.get('product_name')} x {fg.get('qty', 1)} (0đ)")
    subtotal_val = int(draft.get("subtotal_vnd") or 0)
    discount_val = int(draft.get("discount_vnd") or 0)
    total_val = int(draft.get("total_vnd") if draft.get("total_vnd") is not None else max(0, subtotal_val - discount_val))
    if discount_val > 0:
        v_tag = f" [Mã {draft['voucher_code']}]" if draft.get("voucher_code") else ""
        lines.append(f"• Tạm tính gốc: {format_vnd(subtotal_val)}")
        lines.append(f"• Ưu đãi giảm{v_tag}: -{format_vnd(discount_val)}")
        lines.append(f"• Thành tiền tạm tính: {format_vnd(total_val)}")
    else:
        lines.append(f"• Tạm tính: {format_vnd(subtotal_val)}")
    if draft.get("status") == "READY_TO_CONFIRM":
        lines.append(f"👉 {_CONFIRM_ASK} cho anh/chị nhé.")
    return "\n".join(lines)


def _split_messenger_text(text: str, max_len: int = FB_MAX_TEXT_LEN) -> list[str]:
    cleaned = text.strip()
    if len(cleaned) <= max_len:
        return [cleaned] if cleaned else [""]

    chunks: list[str] = []
    current: list[str] = []
    curr_len = 0
    for line in cleaned.splitlines():
        if len(line) > max_len:
            if current:
                chunks.append("\n".join(current))
                current, curr_len = [], 0
            for i in range(0, len(line), max_len):
                chunks.append(line[i : i + max_len])
            continue
        add_len = len(line) + (1 if current else 0)
        if curr_len + add_len > max_len and current:
            chunks.append("\n".join(current))
            current = [line]
            curr_len = len(line)
        else:
            current.append(line)
            curr_len += add_len
    if current:
        chunks.append("\n".join(current))
    return chunks


def _build_quick_replies(result: dict[str, Any]) -> list[dict[str, str]]:
    state = str(result.get("business_state") or "")
    draft = result.get("draft_order")

    if state in ("DRAFT_READY", "PRICE_CHANGED") and isinstance(draft, dict) and draft.get("draft_id"):
        return [
            {
                "content_type": "text",
                "title": "✅ Xác nhận đặt hàng",
                "payload": f"CONFIRM_ORDER|{draft['draft_id']}|{draft.get('version', 1)}",
            },
            {
                "content_type": "text",
                "title": "✏️ Đổi địa chỉ/SĐT",
                "payload": "ASK|Cho mình sửa lại địa chỉ nhận hàng",
            },
            {
                "content_type": "text",
                "title": "❌ Hủy đơn nháp",
                "payload": "ASK|Hủy đơn nháp giúp mình",
            },
            {
                "content_type": "text",
                "title": "👩‍💼 Gặp nhân viên",
                "payload": "HANDOFF_STAFF|Cần hỗ trợ kiểm tra đơn hàng nháp trên Facebook",
            },
        ]

    if state == "ORDER_CONFIRMED":
        return [
            {
                "content_type": "text",
                "title": "📝 Ghi chú giờ giao",
                "payload": "ASK|Ghi chú giao giờ hành chính, gọi trước khi giao giúp mình nhé",
            },
            {
                "content_type": "text",
                "title": "💳 Đổi chuyển khoản",
                "payload": "ASK|Cho mình đổi đơn vừa đặt sang chuyển khoản ngân hàng nhé",
            },
            {
                "content_type": "text",
                "title": "🛍️ Đặt thêm món",
                "payload": "ASK|Mình muốn xem và đặt thêm sản phẩm khác",
            },
            {
                "content_type": "text",
                "title": "👩‍💼 Gặp nhân viên",
                "payload": "HANDOFF_STAFF|Khách vừa đặt đơn trên Fanpage cần hỗ trợ thêm",
            },
        ]

    if state == "ORDER_PENDING_VERIFY" and isinstance(draft, dict) and draft.get("draft_id"):
        return [
            {
                "content_type": "text",
                "title": "🔍 Kiểm tra lại đơn",
                "payload": f"CONFIRM_ORDER|{draft['draft_id']}|{draft.get('version', 1)}",
            },
            {
                "content_type": "text",
                "title": "👩‍💼 Gặp nhân viên",
                "payload": "HANDOFF_STAFF|Kiểm tra trạng thái đơn hàng chờ xác minh",
            },
        ]

    if state == "AWAITING_EXPIRY_PHOTO":
        return [
            {
                "content_type": "text",
                "title": "👩‍💼 Gặp nhân viên ngay",
                "payload": "HANDOFF_STAFF|Khách trên Fanpage cần nhân viên hỗ trợ kiểm tra hạn sử dụng",
            },
        ]

    if state == "HANDOFF_SAVED":
        return [
            {
                "content_type": "text",
                "title": "🛍️ Xem tiếp sản phẩm",
                "payload": "ASK|Cho mình xem thêm các sản phẩm của shop",
            },
            {
                "content_type": "text",
                "title": "🔄 Tạo phiên mới",
                "payload": "RESET_SESSION",
            },
        ]

    if state in ("CONSULT_SUGGEST_HANDOFF", "CONSULT_MISSING_FIELD"):
        return [
            {
                "content_type": "text",
                "title": "👩‍💼 Gặp nhân viên ngay",
                "payload": "HANDOFF_STAFF|Khách đồng ý gặp nhân viên hỗ trợ trên Fanpage",
            },
            {
                "content_type": "text",
                "title": "🎁 Xem quà biếu",
                "payload": "ASK|Tư vấn hộp quà yến sào biếu tặng dưới 350k",
            },
            {
                "content_type": "text",
                "title": "🌿 Rong nho Okinawa",
                "payload": "ASK|Tư vấn rong nho tách nước dưới 100k",
            },
        ]

    # Ưu tiên chuyển đổi các nút gợi ý theo ngữ cảnh thực tế của lượt chat (giống Web Chat)
    ctx_qrs = result.get("quick_replies")
    if isinstance(ctx_qrs, list) and ctx_qrs:
        mapped: list[dict[str, str]] = []
        seen_titles: set[str] = set()
        for item in ctx_qrs[:8]:
            if not isinstance(item, dict):
                continue
            raw_lbl = str(item.get("label") or item.get("title") or "").strip()
            raw_msg = str(item.get("message") or item.get("text") or raw_lbl).strip()
            if not raw_lbl or not raw_msg:
                continue
            if "…" in raw_lbl and " đặt " in raw_msg:
                # Nhãn web đã cắt tên món: lấy lại tên đầy đủ để ghi vào danh sách đánh số
                name = re.sub(r"^.* đặt \d+ ", "", raw_msg)
                raw_lbl = f"{' '.join(raw_lbl.split()[:2])} {name}"
            if raw_lbl in seen_titles:
                continue
            seen_titles.add(raw_lbl)
            mapped.append(
                {
                    "content_type": "text",
                    "title": raw_lbl,
                    "payload": f"ASK|{raw_msg[:900]}",
                }
            )
        if mapped:
            if not any("nhân viên" in t for t in seen_titles) and len(mapped) < 11:
                mapped.append(
                    {
                        "content_type": "text",
                        "title": "👩‍💼 Gặp nhân viên",
                        "payload": "HANDOFF_STAFF|Khách trên Fanpage yêu cầu gặp nhân viên tư vấn",
                    }
                )
            return mapped

    return [
        {
            "content_type": "text",
            "title": "🎁 Quà biếu <300k",
            "payload": "ASK|Tư vấn hộp quà biếu dưới 300k",
        },
        {
            "content_type": "text",
            "title": "👶 Yến cho bé",
            "payload": "ASK|Tư vấn yến chưng cho bé biếng ăn",
        },
        {
            "content_type": "text",
            "title": "🌿 Rong nho & Thạch",
            "payload": "ASK|Tư vấn rong nho tách nước và thạch rong nho dưới 100k",
        },
        {
            "content_type": "text",
            "title": "🚚 Phí giao hàng",
            "payload": "ASK|Chính sách giao hàng và phí ship",
        },
        {
            "content_type": "text",
            "title": "👩‍💼 Gặp nhân viên",
            "payload": "HANDOFF_STAFF|Khách trên Fanpage yêu cầu gặp nhân viên tư vấn",
        },
    ]


def build_messenger_outbound_messages(
    psid: str,
    result: dict[str, Any],
    public_base_url: str = "",
    *,
    allow_relative_images: bool = False,
) -> list[dict[str, Any]]:
    """
    Chuyển đổi BotActionResponse nội bộ thành danh sách payload chuẩn của Meta Send API (/me/messages).
    Tối ưu tốc độ UX trên điện thoại: GỬI CHỮ TRƯỚC (khách đọc được ngay tức thì) -> GỬI ẢNH SAU.
    """
    reply_text = str(result.get("reply") or "").strip()
    reply_text = reply_text.replace("trên thẻ đơn nháp bên dưới", "trong phần tóm tắt đơn nháp bên dưới")
    reply_text = reply_text.replace("bên dưới để xem phóng to", "đính kèm")
    # Messenger không có thẻ đơn nháp: khách nhắn ok hoặc bấm like là chốt
    reply_text = re.sub(
        r"(?:Để đảm bảo an toàn và chốt đơn chính thức, )?(?:Anh/chị|anh/chị|Mình|mình|Anh|anh|Chị|chị) (?:vui lòng )?(?:(?:kiểm tra|xem) lại đơn(?: nháp)?(?: hiển thị trên giao diện)?,? (?:rồi|và) )?bấm (?:nút )?'Xác nhận đặt hàng'[^.!\n]*[.!]?",
        "Đúng thông tin thì mình nhắn 'ok' hoặc bấm like, em chốt đơn luôn nhé.", reply_text,
    )
    reply_text = reply_text.replace(
        "bấm nút Đính kèm ảnh bên dưới khung chat",
        "chụp và gửi ảnh trực tiếp vào khung chat Messenger",
    )

    state = str(result.get("business_state") or "")
    draft = result.get("draft_order")
    if (
        isinstance(draft, dict)
        and state in ("DRAFT_COLLECTING", "DRAFT_READY", "PRICE_CHANGED")
        and not draft.get("awaiting_profile_confirmation")
    ):
        reply_text = f"{reply_text}\n\n{_format_draft_summary_for_messenger(draft)}"

    outbound: list[dict[str, Any]] = []

    # Chuẩn bị danh sách ảnh hợp lệ trước để biết tin nhắn cuối cùng là chữ hay ảnh
    base = (public_base_url or "").strip().rstrip("/")
    images = result.get("images") or []
    valid_image_urls: list[str] = []
    for img in images[:2]:
        raw_url = str((img or {}).get("url") or "").strip()
        if not raw_url:
            continue
        full_url = ""
        if raw_url.startswith("https://"):
            full_url = raw_url
        elif raw_url.startswith("/") and base.startswith("https://"):
            full_url = f"{base}{raw_url}"
        elif raw_url.startswith("/") and allow_relative_images:
            full_url = raw_url
        if full_url:
            valid_image_urls.append(full_url)

    # 1. GỬI CHỮ TRƯỚC (chia nhỏ nếu > 1900 ký tự, gắn Quick Replies vào đoạn chữ cuối)
    # Nút quá 20 ký tự bị Facebook cắt: dùng tên ngắn, món tên dài thì ghi đủ trong tin và nút là "Chọn số 1"
    quick_replies, numbered_choices = fit_titles(_build_quick_replies(result), reply_text)
    if numbered_choices:
        reply_text = f"{reply_text}\n\n{numbered_choices}"
    chunks = _split_messenger_text(reply_text)
    for idx, chunk in enumerate(chunks):
        msg_obj: dict[str, Any] = {"text": chunk, "metadata": FB_BOT_ECHO_METADATA}
        if idx == len(chunks) - 1 and quick_replies:
            msg_obj["quick_replies"] = quick_replies
        outbound.append(
            {
                "recipient": {"id": psid},
                "messaging_type": "RESPONSE",
                "message": msg_obj,
            }
        )

    # 2. GỬI ẢNH THEO SAU (gắn lại Quick Replies vào tấm ảnh cuối để nút bấm luôn neo dưới cùng trên điện thoại)
    for img_idx, full_url in enumerate(valid_image_urls):
        img_msg: dict[str, Any] = {
            "attachment": {
                "type": "image",
                "payload": {"url": full_url, "is_reusable": True},
            },
            "metadata": FB_BOT_ECHO_METADATA,
        }
        if img_idx == len(valid_image_urls) - 1 and quick_replies:
            img_msg["quick_replies"] = quick_replies
        outbound.append(
            {
                "recipient": {"id": psid},
                "messaging_type": "RESPONSE",
                "message": img_msg,
            }
        )

    return outbound


async def send_facebook_typing_on(
    psid: str,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Bật hiệu ứng bong bóng '...' (đang gõ) ngay giây đầu trên Messenger khách hàng."""
    token = (settings.FB_PAGE_ACCESS_TOKEN or "").strip()
    if not token.startswith("EAA") or not psid:
        return
    url = f"https://graph.facebook.com/{settings.FB_GRAPH_API_VERSION}/me/messages"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload = {"recipient": {"id": psid}, "sender_action": "typing_on"}
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=3.0)
    try:
        await client.post(url, json=payload, headers=headers, timeout=3.0)
    except Exception:
        pass
    finally:
        if owns_client:
            await client.aclose()


async def send_facebook_messages(
    outbound_payloads: list[dict[str, Any]],
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """
    Gửi danh sách tin nhắn phản hồi sang Meta Graph API.
    Tự động tái sử dụng Facebook attachment_id đã cache (~0.08s/ảnh) thay vì bắt Meta tải lại qua tunnel.
    """
    token = (settings.FB_PAGE_ACCESS_TOKEN or "").strip()
    if not token:
        logger.info("FB_PAGE_ACCESS_TOKEN chưa cấu hình -> trả kết quả preview (%d messages)", len(outbound_payloads))
        return {"sent": False, "mode": "preview_no_page_token", "count": len(outbound_payloads)}

    use_att_cache = token.startswith("EAA")
    url = f"https://graph.facebook.com/{settings.FB_GRAPH_API_VERSION}/me/messages"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=12.0)
    sent_count = 0
    cache_hits = 0
    errors: list[str] = []
    try:
        for item in outbound_payloads:
            msg = item.get("message") if isinstance(item, dict) else None
            att = msg.get("attachment") if isinstance(msg, dict) else None
            raw_img_url = ""
            send_item = item

            if use_att_cache and isinstance(att, dict) and att.get("type") == "image":
                att_payload = att.get("payload") if isinstance(att.get("payload"), dict) else {}
                raw_img_url = str(att_payload.get("url") or "").strip()
                cached_id = get_cached_fb_attachment_id(token, raw_img_url) if raw_img_url else None
                if cached_id:
                    new_msg = dict(msg)
                    new_msg["attachment"] = {
                        "type": "image",
                        "payload": {"attachment_id": cached_id},
                    }
                    send_item = {**item, "message": new_msg}

            resp = await client.post(url, json=send_item, headers=headers)
            # Nếu attachment_id cũ trên Meta hết hạn -> tự động xóa cache và gửi lại bằng URL gốc ngay lập tức
            if not (200 <= resp.status_code < 300) and send_item is not item and raw_img_url:
                drop_cached_fb_attachment_id(token, raw_img_url)
                resp = await client.post(url, json=item, headers=headers)
                send_item = item

            if 200 <= resp.status_code < 300:
                sent_count += 1
                if send_item is not item:
                    cache_hits += 1
                elif use_att_cache and raw_img_url:
                    try:
                        r_json = resp.json()
                        new_att_id = str(r_json.get("attachment_id") or "").strip()
                        if new_att_id:
                            save_cached_fb_attachment_id(token, raw_img_url, new_att_id)
                    except Exception:
                        pass
            else:
                err_txt = resp.text[:300]
                logger.warning("Meta Send API lỗi | status=%s body=%s", resp.status_code, err_txt)
                errors.append(f"HTTP {resp.status_code}: {err_txt}")
    finally:
        if owns_client:
            await client.aclose()

    return {
        "sent": sent_count > 0 and not errors,
        "mode": "facebook_graph_api",
        "sent_count": sent_count,
        "attachment_cache_hits": cache_hits,
        "errors": errors,
    }


async def setup_messenger_welcome(settings: Settings, http_client: httpx.AsyncClient) -> bool:
    """Bật lời chào, 3 câu hỏi bấm sẵn và nút "Bắt đầu" của Fanpage cho khách mới mở khung chat."""
    token = (settings.FB_PAGE_ACCESS_TOKEN or "").strip()
    if not token.startswith("EAA"):
        return False
    try:
        resp = await http_client.post(
            f"https://graph.facebook.com/{settings.FB_GRAPH_API_VERSION}/me/messenger_profile",
            json={
                "get_started": {"payload": "GET_STARTED"},
                "greeting": [{"locale": "default", "text": FB_WELCOME_TEXT}],
                "ice_breakers": [
                    {
                        "locale": "default",
                        "call_to_actions": [{"question": q, "payload": f"ASK|{q}"} for q in FB_ICE_BREAKERS],
                    }
                ],
            },
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
    except httpx.HTTPError as exc:
        logger.warning("Chưa bật được lời chào và câu hỏi bấm sẵn trên Messenger: %s", type(exc).__name__)
        return False
    if not 200 <= resp.status_code < 300:
        logger.warning("Chưa bật được lời chào và câu hỏi bấm sẵn trên Messenger | status=%s body=%s", resp.status_code, resp.text[:300])
        return False
    logger.info("Đã bật lời chào và câu hỏi bấm sẵn trên Messenger")
    return True


async def prewarm_facebook_image_attachments(
    relative_image_paths: list[str],
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, int]:
    """
    Tải sẵn kho ảnh sản phẩm lên CDN của Meta (/me/message_attachments) ở chế độ nền
    để ngay từ khách hàng đầu tiên hỏi sản phẩm, ảnh hiện tức thì trong ~0.1 giây.
    """
    token = (settings.FB_PAGE_ACCESS_TOKEN or "").strip()
    base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not token.startswith("EAA") or not base.startswith("https://"):
        return {"uploaded": 0, "skipped_cached": 0, "failed": 0}

    upload_url = f"https://graph.facebook.com/{settings.FB_GRAPH_API_VERSION}/me/message_attachments"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=15.0)
    uploaded = 0
    skipped = 0
    failed = 0
    seen: set[str] = set()
    try:
        for rel in relative_image_paths:
            clean_rel = (rel or "").strip()
            if not clean_rel or not clean_rel.startswith("/") or clean_rel in seen:
                continue
            seen.add(clean_rel)
            full_url = f"{base}{clean_rel}"
            if get_cached_fb_attachment_id(token, full_url):
                skipped += 1
                continue
            body = {
                "message": {
                    "attachment": {
                        "type": "image",
                        "payload": {"is_reusable": True, "url": full_url},
                    }
                }
            }
            try:
                resp = await client.post(upload_url, json=body, headers=headers)
                if 200 <= resp.status_code < 300:
                    att_id = str((resp.json() or {}).get("attachment_id") or "").strip()
                    if att_id:
                        save_cached_fb_attachment_id(token, full_url, att_id)
                        uploaded += 1
                    else:
                        failed += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
    finally:
        if owns_client:
            await client.aclose()
    return {"uploaded": uploaded, "skipped_cached": skipped, "failed": failed}
