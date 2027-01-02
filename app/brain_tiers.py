"""
Kiến trúc Phân tầng Bộ não AI 3 Cấp bậc (3-Tier AI Brain Architecture) cho Siêu thị DT:

- ⚡ CẤP BẬC 1 (TIER_1_INSTANT – Bộ não Phản xạ Hàng đầu):
  Ưu tiên cao nhất trong bộ nhớ cho 80% câu hỏi/yêu cầu thường gặp nhất của khách hàng
  (chào hỏi, xin bảng giá, phí ship/freeship, kiểm hàng COD, thanh toán, đổi trả, địa chỉ,
  hạn sử dụng, cách ngâm rong nho, hàm lượng yến %, chứng nhận ISO/HACCP, tra cứu nhanh 1 mã SP,
  và các câu hỏi do Admin gắn nhãn Ưu tiên Cấp 1).
  -> Phản hồi tức thì (< 20ms), tiết kiệm 100% Token (0 Token Gemini), tự đồng bộ tóm tắt ngắn
     vào bộ nhớ phiên để lượt sau chuyển sang Cấp 2 vẫn liền mạch hội thoại.

- 🧠 CẤP BẬC 2 (TIER_2_CONTEXT_AI – Bộ não Tư vấn Ngữ cảnh & Lên đơn):
  Xử lý câu hỏi tư vấn kết hợp nhiều tiêu chí (chân dung khách hàng + khoảng ngân sách),
  câu hỏi nối mạch đại từ nhiều lượt ("loại đó", "lấy chị 2 hộp") và thu thập giỏ hàng nháp
  thông qua n8n + Google Gemini + Postgres Chat Memory.

- 🛡️ CẤP BẬC 3 (TIER_3_EDGE_LEARNING – Bộ não Câu hỏi Ít gặp, Rào chắn & Học tập):
  Xếp ưu tiên tra cứu sau cùng cho các tình huống đặc thù ít gặp (mang lên máy bay, kiểm tra mã vạch...),
  kích hoạt rào chắn y tế cho câu hỏi điều trị bệnh, hoặc tự động thu thập câu hỏi ngoài lề chưa biết
  đẩy về trang /admin để Admin dạy AI 1-Click.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from app.ai_prompt_spec import (
    classify_message_domain,
    has_ambiguous_order_quantity,
    is_inappropriate_or_abusive_message,
    is_prompt_injection_attempt,
    is_unrelated_general_query,
)
from app.catalog_lookup import (
    ATTRIBUTE_LABELS_VI,
    CatalogStore,
    browse_products,
    build_fractional_pack_reply,
    build_friendly_recipient_and_need_question,
    build_policy_gallery_items,
    build_product_gallery_items,
    build_shipping_consultation_reply,
    detect_fractional_or_split_request,
    detect_requested_attributes,
    detect_short_format_reply,
    extract_needs_from_message,
    extract_shipping_location_info,
    format_policy_reply,
    infer_active_format_for_products,
    infer_product_line_for_code,
    is_medical_treatment_query,
    is_out_of_scope_policy_query,
    is_pure_shipping_inquiry,
    match_product_line_showcase,
    normalize_messenger_slang,
    normalize_vn,
    parse_budget_range,
    resolve_ordinal_reference,
    sanitize_known_needs_for_products,
)
from app.mvp_engine import (
    CONSENT_YES_PATTERNS,
    HANDOFF_DIRECT_PATTERNS,
    ORDER_TRIGGER_PATTERNS,
    _extract_customer_name,
    _extract_item_requests,
    _extract_phone_candidate,
    _extract_shipping_address,
    _has_order_verb_signal,
    detect_ambiguous_order_clarification,
    format_vnd,
    is_cancel_order_or_shipping_request,
    is_customer_complaint,
    is_over_48h_damage_complaint,
    is_photo_request_message,
    is_sour_or_spoiled_complaint,
)
from app.promotions_engine import (
    build_promotions_consultation_reply,
    extract_voucher_action_from_message,
    get_product_promo_badge_line,
    is_promotion_or_bargain_query,
)
from app.post_order_crm_engine import has_post_order_signal
from app.vision_inspector import detect_expiry_complaint_text

PURE_GREETING_PHRASES = {
    "chao",
    "xin chao",
    "chao shop",
    "chao ad",
    "chao em",
    "chao ban",
    "chafo ba",
    "shop oi",
    "alo",
    "alo shop",
    "hi",
    "hello",
    "hi shop",
    "hello shop",
    "co ai khong",
    "co ai truc khong",
}

PURE_PRICELIST_PHRASES = {
    "xin gia",
    "bang gia",
    "cho xin gia",
    "cho xin bang gia",
    "gia sao",
    "gia sao shop",
    "menu",
    "menu san pham",
    "bang gia san pham",
    "shop ban nhung gi",
}

PURE_THANKS_PHRASES = {
    "cam on",
    "cam on shop",
    "cam on em",
    "cam on ad",
    "cam on nhe",
    "cam on nha",
    "ok cam on",
    "da cam on",
    "thanks",
    "thanks shop",
    "tks",
    "tks shop",
    "thank you",
    "tam biet",
    "tam biet shop",
}

CONSULTATIVE_SHOPPING_HINTS = (
    "tu van",
    "goi y",
    "mua loai nao",
    "chon loai nao",
    "dung loai nao",
    "qua bieu",
    "bieu sep",
    "doi tac",
    "bieu ong ba",
    "cho ong ba",
    "ong ba",
    "cha me",
    "bo me",
    "lon tuoi",
    "nguoi gia",
    "cao tuoi",
    "tham benh",
    "tham nguoi om",
    "nguoi om",
    "moi om day",
    "cho be",
    "tre em",
    "tre nho",
    "bieng an",
    "ba bau",
    "me bau",
    "sau sinh",
    "ca nha dung",
    "cho ca nha",
    "cho gia dinh",
    "dung hang ngay",
    "boi bo hang ngay",
    "kieng ngot",
    "kieng duong",
    "an kieng",
    "tieu duong",
    "an chay",
    "eat clean",
)

PRONOUN_MEMORY_HINTS = (
    "dau tien",
    "thu nhat",
    "thu hai",
    "thu 2",
    "thu ba",
    "thu 3",
    "loai 1",
    "loai 2",
    "loai 3",
    "so 1",
    "so 2",
    "mon dau",
    "san pham do",
    "loai do",
    "loai nay",
    "hop do",
    "hu do",
    "goi do",
)


def _find_in_stock_alternatives(
    catalog: CatalogStore,
    prod: dict[str, Any],
    limit: int = 1,
) -> list[dict[str, Any]]:
    """Tìm các sản phẩm tương đương cùng nhóm đang còn hàng để gợi ý thay thế theo chuẩn CSKH CNV."""
    same_cat = [
        p
        for p in catalog.products
        if p.get("in_stock")
        and p["product_code"] != prod["product_code"]
        and p.get("category") == prod.get("category")
    ]
    target_price = int(prod.get("price_vnd") or 0)
    same_cat.sort(key=lambda x: abs(int(x.get("price_vnd") or 0) - target_price))
    if same_cat:
        return same_cat[:limit]
    fallback = [
        p for p in catalog.products if p.get("in_stock") and p["product_code"] != prod["product_code"]
    ]
    fallback.sort(key=lambda x: abs(int(x.get("price_vnd") or 0) - target_price))
    return fallback[:limit]


def classify_response_brain_tier(business_state: str, integration_mode: str = "") -> str:
    """Phân loại nhãn Cấp bậc Bộ não cho phản hồi để hiển thị minh bạch trên Admin."""
    if integration_mode == "tier1_instant_brain":
        return "TIER_1_INSTANT"
    if business_state in (
        "CONSULT_SUGGEST_HANDOFF",
        "CONSULT_MISSING_FIELD",
        "CONSULT_NO_BUDGET_MATCH",
        "CONSULT_MEDICAL_DISCLAIMER",
        "HANDOFF_SAVED",
        "AWAITING_EXPIRY_PHOTO",
    ):
        return "TIER_3_EDGE_LEARNING"
    return "TIER_2_CONTEXT_AI"


_ORDER_SHAPE_RE = re.compile(
    r"\b(?:(?:lay|dat|mua|chot|gom|cot)(?: \w+){0,3}?|cho(?: (?:minh|chi|em|anh|toi|tui|mik|co|chu|bac))?) "
    r"(?:\d+|mot|hai|ba|bon|nam|sau|muoi|cap) (?:hop|hu|loc|khay|tui|goi|chen|thung|cay|tho|set)\b"
)
_CONSULT_ASK_RE = re.compile(r"\b(?:xem|nhan|chon giup|goi y|mau nao|loai nao|phuong an|tu van|so sanh|huong dan|bao nhieu|may)\b")
_ADDRESS_NUM_RE = re.compile(r"\b\d{1,4}(?:[a-c]|/\d+)?\s+(?!tuoi|thang|tuan|ngay|nam|gio|phut|lan|nguoi|be|hu|hop|goi|loc|khay|chen)[a-z]")
_ADDRESS_AREA_RE = re.compile(
    r"\b(?:phuong|huyen|thon|tp|thanh pho|quan \d{1,2}|ha noi|hcm|sai gon|nha trang|da nang|khanh hoa|can tho|hai phong|dong nai|hue|binh duong|vung tau)\b"
)


def must_stay_on_local_brain(message: str, *, active_draft: dict[str, Any] | None, ctx: dict[str, Any] | None) -> bool:
    """Bước nhận đơn chỉ dùng bộ não tại máy: AI tạo sinh hay mời chốt khi chưa đọc lại đơn và bỏ tên người nhận.
    (Câu chuyển nhân viên chưa đưa về đây: nhận biết ở máy thuộc luồng 5, còn yếu hơn AI.)"""
    text = message or ""
    if active_draft and active_draft.get("items"):
        return True
    if (ctx or {}).get("pending_post_order_confirm"):
        return True
    n = normalize_vn(text)
    if "?" not in text and not _CONSULT_ASK_RE.search(n) and (
        _has_order_verb_signal(text, normalize_messenger_slang(text)) or _ORDER_SHAPE_RE.search(n)
    ):
        return True
    # Khách gửi thông tin nhận hàng (tên thử, địa chỉ có số nhà và khu vực) trước hoặc kèm món
    if re.search(r"\btest [0-9a-z]", n) or (_ADDRESS_NUM_RE.search(n) and _ADDRESS_AREA_RE.search(n)):
        return True
    return False


def select_llm_brain_route(
    *,
    message: str,
    catalog: CatalogStore | None,
    ctx: dict[str, Any] | None,
    active_draft: dict[str, Any] | None,
    domain_kind: str = "in_domain",
) -> str:
    """
    Bộ phân tải thông minh giữa Bộ não 2 (Qwen nội bộ công ty) và Bộ não 3 (Google Gemini)
    sau khi tin nhắn đã đi qua Bộ não 1 (Local Instant):

    - Trả về "qwen" (Bộ não 2):
      + Câu ngoài lề, xã giao trên Facebook Messenger ("ăn cơm chưa", "chơi cầu lông không", "có bán vợt...").
      + Câu hỏi đáp ngắn nối mạch đổi quy cách ("hộp đi", "túi đi", "lốc đi").
      + Câu hỏi thông tin sản phẩm / cách dùng / lịch sử / chính sách độ phức tạp vừa (0–1 trục điều kiện, không đặt đơn).

    - Trả về "gemini" (Bộ não 3):
      + Đang trong luồng Đơn nháp (active_draft != None) hoặc có tín hiệu đặt hàng, SĐT, tên, địa chỉ giao hàng.
      + Khiếu nại khách hàng, yêu cầu gặp nhân viên, đang chờ xác nhận chuyển nhân viên, hoặc hỏi thông số kỹ thuật sâu/VAT/sỉ.
      + Tư vấn phức tạp kết hợp >= 2 trục điều kiện cùng lúc (Đối tượng đặc thù + Ngân sách + Kiêng ngọt/Ngoài yến) hoặc câu so sánh sâu.
    """
    if domain_kind in ("small_talk", "off_topic"):
        return "qwen"

    norm_msg = normalize_vn(message)
    if not norm_msg:
        return "qwen"

    # 1. Luồng Đơn nháp / Đặt hàng / Nhập thông tin nhận hàng -> Ưu tiên Bộ não 3 (Gemini) để bóc tách chính xác cao
    has_draft = active_draft is not None
    valid_phone, invalid_phone = _extract_phone_candidate(message)
    extracted_name = _extract_customer_name(message)
    extracted_addr = _extract_shipping_address(message)
    if (
        has_draft
        or valid_phone
        or invalid_phone
        or extracted_name
        or extracted_addr
        or _has_order_verb_signal(message, norm_msg, has_active_draft=has_draft)
        or any(p in norm_msg for p in ("xac nhan dat hang", "chot don", "len don"))
    ):
        return "gemini"

    # Nếu khách đã gõ số lượng đi kèm mã SKU tường minh (vd: "1 hộp TTRN") -> luồng lên đơn
    if catalog is not None and catalog.extract_explicit_codes(message) and re.search(r"\b\d+\b", norm_msg):
        return "gemini"

    # 2. Khiếu nại, gặp nhân viên, chờ xác nhận handoff, thông tin công ty/nhà máy hoặc chính sách sâu (VAT, sỉ, calo...) -> Bộ não 3 (Gemini)
    if (
        is_customer_complaint(message)
        or any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS)
        or bool((ctx or {}).get("pending_handoff_reason"))
        or is_out_of_scope_policy_query(message)
        or is_medical_treatment_query(message)
        or re.search(
            r"\b(?:cong ty|doanh nghiep|tong giam doc|chu tich|thanh lap|nha may|chung nhan|chuyen ve)\b",
            norm_msg,
        )
    ):
        return "gemini"

    # 3. Đánh giá độ phức tạp tư vấn đa điều kiện (>= 2 trục ràng buộc hoặc so sánh sâu -> Bộ não 3 Gemini)
    has_comparison = bool(
        re.search(r"\b(?:so sanh|khac nhau|khac gi|nen chon|phan van|tot hon)\b", norm_msg)
    )
    if has_comparison or len(norm_msg.split()) >= 22:
        return "gemini"

    complexity_axes = 0
    min_b, max_b = parse_budget_range(message)
    if min_b is not None or max_b is not None:
        complexity_axes += 1
    if re.search(
        r"\b(?:ong ba|cha me|bo me|nguoi gia|cao tuoi|cho be|tre em|bieng an|ba bau|me bau|sau sinh|tham benh|nguoi om|phau thuat|bieu sep|doi tac|dong nghiep|vip)\b",
        norm_msg,
    ):
        complexity_axes += 1
    if re.search(
        r"\b(?:kieng ngot|it ngot|khong duong|an kieng|tieu duong|an chay|eat clean|ngoai yen|khong lay yen|khong phai yen|khong co yen)\b",
        norm_msg,
    ):
        complexity_axes += 1

    if complexity_axes >= 2:
        return "gemini"

    # 4. Còn lại (nối mạch ngắn "hộp đi", hỏi thông tin/cách dùng/lịch sử 1 chiều, tư vấn 1 tiêu chí) -> Bộ não 2 (Qwen công ty)
    return "qwen"


async def try_tier1_instant_brain(
    *,
    session_id: str,
    message: str,
    catalog: CatalogStore,
    mvp_engine: Any,
    storage: Any,
    sheets_store: Any,
) -> dict[str, Any] | None:
    """
    Thử giải quyết tin nhắn ngay bằng Bộ não Cấp 1 (Ưu tiên hàng đầu - Phản hồi < 20ms, 0 Token).
    Trả về None nếu câu hỏi cần chuyển lên Bộ não Cấp 2 (suy luận ngữ cảnh / đơn hàng / trí nhớ đa lượt)
    hoặc Bộ não Cấp 3 (ngoại lệ y tế / thiếu dữ liệu / câu hỏi ngoài lề).
    """
    if not message or "[TEST_" in message:
        return None

    norm_msg = normalize_vn(message)
    slang_msg = normalize_messenger_slang(message)
    if not norm_msg:
        return None

    # 1. Nếu phiên đang có đơn nháp dở dang, đang chờ xác nhận chuyển nhân viên hoặc đang xử lý kiểm tra ảnh HSD -> Đẩy lên Cấp 2/3
    ctx = await mvp_engine._load_ctx(session_id, catalog)
    ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
    budget_min, budget_max = parse_budget_range(message)
    has_contextual_budget = bool(
        (ctx.get("active_product_codes") or ctx.get("last_product_codes"))
        and (budget_min is not None or budget_max is not None)
    )
    if ctx.get("awaiting_expiry_photo") or ctx.get("pending_support_id"):
        return None
    if ctx.get("pending_handoff_reason"):
        is_handoff_consent = (
            norm_msg in CONSENT_YES_PATTERNS
            or any(norm_msg.startswith(p + " ") for p in ("dong y", "vang", "ok", "duoc", "chuyen"))
            or any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS)
        )
        if is_handoff_consent:
            return None
        ctx["pending_handoff_reason"] = None
    active_draft = await storage.get_active_draft(session_id)
    if active_draft is not None:
        return None
    if ctx.get("pending_post_order_confirm") or (ctx.get("last_order_revision_id") and "hoan tac" in norm_msg):
        return None
    if has_post_order_signal(message):
        return None

    if norm_msg in {"khong", "thoi", "khong can", "khong can nua", "khong muon mua", "de khi khac"} or message.strip().lower().strip("!? .") == "vãi":
        result = _build_tier1_payload(
            session_id=session_id, reply="Dạ, em hiểu rồi ạ.", images=[]
        )
        result["business_state"] = "BROWSE_PAUSED"
        return result

    promotions = (
        sheets_store.load_promotions()
        if hasattr(sheets_store, "load_promotions")
        else []
    )
    v_code_t1, clear_v_t1 = extract_voucher_action_from_message(message, promotions)
    if v_code_t1 is not None or clear_v_t1:
        return None

    # 2. Kiểm tra các rào chắn Cấp 3 (Prompt Injection, Ngôn từ không phù hợp, Ngoài phạm vi/Xã giao, Y tế, Hết hạn/Cận date, Khiếu nại, Hủy đơn, Gặp nhân viên)
    if (
        is_prompt_injection_attempt(message)
        or is_inappropriate_or_abusive_message(message)
        or (is_unrelated_general_query(message) and not has_contextual_budget)
        or has_ambiguous_order_quantity(message)
        or detect_expiry_complaint_text(message)
        or is_cancel_order_or_shipping_request(message)
        or is_sour_or_spoiled_complaint(message)
        or is_over_48h_damage_complaint(message)
        or int(ctx.get("complaint_repeat_count") or 0) >= 1
    ):
        return None
    if is_medical_treatment_query(message):
        return None
    if is_customer_complaint(message) or any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS):
        return None
    if is_out_of_scope_policy_query(message, catalog.policies) and not has_contextual_budget:
        return None
    if re.search(
        r"\b(?:ngoai yen|khac ngoai yen|khong lay yen|khong phai yen|khong co yen|tru yen)\b",
        norm_msg,
    ):
        return None
    if re.search(r"\bDT-\d{8}-[A-Z0-9]{4,8}\b", message, re.IGNORECASE) or any(
        k in norm_msg for k in ("dang toi dau", "kiem tra don hang", "tra cuu don hang")
    ):
        return None

    # Let the context-aware consultation layer apply the current product family,
    # recipient, and format constraints to a budget-only follow-up.
    if has_contextual_budget:
        return None

    page = browse_products(message, catalog, ctx, session_id)
    if page is not None:
        body, cards, options, codes = page
        await mvp_engine._save_ctx(session_id, ctx)
        await _record_tier1_hit_and_memory(
            session_id=session_id, user_msg=message, bot_reply=body, policy_ids=[],
            referenced_codes=codes, sheets_store=sheets_store, storage=storage,
        )
        result = _build_tier1_payload(session_id=session_id, reply=body, images=cards)
        result["quick_replies"] = options
        result["business_state"] = (
            "BROWSE_DETAIL" if options and len(codes) == 1 and not body.startswith("Dạ,")
            else "BROWSE_LIST" if options else "BROWSE_CLARIFY"
        )
        return result

    if classify_message_domain(message, catalog=catalog, ctx=ctx) in ("small_talk", "off_topic"):
        return None

    # 2B. Khách xin xem hình ảnh của sản phẩm đang xem ('gửi hình xem nào', 'cho xem ảnh') -> gửi ngay ảnh thật (<20ms)
    active_codes_pre: list[str] = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
    if is_photo_request_message(message) and not catalog.extract_explicit_codes(message) and active_codes_pre:
        p0 = catalog.get_by_code(active_codes_pre[0])
        if p0:
            photo_reply = (
                f"Dạ em gửi hình ảnh mẫu {p0['product_name']} ({format_vnd(p0['price_vnd'])}/{p0['unit']}) "
                "ngay bên dưới tin nhắn này để anh/chị xem ạ. Anh/chị cần xem thêm mẫu nào hoặc lên đơn cứ nhắn em nhé."
            )
            photo_imgs = build_product_gallery_items(p0, max_images=3)
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=photo_reply,
                policy_ids=[],
                referenced_codes=[p0["product_code"]],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(session_id=session_id, reply=photo_reply, images=photo_imgs)

    # Nếu khách đang xem 1 dòng sản phẩm và trả lời ngắn chọn quy cách ('hộp đi', 'túi') -> nhường Cấp 2/Context Lock
    if detect_short_format_reply(message) and (ctx.get("active_product_line") or active_codes_pre):
        return None

    if detect_ambiguous_order_clarification(
        message=message,
        catalog=catalog,
        last_codes=active_codes_pre,
        active_product_line=ctx.get("active_product_line"),
        has_active_draft=False,
    ) is not None:
        return None

    # 3. Kiểm tra tín hiệu Đặt hàng / Lên đơn nháp -> Đẩy lên Cấp 2
    active_codes: list[str] = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
    valid_phone, invalid_phone = _extract_phone_candidate(message)
    extracted_name = _extract_customer_name(message)
    extracted_addr = _extract_shipping_address(message)

    # 3A. Câu hỏi hỏi mua nửa hộp / số lẻ (không kèm thông tin đặt đơn/SĐT/địa chỉ) -> trả lời tức thì Cấp 1 kèm gợi ý quy cách nhỏ nhất
    if detect_fractional_or_split_request(message):
        if (
            valid_phone
            or invalid_phone
            or extracted_name
            or extracted_addr
            or _has_order_verb_signal(message, norm_msg, has_active_draft=False)
        ):
            return None
        frac = build_fractional_pack_reply(message, catalog, active_codes=active_codes, is_order_intent=False)
        switched = bool(frac["line_id"] and frac["line_id"] != ctx.get("active_product_line"))
        ctx["known_needs"] = sanitize_known_needs_for_products(
            ctx.get("known_needs"), frac["products"], switched_line=switched
        )
        if frac["codes"]:
            ctx["active_product_codes"] = list(frac["codes"][:4])
            ctx["last_product_codes"] = list(frac["codes"])
            ctx["active_product_line"] = frac["line_id"]
        await mvp_engine._save_ctx(session_id, ctx)
        await _record_tier1_hit_and_memory(
            session_id=session_id,
            user_msg=message,
            bot_reply=frac["reply"],
            policy_ids=[],
            referenced_codes=frac["codes"],
            sheets_store=sheets_store,
            storage=storage,
        )
        return _build_tier1_payload(session_id=session_id, reply=frac["reply"], images=frac["images"])
    extracted_items, item_err = _extract_item_requests(
        message=message,
        catalog=catalog,
        last_codes=active_codes,
        has_active_draft=False,
    )
    has_direct_order_inputs = bool(
        item_err
        or extracted_items
        or valid_phone
        or invalid_phone
        or extracted_name
        or _has_order_verb_signal(message, norm_msg, has_active_draft=False)
        or any(p in norm_msg for p in ("xac nhan dat hang", "chot don"))
    )

    # 3B. Luồng làm rõ Giao hàng & Phí ship (Ngắn gọn -> Chưa rõ địa chỉ thì bảo bổ sung -> Có địa chỉ mới sang bước tiếp theo)
    was_awaiting_ship_loc = bool(ctx.get("awaiting_shipping_location"))
    turn_loc_info = extract_shipping_location_info(message)
    shipping_ask = is_pure_shipping_inquiry(message)
    if not has_direct_order_inputs and not catalog.extract_explicit_codes(message):
        if shipping_ask or (was_awaiting_ship_loc and turn_loc_info is not None):
            effective_loc = turn_loc_info
            if effective_loc is None:
                kn = ctx.get("known_needs") or {}
                if kn.get("shipping_location") and kn.get("shipping_zone"):
                    effective_loc = {
                        "zone": kn["shipping_zone"],
                        "label": kn["shipping_location"],
                        "is_detailed": False,
                        "outer_5km": kn["shipping_zone"] == "provincial",
                    }
            ship_res = build_shipping_consultation_reply(
                message=message,
                catalog=catalog,
                location_info=effective_loc,
                active_codes=active_codes,
                active_draft=None,
            )
            ctx["awaiting_shipping_location"] = bool(ship_res["awaiting_shipping_location"])
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=ship_res["reply"],
                policy_ids=ship_res["policy_ids"],
                referenced_codes=active_codes[:2],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(session_id=session_id, reply=ship_res["reply"], images=[])

        if was_awaiting_ship_loc and turn_loc_info is None:
            is_street_only_attempt = bool(
                re.search(r"\b(?:so nha|duong|pho|hem|ngo|thon|phuong|xa|thi tran|chung cu)\b|\b\d+\s+[a-z]", norm_msg)
                and not re.search(
                    r"\b(?:yen|rong nho|thach|baby joy|hop qua|dtnest|khanest|che yen|sua yen|bang gia|thanh phan|cong dung|cach dung|doi tra|bao hanh|hoan tien|thanh toan)\b",
                    norm_msg,
                )
            )
            if is_street_only_attempt:
                clarify_city_reply = (
                    "Dạ địa chỉ anh/chị vừa nhắn thuộc TP. Nha Trang hay tỉnh/thành phố nào ạ? "
                    "Anh/chị bổ sung thêm tên tỉnh/thành giúp em để em báo chính xác thời gian giao (2–4 giờ nội thành Nha Trang hay 2–4 ngày đi tỉnh) và phí ship nhé ạ."
                )
                ctx["awaiting_shipping_location"] = True
                await mvp_engine._save_ctx(session_id, ctx)
                await _record_tier1_hit_and_memory(
                    session_id=session_id,
                    user_msg=message,
                    bot_reply=clarify_city_reply,
                    policy_ids=["POL_SHIP_01"],
                    sheets_store=sheets_store,
                    storage=storage,
                )
                return _build_tier1_payload(session_id=session_id, reply=clarify_city_reply, images=[])
            ctx["awaiting_shipping_location"] = False

    if has_direct_order_inputs or extracted_addr:
        if was_awaiting_ship_loc:
            ctx["awaiting_shipping_location"] = False
            await mvp_engine._save_ctx(session_id, ctx)
        return None

    # 3C. Khách hỏi chương trình khuyến mãi / mã giảm giá / mặc cả -> Trả lời tức thì từ bảng Promotions đang bật (< 10ms)
    if is_promotion_or_bargain_query(message):
        promo_reply = build_promotions_consultation_reply(
            message,
            promotions,
            catalog=catalog,
            active_codes=active_codes,
        )
        if promo_reply:
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=promo_reply,
                policy_ids=[],
                referenced_codes=active_codes[:2],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(session_id=session_id, reply=promo_reply, images=[])

    # 4. Kiểm tra câu hỏi nối tiếp / khóa mạch active_product -> Đẩy lên Cấp 2 đọc Memory & ngữ cảnh
    explicit_codes = catalog.extract_explicit_codes(message)
    exact_named_prod = None if explicit_codes else catalog.match_single_product_by_name(message)
    if not explicit_codes and exact_named_prod is None:
        if any(p in norm_msg for p in PRONOUN_MEMORY_HINTS):
            return None
        if active_codes and resolve_ordinal_reference(message, active_codes):
            return None
        if active_codes and norm_msg not in (PURE_GREETING_PHRASES | PURE_PRICELIST_PHRASES | PURE_THANKS_PHRASES):
            t1_check_score, _ = catalog.match_tier1_instant_policies(message, limit=1)
            if detect_requested_attributes(message) and t1_check_score < 30:
                return None
            if any(h in slang_msg for h in CONSULTATIVE_SHOPPING_HINTS) and t1_check_score < 30:
                return None

    # 5. Kiểm tra khoảng ngân sách -> Đẩy lên Cấp 2 để tư vấn & lọc so sánh danh sách sản phẩm
    min_budget, max_budget = parse_budget_range(message)
    if min_budget is not None or max_budget is not None:
        return None

    # ==================== NHÁNH CẤP 1A: CHÀO HỎI & BẢNG GIÁ NHANH ====================
    if norm_msg in PURE_GREETING_PHRASES:
        greet_pol = next(
            (p for p in catalog.policies if p["policy_id"] == "POL_TOP_GREET" and p.get("priority_tier") == 1),
            None,
        )
        if greet_pol and greet_pol.get("content"):
            raw_greet = str(greet_pol["content"]).strip()
            reply_txt = raw_greet if raw_greet.lower().startswith("dạ") else f"Dạ {raw_greet}"
        else:
            reply_txt = (
                "Dạ Siêu thị DT chào anh/chị ạ. Bên em chuyên yến chưng sẵn, hộp quà yến và rong nho chính hãng Nhà máy D&T Khánh Hòa. "
                "Anh/chị đang tìm sản phẩm dùng cho gia đình, cho bé hay làm quà biếu để em tư vấn nhanh ạ?"
            )
        ctx["greeted"] = True
        await mvp_engine._save_ctx(session_id, ctx)
        await _record_tier1_hit_and_memory(
            session_id=session_id,
            user_msg=message,
            bot_reply=reply_txt,
            policy_ids=["POL_TOP_GREET"] if greet_pol else [],
            sheets_store=sheets_store,
            storage=storage,
        )
        return _build_tier1_payload(session_id=session_id, reply=reply_txt, images=[])

    if norm_msg in PURE_PRICELIST_PHRASES:
        price_pol = next(
            (p for p in catalog.policies if p["policy_id"] == "POL_TOP_PRICELIST" and p.get("priority_tier") == 1),
            None,
        )
        if price_pol:
            reply_txt = format_policy_reply([price_pol])
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=reply_txt,
                policy_ids=["POL_TOP_PRICELIST"],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(session_id=session_id, reply=reply_txt, images=[])

    if norm_msg in PURE_THANKS_PHRASES:
        thanks_pol = next(
            (p for p in catalog.policies if p["policy_id"] == "POL_CSKH_THANKS"),
            None,
        )
        reply_txt = (
            thanks_pol["content"]
            if thanks_pol
            else "Dạ Siêu thị DT (D&T Group Khánh Hòa) chân thành cảm ơn anh/chị đã tin tưởng trò chuyện cùng shop ạ! Kính chúc anh/chị và gia đình luôn dồi dào sức khỏe, khi nào cần tư vấn thêm anh/chị cứ nhắn em ngay nhé ạ!"
        )
        await mvp_engine._save_ctx(session_id, ctx)
        await _record_tier1_hit_and_memory(
            session_id=session_id,
            user_msg=message,
            bot_reply=reply_txt,
            policy_ids=["POL_CSKH_THANKS"] if thanks_pol else [],
            sheets_store=sheets_store,
            storage=storage,
        )
        return _build_tier1_payload(session_id=session_id, reply=reply_txt, images=[])

    # ==================== NHÁNH CẤP 1B: TRA CỨU NHANH 1 SẢN PHẨM CỤ THỂ (THEO MÃ HOẶC TÊN ĐẦY ĐỦ) ====================
    if len(explicit_codes) == 1 or exact_named_prod is not None:
        prod = catalog.get_by_code(explicit_codes[0]) if len(explicit_codes) == 1 else exact_named_prod
        if prod:
            req_attrs = detect_requested_attributes(message)
            # Nếu khách hỏi thuộc tính đang bị trống (ví dụ BJVD thiếu ingredients) -> Đẩy sang Cấp 3 để báo thiếu & gom về Admin
            for attr in req_attrs:
                if attr not in ("price", "in_stock") and not prod.get(attr, ""):
                    return None

            alts = [] if prod["in_stock"] else _find_in_stock_alternatives(catalog, prod, limit=1)
            ref_codes = [prod["product_code"]] + [a["product_code"] for a in alts]
            ctx["active_product_codes"] = [prod["product_code"]]
            ctx["last_product_codes"] = ref_codes[:4]
            ctx["active_product_line"] = infer_product_line_for_code(prod["product_code"])
            ctx["active_format"] = infer_active_format_for_products([prod])
            ctx["last_product_line_codes"] = []

            unit_txt = str(prod.get("unit") or "").strip()
            price_unit = (
                format_vnd(prod["price_vnd"])
                if (unit_txt and normalize_vn(unit_txt) in normalize_vn(prod["product_name"]))
                else f"{format_vnd(prod['price_vnd'])}/{unit_txt}"
            )
            detail_attrs = [a for a in req_attrs if a not in ("price", "in_stock")]
            if ("%" in message or re.search(r"\b(?:isomalt|ham luong|ty le|ti le|phan tram)\b", norm_msg)) and prod.get("ingredients") and "ingredients" not in detail_attrs:
                detail_attrs.insert(0, "ingredients")
            asks_pack_spec = bool(re.search(r"\b(?:thung|quy cach thung|bao nhieu hu mot thung|dong thung)\b", norm_msg))

            if prod["in_stock"]:
                if detail_attrs:
                    parts = [
                        f"Dạ em gửi anh/chị thông tin {prod['product_name']} ({price_unit}, còn hàng):"
                    ]
                else:
                    parts = [
                        f"Dạ {prod['product_name']} giá {price_unit}, hiện còn hàng ạ."
                    ]
            else:
                parts = [
                    f"Dạ {prod['product_name']} ({price_unit}) hiện đang tạm hết hàng ạ."
                ]

            if detail_attrs:
                for attr in detail_attrs:
                    val = prod.get(attr, "")
                    if val:
                        parts.append(f"- {ATTRIBUTE_LABELS_VI[attr].capitalize()}: {val}.")
            elif prod.get("published_benefits") and prod["in_stock"]:
                first_clause = str(prod["published_benefits"]).split(";")[0].split(".")[0].strip()
                words = first_clause.split()
                if len(words) > 15:
                    first_clause = " ".join(words[:15]).rstrip(",;:")
                if first_clause:
                    parts.append(f"- Điểm nổi bật: {first_clause}.")

            if asks_pack_spec and prod.get("pack_spec"):
                parts.append(f"- Quy cách thùng: {prod['pack_spec']}.")

            # Ghép kèm 1 chính sách Cấp 1 nếu khách hỏi gộp (ví dụ "Giá DT-YDT70 và phí ship thế nào?")
            _, extra_t1_pols = catalog.match_tier1_instant_policies(message, limit=1)
            hit_ids: list[str] = []
            for ep in extra_t1_pols:
                if ep["topic"] not in ("greeting_intro", "price_overview", "cskh_thanks_bye"):
                    parts.append(f"- {ep['content']}")
                    hit_ids.append(ep["policy_id"])

            if prod["in_stock"]:
                if not detail_attrs:
                    promo_badge = get_product_promo_badge_line([prod], promotions)
                    if promo_badge:
                        parts.append(promo_badge)
                is_pure_attr_fact = bool(detail_attrs) and "price" not in req_attrs
                if not is_pure_attr_fact:
                    parts.append(
                        build_friendly_recipient_and_need_question(
                            [prod], message, known_needs=ctx.get("known_needs")
                        )
                    )
                imgs = build_product_gallery_items(prod, max_images=5)
            else:
                if alts:
                    alt = alts[0]
                    alt_unit = str(alt.get("unit") or "").strip()
                    alt_pu = (
                        format_vnd(alt["price_vnd"])
                        if (alt_unit and normalize_vn(alt_unit) in normalize_vn(alt["product_name"]))
                        else f"{format_vnd(alt['price_vnd'])}/{alt_unit}"
                    )
                    parts.append(
                        f"Em gợi ý 1 sản phẩm tương tự đang còn hàng:\n"
                        f"- {alt['product_name']}: {alt_pu}, còn hàng"
                    )
                parts.append(
                    "Anh/chị muốn đổi sang mẫu này hay để lại SĐT em báo khi hàng về ạ?"
                )
                imgs = build_product_gallery_items(prod, max_images=2)
                for alt in alts:
                    imgs.extend(build_product_gallery_items(alt, max_images=1))

            reply_txt = "\n".join(parts)
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=reply_txt,
                policy_ids=hit_ids,
                referenced_codes=ref_codes[:4],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(session_id=session_id, reply=reply_txt, images=imgs)

    # ==================== NHÁNH CẤP 1B-2: TÌM HIỂU DÒNG SẢN PHẨM CỤ THỂ (ĐẦY ĐỦ LOẠI, GIÁ, ẢNH & HỎI NHU CẦU) ====================
    asks_usage_or_storage_edge = bool(
        re.search(
            r"\b(?:khong co tu lanh|khong tu lanh|cam trai|du lich|mang di|dau giam|tron |an kem|"
            r"co sao khong|co bi |de ngoai|qua dem|bao quan)\b",
            slang_msg,
        )
    )
    if not explicit_codes and not asks_usage_or_storage_edge:
        showcase = match_product_line_showcase(catalog, message, known_needs=ctx.get("known_needs"))
        if showcase is not None:
            sc_prods = [p for c in showcase["codes"] if (p := catalog.get_by_code(c))]
            switched = bool(showcase["line_id"] != ctx.get("active_product_line"))
            ctx["known_needs"] = sanitize_known_needs_for_products(
                ctx.get("known_needs"), sc_prods, switched_line=switched
            )
            ctx["active_product_codes"] = list(showcase["codes"][:4])
            ctx["last_product_codes"] = list(showcase["codes"])
            ctx["last_product_line_codes"] = list(showcase["codes"])
            ctx["active_product_line"] = showcase["line_id"]
            ctx["active_format"] = infer_active_format_for_products(sc_prods)
            sc_reply = showcase["reply"]
            sc_promo_badge = get_product_promo_badge_line(sc_prods, promotions)
            if sc_promo_badge:
                sc_lines = sc_reply.splitlines()
                if len(sc_lines) >= 2 and not sc_lines[-1].lstrip().startswith("-"):
                    sc_lines.insert(-1, sc_promo_badge)
                    sc_reply = "\n".join(sc_lines)
                else:
                    sc_reply = f"{sc_reply}\n{sc_promo_badge}"
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=sc_reply,
                policy_ids=[],
                referenced_codes=showcase["codes"],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(
                session_id=session_id,
                reply=sc_reply,
                images=showcase["images"],
            )

    # ==================== NHÁNH CẤP 1C: CÂU HỎI KHÁCH HAY HỎI THUỘC KHO ƯU TIÊN CẤP 1 ====================
    if not explicit_codes:
        t1_score, t1_policies = catalog.match_tier1_instant_policies(message, limit=2)
        is_consultative = any(h in slang_msg for h in CONSULTATIVE_SHOPPING_HINTS)
        # Nếu khách hỏi gộp giá 1 sản phẩm cụ thể + giao hàng (ví dụ: "sugar-free gift box ... deliver to HCMC") -> Nhường Cấp 2 trả lời đủ cả 2 ý
        mentions_product_anchor = bool(
            re.search(
                r"\b(yen|rong nho|thach|baby joy|hop qua|dtnest|khanest|che yen|sua yen)\b",
                slang_msg,
            )
        )
        asks_price_plus_shipping = (
            mentions_product_anchor
            and "price" in detect_requested_attributes(message)
            and bool(t1_policies)
            and t1_policies[0].get("topic") in ("shipping", "shipping_fee")
            and bool(catalog.search_products(message, limit=1)["matched"])
        )
        if asks_price_plus_shipping:
            return None
        # Nếu khách đang nhờ tư vấn chọn sản phẩm theo đối tượng/nhu cầu (và không phải câu FAQ/CSKH khớp cụm rõ >= 30 điểm) -> Nhường Cấp 2
        if is_consultative and t1_score < 30:
            return None
        if t1_score >= 25 and t1_policies:
            reply_txt = format_policy_reply(t1_policies)
            imgs = build_policy_gallery_items(t1_policies, max_images=6)
            pol_ids = [p["policy_id"] for p in t1_policies]
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=reply_txt,
                policy_ids=pol_ids,
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(session_id=session_id, reply=reply_txt, images=imgs)

    return None


def _build_tier1_payload(
    *,
    session_id: str,
    reply: str,
    images: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "status": "ok",
        "reply": reply,
        "business_state": "CONSULTING",
        "reference_id": None,
        "session_id": session_id,
        "handoff": {
            "requested": False,
            "support_id": None,
            "saved_to_queue": False,
            "staff_notified": False,
        },
        "draft_order": None,
        "images": images,
        "integration_mode": "tier1_instant_brain",
        "brain_tier": "TIER_1_INSTANT",
    }


async def _record_tier1_hit_and_memory(
    *,
    session_id: str,
    user_msg: str,
    bot_reply: str,
    policy_ids: list[str],
    referenced_codes: list[str] | None = None,
    sheets_store: Any,
    storage: Any,
) -> None:
    """Chạy cập nhật lượt hỏi & đồng bộ trí nhớ rút gọn ở nền (non-blocking) để Cấp 1 phản hồi tức thì < 10ms."""
    async def _bg() -> None:
        if policy_ids:
            try:
                await asyncio.to_thread(sheets_store.increment_policy_hits, policy_ids)
            except Exception:
                pass
            if hasattr(storage, "increment_pg_policy_hits"):
                try:
                    await storage.increment_pg_policy_hits(policy_ids)
                except Exception:
                    pass

        if hasattr(storage, "append_compact_n8n_memory"):
            try:
                await storage.append_compact_n8n_memory(
                    session_id=session_id,
                    user_msg=user_msg,
                    bot_reply=bot_reply,
                    referenced_codes=referenced_codes or [],
                )
            except Exception:
                pass

    try:
        asyncio.create_task(_bg())
    except RuntimeError:
        await _bg()
