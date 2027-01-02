"""Hiểu câu nối tiếp ngắn của khách dựa trên sản phẩm đang tư vấn trong phiên.

Ví dụ: "còn loại nào khác không", "tất cả đi", "sản phẩm đâu", "có loại hộp nào",
"thông tin sản phẩm này", "tôi một lốc đi". Các câu này không có tên sản phẩm nên
phải dựa vào ngữ cảnh (last_product_codes / active_product_codes / shown_codes).

Chỉ dùng dữ liệu trong danh mục. Câu trả lời ngắn, không ghi "còn hàng".
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from app.catalog_lookup import CatalogStore, find_place, normalize_vn, product_flavor_reply, spell_money
from app.curated_answers import CuratedAnswer, _has, _r_rong_nho_prep, fmt_vnd, parse_budget

# Nhóm sản phẩm theo đối tượng và quy cách, theo thứ tự hiển thị.
PRODUCT_GROUPS: dict[str, list[str]] = {
    "baby_joy": ["BJVD", "BJVDL", "BJVX", "BJVV", "BJVVQ", "BJH15"],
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
    "baby_joy": "nước trái cây yến sào Baby Joy",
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
    "baby_joy": "kids_single",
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
    "kids": ["kids_single", "kids_multi", "baby_joy"],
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
    if unit == "6 hu":
        return "6 hu" in u
    if unit == "4 hu":
        return "4 hu" in u
    if unit == "hop qua":
        return u.startswith("hop qua") or u.startswith("hop premium")
    if unit == "hu":
        return u.startswith("hu")
    return u.startswith(unit)


def _ask_unit(n: str) -> str | None:
    for key, unit in (
        ("hop qua", "hop qua"), ("loc", "loc"), ("khay", "khay"), ("tui", "tui"),
        ("6 hu", "6 hu"), ("hu 6 hop", "6 hu"), ("hop 6 hu", "6 hu"), ("4 hu", "4 hu"),
        ("hu le", "hu"), ("hu", "hu"), ("goi", "goi"), ("chen", "chen"), ("hop", "hop"),
    ):
        if _has(n, key):
            return unit
    return None


_UNIT_LABEL = {
    "6 hu": "quy cách 6 hũ", "4 hu": "khay 4 hũ",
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


_BRAND_NAMES = {"khanest": "KhaNest", "dtnest": "DTNest"}


def match_elder_consultation(message: str, catalog: CatalogStore, ctx: dict[str, Any]) -> CuratedAnswer | None:
    """Tư vấn ông bà và câu nối tiếp: giữ nhu cầu do khách nêu, không đánh giá công dụng y tế."""
    from app.catalog_lookup import extract_needs_from_message, is_medical_treatment_query

    if is_medical_treatment_query(message):
        return None
    n = normalize_vn(message)
    before = ctx.get("known_needs") or {}
    needs = extract_needs_from_message(message, before)
    elder = needs.get("recipient") in ("ong_ba", "cha_me")
    explicit_elder = bool(re.search(r"\b(?:ong ba|cha me|bo me|ba me|nguoi gia|nguoi lon tuoi|cao tuoi)\b", n))
    superlative = bool(re.search(r"\b(?:bo nhat|bo duong nhat|tot nhat|nhieu duong chat nhat|boi bo nhat|dinh duong nhat)\b", n))
    if not elder:
        return None
    if re.search(r"\b(?:lay|dat|mua|chot|them)(?:\s+\w+){0,5}\s+\d+\b", n) or re.search(r"(?<!\d)(?:0|\+?84)\d{9}(?!\d)", re.sub(r"[ .-]", "", message)):
        return None
    # Yêu cầu cụ thể chuyển sang món khác được luồng tra cứu xử lý, không giữ cứng dòng yến.
    if re.search(r"\b(?:rong nho|thach|baby joy|sua yen|tre em|cho be)\b", n):
        return None
    if needs.get("dietary") in ("an_chay", "eat_clean") or needs.get("purpose") == "tham_benh":
        return None

    more = bool(re.fullmatch(
        r"(?:(?:cho minh|cho toi|cho em|tui muon) )?(?:(?:con|co|xem|goi y|tham khao) )?"
        r"(?:(?:loai|san pham|mon|dong|mau) )?(?:(?:nao|gi) )?(?:khac|nua|them|re hon)"
        r"(?: (?:nua|khong|khon|ko|k|hong|a|di|nhe|vay))*", n
    )) or bool(re.search(r"\b(?:con (?:loai|mon|san pham|dong) nao khac|con gi khac|xem them|tham khao them)\b", n))
    correction = explicit_elder and bool(re.search(r"\b(?:dang hoi|dang can|dang tim|hoi cho|noi cho)\b", n))
    current = ctx.get("active_product_codes") or []
    if more and not explicit_elder and current and all(group_of(c) in ("rong_nho", "thach", "baby_joy", "kids_single", "kids_multi") for c in current):
        return None
    intro = explicit_elder and bool(re.search(r"\b(?:co (?:san pham|loai|mon|dong|gi)|goi y|tu van)\b", n))
    # "Ông bà uống ngọt được" / "không kiêng ngọt": gợi ý dòng có đường phèn, bỏ dòng không đường.
    sweet_ok = bool(re.search(r"\b(?:uong|an|dung) (?:do )?ngot (?:duoc|binh thuong)\b|\bkhong (?:can )?kieng (?:ngot|duong)\b", n))
    # "Đặt (thêm) cho ông bà" chưa nêu món: tư vấn món cho ông bà, không cộng thêm món đang có trong giỏ.
    order_for = explicit_elder and bool(re.search(r"\b(?:dat|mua|lay)(?: them)? (?:cho|bieu|tang) (?:ong ba|cha me|bo me|ba me)\b", n)) and (
        bool(re.search(r"\b(?:them|nua)\b", n)) or not context_codes(ctx))
    # Các câu đa điều kiện / tên SKU cụ thể vẫn do luồng hiện có xử lý; câu hỏi nối sau bám nhu cầu.
    if not (more or correction or superlative or sweet_ok or (order_for and not catalog.extract_explicit_codes(message)) or (
        intro and not catalog.extract_explicit_codes(message)
        and not re.search(r"\b(?:dong trung|duong phen|tu vi|isomalt|khong duong|kieng|bieu|tang|hop qua|gia bao nhieu)\b", n)
        and parse_budget(message) == (None, None)
    )):
        return None

    # Chỉ chọn yến chưng cho người lớn, không tự đưa rong nho/thạch/yến trẻ em vào nhóm bồi bổ.
    priority = [
        "DT-YDT70", "DT-YKD70", "DT-YTV70", "DT-YDP70", "KN-YDP70",
        "DT-YDT70HQ", "DT-YKD70HQ", "DT-YTV70HQ", "DT-YDP70HQ", "KN-YDP70HQ",
        "DT-YDT70L6", "DT-YTV70L6", "DT-YDP70L6", "KN-YDP70L6", "DT-YDP70C",
    ]
    low, high = needs.get("budget_min"), needs.get("budget_max")
    gift = needs.get("purpose") == "bieu_tang"
    sugar = needs.get("dietary") == "khong_duong"
    pool = [p for p in _stocked(catalog, priority)
            if (low is None or p["price_vnd"] >= low)
            and (high is None or p["price_vnd"] <= high)
            and (not gift or normalize_vn(p["unit"]).startswith("hop qua"))
            and (not sugar or p["product_code"] in ("DT-YKD70", "DT-YKD70HQ"))]
    if sweet_ok:
        pool = [p for p in pool if p["product_code"] not in ("DT-YKD70", "DT-YKD70HQ")]

    scope = [needs.get("recipient"), needs.get("purpose"), needs.get("dietary"), low, high]
    if scope != ctx.get("elder_browse_scope"):
        ctx["elder_browse_seen"] = []
    ctx["elder_browse_scope"] = scope
    # Chỉ giữ những SKU đã gợi ở chính mạch tư vấn, kể cả lượt n8n/Gemini trước.
    seen = set(ctx.get("elder_browse_seen") or [])
    if more or correction:
        seen.update(context_codes(ctx))
        seen.update(ctx.get("browse_seen") or [])
    ctx["known_needs"] = needs

    if superlative:
        # Không đồng nhất tỷ lệ tổ yến với hiệu quả sức khỏe. Số % đọc trực tiếp thành phần.
        code = "DT-YKD70HQ" if gift else "DT-YKD70"
        if not sugar:
            code = "DT-YDT70HQ" if gift else "DT-YDT70"
        chosen = next((p for p in pool if p["product_code"] == code), None)
        if chosen is None:
            chosen = next(iter(pool), None)
        if not chosen:
            return CuratedAnswer("elder_best", "Dạ em không thể khẳng định loại nào bổ nhất. Hiện chưa có lựa chọn khớp điều kiện anh/chị nêu. Anh/chị muốn điều chỉnh ngân sách không ạ?", image_mode="none")
        ingredient = chosen.get("ingredients") or ""
        pct = re.search(r"(?:tổ yến|sợi yến)[^,;()]*\(\s*(\d+(?:[.,]\d+)?)\s*%\s*\)", ingredient, re.IGNORECASE)
        fact = f"Tỷ lệ tổ yến công bố: {pct.group(1)}%. " if pct else ""
        if chosen["product_code"].startswith("DT-YDT"):
            fact += "Có đông trùng hạ thảo và đường phèn. "
        if sugar:
            fact += "Dòng không đường kính dùng Isomalt. "
        price = f"{fmt_vnd(chosen['price_vnd'])}/{chosen['unit']}"
        tail = "Ông bà có cần kiêng ngọt không ạ?" if not sugar and needs.get("dietary") is None else "Anh/chị muốn xem thêm thành phần hoặc quy cách nào ạ?"
        reply = (f"Dạ chưa có căn cứ khẳng định loại nào bổ nhất cho mọi người lớn tuổi. "
                 f"Em gợi ý {chosen['product_name']}: {price}. {fact}{tail}")
        ctx["elder_browse_seen"] = sorted(seen | {chosen["product_code"]})
        return CuratedAnswer("elder_best", reply, product_codes=[chosen["product_code"]])

    # Câu “rẻ hơn” vẫn giữ đối tượng, quy cách và ngưỡng giá cũ.
    if "re hon" in n:
        prior = [catalog.get_by_code(c) for c in ctx.get("active_product_codes") or []]
        prices = [p["price_vnd"] for p in prior if p]
        if prices:
            pool = [p for p in pool if p["price_vnd"] < min(prices)]
    picks = [p for p in pool if p["product_code"] not in seen][:3]
    if not picks and "re hon" in n:
        # Khách hỏi loại rẻ hơn: tìm trong cùng nhóm hàng, kể cả quy cách khác, dù đã giới thiệu
        prior_now = [catalog.get_by_code(c) for c in ctx.get("active_product_codes") or []]
        prior_now = [x for x in prior_now if x] or list(pool)
        if prior_now:
            floor = min(x["price_vnd"] for x in prior_now)
            cheaper = sorted((x for x in _stocked(catalog, priority) if x["price_vnd"] < floor and (not sugar or x["product_code"] in ("DT-YKD70", "DT-YKD70HQ")) and x["product_code"] not in {y["product_code"] for y in prior_now}), key=lambda x: -x["price_vnd"])[:3]
            if cheaper:
                ctx["elder_browse_seen"] = sorted(seen | {x["product_code"] for x in cheaper})
                return _list_answer("elder_more", "Dạ, các lựa chọn rẻ hơn là:", cheaper, "Anh/chị muốn xem chi tiết loại nào ạ?")
    if not picks and sweet_ok and pool:
        return _list_answer("elder_more", "Dạ ông bà uống ngọt được thì hợp các dòng có đường phèn:", pool[:4], "Anh/chị muốn xem chi tiết loại nào ạ?")
    if not picks:
        ctx["elder_browse_seen"] = sorted(seen)
        return CuratedAnswer("elder_more", "Dạ em đã giới thiệu hết lựa chọn yến chưng phù hợp với nhu cầu hiện tại của ông bà. Anh/chị muốn xem lại loại nào hoặc đổi ngân sách ạ?", image_mode="none")
    ctx["elder_browse_seen"] = sorted(seen | {p["product_code"] for p in picks})
    head = "Dạ, em gợi ý thêm các dòng yến chưng cho ông bà:" if more or correction else "Dạ, anh/chị có thể tham khảo các dòng yến chưng cho ông bà:"
    tail = "Ông bà có cần kiêng ngọt không ạ?" if not (more or correction) and needs.get("dietary") is None and not sweet_ok else "Anh/chị muốn xem chi tiết loại nào ạ?"
    return _list_answer("elder_more" if more or correction else "elder_intro", head, picks, tail)


def _more(ctx: dict[str, Any], catalog: CatalogStore, show_all: bool) -> CuratedAnswer | None:
    if ctx.get("browse_page"):
        return None  # đang xem danh sách gợi ý: để lớp gợi ý theo trang cho xem món chưa hiện
    g = context_group(ctx)
    if g is None:
        return None
    shown = set(context_codes(ctx))
    group_items = _stocked(catalog, PRODUCT_GROUPS[g])
    sold_out = [p for p in (catalog.get_by_code(c) for c in PRODUCT_GROUPS[g]) if p and not p.get("in_stock")]
    note = ("\n" + ", ".join(short_name(p) for p in sold_out) + " tạm hết hàng ạ.") if sold_out else ""
    if show_all:
        prods = group_items[:6]
        ans = _list_answer("followup_all", f"Dạ, {GROUP_LABELS[g]} bên em có:", prods)
        ans.reply += note
        return ans
    prods = [p for p in group_items if p["product_code"] not in shown]
    if prods and note:
        ans = _list_answer("followup_more", "Dạ, bên em còn có:", prods[:5])
        ans.reply += note
        return ans
    if len(prods) < 3:
        nxt = _NEXT_GROUP.get(g)
        if nxt:
            extra = [p for p in _stocked(catalog, PRODUCT_GROUPS[nxt]) if p["product_code"] not in shown]
            prods += extra[: 3 - len(prods)] if prods else extra[:3]
    if not prods:
        return None
    return _list_answer("followup_more", "Dạ, bên em còn có:", prods[:5], "Anh/chị muốn xem loại nào ạ?")


def _format(n: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    n_clean = re.sub(r"\bban le thoi\b", " ", n)
    n_clean = re.sub(r"\b(?:co|kem) (?:hinh|anh)(?: anh)?(?: minh hoa)?(?: khong| ko| k)?\b", " ", n_clean)
    unit = _ask_unit(n_clean)
    max_words = 9 if unit in ("6 hu", "4 hu") else 7
    if len(n_clean.split()) > max_words:
        return None
    n_no_pack = re.sub(r"\b(?:(?:4|6) hu|hu 6 hop|hop 6 hu|\d+ tuoi)\b", " ", n_clean)
    if unit is None or re.search(r"\d", n_no_pack):
        return None
    if _has(n_clean, "rong nho", "rong", "thach", "che", "yen", "sua yen", "baby joy", "nua", "le", "tach le", "gia", "bao nhieu", "menu", "qua bieu", "ben shop", "tat ca", "danh sach"):
        return None  # câu nêu dòng/ý khác hoặc xin menu toàn shop: để luồng chính xử lý
    if not _has(n_clean, "loai", "co", "thi sao", "nao", "khong", "ko", "k", "xem", "con", "cho"):
        return None
    codes = context_codes(ctx)
    if not codes:
        if unit == "6 hu":
            packs_6 = _stocked(catalog, ["KN-YDP70L6", "DT-YDP70C", "DT-YDP70L6", "DT-YDP70HQ", "DT-YK70L6", "DT-YK70HQ"])
            if packs_6:
                return _list_answer(
                    "followup_format",
                    "Dạ quy cách 6 hũ bên em có cả dòng cho gia đình và cho bé:",
                    packs_6[:6],
                    "Anh/chị đang tìm cho gia đình, cho bé hay mua làm quà biếu để em gửi đúng mẫu ạ?",
                )
        if unit == "4 hu":
            p4 = _stocked(catalog, ["DT-STK70C4"])
            if p4:
                return CuratedAnswer(
                    "followup_format",
                    f"Dạ quy cách 4 hũ bên em có {short_name(p4[0])}, giá {fmt_vnd(p4[0]['price_vnd'])} ạ.",
                    product_codes=["DT-STK70C4"],
                )
        return None
    is_bj_ctx = codes[0].startswith("BJ") or "baby joy" in n_clean
    # 1) cùng dòng sản phẩm đang xem (xét tới 4 mã để bao phủ cả KhaNest + DTNest khi đang xem nhóm trẻ em / người lớn)
    scan_codes = [c for c in codes[:4] if is_bj_ctx or not c.startswith("BJ")]
    fam = list(dict.fromkeys(v for c in scan_codes for v in family_variants(c, catalog)))
    prods = [p for p in _stocked(catalog, fam) if _unit_matches(p, unit)]
    # 2) cùng đối tượng (trẻ em / người lớn / rong nho, thạch / chè), ưu tiên nhóm đang xem
    # Riêng Sữa yến DTNest: chỉ có Hũ 70ml và Khay 4 hũ, không nhảy sang lốc/hộp yến trẻ em khác!
    if set(codes[:2]) <= {"DT-STK70", "DT-STK70C4"} and not prods and unit in ("loc", "6 hu", "hop qua", "hop"):
        stk_opts = _stocked(catalog, ["DT-STK70", "DT-STK70C4"])
        if stk_opts:
            have = ", ".join(f"{p['unit']} ({fmt_vnd(p['price_vnd'])})" for p in stk_opts)
            return CuratedAnswer(
                "followup_format",
                f"Dạ dòng Sữa yến dành cho trẻ em DTNest chưa có loại {_UNIT_LABEL[unit]} ạ. Hiện có: {have}.",
                product_codes=[p["product_code"] for p in stk_opts],
            )
    g0 = group_of(codes[0])
    aud = audience_of(g0)
    # Với yến trẻ em khi khách hỏi "loại hộp" (đối lập với hũ lẻ), gom đủ hộp quà + lốc + khay của yến trẻ em (không nhảy sang Baby Joy)
    if aud == "kids" and not is_bj_ctx and unit == "hop":
        kids_packs = _stocked(catalog, [c for c in PRODUCT_GROUPS["kids_multi"] if not c.startswith("BJ")])
        if kids_packs:
            return _list_answer(
                "followup_format",
                "Dạ dòng yến cho bé ngoài hũ lẻ còn có các quy cách hộp/lốc/khay sau ạ:",
                kids_packs[:6],
                "Em gửi kèm hình ảnh minh họa, anh/chị muốn chọn mẫu nào cho bé ạ?",
            )
    if not prods and aud:
        order = [g0] + [g for g in AUDIENCES[aud] if g != g0 and (is_bj_ctx or g != "baby_joy")]
        if aud == "sea":
            order = [g0]  # rong nho và thạch là hai món khác nhau, không trộn khi hỏi quy cách
        pool = list(dict.fromkeys(c for g in order for c in PRODUCT_GROUPS[g] if is_bj_ctx or not c.startswith("BJ")))
        prods = [p for p in _stocked(catalog, pool) if _unit_matches(p, unit)]
    # bổ sung các mẫu cùng nhóm có quy cách này (ví dụ thạch hộp 15 cây và thạch mềm hộp 12 gói, hoặc đủ bộ 6 hũ trẻ em)
    if prods and g0:
        have = {p["product_code"] for p in prods}
        extra_groups = [g0] + (["kids_multi"] if aud == "kids" and not is_bj_ctx and "kids_multi" != g0 else [])
        for eg in extra_groups:
            prods += [
                p for p in _stocked(catalog, PRODUCT_GROUPS[eg])
                if (is_bj_ctx or not p["product_code"].startswith("BJ"))
                and _unit_matches(p, unit)
                and p["product_code"] not in have
            ]
            have = {p["product_code"] for p in prods}
    # Baby Joy nhiều vị cùng giá: chỉ giữ 1 dòng đại diện
    seen_bj = False
    dedup = []
    for p in prods:
        if p["product_code"].startswith("BJ"):
            if seen_bj:
                continue
            seen_bj = True
        dedup.append(p)
    prods = dedup
    label = _UNIT_LABEL[unit]
    if not prods:
        what = GROUP_LABELS.get(g0 or "", "dòng này")
        reply = f"Dạ, {what} bên em chưa có loại {label} ạ."
        other_codes: list[str] = []
        if aud == "sea":
            other = [g for g in AUDIENCES["sea"] if g != g0]
            alt = [p for g in other for p in _stocked(catalog, PRODUCT_GROUPS[g]) if _unit_matches(p, unit)]
            if alt:
                reply = (f"Dạ, {what} bên em chưa có loại {label}. {GROUP_LABELS[other[0]].capitalize()} thì có: "
                         + ", ".join(f"{p['unit']} {fmt_vnd(p['price_vnd'])}" for p in alt) + " ạ.")
                other_codes = [p["product_code"] for p in alt]
        if other_codes:
            return CuratedAnswer("followup_format", reply, product_codes=other_codes)
        return CuratedAnswer("followup_format", reply, image_mode="none")
    if len(prods) == 1:
        p = prods[0]
        return CuratedAnswer(
            "followup_format",
            f"Dạ, có {short_name(p)}, giá {fmt_vnd(p['price_vnd'])} ạ.",
            product_codes=[p["product_code"]],
        )
    return _list_answer("followup_format", f"Dạ, loại {label} có:", prods[:5], f"Anh/chị lấy {_UNIT_LABEL[unit]} nào ạ?")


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


def _family_prices(ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """"giá bao nhiêu" không nêu tên: báo giá các quy cách của sản phẩm đang xem."""
    codes = context_codes(ctx)
    if not codes:
        return None
    fam = _stocked(catalog, family_variants(codes[0], catalog))
    if not fam:
        return None
    active = ctx.get("active_product_codes") or []
    cur = catalog.get_by_code(codes[0])
    if len(active) == 1 and active[0] == codes[0] and cur and cur.get("in_stock") and codes[0] != family_base(codes[0], catalog):
        # khách vừa chọn đúng một quy cách (hộp quà, lốc, khay): chỉ báo giá quy cách đó
        word = (cur.get("unit") or "phần").split()[0].lower()
        return CuratedAnswer(
            "followup_price",
            f"Dạ {short_name(cur)} giá {fmt_vnd(cur['price_vnd'])} ạ. Anh/chị lấy mấy {word} ạ?",
            product_codes=[codes[0]],
        )
    g = group_of(codes[0])
    if len(fam) == 1 and g and len(PRODUCT_GROUPS[g]) > 1:
        items = _stocked(catalog, PRODUCT_GROUPS[g])
        prices = {p["price_vnd"] for p in items}
        if len(prices) == 1:
            return CuratedAnswer(
                "followup_price",
                f"Dạ, {GROUP_LABELS[g]} các loại đều giá {fmt_vnd(prices.pop())} ({items[0]['unit']}) ạ.",
                product_codes=[p["product_code"] for p in items[:3]],
            )
        return _list_answer("followup_price", f"Dạ, {GROUP_LABELS[g]} có giá:", items[:6])
    if len(fam) == 1:
        p = fam[0]
        return CuratedAnswer("followup_price", f"Dạ, {short_name(p)} giá {fmt_vnd(p['price_vnd'])} ({p['unit']}) ạ.", product_codes=[p["product_code"]])
    base = catalog.get_by_code(family_base(codes[0], catalog)) or fam[0]
    lines = "\n".join(f"- {p['unit']}: {fmt_vnd(p['price_vnd'])}" for p in fam)
    # giữ nguyên sản phẩm đang xem làm trọng tâm để câu hỏi tiếp theo (cách dùng, đặt hàng) không bị hỏi lại
    return CuratedAnswer("followup_price", f"Dạ, {short_name(base)} có giá:\n{lines}", product_codes=[codes[0]])


def _higher_price(n: str, raw: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """"có loại nào giá cao hơn nữa không", "còn hộp nào cao hơn xíu tầm dưới 300k": tìm món giá cao hơn món đang xem."""
    codes = context_codes(ctx)
    seen = [p for c in codes[:4] if (p := catalog.get_by_code(c))]
    if not seen:
        return None
    floor = max(int(p["price_vnd"]) for p in seen)
    _, high = parse_budget(raw)
    want_box = _has(n, "hop", "hop qua")
    pool = [
        p for p in catalog.products
        if p.get("in_stock") and int(p["price_vnd"]) > floor
        and (high is None or int(p["price_vnd"]) <= high)
        and (not want_box or normalize_vn(str(p.get("unit") or "")).startswith(("hop", "tho")))
    ]
    if not pool:
        return None
    pool.sort(key=lambda p: int(p["price_vnd"]))
    head = (
        f"Dạ, cao hơn {fmt_vnd(floor)} và dưới {fmt_vnd(high)} có:"
        if high is not None
        else f"Dạ, cao hơn {fmt_vnd(floor)} có:"
    )
    return _list_answer("followup_higher", head, pool[:4])


def _cheaper(ctx: dict[str, Any], catalog: CatalogStore, n: str = "") -> CuratedAnswer | None:
    """"có loại nào rẻ hơn không": tìm trong cùng nhóm/đối tượng, lấy mốc giá thấp nhất vừa giới thiệu và không rơi từ hộp quà sang chén lẻ."""
    codes = context_codes(ctx)
    shown = [p for c in codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]
    if not shown:
        return None
    yen_only = bool(n and _has(n, "yen"))
    if yen_only:
        yen_shown = [p for p in shown if group_of(p["product_code"]) in ("adult_gift", "adult_single", "adult_multi", "kids_single", "kids_multi")]
        if yen_shown:
            shown = yen_shown
    cur = min(shown, key=lambda p: int(p["price_vnd"]))
    limit_vnd = int(cur["price_vnd"])
    mentioned_vnd: int | None = None
    if n:
        m_price = re.search(
            r"\b(\d{2,3})\s*(?:k|nghin|ngan|000)?\b(?!\s*(?:ml|g|gr|gam|hu|hop|goi|chen|cay|tuoi|thang|lan|ngay|gio)\b)",
            n,
        )
        if m_price and 20 <= int(m_price.group(1)) <= 999:
            mentioned_vnd = int(m_price.group(1)) * 1000
            limit_vnd = min(limit_vnd, mentioned_vnd)
    g = group_of(cur["product_code"])
    if g is None:
        return None
    all_boxed = all(normalize_vn(str(p.get("unit") or "")).startswith("hop") for p in shown)
    gift_box_ctx = all_boxed and (
        any(group_of(p["product_code"]) == "adult_gift" or "hop qua" in normalize_vn(str(p.get("unit") or "")) for p in shown)
        or len({group_of(p["product_code"]) for p in shown}) > 1
    )
    pushback = bool(mentioned_vnd and _has(n, "ua", "o tren", "luc nay", "vua nay", "thay co", "thay o tren"))
    ref_p = None
    if pushback and mentioned_vnd is not None:
        seen_codes = list(dict.fromkeys([*codes, *(ctx.get("browse_seen") or []), *(ctx.get("active_product_codes") or [])]))
        ref_pool = [p for c in seen_codes if (p := catalog.get_by_code(c)) and int(p["price_vnd"]) == mentioned_vnd]
        if not ref_pool:
            ref_pool = [p for p in catalog.products if p.get("in_stock") and int(p["price_vnd"]) == mentioned_vnd]
        if ref_pool:
            ref_p = next((p for p in ref_pool if normalize_vn(str(p.get("unit") or "")).startswith("hop")), ref_pool[0])

    if gift_box_ctx or g == "adult_gift":
        cheaper = sorted(
            [p for p in _stocked(catalog, PRODUCT_GROUPS["adult_gift"]) if int(p["price_vnd"]) < limit_vnd],
            key=lambda p: int(p["price_vnd"]),
        )
        if not cheaper and not yen_only:
            boxed_pool = [
                p for p in catalog.products
                if p.get("in_stock")
                and int(p["price_vnd"]) < limit_vnd
                and normalize_vn(str(p.get("unit") or "")).startswith("hop")
            ]
            cheaper = sorted(boxed_pool, key=lambda p: int(p["price_vnd"]))
        if not cheaper:
            anchor = ref_p or cur
            return CuratedAnswer(
                "followup_cheaper",
                f"Dạ, {short_name(anchor)} ({fmt_vnd(anchor['price_vnd'])}) đã là loại hộp giá thấp nhất của nhóm này ạ.",
                product_codes=[anchor["product_code"]],
            )
        if ref_p is not None and mentioned_vnd is not None:
            head = f"Dạ đúng rồi ạ, ở trên có {short_name(ref_p)} giá {fmt_vnd(mentioned_vnd)}. Rẻ hơn {fmt_vnd(mentioned_vnd)} dạng hộp còn có:"
        elif yen_only:
            head = f"Dạ, riêng hộp quà yến rẻ hơn {fmt_vnd(limit_vnd)} có:"
        else:
            head = f"Dạ, rẻ hơn {fmt_vnd(limit_vnd)} dạng hộp làm quà còn có:"
        return _list_answer("followup_cheaper", head, cheaper[:4])

    pool = _stocked(catalog, PRODUCT_GROUPS[g])
    cheaper = sorted([p for p in pool if int(p["price_vnd"]) < limit_vnd], key=lambda p: int(p["price_vnd"]))
    if not cheaper:
        aud = audience_of(g)
        same_unit = [
            p for p in _stocked(catalog, [c for gg in AUDIENCES.get(aud, []) for c in PRODUCT_GROUPS[gg]])
            if int(p["price_vnd"]) < limit_vnd and normalize_vn(p["unit"]) == normalize_vn(cur["unit"])
        ]
        if not same_unit and _NEXT_GROUP.get(g):
            same_unit = [p for p in _stocked(catalog, PRODUCT_GROUPS[_NEXT_GROUP[g]]) if int(p["price_vnd"]) < limit_vnd]
        if not same_unit:
            anchor = ref_p or cur
            return CuratedAnswer(
                "followup_cheaper",
                f"Dạ, {short_name(anchor)} ({fmt_vnd(anchor['price_vnd'])}) đã là loại giá thấp nhất của nhóm này ạ.",
                product_codes=[anchor["product_code"]],
            )
        cheaper = sorted(same_unit, key=lambda p: int(p["price_vnd"]))
    head = (
        f"Dạ đúng rồi ạ, ở trên có {short_name(ref_p)} giá {fmt_vnd(mentioned_vnd)}. Rẻ hơn {fmt_vnd(mentioned_vnd)} còn có:"
        if ref_p is not None and mentioned_vnd is not None
        else f"Dạ, rẻ hơn {fmt_vnd(limit_vnd)} có:"
    )
    return _list_answer("followup_cheaper", head, cheaper[:4])


def _order_unit_missing(n: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """"tôi lấy 1 lốc đi" khi sản phẩm đang xem không có lốc: báo quy cách đang có, không tự chọn dòng khác."""
    m = _ORDER_RE.match(n.strip(" .!?"))
    if not m:
        return None
    verb, unit, tail = m.group(1), m.group(3), m.group(4) or ""
    if unit not in ("loc", "khay", "hop qua"):
        return None
    if not verb and not re.search(r"\b(di|nhe|nha|luon)\b", tail):
        return None
    codes = context_codes(ctx)
    if not codes:
        return None
    fam = _stocked(catalog, family_variants(codes[0], catalog))
    if not fam or any(_unit_matches(p, unit) for p in fam):
        return None
    base = catalog.get_by_code(family_base(codes[0], catalog)) or fam[0]
    opts = ", ".join(f"{p['unit']} {fmt_vnd(p['price_vnd'])}" for p in fam)
    return CuratedAnswer(
        "followup_order_unit",
        f"Dạ, {short_name(base)} chưa có loại {_UNIT_LABEL[unit]}, hiện có: {opts}. Anh/chị lấy loại nào và mấy phần ạ?",
        product_codes=[p["product_code"] for p in fam],
    )


def match_followup(
    message: str,
    catalog: CatalogStore,
    ctx: dict[str, Any],
    last_bot_reply: str = "",
) -> CuratedAnswer | None:
    if not message or "[TEST_" in message or catalog.extract_explicit_codes(message):
        return None
    n = f" {normalize_vn(message)} "
    words = n.split()
    if not context_codes(ctx):
        if len(words) <= 14 and re.search(r"\b(?:(?:4|6) hu|hu 6 hop|hop 6 hu)\b", n):
            return _format(n, ctx, catalog)
        return None
    if len(words) > 14 or " mua nhieu " in n or " lay nhieu " in n:
        return None
    if " ".join(words) in ("ca 2", "ca hai", "ca 2 loai", "ca hai loai", "ca 2 a", "ca hai a"):
        return _both(ctx, catalog)
    joined = " ".join(words)
    if joined in ("gia bao nhieu", "bao nhieu tien", "gia sao", "gia the nao", "gia nhu the nao", "bao nhieu", "gia bao nhieu vay", "gia bao nhieu a", "bao nhieu 1 hu", "gia sao a"):
        return _family_prices(ctx, catalog)
    if (
        _has(n, "re hon", "gia thap hon", "mem hon", "loai re", "re nhat")
        and len(words) <= 10
        and not _has(n, "duong phen", "rong nho", "thach", "che", "be", "bao nhieu", "so voi", "hay re hon", "mac hon", "dat hon")
    ):
        return _cheaper(ctx, catalog, n=n)
    if _has(n, "cao hon", "dat hon", "mac hon", "cao cap hon") and len(words) <= 12 and not _has(n, "duong phen", "rong nho", "thach"):
        if hi := _higher_price(n, message, ctx, catalog):
            return hi
    if _has(n, "hu le") and _has(n, "hop qua") and _has(n, "chi co", "vua nay", "sao", "bao"):
        codes = context_codes(ctx)
        if codes:
            fam = _stocked(catalog, family_variants(codes[0], catalog))
            hu = next((p for p in fam if _unit_matches(p, "hu")), None)
            hq = next((p for p in fam if _unit_matches(p, "hop qua")), None)
            if hu and hq:
                return CuratedAnswer(
                    "followup_pack_clarify",
                    f"Dạ dòng này có cả hai quy cách ạ: {short_name(hu)} ({fmt_vnd(hu['price_vnd'])}) và {short_name(hq)} ({fmt_vnd(hq['price_vnd'])}).",
                    product_codes=[hu["product_code"], hq["product_code"]],
                )
    missing = _order_unit_missing(n, ctx, catalog)
    if missing is not None:
        return missing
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
        # Hỏi về shop chứ không phải món đang xem: đưa trang web.
        if re.search(r"\b(?:shop|cua hang|cong ty|sieu thi|ben (?:em|ban|minh))\b", n) and not re.search(r"\b(?:san pham|mon|loai|hu|hop) (?:nay|do|ay)\b", n):
            return CuratedAnswer("website", "Dạ anh/chị xem đầy đủ sản phẩm và thông tin của Siêu thị DT tại https://sieuthidt.com/ ạ. Cần em tư vấn món nào cứ nhắn em nhé.")
        got = _detail(ctx, catalog)
        # Khách muốn tìm hiểu thêm: kèm trang web của shop.
        if got and re.search(r"\b(?:tim hieu (?:them|ky|chi tiet)|biet (?:them|nhieu hon)|chi tiet hon|thong tin day du)\b", n):
            got = __import__("dataclasses").replace(got, reply=got.reply + " Anh/chị xem thêm tại https://sieuthidt.com/ nhé.")
        return got
    # Khách xin xem hình ảnh của món vừa nhắc ("Đâu", "Đâu a coi như thế nào", "Hình đâu", "Cho xem hình")
    if (
        re.fullmatch(r"(?:dau|hinh dau|anh dau)(?: (?:shop|em|ad|roi|vay|a|nhi))?", joined)
        or (
            re.search(r"\b(?:dau (?:anh|chi|em|minh|a) (?:coi|xem)|coi nhu the nao|xem nhu the nao|cho (?:anh|chi|em|minh|a) xem (?:hinh|anh))\b", joined)
            and _ask_unit(n) is None
        )
    ) and not _has(n, "dia chi", "showroom", "cua hang", "nha may", "don", "ship", "giao"):
        recent_codes = [str(c) for c in (ctx.get("last_product_codes") or []) if c and catalog.get_by_code(str(c))]
        focus_c = str(ctx.get("talk_focus") or "").strip()
        target_codes = recent_codes[:3] or ([focus_c] if (focus_c and catalog.get_by_code(focus_c)) else context_codes(ctx)[:3])
        vis_prods = _stocked(catalog, target_codes) or [p for c in target_codes if (p := catalog.get_by_code(c))]
        if vis_prods:
            if len(vis_prods) == 1:
                p = vis_prods[0]
                return CuratedAnswer(
                    "followup_show_image",
                    f"Dạ em gửi anh/chị hình ảnh thực tế của {p['product_name']} ({fmt_vnd(p['price_vnd'])}) ngay bên dưới ạ. Anh/chị xem mẫu này có ưng ý không ạ?",
                    product_codes=[p["product_code"]],
                )
            return _list_answer(
                "followup_show_image",
                "Dạ em gửi anh/chị hình ảnh thực tế các mẫu đang xem ngay bên dưới ạ:",
                vis_prods[:3],
                "Anh/chị ưng mẫu nào nhắn em nhé!",
            )
    if len(words) <= 14:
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
    pref = ctx.get("order_pref") or {}
    wanted = [t for t in (pref.get("brand"), pref.get("variant")) if t]
    match: list[dict[str, Any]] = []
    if wanted:
        # Khách đã nói rõ hãng/loại (vd. "loại canxi") thì chọn đúng loại đó, không theo món đang đứng đầu danh sách
        match = [
            p for p in catalog.products if p.get("in_stock")
            if p.get("in_stock") and _unit_matches(p, unit) and all(t in normalize_vn(str(p.get("product_name") or "")) for t in wanted)
        ]
    if len(match) != 1 and pref.get("variant") == "tre em":
        return None  # nhiều loại cho trẻ em: để engine hỏi lại, không tự chọn
    if len(match) != 1:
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


def codes_mentioned_in_reply(reply: str, catalog: CatalogStore) -> list[str]:
    """Mã các sản phẩm được nêu đầy đủ tên trong câu trả lời, theo thứ tự xuất hiện."""
    if not reply:
        return []
    text = f" {normalize_vn(reply.replace(' - ', ' '))} "
    hits: list[tuple[int, int, str]] = []
    for p in catalog.products:
        name = normalize_vn(str(p.get("product_name") or "").replace(" - ", " "))
        if len(name) < 8:
            continue
        pos = text.find(f" {name} ")
        if pos >= 0:
            hits.append((pos, -len(name), p["product_code"]))
    hits.sort()
    out: list[str] = []
    for _, _, c in hits:
        if c not in out:
            out.append(c)
    return out


# ==================== LỚP HIỂU HỘI THOẠI ====================
# Đọc tin nhắn như người bán hàng: khách đang nhắc món nào (kể cả "cái ở giữa", "loại 37 ngàn", "hộp đó"),
# muốn thêm, bớt, đổi hay sửa số lượng; đâu là tên, địa chỉ, đâu là câu hỏi xen vào. Chỉ dùng dữ liệu danh mục.

_UNITS = r"hop qua|hop|hu|loc|khay|goi|tui|chen|tho"
_RAW_NUM = {
    "một": 1, "mot": 1, "hai": 2, "ba": 3, "bốn": 4, "bon": 4, "tư": 4, "năm": 5, "nam": 5, "sáu": 6, "sau": 6,
    "bảy": 7, "bẩy": 7, "bay": 7, "tám": 8, "tam": 8, "chín": 9, "chin": 9, "mười": 10, "muoi": 10,
}
_TALK_SLANG = {
    "k": "khong", "ko": "khong", "kg": "khong", "hong": "khong", "hok": "khong", "hem": "khong", "hk": "khong", "hum": "khong",
    "dc": "duoc", "dk": "duoc", "dx": "duoc", "nhiu": "bao nhieu", "bn": "bao nhieu", "lo": "hu", "bich": "goi",
    "e": "em", "a": "anh", "c": "chi", "mk": "minh", "mun": "muon", "z": "vay", "dzay": "vay", "rua": "vay", "rang": "sao",
    "oke": "ok", "okie": "ok", "okay": "ok", "okela": "ok", "uk": "u", "uh": "u", "um": "u", "uhm": "u",
    "ntn": "the nao", "ik": "di", "freeship": "free ship", "duon": "duong", "duog": "duong", "khanet": "khanest", "dtnes": "dtnest", "ckhau": "chiet khau", "nhatrang": "nha trang", "uon": "uong", "chun": "chung", "chug": "chung", "nghin": "ngan", "nhut": "nhat", "hom_": "hon",
}


_DIGIT_WORDS = {"một": 1, "mốt": 1, "hai": 2, "ba": 3, "bốn": 4, "tư": 4, "năm": 5, "lăm": 5, "sáu": 6, "bảy": 7, "bẩy": 7, "tám": 8, "chín": 9}
_SPOKEN = rf"(?:{'|'.join(_DIGIT_WORDS)}|mười|mươi|trăm|chục|linh|lẻ)"


def _spoken_numbers(text: str) -> str:
    """"một trăm năm mươi chín ngàn", "bảy mươi ml", "bảy chục": khách nói bằng giọng, số viết thành chữ."""

    def value(m: re.Match[str]) -> str:
        total = cur = 0
        for w in m.group(1).split():
            if w == "trăm":
                total, cur = total + (cur or 1) * 100, 0
            elif w in ("mươi", "chục"):
                total, cur = total + (cur or 1) * 10, 0
            elif w == "mười":
                total, cur = total + 10, 0
            elif w in _DIGIT_WORDS:
                cur = _DIGIT_WORDS[w]
        return f"{total + cur}"

    text = re.sub(rf"\b({_SPOKEN}(?:\s+{_SPOKEN})+)(?=\s+(?:ngàn|nghìn|ml|gam|gram|hũ|hủ|lọ|hộp|lốc|khay|gói|túi|chén|phần)\b)", value, text)
    return re.sub(rf"\b({_SPOKEN} chục)\b(?!\s+(?:hũ|hộp|lốc|khay|gói|túi|chén|người|phần|năm|tuổi))", lambda m: value(m) + " ngàn", text)


def is_plain_greeting(message: str) -> bool:
    """Lời chào các lớp sẵn có đã nhận ra ("hi shop", "chào em")."""
    words = set(normalize_vn(message).split())
    return bool(words & _GREET_SEED) and words <= _GREET_WORDS


def talk_norm(message: str) -> str:
    """Chuẩn hóa một câu chat: bỏ dấu, hiểu viết tắt, giọng địa phương; giá tiền thành pNNNNN, cỡ gói thành sNNNg."""
    t = unicodedata.normalize("NFC", message or "").lower()
    t = _spoken_numbers(t)
    t = re.sub(r"\bbớt (?:luôn )?(?:cái |món |con )?((?:lốc|hộp|khay|hũ|túi|gói)(?: \w+){0,2}?) (?:ra|đi)\b", r"bỏ \1", t)  # "bớt cái lốc ra"
    t = re.sub(r"\b([2-9]) chục(?=\s+(?:hũ|hủ|lọ|hộp|lốc|khay|gói|túi|chén)\b)", r"\g<1>0", t)
    t = re.sub(r"(?<!vài )(?<!mấy )\b(?:một )?chục(?=\s+(?:hũ|hủ|lọ|hộp|lốc|khay|gói|túi|chén)\b)", "10", t)
    t = re.sub(r"\bsữa\b(?!\s+(?:yến|bò|tươi|mẹ|bột|lại|đơn|chua|đặc|hạt))", "sữa yến", t)  # "sữa lấy 2 hũ": shop chỉ có sữa yến
    t = re.sub(r"\b((?:lấy|mua|thêm|đặt|chốt) (?:\w{1,4} )?\d{1,3}) ?h\b", r"\1 hũ", t)  # "lấy e 6h loại 50k"
    t = re.sub(r"\bh(?:ạn|an)\s*sd\b|\bhsd\b", "hạn sử dụng", t)
    t = re.sub(r"\b(\d{1,3})\s*(?:triệu|tr|củ)\s*(\d)?\b(?!\w)", lambda m: f" p{int(m.group(1)) * 1_000_000 + int(m.group(2) or 0) * 100_000} ", t)
    t = re.sub(r"(\d)\s*gam\b", r"\1g", t)
    t = re.sub(r"\(\s*\d+\s*(?:h[ũủu]|chén|gói|cây/hộp|cây|gói/hộp)\s*\)", " ", t)
    t = re.sub(r"\b70\s*ml\b", " ", t)
    t = re.sub(r"\b(1[3-9]|[2-9]\d)\s?t\b", r"\1 tuổi", t)  # "24t"; dưới 13 có thể là tháng nên không đoán
    t = re.sub(r"(?<!bao )\bnhiêu\b", "bao nhiêu", t)
    t = re.sub(r"\byến ch[uư]ng?\b", "yến chưng", t)
    t = re.sub(r"\b(\d{3,4})\s*(?:gram|gr|g)\b", r" s\1g ", t)
    t = re.sub(r"\b1\s*(?:kg|ký|kí)\b", " s1000g ", t)
    t = re.sub(r"\b(\d{1,3})[.,](\d{3})[.,](\d{3})\b\s*(?:vnđ|vnd|đồng|đ|d\b)?", r" p\1\2\3 ", t)
    t = re.sub(r"\b(\d{1,4})[.,](000|500)\b\s*(?:vnđ|vnd|đồng|đ|d\b)?", r" p\1\2 ", t)
    t = re.sub(r"\b(\d{2,4})\s*(?:k|nghìn|ngàn|ngan|nghin)\b", r" p\g<1>000 ", t)
    t = re.sub(r"\b(\d{4,7})\s*(?:vnđ|vnd|đồng|đ)", r" p\1 ", t)
    t = re.sub(
        rf"\b({'|'.join(_RAW_NUM)})\s+(?=(?:hộp|hop|hũ|hủ|hu|lọ|lốc|loc|khay|gói|goi|túi|chén|thố)\b)",
        lambda m: f"{_RAW_NUM[m.group(1)]} ", t,
    )
    t = re.sub(r"(\d+)\s*l\b", r"\1 hũ", t)  # "cho a 2 l loại này": gõ thiếu của "lọ"
    bag = bool(re.search(r"\btúi\b|\d\s*tui\b|\btui (?:luoi|thach|500|s500)", t))
    n = normalize_vn(t)
    out = " ".join(("toi" if w == "tui" and not bag else _TALK_SLANG.get(w, w)) for w in n.split())
    out = re.sub(r"(?<![ps\d])(\d{1,3})(hu|hop|loc|khay|goi|chen)\b", r"\1 \2", out)
    out = re.sub(r"\b(hop (?:\w+ ){0,5}?)12 goi\b", r"\1s240g", out)
    out = re.sub(r"\b(hop (?:\w+ ){0,5}?)5 goi\b", r"\1s100g", out)
    out = re.sub(r"\bdong hop\b", "", out)
    out = re.sub(r"\bmay tien\b", "bao nhieu tien", out)
    out = re.sub(r"\byen sua\b", "sua yen", out)
    return re.sub(r"\s+", " ", out).strip()


_LINE_WORDS: tuple[tuple[str, str], ...] = (
    ("dong trung", r"dong trung|trung thao"), ("tu vi", r"tu vi|tao do|hat sen|ky tu|nhan nhuc"), ("canxi", r"can ?xi"), ("taurine", r"taurine?|lysine?"),
    ("sua yen", r"sua yen"), ("khong duong", r"khong (?:co )?duong|it duong|an kieng|isomalt|kieng ngot|kieng duong"),
    ("premium", r"premium"), ("ngu vi", r"ngu vi"), ("che", r"che"), ("thach mem", r"thach mem"), ("thach", r"thach"),
    ("baby joy", r"baby ?joy|nuoc trai cay|nuoc ep"), ("tho", r"yen tuoi|tho yen|yen tho"), ("rong nho", r"rong nho|rong bien"),
    ("tre em", r"tre em|em be|tre con|con nit|cho be"), ("duong phen", r"duong phen|co duong|yen ngot|loai ngot"),
)
_FLAVORS = {"dau": "vi dau", "dua luoi": "vi dua luoi", "xoai": "vi xoai", "vai": "vi vai", "viet quat": "vi viet quat"}


def product_kind(p: dict[str, Any]) -> str:
    """Quy cách của sản phẩm: hu, loc, khay, hop, chen, goi, tui, tho."""
    words = normalize_vn(str(p.get("unit") or "")).split()
    return next((u for u in ("loc", "khay", "hop", "chen", "goi", "tui", "tho", "hu") if u in words), "hop")


def _family(p: dict[str, Any]) -> str:
    """Tên món bỏ quy cách: "Hộp quà yến không đường (6 hũ)" và "Yến không đường 70ml" cùng một loại."""
    n = re.sub(r"\(.*?\)|\b\d+\s*(?:gr|g|ml|hu|goi|chen|cay)\b|\b(?:hop qua|hop|loc|khay|goi zip|tui luoi|tui)\b", " ", normalize_vn(str(p.get("product_name") or "")))
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", n).split())


def _line_in_name(line: str, name: str) -> bool:
    if line == "duong phen":
        return "duong phen" in name and "tu vi" not in name
    if line == "rong nho":
        return "rong nho tach nuoc" in name
    if line == "che":
        return "che yen" in name
    if line == "tho":
        return "yen tuoi tho" in name
    return line in name


def _product_matches(p: dict[str, Any], a: dict[str, Any]) -> bool:
    name = normalize_vn(str(p["product_name"]))
    if a.get("brand") and not name.startswith(a["brand"]):
        return False
    if a.get("price") and int(p["price_vnd"]) != a["price"]:
        return False
    if a.get("size") and a["size"] not in f"{name} {normalize_vn(str(p.get('unit') or ''))}".replace("gr", "g"):
        return False
    if a.get("kind") and product_kind(p) != a["kind"]:
        return False
    if a.get("flavor") and a["flavor"] not in name:
        return False
    if a.get("pack") and p.get("product_code") != {2: "CYH2", 4: "CYH4"}.get(a["pack"]):
        return False
    return all(_line_in_name(line, name) for line in a.get("lines") or ())


def phrase_attrs(n: str, prices: set[int]) -> dict[str, Any]:
    """Các đặc điểm món hàng nêu trong một cụm đã chuẩn hóa (hãng, dòng, quy cách, cỡ, giá)."""
    a: dict[str, Any] = {}
    for brand, pat in (("khanest", r"khanest|kha nest|kha"), ("dtnest", r"dtnest|dt nest|dt"), ("okinawa", "okinawa"), ("khasea", "khasea")):
        if re.search(rf"\b(?:{pat})\b", n):
            a["brand"] = brand
            break
    lines = [k for k, pat in _LINE_WORDS if re.search(rf"\b(?:{pat})\b", n)]
    if "che" in lines or "ngu vi" in lines:
        lines = [x for x in lines if x in ("che", "ngu vi", "premium")]
        if re.search(r"\bche (?:yen )?rong nho\b", n) and "ngu vi" not in lines:
            lines.append("che yen rong nho")
    if "thach" in lines or "baby joy" in lines:
        lines = [x for x in lines if x not in ("rong nho", "tre em", "duong phen")]
    if "thach mem" in lines:
        lines = [x for x in lines if x != "thach"]
    if set(lines) & {"canxi", "taurine", "sua yen", "tu vi", "khong duong", "dong trung", "tre em"}:
        special = [x for x in lines if x not in ("tre em", "duong phen")]
        lines = special or ["tre em"]
    if lines:
        a["lines"] = lines
    if re.search(r"\bthach thanh\b", n):
        a["stick"] = True
    if re.search(r"\b3 vi\b", n):
        a["three_flavors"] = True
    m = re.search(r"\bs(\d{3,4}g)\b", n)
    if m:
        a["size"] = m.group(1)
    m = re.search(r"\bp(\d{4,7})\b", n)
    if m and int(m.group(1)) in prices:
        a["price"] = int(m.group(1))
    elif not m:
        after = r"(?! ?(?:hu|hop|loc|khay|goi|tui|chen|tho|tuoi|thang|ngay|phut|gio|phan|cay|nguoi|nam)\b)"
        for m in re.finditer(rf"(?<![\w])(\d{{2,4}})\b{after}", n):
            if int(m.group(1)) >= 30 and int(m.group(1)) * 1000 in prices:
                a["price"] = int(m.group(1)) * 1000
                break
    kinds = re.findall(rf"\b({_UNITS})\b", n)
    if kinds:
        # "khay ... 6 hũ", "hộp ... 4 chén": quy cách là khay/hộp, không phải hũ/chén
        kind = next((k for k in kinds if k in ("loc", "khay", "hop qua", "hop")), kinds[0])
        if kinds[0] == "goi" and a.get("size"):
            kind = "goi"
        a["kind"] = "hop" if kind == "hop qua" else kind
    elif re.search(r"\bzip\b", n):
        a["kind"] = "goi"
    if "baby joy" in lines or re.search(r"\bhop\b.*\bvi (?:dau|xoai|vai|dua luoi|viet quat)\b|\bvi (?:dua luoi|viet quat)\b", n):
        a["flavor"] = next((f for w, f in _FLAVORS.items() if re.search(rf"\b(?:vi|joy|loai|hop) {w}\b|\b{w}$", n)), None)
    m = re.search(r"\bhop (?:\w+ ){0,6}?([24]) (?:chen|che)\b|\bpack([24])\b", n)
    if m:
        a["pack"] = int(m.group(1) or m.group(2))
    if a.get("brand") == "khasea":
        a.pop("kind", None)  # Khasea chỉ có một quy cách, khách hay gọi là "gói 100g"
        a.pop("size", None)
    return a


def find_products(a: dict[str, Any], catalog: CatalogStore) -> list[dict[str, Any]]:
    base = {k: v for k, v in a.items() if k not in ("pack", "stick", "three_flavors") and v}
    if not any(base.get(k) for k in ("brand", "lines", "size", "price", "flavor")):
        return []

    def look(skip: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        want = {k: v for k, v in base.items() if k not in skip}
        return [p for p in catalog.products if _product_matches(p, want)]

    hits = look()
    if not hits and base.get("price"):
        hits = look(("kind",)) or (look(("price",)) if base.get("lines") or base.get("size") else [])
    if a.get("lines") == ["tre em"] and base.get("kind") and len(hits) > 1:
        hits = [p for p in hits if "sua yen" not in normalize_vn(p["product_name"])] or hits  # "khay yến trẻ em" là yến chưng, sữa yến khách gọi riêng
    if a.get("lines") == ["thach"] and base.get("kind") == "hop" and len(hits) > 1 and a.get("stick"):
        hits = [p for p in hits if "thach thanh" in normalize_vn(p["product_name"])] or hits
    if a.get("lines") == ["thach"] and a.get("stick") and a.get("three_flavors") and len(hits) > 1:
        hits = [p for p in hits if "3 vi" in normalize_vn(p["product_name"])] or hits
    if a.get("pack") and len(hits) > 1:
        hits = [p for p in hits if p["product_code"] == {2: "CYH2", 4: "CYH4"}.get(a["pack"])] or hits
    return hits


def codes_listed(reply: str, catalog: CatalogStore) -> list[str]:
    """Mã các món bot vừa liệt kê, đúng thứ tự khách nhìn thấy, kể cả khi bot chỉ viết tên ngắn kèm giá."""
    prices = {int(p["price_vnd"]) for p in catalog.products}
    out: list[str] = []
    brand: str | None = None
    head = ""
    for raw in re.split(r"\n|(?<=đ) hoặc |; ", reply or ""):
        raw = re.split(r"ưu đãi|mua từ|tặng kèm|đơn từ|giảm", raw, flags=re.IGNORECASE)[0]
        full = codes_mentioned_in_reply(re.sub(r"\s*\((?:hũ 70ml|hộp tiêu chuẩn)\)", "", raw, flags=re.IGNORECASE), catalog)
        if full:
            out += [c for c in full if c not in out]
            continue
        if not re.search(r"\d\.000", raw):
            head = talk_norm(raw) or head
            continue
        last = 0
        for m in re.finditer(r"\d{1,3}(?:\.\d{3})+\s*đ?", raw):
            seg, last = raw[last:m.start()], m.end()
            price = int(re.sub(r"\D", "", m.group(0)))
            if price not in prices:
                continue
            for part in seg.split(","):
                a = phrase_attrs(talk_norm(part), set())
                a.pop("kind", None)
                brand = a.get("brand") or (brand if a.get("lines") else None)
                if not a.get("lines"):
                    continue
                a.update(price=price, brand=brand)
                hits = [p for p in catalog.products if _product_matches(p, a)]
                hits = hits or [p for p in catalog.products if _product_matches(p, {**a, "brand": None})]
                if len(hits) > 1 and "tre em" in head:
                    hits = [p for p in hits if "tre em" in normalize_vn(p["product_name"])] or hits
                if hits and hits[0]["product_code"] not in out:
                    out.append(hits[0]["product_code"])
    return out


_ORDINALS: tuple[tuple[str, int], ...] = (
    (r"\b(?:cai|mon|loai|mau|hop|so|thu) (?:dau(?: tien)?|1)\b|\bthu nhat\b|\bdau tien\b", 0),
    (r"\b(?:cai|mon|loai|mau|so) (?:thu )?(?:hai|2)\b|\bthu (?:hai|2|nhi)\b", 1),
    (r"\b(?:cai|mon|loai|mau|so) (?:thu )?(?:ba|3)\b|\bthu (?:ba|3)\b", 2),
    (r"\b(?:cai|mon|loai|mau|so) (?:thu )?(?:tu|bon|4)\b|\bthu (?:tu|4)\b", 3),
    (r"\b(?:cai|mon|loai|mau|hop) cuoi\b|\bcuoi cung\b", -1),
)
_CHEAP_RE = re.compile(r"\b(?:re (?:nhat|hon|hom|thoi)|(?:loai|cai|mon|hu|yen) (?:nao )?re|gia re|it tien|tiet kiem nhat)\b")
_DEAR_RE = re.compile(r"\b(?:(?:dat|mac) (?:tien )?(?:nhat|hon)|(?:xin|sang|cao) (?:gia |cap )?nhat|gia cao nhat)\b")
_DEICTIC_RE = re.compile(r"\b(?:nay|do|day|ay|kia|no|ni|vua roi|hoi nay|luc nay|ban dau|cu)\b")


def pick_ordinal(n: str, refs: list[str]) -> str | None:
    n = re.sub(rf"\bthu (?=\d+ (?:{_UNITS})\b)", "", n)  # "mua thử 2 lọ" không phải "thứ 2"
    if re.search(r"\bgiua\b", n) and len(refs) >= 3:
        return refs[(len(refs) - 1) // 2]
    for pat, idx in _ORDINALS:
        if re.search(pat, n) and refs and idx < len(refs):
            return refs[idx]
    return None


def sibling_products(p: dict[str, Any], kind: str, catalog: CatalogStore) -> list[dict[str, Any]]:
    """Cùng hãng, cùng dòng nhưng quy cách khác: hộp không đường -> hũ lẻ không đường."""
    brand, lines = normalize_vn(str(p["product_name"])).split()[0], phrase_attrs(talk_norm(str(p["product_name"])), set()).get("lines")
    return [
        q for q in catalog.products
        if q.get("in_stock") and product_kind(q) == kind and normalize_vn(str(q["product_name"])).split()[0] == brand
        and phrase_attrs(talk_norm(str(q["product_name"])), set()).get("lines") == lines
    ]


def resolve_product(
    n: str, catalog: CatalogStore, refs: list[str], cart: list[str], *, focus: str | None = None, allow_bare: bool = True
) -> list[dict[str, Any]]:
    """Món khách nói tới trong cụm n. Một phần tử = chắc chắn; nhiều = cần hỏi lại; rỗng = không rõ."""
    a = phrase_attrs(n, {int(p["price_vnd"]) for p in catalog.products})
    if not a.get("flavor") and any(str(c).startswith("BJ") for c in [*(refs or []), *(cart or []), *([focus] if focus else [])]):
        if fl := next((f for w, f in _FLAVORS.items() if re.search(rf"\bvi {w}\b", n)), None):
            a["flavor"] = fl
    hits = find_products(a, catalog)
    pool = [p for c in refs if (p := catalog.get_by_code(c))]
    if not hits:
        if not allow_bare or any(a.get(k) for k in ("lines", "brand", "size")):
            return []
        pick = pick_ordinal(n, refs)
        if pick and (p := catalog.get_by_code(pick)):
            return [p]
        same = [p for p in pool if not a.get("kind") or product_kind(p) == a["kind"]]
        if not pool and _CHEAP_RE.search(n) and a.get("kind"):
            same = [p for p in catalog.products if p.get("in_stock") and product_kind(p) == a["kind"] and "yen" in normalize_vn(p["product_name"])]
        if (same or pool) and _CHEAP_RE.search(n):
            return [min(same or pool, key=lambda p: int(p["price_vnd"]))]
        if (same or pool) and _DEAR_RE.search(n):
            return [max(same or pool, key=lambda p: int(p["price_vnd"]))]
        f = catalog.get_by_code(focus) if focus else None
        if f and (not a.get("kind") or product_kind(f) == a["kind"]):
            return [f]
        if not f and len(pool) > 1 and cart and not any(c in refs for c in cart):
            return pool  # khách vừa xem một danh sách món khác với giỏ hàng: hỏi lại món nào, không tự lấy món trong giỏ
        in_cart = [p for c in cart if (p := catalog.get_by_code(c)) and (not a.get("kind") or product_kind(p) == a["kind"])]
        if len(in_cart) == 1 or same:
            return in_cart if len(in_cart) == 1 else same
        base = f or (catalog.get_by_code(cart[0]) if len(cart) == 1 else None) or (pool[0] if len(pool) == 1 else None)
        return sibling_products(base, a["kind"], catalog) if base and a.get("kind") in ("hu", "loc", "khay") else same
    if len(hits) > 1 and _CHEAP_RE.search(n):
        return [min(hits, key=lambda p: int(p["price_vnd"]))]
    if len(hits) > 1 and not a.get("kind"):
        near = [p for p in hits if p["product_code"] == focus] or [p for p in hits if p["product_code"] in cart]
        if len(near) != 1:
            near = [p for p in hits if p["product_code"] in refs]
        if len(near) == 1:
            return near
        single = [p for p in hits if product_kind(p) in ("hu", "chen")]
        hits = [p for p in single if p in near] or single or hits
    if len(hits) > 1:
        for group in (cart, [focus], refs):
            near = [p for p in hits if p["product_code"] in group]
            if near:
                hits = near
                break
    if len(hits) > 1 and "brand" not in a and focus and (f := catalog.get_by_code(focus)):
        brand = normalize_vn(f["product_name"]).split()[0]
        same_brand = [p for p in hits if normalize_vn(p["product_name"]).startswith(brand)]
        if len(same_brand) == 1:
            return same_brand
    return hits


_QUESTION_RE = re.compile(
    r"\b(?:khong|chua|sao|nao|gi|dau|may|bao nhieu|bao lau|ha|hong|nhi|phai khong|hay)\b"
)
_BUY_RE = re.compile(
    r"\b(?:lay|mua|dat|chot|goi|len don|them|ghi|can (?=\d)|(?:cho|gui|ban) (?:(?:anh|chi|em|co|chu|bac|ba|ong|me|minh|toi|cau|be|chau) )?(?:(?:xin|lay|dat|mua|them) )?\d)\b"
)
_NOT_ORDER_RE = re.compile(
    r"\b(?:neu|gia su|chua dat|chi hoi|hoi thoi|moi hoi|hoi (?:du|gia|thu|xem)|hom (?:qua|truoc|bua|kia)|bua truoc|lan truoc|da mua|vua mua|co du|du khong|kip khong|dinh mua|"
    r"khoan|chua chot|da mua dau|co (?:bot|chiet khau)|chiet khau|mua \d+ (?:\w+ ){0,3}?thi|(?:mua|dat|lay) (?:\w+ ){0,7}?(?:duoc tang|co tang|tang gi|duoc giam|giam con|bot con|co giam|giam (?:bao nhieu|gi|khong|may|duoc))|thi sao|tra hang|doi tra|bi (?:vo|be|hu|hong|loi))\b"
)
_CONFIRM_RE = re.compile(
    r"\b(?:chot|dong y|xac nhan|dat (?:nha|di|nhe|luon|don)|dung roi|dung het|duoc roi|lay don nay|nhu vay|gui (?:ba|ong|co|chu|anh|chi) bao nhieu do)\b"
)
_AGREE_WORDS = frozenset(
    "ok u uy vang da duoc dung roi dong y chot dat don xac nhan mua lay di nhe nha em anh chi co chu bac ba ong chau con shop minh toi oi luon giup do vay the thoi nghen hihi haha "
    "cam on hang roi nhanh len tot nhu cai nay ne nhen me bay ban".split()
)


def _strip_marks(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D")) if unicodedata.category(ch) != "Mn")


def split_clauses(message: str) -> list[tuple[str, str]]:
    """Tách tin nhắn thành từng ý (nguyên văn thường, chuẩn hóa), mỗi ý tối đa một số lượng."""
    raw = unicodedata.normalize("NFC", message or "")
    raw = re.sub(r"(?<!\d)(\d{1,3})[.,](\d{3})(?!\d)", r"\1\2đ", raw)
    parts: list[tuple[str, str]] = []
    cut = r"[;\n!?]+|,|\.(?=\s|$)|\s[-+]\s(?=\d)|\s(?:và|với|cộng với|rồi|mà|à thôi|chứ)\s|\s(?=thôi (?:lấy|mua|bỏ|sửa|cho|đổi)\b)|\s(?=còn \d+ [^\W\d_]+ )|\s(?=(?:chú|cô|bác|bà|ông|chị|anh|tôi|tui|mệ) (?:lấy|mua|chỉ|chọn)\b)|\s(?=(?:con |em )?chỉ (?:giữ|lấy|mua)\b)"
    for chunk in re.split(cut, raw, flags=re.IGNORECASE):
        n = talk_norm(chunk)
        if not n:
            continue
        if re.search(r"\b(?:loc|khay|hop qua|hop)\b(?: \w+){0,9}? (?:4|6) hu\b|\bhop (?:\w+ ){0,7}?(?:2|4) chen\b", n):  # "1 khay ... 6 hũ": 6 hũ là quy cách
            n = re.sub(r"\b(?:4|6) hu\b|(?<=\w )([24]) chen\b", lambda m: f"pack{m.group(1)} chen cao cap" if m.group(1) else " ", n)
        n = re.sub(r"\s+", " ", n).strip()
        marks = [m.start() for m in re.finditer(rf"(?<![\w])\d{{1,3}} (?:{_UNITS}|rong nho|thach|che yen|sua yen|yen (?!trong)|dtnest|khanest|okinawa|khasea|baby joy|khong duong|duong phen|tu vi|dong trung|canxi|taurine|tre em)\b", n)]
        if len(marks) > 1 and not re.search(r"\b(?:thanh|qua(?! \w+ giao)|sang)\b|\b(?:con|len|xuong|du|bang) \d", n.replace("hop qua", "hop")):
            marks[0] = 0
            parts += [(chunk.lower(), n[s:e].strip()) for s, e in zip(marks, marks[1:] + [len(n)])]
        else:
            parts.append((chunk.lower(), n))
    return parts


_SET_RE = re.compile(r"\b(?:thanh|con lai|con|len|xuong(?: con)?|la|du|tong cong|so luong(?: la| thanh)?) (\d{1,3})\b(?! ?(?:phan|ngay|gio|tuoi|thang))")
_QTY_RE = re.compile(rf"(?<![\w])(\d{{1,3}}) ?(?:{_UNITS}|mon|cai|phan|set)\b|\bx ?(\d{{1,3}})\b")
_BARE_QTY_RE = re.compile(
    r"(?<![\w])(\d{1,2}) (?=(?:yen|rong|thach|che|sua|dtnest|khanest|okinawa|khasea|baby|khong duong|duong phen|tu vi|dong trung|canxi|taurine|tre em)\b)|"
    r"\b(?:lay|mua|dat|them|cho (?:anh|chi|em|minh|toi|co|ba|ong|chu|bac)) (\d{1,2})(?= (?:di|nhe|nha|thoi|em|nua)\b|$)"
)


# Saffron, nhân sâm, yến thô/tinh chế đã có luồng riêng; ở đây chỉ bắt thêm các món khách hay hỏi mà shop chưa bán.
_NOT_SOLD_RE = re.compile(r"\b(?:(?:hong|khong) sam|collagen|nuoc yen lon|nuoc yen|yen lon)\b")
_NOT_SOLD_NAMES = {"hong sam": "yến hồng sâm", "khong sam": "yến hồng sâm", "collagen": "yến collagen", "nuoc yen": "nước yến", "nuoc yen lon": "nước yến lon", "yen lon": "nước yến lon",
                   "saffron": "saffron", "nhuy hoa nghe": "saffron", "nhan sam": "nhân sâm", "yen tho": "yến thô", "to yen tho": "tổ yến thô", "yen tinh che": "yến tinh chế"}


def clause_quantity(c: str) -> int | None:
    # "hộp quà 6 hũ", "khay 4 hũ", "hộp 12 gói", "hộp 15 túi", "thạch 3 vị": số đi kèm quy cách, không phải số lượng mua.
    c = re.sub(r"\b((?:hop qua|hop|loc|khay|set|tui)\b(?: \w+){0,5}?) \(?\d{1,2} (?:hu|chen|goi|cay|vi|tui|thanh)\b\)?", r"\1", c)
    c = re.sub(r"\b\d (?:vi)\b", " ", c)
    for pat in (_SET_RE, _QTY_RE, _BARE_QTY_RE):
        m = pat.search(c)
        if m:
            return int(next(g for g in m.groups() if g))
    return None


def _is_remove(raw: str, c: str) -> bool:
    if re.search(r"\b(?:khong|chua|dung) (?:bo|xoa)\b", c):
        return False
    if re.search(r"\b(?:xoa|go bo|loai bo|khong (?:lay|mua|an)|khoi (?:lay|mua))\b", c):
        return True
    if re.search(r"\bbớt (?:luôn )?(?:cái |món |con )?(?:lốc|hộp|khay|hũ|túi|gói)(?: \w+){0,2}? (?:ra|đi)\b", raw):
        return True
    if raw != _strip_marks(raw):
        return bool(re.search(r"\b(?:bỏ|bõ|gỡ)\s+(?!qua|ngoài|vào|túi|thùng|xốp|tủ)", raw))
    return bool(re.search(r"\bbo (?:mon|cai|loai|hu|hop|loc|khay|goi|tui|dtnest|khanest|okinawa|khasea|baby|sua|yen|rong|thach|che|ra|di|het|han|\d)\b", c))


def read_cart_changes(
    message: str, catalog: CatalogStore, refs: list[str], items: list[dict[str, Any]], focus: str | None
) -> dict[str, Any]:
    """Đổi câu của khách thành phép sửa giỏ: set {mã: số lượng}, remove [mã], unclear [(việc, mã có thể, số lượng)].

    "explicit" = khách có nói động từ mua/sửa; không có thì chỉ dùng khi câu rõ ràng là chọn món.
    """
    cart = {str(i["product_code"]): int(i["qty"]) for i in items}
    res: dict[str, Any] = {"set": {}, "remove": [], "unclear": [], "named": [], "explicit": False}
    message = re.sub(r"\b[Ss]ố (?:nhà )?\d+\w*(?:/\d+\w?)* (?=[A-ZĐÀ-Ỹ]|đường|thôn|hẻm|ấp|xóm|tổ)", "đường ", message)  # "số 9 Phan Bội Châu": số nhà, không phải số lượng
    message = re.sub(r"(?:sđt|sdt|số điện thoại|so dien thoai|điện thoại|dt)\s*(?:là|mới|thành|sang)?\s*[:=]?\s*\+?\d[\d .-]*", " ", message, flags=re.IGNORECASE)  # số điện thoại (kể cả nhập dở) không phải số lượng
    if re.search(r"\b(?:thêm|them|bớt|bot)\b", message or "", re.IGNORECASE):
        message = re.sub(r"[,;\s]+(?:nữa\s+)?(?:là|cho)\s+(?:vừa\s+)?(?:đủ|tròn|đúng)\s+\d{1,2}\s+(?:hộp|hũ|lốc|khay|gói|túi|chén|món|phần)\b.*$", "", message or "", flags=re.IGNORECASE)
    whole = talk_norm(message)
    prices = {int(p["price_vnd"]) for p in catalog.products}
    raw_low = unicodedata.normalize("NFC", message or "").lower()
    fixing = bool(re.search(r"\b(?:sai|nham|sua|khong phai|chi (?:mua|lay)|bo het)\b", whole)) and not re.search(r"\bsua yen\b", whole) or "sửa" in raw_low
    last = focus
    swapped = False
    dropping = False
    total_said = re.search(rf"\b(?:tong cong|tat ca|ca thay) (?:la )?\d{{1,3}} (?:{_UNITS})\b", whole)
    res["absent"] = False
    res["same"] = False
    res["explicit"] = bool(_BUY_RE.search(whole))

    def in_cart(text: str) -> list[str]:
        return [p["product_code"] for p in resolve_product(text, catalog, [], list(cart), allow_bare=False) if p["product_code"] in cart]

    # "mỗi loại 1 hộp, không đường, khanest đường phèn với đông trùng"
    each_re = rf"\bmoi (?:loai|thu|mon|cai|vi) (\d{{1,2}}) ?({_UNITS})?\b"
    each = re.search(each_re, whole)
    if each and not re.search(r"\b(?:bao nhieu|gia|nguoi|ngay)\b", whole):
        qty, unit, picked = int(each.group(1)), each.group(2) or "", []
        for part in re.split(r"[,;.\n]|\s(?:và|với|cùng)\s", unicodedata.normalize("NFC", message)):
            pn = re.sub(r"\b\d+ (?:loai|thu|mon)\b", " ", re.sub(each_re, " ", talk_norm(part)))
            if phrase_attrs(pn, prices).get("lines") or phrase_attrs(pn, prices).get("price"):
                got = resolve_product(f"{pn} {unit}".strip(), catalog, refs, list(cart), allow_bare=False)
                if len(got) == 1:
                    picked.append(str(got[0]["product_code"]))
                else:
                    res["unclear"].append(("add", [str(p["product_code"]) for p in got], qty))
        if not picked and not res["unclear"] and 2 <= len(refs) <= 4:
            picked = [c for c in refs if not unit or product_kind(catalog.get_by_code(c) or {}) == unit.split()[0]]
        if picked or res["unclear"]:
            res.update(set={c: qty for c in picked}, explicit=True, focus=picked[-1] if picked else focus)
            return res
    keep: list[str] = []
    for raw_c, c in split_clauses(message):
        if "hỏi" in raw_c and not re.search(r"\b(?:lay|mua|dat|them|chot|bo|doi|sua)\b", c):
            continue  # "bác hỏi 6 hũ tứ vị cơ mà": đang hỏi
        if re.search(r"\b(?:tong(?: cong)? (?:la )?p\d|uu dai|ma giam|phi ship|tiet kiem|quy cach)\b", c) or re.search(r"\b(?:sai|nham) (?:\w+ )?\d+ (?:mon|cai)\b", c):
            continue
        if re.search(r"\b(?:duoc tang|van tang|co tang|tang kem|qua tang)\b", c) and ("?" in (message or "") or re.search(r"\b(?:khong|chu|ha|nhi|chua|a)$", c)):
            continue
        place = phrase_attrs(c, prices)
        if re.search(r"\b(?:dia chi|hem|phuong|duong(?! phen)|nha trang)\b", c) and not any(place.get(k) for k in ("lines", "brand", "kind")):
            continue  # "đổi địa chỉ thành 19 đường Hoa Mai": 19 là số nhà
        if total_said and not re.search(r"\b(?:tong cong|tat ca|ca thay)\b", c) and clause_quantity(c) is not None and not any(place.get(k) for k in ("lines", "brand")):
            continue  # "tổng cộng 6 hũ, 4 hũ cho mẹ 2 hũ cho em": phần chia không phải món mới
        neg = re.match(r"^(?:\w+ ){0,3}?khong phai (?:la )?(.+)$", c)
        if neg:
            wrong = in_cart(neg.group(1)) if cart else []
            res["remove"] += wrong if len(wrong) == 1 else []
            continue
        # Đổi món: "đổi 1 hũ qua không đường", "đổi hộp tứ vị sang đông trùng"
        sw = re.search(r"\b(?:doi|thay|chuyen)\b(.*?)\b(?:qua|sang|thanh|bang|lay)\b (.+)$", c)
        target = phrase_attrs(sw.group(2), prices) if sw and cart else {}
        if any(target.get(k) for k in ("lines", "brand", "price", "size", "flavor", "pack")):
            before = sw.group(1) if sw.group(1).strip() else c[: sw.start()]  # "2 hũ tứ vị đổi qua KhaNest": món cũ nói trước
            src = in_cart(before) if before.strip() else []
            if not src and before.strip() and (b_kind := phrase_attrs(before, prices).get("kind")):
                src = [x for x in cart if product_kind(catalog.get_by_code(x)) == b_kind]
            part_all = clause_quantity(before)
            if len(src) >= 2 and part_all and sum(cart[x] for x in src) == part_all:
                old0 = catalog.get_by_code(src[0])
                want_all = (find_products({"kind": product_kind(old0), **target}, catalog) if old0 else []) or find_products({k: v for k, v in target.items() if k != "kind"}, catalog)[:1]
                if len(want_all) == 1 and want_all[0]["product_code"] not in src:
                    res["remove"].extend(src)
                    res["set"][want_all[0]["product_code"]] = clause_quantity(sw.group(2)) or 1
                    res["explicit"] = swapped = True
                    last = want_all[0]["product_code"]
                    continue
            if len(src) != 1 and (len(cart) == 1 or last in cart):
                src = [next(iter(cart)) if len(cart) == 1 else last]
            old = catalog.get_by_code(src[0]) if len(src) == 1 else None
            if old:
                code = old["product_code"]
                want = [p for p in find_products({"kind": product_kind(old), **target}, catalog)]
                if len(want) > 1 and not target.get("brand"):
                    brand = normalize_vn(old["product_name"]).split()[0]
                    want = [p for p in want if normalize_vn(p["product_name"]).startswith(brand)] or want
                if len(want) > 1:
                    old_lines = phrase_attrs(talk_norm(str(old["product_name"])), set()).get("lines")
                    want = [p for p in want if phrase_attrs(talk_norm(str(p["product_name"])), set()).get("lines") == old_lines] or want
                want = want or find_products({k: v for k, v in target.items() if k != "kind"}, catalog)[:1]
                part, new_qty = clause_quantity(before), clause_quantity(sw.group(2))
                if len(want) == 1 and want[0]["product_code"] != code:
                    new = want[0]["product_code"]
                    if part and part < cart[code]:
                        res["set"][code] = cart[code] - part
                        res["set"][new] = cart.get(new, 0) + (new_qty or part)
                    else:
                        res["remove"].append(code)
                        res["set"][new] = new_qty or cart[code]
                    res["explicit"] = swapped = True
                    last = new
                    continue
        counted = re.search(r"\b(\d{1,2}) (?:(?:mon|loai|thu|hop|hu|goi) (?:do|ay|nay|kia|tren|hoi nay|ban dau)|mon|loai)\b", c) or re.search(
            r"\b(\d{1,2}) (?:hop qua|hop|hu|phan|goi)\b", c if re.search(r"\b(?:chot|xac nhan|dung roi|dung het|giu nguyen)\b", whole) else "")
        n_said = int(counted.group(1)) if counted else 0
        whole_cart = n_said in (len(cart), sum(cart.values())) or re.search(r"\b(?:chot|xac nhan|giu nguyen)\b", whole)
        if len(cart) > 1 and n_said and whole_cart and not any(place.get(k) for k in ("brand", "price")) and not set(place.get("lines") or []) - {"tre em"} and not re.search(r"(?<!giam )\bthem\b|\b(?:bo|xoa|doi)\b", c):
            res["all_of_cart"] = True  # "chốt 3 món đó": nói cả đơn, không phải số lượng của một món
            continue
        if re.search(rf"\bp\d+ (?:mot|1) (?:{_UNITS})\b|\b(?:mot|1) (?:{_UNITS}) (?:la )?p\d", c) and not _BUY_RE.search(c):
            continue  # "45.000 một hũ": nhắc giá
        if re.search(r"\bthieu\b", c) and not any(place.get(k) for k in ("lines", "brand", "price")):
            continue  # "còn thiếu 2 hộp kia": nói thiếu, món cần thêm nằm ở ý sau
        if cart and re.search(r"\b(?:giu|chi (?:lay|mua))\b", c) and not re.search(r"\bgiu (?:lanh|hang|giup)\b", c):
            kept = in_cart(c)
            same_qty = [x for x, q in cart.items() if q == clause_quantity(c)]
            if len(kept) != 1 and len(same_qty) == 1 and re.search(r"\bthoi\b", whole):
                keep, res["explicit"], res["kept"] = same_qty, True, True  # "thôi khỏi, giữ 4 bịch thôi": bỏ các món còn lại
                res["remove"] += [x for x in cart if x not in same_qty]
                continue
            if re.search(r"\bchi (?:lay|mua)\b", c) and kept and clause_quantity(c) is None and not _is_remove(raw_c, c):
                keep += kept
                res["explicit"] = True
                res["remove"] += [x for x in cart if x not in kept and x not in keep]
                dropping = False
                continue
            if re.search(r"\bgiu\b", c):
                keep += kept
                dropping = False
                if clause_quantity(c) is None or len(in_cart(c)) != 1:
                    continue
        if re.search(r"\b(?:bao nhieu|gia)\b", c) and not re.search(r"\b(?:lay|dat|them|chot|mua|doi|sua|len|thanh)\b", c) and not cart.get(str(last)):
            asked_about = resolve_product(c, catalog, refs, list(cart), allow_bare=False)
            last = str(asked_about[0]["product_code"]) if len(asked_about) == 1 else last
            continue  # "hộp quà bao nhiêu một hộp": hỏi giá, chưa mua
        is_drop = _is_remove(raw_c, c) or dropping and not _BUY_RE.search(c) and not re.search(r"\bla (?:duoc|du|ok|xong)\b|\bgiu\b|\bthoi$", c) and bool(re.match(r"(?:\d|dtnest|khanest|okinawa|khasea|yen|rong|thach|che|sua yen)", c)) and bool(re.search(r"\d|\b(?:dtnest|khanest|okinawa)\b", c)) and any(place.get(k) for k in ("lines", "brand"))
        dropping = is_drop
        if not cart and is_drop and (place.get("lines") or place.get("brand")):
            res["absent"] = True
            continue
        if cart and is_drop:
            if res["absent"] and not any(place.get(k) for k in ("lines", "brand", "size", "price")) and _DEICTIC_RE.search(c):
                continue  # "Bỏ sữa yến ra. Chị không mua cái đó": cái đó là món vừa nói
            pick = pick_ordinal(c, list(cart))
            a = phrase_attrs(c, prices)
            loose = {k: v for k, v in a.items() if k in ("lines", "brand", "size", "flavor", "pack") and v}
            if "che" in (loose.get("lines") or []) and not a.get("kind"):
                loose["lines"] = ["che"]
            hit = [pick] if pick else in_cart(c)
            hit = hit or [x for x in cart if loose and _product_matches(catalog.get_by_code(x), loose)]
            if not hit and loose.get("lines") == ["tre em"]:
                hit = [x for x in cart if "tre em" in normalize_vn(catalog.get_by_code(x)["product_name"])]
            if not hit and not loose and (_DEICTIC_RE.search(c) or a.get("kind") or re.search(r"\b(?:mon|cai)\b", c)):
                kind_hit = [x for x in cart if not a.get("kind") or product_kind(catalog.get_by_code(x)) == a["kind"]]
                if re.search(r"\bhop qua\b", c):
                    gift_hit = [x for x in kind_hit if "hop qua" in normalize_vn(catalog.get_by_code(x)["product_name"] + " " + catalog.get_by_code(x)["unit"])]
                    if gift_hit:
                        kind_hit = gift_hit
                hit = kind_hit if len(kind_hit) == 1 or not (last in cart and _DEICTIC_RE.search(c)) else [last]
            hit = list(dict.fromkeys(hit))
            if not hit and loose:
                res["absent"] = True
            qty = clause_quantity(c)
            if len(hit) > 1 and loose.get("lines") != ["tre em"] and not re.search(r"\bhet\b", c):
                res["unclear"].append(("remove", hit, 0))
            for x in hit if len(hit) == 1 or loose.get("lines") == ["tre em"] or re.search(r"\bhet\b", c) else []:
                res["explicit"] = True
                if qty and qty < cart[x] and not re.search(r"\bhet\b", c):
                    res["set"][x] = cart[x] - qty
                else:
                    res["remove"].append(x)
            continue
        cut = re.search(rf"\b(?:bot|giam) (?:lai |di |cho \w+ )?(\d{{1,3}}) ?(?:{_UNITS})?\b", c)
        if cut and cart and not re.search(r"\bcon (?:lai )?\d|\bp\d|\bgiam \d+ phan tram", c):
            hit = in_cart(c) or (list(cart) if len(cart) == 1 else [])
            if not hit and (unit := phrase_attrs(c, prices).get("kind")):  # "bớt 1 hũ yến": trong giỏ chỉ có một món bán theo hũ
                same = [x for x in cart if product_kind(catalog.get_by_code(x)) == unit]
                hit = same if len(same) == 1 else []
            hit = hit or ([last] if last in cart else [])
            if len(hit) == 1:
                left = cart[hit[0]] - int(cut.group(1))
                res["explicit"] = True
                last = hit[0]
                if left > 0:
                    res["set"][last] = left
                else:
                    res["remove"].append(last)
                continue
        qty = clause_quantity(c)
        if qty is not None and not re.search(r"\b(?:gia|bao nhieu|tinh|giam|tang|duoc|neu|co|muon thu)\b", c) and not _QUESTION_RE.search(c.replace("khong duong", "")) and len(c.split()) <= 9 and "hỏi" not in raw_c and re.search(rf"\d (?:{_UNITS})\b", c) and (any(place.get(k) for k in ("lines", "brand")) or not re.search(r"\bloai\b", c)):
            res["plain"] = True  # nói thẳng "10 hũ DTNest không đường": là chọn mua
        if qty is None:
            # Nhắc tên món mà không có số: nhớ lại để ghép với "lấy 2 hũ" ở ý sau
            named = resolve_product(c, catalog, refs, list(cart), allow_bare=False)
            code = named[0]["product_code"] if len(named) == 1 else pick_ordinal(c, refs)
            if code:
                last = code
                if re.search(r"\b(?:lay|chot|them)\b", c) and len(named) == 1 and (place.get("price") and place.get("lines") or place.get("kind") in ("hop", "loc", "khay")) and not _QUESTION_RE.search(c.replace("khong duong", "")) and not re.search(r"\b(?:neu|dinh|muon|tinh)\b", c):
                    res["set"].setdefault(code, cart.get(code) or 1)  # "mẹ lấy hộp 290": một hộp
                    res["explicit"] = True
                    continue
                if re.search(r"\b(?:lay|mua|dat|them|chot)\b", c) and not re.search(r"\b(?:gia|bao nhieu|nao|gi|khac)\b", c):
                    res["named"].append(code)
            continue
        if not 0 < qty <= 999:
            continue
        found = resolve_product(c, catalog, refs, list(cart), focus=last)
        kinds_in = {product_kind(catalog.get_by_code(x)) for x in cart}
        if place.get("lines") and not place.get("kind") and len(kinds_in) == 1 and kinds_in != {"hu"} and not any(p["product_code"] in cart for p in found):
            same_pack = resolve_product(f"{c} {next(iter(kinds_in))}", catalog, refs, list(cart), allow_bare=False)
            found = same_pack if len(same_pack) == 1 else found  # đơn toàn hộp quà, "thêm 1 đông trùng" là hộp đông trùng
        box5 = catalog.get_by_code("DT-RH100")
        if box5 and re.search(r"\brong nho 5 goi (?:do|ay|nay|kia|hoi nay)\b|\b5 goi (?:do|ay|nay|kia)\b.*\brong nho\b", c) and "zip" not in c:
            found, qty = [box5], 1  # "rong nho năm gói đó": hộp 5 gói vừa kể
        if len(found) != 1:
            res["unclear"].append(("add", [p["product_code"] for p in found], qty))
            continue
        code = last = found[0]["product_code"]
        wrong_pack = [x for x in cart if x != code and x in {str(p["product_code"]) for k in ("hop", "loc", "khay", "hu") for p in sibling_products(found[0], k, catalog)}]
        if len(wrong_pack) == 1 and cart[wrong_pack[0]] == qty and re.search(r"^khong\b(?! duong)|\ble thoi\b|\bkhong phai\b|\bco ma\b", whole) and not re.search(r"\bthem\b", whole):
            res["remove"].append(wrong_pack[0])  # "không, 2 hũ lẻ thôi": em lấy nhầm hộp, đổi lại hũ
        if re.search(r"(?<!giam )\bthem\b|\bnua\b", c) and code in cart and not _SET_RE.search(c):
            qty += cart[code]
        res["set"][code] = qty
    if fixing and cart and res["set"] and not swapped and not re.search(r"(?<!giam )\bthem\b", whole):
        # "Sai rồi, sửa thành ..., giữ ...": đơn là đúng những món khách vừa kể
        told = set(res["set"])
        kinds = {product_kind(catalog.get_by_code(x)) for x in told - set(cart)}
        only = len(told) >= 2 or bool(re.search(r"\b(?:chi (?:mua|lay)|bo het)\b", whole)) and not re.search(r"\bbot\b", whole)
        if re.search(r"\bbot\b", whole) and told <= set(cart):
            kinds = set()  # "chỉ lấy 1 hũ tứ vị thôi, bớt 1 hũ": chỉ sửa số lượng tứ vị, không đụng món khác
        res["remove"] += [x for x in cart if x not in told and (only or product_kind(catalog.get_by_code(x)) in kinds)]
        res["explicit"] = True
    fresh = [x for x in res["set"] if x not in cart]
    if cart and res["set"] and re.search(r"\b(?:doi|thay) (?:ca |het |toan bo )?(?:gio|don)\b.*\b(?:sang|qua|thanh|bang)\b", whole):
        res["remove"], res["explicit"] = [x for x in cart if x not in res["set"]], True
    if len(cart) == 1 and len(fresh) == len(res["set"]) == 1 and not swapped and not res["remove"] and re.search(r"\b(?:doi|chuyen|thay)\b.*\b(?:sang|qua|thanh|lay)\b", whole) and not re.search(r"\b(?:them|dia chi)\b", whole):
        res["remove"], res["explicit"] = list(cart), True  # "đổi sang cái rẻ hơn, vẫn 3 hũ"
    res["remove"] = [x for x in dict.fromkeys(res["remove"]) if x not in res["set"] and x not in keep]
    res["focus"] = last
    return res


# ---------- Tên người nhận, địa chỉ ----------
_NAME_TAIL = frozenset(
    "nhé nha nhe ạ a á em oi ơi con cháu chau cô co thôi thoi đó do nè ne nghen luôn luon đi di shop bạn giúp với ấy nhỉ hihi bác chú anh chị nhen mà".split()
)
_NAME_BAD = frozenset(
    "sao lại thế gì không ko mua đơn hàng cho hỏi giao phí giá đặt tiền nhất nhát nhiêu sửa đổi sản phẩm món loại này đó tôi người nhận một hộp hũ lốc khay gói địa chỉ số điện thoại "
    "đúng chốt xác lấy thêm đắt rẻ bao lâu khi nào được có mã giảm ship yêu cầu trả nhưng đừng chữ bị vậy rồi nhầm chào alo".split()
)
_SURNAMES = frozenset(
    "nguyen tran le pham hoang huynh phan vu vo dang bui do ho ngo duong ly dinh truong lam mai cao doan trinh ta luong luu to ha quach thai chau dao".split()
)
_PRODUCTISH_RE = re.compile(
    r"\b(?:khanest|dtnest|okinawa|khasea|rong nho|thach|duong phen|khong duong|tu vi|dong trung|canxi|taurine|hop qua|loc|khay|baby joy|tre em|yen chung|sua yen|che yen|gia|mua|lay|dat|ship|cam on|bieu|san pham|hang)\b"
)


_PLACE_NAME_RE = re.compile(r"\b(?:cam (?:lam|ranh|duc|hai)|dien khanh|ninh hoa|van ninh|van gia|khanh (?:vinh|son|hoa)|nha trang|vinh (?:hai|phuoc|nguyen|truong|hoa|phuong|thai|luong|ngoc|hiep|trung|thanh)|phuoc (?:hai|long|tien|hoa|tan|dong)|da (?:lat|nang)|ha noi|sai gon|hcm|binh (?:duong|dinh|thuan)|ninh thuan|phu yen|dak lak|hue|can tho|vung tau|dong nai|lam dong|gia lai|quang (?:nam|ngai))\b")


_SURNAME_WORDS = frozenset(
    "nguyen tran le pham hoang huynh phan vu vo dang bui do ho ngo duong ly dinh truong lam mai dao doan trinh ha luong luu cao chau ta to thai quach tang".split()
)


def clean_person_name(raw: str | None) -> str | None:
    """Giữ đúng phần tên: "là Nguyễn Thị Yến em ơi" -> "Nguyễn Thị Yến"; câu nói thường -> None."""
    s = unicodedata.normalize("NFC", str(raw or "")).strip()
    if re.search(r"[<>{}$\\|`\"]|--", s):
        return None  # mã HTML/SQL/script không phải tên người
    s = re.split(r"[.,;:!?\n()]", s)[0].strip()
    s = re.split(r"\s+(?:ở|tại)\s", s)[0].strip()  # "Đức ở Long An": chỉ lấy phần tên
    s = re.sub(r"^(?:(?:của\s+)?(?:bà|cô|chú|bác|ông|anh|chị|em|mình|tôi|mệ|cháu|người nhận)\s+)?(?:tên\s+)?là\s+|^(?:toi|minh|em|ten) la\s+|^(?:đầy đủ|tui|ghi(?: tên)?|thành|sang|qua)\s+", "", s, flags=re.IGNORECASE)
    s = re.split(r"\s+(?:sdt|sđt|đt|dt|số|so dien thoai)\b", s, flags=re.IGNORECASE)[0]
    s = re.sub(r"\s+(?:đầy đủ|thôi nghen|nghen|hỉ|hí)\b.*$", "", s)
    s = re.sub(r"^(?:giao|gửi|ship)(?:\s+(?:hàng|cho|tới))*\s+(?=[A-ZĐÀ-Ỹ]|(?:chị|anh|cô|chú|bác|bà|ông)\s)(?:(?:chị|anh|cô|chú|bác|bà|ông)\s+)?", "", s)  # "giao Phương"
    if s != str(raw or "").strip() and re.match(r"(?:giao|gửi|ship)\b", str(raw).strip()) and _PLACE_NAME_RE.search(normalize_vn(s)):
        return None  # "ship Cam Lâm" là nơi giao
    s = re.sub(r"^(?:chị|anh|cô|chú|bác|bà|ông)\s+(?=[A-ZĐÀ-Ỹ])", "", s)  # câu đáp đã có "anh/chị"
    words = s.split()
    if len(words) > 1 and words[0] in ("tên", "ten", "Tên", "Ten"):
        words = words[1:]
    if len(words) > 2 and words[0][:1].isupper() and words[1].lower() in ("ngay", "đầu", "mà", "trong", "viết", "chứ", "rồi") and words[1].islower():
        words = words[:1]  # "tên Lộc ngay đầu câu đó"
    lead = next((i for i, w in enumerate(words) if not w[:1].isupper()), len(words))
    if lead >= 2 and lead < len(words) and words[lead].lower() in _NAME_TAIL | {"ghi", "số", "sđt", "nhận", "điện"}:
        words = words[:lead]  # "Lê Thị Hai cháu ghi hộ bà nhé"
    while len(words) > 1 and words[-1].lower() in _NAME_TAIL and words[-1].islower():
        words.pop()
    low = [w.lower() for w in words]
    if re.search(r"\b(?:giữ nguyên|như cũ|không đổi|vẫn vậy)\b", " ".join(low)):
        return None
    titled_full = bool(low) and (normalize_vn(low[0]) in _SURNAME_WORDS or len(low) >= 3 and low[1] in ("thị", "văn")) and (
        len(words) >= 2 and all(w[:1].isupper() for w in words) or len(words) >= 3 and all(w.islower() for w in words)
    )  # "Tran Quoc Bao", "tran quoc bao": họ tên đủ, chữ "bao" là tên chứ không phải "bao nhiêu"
    if not 1 <= len(words) <= 6 or (any(w in _NAME_BAD for w in low) and not titled_full) or (len(words) == 1 and low[0] in _NAME_TAIL):
        return None
    name = " ".join(words)
    if re.search(r"[^\w\s.'\-]", name) or not re.search(r"[^\W\d_]", name) or re.search(r"(?<![^\W\d_])'|'(?![^\W\d_])", name):
        return None  # tên chỉ gồm chữ, dấu cách, chấm, gạch nối, dấu nháy giữa chữ
    return name


_ADDR_PLACE_RE = re.compile(
    r"\b(?:duong|pho|phuong|xa|quan|huyen|tp|thanh pho|thon|ap|xom|hem|ngo|kiet|chung cu|toa|khach san|resort|so nha|nha trang|khanh hoa|da lat|ha noi|sai gon|ho chi minh|hcm|can tho|da nang|cam ranh|ninh hoa|dien khanh|tinh|long an|long chau|chau doc|chau thanh|long xuyen|binh duong|dong nai|tay ninh|tien giang|ben tre|vinh long|tra vinh|dong thap|an giang|kien giang|ca mau|bac lieu|soc trang|hau giang|binh phuoc|binh thuan|ninh thuan|lam dong|dak lak|dak nong|gia lai|kon tum|phu yen|binh dinh|quang ngai|quang nam|quang tri|quang binh|ha tinh|nghe an|thanh hoa|ninh binh|nam dinh|thai binh|hai phong|hai duong|hung yen|bac ninh|bac giang|quang ninh|lang son|thai nguyen|vinh phuc|phu tho|hoa binh|son la|lai chau|dien bien|lao cai|yen bai|tuyen quang|ha giang|cao bang|bac kan|ha nam|vung tau|ba ria|bien hoa|thu duc)\b"
)
_ADDR_BASIC_RE = re.compile(
    r"\b(?:duong|pho|phuong|xa|quan|huyen|tp|thanh pho|thon|ap|xom|hem|ngo|kiet|chung cu|toa|khach san|resort|so nha|nha trang|khanh hoa|da lat|ha noi|sai gon|ho chi minh|hcm|can tho|da nang|cam ranh|ninh hoa|dien khanh|tinh)\b"
)  # bản gốc, không kể tên tỉnh trơn
_ADDR_BAD_RE = re.compile(
    r"\b(?:bao nhieu|tinh sao|duoc khong|co khong|phi|ma giam|sua ten|ten nguoi|the nao|may gio|bao lau|khi giao|truoc khi|khong co|tinh tien|thanh toan|may ngay|suy nghi|tuoi|gia sao|hu le|het dau|giam gia|o dau|dong y|chot don)\b"
)
_ADDR_TAIL_RE = re.compile(
    r"(?:[\s,]+(?:nha|nhé|nhe|nghen|nhen|hỉ|hí|dùm|giùm|chau|oi|vậy|ạ|á|nè|đó|thôi|luôn|giúp|chứ|em|con|cháu|cô|shop|ơi|bạn|với|hihi|nhỉ|hén|chị|anh|bà|ông|mình|đi|e|a|hộ|nhá|tui|giúp))+$", re.IGNORECASE
)
_HOUSE_RE = re.compile(  # số nhà đứng đầu cụm hoặc sau từ dẫn, không phải số lượng hay giá tiền
    r"(?:(?<=^)|(?<=[,\n(])|(?<=[,\n] )|(?<=\bở )|(?<=\bsố )|(?<=\bnhà )|(?<=\bvề )|(?<=\btới )|(?<=\bđến )|(?<=\blà )|(?<=\bchỉ )|(?<=\bchi )|(?<=: )|(?<=\btại )|(?<=\bgiao )|(?<=\bthành )|(?<=\bsang )|(?<=\bnhận )|(?<=\. )|(?<=  ))(?:số\s*(?:nhà\s*)?)?\d+[A-Za-z]?(?:/\d+\w?)*\s+(?!(?:tặng|hũ|hủ|hộp|lốc|khay|gói|túi|chén|ngàn|nghìn|k|giờ|ngày|món|tháng|tuổi|người|hu|hop|loc|lọ|phần|đơn|ngan|nghin|gio|mon|goi|giùm|dùm|gium|coi|cái|cai|đi|di|nhé|nhe|nha|thôi|thoi|nữa|nua|là|thì|cũng)\b)[^\W\d_].*",
    re.IGNORECASE | re.DOTALL,
)


_ADDR_NOISE_SEG_RE = re.compile(
    r"^(?:(?:roi|va|a|thi|nho|co gi|luc|khi) )*(?:(?:anh|chi|em|minh|toi|tui|co|chu|bac) (?:dinh|tu|se|gui|nho|dan|muon|can|o nha|vang|di|ban|lay|dat|chua|dang|thich)\b|tai xe|shipper|dan\b|dung (?:bam|goi|giao|de|quen)|"
    r"de (?:o|anh|chi|em|minh|lai|truoc|cho)\b|goi (?:truoc|dien|cho|so)\b|lien he\b|lh\b|(?:dt|sdt|tel|so dt|so dien thoai)\b|\d{7,}|bam chuong|ghi chu|dau moi\b|em ghi\b|giao (?:truoc|sau|gio|buoi)\b|gio hanh chinh\b|gio lam viec\b|ngoai gio\b|khong nghe may\b)"
)


def scrub_address(raw: str | None) -> str | None:
    """Lời dặn tài xế, câu kể của khách nằm cạnh địa chỉ thì bỏ ra ("…, TP.HCM, Anh định tự nhận", "nhan nhe, gui toi 66 …")."""
    s = str(raw or "").replace("đường\u2005", "").strip(" ,.-:")
    s = re.sub(r"\s+(?:thì|thi)\s+(?:gọi|goi|nhắn|nhan|alo|báo|bao)\b.*$", "", s, flags=re.IGNORECASE)
    if re.match(r"^\d+\s*(?:cây|gói|hũ|chén|hộp)\b", s, re.IGNORECASE):
        return None  # quy cách trong tên món ("15 cây/Hộp"), không phải số nhà
    lead = re.match(r"^[^\d]*(?:TEST\b[^,]*,)?[^\d]*?\b(?:gửi|gui|giao|ship|nhận|nhan)(?:\s+(?:hàng|hang|tới|toi|đến|den|về|ve|ở|o|tại|tai))*\s+(?=(?:số\s+|so\s+)?\d+\w*(?:/\d+\w*)*\s+[^\W\d])", s, re.IGNORECASE)
    if lead and "TEST" in lead.group(0):
        s = s[lead.end():]
    parts = [x.strip() for x in re.split(r"[,\n]", s)]
    kept: list[str] = []
    for part in parts:
        if _ADDR_NOISE_SEG_RE.match(normalize_vn(part)):
            if kept:
                break
            continue
        kept.append(part)
    s = ", ".join(x for x in kept if x)
    s = re.sub(r"\s+(?:nhe|nhé|nha|nghen|hen)\s+(?:shop|em|anh|chị|bạn)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+(?:dặn|dan)\s+(?:tài xế|tai xe|shipper).*$", "", s, flags=re.IGNORECASE)
    return s.strip(" ,.-:") or None


_PLACE_WORDS_VI = {  # chữ chỉ nơi ở viết đúng dấu; "quân", "quán", "quản" không phải "quận"
    "quan": "quận", "xa": "xã", "ngo": "ngõ", "ap": "ấp", "toa": "tòa toà", "tinh": "tỉnh", "pho": "phố", "duong": "đường duong", "phuong": "phường phuong",
    "huyen": "huyện huyen", "thon": "thôn thon", "xom": "xóm xom", "hem": "hẻm hem", "kiet": "kiệt kiet",
}
_CHAT_START_RE = re.compile(r"(?:chơi|choi|xem|nghe|đá|đi|hôm|hom|bữa|(?:đi|di) (?:chơi|choi|nhậu|nhau|đá|da|ăn|an|uống|uong|xem|làm|lam|học|hoc|ngủ|ngu|cà phê|ca phe))(?![^\W_])")
_TELLING_RE = re.compile(r"(?:(?:mai|nay|hôm nay|hom nay|tối|chiều|sáng) )?(?:anh|chị|em|mình|tôi|tui|cô|chú|bác|bà|ông|vợ anh|chồng chị) (?:mới|đang|sắp|định|đã|sẽ|vừa|hay|từng|thích|muốn|không|có|cũng|đi|đến|chưa|rảnh|bận|moi|dang|sap|dinh|se|vua|tung|thich|muon|khong|cung|di|chua|ranh|ban)(?![^\W_])")
_CHAT_END_RE = re.compile(r"(?<![^\W_])(?:không|khong|hông|hong|hok|hem|ko|gì|nào|chơi|choi|lắm|quá|ghê)$")


_PERSON_LEAD = frozenset(  # họ thường gặp và chữ lót/tên đứng đầu: "Thanh Hà", "Kim Liên" có thể là người
    "nguyễn trần lê phạm hoàng huỳnh phan vũ võ đặng bùi đỗ hồ ngô dương lý đinh trương lâm mai đào đoàn trịnh hà lương lưu cao châu tạ tô thái quách tăng "
    "kim ngọc bảo gia hồng mỹ minh thanh thu thúy thùy tuấn văn thị xuân quang quốc phương phượng hoài khánh diệu tuyết bích anh đức hải hữu công thành trọng việt như".split()
)
_PERSON_LEAD_PLAIN = frozenset(normalize_vn(w) for w in _PERSON_LEAD)


def place_or_person(text: str | None) -> str:
    """"place": chắc chắn là nơi ("Ninh Xuân", "Đà Lạt"); "maybe": xã trùng tên người ("Thanh Hà"); "": không có trong danh mục."""
    hits = find_place(text or "")
    if not hits:
        return ""
    words = unicodedata.normalize("NFC", text or "").lower().split()
    if any(p.level == "tinh" for p in hits):
        return "place"
    lead = words[0] in _PERSON_LEAD or words[0].isascii() and words[0] in _PERSON_LEAD_PLAIN
    return "maybe" if len(words) == 1 or lead else "place"


_NEVER_IN_NAME = frozenset(  # chữ không bao giờ nằm trong tên người, xét đúng dấu
    "đi đang làm rảnh bận quá trời đẹp mới về ăn ngủ chơi buồn vui học nghe biết thích muốn cần chưa rồi xong lắm ghê ngon nhanh lâu chậm tới đến đây kia nào gì sao vì nên nếu "
    "cũng vẫn còn nữa hết xin nhờ gửi gởi trả bán tìm chờ đợi hỏi nói kêu nghĩ thấy khách quen hàng tiệm quán nhà bạn vợ chồng hôm mai mốt lát tí xíu chút khỏi miễn cả mấy nhiều ít "
    "dang ranh qua roi khong duoc nhanh lau cham muon thich".split()
) - {"mai", "ngủ"}


_MORE_GIVEN = frozenset("anh khoi tram nguyet ngan diep thy nghi khang khiem kien lam nguyen hoang tuong nhat nhut thien ky dan dang han uyen thu tho sang tin loi trung vuong".split())


def is_said_name(name: str, *, with_contact: bool = False) -> bool:
    """Tên khách gửi không kèm nhãn "tên": phải có họ hoặc tên người Việt, hoặc viết hoa từng chữ; không nhận lời nói ("đang đi làm")."""
    words = unicodedata.normalize("NFC", name or "").split()
    if not words or words[0] == "TEST":
        return bool(words)
    low = [w.lower() for w in words]
    if any(w in _NEVER_IN_NAME for w in low) or re.search(r"\b(?:đông trùng|tứ vị|đường phèn|rong nho)\b", " ".join(low)) or _TELLING_RE.match(" ".join(low)):
        return False
    capital = all(w[:1].isupper() for w in words)
    if len(words) == 1 or capital and (with_contact or "".join(low).isascii()):
        return True  # "Khôi"; "Anna Smith"; "Dũng Mẫu, 09…, 14 Lê Lợi": đi kèm SĐT/địa chỉ
    lead = low[0] in _PERSON_LEAD or low[0].isascii() and low[0] in _PERSON_LEAD_PLAIN
    return normalize_vn(low[0]) in _SURNAME_WORDS or normalize_vn(low[-1]) in _GIVEN_NAMES | _MORE_GIVEN or lead and capital


def is_chat_not_place(text: str) -> bool:
    """Câu không có số nhà mà chỉ là lời nói chuyện ("Chơi liên quân không"): không được ghi thành địa chỉ."""
    low = unicodedata.normalize("NFC", text or "").lower().strip(" .,!?")
    if re.search(r"\d", low):
        return False
    if _CHAT_START_RE.match(low) or _TELLING_RE.match(low) or _CHAT_END_RE.search(low):
        return True
    words = re.findall(r"[^\W_]+", low)
    plain = [normalize_vn(w) for w in words]
    if not _ADDR_PLACE_RE.search(" ".join(plain)) or words == plain:
        return False
    right = " ".join("-" if n in _PLACE_WORDS_VI and w not in _PLACE_WORDS_VI[n].split() else n for w, n in zip(words, plain))
    return not _ADDR_PLACE_RE.search(right) and not all(w[:1].isupper() for w in re.findall(r"[^\W\d_]+", text))


def clean_address(raw: str | None) -> str | None:
    """Giữ đúng phần địa chỉ, bỏ lời nói kèm; câu hỏi hay lời dặn -> None."""
    s = re.sub(r"[<>{}$\\|`]", "", unicodedata.normalize("NFC", scrub_address(raw) or "")).strip(" ,.-:/")[:200]
    s = re.sub(r"[,;\s]+(?:(?:liên hệ|lien he|lh)\s+)?(?:(?:qua|bằng|qua địa chỉ)\s+)?(?:e-?mail|gmail|mail)?\s*:?\s*[\w.+-]+@[\w-]+(?:\.[\w-]+)+.*$", "", s, flags=re.IGNORECASE)  # email không phải địa chỉ
    s = re.split(r"[,\s]+giúp\s+(?:chị|anh|mình|em|tôi|tui|cô|chú)(?:\s+(?:nhé|nha|với|ạ))?(?:[,.\s]|$)", s, maxsplit=1, flags=re.IGNORECASE)[0]  # "…, TP.HCM giúp chị nhé, chị gửi cho người thân"
    if re.fullmatch(r"\d+\s*(?:đứa|con|bé|người|bạn|cháu|em)\b.*", s, re.IGNORECASE):
        return None  # "nhà 3 đứa" là số người, không phải địa chỉ
    if re.search(r"[,;]\s*(?:người nhận|nguoi nhan)\b", s, re.IGNORECASE):
        s = re.split(r"[,;]\s*(?:người nhận|nguoi nhan)\b", s, maxsplit=1, flags=re.IGNORECASE)[0].strip(" ,.-:")  # "Kon Tum, người nhận Hạnh": phần sau là tên
    labels = list(re.finditer(
        r"\b(?:địa chỉ|dia chi|đ/c)\b\s*(?:(?:mới|nhận hàng|giao hàng|nhận|giao|là|ở|thành|sang|của (?:mình|chị|anh|cô|bà|em))(?=[\s:])\s*)*[:\-]?\s*", s, flags=re.IGNORECASE
    ))
    if labels and len(s) - labels[-1].end() >= 5 and (re.search(r"\d", s[labels[-1].end():]) or _ADDR_PLACE_RE.search(normalize_vn(s[labels[-1].end():]))):
        s = s[labels[-1].end():]
    s = re.sub(
        r"^[^\d,]{0,40}?(?<![^\W\d_])(?:ở|tại|về|tới|đến|là|qua|nhận|giao|sang|thành)\s+(?=(?:s[ốo]\s*(?:nhà\s*)?)?\d|(?:đường|hẻm|ngõ|thôn|xóm|ấp|khách sạn|chung cư|quận|quan|phường|phuong|huyện|huyen|thành phố|tp\.?|tỉnh|tinh|xã|xa)\b)",
        "", s, flags=re.IGNORECASE,
    )
    had_prefix = False
    if not re.search(r"\d", s):
        placed = re.match(r"(?:(?:ông|bà|cô|chú|bác|chị|anh|mệ|tui|tôi|mình|em|nhà)\s+)?(?:ở|tại|về)\s+([^\W\d_].*)$", s)
        if placed and len(placed[1].split()) <= 5 and (_ADDR_PLACE_RE.search(normalize_vn(placed[1])) or re.match(r"(?:ở|tại|về)\b", s)):
            s, had_prefix = placed[1], True  # "ở Long Châu", "tôi ở Bình Dương"
    deep = _HOUSE_RE.search(s)
    if deep and deep.start() > 0 and not re.search(r"\d", s[: deep.start()]) and not _ADDR_PLACE_RE.search(normalize_vn(s[: deep.start()])):
        head = re.search(r"\bsố(?: nhà)?\s*$", s[: deep.start()], re.IGNORECASE)
        s = (head.group(0) if head else "") + deep.group(0)  # "chị đi làm mất, đổi giao số 8 đường ...": bỏ lời kể phía trước
    s = re.split(r"\s+(?:thay(?: cho)?|chứ không phải)\s+(?:địa chỉ|dia chi|chỗ|nhà)\b", s)[0]
    s = re.split(r"\s+cho\s+(?:(?:chị|anh|cô|chú|bác|bà|ông|bạn)\s+)?(?=[A-ZĐÀ-Ỹ][^\W\d_]*(?:\s+[A-ZĐÀ-Ỹ][^\W\d_]*){0,3}\s*[,:.-]?\s*(?:0\d{9}|$))", s)[0]  # "ship 8 Trần Phú cho chị Thảo"
    s = re.split(r"\s(?:con|cháu|em|shop|bạn) ơi\b|\s(?:cháu|con|em) ghi\b", s)[0]
    s = re.split(r"[,\s]+(?:đổi|sửa) (?:lại )?(?:địa chỉ|giúp|giùm|hộ)\b|\s(?:cô|chú|shop|bạn|chị|anh) ghi\b", s)[0]
    s = re.sub(r"^(?:gửi|giao|ship)(?: hàng| hết| cả \d+)?(?: về| tới| đến| qua)?\s+(?=(?:số )?\d)", "", s, flags=re.IGNORECASE)
    s = re.split(r"[?!;\n]|(?<=[^\W\d_]{3})\.\s", s)[0]
    s = s if "(" in s else re.split(
        r"[\s,]+(?:mà|gọi|nhớ|cứ|sđt|sdt|số điện thoại|điện thoại|người nhận|trước khi|trước \d|sau \d|lúc \d|khi nào|giao (?:lúc|trước|sau|giờ|buổi|giúp)|phí ship|ship|mấy giờ|con giao|em giao|cháu giao|trả tiền|thanh toán|giao)\b",
        s, flags=re.IGNORECASE,
    )[0]
    s = re.sub(r"[\s,]+(?:số|sđt|sdt|đt)(?:\s+0[\d .]{5,})?\s*$", "", s, flags=re.IGNORECASE)
    s = _ADDR_TAIL_RE.sub("", s).strip(" ,.-:")
    n = normalize_vn(s)
    if re.match(r"(?:ten|ho ten|nguoi nhan)\b", n):
        return None  # "ten linh" là tên người
    if re.match(r"(?:duong phen|khong duong|tu vi|dong trung)\b", n) or re.search(r"\b(?:khanest|dtnest|baby joy)\b", n) and not re.search(r"\d", s):
        return None  # "đường phèn khanest lốc" là tên món
    if re.search(r"\d\s*(?:hũ|hủ|hộp|lốc|khay|gói|túi|chén|thố|phần trăm|%|ngàn|nghìn|ngan|nghin|k)(?![^\W_])", s, re.IGNORECASE) or re.search(r"\b(?:tên|coi có)\b", s, re.IGNORECASE):
        return None
    if re.search(r"(?<![^\W_])(?:hỏi|nhầm|chốt|đuôi|mua|ngâm|giảm|kiêng|ăn|uống)(?![^\W_])", s, re.IGNORECASE) or re.match(r"(?:ông|bà|cô|chú|bác|chị|anh|mệ|tui|tôi) ở ", s, re.IGNORECASE) and not re.search(r"\d", s):
        return None
    if re.search(r"\b(?:duoc khong|co giao|co ship|bao nhieu|may gio|nhu cu|giu nguyen|khong doi|van vay)\b", talk_norm(s)) or re.search(r"\bpremium\b|\d (?:thuong|loai|mon|cai)\b", n):
        return None
    if not re.search(r"\d", s) and not (had_prefix and len(n.split()) >= 2) and (len(n.split()) < 2 or not _ADDR_PLACE_RE.search(n) and re.search(r"\b(?:noi|thay|nay gio|vua|hoi|dau|sao|khong|nghe|doc|ghi|goi|lay|can|muon|cam on|ba|me|con|chau)\b", n)):
        return None
    if len(s) < 5 or _ADDR_BAD_RE.search(normalize_vn(re.sub(r"\bPhi (?=[A-ZĐÀ-Ỹ])", "", s))) or re.match(r"^(?:goi truoc|giup|thoi|khong|sau \d|chieu|sang mai|moi ngay|gio hanh chinh|gio lam viec|ngoai gio|buoi (?:sang|trua|chieu|toi))\b", n):
        return None
    if not re.search(r"\d", s) and not _ADDR_PLACE_RE.search(n) and len(n.split()) > 6:
        return None
    return None if is_chat_not_place(s) else s


_GUEST_TERMS = ("anh", "chị", "bạn", "cô", "chú", "bác")
_SELF_VERBS = (
    r"muốn|muon|mua|lấy|lay|đặt|dat|cần|can|có|co|tên|ten|là|la|ở|o|đang|dang|mới|moi|"
    r"phân vân|phan van|tư vấn|tu van|hỏi|hoi|xem|thích|thich|nhờ|nho|chốt|chot|tìm|tim|chọn|chon|dùng|dung|"
    r"uống|uong|ăn|an|bị|bi|cảm ơn|cam on|biếu|bieu|tặng|tang|ngó|ngo|muốn mua|"
    r"gửi|gui|định|dinh|tính|tinh|xin|đổi|doi|bỏ|bo|thêm|them|sửa|sua|hủy|huy"
)
_SELF_PREP = r"cho|giúp|giup|giùm|gium|nhờ|nho|gửi|gui|tư vấn cho|tu van cho|báo cho|bao cho|tính cho|tinh cho"
_SELF_POSS = (
    r"tên|ten|nhà|nha|vợ|vo|chồng|chong|mẹ|me|ba|bố|bo|"
    r"ông nội|ong noi|bà nội|ba noi|ông ngoại|ong ngoai|bà ngoại|ba ngoai|"
    r"ông|ong|bà|ba|con|bé nhà|be nha|sđt|sdt|địa chỉ|dia chi"
)

_WHO_FEMALE = re.compile(
    rf"(?<![\w])(?:(?:chị|chi)\s+(?:{_SELF_VERBS})\b"
    rf"|(?<!biếu\s)(?<!tặng\s)(?<!bieu\s)(?<!tang\s)(?:{_SELF_PREP})\s+(?:chị|chi)\b(?!\s+(?:(?-i:[A-ZĐÀ-Ỹ])|ấy|ay|gái|gai|dâu|dau))"
    rf"|(?:{_SELF_POSS})\s+(?:chị|chi)\b)",
    re.IGNORECASE,
)
_WHO_MALE = re.compile(
    rf"(?<![\w])(?:(?:anh)\s+(?:{_SELF_VERBS})\b"
    rf"|(?<!biếu\s)(?<!tặng\s)(?<!bieu\s)(?<!tang\s)(?:{_SELF_PREP})\s+(?:anh|a)\b(?!\s+(?:(?-i:[A-ZĐÀ-Ỹ])|ấy|ay|trai|em|chị|chi))"
    rf"|(?:{_SELF_POSS})\s+(?:anh|a)\b"
    rf"|(?:^|[,;.!?]\s*|\bch[aà]o\s+(?:shop|em|ad)\s*,?\s*)a\s+(?:muốn|muon|mua|lấy|lay|đặt|dat|cần|can|có|co|ở|o|tên|ten|hỏi|hoi|xem|chốt|chot)\b)",
    re.IGNORECASE,
)
_WHO_CO = re.compile(
    rf"(?<![\w])(?:cô\s+(?:\d{{2}}\s*(?:tuổi|tuoi)|{_SELF_VERBS}|lớn tuổi|lon tuoi|già|gia)\b"
    rf"|(?<!biếu\s)(?<!tặng\s)(?<!mua\s)(?:{_SELF_PREP})\s+cô\b(?!\s+(?:giáo|gái|ấy|dâu|chú|(?-i:[A-ZĐÀ-Ỹ])))"
    rf"|(?:tên|nhà|ông nhà|cháu nhà|con)\s+cô\b)",
    re.IGNORECASE,
)
_WHO_CHU = re.compile(
    rf"(?<![\w])(?:chú\s+(?:\d{{2}}\s*(?:tuổi|tuoi)|{_SELF_VERBS}|lớn tuổi|lon tuoi|già|gia)\b"
    rf"|(?<!biếu\s)(?<!tặng\s)(?<!mua\s)(?:{_SELF_PREP})\s+chú\b(?!\s+(?:ý|thích|ấy|rể|bác|(?-i:[A-ZĐÀ-Ỹ])))"
    rf"|(?:tên|nhà|vợ|con)\s+chú\b)",
    re.IGNORECASE,
)
_WHO_BAC = re.compile(
    rf"(?<![\w])(?:bác\s+(?:\d{{2}}\s*(?:tuổi|tuoi)|{_SELF_VERBS}|lớn tuổi|lon tuoi|già|gia)\b"
    rf"|(?<!biếu\s)(?<!tặng\s)(?<!mua\s)(?:{_SELF_PREP})\s+bác\b(?!\s+(?:sĩ|sỹ|ấy|gái|trai|(?-i:[A-ZĐÀ-Ỹ])))"
    rf"|(?:tên|nhà|con|cháu)\s+bác\b)",
    re.IGNORECASE,
)
# Khách tự xưng "em" -> bot xưng "em", gọi khách "bạn". Tránh nhầm khách gọi bot là "em" ("không em?", "cảm ơn em", "em ơi", "trẻ em", "em bé")
_WHO_EM_SELF = re.compile(
    rf"(?<![\w])(?:(?<!trẻ\s)(?<!tre\s)(?<!anh\s)(?<!chị\s)(?<!cảm ơn\s)(?<!cam on\s)(?<!nhé\s)(?<!nha\s)(?<!nhe\s)(?<!không\s)(?<!khong\s)(?:em)\s+(?:{_SELF_VERBS})\b"
    rf"|(?<!trẻ\s)(?<!tre\s)(?:cho|giúp|giup|giùm|gium|gửi|gui|tư vấn cho|tu van cho|báo cho|bao cho|tính cho|tinh cho)\s+(?:em|e)\b(?!\s+(?:bé|be|ơi|oi|xin|gửi|tư vấn|báo))"
    rf"|(?:tên|nhà|mẹ|me|ba|bố|bo|ông bà|ong ba|bé nhà|be nha|con|vợ|vo|chồng|chong)\s+em\b(?!\s+(?:bé|be))"
    rf"|(?:^|[,;.!?]\s*|\bch[aà]o\s+(?:shop|em|ad)\s*,?\s*)e\s+(?:muốn|muon|mua|lấy|lay|đặt|dat|cần|can|có|co|ở|o|tên|ten|hỏi|hoi|xem|chốt|chot)\b)",
    re.IGNORECASE,
)


def guess_address_term(message: str) -> str | None:
    """Nhận diện đại từ xưng hô khách dùng: anh/chị/cô/chú/bác, hoặc khách tự xưng 'em' -> gọi 'bạn'. Không chắc thì None."""
    text = unicodedata.normalize("NFC", message or "").strip()
    if not text:
        return None
    # Bỏ cụm "anh chị" / "anh/chị" và lời gọi shop ("a ơi", "anh ơi", "chị ơi") để tránh bắt nhầm
    cleaned = re.sub(r"\banh\s*/?\s*ch[iị]\b", " ", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?<![\w])(?:anh|a|ch[iị])\s+(?:ơi|oi|ới)\b", " ", cleaned, flags=re.IGNORECASE)
    # Bỏ lời gọi bot kiểu "cảm ơn em", "nhờ em", "em ơi", "không em?", "nhé em"
    cleaned_em = re.sub(
        r"\b(?:cảm ơn|cam on|nhờ|nho|hỏi|hoi|ơi|oi)\s+em\b|\bem\s+(?:ơi|oi|nhé|nhe|nha|ạ|a)\b|\b(?:không|khong|ko|k|vậy|vay|nhỉ|nhi|gì|gi|sao|đâu|dau)\s+em(?=\s*[?!.,]?$)",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    male = bool(_WHO_MALE.search(cleaned))
    female = bool(_WHO_FEMALE.search(cleaned))
    if male and not female:
        return "anh"
    if female and not male:
        return "chị"
    if not male and not female:
        co = bool(_WHO_CO.search(cleaned))
        chu = bool(_WHO_CHU.search(cleaned))
        bac = bool(_WHO_BAC.search(cleaned))
        if co and not (chu or bac):
            return "cô"
        if chu and not (co or bac):
            return "chú"
        if bac and not (co or chu):
            return "bác"
        if _WHO_EM_SELF.search(cleaned_em):
            return "bạn"
    return None


def _drop_repeated_a(text: str) -> str:
    """Không để hai câu liên tiếp cùng kết thúc bằng "ạ"."""
    lines, prev = [], False
    for line in text.split("\n"):
        pieces = re.split(r"(?<=[.?]) ", line)
        for i, piece in enumerate(pieces):
            m = re.search(r"\sạ([.?]?)$", piece)
            if m and prev:
                pieces[i], prev = piece[: m.start()] + m.group(1), False
            else:
                prev = bool(m)
        lines.append(" ".join(pieces))
    return "\n".join(lines)


def call_guest(text: str, who: str | None = None) -> str:
    """Chuẩn hóa cách gọi khách theo đại từ đã nhận diện (anh/chị/bạn/cô/chú/bác), chưa rõ thì 'anh/chị', không gọi 'mình'. Giữ nguyên lời dặn trong ngoặc kép."""
    term = who if who in _GUEST_TERMS else "anh/chị"

    def _swap_minh(m: re.Match) -> str:
        return term[:1].upper() + term[1:] if m[0][0] == "M" else term

    def _swap_ac(m: re.Match) -> str:
        return term[:1].upper() + term[1:] if m[1] == "Anh" else term

    parts = re.split(r"(\"[^\"]*\")", str(text or ""))  # phần trong ngoặc kép là lời khách
    out_parts = []
    for p in parts:
        if p.startswith("\""):
            out_parts.append(p)
        else:
            p2 = re.sub(r"(?<!một )(?<!chúng )(?<!bên )(?<!riêng )\b[Mm]ình\b", _swap_minh, p)
            if term != "anh/chị":
                if term == "bạn":
                    p2 = re.sub(r"\bcho\s+(?:Anh|anh)/chị\s+(?=(?-i:[A-ZĐÀ-Ỹ]))", "cho người nhận ", p2)
                p2 = re.sub(r"\b(Anh|anh)(?:/|\s+)chị\b", _swap_ac, p2)
            out_parts.append(p2)
    done = "".join(out_parts)
    return re.sub(r"\b(anh/chị|anh|chị|bạn|cô|chú|bác) (?=\1\b)", "", done, flags=re.IGNORECASE)


def polish_reply(text: str, who: str | None = None) -> str:
    """Văn phong CSKH: bỏ gạch dài, "&", ngoặc kép cong, "**", "nhé ạ", dấu "!" cuối câu, đồng nhất đại từ xưng hô. Không đổi số, mã, tiền."""
    s = str(text or "")
    if not s:
        return s
    s = re.sub(r"</?[A-Za-z][^<>]*>", "", s)  # thẻ HTML khách gõ vào không được nhắc lại
    s = re.sub(r"(?<=[\dđ%g])\s*[–—]\s*(?=\d)", " đến ", s)  # "2–4 giờ" -> "2 đến 4 giờ"
    s = re.sub(r"\s*[–—]\s*", " - ", s)
    s = s.replace(" & ", " và ").replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s).replace("**", "")
    s = re.sub(r"\b(nhé|nha|nhỉ|nghen) ạ\b", r"\1", s)
    s = re.sub(r"!+(?=\s|$)", ".", s)
    s = re.sub(r"\.\.(?!\.)", ".", s)
    term = who if who in _GUEST_TERMS else None
    is_greet = bool(re.search(r"chào anh/chị", s, re.IGNORECASE))

    def _call(m: re.Match) -> str:
        named = bool(m[2]) and m[2].isupper()  # "anh/chị Lan": chữ hoa đầu tên (dải À-Ỹ có cả chữ thường nên xét isupper)
        polite = m.string[max(0, m.start() - 8):m.start()].lower().endswith(("xin lỗi ", "cảm ơn ", "chào "))
        word = "người nhận" if (named and term == "bạn") else (term or ("anh/chị" if named or polite or is_greet else "mình"))
        return (word[:1].upper() + word[1:] if m[1] == "Anh" else word) + (m[0][len(m[1]) + 4:])
    s = re.sub(r"\b(Anh|anh)/chị\b(?: (\w))?", _call, s)
    if term:
        s = call_guest(s, term)
    return _drop_repeated_a(s)


def cued_name(msg: str) -> str | None:
    """Tên đứng ngay sau "cho/gọi/liên hệ" và trước số điện thoại: "ship 8 Trần Phú cho chị Thảo 0912…"."""
    m = re.search(r"\b(?:cho|gọi|goi|liên hệ|lh)\s+(?:(?:chị|anh|cô|chú|bác|bà|ông|bạn)\s+)?([A-ZĐÀ-Ỹ][^\W\d_]*(?:\s+[A-ZĐÀ-Ỹ][^\W\d_]*){0,3})\s*[,:.-]?\s*0\d{9}\b", msg)
    if not m:
        return None
    clean = clean_person_name(m.group(1)) or (m.group(1) if normalize_vn(m.group(1)) in _GIVEN_NAMES else None)
    return clean if clean and not _PRODUCTISH_RE.search(normalize_vn(clean)) else None


def read_contact(message: str, *, ask_name: bool, ask_addr: bool) -> dict[str, str]:
    """Tên, địa chỉ khách nói trong tin. Chỉ nhận câu trả lời không nhãn khi bot đang hỏi đúng mục đó."""
    msg = unicodedata.normalize("NFC", message or "").strip()
    out: dict[str, str] = {}
    if re.search(r"\bten (?:(?:toi|minh|anh|chi|co|ba|ong|em) )?(?:sao|gi|dau|thuong hieu|san pham)\b", normalize_vn(msg)):
        return out
    nmsg = normalize_vn(msg)
    # Câu hỏi về món ("thành phần của nó", "bảo quản", "cách dùng") không phải họ tên hay địa chỉ
    if re.match(r"^(?:(?:vay|the|con|thi|cho minh|cho em|hoi|xin|a|ua|nay) )*(?:thanh phan|bao quan|cach (?:dung|an|uong|nau|pha|che bien|bao quan)|han (?:su )?dung|huong dan|nguyen lieu|cong dung|dung the nao|an the nao|uong the nao|ngay san xuat|calo|dinh duong)\b", nmsg) and not re.search(r"\b(?:ten|dia chi|sdt|so dien thoai|giao (?:ve|toi|den))\b", nmsg):
        return out
    who = r"(?-i:\s+(?:của|cua|bà|ba|cô|co|chú|chu|bác|bac|ông|ong|anh|chị|chi|em|mình|minh|tôi|toi|tui|mệ|đầy đủ|người nhận|nguoi nhan|là|la|thành|thanh|sang))*"
    to = re.search(r"\b(?:[Nn]gười nhận|[Nn]guoi nhan)(?:\s+(?:là|la|tên|ten|chị|anh|cô|chú|bác|bà|ông|đổi thành))*\s*:?\s+([A-ZÀ-Ỹ][^\W\d_]*(?:\s+[A-ZÀ-Ỹ][^\W\d_]*){0,4})", msg)
    if to:
        to_raw = to.group(1).strip()
        to_norm = normalize_vn(to_raw)
        if clean_person_name(to_raw) or to_norm in _GIVEN_NAMES:
            out["name"] = str(clean_person_name(to_raw) or to_raw)
        elif 2 <= len(to_raw.split()) <= 5 and not re.search(
            r"\b(?:yen (?:chung|sao|tuoi|tu vi|duong phen|khong duong|tre em|kids|dong trung)|rong nho|thach|che yen|baby joy|dtnest|khanest|okinawa|khasea|hop|hu|loc|khay|goi|tui|chen|tho|sdt|so dien thoai)\b",
            to_norm,
        ):
            out["name"] = to_raw
    if "name" not in out and (t_m := re.search(r"\b(TEST(?:\s+[A-Z0-9]{1,6}){1,3})\b", msg)):
        out["name"] = t_m.group(1).strip()
    for m in re.finditer(rf"\b(?:tên|ten){who}\s*[:\-]?\s+([^\n,;.?!\d]{{2,60}})", msg, re.IGNORECASE):
        name = clean_person_name(m.group(1))
        if name:
            out["name"] = name
    if "name" not in out and ask_name and (cued := cued_name(msg)):
        out["name"] = cued  # "giao cho chị Thảo 0912…", "gọi Tú 0911…"
    near_phone = re.search(r"(?:^|[.,;!?\n]\s*)(?:(?:giao|gửi|ship)\s+(?:cho\s+)?)?(?:(?:chị|anh|cô|chú|bác|bà|ông)\s+)?([A-ZĐÀ-Ỹ][^\W\d_]*(?:\s+[A-ZĐÀ-Ỹ][^\W\d_]*){0,4})\s*[,:.-]?\s*0\d{9}\b", msg)
    if "name" not in out and ask_name and near_phone and (clean := clean_person_name(near_phone.group(1)) or (near_phone.group(1) if normalize_vn(near_phone.group(1)) in _GIVEN_NAMES else None)) and not _PRODUCTISH_RE.search(normalize_vn(clean)):
        out["name"] = clean
    full = [p.strip() for p in re.split(r"[,.;\n]", msg) if re.fullmatch(r"\s*[A-ZĐÀ-Ỹ][^\W\d_]*(?:\s+[A-ZĐÀ-Ỹ][^\W\d_]*){1,4}\s*", p)]
    if "name" not in out and ask_name and full and normalize_vn(full[0]).split()[0] in _SURNAMES and clean_person_name(full[0]) and not _PRODUCTISH_RE.search(normalize_vn(full[0])) and not (_ADDR_PLACE_RE.search(normalize_vn(full[0])) and not full[0].lower().startswith("ngô")):
        out["name"] = str(clean_person_name(full[0]))
    short = re.match(r"^(?:(?:chị|anh|cô|chú|bác|bà|ông)\s+)?([A-ZĐÀ-Ỹ][^\W\d_]{1,6}) (?:nhé|nha|nhe|đây|nghen)\b", msg)
    homonym = re.match(r"^(?:(?:tên|chị|anh|cô|em|mình)\s+)?(Yến|Lộc)(?:\s+(?:nha|nhé|đây|nghen|nè)\b|\s*[,.:-]?\s*0\d{9}\b)", msg)
    if "name" not in out and ask_name and homonym:
        out["name"] = homonym.group(1)  # tên người trùng tên hàng: "Lộc 0900...", "Yến nha shop"
    if "name" not in out and ask_name and short and normalize_vn(short.group(1)) in _GIVEN_NAMES and short.group(1).lower() not in ("anh", "chị", "đúng", "dạ", "vâng", "ba", "mai", "chi", "năm", "bảy", "hai"):
        out["name"] = short.group(1)
    if "name" not in out and ask_name:
        first = re.split(r"[,.;\n!?]|\s(?=0\d{8,})", msg)[0].strip()
        titled = re.match(
            r"^(?:(?:ok|dạ|ừ)\s+)?(?:chị|anh|cô|chú|bác|bà|ông|em|Chị|Anh|Cô|Chú|Bác|Bà|Ông|Em)\s+([A-ZÀ-Ỹ][^\W\d_]*(?:\s+[A-ZÀ-Ỹ][^\W\d_]*){0,4})(?:\s+(?:nha|nhé|ạ|nè|đây))*$", first
        )
        cand = clean_person_name(titled.group(1) if titled else first)
        if cand:
            words, cn = cand.split(), normalize_vn(cand)
            caps = all(w[0].isupper() for w in words)
            place = _PRODUCTISH_RE.search(cn) or _ADDR_PLACE_RE.search(re.sub(r"^ngo ", "", cn) if words[0].lower() != "ngõ" else cn)
            if titled or 2 <= len(words) <= 5 and (normalize_vn(words[0]) in _SURNAMES and (caps or not place) or caps and not place):
                out["name"] = cand
            elif len(words) == 1 and caps and not place and 2 <= len(cand) <= 7 and (cn not in _AGREE_WORDS or cand.lower() in ("dũng", "bảy", "thế")) and cn in _GIVEN_NAMES:
                out["name"] = cand
    body = re.sub(r"(?<!\d)0\d{9}(?!\d)", "\n", msg)
    label = re.search(
        r"\b(?:địa chỉ|dia chi|đ/c|giao về|giao tới|giao đến|nhận ở|nhận tại|nhà ở|đổi giao|chuyển giao|giao số|(?<=[,.] )ở|^ở|(?<=[^\W\d_] )ở(?= [A-ZĐÀ-Ỹ\d])|(?:mình|chị|anh|cô|bà|mệ|ông|tui|tôi|chú|bác) ở)\b", body, re.IGNORECASE
    )
    candidates = [body[label.start():]] if label else []
    if re.search(r"\b(?:duoc khong|khong|bao nhieu|may gio)$", re.sub(r"\b(?:chau|con|em|shop|vay|a|nhi|ha|hi)$", "", talk_norm(msg)).strip()) and not re.search(r"\d+\s+\D{3}|\d/", body):
        return out  # "ông ở Nha Trang giao tận nhà không": đang hỏi, chưa cho địa chỉ
    if ask_addr or label:
        candidates += re.split(r"\n+|(?<=[^\W\d_]{3})\.\s+", body)
    for cand in candidates:
        house = _HOUSE_RE.search(cand)
        if house and not label and re.search(r"(?:thành|sang)\s*$", cand[: house.start()], re.IGNORECASE):
            continue
        lead = re.search(r"\b(số(?: nhà)?)\s+$", cand[: house.start()], re.IGNORECASE) if house else None
        addr = clean_address((f"{lead.group(1)} " if lead and (not label or label.start() > body.find(house.group(0))) else "") + house.group(0) if house else cand)
        an = re.sub(r"^ngo ", "", normalize_vn(addr or "")) if re.match(r"ngô\b", (addr or "").lower()) else normalize_vn(addr or "")
        said_at = bool(re.match(r"\s*(?:ở|tại|về)\s", cand, re.IGNORECASE))  # "ở Long Châu": khách nói rõ nơi ở, dù chưa có trong danh sách địa danh
        if addr and (house or said_at or _ADDR_BASIC_RE.search(an) or not label and _ADDR_PLACE_RE.search(an)) and not re.search(r"\b(?:khanest|dtnest|okinawa|khasea|duong phen|khong duong|tu vi|mua|lay|dat)\b", an) and "?" not in cand[: cand.find(addr) + len(addr)]:
            if out.get("name"):
                addr = clean_address(re.sub(rf"^\s*{re.escape(out['name'])}\s*,?\s*", "", addr)) or ""
            if addr:
                out["addr"] = addr
                break
    return out


def merge_address(old: str | None, new: str | None) -> str | None:
    """Khách gửi địa chỉ từng mẩu: "8 Lê Mây" rồi "Nha Trang" thì ghép lại, không ghi đè."""
    if not old or not new:
        return new
    on, nn = normalize_vn(old), normalize_vn(new)
    city = re.compile(r"\b(?:nha trang|khanh hoa|da lat|lam dong|ha noi|sai gon|ho chi minh|hcm|can tho|da nang|hue|cam ranh|ninh hoa|dien khanh|binh dinh|phu yen|hai phong)\b")
    if re.search(r"\d", old) and not re.search(r"\d", new):
        if nn in on:
            return old
        return f"{old}, {new}" if len(nn.split()) <= 5 and not city.search(on) else new
    if re.search(r"\d", new) and not re.search(r"\d", old) and len(on.split()) <= 4 and city.search(on) and not city.search(nn):
        return f"{new}, {old}"
    return new


_GIVEN_NAMES = frozenset(
    "phat loc nhan thinh thong tien vuong nhi thoa tham thuan trong quyet quoc phuoc nghia nguyet men mi luc luan lien lieu kieu hoan hoai hien hieu hau hao han gam duyen diem danh cong chien bich dung dat trang gai oanh tu an ba bay binh bao cuong chau chi cuc dat dao dinh dung duc duy giang ha hai hanh hanh hang hoa hoang hong hue hung huong huy khanh khoa khoi kien lam lan linh loan long ly mai minh my nam nga ngan ngoc nhi "
    "nhung nhu oanh phong phuc phung phuong quan quang quy quyen quynh sau son tam tan tai tam thang thanh thao thu thuy tien toan tram trang tri trinh trung truc tu tuan tung tuyet van viet vinh vu vy xuan yen".split()
)


# ---------- Trả lời câu hỏi theo đúng món, đúng đơn đang nói ----------
_KIND_LABEL = {"hu": "hũ", "loc": "lốc", "khay": "khay", "hop": "hộp", "chen": "chén", "goi": "gói", "tui": "túi", "tho": "thố"}
_ADULT = ["KN-YDP70", "DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70"]
_KIDS = ["KN-YKT70", "KN-YKC70", "DT-YK70", "DT-STK70"]
_GIFT = ["KN-YDP70HQ", "DT-YDP70HQ", "DT-YTV70HQ", "DT-YDT70HQ", "CYH4"]


def _per(p: dict[str, Any]) -> str:
    return f"{fmt_vnd(int(p['price_vnd']))}/{_KIND_LABEL[product_kind(p)]}"


def _price_lines(codes: list[str], catalog: CatalogStore) -> str:
    return "\n".join(f"- {p['product_name']}: {_per(p)}" for c in codes if (p := catalog.get_by_code(c)) and p.get("in_stock"))


def draft_next_step(draft: dict[str, Any] | None) -> str:
    """Việc tiếp theo của đơn đang mở, nói gọn một câu."""
    if not draft or not draft.get("items"):
        return ""
    missing = [label for key, label in (("customer_name", "họ tên"), ("customer_phone", "số điện thoại"), ("shipping_address", "địa chỉ nhận hàng")) if not draft.get(key)]
    if missing:
        return f"Anh/chị cho em xin {' và '.join([', '.join(missing[:-1]), missing[-1]]) if len(missing) > 1 else missing[0]} để em ghi đơn nhé."
    return "Anh/chị xem lại đơn rồi bấm nút 'Xác nhận đặt hàng' là xong ạ."


def draft_brief(draft: dict[str, Any], *, short: bool = False) -> str:
    items = ", ".join(f"{i['product_name']} x{i['qty']}" for i in draft.get("items") or [])
    return f"{items}, {'tổng' if short else 'tạm tính'} {fmt_vnd(int(draft.get('total_vnd') or 0))} (chưa gồm phí giao)"


def _clean_ref(text: Any) -> str:
    return str(text or "").strip().rstrip(".")


def clear_question_answer(message: str, catalog: CatalogStore, *, refs: list[str], focus: str | None, draft: dict[str, Any] | None, line: list[str] | None = None) -> CuratedAnswer | None:
    """Câu hỏi đã rõ ý dù khách nói vòng vo: trả lời thẳng, không đưa danh sách hàng, không hiểu nhầm thành khiếu nại."""
    n = talk_norm(message)
    items = list((draft or {}).get("items") or [])
    from app.catalog_lookup import extract_shipping_location_info

    here_to = extract_shipping_location_info(message)
    step = draft_next_step(draft)
    prices = {int(p["price_vnd"]) for p in catalog.products}
    attrs = phrase_attrs(n, prices)
    lines = attrs.get("lines") or []
    around = [str(i["product_code"]) for i in items] + ([focus] if focus else []) + list(refs)
    near_names = " ".join(normalize_vn(str((catalog.get_by_code(c) or {}).get("product_name") or "")) for c in around)

    def has(pat: str) -> bool:
        return bool(re.search(rf"\b(?:{pat})\b", n))

    if has(r"natri|sodium|mg"):
        return None

    # Chênh lệch giá giữa 2 sản phẩm vừa xem ("Hai hũ đó lệch nhau mấy nghìn?")
    if len(refs) >= 2 and has(r"lech nhau|chenh nhau|hon kem nhau") and has(r"may nghin|may ngan|may k|bao nhieu"):
        want_kind = "hu" if has("hu") else ("hop" if has("hop") else ("loc" if has("loc") else None))
        uniq: list[dict[str, Any]] = []
        for c in refs:
            p = catalog.get_by_code(c)
            if p and (not want_kind or product_kind(p) == want_kind) and all(int(u["price_vnd"]) != int(p["price_vnd"]) for u in uniq):
                uniq.append(p)
            if len(uniq) == 2:
                break
        if len(uniq) < 2 and want_kind:
            uniq = []
            for c in refs:
                p = catalog.get_by_code(c)
                if p and all(int(u["price_vnd"]) != int(p["price_vnd"]) for u in uniq):
                    uniq.append(p)
                if len(uniq) == 2:
                    break
        if len(uniq) == 2:
            p1, p2 = uniq[0], uniq[1]
            diff = abs(int(p1["price_vnd"]) - int(p2["price_vnd"]))
            return CuratedAnswer(
                rule="talk_price_diff",
                reply=f"Dạ {p1['product_name']} ({fmt_vnd(p1['price_vnd'])}) và {p2['product_name']} ({fmt_vnd(p2['price_vnd'])}) lệch nhau {fmt_vnd(diff)} ạ.",
                product_codes=[p1["product_code"], p2["product_code"]],
                image_mode="products",
            )

    def ans(rule: str, reply: str, codes: list[str] | None = None) -> CuratedAnswer:
        return CuratedAnswer(rule=f"talk_{rule}", reply=reply.strip(), product_codes=codes or [], image_mode="products" if codes else "none")

    def price(code: str) -> str:
        return _per(catalog.get_by_code(code) or {"price_vnd": 0, "unit": "Hũ"})

    # Chuyện xảy ra ở shop khác: không phải khiếu nại shop mình
    if not items and has(r"gia|bao nhieu") and has(r"hop qua|6 hu") and "duong phen" not in lines and has(r"duong phen") and not has(r"duong phen tu vi") and bool(set(lines) & {"dong trung", "khong duong", "tre em", "canxi", "taurine"}):
        if (lp := lines_price_answer(message, catalog)) is not None:
            return lp
    if has(r"(?:mua|dat) (?:o |cua )?(?:ben|cho|shop|tiem|noi) (?:kia|khac|no|nguoi ta)|khong phai (?:mua |hang )?(?:o |cua )?(?:ben em|shop em|ben minh|shop minh)") and has(r"vo|be|hu|hong|xop|dong goi|nat|chay"):
        return ans("other_shop", "Dạ em hiểu ạ. Bên em bọc chống sốc và đóng thùng cẩn thận, lúc nhận mình mở hàng kiểm tra trước rồi mới trả tiền, hũ nứt vỡ thì được đổi mới hoặc hoàn tiền trong 48 giờ nhé.")
    if items and has(r"(?:mo|xem|kiem|coi)(?: \w+){0,4} (?:roi|xong|truoc khi)(?: \w+){0,3} (?:tra tien|thanh toan|dua tien)") or has(r"(?:mo|xem|coi)(?: \w+){0,2} roi(?: \w+){0,2} (?:tra tien|thanh toan|dua tien)"):
        return ans("check_goods", "Dạ được ạ, lúc nhận mình mở kiện đồng kiểm cùng shipper: đúng mẫu mã, đủ số lượng, hũ còn nguyên nắp rồi mới trả tiền ạ.")
    # "Hộp quà yến 6 hũ có những loại giá nào", "nhóm Hộp quà yến 6 hũ giá sao", "danh sách hộp quà yến 6 hũ"
    if has(r"hop qua") and has(r"yen") and not lines and not attrs.get("brand") and not attrs.get("price") and not items and has(r"danh sach|nhom|nhung loai|cac vi|gia sao|gia nao|loai nao"):
        from app.curated_answers import _r_list_by_pack
        from app.line_context import giftbox_price_lines
        # Luật liệt kê theo quy cách đã có tên đủ từng hộp: dùng trước, tránh 2 kiểu câu cho cùng một ý
        if (full := _r_list_by_pack(f" {normalize_vn(message)} ".replace(" khanet ", " khanest ").replace(" dtnes ", " dtnest "), message, catalog)) is not None:
            return full
        glines = giftbox_price_lines(catalog)
        if glines:
            return ans("giftbox_list", "Dạ hộp quà yến 6 hũ gồm:\n" + "\n".join(glines) + "\nAnh/chị quan tâm loại nào ạ?", ["KN-YDP70HQ", "DT-YDP70HQ", "DT-YKD70HQ", "DT-YTV70HQ", "DT-YDT70HQ"])
    # "có loại nào giá cao hơn nữa không" (so với món đắt nhất vừa xem)
    if not lines and not attrs.get("price") and not items and refs and has(r"cao hon nua|dat hon nua|mac hon nua|cao cap hon nua"):
        seen_p = [p for c in refs[:4] if (p := catalog.get_by_code(c))]
        if seen_p:
            floor = max(int(p["price_vnd"]) for p in seen_p)
            higher = sorted([p for p in catalog.products if p.get("in_stock") and int(p["price_vnd"]) > floor], key=lambda p: int(p["price_vnd"]))[:3]
            if higher:
                codes = [str(p["product_code"]) for p in higher]
                return ans("higher_price", f"Dạ cao hơn {fmt_vnd(floor)} có:\n{_price_lines(codes, catalog)}\nAnh/chị muốn xem mẫu này không ạ?", codes)
    # "Ủa vừa nãy bảo có hũ lẻ 45k mà sao giờ lại bảo chỉ có hộp quà?"
    if has(r"hu le") and has(r"hop qua") and has(r"chi co|vua nay|sao|bao") and around:
        fam = _stocked(catalog, family_variants(around[0], catalog))
        hu = next((p for p in fam if _unit_matches(p, "hu")), None)
        hq = next((p for p in fam if _unit_matches(p, "hop qua")), None)
        if hu and hq:
            return ans("pack_clarify", f"Dạ dòng này có cả hai quy cách ạ: {short_name(hu)} ({fmt_vnd(hu['price_vnd'])}) và {short_name(hq)} ({fmt_vnd(hq['price_vnd'])}).", [hu["product_code"], hq["product_code"]])
    if has(r"sua yen") and has(r"yen chung") and has(r"hay|khac|so sanh|nen chon"):
        sy, sy4, dt = catalog.get_by_code("DT-STK70"), catalog.get_by_code("DT-STK70C4"), catalog.get_by_code("DT-YK70")
        kn = catalog.get_by_code("KN-YKT70")
        if sy and dt and kn:
            khay = f", khay 4 hũ {fmt_vnd(sy4['price_vnd'])}" if sy4 else ""
            return ans(
                "compare_suayen",
                f"Dạ cả hai đều dùng cho bé từ 1 tuổi ạ:\n"
                f"- Sữa yến trẻ em DTNest ({fmt_vnd(sy['price_vnd'])}/hũ{khay}): vị sữa thơm béo nhẹ cùng 30% tổ yến, dễ uống.\n"
                f"- Yến chưng trẻ em: KhaNest Taurine+Lysine và Canxi ({fmt_vnd(kn['price_vnd'])}/hũ), DTNest trẻ em ({fmt_vnd(dt['price_vnd'])}/hũ) vị dịu nhẹ.",
                ["DT-STK70", "KN-YKT70", "DT-YK70"],
            )
    if has(r"ong ba|nguoi gia|nguoi lon tuoi|cao tuoi") and has(r"tu vi") and has(r"an|uong|dung") and has(r"duoc khong|co duoc"):
        tv, kd, kdhq = catalog.get_by_code("DT-YTV70"), catalog.get_by_code("DT-YKD70"), catalog.get_by_code("DT-YKD70HQ")
        if tv and kd:
            hq_txt = f" hoặc hộp quà 6 hũ {fmt_vnd(kdhq['price_vnd'])}" if kdhq else ""
            return ans(
                "elder_tu_vi",
                f"Dạ ông bà không kiêng đường thì dùng yến tứ vị được ạ ({fmt_vnd(tv['price_vnd'])}/hũ, ngày 1–2 hũ). "
                f"Nếu cần ít ngọt hoặc kiêng đường thì chọn DTNest không đường Isomalt ({fmt_vnd(kd['price_vnd'])}/hũ{hq_txt}), có bệnh nền nên hỏi thêm bác sĩ nhé.",
                ["DT-YTV70", "DT-YKD70"],
            )
    if (
        (has(r"sua bo|dam sua|di ung sua") or (has(r"di ung") and not has(r"di ung (?:voi )?(?:to )?yen|hai san|me|vung")))
        and (has(r"sua yen|sua nay") or ("sua yen" in near_names and not has(r"khong duong|duong phen|tu vi|dong trung|rong nho|thach|che")))
        and not has(r"bi di ung|noi man|ngua|uong xong|da uong|sau khi")
    ):
        return ans("milk", "Dạ sữa yến trẻ em DTNest có bột sữa dinh dưỡng ạ. Có phải sữa bò hay không em xin phép kiểm tra lại với nhà máy. Từng dị ứng sữa thì mình hỏi bác sĩ trước khi dùng nhé.", ["DT-STK70"])
    small = re.search(r"\b(\d{1,2}) tuoi\b", n)
    if has(r"an duoc|uong duoc|dung duoc|duoc chua|duoc khong|co duoc|do tuoi|may tuoi|uong (?:\w+ ){0,3}?moi ngay|moi ngay khong") and (small and int(small.group(1)) <= 12 or has(r"be nho|do tuoi|may tuoi")):
        sweet = " Lượng đường cụ thể bên em chưa có số liệu." if has(r"duong nhieu|nhieu duong|ngot") else ""
        if "baby joy" in lines:
            return CuratedAnswer(rule="talk_kids_joy", reply=R4_SENTENCE, product_codes=[], image_mode="none", business_state="CONSULT_MISSING_FIELD")
        if set(lines) & {"thach", "thach mem"}:
            return ans("kids_jelly", f"Dạ thạch rong nho là món ăn vặt, độ tuổi cụ thể chưa có trong thông tin sản phẩm nên em xin phép kiểm tra lại ạ.{sweet} Bé nhỏ thì mình cắt nhỏ và trông bé ăn nhé.")
    if has(r"thanh phan|lam (?:bang|tu) gi|co nhung gi trong|gom nhung gi") and lines and not has(r"don|so sanh|khac"):
        same = [p for p in find_products({k: v for k, v in attrs.items() if k in ("lines", "brand", "kind", "flavor")}, catalog) if p.get("ingredients")]
        if same and (len({str(p["ingredients"]) for p in same}) == 1 or set(lines) & {"sua yen", "thach", "thach mem"}):
            p = same[0]
            name = {"sua yen": "Sữa yến trẻ em DTNest", "thach": "Thạch rong nho Okinawa", "thach mem": "Thạch mềm rong nho Okinawa"}.get(lines[0], str(p["product_name"]))
            return ans("ingredients", f"Dạ {name} gồm: {_clean_ref(p['ingredients'])} ạ.", [str(p["product_code"])])
    # Mẹ sau sinh, cho con bú
    if has(r"(?:moi|vua) (?:sinh|de)|sau sinh|cho (?:con |be |chau )?bu|o cu") and has(r"con dau|con gai|em dau|em gai|vo|ba xa") and not has(r"be moi sinh|so sinh|thuoc|benh|tang sua|loi sua|hop|p\d{6}"):
        return ans("after_birth", f"Dạ mẹ sau sinh dùng được yến chưng ạ, 1 hũ mỗi ngày hoặc cách ngày: DTNest đường phèn {price('DT-YDP70')}, tứ vị {price('DT-YTV70')}, cần kiểm soát đường thì loại không đường {price('DT-YKD70')}. Cơ địa nhạy cảm hay đang điều trị thì hỏi bác sĩ trước nhé.", ["DT-YDP70", "DT-YTV70", "DT-YKD70"])
    if has(r"(?:moi|vua) (?:sinh|de)|sau sinh") and has(r"hop") and has(r"duoi|tam|p300000|300"):
        codes = ["KN-YDP70HQ", "DT-YDP70HQ"]
        return ans("after_birth_gift", f"Dạ hộp quà yến chưng bồi bổ sau sinh dưới 300.000đ có:\n{_price_lines(codes, catalog)}\nAnh/chị xem hộp nào ạ?", codes)
    if has(r"thuoc tay|uong thuoc|dung thuoc") and has(r"khong (?:co )?duong|it ngot|khong ngot"):
        if has(r"thanh phan"):
            return ans("medicine_sugar_free", f"Dạ DTNest - Yến chưng không đường 70ml ({price('DT-YKD70')}) gồm nước tinh khiết, 30% tổ yến nguyên chất Khánh Hòa và chất tạo ngọt ăn kiêng Isomalt ạ. Đang uống thuốc thì mình hỏi bác sĩ trước nhé.", ["DT-YKD70"])
        return ans("medicine_sugar_free", f"Dạ có yến không đường DTNest, dùng Isomalt thay đường, {price('DT-YKD70')} ạ. Đang uống thuốc thì mình hỏi bác sĩ trước khi dùng giúp em nhé.", ["DT-YKD70"])
    if has(r"neu|lo|nho") and has(r"phong|nut|vo|be|hong|bi hu|ri nuoc|chay nuoc") and has(r"doi|sao|the nao|hoan") and has(r"nap|hu|hop|hang|giao|nhan") and not has(r"hom qua|da nhan|vua nhan|bi roi"):
        return ans("if_broken", f"Dạ được ạ, hũ phồng nắp, nứt vỡ hay rỉ nước khi nhận thì mình đừng dùng, chụp hình gửi bên em trong 48 giờ là được đổi mới hoặc hoàn tiền nhé. {step}")
    if items and has(r"tinh (?:tien|bill|don)(?: (?:di|giup|cho|dum|nha|nhe|em|anh|chi|co|chu|con|chau|shop|luon|minh))*") and len(n.split()) <= 7:
        return ans("total", f"Dạ đơn mình: {draft_brief(draft)} ạ. {step}")
    if re.search(r"\b(?:sao|gi ma) (?:ma )?re (?:vay|the|du|qua)\b", n) and not has(r"sanest|yen viet|nutinest|hoang viet|truong tho|sabudo|hang khac"):
        return ans("why_cheap", "Dạ hàng nhà máy D&T Khánh Hòa bán thẳng nên giá tốt ạ, yến thật 100%. Mình được mở hàng kiểm tra trước rồi mới trả tiền nên cứ yên tâm nhé.")
    if has(r"(?:giay|phieu|ket qua) (?:\w+ )?(?:kiem nghiem|kiem dinh)|kiem nghiem (?:khong|chua)"):
        return ans("cert", "Dạ nhà máy D&T có chứng nhận ISO 22000, HACCP và sản phẩm đạt OCOP ạ. Phiếu kiểm nghiệm từng lô em xin phép kiểm tra lại rồi gửi mình nhé.")
    if has(r"(?:giao|nhan|mua)(?: hang)? (?:xong|roi|ve)(?: \w+){0,4} (?:hu|hong|bi gi|co van de)(?: \w+){0,3} (?:thi sao|sao|lam sao|the nao|doi|khong)") and not re.search(r"\d ?hu\b", n):
        return ans("if_broken", f"Dạ hàng hư, nứt vỡ hay phồng nắp thì mình chụp hình gửi bên em trong 48 giờ từ lúc nhận là được đổi mới hoặc hoàn tiền ạ. {step}")
    if has(r"(?:co )?tang (?:duong|duong huyet)(?: (?:huyet|trong mau|len))?(?: \w+)? (?:khong|sao)|len duong khong"):
        return ans("sugar_rise", f"Dạ yến không đường dùng Isomalt thay đường kính: hũ lẻ {price('DT-YKD70')}, hộp quà 6 hũ {price('DT-YKD70HQ')}. Đường huyết mỗi người mỗi khác nên mình hỏi bác sĩ trước khi dùng nhé ạ.", ["DT-YKD70", "DT-YKD70HQ"])
    if has(r"sao (?:ma )?lau (?:the|vay|du|qua)") and len(n.split()) <= 6 and not has("tra loi|rep"):
        return ans("why_slow", f"Dạ đi tỉnh phải qua đơn vị vận chuyển nên mất khoảng 2–4 ngày làm việc, nội thành Nha Trang thì 2–4 giờ ạ. Mình mong anh/chị thông cảm giúp em nhé. {step}")
    grade = re.search(r"\bhoc lop (\d{1,2}|mot|hai|ba|bon|nam|la|choi)\b|\b(?:hoc )?(?:mau giao|tieu hoc|mam non)\b", n)
    if grade and not lines and not items and len(n.split()) <= 12 and not has(r"gia|bao nhieu|giao"):
        return ans("kids_age", f"Dạ bé đi học rồi thì dùng yến trẻ em, 1 hũ mỗi ngày là vừa ạ:\n{_price_lines(_KIDS, catalog)}\nAnh/chị lấy loại nào, mấy hũ ạ?", list(_KIDS))
    if has(r"bieng an|kem an|luoi an|an ngon|om yeu|coi coc") and "tre em" in near_names and not lines and not items:
        return ans("kids_appetite", f"Dạ bé biếng ăn thì em gợi ý yến trẻ em Taurine + Lysine, {price('KN-YKT70')} ạ. Đây là thực phẩm bồi bổ, bé gầy yếu lâu ngày thì nên cho bé khám bác sĩ nhé. Anh/chị lấy mấy hũ ạ?", ["KN-YKT70"])
    if has(r"bac si (?:\w+ ){0,2}?(?:noi|bao|dan|cho|ok|dong y)(?: \w+){0,3} (?:duoc|uong|an)") and not has(r"khong (?:duoc|cho)|bao nhieu"):
        if has(r"kieng (?:\w+ )?(?:ngot|duong)|khong (?:an |uong )?(?:ngot|duong)"):
            return ans("doctor_ok", f"Dạ bác sĩ cho dùng và dặn kiêng ngọt thì mình chọn yến không đường DTNest, {price('DT-YKD70')} ạ. Ngày dùng 1–2 hũ, buổi sáng hoặc tối. Anh/chị lấy mấy hũ ạ?", ["DT-YKD70"])
        return ans("doctor_ok", f"Dạ vậy mình dùng yến đường phèn {price('KN-YDP70')} hoặc không đường {price('DT-YKD70')} ạ, ngày 1–2 hũ. Anh/chị chọn loại nào ạ?", ["KN-YDP70", "DT-YKD70"])
    one = catalog.get_by_code(focus) if focus else None
    if one and product_kind(one) == "hu" and has(r"(?:1|mot|ca|moi) thang") and has(r"bao nhieu|het may|tinh sao") and not has(r"tuoi|giao|han"):
        return ans("month_cost", f"Dạ ngày 1 hũ thì một tháng 30 hũ {one['product_name']} là {fmt_vnd(30 * int(one['price_vnd']))} ạ. Mình lấy dùng thử vài hũ trước cũng được nhé.", [focus])
    if has(r"(?:hu )?(?:nho|be|it)(?: \w+){0,3} (?:du chat|du khong|co du|du bo)|du chat khong") and not has("chau|dua") and "rong" not in lines:
        return ans("small_jar", f"Dạ hũ 70ml là vừa một lần dùng ạ, ngày mình dùng 1–2 hũ là đủ. {step}")
    if has(r"rong nho") and has(r"yen") and has(r"(?:cai|mon|loai|thu) nao (?:\w+ )?(?:hon|tot)|khac (?:nhau|gi)|tot hon"):
        return ans("rong_or_yen", "Dạ hai món khác nhau ạ: yến chưng uống liền để bồi bổ, rong nho là món ăn như rau, chấm sốt hoặc trộn salad. Anh/chị mua cho ai dùng để em gợi ý ạ?")
    if has(r"(?:bi |benh )?(?:gout|gut|suy than|than yeu|da day|men gan)") and not has(r"thuoc|chua|tri|khoi|het") and has(r"an|uong|dung") and has(r"duoc|khong|sao"):
        return ans("ask_doctor", "Dạ bên em chưa có hướng dẫn riêng cho bệnh này nên không dám khuyên bừa ạ. Anh/chị hỏi bác sĩ giúp em nhé, được thì em tư vấn loại phù hợp.")
    month = re.search(r"\b(\d{1,2}) thang(?: tuoi)?\b", n)
    if month and has(r"be|con|chau|dua|nhoc|bao bao") and not lines and not items and len(n.split()) <= 9 and not has(r"may hu|may lan|bao nhieu|ngay|bau|bung|thai|han|de|giao|uong het|mang"):
        if int(month.group(1)) >= 12:
            return ans("kids_age", f"Dạ bé từ 1 tuổi dùng được ạ, mỗi ngày nửa hũ đến 1 hũ:\n{_price_lines(_KIDS[:3], catalog)}\nAnh/chị lấy loại nào, mấy hũ ạ?", list(_KIDS[:3]))
    if has(r"di ung") and has(r"sua") and "baby joy" not in lines and not has(r"thanh phan|bi di ung (?:sau|khi|roi)|noi man|ngua|uong xong|da uong|sau khi"):
        if has(r"hai san|rong nho"):
            return ans(
                "milk_free",
                f"Dạ mình tránh Sữa yến vì có bột sữa ạ. Riêng rong nho là rong biển, bên em chưa có dữ liệu an toàn cho người dị ứng hải sản nên chưa dám khuyên. Yến KhaNest Canxi và Taurine + Lysine không ghi sữa ({price('KN-YKC70')}), nhưng bé có cơ địa dị ứng thì mình vẫn nên hỏi bác sĩ trước khi dùng nhé.",
                ["KN-YKC70", "KN-YKT70"],
            )
        return ans("milk_free", f"Dạ mình tránh loại Sữa yến vì có bột sữa ạ. Yến KhaNest Canxi và Taurine + Lysine cho bé không ghi sữa trong thành phần, {price('KN-YKC70')}. Bé dị ứng thì mình hỏi bác sĩ trước khi cho dùng nhé.", ["KN-YKC70", "KN-YKT70"])
    milk = re.search(r"\b(canxi|taurine|duong phen|khong duong|dong trung|tu vi)\b(?: \w+){0,3} co sua\b", n)
    if milk and has(r"khong|ha"):
        got = [p for p in find_products({k: v for k, v in attrs.items() if k in ("brand", "kind") } | {"lines": [x for x in lines if x != "sua yen"]}, catalog) if p.get("ingredients")] if [x for x in lines if x != "sua yen"] else []
        if got and not any("sua" in normalize_vn(str(p["ingredients"])).split() for p in got):
            return ans("has_milk", f"Dạ loại này không ghi sữa trong thành phần ạ: {_clean_ref(got[0]['ingredients'])}.", [str(got[0]["product_code"])])
    if has(r"(?:co )?(?:kem )?(?:tui (?:xach|giay|dung)|quai xach)|(?:hop|dong hop|qua)(?: \w+){0,3} (?:dep|sang)(?: \w+)? khong") and not has("gia|bao nhieu|nao"):
        return ans("gift_bag", f"Dạ hộp quà là hộp cứng ép kim sang trọng, kèm quai hoặc túi xách nên đem biếu được luôn ạ. {step or 'Anh/chị lấy mấy hộp ạ?'}")
    if not items and has(r"co (?:\w+ )?(?:qua|tang)(?: \w+){0,2} kem|tang kem (?:gi|khong)") and not has("sot|goi|rong nho|thach"):
        return ans("gift_with", "Dạ mua từ 3 hộp quà yến thì được giảm 5% và tặng kèm 1 hũ yến đường phèn DTNest ạ. Anh/chị lấy loại nào, mấy hộp ạ?")
    if not refs and not items and has(r"sao (?:ma )?(?:mac|dat)|(?:mac|dat) (?:du|qua|the|vay)"):
        return ans("dear", f"Dạ giá tùy loại ạ, hũ 70ml rẻ nhất là KhaNest đường phèn {price('KN-YDP70')}. Yến thật 100%, mình kiểm hàng rồi mới trả tiền. Anh/chị dùng thử loại này nhé?", ["KN-YDP70"])
    if "rong nho" in near_names.split(" - ")[0] + near_names and not lines and has(r"ngam") and has(r"khong het|con du|du thi|thua|de lai|de duoc"):
        return ans("soaked_left", f"Dạ rong đã ngâm nở dễ xẹp nên mình ngâm vừa đủ ăn từng bữa thôi ạ. Phần khô còn lại khóa kín túi zip, để nơi thoáng mát hoặc ngăn mát tủ lạnh nhé. {step}")
    if one and not lines and has(r"(?:can|phai|co) (?:\w+ ){0,2}?(?:bo|de|cat) (?:\w+ ){0,2}?tu lanh"):
        keep_it = _clean_ref(one.get("storage_guide"))
        if keep_it:
            return ans("fridge", f"Dạ {one['product_name']}: {keep_it[0].lower()}{keep_it[1:]} ạ. {step}")
    cap = re.search(r"\bp?(\d{3})(?:000)? (?:do lai|tro lai|tro xuong|do xuong)\b", n)
    if cap and not items and not has("kieng|khong duong|tieu duong") and (has(r"hop|qua|bieu|tang|nguoi|khach") or "hop" in near_names.split()) and not has("hu|rong nho|thach"):
        top = int(cap.group(1)) * 1000
        fit = sorted((p for p in catalog.products if p.get("in_stock") and product_kind(p) == "hop" and "qua" in normalize_vn(str(p["product_name"])).split() and int(p["price_vnd"]) <= top), key=lambda p: -int(p["price_vnd"]))[:4]
        if fit:
            codes = [str(p["product_code"]) for p in fit]
            return ans("gift_cap", f"Dạ từ {fmt_vnd(top)} trở lại thì có:\n{_price_lines(codes, catalog)}\nAnh/chị lấy mấy hộp ạ?", codes)
    if items and here_to and has(r"(?:bao gio|khi nao|may ngay|may hom|bao lau|chung nao)(?: \w+){0,3}"):
        return ans("ship_time", (f"Dạ nội thành Nha Trang giao trong 2–4 giờ ạ. {step}" if str(here_to["zone"]).startswith("nha_trang") else f"Dạ giao về {here_to['label']} khoảng 2–4 ngày làm việc ạ. {step}"))
    # Khách chỉ xưng tên, sửa địa chỉ, đòi trả trước
    intro = re.match(r"^\s*(?:(?:chào|hi|alo|dạ)(?: (?:em|shop|con|cháu|bạn|cô))*[ ,.!]*)?(?:cô|chú|bác|chị|anh|bà|ông|em|mình)(?: tên)?(?: là)? [A-ZĐÀ-Ỹ][^\W\d_]*(?: [A-ZĐÀ-Ỹ][^\W\d_]*)? (?:đây|nè|nha|nhé)\b[^\w]*(?:em|shop|con|cháu)?\W*$", message)
    if intro and not items:
        return ans("greet", "Dạ em chào anh/chị ạ 😊 Anh/chị đang tìm yến cho nhà dùng hay làm quà biếu ạ?")
    if items and re.fullmatch(r"(?:(?:cho|em|shop|chi|anh|co|ba|toi|muon|giup|sai|roi) )*(?:sua|doi)(?: lai)? dia chi(?: (?:moi|khac|giao|nhan|hang|nha|nhe|di|em|shop|giup|co|chi|anh|voi|a))*", n):
        return ans("ask_addr", "Dạ anh/chị gửi em địa chỉ mới đầy đủ số nhà, tên đường và tỉnh thành, em sửa lại cho mình ngay ạ.")
    if has(r"chuyen khoan|\w+ tra (?:tien )?truoc|tra (?:tien )?truoc") and has(r"duoc khong|cach|cho (?:\w+ )?xin|muon|the nao") and not has(r"khong (?:can |muon )?chuyen khoan|chua chuyen|khong can|hoan|nhan hang|tien mat|ranh|khong (?:biet|co|xai)|so tai khoan|stk"):
        return ans("prepay", f"Dạ được ạ, mình chuyển khoản trước vào tài khoản Công ty Cổ phần DT Food thì người nhận không phải trả tiền hàng nữa. Nhân viên gọi xác nhận đơn sẽ gửi số tài khoản cho mình nhé. {step}")
    if has(r"(?:gui|giao) thang (?:cho|toi|den|ve)") and len(n.split()) <= 14 and has(r"khong|chu|ha") and not has(r"nuoc ngoai|my|uc|nhat|han quoc|quoc te|si|dai ly|tau|dao|san bay"):
        return ans("ship_direct", f"Dạ được ạ, bên em giao thẳng tới người nhận ở xa. {step or 'Anh/chị chọn món rồi cho em tên, số điện thoại và địa chỉ người nhận nhé.'}")
    if items and has(r"(?:giam|bot) (?:\w+ )?p\d+") and has(r"ap dung|luon ha|ha|phai khong|dung khong"):
        sub, total = int((draft or {}).get("subtotal_vnd") or 0), int((draft or {}).get("total_vnd") or 0)
        if sub > total:
            return ans("discount_ok", f"Dạ đúng ạ, cả đơn mình được giảm {fmt_vnd(sub - total)}, từ {fmt_vnd(sub)} còn {fmt_vnd(total)}. {step}")
    # Hàm lượng, thành phần, tiền sử dị ứng
    about = catalog.get_by_code(focus) if focus else (catalog.get_by_code(str(items[-1]["product_code"])) if items else None)
    if about and not lines and has(r"bao nhieu (?:gam|gram|phan tram)(?: \w+)? yen|luong (?:to )?yen|ham luong|ti le yen|ty le yen|phan tram yen|nhieu yen khong"):
        share = re.search(r"\((\d{1,2}%)\)", str(about.get("ingredients") or ""))
        return ans("nest_share", f"Dạ {about['product_name']} có {share.group(1)} tổ yến ghi trên thành phần ạ. Số gam cụ thể từng hũ em xin phép kiểm tra lại rồi báo mình." if share else f"Dạ tỷ lệ yến của {about['product_name']} em xin phép kiểm tra lại với nhà máy rồi báo mình ạ.", [str(about["product_code"])])
    if re.search(r"\b(?:hay (?:bi )?noi man|co dia|an do la)\b", n) and has(r"be|dua|chau|con") and not has(r"uong xong|an xong|da uong|sau khi"):
        return ans("kids_allergy", "Dạ bé hay nổi mẩn thì mình hỏi bác sĩ nhi trước khi cho dùng yến ạ, em gửi thành phần từng loại để bác sĩ xem nhé. Bé khỏe mạnh từ 1 tuổi thì dùng được yến trẻ em.")
    if has(r"may (?:thia|muong)|lan dau") and has(r"be|dua|con|chau|thang|tuoi") and has(r"may|bao nhieu|the nao"):
        return ans("kids_first", "Dạ bé 1–3 tuổi dùng nửa hũ đến 1 hũ mỗi ngày ạ. Lần đầu dùng mấy thìa thì sản phẩm chưa có hướng dẫn riêng, bé cơ địa dị ứng mình hỏi bác sĩ nhi trước nhé.")
    bigger = re.search(r"\b(\d{1,2}) tuoi\b", n)
    if bigger and 1 <= int(bigger.group(1)) <= 15 and has(r"dung sao|uong sao|cach dung|uong the nao|dung the nao|dung nhu the nao"):
        return ans("kids_dose", "Dạ bé 1–3 tuổi dùng nửa hũ đến 1 hũ mỗi ngày ạ." if int(bigger.group(1)) <= 3 else f"Dạ bé {bigger.group(1)} tuổi dùng 1 hũ mỗi ngày ạ, lắc nhẹ trước khi uống, buổi sáng hoặc xế chiều.")
    if has(r"khong (?:bo|co|cho|them) (?:\w+ )?(?:chut |ti |xiu )?duong|khong bo (?:ti|chut|xiu)") and not items and not has("duong phen"):
        return ans("no_sugar_list", f"Dạ có yến không đường DTNest, dùng Isomalt thay đường ạ: hũ lẻ {price('DT-YKD70')}, hộp quà 6 hũ {price('DT-YKD70HQ')}. Người có bệnh nền thì hỏi bác sĩ trước khi dùng nhé.", ["DT-YKD70", "DT-YKD70HQ"])
    if attrs.get("brand") and len(lines) == 1 and has(r"co|con") and has("khong") and not find_products({"brand": attrs["brand"], "lines": lines}, catalog):
        other = [p for p in find_products({"lines": lines}, catalog) if p.get("in_stock")][:2]
        if other:
            codes = [str(p["product_code"]) for p in other]
            return ans("brand_lacks", f"Dạ {_BRAND_NAMES.get(normalize_vn(str(attrs['brand'])).replace(' ', ''), 'hãng đó')} chưa có loại này ạ. Bên em có:\n{_price_lines(codes, catalog)}\nAnh/chị lấy loại nào ạ?", codes)
    # "KhaNest không có yến trẻ em à?": hãng có dòng đó thì nói có và liệt kê hũ lẻ
    if attrs.get("brand") and len(lines) == 1 and has(r"khong (?:co|ban)") and has(r"a|anh|ha|ak|ah|sao") and not items:
        have = [p for p in find_products({"brand": attrs["brand"], "lines": lines}, catalog) if p.get("in_stock") and product_kind(p) == "hu"][:3]
        if have:
            codes = [str(p["product_code"]) for p in have]
            return ans("brand_has", f"Dạ có ạ, {_BRAND_NAMES.get(normalize_vn(str(attrs['brand'])).replace(' ', ''), 'bên em')} có:\n{_price_lines(codes, catalog)}\nAnh/chị lấy loại nào ạ?", codes)
    if has(r"tinh (?:la|nhu) \d+ (?:san pham|mon|hu)") and has("khay|loc|hop"):
        return ans("pack_as_one", "Dạ một khay, một lốc hay một hộp tính là 1 sản phẩm ạ. Ưu đãi nhóm trẻ em cần từ 3 sản phẩm thì mới giảm 20.000đ nhé.")
    # Đang có đơn mà hỏi giá món khác: trả giá đúng món đó, không báo lại món trong đơn
    in_lines = {x for i in items for x in phrase_attrs(talk_norm(str(i["product_name"])), set()).get("lines") or []}
    if items and len(lines) == 1 and lines[0] not in in_lines and has(r"bao nhieu|gia|xem|nhieu tien") and not has(r"tong|het|ca don|doi|thay|lay|chot|dat|ship|giao|phi|re hon|khac|so voi"):
        seen = [p for p in find_products({k: v for k, v in attrs.items() if k in ("lines", "brand", "kind")}, catalog) if p.get("in_stock")][:4]
        # "baby joy xoài nhiu": khách nêu đúng một vị thì báo giá đúng vị đó
        flavored = [p for p in seen if (fl := re.search(r"\(Vị ([^)]+)\)", str(p["product_name"]))) and re.search(rf"\b{re.escape(normalize_vn(fl[1]))}\b", n)]
        if len(flavored) == 1:
            return ans("price_line", f"Dạ {flavored[0]['product_name']} giá {_per(flavored[0])} ạ.", [str(flavored[0]["product_code"])])
        if seen:
            codes = [str(p["product_code"]) for p in seen]
            return ans("price_line", f"Dạ giá đây ạ:\n{_price_lines(codes, catalog)}\nAnh/chị muốn thêm vào đơn thì nhắn em số lượng nhé.", codes)
    # Một lần uống mấy hũ
    kid_now = has(r"be|dua|con nho|chau nho|chau (?:\w+ )?(?:uong|an)") or bool(around) and "tre em" in normalize_vn(str((catalog.get_by_code(around[0]) or {}).get("product_name") or ""))
    if has(r"(?:1|mot) hu (?:la )?(?:uong |dung |an )?(?:1|mot) (?:lan|bua)|(?:1|mot) ngay (?:uong |an |dung )?(?:1|mot|2|hai|3|ba) hu|(?:uong|an|dung) (?:1|mot) ngay (?:1|mot|2|hai) hu|(?:1|mot|2|hai) hu (?:1|mot|moi) ngay") and has(r"khong|ha|a|phai|sao|dung") and not has(r"lay|mua|dat|rong nho"):
        return ans("dosage", "Dạ bé 1–3 tuổi dùng nửa hũ đến 1 hũ mỗi ngày, trên 3 tuổi thì 1 hũ mỗi ngày là vừa ạ." if kid_now else "Dạ hũ 70ml uống một lần là hết, ngày dùng 1–2 hũ, buổi sáng hoặc tối ạ.")
    if has(r"(?:it|kieng) duong nhat|it ngot nhat"):
        return ans("least_sugar", f"Dạ ít đường nhất là yến không đường DTNest, dùng Isomalt thay đường: hũ lẻ {price('DT-YKD70')}, hộp quà 6 hũ {price('DT-YKD70HQ')} ạ. Mình có bệnh nền thì hỏi bác sĩ trước khi dùng nhé.", ["DT-YKD70", "DT-YKD70HQ"])
    if re.fullmatch(r"(?:(?:vay|the|roi|con|chau|em|chi|co|shop|oi) )*(?:gia|nhieu tien)(?: (?:sao|bao nhieu|the nao|may|ca|tien|tung loai|moi loai|het|cac loai|do|nay))*(?: (?:vay|em|chi|con|co|shop|chau|a|ban))*", n) and 3 <= len(refs) <= 6 and not focus and not items:
        return ans("refs_price", f"Dạ giá từng loại đây ạ:\n{_price_lines(list(refs), catalog)}\nAnh/chị lấy loại nào ạ?", list(refs))
    if re.search(r"\b\d{1,2} tuoi\b", n) and re.search(r"\b(?:dua|be|chau|con)\b", n) and around and "tre em" in near_names and not lines and not attrs.get("kind") and len(n.split()) <= 10 and not has(r"khong|gi|nao|bao nhieu|duoc|gia|uong|an"):
        ages = [int(x) for x in re.findall(r"\b(\d{1,2}) tuoi\b", n)]
        if max(ages) <= 15:
            tail = " Bé 1–3 tuổi thì nửa hũ đến 1 hũ mỗi ngày." if min(ages) <= 3 else ""
            return ans("kids_age", f"Dạ các bé dùng yến trẻ em được ạ, 1 hũ mỗi ngày.{tail}\n{_price_lines(_KIDS, catalog)}\nAnh/chị lấy loại nào, mấy hũ ạ?", list(_KIDS))
    # Quà tặng, khoản trừ trong đơn
    gift_names = ", ".join(str(g.get("product_name")) for g in (draft or {}).get("free_gifts") or [] if g.get("product_name"))
    if items and has(r"(?:hu |mon |qua |hop )?(?:tang(?: kem)?|duoc tang)(?: \w+){0,3} (?:gi|nao|loai nao)|qua (?:tang )?la gi") and not has(r"co (?:\w+ )?tang"):
        return ans("gift_what", f"Dạ đơn mình được tặng {gift_names} ạ. {step}" if gift_names else f"Dạ đơn mình hiện chưa có quà tặng kèm ạ. Mua từ 3 hộp quà yến thì được giảm 5% và tặng 1 hũ yến đường phèn. {step}")
    if items and has(r"(?:sao|vi sao|tai sao)(?: \w+){0,4} (?:tru|giam|bot)|tru (?:tien|cai) gi|khoan tru"):
        sub, total = int((draft or {}).get("subtotal_vnd") or 0), int((draft or {}).get("total_vnd") or 0)
        if sub > total:
            return ans("why_less", f"Dạ phần trừ là ưu đãi theo đơn, mình được lợi ạ: giá gốc {fmt_vnd(sub)}, giảm {fmt_vnd(sub - total)}, còn {fmt_vnd(total)}{', tặng kèm ' + gift_names if gift_names else ''}. {step}")
    if items and has(r"dan (?:\w+ )?giao|ghi (?:dan|chu)|gio hanh chinh|(?:de|gui) (?:\w+ ){0,2}?(?:bao ve|le tan)") and not has("khong"):
        return ans("note", f"Dạ vâng ạ, nhân viên gọi cho mình trước khi giao để hẹn đúng giờ, anh/chị dặn thêm lúc đó giúp em nhé. {step}")
    # Uống lúc nào
    when = has(r"(?:an|uong|dung) (?:\w+ )?(?:luc nao|khi nao|gio nao|buoi nao|buoi sang|sang hay toi|toi hay sang)|(?:an|uong) sang hay toi|gio (?:\w+ ){0,2}?(?:an|uong)|vu an buoi") and not has(r"rong nho|thach")
    if when and (items or refs) and not lines and not has(r"thuoc") and not has(r"giao|ship|mo cua"):
        kid = any("tre em" in normalize_vn(str((catalog.get_by_code(c) or {}).get("product_name") or "")) for c in around[:3]) and has(r"chau|be|con")
        return ans("best_time", "Dạ bé dùng 1 hũ mỗi ngày vào buổi sáng hoặc xế chiều ạ, lắc nhẹ trước khi mở nắp." if kid else "Dạ tốt nhất là sáng sớm trước bữa ăn 20–30 phút, hoặc tối trước khi ngủ 30–45 phút ạ. Lắc nhẹ hũ trước khi mở nắp nhé.")
    if has(r"ngam") and has(r"may phut|bao nhieu phut|bao lau|cach ngam|ngam (?:\w+ )?(?:sao|the nao)|het man|bot man") and ("rong nho" in near_names or "rong nho" in lines) and (items or "rong nho" not in lines):
        return ans("soak_how", "Dạ ngâm nước sạch 3–5 phút cho rong nở và bớt mặn, rồi ngâm nước đá lạnh 2 phút cho giòn, vớt ra để ráo là ăn được ạ. Ăn tới đâu chấm sốt tới đó nhé.")
    # Giao hàng: hẹn ngày, gọi trước
    if items and not ("gói" in message.lower() and "gọi" not in message.lower()) and has(r"(?:nho |thi |hay )?(?:goi|alo|dien)(?: \w+){0,4} truoc(?: khi| luc)?(?: giao)?|truoc khi giao (?:\w+ ){0,2}?(?:goi|alo|dien)"):
        return ans("call_first", f"Dạ vâng ạ, nhân viên gọi cho mình trước khi giao nhé. {step}")
    day = re.search(r"\b(thu (?:[2-7]|hai|ba|tu|nam|sau|bay)|chu nhat|cuoi tuan)\b", n)
    if day and has(r"giao|ship|nhan|gui") and (items or has(r"duoc khong|co giao")) and not has(r"mon thu|cai thu|loai thu|vo|be|nut|khui|doi|hu|hong|loi"):
        label = day.group(1).replace("thu ", "thứ ").replace("chu nhat", "Chủ nhật").replace("cuoi tuan", "cuối tuần")
        return ans("ship_day", f"Dạ shop mở cả tuần 07:30–21:00 ạ. Hẹn giao đúng {label} thì em xin phép kiểm tra lại với bên giao, nhân viên gọi chốt giờ với mình trước khi giao nhé. {step}")
    # Ưu đãi hộp quà
    boxes = sum(int(i["qty"]) for i in items if "hop qua yen" in normalize_vn(str(i["product_name"])))
    if has("hop") and not has(r"qua bieu|che") and (has(r"may hop|bao nhieu hop") and has(r"giam|qua|tang|uu dai|chiet khau") or has(r"mat qua|con qua|het qua|duoc qua")):
        if has(r"mat qua|con qua|het qua"):
            return ans("box_promo", f"Dạ đúng ạ, giảm 5% và tặng 1 hũ yến đường phèn áp dụng từ 3 hộp quà yến.{f' Đơn mình đang {boxes} hộp nên có đủ ưu đãi.' if boxes >= 3 else ''} {step}")
        return ans("box_promo", "Dạ hộp quà yến mua từ 3 hộp được giảm 5% và tặng 1 hũ yến đường phèn DTNest ạ. Anh/chị định lấy loại nào, mấy hộp ạ?")
    # Mua hộp hay mua lẻ
    if has(r"loc") and has(r"re hon|loi hon|tiet kiem hon") and not lines and line:
        fam = [p for p in find_products({"lines": line}, catalog) if p.get("in_stock")]
        pair = [(a, b) for a in fam if product_kind(a) == "hu" for b in fam if product_kind(b) == "loc" and str(b["product_name"]).split()[0] == str(a["product_name"]).split()[0]]
        if pair:
            a, b = pair[0]
            save = 6 * int(a["price_vnd"]) - int(b["price_vnd"])
            return ans("loc_compare", f"Dạ {b['product_name']} giá {fmt_vnd(int(b['price_vnd']))}, " + (f"rẻ hơn mua lẻ 6 hũ {fmt_vnd(save)} ạ." if save > 0 else "bằng giá mua lẻ 6 hũ ạ, khác là có lốc xách gọn."), [str(b["product_code"]), str(a["product_code"])])
    if has(r"loi hon|re hon|dat hon|mac hon|tiet kiem hon|hon khong") and has("hop") and not has(r"loc|khay") and has(r"le|hu") and (lines or line):
        fam = [p for p in find_products({"lines": lines or line, **({"brand": attrs["brand"]} if attrs.get("brand") else {})}, catalog) if p.get("in_stock")]
        brand = normalize_vn(str(fam[0]["product_name"])).split()[0] if fam else ""
        fam = [p for p in fam if normalize_vn(str(p["product_name"])).startswith(brand)]
        one = next((p for p in fam if product_kind(p) == "hu"), None)
        box = next((p for p in fam if product_kind(p) == "hop"), None)
        if one and box and "6 hu" in normalize_vn(str(box["product_name"])):
            six = 6 * int(one["price_vnd"])
            return ans("pack_compare", f"Dạ 6 hũ lẻ là {fmt_vnd(six)}, hộp quà 6 hũ là {fmt_vnd(int(box['price_vnd']))} ạ. Yến bên trong giống nhau, nhà dùng thì mua lẻ lợi hơn {fmt_vnd(int(box['price_vnd']) - six)}, đi biếu thì lấy hộp.", [one["product_code"], box["product_code"]])
    if has(r"(?:hop|loc|khay)(?: \w+){0,3} (?:may hu|bao nhieu hu|\d hu (?:ha|a|phai khong|dung khong))"):
        kind = next(k for k in ("hop", "loc", "khay") if has(k))
        got = resolve_product(re.sub(r"\bp\d+\b", "", n), catalog, refs, [str(i["product_code"]) for i in items], focus=focus) if lines else [p for c in around if (p := catalog.get_by_code(c)) and product_kind(p) == kind]
        got = got or ([p for p in find_products({"lines": lines, "kind": kind}, catalog)] if lines else [])
        m = re.search(r"\((\d) hũ\)", str(got[0]["product_name"])) if got and product_kind(got[0]) == kind else None
        if m:
            keep = " Mở nắp rồi thì đậy lại, để ngăn mát và dùng trong 24 giờ nhé." if has(r"mo (?:ra|nap)|tu lanh") else " Anh/chị lấy mấy phần ạ?" if not items else ""
            return ans("pack_count", f"Dạ {got[0]['product_name'].split(' (')[0]} có {m.group(1)} hũ 70ml, giá {_per(got[0])} ạ.{keep}", [str(got[0]["product_code"])])
    # Giá theo quy cách của dòng vừa nói: "lốc 6 thì bao nhiêu"
    if attrs.get("kind") in ("hop", "loc", "khay") and not lines and not attrs.get("brand") and not attrs.get("price") and line and has(r"bao nhieu|gia") and not items and not has(r"ship|phi|giam|mua|lay|si|chiet khau|cac vi|cac loai|cac dong|danh sach|nhung (?:loai|vi|dong)|tat ca") and clause_quantity(re.sub(r"\b(?:1|6|4) ?(?:hu|hop|loc|khay)\b", "", n)) is None:
        fam = [p for p in find_products({"lines": line, "kind": attrs["kind"]}, catalog) if p.get("in_stock")]
        if 1 <= len(fam) <= 3:
            return CuratedAnswer(rule="talk_pack_price", reply=f"Dạ {fam[0]['product_name']} giá {_per(fam[0])} ạ. Anh/chị lấy mấy {_KIND_LABEL[attrs['kind']]} ạ?" if len(fam) == 1 else f"Dạ có:\n{_price_lines([p['product_code'] for p in fam], catalog)}\nAnh/chị lấy loại nào ạ?", product_codes=[str(p["product_code"]) for p in fam], image_mode="products")
    # Đơn đang có gì
    if items and has(r"don (?:\w+ ){0,3}?(?:gom|co) (?:nhung )?(?:gi|mon nao|nhung gi)|trong don (?:\w+ ){0,2}?(?:gi|mon nao)|doc lai don|xem lai don"):
        who = f" Giao tới: {draft['customer_name']}, {draft['customer_phone']}, {draft['shipping_address']}." if all((draft or {}).get(k) for k in ("customer_name", "customer_phone", "shipping_address")) else ""
        return ans("order_items", f"Dạ đơn nháp hiện có: {draft_brief(draft).replace(', tạm tính ', '. Tạm tính: ')}.{who} {step}")
    if items and re.fullmatch(r"(?:con |cai )?dia chi(?: (?:thi sao|sao|dung chua|gi|dau|nao))?(?: (?:em|shop|chau|con))?", n):
        at = (draft or {}).get("shipping_address")
        return ans("addr_now", f"Dạ đơn đang ghi giao tới: {at}. Mình muốn đổi thì nhắn địa chỉ mới giúp em nhé." if at else "Dạ anh/chị nhắn số nhà, tên đường và tỉnh thành nhận hàng giúp em nhé.")
    if items and "sữa" not in message.lower() and re.fullmatch(r"(?:con |cho )?sua (?:lai |don |thong tin |dia chi )?(?:duoc|dc) (?:khong|k|ko)(?: (?:em|shop|chau|con|a|ban))*", n):
        return ans("can_edit", "Dạ sửa được ạ. Mình cần sửa món, số lượng, tên, số điện thoại hay địa chỉ, nhắn lại giúp em nhé.")
    if re.search(r"\b(?:set (?:qua |yen)|set|hop (?:qua )?yen)\b", n) and re.search(r"\bp\d{6,7}\b", n) and has(r"do lai|duoi|tro xuong|tro lai|tam|khoang") and not clause_quantity(re.sub(r"\b1 hop\b", "", n)):
        nums = [int(x) for x in re.findall(r"\bp(\d{6,7})\b", n)]
        top = max(nums)
        low = min(nums) if len(nums) >= 2 and has(r"den|toi|tu") else 0
        if has(r"tieu duong|kieng duong|khong duong"):
            sf = catalog.get_by_code("DT-YKD70HQ")
            if sf and sf.get("in_stock") and int(sf["price_vnd"]) <= top:
                return ans("gift_budget", f"Dạ ông bị tiểu đường thì hợp hộp quà không đường dùng Isomalt ạ:\n{_price_lines(['DT-YKD70HQ'], catalog)}\nAnh/chị theo chế độ ăn bác sĩ hướng dẫn nhé.", ["DT-YKD70HQ"])
        pool = sorted((p for c in [*_GIFT, "DT-YKD70HQ", "CYH2"] if (p := catalog.get_by_code(c)) and p.get("in_stock") and low <= int(p["price_vnd"]) <= top), key=lambda p: -int(p["price_vnd"]))[:4]
        if not pool and low:
            pool = sorted((p for c in [*_GIFT, "DT-YKD70HQ", "CYH2"] if (p := catalog.get_by_code(c)) and p.get("in_stock") and int(p["price_vnd"]) <= top), key=lambda p: -int(p["price_vnd"]))[:4]
        if pool:
            codes = [str(p["product_code"]) for p in pool]
            label = f"tầm {fmt_vnd(low)} đến {fmt_vnd(top)}" if low else f"tầm {fmt_vnd(top)} trở xuống"
            return ans("gift_budget", f"Dạ {label} có:\n{_price_lines(codes, catalog)}\nAnh/chị chọn hộp nào, mấy hộp ạ?", codes)
    if re.fullmatch(r"(?:(?:alo|chao|hi|hello|xin|shop|em|con|chau|ban|oi|cho|chu|co|anh|chi|bac|minh|hoi) )*yen(?: chung)?(?: hu)?(?: ben (?:em|minh|con))? (?:ban sao|ban bao nhieu|gia sao|gia bao nhieu|bao nhieu|gia the nao)(?: (?:tien|1 hu|mot hu|vay|the|em|shop|con|a|ha))*", n):
        p = {c: fmt_vnd(int((catalog.get_by_code(c) or {"price_vnd": 0})["price_vnd"])) for c in _ADULT}
        return ans("yen_types", f"Dạ yến chưng hũ 70ml từ {p['KN-YDP70']} đến {p['DT-YDT70']} ạ:\n- KhaNest đường phèn: {p['KN-YDP70']}\n- DTNest đường phèn, không đường: {p['DT-YKD70']}\n- Tứ vị: {p['DT-YTV70']}\n- Đông trùng: {p['DT-YDT70']}\nAnh/chị thích loại nào ạ?", list(_ADULT))
    if not items and has(r"(?:ban|co) (?:\w+ ){0,2}?yen (?:\w+ ){0,3}?(?:voi|va) rong nho") and has("khong"):
        return ans("sell_yes", f"Dạ có cả hai ạ: yến chưng hũ 70ml từ {price('KN-YDP70')}, rong nho tách nước từ {price('DT-RT100')}. Anh/chị mua dùng trong nhà hay biếu ạ?")
    return None


def talk_answer(
    message: str, catalog: CatalogStore, *, refs: list[str], focus: str | None, draft: dict[str, Any] | None,
    zone: dict[str, Any] | None, needs: dict[str, Any] | None = None, seen_products: bool = False, quote: Any = None,
) -> CuratedAnswer | None:
    """Câu hỏi nối tiếp về món/đơn đang nói. None nếu không chắc (để các lớp sau trả lời)."""
    n = talk_norm(message)
    words = n.split()
    items = list((draft or {}).get("items") or [])
    cart = [str(i["product_code"]) for i in items]
    prices = {int(p["price_vnd"]) for p in catalog.products}
    attrs = phrase_attrs(n, prices)
    asked = "?" in message or bool(_QUESTION_RE.search(n))
    named = [p for p in resolve_product(n, catalog, refs, cart, allow_bare=False)]
    about = named[0] if len(named) == 1 else None
    if about is None and not attrs.get("lines"):
        ordinal = (pick_ordinal(n, cart) if len(cart) > 1 and re.search(r"\bmon\b", n) else None) or pick_ordinal(n, refs)
        code = ordinal or (cart[0] if len(cart) == 1 else None) or focus or (refs[0] if len(refs) == 1 else None) or (cart[-1] if cart else None)
        if not ordinal and not focus and len(refs) > 1 and cart and not any(c in refs for c in cart):
            code = None  # khách vừa xem danh sách món khác giỏ hàng: để hỏi lại món nào, không trả lời về món trong giỏ
        about = catalog.get_by_code(code) if code else None
        if about and not ordinal and not cart:
            aname = normalize_vn(str(about.get("product_name") or ""))
            if attrs.get("kind") and product_kind(about) != attrs["kind"]:
                about = None
            elif "yen" in words and "rong nho" in aname and "che" not in aname and "baby joy" not in aname:
                about = None
            elif "rong nho" in n and "yen" in aname and "che" not in n and "baby joy" not in n:
                about = None
    if about is None and named and len({str(p.get("ingredients")) for p in named}) == 1:
        about = named[0]
    if about is None and not named and attrs.get("kind"):
        same_kind = [p for c in refs if (p := catalog.get_by_code(c)) and product_kind(p) == attrs["kind"]]
        about = same_kind[0] if len(same_kind) == 1 else None

    def has(pat: str) -> bool:
        return bool(re.search(rf"\b(?:{pat})\b", n))

    if has(r"natri|sodium|mg"):
        return None

    # Chênh lệch giá giữa 2 sản phẩm vừa xem ("Hai hũ đó lệch nhau mấy nghìn?")
    if len(refs) >= 2 and has(r"lech nhau|chenh nhau|hon kem nhau") and has(r"may nghin|may ngan|may k|bao nhieu"):
        want_kind = "hu" if has("hu") else ("hop" if has("hop") else ("loc" if has("loc") else None))
        uniq: list[dict[str, Any]] = []
        for c in refs:
            p = catalog.get_by_code(c)
            if p and (not want_kind or product_kind(p) == want_kind) and all(int(u["price_vnd"]) != int(p["price_vnd"]) for u in uniq):
                uniq.append(p)
            if len(uniq) == 2:
                break
        if len(uniq) < 2 and want_kind:
            uniq = []
            for c in refs:
                p = catalog.get_by_code(c)
                if p and all(int(u["price_vnd"]) != int(p["price_vnd"]) for u in uniq):
                    uniq.append(p)
                if len(uniq) == 2:
                    break
        if len(uniq) == 2:
            p1, p2 = uniq[0], uniq[1]
            diff = abs(int(p1["price_vnd"]) - int(p2["price_vnd"]))
            return CuratedAnswer(
                rule="talk_price_diff",
                reply=f"Dạ {p1['product_name']} ({fmt_vnd(p1['price_vnd'])}) và {p2['product_name']} ({fmt_vnd(p2['price_vnd'])}) lệch nhau {fmt_vnd(diff)} ạ.",
                product_codes=[p1["product_code"], p2["product_code"]],
                image_mode="products",
            )

    def ans(rule: str, reply: str, codes: list[str] | None = None, state: str = "CONSULTING") -> CuratedAnswer:
        return CuratedAnswer(rule=f"talk_{rule}", reply=reply, product_codes=codes or [], business_state=state, image_mode="products" if codes else "none")

    if len(refs) == 1 and re.fullmatch(r"(?:(?:con|co|cho xem) )?vi (?:nao )?khac(?: nua)?(?: khong)?", n):
        product = catalog.get_by_code(refs[0])
        if product and ("baby joy" not in product["_norm_name"] or product["product_code"] == "BJH15"):
            flv_rep = product_flavor_reply(product)
            return ans("flavor", flv_rep, refs, "CONSULT_MISSING_FIELD" if "kiểm tra lại" in flv_rep else "CONSULTING")

    # ----- Đơn đã tới đâu -----
    if items and has(r"(?:don|hang) (?:\w+ ){0,5}?(?:toi dau|den dau|o dau|chot chua|xong chua|giao chua|tinh trang)|tinh trang don|chot chua|da chot|co giao chua|giao chua|dat duoc chua"):
        step = "Anh/chị nhắn địa chỉ mới giúp em nhé." if has(r"(?:doi|sua) dia chi") else draft_next_step(draft)
        return ans("order_status", f"Dạ đơn của mình chưa gửi đi vì chưa bấm xác nhận ạ: {draft_brief(draft)}. {step}")
    if not items and has(r"hang (?:\w+ )?o dau|xuat xu|nguon goc|san xuat o dau|cua hang nao san xuat|yen (?:\w+ )?o dau") and not has(r"shop|tiem|cua hang|mua|giao|ship"):
        return ans("origin", "Dạ yến của nhà máy D&T Khánh Hòa sản xuất, yến thật 100% ạ. Anh/chị tìm yến dùng trong nhà hay làm quà biếu ạ?")
    if (gone := _NOT_SOLD_RE.search(n)) and has(r"co|ban|khong|ko|sao") and not has(r"ngon hon|tot hon|so voi|ngan nhi|wonderfarm"):
        if has(r"cao hong sam") or (has(r"hong sam") and "yen" not in n.split()):
            code = "DT-YDT70HQ" if has(r"hop|qua|bieu|tang|bo me|ong ba") else "DT-YDT70"
            alt = catalog.get_by_code(code)
            tail = f" Em gợi ý 1 sản phẩm bồi bổ thay thế là {alt['product_name']}, giá {_per(alt)} ạ." if alt else ""
            return ans("not_sold", f"Dạ Siêu thị DT hiện chưa kinh doanh cao hồng sâm ạ.{tail}", [alt["product_code"]] if alt else [])
        if has(r"vitamin e") or (has(r"collagen") and "yen" not in n.split()):
            alt = catalog.get_by_code("DT-YTV70")
            tail = f" Em gợi ý 1 sản phẩm dưỡng chất dùng hằng ngày là {alt['product_name']}, giá {_per(alt)} ạ." if alt else ""
            return ans("not_sold", f"Dạ Siêu thị DT hiện chưa kinh doanh nước uống collagen hay viên vitamin E ạ.{tail}", [alt["product_code"]] if alt else [])
        alt = catalog.get_by_code("DT-YDP70")
        tail = f" Em gợi ý {alt['product_name']}, giá {_per(alt)} ạ." if alt else ""
        return ans("not_sold", f"Dạ shop hiện chưa kinh doanh {', '.join(dict.fromkeys(_NOT_SOLD_NAMES.get(x, x) for x in _NOT_SOLD_RE.findall(n)))} ạ.{tail}", [alt["product_code"]] if alt else [])
    if not items and not attrs.get("lines") and re.search(r"\bban (?:\w+ )?yen(?: (?:hu|chung|sao|chung san))? (?:phai khong|khong|ha)\b", n):
        return ans("sell_yes", "Dạ đúng rồi ạ, bên em có yến hũ 70ml từ 37.000đ, hộp quà 6 hũ từ 240.000đ và rong nho. Anh/chị mua dùng trong nhà hay biếu ạ?")
    if has(r"(?:nhap|can|co|phai) (?:\w+ )?ma") and asked and not has(r"ma (?:vach|don|so)|hop ma"):
        if has(r"can nhap ma|phai nhap ma|nhap ma khong|nhap ma gi|can ma"):
            return ans("no_code", f"Dạ không cần nhập mã ạ, ưu đãi theo đơn em tự trừ luôn. {draft_next_step(draft) or 'Đơn từ 500.000đ giảm 30.000đ, từ 1.000.000đ giảm 8% (tối đa 120.000đ).'}")

    # ----- Hỏi lại giá, tổng tiền -----
    m = re.search(r"\bp(\d{4,8})\b", n)
    said = int(m.group(1)) if m else None
    if said is None and items and has(r"tong|het|dung khong|phai khong|ha"):
        m = re.search(r"(?<![\w])(\d{2,4})(?= (?:ha|dung|phai|$))", n)
        said = int(m.group(1)) * 1000 if m else None
    confirm_price = has(r"ha|dung khong|phai khong|dung chua|dung ha") or words[-1:] == ["anh"] and "ạ" in message
    qty = clause_quantity(re.sub(r"\b(?:dau co|khong|chua) (?:mua|lay|dat) \d{1,3} ?(?:hop|hu|loc|khay|goi|chen|tui)\b", " ", n))
    buy_n = re.search(r"(?<!dau co )(?<!khong )(?<!chua )\b(?:mua|lay|dat|nhap) (\d{1,3}) ?(?:hop|hu|loc|khay|goi|chen|tui)\b", n)
    qty = int(buy_n.group(1)) if buy_n else qty  # "240 một hộp mà mua 3 hộp": hỏi cho 3 hộp
    bare_n = re.match(r"(?:(?:vay|the|neu|thoi) )*(?:mua|lay|dat) (\d{1,2})(?= (?:thi|nhe|nha|di)\b)", n)
    if qty is None and bare_n and about and not items and has(r"uu dai|giam|khuyen mai|tang|het bao nhieu|bao nhieu tien"):
        qty = int(bare_n.group(1))  # "lấy 3 thì có ưu đãi gì": số lượng của món đang nói
    if said and confirm_price and not has(r"giam|bot|duoc tang|tang kem|qua tang|them"):
        if items:
            total, sub = int(draft.get("total_vnd") or 0), int(draft.get("subtotal_vnd") or 0)
            if said in (total, sub):
                extra = f" (giá gốc {fmt_vnd(sub)}, đã giảm {fmt_vnd(sub - total)})" if sub > total else ""
                return ans("price_ok", f"Dạ đúng rồi ạ, đơn mình {draft_brief(draft, short=True)}{extra}. {draft_next_step(draft)}")
        near = [p for c in [focus, *cart, *refs] if c and (p := catalog.get_by_code(c)) and int(p["price_vnd"]) == said and (not attrs.get("lines") or p in named)]
        hit = near[0] if near else about if about and int(about["price_vnd"]) == said else None
        if hit and qty and qty > 1 and not items:
            return ans("price_ok", f"Dạ đúng ạ, {hit['product_name']} giá {_per(hit)}, {qty} {_KIND_LABEL[product_kind(hit)]} là {fmt_vnd(qty * said)}.", [hit["product_code"]])
        if hit and not (qty and qty > 1):
            in_cart = next((i for i in items if str(i.get("product_code")) == str(hit["product_code"])), None)
            tail = "" if in_cart or items else f" Anh/chị lấy mấy {_KIND_LABEL[product_kind(hit)]} ạ?"  # khách chỉ hỏi lại giá: trả lời giá là đủ
            return ans("price_ok", f"Dạ đúng ạ, {hit['product_name']} giá {_per(hit)}.{tail}", [hit["product_code"]])
        if qty and about and int(about["price_vnd"]) * qty == said:
            return ans("price_ok", f"Dạ đúng rồi ạ, {qty} {_KIND_LABEL[product_kind(about)]} {about['product_name']} là {fmt_vnd(said)}.", [about["product_code"]])
        if items:
            return ans("price_fix", f"Dạ chưa đúng ạ, đơn mình là {draft_brief(draft, short=True)}. {draft_next_step(draft)}")
        if about:
            q = qty or 1
            return ans("price_fix", f"Dạ {about['product_name']} giá {_per(about)} ạ" + (f", {q} {_KIND_LABEL[product_kind(about)]} là {fmt_vnd(q * int(about['price_vnd']))}." if q > 1 else "."), [about["product_code"]])
    if items and has(r"(?:tong )?tien hang|tong (?:tien )?(?:\w+ ){0,3}?chua (?:gom|tinh)") and has("bao nhieu|may"):
        return ans("total", f"Dạ tiền hàng là {fmt_vnd(int(draft.get('total_vnd') or 0))}, chưa gồm phí giao ạ.")
    if about and not about.get("in_stock") and refs:
        about = next((p for c in refs if (p := catalog.get_by_code(c)) and p.get("in_stock")), None)
    if about and (not named or about in named) and qty and not items and quote and has(r"giam|duoc tang|uu dai|khuyen mai|chiet khau") and asked and not has(r"(?:giam|bot) (?:con|xuong)|mac qua|dat qua|mua may|mua bao nhieu|bao nhieu (?:goi|hop|mon)|may (?:goi|hop|mon) thi"):
        return ans("quote", quote(about, qty), [about["product_code"]])
    ask_total = has(r"(?:tong|het|tat ca) (?:\w+ ){0,3}?bao nhieu|bao nhieu (?:tien )?(?:tat ca|ca don|cong lai)|bao nhieu tien|tinh (?:tien|bao nhieu)|thanh tien|bao nhieu (?:vay|the|nhi)?$")
    if ask_total and not has(r"ship|phi|giao|giam|mot (?:hu|hop|loc)|1 (?:hu|hop|loc)|may lan|may nguoi|khau phan"):
        part = [i for i in items if qty and int(i["qty"]) == qty and (not named or str(i["product_code"]) in [p["product_code"] for p in named])]
        if len(part) == 1 and len(items) > 1:
            return ans("line_total", f"Dạ {qty} {_KIND_LABEL[product_kind(catalog.get_by_code(str(part[0]['product_code'])))]} {part[0]['product_name']} là {fmt_vnd(qty * int(part[0]['unit_price_vnd']))} ạ.")
        mine = [i for i in items if str(i["product_code"]) in {p["product_code"] for p in named}]
        if not mine and len(items) > 1 and (kind := re.search(r"\b(hop|loc|khay|chen|goi|tui|tho|hu)\b(?: qua)? (?:\w+ )?(?:do|ay|nay|kia)\b", n)):
            # "2 hộp quà đó bao nhiêu tiền": chỉ món trong giỏ theo quy cách
            mine = [i for i in items if (got := catalog.get_by_code(str(i["product_code"]))) and product_kind(got) == kind[1]]
            mine = mine if len(mine) == 1 else []
        if len(items) > 1 and len(mine) == 1 and not has(r"tong|het|tat ca|ca don|cong lai|thanh tien|ca (?:gio|hai|ba)"):
            # "khay sữa yến đó nhiêu tiền á": hỏi giá một món trong giỏ, không phải tổng đơn
            got = catalog.get_by_code(str(mine[0]["product_code"]))
            q = int(mine[0]["qty"])
            if got:
                return ans("line_total", f"Dạ {got['product_name']} giá {_per(got)} ạ" + (f", {q} {_KIND_LABEL[product_kind(got)]} là {fmt_vnd(q * int(got['price_vnd']))}." if q > 1 else "."), [got["product_code"]])
        if items and (not named or about and about["product_code"] in cart) and not has(r"loai|mau|gia"):
            return ans("total", f"Dạ đơn nháp hiện có: {draft_brief(draft).replace(', tạm tính ', '. Tạm tính: ')}. {draft_next_step(draft)}")
        if qty and about and (not named or about in named) and quote and not has(r"lan luot|tung (?:loai|mon|tui|hop)"):
            return ans("quote", quote(about, qty), [about["product_code"]])

    # ----- Giao hàng, phí, thanh toán khi đang lên đơn -----
    where = re.sub(r"\s+(?:phí|tiền|cước|ship|mất|là|thì|hết|có|bao nhiêu|được|giao|phi|bao)(?:\s.*)?$", "", zone["label"]) if zone else ""
    local = bool(zone and zone["zone"] != "provincial")
    if zone is None and has(r"noi thanh|trung tam nha trang"):
        zone, local = {"zone": "local", "label": "Nha Trang"}, True
    ship_word = has(r"giao|ship|gui (?!tien)|van chuyen|cuoc|toi noi|toi nha|nhan duoc hang|co hang")
    buy_next = draft_next_step(draft) or "Anh/chị chọn sản phẩm nào để em lên đơn ạ?"
    if ship_word and (items or zone) and not has(r"xe do|nha xe|thung|may bay"):
        if has(r"phi|cuoc|tien (?:ship|giao|gui|van chuyen)|ship (?:\w+ ){0,4}?bao nhieu|giao (?:\w+ ){0,4}?phi|free ?ship|mien (?:phi )?ship|phi bao nhieu") and not has(r"co mat khong"):
            if zone and not local:
                return ans("ship_fee", f"Dạ về {where} phí tính theo đơn vị vận chuyển, nhân viên báo mình trước khi gửi ạ. Hàng tới trong 2–4 ngày làm việc. {buy_next}")
            if zone:
                after = int((draft or {}).get("subtotal_after_discount_vnd") or (draft or {}).get("total_vnd") or 0)
                if after >= 300_000:
                    return ans("ship_fee", f"Dạ đơn {fmt_vnd(after)} được miễn phí giao nội thành Nha Trang trong 5km ạ. Xa hơn thì nhân viên báo phí trước khi giao.")
                tail = f" Đơn mình đang {fmt_vnd(after)}, thêm {fmt_vnd(300_000 - after)} nữa là được miễn phí." if after else ""
                return ans("ship_fee", f"Dạ nội thành Nha Trang miễn phí trong 5km cho đơn từ 300.000đ, dưới mức đó nhân viên báo phí trước khi giao ạ.{tail}")
        fast = re.search(r"\btrong (?:vong )?(\d{1,2}) ?(?:gio|h|tieng|phut)\b|\b(1|mot|nua) ?(?:h|tieng|gio)\b|\bhoa toc\b", n)
        if fast and not has(r"(?:sau|truoc|luc|tam|khoang) \d|chieu|trua|sang|toi (?:nay|mai)"):
            return ans("ship_fast", f"Dạ giao gấp vậy em không dám hứa ạ. Nội thành Nha Trang bên em giao trong 2–4 giờ, khách sạn và resort là 2 giờ. {draft_next_step(draft)}")
        hour = re.search(r"\b(?:sau|truoc|luc|tam|khoang) (\d{1,2}) ?(?:gio|h)\b", n) or re.search(r"\b(\d{1,2}) ?(?:gio|h)\b", n)
        if hour and has(r"duoc khong|giao (?:\w+ ){0,3}?(?:sau|truoc|luc|tam)|di lam|chieu|toi|sang"):
            when = {"sau": "sau ", "truoc": "trước "}.get(hour.group(0).split()[0], "lúc ")
            part = " chiều" if has("chieu") else " sáng" if has("sang") else " tối" if has("toi") else ""
            return ans("ship_hour", f"Dạ giao {when}{hour.group(1)} giờ{part} thì em xin phép kiểm tra lại với bên giao ạ. Nhân viên gọi trước khi giao, mình hẹn giờ lúc đó là chắc nhất nhé. {draft_next_step(draft)}".strip())
        if has(r"may (?:gio|bua|ngay|hom)|(?:bua|hom|ngay|chung) nao|bao lau|bao gio|khi nao|chung nao|hom nay|sang mai|ngay mai|chieu nay|toi nay|mai (?:co|nhan|giao)|kip|lau khong|nhanh khong"):
            if zone and not local:
                return ans("ship_time", f"Dạ giao về {where} khoảng 2–4 ngày làm việc ạ. {draft_next_step(draft)}".strip())
            if zone:
                return ans("ship_time", f"Dạ ở Nha Trang bên em giao trong 2–4 giờ, đặt trước 17h là trong ngày ạ. {draft_next_step(draft)}".strip())
            if items:
                return ans("ship_time", "Dạ nội thành Nha Trang giao trong 2–4 giờ, đi tỉnh 2–4 ngày làm việc ạ. " + draft_next_step(draft))
        if zone and not local and not items and has(r"duoc khong|co (?:giao|ship|gui)|toi khong|khong") and len(words) <= 14 and not has(r"hai quan|thong quan|kiem dich|nuoc ngoai|di my|sang my|di uc|sang uc|quoc te"):
            return ans("ship_where", f"Dạ được ạ, bên em giao về {where} trong 2–4 ngày làm việc, phí theo đơn vị vận chuyển và báo mình trước khi gửi.")
        if zone and items and not local and has(r"duoc khong|co giao") and len(words) <= 14 and not has(r"hai quan|thong quan|kiem dich|nuoc ngoai|di my|sang my|di uc|sang uc|quoc te"):
            return ans("ship_where", f"Dạ được ạ, bên em giao về {where} trong 2–4 ngày làm việc. {draft_next_step(draft)}")
    pay = has(r"cod|tien mat|chuyen khoan|thanh toan|(?:tra|dua|gui) tien|nhan hang (?:moi |roi )?tra|tra (?:luc|khi|sau)|khong ck")
    if pay and (items or seen_products) and not has(r"hoan|doi tra|tai khoan|stk|nhu the nao|hinh thuc"):
        check = " Lúc nhận mình được mở kiện đồng kiểm cùng shipper (đúng mẫu, đủ số lượng) rồi mới trả tiền."
        return ans("cod", f"Dạ được ạ, mình nhận hàng rồi trả tiền mặt, không cần chuyển khoản trước.{check} {draft_next_step(draft)}")
    if has(r"(?:mo|kiem|xem) (?:\w+ ){0,3}?hang") and items and asked:
        return ans("check_goods", "Dạ được ạ, lúc nhận mình mở kiện đồng kiểm cùng shipper: đúng mẫu mã, đủ số lượng, hũ còn nguyên nắp rồi mới trả tiền ạ.")

    # ----- Câu hỏi về gói hàng, giấy tờ -----
    if has(r"tui (?:xach|giay|dung|qua)") or (has("tui") and has(r"kem|di kem|xach")):
        return ans("gift_bag", "Dạ hộp quà yến và hộp quà chè đều có quai hoặc túi xách đồng bộ đi kèm, mang biếu được luôn ạ.")
    if has(r"(?:dong|goi|boc) (?:\w+ ){0,3}?(?:xop|chong soc|chong vo|ky|can than)|chong vo|chong be|chong soc|so (?:be|vo)|khoi (?:be|vo)"):
        fee = " Phần đóng gói này bên em không tính thêm phí." if has(r"phi|tien|free") and any("bọc chống sốc miễn phí" in str(p.get("content")) for p in catalog.policies) else ""
        return ans("packing", f"Dạ bên em bọc chống sốc và đóng thùng cẩn thận ạ.{fee} Nếu hũ bị nứt vỡ khi giao, mình được đổi mới hoặc hoàn tiền trong 48 giờ.")
    if has(r"tem") and asked and not has("kem"):
        return ans("genuine", "Dạ trên hũ có mã vạch đầu 893, mở nắp có tiếng 'bụp', mình được xem hàng trước khi trả tiền ạ. Còn tem chống giả riêng thì em xin phép kiểm tra lại rồi báo mình.")
    if has(r"tem|chong gia|chinh hang|hang that|yen (?:that|gia)|hang gia|so gia") and asked and not (
        not items and not refs and has(r"co ban|shop ban|ben minh co ban") and not has(r"yen|rong nho|thach|che|baby joy|dtnest|khanest|okinawa|khasea|hop qua")
    ):
        return ans("genuine", "Dạ yến thật 100% của nhà máy D&T Khánh Hòa ạ. Mình kiểm tra bằng mã vạch đầu 893 trên hũ, mở nắp có tiếng 'bụp', và được xem hàng trước khi trả tiền.")
    if (has(r"hoa don|xuat bill") or re.search(r"\bVAT\b", message)) and asked:
        return ans("invoice", "Dạ bên em có hồ sơ chứng nhận ISO, HACCP, OCOP cho sản phẩm ạ. Hóa đơn cho đơn này em xin phép kiểm tra lại rồi báo mình nhé.", state="CONSULTING")
    if has(r"(?:lay|mua|gia|ban|bo) si|(?<!bac )si khong|ban lai|dai ly|(?:nhap|lay|mua|ban|mo|bo si|cho) (?:\w+ ){0,2}?tap hoa") and not has(r"(?:ngoai|o) tap hoa") and not items:
        box = " Yến hũ DTNest 60 hũ/thùng, KhaNest 90 hũ/thùng." if has("thung") else ""
        return ans("wholesale", f"Dạ bên em có bán sỉ ạ.{box} Giá sỉ do Phòng Kinh doanh báo theo số lượng, anh/chị cho em số điện thoại và món cần lấy để bên em gọi lại nhé.")
    if has(r"date|lo (?:hang|dang)|ngay san xuat|nsx|hsd") and has(r"xem|lo|cu the|bao gio|ngay nao|moi khong"):
        return ans("date", "Dạ hạn của yến hũ là 12–24 tháng tùy lô, ngày cụ thể in trên nắp hoặc bao bì ạ. Date lô đang bán em xin phép kiểm tra lại, lúc nhận hàng mình xem trước rồi mới trả tiền nhé.")

    if has(r"hoan (?:tien|ca|lai|hop|hang)|tra lai hang|tra hang") and has(r"khong (?:bi )?(?:loi|hu)|khong thich|da (?:an|uong|khui|dung)|dung het|het mot"):
        return ans("refund_ok", "Dạ bên em đổi mới hoặc hoàn tiền khi hàng hư vỡ, lỗi trong 48 giờ sau khi nhận ạ. Trường hợp hàng không lỗi thì em xin phép kiểm tra lại rồi báo mình nhé.")

    # ----- So sánh hai món -----
    brand_only = len(re.findall(r"\b(?:khanest|dtnest|okinawa|khasea)\b", n)) >= 2 and not attrs.get("lines") and not attrs.get("kind") and not attrs.get("price")
    if not brand_only and has(r"khac (?:gi|nhau|the nao|sao|cho nao|bao nhieu)|khac (?:\w+ ){1,5}?(?:sao|the nao|nhu nao|cho nao|gi)|khac nhau|so (?:sanh|voi)"):
        pair: list[dict[str, Any]] = []
        for seg in re.split(r"\b(?:voi|va|hay|so voi|khac)\b", n):
            one = pick_ordinal(seg, refs)
            got = [catalog.get_by_code(one)] if one else resolve_product(seg, catalog, refs, cart, allow_bare=False)
            if len(got) > 1 and pair and not phrase_attrs(seg, prices).get("lines"):
                twin = phrase_attrs(talk_norm(str(pair[0]["product_name"])), set()).get("lines")
                got = [p for p in got if phrase_attrs(talk_norm(str(p["product_name"])), set()).get("lines") == twin][:1] or got  # "37 với 45 khác gì": cùng dòng đường phèn
            if len(got) >= 1 and got[0] not in pair and (one or len(got) == 1 or phrase_attrs(seg, prices).get("lines")):
                pair.append(got[0])
        if (same := re.search(r"\b(?:deu|cung gia|cung) p(\d{4,7})\b", n)) and refs and any(int(p["price_vnd"]) != int(same.group(1)) for p in pair):
            # "Cái thứ hai với cái thứ ba đều 45k": giá khách nêu đáng tin hơn số thứ tự
            alt = [p for c in refs if (p := catalog.get_by_code(c)) and int(p["price_vnd"]) == int(same.group(1))]
            if len(alt) >= 2:
                pair = alt[:2]
        if len(pair) < 2 and has("cai|loai") and len(refs) == 2:
            pair = [catalog.get_by_code(c) for c in refs]
        if len(pair) >= 2:
            a, b = pair[:2]
            if product_kind(a) != product_kind(b) and _family(a) == _family(b) and "yen" not in _family(a):
                cheap = min((a, b), key=lambda p: int(p["price_vnd"]))
                extra = " Hộp 100g chia sẵn 5 gói nhỏ 20g tiện bảo quản từng bữa ạ." if {a["product_code"], b["product_code"]} == {"DT-RT100", "DT-RH100"} else ""
                return ans("compare", f"Dạ cùng loại, chỉ khác cách đóng gói và giá ạ:\n- {a.get('unit')}: {_per(a)}\n- {b.get('unit')}: {_per(b)}\n{cheap.get('unit')} rẻ hơn {fmt_vnd(abs(int(a['price_vnd']) - int(b['price_vnd'])))} ạ.{extra}", [a["product_code"], b["product_code"]])
            if (a.get("ingredients") == b.get("ingredients") or _family(a) == _family(b)) and product_kind(a) != product_kind(b):
                note = {"hop": "hộp quà cứng đẹp, có túi xách, hợp đi biếu", "loc": "lốc gọn, tiết kiệm để nhà dùng", "khay": "khay bọc màng co, để nhà dùng", "hu": "hũ lẻ, tiện mua thử"}
                ka, kb = product_kind(a), product_kind(b)
                diff_v = abs(int(a["price_vnd"]) - int(b["price_vnd"]))
                diff_tail = f"\nGiá chênh lệch {fmt_vnd(diff_v)} ạ." if diff_v and has(r"re hon|chenh|lech|tiet kiem|bao nhieu") else ""
                return ans("compare", f"Dạ yến bên trong giống nhau, khác cách đóng gói ạ:\n- {a['product_name']} {_per(a)}: {note.get(ka, _KIND_LABEL[ka])}\n- {b['product_name']} {_per(b)}: {note.get(kb, _KIND_LABEL[kb])}{diff_tail}", [a["product_code"], b["product_code"]])
            same_jar = product_kind(a) == product_kind(b) == "hu" and a["price_vnd"] != b["price_vnd"]
            same_price = int(a["price_vnd"]) == int(b["price_vnd"])
            if {a["product_code"], b["product_code"]} == {"KN-YDP70", "DT-YDP70"}:
                kn_hq, dt_hq = catalog.get_by_code("KN-YDP70HQ"), catalog.get_by_code("DT-YDP70HQ")
                kn_p, dt_p = catalog.get_by_code("KN-YDP70"), catalog.get_by_code("DT-YDP70")
                if kn_hq and dt_hq and kn_p and dt_p and kn_hq.get("in_stock") and dt_hq.get("in_stock"):
                    diff_v = abs(int(dt_p["price_vnd"]) - int(kn_p["price_vnd"]))
                    return ans(
                        "compare",
                        f"Dạ khác thành phần, giá chênh {fmt_vnd(diff_v)} ạ:\n"
                        f"- KhaNest đường phèn: hũ 70ml {fmt_vnd(kn_p['price_vnd'])}, hộp quà {fmt_vnd(kn_hq['price_vnd'])} (sợi yến tuyển chọn)\n"
                        f"- DTNest đường phèn: hũ 70ml {fmt_vnd(dt_p['price_vnd'])}, hộp quà {fmt_vnd(dt_hq['price_vnd'])} (25% tổ yến nguyên chất)\n"
                        "Anh/chị chọn hãng nào ạ?",
                        ["KN-YDP70", "DT-YDP70"],
                    )
            head = f"Dạ cùng giá {_per(a)}, chỉ khác thành phần ạ:\n" if same_price else f"Dạ khác thành phần, giá chênh {fmt_vnd(abs(int(a['price_vnd']) - int(b['price_vnd'])))} ạ:\n" if same_jar else "Dạ khác nhau ở thành phần và giá ạ:\n"
            same_jar = same_jar or same_price
            return ans("compare", head + "\n".join(f"- {p['product_name']} ({_per(p)}): {_clean_ref(p.get('ingredients'))}" for p in (a, b)) + ("" if same_jar else "\nAnh/chị muốn lấy loại nào ạ?"), [a["product_code"], b["product_code"]])

    # ----- Hỏi món rẻ nhất / đắt nhất -----
    extreme = -1 if _DEAR_RE.search(n) or has(r"dat tien|mac tien") and has(r"don|mon|loai|cai") else 1 if _CHEAP_RE.search(n) else 0
    if extreme and "%" not in message and not has(r"phan tram|ty le|ti le|ham luong") and not clause_quantity(n) and not has(r"sao|mac qua|dat qua|giam|cho khac|o dau|ship") and not re.search(r"\b(?:re|thap) hon (?:hop |loai |muc |gia )?(?:p)?\d", n) and not re.search(r"\brẽ\s+(?:qua|sang|về|hướng)\b", message, re.IGNORECASE) and not re.search(r"\bre (?:qua|sang) (?:che|yen|rong|thach|hop|hu|loc|khay|baby)\b", n):
        pool = [p for p in find_products({k: v for k, v in attrs.items() if k != "price"}, catalog) if p.get("in_stock")] if attrs.get("lines") or attrs.get("brand") else []
        pool = pool or [p for c in refs if (p := catalog.get_by_code(c)) and len(refs) > 1]
        if attrs.get("kind"):
            pool = [p for p in pool if product_kind(p) == attrs["kind"]] or [p for p in catalog.products if p.get("in_stock") and product_kind(p) == attrs["kind"]]
        if extreme < 0 and not attrs.get("lines") and not attrs.get("brand"):
            pool = [p for p in catalog.products if p.get("in_stock")]
            top = sorted(pool, key=lambda p: -int(p["price_vnd"]))[:2]
            return ans("dearest", "Dạ cao cấp nhất bên em là:\n" + _price_lines([p["product_code"] for p in top], catalog) + "\nAnh/chị chọn món nào, em lên đơn ạ?", [p["product_code"] for p in top])
        pool = pool or [p for c in _ADULT if (p := catalog.get_by_code(c))]
        best = min(pool, key=lambda p: extreme * int(p["price_vnd"]))
        return ans("cheapest", f"Dạ {'rẻ' if extreme > 0 else 'cao cấp'} nhất là {best['product_name']}, giá {_per(best)} ạ. Anh/chị lấy mấy {_KIND_LABEL[product_kind(best)]} ạ?", [best["product_code"]])

    # ----- Giá cả hũ lẻ và hộp quà của cùng 1 dòng ("1 hũ và 1 hộp quà") -----
    if attrs.get("lines") and len(attrs["lines"]) == 1 and has(r"gia|bao nhieu") and re.search(r"\b(?:1 hu|hu le)\b.*\b(?:1 hop|hop qua)\b|\b(?:1 hop|hop qua)\b.*\b(?:1 hu|hu le)\b", n) and not items:
        both_fam = [p for p in find_products({k: v for k, v in attrs.items() if k in ("lines", "brand")}, catalog) if p.get("in_stock") and product_kind(p) in ("hu", "hop")]
        if len(both_fam) >= 2:
            codes = [str(p["product_code"]) for p in both_fam]
            return ans("price", f"Dạ giá các quy cách dòng này ạ:\n{_price_lines(codes, catalog)}\nAnh/chị lấy loại nào ạ?", codes)

    # ----- Giá của đúng món khách gọi tên -----
    if len(named) == 1 and (attrs.get("brand") or attrs.get("price")) and (attrs.get("lines") or attrs.get("brand") and attrs.get("kind") == "hop") and not items and has(r"gia|bao nhieu") and not has(r"bao nhieu (?:g|gam|loai|calo|ngay|lau|phan|con|nguoi|size)|gam|calo|giam|uu dai|khuyen mai|ship|giao|khac|may loai|nhung loai|cac loai|si|sau khi|tong|tiet kiem|so voi|chenh|lech|re hon|tang|bot sua|lieu luong|quai|tui xach|lan luot|tung (?:loai|mon|tui|hop)"):
        p = named[0]
        if qty and qty > 1 and quote:
            return ans("price", quote(p, qty), [p["product_code"]])
        return ans("price", f"Dạ {p['product_name']} giá {_per(p)} ạ. " + ("Anh/chị mua cho ông bà, cha mẹ hay cả nhà dùng, lấy mấy hũ ạ?" if product_kind(p) == "hu" and "tre em" not in normalize_vn(p["product_name"]) else f"Anh/chị lấy mấy {_KIND_LABEL[product_kind(p)]} ạ?"), [p["product_code"]])

    # ----- Hỏi về món đang nói -----
    if about is None and refs and not named and len({tuple(phrase_attrs(talk_norm(str((catalog.get_by_code(c) or {}).get("product_name"))), set()).get("lines") or ()) for c in refs}) == 1:
        about = catalog.get_by_code(refs[0])
    if about is not None and about.get("ingredients") and not has(r"ship|giao") and has(r"ngon (?:khong|chua)|co ngon|de (?:uong|an) khong|(?:co )?(?:bo|tot) (?:gi )?(?:khong|chua)|co tot|co bo"):
        base = re.sub(r"\s*\((?:6 hũ|4 hũ)\)|\b(?:Lốc|Hộp quà|Khay màng co) ", "", str(about["product_name"]))
        return ans("taste", f"Dạ {base} gồm {_clean_ref(about['ingredients'])} ạ. Món này là thực phẩm bồi bổ, vị ngon thì tùy người, mình mua lẻ một ít dùng thử trước nhé.", [str(about["product_code"])])
    if about is not None:
        name, code = str(about["product_name"]), str(about["product_code"])
        low_ing = normalize_vn(str(about.get("ingredients") or ""))
        if has(r"ngot (?:lam |nhieu |qua )?(?:khong|ha|lam|chua)|co ngot|do ngot") and not has(r"khong ngot|ban khong|loai nao|loai khac|kieng"):
            if "isomalt" in low_ing:
                return ans("sweet", f"Dạ {name} dùng Isomalt thay đường, vị ngọt thanh nhẹ ạ.", [code])
            if "duong phen" in low_ing:
                free = catalog.get_by_code("DT-YKD70")
                alt = f" Mình kiêng ngọt thì có {free['product_name']} {_per(free)}." if free and "yen chung" in normalize_vn(name) else ""
                return ans("sweet", f"Dạ loại này có đường phèn nên vị ngọt thanh ạ. Độ ngọt cụ thể bên em chưa có số liệu.{alt}", [code])
        if has(r"han (?:su )?dung|hsd") and "tho" not in normalize_vn(name).split() and any(k in normalize_vn(name) for k in ("yen chung", "sua yen", "yen dong trung")):
            return ans("expiry", "Dạ yến hũ chưa mở dùng được 12–24 tháng tùy lô, ngày cụ thể in trên nắp hoặc bao bì ạ.", None)
        opened = not has(r"(?:chua|khong) (?:mo|khui|an|uong|dung)|con nguyen") and has(r"mo (?:nap|hu|ra|roi)|khui|an khong het|con thua|dang (?:an|uong) do|uong do|an do")
        store = has(r"tu lanh|ngoai tu|de ngoai|bo (?:ra |vao |vo )?(?:ngoai|tu|ngan)|cat (?:\w+ )?ngoai|de o ngoai|bao quan|cat (?:o )?dau|cat tu|de (?:o )?dau|de tu|ngan mat|ngan da|de duoc bao lau|cat (?:\w+ )?bao lau|cat duoc")
        is_yen = any(k in normalize_vn(name) for k in ("yen chung", "sua yen", "che yen", "yen dong trung")) and "tho" not in normalize_vn(name).split()
        if (opened or store) and is_yen and not has(r"giao (?:ve|den|tan|hang|bao)|phi|ship|rong nho|thach"):
            # Số giờ dùng sau khi mở lấy đúng theo hướng dẫn bảo quản của món (24 giờ / 24–48 giờ / 48 giờ)
            hrs = re.search(r"(\d+)(?:\s*[-–]\s*(\d+))?\s*giờ", str(about.get("storage_guide") or ""))
            hours = (f"{hrs.group(1)}–{hrs.group(2)} giờ" if hrs.group(2) else f"{hrs.group(1)} giờ") if hrs else "24 giờ"
            if opened:
                if has(r"ngoai troi|troi nong|nhiet do phong|de ngoai|may tieng|bao nhieu tieng|thi hu|bi hu"):
                    return ans(
                        "storage",
                        f"Dạ bên em chưa có số giờ cụ thể khi để hũ đã mở ngoài trời nóng ạ. Mở nắp rồi thì anh/chị đậy kín, để ngăn mát 4–8°C ngay và dùng hết trong {hours} để tránh hư nhé.",
                        None,
                    )
                return ans("storage", f"Dạ mở nắp rồi thì đậy lại, để ngăn mát 4–8°C và dùng trong {hours} ạ.", None)
            return ans("storage", f"Dạ chưa mở thì để ngoài chỗ khô thoáng, tránh nắng là được, không cần tủ lạnh ạ. Mở nắp rồi thì để ngăn mát và dùng trong {hours} nhé.", None)
        if has(r"(?:an|uong|dung) (?:\w+ )?lanh|uop lanh|an mat|lanh duoc") and is_yen:
            return ans("cold", "Dạ được ạ, mình dùng trực tiếp và ướp lạnh uống sẽ ngon hơn. Mình lắc nhẹ hũ trước khi mở nắp nhé.", None)
        if has(r"(?:co|gom) (?:nhung )?(?:vi )?(?:gi|chi)(?: (?:o )?(?:trong|ben trong|vay|trong trong))?|thanh phan|lam (?:bang|tu) (?:gi|chi)|co gi (?:o )?trong|trong do co") and about.get("ingredients") and not has("don"):
            ing_txt = re.sub(r"^Gồm\s+", "", _clean_ref(about["ingredients"]))
            return ans("ingredients", f"Dạ {name} gồm: {ing_txt} ạ.", [code])
        if has(r"isomalt") and has(r"gi|chi|sao"):
            return ans("isomalt", "Dạ Isomalt là chất tạo ngọt lấy từ củ cải đường, dùng thay đường kính, vị ngọt nhẹ ạ. Mình đang điều trị bệnh thì hỏi thêm bác sĩ nhé.", [code])
        if has(r"sot|nuoc cham") and "rong nho" in normalize_vn(name):
            return ans("sauce", "Dạ rong nho chấm sốt mè rang hoặc xì dầu mù tạt là hợp nhất ạ. Trong gói có kèm sẵn sốt hay không em xin phép kiểm tra lại rồi báo mình.", [code])
        if has(r"ngam") and "rong nho" in normalize_vn(name) and has(r"duoc bao nhieu|ra bao nhieu|may nguoi|bao nhieu nguoi|no (?:ra )?bao nhieu|may g|bao nhieu g"):
            return ans("soak", "Dạ 100g ngâm ra khoảng 250–300g rong tươi ạ. Ăn được mấy người thì tùy khẩu phần, bên em chưa có số liệu riêng.", [code])
        if has(r"(?:du|co du|du luon) (?:\w+ ){0,4}?khong|co san|con san|co lien") and not has(r"de|duong|tien|nao|khoang|ngoai yen|con du|du may"):
            q = qty or 0
            money = f" {q} {_KIND_LABEL[product_kind(about)]} là {fmt_vnd(q * int(about['price_vnd']))}, chưa trừ ưu đãi." if q > 1 else ""
            big = " Số lượng nhiều thì nhân viên gọi xác nhận trước khi giao." if q >= 10 else ""
            return ans("available", f"Dạ {name} bên em có sẵn, giá {_per(about)} ạ.{money}{big} Anh/chị muốn em lên đơn luôn không ạ?", [code])
    if has(r"tre (?:con|em|nho)|con nit|be|chau") and has("thach") and has(r"an duoc|dung duoc|uong duoc"):
        return ans("kids_jelly", "Dạ thạch rong nho là món ăn vặt, bé đã biết nhai thì ăn được ạ. Độ tuổi cụ thể bên em chưa có ghi trên sản phẩm, bé nhỏ thì mình cắt nhỏ và trông bé ăn nhé.")

    # ----- Ưu đãi của chính đơn này -----
    if items and has(r"giam (?:\d+|[a-z]+) ?(?:phan tram)?|8 phan tram|\d+ phan tram|giam p\d+|duoc giam|co giam|uu dai|khuyen mai|ma giam|voucher") and asked and not has(r"hom qua"):
        sub, total = int(draft.get("subtotal_vnd") or 0), int(draft.get("total_vnd") or 0)
        gift = ", ".join(f"{g.get('product_name')} x{g.get('qty', 1)}" for g in (draft or {}).get("free_gifts") or [] if g.get("product_name"))
        vc_m = re.search(r"\b([A-Z]{2,}[A-Z0-9]*\d[A-Z0-9]*)\b", message)
        vc_prefix = ""
        if vc_m and vc_m.group(1) not in {"DT", "KN", "KS", "HCM"} and not vc_m.group(1).startswith(("DT-", "KN-", "KS-", "SUP-")):
            vc_prefix = f"Dạ mã '{vc_m.group(1)}' không nằm trong danh sách ưu đãi hiện hành của Siêu thị DT nên chưa áp dụng được ạ. "
        elif has(r"ma giam|voucher"):
            vc_prefix = "Dạ hiện bên em áp ưu đãi tự động theo giá trị đơn hàng, không phát mã giảm giá qua chat ạ. "
        if sub <= total and gift:
            body = f"Đơn {fmt_vnd(sub)} được tặng kèm {gift} ạ. {draft_next_step(draft)}" if vc_prefix else f"Dạ đơn {fmt_vnd(sub)} được tặng kèm {gift} ạ. {draft_next_step(draft)}"
            return ans("promo_draft", f"{vc_prefix}{body}")
        if sub > total:
            what = "; ".join(str(a.get("title") or "").split(":", 1)[-1].strip() for a in (draft or {}).get("applied_promotions") or [] if a.get("title"))
            body = f"Đơn mình đang giảm {fmt_vnd(sub - total)}{f' ({what})' if what else ''}, từ {fmt_vnd(sub)} còn {fmt_vnd(total)}{', tặng kèm ' + gift if gift else ''} ạ. Các ưu đãi không cộng dồn, em đã áp mức đang có của đơn. {draft_next_step(draft)}"
            return ans("promo_draft", f"{vc_prefix}{body}" if vc_prefix else f"Dạ {body[0].lower()}{body[1:]}")
        body = f"Đơn {fmt_vnd(sub)} chưa đạt mức ưu đãi ạ. Đơn từ 500.000đ giảm 30.000đ, từ 1.000.000đ giảm 8% (tối đa 120.000đ). {draft_next_step(draft)}"
        return ans("promo_draft", f"{vc_prefix}{body}" if vc_prefix else f"Dạ đơn {fmt_vnd(sub)} chưa có ưu đãi ạ. Đơn từ 500.000đ giảm 30.000đ, từ 1.000.000đ giảm 8% (tối đa 120.000đ). {draft_next_step(draft)}")
    if has(r"mac (?:qua|the|vay)|dat (?:qua|the|vay)|giam (?:con|xuong)|bot (?:con|chut|cho|gia)|bot khong|co bot|fix") and not items and (said or qty) and not has(r"dat (?:hang|mua)|giam con bao nhieu|sau giam|sau khi giam"):
        return ans("haggle", "Dạ bên em bán đúng giá niêm yết, không bớt lẻ được ạ. " + ("Hộp quà yến mua từ 3 hộp giảm 5%, tặng 1 hũ yến đường phèn." if has("hop") else "Đơn từ 500.000đ giảm 30.000đ, từ 1.000.000đ giảm 8% (tối đa 120.000đ).") + (f" {about['product_name']} vẫn là {_per(about)} nhé." if about else ""))
    return None


_GREET_SEED = frozenset("hi hello helo hey chao alo xin hii hallo".split())
_GREET_WORDS = _GREET_SEED | frozenset("ban cau shop em ad admin chau con oi nha a anh chi co chu bac cah caho cao cho cac moi nguoi tiem minh ne".split())
_THANKS_RE = re.compile(r"\b(?:cam on|cam own|thanks?|tks|thank you|cm (?:em|shop|ban)|camon)\b")
_UPSET_RE = re.compile(
    r"\b(?:tao lao|khong hieu|hieu (?:gi|khong)|lac de|(?:tra loi|noi|noi chuyen) (?:\w+ )?(?:ky|linh tinh|sai|do|lung tung|kieu gi|tao lao|gi (?:vay|ky|la))|doc (?:lai|ky)|(?<!chuc )(?<!di )(?<!mat )ngu(?! ngon\b)|do qua|chan qua|buc minh|vo van|xam)\b"
)


def small_talk_answer(message: str, draft: dict[str, Any] | None, *, in_talk: bool, catalog: CatalogStore, has_refs: bool = False) -> CuratedAnswer | None:
    """Chào, cảm ơn, than phiền, "là sao", "nhầm"...: đáp tự nhiên theo đúng chỗ đang nói dở."""
    n = talk_norm(message)
    words = n.split()
    step = draft_next_step(draft)
    open_q = step or "Anh/chị đang tìm yến cho nhà dùng hay làm quà biếu ạ?"

    def ans(rule: str, reply: str) -> CuratedAnswer:
        return CuratedAnswer(rule=f"talk_{rule}", reply=reply, image_mode="none")

    if not words:
        return None
    if re.search(r"\b(?:hi|hello|helo|hey|chao|alo)\b", n) and (
        re.search(r"\b(?:co ai|truc|tu van|ho tro)\b", n)
        or (re.search(r"\b(?:tim hieu|xem truoc)\b", n) and re.search(r"\bchua (?:dat|mua)\b", n))
    ) and not re.search(r"\b(?:gia|bao nhieu|thanh phan|cong ty|d&t|dt group)\b", n):
        return ans(
            "greet",
            "Dạ em chào anh/chị ạ! Em luôn sẵn sàng hỗ trợ tư vấn yến sào chưng sẵn, chè tổ yến và rong nho Khánh Hòa tại Siêu thị DT. Anh/chị đang tìm dòng nào ạ?",
        )
    if len(words) <= 6 and set(words) & _GREET_SEED and set(words) <= _GREET_WORDS and (in_talk or not re.fullmatch(r"(?:xin )?chao(?: (?:shop|em|ban|ad))?|hi|hello|alo|alo shop|hi shop|hello shop|alo shop oi", n)):
        return ans("greet", f"Dạ em chào anh/chị ạ 😊 {open_q}")
    if _THANKS_RE.search(n) and len(words) <= 8 and draft:
        return ans("thanks", f"Dạ cảm ơn anh/chị ạ 😊 {open_q}")
    if (
        (_THANKS_RE.search(n) or re.search(r"\b(?:thank u|thanks|tks|tk u)\b", n))
        and not draft
        and "?" not in message
        and not re.fullmatch(r"(?:cam on|thanks?|thank you)(?: (?:shop|em|ad|ban))?(?: (?:nhe|nha|a|nhieu))?", n)
        and not re.search(r"\b(?:bao nhieu|may tien|gia sao|the nao|loai nao|co (?:ban|khong|giam|tang|duoc)|duoc khong)\b", n)
        and not re.search(r"\b\d+\s*(?:hu|hop|loc|khay|goi|tui|chen|tho)\b", n)
    ):
        return ans("thanks", "Dạ không có gì, cảm ơn anh/chị ạ! Anh/chị cứ xem thoải mái, khi nào cần hỗ trợ thêm cứ nhắn em nhé.")
    if re.fullmatch(r"(?:(?:toi|anh|chi|em|co|chu|bac|ba|ong|minh|cho|muon|can) )*(?:dat|mua|lay|chon|them)(?: them)? (?:san pham|mon|hang|do)(?: (?:khac|nua|di|nhe|nha|moi))*", n) and not re.search(r"\b(?:dat|mua) hang$", n):
        return ans("add_what", "Dạ anh/chị muốn thêm món nào, mấy phần ạ? Bên em có yến hũ 70ml, hộp quà yến, chè yến và rong nho.")
    if re.fullmatch(r"(?:the|vay|ra|u|oh|o) (?:a|anh|ha|la the|la vay)(?: (?:em|shop|con|chau))?|(?:roi|xong) (?:sao|gi)(?: nua)?", n):
        return ans("ack", f"Dạ vâng ạ. {open_q}")
    many = re.fullmatch(rf"(?:\w+ ){{0,3}}?(?:mua|lay|dat|can) (\d{{1,4}}) ({_UNITS})(?: (?:yen|di|nha|nhe|a|em|shop))*", n)
    if many and not draft and not has_refs:
        codes = {"hu": _ADULT, "hop": _GIFT[:4]}.get(many.group(2).split()[0], [])
        if codes:
            return CuratedAnswer(rule="talk_which", reply=f"Dạ {many.group(1)} {_KIND_LABEL[many.group(2).split()[0]]} thì mình lấy loại nào ạ?\n{_price_lines(codes, catalog)}", product_codes=codes, image_mode="products")
    if n in ("cm em", "cm", "cm shop", "cm ban"):
        return ans("thanks", "Dạ không có gì ạ 😊 Cần gì mình cứ nhắn em nhé.")
    if _UPSET_RE.search(n) and "ngu ngon" not in n and len(words) <= 14 and not phrase_attrs(n, set()).get("lines"):
        return ans("sorry", f"Dạ em xin lỗi vì trả lời chưa đúng ý mình ạ. {step or 'Anh/chị nói lại giúp em mình cần loại nào, dùng cho ai, em trả lời đúng phần đó nhé.'}")
    if re.fullmatch(r"(?:(?:a|u|ui|oi|em|thoi|troi|roi|toi|anh|chi|co|ba) )*(?:go )?nham(?: (?:roi|em|a|nha|chut|so|ti))*", n):
        return ans("typo", "Dạ không sao ạ. Mình cần sửa món, số lượng, số điện thoại hay địa chỉ, nhắn lại giúp em nhé.")
    if re.fullmatch(r"(?:troi (?:oi|dat)(?: \w+)?|ui(?: \w+)?|haiz+|chet|oi(?: troi)?|la sao(?: \w+)?|sao (?:vay|the)|gi (?:vay|the|co)|ha|hu|hihi|haha|he he|ua|the la sao|y la sao|nghia la sao|sao co)", n):
        return ans("clarify", f"Dạ em nói chưa rõ, anh/chị thông cảm ạ. {open_q}")
    if re.fullmatch(r"(?:ban|shop|em|ad|chau|con|co ai|ai) (?:oi|dau|do|o day)(?: \w+)?(?: khong)?", n) or re.fullmatch(r"co ai (?:o (?:day|do)|khong)(?: khong)?", n):
        return ans("here", f"Dạ em đây ạ. {open_q}")
    return None


def who_for_answer(message: str, catalog: CatalogStore, *, in_talk: bool, diabetes: bool, has_refs: bool = False) -> CuratedAnswer | None:
    """Khách chỉ nói dùng cho ai ("cho các bé", "già", "mẹ", "biếu", "nhà dùng"): đưa đúng nhóm hàng cho người đó."""
    n = talk_norm(message)
    words = n.split()
    attrs = phrase_attrs(n, set())
    if attrs.get("lines") and "che" in attrs["lines"] and re.search(r"\b(?:thich|an|me) che\b", n):
        attrs["lines"] = [x for x in attrs["lines"] if x != "che"] + (["khong duong"] if "khong duong" in n else [])
    if re.search(r"\b(?:tai khoan|stk|ngan hang|chuyen khoan)\b", n):
        return None
    if len(words) > 45 or attrs.get("brand") or attrs.get("size") or attrs.get("kind") or set(attrs.get("lines") or []) - {"tre em", "khong duong", "duong phen"}:
        return None
    low = unicodedata.normalize("NFC", message or "").lower()
    marks = low != _strip_marks(low)
    if re.search(r"\bp\d|(?<![\w])\d{3,4}(?![\w])|\b(?:day thi|thuong xuyen|tuong tu|hay phai|loai khac)\b", n):
        return None  # có ngân sách, câu hỏi riêng: lớp khác trả lời
    if re.search(r"\b(?:thang tuoi|\d+ thang|bau|thuoc|benh|di ung|huyet ap|tieu duong|hoa tri|xa tri|lich dung|tuan may lan|khoi can hoi|bac si|thay bua|giam \d+ ?kg|natri|khang sinh|cao them|giao|ship|gui hang|hoan tien|hoan ca|khong loi|dac san|gia bao nhieu|khuyen mai|giam|tang gi|bao quan|an duoc|uong duoc|dung duoc|hong sam|nhan sam|collagen|vitamin e|dong trung ha thao kho|dong trung kho|bao ngu|vi ca|banh trung thu|chao to yen|chao yen|ruou yen|keo deo)\b", n):
        return None
    short = len(words) <= 5
    buying = bool(re.search(r"\b(?:mua|dung|uong|an|cho|lay|chon|tim|bieu|tang|thich|ua|kieng)\b", n))
    if not (short and in_talk) and not buying:
        return None
    low = re.sub(r"\b(?:bồi bổ|boi bo|tẩm bổ|tam bo|có bổ|bổ dưỡng)\b", " ", low)
    age = re.search(r"\b(\d{2}) tuoi\b", n)
    kid = bool(re.search(r"\b(?:cac be|be|em be|tre (?:em|con|nho)|tre|con nit|dua nho|chau nho|con nho|nhoc|may dua|thang chau|(?:thang |dua |may )?chau (?:noi|ngoai)(?! (?:mua|bieu|tang))|(?:cho|de) chau (?:\w+ ){0,5}\d+ tuoi)\b", n)) and not re.search(r"\b(?:khong phai|chu khong) (?:\w+ ){0,2}?(?:tre|be)\b", n)
    elder_pat = r"già|lớn tuổi|cao tuổi|ông bà|bà cụ|ông cụ|cụ|mẹ|má|bố|ba má|ba mẹ|cha mẹ|bà nội|bà ngoại|ông nội|ông ngoại|bà|mệ" if marks else r"gia|lon tuoi|cao tuoi|ong ba|ba cu|me|bo|ba me|cha me|ba noi|ba ngoai"
    elder = bool(re.search(rf"\b(?:{elder_pat})\b", low)) or bool(re.fullmatch(r"(?:cho )?(?:ong|ba|cu) (?:uong|dung|an)(?: (?:nha|nhe|a|do))?", n)) or bool(age and int(age.group(1)) >= 55)
    gift = bool(re.search(r"\b(?:bieu|lam qua|qua (?:tang|bieu|tet)|di qua|tang (?:sep|ban|doi tac|khach)|sep|doi tac)\b", n)) or n in ("qua", "qua a", "tang")
    adult_age = bool(age and int(age.group(1)) >= 18) and not kid  # "chị 30 tuổi mua cho bé": người dùng vẫn là bé
    home = adult_age or bool(re.search(r"\b(?:nha (?:\w+ )?dung|nguoi lon|gia dinh|ca nha|vo chong|ong xa|ba xa|chong|vo|(?:mua|dung|uong|an|lay|chon|tim|yen) (?:\w+ ){0,2}?cho (?:minh|toi)|^cho (?:minh|toi)(?= (?:dung|uong|an)\b|$)|tu dung|dung o nha|(?:an|uong) (?:o )?nha)\b", n))
    no_sweet = bool(re.search(r"\b(?:khong (?:an |thich |uong |dung )?(?:\w+ )?(?:ngot|duong)|kieng (?:ngot|duong)|it ngot|chang thich ngot|khong ua ngot)\b", n)) and not re.search(r"\bkhong (?:can )?kieng\b", n)
    if re.search(r"\bchau (?:noi|ngoai)\b|\bthang chau\b", n) and not re.search(r"\b(?:cho|bieu|tang) (?:\w+ )?(?:ong|ba|me|bo|cu)\b", n):
        elder = False  # "bà mua cho thằng cháu nội": người dùng là cháu
    likes_sweet = bool(re.search(r"\b(?:khong (?:can )?kieng|thich ngot|ua ngot|an ngot duoc|co duong|ngot (?:chut|ti))\b", n)) and not re.search(r"\b(?:khong|chang|chua|chang con|bot) (?:con )?(?:thich|ua) ngot\b", n)
    if re.search(r"\b(?:cac loai|loai san pham|danh muc|nhung san pham|cac san pham|san pham tieu bieu)\b", n) and not (kid or elder or gift or no_sweet or likes_sweet):
        return None  # xin xem danh sách chung: để lớp gợi ý theo trang trả lời
    if not (kid or elder or gift or home or likes_sweet or no_sweet and (in_talk or buying)):
        return None
    if short and re.search(r"\b(?:khong|sao|gi|bao nhieu|the nao)\b", n) and not (likes_sweet or no_sweet) and not (re.search(r"\bthi sao\b", n) and (kid or elder or gift)):
        return None

    def ans(rule: str, head: str, codes: list[str], tail: str) -> CuratedAnswer:
        return CuratedAnswer(rule=f"talk_{rule}", reply=f"{head}\n{_price_lines(codes, catalog)}\n{tail}", product_codes=codes, image_mode="products")

    if likes_sweet and not kid:
        return ans("sweet_ok", "Dạ vậy mình dùng yến đường phèn ạ, vị ngọt thanh:", ["KN-YDP70", "DT-YDP70", "DT-YTV70"], "Anh/chị lấy loại nào, mấy hũ ạ?")
    small_age = re.search(r"\b(\d{1,2}) tuoi\b", n)
    if gift and short and has_refs or no_sweet and elder and short:
        return None
    if gift and not no_sweet:
        return ans("gift", "Dạ hộp quà biếu bên em có:", _GIFT, "Anh/chị định biếu tầm bao nhiêu tiền, mấy hộp ạ?")
    if kid and not elder:
        both = home and bool(re.search(r"\b(?:ong xa|ba xa|chong|vo|nha)\b", n))
        if both:
            return ans("family", "Dạ nhà mình có cả người lớn và bé thì em gợi ý:", ["KN-YDP70", "DT-YDP70", "KN-YKC70", "KN-YKT70"], "Hai loại sau là cho bé từ 1 tuổi. Anh/chị lấy mỗi loại mấy hũ ạ?")
        return ans("kids", "Dạ cho bé từ 1 tuổi có:", _KIDS[:3], "Anh/chị lấy loại nào, mấy hũ ạ?" if small_age else "Bé nhà mình mấy tuổi rồi ạ?")
    if no_sweet or diabetes and elder:
        return ans("no_sugar", "Dạ kiêng ngọt thì hợp yến không đường, dùng Isomalt thay đường ạ:", ["DT-YKD70", "DT-YKD70HQ"], "Anh/chị lấy hũ lẻ dùng thử hay hộp 6 hũ ạ?")
    if elder:
        return ans("elder", "Dạ người lớn tuổi thì hợp yến hũ 70ml, dễ uống. Kiêng ngọt thì chọn loại không đường (dùng Isomalt):", ["KN-YDP70", "DT-YKD70", "DT-YDT70"], "Nhà mình có kiêng ngọt không ạ?")
    return ans("home", "Dạ dùng hằng ngày thì có yến hũ 70ml:", ["KN-YDP70", "DT-YDP70", "DT-YKD70", "DT-YTV70"], "Anh/chị thích loại nào ạ?")


def gift_budget_answer(message: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Quà sếp tầm 500k": các hộp quà gần mức tiền khách nói, từ cao xuống."""
    n = talk_norm(message)
    nums = [int(x) for x in re.findall(r"\bp(\d{6,7})\b", n)]
    if not nums or re.search(r"\b(?:chot|hom khac|de sau|mua sau|dong y)\b", n) or not re.search(r"\b(?:qua|bieu|tang|sep|doi tac)\b", n) or clause_quantity(n):
        return None
    top = max(nums)
    low = min(nums) if len(nums) >= 2 and re.search(r"\b(?:den|toi|tu)\b", n) else 0
    boxes = [p for c in [*_GIFT, "DT-YKD70HQ", "CYH2"] if (p := catalog.get_by_code(c)) and p.get("in_stock") and low <= int(p["price_vnd"]) <= top * 1.1]
    if not boxes and low:
        boxes = [p for c in [*_GIFT, "DT-YKD70HQ", "CYH2"] if (p := catalog.get_by_code(c)) and p.get("in_stock") and int(p["price_vnd"]) <= top * 1.1]
    boxes = sorted(boxes, key=lambda p: -int(p["price_vnd"]))[:3]
    if not boxes:
        return None
    codes = [str(p["product_code"]) for p in boxes]
    label = f"{fmt_vnd(low)} đến {fmt_vnd(top)}" if low else fmt_vnd(top)
    return CuratedAnswer(rule="talk_gift_budget", reply=f"Dạ quà biếu tầm {label} thì có:\n{_price_lines(codes, catalog)}\nAnh/chị chọn hộp nào, mấy hộp ạ?", product_codes=codes, image_mode="products")


_INGREDIENTS = ("bach qua", "tao do", "hat sen", "ky tu", "nhan nhuc", "vitamin d3", "lysine", "taurine")
_WANT_RE = re.compile(r"\b(?:muon|can|co|tim|chon|goi y|xem|gia|tu van|thich|uu tien|quan tam|cam|dung)\b")
_NOT_PICK_RE = re.compile(
    r"\b(?:ship|giao|doi tra|tra hang|thanh toan|chuyen khoan|bao quan|han su dung|de duoc|giam gia|khuyen mai|uu dai|ma giam|voucher|khac nhau|so sanh|hay la|bau|mang thai|benh|di ung|thuoc|tieu duong|"
    r"thanh phan|bao nhieu phan tram|ty le|ham luong|chot|dat|len don|them|bo (?:\w+ )?(?:\d|mon|hop|hu|loc|khay|do|ra)|huy|doi sang lay|may hu|may goi|may cay|may chen|uong may|mo ra|la (?:\w+ )?gi|doi thanh|cach dung|dung (?:sao|the nao)|dung khong|phai khong|may ngay|kinh doanh|bao gom|mat ngu|chay|kcal|calo|con hang|het hang|vi nao|vi gi|ca hai|ma dt|lieu luong|may tuoi|bot sua|tiet kiem|re hon bao nhieu|chenh nhau|lech nhau|tat ca 6|6 mau|4 mau|ca 4)\b"
)


_STORE_Q_RE = re.compile(
    r"\b(?:cat|giu|bao quan|de|dat|luu) (?:\w+ ){0,6}?(?:o dau|cho nao|the nao|ra sao|lam sao|duoi|bao nhieu do|may do|nhiet do|ngan mat|tu lanh|nang|cua kinh|noi nao)\b|\bnhiet do bao quan\b|\bnang chieu\b|\btranh (?:anh )?nang\b"
)
_CONTENT_WORDS = (
    ("bach qua", "bạch quả"), ("tao do", "táo đỏ"), ("hat sen", "hạt sen"), ("ky tu", "kỷ tử"), ("nhan nhuc", "nhãn nhục"), ("vitamin d3", "Vitamin D3"), ("vitamin", "Vitamin"),
    ("lysine", "Lysine"), ("taurine", "Taurine"), ("canxi", "Canxi"), ("bot sua", "bột sữa"), ("chiet xuat rong nho", "chiết xuất rong nho"), ("cot xoai", "cốt xoài"), ("isomalt", "Isomalt"),
    ("dong trung", "đông trùng hạ thảo"), ("rau cau", "bột rau câu"), ("duong phen", "đường phèn"), ("huong trai cay", "hương trái cây"), ("fucoidan", "Fucoidan"), ("nuoc ep", "nước ép"),
)
_UNPUBLISHED = (
    (r"natri|sodium", "lượng natri"), (r"chat xo", "lượng chất xơ"), (r"(?:chat )?dam|protein|sialic", "lượng đạm"),
    (r"chat beo", "lượng chất béo"), (r"kcal|calo|calories", "số calo"),
    (r"hop kim|milimet|\bmm\b|day bao nhieu|brix|chiu nhiet|noi hap|ap suat|(?:may|bao nhieu) hat sen|(?:may|bao nhieu) qua tao", "thông số kỹ thuật chi tiết"),
)
R4_SENTENCE = "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"

def _consultation_products(n: str, catalog: CatalogStore, refs: list[str], *, variants: bool) -> list[dict[str, Any]]:
    attrs = phrase_attrs(re.sub(r"\b(?:khong phai|tru) (?:loai )?premium\b", "", n), set())
    attrs.pop("price", None)
    if brands := re.findall(r"\b(?:khanest|dtnest)\b", n):
        if len(set(brands)) == 2:
            attrs.pop("brand", None)
    if re.search(r"\bhop bieu\b", n):
        attrs["kind"] = "hop"
    if re.search(r"\bfor kids\b", n):
        attrs.update(lines=["tre em"], brand="dtnest", kind=attrs.get("kind", "hu"))
    if re.search(r"\bzip\b", n):
        attrs["kind"] = "goi"
    if re.search(r"\b(?:che (?:yen )?(?:rong nho|ngu vi))\b", n) and not re.search(r"\bhop\b", n):
        attrs["kind"] = "chen"
    seen = [p for code in refs if (p := catalog.get_by_code(code))]
    named = any(attrs.get(key) for key in ("brand", "lines", "flavor"))
    if not named and (ordinal := pick_ordinal(n, refs)) and (p := catalog.get_by_code(ordinal)):
        return [p]
    if not attrs.get("lines") and seen:
        prior = {family_base(p["product_code"], catalog) for p in seen}
        prior_attrs = [phrase_attrs(talk_norm(p["product_name"]), set()) for p in seen]
        if len(prior) == 1 or all(a.get("lines") == prior_attrs[0].get("lines") and a.get("brand") == prior_attrs[0].get("brand") for a in prior_attrs):
            for key in ("brand", "lines", "flavor"):
                if value := prior_attrs[0].get(key):
                    attrs.setdefault(key, ["che"] if key == "lines" and attrs.get("pack") and "che" in value else value)
            named = named or bool(attrs.get("lines"))
        if not variants and not any(attrs.get(key) for key in ("kind", "size", "pack")) and len(seen) == 1 and _product_matches(seen[0], attrs):
            return seen
    if not named:
        return []
    if variants:
        attrs.pop("kind", None)
    return find_products(attrs, catalog)


def _catalog_consultation(n: str, raw: str, catalog: CatalogStore, refs: list[str]) -> CuratedAnswer | None:
    """Ưu tiên một câu hỏi đọc dữ liệu danh mục khi đã xác định rõ món và thông tin cần trả lời."""
    if re.search(r"\b(?:khuyen mai|uu dai|chiet khau|giam gia|bot gia|gia cao|dat vay|khac nhau|so sanh|chi nhanh|cua hang nao|bi hong|da qua han|mau gi|danh sach|hang (?:con lai|kia|dat hon|re hon))\b", n):
        return None

    def asks(pattern: str) -> bool:
        return bool(re.search(rf"\b(?:{pattern})\b", n))

    def missing(detail: str = "") -> CuratedAnswer:
        detail = detail.replace(" ạ. ", ". ")
        return CuratedAnswer("product_fact_missing", f"{detail}{R4_SENTENCE}", business_state="CONSULT_MISSING_FIELD", image_mode="none")

    if asks(r"natri|sodium|miligam|milligram|tach le|ban le nua|nua hop|nua loc|nua khay|nua tui") or asks(r"kieng duong kinh") and asks(r"muon mua|muon lay"):
        return None
    if asks(r"kcal|calo|calories") and asks(r"yen|thach") and not asks(r"eat clean|an chay|giam can|thanh phan") and (not asks(r"rong nho") or asks(r"thach")):
        return missing("Dạ chưa có thông tin calo của sản phẩm này ạ. ")
    if asks(r"loai nao hop|uong loai nao|an loai nao|dung loai nao|thang(?: thu)?\s*[4-9]"):
        return None

    # Giá khách nêu để xác nhận và các quy định thời hạn ngoài hướng dẫn cất giữ có nhánh riêng.
    if asks(r"p\d+") and asks(r"dung (?:khong|ha|chua)|phai khong") or asks(r"s800g|tho yen|yen tuoi") and asks(r"may ngay|de (?:ngoai )?duoc bao lau"):
        return None
    n = re.sub(r"\b(?:mot|1) (?:kg|ky|ki)\b", "s1000g", n)
    n = re.sub(r"\bnua (?:kg|ky|ki)\b", "s500g", n)
    n = re.split(r"\b(?:de (?:anh |chi |minh )?so voi|(?:anh|chi|minh) thay co ca)\b", n, maxsplit=1)[0].strip()
    if asks(r"rong nho") and not asks(r"thach|che|baby joy"):
        if asks(r"i ot|iodine"):
            return missing()
        if asks(r"ngan da|tu dong|(?:kem|co san).*(?:goi )?sot"):
            if asks(r"okinawa|khasea") and not asks(r"va|de ngoai|nhiet do phong|lam hong"):
                return missing()
            return None
        if asks(r"(?:nuoc )?cham (?:nao|gi|voi)|sot gi") and not asks(r"tang|kem"):
            policy = next((p["content"] for p in catalog.policies if p["policy_id"] == "POL_CTX_RONGNHO_SAUCE"), "")
            guidance = policy.split("Riêng", 1)[0].strip()
            if guidance:
                return CuratedAnswer("product_sauce", f"Dạ {guidance[0].lower()}{guidance[1:]}", image_mode="none")
        if asks(r"(?:ngam|so che).*(?:an|dung) trong bao lau|(?:da ngam|ngam.*xong).*(?:nen an|bao lau)") and not asks(r"chua ngam"):
            policy = next((p["content"] for p in catalog.policies if p["policy_id"] == "POL_TOP_RONGNHO_PREP"), "")
            window = re.search(r"dùng trong vòng (\d+ phút)", policy)
            if window:
                return CuratedAnswer("product_soak_window", f"Dạ mình nên dùng rong trong vòng {window[1]} sau khi sơ chế ạ.", image_mode="none")

        if asks(r"s100g.*ngam.*(?:bao nhieu|may) (?:g|gam)|ngam.*no ra.*(?:bao nhieu|may) (?:g|gam)|s100g.*no ra.*bao nhieu"):
            return _r_rong_nho_prep(f" {n} bao nhieu gam ", raw, catalog)
    list_formats = asks(r"quy cach|gia (?:tung (?:loai|co|quy cach)|ca|lan luot)|(?:hu|goi)\b.*\b(?:voi|va|lan|hay)\b.*\b(?:hop|loc|khay)|cac co")
    is_price = asks(r"gia(?! dinh| su)|bao tien|bao nhieu tien|may tien|moi hang bao nhieu")
    quantity_question = asks(r"(?:co|chia|gom|trong).*(?:may|bao nhieu) (?:goi|cay|chen|hu)|(?:may|bao nhieu) (?:goi|cay|chen|hu) (?:trong|ben trong)|bao nhieu (?:ml|gam|g)") and not asks(r"to nhat|lon nhat|dung tich lon nhat")
    is_percent = (asks(r"phan tram|ty le|ti le") or "%" in raw) and not asks(r"giam|chiet khau|sale|chu shop|admin|mien phi|uu dai")
    is_storage = asks(r"bao quan|cat (?:lai|phan|sao|kieu|lanh|o dau|the nao)|(?:da mo|mo (?:ra|nap|roi)|khui|chua ngam).*(?:cat|giu|de duoc|may gio|bao lau|tu mat|ngan mat)")
    is_usage = asks(r"can lac|nen lac|an (?:lien|luon|truc tiep)|cach (?:dung|uong|an)|(?:uong|dung) (?:truc tiep )?(?:nhu nao|nhu the nao|the nao|sao)|muc.*(?:dung|bao nhieu)|so che")
    is_ingredients = asks(r"thanh phan|(?:pha|lam) tu (?:gi|nhung gi)|nguyen lieu|chat tao ngot|tao ngot gi|duong (?:gi|kinh|phen khong)|gom (?:bon |4 |nam |5 )?vi nao|gom (?:nhung )?(?:chat|vi|gi)|co them gi|co (?:hat sen|tao do).*(?:ben trong|khong|ha)")
    is_unknown_amount = asks(r"kcal|calo|calories|(?:gam|gram) isomalt|isomalt.*(?:may|bao nhieu) (?:gam|gram)|dai rong cao")
    stock_question = asks(r"con (?:ban|vi|mua|hang|khong)|co san|dat duoc khong|mua duoc khong")
    context_price = (
        bool(refs)
        and ("?" in raw or asks(r"bao nhieu|bao tien|gia(?! dinh)|thi sao"))
        and asks(r"^(?:(?:vay|the|con) )?(?:loai|hop|loc|khay|hu|s1000g)|(?:mot|1) (?:ky|ki)")
        and not asks(r"uong lanh|uop lanh|uong nong|ham nong|an lanh|uong (?:duoc|sao|the nao)|dung (?:duoc|sao|the nao)|an (?:duoc|sao|the nao)|duoc khong|duoc chua|co sao")
    )
    if asks(r"gia le.*(?:khay|loc|hop)|(?:khay|loc|hop).*gia le"):
        list_formats = True
    is_price = is_price or (
        asks(r"bao nhieu") and asks(_UNITS)
        and not (quantity_question or is_percent or is_storage or is_usage or is_ingredients or is_unknown_amount)
    )
    if not (is_price or list_formats or quantity_question or is_percent or is_storage or is_usage or is_ingredients or is_unknown_amount or stock_question or context_price):
        return None

    # Câu hỏi so sánh, chênh giá, câu hỏi 2 ý, thông số chưa công bố hoặc hàng chưa bán: nhường lớp chuyên biệt
    if (is_price or list_formats or context_price) and asks(
        r"so voi|khac (?:nhau|gi|cho nao)|tiet kiem|re hon bao nhieu|chenh nhau|lech nhau|bang nhau khong"
        r"|tui xach|quai|bot sua|lieu luong|uong may|tang kem|duoc tang|may tuoi|combo be khoe|nhan sam"
        r"|giam bao nhieu|giam duoc|giam con|voucher|ma giam|khuyen mai|uu dai|dtfood|khachmoi"
        r"|brix|chiu nhiet|hop kim|sialic|protein|noi hap|ap suat|chan yen kho|vun yen|dong lon"
        r"|bao nhieu hat|bao nhieu qua|may hat sen|may qua tao|nam trong muc|vua tien|con du|du may k|thua bao nhieu"
        r"|vi gi|nhung vi|may vi|vi nao|gom nhung"
    ):
        return None
    if (is_price or list_formats or context_price) and re.search(r"\b500\s*g\b", n) and re.search(r"\b1000\s*g\b|\b1\s*kg\b", n):
        return None

    # Một số câu hỏi báo giá theo số lượng phải tiếp tục đi qua luồng tính đơn.
    packs = re.sub(r"(\b(?:khay|loc|hop)\b(?: \w+){0,9}?) (?:2|4|5|6|12|15) (?:hu|goi|chen|cay|tui|thanh)\b", r"\1", n)
    if is_price and (asks(r"tong|het tat ca|tinh tien|bao nhieu (?:khau phan|nguoi|lan)|may (?:nguoi|lan|khau phan)") or re.search(r"\b(?:[2-9]|\d{2,3}) (?:hu|hop|khay|loc|goi|tui|chen|tho)\b", packs)):
        return None
    if is_price and (is_percent or is_storage or is_usage or is_unknown_amount):
        return None

    # Câu hỏi giá nêu nhiều vị hoặc yêu cầu theo thứ tự cụ thể: nhường cho luồng đọc nhiều món.
    flavors_asked = re.findall(r"\b(?:duong phen|khong duong|dong trung|tu vi|ngu vi|rong nho|dau|xoai|vai|viet quat)\b", n)
    if (is_price or list_formats) and (len(set(flavors_asked)) >= 2 or asks(r"theo thu tu")):
        return None
    products = _consultation_products(n, catalog, refs, variants=list_formats)
    if not products:
        if is_storage and asks(r"yen chung") and asks(r"uong con|con nua hu") and not asks(r"be|tre em"):
            policy = next((p["content"] for p in catalog.policies if p["policy_id"] == "POL_TOP_SHELFLIFE"), "")
            opened = re.search(r"sau khi mở nắp [^.]+", policy)
            if opened:
                return CuratedAnswer("product_opened_storage", f"Dạ {opened[0].strip()} ạ.", image_mode="none")
        return None
    if stock_question and (out := [p for p in products if not p["in_stock"]]) and len(products) == 1:
        product = out[0]
        listed = f" Giá niêm yết {_per(product)} ạ." if is_price else ""
        alts = [
            p for p in catalog.products
            if p["in_stock"] and group_of(p["product_code"]) == group_of(product["product_code"]) and p["product_code"] != product["product_code"]
        ]
        alt = alts[0] if alts else None
        suggest = f" Mình có thể tham khảo {alt['product_name']} ({_per(alt)}) ạ." if alt else ""
        return CuratedAnswer(
            "product_out_of_stock",
            f"Dạ {product['product_name']} đang tạm hết hàng ạ.{listed}{suggest}",
            product_codes=[p["product_code"] for p in alts[:3]],
            image_mode="products" if alts else "none",
        )

    if list_formats and asks(r"loc") and asks(r"co (?:ban )?loc.*khong") and not any(product_kind(p) == "loc" for p in products):
        return None
    if is_price or (not quantity_question and (list_formats or context_price) and not (is_storage or is_usage or is_ingredients or is_percent or is_unknown_amount)):
        if not 1 <= len(products) <= 4 or len(products) > 1 and not (list_formats or asks(r"khanest.*dtnest|dtnest.*khanest")):
            return None
        if not all(p["in_stock"] for p in products):
            return None
        if len(products) > 1:
            reply = "Dạ giá từng quy cách ạ:\n" + "\n".join(f"- {p['product_name']}: {_per(p)}" for p in products)
            if list_formats:
                reply += "\nAnh/chị muốn chọn quy cách nào ạ?"
        else:
            p = products[0]
            reply = f"Dạ {p['product_name']} giá {_per(p)} ạ."
        return CuratedAnswer("product_price", reply, product_codes=[p["product_code"] for p in products])

    # So sánh % tổ yến giữa 2 dòng vừa nhắc ("hai loại đó loại nào tỷ lệ tổ yến nhiều hơn?")
    if is_percent and asks(r"hai loai|2 loai|loai nao.*(?:nhieu hon|cao hon)") and len(refs) >= 2:
        seen_lines: set[str] = set()
        cmp_rows: list[tuple[dict[str, Any], int]] = []
        for c in refs:
            p0 = catalog.get_by_code(c)
            if not p0:
                continue
            b = family_base(p0["product_code"], catalog)
            base_p = catalog.get_by_code(b) or p0
            if base_p["product_code"] in seen_lines:
                continue
            m_pct = re.search(
                r"tổ yến[^,;.()]{0,35}?\((\d{1,2})\s*%\)|(\d{1,2})\s*%\s*(?:sợi\s+)?tổ yến",
                str(base_p.get("ingredients") or ""),
                re.IGNORECASE,
            )
            if m_pct:
                seen_lines.add(base_p["product_code"])
                cmp_rows.append((base_p, int(m_pct.group(1) or m_pct.group(2))))
        if len(cmp_rows) >= 2:
            cmp_rows.sort(key=lambda x: x[1], reverse=True)
            top_p, top_pct = cmp_rows[0]
            other_p, other_pct = cmp_rows[1]
            if top_pct > other_pct:
                return CuratedAnswer(
                    "product_fact",
                    f"Dạ {top_p['product_name']} có tỷ lệ tổ yến cao hơn ({top_pct}% so với {other_pct}% của {other_p['product_name']}) ạ.",
                    product_codes=[top_p["product_code"], other_p["product_code"]],
                    image_mode="none",
                )

    # Các quy cách cùng dòng có thể có cùng thành phần. Đọc hũ/chén lẻ của đúng dòng nếu chưa chọn quy cách.
    bases = {family_base(p["product_code"], catalog) for p in products}
    if len(products) != 1 and len(bases) != 1:
        return None
    product = products[0] if len(products) == 1 else catalog.get_by_code(next(iter(bases)))
    if not product:
        return None
    name, code = product["product_name"], product["product_code"]
    body = ""
    ingredients = _clean_ref(product.get("ingredients"))

    if is_unknown_amount:
        if asks(r"kcal|calo|calories") and group_of(code) != "rong_nho":
            return missing("Dạ chưa có thông tin calo của sản phẩm này ạ. ")
        if asks(r"isomalt|dai rong cao"):
            return missing()
        return None
    if is_storage:
        if group_of(code) == "rong_nho" and asks(r"may thang|bao nhieu thang|han su dung"):
            policy = next((p["content"] for p in catalog.policies if p["policy_id"] == "POL_TOP_SHELFLIFE"), "")
            shelf_life = re.search(r"Rong nho tách nước[^.]+", policy)
            if shelf_life:
                return CuratedAnswer("product_shelf_life", f"Dạ {shelf_life[0].rstrip()}.", product_codes=[code], image_mode="none")
        guide = _clean_ref(product.get("storage_guide"))
        if not guide:
            return missing()
        opened = asks(r"mo|khui") and not asks(r"chua (?:mo|khui)|chua ng[aâ]m")
        parts = re.split(r";\s*|\.\s+", guide)
        detail = parts[-1] if opened and len(parts) > 1 else guide
        body = f"với {name}, {detail[0].lower()}{detail[1:]}"
    elif is_usage:
        detail = _clean_ref(product.get("usage_guide"))
        if detail:
            body = f"với {name}, {detail[0].lower()}{detail[1:]}"
    elif is_percent:
        share = re.search(r"(?:tổ yến|sợi yến)[^,()]{0,65}\((\d{1,2}%)\)", ingredients, re.IGNORECASE)
        if not share:
            return missing(f"Dạ {name} chưa có tỷ lệ tổ yến công bố ạ. ")
        body = ingredients if is_ingredients else f"{name} có {share[1]} tổ yến"
    elif is_ingredients:
        if asks(r"duong kinh|chat tao ngot|tao ngot gi") and re.search(r"\bisomalt\b", normalize_vn(ingredients)):
            body = f"{name} dùng Isomalt để tạo ngọt"
            if "khong duong kinh sucrose" in normalize_vn(ingredients):
                body += ", không dùng đường kính sucrose"
        else:
            body = f"Thành phần của {name} gồm {ingredients}" if ingredients else ""
    elif quantity_question:
        if code in ("CYH2", "CYH4", "HCYTT") and asks(r"rong nho|ngu vi"):
            body = ingredients
        else:
            body = f"{name}, quy cách {product['unit']}"
    else:
        return None
    if not body:
        return missing()
    tail = " Mẫu này đang tạm hết hàng ạ." if not product["in_stock"] else ""
    return CuratedAnswer("product_fact", f"Dạ {body.rstrip('.')} ạ.{tail}", product_codes=[code], image_mode="none")


def product_fact_answer(message: str, catalog: CatalogStore, refs: list[str]) -> CuratedAnswer | None:
    """Câu hỏi về thành phần, bảo quản, cách dùng của một món: đọc đúng cột của món đó trong Products.csv; cột trống hoặc số liệu chưa công bố thì nói chưa có."""
    text = re.sub(r"(?i)\bkn\b", "khanest", re.sub(r"(?i)\bbj\b", "baby joy", re.sub(r"(?i)\bvit(?=amin|\b)(?:amin)?", "vitamin", message)))
    n = re.sub(r"\btre e\b", "tre em", re.sub(r"\b(?:bn|bnh) do\b", "bao nhieu do", talk_norm(text)))
    n = re.sub(r"\b(?:hong|hem|khum|hok|hg|ko|k)\b", "khong", n)
    if not n or len(n.split()) > 35 or re.search(r"\b(?:ship|giao hang|tieu duong|mang thai|bau|di ung|benh|thuoc|bao mat)\b", n):
        return None
    if re.search(r"\b(?:doi|sua|cap nhat) dia chi\b", n):
        return None

    # Câu đặt hàng kèm SĐT hoặc lệnh đặt/chốt rõ số lượng (không hỏi giá): nhường luồng đặt đơn.
    has_phone = bool(re.search(r"(?<!\d)(?:0|\+?84)\d{9}(?!\d)", re.sub(r"[ .-]", "", message)))
    asks_price_q = "?" in message or bool(re.search(r"\b(?:bao nhieu|gia sao|may tien|bao tien)\b", n))
    action_quantity = re.search(r"\b(?:lay|dat|chot|mua)(?:\s+\w+){0,5}\s+\d+\s+(?:hu|hop|loc|khay|goi|tui|chen|tho)\b|\b(?:lay|dat|chot|mua) \d", n)
    if has_phone and not asks_price_q:
        return None
    if action_quantity and not asks_price_q:
        return None

    # Câu báo giá ngắn nêu rõ quy cách có thể đi qua luồng đọc lượt chat hiện có.
    if not refs and re.fullmatch(rf"(?:{_UNITS}) (?:[a-z]+ ){{1,4}}gia sao", n):
        return None

    if not action_quantity or asks_price_q:
        if answer := _catalog_consultation(n, message, catalog, refs):
            return answer
    if action_quantity:
        return None

    def missing() -> CuratedAnswer:
        return CuratedAnswer(rule="fact_missing", reply=R4_SENTENCE, image_mode="none", business_state="CONSULT_MISSING_FIELD")

    asks = bool(re.search(r"\b(?:bao nhieu|may|gi|nao|chinh xac)\b", n))
    for pat, label in _UNPUBLISHED:
        if label != "số calo" and asks and re.search(rf"\b(?:{pat})\b", n) and not re.search(r"\brong nho tach nuoc\b", n):
            return missing()
    plain = normalize_vn(text)
    if re.search(r"\blo\b", plain) and re.search(r"\b(?:ngay nao|chinh xac|hom nay)\b", plain) and re.search(r"\b(?:han|date|san xuat)\b", plain):
        return missing()
    n_store = re.sub(r"\bda nang\b", "danang", n)
    nth = re.search(r"\b(?:dau tien|thu nhat|so 1|thu (?:hai|ba|2|3))\b", n)
    store_q = bool(_STORE_Q_RE.search(n_store)) and not re.search(r"\b(?:da mo|mo nap|mo ra|khui|mo hop|ngan da|dong da|bao lau|may (?:ngay|thang)|han su dung)\b", n_store.replace("chua mo nap", "chua dung").replace("chua mo", "chua dung"))
    has = [(k, v) for k, v in _CONTENT_WORDS if re.search(rf"\b{k}\b", n)]
    content_q = bool(has) and bool(re.search(r"\bco (?:\w+ ){0,5}?khong\b", re.sub(r"\bkhong (?=duong)", "", n)) or re.search(r"\bnuoc ep (?:trai cay )?gi\b", n)) and not re.search(r"\b(?:gia|loai nao|hu le|hop qua|ban|tot|mua|la (?:\w+ )?gi)\b", n)
    use_q = bool(re.search(r"\b(?:uong|dung|an) (?:\w+ ){0,2}?(?:may|bao nhieu) (?:hu|chen|cay)\b", n) and re.search(r"\b(?:hang ngay|moi ngay|1 ngay|mot ngay|ngay)\b", n) or nth and re.search(r"\bcach dung\b|\bdung (?:sao|the nao)\b", n)) and not re.search(r"\b(?:be|tuoi|chau|ong|ba|me|bo)\b", n)
    if not (store_q or content_q or use_q):
        return None
    if nth and use_q:
        code = pick_ordinal(n, refs) or (refs[0] if refs and re.search(r"\b(?:dau tien|thu nhat|so 1)\b", n) else None)
        found = [p for p in [catalog.get_by_code(code or "")] if p]
    else:
        look = n
        for k, _ in has if content_q else []:
            look = re.sub(rf"\bco (?:\w+ ){{0,3}}?{k}\b.*$", "", look)  # "trong chén ngũ vị có bạch quả không": bạch quả là điều hỏi, không phải tên món
        if store_q:
            look = re.sub(r"\b(?:de|cat|giu) (?:\w+ )?(?:trong )?(?:kho|tu|hop)\b", " ", look)
        found = resolve_product(re.sub(r"\bnuoc ep (?:trai cay )?gi\b", " ", look), catalog, refs, [], focus=refs[0] if refs else None)
    found = [p for p in found if p]
    if not found or len(found) > 4:
        return None
    p = next((x for x in found if product_kind(x) in ("hu", "chen")), found[0]) if len(found) > 1 else found[0]
    name, codes = str(p["product_name"]), [str(p["product_code"])]

    def say(reply: str) -> CuratedAnswer:
        return CuratedAnswer(rule="fact", reply=reply, product_codes=codes, image_mode="none")

    def low1(s: str) -> str:
        return s[:1].lower() + s[1:]

    if use_q:
        guide = str(p.get("usage_guide") or "").strip()
        return say(f"Dạ {name}: {low1(guide)} ạ.") if guide else missing()
    if store_q:
        guide = str(p.get("storage_guide") or "").strip().rstrip(".")
        if not guide:
            return missing()
        g = normalize_vn(guide)
        lead = "Dạ"
        if re.search(r"\bnang\b|\bcua kinh\b", n_store):
            if re.search(r"\bnang\b|\bkho\b|\bmat\b", g):
                lead = "Dạ mình không nên để chỗ nắng ạ."
        elif re.search(r"\bngam\b", n) and re.search(r"\b(?:qua dem|sang mai|tu lanh|ngan mat|de lau)\b", n):
            return say("Dạ không nên ngâm rong nho để qua đêm ạ. Anh/chị chỉ ngâm nước sạch 3–5 phút và dùng trong vòng 30 phút để giữ độ giòn nhé.")
        elif re.search(r"\bngan mat\b|\btu lanh\b", n) and "ngan mat" in g:
            lead = "Dạ được ạ."
        body = f"{name}: {low1(guide)}" if lead == "Dạ" else f"Hướng dẫn cho {name}: {low1(guide)}"
        return say(f"{lead} {body}{' ạ.' if lead == 'Dạ' else '.'}")
    parts = str(p.get("ingredients") or "").strip()
    if not parts:
        return missing()
    if re.search(r"\bnuoc ep (?:trai cay )?gi\b", n):
        return say(f"Dạ {name} gồm: {low1(parts)} ạ.")
    words = normalize_vn(parts)
    key, label = has[0]
    if key in normalize_vn(name) and key != "chiet xuat rong nho":
        return None  # "có hộp yến đông trùng không": hỏi món, không phải hỏi thành phần
    sure = [x.strip(" ()") for x in re.split(r"[,(]", parts) if key in normalize_vn(x)]
    if sure:
        return say(f"Dạ có ạ, {name} có {low1(sure[0]) if not sure[0][:1].isupper() or key not in ('vitamin d3', 'vitamin', 'lysine', 'taurine', 'canxi') else sure[0]}. Thành phần gồm: {low1(parts)}.")
    if not set(key.split()) <= set(words.split()):
        return say(f"Dạ bảng thành phần của {name} không ghi {label} ạ. Thành phần gồm: {low1(parts)}.")
    return None


def pick_answer(message: str, catalog: CatalogStore, refs: list[str]) -> CuratedAnswer | None:
    """Khách nêu rõ hãng, dòng, quy cách hoặc tầm tiền: đưa đúng món khớp hết điều kiện; không có thì nói thẳng và nêu món gần nhất.

    Vế bị loại ("chứ không lấy hũ lẻ", "thay vì mua hũ lẻ") không tính là điều kiện; quy cách nói cụt thì lấy dòng đang xem.
    """
    raw = unicodedata.normalize("NFC", spell_money(message))
    raw_norm = normalize_vn(raw)
    # Fail-closed: khách so sánh 2 hãng (KhaNest vs DTNest) hoặc phân vân chọn hộp sang hơn -> nhường lớp so sánh/AI
    if ("khanest" in raw_norm and "dtnest" in raw_norm) or re.search(r"\b(?:phan van|sang hon|dep hon|nen chon)\b", raw_norm):
        return None
    # Fail-closed: khách đặt điều kiện loại trừ hãng/dòng ("không lấy KhaNest, không lấy rong nho") kèm gợi ý/ngân sách -> nhường need_picker lọc đủ no_brands/no_lines
    if re.search(r"\b(?:khong|ko|dung) (?:lay|mua|thich|chon|dung|can)\b", raw_norm) and re.search(
        r"\b(?:ngan sach|goi y|tu van|dung \d{2,4}k)\b", raw_norm
    ):
        return None
    cut = re.sub(r"(?i)[,;]?\s*(?:chứ |chu )?(?:không|khong|ko) (?:phải|phai|lấy|lay|mua|muốn|muon)\b[^,.;?!]*|\bthay vì\b[^,.;?!]*", " ", raw)
    n = re.sub(r"\bx[eé] le\b", " ", talk_norm(cut))
    if not n or len(n.split()) > 40 or clause_quantity(re.sub(r"\btong (?:\w+ )?\d+ \w+|\b(?:can |hop |du )?\d{1,2} (?:hu|chen|goi|cay)\b", " ", n)) or _BUY_RE.search(n) and re.search(r"\b(?:lay|mua)(?: (?:cho|giup|gium) (?:minh|em|chi|anh|toi|tui))? \d", n) or re.search(
        r"^(?:(?:em|minh|chi|anh|toi|tui) )?(?:lay|dat|mua|danh|cot|gom|can)(?: (?:cho|giup|gium))?(?: (?:minh|em|chi|anh|toi|tui))? (?:\d{1,3}|mot|hai|ba|bon|nam|sau|cap|doi) (?:hu|hop|loc|khay|goi|tui|chen|tho)\b", n
    ) or _NOT_PICK_RE.search(n) or not _WANT_RE.search(n):
        return None
    if re.search(r"\b(?:danh sach|cac vi|nhung loai)\b", n) and "hop qua" in n and not re.search(r"\b(?:duong phen|khong duong|tu vi|dong trung|tre em)\b", n):
        return None
    a = phrase_attrs(n, set())
    lines = [x for x in a.get("lines") or []]
    low, high = parse_budget(cut)
    if low is None and high is None and (m := re.search(r"\b(?:cam|tam|khoang|co|duoi|toi da|khong qua|ngan sach|chua toi) (?:co |chung )?p(\d+)\b", n)):
        high = int(m.group(1))
    if not lines and re.search(r"\b(?:chau|be|con) (?:\w+ ){0,2}?\d{1,2} tuoi\b|\bcho be\b", n):
        lines = ["tre em"]
    if not a.get("kind") and re.search(r"\bhop nguyen\b|đóng hộp|dong hop\b|\bhop qua\b", cut.lower()):
        a["kind"] = "hop"
    packs = re.findall(r"\b(\d{1,2}) (hu|chen|goi|cay)\b", normalize_vn(cut))
    said = {k for k in ("brand", "size", "flavor") if a.get(k)} | ({"lines"} if lines else set())
    budget = low is not None or high is not None
    inherited = False
    old = [p for c in refs if (p := catalog.get_by_code(c))]
    if not said and old and (a.get("kind") or packs) and not (budget and not packs) and (packs or cut != raw or re.search(r"\bcung (?:dong|loai)\b", n) or len(old) == 2 and all(re.search(r"\b(?:canxi|taurine)\b", normalize_vn(p["product_name"])) for p in old)):
        seen = [phrase_attrs(talk_norm(str(p["product_name"])), set()) for p in old]
        first = seen[0].get("lines")
        if first and all(x.get("lines") == first for x in seen[:3]):
            lines, inherited = list(first), True
            if len({x.get("brand") for x in seen[:3]}) == 1:
                a["brand"] = seen[0].get("brand")
        elif first and {"che"} <= set(first):
            lines, inherited = ["che"], True
        elif first == ["rong nho"]:
            lines, inherited = ["rong nho"], True
    kind = a.get("kind")
    qty = next((int(q) for q, u in packs if u == "hu" and int(q) in (4, 6)), None)
    in_pack = bool(qty) and (kind in (None, "hu", "hop", "loc", "khay"))
    if budget and in_pack and kind == "hu":
        kind = None  # "tối đa 260k, cần 6 hũ": tìm cả lốc, khay, hộp đủ 6 hũ
    parts = [x for x in _INGREDIENTS if x in n]
    if parts and set(lines) & {"tu vi"} and re.search(r"\bche\b", n):
        lines = ["che"]
    if not (budget and (said or kind or lines)) and not (cut != raw and (said or kind)) and not inherited and not (kind and lines) and not (a.get("brand") and set(lines) & {"canxi", "taurine"}):
        return None
    if not budget and re.search(r"\bong ba\b", n) and not a.get("brand"):
        return None  # lớp tư vấn cho ông bà trả lời
    if budget and re.search(r"\b(?:qua|bieu|tang|sep|doi tac)\b", n) and not (said or lines or packs):
        return None  # chỉ nói quà tầm tiền: lớp hộp quà trả lời

    def fits(p: dict[str, Any], money: bool = True) -> bool:
        name = normalize_vn(str(p["product_name"]))
        if not p.get("in_stock") or not _product_matches(p, {"brand": a.get("brand"), "lines": lines, "kind": kind, "size": a.get("size"), "flavor": a.get("flavor")}):
            return False
        if lines == ["tre em"] and "sua yen" in name and "sua" not in n.split():
            return False
        if kind == "hu" and not lines and "yen chung" not in name or "thach thanh" in n and "thach thanh" not in name:
            return False
        if not lines and not a.get("brand") and "yen" in n.split() and "yen" not in name.split():
            return False
        if in_pack and (kind != "hu") and f"{qty} hu" not in name:
            return False
        unit = normalize_vn(str(p.get("unit") or ""))
        if "ban thuong" in n and "premium" in name:
            return False
        if kind != "hu" and any(u != "hu" and f"{q} {u}" not in f"{name} | {unit}" for q, u in packs):
            return False
        if parts and not all(x in normalize_vn(str(p.get("ingredients") or "")) for x in parts if x not in ("taurine", "lysine") or not set(lines) & {"taurine"}):
            return False
        price = int(p["price_vnd"])
        return not money or (low is None or price >= low) and (high is None or price <= high)

    pool = sorted([p for p in catalog.products if fits(p, False)], key=lambda p: int(p["price_vnd"]))
    exact = len(pool) == 1 and bool(a.get("brand") and kind in ("hop", "khay", "loc") and "yen" in normalize_vn(str(pool[0]["product_name"])).split() and re.search(r"\b(?:muon|uu tien|xem)\b", n)) or (
        len(pool) == 1 and kind == "hop" and "che" in lines and bool(packs)) or (
        len(pool) == 1 and set(lines) & {"thach mem", "khong duong"} and kind and len(n.split()) >= 9 and not re.search(r"\bduong phen\b|\bong ba\b", n)) or (
        len(pool) == 1 and a.get("brand") and kind == "hu" and set(lines) & {"tre em", "canxi", "taurine"} and re.search(r"\bnao\b", n)) or (
        1 <= len(pool) <= 2 and a.get("brand") and not kind and set(lines) & {"canxi", "taurine"} and re.search(r"\b(?:thich|uu tien)\b", n))
    if not pool or not (budget or inherited or cut != raw or parts or exact):
        return None
    hits = [p for p in pool if fits(p)]
    total = re.search(r"\btong (?:\w+ )?(\d{1,2}) (?:hu|hop|loc|khay|goi|chen)\b", n)
    if total and high and len(pool) == 1:
        q, p = int(total.group(1)), pool[0]
        cost = q * int(p["price_vnd"])
        say = "vừa" if cost <= high else "chưa đủ"
        return CuratedAnswer(rule="pick_total", reply=f"Dạ {say} ạ, {q} {_KIND_LABEL[product_kind(p)]} {p['product_name']} là {fmt_vnd(cost)} ({fmt_vnd(int(p['price_vnd']))}/{_KIND_LABEL[product_kind(p)]}), chưa gồm phí giao. Mình muốn lấy luôn không ạ?", product_codes=[str(p["product_code"])], image_mode="products")
    if budget and not hits:
        limit = high if high is not None else low
        near = min(pool, key=lambda p: abs(int(p["price_vnd"]) - int(limit or 0)))
        edge = f"dưới {fmt_vnd(high)}" if high is not None and low is None else f"từ {fmt_vnd(low)}" if high is None else f"từ {fmt_vnd(low)} đến {fmt_vnd(high)}"
        return CuratedAnswer(rule="pick_none", reply=f"Dạ {edge} thì bên em chưa có mẫu đúng ý mình ạ. Gần nhất là {near['product_name']} giá {_per(near)}. Mình xem mẫu này nhé?", product_codes=[str(near["product_code"])], image_mode="products")
    if not hits or len(hits) > 4:
        return None
    if re.search(r"\b(?:nam trong muc|vua tien|con du|du may k|thua bao nhieu|khac gi|khac nhau|so voi)\b", n):
        return None
    # Nếu khách nêu/bấm đúng tên đầy đủ 1 sản phẩm duy nhất (VD: "Cho mình chọn KhaNest - Yến chưng dành cho trẻ em Taurine + Lysine 70ml")
    # -> khoanh thẳng sản phẩm đó, không đổ lại cả hũ lẫn lốc gây vòng lặp!
    if len(hits) > 1:
        exact_single = catalog.match_single_product_by_name(message)
        if exact_single is not None and any(str(p["product_code"]) == str(exact_single["product_code"]) for p in hits):
            hits = [exact_single]
        elif re.search(r"\b70\s*ml\b", n) and not re.search(r"\b(?:loc|khay|hop|6 hu|4 hu)\b", n):
            jar_only = [p for p in hits if product_kind(p) == "hu"]
            if len(jar_only) == 1:
                hits = jar_only
    codes = [str(p["product_code"]) for p in hits]
    if len(hits) == 1:
        p = hits[0]
        made = f" Thành phần có {', '.join(x.strip(' ()') for x in re.split(r'[,(]', str(p.get('ingredients') or '')) if any(k in normalize_vn(x) for k in parts))}." if parts else ""
        return CuratedAnswer(rule="pick_one", reply=f"Dạ có {p['product_name']} giá {_per(p)} ạ.{made} Mình lấy mấy {_KIND_LABEL[product_kind(p)]}?", product_codes=codes, image_mode="products")
    return CuratedAnswer(rule="pick_list", reply=f"Dạ đúng ý mình thì có:\n{_price_lines(codes, catalog)}\nMình chọn loại nào ạ?", product_codes=codes, image_mode="products")


def line_list_answer(message: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Thạch rong nho có vị nào", "dòng trẻ em có mấy loại": các món của đúng dòng đó."""
    n = talk_norm(message)
    attrs = phrase_attrs(n, set())
    return lines_price_answer(message, catalog) or _line_list(n, attrs, catalog)


def lines_price_answer(message: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"DTNest tứ vị, đông trùng, không đường giá bao nhiêu": mỗi dòng một hũ."""
    n = talk_norm(message)
    attrs = phrase_attrs(n, set())
    lines = list(attrs.get("lines") or [])
    # Câu hỏi xem/báo giá 2+ dòng khác nhau có kèm thạch / Baby Joy / rong nho / chè (vd "thạch rong nho với hộp Baby Joy 15 túi giá sao?")
    # Nếu khách nêu rõ số lượng + quy cách cụ thể (vd "giá 1 hộp quà tứ vị và 1 hộp rong nho 240g") -> nhường _multi_price_lines báo đúng quy cách & tổng tiền
    if (
        len(lines) >= 2
        and bool(set(lines) & {"thach", "baby joy", "rong nho", "che"})
        and re.search(r"\b(?:gia|bao nhieu|xem|loai (?:nao|gi)|co (?:\w+ ){0,6}?(?:khong|ma))\b", n)
        and not re.search(r"\b(?:so sanh|khac nhau|chenh|dat|mua|them|bot|bo|xoa)\b", n)
        and not re.search(r"\b1\s*(?:hop|hu|loc|khay|goi|tui|chen|tho)\b|\b(?:s240g|240\s*g|240\s*gr)\b", n)
    ):
        brand = {"brand": attrs["brand"]} if attrs.get("brand") else {}
        groups: list[list[dict[str, Any]]] = []
        for ln in lines:
            hits = [p for p in find_products({"lines": [ln], **brand}, catalog) if p.get("in_stock")]
            if ln == "baby joy":
                if re.search(r"\b15\s*tui\b", n):
                    hits = [p for p in hits if "15 tui" in normalize_vn(f"{p['product_name']} {p['unit']}")] or hits
                else:
                    bj15 = [p for p in hits if "15 tui" in normalize_vn(f"{p['product_name']} {p['unit']}")]
                    bj_std = [p for p in hits if p not in bj15]
                    hits = [*bj_std[:1], *bj15[:1]] or hits[:2]
            elif ln == "thach":
                hits = hits[:4]
            else:
                hits = hits[:2]
            if hits:
                groups.append(hits)
        if len(groups) >= 2:
            picks = [p for g in groups for p in g]
            # Đan xen mã đại diện của từng dòng lên đầu để hiển thị đủ thẻ sản phẩm của các dòng khách hỏi
            interleaved: list[str] = []
            max_len = max(len(g) for g in groups)
            for idx in range(max_len):
                for g in groups:
                    if idx < len(g):
                        code = str(g[idx]["product_code"])
                        if code not in interleaved:
                            interleaved.append(code)
            codes_all = [str(p["product_code"]) for p in picks]
            return CuratedAnswer(
                rule="talk_lines_price",
                reply=f"Dạ giá các dòng anh/chị hỏi ạ:\n{_price_lines(codes_all, catalog)}\nAnh/chị muốn xem kỹ hay lấy loại nào ạ?",
                product_codes=interleaved[:6],
                image_mode="products",
            )
    if re.search(r"\b(?:loc|khay|tui|quai|thiep)\b", n):
        return None  # hỏi lốc, túi xách: để luật quy cách trả lời
    want_giftbox = bool(re.search(r"\bhop(?: qua)?\b", n))
    if want_giftbox and not re.search(r"\bhop qua\b|\b6 hu\b", n):
        return None
    if want_giftbox and "duong phen" not in lines and re.search(r"\bduong phen\b", n) and not re.search(r"\bduong phen tu vi\b", n):
        lines.append("duong phen")
    if len(lines) >= 2 and re.search(r"\b(?:gia|bao nhieu|loai (?:nao|gi)|co (?:\w+ ){0,6}?(?:khong|ma))\b", n):
        if re.search(r"\b(?:tre em|cho be)\b", n) and "tre em" not in lines:
            lines.append("tre em")
        brand = {"brand": attrs["brand"]} if attrs.get("brand") else {}
        target_kind = "hop" if want_giftbox else "hu"
        picks: list[dict[str, Any]] = []
        for ln in sorted(lines, key=lambda x: x == "tre em"):
            hits = [p for p in find_products({"lines": [ln], **brand}, catalog) if p.get("in_stock") and product_kind(p) == target_kind]
            if ln == "duong phen" and "tu vi" not in lines:
                hits = [p for p in hits if "tu vi" not in normalize_vn(str(p["product_name"]))] or hits
            seen_brands = {str(p["product_code"]).split("-")[0] for p in picks}
            if ln == "tre em" and not brand and len(seen_brands) == 1:
                hits = [p for p in hits if str(p["product_code"]).split("-")[0] in seen_brands] or hits
            max_take = 2 if (want_giftbox and ln == "duong phen" and not brand) else (1 if (ln == "tre em" and seen_brands) else 2 if ln == "tre em" else 1)
            picks += [p for p in hits[:max_take] if p not in picks]
        if len(picks) >= 2:
            codes = [str(p["product_code"]) for p in picks]
            head = "Dạ giá hộp quà 6 hũ từng dòng ạ:" if want_giftbox else "Dạ giá 1 hũ từng dòng ạ:"
            return CuratedAnswer(rule="talk_lines_price", reply=f"{head}\n{_price_lines(codes, catalog)}\nAnh/chị lấy loại nào ạ?", product_codes=codes, image_mode="products")
    return None


def _line_list(n: str, attrs: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    if re.search(r"\b(?:bau|mang thai|thai ky)\b", n):
        return None
    # "Ngoài không đường còn loại nào cho người già không?"
    if re.search(r"\bngoai (?:loai |vi |dong )?khong duong\b", n) and re.search(r"\b(?:nguoi gia|ong ba|nguoi lon tuoi|cao tuoi)\b", n):
        others = [p for c in ("KN-YDP70", "DT-YDP70", "DT-YTV70", "DT-YDT70") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        if others:
            codes = [str(p["product_code"]) for p in others]
            return CuratedAnswer(
                rule="talk_line_list",
                reply=f"Dạ ngoài dòng không đường, người lớn tuổi (nếu không kiêng ngọt) dùng được các dòng hũ 70ml:\n{_price_lines(codes, catalog)}\nMỗi loại đều có hộp quà 6 hũ ạ.",
                product_codes=codes,
                image_mode="products",
            )
    # "KhaNest còn loại nào khác ngoài đường phèn", "DTNest còn vị nào khác ngoài đường phèn"
    excl = re.search(r"\bngoai (?:vi |loai |dong )?(duong phen|tu vi|khong duong|dong trung)\b", n)
    if excl and attrs.get("brand") in ("khanest", "dtnest") and re.search(r"\b(?:loai|vi|dong) nao|khac|nhung (?:loai|vi)\b", n):
        brand_key = attrs["brand"]
        skip_line = excl.group(1)
        others = [
            p for p in catalog.products
            if p.get("in_stock") and normalize_vn(str(p["product_name"])).startswith(brand_key)
            and product_kind(p) == "hu"
            and not _line_in_name(skip_line, normalize_vn(str(p["product_name"])))
        ]
        if others:
            codes = [str(p["product_code"]) for p in others]
            return CuratedAnswer(
                rule="talk_line_list",
                reply=f"Dạ ngoài {skip_line.replace('duong phen', 'đường phèn').replace('tu vi', 'tứ vị')}, {_BRAND_NAMES[brand_key]} còn các loại hũ 70ml:\n{_price_lines(codes, catalog)}\nAnh/chị muốn xem thêm loại nào ạ?",
                product_codes=codes,
                image_mode="products",
            )
    if re.search(
        r"\b(?:co sao khong|duoc khong|bao quan|tu lanh|cam trai|du lich|de ngoai|qua dem|mang di|an sao|ngam sao|bi hu|bi hong|hong khong|dau giam)\b",
        n,
    ):
        return None
    if not attrs.get("lines") or not re.search(r"\b(?:vi (?:nao|gi)|may (?:vi|loai)|loai (?:nao|gi)|nhung (?:loai|gi)|co (?:\w+ ){0,5}?khong)\b", n):
        return None
    found = [p for p in find_products({k: v for k, v in attrs.items() if k in ("lines", "brand")}, catalog) if p.get("in_stock")]
    pack_multi = re.search(r"\b(?:loai |quy cach |xem (?:them )?)(6|4) hu\b|\b(6|4) hu cua\b", n)
    if pack_multi:
        want_u = f"{pack_multi.group(1) or pack_multi.group(2)} hu"
        multi_hits = [p for p in found if want_u in normalize_vn(str(p.get("unit") or ""))]
        if attrs["lines"] == ["tre em"] and not attrs.get("brand"):
            multi_hits = [
                p for c in PRODUCT_GROUPS["kids_multi"]
                if not c.startswith("BJ") and (p := catalog.get_by_code(c)) and p.get("in_stock") and want_u in normalize_vn(str(p.get("unit") or ""))
            ] or multi_hits
        if multi_hits:
            codes = [str(p["product_code"]) for p in multi_hits[:5]]
            return CuratedAnswer(rule="talk_line_list", reply=f"Dạ loại quy cách {want_u.replace('hu', 'hũ')} có:\n{_price_lines(codes, catalog)}\nAnh/chị lấy mẫu nào ạ?", product_codes=codes, image_mode="products")
    pack = re.search(r"\b(loc|khay)\b", n)
    packed = [p for p in found if pack and product_kind(p) == pack.group(1)]
    loose = [p for p in found if product_kind(p) not in ("loc", "khay")][:5]
    found = packed[:5] if packed else loose if len(loose) >= 2 else found[:5]
    if attrs["lines"] == ["tre em"] and not attrs.get("brand") and not packed:
        found = [p for c in _KIDS if (p := catalog.get_by_code(c))]
    codes = [str(p["product_code"]) for p in found]
    head = f"Dạ dòng này chưa có {_KIND_LABEL[pack.group(1)]}, chỉ có ạ:" if pack and not packed else "Dạ có ạ:"
    return CuratedAnswer(rule="talk_line_list", reply=f"{head}\n{_price_lines(codes, catalog)}\nAnh/chị lấy loại nào ạ?", product_codes=codes, image_mode="products") if codes else None


def overview_answer(message: str, catalog: CatalogStore, refs: list[str], *, in_talk: bool) -> CuratedAnswer | None:
    """"Bạn có những sản phẩm nào", "các loại yến", "còn loại nào khác": trả lời ngắn, không lặp lại món vừa nêu."""
    n = talk_norm(message)
    who = r"(?:(?:shop|ban|em|tiem|ben (?:em|minh|ban)|cho (?:toi|anh|chi|minh)|xem|hoi|minh|co|ban) )*"
    if re.fullmatch(rf"{who}(?:(?:nhung|cac|may) )?(?:san pham|mat hang|mon|loai|hang|do)(?: (?:nao|gi))?(?: (?:vay|the|a|em|shop|ha|ban))*", n) and len(n.split()) >= 3 or re.fullmatch(r"(?:ban|co) (?:nhung )?(?:gi|mon gi)(?: (?:vay|the|em|shop))*", n):
        low = {k: min((int(p["price_vnd"]) for p in catalog.products if p.get("in_stock") and test(normalize_vn(p["product_name"]), product_kind(p))), default=0) for k, test in {
            "hu": lambda name, kind: "yen chung" in name and kind == "hu", "hop": lambda name, kind: "hop qua" in name,
            "che": lambda name, kind: "che yen" in name, "rong": lambda name, kind: "rong nho tach nuoc" in name}.items()}
        return CuratedAnswer(rule="talk_overview", reply=(
            f"Dạ bên em có:\n- Yến chưng hũ 70ml: từ {fmt_vnd(low['hu'])}\n- Hộp quà yến 6 hũ: từ {fmt_vnd(low['hop'])}\n- Chè tổ yến: từ {fmt_vnd(low['che'])}\n"
            f"- Rong nho, thạch rong nho: rong nho từ {fmt_vnd(low['rong'])}\nAnh/chị mua cho ai dùng hay làm quà biếu để em chọn đúng món ạ?"), product_codes=[c for c in ("KN-YDP70", "KN-YDP70HQ", "CYRN", "DT-RT100") if catalog.get_by_code(c)], image_mode="products")
    if re.fullmatch(r"(?:(?:cho (?:toi|anh|chi|minh)|xem|shop|em) )*(?:cac|nhung) loai yen(?: (?:chung|di|nhe|nha))*", n):
        codes = [c for c in [*_ADULT, *_KIDS[:2]] if catalog.get_by_code(c)]
        return CuratedAnswer(rule="talk_yen_types", reply=f"Dạ yến hũ 70ml bên em có:\n{_price_lines(codes, catalog)}\nAnh/chị mua cho ai dùng ạ?", product_codes=codes, image_mode="products")
    first = catalog.get_by_code(refs[0]) if refs else None
    if in_talk and first and re.fullmatch(r"(?:(?:shop|em|the|vay|ngoai ra) )*(?:con |co )+(?:loai|mon|mau|cai|san pham)(?: khac)?(?: (?:nao|gi))?(?: (?:tuong tu|khac|nua|giong vay))*(?: (?:khong|vay|em|shop))*", n):
        kind, price = product_kind(first), int(first["price_vnd"])
        pool = [p for p in catalog.products if p.get("in_stock") and p["product_code"] not in refs and product_kind(p) == kind]
        pool = sorted(pool, key=lambda p: abs(int(p["price_vnd"]) - price))[:4]
        if len(pool) < 2:
            pool = sorted([p for p in catalog.products if p.get("in_stock") and p["product_code"] not in refs], key=lambda p: abs(int(p["price_vnd"]) - price))[:4]
        if pool:
            codes = [str(p["product_code"]) for p in pool]
            return CuratedAnswer(rule="talk_others", reply=f"Dạ ngoài món vừa rồi, cùng tầm giá còn có:\n{_price_lines(codes, catalog)}\nAnh/chị ưng loại nào ạ?", product_codes=codes, image_mode="products")
    return None


# ==================== TÁCH & GHÉP CÂU HỎI NHIỀU Ý ====================

_MULTI_SKU_RE = re.compile(
    r"\b(?:KN|DT|KS)-[A-Z0-9]+\b|\b(?:CYRN|CYNV|CYH2|CYH4|HCYTT|BJH15|BJVDL|BJVVQ|BJVD|BJVX|BJVV|TTRN1000|TTRN500|TTRN|TM4V)\b"
)
_MULTI_PURE_WEB_RE = re.compile(
    r"^(?:(?:voi|va|con|cho|minh|em|toi|xin|xem|them|gui|dia chi|trang|link|web|website|shop|ben|nha|nhe|luon|hinh|tho|nay|bang gia|du|de|tham khao|a|cua) ?)+$"
)
_MULTI_Q_CUE_RE = re.compile(
    r"\b(?:gia|bao nhieu|nhiu|gom|vi gi|vi nao|nhung vi|khac|so sanh|duoc khong|duoc ko|duoc k|dc khong|dc ko|dc k|co duoc|khong$|ko$|k$|"
    r"may (?:hu|lan|nguoi|thang|ngay|gio|tieng|vi|loai)|bao quan|uu dai|khuyen mai|giam|tang|freeship|free ship|mien phi|"
    r"ham luong|phan tram|calo|kcal|cach ngam|qua dem|con hang|het hang|ship|giao|dong kiem|kiem tra|chung nhan|fda|iso|ghi thiep|thiep|loai nao|mon nao|hop nao|nhom|xem |danh sach|goi y|nen chon|tui xach|isomalt|day thi|loc|khay|hu le|hop qua|voucher|ma giam|so tai khoan|stk|chuyen khoan|cho (?:\w+ )?xin)\b"
)
_MULTI_RHETORICAL_RE = re.compile(r"^sao (?:vua nay |luc nay |hoi nay |gio lai |lai )?bao\b")
_MULTI_TRAILING_Q_RE = re.compile(
    r"(?:\n|\s+)(?:(?:Anh/chị|Mình|Bạn|Bé nhà mình|Nhà mình|Ông bà|Cần gì|Khi nào cần)[^.\n!?]*(?:\?|nhé\.?|nha\.?|ạ\.?))\s*$"
)
_MULTI_WEAK_RE = re.compile(
    r"ngoài chuyên môn|chưa hiểu rõ ý|không có bán rồi|em nói chưa rõ|chưa nhận diện được"
)
_MULTI_ORDER_ACT_RE = re.compile(
    r"(?<!khong )(?<!chua )(?<!dau co )(?<!neu )\b(?:dat|lay|chot|them|bot|sua don)\s+(?:\d{1,2}|mot|hai|ba|bon|nam)\s+(?:hop|hu|loc|khay|goi|tui|chen|tho)\b"
)


def _is_pure_web_clause(clause: str) -> bool:
    nc = normalize_vn(clause)
    if not re.search(r"\b(?:link|website|web|trang web)\b", nc):
        return False
    return bool(_MULTI_PURE_WEB_RE.fullmatch(nc))


def clean_question_noise(message: str) -> str:
    """Bỏ cụm phủ định phụ và cụm xin link web tách rời (link vẫn được dispatch_action gắn theo tin gốc)."""
    if not message or "[TEST_" in message:
        return message
    s = unicodedata.normalize("NFC", message).strip()
    # "(không hỏi hộp 290k nữa nhé)"
    s = re.sub(r"\s*\(\s*không\s+hỏi[^)]*\)", "", s, flags=re.IGNORECASE).strip()
    # "Mình không hỏi hộp chè yến 4 chén đâu, mình hỏi ..."
    s = re.sub(
        r"^[^,?!]*\bkhông\s+hỏi\b[^,?!]*,\s*(?=(?:mình|em|tôi|anh|chị)\s+hỏi\b)",
        "", s, flags=re.IGNORECASE,
    ).strip()
    # ", không hỏi so sánh hũ lẻ"
    s = re.sub(r",\s*không\s+hỏi\b[^.?!]*", "", s, flags=re.IGNORECASE).strip()
    # "Thôi không cần chuyển nhân viên đâu. ..."
    s = re.sub(r"^(?:thôi\s+)?không\s+cần\s+chuyển\s+nhân\s+viên[^.?!]*[.!]\s*", "", s, flags=re.IGNORECASE).strip()
    # "Trời ơi mình không đặt hàng, chỉ hỏi thôi! ..."
    s = re.sub(
        r"^(?:trời\s+ơi\s+)?(?:mình|em|tôi)\s+không\s+(?:đặt|mua)(?:\s+hàng)?\s*,\s*chỉ\s+hỏi\s+thôi\s*[!.]\s*",
        "", s, flags=re.IGNORECASE,
    ).strip()
    # "và địa chỉ website để mình tham khảo thêm" ở cuối câu hỏi dài
    m_web_tail = re.search(r"\s+(?:và|với)\s+(?:cho\s+(?:mình\s+)?xin\s+)?(?:địa\s+chỉ\s+)?(?:link\s+)?(?:trang\s+)?(?:web|website)\b[^?!]*$", s, flags=re.IGNORECASE)
    if m_web_tail and len(s[: m_web_tail.start()].split()) >= 5:
        s = s[: m_web_tail.start()].strip(" ,.")
    # Bỏ câu hỏi tu từ phàn nàn lượt trước ("Sao vừa nãy bảo từ 350k trở lên?") nếu có câu hỏi thật đứng trước
    parts = [p.strip() for p in re.split(r"(?<=[?!.])\s+", s) if p.strip()]
    if len(parts) >= 2:
        kept = [p for p in parts if not _is_pure_web_clause(p) and not _MULTI_RHETORICAL_RE.search(normalize_vn(p))]
        if kept:
            s = " ".join(kept).strip()
    return s or message


def _strip_clause_lead(clause: str) -> str:
    c = clause.strip(" ,;:-")
    c = re.sub(
        r"^(?:rồi\s+trả\s+lời\s+giúp\s+mình\s*:?|rồi,?\s*giờ\s+trả\s+lời\s+giúp\s+mình\s*:?|"
        r"với\s+lại|với|và|thế\s+còn|thế|vậy|cho\s+mình\s+hỏi\s+thêm(?:\s+là)?|cho\s+mình\s+hỏi|cho\s+hỏi|trả\s+lời\s+giúp\s+mình\s*:?)\s+",
        "", c, flags=re.IGNORECASE,
    ).strip()
    if re.match(r"^còn\s+", c, flags=re.IGNORECASE) and not re.match(
        r"^còn\s+(?:những|loại\s+nào|hộp\s+nào|món\s+nào|gì\s+khác|sản\s+phẩm\s+nào)", c, flags=re.IGNORECASE
    ):
        c = re.sub(r"^còn\s+", "", c, flags=re.IGNORECASE).strip()
    return c


def _split_one_sentence(sent: str) -> list[str]:
    """Tách một câu không có dấu ? ở giữa khi rõ ràng chứa 2 ý hỏi độc lập."""
    s = sent.strip()
    ns = normalize_vn(s)
    # "nhóm Hộp quà yến 6 hũ và nhóm Chè tổ yến ..." (P20-T2, P20-T3)
    m_grp = re.search(r"\bnhóm\s+(.+?)\s+và\s+nhóm\s+([^,?!]+)", s, flags=re.IGNORECASE)
    if m_grp:
        tail_extra = s[m_grp.end():].strip(" ,")
        g1 = f"nhóm {m_grp.group(1).strip()} giá sao?"
        g2_raw = re.sub(r"\s+(?:chi tiết hơn|thì giá sao|giá sao|thì sao).*$", "", m_grp.group(2).strip(), flags=re.IGNORECASE).strip()
        g2 = f"nhóm {g2_raw} giá sao?"
        out = [g1, g2]
        if tail_extra and len(tail_extra.split()) >= 3 and _MULTI_Q_CUE_RE.search(normalize_vn(tail_extra)):
            out.append(tail_extra)
        return out
    # Câu đặt đơn kèm câu hỏi phụ ở sau dấu phẩy hoặc câu hỏi giao/freeship nối tiếp:
    # VD1: "vậy lấy cho em 1 hộp quà DTNest đường phèn đi, cho em xin số tài khoản chuyển khoản trước và có được mở kiện đồng kiểm không?"
    # VD2: "thôi chuyện đó để sau, giờ chú đang ở khách sạn Mường Thanh Nha Trang, đặt 2 hộp quà tứ vị giao tận sảnh trong hôm nay mất mấy tiếng và có freeship không?"
    m_ord_side = re.search(
        r"^(?P<head>.+?\b(?:đặt|dat|lấy|lay|chốt|chot)\s+(?:(?:cho|giúp|giùm|giup|gium)\s+(?:em|anh|chị|chi|mình|minh|tôi|toi|cô|co|chú|chu|bác|bac)\s+)?(?:\d{1,2}|một|mot|hai|ba|bốn|bon|năm|nam)\s+(?:hộp quà|hop qua|hộp|hop|hũ|hu|lốc|loc|khay|gói|goi|túi|tui|chén|chen|thố|tho)[^,?!]*?),\s*(?P<tail>(?:cho\s+(?:em|anh|chị|chi|mình|minh|cô|co|chú|chu|bác|bac)\s+(?:xin|hỏi)|tiện\s+hỏi|hỏi\s+thêm|số\s+tài\s+khoản|stk|có\s+(?:được|đc|freeship|free\s*ship|miễn\s+phí)|giao\s+|ship\s+|bảo\s+quản).+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_ord_side:
        head_o = m_ord_side.group("head").strip()
        tail_o = m_ord_side.group("tail").strip()
        nh_o, nt_o = normalize_vn(head_o), normalize_vn(tail_o)
        if not re.search(r"\b(?:neu|khong|chua|dau co)\s+(?:dat|lay|chot)\b", nh_o) and not _MULTI_ORDER_ACT_RE.search(nt_o) and not re.search(r"\b(?:them|bot|doi sang|chuyen sang)\s+\d", nt_o):
            return ([head_o] + _split_one_sentence(tail_o))[:3]
    m_ord_ship = re.search(
        r"^(?P<pre>.*?)(?P<ord>\b(?:đặt|dat|lấy|lay|chốt|chot)\s+(?:(?:cho|giúp|giùm|giup|gium)\s+(?:em|anh|chị|chi|mình|minh|tôi|toi|cô|co|chú|chu|bác|bac)\s+)?(?:\d{1,2}|một|mot|hai|ba|bốn|bon|năm|nam)\s+(?:hộp quà|hop qua|hộp|hop|hũ|hu|lốc|loc|khay|gói|goi|túi|tui|chén|chen|thố|tho)\s+[^,?!]+?)\s+(?P<ship>(?:giao|ship)\s+(?:tận\s+sảnh|tới|đến|về|trong\s+hôm\s+nay).*(?:mất\s+mấy|bao\s+lâu|mấy\s+(?:tiếng|giờ|ngày)|freeship|free\s*ship|miễn\s+phí\s+ship).*)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_ord_ship:
        pre_s = m_ord_ship.group("pre").strip(" ,")
        ord_s = m_ord_ship.group("ord").strip()
        ship_s = m_ord_ship.group("ship").strip()
        if not re.search(r"\b(?:neu|khong|chua|gia su)\b", normalize_vn(pre_s + " " + ord_s)):
            ship_ctx = f"{pre_s}, {ship_s}" if pre_s and re.search(r"\b(?:khach san|resort|nha trang|tinh|ha noi|da nang|sai gon|hcm)\b", normalize_vn(pre_s)) else ship_s
            return [ord_s, ship_ctx]
    # Không tách câu hỏi khuyến mãi gộp ("mua 3 hộp quà yến và mua 4 gói rong nho có khuyến mãi gì")
    if re.search(r"\b(?:khuyen mai|uu dai)\b", ns) and re.search(r"\bmua\s+\d+\b", ns) and not re.search(r"\b(?:freeship|free ship|voucher|ma giam|gia bao nhieu|ship|giao|may ngay|kiem tra|dong kiem)\b", ns):
        return [s]
    # Tách theo ", với / , và / , còn / , hay " hoặc ", " trước câu hỏi mới
    for sep in (
        r",\s+(?:với|và|còn|hay)\s+",
        r",\s+(?=(?:có\s+(?:nước|loại|hộp|bán|giảm|tặng|được|đc|cho)|loại\s+nào|giá\s+bao\s+nhiêu|bảo\s+quản|cách\s+ngâm|ngâm\s+|ship\s+|giao\s+|vị\s+)\b)",
    ):
        m = re.search(sep, s, flags=re.IGNORECASE)
        if not m:
            continue
        left, right = s[: m.start()].strip(), s[m.end():].strip()
        nl, nr = normalize_vn(left), normalize_vn(right)
        if (
            len(nl.split()) >= 3 and len(nr.split()) >= 3
            and _MULTI_Q_CUE_RE.search(nl) and _MULTI_Q_CUE_RE.search(nr)
            and not re.search(r"\b(?:tam|khoang)\s+\d+", nr)
            and not (
                re.search(r"\b(?:ship|giao|cuoc|van chuyen)\b", nl)
                and re.search(r"\b(?:ship|giao|cuoc|van chuyen)\b", nr)
                and not re.search(r"\b(?:uu dai|khuyen mai|dong kiem|kiem tra)\b", ns)
            )
        ):
            if "baby joy" in nl and nr.startswith("vi ") and "baby joy" not in nr:
                right = f"Baby Joy {right}"
            sub_r = _split_one_sentence(right) if right != s else [right]
            return ([left] + sub_r)[:3]
    # Tách theo " và " không dấu phẩy khi 2 vế hỏi 2 thuộc tính khác nhau (vd: giá bao nhiêu và hàm lượng % / bảo quản / freeship / đi tỉnh / đồng kiểm)
    m_va = re.search(r"\s+và\s+(?=(?:hàm\s+lượng|phần\s+trăm|bảo\s+quản|đơn\s+bao\s+nhiêu|freeship|free\s*ship|dịch\s+vụ\s+ghi\s+thiệp|(?:đặt\s+hàng\s+)?đi\s+tỉnh|có\s+(?:được|đc|cho)\s+(?:mở|kiểm|đồng\s+kiểm)|được\s+(?:mở|kiểm|đồng\s+kiểm))\b)", s, flags=re.IGNORECASE)
    if m_va:
        left, right = s[: m_va.start()].strip(), s[m_va.end():].strip()
        nl = normalize_vn(left)
        if len(nl.split()) >= 3 and _MULTI_Q_CUE_RE.search(nl):
            return [left, right]
    return [s]


def split_multi_questions(message: str) -> list[str]:
    """Tách tin nhắn nhiều ý hỏi thành 2–3 vế độc lập; trả về [] nếu là câu 1 ý hoặc câu đặt/sửa đơn."""
    if not message or "[TEST_" in message or len(message) > 500:
        return []
    if _MULTI_SKU_RE.search(message):
        return []
    if re.search(r"(?<!\d)0\d{8,9}(?!\d)", re.sub(r"[ .-]", "", message)):
        return []
    cleaned = clean_question_noise(message)
    nc = normalize_vn(cleaned)
    has_order_plus_side_q = bool(
        re.search(
            r"(?<!khong )(?<!chua )(?<!neu )\b(?:dat|lay|chot)\s+(?:(?:cho|giup|gium)\s+(?:em|anh|chi|minh|toi|co|chu|bac)\s+)?(?:\d{1,2}|mot|hai|ba|bon|nam)\s+(?:hop qua|hop|hu|loc|khay|goi|tui|chen|tho)\b",
            nc,
        )
        and re.search(
            r"(?:,\s*(?:cho (?:em|anh|chi|minh|co|chu|bac) (?:xin|hoi)|tien hoi|hoi them|so tai khoan|stk|co (?:duoc|dc|freeship|free ship|mien phi)|bao quan))|(?:(?:giao|ship) (?:tan sanh|toi|den|ve|trong hom nay).*(?:mat may|bao lau|may (?:tieng|gio|ngay)|freeship|free ship))",
            nc,
        )
    )
    if _MULTI_ORDER_ACT_RE.search(nc) and not has_order_plus_side_q:
        return []
    # Câu đã có luật gộp đúng 1 hãng DTNest + hỏi thêm trẻ em (giữ nguyên để khớp ngữ cảnh hãng DTNest)
    if "dtnest" in nc and "khanest" not in nc and re.search(r"\b(?:tu vi|dong trung|khong duong)\b", nc) and re.search(r"\bco loai nao cho tre em khong\b", nc):
        return []
    # Thố 800g hỏi giá + khẩu phần + bảo quản: _r_tho_800 đã trả lời trọn cả 3 ý
    if re.search(r"\b(?:tho yen|tho 800|800g|yen tuoi)\b", nc) and re.search(r"\bgia\b", nc) and re.search(r"\b(?:may nguoi|may lan|khau phan)\b", nc) and not re.search(r"\b(?:hu nho|re hon|dung thu)\b", nc):
        return []
    # Rong nho hỏi bảo quản + ngăn đá: POL_CTX_RONGNHO_STORAGE đã trả lời đủ cả 2 ý
    if "rong nho" in nc and re.search(r"\b(?:ngan da|tu dong)\b", nc):
        return []
    # Máy bay nội địa + đi nước ngoài: _r_airplane trả lời gọn trọn cả 2 ý trong một câu
    if (
        re.search(r"\b(?:may bay|xach tay|ky gui|hanh ly)\b", nc)
        and re.search(r"\bnoi dia\b", nc)
        and re.search(r"\b(?:nuoc ngoai|quoc te|xuat canh|hai quan)\b", nc)
    ):
        return []
    # Các cặp cùng một luật curated đã trả lời gọn trọn cả 2 ý (bộ 40 câu đối chiếu)
    if (
        re.search(r"\b(?:thoi tiet|code python|phuong trinh|lap trinh)\b", nc)
        or (re.search(r"\bchat bao quan\b", nc) and re.search(r"\b(?:chua khui|tu lanh)\b", nc))
        or (re.search(r"\bmay thang\b", nc) and re.search(r"\b\d{1,2} thang\b", nc))
        or (re.search(r"\bcanxi\b", nc) and re.search(r"\bcao them|may phan\b", nc))
        or (re.search(r"\bnguyen ban\b", nc) and re.search(r"\btu vi\b", nc))
        or (re.search(r"\bmien phi ship\b", nc) and re.search(r"\bphi ship di tinh\b", nc))
        or (re.search(r"\bnha trang\b", nc) and re.search(r"\b(?:hcm|sai gon|ho chi minh)\b", nc) and re.search(r"\b(?:bao lau|may ngay)\b", nc))
        or (re.search(r"\bcalo\b", nc) and re.search(r"\bbaby joy\b", nc))
    ):
        return []
    # Bước 1: tách theo ? và !
    raw_parts = [p.strip() for p in re.split(r"(?<=[?!])\s+", cleaned) if p.strip()]
    # Giữ nguyên câu tuyên bố ngắn trước câu hỏi (vd "Mình vừa nói bé 2 tuổi rồi mà shop. Bé 2 tuổi ngày uống mấy hũ?")
    expanded: list[str] = []
    for p in raw_parts:
        # Chú thích kiểm thử sau dấu hỏi không phải một ý hỏi độc lập.
        # Chỉ bỏ khỏi danh sách vế; tin nhắn gốc vẫn được xử lý và lưu nguyên văn.
        if re.match(r"^test noi bo\b", normalize_vn(p)):
            continue
        if _is_pure_web_clause(p):
            continue
        expanded.extend(_split_one_sentence(p))
    # Bỏ mảnh ví dụ minh họa bắt đầu bằng "Như ..." (vd "Như không đường, tứ vị hay đông trùng?")
    if len(expanded) >= 2:
        non_ex = [p for p in expanded if not re.match(r"^(?:như|ví dụ)\s+", p, flags=re.IGNORECASE)]
        if non_ex:
            expanded = non_ex
    # Bỏ câu than phiền kiểu "Sao vừa nãy bảo từ 350k trở lên?" khi đã có câu hỏi thật
    if len(expanded) >= 2:
        non_rhet = [p for p in expanded if not _MULTI_RHETORICAL_RE.search(normalize_vn(p))]
        if non_rhet:
            expanded = non_rhet
    if len(expanded) < 2:
        return []
    out: list[str] = []
    for idx, part in enumerate(expanded):
        c = _strip_clause_lead(part) if idx > 0 else part.strip()
        nc_part = normalize_vn(c).strip()
        if out and (_BARE_TAIL_RE.match(nc_part) or (re.match(r"^(?:tam|khoang|duoi|tren|tu|chi|toi da|ngan sach)\b", nc_part) and re.search(r"\d", nc_part) and len(nc_part.split()) <= 8 and not re.search(r"\b(?:nao|gi|khong|bao nhieu|sao)\b", nc_part))):
            # "..., như KhaNest hộp quà hay hộp chè 2 chén, giá bao nhiêu?": đuôi hỏi giá thuộc vế trước
            out[-1] = out[-1].rstrip(" ,.") + ", " + c
            continue
        if len(normalize_vn(c).split()) >= 2:
            out.append(c)
    return out[:3] if len(out) >= 2 else []


_BARE_TAIL_RE = re.compile(
    r"^(?:vay |the |con |thi )?(?:gia (?:bao nhieu|ra sao|the nao|sao)|bao nhieu(?: tien)?|nhieu tien|bnhieu|bnhiu)"
    r"(?: (?:a|vay|z|shop|ban|nhi|the|ha))*$"
)


def _strip_followup_tail(reply: str) -> str:
    """Bỏ câu hỏi dẫn dắt ở cuối vế giữa để khi ghép chỉ giữ tối đa một câu hỏi ở cuối cùng."""
    text = reply.strip()
    for _ in range(3):
        # Bỏ dòng cuối cùng nếu chỉ là câu hỏi dẫn dắt / lời mời
        lines = text.splitlines()
        if len(lines) >= 2:
            last = lines[-1].strip()
            if (last.endswith("?") or re.search(r"(?:lên đơn luôn không|cứ nhắn em nhé|cứ nhắn em nha|chọn loại nào|lấy loại nào|lấy mấy|muốn xem nhóm nào|biếu ai|thích vị nào|mấy tuổi rồi|nhắn em nhé)\W*$", last, flags=re.IGNORECASE)) and len(last) < 160:
                text = "\n".join(lines[:-1]).strip()
                continue
        new_text = re.sub(r",\s*(?:mình|anh/chị|bạn)\s+lấy\s+mấy[^?]*\?\s*$", " ạ.", text, flags=re.IGNORECASE)
        if new_text != text:
            text = new_text.strip()
            continue
        new_text = _MULTI_TRAILING_Q_RE.sub("", text).strip()
        if new_text and new_text != text:
            text = new_text
            continue
        break
    return text


def merge_multi_replies(results: list[dict[str, Any]], original_message: str) -> dict[str, Any]:
    """Ghép câu trả lời của 2–3 vế: bỏ câu hỏi dẫn dắt ở giữa, không bỏ qua im lặng vế thiếu dữ liệu."""
    base = dict(results[-1])
    parts: list[str] = []
    states: list[str] = []
    img_buckets: list[list[Any]] = []
    for idx, res in enumerate(results):
        rep = str(res.get("reply") or "").strip()
        state = str(res.get("business_state") or "CONSULTING")
        if not rep or _MULTI_WEAK_RE.search(rep):
            rep = R4_SENTENCE
            state = "CONSULT_MISSING_FIELD"
        if idx < len(results) - 1:
            rep = _strip_followup_tail(rep)
        if not rep:
            continue
        if parts:
            norm_rep = normalize_vn(rep)
            if any(norm_rep in normalize_vn(p) for p in parts):
                continue
            if idx == len(results) - 1 and normalize_vn(_strip_followup_tail(rep)) == normalize_vn(parts[-1]):
                parts[-1] = rep
                states.append(state)
                continue
            if "tam het hang" in norm_rep and len(norm_rep.split()) < 25 and any("tam het hang" in normalize_vn(p) for p in parts):
                continue  # vế trước đã báo tạm hết hàng: không nhắc lại
            prev_joined = " ".join(normalize_vn(p) for p in parts)
            # Chống lặp nguyên văn câu "xin phép kiểm tra lại với bộ phận kho/kỹ thuật" ở 2 vế thiếu dữ liệu liên tiếp
            if "kiem tra lai voi bo phan kho" in norm_rep and "kiem tra lai voi bo phan kho" in prev_joined:
                stripped_r4 = re.sub(
                    r"(?:Dạ\s+)?[Tt]hông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại [^.\n!?]+ngay ạ\.?\s*",
                    "",
                    rep,
                ).strip()
                if not stripped_r4:
                    continue
                rep = stripped_r4
                norm_rep = normalize_vn(rep)
            # Chống lặp hướng dẫn ngâm rong nho / bảo quản mở nắp khi vế trước đã nêu đủ
            if (
                "3 den 5 phut" in norm_rep and "nuoc da" in norm_rep
                and "3 den 5 phut" in prev_joined and "nuoc da" in prev_joined
                and not re.search(r"\b(?:250|300g|12 thang|6 thang|ngan da)\b", norm_rep)
            ):
                continue
            if (
                "4 den 8" in norm_rep and "24" in norm_rep and len(norm_rep.split()) < 35
                and "4 den 8" in prev_joined and "24" in prev_joined
                and not re.search(r"\b(?:may bay|hai quan|kiem dich|lan|khau phan|gia )\b", norm_rep)
            ):
                continue
            # Rút gọn "Dạ, " / "Dạ " mở đầu vế sau cho tự nhiên
            rep_clean = re.sub(r"^Dạ[,:]?\s+", "", rep)
            if rep_clean and rep_clean[0].islower():
                rep_clean = rep_clean[0].upper() + rep_clean[1:]
            rep = rep_clean or rep
        parts.append(rep)
        states.append(state)
        if res.get("images"):
            img_buckets.append(list(res["images"]))
    images: list[dict[str, Any]] = []
    seen_img: set[str] = set()
    max_bucket = max((len(b) for b in img_buckets), default=0)
    for slot in range(max_bucket):
        for bucket in img_buckets:
            if slot < len(bucket):
                im = bucket[slot]
                key = str(im.get("url") or im) if isinstance(im, dict) else str(im)
                if key not in seen_img:
                    seen_img.add(key)
                    images.append(im)
    merged_reply = "\n".join(parts) if parts else str(base.get("reply") or "")
    has_draft_items = bool((base.get("draft_order") or {}).get("items"))
    final_state = (
        "CONSULT_MEDICAL_DISCLAIMER" if "CONSULT_MEDICAL_DISCLAIMER" in states
        else "CONSULT_MISSING_FIELD" if "CONSULT_MISSING_FIELD" in states
        else "DRAFT_READY" if has_draft_items and "DRAFT_READY" in states
        else "DRAFT_COLLECTING" if has_draft_items and "DRAFT_COLLECTING" in states
        else states[-1] if states else "CONSULTING"
    )
    base.update(
        reply=merged_reply,
        business_state=final_state,
        images=images[:4],
        integration_mode="curated_answer:multi_intent",
    )
    base.pop("quick_replies", None)
    return base
