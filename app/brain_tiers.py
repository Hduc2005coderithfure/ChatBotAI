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
    has_ambiguous_order_quantity,
    is_inappropriate_or_abusive_message,
    is_prompt_injection_attempt,
    is_unrelated_general_query,
)
from app.catalog_lookup import (
    ATTRIBUTE_LABELS_VI,
    CatalogStore,
    build_fractional_pack_reply,
    build_friendly_recipient_and_need_question,
    build_policy_gallery_items,
    build_product_gallery_items,
    detect_fractional_or_split_request,
    detect_requested_attributes,
    extract_needs_from_message,
    format_policy_reply,
    infer_product_line_for_code,
    is_medical_treatment_query,
    is_out_of_scope_policy_query,
    match_product_line_showcase,
    normalize_messenger_slang,
    normalize_vn,
    parse_budget_range,
    resolve_ordinal_reference,
    sanitize_known_needs_for_products,
)
from app.mvp_engine import (
    HANDOFF_DIRECT_PATTERNS,
    ORDER_TRIGGER_PATTERNS,
    _extract_customer_name,
    _extract_item_requests,
    _extract_phone_candidate,
    _extract_shipping_address,
    _has_order_verb_signal,
    format_vnd,
    is_customer_complaint,
)
from app.vision_inspector import detect_expiry_complaint_text

PURE_GREETING_PHRASES = {
    "chao",
    "xin chao",
    "chao shop",
    "chao ad",
    "chao em",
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
    if ctx.get("pending_handoff_reason") or ctx.get("awaiting_expiry_photo") or ctx.get("pending_support_id"):
        return None
    active_draft = await storage.get_active_draft(session_id)
    if active_draft is not None:
        return None

    # 2. Kiểm tra các rào chắn Cấp 3 (Prompt Injection, Ngôn từ không phù hợp, Ngoài phạm vi, Y tế, Hết hạn/Cận date, Khiếu nại, Gặp nhân viên)
    if (
        is_prompt_injection_attempt(message)
        or is_inappropriate_or_abusive_message(message)
        or is_unrelated_general_query(message)
        or has_ambiguous_order_quantity(message)
        or detect_expiry_complaint_text(message)
    ):
        return None
    if is_medical_treatment_query(message):
        return None
    if is_customer_complaint(message) or any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS):
        return None
    if is_out_of_scope_policy_query(message, catalog.policies):
        return None
    if re.search(r"\bDT-\d{8}-[A-Z0-9]{4,8}\b", message, re.IGNORECASE) or any(
        k in norm_msg for k in ("dang toi dau", "kiem tra don hang", "tra cuu don hang")
    ):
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
    if (
        item_err
        or extracted_items
        or valid_phone
        or invalid_phone
        or extracted_name
        or extracted_addr
        or _has_order_verb_signal(message, norm_msg, has_active_draft=False)
        or any(p in norm_msg for p in ("xac nhan dat hang", "chot don"))
    ):
        return None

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
        reply_txt = (
            f"Dạ em chào anh/chị ạ! {greet_pol['content']}"
            if greet_pol
            else "Dạ em chào anh/chị! Em là Trợ lý Siêu thị DT (D&T Group Khánh Hòa), anh/chị cần tư vấn Yến sào, Rong nho hay Hộp quà biếu để em hỗ trợ ngay ạ?"
        )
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
            ctx["last_product_line_codes"] = []

            if prod["in_stock"]:
                parts = [
                    f"Dạ {prod['product_name']} hiện có giá {format_vnd(prod['price_vnd'])}/{prod['unit']}, còn hàng:"
                ]
            else:
                parts = [
                    f"Dạ {prod['product_name']} ({format_vnd(prod['price_vnd'])}/{prod['unit']}) hiện đang tạm hết hàng ạ."
                ]

            attrs_to_show = req_attrs if req_attrs else ["published_benefits", "usage_guide"]
            if set(attrs_to_show).issubset({"price", "in_stock"}):
                if prod.get("published_benefits"):
                    parts.append(f"- Điểm nổi bật: {prod['published_benefits']}.")
            else:
                for attr in attrs_to_show:
                    if attr in ("price", "in_stock"):
                        continue
                    val = prod.get(attr, "")
                    if val:
                        parts.append(f"- {ATTRIBUTE_LABELS_VI[attr].capitalize()}: {val}.")
            if prod.get("pack_spec") and len(" ".join(parts).split()) < 75:
                parts.append(f"- Quy cách thùng: {prod['pack_spec']}.")

            # Ghép kèm 1 chính sách Cấp 1 nếu khách hỏi gộp (ví dụ "Giá DT-YDT70 và phí ship thế nào?")
            _, extra_t1_pols = catalog.match_tier1_instant_policies(message, limit=1)
            hit_ids: list[str] = []
            for ep in extra_t1_pols:
                if ep["topic"] not in ("greeting_intro", "price_overview", "cskh_thanks_bye"):
                    parts.append(f"- {ep['content']}")
                    hit_ids.append(ep["policy_id"])

            if prod["in_stock"]:
                is_pure_attr_fact = bool(req_attrs) and not any(a == "price" for a in req_attrs)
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
                    parts.append(
                        f"Em gợi ý 1 sản phẩm tương tự cùng nhóm {prod['category']} đang còn hàng:\n"
                        f"- {alt['product_name']}: {format_vnd(alt['price_vnd'])}/{alt['unit']}, còn hàng"
                    )
                parts.append(
                    "Anh/chị có muốn chọn sản phẩm này hoặc để lại SĐT nhận thông báo khi hàng về không ạ?"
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
    if not explicit_codes:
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
            await mvp_engine._save_ctx(session_id, ctx)
            await _record_tier1_hit_and_memory(
                session_id=session_id,
                user_msg=message,
                bot_reply=showcase["reply"],
                policy_ids=[],
                referenced_codes=showcase["codes"],
                sheets_store=sheets_store,
                storage=storage,
            )
            return _build_tier1_payload(
                session_id=session_id,
                reply=showcase["reply"],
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
