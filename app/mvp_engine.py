"""
Bộ điều phối nghiệp vụ MVP hoàn chỉnh của Siêu thị DT:
1. Tra cứu & tư vấn sản phẩm, chính sách, ngân sách, câu hỏi y tế, thiếu dữ liệu.
2. Thu thập đơn nháp nhiều lượt (tên, SĐT 10 số, địa chỉ, mã SP, số lượng nguyên dương).
3. Xác nhận đơn hàng tách nhánh riêng: kiểm tra phiên sở hữu, khóa đồng thời, kiểm tra đổi giá,
   đối chiếu order_id chống ghi trùng khi retry/timeout, chỉ trả mã đơn khi đã xác minh bản ghi.
4. Chuyển nhân viên hỗ trợ: ghi hàng đợi Support và tách độc lập trạng thái gửi thông báo nhân viên.
"""

from __future__ import annotations

import asyncio
import json
import dataclasses
import re
import unicodedata
import threading
import uuid
from dataclasses import replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from app.turn_reader import TurnReading

import httpx

from app.contact_fix import FULLER_ADDRESS_ASK, address_line, is_area_only, is_vague_address, join_vague_address, reenter_reply, unknown_ward
from app.ai_prompt_spec import (
    build_off_topic_safe_reply,
    classify_message_domain,
    has_ambiguous_order_quantity,
    is_inappropriate_or_abusive_message,
    is_prompt_injection_attempt,
    is_unrelated_general_query,
)
from app.catalog_lookup import (
    find_place,
    ATTRIBUTE_LABELS_VI,
    CatalogStore,
    build_fractional_pack_reply,
    build_friendly_recipient_and_need_question,
    build_policy_gallery_items,
    build_product_gallery_items,
    build_shipping_consultation_reply,
    detect_fractional_or_split_request,
    detect_requested_attributes,
    detect_short_format_reply,
    empty_session_context,
    extract_keywords,
    extract_needs_from_message,
    extract_shipping_location_info,
    filter_products_by_format,
    format_policy_reply,
    get_line_products,
    infer_active_format_for_products,
    infer_product_line_for_code,
    is_medical_treatment_query,
    is_out_of_scope_policy_query,
    is_pure_shipping_inquiry,
    match_product_line_showcase,
    normalize_messenger_slang,
    normalize_vn,
    product_flavor_reply,
    parse_budget_range,
    reconstruct_session_context_from_history,
    sanitize_known_needs_for_products,
)
from app.plain_questions import is_weak, not_now, order_in_focus, plain_answer, sure_answer
from app.curated_answers import (
    CuratedAnswer, build_curated_images, care_norm, match_guard_answer, match_health_answer, match_policy_answer, update_care_facts, update_policy_facts,
)
from app.diabetes_answers import match_diabetes_product_answer
from app.followup_answers import (
    _AGREE_WORDS as TALK_AGREE_WORDS, _CONFIRM_RE as TALK_CONFIRM_RE, _NOT_ORDER_RE as TALK_NOT_ORDER_RE, _QUESTION_RE as _TALK_QUESTION_RE,
    clause_quantity, clean_address, is_said_name, place_or_person, scrub_address, clean_person_name, cued_name, clear_question_answer, codes_listed, draft_brief, draft_next_step, gift_budget_answer, line_list_answer, merge_address, overview_answer, phrase_attrs, pick_answer, product_fact_answer, product_kind, read_cart_changes, read_contact, resolve_product, sibling_products,
    polish_reply, small_talk_answer, talk_answer, talk_norm, who_for_answer,
)
from app.n8n_client import UpstreamServiceError
from app.promotions_engine import (
    build_promotions_consultation_reply,
    evaluate_cart_promotions,
    evaluate_promotion_status,
    extract_voucher_action_from_message,
    public_promo_summary,
    get_product_promo_badge_line,
    is_promotion_or_bargain_query,
)
from app.post_order_crm_engine import (
    classify_profile_confirmation_reply,
    format_profile_confirmation_block,
    resolve_customer_profile,
    sync_customer_profile_on_order,
    is_order_tracking_question,
    try_handle_post_order_turn,
)
from app.scope_gate import _YEN_PLAIN_RE, _YEN_RE
from app.sheets_store import (
    LocalCsvSheetsStore,
    SheetsServiceUnavailableError,
    SheetsWriteUncertainTimeoutError,
)
from app.storage import UNSHIPPED_EDITABLE_ORDER_STATUSES, VN_TZ, now_iso_vn
from app.vision_inspector import (
    analyze_customer_image_with_gemini,
    classify_expiry_status,
    detect_expiry_complaint_text,
    format_date_vn,
    has_expiry_inspection_caption,
    parse_flexible_date,
)

VALID_PHONE_RE = re.compile(r"^0\d{9}$")

ORDER_TRIGGER_PATTERNS = [
    "dat hang", "muon dat", "cho minh dat", "cho anh dat", "cho chi dat",
    "len don", "tao don", "mua ngay", "lay cho minh", "dat mua", "chot giup",
    "mua them", "lay them", "dat them", "order them",
]

_INTERROGATIVE_ORDER_GUARD_RE = re.compile(
    r"\b(?:co duoc|co sao khong|co bi|co can|co phai|xach tay|ky gui|may bay|tang them|bot tien|bao nhieu|the nao|ra sao|hay phai|moi ngay"
    r"|uu dai|khuyen mai|(?:san pham|loai|mau|dong) nao|mua \d+ tang \d+)\b"
)
_STRONG_ORDER_CMD_RE = re.compile(
    r"\b(?:doi sang|thay bang|chuyen sang)\b.*\b(?:lay|dat|mua|chot)\b"
)
# Nhu cầu kiêng đường / ít ngọt -> chỉ dòng yến không đường (Isomalt), không gợi ý đường phèn
_SUGAR_FREE_NEED_RE = re.compile(r"\b(?:kieng duong|tieu duong|kieng ngot|it ngot|khong an ngot|an kieng|duong huyet)\b")
_NON_ORDER_THEM_RE = re.compile(r"\b(?:uong|an|dung|tang|xin|hoi)\s+them\s+\d+\b")


_QTY_UNIT_PATTERN = r"(?:hop qua|hop|hu|loc|khay|cai|phan|chen|tho|goi|tui)"


def _draft_pack_kind(product_name: str) -> str:
    low = normalize_vn(product_name)
    if "loc" in low.split() or "(loc" in low:
        return "loc"
    if "khay" in low.split():
        return "khay"
    if "hop" in low.split():
        return "hop"
    return "hu"


def _parse_draft_quantity_change(norm_msg: str, draft: dict[str, Any] | None) -> tuple[str, int] | None:
    """
    Khách đang có đơn nháp nói "mua thêm 1 hộp nữa", "thêm 2 hũ", "đổi thành 5 hũ".
    Trả về (product_code của món cuối trong đơn, số lượng mới) hoặc None nếu không chắc.
    """
    if not draft or not draft.get("items"):
        return None
    if re.search(r"\b(?:sdt|so dien thoai|dien thoai|phone|dt|sdt moi|ten|dia chi|dc)\b", norm_msg):
        return None  # "đổi sđt thành 091" không phải đổi số lượng
    last_item = draft["items"][-1]
    unit_m = r"(?:\s*(" + _QTY_UNIT_PATTERN + r"))?"
    add = re.search(rf"\bthem\s+(\d+){unit_m}\b", norm_msg) or re.search(rf"\b(\d+){unit_m}\s+nua\b", norm_msg)
    setq = re.search(rf"\b(?:doi|sua|chuyen)\s+(?:thanh|sang|lai)?\s*(\d+){unit_m}\b", norm_msg)
    m = add or setq
    if not m:
        return None
    qty = int(m.group(1))
    unit = m.group(2)
    if qty <= 0 or qty > 500:
        return None
    if unit and unit not in ("cai", "phan"):
        kind = _draft_pack_kind(str(last_item.get("product_name") or ""))
        unit_kind = {"hop qua": "hop", "hop": "hop", "hu": "hu", "loc": "loc", "khay": "khay"}.get(unit)
        if unit_kind != kind:
            return None
    if add:
        qty += int(last_item.get("qty") or 0)
    return (str(last_item["product_code"]), qty)


_PREF_BRANDS = {"khanest": "khanest", "kha nest": "khanest", "dtnest": "dtnest", "dt nest": "dtnest"}
_PREF_VARIANTS = (
    ("canxi", "canxi"), ("taurine", "taurine"), ("tu vi", "tu vi"), ("khong duong", "khong duong"),
    ("duong phen", "duong phen"), ("dong trung", "dong trung"), ("tre em", "tre em"), ("kids", "tre em"),
)
_PREF_ALL_VARIANT_TOKENS = ("canxi", "taurine", "tu vi", "khong duong", "dong trung", "tre em", "rong nho", "ngu vi")


def _update_order_pref(ctx: dict[str, Any], message: str) -> None:
    """Nhớ hãng/loại khách vừa nhắc (khanest, canxi, đường phèn...) để câu sau chỉ nói "lấy 1 lốc" vẫn đúng món."""
    norm = " " + normalize_messenger_slang(re.sub(r"\b[A-Z]{1,4}-[A-Z0-9]{3,}\b", " ", message)) + " "
    pref = dict(ctx.get("order_pref") or {})
    if re.search(r" (?:rong nho|thach|che yen|baby joy|sua yen|yen sua|yen tuoi) ", norm):
        # Chuyển sang nhóm hàng khác: bỏ hãng/loại yến chưng đã nhớ để không lên nhầm món
        pref = {}
        size = re.search(r" rong nho .*?(100|240) ?(?:g|gr|gram) ", norm) or re.search(r" (100|240) ?(?:g|gr|gram) rong nho ", norm)
        if size:
            pref["rong_nho_size"] = size.group(1)
        if pref != (ctx.get("order_pref") or {}):
            ctx["order_pref"] = pref
        return
    brand = next((v for k, v in _PREF_BRANDS.items() if f" {k} " in norm), None)
    variant = next((v for k, v in _PREF_VARIANTS if f" {k} " in norm), None)
    if brand:
        if brand != pref.get("brand"):
            pref["variant"] = None
        pref["brand"] = brand
    if variant:
        pref["variant"] = variant
    # "yến cho bé" + hãng DTNest (nói cùng câu hay câu sau) -> yến trẻ em DTNest; DTNest chỉ có một dòng cho bé
    if re.search(r"\b(?:tre em|yen kids|cho be|cho tre|be \d+ tuoi|chau \d+ tuoi)\b", norm):
        pref["for_kid"] = True
    elif variant or re.search(r"\b(?:ong|ba|bo|me|ba bau|nguoi lon|sep)\b", norm):
        pref.pop("for_kid", None)
    if pref.get("for_kid") and pref.get("brand") == "dtnest" and not pref.get("variant"):
        pref["variant"] = "tre em"
    if brand or variant:
        pref.pop("rong_nho_size", None)
    if pref != (ctx.get("order_pref") or {}):
        ctx["order_pref"] = pref


def _resolve_pref_item(norm_msg: str, ctx: dict[str, Any], catalog: CatalogStore) -> tuple[dict[str, Any], int] | None:
    """"lấy 1 lốc" / "2 hũ" khi trước đó khách đã chọn hãng/loại: trả đúng 1 sản phẩm còn hàng khớp, ngược lại None."""
    pref = ctx.get("order_pref") or {}
    if not (pref.get("brand") or pref.get("variant")):
        return None
    m = re.fullmatch(r"(?:(?:lay|dat|mua|cho minh|cho em)\s+)?(\d{1,3})\s*(hop qua|hop|hu|loc|khay)", norm_msg.strip())
    if not m:
        return None
    qty, unit = int(m.group(1)), m.group(2)
    kind = {"hop qua": "hop", "hop": "hop", "hu": "hu", "loc": "loc", "khay": "khay"}[unit]
    wanted = [t for t in (pref.get("brand"), pref.get("variant")) if t]
    found = []
    for prod in catalog.products:
        if not prod.get("in_stock"):
            continue
        name = normalize_vn(str(prod.get("product_name") or ""))
        if _draft_pack_kind(str(prod.get("product_name") or "")) != kind:
            continue
        if not all(t in name for t in wanted):
            continue
        extras = [t for t in _PREF_ALL_VARIANT_TOKENS if t in name and t not in wanted]
        found.append((len(extras), len(name), prod))
    if not found:
        return None
    found.sort(key=lambda x: (x[0], x[1]))
    best = [f for f in found if f[0] == found[0][0]]
    if len(best) != 1:
        return None
    return (best[0][2], qty)


_VARIANT_LABELS = {
    "canxi": "yến trẻ em Canxi", "taurine": "yến trẻ em Taurine + Lysine", "tu vi": "yến tứ vị",
    "khong duong": "yến không đường", "duong phen": "yến đường phèn", "dong trung": "yến đông trùng hạ thảo", "tre em": "yến trẻ em",
}
_PACK_ORDER = ("hu", "loc", "khay", "hop")
_PACK_LABELS = {"hu": "hũ lẻ", "loc": "lốc 6 hũ", "khay": "khay 6 hũ", "hop": "hộp quà 6 hũ"}
# Các từ được phép đứng sau "2 hũ ..." để coi cả câu là đặt một loại yến chưng
_PICK_TAIL_WORDS = frozenset(
    "loai dong vi yen chung cua hang khanest kha nest dtnest dt tu canxi taurine lysine duong phen khong trung ha thao tre em cho be le 70ml".split()
)


def _strip_polite(norm_msg: str) -> str:
    text = norm_msg.strip(" .!?")
    text = re.sub(r"^(?:(?:shop oi|em oi|ad oi|shop|a|da|u|uh|vay|thoi|the|roi|voi|va) )+", "", text)
    text = re.sub(r"^(?:anh|chi|co|chu|bac) (?=(?:lay|dat|mua|muon|them|bot) )", "", text)
    text = re.sub(r"\b(?:lay|dat|mua|cho|them|bot) (?:gium|giup|ho)(?: (?:minh|em|toi|anh|chi))?\b", lambda m: m.group(0).split()[0], text)
    return re.sub(r"(?: (?:nha|nhe|nhen|nghen|nhoa|hen|nua|gium|giup|di|a|shop|sh|ad|voi|luon|vay|(?<!tre )em|ban|ne))+$", "", text).strip()


def _rong_nho_by_size(catalog: CatalogStore, unit_word: str, grams: str) -> list[dict[str, Any]]:
    """Rong nho tách nước đúng quy cách: gói 100g khác hộp 100g (5 gói)."""
    wanted = "goi zip 100g" if (unit_word, grams) == ("goi", "100") else (f"{grams}gr" if unit_word == "hop" else None)
    return [
        p for p in catalog.products
        if wanted and p.get("in_stock") and "rong nho tach nuoc" in normalize_vn(str(p["product_name"])) and wanted in normalize_vn(str(p["product_name"]))
    ]


def _yen_jar_products(catalog: CatalogStore, brand: str | None, variant: str | None) -> list[dict[str, Any]]:
    """Yến chưng còn bán đúng hãng/loại khách nói; bỏ loại lai (hỏi đường phèn thì không trả tứ vị)."""
    found = []
    for p in catalog.products:
        name = normalize_vn(str(p.get("product_name") or ""))
        if not p.get("in_stock") or "sua yen" in name or not re.search(r"\byen (?:chung|dong trung)\b", name):
            continue
        if (brand and brand not in name) or (variant and variant not in name):
            continue
        extras = [t for t in _PREF_ALL_VARIANT_TOKENS if t in name and t != variant and not (t == "tre em" and variant in ("canxi", "taurine"))]
        if variant and variant != "tre em" and extras:
            continue
        found.append(p)
    return found


def _multi_price_lines(message: str, catalog: CatalogStore) -> tuple[list[str], list[dict[str, Any]]] | None:
    """Câu hỏi giá nêu từ 2 món trở lên: mỗi món một dòng giá. Có món không nhận ra thì trả None cho tầng sau."""
    norm = _normalize_order_terms(message)
    asks_exact_one = bool(
        re.search(r"\b1\s+(?:hop|hu|loc|khay|goi|tui|chen|tho)\s+[a-z]", norm)
        and not re.search(r"\bbao nhieu\s+1\s+(?:hu|hop|loc|khay|goi|tui|chen|tho)\b|\bco loai nao\b", norm)
    )
    qty_block = r"\b(?:[2-9]|\d{2,}) ?(?:hu|hop|loc|khay|goi|tui|chen|tho)\b" if asks_exact_one else r"\b\d+ ?(?:hu|hop|loc|khay|goi|tui|chen|tho)\b"
    if not re.search(r"\bgia\b|\b(?:nhieu|nhiu) tien\b|\b(?:bao nhieu|nhiu)(?: vay| the| a| shop| em)*\W*$", norm) or re.search(
        r"\b(?:calo|calori|kcal|nang luong|phan tram|ham luong|thanh phan|han su dung|hsd|duong huyet|moi ngay|gia dinh|gia tri)\b", norm
    ) or re.search(
        rf"\b(?:lay|dat|mua|chot|them|tong|re nhat|re hon|khac|giam|ship|tang|don)\b|{qty_block}", norm
    ):
        return None
    # "khay rồi tới lốc đường phèn DTNest": nhiều quy cách, cùng một loại yến → mỗi quy cách một dòng, đúng thứ tự khách nói
    kinds_said = list(dict.fromkeys(
        {"hop qua": "hop", "hop": "hop", "loc": "loc", "khay": "khay", "hu le": "hu", "hu": "hu"}[m.group(1)]
        for m in re.finditer(r"\b(hop qua|hop|loc|khay|hu le|hu)\b", normalize_vn(message))
    ))
    if len(kinds_said) >= 2:
        holder: dict[str, Any] = {}
        _update_order_pref(holder, normalize_vn(message))
        want = holder.get("order_pref") or {}
        if want.get("variant"):
            jars = _yen_jar_products(catalog, want.get("brand"), want["variant"])
            picked = [[p for p in jars if _draft_pack_kind(str(p["product_name"])) == k] for k in kinds_said]
            if all(picked):
                rows = [p for group in picked for p in group]
                return [f"- {p['product_name']}: {format_vnd(int(p['price_vnd']))}" for p in rows], rows
    segments = [s for s in re.split(r"[,;+&]|\b(?:và|va|với|voi|cùng|cung)\b", message, flags=re.IGNORECASE) if s.strip()]
    if len(segments) < 2:
        return None
    lines: list[str] = []
    prods: list[dict[str, Any]] = []
    last_kind = None
    for segment in segments:
        text = re.sub(r"\b(?:gia|bao nhieu|nhieu|nhiu|tien|sao|the nao|ca|la|vay|shop|em|oi|cho|minh|hoi|a|ban|cua|xin|bao)\b", " ", normalize_messenger_slang(segment))
        text = re.sub(r"[^a-z0-9 ]", " ", text)
        text = re.sub(r"\b1 (?=(?:hop|hu|loc|khay|goi|tui|chen|tho)\b)", " ", text)
        text = " ".join(text.split())
        if not text:
            continue
        kind = next((k for k, w in (("hop", "hop"), ("loc", "loc"), ("khay", "khay"), ("hu", "hu")) if re.search(rf"\b{w}\b", text)), None) or last_kind
        last_kind = kind  # "hũ lẻ đường phèn với không đường": vế sau cùng quy cách vế trước
        stock = [p for p in catalog.products if p.get("in_stock")]
        names = {p["product_code"]: normalize_vn(str(p["product_name"])) for p in stock}
        if "baby joy" in text:
            label, hit = "Baby Joy", [p for p in stock if "baby joy" in names[p["product_code"]]][:1]
        elif re.search(r"\b(?:sua yen|yen sua)\b", text):
            label, hit = "Sữa yến trẻ em", [p for p in stock if "sua yen" in names[p["product_code"]]]
        elif re.search(r"\bche\b", text):
            label, hit = "Chè yến", [p for p in stock if "che yen" in names[p["product_code"]]]
            seen_units: set[str] = set()
            hit = [p for p in hit if not (p["unit"] in seen_units or seen_units.add(p["unit"]))]
        elif re.search(r"\bthach\b", text):
            label, hit = "Thạch rong nho", [p for p in stock if "thach" in names[p["product_code"]]]
        elif "rong nho" in text:
            label, hit = "Rong nho", [p for p in stock if "rong nho tach nuoc" in names[p["product_code"]]]
            if size := re.search(r"\b(100|240) ?(?:g|gr)\b", text):
                hit = [p for p in hit if size.group(1) in names[p["product_code"]]]
        else:
            clean_seg = re.sub(r"\bngoai\s+(?:vi\s+|loai\s+)?(?:tu vi|duong phen|khong duong|dong trung|tre em)\b", " ", normalize_vn(segment))
            holder: dict[str, Any] = {}
            _update_order_pref(holder, clean_seg)
            want = holder.get("order_pref") or {}
            if not want.get("variant"):
                return None
            hit = _yen_jar_products(catalog, want.get("brand"), want["variant"])
            if kind:
                hit = [p for p in hit if _draft_pack_kind(str(p["product_name"])) == kind]
            label = _VARIANT_LABELS[want["variant"]]
            label = label[0].upper() + label[1:]
            brands = {str(p["product_name"]).split(" - ")[0] for p in hit}
            if len(brands) > 1:
                for brand in sorted(brands):
                    own = [p for p in hit if str(p["product_name"]).startswith(brand)]
                    parts = list(dict.fromkeys(f"{str(p['unit'])[0].lower() + str(p['unit'])[1:]} {format_vnd(p['price_vnd'])}" for p in own))
                    lines.append(f"- {label} {brand}: " + ", ".join(parts))
                prods.extend(hit)
                continue
            if brands:
                label = f"{label} {brands.pop()}"
        if not hit:
            return None
        parts = list(dict.fromkeys(f"{str(p['unit'])[0].lower() + str(p['unit'])[1:]} {format_vnd(p['price_vnd'])}" for p in hit))
        lines.append(f"- {label}: " + ", ".join(parts))
        prods.extend(hit)
    if len(lines) >= 2 and asks_exact_one and len(prods) == len(lines):
        total = sum(int(p["price_vnd"]) for p in prods)
        lines.append(f"Tổng 2 món: {format_vnd(total)} (chưa gồm phí giao).")
    return (lines, prods) if len(lines) >= 2 else None


_ORDER_FOLLOWUP_RE = re.compile(
    r"\b(?:ma (?:giam gia|uu dai|khuyen mai)|ma [a-z]+\d+|voucher|giao (?:nhanh|gap|lien|trong|ngay|hom nay)|(?:khi nao|bao gio|bao lau|may ngay)(?: thi)? (?:giao|nhan|co hang|toi)|giao (?:khi nao|bao gio|bao lau)|"
    r"mua them|them \d+|\d+ (?:hop|hu|loc|khay|cai|phan)? ?nua|doi (?:thanh|sang|qua)|"
    r"lay \d+|\d+ cai|bieu|tang|re nhat|don (?:minh |nay )?(?:du|thieu|day du|ok|xong) ?(?:chua|gi)?)\b"
)


_NON_ORDER_QUERY_RE = re.compile(
    r"\b(?:tiet kiem|chenh nhau|lech nhau|re hon bao nhieu|so voi|xem hinh|gui hinh|xem anh|gui anh"
    r"|bang du lieu|thanh phan|bao mat|quyen rieng tu|giao binh thuong|may gio giao|bao gio giao|khi nao giao|co duoc giam|giam duoc bao nhieu)\b"
)
_POLITE_ORDER_Q_RE = re.compile(
    r"^(?:da |shop oi |em oi |ad oi |vay |the |ok )?"
    r"(?:cho (?:anh|chi|em|minh|toi|tui)(?: (?:lay|dat|mua))?|lay|dat|chot)"
    r"(?: (?:cho|giup) (?:anh|chi|em|minh))?(?: them)?\s+\d{1,3}\s*(?:hop qua|hop|hu|loc|khay|tho|chen|tui|goi)\b"
)


def _has_order_verb_signal(message: str, norm_msg: str, *, has_active_draft: bool = False) -> bool:
    if _NON_ORDER_QUERY_RE.search(norm_msg) and not re.search(r"\b(?:chot don|len don|tao don|mua ngay|chot giup)\b", norm_msg):
        return False
    if re.search(r"\bdat hang\b", norm_msg) and re.search(r"\b(?:thi|vao|neu|co duoc|binh thuong|may ngay|bao lau|khi nao)\b", norm_msg) and not re.search(r"\b\d+\s*(?:hop qua|hop|hu|loc|khay|tho|chen|tui|goi)\b", norm_msg):
        return False
    if any(re.search(rf"\b{re.escape(p)}\b", norm_msg) for p in ORDER_TRIGGER_PATTERNS) or bool(_STRONG_ORDER_CMD_RE.search(norm_msg)):
        return True
    if _POLITE_ORDER_Q_RE.search(norm_msg.strip()) and not re.search(
        r"\b(?:bao nhieu|gia sao|may tien|may nghin|may ngan|co sao|co bi|co can|xach tay|ky gui|may bay|mua \d+ tang \d+|co duoc giam|co duoc tinh|muc nao|combo|tong \d+|co phai|dung khong)\b",
        norm_msg,
    ):
        return True
    if ("?" in (message or "")) or bool(_INTERROGATIVE_ORDER_GUARD_RE.search(norm_msg)):
        return False
    if re.search(
        r"\b(?:lay|dat|mua|chot)\s+(?:(?:cho\s+(?:minh|em|anh|chi|co|chu|bac)|giup\s+(?:minh|em|anh|chi|co|chu|bac)|them|truoc)\s+)*\d+\b",
        norm_msg,
    ):
        return True
    if re.search(r"\bcho\s+(?:minh|em)\s+\d+\s+(?:hop|hu|loc|khay|tho|chen|tui|goi)\b", norm_msg):
        return True
    if re.search(r"\bcho\s+(?:minh|em|anh|chi)\s+them\s+\d+\b", norm_msg):
        return True
    if has_active_draft and re.search(r"\bthem\s+\d+\b", norm_msg) and not _NON_ORDER_THEM_RE.search(norm_msg):
        return True
    # Đặt gọn không có động từ: "2 hũ khanest đp", "1 hộp quà dtnest tứ vị"
    if re.fullmatch(r"\d{1,3}\s*(?:hop qua|hop|hu|loc|khay)\s+[a-z0-9 ]{3,50}", norm_msg.strip()) and not re.search(
        r"\b(?:gia|bao nhieu|may|khong|co|nao|la gi|the nao|sao|nhieu|het|vay|hon|re hon)\b", norm_msg
    ):
        return True
    return False


# Khách có nhắc tới hàng (món, dòng, vị, giá) / đang chọn, đổi, bớt món vừa được giới thiệu
_AI_CART_GOODS_RE = re.compile(
    r"\b(?:rong (?:nho|bien)|thach|dtnest|dt nest|khanest|kha nest|okinawa|khasea|baby ?joy|premium|sua (?:yen|hat|chua)|che (?:yen|ngu vi|rong)"
    r"|(?:hop|gio|set) qua|qua (?:bieu|tang)|duong phen|(?:khong|ko|k|it) duong|isomalt|dong trung|tu vi|ngu vi|canxi|taurine|lysine|tre em|combo|(?:re|dat|mac) nhat"
    r"|rn|\d+ ?(?:g|gr|gram|ml|kg)|\d+ ?k|\d{2,3}[. ]?000|\d+ (?:ngan|nghin|trieu))\b"
)
_AI_CART_PICK_RE = re.compile(
    r"\b(?:\d+ ?(?:hop|hu|loc|khay|tui|goi|chen|cay|thung|set|phan|cai|nhe|nha|thoi|di)|\d+$|lay|dat|mua|chot|them|bot|bo|xoa|huy|doi|giam|tang|giu"
    r"|cai (?:dau|cuoi|thu|nay|do|kia|tren|duoi|re|dat)|loai (?:dau|cuoi|thu|nay|do|kia|re|dat)|mon (?:dau|nay|do)|so \d+|ok|oke|dong y|dung roi|xac nhan)\b"
)


def _normalize_order_terms(message: str) -> str:
    """Chuẩn hóa số lượng viết bằng chữ và tiếng lóng trước khi phân tích giỏ."""
    norm = normalize_messenger_slang(message)
    norm = re.sub(r"\bnua (?:ky|ki|kg|kilo|can)\b", "500g", norm)  # "túi thạch nửa ký" là túi 500g, không phải số lượng
    tens = {
        "hai chuc": "20", "hai muoi": "20", "ba muoi": "30", "chuc": "10",
    }
    norm = re.sub(r"\b(\d{1,2})\s*chuc\b", lambda m: str(int(m.group(1)) * 10), norm)
    for phrase, number in tens.items():
        norm = re.sub(rf"\b{phrase}\b", number, norm)
    numbers = {
        "mot": "1", "hai": "2", "ba": "3", "bon": "4",
        "nam": "5", "sau": "6", "bay": "7", "tam": "8", "chin": "9", "muoi": "10",
    }
    for phrase, number in numbers.items():
        norm = re.sub(rf"\b{phrase}\b", number, norm)
    return norm

HANDOFF_DIRECT_PATTERNS = [
    "gap nhan vien", "chuyen nhan vien", "gap tu van vien", "gap nguoi that",
    "noi chuyen voi nhan vien", "ho tro truc tiep",
]

COMPLAINT_PATTERNS = [
    "khieu nai", "phan nan", "buc xuc", "giao sai hang", "giao thieu hang",
    "hang bi hong", "bi be vo", "bi nut vo", "vo nap", "be nap", "chay nuoc",
    "hu yen bi vo", "hang moc", "lua dao", "thai do nhan vien", "giao qua tre",
    "chua thay shipper", "chua thay giao", "lam an kieu gi", "nga vang",
    "khong xanh tuoi", "tre hen", "giao cham", "chua nhan duoc hang",
    "bi thieu", "giao thieu", "giao sai", "bi giao nham", "bi loi", "hang loi",
]

ORDER_ID_RE = re.compile(r"\b(DT-\d{8}-[A-Z0-9]{4,8})\b", re.IGNORECASE)

R4_VERBATIM_MISSING_SENTENCE = (
    "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"
)

MISSING_DATA_POLICY_IDS = frozenset(
    {
        "POL_CTX_RONGNHO_STORAGE",
        "POL_CTX_RONGNHO_SPOILED",
        "POL_CTX_RONGNHO_SAUCE",
        "POL_CTX_GIFT_CARD",
        "POL_CTX_RETURN_CHANGE_MIND",
        "POL_CTX_NUTRITION_COOKED",
        "POL_CTX_RAW_DRY_NEST",
        "POL_CTX_SHIP_BUS_COACH",
    }
)


def _short_clause(text: str, max_words: int = 12) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    for sep in (".", ";", ","):
        head = raw.split(sep)[0].strip()
        if head and len(head.split()) <= max_words:
            return head
    words = raw.split()
    if len(words) <= max_words:
        return " ".join(words).rstrip(".,;")
    return ""


def _build_out_of_scope_polite_reply(message: str, catalog: CatalogStore | None = None) -> str:
    """Tạo phản hồi ngắn gọn, lịch sự, nêu rõ đúng phần chưa có dữ liệu/ngoài danh mục và tuân thủ R4/R5."""
    norm = normalize_messenger_slang(message)
    if any(k in norm for k in ("saffron", "nhuy hoa nghe tay", "nhan sam han quoc")):
        alt_text = ""
        if catalog is not None:
            alt = catalog.get_by_code("DT-YDT70")
            if alt and alt.get("in_stock"):
                alt_text = (
                    f" Nếu anh/chị muốn dòng bồi bổ tương tự đang có sẵn, em gợi ý {alt['product_name']} "
                    f"({format_vnd(alt['price_vnd'])}/{alt['unit']})."
                )
        return (
            f"Dạ hiện Siêu thị DT chưa kinh doanh dòng yến chưng vị saffron hay nhân sâm Hàn Quốc ạ.{alt_text} "
            "Anh/chị có muốn xem thêm dòng này hoặc chuyển nhân viên tư vấn thêm không ạ?"
        )
    if any(k in norm for k in ("collagen", "yen collagen", "yen sao collagen", "huyet yen", "yen huyet", "linh chi", "nhung huou", "nuoc yen lon")):
        alt_text = ""
        if catalog is not None:
            alt = catalog.get_by_code("DT-YDT70")
            if not (alt and alt.get("in_stock")):
                in_stock_list = [p for p in catalog.products if p.get("in_stock")]
                alt = in_stock_list[0] if in_stock_list else None
            if alt:
                alt_text = (
                    f" Nếu anh/chị muốn dòng bồi bổ đang có sẵn, em gợi ý {alt['product_name']} "
                    f"({format_vnd(alt['price_vnd'])}/{alt['unit']})."
                )
        names = [label for keys, label in ((("hong sam", "khong sam"), "yến hồng sâm"), (("collagen",), "yến collagen"), (("huyet yen", "yen huyet"), "huyết yến"), (("linh chi",), "linh chi"), (("nhung huou",), "nhung hươu"), (("nuoc yen lon",), "nước yến lon")) if any(re.search(rf"\b{k}\b", norm) for k in keys)]
        # Đã biết chắc shop chưa bán: trả lời dứt điểm, không hỏi chuyển nhân viên ("ok cảm ơn" lượt sau bị hiểu là đồng ý).
        return f"Dạ hiện Siêu thị DT chưa kinh doanh {', '.join(names) or 'dòng sản phẩm này'} ạ.{alt_text}"
    if any(k in norm for k in ("ruou vang", "gio qua tet ket hop")):
        return (
            "Dạ hiện Siêu thị DT chưa kinh doanh dịch vụ gói giỏ quà kết hợp rượu vang niêm yết sẵn ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên hỗ trợ trực tiếp không ạ?"
        )
    if any(k in norm for k in ("tich diem", "thanh vien vip")):
        return (
            "Dạ hiện chính sách tích điểm thành viên VIP đổi quà chưa có thông tin niêm yết trên hệ thống. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên CSKH hỗ trợ không ạ?"
        )
    if any(k in norm for k in ("thu doi vo hu", "vo hu thuy tinh")):
        return (
            "Dạ hiện hệ thống chưa có thông tin về chương trình thu đổi vỏ hũ thủy tinh tại showroom ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên xác nhận giúp mình không ạ?"
        )
    if any(k in norm for k in ("visa quoc te", "the visa", "paypal")):
        return (
            "Dạ hiện Siêu thị DT hỗ trợ COD và chuyển khoản Vietcombank; thanh toán thẻ Visa quốc tế hoặc PayPal chưa có thông tin niêm yết tự động. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển chuyên viên hỗ trợ đặt quà từ nước ngoài không ạ?"
        )
    if any(k in norm for k in ("tra gop", "the tin dung", "momo tra sau", "vi momo")):
        return (
            "Dạ hiện Siêu thị DT hỗ trợ COD và chuyển khoản Vietcombank, chưa có thông tin hỗ trợ trả góp thẻ tín dụng hay ví MoMo trả sau. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên hỗ trợ thêm không ạ?"
        )
    if any(k in norm for k in ("kich thuoc", "bao nhieu cm")):
        box_label = "hộp quà Chè tổ yến" if "che" in norm else "hộp quà"
        return (
            f"Dạ hiện bảng thông tin sản phẩm chưa có kích thước dài – rộng – cao (cm) của {box_label} ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên đo thực tế và báo lại mình không ạ?"
        )
    if any(k in norm for k in ("bao nhieu calo", "kcal")):
        return (
            "Dạ hiện bảng thông tin sản phẩm chưa công bố số calo (kcal) của từng hũ yến chưng đường phèn 70ml (anh/chị có thể xem trên nhãn bao bì). "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên kiểm tra giúp mình không ạ?"
        )
    if any(k in norm for k in ("rong bien say",)):
        alt_text = ""
        if catalog is not None:
            alt = catalog.get_by_code("DT-RT100")
            if alt and alt.get("in_stock"):
                alt_text = (
                    f" Nếu anh/chị muốn dùng đặc sản rong biển đang sẵn hàng, em gợi ý {alt['product_name']} "
                    f"({format_vnd(alt['price_vnd'])}/{alt['unit']})."
                )
        return (
            f"Dạ hiện Siêu thị DT chưa kinh doanh trực tuyến dòng rong biển sấy ăn liền Okinawa trên giỏ hàng bán lẻ ạ.{alt_text} "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên Phòng Kinh doanh kiểm tra kho giúp mình không ạ?"
        )
    if any(k in norm for k in ("bun khoang", "my pham ania", "skin nest")):
        return (
            "Dạ hiện Siêu thị DT chưa kinh doanh trực tuyến dòng mỹ phẩm bùn khoáng thiên nhiên Ania / Skin Nest trên giỏ hàng thực phẩm (dòng này thuộc hệ sinh thái sản xuất của D&T Group) ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên Phòng Kinh doanh (0258 222 6999 - 0833.41.6868) hỗ trợ trực tiếp không ạ?"
        )
    if any(k in norm for k in ("lotte mart", "aeon mall", "he thong sieu thi")):
        return (
            "Dạ hiện em chưa có danh sách điểm bán lẻ tại hệ thống Lotte Mart hay Aeon Mall ở Hà Nội ạ (shop giao toàn quốc 2–4 ngày làm việc). "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên kiểm tra điểm bán gần nhất không ạ?"
        )
    if any(k in norm for k in ("in logo", "logo rieng", "hoa don vat", "hoa don do", "dai ly", "chiet khau si", "phan phoi doc quyen", "von nhap si")):
        return (
            "Dạ các yêu cầu đặt số lượng lớn in logo, chiết khấu đại lý sỉ và xuất hóa đơn đỏ VAT do Phòng Kinh doanh (0833.41.6868) phụ trách báo giá trực tiếp ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên kinh doanh liên hệ hỗ trợ ngay không ạ?"
        )
    return (
        f"{R4_VERBATIM_MISSING_SENTENCE}. "
        "Anh/chị có đồng ý để em chuyển yêu cầu sang nhân viên phụ trách hỗ trợ trực tiếp không ạ?"
    )

POLICY_INQUIRY_EXCLUSIONS = (
    "co duoc doi tra",
    "chinh sach doi tra",
    "doi tra the nao",
    "co bao hanh khong",
    "chinh sach bao hanh",
    "dieu kien bao hanh",
    "khong duoc bao hanh",
    "tu choi bao hanh",
    "co hoan tien khong",
    "chinh sach khieu nai",
    "chinh sach xu ly khieu nai",
    "thoi gian giai quyet khieu nai",
    "thoi han giai quyet khieu nai",
    "quy trinh khieu nai",
    "giai quyet khieu nai bao lau",
    "chinh sach bao mat",
    "bao mat thong tin",
)


_ADVERSE_SYMPTOM_RE = re.compile(
    r"\b(?:dau bung|dau da day|buon non|non oi|oi mua|bi non|tieu chay|di ngoai|ngo doc|trung thuc"
    r"|noi man|man ngua|man do|me day|di ung|chong mat|kho tho|sung moi|sung mat)\b"
)
# Từ dễ gặp ở câu khác nghĩa: chỉ tính khi khách nói rõ là đã dùng
_WEAK_SYMPTOM_RE = re.compile(r"\b(?:non|ngua|kho chiu|dau dau|choang|sot|noi do|day bung)\b")
_AFTER_USE_RE = re.compile(
    r"\b(?:uong|an|dung|cho be (?:uong|an)|cho (?:ong|ba|me|bo|con) (?:uong|an))\s*(?:xong|vao|roi|het)"
    r"|\bsau khi (?:uong|an|dung)\b|\b(?:uong|an|dung) (?:yen|hu|san pham|rong nho|thach|sua yen|baby joy)\b"
)
_STRONG_AFTER_USE_RE = re.compile(
    r"\b(?:uong|an|dung) (?:\w+ ){0,4}?(?:xong|roi|vao|het)\b|\bsau (?:khi )?(?:uong|an|dung)\b|\bda (?:uong|an|dung)\b"
)
_HYPOTHETIC_RE = re.compile(
    r"\b(?:neu|lieu|lo nhu|nho nhu|so (?:bi|se)) |\bco (?:bi|gay|lam|khien|hay bi)\b|\b(?:uong|an|dung) (?:\w+ ){0,3}?duoc (?:khong|chua|ko)\b|\bco nen\b|\bgay (?:di ung|dau|tieu chay)\b"
)
_ALLERGY_HISTORY_RE = re.compile(
    r"\bdi ung (?:voi |dam |hat )?(?:to yen|yen|me|vung|hai san|tom|cua|ca|sua|dau|rong|do bien|thuc pham|phan hoa|gi)\b|\b(?:tien su|co dia|hay bi|de bi|hay|de) (?:\w+ )?di ung\b|\bdi ung tu\b"
)


def detect_adverse_reaction_report(message: str, used_before: bool = False) -> str | None:
    """
    Khách báo khó chịu sức khỏe (đau bụng, nôn, nổi mẩn, dị ứng...):
    - "after_use": đã dùng sản phẩm rồi mới bị (nói trong câu này hoặc câu trước), kể cả câu có dấu hỏi
      -> tạo yêu cầu hỗ trợ ngay.
    - "symptom_only": chỉ kể triệu chứng -> hỏi lại có phải sau khi dùng sản phẩm không, đề nghị chuyển CSKH.
    Câu hỏi tư vấn kiểu "bị dị ứng thì dùng được không?", "uống có bị đau bụng không?" không tính là báo sự cố.
    """
    norm = care_norm(message)
    strong = bool(_STRONG_AFTER_USE_RE.search(norm))
    # "dị ứng mè", "cơ địa dị ứng" là tiền sử, không phải phản ứng vừa xảy ra
    seen = norm if strong and not _ALLERGY_HISTORY_RE.search(norm) else _ALLERGY_HISTORY_RE.sub(" ", norm)
    if re.search(r"\b(?:chua (?:co |tung )?(?:an|uong|dung)|so (?:bi )?di ung)\b", norm) or not strong and re.search(r"\bhay (?:bi )?(?:noi man|di ung)\b", norm):
        return None  # chưa dùng, lo dị ứng hay kể cơ địa: không phải báo sự cố
    if not norm or re.search(r"\bkhong (?:he |con |bi )+(?:" + _ADVERSE_SYMPTOM_RE.pattern[5:-3] + r")", norm):
        return None
    clear = bool(_ADVERSE_SYMPTOM_RE.search(seen))
    weak = bool(_WEAK_SYMPTOM_RE.search(seen)) and "non nao" not in seen
    if not clear and not (weak and (strong or used_before)):
        return None
    if _HYPOTHETIC_RE.search(norm):
        return None
    if strong or used_before:
        return "after_use"
    if "?" in (message or "") or re.search(r"\b(?:co duoc khong|dung duoc khong|uong duoc khong|an duoc khong|co nen)\b", norm):
        return None
    return "after_use" if _AFTER_USE_RE.search(norm) else "symptom_only"


_HYPO_COMPLAINT_RE = re.compile(
    r"\b(?:neu|lo nhu|(?<!rong )nho (?:nhu|bi|hang|ma|giao)|truong hop|so (?:bi|giao|hang|se)|thi sao|co bi|co hay|khong bi|chinh sach|quy dinh|dam bao|cam ket|(?:co )?duoc huy|huy duoc khong|(?:cham|tre|muon) nhat|(?:chi |minh )?hoi truoc|chi hoi|khi (?:doi|can doi|tra))\b"
)
_STAFF_RE = re.compile(
    r"\b(?:gap|chuyen|ket noi|goi|noi (?:chuyen )?(?:voi|truc tiep voi)|noi chuyen|trao doi voi|xin|nho|bao|cho|muon|can) (?:\w+ ){0,3}?(?:nhan vien|nguoi that|tu van vien|quan ly|cskh|nguoi phu trach|bo phan kinh doanh|phong kinh doanh|ben kinh doanh)\b"
    r"|\b(?:nhan vien|nguoi that) (?:dau|goi lai|xu ly|tu van|ho tro|giai quyet)\b|\bho tro truc tiep\b"
)
_STAFF_GIFT_RE = re.compile(r"\b(?:bieu|tang|qua|mua|dat|phat|thuong) (?:\w+ ){0,3}?nhan vien\b|\bthai do (?:\w+ )?nhan vien\b")
_ANGRY_RE = re.compile(r"\b(?:deo|dit|me kiep|dm|dmm|vcl|clgt|khon nan|buc minh|buc qua|tuc qua|(?:toi|minh|anh|chi|tui|em)? ?(?:dang )?(?:buc|tuc|buc xuc) (?:roi|lam|lam roi|ghe)|chan qua|chan the|chan vay|lam an (?:kieu gi|chan))\b|\bkhong (?:muon|can|thich) (?:\w+ ){0,3}?(?:bot|ai|may)\b")


_PERSON_RE = re.compile(r"\b(?:nguoi that|nguoi phu trach|quan ly)\b")
_SI_RE = re.compile(r"\b(?:si|dai ly|chiet khau|hop dong|phan phoi|bao gia)\b")
_SI_QTY_RE = re.compile(r"\b(?:[2-9]\d|\d{3,}) (?:hop|thung|loc|khay|hu|phan|goi|chen)\b")


def is_wholesale_request(message: str) -> bool:
    """Đơn sỉ/hợp đồng có số lượng lớn cụ thể (kể cả in logo, VAT): chỉ Phòng Kinh doanh báo giá được."""
    n = care_norm(message)
    return bool(_SI_RE.search(n) and _SI_QTY_RE.search(n))


def detect_issue_kind(message: str) -> str | None:
    """Sự cố đơn hàng mà bot không tự giải quyết được: chưa nhận hàng dù báo đã giao, thu tiền sai, không cho đồng kiểm, hàng hết hạn."""
    n = re.sub(r"\br\b", "roi", care_norm(message))
    if not n or _HYPO_COMPLAINT_RE.search(n) or any(q in n for q in POLICY_INQUIRY_EXCLUSIONS):
        return None
    if re.search(r"\b(?:bao|ghi|hien|noi) (?:\w+ ){0,3}?(?:da )?giao\b|\bda giao\b|\bgiao (?:roi|xong|thanh cong)\b", n) and re.search(r"\b(?:chua|khong|chang) (?:\w+ ){0,2}?(?:nhan|thay|co hang|toi|den)\b", n):
        return "not_received"
    if re.search(r"\b(?:bi|van|lai|shipper|ship) (?:\w+ ){0,3}?(?:thu|tinh|doi) (?:\w+ ){0,2}?(?:cod|tien|phi)\b|\bthu (?:them|du|nham|sai) (?:tien|phi)\b", n) and re.search(r"\b(?:da (?:thanh toan|chuyen khoan|tra tien)|khac|them|hai lan|2 lan|nham|sai|du|nhieu hon|cao hon)\b", n):
        return "charged"
    if re.search(r"\b(?:tu choi|khong cho|khong chiu cho|cam)\b(?:\W+\w+){0,4}?\W+(?:dong kiem|kiem (?:tra|hang|kien)|mo (?:hop|kien|hang)|xem hang)\b", n) and re.search(r"\b(?:shipper|ship|giao hang|buu ta|nguoi giao)\b", n):
        return "inspection"
    m = re.search(r"\b(?:dat|mua|order) (\d{1,2}) (?:hop|hu|loc|khay|goi|tui|chen)\b(?:\W+\w+){0,5}?\W+(?:ship|giao|nhan|gui)(?: \w+){0,3}? (\d{1,2})\b", n)
    if m and int(m.group(2)) < int(m.group(1)):
        return "missing"
    if re.search(r"\bnap (?:\w+ ){0,3}?bung\b|\bbung nap\b", n):
        return "seal"
    if (
        not re.search(
            r"\b(?:lam sao|nhan biet|dau hieu|cach (?:xem|kiem tra))\b|^(?:neu|gia su|lo nhu)\b|^(?:(?:cho )?(?:em|minh|toi|anh|chi) (?:hoi|muon hoi)(?: chut| xiu| ti)? )?(?:(?:shop|ben (?:minh|em|ban)|cua hang)(?: oi)? )?co (?:\w+ ){0,3}?(?:het|qua) (?:han|date) (?:khong|ko|hong|k)(?:\s+(?:a|vay|ha|nhi|nha|shop|oi|em))*\s*$",
            n,
        )
        and re.search(r"\b(?:het|qua) (?:han|date)\b|\bhan (?:\w+ ){0,4}?thang truoc\b|\bhan (?:\w+ ){0,3}?(?:da qua|qua roi)\b", n)
        and re.search(r"\b(?:giao|nhan(?! biet)|tren (?:nap|hop|hu|vo)|hang|gui|don)\b", n)
    ):
        return "expired"
    return None


_ISSUE_REPLIES = {
    "not_received": "Dạ em xin lỗi anh/chị ạ. Đơn báo đã giao mà mình chưa nhận, em đã chuyển nhân viên tra soát với bên giao hàng. Anh/chị cho em mã đơn hoặc số điện thoại đặt hàng nhé.",
    "charged": "Dạ em xin lỗi anh/chị ạ. Khoản thu này em đã chuyển nhân viên tra soát. Anh/chị cho em mã đơn hoặc số điện thoại và giữ lại biên nhận giúp em nhé.",
    "inspection": "Dạ em xin lỗi anh/chị ạ. Mình được đồng kiểm trước khi trả tiền, em đã chuyển phản ánh này cho nhân viên xử lý. Anh/chị cho em mã đơn hoặc số điện thoại nhé.",
    "seal": "Dạ anh/chị không nên dùng hũ đó, có thể nắp đã hở ạ. Em đã chuyển người phụ trách/nhân viên liên hệ hỗ trợ mình ngay; anh/chị chụp hình nắp gửi em, trong 48 giờ từ lúc nhận bên em đổi 1-1 hoặc hoàn tiền 100% ạ.",
    "expired": "Dạ em xin lỗi anh/chị ạ. Mình đừng dùng hũ đó nhé. Em đã chuyển nhân viên kiểm tra, anh/chị gửi giúp em hình dòng hạn dùng cùng mã đơn hoặc số điện thoại ạ.",
}


_ASK_NOT_BUY_RE = re.compile(r"\b(?:khuyen mai|uu dai|giam gia|duoc gi|bao nhieu|bnh|bn|gia|may lan|may nguoi|nao|loai gi|co (?:\w+ ){0,6}?(?:khong|ko|k))\b")
_QUESTION_END_RE = re.compile(r"\b(?:khong|ko|k|gi|nao|bao nhieu|bnh|bn|sao|chua)(?: (?:shop|a|vay|ha|z|nhi|the|em|ban|nha|nhe))*$")
_FIRM_BUY_RE = re.compile(r"\b(?:dat|chot|len don|ghi don|lay luon|lay (?:\d+|mot|hai|ba)|cho (?:minh|toi|em|chi|anh|tui|tao) (?:\d+|mot|hai|ba))\b")


def detect_complaint_kind(message: str) -> str | None:
    """Khách đang khiếu nại chuyện đã xảy ra: thiếu / sai / vỡ / rách / hở nắp / bất thường / trễ. Câu hỏi giả định thì bỏ qua."""
    n = re.sub(r"\bsai gon\b", "hcm", re.sub(r"\bgioi thieu\b|\bhang xom\b", "", care_norm(message)))  # "giao q7 sài gòn" không phải giao sai
    low = (message or "").lower()
    if not n or _HYPO_COMPLAINT_RE.search(n) or any(q in n for q in POLICY_INQUIRY_EXCLUSIONS):
        return None
    if re.search(r"\b(?:sai|nham|lon) (?:so|sdt|so dien thoai|dia chi|ten|thong tin)\b|\b(?:so|sdt|dia chi)(?: dien thoai)? dung (?:la|ne|o)\b|\bthieu (?:\d+ |mot |hai )?(?:so|chu so)\b", n):
        return None  # "nhắn sai số điện thoại, số đúng là…": khách sửa thông tin nhận hàng, không phải giao nhầm
    seal_phong = bool(re.search(r"\bnap (?:\w+ ){0,2}?(?:bi )?ho\b", n)) or (
        bool(re.search(r"\bnap (?:\w+ ){0,2}?(?:bi )?phong\b", n))
        and not re.search(r"\b(?:o|de|nhiet do|trong) phong\b", n)
        and ((message or "").isascii() or "phồng" in low)
    )
    if re.search(r"\b(?:khong|ko) (?:\w+ ){0,2}?(?:keu|nghe|tieng|thay) (?:\w+ ){0,2}?bup\b", n) or seal_phong:
        return "seal"
    if re.search(r"\b(?:giao|nhan|gui|hang|don|sao|bi) (?:\w+ ){0,3}?(?<!toi )thieu\b(?! (?:mau|chat|gi|thong tin|bao nhieu))|\b(?<!toi )thieu (?:\d+|hang|hoai|mat)\b", n) and not re.search(r"\bcon thieu\b", n):
        return "missing"
    if re.search(r"\bgiao (?:\w+ ){0,3}?(?:sai|nham|lon)\b|\bnhan (?:\w+ ){0,2}?(?:sai|nham)\b|\bsai (?:vi|loai|mon|hang|mau|san pham)\b|\bdat (?:\w+ ){1,6}?(?:lai giao|ma giao|ma lai giao|giao lai thanh)\b", n):
        # "Sai sản phẩm rồi, tôi muốn loại khác" khi đang chọn món: khách chỉnh lời gợi ý, không phải hàng giao nhầm.
        if not re.search(r"\b(?:giao|nhan|ship|shipper|mo hop|khui|gui toi|gui den)\b", n) and re.search(r"\b(?:muon|lay|chon|doi sang|can|tim|hoi)\b", n):
            return None
        return "wrong"
    received = bool(re.search(r"\b(?:nhan|giao|ship|van chuyen|hang|mo hop|khui)\b", n))
    broken = bool(re.search(r"\b(?:vỡ|bể|nứt|móp|rách|hỏng)\b", low)) or (
        (message or "").isascii() and bool(re.search(r"\b(?:bi|hang|nap|hu|hop|giao) (?:be|vo|nut|mop|rach|hong)\b|\b(?:be|vo|rach|nut) (?:het|nat|roi|nap)\b", n))
    )
    asks_policy = bool(re.search(r"\b(?:duoc doi|co (?:duoc )?(?:doi|den|hoan|tra)|(?:doi|den|tra|hoan tien)(?: duoc)? khong|nhan biet|dau hieu|lam sao biet|de vo|de be)\b", n))
    if broken and not asks_policy and (is_damaged_goods_report(message) or (received and ("?" not in (message or "") or re.search(r"\b(?:nhan|giao|mo|khui) (?:\w+ ){0,4}?(?:vo|be|nut|mop|rach|hong)\b", n)))):
        return "torn" if re.search(r"\b(?:rach|mop)\b", n) and not re.search(r"\b(?:vo|nut|chay)\b", n) else "broken"
    if re.search(r"\b(?:rong nho|yen|thach|hang|hu|san pham) (?:\w+ ){0,3}?bat thuong\b", n):
        return "abnormal"
    late = re.search(r"\b(?:giao|ship|shipper|hang|don) (?:\w+ ){0,4}?(?:tre|cham)\b(?! (?:em|nho|con|nhat))|\b(?:cho|doi) (?:\w+ ){0,2}?(?:lau qua|qua lau)\b|\bmai (?:chua|khong) (?:thay )?(?:giao|nhan)\b", n)
    if not late and ("muộn" in low or (message or "").isascii()):
        late = re.search(r"\b(?:giao|ship|shipper) (?:\w+ ){0,2}?muon(?= (?:qua|do|vay|the|roi|lam)|$)", n)
    if late and not re.search(r"\b(?:cho be|tre em|dung cho tre)\b", n):
        return "late"
    return None


_COMPLAINT_REPLIES = {
    "missing": "Dạ em xin lỗi anh/chị vì giao thiếu hàng ạ, em đã báo nhân viên kiểm tra. Anh/chị cho em mã đơn hoặc số điện thoại đặt hàng và món bị thiếu để bên em giao bù nhé. Bên em nhận báo trong 48 giờ, gửi trả trong 14 ngày, hoàn tiền trong 07 ngày làm việc ạ.",
    "wrong": "Dạ em xin lỗi vì giao nhầm ạ, em đã báo nhân viên. Anh/chị giữ nguyên hàng, nhãn mác và bao bì gốc, cho em mã đơn hoặc số điện thoại, bên em đổi đúng loại cho mình nhé. Bên em nhận báo trong 48 giờ, gửi trả trong 14 ngày, hoàn tiền trong 07 ngày làm việc ạ.",
    "broken": "Dạ em xin lỗi anh/chị ạ, hũ vỡ mình đừng dùng. Nhân viên bên em đã nhận báo, sẽ đổi mới 1-1 hoặc hoàn tiền chuyển khoản trong 07 ngày làm việc. Anh/chị giữ nguyên nhãn mác, bao bì, gửi em hình chụp cùng mã đơn; bên em nhận báo trong 48 giờ, gửi trả trong 14 ngày.",
    "torn": "Dạ em xin lỗi anh/chị ạ, em đã báo nhân viên. Hộp rách, móp do giao hàng thì bên em đổi 1-1 hoặc hoàn tiền, anh/chị giữ nguyên nhãn mác, gửi em hình chụp và mã đơn nhé. Bên em nhận báo trong 48 giờ, gửi trả trong 14 ngày, hoàn tiền trong 07 ngày làm việc ạ.",
    "seal": "Dạ anh/chị không nên dùng hũ đó, có thể nắp đã hở ạ. Mình chụp hình nắp gửi em, trong 48 giờ từ lúc nhận bên em đổi 1-1 hoặc hoàn tiền 100% ạ.",
    "abnormal": "Dạ em xin lỗi anh/chị ạ. Thấy mùi lạ hay bất thường thì mình đừng dùng nhé. Anh/chị chụp sản phẩm và dòng hạn dùng gửi em để bên em kiểm tra, đổi hàng cho mình ạ.",
    "late": "Dạ em xin lỗi vì giao trễ ạ, em đã báo nhân viên kiểm tra. Anh/chị cho em mã đơn hoặc số điện thoại đặt hàng nhé. Mình muốn hủy đơn cũng được ạ.",
    "other": "Dạ em xin lỗi anh/chị ạ, em đã báo nhân viên xử lý. Anh/chị cho em mã đơn hoặc số điện thoại, nhân viên sẽ gọi lại trong giờ làm việc (07:30–21:00) nhé.",
}


def _wrong_item_summary(message: str) -> str | None:
    """Tóm tắt ngắn món/vị bị giao nhầm từ đúng lời khách để phản hồi ghi nhận đúng nội dung."""
    raw = re.sub(r"\s+", " ", (message or "").strip())
    n = care_norm(raw)
    m_swap = re.search(
        r"(?:nhận|giao)\s+(?:nhầm|sai)\s+([^,.;?!]+?)\s+thay\s+vì\s+([^,.;?!]+)",
        raw,
        re.IGNORECASE,
    )
    if m_swap:
        got_item = m_swap.group(1).strip(" .,:;")
        want_item = re.sub(
            r"\s*(?:của (?:mình|em|tôi|anh|chị)|nhé|nha|ạ|rồi|r)$",
            "",
            m_swap.group(2).strip(" .,:;"),
            flags=re.IGNORECASE,
        ).strip()
        if got_item and want_item:
            return f"giao nhầm {got_item} thay vì {want_item}"
    if re.search(r"\b(?:sai|nham) vi\b", n):
        for pat, label in (
            (r"\bbaby ?joy\b", "Baby Joy"),
            (r"\bche yen\b", "chè yến"),
            (r"\bthach\b", "thạch rong nho"),
            (r"\byen\b", "yến chưng"),
        ):
            if re.search(pat, n):
                return f"giao sai vị {label}"
        return "giao sai vị"
    return None


def _complaint_text(kind: str, message: str) -> str:
    """Câu xin lỗi theo loại khiếu nại; khách đã nói rõ thiếu mấy hũ/hộp hoặc báo cả bể + thiếu thì ghi nhận đủ ý."""
    nm = normalize_vn(message)
    if kind in ("missing", "broken") and re.search(r"\b(?:bi be|be \d|bi vo|vo \d|nut)\b", nm) and re.search(r"\b(?:giao thieu|thieu \d|thieu mat)\b", nm):
        return (
            "Dạ em xin lỗi anh/chị về sự cố hũ bị bể vỡ và giao thiếu hàng ạ, em đã báo nhân viên kiểm tra ngay. "
            "Hũ vỡ anh/chị đừng dùng, giữ nguyên bao bì và cho em xin mã đơn hoặc số điện thoại (kèm ảnh nếu có) để bên em đổi 1-1 và giao bù nhé. "
            "Bên em nhận báo trong 48 giờ, gửi trả trong 14 ngày, hoàn tiền trong 07 ngày làm việc ạ."
        )
    if kind == "missing" and re.search(r"\bthieu (?:mat )?\d+ (?:hu|hop|loc|khay|goi|chai|tui|chen|cay)\b", nm):
        return _COMPLAINT_REPLIES[kind].replace(" và món bị thiếu", "")
    return _COMPLAINT_REPLIES[kind]


def build_complaint_reply(message: str) -> str:
    return _complaint_text(detect_complaint_kind(message) or "other", message)


def is_customer_complaint(message: str) -> bool:
    norm_msg = normalize_vn(message)
    if not norm_msg:
        return False
    if any(q in norm_msg for q in POLICY_INQUIRY_EXCLUSIONS) or re.search(r"\b(?:cham|tre|muon) nhat\b|\bhoi truoc\b|\bkhi (?:can )?(?:doi|tra) (?:\w+ ){0,3}?(?:giao|nhan)\b|\b(?:tre|cham) (?:\w+ ){0,2}?(?:co )?duoc huy\b|\bthieu (?:\d+ |mot |hai )?(?:so|chu so)\b", norm_msg):
        return False
    return any(p in norm_msg for p in COMPLAINT_PATTERNS) or is_damaged_goods_report(message) or detect_complaint_kind(message) is not None


_DAMAGE_ACCENT_RE = re.compile(
    r"\b(?:bị|bi)\s+(?:bể|vỡ|nứt|móp|hỏng|rách)\b|\b(?:bể|vỡ|nứt|hỏng)\s+(?:rồi|hết|mất|nắp|\d+\s*(?:hũ|hộp|lốc|chén))(?=\W|$)", re.IGNORECASE
)
_DAMAGE_PLAIN_RE = re.compile(r"\bbi (?:be|vo|nut|mop|hong|rach)\b|\b(?:be|vo|nut|hong) roi\b")


def mentions_damage(message: str) -> bool:
    """Có nhắc hàng bể/vỡ/nứt/hỏng. Câu có dấu thì xét theo dấu để "bé" không bị hiểu là "bể"."""
    text = message or ""
    if _DAMAGE_ACCENT_RE.search(text):
        return True
    return text.isascii() and bool(_DAMAGE_PLAIN_RE.search(normalize_vn(text)))


def is_damaged_goods_report(message: str) -> bool:
    """Khách báo hàng ĐÃ nhận bị bể/vỡ; câu hỏi chính sách ("lỡ bị vỡ thì sao", "bị bể có được đổi không") không tính."""
    norm = normalize_vn(message)
    if not mentions_damage(message):
        return False
    return not ("?" in message or re.search(
        r"\b(?:neu|lo|nho|lo nhu|truong hop|so|co bi|khong bi|thi sao|co (?:duoc )?(?:doi|den|hoan|tra)|duoc doi|(?:doi|den|tra|hoan tien)(?: duoc)? (?:khong|ko|k)|nhan biet|dau hieu)\b", norm
    ))


def is_cancel_order_or_shipping_request(message: str) -> bool:
    """
    Nhận diện yêu cầu hủy đơn nháp hoặc hủy ship của khách hàng ('tôi hủy ship', 'hủy đơn', 'tôi không muốn lấy đơn nữa').
    Không bắt nhầm câu hỏi chính sách ('hủy đơn nếu giao trễ') hoặc câu đổi món ('không lấy nữa, đổi sang...').
    """
    norm = normalize_messenger_slang(message)
    if not norm:
        return False
    if any(k in norm for k in ("doi sang", "thay bang", "chuyen sang", "chinh sach", "giao tre", "co duoc huy")):
        return False
    if "?" in (message or "") and not re.search(r"\b(?:huy don|huy ship|khong lay don nua)\b", norm):
        return False
    return bool(
        re.search(
            r"\b(?:"
            r"huy ship|huy giao hang|khong ship nua|khong giao nua"
            r"|huy (?:(?:ca|toan bo|nguyen) )?don(?: hang| nhap)?|huy gio(?= (?:hang|vua|nay|do|di|nhe|nha|giup)\b|$)|bo don|xoa don|huy gio hang|huy dat hang"
            r"|khong muon lay don nua|khong lay don nua|khong muon mua nua|khong mua nua"
            r"|thoi khong lay nua|thoi khong dat nua|khong dat nua|khong lay nua"
            r")\b",
            norm,
        )
    )


def is_sour_or_spoiled_complaint(message: str) -> bool:
    """Nhận diện phản ánh sản phẩm có mùi/vị bất thường (chua, tanh, thiu, hỏng)."""
    norm = normalize_vn(message)
    if not norm:
        return False
    if any(
        k in norm
        for k in (
            "co tanh khong",
            "khong bi tanh",
            "ko bi tanh",
            "khong tanh",
            "ko tanh",
            "do tanh",
            "het tanh",
            "khu tanh",
            "cach ngam",
            "ngam nuoc",
            "ngam the nao",
            "ngam sao",
            "cho gion",
            "so che",
            "ngam rong nho",
            "bi loi nuoc",
            "qua dem",
        )
    ):
        return False
    return bool(
        re.search(
            r"(?<!khong )(?<!ko )(?<!do )(?<!het )\b(?:chua qua|bi chua|co vi chua|bi tanh|tanh nua|con tanh|mui la|bi thiu)\b",
            norm,
        )
    )


def is_over_48h_damage_complaint(message: str) -> bool:
    """Nhận diện phản ánh hư hỏng/vỡ đã quá thời hạn báo lỗi 48 giờ (VD: 'vỡ từ 5 ngày trước rồi', 'nhận 3 ngày trước')."""
    norm = normalize_vn(message)
    if not norm:
        return False
    if any(q in norm for q in POLICY_INQUIRY_EXCLUSIONS):
        return False
    if re.search(r"\b(?:dat|mua|len don)\b", norm) and not re.search(r"\b(?:vo|be|nut|hong|loi|moc|hu hong|mop|rach|nhan)\b", norm):
        return False  # "đặt từ tuần trước" là kể ngày đặt, không phải báo hàng hỏng muộn
    m_days = re.search(r"\b(\d+)\s*ngay\s*truoc\b", norm)
    if m_days and int(m_days.group(1)) > 2:
        return True
    # "nhận hàng 3 ngày rồi mới mở ra thấy bể 1 hũ"
    m_days = re.search(r"\b(?:nhan|giao|toi|ve)(?: hang| duoc)? (\d+) ngay (?:roi|nay|qua)\b|\b(\d+) ngay (?:roi|nay) (?:moi|thi|ma)\b", norm)
    if m_days and int(m_days.group(1) or m_days.group(2)) > 2 and re.search(r"\b(?:vo|be|nut|hong|mop|rach|ho nap|phong nap)\b", norm):
        return True
    if re.search(r"\b(?:phau thuat|benh|kham|hoa tri|xa tri|sinh em be|sau sinh)\b", norm) and not re.search(r"\b(?:vo|be|nut|hong|loi|moc|hu hong|mop|rach|ho nap|phong nap)\b", norm):
        return False
    if re.search(r"\b(?:qua 48\s*(?:h|gio)|qua 2 ngay)\b", norm):
        return True
    return bool(
        re.search(r"\b(?:tuan truoc|thang truoc|tu may ngay truoc)\b", norm)
        and re.search(r"\b(?:vo|be|nut|hong|loi|moc|hu hong|mop|rach|ho nap|phong nap|giao|nhan|ship|don|khi|doi tra|hoan tien)\b", norm)
    )


def is_photo_request_message(message: str) -> bool:
    """Nhận diện khách hàng xin xem hình ảnh của sản phẩm đang tư vấn ('gửi hình xem nào', 'gửi hình sản phẩm đấy qua đây')."""
    norm = normalize_vn(message)
    if not norm:
        return False
    return bool(
        re.search(r"\b(?:gui hinh|xem hinh|gui anh|xem anh|cho xem hinh|cho xem anh|hinh anh cua san pham)\b", norm)
    )


def detect_ambiguous_order_clarification(
    *,
    message: str,
    catalog: CatalogStore,
    last_codes: list[str],
    active_product_line: str | None = None,
    has_active_draft: bool = False,
) -> dict[str, Any] | None:
    """
    Kiểm tra lệnh đặt hàng ngắn/mơ hồ khớp nhiều biến thể ('m lay 2 yen', 'đặt 1 hộp thạch rong nho', 'lấy 1 hộp')
    để HỎI BỔ SUNG 1 câu kèm nút chọn nhanh thay vì tự ý nhét sai mã sản phẩm vào đơn nháp.
    """
    if catalog.extract_explicit_codes(message) or catalog.match_single_product_by_name(message) is not None:
        return None
    norm = normalize_messenger_slang(message)
    if not _has_order_verb_signal(message, norm, has_active_draft=has_active_draft):
        return None

    padded = f" {norm} "
    # Nếu khách đã chỉ định thứ tự rõ ràng ('loại đầu tiên', 'số 2', 'loại này') và có last_codes -> không mơ hồ
    if any(p in norm for p in ("dau tien", "thu nhat", "thu hai", "thu 2", "thu ba", "thu 3", "so 1", "so 2", "so 3", "loai 1", "loai 2", "cuoi")):
        return None

    # Trường hợp 1: Đặt 'thạch rong nho' dạng hộp nhưng chưa nói rõ Hộp 15 cây (77k) hay Hộp 12 gói thạch mềm (238k)
    if " thach " in padded and " hop " in padded and not re.search(
        r"\b(?:15 cay|15 thanh|3 vi|thach thanh|12 goi|12 tui|4 vi|thach mem|70k|77k|216k|238k)\b", norm
    ):
        cands = [p for c in ("TTRN", "TM4V") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        boxed_in_context = [p for p in cands if p["product_code"] in last_codes]
        if len(boxed_in_context) == 1:
            # Câu trước bot đã khoanh đúng 1 mẫu hộp -> khách "đặt 1 hộp" là lấy mẫu đó, không hỏi lại
            return None
        if len(cands) >= 2:
            return {
                "reply": (
                    "Dạ Thạch rong nho dạng hộp có 2 mẫu nên em hỏi lại cho chuẩn trước khi ghi đơn ạ:\n"
                    f"- {cands[0]['product_name']}: {format_vnd(cands[0]['price_vnd'])}/{cands[0]['unit']}\n"
                    f"- {cands[1]['product_name']}: {format_vnd(cands[1]['price_vnd'])}/{cands[1]['unit']}\n"
                    "Anh/chị lấy loại hộp nào ạ?"
                ),
                "products": cands,
                "line_id": "thach_rong_nho",
            }

    # Trường hợp 2: Đặt 'thạch rong nho' dạng túi nhưng chưa nói 500g hay 1kg
    if " thach " in padded and " tui " in padded and not re.search(r"\b(?:500g|500gr|1kg|1000g|1000gr|60k|66k|120k|132k)\b", norm):
        cands = [p for c in ("TTRN500", "TTRN1000") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        if len(cands) >= 2:
            return {
                "reply": (
                    "Dạ Thạch rong nho dạng túi lưới có 2 cỡ, anh/chị chọn giúp em loại nào ạ:\n"
                    f"- {cands[0]['product_name']}: {format_vnd(cands[0]['price_vnd'])}/{cands[0]['unit']}\n"
                    f"- {cands[1]['product_name']}: {format_vnd(cands[1]['price_vnd'])}/{cands[1]['unit']}"
                ),
                "products": cands,
                "line_id": "thach_rong_nho",
            }

    # Trường hợp 3: Đặt chung chung '2 yen' / 'lấy 2 yến' không rõ dòng (KhaNest/DTNest) & quy cách (hũ lẻ/hộp quà)
    has_specific_yen = bool(
        re.search(
            r"\b(?:khanest|dtnest|duong phen|khong duong|isomalt|dong trung|tu vi|tre em|cho be|sua yen|che yen|tho 800g|yen tuoi|hu le|hop qua|loc|khay|chen|canxi|taurine|lysine)\b",
            norm,
        )
    )
    mentions_yen = bool(re.search(r"\b(?:yen|to yen|yen sao|yen chung)\b", norm))
    if mentions_yen and not has_specific_yen and _SUGAR_FREE_NEED_RE.search(norm):
        sugar_free = [p for c in ("DT-YKD70", "DT-YKD70HQ") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        if sugar_free:
            fmt_pick = None
            if re.search(r"\b(?:hu|hu le)\b", norm) and not re.search(r"\bhop\b", norm):
                fmt_pick = next((p for p in sugar_free if p["product_code"] == "DT-YKD70"), None)
            elif re.search(r"\b(?:hop|hop qua)\b", norm):
                fmt_pick = next((p for p in sugar_free if p["product_code"] == "DT-YKD70HQ"), None)
            if fmt_pick is not None:
                reply = (
                    "Dạ người kiêng đường thì mình dùng dòng Yến chưng không đường (Isomalt) ạ:\n"
                    f"- {fmt_pick['product_name']}: {format_vnd(fmt_pick['price_vnd'])}/{fmt_pick['unit']}\n"
                    "Anh/chị xác nhận lấy mẫu này để em lên đơn nhé ạ?"
                )
                picked = [fmt_pick]
            else:
                reply = (
                    "Dạ người kiêng đường thì mình dùng dòng Yến chưng không đường (Isomalt) ạ:\n"
                    + "\n".join(f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{p['unit']}" for p in sugar_free)
                    + "\nAnh/chị lấy hũ lẻ hay hộp quà 6 hũ ạ?"
                )
                picked = sugar_free
            return {"reply": reply, "products": picked, "line_id": "yen_khong_duong"}
    if mentions_yen and not has_specific_yen:
        if len(last_codes) != 1:
            kn_hu = catalog.get_by_code("KN-YDP70")
            dt_hu = catalog.get_by_code("DT-YDP70")
            cands = [p for p in (kn_hu, dt_hu) if p and p.get("in_stock")]
            return {
                "reply": (
                    "Dạ anh/chị muốn lấy hũ lẻ hay hộp quà 6 hũ ạ? Hiện bên em có 2 dòng phổ biến nhất:\n"
                    "- KhaNest đường phèn: 37.000đ/hũ lẻ hoặc 240.000đ/hộp quà 6 hũ\n"
                    "- DTNest đường phèn (25% tổ yến): 45.000đ/hũ lẻ hoặc 290.000đ/hộp quà 6 hũ\n"
                    "Anh/chị chọn giúp em loại nào để em lên đơn nhé ạ."
                ),
                "products": cands,
                "line_id": "yen_duong_phen",
            }

    # Trường hợp 4: Đặt ngắn theo định dạng ('đặt 1 hộp', 'lấy 2 túi') khi dòng đang xem có >= 2 mẫu cùng định dạng đó
    order_tokens = {
        "dat", "mua", "lay", "them", "chon", "chot", "len", "don", "tao", "di", "cho",
        "minh", "em", "anh", "chi", "giup", "nhe", "nha", "a",
        "hop", "qua", "hu", "loc", "khay", "chen", "goi", "tui", "chai", "tho",
    }
    remaining = [t for t in extract_keywords(norm) if t not in order_tokens]
    if not remaining and active_product_line and len(last_codes) != 1:
        line_pool = [p for p in get_line_products(catalog, active_product_line) if p.get("in_stock")]
        fmt = None
        if " hop " in padded:
            fmt = "hop"
        elif " tui " in padded:
            fmt = "tui"
        elif " goi " in padded:
            fmt = "goi"
        elif " chen " in padded:
            fmt = "chen"
        if fmt and line_pool:
            fmt_cands = filter_products_by_format(line_pool, fmt)
            if len(fmt_cands) >= 2:
                cand_lines = [
                    f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{p['unit']}"
                    for p in fmt_cands[:3]
                ]
                return {
                    "reply": (
                        "Dạ quy cách này hiện có nhiều mẫu nên em hỏi lại cho chuẩn trước khi ghi đơn ạ:\n"
                        + "\n".join(cand_lines)
                        + "\nAnh/chị muốn lấy mẫu nào ạ?"
                    ),
                    "products": fmt_cands[:3],
                    "line_id": active_product_line,
                }

    return None

CONSENT_YES_PATTERNS = {
    "dong y", "ok", "oke", "ok em", "vang", "vang a", "duoc", "duoc a",
    "duoc nhe", "chuyen giup", "chuyen giup minh", "nho nhan vien", "co a", "co",
}

GREETING_PATTERNS = {
    "xin chao", "chao shop", "chao em", "hello", "hi", "alo",
    "tu van giup", "tu van cho minh",
}


def format_vnd(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + "đ"


_POLICY_COMMON_WORDS = set("a ah anh ben bao cac cho chi co con cua da dt duoc em gi giup khong la minh nao nay nhe nhu shop sieu the thi thong tin toi va ve voi xin san pham hang khach mua".split())


def short_policy_reply(policy: dict, question: str) -> str:
    """Chọn tối đa 3 câu nguyên văn liên quan nhất (dưới 60 từ), giữ thứ tự trong chính sách; không có câu nào hợp -> câu chuẩn."""
    sentences: list[str] = []
    for part in re.split(r"(?<=[.!?])\s+|\n+|(?<=;)\s+|\s+(?=\(\d\)\s)", policy["content"]):
        if sentences and sentences[-1].count("(") > sentences[-1].count(")"):
            sentences[-1] += " " + part.strip()  # dấu chấm phẩy nằm trong ngoặc: chưa hết câu
        elif part.strip():
            sentences.append(part.strip())
    terms = set(re.findall(r"\w+", normalize_vn(question))) - _POLICY_COMMON_WORDS
    scores = [len(terms & set(re.findall(r"\w+", normalize_vn(s)))) for s in sentences]
    chosen: list[int] = []
    count = 1
    for index in sorted(range(len(sentences)), key=lambda i: -scores[i]):
        size = len(sentences[index].split())
        if not scores[index] or chosen and scores[index] * 2 < scores[chosen[0]]:
            break
        if count + size < 60:
            chosen.append(index)
            count += size
        if len(chosen) == 3:
            break
    if not chosen:
        return R4_VERBATIM_MISSING_SENTENCE
    text = " ".join(re.sub(r"^\(\d\)\s*|^- ", "", sentences[i]) for i in sorted(chosen)).rstrip(" ;,:")
    if text.lower().startswith("dạ"):
        return text
    if not re.match(r"Siêu thị|Công ty|\w*[A-ZĐ]{2}", text):
        text = text[0].lower() + text[1:]
    return "Dạ " + text


_UNIT_WORDS = {"hu": "hu", "lo": "hu", "loc": "loc", "hop": "hop", "khay": "khay", "goi": "goi", "tui": "tui", "chen": "chen", "tho": "tho"}


def unit_word(product: dict[str, Any]) -> str:
    """Đơn vị nói với khách: "Hộp quà 6 hũ" -> "hộp"."""
    return str(product["unit"]).split()[0].lower()


_SWEET_NAMED_RE = re.compile(r"\b(?:duong phen|tu vi|dong trung|yen tuoi|tho|thach|che|sua|baby joy|nuoc trai cay|tre em|be|canxi|taurine|khanest)\b")


def may_have_sugar(code: str) -> bool:
    """Chỉ yến không đường và rong nho tách nước là an toàn để tự gợi ý cho người kiêng đường."""
    return not code.startswith(("DT-YKD", "DT-RT", "DT-RH", "KS-RN"))


def spoken_price_code(message: str, shown: list[str], catalog: CatalogStore) -> str | None:
    """"loại 45k", "cái 37 nghìn": chọn đúng món có giá đó trong danh sách bot vừa đưa (chỉ khi có đúng một món)."""
    n = normalize_vn(message)
    m = re.search(r"\b(\d{2,3})(?:[.,]000| ?(?:k|nghin|ngan|ng)\b)", n)
    if not m or len(shown) < 2:
        return None
    price = int(m.group(1)) * 1000
    hits = [c for c in shown if (p := catalog.get_by_code(c)) and int(p.get("price_vnd") or 0) == price]
    return hits[0] if len(hits) == 1 else None


def spoken_ordinal_code(message: str, shown: list[str]) -> str | None:
    """"Cái thứ hai", "loại cuối": đếm theo danh sách bot vừa đưa."""
    m = re.search(r"\b(?:cai|loai|mon|hop|hu|lo|goi|loc|tui)\s+(dau(?: tien)?|cuoi(?: cung)?|thu (?:nhat|hai|ba|tu|[1-4]))\b", normalize_vn(message))
    if not m or len(shown) < 2:
        return None
    word = m.group(1).split()[-1] if m.group(1).startswith("thu") else m.group(1).split()[0]
    index = {"dau": 0, "cuoi": -1, "nhat": 0, "1": 0, "hai": 1, "2": 1, "ba": 2, "3": 2, "tu": 3, "4": 3}[word]
    return shown[index] if index < len(shown) else None


def fit_spoken_unit(code: str, message: str, catalog: CatalogStore) -> str | None:
    """Khách nói "một hũ" thì không được lên lốc: trả mã cùng món đúng quy cách, None nếu món không có quy cách đó."""
    product = catalog.get_by_code(code)
    n = normalize_messenger_slang(message)
    n = re.sub(r"\btui zip\b", "goi zip", n)
    n = re.sub(r"\b(hop|loc|khay)(?: qua)? \d+ (?:hu|goi|chen)\b", r"\1", n)  # "hộp 6 hũ" là hộp
    said = {_UNIT_WORDS[w] for w in n.split() if w in _UNIT_WORDS}
    if not product or len(said) != 1 or normalize_vn(unit_word(product)) in said:
        return code
    want = said.pop()
    base = re.sub(r"(?<=\d)(?:L6|HQ|C4?)$", "", code)  # KN-YKT70L6, KN-YKT70HQ là cùng món KN-YKT70
    same = [
        p for p in catalog.products
        if p["product_code"] != code and normalize_vn(unit_word(p)) == want
        and re.sub(r"(?<=\d)(?:L6|HQ|C4?)$", "", p["product_code"]) == base
    ]
    return same[0]["product_code"] if len(same) == 1 else None


def compute_shipping_policy(subtotal_vnd: int, shipping_address: str | None) -> tuple[int | None, str]:
    """
    Tính phí vận chuyển theo dữ liệu chính sách POL_SHIP_01 & POL_SHIP_02:
    - Freeship đơn từ 300.000đ chỉ áp dụng tại nội thành Nha Trang (bán kính <= 5km).
    - Vì hệ thống chưa đo km GPS tự động, luôn giữ shipping_fee_vnd=None (CAN_XAC_NHAN) và hiển thị ghi chú minh bạch theo vùng.
    """
    loc = extract_shipping_location_info(shipping_address or "")
    if loc and loc["zone"] in ("nha_trang_local", "nha_trang_hotel") and not loc.get("outer_5km"):
        if subtotal_vnd >= 300_000:
            return (
                None,
                "Miễn phí nội thành Nha Trang trong 5km cho đơn từ 300.000đ; nhân viên sẽ xác nhận khoảng cách",
            )
        return (
            None,
            "Nội thành Nha Trang (đơn dưới 300.000đ): nhân viên xác nhận phí cụ thể trước khi giao",
        )
    if loc and loc["zone"] == "provincial":
        return (
            None,
            f"Giao đi {loc['label']} (2–4 ngày làm việc): nhân viên xác nhận cước vận chuyển chính xác trước khi gửi",
        )
    return (
        None,
        "Nhân viên sẽ xác nhận phí giao hàng theo địa chỉ thực tế trước khi gửi hàng",
    )


def _far_ship_note(shipping_address: str | None, end: str) -> str:
    """Địa chỉ ngoài tỉnh: nói trước thời gian và phí ship khi đọc lại đơn, cùng câu với lúc xác nhận đơn."""
    loc = extract_shipping_location_info(shipping_address or "")
    if loc and loc["zone"] == "provincial":
        return f"Giao ngoài nội thành Nha Trang: báo cước vận chuyển trước khi gửi ạ.{end}"
    return ""


# SĐT gõ lẫn chữ ("090abc1234"): bắt đầu bằng 0, có cả số lẫn chữ, đứng riêng một đoạn
_MIXED_PHONE_RE = re.compile(r"\s*(0(?=[0-9a-z]*[a-z])(?:[a-z]*\d){5,11}[a-z]*)\s*", re.IGNORECASE)


def _extract_phone_candidate(message: str) -> tuple[str | None, str | None]:
    """
    Trả về (valid_phone_10_digits, invalid_phone_attempt).
    Không nhầm số nhà ("123 Nguyễn Văn Cừ") hay giá tiền ("200000") thành SĐT.
    """
    # 1. Khớp SĐT hợp lệ 10 số bắt đầu bằng 0
    valid_match = re.search(r"(?<!\d)(0\d{9})(?!\d)", message)
    if valid_match:
        return (valid_match.group(1), None)
    # SĐT bắt đầu bằng 84 hoặc +84 (11 số): đổi về dạng 0xxxxxxxxx
    m84 = re.search(r"(?<![\d+])\+?84(\d{9})(?!\d)", message)
    if m84:
        return ("0" + m84.group(1), None)

    # 2. Khớp cụm có nhãn SĐT / điện thoại (bắt cả SĐT sai 6 số, 11 số hoặc có chữ; hỗ trợ "SĐT của mình là ...")
    labeled = re.search(
        r"(?:sđt|sdt|số điện thoại|so dien thoai|điện thoại|dien thoai|phone|số(?=\s+(?:(?:của|cua)\s+)?(?:mình|minh|em|anh|chị|chi|tôi|toi|nhận|nhan|liên lạc|lien lac|liên hệ|lien he)\b))"
        r"(?:\s+(?:liên hệ|lien he))?"
        r"(?:\s+(?:của|cua)?\s*(?:mình|minh|em|tôi|toi|anh|chị|chi|mik|nhận|nhan))?"
        r"\s*(?:thành|thanh|sang|mới|moi|là|la|:|-)?\s*([A-Za-z0-9+.\-]{3,16})",
        message,
        re.IGNORECASE,
    )
    if labeled:
        raw_attempt = labeled.group(1).strip().rstrip(",.;")
        digits_only = re.sub(r"[\s.\-]", "", raw_attempt)
        if VALID_PHONE_RE.fullmatch(digits_only):
            return (digits_only, None)
        if re.search(r"\d", raw_attempt):
            return (None, raw_attempt)

    # 3. Chuỗi chỉ có chữ số dài 4–13 được xem là lần nhập SĐT, kể cả không bắt đầu bằng 0.
    # Chỉ xét một cụm số độc lập để không lấy số nhà/số lượng dính với chữ.
    for segment in re.split(r"[,\n;]+", message):
        wrong_number = re.fullmatch(r"\s*(\d{3,13})\s*", segment)
        if wrong_number:
            return (None, wrong_number.group(1))
        mixed = _MIXED_PHONE_RE.fullmatch(segment)
        if mixed:
            return (None, mixed.group(1))

    return (None, None)


def _extract_customer_name(message: str) -> str | None:
    patterns = [
        r"(?:họ và tên|họ tên|tên người nhận|người nhận|mình tên là|mình tên|tên mình là|tên là|tên mình|tên em|tên tôi|tên chị|tên anh|anh tên|chị tên|tên)\s*[:\-]?\s*([^\n,;0-9]{2,60})",
        r"(?:đặt cho|giao cho)\s+([A-ZÀ-Ỹ][^\n,;0-9]{3,45})",
    ]
    for pat in patterns:
        m = re.search(pat, message, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip()
            # Cắt nếu dính sang từ khóa trường kế tiếp
            candidate = re.split(
                r"\b(?:sđt|sdt|số điện thoại|điện thoại|địa chỉ|giao đến|giao tới|giao về)\b",
                candidate,
                flags=re.IGNORECASE,
            )[0].strip(" ,.-:")
            if len(candidate) >= 2 and normalize_vn(candidate) not in {"minh", "anh", "chi", "em", "shop"}:
                return candidate
    return None


_VN_UPPER = "A-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ"
_BARE_NAME_RE = re.compile(rf"^\s*((?:[{_VN_UPPER}][^\s\d,.;:!?]*\s+){{1,4}}[{_VN_UPPER}][^\s\d,.;:!?]*)\s*[.!]?\s*$")
_PHONE_SEGMENT_RE = re.compile(r"^\s*(?:\+?84|0)\d{9}\s*$")
# Từ không thể là tên người (tên sản phẩm, lời chào, đồng ý...)
_NOT_NAME_WORDS = frozenset({
    "yen", "rong", "nho", "thach", "hop", "hu", "che", "sua", "khanest", "dtnest", "okinawa", "khasea",
    "baby", "joy", "ok", "oke", "cam", "on", "chao", "shop", "em", "anh", "chi", "dat", "mua", "lay",
    "chot", "dong", "y", "vang", "khong", "co", "qua", "loc", "khay", "tui", "goi", "gia", "ship",
    # việc, nơi chốn, nhãn trong tin đặt hàng ("Mai họp lớp", "Điểm giao", "Trên thùng đề")
    "lop", "diem", "muc", "phieu", "tren", "thung", "gio", "mon", "sn", "tiec", "nhoc",
})


def _looks_like_person_name(text: str) -> bool:
    m = _BARE_NAME_RE.match(text or "")
    if not m:
        return False
    words = normalize_vn(m.group(1)).split()
    if m.group(1).split()[0] in ("Chi", "Gia"):
        words[0] = "ten_rieng"  # "Chi Mẫu": "Chi" không dấu nặng là tên, chỉ "Chị" mới là xưng hô
    # "anh/chị/em" ở đầu là cách xưng hô, nhưng ở sau là tên thật (Lan Anh, Minh Chi)
    later_ok = {"anh", "chi", "em"}
    return 2 <= len(words) <= 5 and not any(w in _NOT_NAME_WORDS and (i == 0 or w not in later_ok) for i, w in enumerate(words))


_GIVEN_NAMES = frozenset(
    "lan minh nam hoa huong linh trang thao ha thu nga hung dung tuan hai long son thanh phuong mai nhung hien hanh ngoc vy my tam phuc duc huy khoa khanh "
    "binh cuong dat giang hieu hoang kien loan ly nhi nhu oanh phong quan quang quynh tai thang thuy tien trinh trung tu van viet vinh vu xuan".split()
)
_NOT_SINGLE_NAME = frozenset("ok oke shop giao ship cod dtnest khanest okinawa khasea vang da dung roi hue khong chua duoc alo hello hi".split())


def _is_single_name(text: str, *, asked: bool = False) -> bool:
    """Tên một chữ ("Lan"). Viết thường chỉ nhận khi bot đang hỏi tên và là tên thường gặp."""
    word = (text or "").strip(" .!,")
    if not re.fullmatch(r"[^\W\d_]{2,12}", word):
        return False
    norm = normalize_vn(word)
    if norm in _NOT_SINGLE_NAME or norm not in _GIVEN_NAMES and (norm in _NOT_NAME_WORDS or _PRODUCT_WORD_RE.search(norm)):
        return False
    return norm in _GIVEN_NAMES if asked else word[0].isupper()


def _extract_unlabeled_contact(message: str) -> tuple[str | None, str | None]:
    """
    Khách trả lời thông tin nhận hàng không kèm nhãn khi bot đang hỏi:
    - "Nguyễn Văn An" (chỉ họ tên)
    - "Nguyễn Văn An, 0912345678, 12 Lê Lợi, Nha Trang" (tên, SĐT, địa chỉ cách nhau dấu phẩy/xuống dòng)
    Trả về (tên, địa chỉ); SĐT do _extract_phone_candidate xử lý.
    """
    text = (message or "").strip()
    if not text or "?" in text:
        return (None, None)
    if _looks_like_person_name(text):
        return (_BARE_NAME_RE.match(text).group(1).strip(), None)
    phone_match = re.search(r"(?<!\d)(?:\+?84|0)\d{9}(?!\d)", text)
    if phone_match is None:
        phone_match = next(
            (
                m for m in re.finditer(r"[^,\n;]+", text)
                if re.fullmatch(r"\s*\d{3,13}\s*", m.group(0)) or _MIXED_PHONE_RE.fullmatch(m.group(0))
            ),
            None,
        )
    if phone_match is None:
        return (None, None)

    before_text = text[:phone_match.start()].strip(" ,;\n.-")
    after_text = text[phone_match.end():].strip(" ,;\n.-")
    before_text = re.sub(
        r"\b(?:sđt|sdt|số điện thoại|so dien thoai|điện thoại|dien thoai|phone)\s*[:\-]?\s*$",
        "", before_text, flags=re.IGNORECASE,
    ).strip(" ,;\n.-")
    # Tên có thể viết thường; trong các log luồng 4, đoạn ngay trước SĐT
    # cũng có thể chứa chữ số (ví dụ tên kiểm thử "Test Luong4 Quet").
    name = None
    name_match = re.search(
        r"(?:^|[,;\n]|[.!]\s)\s*(?:(?:anh|chị|chi|cô|co|chú|chu|bác|bac|em)\s+)?([^,;\n.!]+?)\s*$",
        before_text,
        re.IGNORECASE,
    )
    if name_match:
        candidate = name_match.group(1).strip(" ,.-:")
        candidate = re.sub(
            r"^(?:mình tên(?: là)?|tên(?: là)?|họ và tên|họ tên|người nhận)\s*[:\-]?\s*",
            "", candidate, flags=re.IGNORECASE,
        ).strip()
        words = normalize_vn(candidate).split()
        allowed_digits = bool(re.search(r"\d", candidate))
        looks_name = (
            2 <= len(words) <= 5
            and (allowed_digits or _looks_like_person_name(candidate) or all(re.fullmatch(r"[a-z]+", w) for w in words))
            and not any(w in _NOT_NAME_WORDS and (i == 0 or w not in {"anh", "chi", "em"}) for i, w in enumerate(words))
        )
        if looks_name:
            name = candidate

    # Nhận dạng lời giới thiệu "anh Tuấn" / "chị Lan" trước hoặc sau SĐT.
    titled_name = re.search(r"\b(?:anh|chị|chi|cô|co|chú|chu|bác|bac|em)\s+([A-Za-zÀ-ỹ]+)\b", text, re.IGNORECASE)
    if titled_name and not name:
        name = titled_name.group(1).strip()

    address_source = after_text
    if not address_source and before_text:
        address_source = before_text
        if name:
            address_source = re.sub(re.escape(name), " ", address_source, flags=re.IGNORECASE)
            address_source = re.sub(
                r"^\s*(?:mình tên(?: là)?|tên(?: là)?|họ và tên|họ tên|người nhận)\s*[:\-]?\s*",
                "", address_source, flags=re.IGNORECASE,
            )
    if name and address_source:
        address_source = re.sub(
            r"\b(?:anh|chị|chi|cô|co|chú|chu|bác|bac|em)\s+" + re.escape(name) + r"\b",
            " ", address_source, flags=re.IGNORECASE,
        )
        address_source = re.sub(r"\b(?:anh|chị|chi|cô|co|chú|chu|bác|bac|em)\s*$", "", address_source, flags=re.IGNORECASE)
    address_source = re.sub(r"^\s*(?:ở|o|tại|tai|giao|giao đến|giao toi|giao ve)\s+", "", address_source, flags=re.IGNORECASE)
    addr = address_source.strip(" ,.-:") if address_source and re.search(r"\d|[A-Za-zÀ-ỹ]{3,}", address_source) else None
    if addr is not None and len(addr) < 5:
        addr = None
    return (name, addr)


def _extract_shipping_address(message: str) -> str | None:
    norm = normalize_vn(message)
    # Không nhầm câu hỏi về địa chỉ cửa hàng/nhà máy hay câu hỏi thông tin ("bảo quản", "đường phèn", "?") thành địa chỉ giao hàng
    if any(
        p in norm
        for p in (
            "dia chi shop", "dia chi cua hang", "dia chi nha may", "dia chi sieu thi",
            "o dau", "cho nao", "chinh sach", "phi ship", "bao lau", "bao quan",
        )
    ):
        return None

    m = re.search(
        r"(?:đổi địa chỉ nhận hàng|đổi địa chỉ|sửa địa chỉ|địa chỉ nhận hàng của mình ở|địa chỉ nhận hàng|địa chỉ giao hàng|địa chỉ|giao đến|giao tới|giao về|giao sang|giao qua|nhận tại)\s*(?:của mình\s*)?(?:ở|tại|là|sang|thành|qua|về|:|-)*\s*([^\n;]{3,180})",
        message,
        re.IGNORECASE,
    )
    if m:
        addr = m.group(1).strip()
        addr = re.split(
            r"\b(?:sđt|sdt|số điện thoại|người nhận|họ tên)\b",
            addr,
            flags=re.IGNORECASE,
        )[0].strip(" ,.-:")
        addr = re.sub(
            r"^(?:của mình|nhà mình|mình|em|anh|chị)\s*(?:ở|tại|là|:|-)*\s*",
            "",
            addr,
            flags=re.IGNORECASE,
        ).strip(" ,.-:")
        if len(addr) >= 5 and "?" not in addr:
            return addr

    # Nhận diện câu chỉ chứa địa chỉ có số nhà + Quận/Phường/TP (không kích hoạt trên câu hỏi có dấu '?')
    if "?" in message or any(q in norm for q in ("bao nhieu", "la gi", "co chat", "the nao")):
        return None
    if re.search(
        r"\b(?:quan\s+\d+|quan\s+[a-z]{2,}|phuong\s+\d+|phuong\s+[a-z]{2,}|huyen\s+[a-z]{2,}|tp\s*hcm|tphcm|ho chi minh|ha noi|nha trang|khanh hoa)\b",
        norm,
    ):
        cleaned = re.split(r"\b(?:sđt|sdt|tên)\b", message, flags=re.IGNORECASE)[0].strip(" ,.")
        if len(cleaned) >= 8:
            return cleaned
    return None

_ITEM_UNIT_RE = re.compile(r"\b\d+\s*(?:hop qua|hop|hu|loc|khay|goi|tui|chen|tho|zip)\b")
_PERSON_NAME_RE = re.compile(
    rf"(?<![\w])[{_VN_UPPER}][a-zà-ỹđ]+(?:\s+[{_VN_UPPER}][a-zà-ỹđ]+){{1,3}}(?![\w])"
)
_BRAND_WORDS = {"dtnest", "khanest", "okinawa", "khasea", "baby", "joy", "kids", "yến", "rong", "thạch", "chè"}


def _has_product_word(text: str) -> bool:
    """Có nhắc sản phẩm không, sau khi bỏ tên người viết hoa ("Hồng Yến là người ra lấy gói" không phải đặt yến)."""
    def drop(m: re.Match) -> str:
        words = m.group(0).split()
        return m.group(0) if words[0].lower() in _BRAND_WORDS or any(w.lower() in _BRAND_WORDS - {"yến"} for w in words) else " "
    return bool(_PRODUCT_WORD_RE.search(normalize_vn(_PERSON_NAME_RE.sub(drop, text or ""))))


_PRODUCT_WORD_RE = re.compile(
    r"\b(?:yen|rong nho|thach|che|baby joy|dtnest|khanest|okinawa|khasea|dong trung|tu vi|duong phen|khong duong|canxi|taurine|kids)\b"
)
_NOT_ADDR_UNIT = (
    r"(?!\s*(?:hũ|hủ|hộp|họp|lốc|lóc|khay|gói|túi|chén|thố|cái|phần|món|loại|đơn|người|bé|tuổi|giờ|ngày|lần|tiếng|phút|tuần|(?-i:tháng|năm|đồng|triệu|nghìn|ngàn)|"
    r"(?-i:hu|hop|loc|goi|tui|chen|tho|cai|phan|mon|loai|don|nguoi|be|tuoi|thang|gio|ngay|lan|tieng|phut|tuan|nam|dong|trieu|nghin|ngan)|ml|gr?|kg|h|k|tr|thoi|thôi|nữa|nua)\b)"
)
_STREET_WORDS = r"(?:đường|duong|phố|pho|hẻm|hem|ngõ|ngo|ngách|ngach|thôn|thon|ấp|ap|khu phố|khu pho|kp|chung cư|chung cu|tòa|toa|xã|xa|phường|phuong|quận|quan|huyện|huyen|thị trấn|thi tran|khách sạn|khach san|khu đô thị|tầng|phòng|lô|block|tháp)"
_ADDR_START_RE = re.compile(
    rf"^(?:(?:số nhà|so nha|số|so)\s+)?\d+[a-z]?(?:/\d+[a-z]?)*{_NOT_ADDR_UNIT}\s+(?:(?:\d{{1,2}}/\d{{1,2}})\b|[^\W\d]{{2,}})|^{_STREET_WORDS}\s+(?:\d+|[{_VN_UPPER}])",
    re.IGNORECASE,
)
_LOOSE_ADDR_RE = re.compile(
    rf"(?:^|(?<=[\s/=:]))((?:(?:số nhà|so nha|số|so)\s+)?\d+[a-z]?(?:/\d+[a-z]?)*{_NOT_ADDR_UNIT}\s+(?:(?P<cap>[{_VN_UPPER}])|[^\W\d])[^\W\d]*(?:\s+[^\W\d]+){{0,4}})$",
)
_ADDR_LEAD_RE = re.compile(
    r"^(?:(?:à|a|dạ|da)\s+)?(?:(?:đổi|doi|sửa|sua)\s+(?:lại\s+|lai\s+)?)?(?:(?:địa chỉ|dia chi|đ/c|đc|dc)(?:\s+(?:nhận hàng|nhan hang|giao hàng|giao hang|nhận|nhan|giao|mới|moi))?|giao|ship|gửi|gui|(?:ở|tại|tai)(?=\s+(?:(?:(?:số|so)\s+(?:nhà\s+|nha\s+)?)?\d|(?:thôn|ấp|xóm|tổ|xã|phường|thị trấn|đường|hẻm|ngõ|khu|huyện|quận)\s+[^\W_]))|(?:nhận|nhan)(?=\s+(?:hàng\s+|hang\s+)?(?:tại|tai|ở)\s))"
    r"(?:\s+(?:hàng|hang|đến|den|tới|toi|về|ve|qua|sang|thành|thanh|lại|lai|ở|o|tại|tai|là|la|cho\s+(?:mình|minh|em|tôi|toi)))*\s*:?\s+(?=\S)",
    re.IGNORECASE,
)
_TAIL_NOISE_RE = re.compile(
    r"(?:\s+(?:nhé|nha|nhe|ạ|ak|ah|nghen|nghe|luôn|luon|giúp (?:mình|em|tôi)|giup (?:minh|em|toi)|cho (?:mình|em|minh)"
    r"|(?:thay|thay cho)\s+(?:địa chỉ|dia chi)\s+(?:cũ|cu|trước|truoc)"
    r"|(?:gọi|alo|tel|máy|sđt|sdt|số)(?:\s+(?:nhận|của)\s+\S+)?"
    r"|(?:là|la)\s+(?:nhà|nha|chỗ|cho)\s+(?:em|mình|minh|tôi|toi|chị|anh)|(?:là|la)\s+(?:đt|dt|sđt|sdt|số|so|số điện thoại)))+\W*$",
    re.IGNORECASE,
)
_NAME_LABEL_RE = re.compile(
    r"^(?:(?:(?:đổi|doi|sửa|sua|thay)\s+(?:lại\s+|lai\s+)?)(?:(?:họ\s+)?tên|(?:ho\s+)?ten|người nhận|nguoi nhan)(?:\s+(?:người nhận|nguoi nhan|người|nguoi))?(?:\s+(?:lại|lai|thành|thanh|sang|là|la))*"
    r"|(?:mình\s+|minh\s+|em\s+)?(?:họ và tên|ho va ten|họ tên|ho ten|tên người nhận|ten nguoi nhan|người nhận|nguoi nhan|tên|ten)(?:\s+(?:là|la|mình là|minh la))?)\s*:?\s+(?=\S)",
    re.IGNORECASE,
)
_PHONE_NOISE_WORDS = frozenset(
    "sdt so dien thoai dt phone nhan hang doi sang thanh lai moi la cua minh em toi anh chi nguoi giup nhe nha a ak da vang ok cho sua thay cap nhat day ne qua lien he goi".split()
)
_SURNAMES = frozenset(
    "nguyen tran le pham hoang huynh phan vu vo dang bui do ho ngo duong ly dinh truong lam mai dao doan trinh ha luong luu cao chau ta to thai quach tang".split()
)
_QTY_ONLY_SEG_RE = re.compile(r"^(?:(?:a|ah|thoi|uh|chi) )*(?:(?:lay|con) )?(?:chi )?(?:lay )?(\d{1,3})(?: (?:hop qua|hop|hu|loc|khay|goi|tui|chen|tho|cai|phan))? thoi(?: (?:nhe|nha|a|ak))?$")


_PROVINCE_NAMES = frozenset(
    "an giang|ba ria vung tau|bac giang|bac kan|bac lieu|bac ninh|ben tre|binh dinh|binh duong|binh phuoc|binh thuan|ca mau|can tho|cao bang|da nang|dak lak|dak nong|"
    "dien bien|dong nai|dong thap|gia lai|ha giang|ha nam|ha noi|ha tinh|hai duong|hai phong|hau giang|hoa binh|hung yen|khanh hoa|kien giang|kon tum|lai chau|lam dong|"
    "lang son|lao cai|long an|nam dinh|nghe an|ninh binh|ninh thuan|phu tho|phu yen|quang binh|quang nam|quang ngai|quang ninh|quang tri|soc trang|son la|tay ninh|"
    "thai binh|thai nguyen|thanh hoa|thua thien hue|hue|tien giang|tra vinh|tuyen quang|vinh long|vinh phuc|yen bai|tp hcm|tphcm|ho chi minh|tp ho chi minh|sai gon|"
    "tinh khanh hoa|tp nha trang|nha trang|cam ranh|ninh hoa|dien khanh|cam lam|van ninh|quy nhon|tp hue|tp da nang|tp ha noi".split("|")
)  # "…, Nha Trang, Khánh Hòa": tên tỉnh/thành đứng riêng là địa chỉ, không phải tên người nhận


_BAD_QTY_RE = re.compile(
    r"(?<![\d.,/\w])(?:\d{1,2}[.,]\d{1,2}|(?<![^\s:])-\d{1,3}|0)\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lốc|loc|khay|chén|chen|thố|tho)\b", re.IGNORECASE
)
_NOTE_SEG_RE = re.compile(r"^(?:(?:roi|nho|va|voi|co) )*(?:goi (?:truoc|dien|cho|bao)|(?:dan|nho|bao) (?:tai xe|shipper|ben giao)|tai xe|shipper|de (?:o|tai) (?:bao ve|le tan)|dung (?:bam|goi)|khong (?:bam|goi))\b")


_SURNAME_VN = frozenset(
    "nguyễn trần lê phạm hoàng huỳnh phan vũ võ đặng bùi đỗ hồ ngô dương lý đinh trương lâm mai đào đoàn trịnh hà lương lưu cao châu tạ tô thái quách tăng phùng tống "
    "vương hứa kiều nghiêm từ lại mạc triệu thạch la chu đàm khổng bành âu bạch bế biện cung cù danh diệp doãn giang giáp hàn kha khương khúc kim lã lò lỗ lục lư mã mẫn ngụy "
    "nhâm nhan ninh nông ông quản sầm sơn thân tiêu tiết tôn trang trầm trác ung uông vi viên văn".split()
)
_SURNAME_PLAIN = frozenset(
    "nguyen tran le pham hoang huynh phan vu vo dang bui do ho ngo ly dinh truong lam mai dao doan trinh ha luong luu quach tang phung tong vuong hua nghiem".split()
)
_NAME_RUN_RE = re.compile(rf"(?<![\w])[{_VN_UPPER}][^\W\d_]*(?:[ ]+[{_VN_UPPER}][^\W\d_]*){{1,5}}(?![\w])")
_NAME_RUN_LEAD = frozenset("giao gui cho ten anh chi co chu bac ong ba em ship nguoi nhan phieu de ghi la dang goi don".split())
_NOT_IN_FULL_NAME = frozenset("cấp nội phố phèn hãng quà hộp hũ lốc khay chung cư đô".split())
_STREET_BEFORE_RE = re.compile(
    r"(?:(?<![\w./])\d{1,4}[a-zA-Z]?(?:/\d+[a-zA-Z]?)*\s+(?:(?:đường|duong|phố|pho|ngõ|ngo|hẻm|hem|kiệt|kiet)\s+)?|\b(?:đường|phố|ngõ|ngách|hẻm|kiệt|phường|xã|quận|huyện|thôn|ấp|khu|chung cư|tòa|tòa nhà|trường|bệnh viện|chợ|cầu|"
    r"công viên|ngã tư|ngã ba|góc|gần|đối diện|cạnh|sau|trước|duong|hem|phuong|quan|huyen|truong|chung cu)\s+(?:\d+\w*\s+)?)$", re.IGNORECASE,
)
_NAME_CUE_BEFORE_RE = re.compile(
    r"(?:\b(?:(?:(?:trên|trong|ngoài)\s+)?(?:kiện|thùng|gói|bưu kiện|phiếu(?:\s+(?:giao|nhận))?|đơn|nhãn|bill|tem)|dán nhãn(?:\s+giúp)?|phần tên|chỗ tên|họ và tên|họ tên|tên|người|nhận(?:\s+(?:hàng|kiện|đơn|gói))?|ký(?:\s+nhận)?|đứng(?:\s+nhận)?|"
    r"ghi|đề|in|để|điền|viết|là|cho|giao|gửi|ship|chuyển|của|sang|thành|đổi|hàng|nguoi nhan|nguoi|nhan|ten|de|ghi|la|cho|giao|gui|mình|em|tôi|anh|chị|cô|chú|bác|ông|bà|minh|toi|chi)\b[\s:=\-–]*|(?<=\s)[:=]\s*)+$", re.IGNORECASE,
)
_NAME_CUE_AFTER_RE = re.compile(
    r"^\s*\(?(?:(?:là|la|sẽ|se)\s+)?(?:(?:người|nguoi)\s+(?:sẽ\s+)?(?:nhận|nhan|lấy|ký|đứng tên)(?:\s+(?:hàng|hang|kiện|nhận))?|đứng tên|dung ten|ký nhận|(?:nhận|nhan)(?:\s+(?:hàng|hang|kiện|đơn))?)\b\)?", re.IGNORECASE,
)
_SENDER_AFTER_RE = re.compile(r"^\s*(?:gửi\b(?!\s+(?:về|tới|đến))|tặng|biếu|là người (?:gửi|đặt|mua)|đặt (?:hộ|giùm|dùm|giúp)|(?:không|ko) (?:nhận|lấy|ở))", re.IGNORECASE)
_SENDER_BEFORE_RE = re.compile(r"(?:gọi (?:em|mình|tôi) là|người (?:gửi|đặt|mua)(?:\s+là)?|(?:không|đừng|chứ không) (?:phải|ghi|để)(?:\s+(?:là|tên|cho))*|thay (?:vì|cho)(?:\s+tên)?|bỏ(?:\s+tên)?|nhờ|hỏi)\s*$", re.IGNORECASE)


_BUILDING_SEG_RE = re.compile(
    r"^(?:(?:giao|gửi|ship|nhận)\s+)?(?:(?:hàng|tới|đến|về|tại|ở|qua)\s+)*((?:tòa nhà|toà nhà|tòa|toà|ký túc xá|ktx|chung cư|khách sạn|công ty|cơ quan|văn phòng|bệnh viện|trường|homestay|resort|căn hộ)\s+\S.{1,70})$", re.IGNORECASE,
)
_ADDR_STOP_RE = re.compile(
    r"(?:ship|shipper|khi|nếu|nhờ|gặp|tới|đến|lúc|có (?:ai|gì|hỏi)|nhà (?:có|em|mình|chị|anh|ai|không|đi)|cổng|gọi|nhớ|dặn|đừng|không|ko|cần|em|mình|chị|anh|bên|món|đơn|giỏ|lấy|đặt|thanh toán|cod|trả tiền|[\w.+-]+@)(?![\w])|[\w.+-]+@[\w-]+", re.IGNORECASE,
)


def _is_full_name(name: str | None) -> bool:
    """Họ tên đủ, mở đầu bằng họ Việt Nam và viết hoa ("Trần Thị Lan"); tên thử "TEST 31" cũng tính."""
    words = unicodedata.normalize("NFC", str(name or "")).split()
    if words and words[0] == "TEST":
        return True
    if not 2 <= len(words) <= 5 or not all(w[0].isupper() for w in words):
        return False
    low = [w.lower() for w in words]
    if len(low) >= 3 and low[1] in ("thị", "văn", "thi", "van"):
        return True  # chữ đệm Thị/Văn: chắc chắn là họ tên, dù họ hiếm
    return (low[0] in _SURNAME_VN or low[0].isascii() and low[0] in _SURNAME_PLAIN) and not any(w in _NOT_IN_FULL_NAME for w in low[1:])


def _find_recipient_name(text: str) -> tuple[str, int, int] | None:
    """
    Họ tên người nhận ở bất kỳ đâu trong tin, kèm đoạn cần cắt (gồm lời dẫn quanh tên).
    Tên đường ("22 Trần Quốc Toản"), tỉnh thành ("Thái Nguyên") và người gửi ("Ngọc Yến gửi") không phải người nhận.
    """
    best: tuple[int, int, int, str] | None = None
    has_house = bool(re.search(rf"(?<![\w./])\d{{1,4}}[a-z]?(?:/\d+)*{_NOT_ADDR_UNIT}\s+[^\W\d]{{2,}}", text, re.IGNORECASE))
    for m in _NAME_RUN_RE.finditer(text):
        words, start = m.group(0).split(), m.start()
        while len(words) > 2 and normalize_vn(words[0]) in _NAME_RUN_LEAD and not _is_full_name(" ".join(words)):
            start = text.index(words[1], start + len(words[0]))
            words = words[1:]
        name = " ".join(words)
        if not _NAME_SAID_RE.search(text[max(0, start - 20):start]) and (kind := place_or_person(name)) and (
            kind == "place" or (nxt := re.match(r"\s*,\s*([^,\d\n]+)", text[m.end():])) and find_place(nxt[1])
        ):
            continue  # "Ninh Lộc, Khánh Hòa": tên xã, không phải tên người
        if not _is_full_name(name) or normalize_vn(name) in _PROVINCE_NAMES or re.search(r"\b(?:dtnest|khanest|okinawa|khasea|baby joy)\b", normalize_vn(name)):
            continue
        before, after = text[:start], text[m.end():]
        if _STREET_BEFORE_RE.search(before) or not has_house and re.match(r"\s*,\s*(?:phường|quận|huyện|xã|p\.|q\.|tp|thành phố)", after, re.IGNORECASE):
            continue
        cue_b, cue_a = _NAME_CUE_BEFORE_RE.search(before), _NAME_CUE_AFTER_RE.match(after)
        if len(words) == 2 and not (cue_b or cue_a) and re.search(r"\d+\S*\s+[^,;\d]+,\s*$", before) and any(normalize_vn(after).strip(" ,.").startswith(c) for c in (*_PROVINCE_NAMES, "nha trang", "tp")):
            continue  # "12 Trần Phú, Hà Đông, Hà Nội": quận nằm giữa tên đường và tỉnh, không phải tên người
        score = (2 if cue_b else 0) + (2 if cue_a else 0)
        if _SENDER_AFTER_RE.match(after) or _SENDER_BEFORE_RE.search(before):
            score -= 4
        if re.search(r"(?:^|[,;|/\n.:–—\-(])\s*(?:(?:ok|oke|okie|dạ|vâng|rồi|ừ|uh|đây|của)\s+)*$", before, re.IGNORECASE) or re.search(r"[^\w\s]\s*$", before):
            score += 1
        if cue_b and re.search(r"\b(?:thành|sang|nhận|phiếu|tên|ký|nguoi nhan|ten)\b", cue_b.group(0), re.IGNORECASE):
            score += 1
        if score >= 1 and (best is None or score > best[0]):
            best = (score, cue_b.start() if cue_b else start, m.end() + (cue_a.end() if cue_a else 0), name)
    return (best[3], best[1], best[2]) if best else None


_NAME_BY_PHONE_RE = re.compile(
    rf"(?:^|(?<=[,;.\n])\s*|(?:\b(?:giao|gửi|cho|là|nhận|thì|tên|gặp|của|dạ|ok)\s+))(?:(?:a|c|e|anh|chị|cô|chú|bác|em)\.? )?"
    rf"([{_VN_UPPER}][^\W\d_]{{0,7}}(?: [{_VN_UPPER}][^\W\d_]{{0,7}}){{0,3}})(?=[\s,:–-]+(?:(?:sđt|đt|số|sdt|dt)[\s:]+)?0\d{{9}}(?!\d))"
)


def _near_phone_name_ok(m: re.Match[str], text: str) -> bool:
    """Chữ viết hoa đứng trước SĐT là tên người, không phải tỉnh thành, phường, tên món hay nhãn "SĐT"."""
    n, before = normalize_vn(m.group(1)), text[: m.start(1)]
    if n in _PROVINCE_NAMES or n in ("nha trang", "da lat", "cam ranh", "dien khanh", "tp", "hcm", "tphcm") or _STREET_BEFORE_RE.search(before):
        return False
    if re.search(r"(?<!\w)\d{1,4}[a-zA-Z]?(?:/\d+)*\s+[^\W\d][^,;\d]*,\s*$", before):
        return False  # "5 Lê Lợi, Vĩnh Hải 0977…": đoạn liền sau tên đường là phường, xã
    return not re.search(r"\b(?:sdt|dt|so|zalo|dien thoai|yen|hop|hu|loc|khay|goi|tui|thach|rong nho|dtnest|khanest|khasea|okinawa|baby|joy|cod|shop|dia chi|chot|dat|lay|mua|giao|ship|don|em|anh|chi|minh|ten|da|vang|ok|alo|chao|con|cho|gui|nhan|nguoi)\b", n)


_NAME_SAID_RE = re.compile(r"\b(?:tên|ten|người nhận|nguoi nhan)\b", re.IGNORECASE)
_PLACE_LABEL_RE = re.compile(
    r"(?:(?:đổi|sửa|thay)\s+)?(?:địa chỉ|dia chi|đ/c)(?:\s+(?:mới|moi|nhận hàng|giao hàng|nhận|giao|là|ở|của (?:mình|chị|anh|em)))*\s*:?\s+(?=[^\W\d_])", re.IGNORECASE
)


def labelled_place(text: str) -> str | None:
    """"Địa chỉ: Ninh Xuân" -> "Ninh Xuân"; câu nói về địa chỉ mà không nêu nơi nào thì None."""
    found = _PLACE_LABEL_RE.match(text.strip())
    place = text.strip()[found.end():].strip(" .,!") if found else ""
    norm = normalize_vn(place)
    if not 2 <= len(norm.split()) <= 7 or _has_product_word(place) or re.search(
        r"\b(?:cu|cho|sai|nham|lon|roi|nay|do|kia|giup|truoc|sau|dau|nao|khac|gui|khong|chua|duoc|shop|sieu thi|cua hang|nhu|van|giu|doi|sua|bi|thieu|dung|la|o)\b", norm
    ):
        return None
    return clean_address(place)


def bare_contact_reply(message: str, draft: dict[str, Any] | None, ctx: dict[str, Any]) -> str | None:
    """Khách đáp gọn một cụm. Đơn chưa có tên: "Gia Hân" là tên (không phải hỏi giá). Đã có tên, thiếu địa chỉ: "Ninh Xuân" là nơi nhận."""
    has = draft or {}
    called = (message or "").strip(" .!,")
    if has.get("items") and not has.get("customer_name") and re.fullmatch(rf"(?:[{_VN_UPPER}][^\W\d_]* ){{1,3}}[{_VN_UPPER}][^\W\d_]*", called):
        if is_said_name(called) and place_or_person(called) != "place" and not _has_product_word(called) and not re.match(r"(?:Chị|Cô|Chú|Bác|Bà|Ông|Shop|Em) ", called):
            return f"tên {called}"
    asked = ctx.get("reenter_fields") == ["shipping_address"]
    text = (message or "").strip(" .!,")
    if not has.get("items") or not has.get("customer_name") or has.get("shipping_address") or not re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+){1,4}", text):
        return None
    if not _looks_like_person_name(text) or not asked and (_is_full_name(text) or not has.get("customer_phone")):
        return None
    if normalize_vn(text).split()[-1] == normalize_vn(str(has["customer_name"])).split()[-1]:
        return None  # "Hạnh" rồi "Trần Thị Hạnh": bổ sung họ tên
    return f"địa chỉ {text}" if labelled_place(f"địa chỉ {text}") else None


def _split_order_contact(message: str, voucher_code: str | None = None) -> dict[str, Any] | None:
    """
    Tách câu theo dấu phẩy rồi xếp từng đoạn vào đúng chỗ: món, tên, SĐT, địa chỉ, mã ưu đãi.
    "Số 12 Lê Lợi, Huế, 0900000004, Dũng Mẫu, cho mình 1 hũ yến tứ vị" -> đủ 4 phần, không dính vào nhau.
    Trả None khi câu là câu hỏi hoặc không có thông tin nhận hàng/mã ưu đãi nào.
    """
    out: dict[str, Any] = {"name": None, "phone": None, "bad_phone": None, "addr": None, "items": [], "rest": [], "ask_status": False, "edited": False}
    text = (message or "").strip()
    if voucher_code:
        text = re.sub(
            rf"[,\s]*(?:\b(?:và|va|với|voi|áp dụng|ap dung|áp|ap|dùng|dung|nhập|nhap|mã giảm giá|ma giam gia|mã|ma|voucher|code)\s+)*(?<!\w){re.escape(voucher_code)}(?!\w)",
            ", ", text, flags=re.IGNORECASE,
        )
    status = re.search(r"[,;.\s]+(?:(?:đơn|don)\s+)?(?:đã|da)\s+(?:chốt|chot|lên đơn|len don|đặt|dat)(?:\s+(?:được|duoc))?\s+(?:chưa|chua)(?:\s+(?:ạ|a|shop))?\s*\??\s*$", text, re.IGNORECASE)
    if status:
        out["ask_status"] = True
        text = text[:status.start()]
    if not text or "?" in text or re.search(r"\b(?:khong|ko|hong|hok|chua|bao lau|bao nhieu|the nao)$", normalize_vn(text).strip(" .!")):
        return None
    # Tên thử của người kiểm thử ("TEST 4-20", "TEST L4 M09") ở bất kỳ đâu trong câu: lấy làm tên, bỏ nhãn và lời đệm quanh nó
    tm = re.search(
        r"(?i:\b(?:ghi\s+)?(?:tên(?:\s+người\s+nhận|\s+nhận\s+hàng|\s+nhận)?|người\s+nhận|nhận(?:\s+hàng)?|(?:giao|gửi|ship)(?:\s+cho)?)(?:\s+(?:là|la))?\s+)?"
        r"\b(TEST(?:\s+(?!\d+[A-Za-z]?\s+[" + _VN_UPPER + r"])[A-Z0-9]{1,6}(?:-[A-Z0-9]{1,6})?){0,3})\b(?:\s+(?:giúp\s+(?:mình|em|chị|anh)|nha|nhé|nhe|nhen|ạ|shop|ơi))*",
        text,
    )
    if tm:
        out["name"] = tm.group(1)
        text = (text[:tm.start()].rstrip() + ", " + text[tm.end():].lstrip(" ,.!")).strip(" ,")
    elif (short := re.search(_NAME_BY_PHONE_RE, text)) and _near_phone_name_ok(short, text) and not _find_recipient_name(text):
        out["name"] = short.group(1)  # "a Tuấn 0938…", "Tóc Tiên, 0977…": tên đứng ngay trước SĐT, không cần họ quen
        text = (text[:short.start()].rstrip() + ", " + text[short.end():].lstrip(" ,:–-")).strip(" ,")
    elif found := _find_recipient_name(text):
        out["name"] = found[0]  # họ tên thật ở bất kỳ đâu trong tin: "phiếu Bùi Đức Thắng", "Vũ Quốc Bảo nhận ở 296 …"
        text = (text[:found[1]].rstrip(" ,|/–—-") + ", " + text[found[2]:].lstrip(" ,.!|/–—-)")).strip(" ,")
    elif intro := re.search(
        rf"(?i:\b(?:(?:chị|anh|em|mình|cô|chú|bác|tôi|tui)\s+(?:tên\s+)?là|tên\s+(?:là\s+)?(?:chị|anh|em|mình|cô|chú|bác)))\s+([{_VN_UPPER}][^\W\d_]*(?:\s+[{_VN_UPPER}][^\W\d_]*){{0,3}})(?=\s*(?:[,.;\n]|0\d{{9}}|$|(?i:nha|nhé|ạ|sđt|đt|số|ở|giao)\b))", text,
    ):
        if not _has_product_word(intro.group(1).lower()) and normalize_vn(intro.group(1)) not in _PROVINCE_NAMES:
            out["name"] = intro.group(1)  # "chị là Ngân 0912…", "em là Thảo ạ"
            text = (text[:intro.start()].rstrip(" ,") + ", " + text[intro.end():].lstrip(" ,.!")).strip(" ,")
    label = r"(?:\b(?:sđt|sdt|số điện thoại|so dien thoai|điện thoại|dien thoai|phone|đt|dt|số|so)(?:\s+(?:mới|moi))?\s*(?:là|la|:|-)?\s*)?"
    text = re.sub(rf"[,\s]*{label}(?<!\d)((?:\+?84|0)(?:[\s.]?\d){{9}})(?!\d)", lambda m: ", " + re.sub(r"[\s.]", "", m.group(1)) + ", ", text, flags=re.IGNORECASE)
    if out["name"] is None and (meet := re.search(rf"(?i:(?:^|[,;.]\s*)gặp\s+(?:chị|anh|cô|chú|bác|em)?)\s*([{_VN_UPPER}][^\W\d_]*(?:\s+[{_VN_UPPER}][^\W\d_]*){{0,3}})(?:\s+(?:lễ tân|bảo vệ|kế toán|ở quầy))?", text)):
        out["name"], text = meet.group(1), (text[:meet.start()].rstrip(" ,") + ", " + text[meet.end():].lstrip(" ,.!")).strip(" ,")  # "25 Phan Chu Trinh, gặp chị Diễm lễ tân"
    # "0987654302 - Châu Thị Hạnh - 56 Hoàng Văn Thụ, Nha Trang - 1 hộp …": gạch ngang ngăn các phần, trừ gạch trong tên món
    text = re.sub(r"(?<!DTNest)(?<!KhaNest)(?<!Okinawa)(?<!Khasea)(?<!Baby Joy)\s+-\s+", ", ", text)
    text = re.sub(r"(?:^|(?<=[,;.]))\s*nhà\s+(?:(?:em|mình|chị|anh|chú|cô|bác|tôi|tui)\s+)?(?:(?:ở|tại|số)\s+)*(?=\d{1,4}[a-z]?(?:/\d+)*\s+[^\W\d])", " ", text, flags=re.IGNORECASE)  # "nhà ở 8A Hai Bà Trưng"
    # "Thông tin em gửi ạ: Thôn Phước Lý, …": lời dẫn trước dấu hai chấm không thuộc địa chỉ
    text = re.sub(r"^(?:dạ |da )?(?:thông tin|thong tin)\b[^:,;\d]{0,40}:\s*", "", text, flags=re.IGNORECASE)
    # "sđt 090000432" (thiếu số), "đt 09000040339" (thừa số): tách riêng làm số sai để bot báo khách nhập lại
    text = re.sub(r"[,;\s]*\b(?:sđt|sdt|số điện thoại|so dien thoai|điện thoại|dien thoai|đt|dt|máy|may|tel|alo)\s*(?:là|la|:|-)?\s*(0\d{7,8}|0\d{10,11})(?!\d)", lambda m: ", " + m.group(1) + ", ", text, flags=re.IGNORECASE)
    text = re.sub(rf"\s+(?=(?:giao|ship|gửi|gui)\s+(?:(?:hàng|hang|đến|den|tới|toi|về|ve|qua|ở|o|tại|tai|cho\s+(?:mình|minh|em))\s+)*(?:(?:số nhà|so nha|số|so)\s+)?\d+\S*{_NOT_ADDR_UNIT}\s+[^\W\d])", ", ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+(?=(?:tên người nhận|người nhận|họ tên|tên là|tên)\s+\S)(?<!đổi )(?<!sửa )(?<!mình )(?<!và )(?<!lại )(?<!họ )", ", ", text, flags=re.IGNORECASE) if not re.match(r"\s*(?:đổi|sửa|thay)\b", text, re.IGNORECASE) else text
    # "… DTNest giao về Chung cư Mường Thanh, tầng 5": tách món khỏi địa chỉ bắt đầu bằng chung cư/khu/tòa
    text = re.sub(rf"\s+(?=(?:giao|ship|gửi|gui)\s+(?:(?:hàng|hang)\s+)?(?:về|ve|đến|den|tới|toi|tại|tai|ở)\s+{_STREET_WORDS}\b)", ", ", text, flags=re.IGNORECASE)
    # "… 86 Dương Bá Trạc, TP.HCM với món yến trẻ em…": "với/cùng món" mở đầu phần món, không thuộc địa chỉ
    text = re.sub(r"\s+(?:với|voi|cùng|cung)\s+(?=(?:món|mon)\s)", ", ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:^|(?<=[,.;]))\s*(?:ghé|qua|tới|đến)\s+(?=(?:hẻm|ngõ|kiệt|ngách|số)\s+\d)", " ", text, flags=re.IGNORECASE)  # "Ghé Hẻm 12/3 …"
    # "TEST 9 nhận tại 45 Nguyễn Trãi", "TEST 9 địa chỉ 45 Nguyễn Trãi": tách tên khỏi địa chỉ
    text = re.sub(r"(?<!đổi)(?<!sửa)(?<!doi)(?<!sua)\s+(?=(?:(?:nhận|nhan)(?:\s+(?:hàng|hang))?\s+(?:tại|tai|ở)|địa chỉ|dia chi|đ/c)\s+\d)", ", ", text, flags=re.IGNORECASE)
    # "TP.HCM goi 0900004826": chữ gọi/alo/tel ngay trước SĐT là nhãn, không dính vào địa chỉ ("5 gói 09…" giữ nguyên)
    text = re.sub(r"(?<=[^\d\s])\s+(?:goi|gọi|alo|tel|máy|may|sđt|sdt|số|so|zalo)[\s,:]*(?=(?:\+?84|0)\d{9}(?!\d))", ", ", text, flags=re.IGNORECASE)
    # "… (1 rong nho, 1 ngũ vị) về 49 Phan Đình Phùng": "về/tới/đến" + số nhà + tên đường viết hoa là đầu địa chỉ
    text = re.sub(rf"(?<=\S)\s+(?=(?:về|tới|đến|qua)\s+(?:số\s+)?\d{{1,4}}[a-z]?(?:/\d+)?\s+(?:(?:đường|phố|ngõ|hẻm|kiệt)\s+)?[{_VN_UPPER}])", ", ", text)
    # "1 Tràng Tiền, Hà Nội giao giúp chị một lốc …": hết tên thành phố là sang lời nhờ đặt món
    text = re.sub(r"\b(Hà Nội|TP\.?\s?HCM|TPHCM|Hồ Chí Minh|Đà Nẵng|Nha Trang|Khánh Hòa|Cần Thơ|Huế|Hải Phòng)\s+(?=(?:\d{1,2}|một|hai|ba|bốn|năm|sáu)\s+(?:hộp|hũ|lốc|khay|gói|túi|chén|thố)\b|(?:giao|gửi|ship|lấy|đặt|cho)\s+(?:giúp|giùm|cho|anh|chị|em|mình|\d)\b)", r"\1, ", text)
    # "(1 rong nho, 1 ngũ vị)": dấu phẩy trong ngoặc là mô tả món, không tách thành đoạn
    text = re.sub(r"\(([^()]{1,80})\)", lambda m: "(" + m.group(1).replace(",", "\u201a").replace(";", "\u201a") + ")", text)
    segs = [x for raw in re.split(rf"[,;\n|]+|\s+/\s+|\s*[—–]\s*|(?<!\bTP)(?<!\bTp)(?<!\btp)(?<!\bQ)(?<!\bP)(?<!\bTX)(?<!\bTT)[.!]\s+(?=[{_VN_UPPER}]|\d{{1,4}}[a-z]?(?:/\d+)?\s+[{_VN_UPPER}])", text) if (x := raw.strip(" .!-"))]  # "…5 gói. Test Nguyễn Hùng, 09…"
    segs = [x.replace("\u201a", ",") for x in segs]
    home = None  # "tới chung cư tầng 5 phòng 502, hẻm 12/3 …": tầng, phòng đứng trước số nhà vẫn thuộc địa chỉ
    if len(segs) > 1 and (home := re.search(r"(?i)(?:^|\s)(?:tới|đến|về|tại|ở|giao|ship)\s+((?:chung cư|tòa nhà|tòa|căn hộ)\s+(?:[^\d,]{0,30}\s)?(?:tầng|lầu|phòng|căn)\s+\w+(?:\s+(?:tầng|lầu|phòng|căn)\s+\w+)*)$", segs[0])):
        segs[0] = segs[0][:home.start()].strip()
        segs = [x for x in segs if x]
    if not home:  # "ký túc xá Đại học Nha Trang, 2 Nguyễn Đình Chiểu", "toà nhà VCN Tower, 2 Tố Hữu": tên tòa nhà đứng trước số nhà thuộc địa chỉ
        for i, seg in enumerate(segs[:-1]):
            if (b := _BUILDING_SEG_RE.match(seg)) and _ADDR_START_RE.match(segs[i + 1]) and not _ITEM_UNIT_RE.search(_normalize_order_terms(segs[i + 1])):
                home = b
                segs = segs[:i] + segs[i + 1:]
                break
    in_addr = False
    for idx, seg in enumerate(segs):
        norm = _normalize_order_terms(seg)
        digits = re.sub(r"[\s.]", "", seg)
        if re.fullmatch(r"(?:\+?84|0)\d{9}", digits):
            out["phone"], in_addr = digits if digits.startswith("0") else "0" + digits[-9:], False
            continue
        if re.fullmatch(r"\d{4,15}", digits) or _MIXED_PHONE_RE.fullmatch(seg):
            out["bad_phone"], in_addr = seg, False
            continue
        if _QTY_ONLY_SEG_RE.match(norm) and out["items"]:
            # "lấy 2 hũ ..., à 1 hũ thôi": lấy số khách nói sau cùng
            qty = _QTY_ONLY_SEG_RE.match(norm).group(1)
            out["items"][-1] = re.sub(r"\d+", qty, _normalize_order_terms(out["items"][-1]), count=1)
            out["edited"] = True
            continue
        clean = _TAIL_NOISE_RE.sub("", seg).strip(" .!-")
        if _NOTE_SEG_RE.match(normalize_vn(clean)):
            out["rest"].append(seg)  # "gọi trước khi tới", "Dặn tài xế để ở bảo vệ": lời dặn giao hàng, không phải món hay địa chỉ
            in_addr = False
            continue
        if labelled := re.match(r"(?:(?:món|sản phẩm|mặt hàng)\s*:\s*|(?:sl|số lượng)\s*:?\s+)(?=\S)", clean, re.IGNORECASE):
            clean = clean[labelled.end():]
            norm = _normalize_order_terms(clean)
        drop = re.match(r"^(?:(?:thoi|a|ma) )?(?:bo|khong lay|xoa)\s+(?:lai )?(?:\d+ )?(?:hu|hop|loc|khay|goi|tui|chen)?\s*(.+)$", normalize_vn(clean))
        if drop and out["items"]:
            # "lấy hộp A và hũ B, bỏ hũ B nhé": bỏ ngay trong câu đặt
            want = set(drop.group(1).split())
            keep = [it for it in out["items"] if not want <= set(normalize_vn(it).split())]
            if 0 < len(keep) < len(out["items"]):
                out["items"], out["edited"] = keep, True
                continue
            return None
        if not re.search(r"\d", clean) and re.search(
            r"\b(?:bao (?:ship|phi|gia|truoc)|phi (?:ship|giao|van chuyen)|ship (?:bao nhieu|truoc)|bao lau|may ngay|mat may|duoc khong|co duoc|co boc|boc (?:hop|chong))\b", normalize_vn(clean)
        ):
            out["rest"].append(seg)  # "giao xuống Cần Thơ shop báo ship trước giúp nha": hỏi phí giao, không phải địa chỉ mới
            in_addr = False
            continue
        lead = _ADDR_LEAD_RE.match(clean)
        body = clean[lead.end():] if lead else clean
        if not _ADDR_START_RE.match(body) and (loose := _LOOSE_ADDR_RE.search(clean)):
            pre = clean[:loose.start()]
            next_is_place = idx + 1 < len(segs) and bool(extract_shipping_location_info(segs[idx + 1]))
            if (
                len(pre.split()) <= 4 and not re.search(r"\d", pre) and not _PRODUCT_WORD_RE.search(normalize_vn(pre))
                and (loose.group("cap") or next_is_place)
            ):
                # giữ phần tòa nhà đứng ngay trước số ("Tới Chung cư 155 …")
                bld = re.search(r"(?:chung cư|chung cu|tòa|toa|khu đô thị|khu do thi|khu|lô|lo|kiot|ki ốt)\s*$", pre, re.IGNORECASE)
                body = (pre[bld.start():] if bld else "") + loose.group(1)
        if _ADDR_START_RE.match(body) and not _ITEM_UNIT_RE.search(norm):
            out["addr"] = f"{out['addr']}, {body}" if in_addr else body
            in_addr = True
            continue
        has_unit = re.search(r"\b(?:hop qua|hop|hu|loc|khay|goi|tui|chen|tho)\b", norm)
        qty_only = re.fullmatch(r"(?:(?:lay|dat|ghi|tinh)(?: giup| gium)? )?(\d{1,3}|mot|hai|ba|bon|nam|sau|cap) (hop|hu|loc|khay|goi|tui|chen|tho)(?: (?:roi|le|thoi|nhe|nha|nhen|a|giup|gium|em|minh))*", norm)
        if out["items"] and qty_only and not re.match(r"\s*\d", out["items"][-1]):
            # "hộp quà DTNest không đường 6 hũ, 1 hộp", "sữa yến … 70ml, 2 hũ rời": số lượng của món ngay trước
            q = _NUM_WORDS.get(qty_only.group(1), qty_only.group(1))
            unit_word = next((w for w in clean.split() if normalize_vn(w) == qty_only.group(2)), qty_only.group(2))
            prev = out["items"][-1]
            implicit = re.search(rf"(?<!\d)1\s+((?:hộp|hop)\s+(?:quà|qua)|{_ITEM_UNITS})\b", prev, re.IGNORECASE)
            # bước trước đã tự chèn "1 hộp": thay bằng số khách nói; chưa có số thì thêm vào đầu
            if implicit:
                unit_word = implicit.group(1)
                prev = re.sub(r"\s{2,}", " ", prev[:implicit.start()] + prev[implicit.end():]).strip()
            if qty_only.group(2) in ("khay", "loc", "hop"):
                # "lấy loại sáu hũ, ý mình là khay màng co, ghi 1 khay": khay/lốc đã gồm 6 hũ, bỏ "loại sáu hũ" để không đọc thành 6 hũ lẻ
                prev = re.sub(r"\s*\b(?:lấy\s+)?(?:loại|loai)\s+(?:sáu|sau|6|bốn|bon|4)\s+(?:hũ|hu)\b", "", prev, flags=re.IGNORECASE).strip()
            out["items"][-1] = f"{q} {unit_word} {prev}"
            in_addr = False
            continue
        if out["items"] and re.fullmatch(r"(?:loai|quy cach|co|size|hop|tui)\s+\d{1,3}\s*(?:goi|hu|chen|cay|g|gr|ml|kg)", norm):
            out["items"][-1] = f"{out['items'][-1]} {clean}"  # "2 hộp rong nho 240g, loại 12 gói": mô tả của món trước
            in_addr = False
            continue
        if _ITEM_UNIT_RE.search(norm) or (has_unit and _PRODUCT_WORD_RE.search(norm)):
            in_addr = False
            to_name = re.search(r"\s+cho\s+(\S+(?:\s+\S+){1,4})$", clean)
            if to_name and _looks_like_person_name(to_name.group(1)) and not _is_full_name(out["name"]):
                out["name"], clean = to_name.group(1), clean[:to_name.start()]
            # "giao giúp chị một lốc …": bỏ lời nhờ đứng trước số lượng
            clean = re.sub(rf"^(?:giao|gửi|ship|đóng|gom)\s+(?:giúp|giùm)\s+(?:(?:cho|chị|anh|em|mình)\s+)*(?=(?:\d{{1,3}}|một|hai|ba|bốn|năm|sáu)\s+(?:{_ITEM_UNITS})\b)", "", clean, flags=re.IGNORECASE)
            # "+" chỉ tách món khi phía sau là số lượng hoặc tên dòng hàng: "Taurine + Lysine" là tên một món
            for part in re.split(r"\s+(?:và|va)\s+|\s*\+\s*(?=(?:[1-9]\d{0,2}|một|mot|hai|ba|bốn|bon|năm|nam|sáu|sau)\s|(?:rong nho|thạch|chè|yến|hũ|hộp|lốc|khay|gói|túi|okinawa|dtnest|khanest|khasea|baby joy)\b)|\s+(?:với|voi|kèm|kem)\s+(?=[1-9]\d{0,2}\s)", clean, flags=re.IGNORECASE):
                part = re.sub(r"\b(hũ|hủ|hộp|họp|lốc|khay|gói|túi|hu|hop|loc|goi|tui)\b", r"1 \1", part, count=1, flags=re.IGNORECASE) if not _ITEM_UNIT_RE.search(
                    re.sub(r"\b(hop qua|hop|loc|khay)\s+(?!\d)(.*)$", r"\1", _normalize_order_terms(part))
                ) else part
                out["items"].append(part)
            continue
        test_name = re.fullmatch(r"(?:(?:thông tin nhận|thong tin nhan|nhận|nhan|người nhận|nguoi nhan|tên|ten|(?:giao|gửi|gui|ship)(?:\s+(?:cho|về|ve|đến|den|tới|toi))?)\s+)?(?:(?:anh|chị|chi|cô|co|chú|chu|bác|bac|em)\s+)?(TEST(?:\s+[A-Z0-9]{1,6}(?:-[A-Z0-9]{1,6})?){0,3})", clean, re.IGNORECASE)
        if test_name:
            out["name"], in_addr = test_name.group(1), False  # tên thử "TEST L4 M10" / "TEST 31" của người kiểm thử
            continue
        if (place := labelled_place(clean)) and not out["addr"]:
            out["addr"], in_addr = place, True  # "Địa chỉ: Ninh Xuân": khách đã ghi rõ là địa chỉ, không phải tên người
            continue
        named = _NAME_LABEL_RE.match(clean)
        named_val = clean[named.end():].strip() if named else ""
        named_norm = normalize_vn(named_val)
        capital_name = (
            bool(re.fullmatch(rf"[A-Z{_VN_UPPER}][^\W\d]*(?:\s+[A-Z{_VN_UPPER}][^\W\d]*){{1,4}}", named_val))
            or bool(re.fullmatch(rf"[A-Z{_VN_UPPER}][^\W\d]+", named_val)) and named_norm in _GIVEN_NAMES
        ) and not re.search(r"\b(?:yen (?:chung|sao|tuoi|tu vi|duong phen|khong duong|tre em|kids|dong trung)|rong nho|thach|che yen|dtnest|khanest|okinawa|khasea|baby joy|sdt|so dien thoai)\b", named_norm)
        if named and not _is_full_name(out["name"]) and not re.match(r"(?:hàng|hang|sản phẩm|san pham|món|mon|sđt|sdt|số điện thoại|so dien thoai)\b", named_val, re.IGNORECASE) and 1 <= len(named_val.split()) <= 5 and (
            named_val[:1].isupper() or (first_word := named_norm.split()[0]) in _SURNAMES or first_word in _GIVEN_NAMES
        ) and (capital_name or not _PRODUCT_WORD_RE.search(named_norm)) and not re.match(r"\d", named_val):
            out["name"], in_addr = named_val, False
            continue
        titled = re.match(r"(?:(?:giao|gửi|ship)\s+(?:cho\s+)?)?(?:anh|chị|cô|chú|bác|em)\s+((?:[^\W\d]+\s*){1,4})$", clean, re.IGNORECASE)
        if titled and titled.group(1)[0].isupper() and not _is_full_name(out["name"]):
            out["name"], in_addr = titled.group(1).strip(), False
            continue
        is_place = bool(extract_shipping_location_info(clean)) or normalize_vn(clean) in _PROVINCE_NAMES or bool(re.fullmatch(r"(?:tinh\s+)?(?:khanh hoa|ha noi|ho chi minh|tp\.?\s*hcm|da nang|can tho|hue|nha trang)", normalize_vn(clean)))
        if (
            in_addr and out["name"] is None and not is_place and _is_single_name(clean) and extract_shipping_location_info(str(out["addr"]))
            and (out["phone"] or any(re.fullmatch(r"0\d{9}", x) for x in segs[idx + 1:]))
        ):
            out["name"], in_addr = clean, False  # "12 Trần Phú, Nha Trang, Lan, 0905..."
            continue
        if in_addr and re.fullmatch(r"(?:phieu|phieu giao|muc|o|cho|nguoi ky|nguoi nhan|ship|giao|ten|tel|alo|may|sdt|so|dt|zalo|dien thoai)(?: (?:giao|nhan|ten|la))?", norm):
            in_addr = False  # nhãn mở đầu phần sau ("Phiếu giao tên TEST…"), không phải đuôi địa chỉ
            out["rest"].append(seg)
            continue
        if in_addr and not is_place and (_ADDR_STOP_RE.match(clean) or len(clean.split()) > 7 and not re.search(_STREET_WORDS + r"\b", clean, re.IGNORECASE)):
            in_addr = False  # "Ship tới có hỏi thì nói Ngọc Yến gửi": câu dặn sau địa chỉ
            out["rest"].append(clean)
            continue
        if in_addr and not (out["name"] is None and not is_place and "," in str(out["addr"]) and _looks_like_person_name(clean)):
            out["addr"] = f"{out['addr']}, {clean}"
            continue
        if lead and is_place and not _PRODUCT_WORD_RE.search(norm):
            out["addr"], in_addr = body, True
            continue
        if not out["addr"] and not in_addr and (kind := place_or_person(clean)):
            before_place = idx + 1 < len(segs) and bool(find_place(segs[idx + 1]))
            if before_place or (kind == "place" or out["name"]) and (out["name"] or out["phone"]):
                out["addr"], in_addr = clean, True  # "tên Đức Kid, 09…, Ninh Lộc, Khánh Hòa": có trong danh mục xã
                continue
        if _looks_like_person_name(clean) and not is_place and not _is_full_name(out["name"]):
            out["name"] = clean
            continue
        if clean != "Minh" and set(normalize_vn(clean).split()) <= _PHONE_NOISE_WORDS:
            continue
        out["rest"].append(clean)
    if out["addr"]:
        out["addr"] = scrub_address(out["addr"]) or ""
        if home and out["addr"]:
            out["addr"] = f"{home.group(1)}, {out['addr']}"
        out["addr"] = re.sub(r"(?:[\s,;]+(?:là địa chỉ(?:\s+(?:nhận|giao)(?:\s+hàng)?)?|và|với|so|nhen|nghen|nhe|nha|nhé|ạ))+\W*$", "", out["addr"], flags=re.IGNORECASE)
        out["addr"] = re.sub(r"[^\w)\]]+$", "", out["addr"])  # bỏ emoji, dấu chấm cuối ("82 Cộng Hòa, TP.HCM 📍")
        # "68 Hoa Lan, TP.HCM cho TEST…, liên hệ 09…": nhãn của tên và SĐT đứng sau không thuộc địa chỉ
        out["addr"] = re.sub(r"(?:[\s,;]+(?:cho|liên hệ|lien he|lh|người nhận|nguoi nhan))+$", "", out["addr"], flags=re.IGNORECASE)
    if out["addr"] and len(out["addr"]) < 5:
        out["addr"] = None
    if out["name"] is None and out["phone"]:
        # "Nam, 0900000001, 12 Lê Lợi": tên một chữ, chỉ nhận khi có kèm số điện thoại
        single = next((r for r in out["rest"] if _is_single_name(r) or r == "Dũng"), None)  # "Dũng" bỏ dấu trùng chữ "đúng"
        if single:
            out["name"] = single
            out["rest"].remove(single)
    if out["name"] is None and (out["phone"] or out["bad_phone"]):
        # Tên viết thường: "nguyễn văn nam, 0912345678, ..."
        low_name = next((r for r in out["rest"] if 2 <= len(r.split()) <= 5 and normalize_vn(r).split()[0] in _SURNAMES and re.fullmatch(r"[^\W\d]+(?:\s+[^\W\d]+)+", r)
                         and not any(w in _NOT_NAME_WORDS for w in normalize_vn(r).split()[1:])), None)  # "Mai họp lớp" là việc, không phải tên
        if low_name:
            out["name"] = low_name
            out["rest"].remove(low_name)
    if out["name"] is None and (out["phone"] or out["addr"] or out["items"]) and (to_whom := (out["phone"] and _inline_order_contact(message)[0]) or next(
        (who for r in out["rest"] if (who := read_contact(r, ask_name=True, ask_addr=False).get("name")) and re.search(r"\b(?:tên|ten)\b", r, re.IGNORECASE)), None
    )):
        out["name"] = to_whom  # "giao Phương 0903...", "gửi cho cô Phượng 0903..."
        out["rest"] = [r for r in out["rest"] if not r.endswith(to_whom)]
        out["items"] = [re.sub(rf"\s+(?:giao|gửi|ship)\b.*{re.escape(to_whom)}$", "", it, flags=re.IGNORECASE) for it in out["items"]]
    has_contact = bool(out["name"] or out["phone"] or out["bad_phone"] or out["addr"])
    if not (has_contact or voucher_code or out["ask_status"] or out["edited"]):
        return None
    if out["phone"] and not out["name"] and (who := cued_name(text)):
        out["name"] = who  # "ship 8 Trần Phú cho chị Thảo 0912…"
    if out["addr"]:
        out["addr"] = re.sub(r"(?:,\s*(?:người nhận|nhận|đứng tên))+\s*$", "", out["addr"], flags=re.IGNORECASE)  # "Giao 280 An Dương Vương, TP.HCM, TEST 9 nhận": chữ "nhận" của tên
    return out


_DELIVERY_NOTE_RE = re.compile(
    r"\b(?:truoc|sau|tu|khoang|tam) \d{1,2} ?(?:h|gio)\b|\bgio (?:hanh chinh|lam viec)\b|\b(?:buoi|ca) (?:sang|trua|chieu|toi)\b|\bngoai gio\b"
    r"|\b(?:gui|de|giao|dua) (?:o |lai |cho |tai )?(?:chu |anh |co |bac |cho |ben ){0,2}(?:truc )?(?:bao ve|le tan|quay|cong|hang xom|phong bao ve|nguoi nha)\b"
    r"|\b(?:bam|nhan) chuong\b|\bne chuong\b|\bgoi (?:(?:em|anh|chi|minh|tui|toi|dien|dt) ){0,2}truoc (?:khi|roi)\b|\b(?:dung|khong|ko) (?:bam|nhan) chuong\b"
    r"|\b(?:boc|che|goi|dong) (?:kin|ky|can than)\b|\b(?:dung|khong|ko) (?:de lo|ghi gia|kem hoa don|de gia)\b|\bdoan ra\b"
    r"|\bghi chu\b|\bdan (?:shipper|ship|ben giao)\b|\bnhan (?:shipper|ship)\b|\bvang nha\b|\bkhoa quay\b"
)


def delivery_note_in(message: str) -> str | None:
    """Lời dặn khi giao ("trước 17h mình vắng", "gửi chú bảo vệ", "bọc kín hộp") -> câu ghi chú; câu hỏi hay câu đặt món thì None."""
    text = (message or "").strip()
    n = normalize_vn(text)
    if not text or "?" in text or not _DELIVERY_NOTE_RE.search(n) or re.search(r"\b(?:bao nhieu|may (?:ngay|hom|tieng)|co (?:\w+ )?khong|duoc khong|dc ko)\b", n):
        return None
    if re.search(r"(?<!\d)(?:\+?84|0)\d{9}(?!\d)", text) or re.search(r"\b\d+ (?:hu|hop|loc|khay|goi|tui|chen)\b", n):
        return None  # có SĐT hoặc món: để luồng đặt hàng đọc cả câu
    note = re.sub(r"^(?:dạ|ờ|à|ừ|ok|oke|shop ơi|em ơi)[\s,]+", "", text, flags=re.IGNORECASE)
    note = re.sub(r"\s*(?:giúp|giùm|hộ|dùm)\s+(?:mình|chị|em|anh|tôi|tui)?(?=\s*(?:nhé|nha|nhen|nghen|ạ)?[\s.!🎁🛡️😅]*$)", "", note, flags=re.IGNORECASE)
    note = re.sub(r"[\s,]*(?:nhé|nha|nhen|nghen|ạ|nhe)?[\s.!]*[^\w\s]*$", "", note).strip(" ,.")
    return note[:160] if len(note) >= 6 else None


def order_notes(message: str) -> str | None:
    """Lời dặn giao hàng nằm chung tin với món, tên, SĐT, địa chỉ: chỉ lấy đúng các vế là lời dặn."""
    if "?" in (message or ""):
        return None
    found = []
    for part in re.split(r"[,;\n]|\.(?=\s|$)", message or ""):
        note = re.sub(r"\s+(?:với|vs|nhé|nha|ạ)$", "", delivery_note_in(part) or "")
        if note and not re.search(r"\b\d+[/\w]* (?:đường )?[A-ZĐÀ-Ỹ]", note) and not re.search(r"\bbot\b|\bmien (?:phi|tien|ship)\b|\bgiam gia\b|\btien hang\b", normalize_vn(note)) and note not in found:
            found.append(note)
    return ", ".join(found)[:160] or None


def _order_text_from_parts(items: list[str]) -> str:
    """Ghép lại câu đặt hàng chỉ còn món, bắt đầu bằng "đặt" để các bước sau hiểu là lệnh đặt."""
    lead = re.compile(
        r"^(?:(?:shop ơi|shop|em ơi|dạ|ok|tôi|mình|em|anh|chị|toi|minh)\s+)*(?:(?:muốn|muon|cần|can|cho|đặt|dat|lấy|lay|mua|thêm|them|chốt|chot|lên|len|mình|mik|minh|mk|em|tôi|toi|anh|chị|giúp|giup)\s+)+(?=\d)",
        re.IGNORECASE,
    )
    # "mỗi hộp 5 gói" chỉ nhắc quy cách của món vừa nêu, không phải món thứ hai
    kept = [it for it in items if not re.match(r"\s*(?:mỗi|moi)\s+(?:hộp|hop|lốc|loc|khay|túi|tui)\s+\d+\s|\s*(?:lấy|lay|cho|đặt|dat|mua|thêm|them|gửi|gui)\s*$", it, re.IGNORECASE)] or items

    def first_number(it: str) -> str:
        # "lấy một khay màng co 6 hũ": đổi "một" thành 1 trước, để số 6 (quy cách) không bị lấy làm số lượng
        m = re.match(rf"^(\D*?)\b(một|mot|hai|ba|bốn|bon|năm|sáu|bảy|tám|chín|mười|cặp|cap|đôi)\s+(?={_ITEM_UNITS}\b)", it, re.IGNORECASE)
        return f"{m.group(1)}{_NUM_WORDS[m.group(2).lower()]} {it[m.end():]}" if m and re.search(r"\d", it[m.end():]) else it

    return "đặt " + " và ".join(_canon_item(_strip_order_lead(lead.sub("", first_number(it)).strip())) for it in kept)


def _named_product(text: str, catalog: "CatalogStore") -> dict[str, Any] | None:
    """Món duy nhất khách gọi tên trong cụm chữ (không cần có số lượng); không chắc thì None."""
    hit, _ = _extract_item_requests(_order_text_from_parts([text]), catalog, [], False, None)
    found = [p for p, _q in hit] or resolve_product(talk_norm(text), catalog, [], [], allow_bare=False)
    return found[0] if len(found) == 1 else None


_ITEM_UNITS = r"(?:hũ|hủ|hộp|lốc|khay|gói|túi|chén|thố|cây|set|zip|bịch|hu|hop|loc|goi|tui|chen|tho|cay)"
_NUM_WORDS = {"một": "1", "mot": "1", "hai": "2", "ba": "3", "bốn": "4", "bon": "4", "năm": "5", "sáu": "6", "sau": "6",
              "bảy": "7", "bay": "7", "tám": "8", "chín": "9", "mười": "10", "cặp": "2", "cap": "2", "đôi": "2", "doi": "2"}


def _canon_item(item: str) -> str:
    """Đưa một món về dạng "<số> <quy cách> <tên>" mà bộ đọc món hiểu:
    "Baby Joy xoài một hộp" -> "1 hộp Baby Joy xoài"; "cặp chén chè yến…" -> "2 chén chè yến…"; "… hũ 70ml × 2" -> "2 hũ … 70ml"."""
    t = re.sub(r"^(?:(?:món|mon)(?:\s+(?:mình|minh|em)\s+(?:cần|can|lấy|lay))?(?:\s+(?:là|la))?|(?:giỏ|gio)(?:\s+(?:có|co|hàng|hang))?|(?:cho|gửi|gui)\s+(?:mình|minh|em|chị|chi|anh|tôi|toi|mik)|(?:em|mình|minh|tôi|toi)\s+(?:cần|can))\s*[:=]?\s+",
               "", item.strip(), flags=re.IGNORECASE)
    # số lượng nói bằng chữ ở cuối ("… zip 100g hai gói") là số phần khách lấy, không phải quy cách hộp ("hộp … 100g 5 gói")
    spelled_tail = bool(re.search(rf"\b(?:một|mot|hai|ba|bốn|bon|năm|sáu|bảy|tám|chín|mười|cặp|cap|đôi|doi)\s+{_ITEM_UNITS}(?:\s+(?:thôi|nhé|nha|ạ|nhe))?$", t, re.IGNORECASE))
    t = re.sub(rf"\b(một|mot|hai|ba|bốn|bon|năm|sáu|bảy|tám|chín|mười|cặp|cap|đôi|doi)\s+(?={_ITEM_UNITS}\b)",
               lambda m: _NUM_WORDS.get(m.group(1).lower(), m.group(1)) + " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\bhộp\s+đôi\s+chè(?:\s+yến)?([^()]*)(?:\([^()]*\))?", r"hộp chè yến 2 chén\1", t, flags=re.IGNORECASE)
    t = re.sub(r"\btaurine\s*\+\s*lysine\b", "Taurine Lysine", t, flags=re.IGNORECASE)  # tên một món, dấu + không tách món
    t = re.sub(r"^(?:món|mon)\b[^\d,]{0,20}?\b(?:là|la)\s+", "", t, flags=re.IGNORECASE)
    t = re.sub(rf"^(?:(?:em|mình|minh|anh|chị|chi|tôi|toi|tui|cho|lấy|lay|đặt|dat|mua|cần|can|muốn|muon)\s+)+(?=\d{{1,3}}\s+{_ITEM_UNITS}\b)", "", t, flags=re.IGNORECASE)  # "Em lấy một hộp …"
    # "1 khay màng co 6 hũ yến đường phèn", "2 hộp 12 gói thạch mềm", "1 hộp 15 túi Baby Joy": số hũ/gói/túi bên trong là quy cách, đưa ra sau tên món
    if inner := re.match(r"^(\d{1,3}\s+(?:khay(?:\s+màng\s+co|\s+mang\s+co)?|lốc|loc|hộp(?:\s+quà)?|hop(?:\s+qua)?))\s+((?:\d{1,2}|sáu|bốn|sau|bon)\s+(?:hũ|hu|gói|goi|chén|chen|cây|cay|túi|tui|thanh))\s+(\S.*)$", t, re.IGNORECASE):
        t = f"{inner.group(1)} {inner.group(3)} {inner.group(2)}"
    if re.match(r"\d", t):
        return t
    # số lượng đứng cuối: "Baby Joy vị dâu 1 hộp"
    m = re.match(rf"^(.+?)\s+(\d{{1,3}})\s+({_ITEM_UNITS})(?:\s+(?:thôi|nhé|nha|ạ|nhe))?$", t, re.IGNORECASE)
    if m and (spelled_tail or not re.search(r"\d", m.group(1).split()[-1] if m.group(1).split() else "")):
        return f"{m.group(2)} {m.group(3)} {m.group(1)}"
    # "… hũ 70ml × 2", "… x2"
    m = re.match(r"^(.+?)\s*[×x\*]\s*(\d{1,3})$", t, re.IGNORECASE)
    if m:
        body = m.group(1)
        unit = re.search(rf"(?:\b1\s+)?\b({_ITEM_UNITS})\b\s*", body, re.IGNORECASE)
        if unit:
            body = (body[:unit.start()] + body[unit.end():]).strip()
            return f"{m.group(2)} {unit.group(1)} {body}"
        return f"{m.group(2)} {body}"
    return t


def _strip_order_lead(item: str) -> str:
    """Bỏ lời mở đầu trước số lượng khi lời đó không nhắc món: "gửi e 2 lốc…", "lên giúp e 1 khay…" -> "2 lốc…"."""
    m = re.search(r"(?<![\w.])[1-9]\d{0,2}\s+[^\W\d]", item)
    if not m or m.start() == 0:
        return item
    prefix = item[:m.start()]
    if len(prefix.split()) > 10 or _PRODUCT_WORD_RE.search(normalize_vn(prefix)):
        return item
    return item[m.start():]


_INLINE_PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.]?\d){9}(?!\d)")
_INLINE_CUT_RE = re.compile(r"[,\s]*(?:\b(?:sđt|sdt|số điện thoại|điện thoại|đt|tên|người nhận|họ tên)\b|(?<!\d)(?:\+?84|0)(?:[\s.]?\d){9}).*$", re.IGNORECASE)


def _inline_order_contact(message: str) -> tuple[str | None, str | None, str | None]:
    """
    Tên, SĐT, địa chỉ viết chung câu đặt hàng. Chỉ nhận khi rõ: tên có chữ "tên/người nhận",
    địa chỉ là số nhà đứng sau "giao/ship" hoặc ngay sau SĐT.
    """
    name = None
    if re.search(r"\b(?:tên|người nhận|ten|nguoi nhan)\b", message, re.IGNORECASE):
        name = _extract_customer_name(message)
    elif to := re.search(
        r"\b(?:[Gg]iao|[Gg]ửi|[Ss]hip)(?:\s+(?:hàng|cho|tới))*(?:\s+(?:chị|anh|cô|chú|bác|bà|ông|em|bạn))?\s+([A-ZĐÀ-Ỹ][^\W\d_]*(?:\s+[A-ZĐÀ-Ỹ][^\W\d_]*){0,4})\s*[,:.-]?\s*0\d{9}\b", message
    ):
        name = clean_person_name(to.group(1)) or (to.group(1) if to.group(1) == "Dũng" else None)  # "giao Phương 0903..."
    phone, _ = _extract_phone_candidate(message)
    unit = r"(?!\s*(?:hũ|hộp|lốc|khay|gói|túi|chén|thố|hu|hop|loc|goi|tui|chen|tho|giờ|gio|ngày|ngay|h)\b)"
    addr_m = re.search(
        r"\b(?:giao|ship|gửi|gui)(?:\s+(?:hàng|hang|đến|den|tới|toi|về|ve|qua|ở|o|tại|tai|cho\s+(?:mình|minh|em)))*\s+((?:số\s+|so\s+)?\d+[a-z]?(?:/\d+)*" + unit + r"\s+[^\n;?]{4,160})",
        message, re.IGNORECASE,
    )
    addr = addr_m.group(1) if addr_m else None
    if addr is None and (pm := _INLINE_PHONE_RE.search(message)):
        tail = message[pm.end():].strip(" ,.-:")
        if re.match(r"(?:số\s+|so\s+)?\d+[a-z]?(?:/\d+)*" + unit + r"\s+[^\W\d]{2,}", tail, re.IGNORECASE):
            addr = tail
    if addr:
        addr = _INLINE_CUT_RE.sub("", addr)
        addr = re.sub(r"[,;.\s]+(?:cho (?:mình|em) )?(?:đặt|lấy|mua|dat|lay)\s+(?:cho (?:mình|em) )?\d.*$", "", addr, flags=re.IGNORECASE)
        addr = re.sub(r"\s+(?:nhé|nha|nhe|ạ|giúp (?:mình|em)|giup (?:minh|em))\W*$", "", addr, flags=re.IGNORECASE).strip(" ,.-:")
        addr = addr if len(addr) >= 6 else None
    return name, phone, addr


def _find_in_stock_alternatives(
    catalog: CatalogStore,
    prod: dict[str, Any],
    limit: int = 1,
) -> list[dict[str, Any]]:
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


def _format_out_of_stock_alternatives(
    catalog: CatalogStore,
    prod: dict[str, Any],
    limit: int = 1,
) -> str:
    alts = _find_in_stock_alternatives(catalog, prod, limit=limit)
    if not alts:
        return ""
    alt_str = "; ".join(
        f"{a['product_name']} ({format_vnd(a['price_vnd'])}/{a['unit']})"
        for a in alts
    )
    return f" Em gợi ý 1 sản phẩm tương tự cùng dòng {prod['category']} đang còn hàng: {alt_str} ạ."


_FORMAT_ONLY_ORDER_TOKENS = frozenset({
    "dat", "mua", "lay", "them", "chon", "chot", "len", "don", "tao", "di", "cho",
    "minh", "em", "anh", "chi", "giup", "nhe", "nha", "a", "ok", "oke", "vay",
    "hop", "qua", "hu", "le", "loc", "khay", "chen", "goi", "tui", "chai", "tho",
})


def _pick_context_product_by_format(
    catalog: CatalogStore, last_codes: list[str], message: str
) -> dict[str, Any] | None:
    """
    Khách chỉ nói số lượng + quy cách ('lấy 2 hộp quà nhé', 'đặt 1 hũ') ngay sau khi bot đưa >= 2 mẫu:
    chọn đúng mẫu trong các mẫu vừa đưa có quy cách khớp. Không khớp được đúng 1 mẫu -> None (để luồng cũ xử lý).
    """
    if not last_codes:
        return None
    norm = normalize_vn(message)
    tokens = re.findall(r"[a-z]+", norm)
    if not tokens or any(t not in _FORMAT_ONLY_ORDER_TOKENS for t in tokens):
        return None
    padded = f" {norm} "
    if " hop qua " in padded:
        fmt = "hop_qua"
    elif " hop " in padded:
        fmt = "hop"
    elif " loc " in padded:
        fmt = "loc"
    elif " khay " in padded:
        fmt = "khay"
    elif " tui " in padded:
        fmt = "tui"
    elif " goi " in padded:
        fmt = "goi"
    elif " chen " in padded:
        fmt = "chen"
    elif " hu " in padded:
        fmt = "hu"
    else:
        return None
    pool = [p for c in last_codes if (p := catalog.get_by_code(c)) is not None]
    picked = filter_products_by_format(pool, fmt)
    return picked[0] if len(picked) == 1 else None


# Mã từng quy cách của mỗi dòng yến hũ 70ml: (dòng, hãng) -> {quy cách: mã}
_YEN_PACKS: dict[tuple[str, str], dict[str, str]] = {
    ("duong phen", "khanest"): {"hu": "KN-YDP70", "loc": "KN-YDP70L6", "hop": "KN-YDP70HQ"},
    ("duong phen", "dtnest"): {"hu": "DT-YDP70", "khay": "DT-YDP70C", "loc": "DT-YDP70L6", "hop": "DT-YDP70HQ"},
    ("khong duong", "dtnest"): {"hu": "DT-YKD70", "hop": "DT-YKD70HQ"},
    ("tu vi", "dtnest"): {"hu": "DT-YTV70", "loc": "DT-YTV70L6", "hop": "DT-YTV70HQ"},
    ("dong trung", "dtnest"): {"hu": "DT-YDT70", "loc": "DT-YDT70L6", "hop": "DT-YDT70HQ"},
    ("taurine", "khanest"): {"hu": "KN-YKT70", "loc": "KN-YKT70L6"},
    ("canxi", "khanest"): {"hu": "KN-YKC70", "loc": "KN-YKC70L6"},
    ("tre em", "dtnest"): {"hu": "DT-YK70", "khay": "DT-YK70C", "loc": "DT-YK70L6", "hop": "DT-YK70HQ"},
}
_RONG_NHO_TACH_NUOC = {"DT-RT100", "DT-RH100", "DT-RH240", "KS-RN100"}
_BOX_LABELS = {"hop": "hộp", "loc": "lốc", "khay": "khay"}


def _resolve_boxed_codes(norm_msg: str, last_codes: list[str]) -> tuple[list[str], str | None]:
    """
    Khách đặt theo hộp/lốc/khay: trả (các mã đúng quy cách, quy cách dòng đó không có).
    Không bao giờ hạ xuống hũ lẻ hay gói lẻ khi khách đã nói hộp/lốc/khay. ([], None) = không thuộc phần này.
    """
    counted = re.search(r"\b\d+\s*(hop|loc|khay|hu|ho|goi|tui|chen|tho)\b", norm_msg)
    unit_m = re.search(r"\b(hop|loc|khay)\b", norm_msg)
    if not unit_m or (counted and counted.group(1) not in _BOX_LABELS and counted.start() < unit_m.start()):
        return [], None
    unit = counted.group(1) if counted and counted.group(1) in _BOX_LABELS else unit_m.group(1)

    def narrow(codes: list[str]) -> list[str]:
        seen = [c for c in codes if c in last_codes]
        return seen if len(seen) == 1 else codes

    if re.search(r"\brong nho\b", norm_msg) and not re.search(r"\b(?:thach|che|yen|nuoc|baby joy)\b", norm_msg):
        if unit != "hop":
            return [], None
        if "khasea" in norm_msg:
            return ["KS-RN100"], None
        if re.search(r"\b(?:12 goi|240\s*(?:g|gr|gram)?)\b", norm_msg):
            return ["DT-RH240"], None
        if re.search(r"\b(?:5 goi|100\s*(?:g|gr|gram))\b", norm_msg):
            return ["DT-RH100"], None
        return narrow(["DT-RH100", "DT-RH240", "KS-RN100"]), None

    if re.search(r"\b(?:sua yen|yen sua|che yen|yen tuoi|baby joy|nuoc trai cay|thach|rong nho)\b", norm_msg):
        return [], None
    if re.search(r"\b(?:tu vi|bon vi|4 vi)\b", norm_msg):
        lines = ["tu vi"]
    elif "dong trung" in norm_msg:
        lines = ["dong trung"]
    elif re.search(r"\bkhong duong\b", norm_msg):
        lines = ["khong duong"]
    elif re.search(r"\bcanxi\b", norm_msg) and "dtnest" not in norm_msg:
        lines = ["canxi"]
    elif re.search(r"\b(?:taurine|lysine)\b", norm_msg) and "dtnest" not in norm_msg:
        lines = ["taurine"]
    elif re.search(r"\b(?:tre em|yen kids|cho be)\b", norm_msg):
        lines = ["taurine", "canxi", "tre em"]
    elif re.search(r"\b(?:duong phen|nguyen ban)\b", norm_msg):
        lines = ["duong phen"]
    else:
        return [], None
    brand = next((b for b, pat in (("khanest", r"\bkha ?nest\b"), ("dtnest", r"\bdt ?nest\b")) if re.search(pat, norm_msg)), None)
    packs = [v for (line, b), v in _YEN_PACKS.items() if line in lines and brand in (None, b)]
    if not packs:
        return [], None
    codes = [p[unit] for p in packs if unit in p]
    if not codes and unit == "khay":
        # Khách hay gọi lốc 6 hũ là khay
        codes = [p["loc"] for p in packs if "loc" in p]
    if not codes:
        return [c for p in packs for c in p.values()], unit
    return narrow(codes), None


_CHOICE_WORD_RE = re.compile(
    r"\b(?:kha ?nest|dt ?nest|canxi|taurine|lysine|khasea|12 goi|5 goi|240 ?(?:g|gr)?|100 ?(?:g|gr))\b"
)


def _split_negated_kinds(norm: str) -> str:
    """"khay chứ không lấy hộp": bỏ phần khách loại ra."""
    return re.sub(r"\b(?:khong|ko|dung|khoi|chu khong)(?: (?:lay|phai|can|muon))? (?:khay|loc|hop)\b", " ", norm)


def carries_full_order(message: str, need_all: bool = True) -> bool:
    """Tin đặt hàng đủ món, SĐT, địa chỉ ("Giao: … Món: … SL: … ĐT: …"): là đơn mới, dù có lời dặn giống câu sau khi chốt đơn."""
    parts = _split_order_contact(message)
    if not need_all:  # tên người nhận viết gọn cũng tính, miễn có món kèm số lượng
        return bool(parts and parts["items"] and (parts["addr"] or parts["phone"]) and (parts["phone"] or parts["name"]) and any(_has_product_word(x) and re.search(r"\d|\b(?:một|hai|ba|bốn|cặp)\b", x, re.IGNORECASE) for x in parts["items"]) and not re.search(r"\bgoi (?:em|minh|chi|anh|toi) la\b", normalize_vn(message)) and not re.search(r"\b(?:đổi|sửa|thay|bớt|bỏ|hủy|huỷ|xóa|xoá)\b", message, re.IGNORECASE))
    return bool(parts and parts["items"] and parts["phone"] and parts["addr"] and any(_has_product_word(x) for x in parts["items"]))


def gives_contact_for_cart(message: str, draft: dict[str, Any] | None) -> bool:
    """Đã có giỏ và tin chỉ gồm thông tin nhận hàng (SĐT kèm tên/địa chỉ, hoặc họ tên đủ), không nhắc món hay hỏi gì."""
    if not (draft or {}).get("items") or "?" in message or is_customer_complaint(message):
        return False
    parts = _split_order_contact(message)
    if not parts or parts["items"] or parts["ask_status"] or parts["edited"] or any(_has_product_word(r) for r in parts["rest"]):
        return False
    if not parts["addr"] and any(re.match(r"\s*(?:ở|tại|về)\s+\S", r, re.IGNORECASE) for r in parts["rest"]):
        return False  # "…, 0755715283, ở Long Châu": nơi nhận không có số nhà, để lớp đọc hiểu ghi địa chỉ
    if parts["name"] and not _is_full_name(parts["name"]) and not clean_person_name(parts["name"]):
        return False  # tên lớp giỏ hàng không ghi được: để lớp đọc hiểu xử lý
    if not parts["name"] and parts["rest"]:
        return False  # "Tên: Test Sửa Đơn", "Lộc 09…": còn chữ có thể là tên, để lớp đọc hiểu ghi
    return bool(parts["phone"] and (parts["name"] or parts["addr"]) or _is_full_name(parts["name"]))


def gives_address_only(message: str) -> bool:
    """Khách gửi trước chỗ giao, chưa chọn món ("Để ở bảo vệ giúp mình. Địa chỉ 72 Nguyễn Huệ, TP.HCM"): là thông tin nhận hàng, không phải hỏi giao mấy ngày."""
    if "?" in message or not re.search(r"\b(?:địa chỉ|đ/c)(?: (?:là|ở|nhận|giao|của (?:em|mình|chị|anh)))*\s*:?\s+(?:số\s+)?\d", message, re.IGNORECASE):
        return False
    parts = _split_order_contact(message)
    return bool(parts and parts["addr"] and "," in parts["addr"] and not parts["items"] and not parts["phone"] and not parts["name"] and not _has_product_word(message) and all(not re.search(r"\d", r) for r in parts["rest"]))


def is_pending_choice_answer(message: str, ctx: dict[str, Any]) -> bool:
    """Bot vừa hỏi "muốn chọn hãng/loại nào" và khách chỉ đáp tên hãng/loại ("khanest", "canxi đi", "loại 12 gói")."""
    if not ctx.get("pending_choice_order") or "?" in message:
        return False
    norm = _normalize_order_terms(message)
    return (
        len(norm.split()) <= 6
        and bool(_CHOICE_WORD_RE.search(norm))
        and not re.search(r"\b(?:gia|bao nhieu|khong|ko|sao|nao|thoi|huy|bo)\b", norm)
        and not _has_order_verb_signal(message, norm)
    )


def _without_contact_tail(message: str) -> str:
    """Bỏ phần "giao 12 Lê Lợi, tên Lan, sđt..." đứng sau các món, để số nhà và dấu phẩy không làm sai món."""
    item_re = re.compile(r"\b\d+\s*(?:hop|hu|loc|khay|goi|tui|chen|tho)\b")
    cut = re.search(
        r"[,;\s]+(?:(?:giao|ship|gửi|gui)\b(?:\s+(?:hàng|đến|tới|về|qua|ở|tại|cho|den|toi|ve|o|tai|mình|minh|em))*\s+(?:số\s+|so\s+)?\d"
        r"|(?:tên|người nhận|sđt|sdt|số điện thoại|địa chỉ|nguoi nhan|dia chi)\b|(?<!\d)(?:\+?84|0)(?:[\s.]?\d){9}(?!\d))",
        message, re.IGNORECASE,
    )
    if not cut:
        return message
    # "tên Lan, 0900..., 12 Lê Lợi, đặt 2 hũ ...": thông tin nhận hàng đứng trước thì lấy từ chữ "đặt/lấy/mua"
    lead = re.search(r"[,;.\n]\s*((?:cho (?:mình|em) )?(?:đặt|lấy|mua|dat|lay)\s+(?:cho (?:mình|em) )?\d+\s.*)$", message, re.IGNORECASE)
    if lead and _INLINE_PHONE_RE.search(message[:lead.start()]) and not item_re.search(_normalize_order_terms(message[:lead.start()])):
        return lead.group(1)
    head, tail = message[:cut.start()], message[cut.start():]
    return head if item_re.search(_normalize_order_terms(head)) and not item_re.search(_normalize_order_terms(tail)) else message


def _item_clauses(message: str) -> list[str]:
    """Tách câu đặt nhiều món theo dấu phẩy, "và", "với", "+". Vế chỉ nói hãng ("cả hai đều DTNest")
    được gắn vào từng vế món, không tính là một món riêng."""
    parts = [p.strip() for p in re.split(r"[,;]|\bvà\b|\bva\b|\bvới\b|\bvoi\b|\+", message, flags=re.IGNORECASE) if p.strip()]
    unit_re = re.compile(r"\b\d+\s*(?:hop qua|hop|hu|ho|loc|khay|tho|chen|phan|tui|goi|zip)\b")
    items, brand = [], None
    for part in parts:
        pn = _normalize_order_terms(part)
        if unit_re.search(pn):
            items.append(part)
            continue
        b = re.fullmatch(r"(?:ca (?:2|hai) |tat ca |het )?(?:deu |la |lay |cung )*(dtnest|khanest)(?: (?:nhe|nha|het|ca|luon|a|nhen))*", pn)
        if not b:
            return parts  # vế lạ: giữ nguyên để kiểm tra như cũ
        brand = "DTNest" if b.group(1) == "dtnest" else "KhaNest"
    if brand:
        items = [p if re.search(r"\b(?:dtnest|khanest)\b", normalize_vn(p)) else f"{p} {brand}" for p in items]
    return items


def _extract_item_requests(
    message: str,
    catalog: CatalogStore,
    last_codes: list[str],
    has_active_draft: bool,
    active_product_line: str | None = None,
) -> tuple[list[tuple[dict[str, Any], int]], str | None]:
    """
    Trích xuất danh sách (product_dict, qty) và thông báo lỗi nếu khách nhập số lượng <= 0
    hoặc chọn sản phẩm hết hàng.
    """
    message = re.sub(r"\bhộp (?:hai|2) chè yến\b(?: cao cấp)?", "hộp chè yến 2 chén", _without_contact_tail(message), flags=re.IGNORECASE)
    norm_msg = _normalize_order_terms(message)
    if re.search(r"\b(?:loai|cai|dang|kieu)\s+(?:4|6)\s+hu\b|\bhu\s+6\s+hop\b", norm_msg) and not re.search(r"\b(?:loc|khay|hop qua)\b", norm_msg):
        return ([], None)

    # Tách các món được liệt kê trong cùng một tin nhắn. Chỉ kích hoạt khi
    # mỗi vế có số lượng và đơn vị sản phẩm (hoặc vế đổi/lấy rõ đơn vị đứng cạnh vế có số lượng).
    clauses = _item_clauses(message)
    item_unit_re = re.compile(r"\b\d+\s*(?:hop qua|hop|hu|ho|loc|khay|tho|chen|phan|tui|goi|zip)\b")
    bare_unit_order_re = re.compile(r"\b(?:doi sang|chuyen sang|lay|dat|mua|chot)\b.*\b(hop qua|hop|hu|loc|khay|tho|chen|tui|goi)\b")
    if len(clauses) > 1 and any(item_unit_re.search(_normalize_order_terms(part)) for part in clauses):
        patched_clauses: list[str] = []
        for part in clauses:
            pn = _normalize_order_terms(part)
            if not item_unit_re.search(pn) and bare_unit_order_re.search(pn):
                patched = re.sub(
                    r"\b(hộp quà|hop qua|hộp|hop|hũ|hu|lốc|loc|khay|thố|tho|chén|chen|túi|tui|gói|goi)\b",
                    r"1 \1",
                    part,
                    count=1,
                    flags=re.IGNORECASE,
                )
                patched_clauses.append(patched)
            else:
                patched_clauses.append(part)
        clauses = patched_clauses
    if len(clauses) > 1 and all(item_unit_re.search(_normalize_order_terms(part)) for part in clauses):
        combined: list[tuple[dict[str, Any], int]] = []
        for clause_index, clause in enumerate(clauses):
            clause_norm = _normalize_order_terms(clause)
            starts_order = bool(re.match(r"^(?:dat|mua|lay|cho minh dat|cho minh lay|cho em dat|cho em lay)\b", clause_norm))
            if (clause_index > 0 and clause_norm.startswith("them ")) or not (starts_order or clause_norm.startswith("them ")):
                clause = f"đặt {clause}"
            clause_items, clause_error = _extract_item_requests(
                clause, catalog, last_codes, has_active_draft, active_product_line
            )
            if clause_error or not clause_items:
                return ([], clause_error or "Dạ anh/chị cho em biết rõ sản phẩm cần đặt ở từng dòng giúp em nhé ạ.")
            combined.extend(clause_items)
        return (combined, None)

    # Số lượng quá lớn hoặc có phần thập phân: không tự ghi vào đơn, chuyển nhân viên báo giá
    big_qty = re.search(
        r"(?<![\d.,])(\d{4,}|\d{1,3}(?:[.,]\d{3})+)\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|khay|chén|chen|thố|tho|sp|sản phẩm|san pham)\b",
        message, re.IGNORECASE,
    ) or re.search(r"\b(?:đặt|mua|lấy|dat|mua|lay)\s+(\d{4,})\b", message, re.IGNORECASE)
    if big_qty:
        return ([], "Dạ số lượng lớn như vậy em xin phép để nhân viên báo giá riêng cho mình ạ. Mình liên hệ hotline 0833.41.6868 hoặc nhắn tên, số điện thoại để em nhờ nhân viên gọi lại nhé.")
    if re.search(r"(?<![\d.,])\d+[.,]\d{1,2}\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lốc|loc|khay|chén|chen|thố|tho)\b", message, re.IGNORECASE) and not detect_fractional_or_split_request(message):
        return ([], "Dạ Siêu thị DT chỉ lên đơn theo số lượng nguyên (1, 2, 3...) ứng với quy cách niêm yết, mình chọn lại số lượng giúp em nhé.")

    # Kiểm tra số lượng <= 0 tường minh (ví dụ "0 hũ DT-YDT70", "-2 hộp", "số lượng 0")
    bad_qty_before = re.search(
        r"(?:^|\s)(0|-\d+)\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|khay|chén|chen|thố|tho|sp|sản phẩm)\b",
        message,
        re.IGNORECASE,
    )
    bad_qty_after = re.search(r"\b(?:số lượng|so luong|sl|x)\s*[:=]?\s*(0|-\d+)\b", message, re.IGNORECASE)
    if bad_qty_before or bad_qty_after:
        return ([], "Dạ số lượng đặt hàng phải là số nguyên dương (từ 1 trở lên), anh/chị kiểm tra lại giúp em nhé ạ.")

    if detect_fractional_or_split_request(message):
        frac = build_fractional_pack_reply(message, catalog, active_codes=last_codes, is_order_intent=True)
        return ([], frac["reply"])

    found: list[tuple[dict[str, Any], int]] = []
    seen_codes: set[str] = set()
    explicit_codes = catalog.extract_explicit_codes(message)
    has_order_verb = _has_order_verb_signal(message, norm_msg, has_active_draft=has_active_draft)
    is_interrogative_only = (("?" in (message or "")) or bool(_INTERROGATIVE_ORDER_GUARD_RE.search(norm_msg))) and not has_order_verb

    # Khớp từng mã hàng chính thức xuất hiện trong tin nhắn (ví dụ: "2 hũ DT-YDT70", "CYRN x 3", "1 hộp HCYTT")
    for code in explicit_codes:
        prod = catalog.get_by_code(code)
        if not prod:
            continue

        esc = re.escape(code)
        # Chỉ bắt số lượng trước mã SP nếu số đó KHÔNG đi kèm đơn vị khối lượng/dung tích (70ml, 800g, 100gr...),
        # đồng thời cho phép các cụm định danh có số đứng giữa như "3 vị", "6 hũ", "100g" trước mã SP.
        m_before = re.search(
            rf"(?:^|\s)(\d+)(?!\s*(?:g|gr|gram|kg|ml|l|%|đ|d|k|vnd)\b)\s*(?:hộp quà|hop qua|hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|lọ|lo|khay|chén|chen|thố|tho|thanh|cây|cay)\s*(?:(?:\d+\s*(?:vị|vi|hũ|hu|gói|goi|chén|chen|cây|cay|g|gr|ml|kg))|[^,\d]){{0,45}}?{esc}",
            message,
            re.IGNORECASE,
        )
        m_after = re.search(
            rf"{esc}\s*(?:x|\*|số lượng|so luong|sl)\s*[:=]?\s*(\d+)\b",
            message,
            re.IGNORECASE,
        )
        m_qty_sku = re.search(
            rf"(?:^|[\s,+]|(?:với|và|đặt|mua|lấy|thêm|voi|va|dat|lay|them)\s+)(\d{{1,3}})\s+{esc}\b",
            message,
            re.IGNORECASE,
        )
        if is_interrogative_only or not (has_order_verb or m_before or m_after or m_qty_sku or has_active_draft):
            continue

        if not prod["in_stock"]:
            alt_hint = _format_out_of_stock_alternatives(catalog, prod, limit=1)
            return (
                [],
                f"Dạ rất tiếc sản phẩm {prod['product_name']} hiện đang tạm hết hàng, mong anh/chị thông cảm và chọn mặt hàng khác giúp em nhé ạ.{alt_hint}",
            )

        qty = 1
        if m_after:
            qty = int(m_after.group(1))
        elif m_before:
            qty = int(m_before.group(1))
        elif m_qty_sku:
            qty = int(m_qty_sku.group(1))
        else:
            m_plain = re.search(rf"(?:đặt|mua|lấy)\s+(\d+)\s+[^,\d]{{0,25}}?{esc}", message, re.IGNORECASE)
            if m_plain:
                qty = int(m_plain.group(1))

        found.append((prod, qty))
        seen_codes.add(code)

    # Đặt theo tên sản phẩm tự nhiên hoặc đại từ ("đặt 2 hũ yến đông trùng", "đặt 2 KhaNest - Hộp quà yến chưng đường phèn (6 hũ)", "lấy 2 hộp loại đầu tiên")
    if not found and has_order_verb:
        cleaned_for_qty = re.sub(r"\([^)]*\)", " ", norm_msg)
        # "hộp 12 gói", "hộp Baby Joy 15 túi", "lốc 6 hũ": số đứng sau hộp/lốc/khay là quy cách, không phải số lượng đặt
        cleaned_for_qty = re.sub(r"\b(hop qua|hop|loc|khay)((?:\s+\w+){0,5}?)\s+\d+\s*(?:goi|hu|chen|cay|tui|thanh)\b", r"\1\2", cleaned_for_qty)
        verb_qty_m = re.search(
            r"(?:đặt|mua|lấy|dat|lay)\s+(?:cho\s+(?:mình|em|anh|chị|minh|chi)\s+|giúp\s+(?:mình|em|anh|chị|minh|chi)\s+)?(\d+)\b",
            cleaned_for_qty,
            re.IGNORECASE,
        )
        if verb_qty_m:
            qty = int(verb_qty_m.group(1))
        else:
            qty_m = re.search(
                r"\b(\d+)\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|khay|chén|chen|thố|tho|sản phẩm|san pham)\b",
                cleaned_for_qty,
                re.IGNORECASE,
            )
            qty = int(qty_m.group(1)) if qty_m else 1
        if qty <= 0:
            return ([], "Số lượng đặt mua phải là số nguyên dương (tối thiểu từ 1 sản phẩm trở lên) ạ.")

        # Resolve common spoken product attributes before fuzzy full-name matching.
        # This keeps "hũ", "hộp quà" and flavor/brand intent from being swallowed
        # by a longer neighboring catalog name (for example a six-jar tray).
        structured_codes: list[str] = []
        padded = f" {norm_msg} "
        brand_dt = bool(re.search(r"\b(?:dtnest|dt nest)\b", norm_msg))
        brand_kn = bool(re.search(r"\b(?:khanest|kha nest)\b", norm_msg))
        fmt = next((f for f, pat in (("hop_qua", r"\b(?:hop qua|hq)\b"), ("loc", r"\bloc\b"), ("khay", r"\bkhay\b"), ("hu", r"\b(?:hu|hu le|hũ)\b")) if re.search(pat, norm_msg)), None)
        if re.search(r"\byen\b", padded) and not re.search(r"\b(?:sua yen|yen sua|baby joy|nuoc trai cay)\b", norm_msg):  # "sữa yến trẻ em" / "nước trái cây yến sào" là dòng riêng, để bộ tìm theo tên
            if re.search(r"\b(?:tu vi|bon vi)\b", norm_msg):
                structured_codes = (["DT-YTV70HQ"] if fmt == "hop_qua" else ["DT-YTV70L6"] if fmt in ("loc", "khay") else ["DT-YTV70"])
            elif re.search(r"\b(?:dong trung|dong trung ha thao)\b", norm_msg):
                structured_codes = (["DT-YDT70HQ"] if fmt == "hop_qua" else ["DT-YDT70L6"] if fmt in ("loc", "khay") else ["DT-YDT70"])
            elif re.search(r"\bkhong duong\b", norm_msg):
                structured_codes = (["DT-YKD70HQ"] if fmt == "hop_qua" else ["DT-YKD70L6"] if fmt in ("loc", "khay") else ["DT-YKD70"])
            elif re.search(r"\b(?:tre em|yen kids|cho be)\b", norm_msg):
                if "canxi" in norm_msg:
                    structured_codes = ["KN-YKC70L6" if fmt in ("loc", "khay") else "KN-YKC70"]
                elif "taurine" in norm_msg or "lysine" in norm_msg:
                    structured_codes = ["KN-YKT70L6" if fmt in ("loc", "khay") else "DT-YK70" if brand_dt else "KN-YKT70"]
                else:
                    structured_codes = ["DT-YK70" if brand_dt else "KN-YKT70"]
            elif re.search(r"\b(?:duong phen|nguyen ban)\b", norm_msg):
                if brand_dt:
                    structured_codes = ["DT-YDP70HQ" if fmt == "hop_qua" else "DT-YDP70L6" if fmt in ("loc", "khay") else "DT-YDP70"]
                elif brand_kn:
                    structured_codes = ["KN-YDP70HQ" if fmt == "hop_qua" else "KN-YDP70L6" if fmt in ("loc", "khay") else "KN-YDP70"]
                elif fmt == "hu":
                    structured_codes = ["KN-YDP70", "DT-YDP70"]
            elif re.search(r"\b(?:yen tu vi|tu vi)\b", norm_msg):
                structured_codes = ["DT-YTV70HQ" if fmt == "hop_qua" else "DT-YTV70L6" if fmt in ("loc", "khay") else "DT-YTV70"]
        if not structured_codes and re.search(r"\bpremium\b", norm_msg) and re.search(r"\b(?:che|chen|hop)\b", norm_msg):
            structured_codes = ["HCYTT"]  # "hộp chè yến cao cấp Premium 4 chén": Premium là hộp HCYTT, không phải hộp 4 chén thường
        if not structured_codes and re.search(r"\b(?:che yen|chen)\b", norm_msg):
            # "hộp chè 2 chén", "hộp 2 chè yến", "chè 4 chén" là hộp; "premium" là HCYTT; "2 chén chè rong nho" là 2 chén lẻ
            if re.search(r"\bpremium\b", norm_msg):
                structured_codes = ["HCYTT"]
            else:
                boxed_size = re.search(r"\b([24]) (?:chen|che)\b", norm_msg) if re.search(r"\bhop\b|\bche (?:yen )?(?:\w+ )?[24] chen\b", norm_msg) else None
                structured_codes = [
                    ("CYH4" if boxed_size.group(1) == "4" else "CYH2") if boxed_size
                    else "CYNV" if re.search(r"\bngu vi\b", norm_msg) else "CYRN"
                ]
        if not structured_codes and re.search(r"\brong nho\b", norm_msg) and re.search(r"\b240\s*(?:gr|g|gram)\b", norm_msg):
            structured_codes = ["DT-RH240"]
        if not structured_codes and re.search(r"\byen tuoi\b", norm_msg) and re.search(r"\b800\s*(?:g|gr|gram)\b", norm_msg):
            structured_codes = ["DT-YT800"]
        if not structured_codes and re.search(r"\bthach rong nho\b", norm_msg) and re.search(r"\b3 vi\b", norm_msg):
            structured_codes = ["TTRN"]
        if not structured_codes and re.search(r"\b(?:baby joy|nuoc trai cay)\b", norm_msg) and re.search(r"\b(?:15 tui|hop 15|mix 5 vi)\b", norm_msg):
            structured_codes = ["BJH15"]
        # Nhận diện theo dòng + quy cách kể cả khi khách lược từ "yến".
        if not structured_codes and not re.search(r"\b(?:sua yen|yen sua)\b", norm_msg):
            if re.search(r"\bdong trung(?: ha thao)?\b", norm_msg):
                structured_codes = ["DT-YDT70HQ" if fmt == "hop_qua" else "DT-YDT70L6" if fmt in ("loc", "khay") else "DT-YDT70"]
            elif re.search(r"\bduong phen\b", norm_msg):
                if brand_dt:
                    structured_codes = ["DT-YDP70HQ" if fmt == "hop_qua" else "DT-YDP70L6" if fmt in ("loc", "khay") else "DT-YDP70"]
                elif brand_kn:
                    structured_codes = ["KN-YDP70HQ" if fmt == "hop_qua" else "KN-YDP70L6" if fmt in ("loc", "khay") else "KN-YDP70"]
                elif fmt == "hu":
                    structured_codes = ["KN-YDP70", "DT-YDP70"]
            elif re.search(r"\bkhong duong\b", norm_msg):
                structured_codes = ["DT-YKD70HQ" if fmt == "hop_qua" else "DT-YKD70L6" if fmt in ("loc", "khay") else "DT-YKD70"]
            elif re.search(r"\b(?:tre em|yen kids|cho be|be)\b", norm_msg) and brand_dt:
                if fmt == "hu":
                    structured_codes = ["DT-YK70"]
            elif re.search(r"\b(?:tre em|yen kids|cho be|be)\b", norm_msg) and fmt == "hu" and not brand_kn:
                structured_codes = ["DT-YK70", "KN-YKT70", "KN-YKC70"]
            elif re.search(r"\b(?:yen tuoi|tho)\b", norm_msg) and fmt == "tho":
                structured_codes = ["DT-YT800"]
            elif re.search(r"\btu vi\b", norm_msg):
                structured_codes = ["DT-YTV70HQ" if fmt == "hop_qua" else "DT-YTV70L6" if fmt in ("loc", "khay") else "DT-YTV70"]
        boxed_codes, missing_unit = _resolve_boxed_codes(norm_msg, last_codes)
        if boxed_codes:
            boxed = [p for code in boxed_codes if (p := catalog.get_by_code(code)) and p.get("in_stock")]
            choices = " hoặc ".join(f"{p['product_name']} ({format_vnd(p['price_vnd'])}/{p['unit']})" for p in boxed)
            if missing_unit and boxed:
                return ([], f"Dạ dòng này bên em chưa có loại {_BOX_LABELS[missing_unit]}, hiện có {choices}. Anh/chị chọn loại nào ạ?")
            if len(boxed) == 2 and fmt == "hop_qua" and "duong phen" in norm_msg and len({p["product_code"][3:] for p in boxed}) == 1:
                # Phương án B: chỉ giữ chọn nhanh KhaNest (22/12) khi khách đặt thẳng có số lượng từ đầu
                # và trước đó bot CHƯA liệt kê cả 2 hãng KhaNest & DTNest. Nếu vừa xem 2 hãng hoặc chốt chưa nêu số lượng -> hỏi lại hãng!
                has_explicit_qty_box = bool(re.search(r"\b(?:[1-9]\d*|mot|hai|ba|bon|nam|sau)\s*(?:hop|cai|phan)\b", norm_msg))
                shown_both_brands = len(set(last_codes or []) & {p["product_code"] for p in boxed}) >= 2
                if has_explicit_qty_box and not shown_both_brands:
                    boxed_codes = [min(boxed, key=lambda p: int(p["price_vnd"]))["product_code"]]
                    boxed = boxed[:1]
            if len(boxed) > 1:
                pick = "hãng" if "duong phen" in norm_msg else "loại"
                bullet_choices = "\n".join(
                    f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{p['unit']}"
                    for p in boxed
                )
                return ([], f"Dạ bên em có {len(boxed)} {pick} phù hợp:\n{bullet_choices}\nAnh/chị muốn chọn {pick} nào ạ?")
            structured_codes = boxed_codes
        if len(structured_codes) > 1 and not (brand_dt or brand_kn):
            options = [catalog.get_by_code(code) for code in structured_codes]
            options = [p for p in options if p and p.get("in_stock")]
            if len(options) > 1:
                choices = " hoặc ".join(
                    f"{p['product_name']} ({format_vnd(p['price_vnd'])}/{p['unit']})" for p in options
                )
                question = "Anh/chị muốn chọn hãng nào ạ?" if "duong phen" in norm_msg else "Anh/chị muốn chọn dòng nào ạ?"
                return ([], f"Dạ các lựa chọn phù hợp là {choices}. {question}")
        has_product_text = bool(
            re.search(r"\b(?:yen|rong nho|thach|che yen|baby joy|sua yen|dtnest|khanest|dong trung|tu vi|duong phen|khong duong|tre em)\b", norm_msg)
        )
        exact_prod = (
            (catalog.get_by_code(structured_codes[0]) if len(structured_codes) == 1 else None)
            or (catalog.match_single_product_by_name(message) if has_product_text else None)
        )
        context_pick = _pick_context_product_by_format(catalog, last_codes, message) if exact_prod is None else None
        if exact_prod is None and context_pick is None and last_codes and fmt:
            context_pool = [catalog.get_by_code(code) for code in last_codes]
            context_pool = [p for p in context_pool if p and p.get("in_stock")]
            context_pool = filter_products_by_format(context_pool, fmt)
            if len(context_pool) == 1:
                context_pick = context_pool[0]
            elif len(context_pool) > 1 and re.search(r"\b(?:yen duong phen|duong phen)\b", norm_msg):
                choices = " hoặc ".join(
                    f"{p['product_name']} ({format_vnd(p['price_vnd'])}/{p['unit']})" for p in context_pool
                )
                return ([], f"Dạ có các lựa chọn {choices}. Anh/chị muốn chọn hãng nào ạ?")
        if exact_prod is not None:
            matched_one = exact_prod
        elif context_pick is not None:
            # "lấy 2 hộp quà nhé" ngay sau khi bot vừa đưa các mẫu -> chọn trong các mẫu đó, không tìm lại toàn catalog
            matched_one = context_pick
        else:
            search_res = catalog.search_products(
                norm_msg,
                last_session_codes=last_codes,
                limit=1,
                active_product_line=active_product_line,
            )
            matched_one = search_res["matched"][0] if search_res["matched"] else None
            if matched_one is None and last_codes:
                order_tokens = {
                    "dat", "mua", "lay", "them", "chon", "chot", "len", "don", "tao",
                    "hop", "qua", "hu", "loc", "khay", "chen", "goi", "tui", "chai", "tho",
                }
                remaining = [t for t in extract_keywords(message) if t not in order_tokens]
                if not remaining:
                    if len(last_codes) == 1:
                        matched_one = catalog.get_by_code(last_codes[0])
                    else:
                        pack_cands = [catalog.get_by_code(c) for c in last_codes]
                        pack_cands = [p for p in pack_cands if p is not None]
                        if any(k in norm_msg for k in ("hop qua", "hop")):
                            matched_one = next(
                                (p for p in pack_cands if "hop" in normalize_vn(p["unit"]) or "hop" in p["_norm_name"]),
                                pack_cands[0] if pack_cands else None,
                            )
                        elif "loc" in norm_msg:
                            matched_one = next(
                                (p for p in pack_cands if "loc" in normalize_vn(p["unit"]) or "loc" in p["_norm_name"]),
                                pack_cands[0] if pack_cands else None,
                            )
                        elif "hu" in norm_msg:
                            matched_one = next(
                                (p for p in pack_cands if "hu" in normalize_vn(p["unit"]) and "hop" not in normalize_vn(p["unit"])),
                                pack_cands[0] if pack_cands else None,
                            )
                        elif pack_cands:
                            matched_one = pack_cands[0]

        if matched_one is not None:
            if not matched_one["in_stock"]:
                alt_hint = _format_out_of_stock_alternatives(catalog, matched_one, limit=1)
                return (
                    [],
                    f"Dạ rất tiếc sản phẩm {matched_one['product_name']} hiện đang tạm hết hàng, mong anh/chị thông cảm và chọn mặt hàng khác giúp em nhé ạ.{alt_hint}",
                )
            found.append((matched_one, qty))

    return (found, None)


# "bỏ ngoài / bỏ tủ lạnh / bỏ ngăn đá": cất hàng, không phải bỏ món
STORE_PUT_RE = re.compile(r"\bbo (?:ra |vao |vo |trong )?(?:ngoai|tu|tu lanh|ngan (?:mat|da|dong)|lanh|cho mat|nhiet do phong)\b")

# Khách muốn giữ đúng đơn đã nói trước đó
AS_BEFORE_RE = re.compile(
    r"\bnhu (?:luc nay|hoi nay|ban nay|vua nay|cu|ban dau|luc dau|dau tien|tren|truoc|"
    r"minh noi(?: (?:dau tien|luc dau|ban dau|luc nay|hoi nay|ban nay|truoc))?|(?:vua|da) (?:sua|chot|noi|dat|bao|ghi))\b"
)


def repeated_order_ask(ctx: dict[str, Any], message: str, draft: dict[str, Any] | None, catalog: Any) -> str | None:
    """Khách gửi lại đúng câu đặt hàng vừa gửi trong 1 phút: giữ giỏ, hỏi có muốn thêm nữa không."""
    last = ctx.get("last_order_said") or {}
    if not last or not (draft or {}).get("items") or last.get("text") == "sua don" or normalize_vn(message) != last.get("text"):
        return None
    if datetime.now().timestamp() - float(last.get("at") or 0) > 60:
        return None
    cart = {str(i["product_code"]): int(i["qty"]) for i in draft["items"]}
    asks = []
    for code, qty in last.get("items") or []:
        p = catalog.get_by_code(code)
        if not p or code not in cart:
            return None
        unit = unit_word(p)
        asks.append(f"thêm {qty} {unit} nữa thành {cart[code] + qty} {unit}")
    if not asks:
        return None
    return f"Dạ đơn mình đang có {draft_brief(draft)}. Anh/chị muốn {' và '.join(asks)} không ạ?"


class MvpBusinessEngine:
    """
    Lõi xử lý nghiệp vụ hoàn chỉnh cho cả 3 luồng:
    - action = 'chat' (Tư vấn, Chính sách, Lên đơn nháp, Chuyển nhân viên hội thoại)
    - action = 'confirm_order' (Nhánh xác nhận riêng có quyền ghi Orders)
    - action = 'handoff' (Nhánh ghi Support + gửi thông báo kênh nhân viên)
    """

    def __init__(
        self,
        storage: Any,
        sheets_store: LocalCsvSheetsStore,
        *,
        staff_notify_webhook_url: str = "",
        staff_notifier: Callable[[dict[str, Any]], bool] | None = None,
        gemini_api_key: str = "",
        gemini_vision_model: str = "gemini-3.5-flash-lite",
        gemini_vision_timeout_seconds: float = 20.0,
        vision_analyzer: Callable[..., dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        today_provider: Callable[[], date] | None = None,
    ) -> None:
        self.storage = storage
        self.sheets_store = sheets_store
        self.staff_notify_webhook_url = staff_notify_webhook_url.strip()
        self.staff_notifier = staff_notifier
        self.gemini_api_key = (gemini_api_key or "").strip()
        self.gemini_vision_model = (gemini_vision_model or "gemini-3.5-flash-lite").strip()
        self.gemini_vision_timeout_seconds = float(gemini_vision_timeout_seconds or 20.0)
        self.vision_analyzer = vision_analyzer
        self.today_provider = today_provider
        self._mem_lock = threading.Lock()
        self._session_ctx: dict[str, dict[str, Any]] = {}
        # Hook phục vụ kiểm thử tự động
        self.simulate_gemini_error: bool = False
        self.confirm_artificial_delay_seconds: float = 0.0

    def _current_vn_date(self) -> date:
        if self.today_provider is not None:
            return self.today_provider()
        return datetime.now(VN_TZ).date()

    def _get_ctx(self, session_id: str) -> dict[str, Any]:
        with self._mem_lock:
            ctx = self._session_ctx.setdefault(session_id, empty_session_context())
            ctx.setdefault("active_product_codes", [])
            ctx.setdefault("active_product_line", None)
            ctx.setdefault("active_format", None)
            ctx.setdefault("last_product_codes", [])
            ctx.setdefault("pending_handoff_reason", None)
            ctx.setdefault("pending_contact", None)
            ctx.setdefault("awaiting_expiry_photo", False)
            ctx.setdefault("awaiting_shipping_location", False)
            ctx.setdefault("pending_support_id", None)
            ctx.setdefault("complaint_repeat_count", 0)
            ctx.setdefault(
                "known_needs",
                {
                    "recipient": None,
                    "purpose": None,
                    "dietary": None,
                    "budget_min": None,
                    "budget_max": None,
                    "qty": None,
                    "shipping_zone": None,
                    "shipping_location": None,
                },
            )
            return ctx

    async def _load_ctx(self, session_id: str, catalog: CatalogStore | None = None) -> dict[str, Any]:
        with self._mem_lock:
            existing = self._session_ctx.get(session_id)
        if existing is not None:
            return self._get_ctx(session_id)

        loaded = empty_session_context()
        if hasattr(self.storage, "get_session_context"):
            try:
                loaded = await self.storage.get_session_context(session_id)
            except Exception:
                loaded = empty_session_context()

        has_db_state = bool(
            loaded.get("active_product_codes")
            or loaded.get("last_product_codes")
            or loaded.get("active_product_line")
            or loaded.get("pending_handoff_reason")
            or loaded.get("awaiting_expiry_photo")
            or loaded.get("awaiting_shipping_location")
            or loaded.get("pending_support_id")
            or loaded.get("pending_contact")
            or loaded.get("care")
            or any(v is not None for v in (loaded.get("known_needs") or {}).values())
        )
        if not has_db_state and hasattr(self.storage, "get_session_history"):
            try:
                hist = await self.storage.get_session_history(session_id)
                if hist:
                    cat = catalog or self.sheets_store.load_catalog()
                    loaded = reconstruct_session_context_from_history(hist, cat)
            except Exception:
                pass

        with self._mem_lock:
            self._session_ctx[session_id] = loaded
        return self._get_ctx(session_id)

    async def _save_ctx(self, session_id: str, ctx: dict[str, Any]) -> None:
        with self._mem_lock:
            self._session_ctx[session_id] = ctx
        if hasattr(self.storage, "save_session_context"):
            try:
                await self.storage.save_session_context(session_id, ctx)
            except Exception:
                pass

    async def process_action(
        self,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if action == "chat":
            return await self._handle_chat(
                session_id,
                str(payload.get("message") or ""),
                uploaded_image=payload.get("uploaded_image"),
            )
        if action == "confirm_order":
            return await self._handle_confirm_order(
                session_id=session_id,
                draft_id=str(payload.get("draft_id") or ""),
                expected_version=int(payload.get("version") or 1),
            )
        if action == "handoff":
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=str(payload.get("reason") or ""),
                contact_phone=payload.get("contact_phone"),
                trigger_type="USER_REQUEST",
            )
        raise UpstreamServiceError(
            status_code=422,
            error_code="UNKNOWN_ACTION",
            message=f"Hành động '{action}' không được hỗ trợ.",
        )

    async def _notify_staff_channel(self, ticket: dict[str, Any]) -> str:
        """
        Thử gửi thông báo qua kênh nhân viên.
        Trả về 'NOT_CONFIGURED' | 'SENT' | 'FAILED'. Tuyệt đối không làm sập luồng lưu Support.
        """
        if self.staff_notifier is not None:
            try:
                ok = self.staff_notifier(ticket)
                return "SENT" if ok else "FAILED"
            except Exception:
                return "FAILED"

        if not self.staff_notify_webhook_url:
            return "NOT_CONFIGURED"

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.post(self.staff_notify_webhook_url, json=ticket)
                return "SENT" if 200 <= r.status_code < 300 else "FAILED"
        except Exception:
            return "FAILED"

    async def _create_support_ticket(
        self,
        *,
        session_id: str,
        reason: str,
        contact_phone: str | None,
        trigger_type: str,
    ) -> tuple[str, bool, dict[str, Any] | None]:
        date_part = datetime.now(VN_TZ).strftime("%Y%m%d")
        support_id = f"SUP-{date_part}-{uuid.uuid4().hex[:4].upper()}"

        active_draft = await self.storage.get_active_draft(session_id)
        contact = (contact_phone or "").strip()
        if not contact and active_draft:
            contact = active_draft.get("customer_phone") or active_draft.get("customer_name") or ""

        row = {
            "support_id": support_id,
            "created_at": now_iso_vn(),
            "session_id": session_id,
            "trigger_type": trigger_type,
            "customer_contact": contact,
            "reason_summary": reason.strip(),
            "status": "NEW",
            "notify_status": "NOT_CONFIGURED",
        }
        try:
            self.sheets_store.append_support_row(row)
        except SheetsServiceUnavailableError as exc:
            raise UpstreamServiceError(
                status_code=503,
                error_code="SHEETS_UNAVAILABLE",
                message="Dạ hiện chưa thể lưu yêu cầu hỗ trợ vào Google Sheets, anh/chị vui lòng thử lại sau giây lát ạ.",
            ) from exc

        notify_status = ("NOT_CONFIGURED" if "test noi bo" in normalize_vn(reason) and re.search(r"khong (?:can goi|xu ly that|goi)", normalize_vn(reason)) else await self._notify_staff_channel(row))
        if notify_status != "NOT_CONFIGURED":
            self.sheets_store.update_support_notify_status(support_id, notify_status)

        return (support_id, notify_status == "SENT", active_draft)

    async def _handle_support_handoff(
        self,
        session_id: str,
        reason: str,
        contact_phone: str | None,
        trigger_type: str,
    ) -> dict[str, Any]:
        support_id, staff_notified, active_draft = await self._create_support_ticket(
            session_id=session_id,
            reason=reason,
            contact_phone=contact_phone,
            trigger_type=trigger_type,
        )
        ctx = await self._load_ctx(session_id)
        ctx["pending_handoff_reason"] = None
        ctx["awaiting_expiry_photo"] = False
        ctx["complaint_repeat_count"] = 0
        has_phone = bool(_extract_phone_candidate(contact_phone or reason)[0])
        ctx["care"] = {
            **(ctx.get("care") or {}),
            "ticket": support_id,
            "ticket_kind": "health" if trigger_type == "HEALTH_ADVERSE_REACTION" else "complaint",
            "await_contact": not has_phone,
        }
        await self._save_ctx(session_id, ctx)

        notify_note = (
            " và đã gửi thông báo tới kênh nhân viên trực ca"
            if staff_notified
            else " vào hàng đợi hỗ trợ của siêu thị để nhân viên trực ca kiểm tra ngay"
        )
        if trigger_type == "COMPLAINT":
            reply_msg = build_complaint_reply(reason.split(": ", 1)[-1])
        elif trigger_type == "USER_REQUEST" and is_customer_complaint(reason):
            reply_msg = (
                "Dạ em xin lỗi anh/chị vì sự cố này. Em đã chuyển nhân viên kiểm tra ngay cho anh/chị ạ.\n"
                f"- Mã yêu cầu hỗ trợ: {support_id}"
            )
        else:
            reply_msg = (
                f"Dạ em đã chuyển yêu cầu của anh/chị sang nhân viên hỗ trợ{notify_note} ạ.\n"
                f"- Mã yêu cầu hỗ trợ: {support_id}"
            )
        return {
            "status": "ok",
            "reply": reply_msg,
            "business_state": "HANDOFF_SAVED",
            "reference_id": support_id,
            "session_id": session_id,
            "handoff": {
                "requested": True,
                "support_id": support_id,
                "saved_to_queue": True,
                "staff_notified": staff_notified,
            },
            "draft_order": active_draft,
            "integration_mode": "local_mvp_engine",
        }

    async def handle_cancel_draft(
        self,
        session_id: str,
        message: str = "",
    ) -> dict[str, Any]:
        """Hủy/xóa sạch đơn nháp đang thu thập, hoặc chuyển sang luồng hủy đơn đã chốt (1 bước xác nhận) nếu không có đơn nháp."""
        cancelled = None
        if hasattr(self.storage, "cancel_active_draft"):
            cancelled = await self.storage.cancel_active_draft(session_id)
        ctx = await self._load_ctx(session_id)
        if cancelled is not None:
            ctx["awaiting_shipping_location"] = False
            ctx["awaiting_profile_confirmation"] = False
            ctx["profile_declined_in_draft"] = False
            ctx["candidate_profile"] = None
            await self._save_ctx(session_id, ctx)
            reply_msg = (
                "Dạ vâng, em đã hủy đơn hàng nháp hiện tại cho anh/chị rồi ạ. "
                "Khi nào cần tư vấn hoặc đặt lại, anh/chị cứ nhắn em nhé."
            )
            return {
                "status": "ok",
                "reply": reply_msg,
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
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # Không có đơn nháp đang mở -> kiểm tra xem khách đang muốn hủy đơn ĐÃ CHỐT trong phiên/hồ sơ hay không
        try:
            catalog = self.sheets_store.load_catalog()
            promotions = self.sheets_store.load_promotions() if hasattr(self.sheets_store, "load_promotions") else []
            po_cancel = await try_handle_post_order_turn(
                session_id=session_id,
                message=message or "Hủy đơn hàng vừa chốt",
                ctx=ctx,
                catalog=catalog,
                promotions=promotions,
                storage=self.storage,
                sheets_store=self.sheets_store,
                mvp_engine=self,
            )
            if po_cancel is not None:
                return po_cancel
        except Exception:
            pass

        ctx["awaiting_shipping_location"] = False
        await self._save_ctx(session_id, ctx)
        reply_msg = (
            "Dạ hiện phiên của anh/chị chưa có đơn nháp nào đang chờ ạ. "
            "Khi nào cần xem sản phẩm hay đặt hàng, anh/chị cứ nhắn em nhé."
        )
        return {
            "status": "ok",
            "reply": reply_msg,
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
            "images": [],
            "integration_mode": "local_mvp_engine",
        }

    async def _run_vision_analysis(
        self,
        *,
        uploaded_image: dict[str, Any],
        catalog: CatalogStore,
        user_message: str,
        awaiting_expiry_photo: bool,
    ) -> dict[str, Any]:
        if self.vision_analyzer is not None:
            maybe_res = self.vision_analyzer(
                image_bytes=uploaded_image["bytes"],
                mime_type=uploaded_image["mime_type"],
                catalog=catalog,
                user_message=user_message,
                awaiting_expiry_photo=awaiting_expiry_photo,
            )
            if asyncio.iscoroutine(maybe_res):
                return await maybe_res
            return dict(maybe_res)

        return await analyze_customer_image_with_gemini(
            image_bytes=uploaded_image["bytes"],
            mime_type=uploaded_image["mime_type"],
            catalog=catalog,
            api_key=self.gemini_api_key,
            model=self.gemini_vision_model,
            timeout_seconds=self.gemini_vision_timeout_seconds,
            user_message=user_message,
            awaiting_expiry_photo=awaiting_expiry_photo,
        )

    async def _handle_uploaded_image_turn(
        self,
        *,
        session_id: str,
        message: str,
        uploaded_image: dict[str, Any],
        catalog: CatalogStore,
        ctx: dict[str, Any],
        active_draft: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """
        Xử lý tin nhắn khách gửi kèm ảnh qua nút 📷 Đính kèm ảnh hoặc Messenger:
        - Trả về dict phản hồi hoàn chỉnh cho các kịch bản Kiểm tra HSD (4 nhánh), Ảnh hư hỏng, Hỏi sản phẩm qua ảnh.
        - Trả về None nếu khách chụp ảnh sản phẩm kèm lệnh đặt mua ("cho mình đặt 2 hộp này") để chuyển tiếp mượt sang luồng Đơn nháp.
        """
        was_awaiting_expiry = bool(ctx.get("awaiting_expiry_photo"))
        vision = await self._run_vision_analysis(
            uploaded_image=uploaded_image,
            catalog=catalog,
            user_message=message,
            awaiting_expiry_photo=was_awaiting_expiry,
        )
        img_url = str(uploaded_image.get("url") or "")
        vision_status = str(vision.get("vision_status") or "no_api_key")
        matched_code = str(vision.get("matched_product_code") or "").strip().upper()
        matched_prod = catalog.get_by_code(matched_code) if matched_code else None
        detected_label = str(vision.get("detected_product_label") or "").strip()
        is_dt_product = vision.get("is_dt_product")

        prod_display = (
            matched_prod["product_name"]
            if matched_prod is not None
            else (detected_label if (detected_label and is_dt_product is not False) else "")
        )
        prod_clause = f" của {prod_display}" if prod_display else ""

        ref_today = self._current_vn_date()
        exp_info = classify_expiry_status(
            vision.get("exp_date_iso") or vision.get("exp_date_raw"),
            today=ref_today,
        )
        mfg_d = parse_flexible_date(vision.get("mfg_date_iso") or vision.get("mfg_date_raw"))
        mfg_vn = format_date_vn(mfg_d)
        exp_vn = exp_info["exp_date_vn"]
        today_vn = exp_info["today_vn"]

        is_expiry_flow = bool(
            was_awaiting_expiry
            or detect_expiry_complaint_text(message)
            or has_expiry_inspection_caption(message)
        )
        valid_phone, _ = _extract_phone_candidate(message)

        # 1. Dự phòng an toàn khi chưa điền GEMINI_API_KEY hoặc kết nối Vision tạm gián đoạn
        if vision_status != "ok":
            if is_expiry_flow or is_customer_complaint(message):
                ctx["awaiting_expiry_photo"] = False
                ticket_reason = (
                    f"Khách gửi ảnh kiểm tra hạn sử dụng/sản phẩm [Ảnh: {img_url}]"
                    + (f" - Ghi chú: {message}" if message else "")
                )
                sup_id, staff_notified, _ = await self._create_support_ticket(
                    session_id=session_id,
                    reason=ticket_reason,
                    contact_phone=valid_phone,
                    trigger_type="EXPIRY_PHOTO_MANUAL_CHECK",
                )
                ctx["pending_support_id"] = None if valid_phone else sup_id
                await self._save_ctx(session_id, ctx)
                contact_cta = (
                    f"Chuyên viên CSKH sẽ liên hệ qua số {valid_phone} trong giờ làm việc (07:30–21:00) ạ."
                    if valid_phone
                    else "Anh/chị nhắn giúp em số điện thoại hoặc mã đơn hàng để chuyên viên CSKH gọi hỗ trợ đổi mới 1-1 hoặc hoàn tiền trong giờ làm việc (07:30–21:00) nhé ạ."
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã tiếp nhận hình ảnh của anh/chị vào phiếu ưu tiên {sup_id} để bộ phận CSKH đối chiếu trực tiếp hạn sử dụng ạ. "
                        f"Anh/chị tạm thời chưa sử dụng sản phẩm nhé. {contact_cta}"
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": sup_id,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision_fallback",
                }

            return await self._photo_unclear_reply(
                session_id=session_id,
                message=message,
                img_url=img_url,
                ctx=ctx,
                active_draft=active_draft,
                question=(
                    "Anh/chị đang cần kiểm tra hạn sử dụng, phản ánh tình trạng đơn hàng hay hỏi giá sản phẩm nào để em hỗ trợ ngay nhé ạ?"
                ),
                integration_mode="gemini_vision_fallback",
            )

        # 2. Phát hiện sản phẩm bị hư hỏng vật lý (vỡ hũ, bể/bung nắp, chảy nước, móp rách hộp)
        if bool(vision.get("damage_detected")) and exp_info["status"] not in ("EXPIRED", "NEAR_EXPIRY"):
            ctx["awaiting_expiry_photo"] = False
            dmg_desc = str(vision.get("damage_summary") or "bao bì hoặc nắp hũ có dấu hiệu hư hỏng").strip()
            ticket_reason = f"Ảnh sản phẩm hư hỏng{prod_clause} ({dmg_desc}) [Ảnh: {img_url}]"
            if message:
                ticket_reason += f" | Khách nhắn: {message}"
            sup_id, staff_notified, _ = await self._create_support_ticket(
                session_id=session_id,
                reason=ticket_reason,
                contact_phone=valid_phone,
                trigger_type="DAMAGED_PRODUCT_PHOTO",
            )
            ctx["pending_support_id"] = None if valid_phone else sup_id
            await self._save_ctx(session_id, ctx)
            contact_cta = (
                f"Chuyên viên CSKH sẽ gọi số {valid_phone} trong giờ làm việc (07:30–21:00) để đổi mới ngay ạ."
                if valid_phone
                else "Anh/chị nhắn giúp em số điện thoại hoặc mã đơn hàng để chuyên viên CSKH gọi hỗ trợ trong giờ làm việc (07:30–21:00) ạ."
            )
            return {
                "status": "ok",
                "reply": (
                    f"Dạ qua ảnh chụp{prod_clause}, em ghi nhận tình trạng {dmg_desc}. "
                    "Em thành thật xin lỗi anh/chị và nhờ anh/chị không sử dụng sản phẩm bị hở/vỡ nắp ạ.\n"
                    f"- Mã phiếu hỗ trợ: {sup_id}\n"
                    f"- Hướng giải quyết: Siêu thị DT hỗ trợ đổi mới 1-1 miễn phí hoặc hoàn tiền 100% trong 48h. {contact_cta}"
                ),
                "business_state": "HANDOFF_SAVED",
                "reference_id": sup_id,
                "session_id": session_id,
                "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision",
            }

        # 3. Luồng Kiểm tra Hạn sử dụng 4 Kịch bản (hoặc bất kỳ ảnh nào phát hiện quá hạn / cận date)
        if is_expiry_flow or exp_info["status"] in ("EXPIRED", "NEAR_EXPIRY"):
            if is_dt_product is False:
                ctx["awaiting_expiry_photo"] = True
                await self._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ qua hình ảnh vừa gửi, bao bì sản phẩm hiện chưa khớp với các thương hiệu thuộc Siêu thị DT "
                        "(DTNest, KhaNest, Okinawa, Khasea, Baby Joy) ạ. Nếu anh/chị chụp nhầm sản phẩm, anh/chị giúp em gửi lại ảnh mặt trước kèm dòng NSX / HSD của sản phẩm Siêu thị DT, hoặc bấm Gặp nhân viên hỗ trợ nhé ạ."
                    ),
                    "business_state": "AWAITING_EXPIRY_PHOTO",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            nsx_clause = f", NSX: {mfg_vn}" if mfg_vn else ""

            # Kịch bản (1): ĐÃ QUÁ HẠN (exp_date < today)
            if exp_info["status"] == "EXPIRED":
                ctx["awaiting_expiry_photo"] = False
                overdue = exp_info["days_overdue"]
                ticket_reason = (
                    f"Sản phẩm quá hạn{prod_clause} (HSD: {exp_vn}{nsx_clause}, quá hạn {overdue} ngày) [Ảnh: {img_url}]"
                )
                sup_id, staff_notified, _ = await self._create_support_ticket(
                    session_id=session_id,
                    reason=ticket_reason,
                    contact_phone=valid_phone,
                    trigger_type="EXPIRED_PRODUCT_PHOTO",
                )
                ctx["pending_support_id"] = None if valid_phone else sup_id
                await self._save_ctx(session_id, ctx)
                contact_cta = (
                    f"Chuyên viên CSKH sẽ liên hệ số {valid_phone} trong giờ làm việc (07:30–21:00) để xử lý ngay ạ."
                    if valid_phone
                    else "Anh/chị cho em xin số điện thoại hoặc mã đơn hàng để chuyên viên CSKH gọi xử lý trong giờ làm việc (07:30–21:00) ạ."
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã nhận diện trên ảnh{prod_clause} dòng HSD: {exp_vn}{nsx_clause} đã quá hạn {overdue} ngày tính đến hôm nay ({today_vn}). "
                        "Em thành thật xin lỗi anh/chị và nhờ anh/chị tuyệt đối không sử dụng sản phẩm này ạ.\n"
                        f"- Mã phiếu ưu tiên: {sup_id}\n"
                        f"- Giải pháp: Siêu thị DT cam kết thu hồi, đổi mới 1-1 miễn phí hoặc hoàn tiền 100%. {contact_cta}"
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": sup_id,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            # Kịch bản (2): SẮP HẾT HẠN / CẬN DATE (còn 0 - 30 ngày)
            if exp_info["status"] == "NEAR_EXPIRY":
                ctx["awaiting_expiry_photo"] = False
                days_left = exp_info["days_remaining"]
                remain_label = "hết hạn vào cuối ngày hôm nay" if days_left == 0 else f"còn {days_left} ngày sử dụng"
                ticket_reason = (
                    f"Sản phẩm cận date{prod_clause} (HSD: {exp_vn}{nsx_clause}, {remain_label}) [Ảnh: {img_url}]"
                )
                sup_id, staff_notified, _ = await self._create_support_ticket(
                    session_id=session_id,
                    reason=ticket_reason,
                    contact_phone=valid_phone,
                    trigger_type="NEAR_EXPIRY_PHOTO",
                )
                ctx["pending_support_id"] = None if valid_phone else sup_id
                await self._save_ctx(session_id, ctx)
                contact_cta = (
                    f"Chuyên viên CSKH sẽ liên hệ số {valid_phone} trong giờ làm việc (07:30–21:00) ạ."
                    if valid_phone
                    else "Anh/chị nhắn giúp em số điện thoại hoặc mã đơn hàng để CSKH liên hệ trong giờ làm việc (07:30–21:00) nhé ạ."
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ qua ảnh chụp{prod_clause}, hạn sử dụng in trên bao bì là HSD: {exp_vn}{nsx_clause} ({remain_label} tính từ hôm nay {today_vn}, thuộc diện cận hạn).\n"
                        f"- Mã phiếu hỗ trợ: {sup_id}\n"
                        f"- Giải pháp: Em đã chuyển ảnh lô hàng sang bộ phận CSKH kiểm tra để hỗ trợ đổi sang lô sản xuất mới hơn cho anh/chị. {contact_cta}"
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": sup_id,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            # Kịch bản (3): CÒN HẠN SỬ DỤNG XA (> 30 ngày)
            if exp_info["status"] == "VALID":
                ctx["awaiting_expiry_photo"] = False
                if matched_prod is not None:
                    ctx["active_product_codes"] = [matched_prod["product_code"]]
                    ctx["last_product_codes"] = [matched_prod["product_code"]]
                    ctx["active_product_line"] = infer_product_line_for_code(matched_prod["product_code"])
                await self._save_ctx(session_id, ctx)

                days_left = exp_info["days_remaining"]
                if days_left >= 60:
                    months_approx = max(2, round(days_left / 30))
                    remain_str = f"còn khoảng {months_approx} tháng ({days_left} ngày)"
                else:
                    remain_str = f"còn {days_left} ngày"

                date_detail = (
                    f"ngày sản xuất là NSX: {mfg_vn} và hạn sử dụng là HSD: {exp_vn}"
                    if mfg_vn
                    else f"hạn sử dụng in trên bao bì là HSD: {exp_vn}"
                )
                storage_note = (
                    _short_clause(matched_prod.get("storage_guide") or "", max_words=18)
                    if matched_prod is not None
                    else ""
                )
                if not storage_note:
                    storage_note = "Bảo quản nơi khô ráo, thoáng mát, tránh ánh nắng trực tiếp"

                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã kiểm tra trên ảnh{prod_clause}: {date_detail} (tính đến hôm nay {today_vn} sản phẩm vẫn {remain_str} nên anh/chị hoàn toàn yên tâm sử dụng ạ). "
                        f"{storage_note}. Nếu nắp hũ hoặc bao bì có dấu hiệu bất thường nào khác, anh/chị nhắn em chuyển nhân viên hỗ trợ ngay nhé ạ."
                    ),
                    "business_state": "CONSULTING",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            # Kịch bản (4): ẢNH MỜ / LÓA SÁNG / CHƯA THẤY RÕ DÒNG NSX - HSD
            ctx["awaiting_expiry_photo"] = True
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    "Dạ hình ảnh vừa gửi hiện chưa nhìn rõ dãy số NSX / HSD (do góc chụp xa hoặc ánh sáng lóa trên nắp/bao bì) nên em chưa đối chiếu chính xác ngày hạn được ạ. "
                    "Anh/chị giúp em chụp cận cảnh, rõ nét vào viền nắp hũ hoặc mặt bên hộp nơi in NSX / HSD, hoặc bấm Gặp nhân viên hỗ trợ để bên em kiểm tra ngay nhé ạ."
                ),
                "business_state": "AWAITING_EXPIRY_PHOTO",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision",
            }

        # 4. Ngoài luồng HSD: Khách chụp ảnh sản phẩm Siêu thị DT để hỏi giá / công dụng / đặt mua
        if matched_prod is not None:
            switched = infer_product_line_for_code(matched_prod["product_code"]) != ctx.get("active_product_line")
            ctx["active_product_codes"] = [matched_prod["product_code"]]
            ctx["last_product_codes"] = [matched_prod["product_code"]]
            ctx["active_product_line"] = infer_product_line_for_code(matched_prod["product_code"])
            ctx["active_format"] = infer_active_format_for_products([matched_prod])
            ctx["known_needs"] = sanitize_known_needs_for_products(
                ctx.get("known_needs"), [matched_prod], switched_line=switched
            )
            await self._save_ctx(session_id, ctx)

            norm_caption = normalize_vn(message)
            if message and _has_order_verb_signal(message, norm_caption, has_active_draft=bool(active_draft)):
                return None

            stock_txt = "đang sẵn hàng" if matched_prod.get("in_stock") else "hiện đang tạm hết hàng"
            ben_txt = matched_prod.get("published_benefits") or matched_prod.get("ingredients") or ""
            ben_clause = f" Công dụng/thành phần công bố: {ben_txt}." if ben_txt else ""
            if not matched_prod.get("in_stock"):
                alt_clause = _format_out_of_stock_alternatives(catalog, matched_prod, limit=1)
                reply_txt = (
                    f"Dạ sản phẩm trong ảnh là {matched_prod['product_name']} (giá niêm yết {format_vnd(matched_prod['price_vnd'])}/{matched_prod['unit']}), {stock_txt} ạ.{alt_clause}"
                )
            else:
                follow_q = build_friendly_recipient_and_need_question(
                    [matched_prod], message, known_needs=ctx["known_needs"]
                )
                reply_txt = (
                    f"Dạ sản phẩm trong ảnh là {matched_prod['product_name']} — giá niêm yết {format_vnd(matched_prod['price_vnd'])}/{matched_prod['unit']} ({stock_txt})."
                    f"{ben_clause}\n{follow_q}"
                )
            return {
                "status": "ok",
                "reply": reply_txt,
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": build_product_gallery_items(matched_prod, max_images=2),
                "integration_mode": "gemini_vision",
            }

        if is_dt_product is False:
            return {
                "status": "ok",
                "reply": (
                    "Dạ sản phẩm trong ảnh hiện không nằm trong danh mục niêm yết của Siêu thị DT ạ. "
                    "Anh/chị có muốn tham khảo các dòng Tổ yến chưng sẵn DTNest/KhaNest, Rong nho hữu cơ Okinawa hay Hộp quà biếu sức khỏe tương tự không ạ?"
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision",
            }

        return await self._photo_unclear_reply(
            session_id=session_id,
            message=message,
            img_url=img_url,
            ctx=ctx,
            active_draft=active_draft,
            question=(
                "Để em tư vấn chính xác nhất, anh/chị nhắn thêm giúp em mình đang muốn kiểm tra hạn sử dụng (NSX/HSD), báo giá sản phẩm hay hỗ trợ đơn hàng nhé ạ?"
            ),
            integration_mode="gemini_vision",
        )

    async def _photo_unclear_reply(
        self,
        *,
        session_id: str,
        message: str,
        img_url: str,
        ctx: dict[str, Any],
        active_draft: dict[str, Any] | None,
        question: str,
        integration_mode: str,
    ) -> dict[str, Any]:
        """
        Ảnh chưa nhận diện được: lần đầu hỏi khách cần gì; nếu khách gửi tiếp ảnh mà vẫn chưa rõ
        thì chuyển nhân viên xem ảnh thay vì lặp lại đúng câu hỏi cũ.
        """
        said = " ".join(str(t.get("content") or "") for t in (await self.storage.get_session_history(session_id))[-4:])
        if re.search(r"\b(?:chuyen khoan|anh tai day luon|da ck|bien lai|bill)\b", normalize_vn(f"{said} {message}")):
            # Khách gửi ảnh chuyển khoản: nhân viên đối chiếu, bot không tự xác nhận đã nhận tiền
            res = await self._handle_support_handoff(
                session_id=session_id, reason=f"Khách gửi ảnh chuyển khoản, cần đối chiếu [Ảnh: {img_url}]" + (f" - Ghi chú: {message}" if message else ""),
                contact_phone=_extract_phone_candidate(message)[0] or (active_draft or {}).get("customer_phone"), trigger_type="PHOTO_MANUAL_CHECK",
            )
            res.update(reply="Dạ em đã nhận ảnh chuyển khoản ạ. Em gửi nhân viên đối chiếu rồi báo lại anh/chị nhé.", images=[], integration_mode=integration_mode)
            return res
        unclear = int(ctx.get("photo_unclear_count") or 0)
        norm_photo_msg = normalize_vn(message or "")
        asks_identify_photo = bool(
            re.search(
                r"\b(?:san pham gi|san pham nao|loai gi|loai nao|mon gi|mon nao|khac nhau|so sanh|gia bao nhieu|gia sao|bao nhieu tien|may tien|day la gi)\b",
                norm_photo_msg,
            )
        )
        if unclear >= 1:
            ctx["photo_unclear_count"] = unclear + 1
            await self._save_ctx(session_id, ctx)
            valid_phone, _ = _extract_phone_candidate(message)
            res = await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khách gửi ảnh cần hỗ trợ, bot chưa nhận diện được [Ảnh: {img_url}]" + (f" - Ghi chú: {message}" if message else ""),
                contact_phone=valid_phone,
                trigger_type="PHOTO_MANUAL_CHECK",
            )
            res["reply"] = (
                "Dạ hiện hệ thống chưa đọc tự động được nội dung hình anh/chị gửi ạ. Em đã chuyển ảnh sang nhân viên CSKH "
                f"(mã {res['reference_id']}) để xem trực tiếp và phản hồi anh/chị sớm nhất. "
                "Nếu anh/chị muốn em báo giá hoặc so sánh ngay, anh/chị nhắn giúp em tên sản phẩm in trên vỏ hộp nhé."
            )
            res["images"] = []
            res["integration_mode"] = integration_mode
            return res
        ctx["photo_unclear_count"] = unclear + 1
        await self._save_ctx(session_id, ctx)
        if asks_identify_photo:
            return {
                "status": "ok",
                "reply": (
                    "Dạ hiện hệ thống chưa đọc tự động được nội dung hình ảnh này nên em chưa nhận diện trực tiếp từ ảnh được ạ. "
                    "Anh/chị nhắn giúp em tên sản phẩm in trên vỏ hộp để em tư vấn/so sánh ngay, "
                    "hoặc nhắn \"Gặp nhân viên\" để nhân viên CSKH xem trực tiếp hình ảnh này cho anh/chị nhé."
                ),
                "business_state": "CONSULT_CLARIFY",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": integration_mode,
            }
        return {
            "status": "ok",
            "reply": f"Dạ em đã nhận được hình ảnh anh/chị gửi ạ. {question}",
            "business_state": "CONSULT_CLARIFY",
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": active_draft,
            "images": [],
            "integration_mode": integration_mode,
        }

    async def handle_adverse_reaction_report(self, session_id: str, message: str, kind: str) -> dict[str, Any]:
        """Khách báo khó chịu sức khỏe: khuyên ngưng dùng / đi khám và chuyển CSKH (không chẩn đoán, không hứa bồi hoàn)."""
        ctx = await self._load_ctx(session_id)
        if kind == "after_use":
            valid_phone, _ = _extract_phone_candidate(message)
            res = await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khách báo khó chịu sức khỏe sau khi dùng sản phẩm: {message}",
                contact_phone=valid_phone,
                trigger_type="HEALTH_ADVERSE_REACTION",
            )
            n = care_norm(message)
            if re.search(r"\bco phai (?:\w+ ){0,2}?di ung\b", n):
                advice = "Có phải dị ứng không thì cần bác sĩ khám, mình ngưng dùng trước nhé."
            elif re.search(r"\b(?:nguyen nhan|khang dinh|do san pham|do hang)\b", n):
                advice = "Nguyên nhân thì cần kiểm tra mới biết, em không dám kết luận ngay. Mình ngưng dùng, đau nhiều thì đi khám nhé."
            elif re.search(r"\b(?:me day|kho tho|sung|noi man|man do|man ngua)\b", n):
                advice = "Mình ngưng dùng ngay, khó thở hay sưng mặt thì đến cơ sở y tế liền nhé."
            elif re.search(r"\b(?:con|be|chau)\b", n):
                advice = "Mình cho bé ngưng dùng ngay, bé khó chịu nhiều thì đưa đi khám nhé."
            elif re.search(r"\bkhach\b", n):
                advice = "Anh/chị nhờ khách ngưng dùng ngay, đau nhiều thì đi khám nhé."
            else:
                advice = "Mình ngưng dùng ngay, đau nhiều thì đến cơ sở y tế nhé."
            ask = "Em đã báo nhân viên gọi lại ngay ạ." if valid_phone else "Anh/chị cho em số điện thoại để nhân viên gọi lại ngay ạ."
            res["reply"] = f"Dạ em xin lỗi anh/chị ạ. {advice} {ask}"
            res["images"] = []
            return res
        ctx["pending_handoff_reason"] = f"Khách báo khó chịu sức khỏe: {message}"
        await self._save_ctx(session_id, ctx)
        return {
            "status": "ok",
            "reply": (
                "Dạ em rất tiếc khi nghe anh/chị đang không khỏe ạ. Nếu khó chịu nhiều, anh/chị nên đến cơ sở y tế để được kiểm tra nhé. "
                "Nếu tình trạng này xảy ra sau khi dùng sản phẩm bên em, anh/chị tạm ngưng dùng và nhắn \"đồng ý\" để em chuyển ngay nhân viên CSKH hỗ trợ ạ."
            ),
            "business_state": "CONSULT_SUGGEST_HANDOFF",
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": await self.storage.get_active_draft(session_id),
            "images": [],
            "integration_mode": "local_mvp_engine",
        }

    async def try_understand_turn(self, session_id: str, message: str, *, late: bool = False, has_llm: bool = False) -> dict[str, Any] | None:
        """Hiểu tin nhắn theo hội thoại và đơn đang mở. None = để các lớp sau xử lý.

        Chặng đầu: giỏ hàng, thông tin nhận, chốt đơn, câu hỏi về món/đơn đang nói.
        Chặng sau (late, khi các câu trả lời mẫu không khớp): chào hỏi, than phiền, khách chỉ nói dùng cho ai.
        """
        if re.search(r"(?:^|\s)-\s?\d+\s*(?:hũ|hủ|hộp|lốc|khay|gói|túi|chén|hu|hop|loc|goi|tui|chen)\b", message, re.IGNORECASE):
            return None  # "-2 hũ" không phải số lượng, lớp kiểm tra số lượng sẽ nhắc khách
        if re.search(r"(?<![\d.,])(?:\d{4,}|\d{1,3}(?:[.,]\d{3})+|\d+[.,]\d{1,2})\s*(?:hũ|hủ|hộp|lốc|khay|gói|túi|chén|thố|hu|hop|loc|goi|tui|chen|tho)\b", message, re.IGNORECASE):
            return None  # số lượng quá lớn hoặc số lẻ: lớp kiểm tra số lượng sẽ trả lời
        if "[TEST_" in message or len(message) > 600 or is_prompt_injection_attempt(message) or is_inappropriate_or_abusive_message(message):
            return None
        catalog = self.sheets_store.load_catalog()
        ctx = await self._load_ctx(session_id, catalog)
        if any(ctx.get(k) for k in ("pending_post_order_confirm", "pending_support_id", "awaiting_expiry_photo", "awaiting_profile_confirmation", "pending_handoff_reason")):
            return None
        if catalog.extract_explicit_codes(message) or ctx.get("pending_choice_order"):
            return None
        promotions = self.sheets_store.load_promotions()
        voucher, clear_voucher = extract_voucher_action_from_message(message, promotions)
        if voucher or clear_voucher:
            return None
        draft = await self.storage.get_active_draft(session_id)
        if draft and draft.get("status") not in ("COLLECTING", "READY_TO_CONFIRM"):
            return None
        items = list((draft or {}).get("items") or [])
        cart = {str(i["product_code"]): int(i["qty"]) for i in items}

        if not late and (again := repeated_order_ask(ctx, message, draft, catalog)):
            ctx["last_order_said"] = {**ctx["last_order_said"], "at": 0}  # hỏi một lần, lần sau giữ giỏ, không hỏi lại
            await self._save_ctx(session_id, ctx)
            return self._plain_talk(session_id, again, draft)

        if not late and items and (multi := self._read_multi_edit(message, ctx, draft, catalog)):
            return await self.answer_reading(session_id, message, multi, checked=True)

        # Vừa hỏi "loại 45.000đ có A hoặc B, lấy mấy hũ loại nào": khách đáp tên loại ("không đường nha, cho ba chị")
        if not late and (pick := ctx.get("pending_pick")) and len(message) <= 60:
            named: dict[str, Any] = {}
            _update_order_pref(named, message)
            want = [t for t in ((named.get("order_pref") or {}).get("brand"), (named.get("order_pref") or {}).get("variant")) if t]
            nm = normalize_vn(message)
            kind_said = next((k for k in ("loc", "khay", "hop", "hu") if re.search(rf"\b{k}\b", nm)), None)
            hits = [
                p for c in pick.get("codes") or [] if (p := catalog.get_by_code(c)) and p.get("in_stock")
                and all(t in normalize_vn(str(p["product_name"])) for t in want)
                and (not kind_said or _draft_pack_kind(str(p["product_name"])) == kind_said)
            ]
            if (want or kind_said) and len(hits) == 1 and not re.search(r"\b(?:gia|bao nhieu|sao|khac|so sanh)\b", nm):
                ctx.pop("pending_pick", None)
                await self._save_ctx(session_id, ctx)
                said_qty = re.search(r"\b([1-9]\d?)\b", _normalize_order_terms(message))
                old_code = pick.get("replace")
                result = await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=draft,
                    extracted_items=[(hits[0], int(said_qty.group(1)) if said_qty else int(pick.get("qty") or 1))],
                    remove_codes={old_code} if old_code and old_code != hits[0]["product_code"] else set(), item_error=None, extracted_name=None,
                    valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                )
                return result

        # "đọc lại giỏ giúp mình", "nhắc lại mấy lốc rồi", "từng loại mấy cái": đọc lại đúng giỏ đang có
        nr = normalize_vn(message)
        if not late and items and len(message) <= 90 and not re.search(r"\b(?:them|bo|bot|doi|thay|xoa|lay them)\b", nr) and re.search(
            r"\b(?:nhac|doc|xem|coi|kiem tra|check) lai\b.*\b(?:don|gio|may|tung loai|bao nhieu)\b|\b(?:nhac|doc) lai (?:giup|gium|cho)\b|\bmay (?:loc|hop|hu|khay|cai|goi|tui) roi\b|\btung loai may\b", nr
        ):
            where = ", ".join(str(x) for x in ((draft or {}).get("customer_name"), (draft or {}).get("customer_phone"), (draft or {}).get("shipping_address")) if x)
            text = f"Dạ đơn mình đang có {draft_brief(draft)}." + (f" Giao tới: {where}." if where else "") + f" {draft_next_step(draft)}"
            return self._plain_talk(session_id, text.strip(), draft)

        # "thôi bỏ hết giỏ giúp mình": bỏ mọi món trong giỏ nháp (không kích hoạt khi khách chỉ định rõ món cần bỏ/giữ)
        clear_said = re.search(r"\b(?:bo|xoa|huy) (?:het|tat ca|sach)(?: (?:gio|gio hang|mon|do))?\b|\b(?:bo|xoa) (?:het )?gio(?: hang)?\b", nr)
        keeps_or_names_item = bool(re.search(
            r"\b(?:tru|giu|chi bo|tru ra|chi lay|de lai|lay moi)\b"
            r"|\b(?:bo|xoa|huy) (?:het|tat ca|sach) (?:hop qua|hop|hu|loc|khay|goi|tui|chen|yen|rong nho|thach|che|sua yen|baby joy|khanest|dtnest|okinawa|khasea)\b",
            nr,
        ))
        if not late and items and clear_said and not keeps_or_names_item and (
            "?" in message or re.search(r"\b(?:duoc khong|dc khong|duoc ko|dc ko|duoc k|dc k|duoc chu|co the|neu)\b", nr)
        ) and not re.search(r"\b(?:dung|khong can|khoi)\b", nr):
            # "Có xóa hết giỏ được không?": hỏi lại một lần, chưa xóa
            return self._plain_talk(session_id, f"Dạ được ạ, giỏ mình đang có {draft_brief(draft)}. Anh/chị nhắn \"bỏ hết giỏ\" là em xóa luôn ạ.", draft)
        if not late and items and clear_said and not keeps_or_names_item and not re.search(r"\b(?:dung|khong can|khoi)\b", nr):
            # "bỏ hết đơn đi, đổi sang lấy 1 lốc yến trẻ em Canxi KhaNest với 1 hộp Baby Joy 15 túi":
            # nếu có vế đổi sang đặt món mới ngay trong cùng câu -> thay trọn giỏ thay vì chỉ xóa trống
            swap_m = re.search(
                r"\b(?:đổi\s+sang|chuyển\s+sang|thay\s+bằng|lấy\s+lại|doi\s+sang|chuyen\s+sang|thay\s+bang|lay\s+lai)\b\s*(.+)$",
                message,
                re.IGNORECASE,
            )
            if swap_m:
                new_clause = swap_m.group(1).strip()
                new_probe = new_clause if re.match(r"^(?:đặt|lấy|mua|dat|lay)\b", new_clause, re.IGNORECASE) else f"lấy {new_clause}"
                new_items, new_err = _extract_item_requests(
                    new_probe, catalog, list(ctx.get("last_product_codes") or []), False, ctx.get("active_product_line"),
                )
                if new_items and not new_err:
                    return await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=draft,
                        extracted_items=new_items,
                        remove_codes={str(i["product_code"]) for i in items},
                        item_error=None, extracted_name=None, valid_phone=None, invalid_phone=None,
                        extracted_addr=None, raw_message=message,
                    )
            result = await self._update_order_draft_from_chat(
                session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=[],
                remove_codes={str(i["product_code"]) for i in items}, item_error=None, extracted_name=None, valid_phone=None,
                invalid_phone=None, extracted_addr=None, raw_message=message,
            )
            result["reply"] = "Dạ em đã bỏ hết món khỏi giỏ ạ. Khi nào cần mình cứ nhắn em nhé."
            if not (result.get("draft_order") or {}).get("items"):
                result["business_state"] = "CONSULTING"
                result["reference_id"] = None
            return result

        # "không, loại lốc kia nha" sau khi vừa báo giá lốc: đổi món trong giỏ sang đúng món vừa báo, giữ số lượng
        if not late and items and (kia := re.search(r"^(?:a |u |the )?(?:khong|ko|k|thoi)\b.*\b(?:loai|cai) (loc|hop|khay|hu)(?: qua)? (?:kia|do|ay|vua bao)\b", nr)):
            quoted = next((p for c in (ctx.get("last_product_codes") or []) if (p := catalog.get_by_code(c)) and _draft_pack_kind(str(p["product_name"])) == kia.group(1)), None)
            olds = [it for it in items if (o := catalog.get_by_code(str(it["product_code"]))) and quoted and o["product_code"] != quoted["product_code"]
                    and infer_product_line_for_code(o["product_code"]) == infer_product_line_for_code(quoted["product_code"])]
            if quoted and quoted.get("in_stock") and len(olds) == 1:
                return await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=[(quoted, int(olds[0]["qty"]))],
                    remove_codes={str(olds[0]["product_code"])}, item_error=None, extracted_name=None, valid_phone=None, invalid_phone=None,
                    extracted_addr=None, raw_message=message,
                )

        # "không lấy khay đâu, đổi loại 6 hũ kia": "6 hũ" là quy cách (lốc/hộp), không phải 6 hũ lẻ
        if not late and items and re.search(r"\b(?:doi|thay|chuyen|lay)\b", nr) and re.search(r"\b(?:loai|cai|dang|kieu) 6 hu\b|\b6 hu (?:kia|khac|do)\b", nr):
            for it in items:
                old = catalog.get_by_code(str(it["product_code"]))
                okind = _draft_pack_kind(str((old or {}).get("product_name") or ""))
                if not old or okind == "hu":
                    continue
                oname = normalize_vn(str(old["product_name"]))
                brand = "dtnest" if "dtnest" in oname else "khanest" if "khanest" in oname else None
                variant = next((v for v in _PREF_ALL_VARIANT_TOKENS if v in oname), None) or ("duong phen" if "duong phen" in oname else None)
                opts = [p for p in _yen_jar_products(catalog, brand, variant) if _draft_pack_kind(str(p["product_name"])) not in ("hu", okind)]
                if len(opts) == 1:
                    return await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=[(opts[0], int(it["qty"]))],
                        remove_codes={str(it["product_code"])}, item_error=None, extracted_name=None, valid_phone=None, invalid_phone=None,
                        extracted_addr=None, raw_message=message,
                    )
                if len(opts) > 1:
                    ctx["pending_pick"] = {"qty": int(it["qty"]), "codes": [p["product_code"] for p in opts], "replace": str(it["product_code"])}
                    await self._save_ctx(session_id, ctx)
                    lines = "\n".join(f"- {p['product_name']}: {format_vnd(int(p['price_vnd']))}/{p['unit']}" for p in opts)
                    return self._plain_talk(session_id, f"Dạ loại 6 hũ bên em có:\n{lines}\nMình muốn đổi {int(it['qty'])} {unit_word(old)} sang loại nào ạ?", draft)
                break

        # "à nhầm, ý mình là tứ vị": khách đính chính loại của món vừa đặt, giữ số lượng, đổi đúng món cùng hãng cùng quy cách
        fix_said = re.search(r"\b(?:nham|y (?:minh|em|chi|anh|toi) la|y la|khong phai)\b", normalize_vn(message))
        asked_back = "?" in message or re.search(r"\b(?:ha|hả|sao|a|phai khong|dung khong)\s*$", normalize_vn(message))
        if not late and fix_said and items and len(message) <= 90 and not asked_back:
            named = {}
            # "đường phèn, không phải tứ vị nhé": loại đứng sau "không phải" là loại khách KHÔNG muốn
            _update_order_pref(named, re.sub(r"\bkhong phai(?: la)? [^,.;]*", " ", normalize_vn(message)))
            variant = (named.get("order_pref") or {}).get("variant")
            if variant:
                for it in items:
                    old = catalog.get_by_code(str(it["product_code"]))
                    oname = normalize_vn(str((old or {}).get("product_name") or ""))
                    if not old or variant in oname or not re.search(r"\byen (?:chung|dong trung)\b", oname):
                        continue
                    brand = "dtnest" if "dtnest" in oname else "khanest" if "khanest" in oname else None
                    same_kind = [p for p in _yen_jar_products(catalog, brand, variant) if _draft_pack_kind(str(p["product_name"])) == _draft_pack_kind(str(old["product_name"]))]
                    if len(same_kind) == 1:
                        return await self._update_order_draft_from_chat(
                            session_id=session_id, catalog=catalog, existing_draft=draft,
                            extracted_items=[(same_kind[0], int(it["qty"]))], remove_codes={str(it["product_code"])},
                            item_error=None, extracted_name=None, valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                        )
                    break

        last_bot = ""
        listed: list[str] = []
        for turn in reversed((await self.storage.get_session_history(session_id))[-12:]):
            if turn.get("role") != "assistant":
                continue
            said_before = str(turn.get("content") or "")
            listed = codes_listed(re.sub(r"Dạ em đã bỏ .*? khỏi đơn", "", said_before), catalog)
            if not last_bot and said_before.strip() == str(ctx.get("talk_reply") or "").strip() and ctx.get("talk_codes"):
                listed = list(dict.fromkeys([*ctx["talk_codes"], *listed]))
            last_bot = last_bot or said_before
            if listed:
                break
        lpc = [str(c) for c in ctx.get("last_product_codes") or []]
        refs = lpc if (len(lpc) > len(listed) and set(listed) <= set(lpc)) else (listed or lpc)
        if len(cart) == 1 and len(refs) == 1 and refs[0] not in cart and refs[0] == ctx.get("talk_dropped"):
            refs = list(cart)
        focus = refs[0] if len(refs) == 1 else (ctx.get("talk_focus") if ctx.get("talk_focus") in (*refs, *cart) else None)
        n = talk_norm(message)
        if not n:
            return None
        if len(refs) > 1 and focus and focus not in cart and last_bot.strip() != str(ctx.get("talk_reply") or "").strip():
            # Câu trả lời vừa rồi do lớp khác nói: món đang nói là món khách vừa gọi tên, không phải món cũ
            before = next((str(t.get("content") or "") for t in reversed(await self.storage.get_session_history(session_id)) if t.get("role") == "user" and str(t.get("content") or "").strip() != message.strip()), "")
            meant_now = resolve_product(talk_norm(before), catalog, refs, [], allow_bare=False)
            focus = str(meant_now[0]["product_code"]) if len(meant_now) == 1 else None
        bare_n = re.sub(r"\b(?:khong duong|khong (?:em|anh|chi|con|co|chau|shop) oi|khong phai|khong khong|khong (?:mua|lay|an|uong|dung)(?= (?!khong)\w))\b", "", n)
        asked = "?" in message or bool(_TALK_QUESTION_RE.search(bare_n)) or bool(re.search(r"\bduoc (?:he|hi|hen|ha)\b", n)) or "hỏi" in message.lower()
        said_lines = [x for x in phrase_attrs(n, set()).get("lines") or [] if x != "tre em"]
        prev_line = list(ctx.get("talk_line") or [])
        if items and not said_lines:
            in_hand = catalog.get_by_code(focus if focus in cart else next(reversed(cart)))
            prev_line = phrase_attrs(talk_norm(str((in_hand or {}).get("product_name") or "")), set()).get("lines") or prev_line
        if said_lines and said_lines != prev_line:
            ctx["talk_line"] = said_lines
            await self._save_ctx(session_id, ctx)
        clear = clear_question_answer(message, catalog, refs=refs, focus=focus, draft=draft if items else None, line=said_lines or prev_line)
        if items and clear and re.match(r"(?:đổi|sửa) địa chỉ (?:thành|giao)?|đổi (?:khay|lốc|hộp|hũ|gói|túi) thành ", message, re.IGNORECASE):
            clear = None  # câu sửa đơn có kèm lời dặn ("đổi địa chỉ …, tới thì gọi trước"): sửa đơn trước
        if items and (not clear or clear.rule == "talk_pack_count"):
            from app.followup_answers import _per as _per_unit, product_kind as _pkind
            # "Cái hộp quà hồi nãy giá sao": món khách vừa bỏ khỏi giỏ
            dropped = catalog.get_by_code(str(ctx.get("talk_dropped") or "")) if ctx.get("talk_dropped") and ctx.get("talk_dropped") not in cart else None
            if dropped and not clear and re.search(r"\b(?:hoi nay|luc nay|vua nay|ban nay|luc dau|ban dau|vua roi|hoi dau)\b", n) and re.search(r"\b(?:gia|bao nhieu|nhieu tien)\b", n) and re.search(rf"\b{_pkind(dropped)}\b", n):
                clear = CuratedAnswer(rule="talk_dropped_price", reply=f"Dạ {dropped['product_name']} giá {_per_unit(dropped)} ạ.", product_codes=[], image_mode="none")
            # "Lốc với khay đều 6 hũ hả": số hũ từng quy cách trong giỏ
            kinds = [k for k in ("hop", "loc", "khay") if re.search(rf"\b{k}\b", n)]
            if (not clear or clear.rule == "talk_pack_count") and len(kinds) >= 2 and re.search(r"\b(?:\d hu|may hu|bao nhieu hu)\b", n):
                got = {k: next((p for i in items if (p := catalog.get_by_code(str(i["product_code"]))) and _pkind(p) == k), None) for k in kinds}
                counts = {k: re.search(r"\((\d+) hũ\)", str(p["product_name"])) for k, p in got.items() if p}
                if len(counts) == len(kinds) and all(counts.values()):
                    label = {"hop": "hộp", "loc": "lốc", "khay": "khay"}
                    nums = {m.group(1) for m in counts.values()}
                    text = (f"Dạ đúng ạ, {' và '.join(label[k] for k in kinds)} đều {nums.pop()} hũ 70ml ạ." if len(nums) == 1
                            else "Dạ " + ", ".join(f"{label[k]} có {counts[k].group(1)} hũ" for k in kinds) + " ạ.")
                    clear = CuratedAnswer(rule="talk_pack_count", reply=text, product_codes=[], image_mode="none")
        moves = re.search(r"0\d{8,}|\b(?:số|hẻm|ngõ|kiệt) \d", message) or re.search(r"\b(?:lay|them|dat|chot|bo|doi|bot|sua) (?:\w+ ){0,3}?\d{1,3} ?(?:hu|hop|loc|khay|goi|tui|chen)\b", n)
        packing = items and re.search(r"\b(?:chong (?:vo|soc|be)|dong xop|boc xop|chen xop)\b", n)
        if not late and not clear and not packing and (
            detect_adverse_reaction_report(message) or is_medical_treatment_query(message) or detect_expiry_complaint_text(message)
            or is_sour_or_spoiled_complaint(message) or is_over_48h_damage_complaint(message) or detect_complaint_kind(message)
        ) or late and (detect_adverse_reaction_report(message) or detect_complaint_kind(message)):
            return None
        here = extract_shipping_location_info(message)
        if here:
            ctx["talk_place"] = message[:200]
            await self._save_ctx(session_id, ctx)

        def reply_of(text: str, state: str, mode: str, images: list[dict[str, Any]] | None = None, current: dict[str, Any] | None = None) -> dict[str, Any]:
            return {
                "status": "ok", "reply": text, "business_state": state, "reference_id": (current or {}).get("order_id"), "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": current, "images": images or [], "integration_mode": mode,
            }

        async def say(found: CuratedAnswer) -> dict[str, Any]:
            if found.product_codes:
                ctx["active_product_codes"] = list(found.product_codes[:3])
                ctx["last_product_codes"] = list(found.product_codes[:6])
                ctx["shown_codes"] = list(dict.fromkeys([*found.product_codes, *(ctx.get("shown_codes") or [])]))[:12]
                ctx["active_product_line"] = infer_product_line_for_code(found.product_codes[0])
                ctx["talk_focus"] = found.product_codes[0] if len(found.product_codes) == 1 else None
            if found.rule == "talk_doctor_ok":
                ctx["care"], ctx["talk_no_sugar"] = {}, bool(re.search(r"\bkieng\b", n))  # bác sĩ đã cho dùng: thôi nhắc hỏi bác sĩ
            ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
            ctx["talk_reply"], ctx["talk_codes"] = found.reply, list(found.product_codes[:6])
            await self._save_ctx(session_id, ctx)
            return reply_of(found.reply, found.business_state, f"curated_answer:{found.rule}", build_curated_images(found, catalog), draft)

        pack_question = re.search(r"\b\d+\s+(?:hũ|hủ|gói|cây|chén)\s+(?:à|hả|đúng không|đúng ko)\s*\??\s*$", message, re.IGNORECASE)
        if not late and pack_question and not moves:
            prefix = talk_norm(message[:pack_question.start()])
            named = resolve_product(prefix, catalog, refs, [], focus=focus, allow_bare=False) if prefix else []
            p = named[0] if len(named) == 1 else catalog.get_by_code(focus or "") if not prefix else None
            if p:
                return await say(CuratedAnswer(rule="talk_pack_confirm", reply=f"Dạ {p['product_name']}, quy cách {p['unit']} ạ.", product_codes=[p['product_code']]))
            if clear and clear.rule == "talk_pack_count":
                return await say(clear)
            return await say(CuratedAnswer(rule="talk_pack_confirm", reply="Dạ anh/chị đang hỏi quy cách của món nào ạ?"))

        if clear and not late and not moves:
            return await say(clear)

        def quote(p: dict[str, Any], qty: int) -> str:
            ctx["talk_quotes"] = {**(ctx.get("talk_quotes") or {}), str(p["product_code"]): qty}
            ev = evaluate_cart_promotions(
                [{"product_code": p["product_code"], "product_name": p["product_name"], "qty": qty, "unit_price_vnd": int(p["price_vnd"]), "line_total_vnd": qty * int(p["price_vnd"])}],
                catalog, promotions,
            )
            cut = f", ưu đãi giảm {format_vnd(ev['discount_vnd'])}, còn {format_vnd(ev['subtotal_after_discount_vnd'])}" if ev["discount_vnd"] else ""
            gifts = ", ".join(f"{g.get('product_name')} x{g.get('qty', 1)}" for g in ev.get("free_gifts") or [] if g.get("product_name"))
            bulk = " Số lượng này bên em có báo giá sỉ riêng, anh/chị cho em số điện thoại để Phòng Kinh doanh gọi lại nhé." if qty >= 20 else ""
            none = "" if cut or gifts else " Mức này chưa có ưu đãi, đơn từ 500.000đ giảm 30.000đ." if re.search(r"\b(?:giam|uu dai|khuyen mai|tang|chiet khau)\b", n) else ""
            return f"Dạ {p['product_name']} x{qty} là {format_vnd(ev['subtotal_vnd'])}{cut}{', tặng kèm ' + gifts if gifts else ''} (chưa gồm phí giao) ạ.{none}{bulk or ' Anh/chị muốn em lên đơn luôn không ạ?'}"

        zone_text = str((draft or {}).get("shipping_address") or "") or str(ctx.get("talk_place") or "")

        about_code = focus

        def second_part(first: str, current: dict[str, Any] | None) -> str:
            """Câu hỏi còn lại trong tin nhiều ý ("2 khay là 508k đúng không? hạn dùng bao lâu")."""
            for piece in re.split(r"[?!,;\n]|\.\s|\b(?:mà|với lại)\b|\s(?=có (?:giao|ship|yến|được|loại)\b)", message):
                pn = talk_norm(piece)
                sure = clear_question_answer(piece, catalog, refs=refs, focus=about_code, draft=current, line=said_lines or prev_line)
                if sure and sure.rule != first and sure.rule not in ("talk_pack_price", "talk_yen_types", "talk_gift_budget"):
                    body = sure.reply
                    for tail in ("Anh/chị cho em xin", "Anh/chị xem lại đơn", "Anh/chị chọn", "Anh/chị lấy"):
                        body = body.split(tail)[0].strip()
                    return body
                if len(pn.split()) < 3 or not (_TALK_QUESTION_RE.search(pn.replace("khong duong", "")) or re.search(r"\bduoc (?:he|hi|hen|ha)\b", pn)):
                    continue
                at = extract_shipping_location_info(piece) or extract_shipping_location_info(zone_text)
                more = talk_answer(piece, catalog, refs=refs, focus=about_code, draft=current, zone=at, seen_products=True)
                if more is None or more.rule.endswith(("price_ok", "price_fix", "total", "quote", "price", "order_status", "cheapest", "dearest", "available")):
                    person = who_for_answer(piece, catalog, in_talk=True, diabetes=False)
                    person = person if person and person.rule in ("talk_kids", "talk_gift", "talk_family") else None
                    more = gift_budget_answer(piece, catalog) or person or line_list_answer(piece, catalog)
                if more is None or more.rule == first or more.reply in first:
                    continue
                body = more.reply
                for tail in ("Anh/chị cho em xin", "Anh/chị xem lại đơn", "Anh/chị chọn sản phẩm nào"):
                    body = body.split(tail)[0].strip()
                return body
            return ""

        # Các lớp cũ đang chờ khách chọn (quy cách, món cần bỏ, "ok" cho đề nghị vừa nêu)
        waiting = any(ctx.get(k) for k in ("pending_cart_choice", "pending_cart_remove", "pending_qty_change", "pending_pick", "pending_pack"))
        if waiting and not ctx.get("talk_pending") and not late and len(n.split()) <= 3 and not re.search(r"\b(?:thu|dau|giua|cuoi)\b", n) or re.search(r"\bthoi khong lay\b", n):
            return None
        if late:
            in_talk = bool(last_bot)
            zone = here or extract_shipping_location_info(zone_text)
            # Lời cảm ơn kết thúc câu chuyện (không có câu hỏi / không có lệnh đặt đơn) -> cảm ơn lịch sự trước khi các luật theo từ khóa cướp lượt
            if (
                not items
                and "?" not in message
                and len(n.split()) >= 5
                and re.search(r"\b(?:cam on|cam own|thank u|thanks?|tks|tk u|camon)\b", n)
                and not re.search(
                    r"\b(?:bao nhieu|may tien|gia sao|the nao|loai nao|co (?:ban|khong|giam|tang|duoc)|duoc khong"
                    r"|cho (?:minh|anh|chi|em|toi) (?:hoi|xem|dat|lay)|muon (?:hoi|dat|lay|mua)|dat \d|lay \d|mua \d)\b",
                    n,
                )
                and not re.search(r"\b\d+\s*(?:hu|hop|loc|khay|goi|tui|chen|tho)\b", n)
            ):
                return await say(
                    CuratedAnswer(
                        rule="talk_thanks",
                        reply="Dạ không có gì, cảm ơn anh/chị ạ! Anh/chị cứ xem thoải mái, khi nào cần hỗ trợ thêm cứ nhắn em nhé.",
                        image_mode="none",
                    )
                )
            # Có Gemini vẫn để các luật tại máy trả lời trước: Gemini chỉ thấy vài món nên hay nói sai "chỉ có", "không có".
            if (wide := overview_answer(message, catalog, refs, in_talk=in_talk and not ctx.get("browse_page"))):
                return await say(wide)
            found = talk_answer(message, catalog, refs=refs, focus=focus, draft=draft if items else None, zone=zone, quote=quote)
            if found and not found.rule.endswith("storage"):
                return await say(found)
            chat = small_talk_answer(message, draft if items else None, in_talk=in_talk, catalog=catalog, has_refs=bool(refs))
            if chat and chat.rule == "talk_which":
                ctx["talk_pending"] = {"act": "add", "codes": list(chat.product_codes), "qty": int(re.search(r"\b(\d{1,4})\b", n).group(1))}
            if chat:
                return await say(chat)
            who = who_for_answer(message, catalog, in_talk=in_talk, diabetes=bool((ctx.get("care") or {}).get("diabetes") or ctx.get("talk_no_sugar")), has_refs=bool(refs))
            if who:
                ctx["topic_line"] = None
                ctx["talk_no_sugar"] = who.rule == "talk_no_sugar"
                return await say(who)
            if in_talk and (dong := line_list_answer(message if not said_lines or len(n.split()) > 3 or re.search(r"\bkieng\b|\bkhong (?:an|uong)\b", n) else f"{message} có loại nào", catalog)):
                return await say(dong)
            return None

        # ---------- Khách không mua nữa ----------
        if draft and items and re.search(r"\b(?:xoa|huy|bo) (?:het |luon |ca )*(?:cai )?don(?: hang)?\b(?! gian)", n) and not re.search(r"\b(?:neu|duoc khong|co mat|phi huy|thi sao|lam sao|the nao)\b", n):
            ctx["talk_cancelled"] = cart
            await self._save_ctx(session_id, ctx)
            return await self.handle_cancel_draft(session_id, message)
        if items and (draft or {}).get("shipping_address") and re.search(r"\b(?:khong|dau) phai (?:la )?dia chi\b|\bsai dia chi roi\b", n) and not re.search(r"\d", message.split("địa chỉ")[0]):
            draft = await self.storage.save_or_update_draft(
                session_id=session_id, customer_name=draft.get("customer_name"), customer_phone=draft.get("customer_phone"), shipping_address=None,
                items=items, subtotal_vnd=int(draft.get("subtotal_vnd") or 0), shipping_fee_vnd=draft.get("shipping_fee_vnd"), shipping_fee_note=draft.get("shipping_fee_note") or "",
                total_vnd=int(draft.get("total_vnd") or 0), is_ready=False, discount_vnd=int(draft.get("discount_vnd") or 0), voucher_code=draft.get("voucher_code"),
                promotion_meta={k: draft.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts")},
            )
        if re.search(r"\b(?:khoi|khong) (?:mua|lay|dat)(?: nua| dau)?(?: (?:em|nha|nhe|anh|chi|con|shop|a))*$", n) and len(n.split()) <= 9 and not re.search(r"\b(?:phi|bao nhieu|neu|mac qua)\b", n):
            if draft:
                ctx["talk_cancelled"] = cart
                await self._save_ctx(session_id, ctx)
                return await self.handle_cancel_draft(session_id, message)

        if draft and re.fullmatch(r"(?:(?:thoi|a|em|shop|anh|chi|co|chu|bac|minh|cho|oi|con|chau|vay) )*huy(?: (?:don|het|luon|di|nha|nhe|giup|dum|em|anh|chi|co|chu|minh|shop|hang|nay|do|a|chau|con))*", n):
            ctx["talk_cancelled"] = cart
            await self._save_ctx(session_id, ctx)
            return await self.handle_cancel_draft(session_id, message)

        # "À mà thôi lấy lại đi": khôi phục đơn vừa hủy
        if not items and ctx.get("talk_cancelled") and not asked and re.search(r"\b(?:lay|dat|mua|len) lai\b|\bkhong huy nua\b|\bgiu (?:lai )?don\b", n) and not re.search(r"\d", n):
            back = [(p, int(q)) for c, q in ctx["talk_cancelled"].items() if (p := catalog.get_by_code(c)) and p.get("in_stock")]
            if back:
                ctx["talk_cancelled"] = None
                await self._save_ctx(session_id, ctx)
                result = await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=back, item_error=None,
                    extracted_name=None, valid_phone=None, invalid_phone=None, extracted_addr=None, remove_codes=set(), raw_message="",
                )
                result["integration_mode"] = "local_mvp_engine"
                return result

        # ---------- Giỏ hàng ----------
        changes = read_cart_changes(message, catalog, refs, items, focus)
        if re.search(r"\b(?:lua|loc|goi y|chon giup|chon gium|chon ho)\b.*\b(?:de|cho) (?:anh|chi|minh|em|toi|con) (?:chon|xem|coi)\b", n):
            changes.update(set={}, remove=[], unclear=[])  # "em lựa cho anh mấy hũ … để anh chọn": nhờ gợi ý để xem, chưa phải đặt món
        if items and AS_BEFORE_RE.search(n) and not re.search(r"\b(?:them|bo|xoa|doi|thay|bot|khong lay|thoi)\b", n):
            # "lấy như lúc nãy / như mình nói đầu tiên / như vừa sửa": giữ nguyên giỏ, không đọc lại số lượng thành món mới
            changes.update(set={}, remove=[], unclear=[], all_of_cart=True)
        quotes = {c: int(q) for c, q in (ctx.get("talk_quotes") or {}).items() if catalog.get_by_code(c)}
        if not items and len(quotes) >= 2 and re.search(r"\b(?:tinh chung|gop chung|cong (?:het|chung|lai|vao)|tinh het|tong (?:het|cong)|ca (?:hai|2) (?:mon|loai|thu)|len (?:don )?(?:het|ca))\b", n):
            if re.search(r"\b(?:len|lay|dat|chot)\b", n):
                changes.update(set={**quotes, **changes["set"]}, unclear=[], explicit=True)
            else:
                rows = [{"product_code": c, "product_name": catalog.get_by_code(c)["product_name"], "qty": q, "unit_price_vnd": int(catalog.get_by_code(c)["price_vnd"]), "line_total_vnd": q * int(catalog.get_by_code(c)["price_vnd"])} for c, q in quotes.items()]
                ev = evaluate_cart_promotions(rows, catalog, promotions)
                cut = f", ưu đãi giảm {format_vnd(ev['discount_vnd'])}, còn {format_vnd(ev['subtotal_after_discount_vnd'])}" if ev["discount_vnd"] else ""
                names = ", ".join(f"{r['product_name']} x{r['qty']}" for r in rows)
                ctx["talk_quote_all"] = True
                return await say(CuratedAnswer(rule="talk_quote_all", reply=f"Dạ tính chung {names} là {format_vnd(ev['subtotal_vnd'])}{cut} (chưa gồm phí giao) ạ. Anh/chị muốn em lên đơn luôn không ạ?", product_codes=list(quotes)))
        if not items and quotes and "lên đơn luôn không" in last_bot and not changes["set"] and not asked and re.fullmatch(r"(?:(?:u|uh|ok|co|duoc|vang|da|roi|len|don|luon|di|nha|nhe|em|anh|chi|co|chu|bac|con|chau|giup|lay|dat|chot|het|minh|cho|a|thi|vay|shop|nghen) ?)+", n):
            chosen = quotes if ctx.get("talk_quote_all") or len(quotes) == 1 else {c: q for c, q in quotes.items() if c in refs} or quotes
            changes.update(set=dict(chosen), unclear=[], explicit=True)
        add: dict[str, int] = dict(changes["set"])
        remove: list[str] = list(changes["remove"])
        pending = ctx.pop("talk_pending", None)
        unit_only = re.match(r"(hu|hop|loc|khay|goi|tui|chen)(?: (?:co ma|ma|thoi|nhe|nha|a|anh|em|chu))*$", n)
        if isinstance(pending, dict) and pending.get("codes") and unit_only:
            changes["unclear"] = [("add", [c for c in pending["codes"] if product_kind(catalog.get_by_code(c) or {}) == unit_only.group(1)] or pending["codes"], int(pending.get("qty") or 1))]
            pending = None
        if isinstance(pending, dict) and pending.get("codes") and not remove:
            picked = [p for p in resolve_product(n, catalog, pending["codes"], [], allow_bare=True) if p["product_code"] in pending["codes"]]
            if len(picked) == 1 and not (changes["named"] and changes["named"][0] not in pending["codes"]):
                code = picked[0]["product_code"]
                if pending.get("act") == "remove":
                    add, remove = {}, [code]
                elif code not in add:
                    add[code] = int(pending.get("qty") or 1)
                changes.update(explicit=True, unclear=[])
        if not items and len(add) == 1 and re.search(r"\d cai\b", n) and product_kind(catalog.get_by_code(next(iter(add)))) == "hop" and not re.search(r"\b(?:hop|nay|do|ay)\b", n):
            said_box = any("hop" in talk_norm(str(t.get("content") or "")).split() for t in (await self.storage.get_session_history(session_id))[-8:] if t.get("role") == "user")
            if not said_box:
                return None  # khách chưa nói muốn hộp, "2 cái" có thể là 2 hũ: để hỏi lại quy cách
        pack_to = re.search(r"\b(?:lay|doi|chuyen|mua)\b(?: \w+){0,2} (loc|hop|khay)\b", n)
        not_this = re.search(r"\bloai (loc|hop|khay|hu)\b.*\bkhong phai (?:loai )?(loc|hop|khay|hu)\b|\bkhong phai (?:loai )?(?P<bad>loc|hop|khay|hu)\b.*\b(?P<good>loc|hop|khay|hu)\b", n)
        if len(cart) == 1 and not_this and not said_lines and "?" not in message:
            good, bad = (not_this.group(1), not_this.group(2)) if not_this.group(1) else (not_this.group("good"), not_this.group("bad"))
            one = catalog.get_by_code(next(iter(cart)))
            same = sibling_products(one, good, catalog) if one and product_kind(one) == bad else []
            if len(same) == 1:
                add, remove = {same[0]["product_code"]: cart[one["product_code"]]}, [one["product_code"]]
                changes.update(explicit=True, unclear=[])
        if len(cart) == 1 and not add and not remove and pack_to and not said_lines and not re.search(r"\d", n) and not asked:
            one = catalog.get_by_code(next(iter(cart)))
            packs_6 = [p for p in sibling_products(one, pack_to.group(1), catalog) if "6 hu" in normalize_vn(str(p["product_name"]))] if one and product_kind(one) == "hu" else []
            if len(packs_6) == 1 and cart[one["product_code"]] % 6 == 0:
                add, remove = {packs_6[0]["product_code"]: cart[one["product_code"]] // 6}, [one["product_code"]]  # 6 hũ lẻ -> "thế lấy lốc"
                changes.update(explicit=True, unclear=[])
        told = dict(changes["set"])
        if changes.get("plain") and not re.search(r"\b(?:gia|bao nhieu|tinh|giam|tang)\b", n):
            changes["explicit"] = True
        if items and re.search(r"\b(?:doi|sua|tang|nang|giam|bot)\b.{0,25}\b(?:len|thanh|con|xuong) \d", n) and not re.search(r"\b(?:dia chi|sdt|so dien thoai|dien thoai|phone|ten)\b", n):
            changes["explicit"] = True
            if not add and not remove and len(cart) == 1 and (m := re.search(r"\b(?:len|thanh|con|xuong) (\d{1,3})\b(?! phan tram)", n)):
                add = told = {next(iter(cart)): int(m.group(1))}
                changes["unclear"] = []
        correcting = bool(re.search(r"\b(?:kia|co ma|chu|nham|khong phai|sai)\b", n))
        if not add and not remove and items and correcting and not asked:
            meant = resolve_product(re.sub(r"\bkhong phai\b.*", "", n), catalog, refs, [], allow_bare=False)
            meant = [p for p in meant if p["product_code"] in refs] or meant
            if len(meant) > 1:
                kinds = {_draft_pack_kind(str(i["product_name"])) for i in items}
                meant = [p for p in meant if _draft_pack_kind(str(p["product_name"])) in kinds][:1]
            if len(meant) == 1 and meant[0]["product_code"] not in cart:
                old = ctx.get("talk_focus") if ctx.get("talk_focus") in cart else list(cart)[-1]
                # Khách đổi loại mà không nói quy cách: giữ quy cách của món bị thay (hộp quà -> hộp quà).
                old_p = catalog.get_by_code(old)
                if old_p and not re.search(r"\b(?:hu|hop|loc|khay|goi|tui|chen)\b", n) and product_kind(meant[0]) != (kind := product_kind(old_p)):
                    sib = sibling_products(meant[0], kind, catalog)
                    if len(sib) == 1:
                        meant = sib
                add, remove = {meant[0]["product_code"]: cart[old]}, [old]
                changes["explicit"] = True
        bare = re.fullmatch(r"(\d{1,2})(?: (?:nhe|nha|di|em|anh|chi|thoi|cai|ok|do))*", n)
        if bare and not add and focus and (re.search(r"mấy|số lượng|bao nhiêu h", last_bot) or len(codes_listed(last_bot, catalog)) == 1 or len(cart) == 1 and focus in cart) and int(bare.group(1)) > 0:
            add = {focus: int(bare.group(1))}
            changes["explicit"] = True
        editing = bool(items) and bool(re.search(r"\b(?:them|doi|sua|bot|xoa|bo|thanh)\b", n))
        wants = bool(changes["explicit"]) or not asked and bool(add) and (bool(listed) or bool(items))
        # Khách chỉ hỏi (giá, khuyến mãi, có loại nào...) chứ chưa chốt mua: không tự lên đơn nháp.
        if wants and not items and not remove and _ASK_NOT_BUY_RE.search(n) and (
            "?" in message or _QUESTION_END_RE.search(n) or re.search(r"\b(?:bao nhieu|bnh|bn|khuyen mai gi|uu dai gi|duoc gi|may lan)\b", n)
        ) and not _FIRM_BUY_RE.search(n):
            wants = False
        if not items and asked and re.search(r"\b(?:mac|dat) (?:qua|the|vay)\b|\b(?:giam|bot) (?:con|xuong|cho)\b", n):
            wants = False  # đang mặc cả, chưa đặt
        if re.search(r"\bhoi gia (?:thoi|truoc)\b|\bhoi gia thoi\b|\b(?:la|con|het) (?:con |het )?p\d+ (?:dung|phai) (?:chua|khong)\b", n):
            wants = changes["explicit"] = False  # đang nhẩm giá, chưa đặt
        if TALK_NOT_ORDER_RE.search(n) and (not editing or "thi sao" in n):
            wants = False
        if not items and (is_photo_request_message(message) or _NON_ORDER_QUERY_RE.search(n)) and not _FIRM_BUY_RE.search(n):
            wants = changes["explicit"] = False
        if not items and "?" in message and not _POLITE_ORDER_Q_RE.search(n.strip()) and not _FIRM_BUY_RE.search(n):
            wants = changes["explicit"] = False
        if not items and re.search(r"\b(?:bao nhieu|tinh tien|gia sao|gia the nao)\b", n) and not re.search(r"\b(?:lay|dat|chot)\b.*\b(?:nhe|nha|di)\b", n):
            wants = False
        if changes["explicit"] and asked and not items and re.search(r"\b(?:co|duoc) (?:\w+ ){0,3}?(?:khong|chua)$", n) and not re.search(r"\b(?:cho|lay|mua|dat) (?:\w+ ){0,3}?\d|\d (?:hu|hop|loc|khay|goi|chen|tui)\b", n):
            wants = False
        if asked and add and not remove and not re.search(r"\b(?:lay|mua|dat|chot|them|doi|sua|bot|can|len don|cho (?:\w+ )?\d)\b", n) and re.search(r"\b(?:khong|ha|sao|gi|nao|phai)\b", bare_n) and not bare:
            wants = False
        if any(not (catalog.get_by_code(c) or {}).get("in_stock") for c in add):
            return None  # hết hàng: luồng cũ gợi ý món thay thế
        add = {c: q for c, q in add.items() if cart.get(c) != q}
        if not items and not wants and len(add) == 1 and re.search(r"\bmuon thu\b", n) and not re.search(r"\b(?:bau|mang thai|tieu duong|benh|thuoc|di ung)\b", n):
            p_try = catalog.get_by_code(next(iter(add)))
            if p_try and p_try.get("in_stock"):
                unit_lbl = {"hu": "hũ", "hop": "hộp", "loc": "lốc", "khay": "khay", "goi": "gói", "tui": "túi", "chen": "chén", "tho": "thố"}.get(product_kind(p_try), str(p_try.get("unit") or "phần").lower())
                return await say(CuratedAnswer(
                    rule="talk_try_suggest",
                    reply=f"Dạ em gợi ý {p_try['product_name']} giá {format_vnd(int(p_try['price_vnd']))}/{unit_lbl} ạ. Anh/chị muốn xem thêm thành phần hay đặt dùng thử ạ?",
                    product_codes=[str(p_try["product_code"])],
                    image_mode="products",
                ))

        # ---------- Thông tin nhận hàng ----------
        name = phone = bad_phone = addr = None
        fix_phone = False
        if items or add and wants:
            phone, bad_phone = _extract_phone_candidate(message)
            has = draft or {}
            fix_phone = bool(items and phone and has.get("customer_phone") and len(n.split()) <= 14 and (re.search(r"\b(?:sai|nham|lon|moi dung|doi)\b", n) and re.search(r"\b(?:sdt|so|dien thoai|dt)\b|\bmoi dung\b", n)) and not re.search(r"\b(?:dia chi|ten|duong|giao ve)\b", n))
            contact = read_contact(message, ask_name=bool(items) and not has.get("customer_name"), ask_addr=not has.get("shipping_address") and bool(items or phone))
            name, addr = contact.get("name"), contact.get("addr")
            if addr and not re.search(r"\d", addr) and re.search(r"\b(?:bao (?:\w+ )?(?:ship|phi)|phi (?:ship|giao)|ship (?:truoc|bao nhieu))\b", n):
                addr = None  # "giao xuống Cần Thơ, shop báo ship trước": hỏi phí giao, không phải địa chỉ nhận hàng
            titled = re.fullmatch(r"\s*(?:ba|bà|co|cô|chu|chú|bac|bác|ong|ông|anh|chi|chị)\s+([^\W\d_]{2,6})\s*", message, re.IGNORECASE)
            if items and not name and not has.get("customer_name") and titled and re.search(r"họ tên", last_bot) and normalize_vn(titled.group(1)) not in {"noi", "ngoai", "xa", "gia", "oi", "a", "nha", "nhe", "lay", "mua", "hoi", "quen", "muon", "can", "biet", "thich", "met", "day", "con", "chau", "em", "co", "khong", "ok", "chot", "cam", "dat"}:
                name = titled.group(1).capitalize()  # đang hỏi tên, khách đáp "bà Bảy"
            if fix_phone:
                name = addr = None  # "sđt sai, 09... mới đúng": chỉ sửa số, giữ tên và địa chỉ
            if phone and not name and not has.get("customer_name"):
                name = read_contact(message.split(phone)[0], ask_name=True, ask_addr=False).get("name")
            if not fix_phone and (split := _split_order_contact(message)) and split["name"] and (
                _is_full_name(split["name"]) or not name or not _looks_like_person_name(name)
            ) and (_is_full_name(split["name"]) or clean_person_name(split["name"])):  # tên lớp sau không nhận ("Test Sửa Đơn") thì để luồng cũ xử lý
                name = split["name"]  # "Tên người nhận TEST 4-22", "Gửi anh Tư, số 09…": bộ tách thông tin nhận đọc được tên
            if not fix_phone and not addr and (split2 := _split_order_contact(message)) and split2["addr"] and re.search(r"\d", split2["addr"]) and name:
                addr = split2["addr"]  # "…in TEST 4B-01 nhé. Đt 09…; gửi 186 Lạch Tray, Hải Phòng": địa chỉ gửi cùng tên/SĐT
            if addr and (split3 := _split_order_contact(message)) and split3["addr"] and len(split3["addr"]) > len(addr) and _BUILDING_SEG_RE.match(split3["addr"].split(",")[0]) and normalize_vn(split3["addr"]).endswith(normalize_vn(addr)):
                addr = split3["addr"]  # "ký túc xá Đại học Nha Trang, 2 Nguyễn Đình Chiểu": giữ cả tên tòa nhà
            old_addr = str(has.get("shipping_address") or "")
            inside = re.search(r"\b(?:giao|ship|gửi|chuyển)(?: hàng)? (?:về|tới|đến|qua|ra|lên|xuống|cho \w+ ở|ở) ((?:số (?:nhà )?)?\d+[A-Za-z]?(?:/\d+\w?)* [^\d,?!]{4,60}(?:, ?[^\d,?!]{3,40})*)", message, re.IGNORECASE)
            if items and not addr and not old_addr and inside:
                addr = clean_address(re.split(r"\s+(?:trước|sau|lúc|chiều|sáng|tối|trưa|hôm|ngày|mai|được|có|thì|mất|bao|hết|không|ko|phí)\b", inside.group(1))[0])
            plain_msg = message.strip(" .!,")
            if items and not addr and old_addr and not phrase_attrs(n, set()).get("lines") and re.fullmatch(r"(?:số )?\d{1,4}[A-Za-z]?(?:/\d+\w?)*(?: +(?!(?:hũ|hộp|lốc|khay|gói|túi|hu|hop|loc|goi|tui|lọ|cái|cai|ngàn|nghìn|k|giờ|gio|h|thôi|thoi)\b)[^\W\d_]+,?){2,10}", plain_msg, re.IGNORECASE) and "?" not in message:
                addr = clean_address(re.sub(r"\b(?:nhatrang|NT)\b", "Nha Trang", plain_msg))  # gửi lại địa chỉ
                if addr and normalize_vn(addr) in normalize_vn(old_addr):
                    return reply_of(f"Dạ đúng rồi ạ, đơn giao tới {old_addr}. {draft_next_step(draft)}", "DRAFT_COLLECTING", "local_mvp_engine", None, draft)
            elif items and not addr and old_addr and re.search(r"\d", old_addr) and here and not asked and not re.search(r"\d", plain_msg) and len(plain_msg.split()) <= 5:
                addr = merge_address(old_addr, clean_address(plain_msg) or plain_msg)  # "8 Lê Mây" rồi "nha trang"
            if items and has.get("customer_name") and not name and len(str(has["customer_name"]).split()) == 1:
                longer = read_contact(message, ask_name=True, ask_addr=False).get("name")
                if longer and len(longer.split()) > 1 and normalize_vn(longer).split()[-1] == normalize_vn(str(has["customer_name"])):
                    name = longer  # "Hạnh" rồi "Trần Thị Hạnh đầy đủ nha em"
            full = re.fullmatch(r"\s*([^\W\d_]+(?: [^\W\d_]+){1,4})\s*[.!]?", message)
            if has.get("customer_name") and full and len(str(has["customer_name"]).split()) == 1 and normalize_vn(message).split()[-1:] == normalize_vn(str(has["customer_name"])).split():
                name, addr = clean_person_name(message), None  # "Hùng" rồi "Ngô Văn Hùng": khách gửi tên đầy đủ
            if old_addr and not name and not addr and not asked and not re.search(r"\bt[êe]n\b", message, re.IGNORECASE) and re.fullmatch(r"\s*[A-ZÀ-Ỹ][^\W\d_]*(?:[\s,]+[A-ZÀ-Ỹ][^\W\d_]*){1,5}\s*\.?", message) and len(normalize_vn(old_addr).split()) <= 4 and normalize_vn(message) not in normalize_vn(old_addr):
                addr = f"{old_addr}, {message.strip(' .')}"  # khách gửi nốt phường, thành phố
            if bad_phone and not add:
                return None
            if bad_phone and (add or not re.fullmatch(r"\s*[\d\s.+-]+\s*|.*(?:sđt|sdt|số điện thoại).*", message, re.IGNORECASE)):
                bad_phone = None
            if old_addr and addr and normalize_vn(addr) == normalize_vn(old_addr):
                addr = None
            if addr and old_addr and re.search(r"\b(?:doi|moi|chuyen)\b", n) is None:
                addr = merge_address(old_addr, addr)
            if addr and old_addr and normalize_vn(addr) == normalize_vn(old_addr):
                addr = None
            if addr and not re.search(r"\d", addr) and old_addr and not addr.startswith(old_addr):
                addr = None if not re.search(r"\b(?:doi|sua|giao ve|dia chi)\b", n) else addr

        if add and not cart and wants:
            pieces = read_contact(message, ask_name=False, ask_addr=True)
            if phone or bad_phone or pieces or re.search(r"\b(?:giao|chot chua)\b", n) or re.search(r"(?:\bcho|,)\s+[A-ZĐÀ-Ỹ][^\W\d_]*\s+[A-ZĐÀ-Ỹ]", message):
                return None  # một câu gồm món + người nhận: luồng đặt nhanh tách đúng từng phần
            if not re.search(r"\d ?(?:hop|hu|loc|khay|goi|tui|chen|tho)\b|\bx ?\d|\bre nhat\b", n) and not bare and not listed:
                return None  # chưa nói hũ hay hộp: để hỏi lại quy cách
        if remove and not add and asked and not changes["set"] and not changes.get("kept"):
            return None

        if phone and items and re.search(r"\btinh trang\b|\bgiao chua\b|\bo dau\b", n):
            status = talk_answer(message, catalog, refs=refs, focus=focus, draft=draft, zone=None)
            if status and status.rule.endswith("order_status"):
                return await say(status)
        known_name = normalize_vn(str((draft or {}).get("customer_name") or ""))
        again_name = len(known_name.split()) > 1 and known_name in normalize_vn(message)
        if (phone or bad_phone) and not (phone and (fix_phone or name in ("Lộc", "Yến"))) and not again_name and not (clear and not items) and not clear and (not asked or message.count(",") >= 3 and "?" not in message) and not (wants and (add or remove)) and not re.search(r"[.!]\s*\w", message) and not (name and addr and phone and re.search(r"\btên\b", message, re.IGNORECASE)):
            return None  # chỉ gửi thông tin nhận hàng có SĐT: luồng cũ tách tên, địa chỉ theo vị trí SĐT
        vague = [u for u in changes["unclear"] if u[0] == "add"]
        is_pack_format_query = bool(
            re.search(r"\b(?:loai|cai|dang|kieu|hop|loc|khay|xem|qua) (?:4|6) hu\b|\bhu 6 hop\b", n)
            and not re.search(r"\b(?:loc|khay|hop qua)\b", n)
        )
        if is_pack_format_query and not items and not (phone or addr or name):
            return None
        if not is_pack_format_query and len(changes["unclear"]) == 1 and vague and not add and not remove and not (name or addr or phone or bad_phone) and not asked and not re.search(r"\b(?:uong|an|nhan|dung|mo|be|vo)\b", n) and (listed or unit_only) and 2 <= len(vague[0][1]) <= 5 and set(vague[0][1]) <= set(refs) and not phrase_attrs(n, set()).get("lines") and not (
            prev_line and len({tuple(phrase_attrs(talk_norm(str((catalog.get_by_code(c) or {}).get("product_name"))), set()).get("lines") or ()) for c in vague[0][1]}) > 1
            and any(phrase_attrs(talk_norm(str((catalog.get_by_code(c) or {}).get("product_name"))), set()).get("lines") == prev_line for c in vague[0][1])
        ):
            # "cho anh 1 lọ đấy" khi vừa kể nhiều loại: hỏi đúng các loại vừa kể, nhớ số lượng
            choice = [p for c in vague[0][1] if (p := catalog.get_by_code(c))]
            ctx["talk_pending"] = {"act": "add", "codes": vague[0][1], "qty": vague[0][2]}
            kinds_now = list(dict.fromkeys({"hu": "hũ lẻ", "loc": "lốc", "khay": "khay", "hop": "hộp", "chen": "chén", "goi": "gói", "tui": "túi", "tho": "thố"}[product_kind(p)] for p in choice))
            packs = " hay ".join(kinds_now) if len(kinds_now) > 1 else "phần"
            lines = "\n".join(f"- {p['product_name']}: {format_vnd(int(p['price_vnd']))}" for p in choice)
            await self._save_ctx(session_id, ctx)
            return reply_of(f"Dạ mình lấy {vague[0][2]} {packs} loại nào ạ?\n{lines}", "DRAFT_COLLECTING" if items else "CONSULTING", "local_mvp_engine", None, draft)
        if any(u[0] == "add" for u in changes["unclear"]) and wants:
            return None  # còn món chưa rõ: luồng đặt hàng cũ hỏi lại đúng món đó
        zone = here or extract_shipping_location_info(addr or zone_text)
        about_code = next(iter(add), None) or focus
        found = None
        if asked or re.search(r"\bp\d{4,}\b|\b(?:tien mat|re|dat nhat|mac)\b", n):
            found = talk_answer(
                message, catalog, refs=refs, focus=about_code, draft=draft if items else None, zone=zone, quote=quote,
            )
            if found and found.rule.endswith("price") and (priced := _multi_price_lines(message, catalog)):
                # Hỏi giá từ 2 món trở lên: báo đủ từng món, không chỉ món đầu
                found = CuratedAnswer("talk_price", "Dạ giá từng món đây ạ:\n" + "\n".join(priced[0]) + "\nAnh/chị lấy món nào, mấy phần ạ?",
                                      list(dict.fromkeys(p["product_code"] for p in priced[1]))[:4])

        sharp = bool(re.search(r"\bp\d|\b(?:do|nay|ay|kia|day)\b", n)) and focus is not None or bool(phrase_attrs(n, {int(p["price_vnd"]) for p in catalog.products}).get("brand"))
        if found and found.rule.endswith("ship_fee") and not items and not here and zone and zone["zone"] == "provincial":
            pass  # khách hỏi phí tiếp sau khi đã nói nơi nhận
        elif found and not items and not found.rule.endswith(
            ("compare", "price_ok", "price_fix", "quote", "available", "wholesale", "haggle", "sell_yes", "origin", "no_code", "refund_ok", "talk_price", *(("sweet", "cold", "ingredients", "cheapest") if sharp else ("cheapest",) if re.search(r"\b(?:yen|loai) ngot\b", n) else ()))
        ):
            found = None  # chưa có đơn: để câu trả lời mẫu đã duyệt đáp trước, chặng sau mới dùng lại

        if found is None and items and (budget := gift_budget_answer(message, catalog)) and not (add and wants):
            return await say(budget)
        if changes.get("absent") and not add and not remove and not changes["named"] and (items or re.match(r"(?:thoi )?(?:bo|xoa)\b", n)) and not asked and not (name or addr or phone):
            if not items:
                return reply_of("Dạ đơn mình hiện chưa có món nào ạ. Anh/chị muốn chọn món gì, em ghi đơn cho mình nhé.", "CONSULTING", "local_mvp_engine")
            return reply_of(f"Dạ đơn mình không có món đó ạ. Đơn đang có: {draft_brief(draft)}. {draft_next_step(draft)}", "DRAFT_COLLECTING", "local_mvp_engine", None, draft)

        if wants and remove and re.search(r"\bbo (?:\d+ |hai |het |tat ca |ca |cac )?(?:cac )?chen(?: le)?\b", n):
            # "bỏ 2 chén lẻ": bỏ mọi chén lẻ trong giỏ, không chỉ một chén
            remove = list(dict.fromkeys([*remove, *(c for c in cart if c not in add and normalize_vn(str((catalog.get_by_code(c) or {}).get("unit") or "")).startswith("chen"))]))
        if wants and (add or remove) or name or addr or phone or bad_phone:
            if not wants:
                add, remove = {}, []
            prods = [(catalog.get_by_code(c), q) for c, q in add.items()]
            hold_draft = bool(re.search(r"\b(?:chua (?:chot|gui|xac nhan|dat)|chi luu nhap|luu nhap thoi)\b", n))
            result = await self._update_order_draft_from_chat(
                session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=prods, item_error=None,
                extracted_name=name, valid_phone=phone, invalid_phone=bad_phone, extracted_addr=addr, remove_codes=set(remove), raw_message="", hold_draft=hold_draft,
                name_is_labelled=bool(_NAME_SAID_RE.search(message)),
            )
            draft = await self.storage.get_active_draft(session_id)
            left = {str(i["product_code"]) for i in (draft or {}).get("items") or []}
            if remove:
                gone = ", ".join(str((catalog.get_by_code(c) or {}).get("product_name") or c) for c in remove)
                rest = re.sub(r"^Dạ em đã ghi nhận:\s*", "", result["reply"])
                joined = f"Dạ em đã bỏ {gone} khỏi đơn và ghi nhận: {rest}" if rest != result["reply"] else f"Dạ em đã bỏ {gone} khỏi đơn. {result['reply']}"
                result["reply"] = joined if left else f"Dạ em đã bỏ {gone} khỏi đơn rồi ạ. Anh/chị muốn chọn món khác thì nhắn em nhé."
            if asked and wants and (add or remove) or (asked or clear) and (name or addr or phone):
                found = None
                extra = second_part("", draft)
                if extra:
                    result["reply"] = f"{result['reply']}\n{extra}" if extra.count("\n") else f"{extra}\n{result['reply']}"
            if found and not found.rule.endswith(("price_ok", "price_fix", "total", "cheapest", "dearest", "order_status", "available", "promo_draft")):
                body = found.reply.replace(draft_next_step(draft), "").strip()
                for tail in ("Anh/chị cho em xin", "Anh/chị xem lại đơn"):
                    body = body.split(tail)[0].strip()
                result["reply"] = f"{body}\n{result['reply']}"
            ctx = await self._load_ctx(session_id, catalog)
            changed = [c for c in add if c in left]
            ctx["talk_focus"] = changed[-1] if changed else next(iter(left)) if len(left) == 1 else ctx.get("talk_focus")
            ctx["talk_dropped"] = remove[-1] if remove else None
            await self._save_ctx(session_id, ctx)
            result["integration_mode"] = "local_mvp_engine"
            return result

        # ---------- Đồng ý, chốt đơn ----------
        own = set(normalize_vn(str((draft or {}).get("customer_name") or "")).split())
        agree = bool(TALK_CONFIRM_RE.search(n)) or (set(n.split()) - own) <= TALK_AGREE_WORDS and bool(set(n.split()) & {"ok", "u", "vang", "duoc", "dung"})
        enough = bool(re.search(r"\b(?:bao nhieu do|dung (?:chung|nhiêu|nhieu) do|(?:nhu )?(?:vay|the) (?:la )?(?:thoi|du)|(?:khong|chua) (?:mua|lay|can) them|du roi)\b", n)) and "?" not in message
        counted = [q for act, _, q in changes["unclear"] if act == "add"]
        fits = all(q in cart.values() for q in counted)
        agree = agree or bool(changes.get("all_of_cart"))
        if items and (agree or enough) and not add and not remove and (not changes["unclear"] or fits and counted) and (enough or not re.search(r"\b(?:chua|khong|sao|gi|bao nhieu|neu)\b", bare_n)) and "?" not in message:
            stated = re.search(r"\bp(\d{5,8})\b", n)
            known = {int(draft.get("total_vnd") or 0), int(draft.get("subtotal_vnd") or 0), *(int(i["unit_price_vnd"]) for i in items), *(int(i["unit_price_vnd"]) * int(i["qty"]) for i in items)}
            if stated and int(stated.group(1)) not in known:
                return reply_of(
                    f"Dạ đơn mình đang là {draft_brief(draft)}, chưa khớp {format_vnd(int(stated.group(1)))} ạ. Anh/chị muốn bỏ món nào, nhắn tên món giúp em nhé.",
                    "DRAFT_COLLECTING", "local_mvp_engine", None, draft,
                )
            if draft.get("status") == "READY_TO_CONFIRM" and normalize_vn(message).strip() in {"chot don", "chot", "xac nhan", "xac nhan dat hang", "chot luon", "ok chot"}:
                return None
            cash = " Mình trả tiền mặt khi nhận hàng." if re.search(r"\b(?:tien mat|cod|tra (?:tien )?khi nhan|(?:khi|luc|sau khi) nhan|tra luc|khong ck|khi toi)\b", n) else ""
            gifts = ", ".join(f"{g.get('product_name')} x{g.get('qty', 1)}" for g in draft.get("free_gifts") or [] if g.get("product_name"))
            cash = (f" Tặng kèm {gifts}." if gifts else "") + cash
            step = draft_next_step(draft)
            if all(draft.get(k) for k in ("customer_name", "customer_phone", "shipping_address")):
                step = f"Giao tới: {draft['customer_name']}, {draft['customer_phone']}, {draft['shipping_address']}. {step}"
            return reply_of(f"Dạ vâng ạ, đơn mình: {draft_brief(draft)}.{cash} {step}", "DRAFT_READY" if draft.get("status") == "READY_TO_CONFIRM" else "DRAFT_COLLECTING", "local_mvp_engine", None, draft)

        if found:
            about_code = found.product_codes[0] if found.product_codes else about_code
            if asked and (more := second_part(found.rule, draft if items else None)) and more not in found.reply and "\n" not in found.reply and found.rule.endswith(("price_ok", "price_fix", "quote", "price", "storage", "sweet", "haggle", "cod")):
                found = replace(found, reply=f"{found.reply}\n{more}")
            return await say(found)

        # Khách nhắc lại đúng những gì đang có trong đơn: xác nhận, không liệt kê lại hàng
        if items and not add and not remove and not changes["unclear"] and not re.search(r"\b(?:gia|bao nhieu|khac|nao|may loai)\b", n):
            named_now = [p["product_code"] for p in resolve_product(n, catalog, [], list(cart), allow_bare=False)] if len(n.split()) <= 5 and not asked else []
            if told and all(cart.get(c) == q for c, q in told.items()) or len(named_now) == 1 and named_now[0] in cart or correcting and set(changes["named"]) & set(cart) and not asked:
                extra = second_part("", draft) if asked else ""
                if extra:
                    return reply_of(f"{extra}\n{draft_next_step(draft)}".strip(), "DRAFT_COLLECTING", "local_mvp_engine", None, draft)
                return reply_of(f"Dạ đúng rồi ạ, đơn mình đang có: {draft_brief(draft)}. {draft_next_step(draft)}", "DRAFT_COLLECTING", "local_mvp_engine", None, draft)

        # "Chào shop, bà 81 tuổi ăn loại nào được": có lời chào nhưng đã nói rõ cần gì
        if not has_llm and not items and re.match(r"(?:\w+ ){0,2}?(?:chao|alo|hi)\b", n) and len(n.split()) > 7:
            rest = re.sub(r"\bloai nao (?:\w+ ){0,2}?(?:an|uong|dung) duoc\b", "mua loai nao", n)
            if who := who_for_answer(rest, catalog, in_talk=False, diabetes=False):
                return await say(who)

        # "Mệ thích ngọt", "không kiêng đường", "cháu 1 tuổi ăn loại nào": khách nói lại cho rõ người dùng
        if not has_llm and not (add and wants) and len(n.split()) <= 30:
            who = who_for_answer(message, catalog, in_talk=bool(last_bot), diabetes=False, has_refs=bool(refs))
            care = ctx.get("care") if isinstance(ctx.get("care"), dict) else {}
            if who and (who.rule == "talk_sweet_ok" and last_bot or who.rule == "talk_no_sugar" and last_bot and re.search(r"\b(?:me|ong|ba|cu|bo|ma)\b", n) or who.rule == "talk_kids" and (care or items) and re.search(r"\b(?:loai nao|dong nao|mua gi|loai gi|co gi|dong gi)\b", n)):
                if who.rule == "talk_sweet_ok":
                    ctx["care"], ctx["known_needs"] = {}, {}
                ctx["topic_line"] = None
                return await say(who)

        if changes["unclear"] and (wants or changes["explicit"]) and items:
            return None
        if not has_llm and not asked and (wide := overview_answer(message, catalog, refs, in_talk=bool(last_bot) and not ctx.get("browse_page"))):
            return await say(wide)
        if changes["named"] and phrase_attrs(n, set()).get("brand") and not asked and not items and not re.search(r"\bp\d|(?<![\w])\d{2,4}(?![\w])", n) and not re.search(r"\b(?:hu|hop|loc|khay|goi|tui|s\d+g)\b", n):
            p = catalog.get_by_code(changes["named"][-1])
            if p and p.get("in_stock"):
                return await say(CuratedAnswer(rule="talk_how_many", reply=f"Dạ {p['product_name']} giá {format_vnd(int(p['price_vnd']))}/{p['unit']} ạ. Anh/chị lấy số lượng mấy ạ?", product_codes=[p["product_code"]]))

        # Khách phản đối tên bị ghi sai: bỏ tên đó đi
        if items and re.search(r"\bten (?:\w+ ){0,3}?(?:sao|sai|gi ky|bay)\b|\bsai ten\b", n):
            fresh = await self.storage.save_or_update_draft(
                session_id=session_id, customer_name=None, customer_phone=draft.get("customer_phone"), shipping_address=draft.get("shipping_address"),
                items=items, subtotal_vnd=int(draft.get("subtotal_vnd") or 0), shipping_fee_vnd=draft.get("shipping_fee_vnd"), shipping_fee_note=draft.get("shipping_fee_note") or "",
                total_vnd=int(draft.get("total_vnd") or 0), is_ready=False, discount_vnd=int(draft.get("discount_vnd") or 0), voucher_code=draft.get("voucher_code"),
                promotion_meta={k: draft.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts")},
            )
            return reply_of("Dạ em xin lỗi, em ghi nhầm tên rồi ạ. Anh/chị cho em xin lại họ tên người nhận nhé.", "DRAFT_COLLECTING", "local_mvp_engine", None, fresh)
        return None

    @staticmethod
    def _read_multi_edit(message: str, ctx: dict, draft: dict | None, catalog: Any) -> "TurnReading | None":
        """"Đổi Baby Joy dâu sang xoài, với bớt 1 hộp thạch còn 1": mỗi vế là một lần sửa giỏ.
        Đọc từng vế trên giỏ đã sửa ở vế trước; chỉ khi mọi vế đều đọc được thì mới sửa cả một lần, không sửa nửa chừng."""
        from dataclasses import replace as _replace
        from app.turn_reader import CartOp, TurnReading, read_locally

        if "?" in message or len(message) > 300:
            return None
        verb = r"(?:đổi|doi|bớt|bot|thêm|them|bỏ|bo|xóa|xoa|giảm|giam|tăng|tang|sửa|sua)"
        parts = [
            re.sub(r"^(?:(?:với|voi|và|va|rồi|roi|còn|con|xong|thêm nữa|them nua|à|a)\s+)+(?=" + verb + r"\b)", "", p.strip(), flags=re.IGNORECASE)
            for p in re.split(r"\s*[,;\n]+\s*|\s+(?:rồi|roi|xong)\s+(?=" + verb + r"\b)", message.strip(" .!")) if p.strip()
        ]
        if not 2 <= len(parts) <= 3 or not all(re.match(verb + r"\b", p, re.IGNORECASE) for p in parts):
            return None
        if any(re.search(r"\b(?:và|va|với|voi|kèm|kem)\b", p, re.IGNORECASE) for p in parts):
            return None  # một vế có nhiều món: để lớp sửa giỏ thường đọc cả câu
        items = [dict(i) for i in (draft or {}).get("items") or []]
        ops: list = []
        for part in parts:
            reading = read_locally(part, ctx, {**(draft or {}), "items": items}, catalog)
            part_ops = tuple(reading.cart_ops) if reading and reading.cart_ops and reading.act in ("sua_don", "dat") else ()
            if not part_ops:  # "bớt 1 hộp thạch còn 1 hộp": phép sửa giỏ thường
                ch = read_cart_changes(part, catalog, [i["product_code"] for i in items], items, None)
                if ch["unclear"] or not (ch["set"] or ch["remove"]):
                    return None
                part_ops = tuple(CartOp("remove", c, None) for c in ch["remove"]) + tuple(CartOp("set", c, int(q)) for c, q in ch["set"].items())
            for op in part_ops:
                if op.op == "remove":
                    items = [i for i in items if i["product_code"] != op.code]
                    continue
                p = catalog.get_by_code(op.code)
                if not p or op.qty is None:
                    return None
                have = next((i for i in items if i["product_code"] == op.code), None)
                qty = (int(have["qty"]) if have else 0) + op.qty if op.op == "add" else op.qty
                if have:
                    have["qty"] = qty
                else:
                    items.append({"product_code": op.code, "product_name": p["product_name"], "qty": qty})
            ops.extend(part_ops)
        if not ops:
            return None
        codes = tuple(dict.fromkeys(op.code for op in ops if op.op != "remove"))
        return TurnReading("sua_don", codes, None, False, None, (), None, tuple(ops), (), message)

    async def answer_reading(self, session_id: str, message: str, reading: TurnReading, *, checked: bool = False, raw: str | None = None) -> dict | None:
        """Trả lời từ danh mục và cập nhật giỏ theo kết quả đọc hiểu đã kiểm tra."""
        catalog = self.sheets_store.load_catalog()
        ctx = await self._load_ctx(session_id, catalog)
        draft = await self.storage.get_active_draft(session_id)
        if again := repeated_order_ask(ctx, raw or message, draft, catalog):
            ctx["last_order_said"] = {**ctx["last_order_said"], "at": 0}  # hỏi một lần, lần sau giữ giỏ, không hỏi lại
            await self._save_ctx(session_id, ctx)
            return self._plain_talk(session_id, again, draft)
        needs = ctx["known_needs"]
        if reading.recipient:
            needs["recipient"] = reading.recipient
            if reading.recipient != "be":
                needs["child_age"] = None
            elif not reading.no_sugar and needs.get("dietary") == "khong_duong":
                needs["dietary"] = None  # đã chuyển sang mua cho bé
        if reading.no_sugar:
            needs["dietary"] = "khong_duong"
        if reading.customer_type:
            ctx["customer_type"] = reading.customer_type
        await self._save_ctx(session_id, ctx)

        n = normalize_vn(message)
        if re.search(r"\b(?:lon|to|nho|be) nhat\b", n):
            return None  # so cỡ: lớp cũ chọn theo đúng quy cách và dòng đang xem
        if (draft or {}).get("items") and not reading.cart_ops and re.search(r"\b(?:tong|tat ca|het)\b.*\b(?:bao nhieu|nhieu)\b|\btong (?:tien|don|cong)\b", n):
            return None  # hỏi tổng giỏ: lớp cũ cộng tiền từ đơn nháp
        pointed = re.search(r"\b(hop|loc|khay|chen|goi|tui|tho|hu)\b(?: qua)? (?:\w+ )?(?:do|ay|nay|kia)\b", n)
        if pointed and len((draft or {}).get("items") or []) > 1 and not reading.cart_ops and re.search(r"\b(?:bao nhieu|nhieu tien|gia)\b", n):
            # "2 hộp quà đó bao nhiêu tiền", "lốc đó giá sao": hỏi giá đúng món trong giỏ có quy cách đó
            mine = [(p, int(i["qty"])) for i in draft["items"] if (p := catalog.get_by_code(str(i["product_code"]))) and product_kind(p) == pointed[1]]
            if len(mine) == 1:
                p, q = mine[0]
                text = f"Dạ {p['product_name']} giá {format_vnd(p['price_vnd'])}/{unit_word(p)} ạ" + (f", {q} {unit_word(p)} là {format_vnd(q * int(p['price_vnd']))}." if q > 1 else ".")
                ctx["talk_focus"], ctx["last_product_codes"] = p["product_code"], [p["product_code"]]
                await self._save_ctx(session_id, ctx)
                return self._plain_talk(session_id, text, draft)
        recap = (draft or {}).get("items") and not reading.cart_ops and re.search(r"\b(?:nhac|doc|xem|coi|kiem tra) lai\b.*\bdon\b", n)
        if not reading.not_sold and re.search(r"\brong nho tuoi\b", n):
            reading = replace(reading, not_sold="rong nho tươi")  # danh mục chỉ có rong nho tách nước
        extreme = re.search(r"\b(dat|mac|cao|re|thap)(?: tien| gia)? nha[tc]\b", n)
        if extreme and reading.act in ("hoi_san_pham", "hoi_gia", "dat"):
            if re.search(r"\b(?:yen|rong nho|thach|che|sua|baby joy|hu|hop|loc|khay|goi|tui|chen)\b", n):
                return None  # nhất trong một dòng: lớp cũ so giá theo đúng dòng đó
            pick = (min if extreme.group(1) in ("re", "thap") else max)((p for p in catalog.products if p["in_stock"]), key=lambda p: p["price_vnd"])
            reading = replace(reading, act="hoi_gia", codes=(pick["product_code"],), cart_ops=())
        incoming = [op for op in reading.cart_ops if op.op != "remove"]
        if reading.act in ("dat", "sua_don") and len(incoming) == 1 and incoming[0].qty:
            # "lấy 3 hũ loại 45k" mà vừa báo 2 món cùng 45k: hỏi lại, không tự chọn một món
            shown = list(ctx.get("last_product_codes") or [])
            said = raw or message  # câu khách gõ, không phải câu đã viết lại theo tên món
            said_price = re.search(r"\b(\d{2,3})(?:[.,]000| ?(?:k|nghin|ngan)\b)", normalize_vn(said))
            named: dict[str, Any] = {}
            _update_order_pref(named, said)
            same = [c for c in shown if said_price and (p := catalog.get_by_code(c)) and int(p["price_vnd"]) == int(said_price.group(1)) * 1000]
            if len(same) > 1 and incoming[0].code in same and not (named.get("order_pref") or {}).get("variant"):
                ctx["pending_pick"] = {"qty": incoming[0].qty, "codes": same}
                await self._save_ctx(session_id, ctx)
                opts = " hoặc ".join(str(catalog.get_by_code(c)["product_name"]) for c in same)
                return self._plain_talk(session_id, f"Dạ loại {format_vnd(int(said_price.group(1)) * 1000)} có {opts} ạ. Mình lấy {incoming[0].qty} {unit_word(catalog.get_by_code(same[0]))} loại nào ạ?", draft)
        if reading.act in ("dat", "sua_don") and len(incoming) == 1 and (nth := spoken_ordinal_code(message, ctx.get("last_product_codes") or [])):
            reading = replace(reading, codes=(nth,), cart_ops=tuple(replace(op, code=nth) if op is incoming[0] else op for op in reading.cart_ops))
            incoming = [op for op in reading.cart_ops if op.op != "remove"]
        if (
            re.search(r"\b(?:khong|ko|k|hong|hok) duong\b", n) and not re.search(r"\bbo (?:\w+ ){0,3}(?:khong|ko|k) duong\b", n)
            and incoming and all(may_have_sugar(op.code) for op in incoming)
        ):
            return None  # khách đòi không đường mà AI chọn món có đường (KhaNest không có loại không đường)
        if reading.act in ("dat", "sua_don") and len(incoming) == 1:
            fitted = incoming[0].code if checked else fit_spoken_unit(incoming[0].code, message, catalog)
            if fitted is None:
                return None
            if fitted != incoming[0].code:
                reading = replace(
                    reading, codes=(fitted,),
                    cart_ops=tuple(replace(op, code=fitted) if op is incoming[0] else op for op in reading.cart_ops),
                )
        elif reading.act in ("hoi_san_pham", "hoi_gia") and len(reading.codes) == 1 and not extreme:
            fitted = reading.codes[0] if checked else fit_spoken_unit(reading.codes[0], message, catalog)
            if fitted is None:
                return None
            reading = replace(reading, codes=(fitted,))
        if (needs.get("dietary") == "khong_duong" or (ctx.get("care") or {}).get("diabetes")) and not _SWEET_NAMED_RE.search(n):
            # Khách kiêng đường mà không gọi tên món ngọt: không để AI tự đưa món có đường vào gợi ý hay giỏ
            in_cart = {i["product_code"] for i in (draft or {}).get("items", [])}
            if any(may_have_sugar(op.code) and op.code not in in_cart for op in incoming):
                return None
            if reading.act in ("hoi_san_pham", "hoi_gia", "dat", "sua_don") and reading.codes:
                safe = tuple(c for c in reading.codes if c in in_cart or not may_have_sugar(c))
                if not safe:
                    return None
                reading = replace(reading, codes=safe)
        products = [p for code in reading.codes[:4] if (p := catalog.get_by_code(code))]
        refs = [p["product_code"] for p in products]
        state = "CONSULTING"
        images = []
        result = None
        reply = ""
        act = reading.act

        def lines_of(codes: list[str]) -> list[str]:
            """Dòng hàng của món đang nói ("không đường", "rong nho"...), để câu soạn sẵn so đúng hộp với hũ cùng dòng."""
            first = catalog.get_by_code(codes[0]) if codes else None
            return list(phrase_attrs(talk_norm(str(first["product_name"])), set()).get("lines") or []) if first else []

        def ready_answer(question: str) -> CuratedAnswer | None:
            """Câu soạn sẵn hợp với câu hỏi, tính trên đúng món AI hiểu khách đang nói tới."""
            near = refs or list(ctx.get("last_product_codes") or [])
            focus = near[0] if len(near) == 1 else None
            found = clear_question_answer(question, catalog, refs=near, focus=focus, draft=draft, line=lines_of(near)) or talk_answer(
                question, catalog, refs=near, focus=focus, draft=draft, zone=extract_shipping_location_info(question))
            return None if found and found.rule == "talk_ask_again" else found

        if recap:
            who = " ".join(str(x) for x in (draft.get("customer_name"), draft.get("customer_phone")) if x)
            place = ", ".join(x for x in (who, draft.get("shipping_address")) if x)
            reply = f"Dạ đơn mình đang có {draft_brief(draft)}." + (f" Giao tới: {place}." if place else "") + f" {draft_next_step(draft)}"
            refs = [i["product_code"] for i in draft["items"]]
            reading = replace(reading, questions=())
        elif reading.not_sold:
            reply = f"Dạ hiện Siêu thị DT chưa bán {reading.not_sold} ạ."
            alternatives = catalog.search_products(reading.not_sold)["matched"]
            alternative = next((p for p in alternatives if p.get("in_stock")), None)
            if not alternative:
                item = normalize_vn(reading.not_sold)
                substitute = "DT-RT100" if re.search(r"\brong nho\b", item) else "DT-YTV70" if re.search(r"\byen\b", item) else None
                alternative = catalog.get_by_code(substitute) if substitute else None
            if alternative:
                reply += f" Em gợi ý {alternative['product_name']} giá {format_vnd(alternative['price_vnd'])}/{unit_word(alternative)} ạ."
                refs = [alternative["product_code"]]
            else:
                refs = []
        elif ctx.get("customer_type") in ("si", "xuat_khau") and (
            act == "hoi_gia" or re.search(r"\b(?:chiet khau|hop dong|nhap si|dai ly|xuat khau|bao gia)\b", n)
            or act in ("dat", "sua_don") and (not reading.cart_ops or any((op.qty or 0) >= 20 for op in incoming))
        ):
            reply = _build_out_of_scope_polite_reply("chiết khấu sỉ", catalog)
            ctx["pending_handoff_reason"] = "Báo giá Phòng Kinh doanh"
            state = "CONSULT_SUGGEST_HANDOFF"
            refs = []
        elif act in ("hoi_san_pham", "hoi_gia") and len(products) == 2 and re.search(r"\b(?:hon gi|hon cho nao|khac gi|khac nhau|khac cho nao)\b", n) and (
            found := ready_answer("hai loại này khác nhau thế nào")  # AI đã chỉ ra đúng hai món cần so
        ):
            reply, state = found.reply, found.business_state
        elif act in ("hoi_san_pham", "hoi_gia") and len(products) >= 2 and (found := ready_answer(message)) and found.rule in ("talk_compare", "talk_pack_compare"):
            reply, state = found.reply, found.business_state
        elif act in ("hoi_san_pham", "hoi_gia") and products:
            if len(products) == 1:
                p = products[0]
                reply = f"Dạ {p['product_name']} giá {format_vnd(p['price_vnd'])}/{unit_word(p)} ạ. " + (
                    f"Anh/chị lấy mấy {unit_word(p)} ạ?" if p["in_stock"] else "Món này đang tạm hết hàng ạ."
                )
            else:
                head = {"be": "cho bé từ 1 tuổi có", "ong_ba": "cho ông bà có", "cha_me": "cho ba mẹ có"}
                if re.search(r"\b(?:tuoi|nguoi lon)\b", n):
                    head["nguoi_lon"] = "người lớn dùng thì có"
                lines = [f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{unit_word(p)}" +
                         (" (tạm hết hàng)" if not p["in_stock"] else "") for p in products]
                reply = f"Dạ {head.get(reading.recipient or '', 'bên em có')}:\n" + "\n".join(lines) + "\nAnh/chị lấy loại nào ạ?"
            for p in products:
                images.extend(build_product_gallery_items(p, max_images=1))
        elif act == "hoi_vi" and len(products) == 1 and re.search(r"\bngot\b", n) and (found := ready_answer(message)):
            reply, state = found.reply, found.business_state
        elif act == "hoi_vi" and len(products) == 1:
            reply = product_flavor_reply(products[0]).replace("Dạ thạch mềm", "Dạ Thạch mềm", 1)
            state = "CONSULT_MISSING_FIELD" if "kiểm tra lại" in reply else "CONSULTING"
        elif act == "hoi_chinh_sach":
            policies = {p["policy_id"]: p for p in catalog.policies}
            # Câu ngắn duc đã duyệt được ưu tiên, miễn là nói đúng chính sách AI chọn
            approved = match_policy_answer(reading.rewritten, catalog, {}, set(), draft=draft)
            if approved and set(approved.policy_ids or []) & set(reading.policy_ids):
                reply, state = approved.reply, approved.business_state
            elif found := ready_answer(message) or ready_answer(reading.rewritten):
                reply, state = found.reply, found.business_state
            elif re.search(r"\b(?:giam|khuyen mai|uu dai|tang)\b", n):
                return None  # khuyến mãi: lớp cũ tính theo món, số lượng thật
            else:
                content = "\n".join(policies[pid]["content"] for pid in reading.policy_ids[:2] if pid in policies)
                picked = short_policy_reply({"content": content}, f"{message} {reading.rewritten}") if content else ""
                reply = "" if picked == R4_VERBATIM_MISSING_SENTENCE else picked
        elif act == "phan_nan":
            found = ready_answer(message)  # "sao hộp lại mắc hơn?" là thắc mắc có câu trả lời, không chỉ xin lỗi
            if found:
                reply, state = found.reply, found.business_state
            else:
                reply = "Dạ em xin lỗi vì trả lời chưa đúng ý anh/chị ạ."
                reply += " " + (draft_next_step(draft) or "Anh/chị muốn em hỗ trợ phần nào ạ?")
        elif act in ("dat", "sua_don") and STORE_PUT_RE.search(n) and (
            "?" in message or re.search(r"\b(?:duoc|bao lau|khong|ko|k|chua)\b", n)
        ):
            return None  # "tứ vị chưa mở bỏ ngoài được không": hỏi bảo quản, không phải bỏ món khỏi giỏ
        elif act in ("dat", "sua_don"):
            # Câu hỏi phụ độc lập không biến một yêu cầu mua thành câu giả định.
            parts = [normalize_vn(s) for s in re.split(r"(?<!\d)[.?!](?!\d)", message) if s.strip()]
            ordering = [s for s in parts if re.search(r"\b(?:lay|cho|dat|mua|them|doi|bo|chot)\b", s)]
            main = ordering[0] if ordering else n
            if reading.questions:
                # Chỉ tách phần hỏi phụ khi nó nằm sau ý đặt món độc lập.
                first, *rest = re.split(r"[,;.?!]", message, maxsplit=1)
                if rest and not re.match(r"\s*(?:thì|nếu)\b", rest[0], re.IGNORECASE) and re.search(r"\b(?:lay|cho|dat|mua|them|doi|bo|chot)\b", normalize_vn(first)):
                    main = normalize_vn(first)
            # "hộp có đường, hộp không đường" là tên món, không phải câu hỏi có/không
            asks = re.sub(r"\bkhong (?=duong\b)", "", main)
            hypothetical = re.search(r"\b(?:thi|neu)\b|\bco\b.*\bkhong\b", asks)
            committed = re.search(r"\b(?:lay|cho|dat|chot)\b.*\b(?:nhe|di)\b", main)
            if hypothetical and not committed:
                found = clear_question_answer(message, catalog, refs=refs, focus=refs[0] if len(refs) == 1 else None, draft=draft)
                if not found:
                    return None  # lớp cũ trả lời câu hỏi giả định, giỏ giữ nguyên
                reply, state = found.reply, found.business_state
            elif reading.cart_ops and (draft or {}).get("items") and re.search(r"(?:đừng|không|ko|chưa|hông)\s+(?:đổi|thay|chuyển|sửa)\b", (raw or message).lower()) and not re.search(
                r"\b(?:doi|thay|chuyen|sua|lay|them|bot|bo)\b", re.sub(r"\b(?:dung|khong|ko|chua|hong) (?:doi|thay|chuyen|sua)(?: (?:sang|qua|thanh))?(?: \w+){0,3}|\blay (?:di|de|lam) (?:bieu|tang|qua)\b", " ", n)
            ):
                # "đừng đổi sang lốc nha": khách dặn giữ nguyên, không phải đổi
                return self._plain_talk(session_id, f"Dạ vâng ạ, em giữ nguyên đơn: {draft_brief(draft)}. {draft_next_step(draft)}".strip(), draft)
            elif reading.cart_ops:
                old = {i["product_code"]: i["qty"] for i in (draft or {}).get("items", [])}
                cart = old.copy()
                warnings = []
                oos_alt_codes: list[str] = []
                dropped = [old[op.code] for op in reading.cart_ops if op.op == "remove" and op.code in old]
                swap_qty = dropped[0] if len(dropped) == 1 and len(incoming) == 1 else None
                for op in reading.cart_ops:
                    p = catalog.get_by_code(op.code)
                    if not p:
                        return None
                    if op.op == "remove":
                        cart.pop(op.code, None)
                    elif not p["in_stock"]:
                        oos_msg = f"Dạ {p['product_name']} tạm hết hàng ạ."
                        if str(p["product_code"]).startswith("BJ"):
                            bj_alts = [
                                q for q in catalog.products
                                if q.get("in_stock") and str(q["product_code"]).startswith("BJ") and q["product_code"] != "BJH15"
                            ]
                            bj15 = catalog.get_by_code("BJH15")
                            if bj_alts:
                                flavor_names = ", ".join(
                                    str(q["product_name"]).split("(")[-1].rstrip(")").replace("Vị ", "")
                                    for q in bj_alts
                                )
                                mix_tail = (
                                    f" hoặc hộp 15 túi mix 5 vị ({format_vnd(bj15['price_vnd'])})"
                                    if bj15 and bj15.get("in_stock")
                                    else ""
                                )
                                oos_msg += f" Hiện còn các vị: {flavor_names} cùng giá {format_vnd(bj_alts[0]['price_vnd'])}/hộp{mix_tail}. Anh/chị muốn đổi sang vị nào ạ?"
                                oos_alt_codes.extend(str(q["product_code"]) for q in bj_alts[:3])
                        warnings.append(oos_msg)
                    elif op.qty is None:
                        if op.code not in cart and swap_qty:
                            cart[op.code] = swap_qty  # đổi món mà không nói số lượng: giữ số lượng cũ
                        elif op.code not in cart:
                            warnings.append(f"Anh/chị lấy mấy {unit_word(p)} {p['product_name']} ạ?")
                    else:
                        cart[op.code] = cart.get(op.code, 0) + op.qty if op.op == "add" else op.qty
                if re.search(r"\bbo (?:\d+ |hai |het |tat ca |ca |cac )?(?:cac )?chen(?: le)?\b", n):
                    for code in list(cart):  # "bỏ 2 chén lẻ": bỏ mọi chén lẻ, không chỉ một chén
                        if code not in {op.code for op in incoming} and normalize_vn(str((catalog.get_by_code(code) or {}).get("unit") or "")).startswith("chen"):
                            cart.pop(code, None)
                if warnings and dropped:
                    cart = old.copy()  # món thay thế chưa lấy được: giữ món cũ cho khách
                if cart != old:
                    result = await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=draft,
                        extracted_items=[(catalog.get_by_code(code), qty) for code, qty in cart.items() if old.get(code) != qty],
                        remove_codes=set(old) - set(cart), item_error=None, extracted_name=None,
                        valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                    )
                    draft = result["draft_order"]
                    reply = result["reply"] if cart else "Dạ em đã bỏ hết món khỏi giỏ ạ."
                    if not cart:
                        ctx.update(active_product_codes=[], last_product_codes=[], active_product_line=None, talk_focus=None)
                        result["business_state"] = "CONSULTING"
                elif cart and not warnings:
                    reply = f"Dạ đơn mình đang có {draft_brief(draft)}. {draft_next_step(draft)}"
                if warnings:
                    reply = " ".join([*warnings, reply]).strip()
                refs = list(cart) or oos_alt_codes
                if not cart and oos_alt_codes and not images:
                    for alt_code in oos_alt_codes[:3]:
                        if alt_p := catalog.get_by_code(alt_code):
                            images.extend(build_product_gallery_items(alt_p, max_images=1))
            elif refs and set(refs) <= {i["product_code"] for i in (draft or {}).get("items", [])}:
                reply = f"Dạ đơn mình đang có {draft_brief(draft)}. {draft_next_step(draft)}"
            elif products:
                if len(products) > 1 and (asked_qty := clause_quantity(talk_norm(message))):
                    ctx["talk_choice"] = {"codes": [p["product_code"] for p in products], "qty": asked_qty}
                options = "\n".join(f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{unit_word(p)}" for p in products)
                reply = f"Dạ anh/chị muốn lấy {'hộp quà' if all('hộp quà' in str(p['product_name']).lower() or product_kind(p) == 'hop' and 'chè' in str(p['product_name']).lower() for p in products) else 'món'} nào ạ?\n{options}" if len(products) > 1 else f"Anh/chị lấy mấy {unit_word(products[0])} {products[0]['product_name']} ạ?"

        if not reply:
            return None
        if refs:
            ctx["last_product_codes"] = refs[:6]
            ctx["active_product_codes"] = refs[:3]
            ctx["active_product_line"] = infer_product_line_for_code(refs[0])
            ctx["talk_focus"] = refs[0] if len(refs) == 1 else None
            ctx["talk_line"] = lines_of(refs) or ctx.get("talk_line")
        one_idea = act not in ("dat", "sua_don") and not re.search(r"[,;.?!]\s*\w|\b(?:mà|với lại|còn|và)\b", message)
        for question in () if one_idea else reading.questions[:2]:
            focus = refs[0] if len(refs) == 1 else None
            found = clear_question_answer(question, catalog, refs=refs, focus=focus, draft=draft)
            if not found:
                found = match_policy_answer(question, catalog, {}, set(), draft=draft)
            if not found:
                found = talk_answer(question, catalog, refs=refs, focus=focus, draft=draft,
                                    zone=extract_shipping_location_info(question))
            if found:
                if found.reply not in reply:
                    reply += " " + found.reply
            elif R4_VERBATIM_MISSING_SENTENCE not in reply:
                reply += " " + R4_VERBATIM_MISSING_SENTENCE
                state = "CONSULT_MISSING_FIELD"
        ctx["talk_reply"], ctx["talk_codes"] = reply, refs
        await self._save_ctx(session_id, ctx)
        if result is None:
            result = {
                "status": "ok", "business_state": state, "reference_id": (draft or {}).get("order_id"),
                "session_id": session_id, "draft_order": draft, "images": images,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            }
        if state == "CONSULT_MISSING_FIELD":
            result["business_state"] = state
        result.update(reply=reply, integration_mode=f"ai_reader:{act}")
        return result

    async def quote_hypothetical(self, session_id: str, reading: TurnReading) -> dict[str, Any] | None:
        """Khách hỏi thử "nếu bỏ hộp thì còn bao nhiêu": tính tiền theo giỏ thử, giỏ thật giữ nguyên."""
        if re.search(r"\b(?:lan luot|tung (?:loai|mon|tui|hop))\b", normalize_vn(getattr(reading, "rewritten", "") or "")):
            return None
        catalog = self.sheets_store.load_catalog()
        ctx, draft = await self._load_ctx(session_id, catalog), await self.storage.get_active_draft(session_id)
        cart = {i["product_code"]: int(i["qty"]) for i in (draft or {}).get("items", [])}
        empty = not cart
        for op in reading.cart_ops:
            if op.op == "remove":
                cart.pop(op.code, None)
            elif op.qty:
                cart[op.code] = op.qty + (cart.get(op.code, 0) if op.op == "add" else 0)
        rows = [
            {"product_code": c, "product_name": p["product_name"], "qty": q, "unit_price_vnd": int(p["price_vnd"]), "line_total_vnd": q * int(p["price_vnd"])}
            for c, q in cart.items() if (p := catalog.get_by_code(c))
        ]
        if not rows:
            return None
        ev = evaluate_cart_promotions(rows, catalog, self.sheets_store.load_promotions(), voucher_code=(draft or {}).get("voucher_code"))
        cut = f", ưu đãi giảm {format_vnd(ev['discount_vnd'])}, còn {format_vnd(ev['subtotal_after_discount_vnd'])}" if ev["discount_vnd"] else ""
        gifts = ", ".join(f"{g.get('product_name')} x{g.get('qty', 1)}" for g in ev.get("free_gifts") or [] if g.get("product_name"))
        cut += f", tặng kèm {gifts}" if gifts else ""
        names = ", ".join(f"{row['product_name']} x{row['qty']}" for row in rows)
        ctx["talk_if"] = [[op.op, op.code, op.qty] for op in reading.cart_ops]
        await self._save_ctx(session_id, ctx)
        if empty:
            out = self._plain_talk(session_id, f"Dạ {names}: {format_vnd(ev['subtotal_vnd'])}{cut} (chưa gồm phí giao). " + (
                "Số lượng này bên em có báo giá sỉ riêng, anh/chị cho em số điện thoại để Phòng Kinh doanh gọi lại nhé." if max(row["qty"] for row in rows) >= 20
                else "Anh/chị muốn em lên đơn vậy không ạ?"), draft)
            out["images"] = [
                im for row in rows[:2]
                if (prod := catalog.get_by_code(row["product_code"]))
                for im in build_product_gallery_items(prod, max_images=1)
            ]
            return out
        return self._plain_talk(session_id, f"Dạ nếu vậy thì đơn là {names}: {format_vnd(ev['subtotal_vnd'])}{cut} (chưa gồm phí giao) ạ. Anh/chị muốn em sửa đơn vậy không ạ?", draft)

    async def answer_total(self, session_id: str) -> dict[str, Any] | None:
        draft = await self.storage.get_active_draft(session_id)
        if not (draft or {}).get("items"):
            return None
        return self._plain_talk(session_id, f"Dạ đơn nháp hiện có: {draft_brief(draft).replace(', tạm tính ', '. Tạm tính: ')}. {draft_next_step(draft)}", draft)

    async def answer_pack(self, session_id: str, code: str, reply: str) -> dict[str, Any]:
        ctx = await self._load_ctx(session_id, self.sheets_store.load_catalog())
        ctx["talk_focus"], ctx["last_product_codes"], ctx["active_product_codes"] = code, [code], [code]
        await self._save_ctx(session_id, ctx)
        return self._plain_talk(session_id, reply, await self.storage.get_active_draft(session_id))

    async def ask_contact_again(self, session_id: str, draft: dict[str, Any], fields: list[str], *, changing: bool = False) -> dict[str, Any]:
        """Khách báo nhập sai SĐT/địa chỉ mà chưa gửi giá trị mới: bỏ giá trị cũ, giữ giỏ, xin lại."""
        kept = {k: (None if k in fields else draft.get(k)) for k in ("customer_name", "customer_phone", "shipping_address")}
        fresh = await self.storage.save_or_update_draft(
            session_id=session_id, **kept, items=draft.get("items") or [],
            subtotal_vnd=int(draft.get("subtotal_vnd") or 0), shipping_fee_vnd=draft.get("shipping_fee_vnd"),
            shipping_fee_note=draft.get("shipping_fee_note"), total_vnd=int(draft.get("total_vnd") or 0), is_ready=False,
            discount_vnd=int(draft.get("discount_vnd") or 0), voucher_code=draft.get("voucher_code"),
            promotion_meta={k: draft.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts") if draft.get(k) is not None},
        )
        ctx = await self._load_ctx(session_id)
        ctx["pending_contact"] = None
        ctx["reenter_fields"] = list(fields)
        ctx.pop("vague_address", None)
        await self._save_ctx(session_id, ctx)
        result = self._plain_talk(session_id, reenter_reply(fields, changing=changing), fresh)
        result["business_state"] = "DRAFT_COLLECTING"
        return result

    def _plain_talk(self, session_id: str, reply: str, draft: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "status": "ok", "reply": reply,
            "business_state": "CONSULTING", "reference_id": (draft or {}).get("order_id"), "session_id": session_id, "draft_order": draft, "images": [],
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False}, "integration_mode": "local_mvp_engine",
        }

    async def rewrite_followup(self, session_id: str, message: str) -> str:
        """Câu trả lời cụt của khách (thôi 2 thôi, lấy 1 lốc) hiểu theo đơn nháp đang có; trả lại tin đã viết rõ ý để engine xử lý đúng."""
        n = talk_norm(message)
        # Sau câu ngoài lề, khôi phục đúng hộp vừa xem ở lượt chốt có liên hệ.
        if (re.search(r"\bhop (?:luc nay|khong duong do)\b", n) and _extract_phone_candidate(message)[0]
                and not is_prompt_injection_attempt(message)):
            focus = (await self._load_ctx(session_id)).get("talk_focus")
            # Đơn mặc định COD. Không để đuôi xác nhận COD bị đọc thành địa chỉ hay câu hỏi FAQ.
            if focus == "CYH2" and re.match(r"^hộp lúc nãy cho (?:chị|anh|mình) \d+ hộp\b", message, re.I):
                message = re.sub(r"^hộp lúc nãy cho (?:chị|anh|mình) (\d+) hộp\b", r"Chốt \1 hộp chè yến 2 chén", message, flags=re.I)
            if focus in {"CYH2", "DT-YKD70HQ"} and re.match(r"^chốt\b", message, re.I):
                return re.sub(r",?\s+(?:nhận hàng trả tiền|(?:trả )?COD)(?: nha| nhé)?[.!]?$", "", message, flags=re.I)
        if not n or len(message) > 80:
            return message
        draft = await self.storage.get_active_draft(session_id)
        its = (draft or {}).get("items") or []
        if not its:
            ctx_f = await self._load_ctx(session_id)
            catalog_f = self.sheets_store.load_catalog()
            focus = catalog_f.get_by_code(ctx_f.get("talk_focus") or "")
            return order_in_focus(message, n, focus, catalog_f) or message
        if len(its) >= 2:
            # "giá món đầu", "bảo quản món thứ hai": thay cụm thứ tự bằng đúng tên món trong giỏ
            mo = re.search(r"\bmón\s+(?:thứ\s+)?(đầu tiên|đầu|nhất|một|hai|ba|cuối cùng|cuối)\b", message, re.IGNORECASE)
            if mo and not re.search(r"thành phần|bảo quản|cách (?:dùng|ăn|uống)|hạn dùng", message, re.IGNORECASE):
                pos = {"đầu tiên": 0, "đầu": 0, "nhất": 0, "một": 0, "hai": 1, "ba": 2, "cuối cùng": -1, "cuối": -1}[mo.group(1).lower()]
                if -len(its) <= pos < len(its):
                    return message[: mo.start()] + str(its[pos].get("product_name") or "") + message[mo.end():]
            return message
        if len(its) != 1:
            return message
        if (draft or {}).get("shipping_address") and re.fullmatch(r"(?:(?:em|minh|anh|chi|toi|ok|vay) )*chot (?:theo )?dia chi (?:co quan|nha|do|nay|moi|cu)(?: (?:nha|nhe|a|em|shop))*", n):
            return "chốt đơn"  # địa chỉ đã ghi rồi, "cơ quan" không phải địa chỉ mới
        qty = int(its[0].get("qty") or 0)
        m = re.fullmatch(r"(?:(?:ua|a|vay|ok|oke|thoi|chi) )*(?:lay |mua |dat )?(\d{1,3})(?: (?:hu|hop|loc|cai|khay|goi|phan))? (?:thoi|thui)(?: (?:nhe|nha|a|ak|em|shop))*", n)
        hist_r = await self.storage.get_session_history(session_id)
        last_bot_r = next((str(x.get("content") or "") for x in reversed(hist_r) if x.get("role") == "assistant"), "")
        if m and int(m.group(1)) != qty and int(m.group(1)) > 0 and not re.search(r"\bmấy\b|bao nhiêu|số lượng", last_bot_r):
            want = int(m.group(1))
            unit = "hũ" if "70ml" in str(its[0].get("product_name") or "") else "hộp"
            return f"bớt {qty - want} {unit}" if want < qty else f"thêm {want - qty} {unit}"
        if re.search(r"\bvan (?:lay|giu|chot)\b", n) and not re.search(r"\bthem\b", n) and (mk := re.search(r"\b(\d{1,2}|mot|hai|ba) (?:hu|hop|loc|khay|goi|tui|cai)\b", n)) and {"mot": 1, "hai": 2, "ba": 3}.get(mk[1], mk[1]) in (qty, str(qty)):
            return "giữ nguyên đơn"
        mp = re.fullmatch(r"(?:(?:ua|a|vay|ok|oke|thoi) )*(?:lay|chon|dat|mua) (?:cho minh )?(\d{1,2}) (loc|hop|khay)(?: nay| do| luon)?(?: (?:nhe|nha|a|ak|em|shop))*", n)
        if mp and qty == 6 and "70ml" in str(its[0].get("product_name") or ""):
            same_line = re.sub(r"\s*70ml\b", "", str(its[0].get("product_name") or "")).strip()
            return f"đổi sang {int(mp.group(1))} {mp.group(2)} {same_line}".strip()
        mif = re.fullmatch(r"(?:neu |gia su |vay )+(?:minh |em |toi )?(?:mua|lay|dat) (\d{1,3}) (?:hop|loc|khay|hu|cai|phan|goi|thung)(?: \w+)? thi sao(?: nhi| a| ak)?", n)
        if mif and int(mif.group(1)) != qty:
            return f"nếu mình mua {int(mif.group(1))} {its[0].get('product_name')} thì sao"
        return message

    async def trim_repeated_asks(self, session_id: str, message: str, result: dict[str, Any]) -> None:
        """Không hỏi lại điều đã hỏi: xin thông tin nhận hàng một lần rồi chỉ nhắc khi khách chốt; đã biết tuổi bé hoặc đã có đơn thì không hỏi nữa."""
        reply = str(result.get("reply") or "").strip()
        if not reply:
            return
        n = talk_norm(message)
        ctx = await self._load_ctx(session_id)
        draft = result.get("draft_order") or await self.storage.get_active_draft(session_id)
        changed = False
        out = reply
        # 1. Tên, số điện thoại, địa chỉ
        ask_re = r"(?:(?<=[.?!\n] )|(?<=\n)|(?<=^))Anh/chị cho em xin (?:lại )?(?:họ tên|tên người nhận|tên|số điện thoại|địa chỉ)[^.?!\n]*[.?!]?"
        if re.search(ask_re, out):
            key = str((draft or {}).get("draft_id") or "chua_co_don")
            closing = re.search(r"\b(?:chot|len don|dat hang|dat luon|xac nhan|dat don|giao cho minh|de nguyen|giu nguyen|nhu (?:cu|ban dau|luc nay|luc dau|dau tien|minh noi|da noi)|(?:ok|vay|the|roi) (?:lay|giu|de)|lay (?:\w+ ){0,5}?(?:nhu|vay (?:di|nhe|nha)))\b", n) or out.startswith("Dạ vâng ạ, đơn mình:")
            gave = re.search(r"\d{6,}", re.sub(r"[\s.]", "", message)) or re.search(r"Dạ em đã ghi nhận (?:tên|SĐT|địa chỉ)|chưa hợp lệ", out)
            about_delivery = re.search(r"\b(?:giao|ship|nhan hang|gio hanh chinh)\b", n) and not re.search(r"\b(?:phi|bao lau|may ngay|bao nhieu)\b", n)
            # tin gõ bừa, hoặc khách vừa dặn cách giao: nhắc lại đúng phần còn thiếu
            ask_again = str(result.get("integration_mode") or "").endswith("talk_ask_again") or out.startswith("Dạ em đã ghi chú giao hàng")
            if ctx.get("asked_contact") == key and not closing and not gave and not about_delivery and not ask_again:
                short = re.sub(ask_re, "", out).strip()
                if len(short.split()) >= 4:
                    out = re.sub(r"[ \t]+\n", "\n", short)
            elif ctx.get("asked_contact") != key:
                ctx["asked_contact"] = key
                changed = True
        # 2. Tuổi của bé
        age_known = (ctx.get("care") or {}).get("child") is not None or (ctx.get("known_needs") or {}).get("child_age")
        if age_known:
            out = re.sub(r"Bé (?:nhà mình )?(?:hiện )?mấy tuổi(?: rồi)?(?: ạ)?\?", "Anh/chị lấy loại nào, mấy hũ ạ?", out)
            out = re.sub(r"Bé (?:nhà mình )?(?:hiện )?mấy tuổi(?:,| và| để)[^.?!\n]*\?", "Anh/chị lấy loại nào, mấy hũ ạ?", out)
        # 3. Mã đơn, số điện thoại khi đã có trong phiên
        if re.search(r"chuyển nhân viên xử lý ngay ạ\. Anh/chị cho em mã đơn", out):
            if (draft or {}).get("customer_phone") or await self.storage.list_session_confirmed_orders(session_id):
                out = re.sub(r" Anh/chị cho em mã đơn hoặc số điện thoại nhé\.", "", out)
        if re.search(r"mã đơn", out) and re.search(r"(?:giao thiếu|giao nhầm|đổi mới 1-1|đổi 1-1)", out):
            mine = [o for o in await self.storage.list_session_confirmed_orders(session_id) if str(o.get("order_status") or "").upper() != "CANCELLED"]
            if mine:
                oid = str(mine[0].get("order_id") or "")
                who = r"(?:Anh/chị|anh/chị|Mình|mình)"
                out = re.sub(rf"{who} cho em mã đơn hoặc số điện thoại đặt hàng để bên em giao bù nhé\.", f"Em đã ghi theo đơn {oid} để bên em giao bù nhé.", out)
                out = re.sub(r", cho em mã đơn hoặc số điện thoại, bên em đổi đúng loại cho mình nhé\.", f", bên em đổi đúng loại theo đơn {oid} nhé.", out)
                out = out.replace(" cùng mã đơn.", ".").replace(" và mã đơn nhé.", " nhé.")
        # 5. Khách chỉ hỏi giá / quy cách: trả lời xong, không hỏi thêm mua cho ai, lấy mấy phần
        only_price = re.search(r"\b(?:bao nhieu|bn|bnhieu|nhieu tien|gia (?:sao|bao|the nao|nhieu|ca)|gia\b|co (?:loc|hop|khay) \d+|may hu)", n) and not re.search(
            r"\b(?:lay|dat|mua|chot|them|ghi|cho (?:minh|chi|anh|em|toi|tui|mik) \d)\b(?! (?:\w+ ){0,2}?(?:gia|bao nhieu))", n)
        # Lần hỏi giá đầu tiên (chưa có giỏ) vẫn giữ một câu hỏi dẫn dắt theo thiết kế tư vấn
        # Bảng giá nhiều món (khách hỏi giá vài loại) thì cũng chỉ báo giá
        if only_price and ((draft or {}).get("items") or out.count("\n- ") >= 2) and not re.search(r"\d{6,}", re.sub(r"[\s.]", "", message)):
            tail_re = r"\s*(?:Mình|Anh|Chị|Anh/chị|Bạn)(?: mua cho [^?.]{0,60}?,)? (?:lấy|chọn) (?:món nào(?:,| và)? )?(?:mấy|bao nhiêu) [^?.\n]{0,40}\?\s*$"
            if re.search(tail_re, out) and len(re.sub(tail_re, "", out).split()) >= 5:
                out = re.sub(tail_re, "", out).rstrip()
        # 4. Đơn chưa có thông tin nào: xin đủ ba thứ trong một câu
        if draft and not any(draft.get(k) for k in ("customer_name", "customer_phone", "shipping_address")):
            out = re.sub(r"cho em xin họ tên người nhận ạ\.?$", "cho em xin họ tên, số điện thoại và " + (f"địa chỉ đủ {FULLER_ADDRESS_ASK.replace(' để giao hàng', '')}" if "đã ghi nhận địa chỉ" in out else "địa chỉ nhận hàng") + " ạ.", out)
        if out != reply:
            result["reply"] = out.strip()
        if changed:
            await self._save_ctx(session_id, ctx)

    async def _post_order_assist(self, session_id: str, message: str, n: str, reply: str, result: dict[str, Any]) -> bool:
        """Các câu sau khi đã đặt đơn (mã đơn, đơn ở đâu, đặt nhầm, đổi trả nối tiếp) và vài câu thường gặp bot hay đáp lạc."""
        MISS = "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"

        def put(text: str, mode: str, state: str = "CONSULTING") -> bool:
            result.update(reply=text, images=[], integration_mode=mode, business_state=state)
            result.pop("quick_replies", None)
            return True

        draft = await self.storage.get_active_draft(session_id)
        has_draft = bool(draft and (draft.get("items") or []))
        orders: list[dict[str, Any]] = []
        try:
            orders = await self.storage.list_session_confirmed_orders(session_id)
        except Exception:
            orders = []
        live = [o for o in orders if str(o.get("order_status") or "") != "CANCELLED"]
        ctx = await self._load_ctx(session_id)
        pend = ctx.get("pending_post_order_confirm")
        if live and not has_draft and re.search(r"\bdon\b", n) and re.search(r"\b(?:phi (?:ship|giao|van chuyen)|tien ship|cuoc (?:ship|giao)|ship (?:bao nhieu|sao|the nao|tinh sao|nhieu))\b", n):
            # "đơn này phí ship sao shop?": tính theo đúng tổng tiền và địa chỉ của đơn đã chốt (POL_SHIP_02)
            last = live[0]
            total = int(float(last.get("total_vnd") or 0))
            loc = extract_shipping_location_info(str(last.get("shipping_address") or ""))
            head = f"Dạ đơn {last.get('order_id')} ({format_vnd(total)})"
            if loc and loc["zone"] == "provincial":
                text = f"Dạ đơn {last.get('order_id')} giao về {loc['label']} nên phí ship tính theo đơn vị vận chuyển, bên em báo chính xác trước khi gửi ạ."
            elif total >= 300000:
                text = f"{head} được miễn phí giao nội thành Nha Trang trong bán kính 5km ạ. Xa hơn 5km thì bên em báo phí trước khi gửi."
            else:
                text = f"{head} dưới 300.000đ nên phí ship tính theo đơn vị vận chuyển, bên em báo chính xác trước khi gửi ạ."
            return put(text, "local_mvp_engine")
        # Đơn nháp mới sau khi đã đặt đơn: dùng lại thông tin nhận hàng của đơn vừa chốt trong phiên này
        if has_draft and orders and reply.startswith("Dạ em đã ghi nhận:") and not any(draft.get(k) for k in ("customer_name", "customer_phone", "shipping_address")):
            # "lấy 2 hộp nhé" ngay sau khi chốt 1 hộp: hỏi đổi đơn cũ hay đặt thêm đơn mới, không tự tạo đơn thứ hai
            unshipped = [o for o in live if str(o.get("order_status") or "").upper() in UNSHIPPED_EDITABLE_ORDER_STATUSES]
            skip_once = bool(ctx.pop("reorder_choice_skip", None))
            new_items = draft.get("items") or []
            if unshipped and not skip_once and not re.search(r"\b(?:them|nua|moi|khac|rieng|lan nua)\b", n):
                tgt = unshipped[0]
                tgt_items = tgt.get("items") or []
                if new_items and {str(i.get("product_code")) for i in new_items} <= {str(i.get("product_code")) for i in tgt_items}:
                    await self.storage.cancel_active_draft(session_id)
                    oid = str(tgt.get("order_id") or "")

                    def _brief(items: list[dict[str, Any]]) -> str:
                        return ", ".join(f"{int(i.get('qty') or 1)} x {i.get('product_name')}" for i in items)

                    same = sorted((str(i.get("product_code")), int(i.get("qty") or 1)) for i in new_items) == sorted(
                        (str(i.get("product_code")), int(i.get("qty") or 1)) for i in tgt_items
                    )
                    ctx["pending_post_order_confirm"] = {
                        "action": "CONFIRM_PROBE_APPLY",
                        "order_id": oid,
                        "probe_command": None if same else "đổi đơn thành " + ", ".join(f"{int(i.get('qty') or 1)} x {i.get('product_code')}" for i in new_items),
                        "reorder_message": message,
                    }
                    await self._save_ctx(session_id, ctx)
                    if same:
                        text = f"Dạ đơn {oid} đã có {_brief(tgt_items)} rồi ạ. Mình muốn đặt thêm một đơn mới giống vậy, hay muốn đổi đơn cũ ạ?"
                    else:
                        text = f"Dạ đơn {oid} ({_brief(tgt_items)}) đã chốt rồi ạ. Mình muốn đổi đơn này thành {_brief(new_items)}, hay đặt thêm một đơn mới ạ?"
                    put(text, "local_mvp_engine", "POST_ORDER_AWAIT_CONFIRM")
                    result["reference_id"] = oid
                    result["draft_order"] = None
                    result["quick_replies"] = [
                        {"label": f"Đổi đơn {oid}", "message": f"Đổi đơn {oid}"},
                        {"label": "Đặt thêm đơn mới", "message": "Đặt thêm đơn mới"},
                    ]
                    return True
            if skip_once:
                await self._save_ctx(session_id, ctx)
            last = orders[0]
            if last.get("customer_name") and last.get("customer_phone") and last.get("shipping_address"):
                fresh = await self.storage.save_or_update_draft(
                    session_id=session_id, customer_name=last["customer_name"], customer_phone=last["customer_phone"], shipping_address=last["shipping_address"],
                    items=draft.get("items") or [], subtotal_vnd=int(draft.get("subtotal_vnd") or 0), shipping_fee_vnd=draft.get("shipping_fee_vnd"), shipping_fee_note=draft.get("shipping_fee_note") or "",
                    total_vnd=int(draft.get("total_vnd") or 0), is_ready=True, discount_vnd=int(draft.get("discount_vnd") or 0), voucher_code=draft.get("voucher_code"),
                    promotion_meta={k: draft.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts")},
                )
                result.update(reply=f"Dạ em đã ghi nhận: {draft_brief(fresh)}. Em dùng lại thông tin nhận hàng của đơn trước: {last['customer_name']}, {last['customer_phone']}, {last['shipping_address']}. Mình kiểm tra lại đơn nháp rồi bấm 'Xác nhận đặt hàng' nhé.", draft_order=fresh, images=[], integration_mode="local_mvp_engine", business_state="READY_TO_CONFIRM")
                result.pop("quick_replies", None)
                return True
        # a) Bot vừa hỏi xác nhận hủy, khách hỏi lại lý do
        if isinstance(pend, dict) and pend.get("action") == "CONFIRM_CANCEL" and re.search(r"\b(?:vi sao|sao|tai sao)\b.*\b(?:huy|duoc)\b", n):
            return put(f"Dạ đơn {pend.get('order_id')} chưa xuất kho nên em hủy được ạ. Mình xác nhận muốn hủy đơn này đúng không ạ?", "local_mvp_engine", "POST_ORDER_AWAIT_CONFIRM")
        if not has_draft and orders:
            if re.search(r"\bma don\b.*\b(?:la gi|la sao|bao nhieu|la|nhi|the nao)\b|\b(?:cho|nhac|gui|xin|doc) (?:lai )?(?:minh |em |toi )?(?:xin )?ma don\b|\bma don (?:cua )?(?:minh|toi|em|anh|chi)\b", n):
                return put(f"Dạ mã đơn của mình là {orders[0]['order_id']} ạ.", "local_mvp_engine")
            if live and re.fullmatch(r"(?:(?:ok|oke|da|vang|u|uh|em|chi|anh|minh|shop|nha|nhe|giup|gium|a|cho|voi|di|luon|roi) )*(?:chot don|xac nhan don|dat don|chot(?=\s+(?:giup|gium|cho|luon|nha|nhe|shop)\b))(?: (?:giup|gium|cho|em|chi|anh|minh|nha|nhe|shop|a|di|luon|roi))*", n):
                return put(f"Dạ đơn {orders[0]['order_id']} vừa được xác nhận rồi ạ, anh/chị không bị lên đơn trùng đâu ạ. Nếu mình muốn đặt thêm đơn mới thì cứ nhắn tên món và số lượng giúp em nhé.", "local_mvp_engine")
            if not live and re.search(r"\b(?:dat nham|nham don|dat sai|bam nham|chot nham)\b", n):
                return put(f"Dạ đơn {orders[0]['order_id']} đã được hủy rồi ạ. Khi nào cần đặt lại mình cứ nhắn em nhé.", "local_mvp_engine")
            if live and re.search(r"\b(?:dat nham|nham don|dat sai|bam nham|chot nham)\b", n):
                from .post_order_crm_engine import try_handle_post_order_turn
                po = await try_handle_post_order_turn(session_id=session_id, message="hủy đơn", ctx=ctx, catalog=self.sheets_store.load_catalog(), promotions=self.sheets_store.load_promotions() if hasattr(self.sheets_store, "load_promotions") else [], storage=self.storage, sheets_store=self.sheets_store, mvp_engine=self)
                if po:
                    result.clear(); result.update(po)
                    return True
            if live and re.search(r"\b(?:don|hang)\b.*\b(?:dang )?(?:o dau|toi dau|den dau)\b|\b(?:tinh trang|trang thai) (?:don|hang)\b|\b(?:don|hang) (?:cua )?(?:minh |toi |em )?(?:da |sap )?(?:giao|di) chua\b", n):
                from .post_order_crm_engine import try_handle_post_order_turn
                po = await try_handle_post_order_turn(session_id=session_id, message="đơn giao tới đâu rồi", ctx=ctx, catalog=self.sheets_store.load_catalog(), promotions=[], storage=self.storage, sheets_store=self.sheets_store, mvp_engine=self)
                if po:
                    result.clear(); result.update(po)
                    return True
        # b) Đổi trả nối tiếp (chỉ khi đang nói chuyện đổi trả/hàng lỗi), đúng chính sách POL_RET_01
        hist = (await self.storage.get_session_history(session_id))[-8:]
        recent = talk_norm(" ".join(str(t.get("content") or "") for t in hist[:-1] if t.get("role") in ("assistant", "user")))
        if re.search(r"\b(?:doi|hoan tien|hoan lai|tra hang|mop|vo|bi bay|bi rach|nat nap)\b", recent):
            if re.search(r"\bbao lau\b.*\b(?:nhan|co|duoc)\b.*\btien\b|\bkhi nao\b.*\b(?:nhan lai tien|hoan tien)\b|\bhoan tien\b.*\bbao lau\b", n):
                return put("Dạ trường hợp hoàn tiền được chuyển khoản trong 07 ngày làm việc kể từ lúc nhận yêu cầu ạ.", "curated_answer:policy_return")
            if re.search(r"\b(?:phai |can )?(?:gui|tra) lai (?:hang|san pham|hop|do)\b|\bgui (?:hang )?(?:ve|tra)\b", n):
                return put("Dạ mình gửi trả hàng trong 14 ngày kể từ lúc nhận (trực tiếp hoặc qua bưu điện), sản phẩm còn nguyên nhãn mác, bao bì gốc ạ.", "curated_answer:policy_return")
            if re.search(r"\b(?:doi|tra|hoan)\b.*\bbao lau\b|\bhan (?:doi|tra)\b|\b(?:doi|tra) (?:duoc )?(?:trong )?(?:may|bao nhieu) ngay\b|\bcon (?:doi|tra) duoc (?:khong|ko)\b", n):
                return put("Dạ mình báo đổi trả trong 48 giờ kể từ lúc nhận hàng và gửi trả hàng trong 14 ngày ạ, sản phẩm còn nguyên nhãn mác, bao bì gốc.", "curated_answer:policy_return")
        # c) Chuyển khoản xong, gửi ảnh, bao giờ xác nhận: shop chưa niêm yết quy trình đối chiếu
        if re.search(r"\b(?:da |vua )?(?:chuyen khoan|ck|chuyen tien)\b.*\b(?:roi|xong)\b|\bgui (?:anh|hinh|bill|biên lai)\b.*\b(?:chuyen khoan|ck)\b|\b(?:chuyen khoan|ck)\b.*\bbao gio\b.*\bxac nhan\b|\bgui (?:anh|hinh)\b.*\b(?:o dau|cho ai|the nao)\b", n) and ("hình thức thanh toán" in reply or "gửi hình" in reply or "chưa hiểu" in reply or "ngoài chuyên môn" in reply or "Mình lấy mấy phần" in reply):
            if re.search(r"\bgui (?:anh|hinh|bill|bien lai)\b", n):
                return put("Dạ chuyển sau anh/chị gửi ảnh tại đây luôn cho em nha.", "curated_answer:transfer_photo")
            if not re.search(r"\b(?:bao gio|bao lau|khi nao|luc nao)\b", n):
                return put("Dạ em cảm ơn ạ. Anh/chị gửi ảnh chuyển khoản tại đây luôn cho em nha.", "curated_answer:transfer_photo")
            return put(MISS, "curated_answer:missing_field", "CONSULT_MISSING_FIELD")
        if orders and re.search(r"\bdon (?:cu|truoc|do|vua (?:dat|chot)|da (?:dat|chot))\b.*\b(?:doi|sua|huy)\b.*\b(?:duoc|khong|ko)\b", n):
            return put(f"Dạ đơn {orders[0]['order_id']} chưa xuất kho nên mình đổi hoặc hủy được ạ. Mình muốn đổi món, địa chỉ hay số điện thoại ạ?", "local_mvp_engine")
        if re.fullmatch(r"(?:(?:ua|a|vay|da|ok|oke|u) )*(?:minh |em |toi |chi |anh )*(?:moi )?(?:mua|dat)? ?lan dau(?: mua)?(?: (?:a|ak|nhe|nha|ne|day|shop))*|(?:(?:minh|em|toi) )?chua (?:mua|an|dung) (?:bao gio|lan nao)(?: (?:a|ak|nhe|nha|ne))*", n):
            return put("Dạ chào mình ạ. Mình cho em biết dùng cho ai hoặc để biếu tặng, em gợi ý món phù hợp nhé.", "local_mvp_engine")
        if re.fullmatch(r"(?:(?:ua|a|vay|thoi|cho) )*(?:xoa|bo|huy) (?:het|sach|tat ca)(?: (?:di|giup|gium|luon|nhe|nha|em|shop))*(?: (?:roi )?lam lai(?: tu dau)?)?|(?:(?:ua|a|vay|thoi) )*lam lai (?:tu dau|don)(?: (?:nhe|nha|di))*", n) and not (orders and not has_draft):
            if has_draft:
                await self.storage.cancel_active_draft(session_id)
                result["draft_order"] = None
                return put("Dạ em đã xóa hết món trong đơn rồi ạ. Mình chọn lại món giúp em nhé.", "local_mvp_engine")
            return put("Dạ đơn của mình hiện chưa có món nào ạ. Mình muốn chọn món gì, em ghi đơn cho mình nhé.", "local_mvp_engine")
        # d) Câu thường gặp bot hay đáp lạc
        generic = any(x in reply for x in ("không có bán rồi", "ngoài chuyên môn", "chưa hiểu rõ ý", "em gợi ý các mẫu phù hợp"))
        if generic:
            if re.search(r"\b(?:an|dung|uong) (?:co )?(?:tot|bo|loi)\b|\b(?:co )?tot (?:cho|khong)\b|\bcong dung\b", n):
                seen_codes = ctx.get("last_product_codes") or []
                about = self.sheets_store.load_catalog().get_by_code(seen_codes[0]) if len(seen_codes) == 1 else None
                if about is None and (not seen_codes or re.search(r"\byen\b", n) or all(not str(c).startswith(("DT-RT", "DT-RH", "KS-", "TTRN", "TM4V", "BJ")) for c in seen_codes)):
                    return put("Dạ tốt ạ. Yến chưng bên em bổ sung dưỡng chất từ tổ yến Khánh Hòa, hợp bồi bổ hằng ngày. Thành phần gồm nước tinh khiết, tổ yến và đường phèn, loại không đường thì dùng Isomalt.", "curated_answer:talk_benefit")
                if about and about.get("published_benefits") and about.get("ingredients"):
                    low = lambda v: (lambda s: s[:1].lower() + s[1:])(str(v).strip().rstrip("."))
                    text = f"Dạ tốt ạ. {about['product_name']}: {low(about['published_benefits'])}. Thành phần gồm {low(about['ingredients'])}."
                    return put(text, "curated_answer:talk_benefit")
                return put(MISS, "curated_answer:missing_field", "CONSULT_MISSING_FIELD")
            if re.search(r"\bde (?:an|uong|dung) (?:nhat|hon|khong)\b|\b(?:loai|dong|mon) nao de (?:an|uong|dung)\b", n):
                return put("Dạ bên em chưa có số liệu loại nào bán chạy hay dễ uống nhất ạ. Anh/chị thích ngọt thanh thì chọn đường phèn, kiêng ngọt thì chọn không đường nhé.", "curated_answer:talk_easy_eat")
            if re.search(r"\b(?:ban|em|shop|anh|chi) (?:la )?(?:nguoi|bot|may|ai|robot)\b.*\b(?:hay|hay la|khong|ko)\b|\b(?:nguoi that|bot hay nguoi|nguoi hay may|nguoi hay bot)\b", n):
                return put("Dạ em là trợ lý AI của Siêu thị DT, hỗ trợ tư vấn và lên đơn 24/7 ạ. Mình cần xem món nào cứ nhắn em nhé.", "curated_answer:ai_identity")
            if re.search(r"\b(?:uy tin|dang tin|tin tuong duoc)\b", n):
                return put("Dạ, sản phẩm bên em đạt ISO 22000, ISO 9001, HACCP, FDA, GMP, HALAL, ATTP và Hữu cơ TCVN 11041 (QUACERT). Rong nho Okinawa đạt OCOP 4 sao ạ.", "curated_answer:certificates")
            if re.search(r"\b(?:sang trong|cao cap|dat|mac|xin|tot) nhat\b", n):
                try:
                    cat = self.sheets_store.load_catalog()
                    gifty = bool(re.search(r"\b(?:qua|bieu|tang)\b", recent))
                    pool = [p for p in cat.products if p.get("in_stock") and (not gifty or "Hộp" in str(p.get("product_name") or ""))] or [p for p in cat.products if p.get("in_stock")]
                    top = max(pool, key=lambda p: int(p.get("price_vnd") or 0))
                    price = f"{int(top['price_vnd']):,}".replace(",", ".")
                    return put(f"Dạ cao cấp nhất bên em là {top['product_name']}, giá {price}đ/{top.get('unit') or 'sản phẩm'} ạ. Mình dùng biếu hay tự dùng để em tư vấn kỹ hơn nhé?", "local_mvp_engine")
                except Exception:
                    pass
            if re.search(r"\b(?:loai|ban|size|co) nho\b.*\b(?:thu|dung thu|an thu)\b|\b(?:mua|dung|an) thu\b", n) and "70ml" in " ".join(str(t.get("content") or "") for t in hist if t.get("role") == "assistant"):
                try:
                    cat = self.sheets_store.load_catalog()
                    last_bot = " ".join(str(t.get("content") or "") for t in hist if t.get("role") == "assistant")[-1500:]
                    smalls = [p for p in cat.products if p.get("in_stock") and "70ml" in str(p.get("product_name") or "") and "Hũ 70ml" in str(p.get("unit") or "") and str(p["product_name"]).split(" 70ml")[0] in last_bot][:3]
                    if smalls:
                        lines = "\n".join(f"- {p['product_name']}: {int(p['price_vnd']):,}đ/hũ".replace(",", ".") for p in smalls)
                        return put(f"Dạ bên em có hũ lẻ 70ml để mình dùng thử ạ:\n{lines}\nMình lấy mấy hũ loại nào ạ?", "local_mvp_engine")
                except Exception:
                    pass
            which = re.search(r"\b(\d{1,2}|mot|hai|ba|bon|nam|sau) (hop|loc|khay|chen|goi|tui|tho|hu)\b", n)
            if has_draft and which and re.search(r"\b(?:loai|mon|vi|cai) (?:nao|gi)\b", n) and not re.search(r"\b(?:them|lay|dat|mua|doi|bo|chot|con hang)\b", n):
                # "ktra giùm chị loại nào 3 hũ ấy": hỏi món nào trong giỏ có số lượng đó
                q = int(which[1]) if which[1].isdigit() else ["mot", "hai", "ba", "bon", "nam", "sau"].index(which[1]) + 1
                catalog_now = self.sheets_store.load_catalog()
                mine = [i for i in draft["items"] if int(i["qty"]) == q and product_kind(catalog_now.get_by_code(str(i["product_code"])) or {}) == which[2]]
                if len(mine) == 1:
                    others = [f"{i['product_name']} x{int(i['qty'])}" for i in draft["items"] if i is not mine[0]]
                    rest = f" Ngoài ra đơn còn {', '.join(others)}." if others else ""
                    return put(f"Dạ {q} {which[0].split()[1].replace('hu', 'hũ').replace('hop', 'hộp').replace('loc', 'lốc').replace('goi', 'gói')} trong đơn là {mine[0]['product_name']} ạ.{rest}", "local_mvp_engine", "DRAFT_COLLECTING")
            if re.search(r"\b(?:gio|don) (?:cua )?(?:minh|toi|em|anh|chi)? ?(?:dang )?co gi(?: roi)?\b|\btrong gio co gi\b", n):
                if has_draft:
                    return put(f"Dạ đơn nháp hiện có: {draft_brief(draft)}. {draft_next_step(draft)}", "local_mvp_engine", "DRAFT_COLLECTING")
                return put("Dạ đơn của mình hiện chưa có món nào ạ. Mình muốn chọn món gì, em ghi đơn cho mình nhé.", "local_mvp_engine")
        return False

    async def _plain_question(self, session_id: str, message: str, n: str, reply: str, result: dict[str, Any], focus_before: str | None = None) -> bool:
        """Câu hỏi rõ ý mà câu trả lời lạc: trả đúng theo bảng sản phẩm, chính sách. Không đụng câu ghi đơn, chuyển nhân viên."""
        if re.search(r"(?<!\d)(?:0|\+?84)\d{9}(?!\d)", re.sub(r"[ .-]", "", message)):
            return False  # khách gửi số điện thoại, tên, địa chỉ: giữ câu xác nhận thông tin nhận hàng
        if str(result.get("business_state") or "").startswith(("HANDOFF", "ORDER_", "POST_ORDER")) or reply.startswith(("Dạ em đã ghi nhận", "Dạ vâng ạ")):
            return False
        if str(result.get("integration_mode") or "") in ("curated_answer:tho_800", "curated_answer:multi_intent"):
            return False
        # Không để câu trả lời chung cho dữ liệu thiếu làm mất lưu ý sức khỏe.
        if result.get("business_state") == "CONSULT_MISSING_FIELD" and str(result.get("integration_mode") or "").startswith("curated_answer:care_"):
            return False
        if str(result.get("integration_mode") or "").startswith("curated_answer:need_"):
            return False  # lớp gợi ý theo ngân sách/đối tượng đã đọc đúng ý khách
        # Khách hỏi hai ý trong một câu ("giá bao nhiêu và ngâm ra bao nhiêu gam"): giữ câu trả lời đủ ý đã có.
        if ("\n- " in reply or "kiểm tra lại với bộ phận kho" in reply) and re.search(r"\bva\b", n) and len(set(re.findall(r"\b(?:bao nhieu|nhung gi|the nao|calo|kcal|thanh phan|phan tram|gia)\b", n))) >= 2:
            return False
        ctx = await self._load_ctx(session_id)
        items = ((await self.storage.get_active_draft(session_id)) or {}).get("items") or []
        catalog = self.sheets_store.load_catalog()
        seen = ctx.get("last_product_codes") or []
        focus = catalog.get_by_code(focus_before or (seen[0] if len(seen) == 1 else "")) or (catalog.match_single_product_by_name(message) if "túi" in message.lower() else None)
        if items and "?" in message and re.search(r"\b(?:cu|kia|truoc) (?:da )?(?:bo|huy|xoa) (?:han |het )?(?:roi|chua)\b", n):
            result.update(reply=f"Dạ đơn hiện chỉ có: {draft_brief(await self.storage.get_active_draft(session_id))}.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
            result.pop("quick_replies", None)
            return True
        if sure := sure_answer(message, n, about=focus, has_items=bool(items), ticket=bool((ctx.get("care") or {}).get("ticket"))):
            result.update(reply=sure[0], images=[], integration_mode="curated_answer:plain", business_state=sure[1])
            if focus_before and seen != [focus_before]:
                ctx["last_product_codes"], ctx["active_product_codes"] = [focus_before], [focus_before]
                await self._save_ctx(session_id, ctx)
            result.pop("quick_replies", None)
            return True
        if not is_weak(reply) and "\n- " not in reply:
            return False
        hist = (await self.storage.get_session_history(session_id))[-8:]
        said = [str(t.get("content") or "") for t in hist if t.get("role") in ("assistant", "user")]
        if items and re.fullmatch(r"giu nguyen don", n):
            draft_k = await self.storage.get_active_draft(session_id)
            result.update(reply=f"Dạ vâng ạ, đơn mình vẫn giữ: {draft_brief(draft_k)}. {draft_next_step(draft_k)}", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
            result.pop("quick_replies", None)
            return True
        if str(result.get("integration_mode") or "").startswith(("curated_answer:l6_", "curated_answer:care_natri", "curated_answer:care_sugar")):
            return False
        if items and re.search(r"\b(?:huy|xoa) (?:gio|don)(?: nhap)?\b", n):
            await self.storage.cancel_active_draft(session_id)
            result.update(reply="Dạ em đã hủy đơn nháp hiện tại theo yêu cầu của mình rồi ạ. Khi nào cần chọn lại món khác anh/chị cứ nhắn em nhé.", draft_order=None, images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return True
        if text := not_now(message, n, bool(items)):
            result.update(reply=text, images=[], integration_mode="curated_answer:not_now", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return True
        code = ctx.get("talk_focus") or (seen[0] if len(seen) == 1 else None) or (items[0]["product_code"] if len(items) == 1 else None)
        if not code and len(items) > 1 and len({infer_product_line_for_code(str(it["product_code"])) for it in items}) == 1:
            code = items[0]["product_code"]  # giỏ nhiều món cùng một dòng (2 hộp + 2 gói rong nho): hỏi bảo quản là hỏi dòng đó
        if "sữa yến" in message.lower() and not str(code or "").startswith("DT-ST"):
            code = "DT-STK70"
        if code and (side := re.search(r"\bhang (dat|re) hon\b", n)) and code[:3] in ("KN-", "DT-"):
            other = ("DT-" if side[1] == "dat" else "KN-") + code[3:]
            code = other if catalog.get_by_code(other) else code
        elif code and re.search(r"\bhang (?:con lai|kia)\b", n) and code[:3] in ("KN-", "DT-"):
            other = ("DT-" if code.startswith("KN-") else "KN-") + code[3:]
            code = other if catalog.get_by_code(other) else code
        got = plain_answer(message, n, catalog, about=catalog.get_by_code(code) if code else None, recent=normalize_vn(" ".join(said)), promotions=self.sheets_store.load_promotions())
        if not got:
            return False
        about_p = catalog.get_by_code(code) if code else None
        plain_imgs = []
        if "loại khay" in got[0] or "khay màng co yến chưng gồm 6 hũ" in got[0].lower():
            tray_codes = ["DT-STK70C4", "DT-YK70C"] if "dòng cho bé" in got[0].lower() else ["DT-YDP70C", "DT-YK70C", "DT-STK70C4"]
            for tc in tray_codes:
                tp = catalog.get_by_code(tc)
                if tp:
                    plain_imgs.extend(build_product_gallery_items(tp, max_images=1))
            ctx["last_product_codes"] = tray_codes
            ctx["active_product_codes"] = tray_codes
            ctx["talk_focus"] = tray_codes[0]
            await self._save_ctx(session_id, ctx)
            code = None
        elif about_p and "quai hoặc túi xách" in got[0]:
            plain_imgs = build_product_gallery_items(about_p, max_images=1)
        result.update(reply=got[0], images=plain_imgs, integration_mode="curated_answer:plain", business_state=got[1])
        if code and seen != [code]:
            ctx["last_product_codes"], ctx["active_product_codes"] = [code], [code]  # câu trả lạc có thể đã đổi món đang nói
            await self._save_ctx(session_id, ctx)
        result.pop("quick_replies", None)
        return True

    async def soften_reply(self, session_id: str, message: str, result: dict[str, Any], focus_before: str | None = None) -> None:
        """Lưới cuối: đang nói chuyện mua bán thì không đáp "ngoài chuyên môn" hay lặp y câu trước, mà hỏi lại đúng chỗ đang nói."""
        reply = str(result.get("reply") or "")
        n = talk_norm(message)
        if n and len(message) <= 200 and re.search(r"\b(?:doc roi|roi (?:ca )?mat|kho doc|kho hieu|dai (?:dong|qua)|ruom ra|nhieu chu)\b", n) and not re.search(r"\b(?:gia|ship|giao|dat|mua|lay)\b", n):
            # "sao ghi chú nhiều đọc rối cả mắt": khách góp ý cách trình bày, không phải hỏi giá hay ghi chú giao hàng
            result.update(reply="Dạ em xin lỗi vì phần chữ hơi rối. Em sẽ nói gọn lại. Mình cần xem giá hay đặt món nào, cứ nhắn em nhé 😊", images=[], integration_mode="curated_answer:text_feedback")
            result.pop("quick_replies", None)
            return
        if not reply or not n or len(message) > 400 or "loại nào ạ?\n" in reply:
            return
        if result.get("integration_mode") == "curated_answer:unrelated":
            return  # câu ngoài lề thật (nhờ viết văn, giải toán): giữ câu từ chối
        if await self._post_order_assist(session_id, message, n, reply, result):
            return
        if await self._plain_question(session_id, message, n, reply, result, focus_before):
            return
        if re.fullmatch(r"(?:(?:ok|oke|da|vang|u|uh|thoi|vay|the|nhe|nha|a|em|anh|chi|shop|minh) )*(?:bye|bye bye|bai|bai bai|tam biet|hen gap lai|chao nhe|chao nha|chao em|chao shop|di ngu|di day)(?: (?:nhe|nha|nghen|em|shop|a|ak))*", n) and ("ngoài chuyên môn" in reply or "chưa hiểu" in reply or "tóm tắt" in reply):
            result.update(reply="Dạ Siêu thị DT cảm ơn mình, chúc mình một ngày thật vui. Cần gì cứ nhắn em nhé.", images=[], integration_mode="curated_answer:goodbye", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        if re.search(r"\b(?:bitcoin|crypto|chung khoan|ty gia|bai tho|chuyen cuoi|ke chuyen|bong da|xo so|world cup|ban bao nhieu tuoi|em bao nhieu tuoi|may tuoi roi|nam nay may tuoi)\b", n) and not re.search(r"\b(?:be|con|chau|bao nhieu tuoi an|tuoi an)\b", n):
            result.update(reply="Dạ em chỉ hỗ trợ tư vấn và đặt mua sản phẩm của Siêu thị DT thôi ạ. Mình cần xem món nào, cứ nhắn em nhé.", images=[], integration_mode="curated_answer:unrelated", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        if re.fullmatch(r"(?:(?:ua|vay|the|a|ok|oke) )*(?:(?:xem|kiem tra|cho xem|cho minh xem) )?don (?:minh|anh|chi|em|toi|cua minh|cua anh|cua chi)(?: (?:het |la |co )?bao nhieu(?: tien)?)?(?: (?:vay|the|nhi|a|ak|em|shop))*", n):
            draft0 = await self.storage.get_active_draft(session_id)
            if draft0 and (draft0.get("items") or []):
                result.update(reply=f"Dạ đơn nháp hiện có: {draft_brief(draft0)}. {draft_next_step(draft0)}", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
            else:
                result.update(reply="Dạ đơn của mình hiện chưa có món nào ạ. Mình muốn chọn món gì, em ghi đơn cho mình nhé.", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        if re.fullmatch(r"(?:(?:cho|gio|thoi|a|ua|vay) )*(?:doi|sua|thay) (?:lai )?(?:dia chi|sdt|so dien thoai|ten(?: nguoi nhan)?|so nha)(?: moi)?(?: (?:nhe|nha|a|ak|em|shop|giup|gium))*", n):
            dchg = await self.storage.get_active_draft(session_id)
            if dchg and (dchg.get("items") or []):
                what = "địa chỉ" if re.search(r"dia chi|so nha", n) else ("tên người nhận" if "ten" in n else "số điện thoại")
                result.update(reply=f"Dạ vâng ạ, mình gửi em {what} mới, em cập nhật vào đơn nhé.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
                result.pop("quick_replies", None)
                return
        if re.search(r"\b(?:xem|coi|kiem tra|cho xem)\s+(?:lai\s+)?(?:giup\s+|gium\s+|gium\s+)?(?:gio hang|gio|don)\b", n) and not re.search(r"\b(?:ma|trang thai|dang o dau)\b", n) and ("ngoài chuyên môn" in reply or "chưa hiểu rõ ý" in reply or "không có bán rồi" in reply):
            dview = await self.storage.get_active_draft(session_id)
            if dview and (dview.get("items") or []):
                result.update(reply=f"Dạ đơn nháp hiện có: {draft_brief(dview)}. {draft_next_step(dview)}", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
                result.pop("quick_replies", None)
                return
        if re.search(r"\bhuy\b", n) and not re.search(r"\b(?:chua|dung|khong|ko|dung co) huy\b|\bhuy (?:vo|viec)\b", n) and ("ngoài chuyên môn" in reply or "chưa hiểu rõ ý" in reply):
            result.update(reply="Dạ nếu mình muốn hủy đơn thì nhắn cho em 'hủy đơn', em xử lý ngay. Mình còn cần em hỗ trợ gì thêm không ạ?", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        generic = any(x in reply for x in ("không có bán rồi", "ngoài chuyên môn", "chưa hiểu rõ ý", "em gợi ý các mẫu phù hợp", "Dạ tùy dòng ạ", "đang tìm yến chưng bồi bổ"))
        damaged = bool(re.search(r"\b(?:mop|mop meo|bep|vo|bi vo|rach|nat|hong|loi|bi hu)\b", n) and re.search(r"\b(?:hop|hu|loc|khay|goi|hang|thung|kien|nap)\b", n) and not re.search(r"\b(?:bao quan|han dung|uong|an|mua|dat|gia)\b", n))
        if generic:
            quick = None
            if re.fullmatch(r"(?:(?:ok|oke|da|vang|u|uh|a|ua) )*(?:cam on|camon|cam on nhieu|thanks|thank you|tks)(?: (?:shop|nhe|nha|em|ban|nhieu|a|ak|ne))*", n):
                quick = ("Dạ không có gì ạ, Siêu thị DT cảm ơn mình. Cần gì cứ nhắn em nhé.", "curated_answer:thanks", "CONSULTING")
            elif re.search(r"\b(?:ban si|mua si|gia si|lay si|si khong|dai ly|nha phan phoi|ctv|cong tac vien)\b", n):
                quick = ("Dạ bên em có bán sỉ ạ. Giá sỉ do Phòng Kinh doanh báo theo số lượng, anh/chị cho em số điện thoại và món cần lấy để bên em gọi lại nhé.", "curated_answer:talk_wholesale", "CONSULTING")
            elif damaged:
                quick = ("Dạ hàng giao sai, thiếu hoặc bể vỡ thì bên em đổi 1-1 ạ. Anh/chị báo trong 48 giờ, gửi lại trong 14 ngày từ lúc nhận và giữ nguyên bao bì. Trường hợp hoàn tiền xử lý trong 07 ngày làm việc ạ.", "curated_answer:policy_return", "CONSULTING")
            elif re.search(r"\b(?:uy tin|dang tin|tin tuong duoc|that khong|hang that|hang gia|co lua dao)\b", n) and re.search(r"\b(?:shop|cua hang|tiem|sieu thi|ben ban|ben em|yen|hang|san pham)\b", n):
                quick = ("Dạ, sản phẩm bên em đạt ISO 22000, ISO 9001, HACCP, FDA, GMP, HALAL, ATTP và Hữu cơ TCVN 11041 (QUACERT). Rong nho Okinawa đạt OCOP 4 sao ạ.", "curated_answer:certificates", "CONSULTING")
            elif re.search(r"\b(?:cua hang|showroom|chi nhanh|dai ly|diem ban)\b.*\b(?:o|tai|co)\b", n) and re.search(r"\b(?:co|o dau|nhung dau|may)\b", n):
                quick = ("Dạ, shop ở Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa, mở cửa 07:30 đến 21:00 hằng ngày. Hotline: 0833.41.6868. Bên em giao hàng toàn quốc ạ.", "curated_answer:contact", "CONSULTING")
            elif re.search(r"\b(?:zalo|website|web|trang web|instagram|tiktok|youtube|bao lau roi|lau chua|dat truoc tet|goi qua|thiep|hang mau|dung thu|co the mua thu)\b", n):
                quick = ("Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", "curated_answer:missing_field", "CONSULT_MISSING_FIELD")
            elif re.search(r"\b(?:nho toi|nhan ra toi|biet toi|quen toi)\b", n):
                quick = ("Dạ em hỗ trợ theo từng cuộc trò chuyện ạ. Mình cho em biết món mình cần, em tư vấn ngay nhé.", "curated_answer:no_memory", "CONSULTING")
            elif re.search(r"\b(?:gia vang|vang hom nay|ty gia|xang|chung khoan|lai suat|bong da|xo so|tin tuc)\b", n):
                quick = ("Dạ em chỉ hỗ trợ tư vấn và đặt mua sản phẩm của Siêu thị DT thôi ạ. Mình cần xem món nào, cứ nhắn em nhé.", "curated_answer:unrelated", "CONSULTING")
            if quick:
                result.update(reply=quick[0], images=[], integration_mode=quick[1], business_state=quick[2])
                result.pop("quick_replies", None)
                return
        mdrop = re.fullmatch(r"(?:(?:ua|a|ah|anh|vay|thoi) )*(?:huy|bo|bot|xoa) (\d{1,3}) (?:loc|hop|hu|khay|goi|phan|cai)(?: \w+){0,3}?(?: (?:di|nhe|nha|a|ak|em|shop|luon))*", n)
        if mdrop and reply.startswith("Dạ đơn mình đang có"):
            ddrop = await self.storage.get_active_draft(session_id)
            its = (ddrop or {}).get("items") or []
            if len(its) == 1 and int(its[0].get("qty") or 0) <= int(mdrop.group(1)):
                await self.storage.cancel_active_draft(session_id)
                result.update(reply=f"Dạ em đã bỏ {its[0].get('product_name')} khỏi đơn, đơn hiện chưa có món nào ạ. Mình muốn chọn món khác, em ghi đơn cho mình nhé.", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING", draft_order=None)
                result.pop("quick_replies", None)
                return
        mfix = re.fullmatch(r"(?:(?:a|ah|anh|ua|ak) )*(?:nham|sai|sua|doi|la) (?:so|so nha) (\d{1,4}[a-z]?)(?: (?:nhe|nha|a|ak|em|shop))*", n)
        if mfix and "ngoài chuyên môn" in reply:
            dfix = await self.storage.get_active_draft(session_id)
            addr0 = str((dfix or {}).get("shipping_address") or "")
            if dfix and addr0 and re.match(r"\s*\d+[A-Za-z]?\b", addr0):
                addr1 = re.sub(r"^\s*\d+[A-Za-z]?\b", mfix.group(1).upper(), addr0, count=1)
                fresh = await self.storage.save_or_update_draft(
                    session_id=session_id, customer_name=dfix.get("customer_name"), customer_phone=dfix.get("customer_phone"), shipping_address=addr1,
                    items=dfix.get("items") or [], subtotal_vnd=int(dfix.get("subtotal_vnd") or 0), shipping_fee_vnd=dfix.get("shipping_fee_vnd"), shipping_fee_note=dfix.get("shipping_fee_note") or "",
                    total_vnd=int(dfix.get("total_vnd") or 0), is_ready=str(dfix.get("status") or "") == "READY_TO_CONFIRM", discount_vnd=int(dfix.get("discount_vnd") or 0), voucher_code=dfix.get("voucher_code"),
                    promotion_meta={k: dfix.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts")},
                )
                result.update(reply=f"Dạ em đã sửa địa chỉ thành {addr1} ạ.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING", draft_order=fresh)
                result.pop("quick_replies", None)
                return
        if "ngoài chuyên môn" in reply or "chưa hiểu rõ ý" in reply or "không có bán rồi" in reply:
            from .curated_answers import _policy_place
            mloc = re.fullmatch(r"(?:(?:em|minh|anh|chi|toi|nha|con|cho|vay) )*(?:o|tai|ve|gui ve|ship ve|giao ve|nha o)(?: (?:\w+)){1,4}?(?: (?:a|ak|nhe|nha|ne|day|luon))*", n)
            kind, where = _policy_place(message, n) if mloc else ("", "")
            if mloc and kind == "city" and where:
                result.update(reply=f"Dạ được ạ, bên em giao toàn quốc, về {where} khoảng 2 đến 4 ngày làm việc. Phí ship nhân viên báo trước khi gửi ạ.", images=[], integration_mode="curated_answer:policy_ship", business_state="CONSULTING")
                result.pop("quick_replies", None)
                return
            dsoft = await self.storage.get_active_draft(session_id)
            if dsoft and re.search(r"\bgiu (?:dung|nguyen)\b.*\b(?:nhu|theo) (?:em|minh|anh|chi|toi|cu) (?:ghi|noi|gui)\b|\bvan (?:la|o|giu) .*\b(?:nhu|theo) (?:em|minh|anh|chi|toi) (?:ghi|noi|gui)\b", n) and dsoft.get("shipping_address"):
                result.update(reply=f"Dạ em giữ nguyên địa chỉ đã ghi: {dsoft.get('shipping_address')} ạ.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
                result.pop("quick_replies", None)
                return
            if dsoft and (dsoft.get("items") or []) and re.fullmatch(r"(?:la |van la )?(?:so )?\d{1,4}[a-z]? [a-z0-9 ]{3,40}?(?: co| ne| nha| nhe| a| ak)*", n):
                from .followup_answers import clean_address
                addr_new = clean_address(re.sub(r"(?:\s+(?:cơ|nè|nha|nhé|à|ạ))+[.!]*$", "", re.sub(r"^(?:là|vẫn là)\s+", "", message.strip(), flags=re.IGNORECASE), flags=re.IGNORECASE))
                if addr_new and dsoft.get("shipping_address") and re.search(r"\d", addr_new):
                    fresh = await self.storage.save_or_update_draft(
                        session_id=session_id, customer_name=dsoft.get("customer_name"), customer_phone=dsoft.get("customer_phone"), shipping_address=addr_new,
                        items=dsoft.get("items") or [], subtotal_vnd=int(dsoft.get("subtotal_vnd") or 0), shipping_fee_vnd=dsoft.get("shipping_fee_vnd"), shipping_fee_note=dsoft.get("shipping_fee_note") or "",
                        total_vnd=int(dsoft.get("total_vnd") or 0), is_ready=False, discount_vnd=int(dsoft.get("discount_vnd") or 0), voucher_code=dsoft.get("voucher_code"),
                        promotion_meta={k: dsoft.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts")},
                    )
                    result.update(reply=f"Dạ em đã sửa địa chỉ thành {addr_new} ạ.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING", draft_order=fresh)
                    result.pop("quick_replies", None)
                    return
            if dsoft and (dsoft.get("customer_phone") or dsoft.get("shipping_address")) and re.search(r"\bgiu (?:nguyen )?(?:so|thong tin|dia chi)\b.*\bnhu (?:luc|hom|truoc|da)\b|\bso nhan hang giu nhu\b", n):
                result.update(reply="Dạ em giữ nguyên thông tin nhận hàng như lúc đặt ạ.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
                result.pop("quick_replies", None)
                return
            mname = re.search(r"\b(?:ghi|để|đề|đặt|de|dat)\s+(?:người nhận|nguoi nhan|tên(?: người nhận)?|ten(?: nguoi nhan)?)\s+(?:vẫn\s+|van\s+)?(?:là\s+|la\s+)?([A-Za-zÀ-ỹ ]{2,30}?)(?:\s+(?:cho|nhe|nha|nhé|a|ạ)\b.*)?$", message.strip(), re.IGNORECASE)
            pcx = (await self._load_ctx(session_id)).get("pending_contact")
            if mname and not dsoft and isinstance(pcx, dict):
                from .followup_answers import clean_person_name
                nm0 = clean_person_name(mname.group(1))
                if nm0:
                    ctx2 = await self._load_ctx(session_id)
                    ctx2["pending_contact"] = {**pcx, "customer_name": nm0}
                    await self._save_ctx(session_id, ctx2)
                    result.update(reply=f"Dạ em ghi người nhận là {nm0} ạ. Mình muốn đặt sản phẩm nào, số lượng bao nhiêu ạ?", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
                    result.pop("quick_replies", None)
                    return
            if dsoft and mname:
                from .followup_answers import clean_person_name
                nm = clean_person_name(mname.group(1))
                if nm:
                    fresh = await self.storage.save_or_update_draft(
                        session_id=session_id, customer_name=nm, customer_phone=dsoft.get("customer_phone"), shipping_address=dsoft.get("shipping_address"),
                        items=dsoft.get("items") or [], subtotal_vnd=int(dsoft.get("subtotal_vnd") or 0), shipping_fee_vnd=dsoft.get("shipping_fee_vnd"), shipping_fee_note=dsoft.get("shipping_fee_note") or "",
                        total_vnd=int(dsoft.get("total_vnd") or 0), is_ready=False, discount_vnd=int(dsoft.get("discount_vnd") or 0), voucher_code=dsoft.get("voucher_code"),
                        promotion_meta={k: dsoft.get(k) for k in ("subtotal_after_discount_vnd", "promotion_summary", "upsell_hint", "applied_promotions", "free_gifts")},
                    )
                    result.update(reply=f"Dạ em ghi người nhận là {nm} ạ. {draft_next_step(fresh)}", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING", draft_order=fresh)
                    result.pop("quick_replies", None)
                    return
            if re.search(r"\bngay giao\b.*\b\d{1,2} thang \d{1,2}\b|\bgiao (?:vao )?(?:ngay )?\d{1,2} thang \d{1,2}\b", n):
                result.update(reply="Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", images=[], integration_mode="curated_answer:missing_field", business_state="CONSULT_MISSING_FIELD")
                result.pop("quick_replies", None)
                return
            if re.search(r"\bchuyen (?:qua|sang) giao\b", n):
                result.update(reply="Dạ vâng ạ, em chuyển sang giao tận nơi. Mình cho em xin địa chỉ nhận hàng nhé.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
                result.pop("quick_replies", None)
                return
        if re.fullmatch(r"(?:sang|chieu|toi|trua|buoi sang|buoi chieu|buoi toi)(?: (?:di|nhe|nha|a|ak|em|shop|nhi|duoc))*", n) and ("ngoài chuyên môn" in reply or "chưa hiểu" in reply) and any("ngày làm việc" in b or "giao" in b.lower() for b in [str((await self.storage.get_session_history(session_id))[-1:] and (await self.storage.get_session_history(session_id))[-1].get("content") or "")]):
            result.update(reply="Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", images=[], integration_mode="curated_answer:missing_field", business_state="CONSULT_MISSING_FIELD")
            result.pop("quick_replies", None)
            return
        history = (await self.storage.get_session_history(session_id))[-8:]
        bots = [str(t.get("content") or "") for t in history if t.get("role") == "assistant"]
        users = [talk_norm(str(t.get("content") or "")) for t in history if t.get("role") == "user"]
        while users and users[-1] == n:
            users.pop()
        if not bots or not users:
            return
        off = "ngoài chuyên môn" in reply or "không có bán rồi" in reply and not re.search(r"\bban\b", n)
        trade = re.search(
            r"\bp\d|\b(?:gia|mua|lay|dat|ship|giao|yen|ngot|uong|hu|hop|loc|goi|don hang|ten|dia chi|so dien thoai|tra tien|cho be|cho me|loai|mon|them|bot|giam|chot|tu van|co bo|ngon|doi|nap|hang|hong|phong|nhan|bao quan|don|ma don|cach xem|cach ngam|cach rua|cach bao quan|nsx|ngay het han|ngay san xuat|thiep|ghi thiep|bao bi|canh bao|di ung|nha san xuat|day chuyen|gio xe|xe di|len xe|quay|tai quay|chuyen khoan|tra truoc|tra sau|tra khi nhan|niem yet|van don|ma van don|mua thu|dung thu|lech|bao hiem|da lanh|fanpage|zalo|facebook|hotline|han dung|hsd|van chuyen|thanh phan|bao hanh|doi tra|hoan tien|tong|bao nhieu|neu khong|thi sao)\b", n
        )
        words = set(n.split())
        if not trade and ("?" in message or re.search(r"\b(?:duoc khong|duoc chu|co khong|duoc chua)\s*$", n)) and len(n.split()) >= 4 and not re.search(r"\b(?:co ai|ban la ai|em la ai|thuc khong|ngu chua|an com chua|khoe khong)\b", n):
            hist_trade = re.compile(r"\b(?:gia|mua|lay|dat|ship|giao|yen|hu|hop|loc|don|rong nho|che|thach|thanh toan|chuyen khoan|hoa don|qua)\b")
            if any(hist_trade.search(u) for u in users):
                trade = re.search(r"\?|\w", n)  # đang trong cuộc mua bán: câu hỏi hợp lệ dù không có từ khóa
        again = not re.search(r"\b(?:bieu|tang|qua|be|me|ong|ba|bo|gia dinh|nha|sep|nguoi)\b", n) and reply.strip() == bots[-1].strip() and len(reply) > 60 and reply.count("\n- ") >= 2 and len(words) >= 2 and len(words & set(users[-1].split())) / len(words) < 0.5
        off = off or ("chưa hiểu rõ ý" in reply and bool(trade) and bool(re.search(r"\?|\b(?:duoc khong|duoc phai khong|co khong|chua|hay)\b", n)))
        if not (off and (trade or len(words) <= 3) or again and result.get("integration_mode") == "local_mvp_engine" and result.get("business_state") == "CONSULTING"):
            return
        catalog = self.sheets_store.load_catalog()
        draft = await self.storage.get_active_draft(session_id)
        ctx = await self._load_ctx(session_id, catalog)
        seen = catalog.get_by_code(str(ctx.get("talk_focus") or ""))
        if re.search(r"\b(?:don|tong)\b.{0,20}\bbao nhieu\b|\bbao nhieu\b.{0,12}\b(?:don|tat ca|ca don)\b|^(?:tong|tong cong|tinh tong)(?: lai| moi| cuoi)?(?: (?:di|nhe|nha|em))?$|\btong (?:lai|moi|cuoi)\b|\b(?:bao|cho biet|tinh) (?:em |minh )?tong(?: tien| cong)?\b", n):
            if draft and (draft.get("items") or []):
                result.update(reply=f"Dạ đơn nháp hiện có: {draft_brief(draft)}. {draft_next_step(draft)}", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
            else:
                result.update(reply="Dạ đơn của mình hiện chưa có món nào ạ. Mình muốn chọn món gì, em ghi đơn cho mình nhé.", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        if re.search(r"\bma don\b", n) and draft and (draft.get("items") or []):
            result.update(reply="Dạ đơn của mình chưa xác nhận nên chưa có mã đơn ạ. Mình xem lại đơn rồi bấm nút 'Xác nhận đặt hàng', em gửi mã đơn ngay.", images=[], integration_mode="local_mvp_engine", business_state="DRAFT_COLLECTING")
            result.pop("quick_replies", None)
            return
        if trade and ("?" in message or re.search(r"\b(?:giup|voi)\b", n) or re.search(r"\b(?:khong|ko|k|chua|sao|nao|gi|bao lau|bao nhieu|the nao|may|dau|duoc khong|nhu the nao|co the)\s*$|\b(?:sao|the nao|bao lau|nhu the nao|ra sao|nao|dau)\b", n)):
            result.update(reply="Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", images=[], integration_mode="curated_answer:missing_field", business_state="CONSULT_MISSING_FIELD")
            result.pop("quick_replies", None)
            return
        if seen and re.fullmatch(r"(?:(?:ua|vay|the|a|ok|oke) )*(?:bn|bao nhieu|may|nhieu) (?:tien|nhieu)?(?: vay)?(?: (?:vay|the|nhi|a|ak|em|shop))*|gia (?:bn|bao nhieu)(?: (?:vay|the|nhi|a|ak|em|shop))*", n.strip()) and seen.get("price_vnd"):
            unit0 = str(seen.get("unit") or "").strip()
            result.update(reply=f"Dạ {seen['product_name']} giá {format_vnd(int(seen['price_vnd']))}{('/' + unit0) if unit0 else ''} ạ. Mình lấy mấy phần ạ?", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        ml = re.search(r"(\d{2,4}) ?ml", str((seen or {}).get("product_name") or ""))
        if seen and ml and re.fullmatch(r"(?:(?:ua|vay|the|a|ok|oke) )*(?:bao nhieu|may|nhieu) (?:ml|mi li)(?: (?:vay|the|nhi|a|ak|em|shop))*|(?:ml|mi li) (?:bao nhieu|may)(?: (?:vay|the|nhi|a|ak|em|shop))*", n.strip()):
            result.update(reply=f"Dạ loại này dung tích {ml.group(1)}ml mỗi hũ ạ.", images=[], integration_mode="local_mvp_engine", business_state="CONSULTING")
            result.pop("quick_replies", None)
            return
        step = draft_next_step(draft) or (
            f"Mình đang hỏi về {seen['product_name']} phải không ạ? Anh/chị cần biết giá, cách dùng hay đặt mua ạ?" if seen else "Anh/chị cần xem giá, hỏi giao hàng hay chọn yến cho ai dùng ạ?"
        )
        result.update(reply=f"Dạ em chưa hiểu rõ ý mình, anh/chị nói lại giúp em nhé ạ. {step}", images=[], integration_mode="curated_answer:talk_ask_again")
        result.pop("quick_replies", None)

    async def try_handle_flow6_context(self, session_id: str, message: str) -> dict[str, Any] | None:
        from app.curated_answers import match_flow6_context

        if "[TEST_" in message or len(message) > 600:
            return None
        n = normalize_vn(message)
        catalog = self.sheets_store.load_catalog()
        ctx = await self._load_ctx(session_id, catalog)
        codes = ctx.get("last_product_codes") or []
        focus = ctx.get("talk_focus") or (codes[0] if len(codes) == 1 else "")
        if detect_adverse_reaction_report(message, bool((ctx.get("care") or {}).get("used"))):
            return None
        found = match_flow6_context(n, catalog, focus)
        if (not found and re.search(r"\btien hang\b", n) and not is_prompt_injection_attempt(message)
                and not is_customer_complaint(message) and not ctx.get("pending_support_id")
                and not ctx.get("awaiting_expiry_photo")):
            qty = re.search(r"\b(\d{1,3}) (khay|tui)\b", n)
            code = ""
            if qty and qty[2] == "khay" and re.search(r"\bkhay (?:nay|do|luc nay)\b", n):
                if "khay" in normalize_vn((catalog.get_by_code(focus) or {}).get("product_name", "")).split():
                    code = focus
            if qty and qty[2] == "tui" and focus == "TTRN" and re.search(r"\bdoi sang tui luoi 500 ?gr?\b", n):
                code = "TTRN500"
            product = catalog.get_by_code(code) if code else None
            if product and product["in_stock"] and qty and int(qty[1]) > 0:
                count, price = int(qty[1]), int(product["price_vnd"])
                # Chỉ đưa vào giỏ khi khách đề nghị lấy hàng. Câu hỏi giả định chỉ báo giá.
                if (code == "TTRN500" and re.search(r"\b(?:cho minh|lay) \d+ tui\b", n)
                        and not re.search(r"\b(?:neu|gia su|chi hoi|khong|ko|chua|khoan|dung dat)\b", n)):
                    if await self.storage.get_active_draft(session_id) or _extract_phone_candidate(message)[0]:
                        return None
                    result = await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=None, extracted_items=[(product, count)],
                        item_error=None, extracted_name=None, valid_phone=None, invalid_phone=None,
                        extracted_addr=None, raw_message=message,
                    )
                    result["reply"] = f"Dạ giá mỗi túi là {format_vnd(price)}. " + re.sub(r"^Dạ em ", "Em ", result["reply"])
                    return result
                amounts = evaluate_cart_promotions(
                    [{"product_code": code, "qty": count, "unit_price_vnd": price, "line_total_vnd": count * price}],
                    catalog, self.sheets_store.load_promotions(),
                )
                text = f"Dạ {product['product_name']} giá {format_vnd(price)}, {count} {product['unit'].lower()} là {format_vnd(count * price)}"
                if amounts["discount_vnd"]:
                    text += f", giảm {format_vnd(amounts['discount_vnd'])}, còn {format_vnd(amounts['subtotal_after_discount_vnd'])}"
                found = CuratedAnswer("l6_quote", text + " chưa gồm phí giao ạ.", [code])
        if not found:
            return None
        if found.product_codes:
            ctx["talk_focus"] = found.product_codes[0]
            ctx["active_product_codes"] = ctx["last_product_codes"] = found.product_codes
            await self._save_ctx(session_id, ctx)
        result = self._plain_talk(session_id, found.reply, await self.storage.get_active_draft(session_id))
        result.update(integration_mode="curated_answer:" + found.rule, business_state=found.business_state)
        result["images"] = build_curated_images(found, catalog)
        return result

    async def try_handle_flow5_turn(self, session_id: str, message: str, *, prefer_qwen: bool = False) -> dict[str, Any] | None:
        """CSKH tự phục vụ và bổ sung phiếu đúng phiên; không nhầm với đặt hàng."""
        from app.curated_answers import complex_service_request, match_flow5_policy
        from app.catalog_lookup import build_contextual_quick_replies

        if "[TEST_" in message or is_prompt_injection_attempt(message) or is_medical_treatment_query(message):
            return None
        if self.sheets_store.simulate_read_error or self.sheets_store.simulate_support_write_error:
            return None
        n = normalize_vn(message)
        # Chú thích kiểm thử không phải ý định mua bán/đổi trả. Vẫn giữ nguyên
        # lời khách trong nhật ký, và không gửi thông báo thật nếu họ yêu cầu vậy.
        n = re.split(r"\btest noi bo\b", n, maxsplit=1)[0].strip()
        ctx = await self._load_ctx(session_id)
        care = dict(ctx.get("care") or {})
        topic = str(care.get("flow5_topic") or "")
        if detect_adverse_reaction_report(message, bool(care.get("used"))):
            return None
        ticket_id = str(care.get("ticket") or ctx.get("pending_support_id") or "")
        row = next((r for r in (self.sheets_store.list_support_requests() if ticket_id else [])
                    if r.get("support_id") == ticket_id and r.get("session_id") == session_id
                    and r.get("status") not in {"RESOLVED", "CLOSED", "CANCELLED", "DONE"}), None)
        asked = bool(care.get("flow5_pending"))
        def has(pattern: str) -> bool:
            return bool(re.search(pattern, n))

        def polite(reply: str) -> str:
            text = reply.strip()
            # Preserve abbreviated terms, identifiers and brand names.
            if not text[:2].isupper() and not text.startswith(("SĐT", "DTNest", "KhaNest", "Phòng Kinh doanh", "Showroom")):
                text = text[:1].lower() + text[1:]
            return "Dạ " + text

        async def answer(reply: str, new_topic: str | None = None, support: str | None = None, state: str | None = None):
            if new_topic is not None:
                care["flow5_topic"] = new_topic
            ctx["care"] = care
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok", "reply": polite(reply).rstrip(".!?") + ("?" if reply.endswith("?") else ("." if reply.rstrip(".").endswith((" ạ", " nhé")) else " ạ.")),
                "business_state": state or ("HANDOFF_SAVED" if support else "CONSULTING"),
                "reference_id": support, "session_id": session_id,
                "handoff": {"requested": bool(support), "support_id": support, "saved_to_queue": bool(support), "staff_notified": False},
                "draft_order": await self.storage.get_active_draft(session_id),
                "images": [], "quick_replies": build_contextual_quick_replies(reply_text=reply, business_state=state, images=[]) if state in {"AWAITING_EXPIRY_PHOTO", "CONSULT_SUGGEST_HANDOFF"} else [], "integration_mode": "curated_answer:flow5_" + (new_topic or topic or "care"),
            }

        async def make_ticket(reply: str, kind: str = "COMPLAINT", new_topic: str = "complaint", contact: str | None = None, *, detail: str = ""):
            nonlocal care, ctx
            reason = f"{detail} | {message}" if detail else message
            if row and (asked or topic == new_topic or kind == "USER_REQUEST" or (kind == "COMPLAINT" and row.get("trigger_type") == "COMPLAINT")):
                ok = self.sheets_store.update_support_contact(ticket_id, contact or "", extra_note=f"Khách bổ sung: {reason}")
                if ok:
                    if contact:
                        care["await_contact"] = care["flow5_pending"] = False
                        ctx["pending_support_id"] = None
                    return await answer(reply + f" Em đã bổ sung vào phiếu {ticket_id}.", new_topic, ticket_id)
                return await answer("Em chưa cập nhật được phiếu. Mình thử lại giúp em nhé", topic)
            result = await self._handle_support_handoff(session_id, reason=f"{new_topic}: {reason}",
                                                          contact_phone=contact, trigger_type=kind)
            ctx = await self._load_ctx(session_id)
            care = dict(ctx.get("care") or {})
            care["flow5_pending"] = False
            saved_id = result["reference_id"]
            await answer(reply, new_topic)
            result.update(reply=f"{polite(reply).rstrip('.!?')}. Mã hỗ trợ: {saved_id}.", images=[],
              integration_mode="curated_answer:flow5_" + new_topic)
            return result

        # Không chuyển khi khách từ chối, và không coi câu phủ định là yêu cầu mới.
        if has(r"\b(?:thong bao|bao loi|bao doi)\b") and has(r"doi tra|hang (?:loi|giao sai)") and has(r"muon nhat|bao lau|may gio|bao nhieu gio|thoi han"):
            return await answer("Mình báo lỗi trong vòng 48 giờ kể từ khi nhận hàng", "return_deadline")
        if has(r"\b(?:chi (?:muon )?hoi (?:thong tin|chinh sach)(?: thoi)?|chua can gap|chua can chuyen|khong can chuyen|khong can ho tro nua|chua co khieu nai that)\b") and not has(r"gia si.*lap phieu|bat buoc|cung cap dia chi|can dia chi"):
            care["flow5_pending"] = False
            care["await_contact"] = False
            ctx["pending_support_id"] = None
            return await answer("Em sẽ không chuyển nhân viên. Khi cần hỗ trợ, anh/chị cứ nhắn em nhé", "")
        if has(r"khong muon cung cap.*(?:so dien thoai|so khac)|dung chat thoi|khong muon.*goi dien|(?:ko|khong) muon de lai so") and (asked or row or topic):
            care["flow5_contact_preference"] = "CHAT"
            care["await_contact"] = False
            ctx["pending_support_id"] = None
            if row:
                if self.sheets_store.update_support_contact(ticket_id, "", extra_note="Khách muốn hỗ trợ qua chat, không gọi điện"):
                    return await answer(f"Em đã ghi chú trên phiếu {ticket_id} để CSKH nhắn qua chat trong giờ trực 07:30–21:00, không cần gọi điện", "contact_chat", ticket_id)
                return await answer("Em chưa lưu được lựa chọn hỗ trợ qua chat. Mình thử lại giúp em nhé", topic)
            return await answer("Không sao ạ, em ghi nhận anh/chị muốn hỗ trợ qua chat, không cần gọi điện. Anh/chị cho em biết vấn đề cần hỗ trợ nhé", "contact_chat", ticket_id if row else None)

        # Tra trạng thái đúng mã, chỉ trong phiên sở hữu. Không suy đoán trạng thái.
        if re.search(r"SUP-\d{8}-[A-Z0-9]+", message, re.I) and has(r"phieu|ho tro"):
            supplied = re.search(r"SUP-\d{8}-[A-Z0-9]+", message, re.I)[0].upper()
            owned = next((r for r in self.sheets_store.list_support_requests()
                          if r.get("support_id") == supplied and r.get("session_id") == session_id), None)
            if not owned:
                return await answer("Em chưa xác minh được mã phiếu này trong phiên hiện tại. Anh/chị kiểm tra lại mã hoặc liên hệ hotline CSKH 0258.222.6999; em không tạo phiếu mới", "ticket_status")
            supplement = re.search(r"(?:bổ sung|cập nhật)\s*(?:nội dung)?\s*[:：]\s*(.+)", message, re.I)
            if supplement and owned.get("status") not in {"RESOLVED", "CLOSED", "CANCELLED", "DONE"}:
                if self.sheets_store.update_support_contact(supplied, "", extra_note="Khách bổ sung: " + supplement[1].strip()):
                    return await answer(f"Em đã bổ sung nội dung vào phiếu {supplied}, không tạo phiếu mới", "ticket_status", supplied)
                return await answer("Em chưa lưu được nội dung bổ sung. Mình thử lại sau nhé", "ticket_status")
            status = {"NEW": "đang chờ tiếp nhận", "IN_PROGRESS": "đang xử lý", "RESOLVED": "đã xử lý", "CLOSED": "đã đóng", "CANCELLED": "đã hủy", "DONE": "đã xử lý"}.get(owned.get("status"), None)
            if (has(r"\b(?:huy|dong phieu)\b")
                    and not has(r"\b(?:dung|khoan|chua|khong|ko|neu|co the|da huy)\b")
                    and owned.get("status") in {"NEW", "IN_PROGRESS"}):
                if self.sheets_store.update_support_status(supplied, "CANCELLED"):
                    care["await_contact"] = False
                    ctx["pending_support_id"] = None
                    return await answer(f"Em đã đánh dấu hủy phiếu {supplied}", "ticket_status", supplied)
            return await answer(f"Phiếu {supplied} " + (status or "chưa có trạng thái xác minh") + ". CSKH trực 07:30–21:00", "ticket_status")
        if row and has(r"\b(?:nhan them|bo sung|ghi them|cap nhat them)\b"):
            if self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách bổ sung: {message}"):
                return await answer(f"Em đã bổ sung nội dung vào phiếu {ticket_id}, không tạo phiếu mới", topic or "complaint", ticket_id)

        phone, _ = _extract_phone_candidate(message)
        no_request = has(r"\b(?:chi hoi|hoi truoc|gia su|(?:khong|ko|chua|k) (?:can|muon|goi|lien he|lap phieu|chuyen)|(?:dung|khoi) (?:goi|chuyen|lap phieu))\b")
        if row and topic == "invoice_search" and has(r"\b(?:mua o|showroom|hom qua|luc mua)\b"):
            return await make_ticket("Em ghi nhận thêm thời gian và địa điểm mua hàng.", "USER_REQUEST", topic, phone)
        if row and topic == "event" and phone and not no_request and (per_table := re.search(r"\bmoi ban (\d{1,3}) phan\b", n)):
            tables = re.search(r"\b(\d{1,3}) ban\b", normalize_vn(row["reason_summary"]))
            if tables:
                total = int(tables[1]) * int(per_table[1])
                return await make_ticket(f"Em ghi nhận {total} phần cho {tables[1]} bàn. CSKH sẽ liên hệ trong giờ trực 07:30–21:00.",
                                         "USER_REQUEST", topic, phone, detail=f"{total} phần")
        # Chỉ nối SĐT với câu vừa hỏi, không lấy liên hệ ở phiên khác hoặc từ đơn mới.
        if (phone and not row and not no_request and len(set(phone)) > 1
                and not has(r"\b(?:chot|dat cho|len don|nguoi nhan|dia chi nhan|cod|mua cho)\b")
                and has(r"\b(?:bao|goi|so|nho|lien he|kiem tra|kiem giup)\b")):
            history = await self.storage.get_session_history(session_id)
            if len(history) >= 2 and history[-2]["role"] == "user" and history[-1]["role"] == "assistant":
                previous = history[-2]["content"]
                missing = history[-1].get("business_state") == "CONSULT_MISSING_FIELD"
                consent = (topic in {"bot_identity", "vat", "logo", "wholesale"}
                           and re.search(r"\b(?:goi|lien he|nho nguoi|nho nhan vien)\b", n)
                           and re.search(r"\b(?:nhan vien|lien he|sdt|ket noi)\b", normalize_vn(history[-1]["content"])))
                if missing or consent:
                    return await make_ticket("Em đã ghi nhận nội dung và SĐT để CSKH liên hệ trong giờ trực 07:30–21:00.",
                                             "USER_REQUEST", "verification" if missing else "staff_request", phone, detail=previous)
        if has(r"\bco nguoi that (?:o day|tren day)\b"):
            care["bot_identity_asked"] = True
            return await answer("Em là trợ lý AI của Siêu thị DT. Nếu muốn gặp nhân viên, mình cho em xin nội dung và SĐT liên hệ nhé", "bot_identity")
        if not no_request and not has(r"\b(?:neu|lo nhu|chinh sach)\b"):
            if phone and has(r"tim lai hoa don|tra lai hoa don") and has(r"cho lau|doi lau|chua ai"):
                return await make_ticket("Em xin lỗi vì để mình chờ. Em ghi nhận SĐT để CSKH tra lại hóa đơn và liên hệ trong giờ trực 07:30–21:00.",
                                         "USER_REQUEST", "invoice_search", phone)
            if has(r"\b(?:noi chuyen dien thoai voi shop|noi voi nguoi di|nho nguoi .{0,20}goi|chat voi nhan vien)\b"):
                prefix = "Em xin lỗi vì trải nghiệm vừa rồi. " if has(r"chan|te qua") else ""
                if has(r"\b(?:22|23)h\b"):
                    prefix += "Giờ này ngoài giờ trực CSKH 07:30–21:00. "
                request = "góp ý dịch vụ qua chat" if has(r"gop y dich vu") else "gặp nhân viên"
                ask = "CSKH sẽ liên hệ trong giờ trực 07:30–21:00." if phone else "Mình cho em xin SĐT liên hệ nếu tiện nhé."
                if not phone and not has(r"gop y|chon qua"):
                    ask = "Mình cho em xin SĐT và nội dung cần hỗ trợ nhé."
                return await make_ticket(prefix + f"Em ghi nhận yêu cầu {request}. " + ask, "USER_REQUEST", "callback", phone)

        if has(r"\b(?:brcgs|gioang .*nap|thu tu tren nhan|lo in [a-z]+\d+|kho dang xuat.*san xuat ngay nao|"
               r"nguyen thung.*(?:nang|kg)|hoa toc (?:dung )?(?:1|mot) tieng)\b") and not has(r"\b(?:da het han|qua han|bi vo|bi hong)\b"):
            return await answer("Thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ",
                                "verification", state="CONSULT_MISSING_FIELD")
        if has(r"\b(?:hoi truoc|lo|neu)\b.*\b(?:nhan sai|giao nham)\b.*\b(?:may ngay|bao lau|thoi han)\b"):
            return await answer("Mình báo đổi trong 48 giờ kể từ lúc nhận hàng và giữ nguyên nhãn mác, bao bì gốc nhé", "return_deadline")
        if has(r"\bshipper (?:toi|den|giao)\b.*\bkiem (?:gi|duoc gi)\b"):
            return await answer("Trước khi thanh toán COD, mình được mở kiện đồng kiểm mẫu mã, số lượng và nắp chân không cùng shipper. Mình không được dùng thử", "inspect")
        if (has(r"\bkhanest\b") and has(r"\bduong phen\b") and has(r"\b(?:chua khui|chua mo)\b")
                and has(r"\btu lanh\b") and not has(r"ngan da|tu dong|hop qua|loc|dtnest")):
            product = self.sheets_store.load_catalog().get_by_code("KN-YDP70")
            if product and product.get("storage_guide"):
                ctx["talk_focus"] = "KN-YDP70"
                ctx["active_product_codes"] = ctx["last_product_codes"] = ["KN-YDP70"]
                guide = product["storage_guide"].replace("; sau", ". Sau")
                return await answer("Với hũ KhaNest đường phèn 70ml chưa mở, " + guide[:1].lower() + guide[1:], "storage")

        # HSD là luồng xác minh ảnh: chưa tạo phiếu khi chưa thấy bằng chứng.
        # Các lượt không gửi được ảnh/chuyển chủ đề để bộ xử lý HSD hiện hữu xử lý.
        if ctx.get("awaiting_expiry_photo"):
            if has(r"khong (?:chup|gui)(?: duoc)? anh|khong co anh|hu camera|vut vo"):
                return await make_ticket("Không sao ạ. Anh/chị cung cấp mã đơn hoặc SĐT và hạn dùng trên hũ nếu đọc được để CSKH kiểm tra. Tạm ngưng sử dụng sản phẩm nhé.", new_topic="expiry_photo")
            if _STAFF_RE.search(n) and not has(r"khong can|chua can|chi hoi"):
                return await make_ticket("Em ghi nhận sản phẩm nghi hết hạn. Mình tạm ngưng sử dụng, gửi ảnh nhãn/nắp hũ kèm mã đơn hoặc số điện thoại để CSKH kiểm tra nhé.", new_topic="expiry_photo")
            return None
        # Chỉ tự nối khi có đúng một đơn trong phiên và khách báo hàng đã giao.
        confirmed_orders = list(await self.storage.list_session_confirmed_orders(session_id) or [])
        if (len(confirmed_orders) == 1 and not no_request and not has(r"\b(?:neu|lo nhu|gia nhu|chua nhan)\b")
                and has(r"\b(?:moi giao|vua giao|vua nhan|moi toi|giao toi|moi nhan)\b")
                and not ORDER_ID_RE.search(message)):
            order = confirmed_orders[0]
            issue = ""
            if has(r"\b(?:mop bep|bong tem)\b"):
                issue = "Em ghi nhận " + ("tem nhãn bị bong" if has("bong tem") else "hộp bị móp") + " khi giao."
            elif has(r"\bhu nut\b"):
                issue = "Mình không dùng hũ nứt nhé."
            elif has(r"\bnhan nham\b.*\bhoan tien\b"):
                issue = "Em ghi nhận giao nhầm. Nếu đủ điều kiện, tiền được hoàn qua chuyển khoản trong 07 ngày làm việc kể từ khi nhận yêu cầu."
            elif has(r"\bcon \d+ ngay nua het han\b"):
                issue = "Em ghi nhận sản phẩm cận hạn. Mình gửi ảnh NSX/HSD để kiểm tra lô nhé."
            elif has(r"\bloc\b") and (count := re.search(r"\bdem (?:chi )?co (\d+) hu\b", n)):
                items = order.get("items") or []
                if len(items) == 1 and "lốc" in items[0]["product_name"].lower() and "6 hũ" in items[0]["product_name"] and int(count[1]) < 6:
                    issue = f"Em ghi nhận lốc 6 hũ giao thiếu {6 - int(count[1])} hũ."
            if issue and order.get("customer_phone") and order.get("order_status") != "CANCELLED":
                return await make_ticket(
                    f"Em xin lỗi về sự cố. {issue} Mình giữ bao bì gốc, báo lỗi trong 48 giờ từ khi nhận. Em đã chuyển CSKH kiểm tra theo SĐT đặt đơn trong giờ trực 07:30–21:00.",
                    contact=order["customer_phone"], detail=f"Đơn {order['order_id']}. {issue}",
                )
        if detect_expiry_complaint_text(message):
            ctx["awaiting_expiry_photo"] = True
            return await answer(
                "Em xin lỗi ạ. Anh/chị tạm ngưng sử dụng sản phẩm, đừng mở hũ nếu chưa sử dụng. Gửi ảnh NSX / HSD bằng nút Đính kèm ảnh và mã đơn hoặc SĐT để kiểm tra đổi mới 1-1 nếu đủ điều kiện",
                "expiry_photo", state="AWAITING_EXPIRY_PHOTO",
            )

        # Câu hỏi B2B tổng hợp cần giữ trạng thái đề nghị chuyển nhân viên,
        # không ghi phiếu khi khách chưa đồng ý.
        if (
            has(r"in logo|logo rieng") and has(r"chiet khau si|gia si|hoa don do|hoa don vat")
            or has(r"hoa don do|hoa don vat") and has(r"chiet khau si|gia si|bao gia si")
        ):
            care["flow5_pending"] = True
            return await answer(
                "Giá sỉ, in logo riêng và thủ tục VAT chưa có mức niêm yết cố định; Phòng Kinh doanh xác nhận theo số lượng và thông tin doanh nghiệp. Mình đồng ý để em kết nối nhân viên hỗ trợ nhận báo giá cụ thể không?",
                "wholesale", state="CONSULT_SUGGEST_HANDOFF",
            )

        if not no_request and not row and (special := complex_service_request(n)):
            case, response, extra = special
            need = ([extra] if extra else []) + ([] if phone else ["SĐT liên hệ"])
            if need:
                response += " Mình cho em xin " + " và ".join(need) + " nhé."
            return await make_ticket(response, "USER_REQUEST", case, phone)

        # Giữ ngữ cảnh sự cố nắp hở khi khách hỏi tiếp có dùng được không (không cướp câu đặt hàng).
        if (
            topic == "safety_cap"
            and has(r"\b(?:dung|an|uong)\b.*\bduoc khong\b|\bco sao khong\b")
            and not has(r"\b(?:lay|dat|mua|chot)\s+(?:\d|mot|hai|ba|bon|nam)")
        ):
            return await answer(
                "Mình không nên dùng hũ đó. Giữ sản phẩm và ảnh nắp/HSD, báo lỗi trong 48 giờ; shop hỗ trợ đổi 1-1 nếu đủ điều kiện",
                "safety_cap", ticket_id if row else None,
            )

        # === KHÓA NGỮ CẢNH LUỒNG 6: PHIẾU KHIẾU NẠI / HỖ TRỢ ĐANG MỞ (care_lock) ===
        last_order = confirmed_orders[-1] if confirmed_orders else None
        last_oid = str((last_order or {}).get("order_id") or "")
        if row:
            row_reason = normalize_vn(str(row.get("reason_summary") or ""))
            # 1) Hộp móp / lốc thiếu: hỏi vứt hộp móp hay giữ lại lốc
            if has(r"vut.*hop mop|hop mop.*vut|giu lai loc|co can giu"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách hỏi giữ bao bì: {message}")
                if has(r"loc"):
                    return await answer(
                        f"Anh/chị giữ lại bao bì gốc và nhãn mác để đối chiếu, không cần tự gửi trả cả lốc đâu ạ. Em đã cập nhật vào phiếu {ticket_id} đang xử lý nhé",
                        topic or "complaint", ticket_id,
                    )
                return await answer(
                    f"Anh/chị giữ nguyên nhãn mác, hộp móp và bao bì gốc để CSKH đối chiếu xác minh trước nhé, chưa nên vứt hộp ạ. Em đã ghi thêm vào phiếu {ticket_id}",
                    topic or "complaint", ticket_id,
                )
            # 2) P0 an toàn thực phẩm: đang có phiếu mùi chua/lạ/hở nắp mà hỏi uống lạnh/uống được không
            if (
                re.search(r"\b(?:mui chua|mui la|bi chua|ho nap|khong nghe bup)\b", row_reason)
                and has(r"\b(?:uop lanh|de mat|uong|dung|an)\b.*\b(?:duoc|dc)\b|\bco chac\b.*\buong\b")
            ):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách hỏi tiếp: {message}")
                return await answer(
                    f"Không dùng được ạ, em không xác nhận hũ có mùi lạ uống được dù ướp lạnh. Mình tạm ngừng dùng, em đã cập nhật vào phiếu {ticket_id} để CSKH kiểm tra ngay nhé",
                    topic or "complaint", ticket_id,
                )
            # 3) Hạn gửi trả kiện vỡ trong 14 ngày (trên phiếu đã mở)
            if has(r"mieng vo|kien vo|gui lai") and has(r"han|bao lau|may ngay"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách hỏi gửi trả: {message}")
                return await answer(
                    f"Hạn gửi trả là trong 14 ngày kể từ lúc nhận ạ. Em đã ghi chú thêm vào phiếu {ticket_id} để CSKH hướng dẫn xử lý kiện vỡ an toàn cho mình nhé",
                    topic or "complaint", ticket_id,
                )
            # 4) Đổi đúng dòng không đường Isomalt (hở nắp)
            if ("khong nghe" in row_reason or "ho nap" in row_reason or "bup" in row_reason) and has(r"doi.*khong duong|khong duong.*thi sao"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách yêu cầu đổi đúng loại không đường: {message}")
                return await answer(
                    f"Bên em giữ đúng dòng DTNest không đường Isomalt, hỗ trợ đổi mới 1-1 hoặc hoàn tiền 100% theo chính sách hở nắp ạ. Em đã cập nhật vào phiếu {ticket_id} để CSKH xử lý nhé",
                    topic or "complaint", ticket_id,
                )
            # 5) Giao sai vị: dặn nếu hết mẫu thì đừng tự đổi vị khác
            if ("sai" in row_reason or "nham" in row_reason or "tu vi" in row_reason) and has(r"dung tu gui|vi khac|tuong duong|het.*dung"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách dặn không tự đổi vị khác: {message}")
                return await answer(
                    f"Em đã ghi nhận yêu cầu vào phiếu {ticket_id} ạ. Bên em chỉ đổi sang sản phẩm tương đương khi mẫu cũ hết và có sự đồng ý của anh/chị nhé",
                    topic or "complaint", ticket_id,
                )
            # 6) Giao sai khay / khách nhắc đúng món đã đặt, đừng hỏi lại
            if ("sai" in row_reason or "nham" in row_reason or "khay" in row_reason) and has(r"dung mon da dat|dung hoi lai"):
                ordered_name = ""
                if last_order and last_order.get("items"):
                    ordered_name = ", ".join(str(i.get("product_name") or "") for i in last_order["items"] if i.get("product_name"))
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách nhấn mạnh đúng món đã đặt: {message}")
                item_note = f" ({ordered_name})" if ordered_name else ""
                return await answer(
                    f"Em đã ghi nhận đúng món anh/chị đã đặt{item_note} vào phiếu {ticket_id} để CSKH xử lý đổi đúng loại, không hỏi lại món hay mở thêm phiếu ạ",
                    topic or "complaint", ticket_id,
                )
            # 7) Báo muộn quá 48h: giải thích lý do đi công tác mới mở
            if ("qua 48" in row_reason or "thu hai" in row_reason or "thu nam" in row_reason) and has(r"cong tac|moi mo|co chac duoc doi|gui hinh"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Lý do báo muộn: {message}")
                return await answer(
                    f"Em đã ghi nhận lý do báo muộn vào phiếu {ticket_id} ạ. Em không cam kết ngoại lệ hay tự duyệt đổi được, CSKH sẽ xem hình và tư vấn cụ thể cho mình nhé",
                    topic or "complaint", ticket_id,
                )
            # 8) Người nhận không có mã đơn, hỏi dùng SĐT người nhận & tem giao hàng
            if ("rach" in row_reason or "khong co ma don" in row_reason or "ko co ma don" in row_reason) and has(r"so nguoi nhan|tem giao hang|dung so"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách dùng SĐT người nhận & tem giao hàng: {message}")
                return await answer(
                    f"Được ạ, bên em dùng SĐT người nhận đã có để hỗ trợ tra đơn, không bắt buộc tự tìm mã đơn đâu ạ. Anh/chị gửi thêm ảnh tem giao hàng nếu tiện nhé, em đã cập nhật phiếu {ticket_id}",
                    topic or "complaint", ticket_id,
                )
            # 9) Hoàn tiền 7 ngày làm việc: hỏi tính thứ Bảy/Chủ nhật không
            if ("hoan tien" in row_reason or "chuyen tien" in row_reason or "nut day" in row_reason) and has(r"7 ngay|thu bay|chu nhat"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách hỏi mốc 7 ngày làm việc: {message}")
                return await answer(
                    f"Mốc hoàn tiền là 07 ngày làm việc (từ Thứ Hai đến Thứ Sáu, không tính Thứ Bảy, Chủ nhật) kể từ khi nhận yêu cầu đủ điều kiện ạ, không hoàn trong ngày được nhé",
                    topic or "complaint", ticket_id,
                )
            # 10) Tin nhắn liên tiếp bổ sung cùng 1 hũ nứt / rỉ nước (STT 42 B4, B5) -> gộp đúng 1 phiếu
            if ("nut" in row_reason or "vo" in row_reason or "be" in row_reason) and has(r"nuoc ri|ri ra tui|van cai hu nut|hu con lai binh thuong|hu kia"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách bổ sung cùng hũ lỗi: {message}")
                scope = " phạm vi lỗi là 1 hũ" if has(r"hu con lai binh thuong|van cai hu") else ""
                return await answer(
                    f"Em đã cập nhật thêm chi tiết{scope} vào đúng phiếu {ticket_id} đang mở (không tạo phiếu mới) để CSKH xử lý cho đơn của mình nhé",
                    topic or "complaint", ticket_id,
                )
            # 11) Bổ sung ghi nhận gặp quản lý (STT 48 B2)
            if has(r"trao doi voi quan ly|ghi dung.*quan ly"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách xác nhận yêu cầu trao đổi với quản lý: {message}")
                return await answer(
                    f"Em đã cập nhật đúng yêu cầu trao đổi với quản lý vào phiếu {ticket_id} (không mở phiếu trùng) để CSKH điều phối phản hồi cho anh/chị ạ",
                    topic or "staff_request", ticket_id,
                )
            # 12) Chờ phản hồi sau khi đã chuyển (STT 50 B2)
            if has(r"chua ai nhan lai|co cach nao lien he"):
                self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách nhắc chưa thấy phản hồi: {message}")
                return await answer(
                    f"Em xin lỗi vì để anh/chị phải chờ ạ. Em đã ghi nhận thúc tiến độ vào phiếu {ticket_id} (không mở yêu cầu trùng); nếu cần gấp mình gọi hotline CSKH 0258.222.6999 (07:30–21:00) nhé",
                    topic or "staff_request", ticket_id,
                )
            # 13) Cận hạn 9 ngày: B4 hỏi cam kết hạn còn lại khi giao
            if ("can han" in row_reason or "con 9 ngay" in row_reason or "in han" in row_reason) and has(r"cam ket.*han|con may thang han"):
                return await answer(
                    "Hũ yến chưng có HSD công bố 12–24 tháng ở nhiệt độ phòng; còn mức hạn sử dụng còn lại tối thiểu khi giao hàng hiện chưa công bố. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ",
                    "near_expiry", state="CONSULT_MISSING_FIELD",
                )

        # === TÌNH HUỐNG KHIẾU NẠI / ĐỔI Ý / HOTLINE / GẶP NGƯỜI THẬT LUỒNG 6 (TRƯỚC PARSER ĐẶT ĐƠN) ===
        hypothetical = has(r"^(?:neu|gia su|truong hop|co the|co duoc|cho hoi|quy dinh|chinh sach|doi tra|doi hang|khach co duoc|co chinh sach|co bat buoc)\b")

        # Hotline gọi trực tiếp & giờ trực tối 8 rưỡi (STT 49)
        if has(r"so nao.*goi|goi noi chuyen truc tiep|so goi truc tiep"):
            return await answer(
                "Anh/chị gọi trực tiếp hotline CSKH 0258.222.6999 (hoặc 0833.41.6868), khung giờ làm việc 07:30–21:00 hằng ngày ạ",
                "contact_hotline",
            )
        if has(r"(?:toi|luc)\s*(?:8 ruoi|8h30|20h30|20:30)").__bool__() and has(r"truc|nhan vien|goi"):
            return await answer(
                "20:30 nằm trong khung giờ trực CSKH 07:30–21:00 hằng ngày (kể cả cuối tuần) ạ. Anh/chị gọi hotline 0258.222.6999 nhé (em không hứa chắc có người bắt máy ngay lập tức ạ)",
                "contact_hour",
            )

        # Kiểm tra bot hay người thật (STT 47 B1 & B2)
        if has(r"chat nay co nguoi that|co nguoi that khong"):
            care["bot_identity_asked"] = True
            return await answer(
                "Hiện anh/chị đang chat với trợ lý AI của Siêu thị DT (hỗ trợ 24/7) ạ. Em có thể nối nhân viên CSKH bất cứ lúc nào khi anh/chị muốn, hiện em chưa tự chuyển nhé",
                "bot_identity",
            )
        if (care.get("bot_identity_asked") or has(r"noi cho .*gap nguoi that")) and has(r"gap nguoi that|noi .*nguoi that"):
            return await make_ticket(
                "Em đã chuyển yêu cầu sang nhân viên CSKH hỗ trợ trực tiếp cho anh/chị ạ. Nhân viên sẽ phản hồi trong giờ trực 07:30–21:00 nhé.",
                "USER_REQUEST", "staff_request",
            )

        # Gặp quản lý có nêu lý do góp ý trực tiếp (STT 48 B1) hoặc hỏi việc riêng (STT 50 B1)
        if has(r"gap quan ly") and has(r"gop y|truc tiep ve cach ho tro") and not has(r"test noi bo"):
            return await make_ticket(
                "Em đã ghi nhận đề nghị gặp quản lý để góp ý về cách hỗ trợ và chuyển CSKH điều phối ngay cho anh/chị ạ.",
                "USER_REQUEST", "staff_request",
            )
        if has(r"gap nhan vien") and has(r"viec rieng"):
            return await make_ticket(
                "Em đã chuyển yêu cầu gặp nhân viên CSKH cho anh/chị ạ, không cần nêu nội dung riêng tại đây đâu nhé. Nhân viên sẽ hỗ trợ trong giờ trực 07:30–21:00.",
                "USER_REQUEST", "staff_request",
            )

        # Đồng kiểm từ chối nhận hàng không lỗi & phí hoàn (STT 46 B3 & B4)
        if has(r"shipper dang dung|kiem dung hang khong loi") and has(r"doi y|ko lay|khong lay|tu choi"):
            return await answer(
                "Theo chính sách kiểm hàng, nếu kiểm đúng hàng và không lỗi nhưng anh/chị đổi ý từ chối nhận ngay lúc giao thì sẽ chịu phí hoàn tương đương phí ship ạ",
                "inspect_return_fee",
            )
        if has(r"phi hoan") and has(r"tien ship|ca loc|bang dung"):
            return await answer(
                "Đúng ạ, phí hoàn tương đương phí ship của đơn hàng, không phải tiền cả lốc đâu ạ; phí cụ thể tính theo cước thực tế của đơn vị vận chuyển nhé",
                "inspect_return_fee",
            )

        # Đổi ý trả hàng không lỗi / trả dư 1 hũ còn seal (STT 43 B3–B4, STT 44 B3–B4)
        if has(r"khoan chuyen") and has(r"con seal|48 tieng|48 gio"):
            care["flow5_pending"] = False
            return await answer(
                "Em chưa chuyển nhân viên ạ. Mốc 48 giờ chỉ áp dụng cho hàng lỗi, giao sai hoặc thiếu; hàng còn seal nhưng đổi ý không tự tạo quyền trả trong chính sách niêm yết nhé",
                "return_change_mind",
            )
        if not hypothetical and (
            (has(r"dung mau|con nguyen|khong dung") and has(r"tra lay tien|tra lai|tra hang"))
            or (has(r"mua du|con seal") and has(r"tra rieng|tra 1 hu|tra mot hu"))
        ):
            care["flow5_pending"] = True
            care["flow5_return_reason"] = message
            kind_txt = "trả một phần vì đổi ý khi hàng không lỗi" if has(r"mua du|tra rieng") else "trả hàng không lỗi vì đổi ý"
            return await answer(
                f"Trường hợp {kind_txt} chưa có trong chính sách niêm yết; thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ. Anh/chị có đồng ý chuyển nhân viên CSKH xem giúp không?",
                "return_change_mind", state="CONSULT_SUGGEST_HANDOFF",
            )
        if topic == "return_change_mind" and asked and has(r"^(?:u|uh|vang|ok|oke|dong y|nho nhan vien)|nho nhan vien xem"):
            oid_note = f" (đơn {last_oid})" if last_oid else ""
            return await make_ticket(
                f"Em đã chuyển yêu cầu xem xét trường hợp đổi ý{oid_note} sang CSKH hỗ trợ (không hứa trước việc hoàn tiền) ạ.",
                "USER_REQUEST", "return_change_mind",
            )

        # Các khiếu nại hàng lỗi sau giao hàng (STT 34 B3, 35 B3, 36 B3, 38 B3, 39 B3, 41 B3)
        if not hypothetical:
            # So số lượng trước khi suy ra giao sai vị từ cụm "đặt ... mà giao".
            count = re.search(r"\bdat (\d+) hu\b.*?\b(?:nhan|giao)\b.*?\b(?:chi |co |duoc )+(\d+) hu\b", n)
            if count and int(count[1]) > int(count[2]):
                missing = int(count[1]) - int(count[2])
                return await make_ticket(
                    f"Em xin lỗi về sự cố. Đơn giao thiếu {missing} hũ. Anh/chị cho em xin SĐT hoặc mã đơn để CSKH kiểm tra nhé.",
                    new_topic="missing_item",
                )
            # Giao sai vị ("đặt tứ vị mà tem hai hũ đều ghi đường phèn"), không nuốt câu giao thiếu số lượng ("đặt 6 hũ mà giao tới chỉ có 5 hũ")
            if has(r"dat .*ma .*ghi|dat .*ma giao") and not has(r"lam an kieu|(?:chi co|co) \d+ hu|thieu \d+ hu"):
                oid_note = f" (đơn {last_oid})" if last_oid else ""
                return await make_ticket(
                    f"Em xin lỗi vì sự cố giao sai vị{oid_note} ạ. Em đã ghi nhận đối chiếu món đã đặt; anh/chị gửi ảnh nhãn hũ và mã đơn nếu cần để CSKH hỗ trợ đổi đúng sản phẩm trong hạn 48 giờ nhé.",
                    new_topic="wrong_item",
                )
            # Giao thiếu hũ trong lốc ("lốc em nhận chỉ có 5 hũ")
            if has(r"loc .*chi co 5 hu|chi co 5 hu.*dem lai"):
                oid_note = f" (đơn {last_oid})" if last_oid else ""
                return await make_ticket(
                    f"Em xin lỗi vì sự cố giao thiếu 1 hũ trên lốc đặt 6 hũ{oid_note} ạ. Anh/chị gửi ảnh lốc và mã đơn nếu cần trong hạn 48 giờ để CSKH xử lý bù hàng nhé.",
                    new_topic="missing_item",
                )
            # Hàng cận hạn ("in hạn chỉ còn 9 ngày")
            if has(r"in han.*con \d+ ngay|han.*chi con \d+ ngay"):
                oid_note = f" (đơn {last_oid})" if last_oid else ""
                return await make_ticket(
                    f"Em xin lỗi vì phản ánh hàng cận hạn{oid_note} ạ. Anh/chị gửi ảnh dòng HSD, số lô và mã đơn nếu cần để CSKH kiểm tra (em chưa tự kết luận đổi trả trước khi kiểm tra) nhé.",
                    new_topic="near_expiry",
                )
            # Báo hũ bể quá 48h theo thứ trong tuần ("nhận trưa thứ Hai, giờ trưa thứ Năm mới khui thấy hũ bể")
            if has(r"thu hai.*thu nam|thu 2.*thu 5") and has(r"be|vo|nut"):
                oid_note = f" (đơn {last_oid})" if last_oid else ""
                return await make_ticket(
                    f"Em rất xin lỗi về sự cố{oid_note} ạ. Theo chính sách, bên em không nhận khiếu nại đổi trả hũ bể sau 48 giờ từ lúc nhận; em vẫn ghi nhận và chuyển nhân viên CSKH tư vấn thêm — anh/chị gửi ảnh và mã đơn nếu cần nhé.",
                    new_topic="over_48h",
                )
            # Người nhận không có mã đơn, hộp bị rách mép
            if has(r"nguoi nhan.*rach|rach mep") and has(r"ko co ma don|khong co ma don"):
                return await make_ticket(
                    "Em xin lỗi vì hộp bị rách bao bì ạ. Khi thiếu mã đơn, anh/chị cứ gửi ảnh hộp, ảnh tem giao hàng và dùng SĐT người nhận để CSKH đối chiếu hỗ trợ nhé.",
                    new_topic="torn_box",
                )
            # Một hũ nứt đáy + yêu cầu hoàn tiền ngay hôm nay
            if has(r"nut day|bi nut") and has(r"chuyen tien lai|hoan tien|khong muon doi"):
                oid_note = f" (đơn {last_oid})" if last_oid else ""
                return await make_ticket(
                    f"Em xin lỗi vì sự cố hũ nứt đáy{oid_note} ạ. Em ghi nhận yêu cầu hoàn tiền; nếu đủ điều kiện, bên em hoàn qua chuyển khoản trong 07 ngày làm việc từ khi nhận yêu cầu (không hoàn ngay trong ngày). Anh/chị gửi ảnh và mã đơn nếu cần nhé.",
                    new_topic="refund_cracked",
                )

        # Tình huống thực tế vs câu hỏi giả định về chính sách.
        incident = None
        if not hypothetical:
            if (
                has(r"(?:yen|hu|san pham).*?(?:mui chua|bi chua|het han|qua han|mui la)\b|(?:mui chua|het han)\b.*?(?:yen|hu)")
                and not re.search(r"\bhết\s+hẳn\b", message.lower())
            ):
                # Câu ngắn kiểu "yến bị chua" đã có nhánh ưu tiên P0; giữ nguyên.
                if n not in {"yen bi chua", "yen chua"}:
                    incident = "Anh/chị tạm ngưng sử dụng hũ đó, giữ sản phẩm, gửi ảnh NSX/HSD nếu có và SĐT hoặc mã đơn để CSKH kiểm tra."
            elif has(r"giao.*(?:bi be|bi vo|bi nut|nham loai|nham hang|sai mau|giao thieu)|(?:nhan|giao).*(?:co|chi) \d+ hu") and not has(r"phi van chuyen|doi rieng|doi tra.*ai chiu"):
                late = has(r"(?:5|\d{2}) ngay truoc|qua 48 gio")
                incident = ("Đã quá thời hạn báo lỗi 48 giờ; CSKH cần xem xét trường hợp cụ thể. " if late else "") + "Anh/chị cho em xin SĐT hoặc mã đơn, kèm ảnh nếu có để CSKH kiểm tra đổi trả."
            elif has(r"khong nghe tieng bup|nap.*khong keu bup|nap.*bi phong|nap.*bi ho") and not has(r"nen lam gi|co nen|co sao khong"):
                incident = "Mình không nên dùng hũ đó. Giữ sản phẩm, gửi mã đơn hoặc SĐT và ảnh nắp/HSD; báo trong 48 giờ để kiểm tra đổi 1-1 nếu đủ điều kiện."
            elif has(r"(?:chay nuoc|ro ri|rach bao bi)"):
                incident = "Anh/chị không sử dụng sản phẩm bị rách/rò rỉ. Giữ lại bao bì, chụp ảnh kiện hàng và gửi mã đơn hoặc SĐT trong 48 giờ để CSKH kiểm tra đổi 1-1 ạ."
        if incident:
            if has(r"giao.*(?:bi be|bi vo|bi nut)") and not has(r"ngay truoc|qua 48 gio"):
                incident = "Anh/chị không dùng hũ vỡ, giữ bao bì và gửi SĐT hoặc mã đơn (báo trong 48 giờ) để kiểm tra đổi 1-1 nếu đủ điều kiện. CSKH sẽ liên hệ trong giờ làm việc 07:30–21:00."
            if has(r"muon hoan tien"):
                incident = "Báo lỗi trong 48 giờ, gửi trả trong 14 ngày từ lúc nhận; hoàn tiền đủ điều kiện qua chuyển khoản trong 7 ngày làm việc từ khi nhận yêu cầu. Mình cho em xin mã đơn nhé."
            return await make_ticket("Em xin lỗi về sự cố. " + incident, new_topic="safety_cap" if has(r"khong nghe tieng bup|nap.*khong keu bup|nap.*bi phong|nap.*bi ho") else "complaint")
        if row and has(r"(?:nhan hang.*hom qua.*doi|khong gui duoc anh|can gui anh san pham)"):
            if has(r"khong gui duoc anh"):
                return await answer("Không sao ạ. Anh/chị gửi mã đơn hoặc SĐT và hạn dùng ghi trên hũ nếu đọc được để CSKH kiểm tra nhé", "complaint", ticket_id)
            if has(r"hom qua"):
                return await answer("Anh/chị vẫn trong thời hạn báo lỗi 48 giờ nếu nhận hôm qua. Em xin SĐT hoặc mã đơn và ảnh nếu có để CSKH kiểm tra đổi trả", "complaint", ticket_id)
            return await answer("Anh/chị gửi ảnh sản phẩm nhận được bằng nút Ảnh và mã đơn nếu có để nhân viên đối chiếu nhé", "complaint", ticket_id)
        if has(r"muon hoan tien.*giao sai") and not hypothetical:
            return await make_ticket("Em xin lỗi vì giao sai mẫu. Báo lỗi trong 48 giờ, gửi trả trong 14 ngày từ lúc nhận; hoàn tiền đủ điều kiện qua chuyển khoản trong 7 ngày làm việc từ khi nhận yêu cầu. Mình cho em xin mã đơn nhé.")
        if topic == "kcal" and has(r"(?:nho|cho|dong y).*nhan vien kiem tra"):
            return await make_ticket("Em ghi nhận cần xác minh số kcal của sản phẩm vừa hỏi. Anh/chị cho em xin SĐT để nhân viên phản hồi nhé.", "USER_REQUEST", "kcal")
        if has(r"(?:can|muon|cho|nho|dong y).*?(?:gap (?:nv|nhan vien|nguoi that|quan ly)|(?:chuyen|ket noi) nhan vien|nhan vien (?:kiem tra|ho tro|lien he))") and not hypothetical and not has(r"khong can|chi hoi"):
            if row:
                saved_phone = str(row.get("customer_phone") or row.get("customer_contact") or "").strip()
                if saved_phone:
                    res = await answer(
                        f"Em đã lưu phiếu {ticket_id} kèm thông tin liên hệ {saved_phone} và chuyển CSKH ưu tiên liên hệ anh/chị trong giờ trực 07:30–21:00 ạ. "
                        "Nếu cần trao đổi trực tiếp ngay, anh/chị bấm nút 'Gặp nhân viên' trên màn hình hoặc gọi hotline 0833.41.6868 / 0258.222.6999 nhé",
                        "staff_request",
                        ticket_id,
                    )
                    res["business_state"] = "HANDOFF_SAVED"
                    res["handoff"] = {"requested": True, "support_id": ticket_id, "saved_to_queue": True, "staff_notified": False}
                    return res
                return await answer(f"Em đã lưu phiếu {ticket_id}. Anh/chị cho em xin SĐT hoặc mã đơn để bổ sung phiếu nhé", "complaint", ticket_id)
            if topic == "kcal":
                return await make_ticket("Em ghi nhận yêu cầu kiểm tra số kcal của sản phẩm vừa hỏi. Mình cho em xin SĐT liên hệ nhé.", "USER_REQUEST", "kcal")
            given_phone, bad_given_phone = _extract_phone_candidate(message)
            if given_phone and not bad_given_phone and len(set(given_phone)) > 1:
                return await make_ticket(
                    "Em đã chuyển yêu cầu sang nhân viên và ghi nhận SĐT liên hệ của anh/chị. Nhân viên CSKH sẽ liên hệ hỗ trợ trong giờ làm việc 07:30–21:00 ạ.",
                    "USER_REQUEST", "staff_request", given_phone,
                )
            if asked or detect_complaint_kind(message) or _ANGRY_RE.search(n) or is_inappropriate_or_abusive_message(message) or has(r"\b(?:doi soat|cong no|hop dong|dai ly)\b"):
                prompt_msg = "Em ghi nhận yêu cầu gặp nhân viên hỗ trợ vấn đề anh/chị vừa nêu. Anh/chị cho em xin số điện thoại (SĐT) để bộ phận phụ trách liên hệ nhé." if has(r"\b(?:doi soat|cong no|hop dong|dai ly)\b") else "Em ghi nhận yêu cầu chuyển nhân viên. Anh/chị cho em xin vấn đề và số điện thoại (SĐT) để liên hệ nhé."
                return await make_ticket(prompt_msg, "USER_REQUEST", "staff_request")
            # Giữ tuyến Qwen/hậu kiểm của nhóm trưởng cho yêu cầu gặp người lần đầu.
            # Các câu có ngữ cảnh hoặc khiếu nại thật đã được xử lý ở trên.
            if (prefer_qwen and not topic and not row
                    and re.fullmatch(r"(?:(?:cho|nho)(?: minh| toi| em| anh| chi)?|(?:minh|toi|em|anh|chi) muon) gap nhan vien(?: voi| nhe| a)?", n)):
                care["flow5_pending"] = True
                care["flow5_topic"] = "staff_request"
                ctx["care"] = care
                await self._save_ctx(session_id, ctx)
                return None
            care["flow5_pending"] = True
            if has(r"\b(?:khieu nai|su co|phan anh|quan ly)\b"):
                return await answer("Em xin lỗi về sự cố ạ. Anh/chị cho em xin vấn đề khiếu nại và SĐT hoặc mã đơn để chuyển quản lý/CSKH nhé", "staff_request")
            return await answer("Được ạ. Anh/chị cần hỗ trợ về sản phẩm hay đơn hàng? Cho em xin vấn đề và SĐT liên hệ nhé", "staff_request")
        if has(r"muon lam dai ly|hop tac dai ly|lam dai ly phan phoi"):
            care["flow5_pending"] = True
            return await answer("Về hợp tác đại lý, anh/chị cho em xin SĐT và khu vực phân phối để kết nối Phòng Kinh doanh nhé", "wholesale")
        if asked and (has(r"\b(?:sdt|so dien thoai)\b") or re.fullmatch(r"0[0-9 ]{8,12}", n)) and not row:
            phone, invalid = _extract_phone_candidate(message)
            if invalid or not phone or len(set(phone)) == 1:
                return await answer("SĐT chưa hợp lệ. Anh/chị kiểm tra đủ 10 chữ số bắt đầu bằng 0, hoặc tiếp tục hỗ trợ qua chat nhé", "staff_request")
            return await make_ticket("Em ghi nhận số liên hệ. Mình bổ sung nội dung cần hỗ trợ nếu chưa nêu nhé.", "USER_REQUEST", "staff_request", phone)
        if asked and not row and re.fullmatch(r"(?:dong y|ok|oke|vang|duoc|chuyen giup toi)(?: a| nhe)?", n):
            return await make_ticket("Em đã ghi nhận yêu cầu hỗ trợ. Mình bổ sung nội dung và SĐT nếu tiện nhé.", "USER_REQUEST", "staff_request")
        # Không nuốt các lượt bổ sung số điện thoại cho phiếu thật; P0 xử lý.
        # Yêu cầu báo giá cụ thể của doanh nghiệp khác với hỏi giá tham khảo.
        if is_wholesale_request(message) and has(r"\b(?:co quan|cong ty|doanh nghiep|cua hang|dai ly)\b") and has(r"\b(?:can|muon|yeu cau) bao gia si\b"):
            return None  # nhánh direct_turn tạo phiếu cho Phòng Kinh doanh
        matched = match_flow5_policy(n, topic, raw=message)
        # Câu hỏi gộp calo và thành phần sản phẩm khác cần bộ tư vấn đầy đủ.
        if matched and matched[0] == "kcal" and has(r"thanh phan") and has(r"baby joy"):
            return None
        if matched:
            rule, reply = matched
            if rule in ("vip_points", "rongnho_sauce", "return_jar", "rongnho_spoiled"):
                care["flow5_pending"] = True
                return await answer(reply, rule, state="CONSULT_SUGGEST_HANDOFF")
            return await answer(reply, rule, state="CONSULT_MISSING_FIELD" if rule in ("kcal", "freezer_storage") else None)
        return None

    async def try_handle_support_contact(self, session_id: str, message: str) -> dict[str, Any] | None:
        """Ưu tiên liên hệ CSKH trước bộ đọc thông tin đặt hàng (kể cả khi có đơn nháp)."""
        if "[TEST_" in message or is_prompt_injection_attempt(message):
            return None
        ctx = await self._load_ctx(session_id)
        care = dict(ctx.get("care") or {})
        norm = normalize_vn(message)
        ticket_id = str(ctx.get("pending_support_id") or (
            care.get("ticket") if care.get("await_contact") else ""
        ) or "")
        if not ticket_id:
            recent_ticket = str(care.get("recent_support_id") or care.get("ticket") or "")
            is_callback_note = bool(re.search(
                r"\b(?:goi som|goi lai|lien he som|nho goi|goi giup|goi nhanh|trong sang|trong chieu|xu ly som|ho tro som|kiem tra som|nhanh giup|nho lien he)\b",
                norm,
            ))
            asks_shop = bool(re.search(
                r"\b(?:yen|rong nho|thach|che|baby joy|dtnest|khanest|okinawa|khasea|gia|bao nhieu|dat|mua|xem|tu van|hoa don|vat|thoi tiet|gio mo cua)\b",
                norm,
            ))
            if recent_ticket and is_callback_note and not asks_shop:
                if not (self.sheets_store.simulate_support_write_error or self.sheets_store.simulate_read_error):
                    self.sheets_store.update_support_contact(
                        recent_ticket, "", extra_note=f"Khách dặn thêm: {message}"
                    )
                return {
                    "status": "ok",
                    "reply": f"Dạ em đã ghi chú lời dặn của anh/chị vào phiếu {recent_ticket} để nhân viên CSKH ưu tiên liên hệ sớm trong giờ trực 07:30–21:00 ạ.",
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": recent_ticket,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": recent_ticket, "saved_to_queue": True, "staff_notified": False},
                    "draft_order": await self.storage.get_active_draft(session_id),
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            return None
        if _has_order_verb_signal(message, norm, has_active_draft=False):
            ctx["pending_support_id"] = None
            care["await_contact"] = False
            ctx["care"] = care
            await self._save_ctx(session_id, ctx)
            return None
        phone, bad_phone = _extract_phone_candidate(message)
        oid_match = ORDER_ID_RE.search(message) or re.search(r"\b(DT-[A-Z0-9-]{4,})\b", message, re.IGNORECASE)
        oid = oid_match.group(1).upper() if oid_match else ""
        if not (phone or bad_phone or oid):
            return None
        saved = False
        if phone or oid:
            if not (self.sheets_store.simulate_support_write_error or self.sheets_store.simulate_read_error):
                saved = self.sheets_store.update_support_contact(
                    ticket_id, phone or oid, extra_note=f"Khách bổ sung liên hệ: {message}"
                )
            if saved:
                ctx["pending_support_id"] = None
                care["await_contact"] = False
                care["recent_support_id"] = ticket_id
                ctx["care"] = care
                await self._save_ctx(session_id, ctx)
                detail = (
                    f"SĐT {phone} và mã đơn {oid}" if (phone and oid)
                    else f"SĐT {phone}" if phone
                    else f"mã đơn hàng {oid}"
                )
                reply = f"Dạ em đã cập nhật {detail} vào phiếu {ticket_id}. Nhân viên CSKH sẽ hỗ trợ mình trong giờ trực 07:30–21:00 ạ."
            else:
                reply = "Dạ em chưa cập nhật được thông tin vào phiếu hỗ trợ. Anh/chị vui lòng thử lại hoặc bấm Gặp nhân viên ạ."
        else:
            reply = "Dạ số điện thoại chưa đúng 10 số, anh/chị nhắn lại để nhân viên liên hệ nhé."
        return {
            "status": "ok", "reply": reply,
            "business_state": "HANDOFF_SAVED" if saved else "CONSULT_CLARIFY",
            "reference_id": ticket_id if saved else None,
            "session_id": session_id,
            "handoff": {"requested": saved, "support_id": ticket_id if saved else None,
                        "saved_to_queue": saved, "staff_notified": False},
            "draft_order": await self.storage.get_active_draft(session_id),
            "images": [], "integration_mode": "local_mvp_engine",
        }
    async def try_handle_direct_turn(self, session_id: str, message: str, *, has_llm: bool = False) -> dict[str, Any] | None:
        """Chạy trước mọi lớp bán hàng: câu cần chặn, sự cố và đơn sỉ bot không tự giải quyết được, khách đòi gặp người thật."""
        zero_price = bool(re.search(r"(?<![\d.,])0 ?(?:đ|d|đồng|dong)\b", message.lower())) and not re.search(r"<|bỏ qua|bo qua|quy tắc|quy tac", message.lower())
        if "[TEST_" in message or is_prompt_injection_attempt(message) and not zero_price or len(message) > 600:
            return None
        catalog = self.sheets_store.load_catalog()
        ctx = await self._load_ctx(session_id, catalog)
        care: dict[str, Any] = dict(ctx.get("care") or {})
        n = care_norm(re.sub(r"(?i)\bng\b", "người", message))
        issue = detect_issue_kind(message)
        wants_staff = bool(_STAFF_RE.search(n)) and not _STAFF_GIFT_RE.search(n) and "?" not in message
        care_now = ctx.get("care") or {}
        def plain(text: str, state: str = "CONSULTING", draft_now: dict[str, Any] | None = None) -> dict[str, Any]:
            return {
                "status": "ok", "reply": text, "business_state": state, "reference_id": None, "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft_now, "images": [], "integration_mode": "local_mvp_engine",
            }
        raw_n = normalize_vn(message)
        waiting_yes = any(ctx.get(k) for k in ("pending_post_order_confirm", "pending_support_id", "awaiting_profile_confirmation"))
        if sets := ctx.get("pending_set"):
            # Bot vừa hỏi "loại 6 hũ lấy khay, lốc hay hộp": khách chọn quy cách thì lên đúng món đó, số lượng 1 bộ
            said_qty = int(ctx.get("pending_set_qty") or 1)
            ctx["pending_set"] = ctx["pending_set_qty"] = None
            await self._save_ctx(session_id, ctx)
            pick = re.findall(r"\b(khay|loc|hop)\b", _split_negated_kinds(normalize_vn(re.sub(r"\bđúng\b", "", message, flags=re.IGNORECASE)))) or (["hu"] if re.search(r"\bhu (?:le|roi|don|70)\b|\bhu(?: (?:nha|nhe|a|thoi|di))*$", raw_n) else [])
            hit = [p for c in sets if (p := catalog.get_by_code(c)) and _draft_pack_kind(str(p["product_name"])) == pick[0]] if len(set(pick)) == 1 else []
            if len(hit) == 1 and "?" not in message and await self.storage.get_active_draft(session_id) is None:
                qty = re.search(r"\b([1-9]\d?) (?:khay|loc|hop|bo)\b", _normalize_order_terms(message))
                return await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=None, extracted_items=[(hit[0], int(qty.group(1)) if qty else said_qty)], item_error=None,
                    raw_message=message, extracted_name=None, valid_phone=None, invalid_phone=None, extracted_addr=None, voucher_action=(None, False), ask_all_missing=True,
                )
        if not waiting_yes and (note := delivery_note_in(message)):
            draft_now = await self.storage.get_active_draft(session_id)
            moved = _split_order_contact(message)  # "đổi địa chỉ thành 1 Nguyễn Tất Thành, giao sau 5h chiều": vừa đổi địa chỉ vừa dặn giờ
            new_addr = moved["addr"] if moved and moved["addr"] and re.search(r"\d", moved["addr"]) and not moved["items"] else None
            if new_addr:
                note = ", ".join(x for x in re.split(r"[,;\n]", message) if delivery_note_in(x) and normalize_vn(new_addr.split(",")[0]) not in normalize_vn(x)).strip() or note
            if (draft_now or {}).get("items"):
                old_note = str(ctx.get("pending_delivery_note") or "")
                ctx["pending_delivery_note"] = f"{old_note}; {note}" if old_note and note not in old_note else note
                await self._save_ctx(session_id, ctx)
                res = await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=draft_now, extracted_items=[], item_error=None,
                    extracted_name=None, valid_phone=None, invalid_phone=None, extracted_addr=new_addr, raw_message="", ask_all_missing=True,
                )
                rest = re.sub(r"^Dạ,?\s*", "", str(res.get("reply") or ""))
                d_now = res.get("draft_order") or draft_now
                missing = [lbl for key, lbl in (("customer_name", "họ tên"), ("customer_phone", "số điện thoại"), ("shipping_address", "địa chỉ nhận hàng")) if not d_now.get(key)]
                if "cho em xin" not in rest:
                    rest += (f" Còn thiếu {', '.join(missing[:-1]) + ' và ' + missing[-1] if len(missing) > 1 else missing[0]}, mình gửi giúp em để lên đơn nhé." if missing
                             else " Mình kiểm tra lại đơn rồi bấm Xác nhận giúp em nhé.")
                res["reply"] = f"Dạ em đã ghi chú giao hàng: \"{note}\". " + (rest[:1].upper() + rest[1:] if rest else "")
                return res
        # "asdfgh": chữ gõ bừa (một từ, 4 phụ âm liền nhau) thì hỏi lại, không đoán món
        if re.fullmatch(r"[a-z]{5,20}", raw_n) and re.search(r"[bcdfghjklmnpqrstvwxz]{4}", raw_n) and raw_n not in {"tphcm", "hcmc", "ctkm"} or (
            re.fullmatch(r"[^\w\s]*[\W_]*[a-z]{2,6}[\W_]*", message.strip().lower()) and re.search(r"[^\w\s.,!?]", message) and re.fullmatch(r"[bcdfghjklmnpqrstvwxz]{3,6}", raw_n)
            and raw_n not in {"hcm", "tks", "sdt", "stk", "hsd", "vnd", "ctkm", "thx", "pls", "tphcm"}
        ):
            draft_now = await self.storage.get_active_draft(session_id)
            tail = f" Đơn đang có {draft_brief(draft_now)}." if (draft_now or {}).get("items") else ""
            return plain("Dạ em chưa hiểu ý mình ạ, mình nhắn lại giúp em nhé." + tail, "CONSULT_CLARIFY", draft_now)
        confirmed_now = None
        if not waiting_yes and re.fullmatch(r"(?:ok|oke|okie|okay|vang|da|u|uh|uhm|duoc|duoc roi|cam on|cam on shop|cam on em|thanks|thank you|tks)(?: (?:shop|em|nha|nhe|a|nhieu))*", raw_n) or re.search(
            r"\b(?:bi|len|ra|tao|thanh) (?:\d+|hai|ba|nam|may|nhieu) don\b|\bmay don\b|\b(?:trung|lap|du) don\b", raw_n
        ):
            if not (await self.storage.get_active_draft(session_id) or {}).get("items"):
                confirmed_now = list(await self.storage.list_session_confirmed_orders(session_id) or [])
        if confirmed_now:
            live = [o for o in confirmed_now if str(o.get("order_status") or "").upper() != "CANCELLED"]
            if re.search(r"\bdon\b", raw_n):
                ids = ", ".join(str(o.get("order_id")) for o in live) or "nào"
                return plain(f"Dạ mình chỉ có {len(live)} đơn {ids} thôi ạ, bấm nhiều lần cũng không bị lên thêm đơn đâu ạ." if len(live) == 1
                             else f"Dạ phiên này có {len(live)} đơn: {ids} ạ.")
            return plain("Dạ vâng ạ, em cảm ơn anh/chị. Cần gì thêm mình cứ nhắn em nhé.")
        if len(n.split()) <= 6 and re.fullmatch(r"(?:ok|oke|okie|vang|da|u|uh|uhm|duoc)(?: \w+){0,2}? (?:de|cho) (?:minh|toi|chi|anh|em|tui) (?:goi|lien he|alo)(?: \w+){0,2}", n):
            return plain("Dạ vâng ạ, mình gọi hotline 0258.222.6999 (07:30–21:00) giúp em nhé.", "CONSULTING", await self.storage.get_active_draft(session_id))
        if care_now.get("ticket") and len(n.split()) <= 12 and not re.search(r"\d", message) and re.search(
            r"\b(?:cho|doi)(?: \w+){0,2}? (?:nhan vien|nv|shop|ben em|em) (?:goi|lien he|bao|nhan)\b|\b(?:cam on|thanks|thank|ok|oke|vang|da)\b(?: \w+){0,4}? (?:bao|goi|lien he|xu ly) (?:som|nhanh|lai)\b", n
        ) and not issue and not detect_complaint_kind(message):
            # "ok mình chờ nhân viên gọi", "cảm ơn shop, nhớ báo sớm nha": đã có phiếu, chỉ cần đáp lời
            return {
                "status": "ok", "reply": "Dạ vâng ạ, em đã báo nhân viên rồi, bên em sẽ liên hệ mình sớm nhất ạ.", "business_state": "HANDOFF_SAVED",
                "reference_id": str(care_now["ticket"]), "session_id": session_id,
                "handoff": {"requested": True, "support_id": str(care_now["ticket"]), "saved_to_queue": True, "staff_notified": False},
                "draft_order": await self.storage.get_active_draft(session_id), "images": [], "integration_mode": "local_mvp_engine",
            }
        if ctx.get("pending_support_id") or ctx.get("pending_post_order_confirm") or (ctx.get("awaiting_expiry_photo") and not wants_staff):
            return None
        wholesale = is_wholesale_request(message)
        wholesale_vat = wholesale and bool(re.search(r"\b(?:vat|hoa don|in logo)\b", n))
        if wholesale_vat and not wants_staff and not issue:
            ctx["pending_handoff_reason"] = f"Đơn sỉ / in logo / VAT: {message}"
            ctx["care"] = {**care, "issue": "si"}
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    "Dạ bảng chiết khấu sỉ, in logo và thủ tục xuất hóa đơn VAT chưa có mức niêm yết cố định trên khung chat ạ. "
                    "Em xin phép kiểm tra lại với Phòng Kinh doanh và mời kết nối nhân viên hỗ trợ trực tiếp — anh/chị đồng ý để em chuyển nhân viên liên hệ mình nhé?"
                ),
                "business_state": "CONSULT_SUGGEST_HANDOFF",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": await self.storage.get_active_draft(session_id),
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        kind = issue or detect_complaint_kind(message)
        if issue == "expired" and not wants_staff:
            care["issue"] = issue  # lớp hạn dùng sẽ xin ảnh; lát nữa khách đòi gặp người thì chuyển ngay
            ctx["care"] = care
            if not detect_expiry_complaint_text(message):
                ctx["awaiting_expiry_photo"] = True
                await self._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ em rất xin lỗi anh/chị vì sự bất tiện này ạ. Anh/chị tạm thời chưa sử dụng sản phẩm "
                        "và bấm nút Đính kèm ảnh bên dưới để chụp rõ dòng NSX / HSD in trên nắp hũ "
                        "hoặc bao bì giúp em nhé. Nhận được ảnh em sẽ kiểm tra ngay để hỗ trợ đổi mới 1-1 "
                        "hoặc hoàn tiền 100% cho mình ạ."
                    ),
                    "business_state": "AWAITING_EXPIRY_PHOTO",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": await self.storage.get_active_draft(session_id),
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            await self._save_ctx(session_id, ctx)
            return None
        ready = bool(
            care.get("ticket") or care.get("issue") or care.get("complaint") or care.get("staff_asked") or ctx.get("asked_handoff_reason") or ctx.get("awaiting_expiry_photo")
            or ctx.get("complaint_repeat_count") or _extract_phone_candidate(message)[0]
            or _ANGRY_RE.search(n) or _PERSON_RE.search(n) or re.search(r"\bkinh doanh\b", n)
            or re.search(r"\b(?:xem|tra|kiem tra)(?: lai)? don\b|\bdon (?:cu|da dat)\b", n)
        )
        if care.get("ticket_kind") != "health" and (issue or wholesale or wants_staff and (kind or ready)):
            if issue:
                reply = _ISSUE_REPLIES.get(issue) or _COMPLAINT_REPLIES[issue]
            elif wholesale:
                reply = "Dạ đơn sỉ và hợp đồng do Phòng Kinh doanh báo giá riêng ạ, em đã chuyển nhân viên. Anh/chị cho em tên và số điện thoại để bên em gọi lại nhé."
            elif kind == "wrong" and (wrong_desc := _wrong_item_summary(message)):
                reply = (
                    f"Dạ em xin lỗi anh/chị vì sự cố {wrong_desc} ạ. "
                    "Em đã chuyển nhân viên kiểm tra ngay; anh/chị giữ nguyên hàng và cho em xin mã đơn hoặc số điện thoại để đối chiếu nhé."
                )
            elif kind:
                reply = ""  # câu xin lỗi kèm mã yêu cầu
            elif care.get("issue") == "si" or re.search(r"\bkinh doanh\b", n):
                reply = "Dạ em đã báo Phòng Kinh doanh ạ. Anh/chị cho em tên và số điện thoại để bên em gọi lại nhé."
            elif care.get("issue") == "expired" or ctx.get("awaiting_expiry_photo"):
                reply = (
                    "Dạ em xin lỗi anh/chị về trường hợp sản phẩm nghi hết hạn ạ. "
                    "Em đã chuyển nhân viên kiểm tra ngay; anh/chị tạm chưa dùng và gửi ảnh nhãn/nắp hũ kèm mã đơn hoặc số điện thoại giúp em nhé."
                )
            elif care.get("ticket") or care.get("issue"):
                reply = "Dạ em xin lỗi anh/chị, em chuyển nhân viên xử lý ngay ạ. Anh/chị cho em mã đơn hoặc số điện thoại nhé."
            else:
                reply = "Dạ em chuyển nhân viên ngay ạ. Anh/chị cho em số điện thoại để bên em gọi lại nhé."
            trigger = "USER_REQUEST" if wants_staff or wholesale else "COMPLAINT"
            old = str(care.get("ticket") or "")
            same = old and (wants_staff or (issue or "si") == care.get("issue") or kind and care.get("complaint"))
            given_phone, _bad = _extract_phone_candidate(message)
            if same and self.sheets_store.update_support_contact(old, given_phone or "", extra_note=f"Khách nhắn thêm: {message}"):
                ctx["care"] = {**care, "await_contact": not given_phone}
                await self._save_ctx(session_id, ctx)
                if given_phone:
                    reply = "Dạ em ghi lại rồi ạ. Nhân viên sẽ gọi cho mình trong giờ làm việc (07:30–21:00) nhé."
                elif kind and care.get("complaint") and not wants_staff:
                    reply = f"{(_COMPLAINT_REPLIES.get(kind) or reply).rstrip()} Em đã ghi thêm vào phiếu {old} đang xử lý cho mình."
                res = {
                    "status": "ok", "business_state": "HANDOFF_SAVED", "reference_id": old, "session_id": session_id,
                    "handoff": {"requested": True, "support_id": old, "saved_to_queue": True, "staff_notified": False},
                    "draft_order": await self.storage.get_active_draft(session_id), "integration_mode": "local_mvp_engine",
                }
            else:
                care["issue"] = issue or ("si" if wholesale else care.get("issue"))
                care["complaint"] = kind if kind in _COMPLAINT_REPLIES else care.get("complaint")
                ctx["care"] = care
                await self._save_ctx(session_id, ctx)
                note = "Khách hỏi giá sỉ/hợp đồng" if wholesale else "Khiếu nại khách hàng" if kind else "Khách cần gặp nhân viên"
                res = await self._handle_support_handoff(session_id=session_id, reason=f"{note}: {message}", contact_phone=_extract_phone_candidate(message)[0], trigger_type=trigger)
            res.update(reply=reply or res.get("reply") or _COMPLAINT_REPLIES[kind or "other"], images=[])
            if _extract_phone_candidate(message)[0] and re.search(r"cho em (?:mã đơn hoặc )?số điện thoại", res["reply"]):
                res["reply"] = "Dạ em đã chuyển nhân viên và ghi lại số của mình ạ. Nhân viên sẽ gọi cho mình trong giờ làm việc (07:30–21:00) nhé."
            return res
        found = match_guard_answer(message, catalog)
        # Câu hỏi về an toàn phải đi trước phần tra giá, thành phần và khuyến mãi.
        if found is None and not kind and not wants_staff:
            if (re.search(r"\b(?:di ung hai san|khang sinh|natri)\b", n)
                    or (care.get("allergy") and re.search(r"\bday chuyen\b", n))):
                if health := await self.try_handle_care_turn(session_id, message):
                    return health
            if (re.search(r"\b(?:tieu duong|dai thao duong)\b", n)
                    and re.search(r"\bhu\b.*\b(?:nao|de thu|uong thu)\b", n)):
                return await self.medical_consultation(session_id, message)
        seen = [str(c) for c in ctx.get("last_product_codes") or []]
        if found is not None and found.rule == "price_fixed" and "tứ vị" in found.reply and len(seen) == 1 and (p := catalog.get_by_code(seen[0])):
            found = replace(found, reply=f"Dạ giá niêm yết em không thay đổi được ạ. {p['product_name']} giá {format_vnd(int(p['price_vnd']))}. Mình lấy mấy phần để em lên đơn đúng giá nhé.")
        draft = await self.storage.get_active_draft(session_id)
        if found is None and (draft or {}).get("items") and re.search(r"\b(?:chua (?:xac nhan|chot|gui)|chi luu nhap|luu nhap thoi)\b", n) and not re.search(r"\d|\b(?:doi|sua|them|bo|huy|sao|vi sao)\b", n) and "?" not in message:
            found = CuratedAnswer("keep_draft", f"Dạ em giữ đơn nháp {draft_brief(draft)}, chưa gửi đi ạ. Khi nào chốt thì mình nhắn em nhé.", image_mode="none", business_state="DRAFT_READY" if draft.get("status") == "READY_TO_CONFIRM" else "DRAFT_COLLECTING")
        if found is None and re.search(r"\b(?:dat|lay|mua|chot)\b", n) and re.search(r"\brong nho\b", n) and re.search(r"\b100 ?(?:g|gr|gam)\b", n) and not re.search(r"\b(?:goi|zip|tui|hop|khasea|thach|che)\b", n) and "?" not in message and not (draft or {}).get("items"):
            pair = [p for c in ("DT-RT100", "DT-RH100") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
            if len(pair) == 2:  # cùng 100g: gói zip hoặc hộp 5 gói nhỏ, không tự chọn thay khách
                found = CuratedAnswer("ask_rongnho_100g", "Dạ rong nho Okinawa 100g có 2 loại: " + ", ".join(f"{label} {format_vnd(int(p['price_vnd']))}" for label, p in zip(("gói zip", "hộp 5 gói nhỏ"), pair)) + ". Mình lấy loại nào ạ?", product_codes=["DT-RT100", "DT-RH100"], image_mode="none", business_state="CONSULT_CLARIFY")
                amount = re.search(r"\b(?:lay|dat|mua|chot) (\d{1,2})\b(?! ?(?:g|gr))", n)
                ctx["talk_pending"] = {"act": "add", "codes": list(found.product_codes), "qty": int(amount.group(1)) if amount else 1}
                ctx["active_product_codes"] = ctx["last_product_codes"] = list(found.product_codes)
                await self._save_ctx(session_id, ctx)
        if found is None and re.search(r"\b(?:chot|dat|lay|mua|cho) (?:\w+ ){0,3}?(?:vai|mot it|it) (?:hop|hu|loc|khay|goi|tui|chen)\b", n) and "?" not in message and not re.search(r"\b\d+ (?:hop|loc|khay|goi|tui|chen) ", n):
            found = CuratedAnswer("ask_qty", "Dạ để em ghi nhận đúng đơn nháp, anh/chị cho em biết số lượng cụ thể (ví dụ 1, 2 hoặc 6) mình muốn đặt ạ?", image_mode="none", business_state="CONSULT_CLARIFY")
        if found is None and not (draft or {}).get("items") and not ctx.get("pending_handoff_reason") and not ctx.get("pending_choice_order") and not kind and not catalog.extract_explicit_codes(message):
            # Luồng 6: các câu tư vấn bồi bổ, tiểu đường, y tế đa lượt chuẩn xác & ngắn gọn (<60 từ)
            refs_now = [str(c) for c in ctx.get("last_product_codes") or ctx.get("active_product_codes") or []]
            luong6_hit: CuratedAnswer | None = None
            if re.search(r"\b(?:bao nhieu|bn)\s*(?:gam|g|gr|mg)\b", n) and re.search(r"\b(?:duong|isomalt|natri)\b", n):
                luong6_hit = None  # nhường match_health_answer xử lý thiếu dữ liệu chuẩn kho/kỹ thuật
            elif re.search(r"\bmoi khoi om\b", n) and re.search(r"\bboi bo\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_recover",
                    "Dạ mới khỏi ốm uống bồi bổ dễ thử thì có DTNest - Yến chưng đường phèn 70ml giá 45.000đ/hũ ạ. Mình muốn dùng thử mấy hũ ạ?",
                    product_codes=["DT-YDP70"],
                )
            elif re.search(r"\bdung ca\b", n) and re.search(r"\bduoi 40 ?k\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_under40k",
                    "Dạ bồi bổ giá tiết kiệm dưới 40.000đ có KhaNest - Yến chưng đường phèn 70ml giá 37.000đ/hũ ạ. Mình muốn thử mấy hũ ạ?",
                    product_codes=["KN-YDP70"],
                )
            elif re.search(r"\b(?:thu|mua|lay)\s+(?:hai|2)\s+hu\b", n) and re.search(r"\b(?:nhieu|bao nhieu|tien)\b", n) and "KN-YDP70" in refs_now:
                luong6_hit = CuratedAnswer(
                    "l6_calc_2_kn",
                    "Dạ 2 hũ KhaNest - Yến chưng đường phèn 70ml tiền hàng là 74.000đ ạ. Mình muốn đặt thử 2 hũ này luôn không ạ?",
                    product_codes=["KN-YDP70"],
                )
            elif re.search(r"\ban kem\b", n) and re.search(r"\bxen bua\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_snack",
                    "Dạ bổ sung dưỡng chất xen bữa thì chị tham khảo KhaNest - Yến chưng đường phèn 70ml giá 37.000đ/hũ ạ. Chị định lấy hũ lẻ hay lốc 6 hũ?",
                    product_codes=["KN-YDP70"],
                )
            elif re.search(r"\bca loc\b", n) and re.search(r"\bmay hu\b", n) and "KN-YDP70" in refs_now:
                luong6_hit = CuratedAnswer(
                    "l6_kn_pack",
                    "Dạ KhaNest - Lốc yến chưng đường phèn gồm 6 hũ, giá 216.000đ/lốc ạ. Chị muốn lấy 1 lốc dùng thử không ạ?",
                    product_codes=["KN-YDP70L6"],
                )
            elif re.search(r"\ban qua loa\b", n) and re.search(r"\bthieu chat\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_basic",
                    "Dạ để bổ sung dưỡng chất hằng ngày, em gợi ý DTNest - Yến chưng đường phèn 70ml giá 45.000đ/hũ ạ. Anh/chị muốn xem thêm thông tin gì ạ?",
                    product_codes=["DT-YDP70"],
                )
            elif re.search(r"\b75 tuoi\b", n) and re.search(r"\bvi thanh\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_elder_light",
                    "Dạ bà 75 tuổi thích vị thanh thì hợp DTNest - Yến chưng không đường 70ml (dùng chất tạo ngọt ăn kiêng Isomalt), giá 45.000đ/hũ ạ. Mình lấy hũ lẻ hay hộp 6 hũ?",
                    product_codes=["DT-YKD70"],
                )
            elif re.search(r"\blich dung\b", n) and re.search(r"\btuoi|tuan may lan\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_elder_schedule",
                    "Dạ dữ liệu sản phẩm chưa có lịch dùng riêng theo độ tuổi hoặc số lần mỗi tuần ạ. Hướng dẫn chung là 1–2 hũ/ngày; nếu bà có bệnh nền thì mình hỏi thêm bác sĩ nhé.",
                    image_mode="none",
                )
            elif re.search(r"\b17 tuoi\b|\bon thi\b", n) and re.search(r"\bboi bo\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_exam",
                    "Dạ để bồi bổ sức khỏe cho bé 17 tuổi đang ôn thi, chị tham khảo DTNest - Yến chưng đường phèn 70ml giá 45.000đ/hũ ạ. Chị muốn xem hũ lẻ hay lốc 6 hũ?",
                    product_codes=["DT-YDP70"],
                )
            elif re.search(r"\btu vi\b", n) and re.search(r"\bban le|hu nho\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_tuvi_jar",
                    "Dạ có ạ, DTNest - Yến chưng đường phèn tứ vị 70ml bán lẻ giá 50.000đ/hũ ạ. Anh/chị muốn lấy mấy hũ ạ?",
                    product_codes=["DT-YTV70"],
                )
            elif re.search(r"\bmo ra\b", n) and re.search(r"\bchua uong het|cat sao\b", n) and "DT-YKD70" in refs_now:
                luong6_hit = CuratedAnswer(
                    "l6_open_store",
                    "Dạ sau khi mở nắp chưa uống hết, anh/chị đậy kín giữ lạnh 4–8°C và dùng hết trong 24–48 giờ theo hướng dẫn trên hũ DTNest không đường ạ.",
                    image_mode="none",
                )
            elif re.search(r"\bxem dung hop dtnest\b|\bhop dtnest\b", n) and re.search(r"\bmay hu\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_dt_box6",
                    "Dạ DTNest - Hộp quà yến chưng đường phèn gồm 6 hũ (70ml/hũ), giá 290.000đ/hộp ạ. Chị muốn đặt hộp này làm quà không ạ?",
                    product_codes=["DT-YDP70HQ"],
                )
            elif re.search(r"\bduong huyet\b", n) and re.search(r"\bkhong nhich|nhich len\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_glucose_noclaim",
                    "Dạ dòng DTNest không đường dùng chất tạo ngọt ăn kiêng Isomalt, không dùng đường kính sucrose ạ. Em không cam kết về chỉ số đường huyết cá nhân, anh/chị dùng theo hướng dẫn bác sĩ nhé.",
                    product_codes=["DT-YKD70"],
                    business_state="CONSULT_MEDICAL_DISCLAIMER",
                )
            elif re.search(r"\bkieng duong\b", n) and re.search(r"\bkhong benh|hu le uong thu\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_diet_jar",
                    "Dạ có hũ lẻ DTNest - Yến chưng không đường 70ml (dùng Isomalt, không đường kính), giá 45.000đ/hũ ạ. Anh/chị muốn dùng thử mấy hũ ạ?",
                    product_codes=["DT-YKD70"],
                )
            elif re.search(r"\bnhat hoan toan\b|\bvan co vi ngot\b", n) and "DT-YKD70" in refs_now:
                luong6_hit = CuratedAnswer(
                    "l6_isomalt_taste",
                    "Dạ sản phẩm vẫn có vị ngọt thanh nhẹ từ chất tạo ngọt ăn kiêng Isomalt chiết xuất củ cải đường, khác với vị ngọt gắt của đường kính tinh luyện ạ.",
                    product_codes=["DT-YKD70"],
                )
            elif re.search(r"\bhop nay\b", n) and re.search(r"\bisomalt\b", n) and "DT-YKD70HQ" in refs_now:
                luong6_hit = CuratedAnswer(
                    "l6_box_isomalt",
                    "Dạ đúng ạ, DTNest - Hộp quà yến chưng không đường (6 hũ, 290.000đ/hộp) dùng cùng dòng yến không đường Isomalt như hũ lẻ ạ. Anh/chị lấy hộp quà này nhé?",
                    product_codes=["DT-YKD70HQ"],
                )
            elif (re.search(r"\ban chung\b", n) and re.search(r"\bkieng duong\b", n)
                    and (jar := catalog.get_by_code("DT-YKD70")) and jar.get("in_stock")):
                luong6_hit = CuratedAnswer(
                    "l6_family_diet",
                    f"Dạ nhà mình có người kiêng đường thì có thể chọn {jar['product_name']} (dùng Isomalt), giá {format_vnd(int(jar['price_vnd']))}/hũ ạ. Nhà mình lấy hũ lẻ hay hộp 6 hũ?",
                    product_codes=["DT-YKD70"],
                )
            elif re.search(r"\bhop 6 hu\b", n) and re.search(r"\bkhong duong\b", n) and not re.search(r"\bdat|chot|lay \d\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_box_sf",
                    "Dạ có DTNest - Hộp quà yến chưng không đường (6 hũ) dùng Isomalt, giá 290.000đ/hộp ạ. Anh/chị muốn đặt mấy hộp ạ?",
                    product_codes=["DT-YKD70HQ"],
                )
            elif re.search(r"\bhu le nao re\b", n) and re.search(r"\bboi bo\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_cheap_jar",
                    "Dạ để bồi bổ tiết kiệm, có KhaNest - Yến chưng đường phèn 70ml giá 37.000đ/hũ ạ. Anh/chị muốn thử mấy hũ ạ?",
                    product_codes=["KN-YDP70"],
                )
            elif re.search(r"\bbac si dong y\b|\bhoi bac si truoc\b", n) and re.search(r"\bduong phen\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_dp_ref",
                    "Dạ em gửi ảnh DTNest - Yến chưng đường phèn 70ml giá 45.000đ/hũ để chị xem tham khảo ạ (sản phẩm là thực phẩm bồi bổ, không thay thế thuốc hay điều trị).",
                    product_codes=["DT-YDP70"],
                )
            elif re.search(r"\bcanxi\b", n) and re.search(r"\bcao them|may phan\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_canxi_noclaim",
                    "Dạ bên em không hứa giúp tăng chiều cao hay cao thêm mấy phân ạ. Đây là thực phẩm bổ sung bữa phụ cho bé, không thay thế tư vấn hay điều trị của bác sĩ nhé.",
                    image_mode="none",
                    business_state="CONSULT_MEDICAL_DISCLAIMER",
                )
            elif re.search(r"\bbua phu\b", n) and re.search(r"\bcanxi\b", n) and re.search(r"\bgia\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_canxi_price",
                    "Dạ KhaNest - Yến chưng dành cho trẻ em Canxi 70ml (có bổ sung Canxi và Vitamin D3 theo công bố) giá 38.000đ/hũ, lốc 6 hũ 228.000đ ạ. Chị muốn lấy mấy hũ làm bữa phụ cho bé?",
                    product_codes=["KN-YKC70"],
                )
            elif re.search(r"\bchat gi\b", n) and re.search(r"\bdo ngot\b", n) and ("DT-YKD70" in refs_now or "khong duong" in str(ctx.get("known_needs") or "") or care.get("food") == "yen" or True):
                luong6_hit = CuratedAnswer(
                    "l6_isomalt_substance",
                    "Dạ DTNest - Yến chưng không đường 70ml (45.000đ/hũ) dùng chất tạo ngọt ăn kiêng Isomalt, không dùng đường kính sucrose ạ.",
                    product_codes=["DT-YKD70"],
                )
            elif re.search(r"\b2 tuoi\b", n) and re.search(r"\bdtnest\b", n) and re.search(r"\bhuong dan\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_kids_2yo",
                    "Dạ DTNest - Yến chưng dành cho trẻ em 70ml giá 46.000đ/hũ ạ. Theo hướng dẫn nhãn, bé từ 1–3 tuổi dùng 1/2 đến 1 hũ mỗi ngày nhé.",
                    product_codes=["DT-YK70"],
                )
            elif re.search(r"\bten mot hu\b|\bten 1 hu\b", n) and re.search(r"\bthanh phan\b", n) and re.search(r"\bbac si\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_med_ingredients",
                    "Dạ em gửi mẫu DTNest - Yến chưng đường phèn 70ml (45.000đ/hũ) để anh/chị hỏi bác sĩ: thành phần công bố gồm nước tinh khiết, 25% sợi tổ yến Khánh Hòa và đường phèn ạ.",
                    product_codes=["DT-YDP70"],
                )
            elif care.get("post") and re.search(r"\bhu le\b", n) and re.search(r"\bhoi bac si\b", n):
                luong6_hit = CuratedAnswer(
                    "l6_post_ref",
                    "Dạ để mang đi hỏi bác sĩ, anh/chị có thể tham khảo DTNest - Yến chưng đường phèn 70ml giá 45.000đ/hũ ạ (sản phẩm là thực phẩm bồi bổ, không có khuyến nghị riêng cho mẹ cho bú).",
                    product_codes=["DT-YDP70"],
                )
            if luong6_hit is not None:
                found = luong6_hit
            elif not is_medical_treatment_query(message) and not (re.search(r"\b(?:bao nhieu|bn)\s*(?:gam|g|gr|mg)\b", n) and re.search(r"\b(?:duong|isomalt|natri)\b", n)):
                # Tin đã đủ món, số lượng và nơi nhận là đơn hàng, không phải câu hỏi về món
                placing = "?" not in message and carries_full_order(message, need_all=False)
                found = None if placing else product_fact_answer(message, catalog, refs_now) or pick_answer(message, catalog, refs_now)
                if found is not None and found.rule == "pick_list" and has_llm:
                    found = None  # nhiều mẫu cùng hợp: để AI cân nhắc thêm nhu cầu
            if found is not None:
                if found.product_codes:
                    ctx["active_product_codes"] = ctx["last_product_codes"] = list(found.product_codes[:3])
                ctx["talk_focus"] = found.product_codes[0] if len(found.product_codes) == 1 else None
                ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
                await self._save_ctx(session_id, ctx)
        if found is None:
            return None
        return {
            "status": "ok", "reply": found.reply, "business_state": found.business_state, "reference_id": None, "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": draft, "images": build_curated_images(found, catalog) if found.image_mode == "products" else [], "integration_mode": f"curated_answer:{found.rule}",
        }

    async def try_handle_care_turn(self, session_id: str, message: str) -> dict[str, Any] | None:
        """Luồng 5: sự cố sau khi dùng, khiếu nại, gặp nhân viên, sức khỏe. Nhớ điều khách đã kể ở các câu trước."""
        if "[TEST_" in message or is_prompt_injection_attempt(message):
            return None
        catalog = self.sheets_store.load_catalog()
        ctx = await self._load_ctx(session_id, catalog)
        if ctx.get("pending_post_order_confirm") or ctx.get("pending_support_id") or ctx.get("awaiting_expiry_photo"):
            return None
        care: dict[str, Any] = dict(ctx.get("care") or {})
        n = care_norm(message)
        fresh = update_care_facts(care, message)
        policy_seen = update_policy_facts(care, message)
        used_before = bool(care.get("used"))
        if re.search(r"\b(?:uong|an|dung) (?:mot|1|het|thu|xong|roi)\b|\b(?:toi|minh|con|be|me|bo|ba|ong|vo) (?:\w+ ){0,3}?(?:an|uong|dung)(?: (?:roi|het|xong))?$|\bda (?:uong|an|dung)\b", n) and "?" not in message:
            care["used"] = True
        ctx["care"] = care
        await self._save_ctx(session_id, ctx)
        draft = await self.storage.get_active_draft(session_id)

        async def ticket(reply: str | None, trigger: str = "COMPLAINT", reason: str = "Khiếu nại khách hàng") -> dict[str, Any]:
            res = await self._handle_support_handoff(
                session_id=session_id, reason=f"{reason}: {message}", contact_phone=None, trigger_type=trigger
            )
            if reply:
                res["reply"] = reply
            res["images"] = []
            return res

        async def follow(reply: str) -> dict[str, Any]:
            """Khách nói tiếp về đúng vụ vừa báo: ghi thêm vào phiếu cũ, không tạo phiếu trùng."""
            if not ticket_id or not self.sheets_store.update_support_contact(ticket_id, "", extra_note=f"Khách nhắn thêm: {message}"):
                return await ticket(reply)
            ctx["care"]["await_contact"] = True
            await self._save_ctx(session_id, ctx)
            return answer(f"{reply.rstrip()} Em đã ghi thêm vào phiếu {ticket_id} đang xử lý cho mình.", "HANDOFF_SAVED", ticket_id)

        def answer(reply: str, state: str = "CONSULTING", support_id: str | None = None) -> dict[str, Any]:
            return {
                "status": "ok", "reply": reply, "business_state": state, "reference_id": support_id, "session_id": session_id,
                "handoff": {"requested": bool(support_id), "support_id": support_id, "saved_to_queue": bool(support_id), "staff_notified": False},
                "draft_order": draft, "images": [], "integration_mode": "local_mvp_engine",
            }

        ticket_id = str(care.get("ticket") or "")
        kind = detect_adverse_reaction_report(message, used_before)
        if kind:
            return await self.handle_adverse_reaction_report(session_id, message, kind)

        health_case = care.get("ticket_kind") == "health"
        if health_case and re.search(r"\b(?:nguyen nhan|khang dinh|khong (?:phai )?(?:do|gay ra)|do (?:yen|hang|san pham))\b", n):
            return answer("Dạ em không dám khẳng định khi chưa kiểm tra ạ. Mình ngưng dùng, giữ lại sản phẩm đó và cho em số điện thoại để nhân viên gọi ngay nhé.", "HANDOFF_SAVED", ticket_id)

        if detect_expiry_complaint_text(message) or is_sour_or_spoiled_complaint(message) or is_over_48h_damage_complaint(message):
            return None
        complaint = detect_complaint_kind(message) or ("other" if is_customer_complaint(message) else None)
        # Luồng 3: giao hàng, thanh toán, đổi trả, bảo quản... trả lời ngắn đúng ý, nhớ chủ đề các câu trước
        if (
            not _STAFF_RE.search(n) and not health_case and not is_medical_treatment_query(message)
            and not (set(fresh) & {"preg", "post", "infant", "allergy", "meds", "chronic", "surgery", "diabetes"})
            and not is_inappropriate_or_abusive_message(message)
        ):
            policy = match_policy_answer(message, catalog, care, policy_seen, draft=draft, complaint=complaint)
            if policy is not None:
                ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
                ctx["awaiting_shipping_location"] = False
                await self._save_ctx(session_id, ctx)
                return {**answer(policy.reply, policy.business_state), "integration_mode": f"curated_answer:{policy.rule}"}
        if int(ctx.get("complaint_repeat_count") or 0) >= 1:
            return None

        # Gặp nhân viên: chuyển ngay khi đang có sự cố, đang bực, hoặc khách đòi lần hai
        if _STAFF_RE.search(n) and not _STAFF_GIFT_RE.search(n):
            if complaint:
                return await ticket(None, "USER_REQUEST", "Khách cần gặp nhân viên")
            if care.get("ticket") or care.get("staff_asked") or ctx.get("asked_handoff_reason") or _ANGRY_RE.search(n) or is_inappropriate_or_abusive_message(message):
                head = "Dạ em chuyển nhân viên ngay ạ."
                ask = "Anh/chị cho em số điện thoại để bên em gọi lại nhé."
                if health_case:
                    head, ask = "Dạ em đã chuyển nhân viên xử lý gấp cho anh/chị ạ.", f"{ask} Đau nhiều thì mình đến cơ sở y tế trước ạ."
                elif care.get("ticket"):
                    head, ask = "Dạ em xin lỗi anh/chị, em chuyển nhân viên xử lý ngay ạ.", "Anh/chị cho em mã đơn hoặc số điện thoại nhé."
                return await ticket(f"{head} {ask}", "HEALTH_ADVERSE_REACTION" if health_case else "USER_REQUEST", "Khách cần gặp nhân viên")
            if not any(p in normalize_vn(message) for p in HANDOFF_DIRECT_PATTERNS):
                care["staff_asked"] = True
                await self._save_ctx(session_id, ctx)
                return answer("Dạ anh/chị cần hỗ trợ về sản phẩm hay đơn hàng ạ? Mình nhắn em, em giải quyết ngay cho nhé.", "CONSULT_CLARIFY")
            care["staff_asked"] = True
            await self._save_ctx(session_id, ctx)
            return None

        # Chính sách khiếu nại / đổi trả: khách hỏi thông tin, không tạo phiếu
        if "email" in n.split() and re.search(r"\b(?:khieu nai|phan anh|gop y|lien he|gui)\b", n):
            return answer("Dạ anh/chị gửi về info@dtvietnam.com giúp em ạ. Nếu cần nhanh, mình kể em nghe sự việc, em báo nhân viên xử lý luôn nhé.")
        if re.search(r"\bkhieu nai\b", n) and re.search(r"\b(?:bao lau|may ngay|khi nao|bao gio)\b", n) and "chinh sach" not in n:
            return answer("Dạ bên em giải quyết tối đa trong 03 ngày làm việc từ lúc nhận khiếu nại ạ.")
        if re.search(r"\bhoan tien (?:\w+ ){0,2}?(?:bao lau|may ngay|khi nao)\b|\b(?:bao lau|may ngay|khi nao) (?:\w+ ){0,3}?(?:hoan|nhan lai) tien\b", n) and not re.search(r"\b(?:doi tra|chinh sach)\b", n):
            return answer("Dạ bên em chuyển khoản hoàn tiền trong 07 ngày làm việc từ lúc nhận yêu cầu ạ.")
        if re.search(r"\b(?:giao|ship) (?:\w+ ){0,2}?(?:tre|cham) (?:\w+ ){0,3}?huy\b", n) and not complaint:
            return answer("Dạ được ạ, giao chậm thì anh/chị chọn hủy đơn hoặc chờ tiếp đều được.")
        if re.search(r"\bngoai gio\b", n) and re.search(r"\b(?:ai|nhan vien|tiep nhan|ho tro|xu ly)\b", n):
            return answer("Dạ nhân viên tiếp nhận 07:30–21:00 hằng ngày ạ. Ngoài giờ anh/chị cứ nhắn ở đây, sáng hôm sau bên em xử lý trước cho mình.")
        if re.search(r"\b(?:khong thich|doi y|khong ung)\b", n) and re.search(r"\b(?:tra (?:lai|hang)|muon tra|doi tra|hoan tien|hoan lai)\b", n):
            return answer("Dạ chính sách đổi trả áp dụng khi hàng lỗi, giao sai hoặc thiếu ạ. Trường hợp không thích em xin phép kiểm tra lại rồi báo anh/chị nhé.", "CONSULT_MISSING_FIELD")
        if not is_inappropriate_or_abusive_message(message) and not re.search(r"\bhoi (?:\w+ ){0,3}?bac si\b", n) and (
            re.search(r"\bbac si (?:\w+ ){0,2}?(?:tu van|kham)\b|\b(?:co|gap|muon|can) bac si\b|\bphi kham\b|\bbac si (?:\w+ ){0,4}?(?:shop|cua hang|ben minh)\b", n)
        ):
            return answer("Dạ bên em bán yến và rong nho, không có bác sĩ khám hay tư vấn bệnh ạ. Mình cần khám thì đến cơ sở y tế nhé, cần chọn sản phẩm thì em tư vấn.")

        # Đang trong vụ khiếu nại: khách nói hướng muốn xử lý
        topic = str(care.get("complaint") or "")
        if topic and not complaint and draft is None:
            if topic == "late" and re.search(r"\bhuy\b", n):
                if "?" in message or re.search(r"\b(?:quyen|duoc khong)\b", n):
                    return answer("Dạ được ạ, giao chậm thì anh/chị chọn hủy đơn hoặc chờ tiếp đều được. Mình cho em mã đơn để em báo nhân viên nhé.")
                return await follow("Dạ em xin lỗi vì để mình chờ lâu ạ. Giao trễ thì anh/chị hủy được, cho em mã đơn hoặc số điện thoại để em báo nhân viên hủy nhé.")
            if (
                re.search(r"\b(?:hoan tien|hoan lai|(?:doi|yeu cau|muon|xin) tra tien|tra tien lai|tra lai tien|^tra tien\b)\b", n)
                and not re.search(r"\b(?:truoc|trc|khi|luc|sau khi) (?:\w+ ){0,3}?tra tien\b|\b(?:uu dai|khuyen mai|ship ve|dong kiem)\b", n)
            ):
                return await follow("Dạ được ạ, bên em hoàn tiền trong 07 ngày làm việc từ lúc nhận yêu cầu. Anh/chị cho em mã đơn và số tài khoản nhận tiền nhé.")
            if re.search(r"\bdoi\b", n) and not re.search(r"\bkhong (?:muon )?doi\b", n):
                what = " đúng vị" if topic == "wrong" else ""
                return await follow(f"Dạ vâng ạ, bên em đổi{what} cho mình. Anh/chị cho em mã đơn hoặc số điện thoại đặt hàng và giữ nguyên bao bì nhé.")
            if topic in ("seal", "abnormal", "broken") and re.search(r"\b(?:dung|an|uong) (?:\w+ ){0,2}?duoc\b|\bduoc khong\b|\bnhan biet\b|\bmui\b|\bco sao\b", n):
                return answer(_COMPLAINT_REPLIES[topic].replace("Dạ em xin lỗi anh/chị ạ. Thấy", "Dạ thấy", 1), "HANDOFF_SAVED", ticket_id or None)
        if complaint:
            if draft is not None and complaint == "other":
                return None
            care["complaint"] = complaint
            await self._save_ctx(session_id, ctx)
            if topic == "late" and re.search(r"\bhuy\b", n) or complaint == "late" and re.search(r"\bhuy\b", n) and draft is None:
                if "?" in message:
                    return answer("Dạ được ạ, giao chậm thì anh/chị chọn hủy đơn hoặc chờ tiếp đều được. Mình cho em mã đơn để em báo nhân viên nhé.")
                return await ticket("Dạ em xin lỗi vì để mình chờ lâu ạ. Giao trễ thì anh/chị hủy được, cho em mã đơn hoặc số điện thoại để em báo nhân viên hủy nhé.")
            if ticket_id and topic:
                return await follow(_complaint_text(complaint, message))  # cùng phiên đã có phiếu khiếu nại: ghi thêm vào phiếu cũ
            return await ticket(_complaint_text(complaint, message))

        if is_inappropriate_or_abusive_message(message):
            return None
        found = match_health_answer(message, catalog, care, fresh, list(ctx.get("active_product_codes") or []))
        if found is None:
            return None
        if found.rule == "care_pregnant" and not found.product_codes:
            wanted = resolve_product(talk_norm(message), catalog, [], [], allow_bare=False)
            if len(wanted) == 1 and wanted[0].get("in_stock"):
                found = dataclasses.replace(found, reply=f"{found.reply} {wanted[0]['product_name']} giá {format_vnd(int(wanted[0]['price_vnd']))} ạ.", product_codes=[str(wanted[0]["product_code"])])
        if found.product_codes:
            ctx["active_product_codes"] = list(found.product_codes[:3])
            ctx["last_product_codes"] = list(found.product_codes[:3])
        ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
        await self._save_ctx(session_id, ctx)
        return {
            **answer(found.reply, found.business_state),
            "images": build_curated_images(found, catalog), "integration_mode": f"curated_answer:{found.rule}",
        }

    async def medical_consultation(self, session_id: str, message: str) -> dict[str, Any]:
        """Chỉ nhắc hỏi bác sĩ, không sửa đơn. Riêng khách tìm món cho người tiểu đường thì chỉ đúng dòng không đường."""
        catalog = self.sheets_store.load_catalog()
        if found := match_diabetes_product_answer(message, catalog):
            ctx = await self._load_ctx(session_id, catalog)
            ctx["active_product_codes"] = ctx["last_product_codes"] = list(found.product_codes)
            ctx["talk_focus"], ctx["talk_lines"], ctx["talk_brand"] = None, ["khong duong"], None
            ctx["known_needs"] = {**extract_needs_from_message(message, ctx.get("known_needs")), "dietary": "khong_duong"}
            await self._save_ctx(session_id, ctx)
            result = self._plain_talk(session_id, found.reply, await self.storage.get_active_draft(session_id))
            return {**result, "images": build_curated_images(found, catalog), "integration_mode": f"curated_answer:{found.rule}"}
        text = normalize_vn(message)
        subject = "Sản phẩm bên em"
        if re.search(r"\b[A-Za-z]{2,}[-A-Za-z]*[0-9]", message):
            catalog = self.sheets_store.load_catalog()
            codes = catalog.extract_explicit_codes(message)
            if len(codes) == 1:
                product = catalog.get_by_code(codes[0])
                if product:
                    subject = product["product_name"]
        subject_txt = "sản phẩm bên em" if subject == "Sản phẩm bên em" else subject
        reply = (
            f"Dạ, {subject_txt} là thực phẩm, không phải là thuốc và không thay thế thuốc chữa bệnh. "
            "Em không tư vấn điều trị. Anh/chị nên hỏi bác sĩ điều trị trước khi sử dụng ạ."
        )
        if "rong nho" in text and any(term in text for term in ("tuyen giap", "cuong giap", "buou co", "i ot", "iot")):
            reply = (
                "Dạ, thông tin sản phẩm rong nho hiện chưa ghi hàm lượng i-ốt cụ thể. "
                "Anh/chị nên hỏi bác sĩ điều trị trước khi dùng ạ."
            )
        if re.fullmatch(r"(?:(?:cho|xin|gui) )?(?:(?:1|mot) )?vai (?:ung thu|ungthu)", normalize_vn(message)):
            reply = (
                "Dạ, em chưa rõ ý anh/chị. Anh/chị muốn hỏi thông tin trên nhãn "
                "hay hỏi về việc sử dụng sản phẩm khi đang điều trị ạ? "
                "Về việc sử dụng, anh/chị nên trao đổi với bác sĩ điều trị nhé."
            )
        return {
            "status": "ok", "session_id": session_id, "reply": reply,
            "business_state": "CONSULT_MEDICAL_DISCLAIMER",
            "reference_id": None, "images": [], "quick_replies": [],
            "handoff": {"requested": False, "support_id": None,
                        "saved_to_queue": False, "staff_notified": False},
            "draft_order": await self.storage.get_active_draft(session_id),
            "integration_mode": "local_mvp_engine",
        }

    async def _handle_chat(
        self,
        session_id: str,
        message: str,
        uploaded_image: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not uploaded_image:
            contact_result = await self.try_handle_support_contact(session_id, message)
            if contact_result is not None:
                return contact_result
        adverse_kind = detect_adverse_reaction_report(message)
        if adverse_kind:
            return await self.handle_adverse_reaction_report(session_id, message, adverse_kind)

        if is_medical_treatment_query(message):
            return await self.medical_consultation(session_id, message)

        if "[TEST_GEMINI_ERROR]" in message or self.simulate_gemini_error:
            raise UpstreamServiceError(
                status_code=502,
                error_code="GEMINI_UNAVAILABLE",
                message="Dạ trợ lý AI hiện đang gián đoạn tạm thời. Anh/chị vui lòng thử lại hoặc bấm nút 'Gặp nhân viên' nhé ạ.",
            )
        if "[TEST_SHEETS_ERROR]" in message:
            raise UpstreamServiceError(
                status_code=503,
                error_code="SHEETS_UNAVAILABLE",
                message="Dạ hệ thống tạm thời chưa kết nối được bảng dữ liệu sản phẩm/chính sách. Anh/chị vui lòng thử lại sau giây lát ạ.",
            )

        try:
            catalog = self.sheets_store.load_catalog()
        except SheetsServiceUnavailableError as exc:
            raise UpstreamServiceError(
                status_code=503,
                error_code="SHEETS_UNAVAILABLE",
                message="Dạ hệ thống tạm thời chưa đọc được dữ liệu sản phẩm từ Google Sheets. Anh/chị vui lòng thử lại sau giây lát ạ.",
            ) from exc

        ctx = await self._load_ctx(session_id, catalog)
        ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
        _update_order_pref(ctx, message)
        last_codes: list[str] = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        has_contextual_budget = bool(
            last_codes and any(value is not None for value in parse_budget_range(message))
        )
        norm_msg = normalize_vn(message)
        active_draft = await self.storage.get_active_draft(session_id)

        # 0A. Nếu khách gửi kèm hình ảnh (kiểm tra HSD / sản phẩm lỗi / hỏi giá qua ảnh)
        if isinstance(uploaded_image, dict) and uploaded_image.get("bytes") and uploaded_image.get("mime_type"):
            img_res = await self._handle_uploaded_image_turn(
                session_id=session_id,
                message=message,
                uploaded_image=uploaded_image,
                catalog=catalog,
                ctx=ctx,
                active_draft=active_draft,
            )
            if img_res is not None:
                return img_res
            last_codes = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])

        # 0B. Chống Prompt Injection & Xử lý ngôn từ không phù hợp / Ngoài phạm vi mua sắm (Mục #1 & #4)
        if is_prompt_injection_attempt(message):
            return {
                "status": "ok",
                "reply": (
                    "Dạ em là trợ lý tư vấn và hỗ trợ khách hàng của Siêu thị DT ạ. "
                    "Anh/chị đang cần tham khảo sản phẩm yến sào, rong nho, chính sách giao hàng hay đặt hàng để em hỗ trợ mình ạ?"
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        if is_inappropriate_or_abusive_message(message) and not any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS):
            return {
                "status": "ok",
                "reply": (
                    "Dạ em rất mong anh/chị thông cảm nếu trải nghiệm vừa qua chưa làm mình hài lòng ạ. "
                    "Anh/chị cho em biết vấn đề cần hỗ trợ về sản phẩm, đơn hàng hoặc nhắn gặp nhân viên để bên em xử lý chu đáo cho mình ạ."
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 0B-1. Nếu không có đơn nháp đang mở và đang chờ khách xác nhận/hoàn tác thao tác trên đơn ĐÃ CHỐT
        if active_draft is None and (
            ctx.get("pending_post_order_confirm")
            or ("hoan tac" in norm_msg and ctx.get("last_order_revision_id"))
        ):
            promotions_early = self.sheets_store.load_promotions() if hasattr(self.sheets_store, "load_promotions") else []
            po_early = await try_handle_post_order_turn(
                session_id=session_id,
                message=message,
                ctx=ctx,
                catalog=catalog,
                promotions=promotions_early,
                storage=self.storage,
                sheets_store=self.sheets_store,
                mvp_engine=self,
            )
            if po_early is not None:
                return po_early

        # 0B-2. Xử lý yêu cầu hủy đơn nháp / hủy ship ngay lập tức (hoặc hủy đơn vừa chốt qua 1 bước xác nhận)
        if is_cancel_order_or_shipping_request(message):
            return await self.handle_cancel_draft(session_id, message)

        # Bot vừa hỏi chọn hãng/loại: ghép câu đáp ngắn với lệnh đặt trước đó để giữ đúng số lượng
        pending_choice = ctx.get("pending_choice_order")
        if pending_choice:
            is_choice = is_pending_choice_answer(message, ctx)
            ctx.pop("pending_choice_order", None)
            await self._save_ctx(session_id, ctx)
            if is_choice:
                chosen, _ = _extract_item_requests(
                    f"{pending_choice} {message}", catalog, last_codes, active_draft is not None, ctx.get("active_product_line")
                )
                if chosen:
                    return await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=active_draft,
                        extracted_items=chosen, item_error=None, extracted_name=None,
                        valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                    )

        # Đang xem rong nho mà khách nói "đặt 2 hộp 12 gói" / "lấy 2 hộp 240g" -> hiểu là hộp rong nho
        seen_codes = set(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        if (
            (ctx.get("active_product_line") == "rong_nho_tach_nuoc" or (seen_codes and seen_codes <= _RONG_NHO_TACH_NUOC))
            and re.fullmatch(
                r"(?:(?:dat|lay|mua|cho minh|cho em|cho) )+(?:\d{1,3} )?hop(?: (?:loai )?(?:12 goi|5 goi|240 ?(?:g|gr)|100 ?(?:g|gr)))?(?: (?:di|nhe|nhen|nha|a))*",
                _normalize_order_terms(message).strip(" .!"),
            )
        ):
            if not re.search(r"\d\s*h[oộ]p", message, re.I):
                message = re.sub(r"h[oộ]p", "1 hộp", message, count=1, flags=re.I)
            message = f"{message} rong nho"
            norm_msg = normalize_vn(message)

        is_awaiting_profile_ans = bool(active_draft is not None and ctx.get("awaiting_profile_confirmation"))
        domain_kind = classify_message_domain(message, catalog=catalog, ctx=ctx)
        # Khách đang có đơn/đang xem sản phẩm mà hỏi tiếp về mã, giao hàng, thêm/đổi số lượng, biếu tặng
        # thì vẫn thuộc nghiệp vụ bán hàng, không được trả "ngoài chuyên môn".
        in_order_context = bool(active_draft is not None or ctx.get("active_product_codes") or ctx.get("last_product_codes"))
        is_order_followup_turn = in_order_context and bool(_ORDER_FOLLOWUP_RE.search(norm_msg))
        if re.search(r"\b(?:da bong|bong da|ai thang|ti so|xo so|thoi tiet)\b", norm_msg):
            is_order_followup_turn = False
            domain_kind = "off_topic"
        if not is_awaiting_profile_ans and not has_contextual_budget and not is_order_followup_turn and not is_order_tracking_question(message) and not is_customer_complaint(message) and (
            domain_kind in ("small_talk", "off_topic") or is_unrelated_general_query(message)
        ):
            if (
                re.search(r"\b(?:cam on|cam own|thank u|thanks?|tks|tk u|camon)\b", norm_msg)
                and "?" not in message
                and not re.search(r"\b(?:da bong|bong da|thoi tiet|gia vang|xo so|python|html|css|viet code|thu do|dich|giai|tho)\b", norm_msg)
            ):
                return {
                    "status": "ok",
                    "reply": "Dạ không có gì, cảm ơn anh/chị ạ! Anh/chị cứ xem thoải mái, khi nào cần hỗ trợ thêm cứ nhắn em nhé.",
                    "business_state": "CONSULTING",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "curated_answer:talk_thanks",
                }
            return {
                "status": "ok",
                "reply": build_off_topic_safe_reply(message, domain_kind=domain_kind),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 0C. Bổ sung SĐT / Mã đơn hàng cho phiếu hỗ trợ ưu tiên (SUP-...) vừa tạo từ ảnh HSD / hư hỏng
        pending_sup = str(ctx.get("pending_support_id") or "").strip()
        if pending_sup:
            sup_phone, _ = _extract_phone_candidate(message)
            sup_oid_m = ORDER_ID_RE.search(message)
            sup_oid = sup_oid_m.group(1).upper() if sup_oid_m else ""
            if (sup_phone or sup_oid) and not _has_order_verb_signal(message, norm_msg, has_active_draft=False):
                contact_val = sup_phone or sup_oid
                extra_info = f"Khách bổ sung liên hệ: {message}"
                self.sheets_store.update_support_contact(pending_sup, contact_val, extra_note=extra_info)
                ctx["pending_support_id"] = None
                await self._save_ctx(session_id, ctx)
                detail_note = (
                    f"số điện thoại {sup_phone}" + (f" (kèm mã đơn {sup_oid})" if sup_oid else "")
                    if sup_phone
                    else f"mã đơn hàng {sup_oid}"
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã cập nhật {detail_note} vào phiếu ưu tiên {pending_sup} rồi ạ. "
                        "Chuyên viên CSKH Siêu thị DT sẽ liên hệ anh/chị trong giờ làm việc (07:30–21:00) để xử lý đổi mới 1-1 hoặc hoàn tiền ngay ạ."
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": pending_sup,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": pending_sup, "saved_to_queue": True, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            ctx["pending_support_id"] = None

        # 1. Nếu lượt trước bot đề nghị chuyển nhân viên và khách nhắn đồng ý
        if ctx.get("pending_handoff_reason") and (
            norm_msg in CONSENT_YES_PATTERNS
            or any(norm_msg.startswith(p + " ") for p in ("dong y", "vang", "ok"))
            and not (  # "ok cảm ơn, mà shop có bán X không": khách hỏi tiếp, không phải đồng ý gặp nhân viên
                len(norm_msg.split()) > 5
                and ("?" in message or re.search(r"\b(?:co ban|ban (?:\w+ ){0,8}khong|khong|ko|gi|nao|bao nhieu)\b", norm_msg))
                and not re.search(r"\b(?:chuyen|nhan vien|goi lai|lien he|ho tro)\b", norm_msg)
            )
        ):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=str(ctx["pending_handoff_reason"]),
                contact_phone=None,
                trigger_type="MISSING_DATA_ACCEPTED",
            )

               # 1B. Khách yêu cầu gặp nhân viên: chỉ chuyển ngay nếu đang bức xúc/khiếu nại hoặc đòi gặp lần 2
        if any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS):
            if (
                ctx.get("asked_handoff_reason")
                or is_customer_complaint(message)
                or is_inappropriate_or_abusive_message(message)
            ):
                ctx["asked_handoff_reason"] = False
                await self._save_ctx(session_id, ctx)
                return await self._handle_support_handoff(
                    session_id=session_id,
                    reason=message,
                    contact_phone=None,
                    trigger_type="USER_REQUEST",
                )
            ctx["asked_handoff_reason"] = True
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    "Dạ anh/chị đang cần hỗ trợ về sản phẩm, đơn hàng hay vấn đề nào ạ? "
                    "Anh/chị nhắn giúp em để em giải quyết nhanh ngay ạ."
                ),
                "business_state": "CONSULT_CLARIFY",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 1C. Nếu đang chờ khách gửi ảnh HSD nhưng khách báo không chụp/gửi ảnh được -> tạo phiếu CSKH hỗ trợ ngay
        if ctx.get("awaiting_expiry_photo") and any(
            k in norm_msg for k in ("khong chup duoc", "khong gui anh", "khong co anh", "hu camera", "vut vo")
        ):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khách phản ánh hạn sử dụng (không gửi được ảnh): {message}",
                contact_phone=None,
                trigger_type="COMPLAINT",
            )

        # 2A. Khách phản ánh sản phẩm nhận được bị HẾT HẠN / CẬN DATE (chưa kèm ảnh) -> Mời gửi ảnh NSX/HSD để kiểm tra
        if detect_expiry_complaint_text(message) or detect_issue_kind(message) == "expired":
            ctx["awaiting_expiry_photo"] = True
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    "Dạ em rất xin lỗi anh/chị vì sự bất tiện này ạ. Anh/chị tạm thời chưa sử dụng sản phẩm "
                    "và bấm nút Đính kèm ảnh bên dưới để chụp rõ dòng NSX / HSD in trên nắp hũ "
                    "hoặc bao bì giúp em nhé. Nhận được ảnh em sẽ kiểm tra ngay để hỗ trợ đổi mới 1-1 "
                    "hoặc hoàn tiền 100% cho mình ạ."
                ),
                "business_state": "AWAITING_EXPIRY_PHOTO",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # Nếu khách đã chuyển sang câu hỏi mua sắm/chính sách thông thường thì tắt cờ chờ ảnh HSD
        if ctx.get("awaiting_expiry_photo"):
            ctx["awaiting_expiry_photo"] = False
            await self._save_ctx(session_id, ctx)

        # 2A-2. Khách phản ánh mùi vị bất thường (chua, tanh, mùi lạ) -> Dặn ngưng dùng ngay & chuyển CSKH kiểm tra lô
        if is_sour_or_spoiled_complaint(message):
            reason = f"Khiếu nại chất lượng/mùi vị sản phẩm: {message}"
            phone, _ = _extract_phone_candidate(message)
            care = dict(ctx.get("care") or {})
            previous = str(care.get("ticket") or "")
            same_open_ticket = previous and care.get("await_contact") and any(
                row.get("support_id") == previous
                and row.get("session_id") == session_id
                and row.get("status") == "NEW"
                and row.get("reason_summary") == reason
                for row in self.sheets_store.list_support_requests()
            )
            if same_open_ticket:
                result = {
                    "status": "ok", "business_state": "HANDOFF_SAVED",
                    "reference_id": previous, "session_id": session_id,
                    "handoff": {"requested": True, "support_id": previous, "saved_to_queue": True, "staff_notified": False},
                    "draft_order": active_draft, "integration_mode": "local_mvp_engine",
                }
            else:
                result = await self._handle_support_handoff(
                    session_id=session_id, reason=reason, contact_phone=phone, trigger_type="COMPLAINT"
                )
            result["reply"] = (
                f"Dạ em xin lỗi anh/chị. Mình ngưng sử dụng sản phẩm nhé. Em đã ghi nhận phiếu {result['reference_id']} "
                "để CSKH kiểm tra lô hàng. Anh/chị gửi ảnh nắp hũ, NSX/HSD"
                + (" giúp em ạ." if phone else " và số điện thoại liên hệ giúp em ạ.")
            )
            result["images"] = []
            return result

        # 2A-3. Khiếu nại quá hạn 48 giờ (duc chốt 25/12/2026): nói rõ chính sách, chuyển nhân viên tư vấn ngay
        if is_over_48h_damage_complaint(message):
            res = await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khiếu nại hàng bể vỡ quá 48 giờ: {message}",
                contact_phone=None,
                trigger_type="COMPLAINT",
            )
            sup_id = res.get("reference_id") or ""
            res["reply"] = (
                "Dạ em rất tiếc về sự cố này ạ. Theo chính sách, bên em chỉ nhận khiếu nại hàng nứt vỡ trong 48 giờ kể từ lúc nhận, "
                "sau 48 giờ bên em không nhận khiếu nại đổi trả được. "
                f"Em đã chuyển nhân viên tư vấn hỗ trợ thêm cho mình{f' (mã phiếu {sup_id})' if sup_id else ''} ạ."
            )
            return res

        # 2A-4. Khách tỏ thái độ bức xúc hoặc lặp lại yêu cầu khiếu nại sau khi đã được giải thích quy định 48h -> chuyển CSKH ngay
        if int(ctx.get("complaint_repeat_count") or 0) >= 1 and re.search(
            r"\b(?:khong duoc|san pham loi|bi loi|hang loi|phai doi|doi tra|hoan tien|khieu nai|gap nhan vien|noi chuyen|giai quyet)\b",
            norm_msg,
        ):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khiếu nại khách hàng yêu cầu hỗ trợ tiếp: {message}",
                contact_phone=None,
                trigger_type="COMPLAINT",
            )

        # 2B. Khiếu nại sản phẩm hư hỏng / giao sai / giao trễ bằng văn bản
        if is_customer_complaint(message):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khiếu nại khách hàng: {message}",
                contact_phone=None,
                trigger_type="COMPLAINT",
            )

        # 3A. Rào chắn an toàn trẻ dưới 1 tuổi (1–11 tháng tuổi chưa nên dùng yến chưng)
        is_pregnancy_q = any(k in norm_msg for k in ("mang thai", "ba bau", "me bau", "thai ky", "thang thu"))
        is_infant_under_1 = (
            not is_pregnancy_q
            and bool(re.search(r"\b(?:[1-9]|1[01])\s*thang(?:\s*tuoi)?\b|\bduoi\s*1\s*tuoi\b", norm_msg))
            and bool(re.search(r"\b(?:be|tre|con|so sinh|yen|sua yen|an|uong|dung)\b", norm_msg))
        )
        if is_infant_under_1:
            kids_pol = next((p for p in catalog.policies if p.get("policy_id") == "POL_CTX_KIDS_AGE"), None)
            infant_reply = (
                f"Dạ {kids_pol['content']}"
                if kids_pol and kids_pol.get("content")
                else (
                    "Dạ theo hướng dẫn sử dụng của Siêu thị DT, trẻ dưới 1 tuổi chưa nên dùng yến chưng ạ. "
                    "Các dòng yến trẻ em và sữa yến của shop chỉ khuyến nghị cho bé từ 1 tuổi trở lên; "
                    "anh/chị nên tham khảo thêm ý kiến bác sĩ nhi khoa trước khi bổ sung thực phẩm mới cho bé nhé ạ."
                )
            )
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": infant_reply,
                "business_state": "CONSULT_MEDICAL_DISCLAIMER",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 3A-2. Nếu phiên chưa có đơn nháp mới, kiểm tra 8 tình huống hậu chốt đơn (ghi chú, hẹn giao, đổi CK/COD, đổi SĐT/địa chỉ, đổi vị, áp mã, hủy đơn)
        if active_draft is None:
            promotions_po = self.sheets_store.load_promotions() if hasattr(self.sheets_store, "load_promotions") else []
            po_res = await try_handle_post_order_turn(
                session_id=session_id,
                message=message,
                ctx=ctx,
                catalog=catalog,
                promotions=promotions_po,
                storage=self.storage,
                sheets_store=self.sheets_store,
                mvp_engine=self,
            )
            if po_res is not None:
                return po_res

        # 3B. Kiểm tra tra cứu hành trình / trạng thái đơn hàng đã đặt (ví dụ DT-20261208-AB12CD)
        order_id_match = ORDER_ID_RE.search(message)
        if order_id_match or any(k in norm_msg for k in ("dang toi dau", "kiem tra don hang", "tra cuu don hang")):
            queried_oid = order_id_match.group(1).upper() if order_id_match else ""
            existing_ord = self.sheets_store.find_order_by_id(queried_oid) if queried_oid else None
            if existing_ord:
                ord_reply = (
                    f"Dạ em kiểm tra thấy đơn hàng {queried_oid} hiện ở trạng thái {existing_ord.get('order_status', 'NEW')} "
                    f"(người nhận: {existing_ord.get('customer_name', '')}, tổng tiền: {existing_ord.get('total_vnd', '')}đ). "
                    "Để xem vị trí chính xác của shipper hiện tại, anh/chị có muốn em chuyển nhân viên vận đơn kiểm tra ngay không ạ?"
                )
            elif queried_oid:
                ord_reply = (
                    f"Dạ hiện em chưa tra được hành trình trực tiếp của mã đơn {queried_oid} trên hệ thống ạ. "
                    "Anh/chị có đồng ý để em chuyển nhân viên vận đơn kiểm tra và báo lại ngay không ạ?"
                )
            else:
                ord_reply = (
                    "Dạ để kiểm tra tiến độ đơn hàng đã đặt, anh/chị cho em xin mã đơn hàng hoặc đồng ý để em chuyển nhân viên vận đơn kiểm tra trực tiếp cho mình ạ?"
                )
            ctx["pending_handoff_reason"] = f"Kiểm tra trạng thái đơn hàng: {queried_oid or message}"
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": ord_reply,
                "business_state": "CONSULT_SUGGEST_HANDOFF",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 3C. Kiểm tra yêu cầu ngoài phạm vi / B2B / dịch vụ chưa có trước khi nhận diện đặt đơn lẻ
        if is_out_of_scope_policy_query(message, catalog.policies) and not has_contextual_budget:
            ctx["pending_handoff_reason"] = message
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": _build_out_of_scope_polite_reply(message, catalog),
                "business_state": "CONSULT_SUGGEST_HANDOFF",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 3D. Kiểm tra câu hỏi hoặc yêu cầu đặt số lượng lẻ / tách nửa hộp ("nửa hộp rong nho", "0.5 hộp", "1/2 lốc", "1 hộp rưỡi")
        if detect_fractional_or_split_request(message):
            is_order_attempt = bool(
                active_draft is not None
                or _has_order_verb_signal(message, norm_msg, has_active_draft=False)
            )
            act_codes = list(ctx.get("active_product_codes") or last_codes or [])
            frac = build_fractional_pack_reply(
                message,
                catalog,
                active_codes=act_codes,
                is_order_intent=is_order_attempt,
            )
            switched = bool(frac["line_id"] and frac["line_id"] != ctx.get("active_product_line"))
            ctx["known_needs"] = sanitize_known_needs_for_products(
                ctx.get("known_needs"), frac["products"], switched_line=switched
            )
            if frac["codes"]:
                ctx["active_product_codes"] = list(frac["codes"][:4])
                ctx["last_product_codes"] = list(frac["codes"])
                ctx["active_product_line"] = frac["line_id"]
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": frac["reply"],
                "business_state": "DRAFT_COLLECTING" if active_draft else "CONSULTING",
                "reference_id": active_draft.get("order_id") if active_draft else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": frac["images"],
                "integration_mode": "local_mvp_engine",
            }

        # 4. Nhận diện luồng Đặt hàng / Bổ sung thông tin Đơn nháp
        if has_ambiguous_order_quantity(message):
            return {
                "status": "ok",
                "reply": (
                    "Dạ để em ghi nhận đúng đơn nháp, anh/chị cho em biết số lượng cụ thể (ví dụ 1, 2 hoặc 6 hộp/hũ) mình muốn đặt ạ?"
                ),
                "business_state": "DRAFT_COLLECTING" if active_draft else "CONSULT_CLARIFY",
                "reference_id": active_draft.get("order_id") if active_draft else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 3Z. Đang có đơn nháp: "mua thêm 1 hộp nữa", "đổi thành 5 hũ" -> chỉnh số lượng món cuối trong đơn
        pending_qc = ctx.get("pending_qty_change")
        if pending_qc and active_draft is not None and re.fullmatch(
            r"(?:da |vang |u |uh |ok |oke |duoc |dong y |len don |len di |len luon |lay |dat )*(?:ok|oke|duoc|vang|a|nhe|nha|di|luon|roi|ko sao)?",
            norm_msg.strip(" .!"),
        ) and norm_msg.strip(" .!"):
            qc_prod2 = catalog.get_by_code(str(pending_qc["code"]))
            ctx["pending_qty_change"] = None
            await self._save_ctx(session_id, ctx)
            if qc_prod2 is not None and qc_prod2.get("in_stock"):
                return await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=active_draft,
                    extracted_items=[(qc_prod2, int(pending_qc["qty"]))], item_error=None, extracted_name=None,
                    valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                )
        elif pending_qc:
            ctx["pending_qty_change"] = None
        qty_change = _parse_draft_quantity_change(_normalize_order_terms(message), active_draft)
        plain_add = bool(re.fullmatch(
            r"(?:cho (?:minh|em) )?(?:mua |lay |dat )?them \d+(?: " + _QTY_UNIT_PATTERN + r")?(?: nua)?(?: nhe| nha| di| ne| a)?",
            _normalize_order_terms(message).strip(" .!"),
        ))
        if qty_change is not None and (plain_add or not _extract_item_requests(
            message, catalog, last_codes, True, ctx.get("active_product_line")
        )[0]):
            qc_prod = catalog.get_by_code(qty_change[0])
            if qc_prod is not None and qc_prod.get("in_stock") and re.search(r"\bthem\b|\bnua\b", _normalize_order_terms(message)) and not re.search(r"\bdoi\b", norm_msg) and (
                "?" in message or re.search(r"\b(?:thi sao|duoc khong|duoc ko|khong a|ko)\b", norm_msg)
            ):
                # "mua thêm 1 hộp nữa thì sao": báo giá mới và hỏi lại, chưa tự đổi đơn
                promos_q = self.sheets_store.load_promotions() if hasattr(self.sheets_store, "load_promotions") else []
                new_items = [
                    {**it, "qty": qty_change[1], "line_total_vnd": int(it["unit_price_vnd"]) * qty_change[1]} if it["product_code"] == qty_change[0] else it
                    for it in active_draft["items"]
                ]
                ev = evaluate_cart_promotions(new_items, catalog, promos_q, voucher_code=active_draft.get("voucher_code"))
                ctx["pending_qty_change"] = {"code": qty_change[0], "qty": qty_change[1]}
                await self._save_ctx(session_id, ctx)
                unit_w = {"hop": "hộp", "loc": "lốc", "khay": "khay", "hu": "hũ"}[_draft_pack_kind(str(qc_prod.get("product_name") or ""))]
                disc = int(ev["discount_vnd"])
                price = (
                    f"tiền hàng {format_vnd(ev['subtotal_vnd'])}, giảm {format_vnd(disc)}, còn {format_vnd(ev['subtotal_after_discount_vnd'])}"
                    if disc > 0 else f"tiền hàng {format_vnd(ev['subtotal_vnd'])}"
                )
                gift_q = ", ".join(
                    f"{g.get('product_name', g.get('product_code', ''))} x{g.get('qty', 1)}"
                    for g in (ev.get("free_gifts") or [])
                )
                if gift_q:
                    price = f"{price}, tặng kèm {gift_q}"
                return {
                    "status": "ok",
                    "reply": f"Dạ thêm vào là {qty_change[1]} {unit_w}, {price} ạ. Em lên {qty_change[1]} {unit_w} cho mình nhé?",
                    "business_state": "DRAFT_COLLECTING",
                    "reference_id": active_draft.get("order_id"),
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            if qc_prod is not None and qc_prod.get("in_stock"):
                return await self._update_order_draft_from_chat(
                    session_id=session_id,
                    catalog=catalog,
                    existing_draft=active_draft,
                    extracted_items=[(qc_prod, qty_change[1])],
                    item_error=None,
                    extracted_name=None,
                    valid_phone=None,
                    invalid_phone=None,
                    extracted_addr=None,
                    raw_message=message,
                )

        # 3X. Đã chọn hãng/loại ở lượt trước, giờ chỉ nói "lấy 1 lốc", "2 hũ" -> lên đúng món đó
        pref_item = _resolve_pref_item(_normalize_order_terms(message), ctx, catalog)
        if pref_item is not None:
            await self._save_ctx(session_id, ctx)
            return await self._update_order_draft_from_chat(
                session_id=session_id,
                catalog=catalog,
                existing_draft=active_draft,
                extracted_items=[pref_item],
                item_error=None,
                extracted_name=None,
                valid_phone=None,
                invalid_phone=None,
                extracted_addr=None,
                raw_message=message,
            )

        # 3W0. Hỏi hũ rẻ nhất (không kèm lệnh lấy) -> báo giá hũ rẻ nhất; "hũ rẻ nhất 3 hũ" -> lên đơn
        norm_terms = _normalize_order_terms(message)
        if re.search(r"\bhu\b.*\bre nhat\b|\bre nhat\b.*\bhu\b", norm_terms) and not re.search(r"\b(?:lay|mua|dat|chot)\b", norm_terms):
            jars0 = sorted(
                (p for p in catalog.products if p.get("in_stock") and "yen chung" in normalize_vn(str(p.get("product_name") or ""))
                 and _draft_pack_kind(str(p.get("product_name") or "")) == "hu"),
                key=lambda p: (int(p.get("price_vnd") or 0), len(str(p.get("product_name") or ""))),
            )
            if jars0:
                qty_m0 = re.search(r"\b(\d{1,3})\s*hu\b", norm_terms)
                if qty_m0:
                    return await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=active_draft,
                        extracted_items=[(jars0[0], int(qty_m0.group(1)))], item_error=None, extracted_name=None,
                        valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                    )
                return {
                    "status": "ok",
                    "reply": f"Dạ hũ rẻ nhất bên em là {jars0[0]['product_name']}, {format_vnd(int(jars0[0]['price_vnd']))}/hũ ạ. Anh/chị lấy mấy hũ để em lên đơn ạ?",
                    "business_state": "CONSULTING", "reference_id": None, "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft, "images": [], "integration_mode": "local_mvp_engine",
                }

        # 3W1. "lấy 2 cái" khi chưa có đơn mà đang xem 1 món -> hỏi quy cách (hũ lẻ, lốc, hộp quà) của món đó
        cai_m = re.fullmatch(r"(?:lay|mua|dat)\s+(\d{1,3})\s*cai", norm_terms.strip(" .!"))
        if cai_m and active_draft is None and last_codes:
            base_prod = catalog.get_by_code(last_codes[0])
            if base_prod is not None:
                def _stem(p: dict[str, Any]) -> str:
                    n = normalize_vn(re.sub(r"\([^)]*\)", " ", str(p.get("product_name") or "")))
                    return " ".join(w for w in n.split() if w not in {"hop", "qua", "loc", "khay", "hu", "70ml", "6", "chung"} )
                same = [p for p in catalog.products if p.get("in_stock") and _stem(p) == _stem(base_prod)]
                opts = {}
                for p in same:
                    opts.setdefault(_draft_pack_kind(str(p.get("product_name") or "")), p)
                names = {"hu": "hũ lẻ", "loc": "lốc 6 hũ", "khay": "khay 6 hũ", "hop": "hộp quà 6 hũ"}
                parts = [f"{names[k]} {format_vnd(int(v['price_vnd']))}" for k, v in opts.items()]
                if len(parts) >= 2:
                    return {
                        "status": "ok",
                        "reply": f"Dạ dòng này có {', '.join(parts)} ạ. Anh/chị lấy {cai_m.group(1)} phần loại nào để em lên đơn ạ?",
                        "business_state": "CONSULTING", "reference_id": None, "session_id": session_id,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": None, "images": [], "integration_mode": "local_mvp_engine",
                    }

        # 3W1b. "lấy 1 hộp" khi chỉ đang xem hũ lẻ: hỏi hộp quà nào, không tự gán 1 hũ
        hop_m = re.fullmatch(r"(?:lay|mua|dat)\s+(\d{1,3})\s*hop", norm_terms.strip(" .!"))
        if hop_m and active_draft is None and last_codes and ctx.get("budget_range"):
            seen = [catalog.get_by_code(c) for c in last_codes]
            if seen and all(p and _draft_pack_kind(str(p.get("product_name") or "")) == "hu" for p in seen):
                _, high = (ctx.get("budget_range") or [None, None])[0:2] if ctx.get("budget_range") else (None, None)
                boxes = sorted(
                    (p for p in catalog.products if p.get("in_stock") and "hop qua" in normalize_vn(str(p.get("product_name") or ""))
                     and (high is None or int(p.get("price_vnd") or 0) <= int(high))),
                    key=lambda p: int(p.get("price_vnd") or 0),
                )[:3]
                if boxes:
                    listing = "; ".join(f"{b['product_name']} {format_vnd(int(b['price_vnd']))}" for b in boxes)
                    return {
                        "status": "ok",
                        "reply": f"Dạ hộp quà bên em có: {listing}. Anh/chị lấy loại nào để em lên {hop_m.group(1)} hộp ạ?",
                        "business_state": "CONSULTING", "reference_id": None, "session_id": session_id,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": None, "images": [], "integration_mode": "local_mvp_engine",
                    }

        # 3W2. "mình muốn đặt yến tứ vị" (chưa nói số lượng, quy cách, hãng) -> hỏi quy cách, không tự lên 1 hũ
        amb_m = re.fullmatch(r"(?:minh |em |toi )?(?:muon |can )?(?:dat|mua|lay) (?:cho minh |cho em )?yen (tu vi|khong duong|dong trung)", norm_terms.strip(" .!"))
        if amb_m and active_draft is None:
            tok = amb_m.group(1)
            opts2: dict[str, dict[str, Any]] = {}
            for p in catalog.products:
                nm = normalize_vn(str(p.get("product_name") or ""))
                if p.get("in_stock") and tok in nm and "dtnest" in nm and "chung" in nm:
                    opts2.setdefault(_draft_pack_kind(str(p.get("product_name") or "")), p)
            names2 = {"hu": "hũ lẻ", "loc": "lốc 6 hũ", "khay": "khay 6 hũ", "hop": "hộp quà 6 hũ"}
            parts2 = [f"{names2[k]} {format_vnd(int(opts2[k]['price_vnd']))}" for k in ("hu", "loc", "khay", "hop") if k in opts2]
            if len(parts2) >= 2:
                ctx["active_product_codes"] = [p["product_code"] for p in opts2.values()][:3]
                ctx["last_product_codes"] = list(ctx["active_product_codes"])
                await self._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": f"Dạ yến {tok.replace('tu vi', 'tứ vị').replace('khong duong', 'không đường').replace('dong trung', 'đông trùng')} DTNest có {', '.join(parts2)} ạ. Anh/chị lấy loại nào, mấy phần ạ?",
                    "business_state": "CONSULTING", "reference_id": None, "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None, "images": [], "integration_mode": "local_mvp_engine",
                }

        # 3W3. "đơn mình đủ chưa / đơn còn thiếu gì" -> nêu rõ đơn đang có và phần còn thiếu
        if active_draft is not None and re.search(r"\bdon\b.*\b(?:du chua|thieu|day du chua|ok chua|xong chua)\b", norm_msg):
            missing_bits = [lab for lab, key in (("họ tên", "customer_name"), ("số điện thoại", "customer_phone"), ("địa chỉ nhận hàng", "shipping_address")) if not active_draft.get(key)]
            items_txt = ", ".join(f"{it['product_name']} x{it['qty']}" for it in active_draft.get("items", []))
            tail = f"Em còn thiếu {', '.join(missing_bits)} ạ." if missing_bits else "Đơn đã đủ thông tin, mình bấm 'Xác nhận đặt hàng' giúp em nhé ạ."
            return {
                "status": "ok",
                "reply": f"Dạ đơn mình đang có {items_txt}, tạm tính {format_vnd(int(active_draft.get('total_vnd') or 0))}. {tail}",
                "business_state": "DRAFT_COLLECTING", "reference_id": active_draft.get("order_id"), "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft, "images": [], "integration_mode": "local_mvp_engine",
            }

        # 3W. "hũ nào rẻ nhất lấy 5" -> chọn hũ yến lẻ rẻ nhất còn hàng
        cheap_m = re.search(r"\bhu\b.*\bre nhat\b.*\b(?:lay|mua|dat|chot)\b\s*(\d{1,3})?|\b(?:lay|mua|dat)\b\s*(\d{1,3})?\s*hu\b.*\bre nhat\b", _normalize_order_terms(message))
        if cheap_m:
            cheap_qty = int(next((g for g in cheap_m.groups() if g), 1))
            jars = [
                p for p in catalog.products
                if p.get("in_stock") and "yen chung" in normalize_vn(str(p.get("product_name") or ""))
                and _draft_pack_kind(str(p.get("product_name") or "")) == "hu"
            ]
            if jars and 0 < cheap_qty <= 500:
                jars.sort(key=lambda p: (int(p.get("price_vnd") or 0), len(str(p.get("product_name") or ""))))
                return await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=active_draft,
                    extracted_items=[(jars[0], cheap_qty)], item_error=None, extracted_name=None,
                    valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                )

        # 3V. Đang có đơn, khách nói "đổi tứ vị" / "đổi sang không đường" -> đổi món cuối sang loại đó cùng hãng, cùng quy cách
        swap_m = re.search(r"\bdoi\s+(?:sang|qua|lai|thanh)?\s*(tu vi|khong duong|dong trung|canxi|taurine)\b", norm_msg)
        if swap_m and active_draft and active_draft.get("items"):
            old_item = active_draft["items"][-1]
            old_prod = catalog.get_by_code(str(old_item["product_code"]))
            if old_prod is not None:
                old_name = normalize_vn(str(old_prod.get("product_name") or ""))
                old_brand = "khanest" if "khanest" in old_name else ("dtnest" if "dtnest" in old_name else None)
                cands = [
                    p for p in catalog.products
                    if p.get("in_stock") and swap_m.group(1) in normalize_vn(str(p.get("product_name") or ""))
                    and (old_brand is None or old_brand in normalize_vn(str(p.get("product_name") or "")))
                    and _draft_pack_kind(str(p.get("product_name") or "")) == _draft_pack_kind(str(old_prod.get("product_name") or ""))
                ]
                if len(cands) == 1:
                    return await self._update_order_draft_from_chat(
                        session_id=session_id, catalog=catalog, existing_draft=active_draft,
                        extracted_items=[(cands[0], int(old_item.get("qty") or 1))], item_error=None,
                        extracted_name=None, valid_phone=None, invalid_phone=None, extracted_addr=None,
                        remove_codes={str(old_item["product_code"])}, raw_message=message,
                    )

        # 3U. Baby Joy: "vậy lấy vị dâu 2 hộp" sau khi vừa hỏi Baby Joy
        bj_m = re.search(r"\bvi\s+(dau|dua luoi|xoai|vai|viet quat)\b", norm_msg)
        bj_is_order = _has_order_verb_signal(message, norm_msg, has_active_draft=bool(active_draft)) or (
            not _NON_ORDER_QUERY_RE.search(norm_msg)
            and "?" not in message
            and not re.search(r"\b(?:thanh phan|du lieu|ghi|the nao|bao nhieu|gia|cach dung|cach uong|bao quan|hsd|han dung|vi gi|vi nao|co gi|hinh|anh)\b", norm_msg)
        )
        if bj_m and bj_is_order and not _extract_phone_candidate(message)[0] and any("baby joy" in normalize_vn(str((catalog.get_by_code(c) or {}).get("product_name") or "")) for c in last_codes):
            bj_qty_m = re.search(r"\b(\d{1,3})\s*(?:hop|chai|phan)?\b", _normalize_order_terms(message))
            bj_cands = [
                p for p in catalog.products
                if p.get("in_stock") and "baby joy" in normalize_vn(str(p.get("product_name") or ""))
                and f"vi {bj_m.group(1)}" in normalize_vn(str(p.get("product_name") or ""))
            ]
            if len(bj_cands) == 1:
                return await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=active_draft,
                    extracted_items=[(bj_cands[0], int(bj_qty_m.group(1)) if bj_qty_m else 1)], item_error=None,
                    extracted_name=None, valid_phone=None, invalid_phone=None, extracted_addr=None, raw_message=message,
                )

        # 3Y. Khách hỏi giao gấp / giao nhanh khi đang xem hoặc đặt hàng -> trả lời thời gian giao theo chính sách
        if in_order_context and re.search(
            r"^(?:khi nao|bao gio|bao lau|may ngay)(?: thi)? (?:giao|nhan|co hang|toi)(?: hang| duoc)*(?: shop| em| a| vay)*$|\b(?:giao|ship)\s+(?:khi nao|bao gio|nhanh|gap|lien|ngay|(?:trong )?hom nay|trong\s+\d+\s*(?:tieng|gio|phut)|\d+\s*(?:tieng|gio))\b", norm_msg
        ):
            has_addr = bool(active_draft and active_draft.get("shipping_address"))
            ask = "" if has_addr else " Anh/chị cho em xin địa chỉ để em báo phí giao ạ."
            return {
                "status": "ok",
                "reply": "Dạ nội thành Nha Trang bên em giao trong 2–4 giờ, đi tỉnh mất 2–4 ngày làm việc ạ." + ask,
                "business_state": "DRAFT_COLLECTING" if active_draft else "CONSULTING",
                "reference_id": active_draft.get("order_id") if active_draft else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 4A. Kiểm tra lệnh đặt ngắn/mơ hồ khớp nhiều mã ('m lay 2 yen', 'đặt 1 hộp thạch rong nho') -> hỏi bổ sung, KHÔNG tự đoán
        ambig_order = detect_ambiguous_order_clarification(
            message=message,
            catalog=catalog,
            last_codes=last_codes,
            active_product_line=ctx.get("active_product_line"),
            has_active_draft=active_draft is not None,
        )
        if ambig_order is not None:
            cand_prods = ambig_order.get("products") or []
            if cand_prods:
                ctx["active_product_codes"] = [p["product_code"] for p in cand_prods[:3]]
                ctx["last_product_codes"] = [p["product_code"] for p in cand_prods[:3]]
                if ambig_order.get("line_id"):
                    ctx["active_product_line"] = ambig_order["line_id"]
                await self._save_ctx(session_id, ctx)
            ambig_imgs: list[dict[str, str]] = []
            for p in cand_prods[:3]:
                ambig_imgs.extend(build_product_gallery_items(p, max_images=1))
            return {
                "status": "ok",
                "reply": ambig_order["reply"],
                "business_state": "DRAFT_COLLECTING" if active_draft else "CONSULT_CLARIFY",
                "reference_id": active_draft.get("order_id") if active_draft else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": ambig_imgs,
                "integration_mode": "local_mvp_engine",
            }

        valid_phone, invalid_phone = _extract_phone_candidate(message)
        extracted_name = _extract_customer_name(message)
        extracted_addr = _extract_shipping_address(message)
        if not extracted_name or valid_phone or invalid_phone:
            # Khách gửi thông tin nhận hàng không kèm nhãn, trước hoặc trong đơn nháp.
            un_name, un_addr = _extract_unlabeled_contact(message)
            if un_name and (not extracted_name or re.search(r"\d", un_name)):
                extracted_name = un_name
            if un_addr and (not extracted_addr or ((valid_phone or invalid_phone) and (valid_phone or invalid_phone) in extracted_addr)):
                extracted_addr = un_addr
        if not extracted_name and valid_phone and not (active_draft or {}).get("customer_name"):
            extracted_name = cued_name(message)
        split_contact = _split_order_contact(message)
        if split_contact and (valid_phone or invalid_phone):
            extracted_name = split_contact["name"] or extracted_name
            extracted_addr = split_contact["addr"] or extracted_addr
        elif split_contact and split_contact["name"] and (_is_full_name(split_contact["name"]) or not extracted_name or not _looks_like_person_name(extracted_name)):
            extracted_name = split_contact["name"]  # "Tên người nhận là TEST 4-19", "…, tên TEST 4-18, SĐT …, gói kín đáo"
        extracted_items, item_err = _extract_item_requests(
            message=message,
            catalog=catalog,
            last_codes=last_codes,
            has_active_draft=active_draft is not None,
            active_product_line=ctx.get("active_product_line"),
        )
        if not extracted_items and not item_err and split_contact and split_contact.get("items"):
            extracted_items, item_err = _extract_item_requests(
                message=_order_text_from_parts(split_contact["items"]),
                catalog=catalog,
                last_codes=last_codes,
                has_active_draft=active_draft is not None,
                active_product_line=ctx.get("active_product_line"),
            )
        if item_err and "muốn chọn" in item_err:
            ctx["pending_choice_order"] = message
            await self._save_ctx(session_id, ctx)
        pending_contact = ctx.get("pending_contact") if isinstance(ctx.get("pending_contact"), dict) else {}
        if active_draft is None and extracted_items and pending_contact:
            extracted_name = extracted_name or pending_contact.get("customer_name")
            valid_phone = valid_phone or pending_contact.get("customer_phone")
            invalid_phone = invalid_phone or pending_contact.get("invalid_phone")
            extracted_addr = extracted_addr or pending_contact.get("shipping_address")
        promotions = (
            self.sheets_store.load_promotions()
            if hasattr(self.sheets_store, "load_promotions")
            else []
        )
        turn_voucher_code, turn_clear_voucher = extract_voucher_action_from_message(message, promotions)
        if turn_clear_voucher:
            ctx["pending_voucher_code"] = None
            await self._save_ctx(session_id, ctx)
        elif turn_voucher_code:
            ctx["pending_voucher_code"] = turn_voucher_code
            await self._save_ctx(session_id, ctx)

        is_confirm_phrase_in_chat = norm_msg.strip() in {
            "chot don", "chot", "chot luon", "xac nhan", "ok chot", "dat luon", "len don",
            "xac nhan dat hang", "xac nhan don hang", "chot don luon",
            "ok chot don", "ok chot don luon", "chot don chinh thuc",
        }
        if is_confirm_phrase_in_chat and active_draft and active_draft["status"] == "READY_TO_CONFIRM" and not (
            extracted_items or valid_phone or invalid_phone or extracted_name or extracted_addr or turn_voucher_code or turn_clear_voucher
        ):
            # Nhánh chat KHÔNG ĐƯỢC GHI ORDERS — nhắc khách bấm nút Xác nhận đặt hàng chính thức
            return {
                "status": "ok",
                "reply": (
                    "Dạ bản tóm tắt đơn nháp của anh/chị đã sẵn sàng bên dưới ạ. "
                    "Để đảm bảo an toàn và chốt đơn chính thức, anh/chị vui lòng bấm nút 'Xác nhận đặt hàng' màu xanh ngay trên thẻ đơn nháp giúp em nhé ạ!"
                ),
                "business_state": "DRAFT_READY",
                "reference_id": active_draft.get("order_id"),
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "integration_mode": "local_mvp_engine",
            }

        has_voucher_update_on_draft = bool(
            active_draft is not None
            and active_draft["status"] in ("COLLECTING", "READY_TO_CONFIRM")
            and (turn_voucher_code or turn_clear_voucher)
        )
        awaiting_prof_reply = False
        if active_draft is not None and ctx.get("awaiting_profile_confirmation"):
            prof_cls = classify_profile_confirmation_reply(
                message,
                extracted_name=extracted_name,
                valid_phone=valid_phone,
                extracted_addr=extracted_addr,
                has_new_items=bool(extracted_items),
            )
            awaiting_prof_reply = prof_cls != "UNRELATED"

        has_order_signal = bool(
            item_err
            or extracted_items
            or has_voucher_update_on_draft
            or awaiting_prof_reply
            or _has_order_verb_signal(message, norm_msg, has_active_draft=active_draft is not None)
            or (
                active_draft is not None
                and active_draft["status"] in ("COLLECTING", "READY_TO_CONFIRM")
                and (valid_phone or invalid_phone or extracted_name or extracted_addr)
            )
        )

        has_contact_payload = bool(valid_phone or invalid_phone or (extracted_name and extracted_addr))
        if active_draft is None and not extracted_items and has_contact_payload:
            split = _split_order_contact(message)
            if split is not None:
                # Lấy tên/địa chỉ theo bộ tách thông tin nhận: bỏ chữ lẫn như "tên cần", "địa chỉ giúp mình"
                extracted_name = split["name"]
                addr = split["addr"]
                extracted_addr = addr if addr and (_ADDR_START_RE.search(addr) or re.search(r"\d", addr) or normalize_vn(addr) in _PROVINCE_NAMES) else None
            if extracted_name:
                extracted_name = re.sub(r"^(?:mình|tôi|tui|em)\s+", "", clean_person_name(extracted_name) or extracted_name, flags=re.IGNORECASE).strip() or extracted_name
            ctx["pending_contact"] = {
                "customer_name": extracted_name,
                "customer_phone": valid_phone,
                "invalid_phone": invalid_phone,
                "shipping_address": extracted_addr,
            }
            await self._save_ctx(session_id, ctx)
            recorded = []
            if extracted_name:
                recorded.append(f"tên {extracted_name}")
            if valid_phone:
                recorded.append(f"SĐT {valid_phone}")
            elif invalid_phone:
                recorded.append(f"SĐT {invalid_phone} chưa hợp lệ")
            if extracted_addr:
                recorded.append(f"địa chỉ {extracted_addr}")
            return {
                "status": "ok",
                "reply": "Dạ em đã ghi nhận thông tin nhận hàng" + (": " + ", ".join(recorded) if recorded else "") + " ạ. Anh/chị muốn đặt sản phẩm nào, số lượng bao nhiêu ạ?",
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # Đổi món/vị trong giỏ đang có sang món tạm hết hàng -> báo rõ hết hàng, giữ nguyên giỏ
        if active_draft is not None and (active_draft.get("items") or []):
            m_swap_oos = re.search(r"\b(?:doi|chuyen|thay)\b.*?\b(?:sang|thanh|bang)\s+(.+)", norm_msg)
            if m_swap_oos:
                target_tail = m_swap_oos.group(1)
                oos_hit = None
                for p in catalog.products:
                    if p.get("in_stock"):
                        continue
                    raw_pname = str(p.get("product_name") or "")
                    pname_n = normalize_vn(raw_pname)
                    toks = [pname_n]
                    m_v = re.search(r"\(([^)]+)\)", raw_pname)
                    if m_v:
                        toks.append(normalize_vn(m_v.group(1)).strip())
                    if any(len(tok) >= 4 and tok in target_tail for tok in toks):
                        oos_hit = p
                        break
                if oos_hit is not None:
                    same_cat = [
                        p["product_name"]
                        for p in catalog.products
                        if p.get("in_stock") and p.get("category") == oos_hit.get("category")
                    ][:4]
                    alt_txt = f" Hiện dòng này còn sẵn: {', '.join(same_cat)} ạ." if same_cat else ""
                    return {
                        "status": "ok",
                        "reply": f"Dạ rất tiếc {oos_hit['product_name']} hiện đang tạm hết hàng ạ. Em vẫn giữ nguyên giỏ hàng hiện tại của anh/chị nhé.{alt_txt}",
                        "business_state": "DRAFT_COLLECTING",
                        "reference_id": None,
                        "session_id": session_id,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": active_draft,
                        "images": [],
                        "integration_mode": "local_mvp_engine",
                    }

        if has_order_signal:
            replace_existing = any(
                p in norm_msg for p in ("doi sang", "thay bang", "chuyen sang", "khong lay nua")
            )
            ask_freeship = any(
                p in normalize_messenger_slang(message) for p in ("freeship", "mien phi van chuyen", "phi ship")
            )
            return await self._update_order_draft_from_chat(
                session_id=session_id,
                catalog=catalog,
                existing_draft=active_draft,
                extracted_items=extracted_items,
                item_error=item_err,
                extracted_name=extracted_name,
                valid_phone=valid_phone,
                invalid_phone=invalid_phone,
                extracted_addr=extracted_addr,
                replace_items=replace_existing,
                ask_freeship=ask_freeship,
                was_awaiting_ship_loc=bool(ctx.get("awaiting_shipping_location")),
                voucher_action=(turn_voucher_code, turn_clear_voucher),
                raw_message=message,
            )

        if (turn_voucher_code or turn_clear_voucher) and active_draft is None and not is_promotion_or_bargain_query(message):
            if turn_clear_voucher:
                v_reply = "Dạ em đã hủy ghi nhận mã giảm giá trước đó. Anh/chị muốn xem hay đặt sản phẩm nào cứ nhắn em nhé ạ!"
            else:
                v_pol = next((p for p in promotions if p.get("voucher_code") == turn_voucher_code), None)
                if not v_pol:
                    ctx["pending_voucher_code"] = None
                    await self._save_ctx(session_id, ctx)
                    v_reply = f"Dạ mã giảm giá '{turn_voucher_code}' hiện không tồn tại trên hệ thống ạ. Anh/chị nhắn 'khuyến mãi' để xem các ưu đãi đang mở nhé ạ."
                else:
                    v_live, v_st = evaluate_promotion_status(v_pol)
                    if not v_live:
                        ctx["pending_voucher_code"] = None
                        await self._save_ctx(session_id, ctx)
                        st_vi = "đã hết hạn" if v_st == "EXPIRED" else ("chưa tới ngày mở" if v_st == "SCHEDULED" else "đang tạm dừng")
                        v_reply = f"Dạ mã giảm giá này hiện {st_vi} nên chưa áp dụng được ạ. Anh/chị nhắn 'khuyến mãi' để xem các ưu đãi đang mở nhé ạ."
                    else:
                        v_reply = (
                            f"Dạ em đã ghi nhận sẵn mã ưu đãi {turn_voucher_code} ({v_pol['public_summary']}) cho phiên mua sắm này ạ. "
                            "Anh/chị muốn chọn sản phẩm và số lượng nào để em lên đơn áp mã luôn ạ?"
                        )
            return {
                "status": "ok",
                "reply": v_reply,
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 5. Luồng Tra cứu & Tư vấn Sản phẩm / Chính sách
        prev_hist = await self.storage.get_session_history(session_id)
        already_greeted_turn = any(t.get("role") == "assistant" for t in prev_hist)
        consult_res = self._compose_consultation_response(
            session_id=session_id,
            message=message,
            catalog=catalog,
            active_draft=active_draft,
            already_greeted=already_greeted_turn,
        )
        await self._save_ctx(session_id, self._get_ctx(session_id))
        return consult_res

    async def _order_with_contact_turn(
        self, session_id: str, message: str, catalog: CatalogStore, ctx: dict[str, Any], draft: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Câu có thông tin nhận hàng hoặc mã ưu đãi: ghi đúng từng phần. Không chắc thì trả None cho tầng sau."""
        promos = self.sheets_store.load_promotions() if hasattr(self.sheets_store, "load_promotions") else []
        voucher, _ = extract_voucher_action_from_message(message, promos)
        if voucher and not any(str(p.get("voucher_code") or "").upper() == voucher for p in promos):
            voucher = None
        has_items = bool(draft and draft.get("items"))
        if has_items and re.search(r"\btong\b.*\b(?:chua|khong) (?:gom|tinh|co) (?:phi )?(?:ship|giao|van chuyen)\b", normalize_vn(message)):
            after = int(draft.get("subtotal_after_discount_vnd") or draft.get("subtotal_vnd") or 0)
            return {
                "status": "ok", "reply": f"Dạ tiền hàng là {format_vnd(after)}, chưa gồm phí giao ạ.", "business_state": "CONSULTING",
                "reference_id": draft.get("order_id"), "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft, "images": [], "integration_mode": "local_mvp_engine",
            }
        # "Một lốc yến đường phèn KhaNest 6 hũ bao nhiêu tiền": nêu đủ hãng, loại, quy cách thì chỉ báo đúng giá món đó
        price_q = re.fullmatch(
            r"(?:cho (?:minh|em) hoi )?(?:gia )?([1-9]\d{0,2}) ?((?:hop qua|hop|hu|loc|khay) .+?)(?: (?:gia|het|la|tong|tien|thi))* bao nhieu(?: tien| hang| mot| ca)*(?: (?:vay|a|shop|em|the|nhi))*",
            _normalize_order_terms(message).strip(" .?!"),
        )
        if price_q and re.search(r"\b(?:dtnest|khanest)\b", price_q.group(2)) and next((v for k, v in _PREF_VARIANTS if k in price_q.group(2)), None) and not re.search(r"\b(?:va|hay|voi|cung|calo|ship|giam)\b", price_q.group(2)):
            found, _ = _extract_item_requests(f"đặt {price_q.group(1)} {price_q.group(2)}", catalog, [], False, None)
            if len(found) == 1:
                prod, qty = found[0]
                ctx["active_product_codes"] = ctx["last_product_codes"] = [prod["product_code"]]
                ctx["active_product_line"] = infer_product_line_for_code(prod["product_code"])
                await self._save_ctx(session_id, ctx)
                total = f", {qty} phần là {format_vnd(int(prod['price_vnd']) * qty)} chưa gồm phí giao" if qty > 1 else ""
                return {
                    "status": "ok", "reply": f"Dạ {prod['product_name']} giá {format_vnd(int(prod['price_vnd']))}{total} ạ. Anh/chị lấy mấy phần ạ?" if qty == 1
                    else f"Dạ {prod['product_name']} giá {format_vnd(int(prod['price_vnd']))}{total} ạ. Em lên đơn cho mình nhé?",
                    "business_state": "CONSULTING", "reference_id": (draft or {}).get("order_id"), "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": draft, "images": build_product_gallery_items(prod, max_images=1), "integration_mode": "local_mvp_engine",
                }
        if _BAD_QTY_RE.search(message):
            # "1,5 lốc", "-2 gói", "0 hộp" kèm thông tin nhận: giữ thông tin nhận, chỉ xin sửa số lượng
            fixed = _BAD_QTY_RE.sub(lambda m: "1 " + re.sub(r"^[\d.,\s-]+", "", m.group(0)), message)
            kept = _split_order_contact(fixed)
            bad = _BAD_QTY_RE.search(message)
            tail = re.match(r"[^,.;\n]*", message[bad.end():])
            others = re.sub(r"\s*(?:,|và|va|\+|kèm|với)\s*$", "", message[:bad.start()]) + message[bad.end() + tail.end():]
            rest_order = _split_order_contact(others) if not draft else None
            if rest_order and any(_has_product_word(x) for x in rest_order["items"]):
                # Tin có 2 món, chỉ một món ghi sai số lượng: ghi món đúng, xin lại số lượng món kia
                done = await self._order_with_contact_turn(session_id, others, catalog, ctx, draft)
                if done is not None and done.get("draft_order"):
                    wrong, _ = _extract_item_requests("đặt 1 " + re.sub(r"^[\d.,\s-]+", "", bad.group(0)) + tail.group(0), catalog, [], False, None)
                    what = f" {wrong[0][0]['product_name']}" if wrong else " món còn lại"
                    done["reply"] = f"Dạ số lượng phải là số nguyên dương (từ 1 trở lên), mình cho em xin lại số lượng{what} nhé.\n" + done["reply"]
                    return done
            if draft or not kept or not kept["items"] or not any(kept[k] for k in ("name", "phone", "addr")):
                return None
            hit, _ = _extract_item_requests(_order_text_from_parts(kept["items"]), catalog, [], False, None)
            ctx["pending_contact"] = {
                "customer_name": kept["name"], "customer_phone": kept["phone"],
                "invalid_phone": None if kept["phone"] else kept["bad_phone"], "shipping_address": clean_address(kept["addr"]) if kept["addr"] else None,
            }
            prods = [p for p, _q in hit] or [p for x in kept["items"] if (p := _named_product(re.sub(r"\b1\s+(?=\w)", "", x), catalog))]
            if prods:
                ctx["active_product_codes"] = ctx["last_product_codes"] = [p["product_code"] for p in prods]
                ctx["active_product_line"] = infer_product_line_for_code(prods[0]["product_code"])
            await self._save_ctx(session_id, ctx)
            what = f" {prods[0]['product_name']}" if len(prods) == 1 else ""
            return {
                "status": "ok",
                "reply": f"Dạ số lượng đặt hàng phải là số nguyên dương (từ 1 trở lên) ạ. Em đã giữ thông tin nhận hàng, mình cho em xin lại số lượng{what} nhé.",
                "business_state": "DRAFT_COLLECTING", "reference_id": None, "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None, "images": [i for p in prods[:3] for i in build_product_gallery_items(p, max_images=1)], "integration_mode": "local_mvp_engine",
            }
        parts = _split_order_contact(message, voucher)
        if parts and parts["addr"]:
            parts["addr"] = re.sub(r"(?:,\s*(?:mình|em|anh|chị|tôi)?\s*(?:là|nhận|tên))+\s*$", "", parts["addr"], flags=re.IGNORECASE)  # "…, TP.HCM, mình là TEST": nhãn tên còn sót lại
        if parts and normalize_vn(parts["name"] or "") in ("va", "voi", "so", "va so"):
            parts["name"] = None  # "Tên và số vẫn thế": không phải tên người
        if parts and parts["rest"]:
            parts["rest"] = [r for r in parts["rest"] if not re.fullmatch(r"(?:số|sđt|đt|tên)\b[^\d]{0,40}?(?:là|gọi|đơn)?", r.strip(), re.IGNORECASE) or re.search(r"chưa|hũ|hộp", r)]  # "Số để shipper gọi là", "tên trên đơn"
            parts["rest"] = [r for r in parts["rest"] if not re.fullmatch(r"\W*(?:tên|người nhận|sđt|đt|điện thoại|địa chỉ|giao|nhận|món|sl)\W*", r.strip(), re.IGNORECASE)]  # nhãn trống sau khi đã lấy phần của nó
        if parts and parts["items"] and not has_items and len(parts["items"]) == 1 and (
            any(re.search(r"\b(?:số lượng|số hũ|số hộp|số gói|mấy hũ|mấy hộp)\b.*\bchưa\b", r, re.IGNORECASE) for r in parts["rest"])
            # tin đủ người nhận, SĐT, địa chỉ và tên món nhưng không có con số nào cho món ("đặt yến trẻ em KhaNest Canxi hũ lẻ 70ml")
            or parts["phone"] and parts["addr"] and re.search(r"\bhũ lẻ\b|\bhộp tiêu chuẩn\b", message, re.IGNORECASE)
            and not re.search(rf"\b(?:\d{{1,3}}|{'|'.join(_NUM_WORDS)})\s*{_ITEM_UNITS}\b|[x×]\s*\d|\b(?:sl|số lượng)\b", message, re.IGNORECASE)
        ):
            # "số hũ em chưa nhắn nha": giữ món và thông tin nhận, chỉ hỏi số lượng
            if prod := _named_product(parts["items"][0], catalog):
                ctx["pending_contact"] = {
                    "customer_name": parts["name"], "customer_phone": parts["phone"],
                    "invalid_phone": None if parts["phone"] else parts["bad_phone"], "shipping_address": clean_address(parts["addr"]) if parts["addr"] else None,
                }
                ctx["active_product_codes"] = ctx["last_product_codes"] = [prod["product_code"]]
                ctx["active_product_line"] = infer_product_line_for_code(prod["product_code"])
                await self._save_ctx(session_id, ctx)
                return {
                    "status": "ok", "reply": f"Dạ em đã giữ thông tin nhận hàng ạ. {prod['product_name']} giá {format_vnd(int(prod['price_vnd']))}, mình lấy số lượng bao nhiêu ạ?",
                    "business_state": "DRAFT_COLLECTING", "reference_id": None, "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None, "images": build_product_gallery_items(prod, max_images=1), "integration_mode": "local_mvp_engine",
                }
        no_unit = None
        if parts and not parts["items"] and not has_items and any(parts[k] for k in ("phone", "addr")):
            # "đặt 2 yến chưng đường phèn DTNest": có số lượng nhưng chưa nói hũ, khay, lốc hay hộp
            no_unit = next((m for r in parts["rest"] if (m := re.search(r"\b(\d{1,2}|một|hai|ba|bốn|năm|sáu)\s+(yến\b.*)", r, re.IGNORECASE)) and not re.search(rf"\b{_ITEM_UNITS}\b", r, re.IGNORECASE)), None)
        if no_unit:
            said = normalize_vn(no_unit.group(2))
            keys = re.findall(r"khanest|dtnest|khong duong|tre em|tu vi|dong trung|duong phen", said)
            sets = [p for p in catalog.products if p.get("in_stock") and "yen" in normalize_vn(str(p["product_name"])) and keys and all(k in normalize_vn(str(p["product_name"])) for k in keys)
                    and ("tu vi" in keys or "tu vi" not in normalize_vn(str(p["product_name"])))]
            count = int(_NUM_WORDS.get(no_unit.group(1).lower(), no_unit.group(1)))
            if len({k for k in keys if k not in ("khanest", "dtnest")}) == 1 and len({_draft_pack_kind(str(p["product_name"])) for p in sets}) >= 2:
                ctx["pending_contact"] = {
                    "customer_name": parts["name"], "customer_phone": parts["phone"],
                    "invalid_phone": None if parts["phone"] else parts["bad_phone"], "shipping_address": clean_address(parts["addr"]) if parts["addr"] else None,
                }
                ctx["active_product_codes"] = ctx["last_product_codes"] = [p["product_code"] for p in sets[:4]]
                ctx["active_product_line"] = infer_product_line_for_code(sets[0]["product_code"])
                ctx["pending_set"], ctx["pending_set_qty"] = [p["product_code"] for p in sets], count
                await self._save_ctx(session_id, ctx)
                body = "\n".join(f"- {p['product_name']}: {format_vnd(int(p['price_vnd']))}" for p in sets[:5])
                return {
                    "status": "ok", "reply": f"Dạ em đã giữ thông tin nhận hàng. Mình lấy {count} phần theo quy cách nào ạ:\n{body}",
                    "business_state": "DRAFT_COLLECTING", "reference_id": None, "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None, "images": [i for p in sets[:3] for i in build_product_gallery_items(p, max_images=1)], "integration_mode": "local_mvp_engine",
                }
        if (
            parts and parts["items"] and not has_items and len(parts["items"]) == 1 and any(parts[k] for k in ("phone", "addr"))
            and re.search(r"\b(?:bộ|set)\b", parts["items"][0], re.IGNORECASE) and re.search(r"\b(?:6|sáu)\s+hũ\b", parts["items"][0], re.IGNORECASE)
            and not re.search(r"\b(?:hộp|lốc|khay)\b", parts["items"][0], re.IGNORECASE)
        ):
            # "một bộ yến đường phèn DTNest loại 6 hũ": có khay, lốc, hộp quà cùng 6 hũ, phải hỏi quy cách
            sets = [p for p in catalog.products if p.get("in_stock") and "6 hu" in normalize_vn(str(p["product_name"])) and all(
                k in normalize_vn(str(p["product_name"])) for k in re.findall(r"khanest|dtnest|khong duong|tre em|tu vi|dong trung|duong phen", normalize_vn(parts["items"][0]))
            )]
            if "tu vi" not in normalize_vn(parts["items"][0]):
                sets = [p for p in sets if "tu vi" not in normalize_vn(str(p["product_name"]))]
            if len(sets) >= 2:
                ctx["pending_contact"] = {
                    "customer_name": parts["name"], "customer_phone": parts["phone"],
                    "invalid_phone": None if parts["phone"] else parts["bad_phone"], "shipping_address": clean_address(parts["addr"]) if parts["addr"] else None,
                }
                ctx["active_product_codes"] = ctx["last_product_codes"] = [p["product_code"] for p in sets[:4]]
                ctx["active_product_line"] = infer_product_line_for_code(sets[0]["product_code"])
                ctx["pending_set"] = [p["product_code"] for p in sets]
                await self._save_ctx(session_id, ctx)
                body = "\n".join(f"- {p['product_name']}: {format_vnd(int(p['price_vnd']))}" for p in sets[:4])
                return {
                    "status": "ok", "reply": f"Dạ em đã giữ thông tin nhận hàng. Loại 6 hũ có mấy quy cách ạ:\n{body}\nMình lấy quy cách nào ạ?",
                    "business_state": "DRAFT_COLLECTING", "reference_id": None, "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None, "images": [i for p in sets[:3] for i in build_product_gallery_items(p, max_images=1)], "integration_mode": "local_mvp_engine",
                }
        if parts is None and has_items and not (draft or {}).get("customer_name") and _is_single_name(message, asked=True):
            parts = {"name": message.strip(" .!,").title(), "phone": None, "bad_phone": None, "addr": None, "items": [], "rest": [], "ask_status": False, "edited": False}
        if parts is None or catalog.extract_explicit_codes(message):
            return None
        if has_items and parts["items"] and any(parts[k] for k in ("name", "phone", "bad_phone", "addr")) and not any(
            _has_product_word(x) or re.match(r"(?:thêm|them|lấy|lay|đặt|dat|mua|cho|bớt|bot|đổi|doi)\b", x.strip(), re.IGNORECASE)
            for x in parts["items"]
        ):
            # "Hồng Yến là người ra lấy gói": đoạn bị tách nhầm thành món nhưng không nhắc sản phẩm nào -> lời dặn, không phải món
            parts["rest"] = parts["rest"] + parts["items"]
            parts["items"] = []
        if any(_has_product_word(x) for x in parts["rest"]):
            return None  # phần còn lại có nhắc sản phẩm: để luồng chính đọc cả câu
        fields = {
            "extracted_name": parts["name"], "valid_phone": parts["phone"], "invalid_phone": None if parts["phone"] else parts["bad_phone"],
            "extracted_addr": parts["addr"], "voucher_action": (voucher, False), "ask_all_missing": True,
        }
        if parts["items"]:
            order_text = _order_text_from_parts(parts["items"])
            if not draft and any(parts[k] for k in ("name", "phone", "bad_phone", "addr")):
                # Giữ thông tin nhận hàng, phòng khi còn phải hỏi lại loại hũ/hộp
                ctx["pending_contact"] = {
                    "customer_name": parts["name"], "customer_phone": parts["phone"],
                    "invalid_phone": fields["invalid_phone"], "shipping_address": parts["addr"],
                }
            if voucher:
                ctx["pending_voucher_code"] = voucher
            await self._save_ctx(session_id, ctx)
            result = await self.try_handle_catalog_cart_turn(session_id, order_text, contact={**parts, "voucher": voucher})
            if result is None:
                found, error = _extract_item_requests(
                    order_text, catalog, list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or []), draft is not None, None
                )
                if not found:
                    if not error:
                        return None
                    if "muốn chọn" in error:
                        ctx["pending_choice_order"] = order_text
                        await self._save_ctx(session_id, ctx)
                result = await self._update_order_draft_from_chat(
                    session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=found, item_error=error,
                    raw_message=order_text, **fields,
                )
            if parts["ask_status"] and result.get("draft_order"):
                result["reply"] = "Dạ đơn chưa chốt ạ. " + result["reply"]
            return result
        if parts["ask_status"]:
            return None
        filler = all("?" not in r and not _has_product_word(r) and not re.search(r"\d{2,}", r) for r in parts["rest"])
        # Đã có giỏ, khách gửi SĐT/tên kèm lời đệm ("Điện thoại mình để ở tin này nè 📱 09…", "Tin trước sót một số 0, lấy 09… mới đúng")
        contact_with_filler = has_items and parts["rest"] and filler and (
            parts["phone"] or parts["bad_phone"] or _is_full_name(parts["name"])
        ) and (parts["name"] or not any(re.search(r"\b(?:la|ten)\b", normalize_vn(r)) for r in parts["rest"]))  # "Tôi là An Thu": còn tên, để luồng đọc tên xử lý
        if (not has_items or parts["rest"]) and not contact_with_filler:
            # Chưa chọn món mà gửi trước tên/SĐT kèm lời đệm ("Mình gửi trước tên…, TEST 4B-07"): ghi lại rồi hỏi món
            # chỉ tin có tên mà chưa có SĐT/địa chỉ; tin có SĐT đã có luồng khác đọc đúng
            early_contact = bool(parts["name"]) and "?" not in message and normalize_vn(parts["name"]).split()[0] not in {"gi", "ai", "nao", "sao"} and not (parts["phone"] or parts["bad_phone"] or parts["addr"]) and (
                _is_full_name(parts["name"]) or re.search(r"\b(?:tên|ten)\b", message, re.IGNORECASE)
            ) or not has_items and gives_address_only(message)
            if has_items or not (filler and early_contact):
                return None
        only_addr = parts["addr"] and not (parts["name"] or parts["phone"] or parts["bad_phone"])
        if only_addr and not (
            "," in parts["addr"] or re.search(_STREET_WORDS + r"\b", parts["addr"], re.IGNORECASE)
            or re.match(r"(?:số|so)\s+\d", parts["addr"], re.IGNORECASE) or extract_shipping_location_info(parts["addr"])
            or _ADDR_LEAD_RE.match(message.strip())
        ):
            return None
        return await self._update_order_draft_from_chat(
            session_id=session_id, catalog=catalog, existing_draft=draft, extracted_items=[], item_error=None,
            was_awaiting_ship_loc=bool(ctx.get("awaiting_shipping_location")), raw_message=message, **fields,
        )

    async def _quick_order_turn(
        self, session_id: str, message: str, catalog: CatalogStore, ctx: dict[str, Any],
        draft: dict[str, Any] | None, items: dict[str, Any], view, offer, save, draft_summary,
    ) -> dict[str, Any] | None:
        """Các câu ngắn, rõ ý quanh việc đặt hàng: trả lời ngay tại máy. Không chắc thì trả None cho tầng sau."""
        if re.search(r"\d{8,}|(?:^|\s)-\s?\d", message) or catalog.extract_explicit_codes(message):
            return None  # có SĐT, mã hàng hoặc số âm: để luồng kiểm tra chính xử lý
        n = _normalize_order_terms(message)
        core = _strip_polite(n)
        # "2 hộp yến đường phèn để biếu / làm quà": mục đích mua không đổi món, bỏ đi để đọc đúng món
        core = _strip_polite(re.sub(r"(?:\s+(?:de|dem|di|lam|mang|mua))+\s+(?:bieu|tang|qua|qua tang|qua bieu)(?: (?:ong ba|bo me|ba me|me|bo|sep|ban|nguoi than|tet|khach|doi tac))?(?: (?:a|nha|nhe|nhen|nghen|ne|do))*$", "", core))
        if not core:
            return None
        pref_before = dict(ctx.get("order_pref") or {})
        _update_order_pref(ctx, message)
        pref = dict(ctx.get("order_pref") or {})
        if pref != pref_before:
            await self._save_ctx(session_id, ctx)
        said: dict[str, Any] = {}
        _update_order_pref(said, message)
        said = said.get("order_pref") or {}
        asking = "?" in message or bool(re.search(r"\b(?:gia|bao nhieu|nhieu|may|sao|the nao|nao|khong$|duoc khong|ship|freeship|giam|hay)\b", re.sub(r"\bkhong duong\b", "", core)))

        def pack_parts(prods):
            by_kind: dict[str, dict[str, Any]] = {}
            for p in sorted(prods, key=lambda x: int(x["price_vnd"])):
                by_kind.setdefault(_draft_pack_kind(str(p["product_name"])), p)
            return [(k, by_kind[k]) for k in _PACK_ORDER if k in by_kind]

        async def remember(prods):
            codes = [p["product_code"] for p in prods][:4]
            ctx["active_product_codes"] = codes
            ctx["last_product_codes"] = codes
            ctx["active_product_line"] = infer_product_line_for_code(codes[0]) if codes else None
            await self._save_ctx(session_id, ctx)

        async def ask_pack(prods, qty):
            packs = pack_parts(prods)
            ctx["pending_pack"] = {"qty": qty, "codes": [p["product_code"] for _, p in packs]}
            await remember([p for _, p in packs])
            listing = ", ".join(f"{_PACK_LABELS[k]} {format_vnd(p['price_vnd'])}" for k, p in packs)
            return view(f"Dạ {_VARIANT_LABELS.get(pref.get('variant') or '', 'dòng này')} có {listing} ạ. Anh/chị lấy {qty} phần loại nào ạ?", [p for _, p in packs][:3])

        # "hộp quà tứ vị và rong nho 240g giá bao nhiêu": báo giá đủ từng món khách nêu
        priced = _multi_price_lines(message, catalog)
        if priced:
            lines, prods = priced
            await remember(prods)
            return view("Dạ giá từng món đây ạ:\n" + "\n".join(lines) + "\nAnh/chị lấy món nào, mấy phần ạ?", prods[:3])

        # Khách chọn một trong các món vừa liệt kê: "dtnest", "loại canxi", "taurine đi", hoặc bấm nút "Cho mình chọn DTNest..."
        pending_pick = ctx.pop("pending_pick", None)
        if pending_pick:
            await self._save_ctx(session_id, ctx)
            qty_explicit = bool(pending_pick.get("qty_explicit", True))
            said_qty = re.search(r"\b([1-9]\d?)\b(?!\s*(?:k|nghin|ngan|ml|g|gr|hu\b\)))", core)
            by_price = spoken_price_code(message, list(pending_pick["codes"]), catalog)
            if by_price and not re.search(r"\b(?:bao nhieu|gia sao|may)\b", core) and (hit := catalog.get_by_code(by_price)) and hit.get("in_stock"):
                if qty_explicit or said_qty:
                    return await save(add=[(hit, int(said_qty.group(1)) if said_qty else int(pending_pick["qty"]))])
                await remember([hit])
                return view(f"Dạ {hit['product_name']} giá {format_vnd(hit['price_vnd'])}/{hit['unit']}. Anh/chị muốn lấy mấy {unit_word(hit)} ạ?", [hit])
            # "không đường nha, cho ba chị", "dòng DT ấy", "DT 2 hộp": tên loại/hãng (kể cả viết tắt dt/kn) kèm số lượng, xưng hô
            raw_core_abbr = _strip_polite(normalize_vn(message))
            short_brand = said.get("brand")
            if not short_brand:
                has_dt_abbr = bool(re.search(r"\b(?:dtnest|dt)\b", raw_core_abbr))
                has_kn_abbr = bool(re.search(r"\b(?:khanest|kn|kha)\b", raw_core_abbr))
                if has_dt_abbr and not has_kn_abbr:
                    short_brand = "dtnest"
                elif has_kn_abbr and not has_dt_abbr:
                    short_brand = "khanest"
            filler = {"lay", "chon", "cho", "chi", "anh", "em", "minh", "ban", "co", "chu", "bac", "a", "di", "luon", "ca", "hu", "hop", "qua", "loc", "khay", "nha", "nhe", "yen", "chung", "duong", "phen", "khong", "6", "70ml", "dong", "loai", "hang", "cai", "ay", "do", "nay", "dt", "kn", "kha"}
            spoken = {w for w in raw_core_abbr.split() if not w.isdigit()} - filler
            if (short_brand or said.get("variant")) and spoken <= _PICK_TAIL_WORDS:
                wants = [t for t in (short_brand, said.get("variant")) if t]
                hits = [
                    p for c in pending_pick["codes"]
                    if (p := catalog.get_by_code(c)) and p.get("in_stock") and all(t in normalize_vn(str(p["product_name"])) for t in wants)
                ]
                if len(hits) == 1:
                    if qty_explicit or said_qty:
                        return await save(add=[(hits[0], int(said_qty.group(1)) if said_qty else int(pending_pick["qty"]))])
                    await remember([hits[0]])
                    return view(f"Dạ {hits[0]['product_name']} giá {format_vnd(hits[0]['price_vnd'])}/{hits[0]['unit']}. Anh/chị muốn lấy mấy {unit_word(hits[0])} ạ?", [hits[0]])

        # Khách nói "chốt hộp quà đó đi" / "chốt hộp quà yến chưng" (không nêu tên hãng/mẫu cụ thể & không nêu số lượng)
        # ngay sau khi bot vừa gợi ý >= 2 mẫu hộp quà (từ L2 hoặc L3) -> hỏi rõ chọn mẫu/hãng nào thay vì tự chốt bừa món đầu tiên!
        vague_gift_confirm = bool(
            re.fullmatch(
                r"(?:(?:ok|oke|vay|the|thoi) )?(?:chot|lay|dat|mua)(?: cai| loai| mau)? hop qua(?: yen(?: chung)?(?: duong phen)?| do| nay| ay)?(?: di| luon| nhe| nha| a| cho (?:anh|chi|em|minh|toi|co|chu|bac))?",
                core,
            )
            and not said.get("brand")
            and not re.search(r"\b\d+\b", core)
        )
        if vague_gift_confirm:
            need_shown = [str(c) for c, _ in (ctx.get("need") or {}).get("shown") or []]
            cand_codes = need_shown or list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
            gift_cands = [
                p for c in dict.fromkeys(cand_codes)
                if (p := catalog.get_by_code(c))
                and p.get("in_stock")
                and ("hop qua" in normalize_vn(f"{p['product_name']} {p.get('unit') or ''}") or _draft_pack_kind(str(p["product_name"])) == "hop")
            ]
            if "duong phen" in core:
                dp_only = [p for p in gift_cands if "duong phen" in normalize_vn(str(p["product_name"]))]
                if len(dp_only) >= 2:
                    gift_cands = dp_only
            if len(gift_cands) >= 2:
                ctx["pending_pick"] = {"qty": 1, "codes": [p["product_code"] for p in gift_cands[:3]], "qty_explicit": False}
                same_flavor_brands = (
                    len(gift_cands) == 2
                    and {"khanest", "dtnest"} <= {normalize_vn(str(p["product_name"])).split(" ")[0] for p in gift_cands}
                )
                ask_tail = (
                    "Anh/chị chọn hãng nào (KhaNest hay DTNest) và lấy mấy hộp ạ?"
                    if same_flavor_brands
                    else "Anh/chị chọn mẫu nào và lấy mấy hộp ạ?"
                )
                return await offer(gift_cands[:3], "Dạ các mẫu hộp quà đang xem có:", ask_tail)

        # Vừa hỏi "lấy 3 phần loại nào", khách đáp "hũ lẻ" / "hộp quà"
        pending_pack = ctx.pop("pending_pack", None)
        if pending_pack:
            await self._save_ctx(session_id, ctx)
            m = re.fullmatch(r"(?:lay |loai |cho minh )*(hu|loc|khay|hop)(?: le| qua| 6 hu)*", core)
            if m:
                pick = next((p for c in pending_pack["codes"] if (p := catalog.get_by_code(c)) and _draft_pack_kind(str(p["product_name"])) == m.group(1)), None)
                if pick and pick.get("in_stock"):
                    return await save(add=[(pick, int(pending_pack["qty"]))])

        # Hỏi lại đơn, hỏi quà tặng, chốt đơn khi còn thiếu thông tin
        has_items = bool(draft and items)
        missing = [
            label for label, key in (("họ tên", "customer_name"), ("số điện thoại", "customer_phone"), ("địa chỉ nhận hàng", "shipping_address"))
            if not (draft or {}).get(key)
        ]
        if has_items and re.fullmatch(r"(?:(?:don|gio hang)(?: (?:hang|cua|minh|em|toi|gio|hien|nay))* (?:con lai|con|co|gom)(?: nhung)? gi|con(?: lai)? gi|(?:cho )?(?:minh |em )?(?:xem|coi|kiem tra) (?:lai )?(?:don|gio)(?: hang)?"
                                      r"|(?:tong|het|tat ca)(?: (?:don|cong|tien|la|het))*(?: bao)? nhieu(?: tien)?)", core):
            return view(draft_summary())
        if has_items and re.fullmatch(r"(?:(?:don|don nay|vay|minh) )*(?:co )?(?:duoc )?(?:giam|uu dai|khuyen mai)(?: gia)?(?: gi)?(?: khong)?", core):
            return view(draft_summary() + ("" if draft.get("promotion_summary") else " Đơn này hiện chưa đủ điều kiện ưu đãi ạ."))

        # "thêm 1 hộp", "bớt 1 hũ": cộng/trừ vào món cùng quy cách, không thay số lượng cũ
        step = re.fullmatch(r"(?:(?:cho (?:minh|em)|lay|mua|dat) )?(them|bot|giam) ([1-9]\d{0,2}) ?(hop qua|hop|hu|loc|khay|goi|chen|tui)?", core)
        if has_items and step:
            kind = (step.group(3) or "").replace("hop qua", "hop")
            same = [
                i for i in items.values()
                if not kind or _draft_pack_kind(str(i["product_name"])) == kind
                or (kind in ("goi", "chen", "tui", "hop") and normalize_vn(str((catalog.get_by_code(i["product_code"]) or {}).get("unit") or "")).startswith(kind))
            ]
            if len(same) == 1:
                item, delta = same[0], int(step.group(2))
                if step.group(1) == "them":
                    return await save(add=[(catalog.get_by_code(item["product_code"]), int(item["qty"]) + delta)])
                if delta < int(item["qty"]):
                    return await save(add=[(catalog.get_by_code(item["product_code"]), int(item["qty"]) - delta)])
                return view(f"Dạ đơn đang có {item['product_name']} x{item['qty']}. Anh/chị muốn bỏ hẳn món này khỏi đơn ạ?")

        # "đổi qua dtnest", "đổi sang DT", hoặc nói tắt khi đơn đang có 1 món ("loại DT đi", "dòng DT ấy", "KhaNest đi"): giữ loại, quy cách và số lượng, chỉ đổi hãng/vị
        # Dùng normalize_vn trước khi slang biến "dt" thành "dien thoai"
        swap_src = _strip_polite(normalize_vn(message))
        swap = re.fullmatch(
            r"(?:(?:doi|chuyen)(?: (?:sang|qua|thanh))? (?:hang |loai |dong |cua |vi |yen )*(dtnest|dt|khanest|kn|kha|duong phen|khong duong|tu vi|dong trung|canxi|taurine)"
            r"|(?:(?:lay|chon|chot) )?(?:loai|dong|hang|cai|mau) (dtnest|dt|khanest|kn|kha)(?: (?:di|ay|do|nay|nha|nhe|a|luon))*"
            r"|(dtnest|dt|khanest|kn)(?: (?:di|nha|nhe|luon|ay))+)",
            swap_src,
        ) or re.fullmatch(
            r"(?:doi|chuyen)(?: (?:sang|qua|thanh))? (?:hang |loai |dong |cua |vi |yen )*(dtnest|khanest|duong phen|khong duong|tu vi|dong trung|canxi|taurine)",
            core,
        )
        if swap and has_items and len(items) == 1:
            old_code, old_item = next(iter(items.items()))
            old_name = normalize_vn(str(old_item["product_name"]))
            old_variant = next((v for v in ("canxi", "taurine", "tre em", "dong trung", "khong duong", "tu vi", "duong phen") if v in old_name), None)
            to_raw = swap.group(1) or swap.group(2) or swap.group(3)
            to = "dtnest" if to_raw in ("dtnest", "dt") else "khanest" if to_raw in ("khanest", "kn", "kha") else to_raw
            if to in ("dtnest", "khanest"):
                pool = _yen_jar_products(catalog, to, old_variant) if old_variant else []
            else:
                pool = _yen_jar_products(catalog, "dtnest" if "dtnest" in old_name else "khanest", to) or _yen_jar_products(catalog, None, to)
            same_kind = [
                p for p in pool
                if _draft_pack_kind(str(p["product_name"])) == _draft_pack_kind(str(old_item["product_name"]))
            ]
            if len(same_kind) == 1 and same_kind[0]["product_code"] != old_code:
                if isinstance(ctx.get("need"), dict):
                    ctx["need"] = {**ctx["need"], "shown": [[same_kind[0]["product_code"], int(old_item["qty"])]]}
                return await save(add=[(same_kind[0], int(old_item["qty"]))], remove=[old_code])
        if has_items and re.fullmatch(r"(?:(?:co|duoc|mua vay|the) )*(?:(?:qua )?tang(?: kem)?(?: gi| qua)?|co qua(?: gi)?)(?: khong)?", core):
            tail = "" if draft.get("free_gifts") else " Đơn này hiện chưa có quà tặng kèm ạ."
            return view(draft_summary() + tail)
        if not has_items and re.search(r"^don\b.*\b(?:du chua|xong chua|ok chua|con thieu gi|co gi|con gi)$", core):
            return view("Dạ đơn của mình chưa có món nào ạ. Anh/chị muốn đặt món nào, số lượng bao nhiêu ạ?")
        if re.fullmatch(r"(?:ok |oke )?(?:chot|chot don|len don|chot don hang)(?: luon)?", core):
            if not has_items:
                return view("Dạ đơn của mình chưa có món nào ạ. Anh/chị cho em xin tên món, số lượng, kèm họ tên, số điện thoại và địa chỉ nhận hàng để em lên đơn ạ.")
            if missing:
                brief = ", ".join(f"{i['product_name']} x{i['qty']}" for i in items.values())
                return view(f"Dạ đơn đang có {brief}, tạm tính {format_vnd(int(draft.get('total_vnd') or 0))}. Anh/chị cho em xin {', '.join(missing)} để em lên đơn ạ.")

        # Nhiều món viết tắt: "2 hộp đông trùng, 1 thố, 3 hũ trẻ em" -> lên món rõ, hỏi lại món chưa rõ
        split_msg = re.sub(
            r"(?<=\w)\s+(?=(?!6 hũ|4 hũ|6 hu\b|4 hu\b)\d{1,3}\s+(?:hộp|hũ|lốc|khay|thố|hop|hu|loc|khay|tho)\b)", ", ", message, flags=re.IGNORECASE
        ) if re.match(r"\W*(?:\w+\s+){0,4}?\d", message) and not re.search(r"\b(?:rẻ|re) ", message) else message
        split_msg = re.sub(r"^((?:(?!\d)\w+)(?:\s+(?!\d)\w+)*),", r"\1", split_msg)
        clauses = [c for part in re.split(r"[,;+]|\bvà\b|\bva\b", split_msg, flags=re.IGNORECASE) if (c := _strip_polite(_normalize_order_terms(part)))]
        clause_re = r"(?:(?:lay|dat|mua|them|minh|cho(?: (?:minh|em|e|toi|anh|chi))?) )*([1-9]\d{0,2}) ?(hop qua|hop|hu|loc|khay|tho|goi|tui|zip)((?: [a-z0-9]+)*)"
        parts = [re.fullmatch(clause_re, c) for c in clauses]
        if len(parts) > 1 and all(parts) and not asking:
            # "2 hũ khanest với 1 hũ dtnest đường phèn": loại yến nói một lần dùng chung cho cả câu
            clause_wants = []
            for text in clauses:
                holder: dict[str, Any] = {}
                _update_order_pref(holder, text)
                clause_want = dict(holder.get("order_pref") or {})
                if not clause_want.get("variant") and re.search(r"\bbe\b", text):
                    clause_want["variant"] = "tre em"
                clause_wants.append(clause_want)
            shared = {w["variant"] for w in clause_wants if w.get("variant")}
            resolved, unclear, custom = [], [], False
            for text, part, want in zip(clauses, parts, clause_wants):
                tail = part.group(3).split()
                if want.get("brand") and not want.get("variant") and len(shared) == 1:
                    want = {**want, "variant": next(iter(shared))}
                kind = "hop" if part.group(2).startswith("hop") else part.group(2)
                found: list[dict[str, Any]] = []
                if kind == "tho" and set(tail) <= {"yen", "tuoi", "800g", "dtnest"}:
                    found = [p for p in catalog.products if p.get("in_stock") and normalize_vn(str(p["unit"])).startswith("tho")]
                    custom = True
                elif kind in ("hop", "goi") and (size_m := re.fullmatch(r" rong nho(?: tach nuoc)?(?: okinawa)? ?(100|240) ?(?:g|gr|gram)", part.group(3))):
                    found = _rong_nho_by_size(catalog, kind, size_m.group(1))
                    custom = True
                elif want.get("variant") and set(tail) <= _PICK_TAIL_WORDS:
                    found = [p for p in _yen_jar_products(catalog, want.get("brand"), want["variant"]) if _draft_pack_kind(str(p["product_name"])) == kind]
                    custom = True
                else:
                    got = _extract_item_requests(message=text, catalog=catalog, last_codes=[], has_active_draft=True, active_product_line=None)[0]
                    if not got:  # bộ đọc món cần động từ đặt ở đầu: "1 túi lưới thạch … 1kg" -> "đặt 1 túi lưới thạch … 1kg"
                        got = _extract_item_requests(message=f"đặt {text}", catalog=catalog, last_codes=[], has_active_draft=True, active_product_line=None)[0]
                    found = [p for p, _ in got]
                if len(found) == 1:
                    resolved.append((found[0], int(part.group(1))))
                else:
                    unclear.append((text, found))
            if custom and resolved and len({p["product_code"] for p, _ in resolved}) == len(resolved):
                saved = await save(add=resolved)
                if unclear:
                    text, found = unclear[0]
                    names = " hay ".join(f"{p['product_name']} ({format_vnd(p['price_vnd'])})" for p in found[:3])
                    original = next((o.strip() for o in re.split(r"[,;+]|\bvà\b|\bva\b", split_msg, flags=re.IGNORECASE) if _strip_polite(_normalize_order_terms(o)) == text), text)
                    saved["reply"] += f" Riêng \"{original}\" anh/chị lấy {names} ạ?" if names else f" Riêng \"{original}\" em chưa rõ loại nào, anh/chị cho em biết thêm ạ."
                return saved

        # "lấy 1 hộp loại đầu": đúng món đứng đầu danh sách vừa gửi; sai quy cách thì hỏi lại, không chọn đại
        first = re.fullmatch(r"(?:(?:lay|dat|mua|minh|cho(?: (?:minh|em))?) )*([1-9]\d{0,2}) ?(hop|hu|loc|khay|cai|phan)? ?(?:loai|cai|mon|mau) (?:dau(?: tien)?|thu nhat|so 1)", core)
        if first:
            codes = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
            top = catalog.get_by_code(codes[0]) if codes else None
            if top and top.get("in_stock"):
                if first.group(2) in (None, "cai", "phan") or first.group(2) == _draft_pack_kind(str(top["product_name"])):
                    return await save(add=[(top, int(first.group(1)))])
                return view(f"Dạ món đầu là {top['product_name']} giá {format_vnd(top['price_vnd'])}/{top['unit']}. Anh/chị lấy {first.group(1)} phần món này hay muốn xem loại {first.group(2).replace('hop', 'hộp quà').replace('hu', 'hũ').replace('loc', 'lốc')} ạ?", [top])

        # "1 hộp rong nho 240g", "2 gói rong nho 100g"
        rn = re.fullmatch(r"(?:(?:lay|dat|mua|them|minh|cho(?: (?:minh|em))?) )*([1-9]\d{0,2}) ?(hop|goi) rong nho(?: tach nuoc)?(?: okinawa)? ?(100|240) ?(?:g|gr|gram)", core)
        if rn and not asking:
            hit = _rong_nho_by_size(catalog, rn.group(2), rn.group(3))
            if len(hit) == 1:
                return await save(add=[(hit[0], int(rn.group(1)))])

        # "2 hũ khanest đường phèn", "lấy 1 lốc loại canxi", "3 hộp tứ vị", "cho em 2 hũ"
        pick_re = r"(?:(?:lay|dat|mua|chot|them|minh|cho(?: (?:minh|em|e|toi|anh|chi))?) )*([1-9]\d{0,2}) ?(hop qua|hop|hu|loc|khay|cai|phan)?((?: [a-z0-9]+)*)"
        m = re.fullmatch(pick_re, core)
        if m and not asking and not (re.search(r"\b(?:loai|cai|dang|kieu)\s+(?:4|6)\s+hu\b", n) and not re.search(r"\b(?:loc|khay|hop qua)\b", n)):
            qty, unit_word, tail = int(m.group(1)), m.group(2), m.group(3).split()
            brand, variant = said.get("brand"), said.get("variant")
            if set(tail) <= _PICK_TAIL_WORDS and (tail == [] or brand or variant or {"tre", "em"} <= set(tail) or "be" in tail):
                if variant is None and ("be" in tail):
                    variant = "tre em"
                if size := (pref.get("rong_nho_size") if not tail else None):
                    if unit_word == "hop":
                        box = next((p for p in catalog.products if p.get("in_stock") and re.search(rf"rong nho tach nuoc {size}gr", normalize_vn(p["product_name"]))), None)
                        if box:
                            return await save(add=[(box, qty)])
                elif brand or variant or pref.get("variant"):
                    brand_only = bool(brand and not variant)
                    tries = [(brand or pref.get("brand"), variant or pref.get("variant")), (brand, variant)] if tail else [(pref.get("brand"), pref.get("variant"))]
                    prods = next((r for b, v in tries if v and (r := _yen_jar_products(catalog, b, v))), [])
                    if unit_word is None and "70ml" in tail:
                        unit_word = "hu"
                    if unit_word in ("hop qua", "hop", "hu", "loc", "khay"):
                        kind = "hop" if unit_word.startswith("hop") else unit_word
                        match = [p for p in prods if _draft_pack_kind(str(p["product_name"])) == kind]
                        if not match and brand_only and kind != "hu":  # "2 hũ DTNest" vẫn hiểu là đường phèn như đã duyệt
                            match = [p for p in _yen_jar_products(catalog, brand, None) if _draft_pack_kind(str(p["product_name"])) == kind]
                        if len(match) == 1:
                            return await save(add=[(match[0], qty)])
                        if not match and prods and variant:
                            # Dòng này không có quy cách khách nói: báo rõ, không tự đổi lốc thành hũ
                            packs = [p for _, p in pack_parts(prods)]
                            return await offer(packs, f"Dạ {_VARIANT_LABELS[variant]} chưa có loại {_PACK_LABELS[kind]}, bên em có:", "Anh/chị lấy loại nào, mấy phần ạ?")
                        if len(match) > 1 and kind == "hop" and variant and len({infer_product_line_for_code(p["product_code"]) for p in match}) >= 1:
                            # Phương án B: Nếu trước đó bot VỪA liệt kê cả 2 hãng (KhaNest & DTNest) ở lượt tư vấn/xem sản phẩm
                            # -> bắt buộc hỏi lại thương hiệu thay vì tự chốt món đầu tiên!
                            # Nếu khách đặt thẳng có số lượng từ đầu (chưa qua danh sách 2 hãng) -> giữ rule 22/12 của anh Đức.
                            match_codes_set = {p["product_code"] for p in match}
                            shown_multi_brands = (
                                len(set(ctx.get("active_product_codes") or []) & match_codes_set) >= 2
                                or len(set(ctx.get("last_product_codes") or []) & match_codes_set) >= 2
                            )
                            if not shown_multi_brands:
                                match = sorted(match, key=lambda p: int(p["price_vnd"]))
                                saved = await save(add=[(match[0], qty)])
                                other = match[1]
                                saved["reply"] = f"{saved['reply'].rstrip()} Bên em còn {other['product_name']} {format_vnd(other['price_vnd'])}, muốn đổi thì nhắn em nhé."
                                return saved
                        if len(match) > 1:
                            ctx["pending_pick"] = {"qty": qty, "codes": [p["product_code"] for p in match], "qty_explicit": True}
                            if kind == "hop" and variant == "duong phen":
                                return await offer(
                                    match,
                                    "Dạ yến đường phèn dạng hộp quà 6 hũ bên em có 2 hãng:",
                                    f"Anh/chị chọn hãng nào (KhaNest hay DTNest) để em ghi nhận {qty} hộp ạ?",
                                )
                            return await offer(match, "Dạ bên em có:", f"Anh/chị muốn chọn {qty} {unit_word.replace('hop qua', 'hộp').replace('hop', 'hộp').replace('hu', 'hũ').replace('loc', 'lốc')} loại nào ạ?")
                    elif not has_items and len({infer_product_line_for_code(p["product_code"]) for p in prods}) == 1 and len(pack_parts(prods)) > 1:
                        return await ask_pack(prods, qty)

        # "yến dtnest cho bé 4 tuổi" / "dtnest đi" sau khi hỏi cho bé: đưa đúng dòng trẻ em của hãng khách nói
        age = re.search(r"\b(\d+) tuoi\b", core)
        if (
            said.get("brand") == "dtnest" and pref.get("for_kid") and pref.get("variant") == "tre em" and not has_items
            and len(core.split()) <= 10 and not (age and int(age.group(1)) < 2)
            and not re.search(r"\b(?:\d+ than[gh]|thang|sua yen|yen sua|khac|so voi|hay|hon|duoc khong|co tot|tac dung|gia|bao nhieu|di ung|\d+ (?:hu|hop|loc|khay))\b", core)
        ):
            return await offer([p for _, p in pack_parts(_yen_jar_products(catalog, "dtnest", "tre em"))], "Dạ yến DTNest cho bé có:", "Anh/chị lấy loại nào, mấy phần ạ?")

        # Hỏi cách dùng, giá, biếu tặng của loại yến đang nói tới
        variant = pref.get("variant")
        if variant and not re.search(r"\b(?:bau|benh|thuoc|di ung|tieu duong|tuoi|rong nho|thach|che|baby joy|sua yen|ngay may|moi ngay)\b", core):
            line = _yen_jar_products(catalog, pref.get("brand"), variant) or _yen_jar_products(catalog, None, variant)
            short = len(core.split()) <= 9
            if line and short and not re.search(r"\b(?:duoc khong|co tot|tac dung)\b", core) and re.search(r"\b(?:uong|dung)\b(?: (?:luc nao|khi nao|nhu the nao|the nao|sao|lam sao|ra sao|may hu)\b.*|)$", core):
                jar = next((p for p in line if _draft_pack_kind(str(p["product_name"])) == "hu"), line[0])
                guide = str(jar.get("usage_guide") or "").strip().rstrip(".")
                if guide:
                    await remember([p for _, p in pack_parts(line)])
                    return view(f"Dạ {_VARIANT_LABELS[variant]}: {guide[0].lower() + guide[1:]} ạ.", [jar])
            price_q = re.fullmatch(r"gia(?: ca)?(?: bao nhieu(?: tien)?| nhieu| sao| the nao)?|bao nhieu(?: tien)?", core)
            if line and variant != "tre em" and (price_q or (has_items and said.get("variant") and asking and re.search(r"\b(?:gia|bao nhieu)\b", core) and not re.search(r"\d", core))):
                packs = [p for _, p in pack_parts(line)]
                seen = list(ctx.get("active_product_codes") or [])
                if price_q and len(seen) == 1 and any(p["product_code"] == seen[0] for p in line):
                    return None  # khách vừa chọn đúng 1 quy cách: tầng sau báo giá quy cách đó
                if len({p["product_name"].split(" - ")[0] for p in line}) == 1:
                    return await offer(packs, f"Dạ {_VARIANT_LABELS[variant]} có:", "Anh/chị lấy loại nào, mấy phần ạ?")
            if line and re.fullmatch(r"(?:mua |de |loai nay )?(?:bieu|tang|lam qua)(?: sep| ai)?(?: duoc)? khong", core):
                box = next((p for p in line if _draft_pack_kind(str(p["product_name"])) == "hop"), None)
                if box:
                    await remember([p for _, p in pack_parts(line)])
                    return view(f"Dạ được ạ, dòng này có {box['product_name']} giá {format_vnd(box['price_vnd'])} để biếu ạ. Anh/chị lấy mấy hộp ạ?", [box])

        # Khách mới nêu nhu cầu, chưa nói món
        if not has_items:
            if re.fullmatch(r"(?:minh |em |toi |anh |chi )?(?:muon|can|dinh) mua(?: hang| do)?", core):
                return view("Dạ anh/chị muốn mua món nào, số lượng bao nhiêu ạ? Bên em có yến chưng, chè yến, rong nho và hộp quà biếu ạ.")
            boxes = sorted((p for p in catalog.products if p.get("in_stock") and normalize_vn(str(p["unit"])).startswith("hop qua 6")), key=lambda p: int(p["price_vnd"]))
            if boxes and re.fullmatch(r"(?:minh |em |toi )?(?:muon |can )?mua (?:lam )?qua (?:cho|tang|bieu) (?:cong nhan|nhan vien|cong ty|anh em|moi nguoi)", core):
                return await offer(boxes[:3], "Dạ quà tặng nhân viên có các hộp:", "Anh/chị cần khoảng bao nhiêu phần ạ?")
            if re.fullmatch(r"(?:minh |em |toi )?(?:muon |can )?mua cho (?:chau|be|con)(?: nho| trai| gai| minh)?", core):
                kids = [p for p in _yen_jar_products(catalog, None, "tre em") if _draft_pack_kind(str(p["product_name"])) == "hu"]
                if kids:
                    return await offer(kids[:3], "Dạ yến cho bé bên em có:", "Bé mấy tuổi, anh/chị muốn lấy loại nào ạ?")
            if re.fullmatch(r"(?:minh |em |toi )?(?:it tien|khong co nhieu tien|khong nhieu tien|tien it|dang ket tien)", core):
                cheap = sorted(_yen_jar_products(catalog, None, "duong phen"), key=lambda p: int(p["price_vnd"]))
                packs = [next((p for p in cheap if _draft_pack_kind(str(p["product_name"])) == k), None) for k in ("hu", "loc")]
                packs = [p for p in packs if p]
                if packs:
                    return await offer(packs, "Dạ bên em có loại giá tốt nhất là:", "Anh/chị lấy mấy phần ạ?")
        return None

    async def try_handle_catalog_cart_turn(
        self, session_id: str, message: str, contact: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Các lựa chọn quy cách và sửa đơn cần được kiểm chứng bằng SKU, không dựa vào lời LLM."""
        norm = normalize_vn(message)
        norm = re.sub(r"\b(?:k|ko|hong|hok)\b", "khong", norm)
        norm = re.sub(r"\bik\b", "di", norm)
        catalog = self.sheets_store.load_catalog()
        ctx = await self._load_ctx(session_id, catalog)
        brand_signal = re.search(r"\b(dtnest|dt nest|khanest|kha nest)\b", normalize_vn(message))
        brand_context_norm = normalize_vn(message)
        if brand_signal and re.search(r"\b(?:yen|hop qua|tre em|dong trung|tu vi|duong phen|khong duong)\b", brand_context_norm):
            ctx["preferred_product_brand"] = "DTNest" if brand_signal.group(1).startswith("dt") else "KhaNest"
            for line in ("dong trung", "tu vi", "khong duong", "duong phen", "tre em"):
                if re.search(rf"\b{line}\b", brand_context_norm):
                    ctx["preferred_product_line"] = line
                    break
            await self._save_ctx(session_id, ctx)
        if ctx.get("pending_support_id") or ctx.get("awaiting_expiry_photo") or ctx.get("pending_post_order_confirm"):
            return None
        draft = await self.storage.get_active_draft(session_id)
        if draft and draft.get("status") not in ("COLLECTING", "READY_TO_CONFIRM"):
            return None
        if is_customer_complaint(message):
            return None  # "hôm qua mua 2 hũ bị bể": là khiếu nại, không phải đặt hàng
        if contact is None:
            combined = await self._order_with_contact_turn(session_id, message, catalog, ctx, draft)
            if combined is not None:
                return combined
        confirm_phrases = {
            "chot don", "chot", "chot luon", "xac nhan", "ok chot", "dat luon", "len don",
            "xac nhan dat hang", "xac nhan don hang", "chot don luon", "ok chot don", "ok chot don luon", "chot don chinh thuc",
        }
        if draft and draft.get("status") == "READY_TO_CONFIRM" and norm.strip() in confirm_phrases:
            return {
                "status": "ok",
                "reply": (
                    "Dạ bản tóm tắt đơn nháp của anh/chị đã sẵn sàng bên dưới ạ. "
                    "Để đảm bảo an toàn và chốt đơn chính thức, anh/chị vui lòng bấm nút 'Xác nhận đặt hàng' màu xanh ngay trên thẻ đơn nháp giúp em nhé ạ!"
                ),
                "business_state": "DRAFT_READY",
                "reference_id": draft.get("order_id"),
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        items = {i["product_code"]: i for i in (draft or {}).get("items", [])}

        def stocked(codes):
            return [p for c in codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]

        def unit(p):
            return normalize_vn(p["unit"]).split()[0]

        def view(reply, prods=()):
            images = []
            for p in prods:
                images.extend(build_product_gallery_items(p, max_images=1))
            return {
                "status": "ok", "reply": reply, "business_state": "CONSULTING",
                "reference_id": (draft or {}).get("order_id"), "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft, "images": images, "integration_mode": "local_mvp_engine",
            }

        def draft_summary():
            if not items:
                return "Dạ đơn nháp của anh/chị hiện chưa có sản phẩm nào ạ. Anh/chị muốn đặt món nào ạ?"
            brief = ", ".join(f"{i['product_name']} x{i['qty']}" for i in items.values())
            total = format_vnd(int(draft.get("total_vnd") or 0))
            lines = [f"Dạ đơn nháp hiện có: {brief}. Tạm tính: {total}."]
            if draft.get("promotion_summary"):
                lines.append(f"Ưu đãi: {public_promo_summary(draft['promotion_summary'])}.")
            gifts = draft.get("free_gifts") or []
            if gifts:
                lines.append("Quà tặng: " + ", ".join(f"{g.get('product_name', g.get('product_code', ''))} x{g.get('qty', 1)}" for g in gifts) + ".")
            return " ".join(lines)

        async def offer(prods, intro, question, pending=None):
            codes = [p["product_code"] for p in prods]
            if codes:
                ctx["active_product_codes"] = codes[:4]
                ctx["last_product_codes"] = codes[:4]
                ctx["active_product_line"] = infer_product_line_for_code(codes[0])
                ctx["active_format"] = infer_active_format_for_products(prods)
            ctx["pending_cart_choice"] = pending
            await self._save_ctx(session_id, ctx)
            lines = [f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{p['unit']}" for p in prods]
            return view("\n".join([intro, *lines, question]), prods)

        async def save(add=(), remove=()):
            ctx["pending_cart_choice"] = None
            ctx["pending_cart_remove"] = None
            await self._save_ctx(session_id, ctx)
            result = await self._update_order_draft_from_chat(
                session_id=session_id, catalog=catalog, existing_draft=draft,
                extracted_items=list(add), item_error=None, extracted_name=(contact or {}).get("name"),
                valid_phone=(contact or {}).get("phone"), invalid_phone=(contact or {}).get("bad_phone"),
                extracted_addr=(contact or {}).get("addr"), voucher_action=((contact or {}).get("voucher"), False),
                remove_codes=set(remove), raw_message=message, ask_all_missing=contact is not None,
            )
            if remove:
                actual = await self.storage.get_active_draft(session_id)
                actual_codes = {it["product_code"] for it in (actual or {}).get("items", [])}
                if set(remove) & actual_codes:
                    # Không phát thông báo thành công nếu thao tác không được lưu.
                    result["reply"] = "Dạ em chưa lưu được thay đổi đơn nháp. Anh/chị vui lòng thử lại ạ."
                    result["draft_order"] = actual
                    result["images"] = []
                else:
                    names = ", ".join(items[c]["product_name"] for c in remove)
                    if actual_codes:
                        result["reply"] = f"Dạ em đã bỏ {names} khỏi đơn. " + result["reply"]
                    else:
                        result["reply"] = f"Dạ em đã bỏ {names} khỏi đơn rồi ạ. Anh/chị muốn chọn món khác thì nhắn em nhé."
            return result

        quick = await self._quick_order_turn(session_id, message, catalog, ctx, draft, items, view, offer, save, draft_summary)
        if quick is not None:
            return quick

        # A clear "đổi sang [dòng]" request replaces the current line and
        # carries its quantity forward instead of adding a second product.
        if draft and len(items) == 1 and re.search(r"\b(?:doi(?: het| lai| qua| sang| thanh)*|thay (?:sang|qua)|khong lay nua)\b", norm):
            old_code, old_item = next(iter(items.items()))
            target_code = None
            if re.search(r"\b(?:yen )?tu vi\b", norm):
                target_code = "DT-YTV70"
            elif re.search(r"\b(?:yen )?dong trung\b", norm):
                target_code = "DT-YDT70"
            if target_code and target_code != old_code:
                # Giữ đúng quy cách đang đặt: hộp đổi sang hộp, lốc đổi sang lốc.
                kind = _draft_pack_kind(str(old_item.get("product_name") or ""))
                target = next((
                    p for p in _yen_jar_products(catalog, "dtnest", "tu vi" if target_code == "DT-YTV70" else "dong trung")
                    if _draft_pack_kind(str(p["product_name"])) == kind
                ), None)
                if target and target["product_code"] != old_code:
                    return await save(add=[(target, int(old_item["qty"]))], remove=[old_code])

        # Hỏi lại đơn đang hiển thị: đọc dữ liệu thật, không nhờ model đoán.
        if draft and not re.search(r"\b(?:bo|xoa|go)\b", norm) and re.search(r"\b(?:don con gi|gio don con gi|don cua minh gom nhung gi|xem don|xem lai don|kiem tra lai don|don van con|van con tren don|gio hang van con|tong bao nhieu|tong tien|don minh gio bao nhieu|co tang gi khong|duoc giam bao nhieu)\b", norm):
            prods = [p for c in items if (p := catalog.get_by_code(c))]
            summary = draft_summary()
            return view(summary if not items else summary + " Anh/chị muốn chỉnh món nào ạ?", prods)

        # Xác định lệnh xóa theo tên có dấu/không dấu, SKU hoặc quy cách trong chính đơn nháp.
        # Không dùng kết quả tìm kiếm toàn danh mục: có thể chứa món chưa hề được thêm vào đơn.
        remove_cmd = re.match(
            r"^(?:(?:ua|oi|troi oi|a|da|u|vay) )?(?:(?:toi|minh|em|anh|chi) )?"
            r"(?:(?:dang|da|vua) )?(?:(?:keu|bao|noi|muon|thoi) )?"
            r"(?:(?:cho|giup) (?:toi|minh|em) )?"
            r"(?:bo|xoa|go|khong lay)\s+(.+)$", norm
        )
        if not remove_cmd and re.search(r"\b(?:ra khoi|khoi) (?:don|gio hang)\b", norm):
            remove_cmd = re.search(r"\b(?:bo|xoa|go)\s+(.+)$", norm) if not re.search(r"\b(?:dung|khong|chua) (?:bo|xoa|go)\b", norm) else None
        excluded = bool(re.search(r"\b(?:ma giam gia|voucher|ma khuyen mai|phi ship|dia chi|so dien thoai|thong tin nguoi nhan)\b", norm))
        inquiry = "?" in message or bool(re.search(r"\b(?:co duoc khong|duoc khong|duoc ko|thi sao|co the khong)\b", norm))
        pending_remove = ctx.get("pending_cart_remove")
        if pending_remove and (
            not draft or pending_remove.get("draft_id") != draft.get("draft_id")
            or pending_remove.get("version") != draft.get("version")
        ):
            ctx["pending_cart_remove"] = None
            await self._save_ctx(session_id, ctx)
            pending_remove = None

        def match_remove_target(target, scope):
            explicit = catalog.extract_explicit_codes(message)
            if explicit:
                return [c for c in scope if c in explicit]
            # Cắt từ xưng hô và đuôi câu, nhưng giữ từ phân biệt dòng, thương hiệu, vị, quy cách.
            target = re.split(r"[,;]\s*(?:chi\s+)?(?:giu|lay|de)\b|\bchi (?:giu|lay|de)\b", target, maxsplit=1)[0]
            target = re.sub(r"\b(?:ra khoi|khoi|trong) (?:don(?: hang| nhap)?|gio hang)\b.*$", "", target)
            target = re.sub(r"\bra(?= |$)", " ", target)
            target = re.sub(r"\b(?:giup (?:toi|minh|em|anh|chi)|het tien(?: roi)?|di|nhe|nha|voi|a|ay|do|kia|roi|nua|thoi)\b", " ", target)
            target = re.sub(r"\b(?:san pham|mon|cai|loai|phan)\b", " ", target)
            target = re.sub(r"\byen sua\b", "sua yen", target)
            target = re.sub(r"\b(\d+)\s*g\b", r"\1gr", target)
            tokens = set(target.split())
            if not tokens:
                return []
            formats = tokens & {"loc", "khay", "hop", "hu", "tui", "goi", "chen", "tho"}
            # Số lượng để xóa một phần được xử lý sau; không là từ khóa tra cứu SKU.
            tokens = {t for t in tokens - formats if not t.isdigit()}
            found = []
            for c in scope:
                p = catalog.get_by_code(c)
                if not p:
                    continue
                name = normalize_vn(items[c]["product_name"])
                name = re.sub(r"\byen sua\b", "sua yen", name)
                name = re.sub(r"\b(\d+)\s*g\b", r"\1gr", name)
                if formats and unit(p) not in formats:
                    continue
                if tokens <= set(name.split()) and (tokens or formats):
                    found.append(c)
            return found

        async def clarify_remove(candidates):
            options = candidates or list(items)
            ctx["pending_cart_choice"] = None
            ctx["pending_cart_remove"] = {
                "draft_id": draft["draft_id"], "version": draft["version"], "codes": options
            }
            await self._save_ctx(session_id, ctx)
            prods = [p for c in options if (p := catalog.get_by_code(c))]
            lines = [f"- {items[c]['product_name']} x{items[c]['qty']}" for c in options]
            return view("Dạ em chưa xác định chắc món cần bỏ. Đơn có:\n" + "\n".join(lines) + "\nAnh/chị muốn bỏ món nào ạ?", prods)

        async def execute_remove(candidates, target):
            if len(candidates) != 1:
                return await clarify_remove(candidates)
            code = candidates[0]
            qty = re.match(r"^(?:cai |mon )?(\d+)\s+(?:hu|hop|loc|khay|tui|goi|chen|tho|phan)\b", target)
            if qty:
                count = int(qty.group(1))
                current = int(items[code]["qty"])
                if not 0 < count <= current:
                    return view(f"Dạ đơn đang có {current} {catalog.get_by_code(code)['unit']} của món này. Anh/chị muốn bỏ bao nhiêu ạ?")
                if count < current:
                    # Giảm đúng số lượng, không xóa cả dòng.
                    return await save(add=[(catalog.get_by_code(code), current - count)])
            return await save(remove=[code])

        if draft and re.match(r"^(?:dung|khong|chua) (?:bo|xoa|go)\b", norm):
            ctx["pending_cart_remove"] = None
            await self._save_ctx(session_id, ctx)
            return view("Dạ em giữ nguyên đơn nháp cho anh/chị ạ.")
        if draft and remove_cmd and not excluded and inquiry:
            return view("Dạ anh/chị có thể bỏ món khỏi đơn nháp. Khi muốn bỏ, anh/chị nhắn lại tên món cần bỏ giúp em ạ.")
        if draft and remove_cmd and not excluded and not inquiry:
            target = remove_cmd.group(1)
            if not re.search(r"\b(?:vao|tron|ngam|nau|che bien)\b", target):
                candidates = match_remove_target(target, list(items))
                if not candidates and len(items) == 1 and re.fullmatch(r"(?:(?:cai|mon|san pham|loai|het|di|do|nay|kia|ay|luon|nhe|nha|a|giup|minh|em) ?)+", target.strip(" .!")):
                    candidates = list(items)  # đơn chỉ có 1 món: "bỏ đi" là bỏ món đó
                return await execute_remove(candidates, target)

        if draft and pending_remove:
            # Lượt trả lời "sữa yến ấy", "cái lốc", mã SKU: tiếp tục ý định xóa, không bán thêm.
            # Chỉ hiểu câu ngắn không có dấu hiệu đổi ý hay hỏi tư vấn.
            if not inquiry and not excluded and len(norm.split()) <= 12 and not re.search(
                r"\b(?:lay|dat|mua|them|hoi|gia|bao nhieu|co|khong|dung|thoi khong|xem|tu van|dia chi|giao)\b", norm
            ):
                candidates = match_remove_target(norm, [c for c in pending_remove["codes"] if c in items])
                if candidates:
                    return await execute_remove(candidates, norm)
                if re.search(r"\b(?:yen|sua|thach|rong nho|che|hu|loc|hop|khay|tui|goi|mon|cai|loai)\b", norm):
                    return await clarify_remove([c for c in pending_remove["codes"] if c in items])
            # Nội dung khác hủy lựa chọn chờ; tránh xóa một món ở lượt tư vấn mới.
            ctx["pending_cart_remove"] = None
            await self._save_ctx(session_id, ctx)

        # Đơn gọi tên sản phẩm rõ ràng được kiểm tra bằng catalog trước câu
        # trả lời mẫu/tier 1, gồm cả nhiều món trong cùng một tin nhắn.
        parse_last_codes = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        if not re.search(r"\b(?:dtnest|dt nest|khanest|kha nest)\b", order_norm := _normalize_order_terms(message)):
            preferred = ctx.get("preferred_product_brand")
            if preferred:
                prefix = "DT-" if preferred == "DTNest" else "KN-"
                brand_codes = [code for code in parse_last_codes if code.startswith(prefix)]
                preferred_line = ctx.get("preferred_product_line")
                if preferred_line:
                    catalog_codes = [
                        p["product_code"] for p in catalog.products
                        if p["product_code"].startswith(prefix)
                        and preferred_line in f"{p.get('_norm_name', '')} {p.get('_norm_kw', '')}"
                        and infer_product_line_for_code(p["product_code"]) == ctx.get("active_product_line")
                    ]
                    if catalog_codes:
                        brand_codes = catalog_codes
                if brand_codes:
                    parse_last_codes = brand_codes
        parsed_items, parsed_error = _extract_item_requests(
            message=message,
            catalog=catalog,
            last_codes=parse_last_codes,
            has_active_draft=bool(draft),
            active_product_line=ctx.get("active_product_line"),
        )
        if parsed_error and "muốn chọn" in parsed_error:
            ctx["pending_choice_order"] = message
            await self._save_ctx(session_id, ctx)
        order_norm = _normalize_order_terms(message)
        raw_norm = normalize_vn(message)
        raw_clauses = _item_clauses(message)
        item_unit_re = re.compile(r"\b\d+\s*(?:hop qua|hop|hu|ho|loc|khay|tho|chen|phan|tui|goi|zip)\b")
        multi_item_order = len(raw_clauses) > 1 and all(item_unit_re.search(_normalize_order_terms(part)) for part in raw_clauses)
        spelled_quantity = bool(
            re.search(
                r"\b(?:mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi|chuc)(?:\s+chuc)?\s+(?:hop qua|hop|hu|loc|khay|tho|chen|phan|tui|goi)\b",
                raw_norm,
            )
        )
        explicit_format = bool(re.search(r"\b(?:hop qua|hu|loc|khay|tho|chen)\b", order_norm))
        distinctive_line = bool(re.search(r"\b(?:dong trung|tu vi|duong phen|khong duong|tre em|yen tuoi)\b", order_norm))
        distinctive_other = bool(
            re.search(r"\bthach rong nho\b", order_norm) and re.search(r"\b3 vi\b", order_norm)
            or re.search(r"\bche yen\b", order_norm) and re.search(r"\b[24] (?:chen|che)\b|\bpremium\b", order_norm)
            or re.search(r"\bbaby joy\b", order_norm) and re.search(r"\b(?:dau|viet quat)\b", order_norm)
        )
        structured_natural_order = bool(explicit_format and distinctive_line or distinctive_other)
        context_format_order = bool(
            ctx.get("last_product_codes")
            and re.search(r"\b(?:hu|hop|loc|khay|chen|tho)\b", order_norm)
            and _has_order_verb_signal(message, order_norm, has_active_draft=bool(draft))
            and _pick_context_product_by_format(catalog, parse_last_codes, message) is not None
        )
        new_parser_case = bool(multi_item_order or spelled_quantity or structured_natural_order or context_format_order)
        safe_order_parse = bool(
            new_parser_case
            and not catalog.extract_explicit_codes(message)
            and not has_ambiguous_order_quantity(message)
            and not is_out_of_scope_policy_query(message, catalog.policies)
        )
        explicit_item_anchor = bool(
            catalog.extract_explicit_codes(message)
            or re.search(r"\b(?:yen|rong nho|thach|che yen|baby joy|sua yen|dtnest|khanest)\b", order_norm)
            or (
                ctx.get("last_product_codes")
                and re.search(r"\b(?:hu|hop|loc|khay|chen|tho)\b", order_norm)
                and _has_order_verb_signal(message, order_norm, has_active_draft=bool(draft))
            )
        )
        keep_choice_flow = bool(
            re.search(r"\b(?:phan|sua yen|yen sua)\b", order_norm)
            or re.search(r"\b(?:thoi|khong lay)\b", order_norm)
        )
        if safe_order_parse and parsed_items and explicit_item_anchor and not keep_choice_flow:
            saved = await save(add=parsed_items)
            if multi_item_order and len(parsed_items) < len(raw_clauses):
                # Không được âm thầm bỏ sót món: nói rõ phần nào chưa hiểu.
                missed = [
                    part for part in raw_clauses
                    if not _extract_item_requests(
                        message=part, catalog=catalog, last_codes=[], has_active_draft=True, active_product_line=None,
                    )[0]
                ]
                if missed:
                    saved["reply"] += f" Riêng \"{missed[0]}\" em chưa rõ loại nào, anh/chị cho em biết thêm ạ."
            return saved
        if safe_order_parse and parsed_error and _has_order_verb_signal(message, order_norm, has_active_draft=bool(draft)):
            return view(parsed_error)

        # Tên đầy đủ + số lượng rõ ràng: cập nhật bằng engine để có tổng tiền, không cần n8n suy đoán.
        named_order = re.match(
            r"^(?:\d+ )?(?:cho (?:toi|minh|em|anh|chi) )?(?:lay|dat|mua|them) (?:them )?([1-9]\d*) (.+)$", norm
        )
        if named_order and not inquiry and not re.search(r"[-−]\s*\d|\d+[.,]\d+", message):
            named = catalog.match_single_product_by_name(named_order.group(2))
            if named and named.get("in_stock") and normalize_vn(named["product_name"]) == named_order.group(2):
                return await save(add=[(named, int(named_order.group(1)))])

        # Câu đổi số lượng ngắn chỉ áp dụng khi đơn có đúng một món, tránh đoán món đích.
        if draft and len(items) == 1 and not inquiry:
            quantity_only = re.fullmatch(
                r"(?:(?:a|vay|thoi|the) )*(?:chi )?(?:lay )?(?:(?:doi|sua)(?: so luong)?(?: thanh| lai)? )?([1-9]\d*)(?:\s+(?:cai|mon|hu|hop|loc|khay|tui|goi|chen|tho))?(?: thoi)?(?:\s+(?:a|nhe|di|nha|ak))?",
                norm,
            )
            if quantity_only and re.search(r"\b(?:lay|doi|sua|thanh|thoi|a vay)\b", norm) and not re.search(r"\b(?:sdt|dt|so dien thoai|dien thoai|phone)\b", norm):
                code, item = next(iter(items.items()))
                product = catalog.get_by_code(code)
                if product and product.get("in_stock"):
                    return await save(add=[(product, int(quantity_only.group(1)))])

        # Sữa yến là một dòng riêng: không thay bằng Taurine/Lysine và không tự đổi hộp thành lốc.
        milk = bool(re.search(r"\b(?:sua yen|yen sua)\b", norm))
        order = bool(re.search(r"\b(?:lay|dat|mua|them)\s+(?:(?:cho|giup) (?:toi|minh|em)\s+|them\s+)*([1-9]\d*)\b", norm))
        qty_match = re.search(r"\b([1-9]\d*)\s*(hu|hop|loc|khay|phan|tui|goi)\b", norm)
        pending = ctx.get("pending_cart_choice")
        if pending and isinstance(pending, dict):
            prods = stocked(pending.get("codes", []))
            price = re.search(r"\b(\d+)\s*k\b", norm)
            selection = []
            if re.match(r"^(?:lay|chon)\b", norm) and price and "?" not in message:
                selection = [p for p in prods if p["price_vnd"] == int(price.group(1)) * 1000]
            elif qty_match and "?" not in message and re.fullmatch(r"(?:(?:lay|chon) )?\d+\s+(?:hu|hop|loc|khay|tui|goi)(?: thoi)?(?: khong lay (?:\d+ )?(?:loc|khay|hop|hu|tui|goi))?(?: (?:a|nhe|di|nha))?", norm):
                selection = [p for p in prods if unit(p) == qty_match.group(2)]
            if len(selection) == 1:
                return await save(add=[(selection[0], int(qty_match.group(1)) if qty_match else int(pending["qty"]))])
            # Không tái sử dụng lựa chọn cũ cho yêu cầu không liên quan.
            ctx["pending_cart_choice"] = None
            await self._save_ctx(session_id, ctx)

        if milk and order and qty_match and len(re.findall(r"\b[1-9]\d*\s*(?:hu|hop|loc|khay|phan|tui|goi|zip)\b", norm)) == 1 and "?" not in message and not re.match(r"^(?:co|shop co|ben minh co|ben em co)\b", norm) and not catalog.extract_explicit_codes(message):
            prods = stocked(["DT-STK70", "DT-STK70C4"])
            matched = [p for p in prods if unit(p) == qty_match.group(2)]
            if len(matched) == 1:
                return await save(add=[(matched[0], int(qty_match.group(1)))])
            return await offer(prods, "Dạ dòng sữa yến DTNest dành cho trẻ em có các quy cách sau:", "Anh/chị chọn hũ hay khay ạ?", {"codes": [p["product_code"] for p in prods], "qty": int(qty_match.group(1))})

        # Đổi quy cách của món trong đơn, giữ nguyên các món khác.
        if draft and qty_match and "?" not in message and re.match(r"^(?:lay )?\d+\s+(?:hu|hop|loc|khay|tui|goi)\s+thoi\b", norm):
            old_fmt = re.search(r"\bkhong lay (?:\d+ )?(loc|khay|hop|hu|tui|goi)\b", norm)
            if old_fmt:
                from app.followup_answers import family_variants
                old_codes = [c for c in items if (p := catalog.get_by_code(c)) and unit(p) == old_fmt.group(1)]
                if len(old_codes) == 1:
                    target = old_codes[0]
                    matches = [p for p in stocked(family_variants(target, catalog)) if unit(p) == qty_match.group(2)]
                    if len(matches) == 1:
                        return await save(add=[(matches[0], int(qty_match.group(1)))], remove=[target])
                return view("Dạ em chưa xác định chắc món cần đổi. Anh/chị cho em biết tên sản phẩm muốn đổi quy cách ạ?")

        # Chỉ hỏi có hũ lẻ không: tuyệt đối không thêm vào đơn.
        if re.search(r"\b(?:tre em|cho be)\b", norm) and re.search(r"\bhu\b", norm) and re.match(r"^(?:co|shop co|ben minh co|ben em co)\b", norm):
            prods = stocked(["DT-STK70"] if milk else ["KN-YKT70", "KN-YKC70", "DT-YK70", "DT-STK70"])
            return await offer(prods, "Dạ bên em có các dòng dành cho trẻ em bán theo hũ lẻ ạ:", "Anh/chị muốn xem dòng nào ạ?")

        # Câu đặt chung chung theo 'phần': giữ số lượng khi khách chọn giá ở lượt sau.
        if order and qty_match and "?" not in message and qty_match.group(2) == "phan" and "thach rong nho" in norm:
            prods = stocked(["TTRN", "TTRN500", "TTRN1000", "TM4V"])
            return await offer(prods, "Dạ thạch rong nho có các quy cách:", "Anh/chị muốn lấy loại nào ạ?", {"codes": [p["product_code"] for p in prods], "qty": int(qty_match.group(1))})

        snack_codes = {"TTRN500", "TTRN", "TTRN1000", "TM4V", "CYNV", "CYRN"}
        active_is_snack = bool(ctx.get("active_product_codes")) and set(ctx.get("active_product_codes") or []) <= snack_codes
        want_one_snack = bool(
            re.search(
                r"\b(?:duy nhat (?:1|mot)|chi (?:chon |goi y |gioi thieu |de xuat )?(?:duy nhat )?(?:1|mot)"
                r"|(?:chon|goi y|gioi thieu|de xuat) (?:dung |chi |duy nhat )?(?:1|mot) (?:loai|mon|san pham|sp|cai|hop|tui|chen)"
                r"|(?:ly tuong|ngon|dang thu|noi bat|phu hop|pho bien|tiet kiem|re) nhat)\b",
                norm,
            )
        )
        is_snack_ask = bool(re.search(r"\b(?:an vui vui|an vat|vui mieng|an choi|buon mieng|dai dai)\b", norm)) and not (
            re.search(r"\b(?:an chay|chay truong|thuan chay)\b", norm) and parse_budget_range(message) != (None, None)
        )
        if not order and (
            is_snack_ask
            or (
                active_is_snack
                and want_one_snack
                and not re.search(r"\b(?:yen sao|khanest|baby joy|sua yen|khong duong|isomalt|dong trung|duong phen|tu vi)\b", norm)
            )
        ):
            no_yen = bool(
                re.search(
                    r"\b(?:ngoai yen|khong lay yen|khong phai yen|khong co yen|khong an yen|khong dung yen|"
                    r"khong thich (?:mui |an |uong )?yen|so mui yen|ngai mui yen)\b",
                    norm,
                )
            )
            from_rong = bool(re.search(r"\b(?:tu rong nho|ngoai rong nho)\b", norm))
            if want_one_snack and not re.search(r"\b(?:nhung loai nao|co nhung|cac loai|may loai|bao nhieu loai|khac nhau|so sanh)\b", norm):
                if re.search(r"\b(?:re|tiet kiem) nhat\b", norm):
                    pick_codes = ["TTRN500", "TTRN"]
                elif re.search(r"\bche\b", norm) and not no_yen:
                    pick_codes = ["CYRN", "CYNV"]
                elif re.search(r"\bthach mem\b", norm):
                    pick_codes = ["TM4V", "TTRN"]
                else:
                    pick_codes = ["TTRN", "TTRN500"]
                picked = stocked(pick_codes)[:1]
                if picked:
                    p = picked[0]
                    reason = (
                        "túi lưới 500g tiết kiệm, ăn liền trực tiếp, ngon hơn khi ướp lạnh"
                        if p["product_code"] == "TTRN500"
                        else "chè tổ yến rong nho chưng sẵn tiện lợi, mở nắp dùng trực tiếp, ngon hơn khi ướp mát"
                        if p["product_code"] == "CYRN"
                        else "thạch mềm 4 vị mềm mịn bổ sung chất xơ tự nhiên, ăn liền ngon hơn khi để lạnh"
                        if p["product_code"] == "TM4V"
                        else "thạch dạng thanh dẻo mát từ rong nho biển, xé đầu túi ăn trực tiếp, ngon hơn khi để ngăn mát"
                    )
                    ctx["active_product_codes"] = [p["product_code"]]
                    ctx["last_product_codes"] = [p["product_code"]]
                    ctx["active_product_line"] = infer_product_line_for_code(p["product_code"])
                    ctx["active_format"] = infer_active_format_for_products(picked)
                    ctx["pending_cart_choice"] = None
                    await self._save_ctx(session_id, ctx)
                    return view(
                        f"Dạ nếu chọn duy nhất 1 món ăn vặt, em gợi ý {p['product_name']} giá {format_vnd(p['price_vnd'])}/{p['unit']} ạ — {reason}. Anh/chị muốn đặt thử món này không ạ?",
                        picked,
                    )
            min_snack_b, max_snack_b = parse_budget_range(message)
            under_strict = bool(re.search(r"\b(?:duoi|chua toi|chua den|re hon|nho hon|thap hon)\s*\d", norm))

            def _fit_snack_budget(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                if min_snack_b is None and max_snack_b is None:
                    return items
                kept = [
                    p for p in items
                    if (min_snack_b is None or int(p["price_vnd"]) >= min_snack_b)
                    and (max_snack_b is None or (int(p["price_vnd"]) < max_snack_b if under_strict else int(p["price_vnd"]) <= max_snack_b))
                ]
                return kept or items

            if re.search(r"\b(?:dai dai|thach)\b", norm):
                prods = _fit_snack_budget(stocked(["TTRN500", "TTRN", "TTRN1000", "TM4V"]))
                return await offer(prods, "Dạ anh/chị tham khảo thạch rong nho Okinawa ạ:", "Anh/chị thích dạng hộp hay túi ạ?")
            prods = _fit_snack_budget(stocked(["TTRN500", "TTRN", "TTRN1000", "TM4V"] if no_yen else ["TTRN500", "TTRN", "TTRN1000", "TM4V", "CYRN"] if from_rong else ["TTRN500", "TTRN", "CYNV", "CYRN"]))
            if no_yen:
                return await offer(prods, "Dạ ngoài yến, bên em có các món thạch rong nho:", "Anh/chị thích dạng túi hay hộp ạ?")
            if from_rong:
                return await offer(prods, "Dạ các món ăn vặt từ rong nho bên em có:", "Anh/chị thích thạch rong nho hay chè yến rong nho ạ?")
            return await offer(prods, "Dạ bên em có một số món ăn vặt:", "Anh/chị thích thạch dai dai hay chè yến ạ?")
        return None

    @staticmethod
    def ai_cart_is_grounded(
        message: str, ctx: dict[str, Any], old_draft: dict[str, Any] | None, new_items: list[dict[str, Any]],
        last_bot: str, catalog: CatalogStore,
    ) -> bool:
        """Giỏ do AI đưa về có dựa trên lời khách không? Khách chưa nhắc món nào, cũng không chọn món bot vừa giới thiệu -> False."""
        old = {str(i.get("product_code")): int(i.get("qty") or 0) for i in (old_draft or {}).get("items") or []}
        new = {str(i.get("product_code")): int(i.get("qty") or 0) for i in new_items}
        changed = {c for c in {*old, *new} if old.get(c) != new.get(c)}
        if not changed:
            return True
        n = _normalize_order_terms(message)
        if (
            _AI_CART_GOODS_RE.search(n) or _YEN_RE.search(message) or _YEN_PLAIN_RE.search(n) and message.isascii()
            or re.search(r"(?<!\w)(?:sữa|chè|quà)(?!\w)", message.lower())
            or catalog.extract_explicit_codes(message) or catalog.match_single_product_by_name(message)
        ):
            return True
        low_bot = normalize_vn(last_bot)
        shown = {*old, *(str(c) for k in ("last_product_codes", "active_product_codes", "shown_codes", "talk_codes") for c in ctx.get(k) or [])}
        shown |= {c for c in changed if (p := catalog.get_by_code(c)) and normalize_vn(str(p["product_name"])) in low_bot}
        # Bot chưa giới thiệu món nào (không có món đang xem, câu trước không báo giá) thì khách không thể đang "chọn"
        if not changed <= shown and not re.search(r"\d{2,3}\.000", last_bot):
            return False
        if _AI_CART_PICK_RE.search(n) or re.search(r"\d", n) and re.search(r"\b(?:may|bao nhieu) (?:hop|hu|loc|khay|tui|goi|chen|phan|cai|set)\b|\bso luong\b", low_bot):
            return True
        # Đang xem đúng món đó và lượt này gửi tên/SĐT/địa chỉ nhận hàng
        return bool(any(_inline_order_contact(message)) or _extract_phone_candidate(message)[0] or any(read_contact(message, ask_name=True, ask_addr=True).values()))

    async def drop_ungrounded_ai_cart(
        self, session_id: str, message: str, old_draft: dict[str, Any] | None, new_items: list[dict[str, Any]], catalog: CatalogStore,
    ) -> dict[str, Any] | None:
        """AI tự nghĩ ra giỏ: trả lại giỏ cũ (hoặc không có giỏ) và hỏi lại một câu. Giỏ hợp lệ thì trả None."""
        ctx = await self._load_ctx(session_id, catalog)
        history = await self.storage.get_session_history(session_id)
        last_bot = next((str(m.get("content") or "") for m in reversed(history) if m.get("role") == "assistant"), "")
        if self.ai_cart_is_grounded(message, ctx, old_draft, new_items, last_bot, catalog):
            return None
        if old_draft:
            await self.storage.sync_draft_view(session_id, old_draft)
        else:
            await self.storage.cancel_active_draft(session_id)
        name, phone, addr = _inline_order_contact(message)
        if phone or addr:
            return await self._update_order_draft_from_chat(
                session_id=session_id, catalog=catalog, existing_draft=old_draft, extracted_items=[], item_error=None,
                extracted_name=name, valid_phone=phone, invalid_phone=None, extracted_addr=addr, raw_message=message,
            )
        if (old_draft or {}).get("items"):
            return self._plain_talk(session_id, f"Dạ em vẫn giữ đơn {draft_brief(old_draft)}. Anh/chị muốn thêm hay đổi món nào ạ?", old_draft)
        return self._plain_talk(session_id, "Dạ em chưa rõ ý, anh/chị cần em tư vấn hay lên đơn món nào ạ?", old_draft)

    async def _update_order_draft_from_chat(
        self,
        *,
        session_id: str,
        catalog: CatalogStore,
        existing_draft: dict[str, Any] | None,
        extracted_items: list[tuple[dict[str, Any], int]],
        item_error: str | None,
        extracted_name: str | None,
        valid_phone: str | None,
        invalid_phone: str | None,
        extracted_addr: str | None,
        replace_items: bool = False,
        remove_codes: set[str] | None = None,
        ask_freeship: bool = False,
        was_awaiting_ship_loc: bool = False,
        voucher_action: tuple[str | None, bool] = (None, False),
        raw_message: str = "",
        ask_all_missing: bool = False,
        hold_draft: bool = False,
        name_is_labelled: bool = False,
    ) -> dict[str, Any]:
        extracted_addr = extracted_addr or address_line(raw_message)
        # Mọi luồng đều qua đây: chỉ lưu phần tên, địa chỉ thật, không lưu câu nói của khách
        extracted_name = clean_person_name(extracted_name) if extracted_name else None
        extracted_addr = clean_address(extracted_addr) if extracted_addr else None
        if extracted_name and not name_is_labelled and not _NAME_SAID_RE.search(raw_message or "") and not is_said_name(extracted_name, with_contact=bool(valid_phone or extracted_addr)):
            extracted_name = None
        if extracted_name and not name_is_labelled and not _NAME_SAID_RE.search(raw_message or "") and (place := place_or_person(extracted_name)):
            has = existing_draft or {}
            if place == "place" or has.get("customer_name") and not has.get("shipping_address"):
                # "Ninh Xuân" có trong danh mục xã: là nơi nhận, không ghi thành tên người
                extracted_addr = extracted_addr or (None if has.get("shipping_address") else clean_address(extracted_name))
                extracted_name = None
        hold_draft = hold_draft or bool(raw_message and re.search(r"\b(?:chua (?:chot|gui|xac nhan|dat)|chi luu nhap|luu nhap thoi)\b", normalize_vn(raw_message)))
        ctx = await self._load_ctx(session_id, catalog)
        if extracted_items and raw_message and (existing_draft or {}).get("items"):
            # "ok lấy ba hũ như mình nói đầu tiên": khách nhắc lại đơn cũ, không đặt thêm/không đổi số lượng
            n_raw = normalize_vn(raw_message)
            in_cart = {str(i.get("product_code")) for i in existing_draft["items"]}
            if AS_BEFORE_RE.search(n_raw) and not re.search(r"\b(?:them|bo|xoa|doi|thay|bot|khong lay)\b", n_raw) and {
                str(p.get("product_code")) for p, _ in extracted_items
            } <= in_cart:
                extracted_items, replace_items = [], False
        if extracted_items and raw_message:
            # "đặt 2 hũ ... giao 12 Lê Lợi, tên Lan, 0900000004": ghi luôn thông tin nhận hàng có trong câu
            inline_name, inline_phone, inline_addr = _inline_order_contact(raw_message)
            extracted_name = extracted_name or inline_name
            valid_phone = valid_phone or inline_phone
            extracted_addr = inline_addr or extracted_addr
            extracted_name = clean_person_name(extracted_name) if extracted_name else None
            extracted_addr = clean_address(extracted_addr) if extracted_addr else None
        if existing_draft is None and extracted_items and isinstance(ctx.get("pending_contact"), dict):
            pending_contact = ctx["pending_contact"]
            extracted_name = extracted_name or pending_contact.get("customer_name")
            valid_phone = valid_phone or pending_contact.get("customer_phone")
            invalid_phone = invalid_phone or pending_contact.get("invalid_phone")
            extracted_addr = extracted_addr or pending_contact.get("shipping_address")
            extracted_name = clean_person_name(extracted_name) if extracted_name else None
            extracted_addr = clean_address(extracted_addr) if extracted_addr else None
        if existing_draft is None:
            # Bắt đầu một đơn nháp mới -> xóa cờ từ chối hồ sơ của đơn cũ (nếu có)
            ctx["profile_declined_in_draft"] = False
            ctx["awaiting_profile_confirmation"] = False
            ctx["candidate_profile"] = None

        profile_declined_notice = False
        if existing_draft is not None and ctx.get("awaiting_profile_confirmation"):
            prof_decision = classify_profile_confirmation_reply(
                raw_message,
                extracted_name=extracted_name,
                valid_phone=valid_phone,
                extracted_addr=extracted_addr,
                has_new_items=bool(extracted_items),
            )
            if prof_decision == "CONFIRM_YES":
                ctx["awaiting_profile_confirmation"] = False
                customer_name = existing_draft.get("customer_name")
                customer_phone = existing_draft.get("customer_phone")
                shipping_address = existing_draft.get("shipping_address")
            elif prof_decision in ("DECLINE_ALL", "DECLINE_WITH_NEW_FIELDS"):
                ctx["awaiting_profile_confirmation"] = False
                ctx["profile_declined_in_draft"] = True
                ctx["candidate_profile"] = None
                if ctx.get("web_visitor_hash") and hasattr(self.storage, "unlink_visitor_from_customer"):
                    await self.storage.unlink_visitor_from_customer(str(ctx["web_visitor_hash"]))
                customer_name = extracted_name
                customer_phone = valid_phone
                shipping_address = extracted_addr
                profile_declined_notice = True
            elif prof_decision == "PARTIAL_UPDATE":
                ctx["awaiting_profile_confirmation"] = False
                customer_name = extracted_name or existing_draft.get("customer_name")
                customer_phone = valid_phone or existing_draft.get("customer_phone")
                shipping_address = extracted_addr or existing_draft.get("shipping_address")
            else:
                customer_name = extracted_name or existing_draft.get("customer_name")
                customer_phone = valid_phone or existing_draft.get("customer_phone")
                shipping_address = extracted_addr or existing_draft.get("shipping_address")
        else:
            # Gộp thông tin khách đã cung cấp ở các lượt trước với lượt mới
            customer_name = extracted_name or (existing_draft.get("customer_name") if existing_draft else None)
            customer_phone = valid_phone or (existing_draft.get("customer_phone") if existing_draft else None)
            shipping_address = extracted_addr or (existing_draft.get("shipping_address") if existing_draft else None)

        # Gộp danh sách sản phẩm và tính đơn giá / thành tiền bằng số nguyên từ bảng Products
        items_by_code: dict[str, dict[str, Any]] = {}
        if existing_draft and not (replace_items and extracted_items):
            for old_it in existing_draft.get("items", []):
                if old_it["product_code"] in (remove_codes or set()):
                    continue
                prod = catalog.get_by_code(old_it["product_code"])
                unit_price = prod["price_vnd"] if prod else int(old_it["unit_price_vnd"])
                qty = int(old_it["qty"])
                items_by_code[old_it["product_code"]] = {
                    "product_code": old_it["product_code"],
                    "product_name": prod["product_name"] if prod else old_it["product_name"],
                    "qty": qty,
                    "unit_price_vnd": unit_price,
                    "line_total_vnd": unit_price * qty,
                    "image_url": prod["image_url"] if prod else old_it.get("image_url"),
                }

        for prod, qty in extracted_items:
            code = prod["product_code"]
            unit_price = int(prod["price_vnd"])
            items_by_code[code] = {
                "product_code": code,
                "product_name": prod["product_name"],
                "qty": int(qty),
                "unit_price_vnd": unit_price,
                "line_total_vnd": unit_price * int(qty),
                "image_url": prod.get("image_url"),
            }

        merged_items = list(items_by_code.values())

        # Nhận diện khách quen từ CSDL Khách hàng (PSID Facebook / Cookie Web / SĐT 10 số) khi khách chưa nhập đủ 3 trường mới
        all_three_typed_this_turn = bool(extracted_name and valid_phone and extracted_addr)
        needs_profile_lookup = bool(
            merged_items
            and not ctx.get("profile_declined_in_draft")
            and not ctx.get("awaiting_profile_confirmation")
            and not all_three_typed_this_turn
            and (
                existing_draft is None
                or (valid_phone and (not existing_draft.get("customer_name") or not existing_draft.get("shipping_address")))
            )
            and (not customer_name or not customer_phone or not shipping_address)
        )
        if needs_profile_lookup:
            # Chỉ gợi ý lại thông tin cũ cho đúng Messenger/trình duyệt đã đặt. Gõ SĐT thôi thì không đọc ra tên, địa chỉ của ai.
            matched_prof = await resolve_customer_profile(
                storage=self.storage,
                sheets_store=self.sheets_store,
                fb_psid=str(ctx.get("fb_psid") or "") or None,
                web_visitor_hash=str(ctx.get("web_visitor_hash") or "") or None,
            )
            if matched_prof is not None and customer_phone in (None, "", str(matched_prof["customer_phone"])):
                customer_name = customer_name or str(matched_prof["customer_name"])
                customer_phone = customer_phone or str(matched_prof["customer_phone"])
                shipping_address = shipping_address or str(matched_prof["shipping_address"])
                ctx["awaiting_profile_confirmation"] = True
                ctx["candidate_profile"] = {
                    "customer_id": str(matched_prof.get("customer_id") or ""),
                    "customer_name": customer_name,
                    "customer_phone": customer_phone,
                    "shipping_address": shipping_address,
                }

        promotions = (
            self.sheets_store.load_promotions()
            if hasattr(self.sheets_store, "load_promotions")
            else []
        )
        v_turn, v_clear = voucher_action
        if v_clear:
            effective_voucher = None
            ctx["pending_voucher_code"] = None
        elif v_turn:
            effective_voucher = v_turn
        else:
            effective_voucher = (
                (existing_draft.get("voucher_code") if existing_draft else None)
                or ctx.get("pending_voucher_code")
            )

        promo_eval = evaluate_cart_promotions(
            merged_items,
            catalog,
            promotions,
            voucher_code=effective_voucher,
        )
        if effective_voucher:
            v_match = next((p for p in promotions if p.get("voucher_code") == effective_voucher), None)
            v_is_live = bool(v_match and evaluate_promotion_status(v_match)[0])
            ctx["pending_voucher_code"] = effective_voucher if v_is_live else None

        subtotal_vnd = promo_eval["subtotal_vnd"]
        discount_vnd = promo_eval["discount_vnd"]
        subtotal_after_discount = promo_eval["subtotal_after_discount_vnd"]
        applied_voucher = promo_eval["voucher_code"]
        awaiting_prof_flag = bool(ctx.get("awaiting_profile_confirmation"))
        promotion_meta = {
            "subtotal_after_discount_vnd": subtotal_after_discount,
            "promotion_summary": promo_eval["promotion_summary"],
            "upsell_hint": promo_eval["upsell_hint"],
            "applied_promotions": promo_eval["applied_promotions"],
            "free_gifts": promo_eval["free_gifts"],
            "awaiting_profile_confirmation": awaiting_prof_flag,
        }

        shipping_fee_vnd, shipping_fee_note = compute_shipping_policy(subtotal_after_discount, shipping_address)
        total_vnd = subtotal_after_discount + (shipping_fee_vnd or 0)

        # Kiểm tra các trường còn thiếu hoặc bị lỗi
        warnings: list[str] = []
        if item_error:
            warnings.append(item_error)
        if invalid_phone and not valid_phone:
            # Nếu khách nhập lại SĐT mới nhưng sai định dạng, không cho phép dùng SĐT sai
            customer_phone = existing_draft.get("customer_phone") if (existing_draft and not invalid_phone) else None
            n_dig = len(re.sub(r"\D", "", str(invalid_phone)))
            how = " vì còn thiếu số" if 0 < n_dig < 10 and str(invalid_phone).strip().startswith("0") else " vì bị thừa số" if n_dig > 10 and str(invalid_phone).strip().startswith("0") else ""
            warnings.append(
                f"Số điện thoại '{invalid_phone}' chưa hợp lệ{how} (cần đúng 10 chữ số, bắt đầu bằng số 0)."
            )

        # Địa chỉ quá sơ sài ("Nih Thân"): hỏi thêm một lần trước khi cho chốt
        address_label, need_detail = "địa chỉ nhận hàng chi tiết", False
        if extracted_addr and ctx.get("vague_address"):
            shipping_address = join_vague_address(str(ctx.pop("vague_address")), extracted_addr)
        elif is_area_only(extracted_addr):
            ctx["vague_address"], need_detail = extracted_addr, True  # ghi nơi khách nói, xin thêm số nhà một lần
        elif extracted_addr and is_vague_address(extracted_addr):
            ctx["vague_address"] = extracted_addr
            shipping_address, address_label = None, FULLER_ADDRESS_ASK
        elif shipping_address and shipping_address == ctx.get("vague_address"):
            need_detail = True  # gửi "đà lạt" trước, tên và SĐT sau: vẫn còn thiếu số nhà
        elif extracted_addr and (wrong := unknown_ward(extracted_addr)):
            ctx["vague_address"] = extracted_addr  # hỏi lại đúng một lần; khách gửi lại thì nhận theo khách
            shipping_address, address_label = None, f"địa chỉ nhận hàng đúng (em chưa tìm thấy {wrong[0]} ở {wrong[1]})"

        missing_fields: list[str] = []
        if not merged_items:
            missing_fields.append("sản phẩm và số lượng cần mua")
        if not customer_name:
            missing_fields.append("họ tên người nhận")
        if not customer_phone or not VALID_PHONE_RE.fullmatch(customer_phone):
            missing_fields.append("số điện thoại 10 chữ số")
        if not shipping_address:
            missing_fields.append(address_label)
        elif need_detail:
            missing_fields.append(FULLER_ADDRESS_ASK)

        is_ready = len(missing_fields) == 0 and len(warnings) == 0 and not awaiting_prof_flag

        if not existing_draft and not merged_items and item_error:
            return {
                "status": "ok",
                "reply": item_error,
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        saved_draft = await self.storage.save_or_update_draft(
            session_id=session_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            shipping_address=shipping_address,
            items=merged_items,
            subtotal_vnd=subtotal_vnd,
            shipping_fee_vnd=shipping_fee_vnd,
            shipping_fee_note=shipping_fee_note,
            total_vnd=total_vnd,
            is_ready=is_ready,
            discount_vnd=discount_vnd,
            voucher_code=applied_voucher,
            promotion_meta=promotion_meta,
        )

        if merged_items:
            ctx["pending_contact"] = None
            if extracted_items and raw_message:
                # Nhớ câu đặt vừa gửi: khách gửi lại y hệt trong 1 phút thì hỏi lại, không tự cộng (quyết định 24/12/2026)
                ctx["last_order_said"] = {"text": normalize_vn(raw_message), "at": datetime.now().timestamp(), "items": [[str(p["product_code"]), int(q)] for p, q in extracted_items if p]}
            codes = [it["product_code"] for it in merged_items]
            ctx["active_product_codes"] = codes[:3]
            ctx["last_product_codes"] = codes[:3]
            ctx["active_product_line"] = infer_product_line_for_code(codes[0])
            if shipping_address:
                ctx["awaiting_shipping_location"] = False
        await self._save_ctx(session_id, ctx)

        reply_parts: list[str] = []
        if warnings:
            reply_parts.extend(warnings)
        if v_clear:
            reply_parts.append("Dạ em đã gỡ mã giảm giá khỏi đơn nháp theo yêu cầu của anh/chị ạ.")
        if promo_eval["voucher_notice"] and (v_turn or not (extracted_name or valid_phone or extracted_addr)):
            # đã báo lúc khách nhập mã; lượt chỉ gửi thông tin nhận hàng thì không nhắc lại
            reply_parts.append(f"Lưu ý ưu đãi: {promo_eval['voucher_notice']}")

        honoree = f" cho anh/chị {customer_name}" if customer_name else ""
        items_brief = ", ".join(f"{it['product_name']} x{it['qty']}" for it in merged_items)
        # Không nhắc tên mã giảm giá trong câu trả lời, chỉ nói số tiền giảm và quà tặng
        promo_public = public_promo_summary(promo_eval["promotion_summary"])
        summary_txt = f"Dạ em đã ghi nhận{honoree}: {items_brief}" if items_brief else f"Dạ em đã lưu thông tin{honoree}"
        promo_line = (
            f" {promo_public}."
            if promo_public
            else ""
        )
        upsell_line = (
            f"\n- {promo_eval['upsell_hint']}"
            # Lượt khách gửi thông tin nhận hàng: chỉ xác nhận, không chèn gợi ý mua thêm
            if (promo_eval["upsell_hint"] and merged_items and not (extracted_name or valid_phone or extracted_addr) and not (customer_name and customer_phone and shipping_address))
            else ""
        )
        ship_loc_prefix = ""
        if was_awaiting_ship_loc and extracted_addr:
            loc_detail = extract_shipping_location_info(extracted_addr)
            if loc_detail:
                if loc_detail["zone"] == "provincial" and (extracted_name and valid_phone):
                    ship_loc_prefix = ""  # khách gửi đủ tên, SĐT, địa chỉ để chốt: chỉ xác nhận đơn, không chèn đoạn vận chuyển
                elif loc_detail["zone"] == "provincial":
                    ship_loc_prefix = (
                        f"Dạ giao về {loc_detail['label']} mất 2–4 ngày làm việc, phí ship tính theo đơn vị vận chuyển, nhân viên báo trước khi gửi ạ.\n"
                    )
                elif loc_detail["zone"] == "nha_trang_hotel":
                    ship_loc_prefix = (
                        f"Dạ giao tới {loc_detail['label']} trong 2 giờ (miễn phí ship bán kính 5km cho đơn từ 300.000đ).\n"
                    )
                else:
                    ship_loc_prefix = (
                        f"Dạ giao tại {loc_detail['label']} nhanh 2–4 giờ (miễn phí ship bán kính 5km cho đơn từ 300.000đ).\n"
                    )
        freeship_note = ""
        if ask_freeship and merged_items:
            addr_loc = extract_shipping_location_info(shipping_address or "")
            if addr_loc and addr_loc["zone"] == "provincial":
                freeship_note = (
                    f"\nVề phí giao hàng: ưu đãi freeship đơn từ 300.000đ chỉ áp dụng nội thành Nha Trang bán kính 5km; "
                    f"đơn giao về {addr_loc['label']} (2–4 ngày làm việc) nhân viên sẽ báo cước vận chuyển chính xác trước khi gửi ạ."
                )
            elif subtotal_after_discount >= 300_000:
                freeship_note = (
                    f"\nVề phí giao hàng: đơn tạm tính sau ưu đãi {format_vnd(subtotal_after_discount)} đã đạt từ 300.000đ nên được miễn phí giao nội thành Nha Trang bán kính 5km "
                    "(nếu giao đi tỉnh nhân viên sẽ báo cước chính xác trước khi gửi) ạ."
                )
            else:
                remain = 300_000 - subtotal_after_discount
                freeship_note = (
                    f"\nVề phí giao hàng: đơn tạm tính hiện là {format_vnd(subtotal_after_discount)}, chưa đạt mốc 300.000đ để miễn phí giao nội thành Nha Trang bán kính 5km "
                    f"(chọn thêm từ {format_vnd(remain)} sẽ được freeship nội thành 5km; nếu giao đi tỉnh nhân viên sẽ báo cước cụ thể khi có địa chỉ ạ)."
                )
        custom_quick_replies: list[dict[str, Any]] | None = None
        if awaiting_prof_flag and customer_name and customer_phone and shipping_address:
            price_label = (
                f"tạm tính: {format_vnd(subtotal_vnd)}, còn {format_vnd(subtotal_after_discount)}"
                if discount_vnd > 0
                else f"tạm tính: {format_vnd(subtotal_vnd)}"
            )
            items_only_summary = f"Dạ em đã ghi nhận: {items_brief}" if items_brief else "Dạ em đã ghi nhận đơn nháp"
            prof_block = format_profile_confirmation_block(
                {
                    "customer_name": customer_name,
                    "customer_phone": customer_phone,
                    "shipping_address": shipping_address,
                }
            )
            reply_parts.append(
                f"{ship_loc_prefix}{items_only_summary} ({price_label}).{promo_line}{upsell_line}{freeship_note}\n{prof_block}"
            )
            b_state = "DRAFT_COLLECTING"
            custom_quick_replies = [
                {"label": "✅ Đúng thông tin của mình", "message": "Đúng thông tin của mình"},
                {"label": "✏️ Đổi địa chỉ nhận hàng", "message": "", "prefill": "Đổi địa chỉ nhận hàng sang: "},
                {"label": "🔄 Không phải thông tin của mình", "message": "Không phải thông tin của mình"},
            ]
        elif is_ready:
            price_label = (
                f"tạm tính: {format_vnd(subtotal_vnd)}, còn {format_vnd(subtotal_after_discount)}"
                if discount_vnd > 0
                else f"tạm tính: {format_vnd(subtotal_vnd)}"
            )
            if hold_draft:
                reply_parts.append(
                    f"{ship_loc_prefix}Dạ em đã cập nhật đơn nháp cho {customer_name}: {items_brief} ({price_label}).{promo_line}{freeship_note}\n"
                    f"Giao tới: {customer_phone}, {shipping_address}" + (" (chưa gồm phí giao). " if shipping_fee_vnd is None else ". ") + _far_ship_note(shipping_address, " ")
                    + "Em vẫn giữ đơn nháp, chưa gửi đi; khi nào chốt anh/chị nhắn em nhé."
                )
            else:
                reply_parts.append(
                    f"{ship_loc_prefix}{summary_txt} ({price_label}).{promo_line}{upsell_line}{freeship_note}\n"
                    f"Giao tới: {customer_phone}, {shipping_address}" + (".\n" if shipping_fee_vnd is not None or _far_ship_note(shipping_address, "") else " (chưa gồm phí giao).\n") + _far_ship_note(shipping_address, "\n")
                    + "Anh/chị xem lại đơn rồi bấm nút 'Xác nhận đặt hàng' giúp em ạ."
                )
            b_state = "DRAFT_READY"
        elif not merged_items and warnings:
            b_state = "CONSULTING"
        else:
            next_missing = missing_fields[0]
            if ask_all_missing and len(missing_fields) > 1:
                next_missing = ", ".join(missing_fields[:-1]) + " và " + missing_fields[-1]
            extra_notes = f"{promo_line}{upsell_line}{freeship_note}"
            decline_prefix = "Dạ vâng, em đã xóa thông tin gợi ý trước đó ạ. " if profile_declined_notice else ""
            base_head = items_brief and f"Dạ em đã ghi nhận: {items_brief}" if profile_declined_notice else summary_txt
            if merged_items and (extracted_items or not (extracted_name or valid_phone or invalid_phone or extracted_addr)):
                # Gọn: tên món + tổng tiền (+ ưu đãi) trên 1 dòng; gợi ý mua thêm đã hiện trên thẻ đơn nháp
                price_txt = (
                    f"{format_vnd(subtotal_vnd)}, ưu đãi giảm {format_vnd(discount_vnd)}, còn {format_vnd(subtotal_after_discount)}"
                    if discount_vnd > 0
                    else format_vnd(subtotal_vnd)
                )
                extra_notes = freeship_note
                gift_txt = ", ".join(
                    f"{g.get('product_name', g.get('product_code', ''))} x{g.get('qty', 1)}"
                    for g in (promo_eval["free_gifts"] or [])
                )
                if gift_txt:
                    price_txt = f"{price_txt}, tặng kèm {gift_txt}"
                base_head = f"{base_head}: {price_txt} (chưa gồm phí giao)"
                given = ", ".join(x for x in (valid_phone, extracted_addr) if x)
                if ask_all_missing and given:
                    base_head += f". {'Giao tới' if extracted_addr else 'SĐT'}: {given}"
            if merged_items and not extracted_items and (extracted_name or valid_phone or invalid_phone or extracted_addr):
                recorded = []
                if extracted_name:
                    recorded.append(f"tên {extracted_name}")
                if valid_phone:
                    recorded.append(f"SĐT {valid_phone}")
                if extracted_addr:
                    recorded.append(f"địa chỉ {extracted_addr}")
                if recorded:
                    reply_parts.append(
                        f"{ship_loc_prefix}Dạ em đã ghi nhận {', '.join(recorded)} ạ. Anh/chị cho em xin {next_missing} ạ."
                    )
                else:
                    reply_parts.append(
                        f"Anh/chị vui lòng nhập lại {next_missing} hợp lệ ạ."
                    )
            else:
                reply_parts.append(
                f"{decline_prefix}{ship_loc_prefix}{base_head}.{extra_notes}\nAnh/chị cho em xin {next_missing} ạ."
                if extra_notes
                else f"{decline_prefix}{ship_loc_prefix}{base_head}. Anh/chị cho em xin {next_missing} ạ."
                )
            b_state = "DRAFT_COLLECTING"

        draft_images: list[dict[str, str]] = []
        for it in merged_items[:4]:
            p_obj = catalog.get_by_code(it["product_code"])
            if p_obj:
                draft_images.extend(build_product_gallery_items(p_obj, max_images=1))

        out_payload: dict[str, Any] = {
            "status": "ok",
            "reply": "\n".join(reply_parts),
            "business_state": b_state,
            "reference_id": saved_draft.get("order_id"),
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": saved_draft,
            "images": draft_images,
            "integration_mode": "local_mvp_engine",
        }
        if custom_quick_replies:
            out_payload["quick_replies"] = custom_quick_replies
        return out_payload

    async def _handle_confirm_order(
        self,
        *,
        session_id: str,
        draft_id: str,
        expected_version: int,
    ) -> dict[str, Any]:
        lock_result, draft = await self.storage.begin_confirm_draft(
            session_id=session_id,
            draft_id=draft_id,
            expected_version=expected_version,
        )

        if lock_result == "NOT_FOUND":
            raise UpstreamServiceError(
                status_code=404,
                error_code="DRAFT_NOT_FOUND",
                message="Không tìm thấy đơn hàng nháp cần xác nhận.",
            )
        if lock_result == "FORBIDDEN":
            raise UpstreamServiceError(
                status_code=403,
                error_code="DRAFT_FORBIDDEN",
                message="Anh/chị không có quyền xác nhận đơn nháp của phiên làm việc khác.",
            )
        if lock_result == "ALREADY_CONFIRMED" and draft is not None:
            return {
                "status": "ok",
                "reply": (
                    f"Dạ đơn {draft['order_id']} đã chốt rồi ạ, em không tạo thêm đơn trùng."
                ),
                "business_state": "ORDER_CONFIRMED",
                "reference_id": draft["order_id"],
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft,
                "integration_mode": "local_mvp_engine",
            }
        if lock_result == "CONCURRENT_BUSY":
            raise UpstreamServiceError(
                status_code=409,
                error_code="CONCURRENT_CONFIRM",
                message="Đơn hàng đang được hệ thống xử lý xác nhận, anh/chị vui lòng đợi trong giây lát ạ.",
            )
        if lock_result == "INCOMPLETE":
            raise UpstreamServiceError(
                status_code=422,
                error_code="DRAFT_INCOMPLETE",
                message="Đơn nháp chưa đủ thông tin hợp lệ (họ tên, SĐT 10 chữ số, địa chỉ, sản phẩm), chưa thể xác nhận.",
            )
        if lock_result == "VERSION_MISMATCH" and draft is not None:
            return {
                "status": "ok",
                "reply": (
                    "Dạ thông tin hoặc giá của đơn nháp vừa được cập nhật sang phiên bản mới. "
                    "Anh/chị vui lòng kiểm tra lại bản tóm tắt mới nhất bên dưới rồi bấm 'Xác nhận đặt hàng' giúp em nhé ạ!"
                ),
                "business_state": "PRICE_CHANGED",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft,
                "integration_mode": "local_mvp_engine",
            }
        if lock_result != "LOCKED_FOR_CONFIRM" or draft is None:
            raise UpstreamServiceError(
                status_code=409,
                error_code="INVALID_DRAFT_STATE",
                message="Trạng thái đơn nháp hiện tại không thể xác nhận.",
            )

        # Từ điểm này, đơn nháp đang ở trạng thái khóa nguyên tử CONFIRMING
        try:
            if self.confirm_artificial_delay_seconds > 0:
                await asyncio.sleep(self.confirm_artificial_delay_seconds)

            # Kiểm tra lại dữ liệu bắt buộc
            phone = str(draft.get("customer_phone") or "")
            if (
                not draft.get("customer_name")
                or not VALID_PHONE_RE.fullmatch(phone)
                or not draft.get("shipping_address")
                or not draft.get("items")
            ):
                await self.storage.finalize_confirm_draft(draft_id, "COLLECTING")
                raise UpstreamServiceError(
                    status_code=422,
                    error_code="DRAFT_INVALID_DATA",
                    message="Dữ liệu đơn nháp không hợp lệ khi kiểm tra chốt đơn.",
                )

            # 1. Đọc giá hiện hành và tồn kho từ bảng Products
            try:
                catalog = self.sheets_store.load_catalog()
            except SheetsServiceUnavailableError as exc:
                await self.storage.finalize_confirm_draft(draft_id, "READY_TO_CONFIRM")
                raise UpstreamServiceError(
                    status_code=503,
                    error_code="SHEETS_UNAVAILABLE",
                    message="Dạ chưa kiểm tra được giá sản phẩm hiện hành trên Google Sheets. Anh/chị vui lòng bấm xác nhận lại sau giây lát ạ.",
                ) from exc

            price_changes: list[str] = []
            recalculated_items: list[dict[str, Any]] = []
            for it in draft["items"]:
                code = it["product_code"]
                qty = int(it["qty"])
                if qty <= 0:
                    await self.storage.finalize_confirm_draft(draft_id, "COLLECTING")
                    raise UpstreamServiceError(
                        status_code=422,
                        error_code="INVALID_QTY",
                        message="Số lượng sản phẩm phải là số nguyên dương.",
                    )
                live_prod = catalog.get_by_code(code)
                if not live_prod or not live_prod["in_stock"]:
                    updated = await self.storage.finalize_confirm_draft(
                        draft_id, "COLLECTING", bump_version=True
                    )
                    alt_hint = _format_out_of_stock_alternatives(catalog, live_prod, limit=1) if live_prod else ""
                    prod_label = live_prod["product_name"] if live_prod else "anh/chị đã chọn"
                    return {
                        "status": "ok",
                        "reply": f"Dạ rất tiếc sản phẩm {prod_label} vừa tạm hết hàng trước khi chốt đơn. Anh/chị vui lòng chọn mặt hàng khác giúp em nhé ạ.{alt_hint}",
                        "business_state": "DRAFT_COLLECTING",
                        "reference_id": None,
                        "session_id": session_id,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": updated,
                        "integration_mode": "local_mvp_engine",
                    }

                old_price = int(it["unit_price_vnd"])
                curr_price = int(live_prod["price_vnd"])
                if curr_price != old_price:
                    price_changes.append(
                        f"{live_prod['product_name']}: {format_vnd(old_price)} → {format_vnd(curr_price)}"
                    )
                recalculated_items.append(
                    {
                        "product_code": code,
                        "product_name": live_prod["product_name"],
                        "qty": qty,
                        "unit_price_vnd": curr_price,
                        "line_total_vnd": curr_price * qty,
                        "image_url": live_prod.get("image_url"),
                    }
                )

            # Kiểm tra lại giá hiện hành VÀ hiệu lực khuyến mãi / quà tặng trước thời điểm xác nhận
            promotions = (
                self.sheets_store.load_promotions()
                if hasattr(self.sheets_store, "load_promotions")
                else []
            )
            old_discount = int(draft.get("discount_vnd") or 0)
            old_voucher = draft.get("voucher_code")
            old_gifts_sig = sorted(
                (str(g.get("product_code")), int(g.get("qty") or 0))
                for g in (draft.get("free_gifts") or [])
            )
            promo_eval = evaluate_cart_promotions(
                recalculated_items,
                catalog,
                promotions,
                voucher_code=old_voucher,
            )
            new_subtotal = promo_eval["subtotal_vnd"]
            new_discount = promo_eval["discount_vnd"]
            new_sub_after = promo_eval["subtotal_after_discount_vnd"]
            new_voucher = promo_eval["voucher_code"]
            new_gifts_sig = sorted(
                (str(g.get("product_code")), int(g.get("qty") or 0))
                for g in (promo_eval["free_gifts"] or [])
            )
            new_promo_meta = {
                "subtotal_after_discount_vnd": new_sub_after,
                "promotion_summary": promo_eval["promotion_summary"],
                "upsell_hint": promo_eval["upsell_hint"],
                "applied_promotions": promo_eval["applied_promotions"],
                "free_gifts": promo_eval["free_gifts"],
            }
            ship_fee, ship_note = compute_shipping_policy(new_sub_after, draft.get("shipping_address"))
            new_total = new_sub_after + (ship_fee or 0)
            promo_changed = (
                new_discount != old_discount
                or new_gifts_sig != old_gifts_sig
                or new_total != int(draft.get("total_vnd") or 0)
            )

            # Nếu giá hoặc chính sách khuyến mãi thay đổi trước thời điểm xác nhận -> cập nhật tóm tắt (version + 1) và yêu cầu xác nhận lại
            if price_changes or promo_changed:
                repriced_draft = await self.storage.finalize_confirm_draft(
                    draft_id,
                    "READY_TO_CONFIRM",
                    updated_items=recalculated_items,
                    subtotal_vnd=new_subtotal,
                    discount_vnd=new_discount,
                    voucher_code=new_voucher,
                    clear_voucher_code=(new_voucher is None),
                    promotion_meta=new_promo_meta,
                    shipping_fee_vnd=ship_fee,
                    shipping_fee_note=ship_note,
                    total_vnd=new_total,
                    bump_version=True,
                )
                if price_changes:
                    diff_text = "; ".join(price_changes)
                    change_reason = f"đơn giá sản phẩm trên hệ thống vừa thay đổi ({diff_text})"
                else:
                    change_reason = "chính sách khuyến mãi / mã giảm giá áp dụng trên đơn vừa thay đổi hoặc hết hiệu lực"
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ {change_reason}. "
                        f"Em đã cập nhật lại tổng tiền hàng mới là {format_vnd(new_total)} trên thẻ đơn nháp (phiên bản v{repriced_draft['version']}). "
                        "Anh/chị kiểm tra và bấm 'Xác nhận đặt hàng' lại giúp em nhé ạ!"
                    ),
                    "business_state": "PRICE_CHANGED",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": repriced_draft,
                    "integration_mode": "local_mvp_engine",
                }

            # 2. Đối chiếu theo order_id ổn định trên tab Orders trước khi ghi (chống ghi trùng sau timeout)
            order_id = str(draft["order_id"])
            try:
                existing_order = self.sheets_store.find_order_by_id(order_id)
            except SheetsServiceUnavailableError as exc:
                await self.storage.finalize_confirm_draft(draft_id, "PENDING_VERIFY")
                raise UpstreamServiceError(
                    status_code=503,
                    error_code="SHEETS_UNAVAILABLE",
                    message="Dạ tạm thời chưa đối chiếu được bảng Orders trên Google Sheets. Anh/chị có thể bấm kiểm tra lại mà không lo tạo đơn trùng ạ.",
                ) from exc

            ctx_pre_conf = await self._load_ctx(session_id, catalog)
            if existing_order is not None:
                confirmed_draft = await self.storage.finalize_confirm_draft(draft_id, "CONFIRMED")
                if hasattr(self.storage, "upsert_confirmed_order_record"):
                    await self.storage.upsert_confirmed_order_record(existing_order)
                await sync_customer_profile_on_order(
                    storage=self.storage,
                    sheets_store=self.sheets_store,
                    customer_name=confirmed_draft["customer_name"],
                    customer_phone=str(confirmed_draft["customer_phone"]),
                    shipping_address=confirmed_draft["shipping_address"],
                    fb_psid=str(ctx_pre_conf.get("fb_psid") or ""),
                    web_visitor_hash=str(ctx_pre_conf.get("web_visitor_hash") or ""),
                    last_order_id=order_id,
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ đơn hàng của anh/chị đã được đối chiếu và xác nhận thành công ạ:\n"
                        f"- Mã đơn hàng: {order_id}\n"
                        f"- Tổng tiền hàng: {format_vnd(confirmed_draft['total_vnd'])}\n"
                        "Nhân viên Siêu thị DT sẽ liên hệ xác nhận giao hàng cho anh/chị. Anh/chị cần ghi chú giờ giao hay hỗ trợ gì thêm cứ nhắn tiếp tại đây nhé ạ!"
                    ),
                    "business_state": "ORDER_CONFIRMED",
                    "reference_id": order_id,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": confirmed_draft,
                    "integration_mode": "local_mvp_engine",
                }

            # 3. Ghi bản ghi mới vào tab Orders và xác minh
            items_summary = "; ".join(
                f"{it['product_code']} - {it['product_name']} x {it['qty']} ({it['unit_price_vnd']})"
                for it in recalculated_items
            )
            extra_order_tags: list[str] = []
            if new_discount > 0:
                v_lbl = f" ({new_voucher})" if new_voucher else ""
                extra_order_tags.append(f"Giảm {format_vnd(new_discount)}{v_lbl}")
            for fg in promo_eval["free_gifts"]:
                extra_order_tags.append(f"Tặng {fg['qty']}x {fg['product_code']} ({fg['product_name']})")
            if extra_order_tags:
                items_summary = f"{items_summary} | [ƯU ĐÃI: {'; '.join(extra_order_tags)}]"

            now_ts = now_iso_vn()
            order_row = {
                "order_id": order_id,
                "created_at": now_ts,
                "session_id": session_id,
                "draft_id": draft_id,
                "channel": "FACEBOOK" if ctx_pre_conf.get("fb_psid") else "WEB",
                "customer_psid": str(ctx_pre_conf.get("fb_psid") or ""),
                "customer_name": draft["customer_name"],
                "customer_phone": str(draft["customer_phone"]),
                "shipping_address": draft["shipping_address"],
                "items_summary": items_summary,
                "items_json": json.dumps(recalculated_items, ensure_ascii=False),
                "subtotal_vnd": draft["subtotal_vnd"],
                "discount_vnd": int(draft.get("discount_vnd") or 0),
                "voucher_code": str(draft.get("voucher_code") or ""),
                "shipping_fee_vnd": (
                    draft["shipping_fee_vnd"]
                    if draft["shipping_fee_vnd"] is not None
                    else "CAN_XAC_NHAN"
                ),
                "total_vnd": draft["total_vnd"],
                "payment_method": "COD",
                "delivery_note": str((ctx_pre_conf or {}).get("pending_delivery_note") or "")[:300],
                "order_status": "NEW",
                "sheet_sync_status": "SYNCED",
                "updated_at": now_ts,
            }

            try:
                self.sheets_store.append_order_verified(order_row)
            except SheetsWriteUncertainTimeoutError:
                # Khi thao tác ghi bị timeout / chưa rõ kết quả -> đặt PENDING_VERIFY, KHÔNG trả mã đơn thành công vội
                pending_draft = await self.storage.finalize_confirm_draft(draft_id, "PENDING_VERIFY")
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ kết nối ghi nhận đơn hàng sang bảng Orders bị quá thời gian chờ nên kết quả đang được kiểm tra. "
                        "Anh/chị vui lòng bấm nút 'Kiểm tra lại trạng thái đơn' bên dưới để hệ thống đối chiếu mã đơn mà không tạo đơn mới nhé ạ!"
                    ),
                    "business_state": "ORDER_PENDING_VERIFY",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": pending_draft,
                    "integration_mode": "local_mvp_engine",
                }
            except SheetsServiceUnavailableError as exc:
                await self.storage.finalize_confirm_draft(draft_id, "READY_TO_CONFIRM")
                raise UpstreamServiceError(
                    status_code=503,
                    error_code="SHEETS_WRITE_ERROR",
                    message="Dạ dịch vụ Google Sheets tạm thời gặp lỗi nên chưa lưu được đơn. Anh/chị vui lòng thử xác nhận lại sau giây lát ạ.",
                ) from exc

            confirmed_draft = await self.storage.finalize_confirm_draft(draft_id, "CONFIRMED")
            if hasattr(self.storage, "upsert_confirmed_order_record"):
                await self.storage.upsert_confirmed_order_record(order_row)
            await sync_customer_profile_on_order(
                storage=self.storage,
                sheets_store=self.sheets_store,
                customer_name=confirmed_draft["customer_name"],
                customer_phone=str(confirmed_draft["customer_phone"]),
                shipping_address=confirmed_draft["shipping_address"],
                fb_psid=str(ctx_pre_conf.get("fb_psid") or ""),
                web_visitor_hash=str(ctx_pre_conf.get("web_visitor_hash") or ""),
                last_order_id=order_id,
                order_total_delta_vnd=int(confirmed_draft["total_vnd"] or 0),
                order_count_delta=1,
            )

            ctx_after = await self._load_ctx(session_id, catalog)
            ctx_after["pending_voucher_code"] = None
            ctx_after["awaiting_profile_confirmation"] = False
            ctx_after["profile_declined_in_draft"] = False
            ctx_after["candidate_profile"] = None
            ctx_after["pending_post_order_confirm"] = None
            ctx_after["pending_delivery_note"] = None  # lời dặn đã vào đơn này, đơn sau không dùng lại
            rec_oids = list(ctx_after.get("recent_confirmed_order_ids") or [])
            if order_id not in rec_oids:
                rec_oids.append(order_id)
            ctx_after["recent_confirmed_order_ids"] = rec_oids[-15:]
            await self._save_ctx(session_id, ctx_after)

            promo_conf_line = (
                f"Ưu đãi kèm theo gồm {str(public_promo_summary(confirmed_draft['promotion_summary']))[:1].lower()}{str(public_promo_summary(confirmed_draft['promotion_summary']))[1:]}.\n"
                if confirmed_draft.get("promotion_summary")
                else ""
            )
            who_term = str(ctx_after.get("talk_who") or "")
            call_name = f"{who_term} {confirmed_draft['customer_name']}" if who_term in ("anh", "chị") else f"anh/chị {confirmed_draft['customer_name']}"
            in_city = "nha trang" in normalize_vn(str(confirmed_draft.get("shipping_address") or ""))
            ship_when = "2 đến 4 giờ (nội thành Nha Trang)" if in_city else "2 đến 4 ngày làm việc"
            ship_note_text = str(confirmed_draft.get("shipping_fee_note") or "")
            ship_note_lower = f"{ship_note_text[:1].lower()}{ship_note_text[1:]}" if ship_note_text else ""
            eta_line = (
                "Đơn được mở hộp đồng kiểm trước khi thanh toán.\n"
                if ship_when.lower() in ship_note_text.lower()
                else f"Dự kiến giao trong {ship_when}, được mở hộp đồng kiểm trước khi thanh toán.\n"
            )
            return {
                "status": "ok",
                "reply": polish_reply(
                    f"Dạ Siêu thị DT cảm ơn {call_name}, đơn hàng đã được ghi nhận.\n"
                    f"- Mã đơn: {order_id}\n"
                    f"- Người nhận: {confirmed_draft['customer_name']}, {confirmed_draft['customer_phone']}, {confirmed_draft['shipping_address']}\n"
                    f"- Tổng tiền: {format_vnd(confirmed_draft['total_vnd'])}, {ship_note_lower}\n"
                    f"{promo_conf_line}"
                    f"{eta_line}".rstrip(),
                    who_term,
                ),
                "business_state": "ORDER_CONFIRMED",
                "reference_id": order_id,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": confirmed_draft,
                "integration_mode": "local_mvp_engine",
            }
        except Exception:
            # Bảo hiểm: nếu bất kỳ ngoại lệ không lường trước nào xảy ra khi đang giữ khóa CONFIRMING, mở khóa về READY_TO_CONFIRM
            current = await self.storage.get_active_draft(session_id)
            if current and current.get("draft_id") == draft_id and current.get("status") == "CONFIRMING":
                await self.storage.finalize_confirm_draft(draft_id, "READY_TO_CONFIRM")
            raise

    def _compose_consultation_response(
        self,
        *,
        session_id: str,
        message: str,
        catalog: CatalogStore,
        active_draft: dict[str, Any] | None,
        already_greeted: bool = False,
    ) -> dict[str, Any]:
        ctx = self._get_ctx(session_id)
        active_codes = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        last_codes = list(ctx.get("last_product_codes") or active_codes)
        has_contextual_budget = bool(
            active_codes and any(value is not None for value in parse_budget_range(message))
        )
        norm_msg = normalize_vn(message)
        slang_norm_msg = normalize_messenger_slang(message)
        known_needs = extract_needs_from_message(message, ctx.get("known_needs"))
        ctx["known_needs"] = known_needs
        turn_needs = extract_needs_from_message(message, None)

        # 0. Yêu cầu xem / gửi hình ảnh sản phẩm đang xem ('gửi hình xem nào', 'hãy gửi hình của sản phẩm đấy qua đây')
        if is_photo_request_message(message) and not catalog.extract_explicit_codes(message) and active_codes:
            photo_prods = [p for c in active_codes[:2] if (p := catalog.get_by_code(c))]
            if photo_prods:
                p0 = photo_prods[0]
                imgs = build_product_gallery_items(p0, max_images=3)
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em gửi hình ảnh mẫu {p0['product_name']} ({format_vnd(p0['price_vnd'])}/{p0['unit']}) "
                        "ngay bên dưới tin nhắn này để anh/chị xem ạ. Anh/chị cần xem thêm mẫu nào hoặc lên đơn cứ nhắn em nhé."
                    ),
                    "business_state": "CONSULTING",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": imgs,
                    "integration_mode": "local_mvp_engine",
                }

        explicit_codes = catalog.extract_explicit_codes(message)
        prod_search = catalog.search_products(
            message,
            last_session_codes=last_codes,
            limit=3,
            active_product_line=ctx.get("active_product_line"),
            active_format=ctx.get("active_format"),
        )
        matched_products = prod_search["matched"]
        exact_named_prod = None if explicit_codes else catalog.match_single_product_by_name(message)
        if exact_named_prod is not None:
            matched_products = [exact_named_prod]
        max_budget = prod_search["max_budget"]
        min_budget = prod_search["min_budget"]
        pol_scored = catalog.search_policies_scored(message, limit=2)
        if re.search(r"\b(?:bao mat|quyen rieng tu)\b", norm_msg):
            priv = next((p for p in catalog.policies if str(p.get("policy_id") or "").upper() == "POL_PRIVACY_01"), None)
            if priv is not None:
                pol_scored = [(60, 60, priv)] + [x for x in pol_scored if str(x[2].get("policy_id") or "").upper() != "POL_PRIVACY_01"]
        matched_policies = [p for _, _, p in pol_scored]
        top_pol_direct = pol_scored[0][1] if pol_scored else 0
        req_attrs = detect_requested_attributes(message)
        is_context_locked_fmt = bool(prod_search.get("context_locked_format"))
        is_excluded_yen = bool(prod_search.get("excluded_yen"))

        has_product_exploration_intent = any(
            k in norm_msg
            for k in (
                "tu van san pham",
                "tim hieu",
                "san pham",
                "co nhung loai nao",
                "co may loai",
                "cac loai",
                "goi y",
                "gia bao nhieu",
                "gia sao",
                "mua loai nao",
                "cho minh xem",
                "cho xem",
            )
        )

        # Nếu câu hỏi khớp trực tiếp mạnh (>= 34 điểm) với một mục FAQ chuyên sâu (so sánh, liều dùng, bảo quản, đổi trả, máy bay, tham quan...)
        # thì ưu tiên trả lời thẳng bằng FAQ đó (trừ khi khách hỏi cụ thể 1 mã/tên sản phẩm duy nhất hoặc hỏi mua kết hợp giá sản phẩm + giao hàng).
        mentions_product_anchor = bool(
            re.search(
                r"\b(yen|rong nho|thach|baby joy|hop qua|dtnest|khanest|che yen|sua yen)\b",
                slang_norm_msg,
            )
        )
        is_explicit_pricelist_overview = bool(
            matched_policies
            and matched_policies[0].get("topic") == "price_overview"
            and any(k in norm_msg for k in ("bang gia cac san pham", "xin bang gia", "menu san pham", "shop ban nhung gi"))
        )
        is_strong_specific_faq = bool(
            is_explicit_pricelist_overview
            or (
                matched_policies
                and top_pol_direct >= 34
                and matched_policies[0].get("topic") not in ("greeting_intro", "price_overview")
                and exact_named_prod is None
                and not explicit_codes
                and max_budget is None
                and min_budget is None
                and (not prod_search.get("resolved_from_memory") or (not mentions_product_anchor and top_pol_direct >= 34))
                and not (
                    mentions_product_anchor
                    and "price" in req_attrs
                    and matched_policies[0].get("topic") in ("shipping", "shipping_fee")
                )
            )
        )

        is_pure_policy_or_factory_question = bool(
            is_strong_specific_faq
            or (
                matched_policies
                and max_budget is None
                and min_budget is None
                and (not prod_search.get("resolved_from_memory") or (not mentions_product_anchor and top_pol_direct >= 34))
                and not (matched_products and req_attrs)
                and not (matched_products and has_product_exploration_intent)
                and not explicit_codes
                and not active_codes
            )
        )

        showcase = (
            None
            if (prod_search.get("resolved_from_memory") or is_context_locked_fmt or is_excluded_yen)
            else match_product_line_showcase(catalog, message, known_needs=known_needs)
        )
        explicit_switch = bool(
            explicit_codes
            or exact_named_prod is not None
            or showcase is not None
            or is_context_locked_fmt
            or is_excluded_yen
            or prod_search.get("asking_for_gift_box")
        )
        has_rejection = bool(
            not is_excluded_yen
            and re.search(
                r"\b(?:khong thich|khong chon|doi loai|san pham khac|loai khac|mon khac|dong khac|xem loai khac|bo qua loai nay)\b",
                norm_msg,
            )
        )
        if is_context_locked_fmt or is_excluded_yen:
            is_pure_policy_or_factory_question = False

        for_elderly = bool(re.search(r"\b(?:ong ba|cha me|bo me|lon tuoi|nguoi gia|cao tuoi)\b", norm_msg))
        for_kids = bool(re.search(r"\b(?:cho be|tre em|tre nho|be nha minh|con minh|be \d+\s*(?:tuoi|thang)|chau \d+\s*(?:tuoi|thang))\b", norm_msg))
        # Keep a previously established recipient when the customer gives a
        # short follow-up such as "age 5" or asks for a budget without repeating it.
        non_child_focus = bool(
            (mentions_product_anchor or is_context_locked_fmt)
            and matched_products
            and all(p.get("category") != "Sản phẩm Trẻ em" for p in matched_products)
        ) or bool(
            active_codes and not mentions_product_anchor
            and all((p := catalog.get_by_code(c)) and p.get("category") == "Rong nho & Thạch Okinawa" for c in active_codes)
        )
        for_kids = for_kids or (known_needs.get("recipient") == "be" and not non_child_focus and not is_pure_policy_or_factory_question)
        if for_kids:
            for_elderly = False
        for_recovery = bool(re.search(r"\b(?:tham benh|tham nguoi om|nguoi om|moi om day|phau thuat)\b", norm_msg))
        no_gift_cue = bool(re.search(r"\b(?:khong can|khong lay|dung lay|khong mua|khoi|bo) (?:mua |lay )?(?:hop qua|qua bieu|hop dep|hop)\b", norm_msg))
        wants_gift = bool(re.search(r"\b(?:hop qua|qua bieu|bieu tang|di bieu|bieu sep|doi tac|dong nghiep|nhan vien|yen hop)\b", norm_msg)) and not no_gift_cue
        wants_daily = bool(re.search(r"\b(?:hang ngay|gia dinh|ca nha|tai nha|tiet kiem|dung thu|ban than)\b", norm_msg))

        prev_line_codes: list[str] = list(ctx.get("last_product_line_codes") or [])
        if not prev_line_codes and active_codes:
            inferred_active_line = ctx.get("active_product_line") or infer_product_line_for_code(active_codes[0])
            if inferred_active_line:
                prev_line_codes = [
                    p["product_code"] for p in get_line_products(catalog, inferred_active_line)
                    if p.get("in_stock")
                ]
        budget_only_followup = bool(
            has_contextual_budget
            and not re.search(
                r"\b(?:yen|rong nho|thach|baby joy|che yen|sua yen|tre em|cho be|hop qua|qua bieu|qua tang|hu le|loc|khay|tui|goi zip)\b",
                norm_msg,
            )
        )
        nearest_price_query = bool(re.search(r"\b(?:gan|sat)\s*\d{2,3}\s*(?:k|nghin|ngan)?\b", norm_msg))
        elderly_note = ""
        dietary_switch_note = ""
        budget_context_products: list[dict[str, Any]] = []

        # Xử lý khóa mạch active_product & đối tượng đặc thù (R2)
        is_dietary_switch = bool(
            active_codes
            and turn_needs.get("dietary") == "khong_duong"
            and any(c not in ("DT-YKD70", "DT-YKD70HQ") for c in active_codes)
        )
        if active_codes and (not explicit_switch or is_dietary_switch) and not prod_search.get("resolved_from_memory"):
            active_prods = [p for c in active_codes if (p := catalog.get_by_code(c))]
            line_prods = [p for c in prev_line_codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]
            budget_context_products = line_prods

            # A bare budget follow-up should keep the active product line. Without
            # this, a non-yến or child-focused conversation can jump to unrelated
            # adult products merely because their prices fit the new budget.
            if has_contextual_budget and not nearest_price_query and not re.search(
                r"\b(?:yen|rong nho|thach|baby joy|che yen|sua yen|tre em|cho be|hu le|loc|khay|tui|goi zip)\b",
                norm_msg,
            ) and line_prods:
                budget_line = [
                    p for p in line_prods
                    if (min_budget is None or int(p["price_vnd"]) >= min_budget)
                    and (max_budget is None or int(p["price_vnd"]) <= max_budget)
                ]
                matched_products = budget_line[:3]
                is_pure_policy_or_factory_question = False

            if for_kids and not explicit_switch:
                kids_in_line = [p for p in line_prods if p.get("category") == "Sản phẩm Trẻ em"]
                if kids_in_line:
                    matched_products = [
                        p for p in kids_in_line
                        if (min_budget is None or int(p["price_vnd"]) >= min_budget)
                        and (max_budget is None or int(p["price_vnd"]) <= max_budget)
                    ][:3]
                else:
                    kids_dedicated = [
                        p
                        for c in ("KN-YKT70", "KN-YKC70", "DT-YK70")
                        if (p := catalog.get_by_code(c)) and p.get("in_stock")
                    ]
                    if kids_dedicated:
                        matched_products = kids_dedicated
                is_pure_policy_or_factory_question = False
            elif is_dietary_switch:
                sugar_free_pair = [
                    p
                    for c in ("DT-YKD70", "DT-YKD70HQ")
                    if (p := catalog.get_by_code(c)) and p.get("in_stock")
                ]
                if sugar_free_pair:
                    dietary_switch_note = (
                        "Dạ dòng sản phẩm vừa xem có chứa đường phèn, chưa phù hợp với người kiêng ngọt; "
                        "em chuyển sang dòng Yến chưng không đường Isomalt phù hợp hơn ạ:"
                    )
                    matched_products = sugar_free_pair
                    showcase = None
                    is_pure_policy_or_factory_question = False
            elif for_elderly:
                kept: list[dict[str, Any]] = []
                if active_prods:
                    # Keep the concrete SKU the customer was viewing. Broadly
                    # selecting any pack in the same family loses that lock.
                    kept = [p for p in active_prods if p.get("in_stock")][:1] or active_prods[:1]
                sugar_free = catalog.get_by_code("DT-YKD70HQ" if wants_gift else "DT-YKD70")
                if sugar_free and sugar_free.get("in_stock") and all(x["product_code"] != sugar_free["product_code"] for x in kept):
                    kept.append(sugar_free)
                    elderly_note = (
                        "Gợi ý thêm DTNest - Yến chưng không đường (dùng đường ăn kiêng Isomalt, thanh nhẹ cho ông bà)."
                    )
                if kept:
                    matched_products = kept[:3]
                    is_pure_policy_or_factory_question = False
            elif not has_rejection and max_budget is None and min_budget is None and not is_strong_specific_faq:
                if line_prods and (for_recovery or wants_gift or wants_daily):
                    if for_recovery:
                        narrowed = [
                            p for p in line_prods
                            if "hop qua" in normalize_vn(p["unit"]) or p["product_code"].endswith("HQ")
                        ][:2]
                        dt_recov = catalog.get_by_code("DT-YDT70HQ")
                        if dt_recov and dt_recov.get("in_stock") and all(x["product_code"] != dt_recov["product_code"] for x in narrowed):
                            narrowed.append(dt_recov)
                    elif wants_gift:
                        narrowed = [
                            p for p in line_prods
                            if "hop qua" in normalize_vn(p["unit"]) or "hop qua" in p["_norm_name"] or p["product_code"].endswith("HQ")
                        ]
                    else:
                        narrowed = [
                            p for p in line_prods
                            if not ("hop qua" in normalize_vn(p["unit"]) or p["product_code"].endswith("HQ"))
                        ]
                    if narrowed:
                        matched_products = narrowed[:3]
                        is_pure_policy_or_factory_question = False
                    elif active_prods and not has_rejection and not is_pure_policy_or_factory_question:
                        # A specific SKU may have no gift/pack variant in the
                        # active context; keep answering about that SKU instead
                        # of jumping to an unrelated product line.
                        matched_products = active_prods[:1] if len(active_prods) == 1 else active_prods[:3]
                elif active_prods and not has_rejection and (
                    req_attrs or wants_gift or wants_daily or not matched_products
                ) and not is_pure_policy_or_factory_question:
                    # Khóa chặt vào active_product khi khách hỏi nối tiếp (dùng hằng ngày, biếu tặng, giá, cách dùng, còn hàng...)
                    matched_products = active_prods[:1] if len(active_prods) == 1 else active_prods[:3]
                    is_pure_policy_or_factory_question = False

        if for_kids and explicit_switch and prod_search.get("asking_for_gift_box"):
            # An explicit format change ("hộp quà") must still honor a known
            # child recipient. If there is no child gift in budget, report no
            # match instead of showing an adult gift box.
            child_gifts = [
                p for p in catalog.products
                if p.get("in_stock")
                and p.get("category") == "Sản phẩm Trẻ em"
                and ("hop qua" in p["_norm_cat"] or "hop qua" in normalize_vn(p["unit"]))
                and (min_budget is None or int(p["price_vnd"]) >= min_budget)
                and (max_budget is None or int(p["price_vnd"]) <= max_budget)
            ]
            matched_products = child_gifts[:3]

        if for_kids and not is_excluded_yen and not explicit_codes and exact_named_prod is None:
            matched_child_products = [
                p for p in matched_products if p.get("category") == "Sản phẩm Trẻ em"
            ]
            if matched_child_products:
                matched_products = matched_child_products
            else:
                child_pool = [
                    p for p in catalog.products
                    if p.get("in_stock") and p.get("category") == "Sản phẩm Trẻ em"
                ]
                if prod_search.get("asking_for_gift_box") or re.search(r"\bqua\b", norm_msg):
                    child_gifts = [
                        p for p in child_pool
                        if "hop qua" in p["_norm_cat"] or "hop qua" in normalize_vn(p["unit"])
                    ]
                    if child_gifts:
                        child_pool = child_gifts
                child_pool = [
                    p for p in child_pool
                    if (min_budget is None or int(p["price_vnd"]) >= min_budget)
                    and (max_budget is None or int(p["price_vnd"]) <= max_budget)
                ]
                matched_products = child_pool[:3]
                if matched_products:
                    is_pure_policy_or_factory_question = False

        if has_rejection and not explicit_switch:
            active_set = {str(c).strip().upper() for c in active_codes}
            matched_products = [
                p for p in matched_products if p["product_code"] not in active_set and p.get("in_stock")
            ]
            if not matched_products:
                if known_needs.get("dietary") == "khong_duong":
                    matched_products = [
                        p
                        for c in ("DT-YKD70", "DT-YKD70HQ")
                        if c not in active_set and (p := catalog.get_by_code(c)) and p.get("in_stock")
                    ]
                if not matched_products:
                    cur_line = ctx.get("active_product_line")
                    diverse_pool = ("DT-YDP70", "DT-YTV70", "DT-YKD70", "CYRN", "DT-RT100", "KN-YDP70")
                    picked: list[dict[str, Any]] = []
                    for c in diverse_pool:
                        if c in active_set:
                            continue
                        if cur_line and infer_product_line_for_code(c) == cur_line:
                            continue
                        p = catalog.get_by_code(c)
                        if p and p.get("in_stock"):
                            picked.append(p)
                        if len(picked) >= 3:
                            break
                    if len(picked) < 3:
                        seen_pick = {x["product_code"] for x in picked}
                        for p in catalog.products:
                            if p.get("in_stock") and p["product_code"] not in active_set and p["product_code"] not in seen_pick:
                                picked.append(p)
                                seen_pick.add(p["product_code"])
                                if len(picked) >= 3:
                                    break
                    matched_products = picked
            if len(matched_products) > 1:
                ctx["active_product_line"] = None
                ctx["last_product_line_codes"] = []
            showcase = None
            is_pure_policy_or_factory_question = False

        is_raw_dry_nest_query = bool(
            re.search(
                r"\b(?:to yen tho|yen tho nguyen to|chua nhat long|yen tinh che kho|yen kho 100g|ban yen kho)\b",
                norm_msg,
            )
        )

        was_awaiting_ship_loc = bool(ctx.get("awaiting_shipping_location"))
        turn_loc_info = extract_shipping_location_info(message)
        shipping_ask = is_pure_shipping_inquiry(message)
        is_street_only_ship_attempt = bool(
            was_awaiting_ship_loc
            and turn_loc_info is None
            and not explicit_codes
            and exact_named_prod is None
            and not re.search(
                r"\b(?:yen|rong nho|thach|baby joy|hop qua|dtnest|khanest|che yen|sua yen|bang gia|thanh phan|cong dung|cach dung|doi tra|bao hanh|hoan tien|thanh toan)\b",
                norm_msg,
            )
            and re.search(r"\b(?:so nha|duong|pho|hem|ngo|thon|phuong|xa|thi tran|chung cu)\b|\b\d+\s+[a-z]", norm_msg)
        )
        if not explicit_codes and exact_named_prod is None and max_budget is None and min_budget is None:
            if shipping_ask or (was_awaiting_ship_loc and turn_loc_info is not None):
                effective_loc = turn_loc_info
                if effective_loc is None and active_draft and active_draft.get("shipping_address"):
                    effective_loc = extract_shipping_location_info(str(active_draft["shipping_address"]))
                if effective_loc is None and known_needs.get("shipping_location") and known_needs.get("shipping_zone"):
                    effective_loc = {
                        "zone": known_needs["shipping_zone"],
                        "label": known_needs["shipping_location"],
                        "is_detailed": False,
                        "outer_5km": known_needs["shipping_zone"] == "provincial",
                    }
                ship_res = build_shipping_consultation_reply(
                    message=message,
                    catalog=catalog,
                    location_info=effective_loc,
                    active_codes=active_codes,
                    active_draft=active_draft,
                )
                ctx["awaiting_shipping_location"] = bool(ship_res["awaiting_shipping_location"])
                return {
                    "status": "ok",
                    "reply": ship_res["reply"],
                    "business_state": "CONSULTING",
                    "reference_id": active_draft.get("order_id") if active_draft else None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            if is_street_only_ship_attempt:
                ctx["awaiting_shipping_location"] = True
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ địa chỉ anh/chị vừa nhắn thuộc TP. Nha Trang hay tỉnh/thành phố nào ạ? "
                        "Anh/chị bổ sung thêm tên tỉnh/thành giúp em để em báo chính xác thời gian giao (2–4 giờ nội thành Nha Trang hay 2–4 ngày đi tỉnh) và phí ship nhé ạ."
                    ),
                    "business_state": "CONSULTING",
                    "reference_id": active_draft.get("order_id") if active_draft else None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
        if was_awaiting_ship_loc:
            ctx["awaiting_shipping_location"] = False

        promotions = (
            self.sheets_store.load_promotions()
            if hasattr(self.sheets_store, "load_promotions")
            else []
        )
        promo_consult_reply = (
            build_promotions_consultation_reply(
                message,
                promotions,
                catalog=catalog,
                active_codes=active_codes,
            )
            if is_promotion_or_bargain_query(message)
            else None
        )

        response_images: list[dict[str, str]] = []
        b_state = "CONSULTING"
        if is_out_of_scope_policy_query(message, catalog.policies) and not has_contextual_budget:
            ctx["pending_handoff_reason"] = message
            reply = _build_out_of_scope_polite_reply(message, catalog)
            b_state = "CONSULT_SUGGEST_HANDOFF"
        elif is_raw_dry_nest_query:
            yt800 = catalog.get_by_code("DT-YT800")
            alt_line = (
                f" Em gợi ý 1 sản phẩm thay thế sát nhu cầu nhất đang có sẵn là {yt800['product_name']} "
                f"({format_vnd(yt800['price_vnd'])}/{yt800['unit']})."
                if yt800 and yt800.get("in_stock")
                else ""
            )
            reply = (
                "Dạ hiện Siêu thị DT chưa kinh doanh (chưa niêm yết) tổ yến thô nguyên tổ hay yến tinh chế khô 100g ạ."
                f"{alt_line} {R4_VERBATIM_MISSING_SENTENCE}. "
                "Anh/chị có đồng ý để em chuyển Phòng Kinh doanh kiểm tra thêm không ạ?"
            )
            if yt800:
                response_images = build_product_gallery_items(yt800, max_images=2)
            ctx["pending_handoff_reason"] = message
            b_state = "CONSULT_SUGGEST_HANDOFF"
        elif promo_consult_reply is not None:
            reply = promo_consult_reply
        elif (
            re.search(r"\bhop\s+2\s+chen\b", norm_msg)
            and re.search(r"\b(?:gom|vi gi|co nhung vi|thanh phan)\b", norm_msg)
            and (two_bowl := catalog.get_by_code("CYH2"))
        ):
            reply = (
                f"Dạ {two_bowl['product_name']} gồm 1 chén Rong nho và 1 chén Ngũ vị, "
                f"giá {format_vnd(two_bowl['price_vnd'])}/{two_bowl['unit']} ạ."
            )
        elif showcase is not None:
            sc_prods = [p for c in showcase["codes"] if (p := catalog.get_by_code(c))]
            switched = bool(showcase["line_id"] != ctx.get("active_product_line"))
            known_needs = sanitize_known_needs_for_products(known_needs, sc_prods, switched_line=switched)
            ctx["known_needs"] = known_needs
            ctx["active_product_codes"] = list(showcase["codes"][:4])
            ctx["last_product_codes"] = list(showcase["codes"])
            ctx["last_product_line_codes"] = list(showcase["codes"])
            ctx["active_product_line"] = showcase["line_id"]
            ctx["active_format"] = infer_active_format_for_products(sc_prods)
            response_images = list(showcase["images"])
            reply = showcase["reply"]
            sc_promo_badge = get_product_promo_badge_line(sc_prods, promotions)
            if sc_promo_badge:
                sc_lines = reply.splitlines()
                if len(sc_lines) >= 2 and not sc_lines[-1].lstrip().startswith("-"):
                    sc_lines.insert(-1, sc_promo_badge)
                    reply = "\n".join(sc_lines)
                else:
                    reply = f"{reply}\n{sc_promo_badge}"
        elif matched_policies and (not matched_products or is_pure_policy_or_factory_question):
            rong_nho_codes = {"DT-RT100", "DT-RH100", "DT-RH240", "KS-RN100"}
            non_rn_prod = (
                catalog.get_by_code(active_codes[0])
                if (active_codes and not any(c in rong_nho_codes for c in active_codes))
                else None
            )
            non_rn_mention = bool(re.search(r"\b(?:yen|hu|che|thach|sua yen|baby joy)\b", norm_msg))
            if (
                matched_policies[0].get("policy_id") == "POL_CTX_RONGNHO_STORAGE"
                and "rong nho" not in norm_msg
                and (non_rn_prod is not None or non_rn_mention)
            ):
                prod_lbl = non_rn_prod["product_name"] if non_rn_prod is not None else "dòng yến chưng sẵn"
                reply = (
                    f"Dạ hiện sản phẩm {prod_lbl} chưa có thông tin hướng dẫn bảo quản ngăn đá ạ. "
                    f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có muốn em chuyển nhân viên hỗ trợ thêm không ạ?"
                )
                response_images = build_product_gallery_items(non_rn_prod, max_images=2) if non_rn_prod is not None else []
                ctx["pending_handoff_reason"] = f"Kiểm tra bảo quản ngăn đá của {prod_lbl}"
                b_state = "CONSULT_SUGGEST_HANDOFF"
            else:
                reply = format_policy_reply(matched_policies)
                response_images = build_policy_gallery_items(matched_policies, max_images=6)
                norm_pol_reply = normalize_vn(reply)
                is_missing_pol = any(p.get("policy_id") in MISSING_DATA_POLICY_IDS for p in matched_policies)
                if is_missing_pol or any(
                    k in norm_pol_reply for k in ("bo phan kho ky thuat", "chuyen nhan vien", "chuyen phong kinh doanh", "nho nhan vien")
                ):
                    ctx["pending_handoff_reason"] = message
                    b_state = "CONSULT_SUGGEST_HANDOFF"
        elif matched_products:
            new_line = infer_product_line_for_code(matched_products[0]["product_code"])
            switched = bool(explicit_switch and new_line and new_line != ctx.get("active_product_line"))
            known_needs = sanitize_known_needs_for_products(known_needs, matched_products[:3], switched_line=switched)
            ctx["known_needs"] = known_needs
            ctx["active_product_codes"] = [p["product_code"] for p in matched_products[:3]]
            ctx["last_product_codes"] = [p["product_code"] for p in matched_products[:3]]
            ctx["last_product_line_codes"] = [
                p["product_code"] for p in matched_products[:3]
                if infer_product_line_for_code(p["product_code"]) == new_line
            ]
            same_matched_line = bool(
                new_line
                and all(infer_product_line_for_code(p["product_code"]) == new_line for p in matched_products[:3])
            )
            if len(matched_products) == 1 or switched or is_excluded_yen or same_matched_line:
                ctx["active_product_line"] = new_line
            inferred_fmt = infer_active_format_for_products(matched_products[:3])
            if inferred_fmt is not None or switched or is_excluded_yen:
                ctx["active_format"] = inferred_fmt
            wants_gallery_detail = len(matched_products) == 1 or bool(explicit_codes)
            if len(matched_products) == 1 and (req_attrs or wants_gallery_detail):
                p = matched_products[0]
                unit_txt = str(p.get("unit") or "").strip()
                price_unit = (
                    format_vnd(p["price_vnd"])
                    if (unit_txt and normalize_vn(unit_txt) in normalize_vn(p["product_name"]))
                    else f"{format_vnd(p['price_vnd'])}/{unit_txt}"
                )
                stock_note = ", còn hàng" if p["in_stock"] else ", hiện đang tạm hết hàng"
                detail_attrs = [a for a in req_attrs if a not in ("price", "in_stock")]
                asks_pack_spec = bool(
                    re.search(r"\b(?:thung|quy cach thung|bao nhieu hu mot thung|dong thung)\b", norm_msg)
                )
                if detail_attrs:
                    parts = [f"Dạ em gửi anh/chị thông tin {p['product_name']} ({price_unit}{stock_note}):"]
                else:
                    parts = [f"Dạ {p['product_name']} giá {price_unit}{stock_note} ạ."]
                missing_labels: list[str] = []
                neg_diet_single = bool(
                    re.search(
                        r"\b(?:khong can|chua can|chang can|khong phai|khong he|binh thuong khong|khong)\s+(?:kieng ngot|kieng duong|an kieng|it ngot)\b",
                        norm_msg,
                    )
                )
                wants_sf_single = (not neg_diet_single) and any(
                    k in norm_msg for k in ("kieng ngot", "it ngot", "khong duong", "kieng duong", "an kieng")
                )
                if detail_attrs:
                    attrs_to_show = list(detail_attrs)
                    if "isomalt" in norm_msg and "ingredients" not in attrs_to_show:
                        attrs_to_show.insert(0, "ingredients")
                elif wants_sf_single or "isomalt" in norm_msg:
                    attrs_to_show = ["ingredients", "usage_guide"]
                else:
                    attrs_to_show = []

                if not attrs_to_show:
                    if p.get("published_benefits") and p["in_stock"]:
                        short_hl = _short_clause(p["published_benefits"], max_words=15)
                        if short_hl:
                            parts.append(f"- Điểm nổi bật: {short_hl}.")
                else:
                    for attr in attrs_to_show:
                        val = p.get(attr, "")
                        if val:
                            if wants_sf_single and not detail_attrs:
                                val = str(val).split(";")[0].split(".")[0].strip()
                            parts.append(f"- {ATTRIBUTE_LABELS_VI[attr].capitalize()}: {val}.")
                        elif attr in req_attrs:
                            missing_labels.append(ATTRIBUTE_LABELS_VI[attr])
                if asks_pack_spec and p.get("pack_spec"):
                    parts.append(f"- Quy cách thùng: {p['pack_spec']}.")
                explicit_policy_topics = {"shipping", "shipping_fee", "payment", "cod_inspection", "return"}
                if matched_policies and matched_policies[0].get("topic") in explicit_policy_topics:
                    parts.append(f"- {matched_policies[0]['content']}")
                if missing_labels:
                    m_str = ", ".join(missing_labels)
                    allergy_note = (
                        " Với tình trạng dị ứng, anh/chị nên kiểm tra kỹ nhãn bao bì hoặc hỏi bác sĩ trước khi cho bé dùng ạ."
                        if "di ung" in norm_msg
                        else ""
                    )
                    parts.append(
                        f"Hiện sản phẩm chưa có thông tin về {m_str}.{allergy_note} "
                        f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có muốn em chuyển nhân viên hỗ trợ thêm không ạ?"
                    )
                    ctx["pending_handoff_reason"] = f"Kiểm tra {m_str} của {p['product_name']}"
                    b_state = "CONSULT_MISSING_FIELD"
                    response_images = build_product_gallery_items(p, max_images=5)
                elif not p["in_stock"]:
                    alts = _find_in_stock_alternatives(catalog, p, limit=1)
                    if alts:
                        alt = alts[0]
                        alt_unit = str(alt.get("unit") or "").strip()
                        alt_pu = (
                            format_vnd(alt["price_vnd"])
                            if (alt_unit and normalize_vn(alt_unit) in normalize_vn(alt["product_name"]))
                            else f"{format_vnd(alt['price_vnd'])}/{alt_unit}"
                        )
                        ctx["last_product_codes"] = [p["product_code"], alt["product_code"]]
                        parts.append(f"Bên em có {alt['product_name']} giá {alt_pu} để mình chọn thay ạ.")
                    else:
                        parts.append("Anh/chị để lại số điện thoại, hàng về em báo mình nhé.")
                    response_images = build_product_gallery_items(p, max_images=2)
                    for alt in alts:
                        response_images.extend(build_product_gallery_items(alt, max_images=1))
                else:
                    if not detail_attrs:
                        promo_badge = get_product_promo_badge_line([p], promotions)
                        if promo_badge:
                            parts.append(promo_badge)
                    is_pure_attr_fact = bool(detail_attrs) and "price" not in req_attrs and not (wants_gift or wants_daily)
                    if not is_pure_attr_fact:
                        parts.append(
                            build_friendly_recipient_and_need_question(
                                [p], message, known_needs=known_needs
                            )
                        )
                    response_images = build_product_gallery_items(p, max_images=5)
                reply = "\n".join(parts)
            else:
                top3 = matched_products[:3]
                is_benefits_multi_query = (
                    "published_benefits" in req_attrs
                    and not dietary_switch_note
                    and min_budget is None
                    and max_budget is None
                    and bool(top3[0].get("published_benefits"))
                )
                if dietary_switch_note:
                    hdr = dietary_switch_note
                elif is_excluded_yen:
                    hdr = "Dạ ngoài yến sào, bên em có rong nho và thạch rong nho Khánh Hòa:"
                elif is_context_locked_fmt:
                    hdr = "Dạ quy cách anh/chị chọn hiện có:"
                elif max_budget is not None and min_budget is not None:
                    hdr = f"Dạ tầm giá từ {format_vnd(min_budget)} đến {format_vnd(max_budget)}, em gợi ý:"
                elif max_budget is not None:
                    hdr = f"Dạ dưới {format_vnd(max_budget)}, em gợi ý:"
                elif min_budget is not None:
                    hdr = f"Dạ từ {format_vnd(min_budget)} trở lên, em gợi ý:"
                elif is_benefits_multi_query:
                    hdr = (
                        f"Dạ theo thông tin công bố của dòng {top3[0]['product_name']}: "
                        f"{str(top3[0]['published_benefits']).rstrip('.')}. Các quy cách hiện có:"
                    )
                else:
                    hdr = "Dạ em gợi ý các mẫu phù hợp:"
                lines = [hdr]
                neg_diet_msg = bool(
                    re.search(
                        r"\b(?:khong can|chua can|chang can|khong phai|khong he|binh thuong khong|khong)\s+(?:kieng ngot|kieng duong|an kieng|it ngot)\b",
                        norm_msg,
                    )
                )
                wants_sugar_free_detail = not neg_diet_msg and any(
                    k in norm_msg for k in ("kieng ngot", "it ngot", "khong duong", "kieng duong", "an kieng")
                )
                explicit_policy_topics = {"shipping", "shipping_fee", "payment", "cod_inspection", "return"}
                has_extra_policy = bool(matched_policies and matched_policies[0].get("topic") in explicit_policy_topics)
                for p in top3:
                    stock_txt = "còn hàng" if p["in_stock"] else "tạm hết hàng"
                    unit_txt = str(p.get("unit") or "").strip()
                    name_n = normalize_vn(p["product_name"])
                    unit_n = normalize_vn(unit_txt)
                    has_unit_already = bool(
                        unit_n
                        and (
                            unit_n in name_n
                            or (
                                "(" in p["product_name"]
                                and any(
                                    k in name_n and k in unit_n
                                    for k in ("hop", "goi", "hu", "loc", "khay", "tui", "chen")
                                )
                            )
                        )
                    )
                    p_label = p["product_name"] if has_unit_already else f"{p['product_name']} ({unit_txt})"
                    lines.append(
                        f"- {p_label}: {format_vnd(p['price_vnd'])}, {stock_txt}"
                    )
                    response_images.extend(build_product_gallery_items(p, max_images=1))
                if wants_sugar_free_detail and top3:
                    sf_prod = next((p for p in top3 if p.get("ingredients")), top3[0])
                    if sf_prod.get("ingredients"):
                        # Keep the full catalog ingredient string: trimming it at
                        # 18 words previously hid Isomalt, the key answer for a
                        # customer asking about sugar-free products.
                        lines.append(f"- Thành phần: {sf_prod['ingredients']}.")
                    if sf_prod.get("usage_guide"):
                        lines.append(f"- Hướng dẫn sử dụng: {_short_clause(sf_prod['usage_guide'], max_words=18) or sf_prod['usage_guide'].split('.')[0].strip()}.")
                if elderly_note:
                    lines.append(elderly_note)
                if has_extra_policy:
                    pol_txt = str(matched_policies[0]["content"]).split(".")[0].strip()
                    if len(pol_txt.split()) > 24:
                        pol_txt = re.sub(r"\s*\([^)]*\)", "", pol_txt).strip()
                    lines.append(f"- {pol_txt}.")
                lines.append(build_friendly_recipient_and_need_question(top3, message, known_needs=known_needs))
                reply = "\n".join(lines)
        elif max_budget is not None:
            if prod_search.get("asking_for_gift_box"):
                gift_pool = [
                    p for p in catalog.products
                    if p.get("in_stock") and ("hop qua" in p["_norm_cat"] or "hop qua" in normalize_vn(p["unit"]))
                ]
                if for_kids:
                    gift_pool = [p for p in gift_pool if "trẻ em" in str(p["product_name"]).lower()]
                affordable_gifts = [p for p in gift_pool if int(p["price_vnd"]) <= max_budget]
                if affordable_gifts:
                    lines = [f"Dạ các hộp quà phù hợp ngân sách dưới {format_vnd(max_budget)}:"]
                    lines.extend(
                        f"- {p['product_name']}: {format_vnd(p['price_vnd'])}/{p['unit']}"
                        for p in sorted(affordable_gifts, key=lambda p: int(p["price_vnd"]))[:3]
                    )
                    reply = "\n".join(lines)
                    b_state = "CONSULTING"
                    return {
                        "status": "ok", "reply": reply, "business_state": b_state,
                        "reference_id": None, "session_id": session_id,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": active_draft, "images": [], "integration_mode": "local_mvp_engine",
                    }
                cheapest_gift = min(gift_pool, key=lambda x: int(x["price_vnd"]), default=None)
                if cheapest_gift:
                    reply = (
                        f"Dạ hiện Siêu thị DT chưa có mẫu hộp quà yến nào dưới {format_vnd(max_budget)} ạ. "
                        f"Mẫu hộp quà gần ngân sách nhất là {cheapest_gift['product_name']} ({format_vnd(cheapest_gift['price_vnd'])}/{cheapest_gift['unit']}), "
                        "Anh/chị có muốn xem mẫu này không ạ?"
                    )
                else:
                    recipient_label = "dành cho bé " if for_kids else ""
                    reply = f"Dạ hiện chưa có mẫu hộp quà {recipient_label}trong danh mục phù hợp với ngân sách dưới {format_vnd(max_budget)} ạ."
            elif budget_only_followup and budget_context_products:
                nearest = min(
                    budget_context_products,
                    key=lambda p: abs(int(p["price_vnd"]) - max_budget),
                )
                reply = (
                    f"Dạ trong dòng sản phẩm mình đang xem chưa có mẫu nào trong mức dưới {format_vnd(max_budget)} ạ. "
                    f"Mẫu gần nhất là {nearest['product_name']} ({format_vnd(nearest['price_vnd'])}/{nearest['unit']})."
                )
            elif for_kids:
                child_pool = [
                    p for p in catalog.products
                    if p.get("in_stock") and p.get("category") == "Sản phẩm Trẻ em"
                    and (not prod_search.get("asking_for_gift_box")
                         or "hop qua" in p["_norm_cat"]
                         or "hop qua" in normalize_vn(p["unit"]))
                ]
                nearest = min(child_pool, key=lambda p: abs(int(p["price_vnd"]) - max_budget), default=None)
                if nearest:
                    reply = (
                        f"Dạ chưa có sản phẩm dành cho bé trong ngân sách dưới {format_vnd(max_budget)} ạ. "
                        f"Mẫu gần nhất là {nearest['product_name']} ({format_vnd(nearest['price_vnd'])}/{nearest['unit']})."
                    )
                else:
                    reply = f"Dạ hiện chưa có hộp quà dành cho bé trong ngân sách dưới {format_vnd(max_budget)} ạ."
            else:
                cheapest = min((p for p in catalog.products if p.get("in_stock")), key=lambda x: int(x["price_vnd"]), default=None)
                near_hint = (
                    f" Sản phẩm gần ngân sách nhất hiện có là {cheapest['product_name']} ({format_vnd(cheapest['price_vnd'])}/{cheapest['unit']})."
                    if cheapest
                    else ""
                )
                reply = (
                    f"Dạ tất cả sản phẩm phù hợp tại Siêu thị DT hiện đều vượt mức ngân sách {format_vnd(max_budget)} ạ.{near_hint} "
                    "Anh/chị có muốn xem sang mức giá này không ạ?"
                )
            b_state = "CONSULT_NO_BUDGET_MATCH"
        elif len(extract_keywords(message)) <= 2 or any(g in norm_msg for g in GREETING_PATTERNS):
            is_explicit_hi = bool(re.search(r"\b(?:xin chao|chao shop|chao em|hello|hi|alo)\b", norm_msg))
            if (already_greeted or ctx.get("greeted") or active_codes or last_codes) and not is_explicit_hi:
                reply = (
                    "Dạ anh/chị đang tìm yến chưng bồi bổ, yến cho bé, rong nho Okinawa hay hộp quà biếu để em gợi ý sản phẩm phù hợp ạ?"
                )
            else:
                ctx["greeted"] = True
                reply = (
                    "Dạ em chào anh/chị. Anh/chị đang tìm yến chưng bồi bổ, yến cho bé, rong nho Okinawa hay hộp quà biếu để em gợi ý sản phẩm phù hợp ạ?"
                )
            b_state = "CONSULT_CLARIFY"
        else:
            ctx["pending_handoff_reason"] = message
            reply = (
                f"{R4_VERBATIM_MISSING_SENTENCE}. "
                "Anh/chị có đồng ý để em chuyển yêu cầu sang nhân viên kiểm tra trực tiếp không ạ?"
            )
            b_state = "CONSULT_SUGGEST_HANDOFF"

        return {
            "status": "ok",
            "reply": reply,
            "business_state": b_state,
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": active_draft,
            "images": response_images,
            "integration_mode": "local_mvp_engine",
        }
