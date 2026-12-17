"""
Bộ gọi trực tiếp Google Gemini Text API (Direct Gemini Chat Client) dùng làm lớp AI Ngữ cảnh & Ngoại lệ
tự động khi n8n đang tắt/lỗi kết nối hoặc khi câu hỏi thiếu ngữ cảnh / câu hỏi ngoài lề cần suy luận linh hoạt.

Tuân thủ tuyệt đối hợp đồng 10 mục (OFFICIAL_DT_SYSTEM_PROMPT + 7 khối XML đầu vào + JSON đầu ra chuẩn),
kèm hậu kiểm chặt chẽ bằng Python:
- Câu ngoài lề / xã giao (small_talk / off_topic): không truyền <san_pham>, ép referenced_codes=[], images=[],
  giữ nguyên ngữ cảnh sản phẩm cũ trong phiên.
- Đơn nháp (draft_update): mọi giá tiền và tồn kho đều được tính lại từ Products.csv bằng Python,
  tuyệt đối không tin giá do LLM sinh và không thêm hàng hết / mã không tồn tại.
- Chuyển nhân viên (handoff_create): tạo phiếu SUP-... chuẩn trong hàng đợi Support.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx

from app.ai_prompt_spec import (
    OFFICIAL_DT_SYSTEM_PROMPT,
    build_xml_input_blocks,
    sanitize_plain_text_reply,
)
from app.catalog_lookup import (
    PRODUCT_LINE_DEFINITIONS,
    CatalogStore,
    build_policy_gallery_items,
    build_product_gallery_items,
    detect_short_format_reply,
    filter_products_by_format,
    get_line_products,
    infer_active_format_for_products,
    infer_product_line_for_code,
    normalize_messenger_slang,
    normalize_vn,
    sanitize_known_needs_for_products,
)
from app.config import Settings
from app.promotions_engine import extract_voucher_action_from_message, format_promotions_xml_block
from app.vision_inspector import _extract_json_dict, resolve_gemini_generate_content_url

logger = logging.getLogger("chatbot_dt.gemini_chat")

_FAKE_KEY_PREFIXES = ("test", "mock", "dummy", "fake", "your_", "placeholder", "changeme")


def is_live_gemini_key(api_key: str) -> bool:
    """Kiểm tra khóa GEMINI_API_KEY có phải khóa thật (không rỗng và không phải khóa giả lập test)."""
    clean = (api_key or "").strip()
    if len(clean) < 20:
        return False
    low = clean.lower()
    return not any(low.startswith(pref) for pref in _FAKE_KEY_PREFIXES)


def _clean_address_prefix(addr: str | None) -> str | None:
    if not addr:
        return None
    cleaned = re.sub(
        r"^(?:địa chỉ nhận hàng|địa chỉ giao hàng|địa chỉ|nhà mình|của mình|mình|em|anh|chị)\s*(?:của mình\s*)?(?:ở|tại|là|:|-)*\s*[:\-]?\s*",
        "",
        str(addr).strip(),
        flags=re.IGNORECASE,
    ).strip(" ,.-:")
    return cleaned or str(addr).strip()


MAX_PRODUCTS_IN_LLM_PROMPT = 8

# Model chat mặc định và danh sách dự phòng. gemini-2.5-flash / 2.5-flash-lite đã bị Google ngừng cho khóa mới (HTTP 404).
DEFAULT_GEMINI_CHAT_MODEL = "gemini-3.5-flash-lite"
GEMINI_CHAT_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
)


def find_named_product_lines(user_message: str) -> list[str]:
    """Các dòng sản phẩm khách gọi đúng tên (VD "sữa yến", "chè tổ yến"), theo thứ tự ưu tiên của PRODUCT_LINE_DEFINITIONS.

    Khớp theo ranh giới từ. Cụm đã khớp được xóa khỏi câu trước khi xét dòng tiếp theo, để
    "sữa yến cho bé" chỉ ra dòng Sữa yến (không kéo thêm dòng Yến trẻ em qua cụm "yến cho bé"),
    còn "so sánh sữa yến và chè yến" ra đủ 2 dòng.
    """
    remaining = f" {normalize_messenger_slang(user_message)} "
    if not remaining.strip():
        return []
    original = remaining
    found: list[str] = []
    for line_def in PRODUCT_LINE_DEFINITIONS:
        if any(re.search(rf"\b{re.escape(ex)}\b", original) for ex in line_def["exclusions"]):
            continue
        hit = [trig for trig in line_def["triggers"] if re.search(rf"\b{re.escape(trig)}\b", remaining)]
        if not hit:
            continue
        found.append(str(line_def["line_id"]))
        for trig in hit:
            remaining = re.sub(rf"\b{re.escape(trig)}\b", " ", remaining)
    return found


async def prepare_llm_turn_context(
    *,
    session_id: str,
    user_message: str,
    catalog: CatalogStore,
    storage: Any,
    ctx: dict[str, Any],
    active_draft: dict[str, Any] | None,
    domain_kind: str = "in_domain",
    promotions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Chuẩn bị ngữ cảnh đầu vào XML 7 khối + System Prompt dùng chung cho cả Bộ não 2 (Qwen) và Bộ não 3 (Gemini).
    """
    is_off_topic = domain_kind in ("small_talk", "off_topic")
    try:
        history = await storage.get_session_history(session_id)
    except Exception:
        history = []

    active_codes: list[str] = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
    products_for_prompt: list[dict[str, Any]] = []
    policies_for_prompt: list[dict[str, Any]] = []
    min_budget: int | None = None
    max_budget: int | None = None

    if not is_off_topic:
        norm_u = normalize_vn(user_message)
        scored_pols = catalog.search_policies_scored(user_message, limit=3)
        policies_for_prompt = [pol for _, _, pol in scored_pols]
        if re.search(r"\b(?:vo|be|loi|hoan|doi tra|chua|tanh|ngay truoc|48h|48 gio)\b", norm_u):
            ret_pol = next((p for p in catalog.policies if p["policy_id"] == "POL_RET_01"), None)
            if ret_pol and all(x["policy_id"] != "POL_RET_01" for x in policies_for_prompt):
                policies_for_prompt.insert(0, ret_pol)

        is_pure_info_policy = bool(
            scored_pols
            and scored_pols[0][0] >= 40
            and re.search(
                r"\b(?:lich su|nguon goc|hinh thanh|xuat xu|chung nhan|quy trinh|tieu chuan|chinh sach|gioi thieu cong ty|vung nuoi|vung trong)\b",
                norm_u,
            )
            and not re.search(
                r"\b(?:gia|bao nhieu|mua|dat|loai nao|tu van|goi y|them|lay)\b",
                norm_u,
            )
        )

        short_fmt = detect_short_format_reply(user_message)
        active_line = ctx.get("active_product_line")
        if is_pure_info_policy:
            products_for_prompt = []
        elif short_fmt and active_line:
            line_prods = get_line_products(catalog, active_line)
            fmt_prods = filter_products_by_format(line_prods, short_fmt)
            products_for_prompt = fmt_prods if fmt_prods else line_prods[:6]
        else:
            prod_search = catalog.search_products(
                user_message,
                last_session_codes=active_codes,
                limit=6,
                active_product_line=active_line,
                active_format=ctx.get("active_format"),
            )
            min_budget = prod_search.get("min_budget")
            max_budget = prod_search.get("max_budget")
            seen_p: set[str] = set()
            # Khách gọi đúng tên dòng sản phẩm (VD "sữa yến cho bé") -> chỉ đưa đủ mọi quy cách của (các) dòng đó,
            # giống Bộ não 1, để AI không bỏ sót (VD thiếu Khay 4 hũ) hay lẫn sang dòng khác khách không hỏi.
            named_lines = find_named_product_lines(user_message)
            for line_id in named_lines:
                for p in get_line_products(catalog, line_id):
                    if p["product_code"] not in seen_p:
                        products_for_prompt.append(p)
                        seen_p.add(p["product_code"])
            for p in [] if named_lines else prod_search.get("matched") or []:
                if len(products_for_prompt) >= MAX_PRODUCTS_IN_LLM_PROMPT:
                    break
                if p["product_code"] not in seen_p:
                    products_for_prompt.append(p)
                    seen_p.add(p["product_code"])

            keep_active_in_prompt = not prod_search.get("excluded_yen") and not re.search(
                r"\b(?:kieng ngot|it ngot|khong duong|thach)\b",
                norm_u,
            )
            if keep_active_in_prompt:
                for c in active_codes[:3]:
                    p = catalog.get_by_code(c)
                    if p and p["product_code"] not in seen_p:
                        products_for_prompt.append(p)
                        seen_p.add(p["product_code"])

    promotions_xml = "" if is_off_topic else format_promotions_xml_block(promotions)
    xml_input = build_xml_input_blocks(
        user_message=user_message,
        history=[] if is_off_topic else history,
        session_context=None if is_off_topic else ctx,
        products=products_for_prompt,
        policies=policies_for_prompt,
        promotions_xml=promotions_xml,
        min_budget_vnd=min_budget,
        max_budget_vnd=max_budget,
        draft_order=None if is_off_topic else active_draft,
    )

    effective_system_prompt = OFFICIAL_DT_SYSTEM_PROMPT
    if is_off_topic:
        effective_system_prompt += (
            "\n\n# LƯU Ý RIÊNG CHO LƯỢT NÀY (NGOÀI PHẠM VI / XÃ GIAO)\n"
            "- Tin nhắn này là lời xã giao, đùa vui hoặc hỏi sản phẩm không thuộc Siêu thị DT.\n"
            "- Hãy đáp lại thật tự nhiên, thân thiện, dí dỏm duyên dáng trong 1–2 câu siêu gọn (dưới 40 từ, tối đa 1 emoji), "
            "nêu rõ em chỉ hỗ trợ mua sắm tại Siêu thị DT (yến sào chưng sẵn, chè tổ yến, rong nho Khánh Hòa).\n"
            "- BẮT BUỘC trả về intent=\"consult\", referenced_codes=[], referenced_policy_ids=[], draft_proposal=null, handoff_reason=null. "
            "TUYỆT ĐỐI không gợi ý danh sách sản phẩm yến cụ thể ở lượt này."
        )

    return {
        "is_off_topic": is_off_topic,
        "active_codes": active_codes,
        "products_for_prompt": products_for_prompt,
        "policies_for_prompt": policies_for_prompt,
        "promotions_xml": promotions_xml,
        "xml_input": xml_input,
        "system_prompt": effective_system_prompt,
    }


async def apply_validated_llm_output(
    *,
    parsed: dict[str, Any] | None,
    prepared: dict[str, Any],
    session_id: str,
    user_message: str,
    catalog: CatalogStore,
    mvp_engine: Any,
    ctx: dict[str, Any],
    active_draft: dict[str, Any] | None,
    integration_mode: str,
) -> dict[str, Any] | None:
    """
    Hậu kiểm chặt chẽ JSON đầu ra của LLM (Qwen hoặc Gemini):
    - Khoá 0 sản phẩm / 0 ảnh cho câu ngoài lề.
    - Tính lại 100% giá tiền đơn nháp từ Products.csv.
    - Tự khôi phục referenced_codes & khóa active_product_line.
    """
    if not parsed or not str(parsed.get("reply") or "").strip():
        return None

    reply = sanitize_plain_text_reply(str(parsed.get("reply") or ""))
    if not reply:
        return None

    intent = str(parsed.get("intent") or "consult").strip().lower()
    if intent not in ("consult", "draft_update", "handoff_create"):
        intent = "consult"

    is_off_topic = bool(prepared.get("is_off_topic"))
    active_codes: list[str] = list(prepared.get("active_codes") or [])
    products_for_prompt: list[dict[str, Any]] = list(prepared.get("products_for_prompt") or [])

    # 1. Rào chắn tuyệt đối cho câu ngoài lề / xã giao: 0 sản phẩm, 0 ảnh, giữ nguyên ngữ cảnh cũ
    if is_off_topic:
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
            "draft_order": active_draft,
            "images": [],
            "integration_mode": integration_mode,
        }

    # 2. Nhánh chuyển nhân viên (handoff_create)
    if intent == "handoff_create":
        reason = str(parsed.get("handoff_reason") or user_message).strip()
        norm_u = normalize_vn(user_message)
        is_comp = bool(
            re.search(r"\b(?:vo|be|loi|chua|tanh|khieu nai|buc xuc|khong duoc|hong)\b", norm_u)
        )
        sup_id, staff_notified, curr_draft = await mvp_engine._create_support_ticket(
            session_id=session_id,
            reason=f"Khiếu nại khách hàng: {reason}" if is_comp else reason,
            contact_phone=None,
            trigger_type="COMPLAINT" if is_comp else "USER_REQUEST",
        )
        ctx["pending_handoff_reason"] = None
        ctx["complaint_repeat_count"] = 0
        await mvp_engine._save_ctx(session_id, ctx)
        if sup_id not in reply:
            reply = f"{reply}\n- Mã yêu cầu hỗ trợ: {sup_id}"
        return {
            "status": "ok",
            "reply": reply,
            "business_state": "HANDOFF_SAVED",
            "reference_id": sup_id,
            "session_id": session_id,
            "handoff": {
                "requested": True,
                "support_id": sup_id,
                "saved_to_queue": True,
                "staff_notified": staff_notified,
            },
            "draft_order": curr_draft,
            "images": [],
            "integration_mode": integration_mode,
        }

    # 3. Nhánh cập nhật đơn nháp (draft_update) — tính giá 100% từ Products.csv
    if intent == "draft_update" and isinstance(parsed.get("draft_proposal"), dict):
        prop = parsed["draft_proposal"]
        raw_items = prop.get("items") if isinstance(prop.get("items"), list) else []
        explicit_in_msg = set(catalog.extract_explicit_codes(user_message))
        existing_draft_codes = (
            {str(it.get("product_code") or "").upper() for it in (active_draft.get("items") or [])}
            if isinstance(active_draft, dict)
            else set()
        )
        validated_items: list[tuple[dict[str, Any], int]] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("product_code") or "").strip().upper()
            try:
                qty = int(it.get("qty") or 0)
            except (TypeError, ValueError):
                qty = 0
            prod = catalog.get_by_code(code)
            if not (prod and prod.get("in_stock") and qty >= 1):
                continue
            if explicit_in_msg and code not in explicit_in_msg and code not in existing_draft_codes:
                continue
            validated_items.append((prod, qty))

        prop_name = str(prop.get("customer_name") or "").strip() or None
        prop_phone_raw = str(prop.get("customer_phone") or "").strip() or None
        valid_phone: str | None = None
        invalid_phone: str | None = None
        if prop_phone_raw:
            digits = re.sub(r"[\s.\-]", "", prop_phone_raw)
            if re.fullmatch(r"0\d{9}", digits):
                valid_phone = digits
            else:
                invalid_phone = prop_phone_raw
        prop_addr = _clean_address_prefix(prop.get("shipping_address"))
        promos_list = (
            mvp_engine.sheets_store.load_promotions()
            if hasattr(mvp_engine, "sheets_store") and hasattr(mvp_engine.sheets_store, "load_promotions")
            else []
        )
        v_action = extract_voucher_action_from_message(user_message, promos_list)

        if validated_items or prop_name or valid_phone or invalid_phone or prop_addr or v_action[0] or v_action[1]:
            draft_res = await mvp_engine._update_order_draft_from_chat(
                session_id=session_id,
                catalog=catalog,
                existing_draft=active_draft,
                extracted_items=validated_items,
                item_error=None,
                extracted_name=prop_name,
                valid_phone=valid_phone,
                invalid_phone=invalid_phone,
                extracted_addr=prop_addr,
                replace_items=bool(validated_items),
                ask_freeship=False,
                voucher_action=v_action,
                raw_message=user_message,
            )
            saved_d = draft_res.get("draft_order") or {}
            if not invalid_phone and not saved_d.get("awaiting_profile_confirmation"):
                promo_sum = saved_d.get("promotion_summary")
                merged_reply = reply
                if promo_sum and promo_sum.lower() not in merged_reply.lower():
                    merged_reply = f"{merged_reply}\n- Ưu đãi áp dụng: {promo_sum}"
                draft_res["reply"] = merged_reply
            draft_res["integration_mode"] = integration_mode
            return draft_res

    # 4. Nhánh tư vấn / hỏi đáp thông thường (consult)
    raw_codes = parsed.get("referenced_codes") if isinstance(parsed.get("referenced_codes"), list) else []
    raw_pids = (
        parsed.get("referenced_policy_ids")
        if isinstance(parsed.get("referenced_policy_ids"), list)
        else []
    )
    valid_prods: list[dict[str, Any]] = []
    seen_rc: set[str] = set()
    for rc in raw_codes:
        c = str(rc or "").strip().upper()
        p = catalog.get_by_code(c)
        if p and c not in seen_rc:
            valid_prods.append(p)
            seen_rc.add(c)

    if not valid_prods and products_for_prompt and not raw_pids:
        norm_rep_check = normalize_vn(reply)
        for p in products_for_prompt:
            price_dot = f"{int(p.get('price_vnd') or 0):,}".replace(",", ".")
            norm_name = p.get("_norm_name") or normalize_vn(p.get("product_name", ""))
            matched_by_price = bool(price_dot and price_dot in reply)
            matched_by_name = bool(norm_name and len(norm_name) >= 10 and norm_name in norm_rep_check)
            if (matched_by_price or matched_by_name) and p["product_code"] not in seen_rc:
                valid_prods.append(p)
                seen_rc.add(p["product_code"])

    norm_u = normalize_vn(user_message)
    asks_photo = bool(re.search(r"\b(?:gui hinh|xem hinh|gui anh|xem anh|hinh anh)\b", norm_u))
    if asks_photo and not valid_prods and active_codes:
        for c in active_codes[:2]:
            p = catalog.get_by_code(c)
            if p:
                valid_prods.append(p)

    response_images: list[dict[str, str]] = []
    if valid_prods:
        new_line = infer_product_line_for_code(valid_prods[0]["product_code"])
        switched = bool(new_line and new_line != ctx.get("active_product_line"))
        ctx["known_needs"] = sanitize_known_needs_for_products(
            ctx.get("known_needs"), valid_prods[:3], switched_line=switched
        )
        ctx["active_product_codes"] = [p["product_code"] for p in valid_prods[:3]]
        ctx["last_product_codes"] = [p["product_code"] for p in valid_prods[:3]]
        if new_line:
            ctx["active_product_line"] = new_line
        inferred_fmt = infer_active_format_for_products(valid_prods[:3])
        if inferred_fmt:
            ctx["active_format"] = inferred_fmt
        max_per_prod = 2 if (len(valid_prods) == 1 or asks_photo) else 1
        for p in valid_prods[:4]:
            response_images.extend(build_product_gallery_items(p, max_images=max_per_prod))
    else:
        ref_pols = [
            pol
            for pid in raw_pids
            for pol in catalog.policies
            if pol["policy_id"] == str(pid).strip()
        ]
        if ref_pols:
            response_images = build_policy_gallery_items(ref_pols, max_images=4)

    norm_rep = normalize_vn(reply)
    b_state = "CONSULTING"
    if any(
        k in norm_rep
        for k in (
            "bo phan kho ky thuat",
            "chuyen nhan vien",
            "chuyen sang nhan vien",
            "chuyen phong kinh doanh",
            "dong y de em chuyen",
            "muon em chuyen nhan vien",
        )
    ):
        ctx["pending_handoff_reason"] = user_message
        b_state = (
            "CONSULT_MISSING_FIELD"
            if any(
                k in norm_rep
                for k in (
                    "chua co thong tin",
                    "chua ghi ro",
                    "chua cong bo",
                    "bo phan kho ky thuat",
                    "chua co tren thong tin cong bo",
                )
            )
            else "CONSULT_SUGGEST_HANDOFF"
        )
    if "48 gio" in norm_rep and any(k in norm_u for k in ("ngay truoc", "tuan truoc", "qua han", "qua 48")):
        ctx["complaint_repeat_count"] = int(ctx.get("complaint_repeat_count") or 0) + 1

    await mvp_engine._save_ctx(session_id, ctx)
    return {
        "status": "ok",
        "reply": reply,
        "business_state": b_state,
        "reference_id": None,
        "session_id": session_id,
        "handoff": {
            "requested": False,
            "support_id": None,
            "saved_to_queue": False,
            "staff_notified": False,
        },
        "draft_order": active_draft,
        "images": response_images[:6],
        "integration_mode": integration_mode,
    }


class DirectGeminiChatClient:
    """Client gọi trực tiếp Google Gemini REST API cho các lượt tư vấn ngữ cảnh / ngoài lề / khiếu nại."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._injected_client = http_client
        self._preferred_working_model: str | None = None
        # Model Google báo 404 (đã ngừng/không tồn tại) -> bỏ qua suốt vòng đời tiến trình, khỏi tốn thêm 1 lượt gọi mỗi câu
        self._retired_models: set[str] = set()
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(
                timeout=float(settings.GEMINI_CHAT_TIMEOUT_SECONDS or 15.0),
                connect=4.0,
            )
        )

    async def close(self) -> None:
        if self._injected_client is None:
            await self._client.aclose()

    @property
    def is_available(self) -> bool:
        if not self.settings.GEMINI_DIRECT_FALLBACK_ENABLED:
            return False
        if self._injected_client is not None:
            return bool((self.settings.GEMINI_API_KEY or "").strip())
        return is_live_gemini_key(self.settings.GEMINI_API_KEY)

    async def _call_gemini_json(
        self,
        *,
        system_prompt: str,
        user_xml_prompt: str,
    ) -> dict[str, Any] | None:
        clean_key = (self.settings.GEMINI_API_KEY or "").strip()
        if not clean_key:
            return None

        primary_model = (self.settings.GEMINI_CHAT_MODEL or DEFAULT_GEMINI_CHAT_MODEL).strip()
        ordered_candidates: list[str] = []
        if self._preferred_working_model:
            ordered_candidates.append(self._preferred_working_model)
        ordered_candidates.append(primary_model)
        ordered_candidates.extend(GEMINI_CHAT_FALLBACK_MODELS)
        candidate_models = [m for m in dict.fromkeys(ordered_candidates) if m not in self._retired_models]
        if not candidate_models:
            candidate_models = [primary_model]
        headers = {
            "x-goog-api-key": clean_key,
            "Content-Type": "application/json",
        }
        req_body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_xml_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 900,
                "responseMimeType": "application/json",
            },
        }

        resp: httpx.Response | None = None
        timeout_budget = float(self.settings.GEMINI_CHAT_TIMEOUT_SECONDS or 15.0)
        try:
            for idx, cand_m in enumerate(candidate_models):
                cand_url = resolve_gemini_generate_content_url(cand_m, use_vertex_express=False)
                resp = await asyncio.wait_for(
                    self._client.post(cand_url, headers=headers, json=req_body),
                    timeout=timeout_budget,
                )
                if resp.status_code == 200:
                    self._preferred_working_model = cand_m
                    break
                if resp.status_code == 404:
                    self._retired_models.add(cand_m)
                    logger.warning("Gemini model %s không dùng được (HTTP 404) -> thử model dự phòng", cand_m)
                if resp.status_code not in (404, 429, 503) or idx == len(candidate_models) - 1:
                    break

            if resp is not None and resp.status_code in (401, 403) and clean_key.startswith("AQ."):
                v_url = resolve_gemini_generate_content_url(primary_model, use_vertex_express=True)
                v_resp = await asyncio.wait_for(
                    self._client.post(v_url, headers=headers, json=req_body),
                    timeout=timeout_budget,
                )
                if v_resp.status_code == 200:
                    resp = v_resp
        except Exception as exc:
            logger.warning("Direct Gemini Chat API lỗi kết nối/timeout: %s", type(exc).__name__)
            return None

        if resp is None or resp.status_code != 200:
            logger.warning(
                "Direct Gemini Chat API trả mã lỗi HTTP %s",
                resp.status_code if resp is not None else "None",
            )
            return None

        try:
            data = resp.json()
            candidates = data.get("candidates") or []
            parts = (((candidates[0] if candidates else {}).get("content") or {}).get("parts")) or []
            answer_parts = [
                str(p.get("text") or "")
                for p in parts
                if isinstance(p, dict) and not p.get("thought")
            ]
            raw_text = (
                "\n".join(answer_parts)
                if answer_parts
                else "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
            )
            return _extract_json_dict(raw_text)
        except Exception as exc:
            logger.warning("Direct Gemini Chat API lỗi đọc JSON: %s", exc)
            return None

    async def generate_chat_turn(
        self,
        *,
        session_id: str,
        user_message: str,
        catalog: CatalogStore,
        storage: Any,
        mvp_engine: Any,
        ctx: dict[str, Any],
        active_draft: dict[str, Any] | None,
        domain_kind: str = "in_domain",
    ) -> dict[str, Any] | None:
        """
        Gọi trực tiếp Bộ não 3 (Google Gemini API) để xử lý câu hỏi phức tạp / đa điều kiện / lên đơn nháp / khiếu nại,
        sau đó hậu kiểm và áp dụng kết quả an toàn. Trả về None nếu gọi API thất bại.
        """
        if not self.is_available:
            return None

        promos_for_turn = (
            mvp_engine.sheets_store.load_promotions()
            if hasattr(mvp_engine, "sheets_store") and hasattr(mvp_engine.sheets_store, "load_promotions")
            else []
        )
        prepared = await prepare_llm_turn_context(
            session_id=session_id,
            user_message=user_message,
            catalog=catalog,
            storage=storage,
            ctx=ctx,
            active_draft=active_draft,
            domain_kind=domain_kind,
            promotions=promos_for_turn,
        )
        parsed = await self._call_gemini_json(
            system_prompt=prepared["system_prompt"],
            user_xml_prompt=prepared["xml_input"],
        )
        return await apply_validated_llm_output(
            parsed=parsed,
            prepared=prepared,
            session_id=session_id,
            user_message=user_message,
            catalog=catalog,
            mvp_engine=mvp_engine,
            ctx=ctx,
            active_draft=active_draft,
            integration_mode="gemini_direct_api",
        )
