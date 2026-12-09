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

import hashlib
import hmac
import logging
from typing import Any

import httpx

from app.config import Settings
from app.mvp_engine import format_vnd
from app.sanitizer import hash_session_token, short_session_id

logger = logging.getLogger("chatbot_dt.facebook")

FB_MAX_TEXT_LEN = 1900


def verify_fb_signature(raw_body: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Xác thực chữ ký HMAC-SHA256 từ Meta (X-Hub-Signature-256: sha256=...)."""
    secret = (app_secret or "").strip()
    if not secret:
        return True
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


async def ensure_facebook_session(
    storage: Any,
    psid: str,
    secret_key: str,
    *,
    reset: bool = False,
) -> str:
    """Ánh xạ ổn định 1 khách hàng Facebook (PSID) sang 1 session_id UUID trong kho lưu trữ."""
    token_hash = hash_session_token(f"fb_psid:{psid}", secret_key)
    if reset:
        await storage.end_session_by_token_hash(token_hash)
    else:
        existing = await storage.get_session_by_token_hash(token_hash)
        if existing:
            return str(existing["session_id"])
    session_id = await storage.create_session(token_hash)
    logger.info("Khởi tạo phiên Facebook Messenger | psid=%s sess=%s", psid[:8], short_session_id(session_id))
    return session_id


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
    lines.append(f"• Tạm tính: {format_vnd(int(draft.get('subtotal_vnd') or 0))}")
    if draft.get("status") == "READY_TO_CONFIRM":
        lines.append("👉 Bấm nút [✅ Xác nhận đặt hàng] bên dưới (hoặc nhắn 'Xác nhận đặt hàng') để chốt đơn nhé ạ!")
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
                "title": "👩‍💼 Gặp nhân viên",
                "payload": "HANDOFF_STAFF|Cần hỗ trợ kiểm tra đơn hàng nháp trên Facebook",
            },
            {
                "content_type": "text",
                "title": "🔄 Tạo đơn mới",
                "payload": "RESET_SESSION",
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
                "title": "🔄 Tạo phiên tư vấn mới",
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
    """
    reply_text = str(result.get("reply") or "").strip()
    # Điều chỉnh câu hướng dẫn giao diện Website sang giao diện Messenger tự nhiên
    reply_text = reply_text.replace("trên thẻ đơn nháp bên dưới", "trong phần tóm tắt đơn nháp bên dưới")
    reply_text = reply_text.replace("bên dưới để xem phóng to", "đính kèm")
    reply_text = reply_text.replace(
        "bấm nút Đính kèm ảnh bên dưới khung chat",
        "chụp và gửi ảnh trực tiếp vào khung chat Messenger",
    )

    state = str(result.get("business_state") or "")
    draft = result.get("draft_order")
    if isinstance(draft, dict) and state in ("DRAFT_COLLECTING", "DRAFT_READY", "PRICE_CHANGED"):
        reply_text = f"{reply_text}\n\n{_format_draft_summary_for_messenger(draft)}"

    outbound: list[dict[str, Any]] = []

    # 1. Đính kèm tối đa 2 ảnh sản phẩm / nhà máy nếu có đường dẫn HTTPS công khai
    base = (public_base_url or "").strip().rstrip("/")
    images = result.get("images") or []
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
            outbound.append(
                {
                    "recipient": {"id": psid},
                    "messaging_type": "RESPONSE",
                    "message": {
                        "attachment": {
                            "type": "image",
                            "payload": {"url": full_url, "is_reusable": True},
                        }
                    },
                }
            )

    # 2. Chia nhỏ văn bản (nếu > 1900 ký tự) và gắn Quick Replies vào tin nhắn cuối
    chunks = _split_messenger_text(reply_text)
    quick_replies = _build_quick_replies(result)
    for idx, chunk in enumerate(chunks):
        msg_obj: dict[str, Any] = {"text": chunk}
        if idx == len(chunks) - 1 and quick_replies:
            msg_obj["quick_replies"] = quick_replies
        outbound.append(
            {
                "recipient": {"id": psid},
                "messaging_type": "RESPONSE",
                "message": msg_obj,
            }
        )

    return outbound


async def send_facebook_messages(
    outbound_payloads: list[dict[str, Any]],
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Gửi danh sách tin nhắn phản hồi sang Meta Graph API. Nếu chưa điền token, trả chế độ preview an toàn."""
    token = (settings.FB_PAGE_ACCESS_TOKEN or "").strip()
    if not token:
        logger.info("FB_PAGE_ACCESS_TOKEN chưa cấu hình -> trả kết quả preview (%d messages)", len(outbound_payloads))
        return {"sent": False, "mode": "preview_no_page_token", "count": len(outbound_payloads)}

    url = f"https://graph.facebook.com/{settings.FB_GRAPH_API_VERSION}/me/messages"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0)
    sent_count = 0
    errors: list[str] = []
    try:
        for item in outbound_payloads:
            resp = await client.post(url, json=item, headers=headers)
            if 200 <= resp.status_code < 300:
                sent_count += 1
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
        "errors": errors,
    }
