"""Trả lời ngắn cho câu hỏi về giảm giá / khuyến mãi / quà tặng (chạy trước engine cũ và n8n).

Quy tắc của chủ shop:
- Trả lời ngắn, đúng sản phẩm hoặc mức đơn khách hỏi, không liệt kê cả bảng khuyến mãi.
- KHÔNG tiết lộ mã giảm giá. Khách tự gõ đúng mã thì được giải thích mã đó.
- Chỉ dùng dữ liệu trong Promotions.csv / Products.csv. Thiếu dữ liệu thì dùng câu chuẩn xin kiểm tra lại.
"""
from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import normalize_messenger_slang, normalize_vn
from app.curated_answers import CuratedAnswer
from app.promotions_engine import filter_live_promotions

MISSING_DATA_REPLY = "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"

# Câu hỏi về giảm giá / ưu đãi / quà tặng (đã bỏ dấu, đã chuẩn hóa tiếng lóng)
_PROMO_RE = re.compile(
    r"\b(?:giam gia|khuyen mai|uu dai|voucher|coupon|ma giam|ma uu dai|ma khuyen mai"
    r"|giam (?:khong|k|ko|hok|hong|duoc|bao nhieu|them|toi da|gi|j)|co giam|duoc giam|bot (?:gia|tien|khong)|co bot"
    r"|sale|chiet khau|code giam|ma code"
    r"|tang (?:gi|j|cai nao|kem|them|khong)|duoc tang|qua tang (?:kem|gi|j|khong|ko|k|nao|them)|co qua tang|duoc qua tang|nhan qua tang|tang cai|co tang"
    r"|ma nao|loi nhat|sau giam|sau khi giam|giam con|giam \d+|(?:khong|ko|k) giam|km|discount|promotion|promo|(?<!sugar )free gift"
    r"|(?:dc|duoc) bot|bot (?!(?:sua|rau cau|thach|ngo|mi|gao)\b)(?:\w+ )?(?:khong|ko|k|hk|hok|duoc|dc))\b"
)
_STACK_RE = re.compile(r"\b(?:dung chung|cung luc|2 ma|hai ma|cong don|ket hop|gop ma|dung them ma)\b")
_TOTAL_AFTER_RE = re.compile(r"\b(?:sau giam|sau khi giam|tong (?:bao nhieu|la bao nhieu|cong))\b")
_LOYAL_RE = re.compile(r"\b(?:khach cu|khach quen|khach than thiet|khach moi|mua lan dau|lan dau mua)\b")
_BEST_CODE_RE = re.compile(r"\b(?:dung ma|ma nao|ma gi|code nao|code gi|loi nhat|co ma|xin ma|cho ma|ma giam gia (?:la gi|gi|nao))\b")
# Khách đang đặt hàng thật ("đặt 3 hộp", "lấy 4 gói") -> để luồng đơn hàng xử lý
_ORDER_RE = re.compile(r"\b(?:dat|lay|chot|len don|ship cho|gui cho)\s+(?:\d+|mot|hai|ba|bon|nam)\b")
# Để luồng khác xử lý: phàn nàn giá (kịch bản CSKH), hỏi quà kèm cụ thể ngoài dữ liệu, áp mã vào đơn
_SKIP_RE = re.compile(
    r"\b(?:python|thoi tiet|viet giup|con 0d|0 dong|gia cao|dat vay|dat qua|hoi dat|cao qua|mac qua|sao dat|che dat|cao hon|ngoai cho|ben trong|vua tien|nam trong muc|con du|du may k"
    r"|tang kem (?!gi\b|j\b|khong\b|ko\b|k\b|them\b|hu\b|1 hu\b|1 goi\b)\w+)"
)
_APPLY_CODE_RE = re.compile(r"\b(?:dung ma|ap ma|nhap ma|xai ma|ap dung ma|dung code|ap code)\s+[a-z0-9]{4,}")
_PHONE_RE = re.compile(r"(?:\+?84|0)\d{9}\b")
_QTY_FOLLOWUP_RE = re.compile(r"\b(?:mua|lay)\s+\d+\b|\b\d+\s*(?:hop|goi|hu|mon|loc|tho|chen)\b|\bthi sao\b|\bmua nhieu\b|\btinh chung\b")
_PRODUCT_NOUN_RE = re.compile(
    r"\b(?:yen|rong nho|hop qua|qua bieu|che|tho|baby joy|thach|sua yen|tre em|be|loc|okinawa|khasea|khanest|dtnest|premium|chen)\b"
)
_MANY_RE = re.compile(r"\b(?:mua nhieu(?! lan)|mua nhiu|mua sl|so luong lon|mua si)\b")
_GIFT_ITEM_RE = re.compile(r"\btang\b.*\b(?:thiep|tui xach|tui giay|tui|giay goi|no)\b")
_UNTIL_RE = re.compile(r"\b(?:toi khi nao|den khi nao|bao gio het|toi ngay nao|den ngay nao|keo dai)\b")
_SHIP_RE = re.compile(r"\b(?:ship|phi giao|van chuyen|giao hang|phi ship)\b")
_UNKNOWN_CODE_RE = re.compile(r"\bma ([a-z]*\d[a-z0-9]{2,}|[a-z]{2,}\d+[a-z0-9]*)\b")


def _vnd(n: int) -> str:
    return f"{int(n):,}".replace(",", ".") + "đ"


def parse_money_vnd(norm: str) -> int | None:
    """Đọc mức tiền khách nói: 250k, 520 nghìn, 1tr2, 1 triệu, 600.000."""
    m = re.search(r"\b(\d+)\s*(?:tr|trieu|cu)\s*(\d)?\b", norm)
    if m:
        return int(m.group(1)) * 1_000_000 + (int(m.group(2)) * 100_000 if m.group(2) else 0)
    m = re.search(r"\b(\d+(?:[.,]\d)?)\s*(?:k|nghin|ngan)\b", norm)
    if m:
        return int(float(m.group(1).replace(",", ".")) * 1000)
    m = re.search(r"\b(\d{1,3}(?:[.,]\d{3})+|\d{6,8})\s*(?:d|dong|vnd)?\b", norm)
    if m:
        return int(re.sub(r"[.,]", "", m.group(1)))
    return None


def _is_voucher(p: dict[str, Any]) -> bool:
    return p.get("promo_type") == "VOUCHER" or bool(p.get("voucher_code"))


def _discount_text(p: dict[str, Any]) -> str:
    if p["discount_kind"] == "PERCENT":
        txt = f"giảm {p['discount_value']}%"
        if p.get("max_discount_vnd"):
            txt += f" (tối đa {_vnd(p['max_discount_vnd'])})"
        return txt
    if p["discount_kind"] == "FIXED_VND":
        return f"giảm {_vnd(p['discount_value'])}"
    return ""


def _discount_amount(p: dict[str, Any], subtotal: int) -> int:
    if p["discount_kind"] == "PERCENT":
        amt = subtotal * int(p["discount_value"]) // 100
        return min(amt, int(p["max_discount_vnd"])) if p.get("max_discount_vnd") else amt
    if p["discount_kind"] == "FIXED_VND":
        return int(p["discount_value"])
    return 0


def _short_summary(p: dict[str, Any]) -> str:
    s = str(p.get("public_summary") or p.get("title") or "").strip().rstrip(".")
    return s[:1].lower() + s[1:] if s[:4] in ("Mua ", "Giảm", "Đơn ") else s


def _scoped_promos_for(message: str, ctx: dict[str, Any], catalog: Any, live: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Ưu đãi theo sản phẩm khách đang hỏi (tin nhắn trước, rồi ngữ cảnh). Trả về (ưu đãi, sản phẩm)."""
    scoped = [p for p in live if p["scope_type"] != "ALL"]
    if not scoped:
        return [], []
    parts = [x for x in re.split(r"\b(?:hoac|hay la|va|voi|con)\b|,", normalize_vn(message)) if _PRODUCT_NOUN_RE.search(x)]
    if len(parts) >= 2:  # "mua 3 hộp quà yến hoặc 4 gói rong nho": ưu đãi của từng món
        got: list[dict[str, Any]] = []
        got_prods: list[dict[str, Any]] = []
        for part in parts:
            ps, pr = _scoped_promos_for(part, {}, catalog, live)
            got += [x for x in ps if x not in got]
            got_prods += [x for x in pr if x not in got_prods]
        if len(got) >= 2:
            return got, got_prods
    ranked: list[dict[str, Any]] = []
    if catalog is not None and _PRODUCT_NOUN_RE.search(normalize_vn(message)):
        try:
            ranked = list(catalog.search_products(message, limit=10).get("matched") or [])
        except Exception:
            ranked = []
    norm = normalize_vn(message)
    amount_hint = parse_money_vnd(norm)
    unit_m = re.search(r"\b\d+\s*(hu|hop|goi|loc|tho|chen)\b", norm)
    unit = unit_m.group(1) if unit_m else None
    best: list[tuple[int, dict[str, Any]]] = []
    for p in scoped:
        if p["promo_type"] == "PRODUCT_DISCOUNT" and amount_hint and catalog is not None:
            exact = next(
                (
                    prod
                    for code in p["target_codes"]
                    for prod in [catalog.get_by_code(code)]
                    if prod and int(prod.get("price_vnd") or 0) == amount_hint
                ),
                None,
            )
            if exact is not None:
                return [p], [exact]
        rank = next((i for i, prod in enumerate(ranked[:2]) if str(prod.get("product_code") or "").upper() in p["target_codes"]), None)
        if rank is None:
            # Cụm 2 từ khách nói trùng với mô tả ưu đãi (VD "che to yen", "yen tuoi")
            summ = normalize_vn(_short_summary(p))
            words = norm.split()
            if any(f"{a} {b}" in summ for a, b in zip(words, words[1:]) if a not in ("mua", "tu", "co", "giam") and (len(a) > 1 or (a.isdigit() and b in ("chen",))) and len(b) > 1):
                rank = 50
        if rank is not None and unit:
            stoks = set(re.findall(r"[a-z]+", normalize_vn(_short_summary(p)).split(" tang ")[0]))
            if unit not in stoks and stoks & {"hu", "hop", "goi", "loc", "tho", "chen"}:
                rank = None  # VD hỏi "10 hũ" nhưng ưu đãi chỉ cho "hộp quà"
        if rank is not None:
            best.append((rank, p))
    if best:
        best.sort(key=lambda x: x[0])
        top = best[0][0]
        chosen = [p for r, p in best if r == top][:2]
        prods = [prod for prod in ranked if any(str(prod.get("product_code") or "").upper() in p["target_codes"] for p in chosen)]
        return chosen, prods
    # Không nêu sản phẩm -> dùng sản phẩm khách vừa xem
    if not ranked:
        codes: list[str] = []
        for key in ("last_product_codes", "active_product_codes"):
            for c in ctx.get(key) or []:
                if c and str(c).upper() not in codes:
                    codes.append(str(c).upper())
        for c in codes[:6]:
            hit = [p for p in scoped if c in p["target_codes"]]
            if hit:
                prod = catalog.get_by_code(c) if catalog is not None else None
                return hit[:1], ([prod] if prod else [])
    return [], []


def _typed_voucher(message: str, live_all: list[dict[str, Any]]) -> dict[str, Any] | None:
    up = message.upper()
    for p in live_all:
        code = str(p.get("voucher_code") or "").upper()
        if code and re.search(rf"(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9])", up):
            return p
    return None


def match_promo_answer(
    message: str,
    catalog: Any,
    ctx: dict[str, Any],
    promotions: list[dict[str, Any]] | None,
) -> CuratedAnswer | None:
    if not message or not promotions:
        return None
    raw = normalize_vn(message)
    slang = normalize_messenger_slang(message)
    norm = f"{raw} | {slang}"
    if _ORDER_RE.search(raw) or _PHONE_RE.search(re.sub(r"[\s.]", "", message)):
        return None
    if _GIFT_ITEM_RE.search(raw) and not re.search(r"\bsot\b", raw):
        return CuratedAnswer(rule="promo_gift_item", reply=MISSING_DATA_REPLY, business_state="CONSULT_MISSING_FIELD", image_mode="none")
    if _SKIP_RE.search(raw) or (_SHIP_RE.search(raw) and not re.search(r"\b(?:ma|voucher|khuyen mai)\b", raw)):
        return None

    live_all = filter_live_promotions(promotions)
    typed = _typed_voucher(message, live_all)
    if typed is not None and _APPLY_CODE_RE.search(raw) and not re.search(r"\b(?:dung chung|cung luc|ket hop|bao nhieu|giam duoc|con bao|dieu kien|toi thieu)\b", raw):
        return None  # khách muốn áp mã: luồng đơn hàng ghi nhận mã như cũ
    amount = parse_money_vnd(raw)
    best_code = bool(_BEST_CODE_RE.search(norm)) and not re.search(r"\b(?:cơ|thế|vậy|nhưng|có|ừ|mà) mà\b", message.lower())  # "Thạch cơ mà" không phải xin mã
    is_promo = bool(_PROMO_RE.search(norm) or _STACK_RE.search(norm) or best_code or typed or "combo be khoe" in raw)
    if not is_promo and (_UNKNOWN_CODE_RE.search(raw) or re.search(r"(?<!sugar )\bfree (?:\d|mot|gift)", raw)):
        is_promo = True
    if not is_promo and _LOYAL_RE.search(raw) and re.search(r"\b(?:co gi|uu dai|giam|tang|duoc gi)\b", raw):
        is_promo = True
    if not is_promo and raw.strip(" ?!.") in ("giam", "giam gia", "km", "sale", "khuyen mai", "uu dai"):
        is_promo = True
    if not is_promo and amount and re.search(r"\bdon\b", raw) and len(raw.split()) <= 8:
        is_promo = True
    # Câu nối tiếp ngắn ngay sau một câu trả lời giảm giá ("vậy mua 5 hộp thì sao")
    if not is_promo and ctx.get("promo_followup") and len(raw.split()) <= 7 and (_QTY_FOLLOWUP_RE.search(raw) or amount):
        is_promo = True
    if not is_promo:
        return None
    if not live_all:
        return CuratedAnswer(rule="promo_none", reply="Dạ hiện shop chưa có chương trình giảm giá nào đang chạy ạ.", image_mode="none")

    live = [p for p in live_all if not _is_voucher(p)]
    order_promos = sorted([p for p in live if p["promo_type"] == "ORDER_THRESHOLD"], key=lambda p: p["min_subtotal_vnd"])

    def reply(text: str, rule: str, state: str = "CONSULTING", codes: list[str] | None = None) -> CuratedAnswer:
        return CuratedAnswer(rule=rule, reply=text, business_state=state, product_codes=codes or [], image_mode="none")

    # 2. Dùng chung nhiều ưu đãi: chưa có quy định công khai -> câu chuẩn
    if _STACK_RE.search(norm):
        return reply(MISSING_DATA_REPLY, "promo_stack", "CONSULT_MISSING_FIELD")

    # 1. Khách tự gõ mã -> giải thích đúng mã đó (khách đã biết mã)
    if typed is not None:
        ctx["pending_voucher_code"] = typed["voucher_code"].upper()
        min_sub = int(typed.get("min_subtotal_vnd") or 0)
        cond = f" cho đơn từ {_vnd(min_sub)}" if min_sub else ""
        if amount and amount >= min_sub:
            cut = _discount_amount(typed, amount)
            return reply(
                f"Dạ với đơn {_vnd(amount)}, mã anh/chị gửi {_discount_text(typed)}{cond}, được giảm {_vnd(cut)} còn {_vnd(amount - cut)} ạ.",
                "promo_typed_voucher",
            )
        return reply(
            f"Dạ mã anh/chị gửi dùng được ạ: {_discount_text(typed)}{cond}. Em sẽ áp mã khi lên đơn cho mình ạ.",
            "promo_typed_voucher",
        )

    unk = _UNKNOWN_CODE_RE.search(raw)
    unk_code = unk.group(1).upper() if unk else None
    if unk_code is None:
        m_up = re.search(
            r"\b(?:mã|ma|voucher|code)(?:\s+(?:giảm\s+giá|giam\s+gia|khuyến\s+mãi|khuyen\s+mai|ưu\s+đãi|uu\s+dai))?\s+([A-Z][A-Z0-9]{4,})\b",
            message,
        )
        if m_up:
            unk_code = m_up.group(1).upper()
    if unk_code and typed is None and not (catalog is not None and catalog.extract_explicit_codes(message)):
        return reply(f"Dạ mã {unk_code} hiện không có trên hệ thống ạ. Em sẽ áp ưu đãi tốt nhất cho mình khi lên đơn ạ.", "promo_unknown_code")
    if _UNTIL_RE.search(raw):
        return reply(MISSING_DATA_REPLY, "promo_until", "CONSULT_MISSING_FIELD")

    # 2B. Khách hỏi đích danh chương trình theo tên (ví dụ "Combo Bé Khỏe")
    if "combo be khoe" in raw:
        cb = next((p for p in live if "be khoe" in normalize_vn(str(p.get("title") or "") + " " + str(p.get("public_summary") or ""))), None)
        if cb:
            return reply(f"Dạ {_short_summary(cb)} ạ. Anh/chị muốn chọn món nào trong nhóm này ạ?", "promo_named_combo")

    # 3. Khách nói mức tiền đơn hàng (ưu tiên giảm giá sản phẩm riêng nếu khách đang hỏi 1 món thuộc PRODUCT_DISCOUNT như hộp chè 4 chén 480k)
    scoped_pre, _ = _scoped_promos_for(message, ctx, catalog, live) if _PRODUCT_NOUN_RE.search(raw) else ([], [])
    has_product_discount = any(p["promo_type"] == "PRODUCT_DISCOUNT" for p in scoped_pre)
    if amount and amount >= 100_000 and order_promos and not re.search(r"\bbot\b", raw) and not has_product_discount:
        # Khách đã nhập mã ở câu trước: tính luôn mã đó, cách cộng giống lúc lên đơn (không nhắc lại tên mã)
        kept = str(ctx.get("pending_voucher_code") or "").upper()
        voucher = next((p for p in live_all if kept and str(p.get("voucher_code") or "").upper() == kept), None)
        if voucher and amount >= int(voucher.get("min_subtotal_vnd") or 0):
            by_code = _discount_amount(voucher, amount)
            auto = max((_discount_amount(p, amount) for p in order_promos if amount >= p["min_subtotal_vnd"]), default=0)
            if voucher.get("stackable") and auto:
                return reply(
                    f"Dạ đơn {_vnd(amount)} được giảm {_vnd(by_code + auto)} ạ: {_vnd(by_code)} theo mã mình đã nhập và {_vnd(auto)} ưu đãi đơn hàng. Em sẽ áp khi lên đơn cho mình ạ.",
                    "promo_order_amount",
                )
            best_cut = max(by_code, auto)
            return reply(
                f"Dạ đơn {_vnd(amount)} được giảm {_vnd(best_cut)} ạ, còn {_vnd(amount - best_cut)}. "
                + ("Em sẽ áp mã mình đã nhập khi lên đơn ạ." if by_code >= auto else "Em áp ưu đãi lợi hơn mã mình đã nhập ạ."),
                "promo_order_amount",
            )
        if voucher:
            need = int(voucher["min_subtotal_vnd"]) - amount
            return reply(f"Dạ mã mình đã nhập dùng cho đơn từ {_vnd(voucher['min_subtotal_vnd'])} ạ, đơn {_vnd(amount)} cần thêm {_vnd(need)} nữa.", "promo_order_amount")
        ok = [p for p in order_promos if amount >= p["min_subtotal_vnd"]]
        if ok:
            best = max(ok, key=lambda p: _discount_amount(p, amount))
            amt = _discount_amount(best, amount)
            text = f"Dạ đơn {_vnd(amount)} được {_discount_text(best)}"
            text += f", tức giảm {_vnd(amt)} ạ." if best["discount_kind"] == "PERCENT" else " ạ."
            nxt = next((p for p in order_promos if p["min_subtotal_vnd"] > amount), None)
            if nxt and nxt["min_subtotal_vnd"] - amount <= 200_000:
                text += f" Thêm {_vnd(nxt['min_subtotal_vnd'] - amount)} nữa là được {_discount_text(nxt)} ạ."
        else:
            first = order_promos[0]
            text = (
                f"Dạ đơn từ {_vnd(first['min_subtotal_vnd'])} được {_discount_text(first)} ạ, "
                f"đơn {_vnd(amount)} cần thêm {_vnd(first['min_subtotal_vnd'] - amount)} nữa."
            )
        text += " Em sẽ áp ưu đãi tốt nhất khi lên đơn cho mình ạ."
        return reply(text, "promo_order_amount")

    # 4. Hỏi xin mã / mã nào lợi nhất: không tiết lộ mã
    if _BEST_CODE_RE.search(norm) and not re.search(r"\b(?:cơ|thế|vậy|nhưng|có) mà\b", message.lower()) or re.search(r"\b(?:voucher|coupon|code giam|ma giam|ma uu dai|ma khuyen mai)\b", norm):
        if re.search(r"\b(?:chuong trinh|khuyen mai|uu dai)\b", raw) and not _PRODUCT_NOUN_RE.search(raw) and not _LOYAL_RE.search(raw) and not _MANY_RE.search(raw):
            order_line = (
                ["- " + "; ".join(f"Đơn từ {_vnd(p['min_subtotal_vnd'])} {_discount_text(p)}" for p in order_promos)]
                if order_promos
                else []
            )
            other_lines = [
                f"- {str(p.get('public_summary') or p.get('title') or '').strip().rstrip('.')}"
                for p in live
                if p["promo_type"] != "ORDER_THRESHOLD"
            ]
            lines = order_line + other_lines
            if lines:
                text = (
                    "Dạ shop đang có các ưu đãi sau (em áp mức tốt nhất khi lên đơn ạ):\n"
                    + "\n".join(lines)
                )
                return reply(text, "promo_code_hidden")
        text = "Dạ bên em không gửi mã giảm giá/voucher qua chat, nhưng shop có ưu đãi theo đơn hàng, em sẽ áp ưu đãi tốt nhất cho mình khi lên đơn ạ."
        if order_promos:
            text += " Ví dụ " + ", ".join(f"đơn từ {_vnd(p['min_subtotal_vnd'])} {_discount_text(p)}" for p in order_promos[:2]) + " ạ."
        return reply(text, "promo_code_hidden")

    # 5. Tổng sau giảm: cần sản phẩm và số lượng (nhưng nếu đã khớp ưu đãi riêng theo sản phẩm như giảm 5% thì tính luôn)
    if _TOTAL_AFTER_RE.search(norm) and not has_product_discount:
        return reply("Dạ anh/chị chọn sản phẩm và số lượng, em lên đơn và báo tổng tiền sau giảm chính xác ạ.", "promo_total_after")

    # 6. Ưu đãi theo sản phẩm khách hỏi (hoặc đang xem)
    tiers = ", ".join(f"{'đơn ' if i == 0 else ''}từ {_vnd(p['min_subtotal_vnd'])} {_discount_text(p)}" for i, p in enumerate(order_promos[:2]))
    if tiers and re.search(r"\bmua (?:nhieu|nhiu)\b", raw) and not _PRODUCT_NOUN_RE.search(raw) and len(raw.split()) <= 10:
        return reply(f"Dạ có ạ, {tiers}.", "promo_tiers")
    scoped, prods = _scoped_promos_for(message, ctx, catalog, live)
    bulk = [p for p in live if p["promo_type"] == "BULK_QTY"]
    focus = str(ctx.get("talk_focus") or "").upper()
    seen = catalog.get_by_code(focus) if focus and catalog is not None else None
    if seen and not _PRODUCT_NOUN_RE.search(raw) and not _LOYAL_RE.search(raw) and not any(focus in p["target_codes"] for p in live if p["scope_type"] != "ALL"):
        return reply(
            f"Dạ {seen['product_name']} hiện chưa có chương trình khuyến mãi riêng ạ." + (f" Đơn từ {_vnd(order_promos[0]['min_subtotal_vnd'])} thì được {_discount_text(order_promos[0])}." if order_promos else ""),
            "promo_product_none", codes=[focus],
        )
    if scoped and _MANY_RE.search(raw) and not any(p["promo_type"] == "BULK_QTY" for p in scoped):
        scoped = []
    if scoped:
        lines = []
        for p in scoped:
            line = _short_summary(p)
            if p["promo_type"] == "PRODUCT_DISCOUNT" and len(prods) >= 1 and int(prods[0].get("price_vnd") or 0) > 0:
                price = int(prods[0]["price_vnd"])
                if str(prods[0].get("product_code") or "").upper() in p["target_codes"]:
                    off = _discount_amount(p, price)
                    best_ord = max((op for op in order_promos if price >= op["min_subtotal_vnd"]), key=lambda op: _discount_amount(op, price), default=None)
                    ord_off = _discount_amount(best_ord, price) if best_ord else 0
                    if best_ord and ord_off > off:
                        line = (
                            f"{prods[0]['product_name']} ({_vnd(price)}) được {_discount_text(p)} còn {_vnd(price - off)}; "
                            f"ngoài ra đơn từ {_vnd(best_ord['min_subtotal_vnd'])} {_discount_text(best_ord)}, "
                            f"giảm {_vnd(ord_off)} còn {_vnd(price - ord_off)} (áp mức lợi hơn, không cộng dồn)"
                        )
                    else:
                        line = f"{prods[0]['product_name']} ({_vnd(price)}) được {_discount_text(p)}, còn {_vnd(price - off)}"
            lines.append(line)
        ask = "Anh/chị lấy mấy ạ?" if any(p["promo_type"] == "PRODUCT_DISCOUNT" for p in scoped) else "Anh/chị chọn loại nào để em lên đơn ạ?"
        codes = [str(prods[0].get("product_code"))] if prods else []
        img_mode = "products" if (codes and any(p["promo_type"] == "PRODUCT_DISCOUNT" for p in scoped)) else "none"
        return CuratedAnswer(rule="promo_product", reply="Dạ " + "; ".join(lines) + " ạ. " + ask, product_codes=codes, image_mode=img_mode)

    if _LOYAL_RE.search(raw) or re.search(r"\bkhach quen\b|\bnhieu lan\b", raw):
        parts0 = [f"đơn từ {_vnd(p['min_subtotal_vnd'])} {_discount_text(p)}" for p in order_promos[:2]]
        return reply("Dạ ưu đãi áp dụng cho mọi khách ạ: " + ", ".join(parts0) + ". Anh/chị định mua sản phẩm nào để em báo ưu đãi hợp nhất ạ?", "promo_loyal")

    # 7. Mua nhiều / tặng gì nhưng chưa rõ sản phẩm -> nêu ưu đãi theo số lượng, ngắn
    if bulk and (_MANY_RE.search(raw) or re.search(r"\b(?:tang|hop|goi|hu|mon)\b", raw)):
        items = "; ".join(_short_summary(p) for p in bulk[:3])
        return reply(f"Dạ tùy dòng ạ: {items}. Anh/chị định mua dòng nào ạ?", "promo_bulk")

    # 8. Khách cũ / khách mới hoặc hỏi chung "có giảm giá không"
    parts = [f"đơn từ {_vnd(p['min_subtotal_vnd'])} {_discount_text(p)}" for p in order_promos[:2]]
    text = "Dạ shop đang có ưu đãi theo đơn: " + ", ".join(parts) + " ạ." if parts else "Dạ shop đang có ưu đãi theo từng dòng sản phẩm ạ."
    if _LOYAL_RE.search(raw):
        text = "Dạ ưu đãi áp dụng cho mọi khách ạ: " + (", ".join(parts) + "." if parts else "")
    if bulk:
        text += " Mua nhiều theo dòng còn được giảm hoặc tặng thêm. Anh/chị định mua sản phẩm nào để em báo ưu đãi hợp nhất ạ?"
    return reply(text.strip(), "promo_general")
