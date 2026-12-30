"""
Bộ máy Quản lý & Tính toán Chính sách Giảm giá / Khuyến mãi Động (Dynamic Promotion Engine) – Siêu thị DT:
- Hỗ trợ 4 hình thức:
  1. PRODUCT_DISCOUNT: Giảm % hoặc số tiền trực tiếp trên Sản phẩm / Danh mục.
  2. BULK_QTY: Mua theo số lượng (Mua từ X sản phẩm giảm %/tiền hoặc Mua X tặng Y).
  3. ORDER_THRESHOLD: Giảm tự động theo mốc tổng giá trị đơn hàng (500k, 1 triệu...).
  4. VOUCHER: Mã giảm giá khách nhắn trong khung chat (VD: DTFOOD10, KHACHMOI20).
- Quy tắc Cộng dồn Có kiểm soát (Controlled Stacking):
  + Tự động chọn 01 chương trình không cộng dồn (stackable=FALSE) mang lại tổng lợi ích cao nhất cho khách.
  + Cộng thêm các chương trình đủ điều kiện được bật cờ Cho phép cộng dồn (stackable=TRUE).
  + Quà tặng hiện vật (gift_product_code) tự động kiểm tra tồn kho thực tế (in_stock=TRUE) từ CatalogStore.
- Gợi ý Upsell tinh tế 1 câu khi giỏ hàng chỉ thiếu 1 đơn vị hoặc <= 120.000đ là chạm mốc ưu đãi kế tiếp.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any
import unicodedata

from app.catalog_lookup import normalize_messenger_slang, normalize_vn

VN_TZ = timezone(timedelta(hours=7))

PROMO_FIELDNAMES: list[str] = [
    "promo_id",
    "title",
    "promo_type",
    "discount_kind",
    "discount_value",
    "max_discount_vnd",
    "scope_type",
    "target_values",
    "min_qty",
    "min_subtotal_vnd",
    "voucher_code",
    "gift_product_code",
    "gift_qty",
    "stackable",
    "is_active",
    "start_date",
    "end_date",
    "public_summary",
    "updated_at",
]

VALID_PROMO_TYPES = {"PRODUCT_DISCOUNT", "BULK_QTY", "ORDER_THRESHOLD", "VOUCHER"}
VALID_DISCOUNT_KINDS = {"PERCENT", "FIXED_VND", "GIFT_ONLY"}
VALID_SCOPE_TYPES = {"ALL", "CATEGORY", "PRODUCTS"}


def _fmt_vnd(amount: int) -> str:
    return f"{int(amount):,}".replace(",", ".") + "đ"


def _parse_int(val: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(str(val or default).strip())))
    except (ValueError, TypeError):
        return default


def _parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    s = str(val or "").strip().upper()
    if s in ("TRUE", "1", "YES", "ON"):
        return True
    if s in ("FALSE", "0", "NO", "OFF"):
        return False
    return default


def today_vn_str() -> str:
    return datetime.now(VN_TZ).strftime("%Y-%m-%d")


def normalize_promotion_row(raw: dict[str, Any]) -> dict[str, Any]:
    promo_id = str(raw.get("promo_id") or "").strip().upper()
    promo_type = str(raw.get("promo_type") or "PRODUCT_DISCOUNT").strip().upper()
    if promo_type not in VALID_PROMO_TYPES:
        promo_type = "PRODUCT_DISCOUNT"

    discount_kind = str(raw.get("discount_kind") or "PERCENT").strip().upper()
    if discount_kind not in VALID_DISCOUNT_KINDS:
        discount_kind = "PERCENT"

    scope_type = str(raw.get("scope_type") or "ALL").strip().upper()
    if scope_type not in VALID_SCOPE_TYPES:
        scope_type = "ALL"

    target_raw = str(raw.get("target_values") or "").strip()
    target_items = [t.strip() for t in re.split(r"[|,]", target_raw) if t.strip()]
    target_codes = {t.upper() for t in target_items} if scope_type == "PRODUCTS" else set()
    target_categories_norm = {normalize_vn(t) for t in target_items} if scope_type == "CATEGORY" else set()

    voucher_code = str(raw.get("voucher_code") or "").strip().upper()
    if promo_type == "VOUCHER" and not voucher_code:
        voucher_code = promo_id.replace("VOUCHER_", "")

    gift_code = str(raw.get("gift_product_code") or "").strip().upper()
    gift_qty = _parse_int(raw.get("gift_qty"), 0) if gift_code else 0

    return {
        "promo_id": promo_id,
        "title": str(raw.get("title") or promo_id).strip(),
        "promo_type": promo_type,
        "discount_kind": discount_kind,
        "discount_value": _parse_int(raw.get("discount_value"), 0),
        "max_discount_vnd": _parse_int(raw.get("max_discount_vnd"), 0),
        "scope_type": scope_type,
        "target_values": "|".join(target_items),
        "target_codes": target_codes,
        "target_categories_norm": target_categories_norm,
        "min_qty": max(1, _parse_int(raw.get("min_qty"), 1)),
        "min_subtotal_vnd": _parse_int(raw.get("min_subtotal_vnd"), 0),
        "voucher_code": voucher_code,
        "gift_product_code": gift_code,
        "gift_qty": gift_qty,
        "stackable": _parse_bool(raw.get("stackable"), False),
        "is_active": _parse_bool(raw.get("is_active"), True),
        "start_date": str(raw.get("start_date") or "").strip()[:10],
        "end_date": str(raw.get("end_date") or "").strip()[:10],
        "public_summary": str(raw.get("public_summary") or raw.get("title") or "").strip(),
        "updated_at": str(raw.get("updated_at") or "").strip(),
    }


def evaluate_promotion_status(promo: dict[str, Any], today_str: str | None = None) -> tuple[bool, str]:
    """
    Trả về (is_live, status_label):
    - ACTIVE: Đang bật và nằm trong khung ngày hiệu lực
    - PAUSED: Đang bị Admin tạm dừng
    - SCHEDULED: Đang bật nhưng chưa tới start_date
    - EXPIRED: Đã qua end_date
    """
    norm = promo if "target_codes" in promo else normalize_promotion_row(promo)
    if not norm["is_active"]:
        return False, "PAUSED"
    today = today_str or today_vn_str()
    s_date = norm.get("start_date") or ""
    e_date = norm.get("end_date") or ""
    if len(s_date) == 10 and today < s_date:
        return False, "SCHEDULED"
    if len(e_date) == 10 and today > e_date:
        return False, "EXPIRED"
    return True, "ACTIVE"


def filter_live_promotions(
    promotions: list[dict[str, Any]] | None,
    today_str: str | None = None,
) -> list[dict[str, Any]]:
    if not promotions:
        return []
    out: list[dict[str, Any]] = []
    for raw in promotions:
        norm = raw if "target_codes" in raw else normalize_promotion_row(raw)
        if not norm["promo_id"]:
            continue
        live, status = evaluate_promotion_status(norm, today_str=today_str)
        norm["runtime_status"] = status
        if live:
            out.append(norm)
    return out


def item_matches_promotion_scope(product: dict[str, Any] | None, promo: dict[str, Any]) -> bool:
    if not product:
        return False
    scope = promo["scope_type"]
    if scope == "ALL":
        return True
    if scope == "PRODUCTS":
        return str(product.get("product_code") or "").strip().upper() in promo["target_codes"]
    if scope == "CATEGORY":
        cat_norm = normalize_vn(str(product.get("category") or ""))
        return bool(cat_norm and cat_norm in promo["target_categories_norm"])
    return False


_CLEAR_VOUCHER_RE = re.compile(
    r"\b(?:bo ma|go ma|xoa ma|huy ma|khong dung ma|bo voucher|go voucher|huy voucher)\b"
)
_EXPLICIT_VOUCHER_CUE_RE = re.compile(
    r"(?:(?:ap|dung|nhap)\s+)?(?:ma\s+giam\s+gia|ma\s+khuyen\s+mai|ma\s+uu\s+dai|ma\s+voucher|voucher|code)\s*[:=-]?\s*([A-Z0-9_-]{4,24})"
    r"|(?:ap\s+ma|dung\s+ma|nhap\s+ma)\s*[:=-]?\s*([A-Z0-9_-]{4,24})",
    re.IGNORECASE,
)


def public_promo_summary(summary: Any) -> str:
    """Tóm tắt ưu đãi để nói với khách: giữ số tiền giảm và quà tặng, bỏ tên mã giảm giá."""
    return " + ".join(b for b in str(summary or "").split(" + ") if b and not b.startswith("Mã "))


def extract_voucher_action_from_message(
    message: str,
    promotions: list[dict[str, Any]] | None,
) -> tuple[str | None, bool]:
    """
    Trích xuất thao tác mã Voucher từ tin nhắn của khách:
    - Trả về (None, True) nếu khách yêu cầu gỡ/bỏ mã giảm giá.
    - Trả về (CODE, False) nếu khách đọc mã Voucher có trong hệ thống hoặc nhắn 'áp mã <CODE>'.
    - Trả về (None, False) nếu tin nhắn không đề cập mã Voucher.
    """
    if not message:
        return None, False
    norm = normalize_vn(message)
    if _CLEAR_VOUCHER_RE.search(norm):
        return None, True

    upper_msg = message.upper()
    known_codes: list[str] = []
    for raw in promotions or []:
        p = raw if "target_codes" in raw else normalize_promotion_row(raw)
        if p["voucher_code"]:
            known_codes.append(p["voucher_code"])

    # 1. Khớp trực tiếp các mã Voucher đã khai báo trong bảng Promotions
    for v_code in sorted(set(known_codes), key=len, reverse=True):
        if re.search(rf"(?<![A-Z0-9_-]){re.escape(v_code)}(?![A-Z0-9_-])", upper_msg):
            return v_code, False

    # 2. Khách gõ rõ 'áp mã ABC123' / 'voucher ABC123' (kể cả mã không tồn tại để báo cho khách biết)
    unaccented = "".join(
        ch
        for ch in unicodedata.normalize("NFD", message.replace("đ", "d").replace("Đ", "D"))
        if unicodedata.category(ch) != "Mn"
    )
    m = _EXPLICIT_VOUCHER_CUE_RE.search(unaccented)
    if m:
        candidate = (m.group(1) or m.group(2) or "").strip().upper()
        # Tránh bắt nhầm từ tiếng Việt thông thường sau chữ 'mã' (VD: 'mã hàng', 'mã đơn', 'mã sản')
        ignore_words = {"HANG", "DON", "SAN", "PHAM", "VACH", "SO", "THUE", "QR", "COD", "KHONG", "KO", "CHUA", "NAO", "GI", "NHIEU", "LUON", "NHE", "NHA", "HONG", "DAU", "NAY"}
        if candidate not in ignore_words and not candidate.startswith(("DT-", "KN-", "KS-", "SUP-")):
            return candidate, False

    return None, False


def _compute_single_promo_benefit(
    promo: dict[str, Any],
    eligible_subtotal: int,
    cart_subtotal: int,
    catalog: Any,
) -> tuple[int, dict[str, Any] | None, int]:
    """Tính (discount_vnd, free_gift_dict | None, gift_worth_vnd) cho 1 chính sách đã đủ điều kiện."""
    base_amount = (
        cart_subtotal
        if promo["scope_type"] == "ALL" and promo["promo_type"] in ("ORDER_THRESHOLD", "VOUCHER")
        else eligible_subtotal
    )
    kind = promo["discount_kind"]
    val = int(promo["discount_value"])
    cap = int(promo["max_discount_vnd"])

    discount_vnd = 0
    if kind == "PERCENT" and val > 0:
        discount_vnd = (base_amount * min(val, 100)) // 100
        if cap > 0:
            discount_vnd = min(discount_vnd, cap)
    elif kind == "FIXED_VND" and val > 0:
        discount_vnd = val
        if cap > 0:
            discount_vnd = min(discount_vnd, cap)
    discount_vnd = min(discount_vnd, base_amount, cart_subtotal)

    gift_obj: dict[str, Any] | None = None
    gift_worth = 0
    g_code = promo["gift_product_code"]
    g_qty = int(promo["gift_qty"])
    if g_code and g_qty > 0 and catalog is not None:
        g_prod = catalog.get_by_code(g_code)
        if g_prod and g_prod.get("in_stock"):
            g_price = int(g_prod.get("price_vnd") or 0)
            gift_worth = g_price * g_qty
            gift_obj = {
                "product_code": g_prod["product_code"],
                "product_name": g_prod["product_name"],
                "qty": g_qty,
                "unit": g_prod.get("unit") or "Sản phẩm",
                "worth_vnd": gift_worth,
                "promo_id": promo["promo_id"],
            }

    return discount_vnd, gift_obj, gift_worth


def _find_nearest_upsell_hint(
    items: list[dict[str, Any]],
    cart_subtotal: int,
    catalog: Any,
    live_promos: list[dict[str, Any]],
    applied_ids: set[str],
) -> str | None:
    """
    Tìm tối đa 1 gợi ý Upsell tinh tế khi giỏ hàng của khách ĐÃ CÓ mặt hàng liên quan
    và chỉ thiếu 1 đơn vị số lượng hoặc <= 120.000đ nữa là mở khóa ưu đãi kế tiếp.
    """
    if not items or cart_subtotal <= 0:
        return None

    best_hint: tuple[int, str] | None = None
    for promo in live_promos:
        if promo["promo_id"] in applied_ids:
            continue
        if promo["promo_type"] == "VOUCHER" or promo["voucher_code"]:
            continue

        eligible_qty = 0
        eligible_sub = 0
        for it in items:
            prod = catalog.get_by_code(it["product_code"]) if catalog else None
            if item_matches_promotion_scope(prod, promo):
                eligible_qty += int(it["qty"])
                eligible_sub += int(it["line_total_vnd"])

        # 1. Sát mốc số lượng (đã có >= 1 món trong nhóm và chỉ thiếu đúng 1 món)
        if promo["min_qty"] >= 2 and eligible_qty >= 1 and (promo["min_qty"] - eligible_qty) == 1:
            gap_priority = 1
            hint = f"Gợi ý ưu đãi: Anh/chị chọn thêm 1 sản phẩm cùng nhóm nữa là được áp dụng '{promo['public_summary']}' ạ."
            if best_hint is None or gap_priority < best_hint[0]:
                best_hint = (gap_priority, hint)
            continue

        # 2. Sát mốc giá trị tổng đơn (chỉ thiếu <= 120.000đ)
        ref_sub = cart_subtotal if promo["scope_type"] == "ALL" else eligible_sub
        if promo["min_subtotal_vnd"] > ref_sub > 0:
            diff = promo["min_subtotal_vnd"] - ref_sub
            if diff <= 120_000:
                gap_priority = 2 + (diff // 10_000)
                hint = (
                    f"Gợi ý ưu đãi: Đơn chỉ cần thêm {_fmt_vnd(diff)} nữa là chạm mốc "
                    f"{_fmt_vnd(promo['min_subtotal_vnd'])} ({promo['public_summary']}) ạ."
                )
                if best_hint is None or gap_priority < best_hint[0]:
                    best_hint = (gap_priority, hint)

    return best_hint[1] if best_hint else None


def evaluate_cart_promotions(
    items: list[dict[str, Any]],
    catalog: Any,
    promotions: list[dict[str, Any]] | None,
    voucher_code: str | None = None,
    today_str: str | None = None,
) -> dict[str, Any]:
    """
    Tính toán toàn bộ khuyến mãi cho danh sách items của đơn nháp / đơn chốt:
    Trả về dict chuẩn:
      - subtotal_vnd: Tổng tiền hàng trước giảm
      - discount_vnd: Tổng tiền được giảm
      - subtotal_after_discount_vnd: Tổng tiền hàng sau giảm (dùng để xét Freeship >= 300k)
      - voucher_code: Mã voucher hợp lệ đã áp dụng (hoặc None)
      - voucher_notice: Thông báo nếu khách nhập mã voucher chưa đủ điều kiện / hết hạn / không tồn tại
      - applied_promotions: Danh sách [{promo_id, title, discount_vnd, gift_summary, stackable}]
      - free_gifts: Danh sách [{product_code, product_name, qty, unit, worth_vnd, promo_id}]
      - promotion_summary: Chuỗi tóm tắt gọn hiển thị trên Thẻ Đơn Nháp / Messenger
      - upsell_hint: Câu nhắc khéo 1 dòng nếu sát mốc ưu đãi kế tiếp (hoặc None)
    """
    subtotal_vnd = sum(int(it.get("line_total_vnd") or 0) for it in (items or []))
    empty_res = {
        "subtotal_vnd": subtotal_vnd,
        "discount_vnd": 0,
        "subtotal_after_discount_vnd": subtotal_vnd,
        "voucher_code": None,
        "voucher_notice": None,
        "applied_promotions": [],
        "free_gifts": [],
        "promotion_summary": None,
        "upsell_hint": None,
    }
    if not items or subtotal_vnd <= 0:
        return empty_res

    all_norm = [
        (p if "target_codes" in p else normalize_promotion_row(p))
        for p in (promotions or [])
        if str(p.get("promo_id") or "").strip()
    ]
    live_promos = filter_live_promotions(all_norm, today_str=today_str)
    req_voucher = (voucher_code or "").strip().upper() or None
    voucher_notice: str | None = None
    valid_voucher_applied: str | None = None

    if req_voucher:
        matched_v_all = [p for p in all_norm if p["voucher_code"] == req_voucher]
        if not matched_v_all:
            voucher_notice = f"Mã giảm giá '{req_voucher}' hiện không tồn tại trên hệ thống ạ."
        else:
            v_pol = matched_v_all[0]
            is_live, v_status = evaluate_promotion_status(v_pol, today_str=today_str)
            if not is_live:
                reason_vi = "đã hết hạn" if v_status == "EXPIRED" else ("chưa tới ngày mở" if v_status == "SCHEDULED" else "đang tạm dừng")
                voucher_notice = f"Mã giảm giá này hiện {reason_vi} nên chưa áp dụng được ạ."

    candidates: list[dict[str, Any]] = []
    for promo in live_promos:
        is_voucher_promo = bool(promo["promo_type"] == "VOUCHER" or promo["voucher_code"])
        if is_voucher_promo:
            if not req_voucher or promo["voucher_code"] != req_voucher:
                continue

        eligible_qty = 0
        eligible_sub = 0
        for it in items:
            prod = catalog.get_by_code(it["product_code"]) if catalog else None
            if item_matches_promotion_scope(prod, promo):
                eligible_qty += int(it["qty"])
                eligible_sub += int(it["line_total_vnd"])

        if eligible_qty <= 0 or eligible_sub <= 0:
            if is_voucher_promo:
                voucher_notice = f"Mã này không áp dụng cho nhóm sản phẩm hiện tại trong giỏ ạ."
            continue

        if eligible_qty < promo["min_qty"]:
            if is_voucher_promo:
                voucher_notice = f"Mã này yêu cầu mua tối thiểu từ {promo['min_qty']} sản phẩm áp dụng ạ."
            continue

        threshold_base = (
            subtotal_vnd
            if promo["scope_type"] == "ALL" and promo["promo_type"] in ("ORDER_THRESHOLD", "VOUCHER")
            else eligible_sub
        )
        if threshold_base < promo["min_subtotal_vnd"]:
            if is_voucher_promo:
                need_more = promo["min_subtotal_vnd"] - threshold_base
                voucher_notice = (
                    f"Mã này áp dụng cho đơn từ {_fmt_vnd(promo['min_subtotal_vnd'])} "
                    f"(cần thêm {_fmt_vnd(need_more)} nữa để kích hoạt mã ạ)."
                )
            continue

        disc_vnd, gift_obj, gift_worth = _compute_single_promo_benefit(
            promo, eligible_sub, subtotal_vnd, catalog
        )
        if disc_vnd <= 0 and gift_obj is None:
            continue

        candidates.append(
            {
                "promo": promo,
                "discount_vnd": disc_vnd,
                "gift": gift_obj,
                "gift_worth_vnd": gift_worth,
                "total_benefit_vnd": disc_vnd + gift_worth,
            }
        )

    # Quy tắc Cộng dồn Có kiểm soát:
    # 1. Chọn tối đa 1 ứng viên stackable=False có lợi nhất cho khách
    non_stackable = [c for c in candidates if not c["promo"]["stackable"]]
    stackable_list = [c for c in candidates if c["promo"]["stackable"]]

    selected: list[dict[str, Any]] = []
    if non_stackable:
        non_stackable.sort(
            key=lambda c: (
                c["total_benefit_vnd"],
                c["discount_vnd"],
                1 if c["promo"]["voucher_code"] else 0,
            ),
            reverse=True,
        )
        winner = non_stackable[0]
        selected.append(winner)
        # Nếu khách có nhập mã Voucher không cộng dồn nhưng chương trình tự động khác đang giảm nhiều tiền hơn -> báo minh bạch
        if req_voucher and not voucher_notice:
            skipped_v = next(
                (c for c in non_stackable[1:] if c["promo"]["voucher_code"] == req_voucher),
                None,
            )
            if skipped_v:
                voucher_notice = (
                    f"Hệ thống tự động chọn ưu đãi '{winner['promo']['title']}' có lợi hơn so với mã mình nhập (do mã này không áp dụng cộng dồn) ạ."
                )

    selected.extend(stackable_list)

    total_discount = min(subtotal_vnd, sum(int(c["discount_vnd"]) for c in selected))
    applied_promos: list[dict[str, Any]] = []
    gifts_by_code: dict[str, dict[str, Any]] = {}

    for c in selected:
        p = c["promo"]
        if p["voucher_code"] and req_voucher == p["voucher_code"]:
            valid_voucher_applied = p["voucher_code"]
        g = c["gift"]
        g_sum = f"Tặng {g['qty']} {g['product_name']}" if g else ""
        applied_promos.append(
            {
                "promo_id": p["promo_id"],
                "title": p["title"],
                "promo_type": p["promo_type"],
                "voucher_code": p["voucher_code"] or None,
                "discount_vnd": int(c["discount_vnd"]),
                "gift_summary": g_sum,
                "stackable": bool(p["stackable"]),
            }
        )
        if g:
            gcode = g["product_code"]
            if gcode in gifts_by_code:
                gifts_by_code[gcode]["qty"] += int(g["qty"])
                gifts_by_code[gcode]["worth_vnd"] += int(g["worth_vnd"])
            else:
                gifts_by_code[gcode] = dict(g)

    free_gifts = list(gifts_by_code.values())
    applied_ids = {a["promo_id"] for a in applied_promos}
    upsell_hint = _find_nearest_upsell_hint(items, subtotal_vnd, catalog, live_promos, applied_ids)

    summary_bits: list[str] = []
    if total_discount > 0:
        summary_bits.append(f"Giảm {_fmt_vnd(total_discount)}")
    for fg in free_gifts:
        summary_bits.append(f"Tặng {fg['qty']} {fg['product_name']}")
    if valid_voucher_applied:
        summary_bits.append(f"Mã {valid_voucher_applied}")
    promo_summary = " + ".join(summary_bits) if summary_bits else None

    subtotal_after = max(0, subtotal_vnd - total_discount)
    return {
        "subtotal_vnd": subtotal_vnd,
        "discount_vnd": total_discount,
        "subtotal_after_discount_vnd": subtotal_after,
        "voucher_code": valid_voucher_applied,
        "voucher_notice": voucher_notice,
        "applied_promotions": applied_promos,
        "free_gifts": free_gifts,
        "promotion_summary": promo_summary,
        "upsell_hint": upsell_hint,
    }


def get_product_promo_badge_line(
    products: list[dict[str, Any]] | None,
    promotions: list[dict[str, Any]] | None,
    today_str: str | None = None,
) -> str:
    """
    Trả về tối đa 1 dòng ngắn gọn giới thiệu ưu đãi đang áp dụng trực tiếp cho sản phẩm khách đang xem.
    Không gắn toàn bộ danh sách khuyến mãi để tránh làm rối tin nhắn.
    """
    if not products or not promotions:
        return ""
    valid_prods = [p for p in products if p]
    if not valid_prods:
        return ""
    all_sugar_free = all("khong duong" in normalize_vn(str(p.get("product_name") or "")) for p in valid_prods)
    live = filter_live_promotions(promotions, today_str=today_str)
    for promo in live:
        if promo["promo_type"] in ("ORDER_THRESHOLD", "VOUCHER") or promo["scope_type"] == "ALL":
            continue
        if any(item_matches_promotion_scope(prod, promo) for prod in valid_prods):
            if all_sugar_free and "duong phen" in normalize_vn(promo["public_summary"]):
                continue
            return f"- Ưu đãi hiện có: {promo['public_summary']}."
    return ""


_PROMO_INQUIRY_RE = re.compile(
    r"\b(?:"
    r"khuyen mai|uu dai|giam gia|ma giam gia|voucher|coupon|code giam|dang sale|chuong trinh giam"
    r"|mua \d+ hop qua co duoc tang|tang them hu le|bot tien khong|bot gia|co bot khong|giam them khong"
    r")\b"
)
_PRICE_COMPLAINT_CSKH_RE = re.compile(
    r"\b(?:gia cao|dat vay|dat qua|hoi dat|cao qua|mac qua|sao dat|che dat)\b"
)


def is_promotion_or_bargain_query(message: str) -> bool:
    if not message:
        return False
    slang = normalize_messenger_slang(message)
    # Nếu khách đang đặt hàng cụ thể ("đặt 3 hộp...", "lấy 2 hộp...") thì để luồng Đơn nháp tính tiền thật
    if re.search(r"\b(?:dat|lay|chot|mua giup|cho minh lay|cho minh dat)\s+\d+\b", slang):
        return False
    # Nếu khách phàn nàn "sao giá cao đắt vậy" -> nhường kịch bản CSKH đồng cảm & gợi ý dòng tiết kiệm KhaNest 37k
    if _PRICE_COMPLAINT_CSKH_RE.search(slang):
        return False
    return bool(_PROMO_INQUIRY_RE.search(slang))


_VOUCHER_HIDDEN_INTRO = "Dạ shop có ưu đãi theo đơn hàng, em sẽ áp ưu đãi tốt nhất cho mình khi lên đơn ạ. Hiện có:"
_VOUCHER_HIDDEN_REPLY = "Dạ shop có ưu đãi theo đơn hàng, em sẽ áp ưu đãi tốt nhất cho mình khi lên đơn ạ. Anh/chị chọn sản phẩm nào để em báo giá ạ?"


def _is_voucher_promo(p: dict[str, Any]) -> bool:
    return p.get("promo_type") == "VOUCHER" or bool(p.get("voucher_code"))


def build_promotions_consultation_reply(
    message: str,
    promotions: list[dict[str, Any]] | None,
    catalog: Any = None,
    active_codes: list[str] | None = None,
    today_str: str | None = None,
) -> str | None:
    """
    Sinh câu trả lời ngắn gọn, cập nhật tức thì theo bảng Promotions đang bật khi khách hỏi khuyến mãi hoặc mặc cả.
    Trả về None nếu hiện không có bất kỳ khuyến mãi nào đang bật (để hệ thống tự rơi về FAQ giá gốc nhà máy).
    """
    live = filter_live_promotions(promotions, today_str=today_str)
    if not live:
        return None

    slang = normalize_messenger_slang(message)
    # Nếu khách hỏi đích danh ưu đãi của 1 dòng (VD: "mua 3 hộp quà có tặng thêm hũ lẻ hay bớt tiền không")
    focused_prods: list[dict[str, Any]] = []
    if catalog is not None:
        sr = catalog.search_products(message, last_session_codes=active_codes or [], limit=4)
        focused_prods = sr.get("matched") or []

    asks_voucher_specifically = any(
        k in slang for k in ("ma giam gia", "voucher", "coupon", "code giam")
    )
    asks_all_promos = asks_voucher_specifically or any(
        k in slang for k in ("khuyen mai", "uu dai", "chuong trinh", "dang sale")
    )
    # Quy tắc của chủ shop: KHÔNG tiết lộ mã giảm giá (voucher) cho khách. Chỉ nêu ưu đãi không cần mã.
    live = [p for p in live if not _is_voucher_promo(p)]
    if not live:
        return _VOUCHER_HIDDEN_REPLY
    if focused_prods and not asks_all_promos:
        matched_specific = [
            p for p in live
            if p["scope_type"] != "ALL" and any(item_matches_promotion_scope(prod, p) for prod in focused_prods)
        ]
        order_promos = [p for p in live if p["promo_type"] == "ORDER_THRESHOLD"][:3]
        chosen = (matched_specific + order_promos)[:6]
    else:
        chosen = live[:8]

    if not chosen:
        chosen = live[:5]

    lines = [_VOUCHER_HIDDEN_INTRO if asks_voucher_specifically else "Dạ hiện Siêu thị DT đang có các ưu đãi hấp dẫn sau ạ:"]
    for p in chosen:
        lines.append(f"- {p['public_summary']}")
    lines.append("Anh/chị đang nhắm dòng nào hoặc muốn em lên đơn áp ưu đãi luôn cho mình ạ?")
    return "\n".join(lines)


def format_promotions_xml_block(
    promotions: list[dict[str, Any]] | None,
    today_str: str | None = None,
) -> str:
    """Đóng gói thẻ <khuyen_mai> gọn nhẹ cho Qwen, Gemini và n8n."""
    live = [p for p in filter_live_promotions(promotions, today_str=today_str) if not _is_voucher_promo(p)]
    if not live:
        return ""
    rows = []
    for p in live[:8]:
        v_tag = ""
        stk = "có cộng dồn" if p["stackable"] else "không cộng dồn"
        rows.append(f"- ({p['promo_id']}){v_tag} {p['public_summary']} ({stk})")
    return "<khuyen_mai>\n" + "\n".join(rows) + "\n</khuyen_mai>"
