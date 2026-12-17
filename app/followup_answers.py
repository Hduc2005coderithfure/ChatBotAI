"""Hiểu câu nối tiếp ngắn của khách dựa trên sản phẩm đang tư vấn trong phiên.

Ví dụ: "còn loại nào khác không", "tất cả đi", "sản phẩm đâu", "có loại hộp nào",
"thông tin sản phẩm này", "tôi một lốc đi". Các câu này không có tên sản phẩm nên
phải dựa vào ngữ cảnh (last_product_codes / active_product_codes / shown_codes).

Chỉ dùng dữ liệu trong danh mục. Câu trả lời ngắn, không ghi "còn hàng".
"""

from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import CatalogStore, normalize_vn
from app.curated_answers import CuratedAnswer, _has, fmt_vnd, parse_budget

# Nhóm sản phẩm theo đối tượng và quy cách, theo thứ tự hiển thị.
PRODUCT_GROUPS: dict[str, list[str]] = {
    "kids_single": ["KN-YKT70", "KN-YKC70", "DT-YK70", "DT-STK70", "BJVD"],
    "kids_multi": ["KN-YKT70L6", "KN-YKC70L6", "DT-YK70C", "DT-YK70L6", "DT-YK70HQ", "DT-STK70C4"],
    "adult_single": ["KN-YDP70", "DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70"],
    "adult_gift": ["KN-YDP70HQ", "DT-YDP70HQ", "DT-YKD70HQ", "DT-YTV70HQ", "DT-YDT70HQ"],
    "adult_multi": ["KN-YDP70L6", "DT-YDP70C", "DT-YDP70L6", "DT-YTV70L6", "DT-YDT70L6"],
    "che": ["CYRN", "CYNV", "CYH2", "CYH4", "HCYTT"],
    "rong_nho": ["DT-RT100", "KS-RN100", "DT-RH100", "DT-RH240"],
    "thach": ["TTRN", "TTRN500", "TTRN1000", "TM4V"],
    "tho": ["DT-YT800"],
}

GROUP_LABELS = {
    "kids_single": "yến trẻ em",
    "kids_multi": "yến trẻ em loại nhiều hũ",
    "adult_single": "yến chưng hũ 70ml",
    "adult_gift": "hộp quà yến 6 hũ",
    "adult_multi": "lốc, khay yến 6 hũ",
    "che": "chè tổ yến",
    "rong_nho": "rong nho tách nước",
    "thach": "thạch rong nho",
    "tho": "yến tươi thố",
}

# Nhóm gần nhất để gợi tiếp khi nhóm hiện tại đã giới thiệu hết
_NEXT_GROUP = {
    "kids_single": "kids_multi",
    "kids_multi": "kids_single",
    "adult_single": "adult_gift",
    "adult_gift": "che",
    "adult_multi": "adult_gift",
    "che": "adult_gift",
    "rong_nho": "thach",
    "thach": "rong_nho",
    "tho": "adult_gift",
}

# Đối tượng (gom nhóm) dùng cho câu hỏi về quy cách
AUDIENCES = {
    "kids": ["kids_single", "kids_multi"],
    "adult": ["adult_single", "adult_multi", "adult_gift", "tho"],
    "sea": ["rong_nho", "thach"],
    "che": ["che"],
}

_VARIANT_SUFFIXES = ("L6", "HQ", "C", "C4")

_NUM_WORDS = {"mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6}


def group_of(code: str) -> str | None:
    for g, codes in PRODUCT_GROUPS.items():
        if code in codes:
            return g
    return None


def audience_of(group: str | None) -> str | None:
    for a, groups in AUDIENCES.items():
        if group in groups:
            return a
    return None


def family_base(code: str, catalog: CatalogStore) -> str:
    for suf in sorted(_VARIANT_SUFFIXES, key=len, reverse=True):
        if code.endswith(suf):
            base = code[: -len(suf)]
            if catalog.get_by_code(base):
                return base
    return code


def family_variants(code: str, catalog: CatalogStore) -> list[str]:
    base = family_base(code, catalog)
    out = []
    for p in catalog.products:
        c = p["product_code"]
        if c == base or (c.startswith(base) and c[len(base):] in _VARIANT_SUFFIXES):
            out.append(c)
    return out


def short_name(p: dict[str, Any]) -> str:
    return p["product_name"].replace(" - ", " ")


def _line(p: dict[str, Any]) -> str:
    return f"- {short_name(p)}: {fmt_vnd(p['price_vnd'])}"


def _stocked(catalog: CatalogStore, codes: list[str]) -> list[dict[str, Any]]:
    out = []
    for c in codes:
        p = catalog.get_by_code(c)
        if p and p.get("in_stock"):
            out.append(p)
    return out


def context_codes(ctx: dict[str, Any]) -> list[str]:
    """Mã sản phẩm khách vừa xem, mới nhất trước."""
    seen: list[str] = []
    for key in ("last_product_codes", "active_product_codes", "shown_codes"):
        for c in ctx.get(key) or []:
            if c and c not in seen:
                seen.append(str(c))
    return seen


def context_group(ctx: dict[str, Any]) -> str | None:
    for c in context_codes(ctx):
        g = group_of(c)
        if g:
            return g
    return None


def _unit_matches(p: dict[str, Any], unit: str) -> bool:
    u = normalize_vn(p["unit"])
    if unit == "hop qua":
        return u.startswith("hop qua") or u.startswith("hop premium")
    if unit == "hu":
        return u.startswith("hu")
    return u.startswith(unit)


def _ask_unit(n: str) -> str | None:
    for key, unit in (
        ("hop qua", "hop qua"), ("loc", "loc"), ("khay", "khay"), ("tui", "tui"),
        ("hu le", "hu"), ("hu", "hu"), ("goi", "goi"), ("chen", "chen"), ("hop", "hop"),
    ):
        if _has(n, key):
            return unit
    return None


_UNIT_LABEL = {
    "hop qua": "hộp quà", "loc": "lốc", "khay": "khay", "tui": "túi", "hu": "hũ lẻ",
    "goi": "gói", "chen": "chén", "hop": "hộp",
}

_MORE_PHRASES = (
    "con san pham nao khac", "con loai nao khac", "con mau nao khac", "con mon nao khac",
    "co loai nao khac", "co san pham nao khac", "co mau nao khac", "loai nao khac",
    "san pham nao khac", "mau nao khac", "con gi khac", "con loai nao nua", "con san pham nao nua",
    "con nua khong", "con nua ko", "khac nua khong", "khac tuong tu",
)

_ALL_PHRASES = (
    "tham khao them", "xem them", "tat ca", "san pham dau", "dau roi", "gom nhung loai nao",
    "co nhung loai nao", "nhung loai nao", "xem het", "liet ke",
)

_DETAIL_PHRASES = (
    "san pham nay", "loai nay", "mau nay", "hop nay", "hu nay", "chi tiet san pham", "thong tin san pham",
    "thong tin them", "them thong tin", "chi tiet hon",
)

_DETAIL_BLOCKERS = (
    "duoc khong", "co duoc", "bao lau", "bao quan", "may tuoi", "tuoi", "bau", "thai", "benh",
    "tieu duong", "ship", "giao", "huy", "doi tra", "het han", "hsd", "nsx", "chua", "loi",
    "duoc", "thang", "uong duoc", "an duoc", "dung duoc",
)

_AFFIRM = {"co", "co a", "co em", "co nhe", "ok", "oke", "uh", "u", "vang", "vang a", "duoc", "xem", "xem di", "co xem"}


def _list_answer(rule: str, head: str, prods: list[dict[str, Any]], tail: str = "") -> CuratedAnswer:
    body = "\n".join(_line(p) for p in prods)
    reply = f"{head}\n{body}" + (f"\n{tail}" if tail else "")
    return CuratedAnswer(rule, reply, product_codes=[p["product_code"] for p in prods])


def _more(ctx: dict[str, Any], catalog: CatalogStore, show_all: bool) -> CuratedAnswer | None:
    g = context_group(ctx)
    if g is None:
        return None
    shown = set(context_codes(ctx))
    group_items = _stocked(catalog, PRODUCT_GROUPS[g])
    if show_all:
        prods = group_items[:6]
        return _list_answer("followup_all", f"Dạ, {GROUP_LABELS[g]} bên em có:", prods)
    prods = [p for p in group_items if p["product_code"] not in shown]
    if len(prods) < 3:
        nxt = _NEXT_GROUP.get(g)
        if nxt:
            extra = [p for p in _stocked(catalog, PRODUCT_GROUPS[nxt]) if p["product_code"] not in shown]
            prods += extra[: 3 - len(prods)] if prods else extra[:3]
    if not prods:
        return None
    return _list_answer("followup_more", "Dạ, bên em còn có:", prods[:5], "Anh/chị muốn xem loại nào ạ?")


def _format(n: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    unit = _ask_unit(n)
    if unit is None or re.search(r"\d", n):
        return None
    if _has(n, "rong nho", "rong", "thach", "che", "yen", "sua yen", "baby joy", "nua", "le", "tach le", "gia", "bao nhieu"):
        return None  # câu nêu dòng/ý khác (nửa hộp, giá...): để luồng chính xử lý
    if not _has(n, "loai", "co", "thi sao", "nao", "khong", "ko", "xem", "con"):
        return None
    codes = context_codes(ctx)
    if not codes:
        return None
    # 1) cùng dòng sản phẩm đang xem
    fam = family_variants(codes[0], catalog)
    prods = [p for p in _stocked(catalog, fam) if _unit_matches(p, unit)]
    # 2) cùng đối tượng (trẻ em / người lớn / rong nho, thạch / chè)
    aud = audience_of(group_of(codes[0]))
    if not prods and aud:
        pool = [c for g in AUDIENCES[aud] for c in PRODUCT_GROUPS[g]]
        prods = [p for p in _stocked(catalog, pool) if _unit_matches(p, unit)]
    label = _UNIT_LABEL[unit]
    if not prods:
        what = GROUP_LABELS.get(group_of(codes[0]) or "", "dòng này")
        return CuratedAnswer("followup_format", f"Dạ, {what} bên em chưa có loại {label} ạ.", image_mode="none")
    if len(prods) == 1:
        p = prods[0]
        return CuratedAnswer(
            "followup_format",
            f"Dạ, có {short_name(p)}, giá {fmt_vnd(p['price_vnd'])} ạ.",
            product_codes=[p["product_code"]],
        )
    return _list_answer("followup_format", f"Dạ, loại {label} có:", prods[:5])


def _detail(ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    codes = context_codes(ctx)
    if not codes:
        return None
    p = catalog.get_by_code(codes[0])
    if not p:
        return None
    parts = [f"Dạ, {short_name(p)} giá {fmt_vnd(p['price_vnd'])} ({p['unit']})."]
    ing = (p.get("ingredients") or "").strip()
    if ing:
        parts.append(f"Thành phần: {ing}.")
    use = (p.get("usage_guide") or "").strip()
    if use:
        parts.append(f"Cách dùng: {use[0].lower() + use[1:]}.")
    if not p.get("in_stock"):
        parts.append("Sản phẩm này hiện tạm hết hàng ạ.")
    reply = " ".join(parts).replace("..", ".")
    return CuratedAnswer("followup_detail", reply, product_codes=[p["product_code"]])


def _both(ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """"Cả 2": liệt kê các nhóm sản phẩm khách vừa xem."""
    groups: list[str] = []
    for c in context_codes(ctx):
        g = group_of(c)
        if g and g not in groups:
            groups.append(g)
    if len(groups) < 2:
        return _more(ctx, catalog, show_all=True)
    prods: list[dict[str, Any]] = []
    for g in groups[:2]:
        prods += _stocked(catalog, PRODUCT_GROUPS[g])[:3]
    return _list_answer("followup_both", "Dạ, cả hai loại bên em có:", prods)


def _audience_followup(n: str, ctx: dict[str, Any], message: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"yến cho bé thì sao" sau khi khách đã nêu ngân sách: lọc theo ngân sách đã nêu."""
    msg_low, msg_high = parse_budget(message)
    if msg_low is not None or msg_high is not None:
        if _has(n, "be", "tre em", "cho con", "ong ba", "nguoi gia", "bo me", "rong nho", "thach", "che", "an chay", "qua", "bieu"):
            return None  # câu mới nêu rõ đối tượng/dòng + ngân sách: để luật câu hỏi đầy đủ xử lý
        low, high = msg_low, msg_high  # "có loại nào dưới 100.000đ": lọc theo dòng đang xem
    else:
        if not _has(n, "thi sao", "thi sap", "the nao", "co khong", "co ko"):
            return None
        budget = ctx.get("budget_range") or []
        if len(budget) != 2 or (budget[0] is None and budget[1] is None):
            return None
        low, high = budget
    aud = audience_of(context_group(ctx))
    if _has(n, "be", "tre em", "cho con"):
        groups = AUDIENCES["kids"]
    elif _has(n, "ong ba", "nguoi gia", "bo me"):
        groups = ["adult_gift", "adult_multi", "adult_single"]
    elif _has(n, "rong nho"):
        groups = ["rong_nho"]
    elif _has(n, "thach"):
        groups = ["thach"]
    elif _has(n, "che"):
        groups = ["che"]
    elif msg_low is not None or msg_high is not None:
        if aud is None or not _has(n, "loai nao", "san pham nao", "mon nao", "co gi", "co loai"):
            return None
        groups = AUDIENCES[aud]
    else:
        return None
    pool = _stocked(catalog, [c for g in groups for c in PRODUCT_GROUPS[g]])
    prods = [
        p for p in pool
        if (low is None or p["price_vnd"] >= low) and (high is None or p["price_vnd"] <= high)
    ]
    if not prods:
        return None
    prods.sort(key=lambda p: p["price_vnd"])
    return _list_answer("followup_budget", "Dạ, trong tầm giá anh/chị nêu có:", prods[:5])


def match_followup(
    message: str,
    catalog: CatalogStore,
    ctx: dict[str, Any],
    last_bot_reply: str = "",
) -> CuratedAnswer | None:
    if not message or "[TEST_" in message or catalog.extract_explicit_codes(message):
        return None
    if not context_codes(ctx):
        return None
    n = f" {normalize_vn(message)} "
    words = n.split()
    if len(words) > 12:
        return None
    if " ".join(words) in ("ca 2", "ca hai", "ca 2 loai", "ca hai loai", "ca 2 a", "ca hai a"):
        return _both(ctx, catalog)
    if _has(n, *_MORE_PHRASES):
        return _more(ctx, catalog, show_all=False)
    if _has(n, *_ALL_PHRASES) and len(words) <= 8:
        return _more(ctx, catalog, show_all=True)
    if " ".join(words) in _AFFIRM and last_bot_reply:
        tail = normalize_vn(last_bot_reply.strip().splitlines()[-1] if last_bot_reply.strip() else "")
        if any(k in f" {tail} " for k in (" xem ", " goi y ", " gioi thieu ", " tham khao ")) and "?" in last_bot_reply:
            return _more(ctx, catalog, show_all=True)
        return None
    if _has(n, *_DETAIL_PHRASES) and not _has(n, *_DETAIL_BLOCKERS):
        return _detail(ctx, catalog)
    if len(words) <= 7:
        ans = _format(n, ctx, catalog)
        if ans is not None:
            return ans
    return _audience_followup(n, ctx, message, catalog)


_ORDER_RE = re.compile(
    r"^(?:(?:cho|toi|minh|em|anh|chi|vay|thi|ok|oke|chot)\s+)*"
    r"(?:(lay|dat|mua|chot|lay cho|dat cho)\s+)?"
    r"(\d{1,2}|mot|hai|ba|bon|nam|sau)\s+(loc|hop qua|hop|khay|hu|chen|goi|tui)"
    r"((?:\s+(?:di|nhe|nha|a|em|nhe em|cho toi|cho minh|luon|vay))*)\s*$"
)


def resolve_order_unit(message: str, catalog: CatalogStore, ctx: dict[str, Any]) -> str | None:
    """"tôi một lốc đi" -> "lấy 1 lốc <mã>" theo dòng sản phẩm đang xem; None nếu không chắc."""
    if not message or catalog.extract_explicit_codes(message):
        return None
    codes = context_codes(ctx)
    if not codes:
        return None
    n = normalize_vn(message).strip(" .!?")
    m = _ORDER_RE.match(n)
    if not m:
        return None
    verb, qty_raw, unit, tail = m.group(1), m.group(2), m.group(3), m.group(4) or ""
    if unit not in ("loc", "khay", "hop qua"):
        return None  # "hộp", "hũ" để luồng đặt hàng hiểu theo sản phẩm đang xem như cũ
    if not verb and not re.search(r"\b(di|nhe|nha|luon)\b", tail):
        return None
    qty = int(qty_raw) if qty_raw.isdigit() else _NUM_WORDS.get(qty_raw)
    if not qty:
        return None
    fam = _stocked(catalog, family_variants(codes[0], catalog))
    match = [p for p in fam if _unit_matches(p, unit)]
    if len(match) != 1:
        return None
    code = match[0]["product_code"]
    unit_word = {"loc": "lốc", "hop qua": "hộp quà", "hop": "hộp", "khay": "khay", "hu": "hũ",
                 "chen": "chén", "goi": "gói", "tui": "túi"}[unit]
    return f"lấy {qty} {unit_word} {code}"


def remember_budget(ctx: dict[str, Any], message: str) -> None:
    low, high = parse_budget(message)
    if low is not None or high is not None:
        ctx["budget_range"] = [low, high]
