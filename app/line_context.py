"""Giữ đúng dòng sản phẩm khách đang hỏi (luồng 1: khám phá dòng sản phẩm và khóa ngữ cảnh).

Sửa các lỗi kiểm thử luồng 1 (17/12):
- Câu chào kèm câu hỏi ("Chào shop, KhaNest có những loại nào?") bị trả lời bằng câu chào chung:
  `strip_leading_greeting` bỏ phần chào để các lớp sau thấy câu hỏi.
- Khách gõ cụt ("Khay đi", "co hop 2 chen hok", "Lọc không đường thì sao?", "loai nho thui nhe")
  bị trả sai dòng: lớp này lọc theo dòng đang hỏi (chè yến, sữa yến, thạch, Khasea, không đường...).
- Từ "rong nho" trong câu hỏi về chè yến hoặc nước trái cây Baby Joy bị hiểu thành rong nho tách nước.

Chỉ dùng dữ liệu trong danh mục, trả lời ngắn, không ghi "còn hàng".
"""

from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import normalize_vn
from app.curated_answers import CuratedAnswer, fmt_vnd

# ==================== BỎ CÂU CHÀO ĐẦU TIN ====================

_GREETING_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"(?:xin\s+)?(?:chào|chao)(?:\s+(?:shop|bạn|ban|ad|admin|em|chị|chi|anh|cả nhà|ca nha))?"
    r"|(?:hi|hello|helo|alo)(?:\s+(?:shop|ad|admin|bạn|ban|em))?"
    r"|(?:shop|ad|admin)\s+(?:ơi|oi|ới)"
    r"|(?:ok\s+)?(?:cảm\s+ơn|cam\s+on|thanks?)(?:\s+(?:shop|em|bạn|ban|ad))?"
    r")\s*[,.!:;~\-]+\s*",
    re.IGNORECASE,
)


def strip_leading_greeting(message: str) -> str:
    """'Chào shop, sữa yến cho bé có loại nào?' -> 'sữa yến cho bé có loại nào?'.

    Chỉ bỏ khi lời chào có dấu câu ngăn cách và phần còn lại có ít nhất 3 từ.
    Không bỏ lời cảm ơn kết thúc câu chuyện hoặc lời chào chỉ tìm hiểu chưa đặt.
    """
    if not message:
        return message
    m = _GREETING_PREFIX_RE.match(message)
    if not m:
        return message
    rest = message[m.end():].strip()
    if len(rest.split()) < 3:
        return message
    prefix_norm = normalize_vn(m.group(0))
    rest_norm = normalize_vn(rest)
    if re.search(r"\b(?:cam on|thank)\b", prefix_norm):
        has_q_or_order = "?" in rest or bool(
            re.search(
                r"\b(?:bao nhieu|may tien|gia sao|the nao|loai nao|co (?:ban|khong|giam|tang|duoc)|duoc khong"
                r"|cho (?:minh|anh|chi|em|toi) (?:hoi|xem|dat|lay)|muon (?:hoi|dat|lay|mua)|dat \d|lay \d|mua \d|gui hinh|xem hinh|cho xem)\b",
                rest_norm,
            )
        )
        if not has_q_or_order:
            return message
    if re.search(r"\bchua (?:dat|mua)\b|\bco ai truc\b|\btruc hong\b", rest_norm):
        return message
    return rest


# ==================== DÒNG SẢN PHẨM ====================

LINES: dict[str, tuple[str, list[str]]] = {
    "sua_yen": ("sữa yến cho bé", ["DT-STK70", "DT-STK70C4"]),
    "baby_joy": ("nước trái cây yến sào rong nho Baby Joy", ["BJVD", "BJVDL", "BJVX", "BJVV", "BJVVQ", "BJH15"]),
    "che": ("chè tổ yến DTNest", ["CYRN", "CYNV", "CYH2", "CYH4", "HCYTT"]),
    "thach": ("thạch rong nho", ["TTRN500", "TTRN", "TTRN1000", "TM4V"]),
    "khong_duong": ("yến chưng không đường", ["DT-YKD70", "DT-YKD70HQ"]),
    "tu_vi": ("yến chưng tứ vị", ["DT-YTV70", "DT-YTV70L6", "DT-YTV70HQ"]),
    "dong_trung": ("yến đông trùng hạ thảo", ["DT-YDT70", "DT-YDT70L6", "DT-YDT70HQ"]),
    "duong_phen": ("yến chưng đường phèn", ["KN-YDP70", "KN-YDP70L6", "KN-YDP70HQ", "DT-YDP70", "DT-YDP70C", "DT-YDP70L6", "DT-YDP70HQ"]),
    "khasea": ("rong nho Khasea Khánh Hòa", ["KS-RN100"]),
    "okinawa_rong": ("rong nho tách nước Okinawa", ["DT-RT100", "DT-RH100", "DT-RH240"]),
    "rong_nho": ("rong nho tách nước", ["DT-RT100", "KS-RN100", "DT-RH100", "DT-RH240"]),
    "kids": ("yến chưng cho bé", ["KN-YKT70", "KN-YKT70L6", "KN-YKC70", "KN-YKC70L6", "DT-YK70", "DT-YK70C", "DT-YK70L6", "DT-YK70HQ"]),
    "khanest": ("yến chưng KhaNest", ["KN-YDP70", "KN-YDP70L6", "KN-YDP70HQ", "KN-YKT70", "KN-YKT70L6", "KN-YKC70", "KN-YKC70L6"]),
}

_SEA_LINES = {"rong_nho", "okinawa_rong", "khasea"}

_FLAVORS = {
    "dua luoi": "BJVDL",
    "viet quat": "BJVVQ",
    "dau": "BJVD",
    "xoai": "BJVX",
    "vai": "BJVV",
}

# Quy cách khách gõ -> điều kiện trên tên quy cách (unit) đã chuẩn hóa
_UNITS: list[tuple[str, str, str]] = [
    # (cụm trong tin nhắn, tiền tố unit, nhãn tiếng Việt)
    ("hop qua", "hop qua", "hộp quà"),
    ("hu le", "hu", "hũ lẻ"),
    ("loc", "loc", "lốc"),
    ("khay", "khay", "khay"),
    ("goi", "goi", "gói"),
    ("tui luoi", "tui", "túi"),
    ("hop", "hop", "hộp"),
    ("chen", "chen", "chén"),
    ("hu", "hu", "hũ"),
]

_LIST_CUES = (
    "nhung loai nao", "co loai nao", "may loai", "loai nao", "nhung gi", "co gi",
    "nhung dang nao", "dang nao", "nhung vi nao", "vi nao", "vi gi",
)
_LARGE_CUES = ("loai lon", "loai to", "lon nhat", "to nhat", "goi lon", "hop lon", "tui lon", "tui to")
_SMALL_CUES = ("loai nho", "nho thoi", "nho thui", "nho nhat", "goi nho", "hop nho", "tui nho")
_ORDER_CUES = (" di ", " lay ", " chot ", " lay cai ", " dat ")
_REF_CUES = (" do ", " nay ", " kia ")


def _pad(n: str) -> str:
    return f" {n} "


def _has(n: str, *phrases: str) -> bool:
    return any(f" {p} " in n for p in phrases)


def _stocked(catalog: Any, codes: list[str]) -> list[dict[str, Any]]:
    out = []
    for c in codes:
        p = catalog.get_by_code(c)
        if p and p.get("in_stock"):
            out.append(p)
    return out


def _short(p: dict[str, Any]) -> str:
    return p["product_name"].replace(" - ", " ")


def _price(catalog: Any, code: str) -> str:
    p = catalog.get_by_code(code)
    return fmt_vnd(p["price_vnd"]) if p else ""


def _unit_norm(p: dict[str, Any]) -> str:
    return normalize_vn(p.get("unit") or "")


def _detect_line(n: str, topic: str | None) -> str | None:
    n = re.sub(r" ngoai (?:(?:loai|vi|dong) )?(?:baby joy|babyjoy|rong nho|yen|thach|che|khong duong|duong phen|tu vi|dong trung)(?= )", " ", n)
    if _has(n, "sua yen"):
        return "sua_yen"
    if _has(n, "nuoc trai cay", "baby joy", "babyjoy"):
        return "baby_joy"
    if _has(n, "che yen", "che to yen", "che"):
        return "che"
    if _has(n, "thach"):
        return "thach"
    if _has(n, "khong duong"):
        return "khong_duong"
    if _has(n, "tu vi", "tu vj"):
        return "tu_vi"
    if _has(n, "dong trung"):
        return "dong_trung"
    if _has(n, "duong phen") and not _has(n, "khanest", "dtnest", "tu vi", "cho be", "tre em"):
        return "duong_phen"
    if _has(n, "khasea") or (_has(n, "khanh hoa") and (_has(n, "rong nho", "rong") or topic in _SEA_LINES)):
        return "khasea"
    if _has(n, "rong nho"):
        is_rong_switch = (
            not _has(n, "che", "ngu vi", "vi rong nho")
            and (
                _has(n, "tach nuoc", "goi", "zip", "okinawa", "khasea", "an voi", "tron", "co loai nao", "nhung loai nao", "may loai", "gia sao", "bao nhieu", "thi sao")
                or bool(re.search(r" (?:con|the|the con|a con|vay|vay con|doi sang) rong nho ", n))
            )
        )
        if topic == "che" and not is_rong_switch:
            return "che"
        return "okinawa_rong" if _has(n, "okinawa") else "rong_nho"
    if _has(n, "khanest", "kha nest"):
        return "khanest"
    if _has(n, "cho be", "tre em", "em be") and _has(n, "yen", "yen chung"):
        return "kids"
    return None


def _unit_cue(n: str) -> tuple[str, str] | None:
    # "tui" vừa là "túi" vừa là "tôi": chỉ coi là túi khi đứng một mình hoặc kèm từ chọn quy cách
    if n.strip() == "tui" or _has(n, "tui di", "tui nhe", "tui a", "loai tui", "tui nho", "tui lon", "tui 500g", "tui 1000g"):
        return "tui", "túi"
    for phrase, prefix, label in _UNITS:
        if _has(n, phrase):
            return prefix, label
    return None


def _strip_comparison(n: str) -> str:
    # "có lốc như yến chưng không" -> so sánh, không phải đổi sang dòng yến chưng
    return re.sub(r" nhu (?:ben |ben kia |loai |dong )?(?:yen chung|yen|loai kia|loai do|nguoi lon)(?= )", " ", n)


def _lines_text(prods: list[dict[str, Any]]) -> str:
    return "\n".join(f"- {_short(p)}: {fmt_vnd(p['price_vnd'])}" for p in prods)


_PRICE_POINT_RE = re.compile(r"(?<![\d.,])(\d{2,3})(?:[.,]000\s*(?:đ|vnd)?|\s*k\b|\s*ngh[iì]n\b|\s*ng[aà]n\b)", re.IGNORECASE)
_PRICE_UNITS = {"hop": "hop", "loc": "loc", "khay": "khay", "hu": "hu"}


def _match_price_point(message: str, catalog: Any, ctx: dict[str, Any]) -> CuratedAnswer | None:
    """Khách nêu đúng một mức giá: xác nhận giá, hỏi giá đó là loại nào, chọn tắt theo giá, hoặc hộp quà dưới mức thấp nhất."""
    prices = _PRICE_POINT_RE.findall(message)
    if len(prices) != 1:
        return None
    n, price = _pad(normalize_vn(message)), int(prices[0]) * 1000

    # Chọn tắt theo mức giá trong danh sách đang xem (VD: "cái 240k đi", "loại 290k nha", "hộp 240k")
    active_p = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
    if (
        len(active_p) >= 2
        and not _has(n, "duoi", "tren", "tam", "khoang", "khong qua", "toi da", "re hon", "thap hon", "dat hon", "cao hon", "mac hon", "dung khong", "phai khong", "loai nao", "hay")
        and re.fullmatch(
            r"(?:(?:lay|chon|chot|cho (?:minh|em|anh|chi|co|chu|bac|toi)) )*(?:cai|loai|mau|mon|hop|hu|loc|khay|goi|tui|chen) (?:gia )?\d{2,4} ?k(?: (?:di|nha|nhe|a|luon|ay|do|nay|thoi))*",
            n.strip(),
        )
    ):
        price_hits = [
            p for c in dict.fromkeys(active_p)
            if (p := catalog.get_by_code(c)) and p.get("in_stock") and int(p["price_vnd"]) == price
        ]
        if len(price_hits) == 1:
            p = price_hits[0]
            return CuratedAnswer(
                "line_pick_price",
                f"Dạ {_short(p)} giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị muốn lấy mấy {_unit_word(p)} để em ghi đơn ạ?",
                product_codes=[p["product_code"]],
            )

    if _has(n, "hop qua") and _has(n, "duoi", "khong qua", "toi da") and not _has(n, "rong nho", "thach", "che") and not order_like(n):
        gifts = [p for p in catalog.products if p.get("in_stock") and "HQ" in p["product_code"]]
        kids = [p for p in gifts if "trẻ em" in str(p["product_name"])]
        seen = [catalog.get_by_code(c) for c in ctx.get("active_product_codes") or []]
        if kids and seen and all(p and p["category"] == "Sản phẩm Trẻ em" for p in seen):
            cheapest = min(kids, key=lambda p: int(p["price_vnd"]))
            if price < int(cheapest["price_vnd"]):
                return CuratedAnswer(
                    "line_gift_floor",
                    f"Dạ bên em chưa có hộp quà cho bé nào dưới {fmt_vnd(price)} ạ. Hộp quà cho bé giá thấp nhất là "
                    f"{_short(cheapest)}, {fmt_vnd(cheapest['price_vnd'])}. Anh/chị xem mẫu này không ạ?",
                    product_codes=[cheapest["product_code"]],
                )
        return None

    unit = next((u for w, u in _PRICE_UNITS.items() if _has(n, w)), None)
    confirm = _has(n, "dung khong", "dung ko", "dung k", "phai khong", "phai ko", "dung chu")
    which = _has(n, "hay", "loai nao", "la loai gi")
    if not unit or not (confirm or which) or order_like(n) or _has(n, "duoi", "tren", "tam", "khoang", "khong qua", "toi da", "re hon", "thap hon", "dat hon", "cao hon", "mac hon"):
        return None
    hits = [
        p for p in catalog.products
        if p.get("in_stock") and int(p["price_vnd"]) == price and normalize_vn(str(p["unit"])).startswith(unit)
    ]
    if confirm:
        seen_lines = {line for line, (_, codes) in LINES.items() if set(codes) & set(ctx.get("active_product_codes") or [])}
        same = [p for p in hits if any(p["product_code"] in LINES[line][1] for line in seen_lines)]
        hits = same or hits
        if len(hits) != 1:
            return None
        return CuratedAnswer(
            "line_price_confirm", f"Dạ đúng ạ, {_short(hits[0])} giá {fmt_vnd(price)}. Anh/chị lấy mấy {_unit_word(hits[0])} ạ?",
            product_codes=[hits[0]["product_code"]],
        )
    if not 1 <= len(hits) <= 3:
        return None
    seen_codes = set(ctx.get("active_product_codes") or [])
    keep = [p for p in hits if p["product_code"] in seen_codes] or hits  # giữ mạch loại khách đang xem
    names = " và ".join(_short(p) for p in hits)
    tail = "Anh/chị lấy loại nào ạ?" if len(hits) > 1 else f"Anh/chị lấy mấy {_unit_word(hits[0])} ạ?"
    return CuratedAnswer("line_price_which", f"Dạ giá {fmt_vnd(price)} có {names} ạ. {tail}", product_codes=[p["product_code"] for p in keep])


def match_line_context(
    message: str, catalog: Any, ctx: dict[str, Any], allow_bare_format: bool = True
) -> CuratedAnswer | None:
    """Trả lời câu hỏi/gõ cụt theo dòng sản phẩm đang hỏi; ghi ctx["topic_line"] khi đã trả lời."""
    found: dict[str, str] = {}
    if (hit := _match_price_point(message, catalog, ctx)) is not None:
        return hit
    ans = _match(message, catalog, ctx, found, allow_bare_format)
    if ans is not None and found.get("line"):
        ctx["topic_line"] = found["line"]
    return ans


_PACK_RE = re.compile(r" (?:hop|loai|goai) (\d+) (goi|cay|tui|thanh) ")

# Đối tượng / nhu cầu đã nêu rõ: luật chung phải nhường cho luật tư vấn theo đối tượng
_AUDIENCE_WORDS = (
    "be", "tre em", "con minh", "con em", "con gai", "con trai", "chau", "em be", "ong ba", "nguoi gia", "nguoi lon tuoi",
    "cha me", "bo me", "ba me", "bau", "ba bau", "sep", "doi tac", "dong nghiep",
    "tieu duong", "kieng", "kieng ngot", "kieng duong", "an kieng", "an chay", "benh", "om",
)

_YEN_LINES = ("duong_phen", "khong_duong", "tu_vi", "dong_trung")

# Điểm khác nhau của từng loại yến hũ, lấy từ Products.csv
_JAR_NOTES = {
    "KN-YDP70": ("yến đường phèn KhaNest", "hợp cả nhà dùng hằng ngày"),
    "DT-YDP70": ("yến đường phèn DTNest", "có 25% tổ yến"),
    "DT-YKD70": ("yến không đường DTNest", "có 30% tổ yến, dùng đường ăn kiêng Isomalt"),
    "DT-YTV70": ("yến tứ vị DTNest", "có 30% tổ yến, thêm hạt sen, táo đỏ, kỷ tử, nhãn nhục"),
    "DT-YDT70": ("yến đông trùng DTNest", "có 35% tổ yến và đông trùng hạ thảo"),
    "KN-YKT70": ("yến KhaNest cho bé", "có thêm Taurine và Lysine"),
    "KN-YKC70": ("yến KhaNest cho bé", "có thêm Canxi và vitamin D3"),
    "DT-YK70": ("yến DTNest cho bé", "dành riêng cho trẻ em"),
}
_NEST_PERCENT = {"DT-YDT70": 35, "DT-YKD70": 30, "DT-YTV70": 30, "DT-YDP70": 25, "DT-YK70": 25}


def order_like(n: str) -> bool:
    """Khách đang đặt/lấy hàng chứ không chỉ hỏi."""
    return _has(n, "lay", "dat", "mua", "chot")


def _vnd(catalog: Any, code: str) -> str | None:
    """Giá sản phẩm nếu đang bán; None nếu không có hoặc tạm hết (không ghi cứng giá)."""
    p = catalog.get_by_code(code)
    return fmt_vnd(p["price_vnd"]) if p and p.get("in_stock") else None


def _jar_of(code: str) -> str:
    return re.sub(r"(?<=70)(?:L6|HQ|C4|C)$", "", code)


def giftbox_price_lines(catalog: Any) -> list[str]:
    """Các dòng giá hộp quà yến 6 hũ, gộp loại trùng giá."""
    lines: list[tuple[str, int, list[str]]] = []
    for code, brand, name in (
        ("KN-YDP70HQ", "KhaNest", "đường phèn"), ("DT-YDP70HQ", "DTNest", "đường phèn"),
        ("DT-YKD70HQ", "DTNest", "không đường"), ("DT-YK70HQ", "DTNest", "trẻ em"),
        ("DT-YTV70HQ", "DTNest", "tứ vị"), ("DT-YDT70HQ", "DTNest", "đông trùng"),
    ):
        p = catalog.get_by_code(code)
        if not p or not p.get("in_stock"):
            continue
        same = next((x for x in lines if x[0] == brand and x[1] == p["price_vnd"]), None)
        if same:
            same[2].append(name)
        else:
            lines.append((brand, p["price_vnd"], [name]))
    return [f"- {b} {', '.join(names)}: {fmt_vnd(price)}" for b, price, names in lines]


def _match_open_followup(n: str, catalog: Any, ctx: dict[str, Any], allow_bare_format: bool) -> CuratedAnswer | None:
    """Câu nối tiếp không gắn với một dòng cố định. Câu nêu rõ dòng/đối tượng khác thì trả None."""
    from app.followup_answers import audience_of, group_of

    active = [c for c in (ctx.get("active_product_codes") or []) if catalog.get_by_code(c)]
    shown = list(dict.fromkeys(active + list(ctx.get("shown_codes") or [])))
    named = _detect_line(n, None)
    audience = _has(n, *_AUDIENCE_WORDS)
    order = any(c in n for c in _ORDER_CUES)
    has_qty = bool(re.search(r" \d+ (?:hop|hu|loc|khay|goi|tui|chen) ", n))
    words = n.split()
    active_gift = [c for c in active if c.endswith("HQ")]

    # "loại 70ml" / "Sữa yến dành cho trẻ em 70ml" khi đang xem Sữa yến (Hũ 70ml vs Khay 4 hũ): khoanh thẳng Hũ 70ml
    if (
        re.search(r"\b70\s*ml\b", n)
        and (
            _has(n, "sua yen", "yen sua")
            or (active and set(active) <= {"DT-STK70", "DT-STK70C4"})
            or (shown and set(shown[:2]) <= {"DT-STK70", "DT-STK70C4"})
        )
        and not _has(n, "khay", "4 hu", "ngan sach", "bao nhieu hu", "may hu", "thanh phan", "phan tram", "cach dung", "du ", "toan bo")
        and not re.search(r"\b\d{2,4}k\b", n)
    ):
        jar = catalog.get_by_code("DT-STK70")
        if jar and jar.get("in_stock"):
            return CuratedAnswer(
                "line_sua_yen_70ml",
                f"Dạ {_short(jar)} giá {fmt_vnd(jar['price_vnd'])}/hũ ạ. Anh/chị muốn lấy mấy hũ để em ghi đơn ạ?",
                product_codes=["DT-STK70"],
            )

    # Đang xem danh sách sản phẩm cụ thể mà khách hỏi tiếp "nó có mấy hũ, % tổ yến bao nhiêu" -> trả lời đúng quy cách & % yến từ catalog
    if (
        active
        and not named
        and not has_qty
        and not order
        and (_has(n, "may hu", "bao nhieu hu", "gom may hu") or _has(n, "phan tram", "ham luong", "ty le") or "%" in n)
        and (_has(n, "may hu", "bao nhieu hu", "gom may hu") or _has(n, "to yen", "yen", "phan tram", "ham luong"))
    ):
        prods_act = [p for c in active[:3] if (p := catalog.get_by_code(c))]
        if prods_act:
            ask_count = _has(n, "may hu", "bao nhieu hu", "gom may hu")
            ask_pct = bool(_has(n, "phan tram", "ham luong", "ty le") or "%" in n or _has(n, "to yen"))
            rows_fact = []
            for p in prods_act:
                parts_p = []
                if ask_count:
                    u_m = re.search(r"(\d+)\s*(?:hũ|chén|gói|cây|túi)", f"{p.get('product_name', '')} {p.get('unit', '')}", re.IGNORECASE)
                    parts_p.append(f"gồm {u_m.group(0)}" if u_m else f"quy cách {p.get('unit', '')}")
                if ask_pct:
                    ing = str(p.get("ingredients") or "")
                    pct_m = re.search(r"tổ yến[^,;.()]{0,30}\((\d{1,2})%\)", ing, re.IGNORECASE)
                    if pct_m:
                        parts_p.append(f"{pct_m.group(1)}% tổ yến theo công bố")
                    else:
                        parts_p.append("nguồn chưa công bố cụ thể % tổ yến")
                rows_fact.append(f"- {_short(p)} ({fmt_vnd(p['price_vnd'])}): {', '.join(parts_p)}")
            if rows_fact:
                return CuratedAnswer(
                    "line_active_specs",
                    "Dạ thông tin các mẫu anh/chị đang xem ạ:\n" + "\n".join(rows_fact) + "\nAnh/chị chọn mẫu nào ạ?",
                    product_codes=[p["product_code"] for p in prods_act],
                )

    # Đang xem >= 2 mẫu (VD bảng hộp quà) và hỏi nối tiếp ngắn "giá sao vậy shop" / "giá bao nhiêu" -> nhắc lại giá từng mẫu thay vì rơi vào missing_field/BROWSE_LIST
    if (
        len(active) >= 2
        and not named
        and not has_qty
        and not order
        and re.fullmatch(r"(?:gia|gia ca|bao nhieu|bn)(?: sao| the nao| bao nhieu| tien)?(?: vay| a| shop| em| ad)*", n.strip())
    ):
        prods_act = [p for c in active[:4] if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        if prods_act:
            return CuratedAnswer(
                "line_active_prices",
                "Dạ giá các mẫu anh/chị đang xem:\n" + _lines_text(prods_act) + "\nAnh/chị muốn chọn mẫu nào ạ?",
                product_codes=[p["product_code"] for p in prods_act],
            )

    # Đang xem >= 2 mẫu (VD KhaNest 240k vs DTNest 290k hoặc 3 hộp quà biếu) và khách chọn ngắn theo hãng/vị ("dòng DT ấy", "lấy loại tứ vị ấy")
    if (
        len(active) >= 2
        and len(words) <= 6
        and not has_qty
        and not _has(
            n,
            "may loai", "nhung loai", "cac loai", "co gi", "khac", "so sanh",
            "thanh phan", "bao quan", "cach dung", "phan tram", "han su dung", "hsd",
            "ship", "giao", "phi", "uu dai", "khuyen mai", "giam", "bao nhieu", "gia sao", "thi sao", "the nao", "sieu thi dt",
        )
    ):
        pick_dt = bool(re.search(r"\b(?:dtnest|dt)\b", n))
        pick_kn = bool(re.search(r"\b(?:khanest|kn|kha)\b", n))
        if pick_dt != pick_kn:
            pref_code = "DT-" if pick_dt else "KN-"
            brand_hits = [
                p for c in dict.fromkeys(active)
                if (p := catalog.get_by_code(c)) and p.get("in_stock") and p["product_code"].startswith(pref_code)
            ]
            if len(brand_hits) == 1:
                p = brand_hits[0]
                return CuratedAnswer(
                    "line_pick_active",
                    f"Dạ {_short(p)} giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị muốn lấy mấy {_unit_word(p)} để em ghi đơn ạ?",
                    product_codes=[p["product_code"]],
                )
        # Chọn tắt theo vị trong chính các mẫu đang xem (VD: đang xem 3 hộp quà -> "lấy loại tứ vị ấy" -> khóa đúng Hộp quà tứ vị 320k)
        if re.search(r"\b(?:lay|chon|chot|loai|mau|cai)\b", n):
            flav_tokens = [f for f in ("tu vi", "dong trung", "khong duong", "duong phen") if _has(n, f)]
            if len(flav_tokens) == 1:
                ft = flav_tokens[0]
                flav_hits = [
                    p for c in dict.fromkeys(active)
                    if (p := catalog.get_by_code(c))
                    and p.get("in_stock")
                    and ft in normalize_vn(str(p["product_name"]))
                    and (ft != "duong phen" or "tu vi" not in normalize_vn(str(p["product_name"])))
                ]
                if len(flav_hits) == 1:
                    p = flav_hits[0]
                    return CuratedAnswer(
                        "line_pick_active",
                        f"Dạ {_short(p)} giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị muốn lấy mấy {_unit_word(p)} để em ghi đơn ạ?",
                        product_codes=[p["product_code"]],
                    )

    # Khách hỏi "cho vài món bán chạy đi" / "món nào bán chạy" / "sản phẩm nổi bật"
    if not named and not has_qty and _has(n, "ban chay", "noi bat", "pho bien", "duoc mua nhieu", "hot nhat"):
        kn, dt, kn_hq, dt_hq, rn, kid = (
            _vnd(catalog, "KN-YDP70"),
            _vnd(catalog, "DT-YDP70"),
            _vnd(catalog, "KN-YDP70HQ"),
            _vnd(catalog, "DT-YDP70HQ"),
            _vnd(catalog, "DT-RT100"),
            _vnd(catalog, "KN-YKT70"),
        )
        if kn and dt and rn and kid:
            hq_kn = f" (hộp quà 6 hũ {kn_hq})" if kn_hq else ""
            hq_dt = f" (hộp quà 6 hũ {dt_hq})" if dt_hq else ""
            return CuratedAnswer(
                "line_bestsellers",
                "Dạ các dòng được khách chọn nhiều tại Siêu thị DT gồm:\n"
                f"- KhaNest Yến chưng đường phèn 70ml: {kn}/hũ{hq_kn}\n"
                f"- DTNest Yến chưng đường phèn 70ml: {dt}/hũ{hq_dt}\n"
                f"- Okinawa Rong nho tách nước (Gói zip 100g): {rn}\n"
                f"- KhaNest Yến chưng trẻ em 70ml: {kid}/hũ\n"
                "Anh/chị đang muốn xem nhóm nào ạ?",
                product_codes=["KN-YDP70", "DT-YDP70", "DT-RT100", "KN-YKT70"],
            )

    # "mua cho nhà dùng thôi" / "nhà em chỉ mua uống hằng ngày tiết kiệm thôi, không cần hộp quà đẹp"
    no_gift_box = _has(n, "khong can hop qua", "khong lay hop qua", "dung lay hop qua", "khong mua hop qua", "khong can hop", "khoi hop qua", "bo hop qua")
    if (
        (
            _has(n, "nha dung thoi", "cho nha dung", "nha dung", "gia dinh dung thoi")
            and len(words) <= 7
            or (no_gift_box and _has(n, "hang ngay", "tiet kiem", "nha em", "nha dung", "gia dinh") and len(words) <= 18)
        )
        and not named
        and not audience
        and not has_qty
    ):
        loc, khay = _vnd(catalog, "KN-YDP70L6"), _vnd(catalog, "DT-YDP70C")
        if loc and khay and not (active and all(group_of(c) in ("rong_nho", "thach", "che", "baby_joy") for c in active)):
            return CuratedAnswer(
                "line_home_use",
                f"Dạ nhà dùng thì lốc KhaNest đường phèn 6 hũ {loc} là tiết kiệm nhất ạ. "
                f"Muốn nhiều tổ yến hơn có khay DTNest 6 hũ {khay}. Anh/chị chọn loại nào ạ?",
                product_codes=["KN-YDP70L6", "DT-YDP70C"],
            )

    # "còn DTNest thì sao?", "các loại yến chưng hũ 70ml của DTNest"
    if _has(n, "dtnest") and _has(n, "thi sao", "con dtnest", "co nhung loai", "cac loai", "nhung loai") and not named and not audience and not _has(n, "khanest"):
        dp, kd, yk = _vnd(catalog, "DT-YDP70"), _vnd(catalog, "DT-YKD70"), _vnd(catalog, "DT-YK70")
        tv, dt, hq = _vnd(catalog, "DT-YTV70"), _vnd(catalog, "DT-YDT70"), _vnd(catalog, "DT-YDP70HQ")
        if dp and dp == kd and yk and tv and dt and hq:
            milk = ", sữa yến cho bé" if _vnd(catalog, "DT-STK70") == dt else ""
            return CuratedAnswer(
                "line_dtnest_overview",
                f"Dạ DTNest có các loại hũ 70ml:\n- Đường phèn, không đường: {dp}\n- Trẻ em: {yk}\n- Tứ vị: {tv}\n"
                f"- Đông trùng{milk}: {dt}\nHộp quà 6 hũ từ {hq}. Anh/chị muốn xem loại nào ạ?",
                product_codes=["DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70"],
            )

    # "2 hãng này khác nhau chỗ nào?" (hai hãng của shop, không phải hãng ngoài)
    if _has(n, "2 hang", "hai hang") and _has(n, "khac", "khac nhau") and not named:
        kn, dt = _vnd(catalog, "KN-YDP70"), _vnd(catalog, "DT-YDP70")
        kn_max, dt_max = _vnd(catalog, "KN-YKC70") or kn, _vnd(catalog, "DT-YDT70") or dt
        if kn and dt:
            return CuratedAnswer(
                "line_compare_brands_short",
                "Dạ hai hãng cùng một nhà máy D&T Khánh Hòa ạ.\n"
                f"- KhaNest {kn}–{kn_max}/hũ: tiết kiệm, hợp dùng hằng ngày.\n"
                f"- DTNest {dt}–{dt_max}/hũ: ghi rõ 25–35% tổ yến, hộp quà sang hơn.\n"
                "Anh/chị mua nhà dùng hay đi biếu ạ?",
                product_codes=["KN-YDP70", "DT-YDP70"],
            )

    # "có hình không cho mình xem với": gửi lại hình các mẫu đang xem
    if active and not named and not has_qty and len(words) <= 9 and _has(
        n, "co hinh", "xem hinh", "gui hinh", "co anh", "xem anh", "gui anh", "hinh dau", "hinh san pham"
    ) and not _has(n, "nay", "em gui", "minh gui", "han", "chung nhan", "giay"):
        codes = active[:3]
        what = f"{len(codes)} mẫu mình đang xem" if len(codes) > 1 else _short(catalog.get_by_code(codes[0]))
        ask = "Anh/chị ưng mẫu nào để em tư vấn kỹ hơn ạ?" if len(codes) > 1 else "Anh/chị lấy mấy phần ạ?"
        return CuratedAnswer("line_photos", f"Dạ em gửi hình {what} đây ạ. {ask}", product_codes=codes)

    # Giá hộp quà chung ("gửi giá hộp quà thôi", "hộp quà yến nào đẹp")
    if _has(n, "hop qua") and not no_gift_box and not named and not audience and not order and not has_qty and not _has(n, "khanest", "dtnest"):
        pretty = _has(n, "dep", "sang", "sang trong")
        red, orange, blue = _vnd(catalog, "KN-YDP70HQ"), _vnd(catalog, "DT-YTV70HQ"), _vnd(catalog, "DT-YDT70HQ")
        if pretty and red and orange and blue:
            return CuratedAnswer(
                "line_pretty_giftbox",
                f"Dạ hộp quà yến 6 hũ đẹp có:\n- KhaNest đường phèn, hộp đỏ: {red}\n- DTNest tứ vị, hộp cam: {orange}\n"
                f"- DTNest đông trùng, hộp xanh hoàng gia: {blue}\nAnh/chị biếu ai để em chọn giúp ạ?",
                product_codes=["KN-YDP70HQ", "DT-YTV70HQ", "DT-YDT70HQ"],
            )
        single_line = active and len({_jar_of(c) for c in active}) == 1 and not _has(n, "yen", "nhung", "cac", "thoi", "danh sach", "nhom")
        lines = giftbox_price_lines(catalog)
        if lines and not single_line and not re.search(r"\b(?:tam|duoi|tren|khoang|tu) \d+ ?(?:k|nghin|ngan|tr|trieu)?\b", n) and re.search(r" (?:gia hop qua|hop qua thoi|bang gia hop qua|danh sach hop qua|nhom hop qua|nhung hop qua|cac hop qua|xem hop qua|hop qua yen gia|hop qua gia|hop qua yen co|hop qua yen 6 hu) ", n):
            che = [catalog.get_by_code(c) for c in ("CYH2", "CYH4", "HCYTT")]
            prices = [p["price_vnd"] for p in che if p and p.get("in_stock")]
            tail = f"Hộp chè yến: {fmt_vnd(min(prices))}–{fmt_vnd(max(prices))}. " if prices else ""
            return CuratedAnswer(
                "line_giftbox_prices",
                "Dạ hộp quà yến 6 hũ:\n" + "\n".join(lines) + f"\n{tail}Anh/chị biếu ai ạ?",
                product_codes=["KN-YDP70HQ", "DT-YTV70HQ", "DT-YDT70HQ"],
            )

    # "hộp rẻ nhất là hộp nào?" / đang xem hộp quà mà hỏi "cái nào rẻ nhất"
    if _has(n, "re nhat") and not named and not audience and (
        _has(n, "hop re nhat", "hop qua re nhat", "hop qua nao", "hop nao") or (active and len(active_gift) == len(active))
    ) and not (active and all(audience_of(group_of(c)) in ("sea", "che") for c in active)):
        price = _vnd(catalog, "KN-YDP70HQ")
        if price:
            return CuratedAnswer(
                "line_cheapest_giftbox",
                f"Dạ hộp quà yến rẻ nhất là KhaNest đường phèn 6 hũ {price}, hộp màu đỏ sang trọng, hợp đi biếu ạ. Anh/chị lấy mấy hộp ạ?",
                product_codes=["KN-YDP70HQ"],
            )

    # "mua lốc có rẻ hơn mua lẻ không?": tính theo giá hiện tại của đúng dòng khách hỏi
    if _has(n, "loc", "khay") and _has(n, "re hon", "loi hon", "tiet kiem hon") and _has(n, "le", "mua le", "hu le", "tung hu"):
        bases = {"tu_vi": ["DT-YTV70"], "dong_trung": ["DT-YDT70"], "duong_phen": ["KN-YDP70", "DT-YDP70"],
                 "kids": ["KN-YKT70", "DT-YK70"], "khanest": ["KN-YDP70"]}.get(named or "")
        if bases is None and not named:
            bases = ["KN-YDP70", "DT-YDP70"]
            if active and len({_jar_of(c) for c in active}) == 1 and _jar_of(active[0]) in _JAR_NOTES:
                bases = [_jar_of(active[0])]
        deals: list[tuple[int, dict[str, Any]]] = []
        packs = 0
        for base in bases or []:
            jar = catalog.get_by_code(base)
            for suffix in ("L6", "C"):
                pack = catalog.get_by_code(base + suffix)
                if jar and pack and pack.get("in_stock"):
                    packs += 1
                    save = jar["price_vnd"] * 6 - pack["price_vnd"]
                    if save > 0:
                        deals.append((save, pack))
        if deals:
            deals.sort(key=lambda d: -d[0])
            save, pack = deals[0]
            locs = {d[0] for d in deals if d[1]["product_code"].endswith("L6")}
            first = f"Dạ có ạ, lốc rẻ hơn mua lẻ {fmt_vnd(min(locs))}. Lợi nhất là " if locs and not pack["product_code"].endswith("L6") else "Dạ có ạ, "
            return CuratedAnswer(
                "line_loc_vs_retail",
                f"{first}{_short(pack)} {fmt_vnd(pack['price_vnd'])}, rẻ hơn mua 6 hũ lẻ {fmt_vnd(save)}. Anh/chị lấy loại này nhé ạ?",
                product_codes=[d[1]["product_code"] for d in deals[:3]],
            )
        if packs:
            base = (bases or ["KN-YDP70"])[0]
            pack = catalog.get_by_code(base + "L6")
            if pack:
                return CuratedAnswer(
                    "line_loc_vs_retail",
                    f"Dạ dòng này mua lốc bằng giá mua lẻ ạ, {_short(pack)} {fmt_vnd(pack['price_vnd'])}, tiện xách và biếu nhẹ. Anh/chị lấy lốc hay hũ lẻ ạ?",
                    product_codes=[base + "L6", base],
                )

    # "loại nào bán chạy nhất": dữ liệu chỉ ghi hộp tứ vị được ưa chuộng để biếu
    if _has(n, "ban chay nhat", "ban chay", "chuong nhat") and not named and not audience and active_gift:
        price = _vnd(catalog, "DT-YTV70HQ")
        if price:
            return CuratedAnswer(
                "line_bestseller_gift",
                f"Dạ đi biếu thì hộp yến tứ vị 6 hũ (hộp màu cam) {price} được chuộng nhất ạ, có hạt sen, táo đỏ, kỷ tử, nhãn nhục. Anh/chị lấy mấy hộp ạ?",
                product_codes=["DT-YTV70HQ"],
            )

    # "2 loại đầu khác gì nhau": so đúng hai loại yến hũ đầu tiên vừa xem
    if _has(n, "2 loai dau", "hai loai dau", "2 loai nay", "hai loai nay", "2 loai do", "hai loai do") and _has(n, "khac") and not named:
        jars = [c for c in shown if c in _JAR_NOTES and _vnd(catalog, c)]
        # cùng loại đường phèn của hai hãng được gộp một dòng trong danh sách: lấy loại kế tiếp nếu có
        pair = jars[:1] + [c for c in jars[1:] if not {jars[0], c} == {"KN-YDP70", "DT-YDP70"}][:1]
        if len(pair) < 2:
            pair = jars[:2]
        if len(pair) == 2:
            (n1, d1), (n2, d2) = _JAR_NOTES[pair[0]], _JAR_NOTES[pair[1]]
            return CuratedAnswer(
                "line_compare_first_two",
                f"Dạ {n1} {_vnd(catalog, pair[0])}/hũ, {d1}. Còn {n2} {_vnd(catalog, pair[1])}/hũ, {d2} ạ. Anh/chị mua cho ai dùng ạ?",
                product_codes=pair,
            )

    # "hai loại đó loại nào nhiều yến hơn?"
    if _has(n, "nhieu yen hon", "nhieu to yen hon") and not named:
        seen = [j for j in dict.fromkeys(_jar_of(c) for c in shown) if j in _NEST_PERCENT and _vnd(catalog, j)]
        if len(seen) >= 2:
            # loại vừa hỏi so với loại nhiều tổ yến nhất trong các loại đã xem
            other = max(seen[1:], key=lambda c: _NEST_PERCENT[c])
            top, low = sorted((seen[0], other), key=lambda c: -_NEST_PERCENT[c])
            short = {"DT-YDT70": "đông trùng", "DT-YKD70": "không đường", "DT-YTV70": "tứ vị", "DT-YDP70": "đường phèn DTNest", "DT-YK70": "trẻ em DTNest"}
            if _NEST_PERCENT[top] > _NEST_PERCENT[low]:
                diet = ", hợp người ăn kiêng" if low == "DT-YKD70" else ""
                return CuratedAnswer(
                    "line_compare_nest_percent",
                    f"Dạ {short[top]} nhiều hơn ạ: {_NEST_PERCENT[top]}% tổ yến, {_vnd(catalog, top)}/hũ. "
                    f"Loại {short[low]} {_NEST_PERCENT[low]}%, {_vnd(catalog, low)}/hũ{diet}. Anh/chị chọn loại nào ạ?",
                    product_codes=[top, low],
                )

    # "loại nào sang hơn?" / "cho xem cái màu đỏ" khi đang xem hộp quà
    if _has(n, "sang hon", "sang nhat") and active_gift and not named:
        price = _vnd(catalog, "DT-YDT70HQ")
        if price:
            return CuratedAnswer(
                "line_luxury_giftbox",
                f"Dạ sang hơn là hộp DTNest đông trùng màu xanh hoàng gia, 35% tổ yến, {price}, hợp biếu sếp, đối tác hoặc cha mẹ ạ. Anh/chị lấy mấy hộp ạ?",
                product_codes=["DT-YDT70HQ"],
            )
    for color, code, label in (
        ("mau do", "KN-YDP70HQ", "KhaNest yến đường phèn"),
        ("mau cam", "DT-YTV70HQ", "DTNest yến tứ vị"),
        ("mau xanh", "DT-YDT70HQ", "DTNest yến đông trùng"),
    ):
        if _has(n, color) and not has_qty and not named and (active_gift or _has(n, "hop qua")):
            price = _vnd(catalog, code)
            if price:
                return CuratedAnswer(
                    "line_red_giftbox" if code == "KN-YDP70HQ" else "line_color_giftbox",
                    f"Dạ hộp {color.replace('mau do', 'màu đỏ').replace('mau cam', 'màu cam').replace('mau xanh', 'màu xanh')} là {label} 6 hũ, giá {price} ạ. Em gửi hình anh/chị xem, mình lấy mấy hộp ạ?",
                    product_codes=[code],
                )

    # "dùng được mấy lần?" khi đang xem thố yến tươi 800g
    if active == ["DT-YT800"] and _has(n, "may lan", "bao nhieu lan", "may khau phan"):
        return CuratedAnswer("line_tho_servings", "Dạ khoảng 8–11 lần ạ, mỗi lần 70–100g.", product_codes=["DT-YT800"])

    # "cho xem tất cả luôn đi" khi vừa xem nhiều nhóm hàng: gửi toàn bộ nhóm hàng của shop
    if _has(n, "tat ca", "xem het") and not named and not audience and len(words) <= 8 and not _has(n, "hop", "loc", "khay", "hu"):
        mixed = {audience_of(group_of(c)) for c in active} - {None}
        if len(mixed) >= 2 or ctx.get("browse_page"):
            from app.curated_answers import shop_overview_answer

            return shop_overview_answer(catalog, full=True)

    # Chưa chốt dòng yến nào: "hộp đi", "một lốc thì nhiêu?"
    yen_mixed = len(active) >= 2 and all(audience_of(group_of(c)) == "adult" for c in active) and len({_jar_of(c) for c in active}) >= 2
    if yen_mixed and not named and not audience and not active_gift and allow_bare_format and len(words) <= 6 and not re.search(r" (?:[2-9]|\d\d+) ", n) and not _has(n, "khanest", "dtnest", "khac", "khay", "re hon"):
        if _has(n, "hop", "hop qua"):
            kn = _vnd(catalog, "KN-YDP70HQ")
            dt = [p["price_vnd"] for p in _stocked(catalog, ["DT-YDP70HQ", "DT-YKD70HQ", "DT-YTV70HQ", "DT-YDT70HQ"])]
            if kn and dt:
                return CuratedAnswer(
                    "line_yen_giftboxes",
                    f"Dạ có ạ. Hộp quà yến 6 hũ: KhaNest {kn}, DTNest từ {fmt_vnd(min(dt))} đến {fmt_vnd(max(dt))}. Anh/chị biếu ai để em chọn hộp quà hợp nhất ạ?",
                    product_codes=["KN-YDP70HQ", "DT-YTV70HQ", "DT-YDT70HQ"],
                )
        if _has(n, "loc") and (_has(n, "nhieu", "nhiu", "bao nhieu", "gia", "bn", "thi sao") or not order):
            packs = [(lbl, _vnd(catalog, c), c) for lbl, c in (
                ("KhaNest đường phèn", "KN-YDP70L6"), ("DTNest đường phèn", "DT-YDP70L6"), ("Tứ vị", "DT-YTV70L6"), ("Đông trùng", "DT-YDT70L6"))]
            packs = [x for x in packs if x[1]]
            if packs:
                return CuratedAnswer(
                    "line_yen_locs",
                    "Dạ lốc 6 hũ có:\n" + "\n".join(f"- {lbl}: {pr}" for lbl, pr, _ in packs) + "\nAnh/chị lấy lốc nào ạ?",
                    product_codes=[c for _, _, c in packs],
                )
    return None


def _match(
    message: str, catalog: Any, ctx: dict[str, Any], found: dict[str, str], allow_bare_format: bool = True
) -> CuratedAnswer | None:
    """Trả lời câu hỏi/gõ cụt theo dòng sản phẩm đang hỏi. Cập nhật ctx["topic_line"].

    Trả None khi không chắc để các lớp sau xử lý như cũ.
    """
    if not message or catalog.extract_explicit_codes(message):
        return None
    n = _pad(normalize_vn(message))
    words = n.split()
    max_words = 18 if _has(n, "khong can hop qua", "khong lay hop qua", "khong mua hop qua") else 12
    if not words or len(words) > max_words or re.search(r"\d{5,}", n):
        return None
    n = n.replace(" rog ", " rong ").replace(" iens ", " yen ")
    raw = n.strip()
    # chỉ câu gõ cụt "loại 6 hũ á"; câu dài hơn (hỏi ship, đặt 6 hũ) để luồng khác xử lý
    has_6hu = bool(re.fullmatch(r"(?:cai |con )?loai 6 hu(?: (?:a|di|nhe|thi sao|ha|do|shop|em))*", raw))
    if _has(n, "nua", "nua hop", "tach le", "ban le", "bo nhat", "tot nhat"):
        return None  # nửa hộp / so sánh công dụng: để luồng chính xử lý
    if re.search(r" (?:vai|may|nhieu) (?:hop|hu|loc|khay|goi|tui|chen) ", n) and _has(n, "dat", "mua", "lay", "chot"):
        return None  # "đặt vài hộp": số lượng mơ hồ, để luồng đặt hàng hỏi lại số lượng
    n = _strip_comparison(n)
    chat = _match_open_followup(n, catalog, ctx, allow_bare_format)
    if chat is not None:
        return chat
    # "bn 1 hộp v": hỏi giá một hộp, không phải đặt 1 hộp
    ask_price = _has(n, "gia", "bao nhieu", "bn", "nhieu", "nhiu", "bnhieu")
    if ask_price and not any(c in n for c in _ORDER_CUES):
        n = re.sub(r" (?:1|mot) (?=(?:hop|loc|khay|goi|tui|chen|hu) )", " ", n)
        raw = n.strip()
    raw_no_70ml = re.sub(r"\b70\s*ml\b", "", raw).strip()
    if re.search(r"\d", raw_no_70ml) and not re.fullmatch(r"[^\d]*\b\d chen\b[^\d]*", raw) and not has_6hu and not _PACK_RE.search(n):
        return None  # có số lượng/giá: để luồng đặt hàng/ngân sách xử lý
    topic = ctx.get("topic_line")
    recent_codes = [c for c in (ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])]
    if recent_codes and (topic not in LINES or not set(recent_codes) & set(LINES[topic][1])):
        # Chưa có chủ đề (hoặc đã đổi dòng ở lượt khác): suy ra từ sản phẩm vừa xem
        topic = next((k for k, (_, cs) in LINES.items() if set(recent_codes) <= set(cs)), None)
    named = _detect_line(n, topic)
    line = named or topic
    if not line or line not in LINES:
        return None
    found["line"] = line

    # Chủ đề cũ chỉ dùng khi sản phẩm đang xem vẫn thuộc dòng đó
    if not named:
        recent = list(ctx.get("active_product_codes") or []) + list(ctx.get("last_product_codes") or [])
        if not set(recent) & set(LINES[line][1]):
            return None

    label, codes = LINES[line]
    prods = _stocked(catalog, codes)
    if line == "khanest" and _has(n, "cho be", "tre em", "em be"):  # "yến trẻ em KhaNest": chỉ dòng trẻ em của hãng
        prods = [p for p in prods if "tre em" in normalize_vn(str(p.get("product_name") or ""))] or prods
        label = "yến trẻ em KhaNest"
    if not prods:
        return None

    # 0) Câu hỏi nối tiếp theo đúng dòng đang xem
    # 43. "loại 6 hũ á" (yến đường phèn)
    if line == "duong_phen" and has_6hu:
        kn_l6 = _price(catalog, "KN-YDP70L6")
        dt_c6 = _price(catalog, "DT-YDP70C")
        dt_l6 = _price(catalog, "DT-YDP70L6")
        kn_hq = _price(catalog, "KN-YDP70HQ")
        dt_hq = _price(catalog, "DT-YDP70HQ")
        return CuratedAnswer(
            "line_duong_phen_6hu",
            "Dạ đường phèn loại 6 hũ có:\n"
            f"- Lốc KhaNest: {kn_l6}\n"
            f"- Khay DTNest: {dt_c6}\n"
            f"- Lốc DTNest: {dt_l6}\n"
            f"- Hộp quà: {kn_hq} hoặc {dt_hq}\n"
            "Anh/chị lấy loại nào ạ?",
            product_codes=["KN-YDP70L6", "DT-YDP70C", "DT-YDP70L6"],
        )

    # 51. "hop qua mau gi v shop"
    if _has(n, "mau gi", "hop mau", "hop qua mau"):
        if line == "dong_trung":
            p = catalog.get_by_code("DT-YDT70HQ")
            if p:
                return CuratedAnswer(
                    "line_gift_color",
                    f"Dạ hộp quà đông trùng màu xanh hoàng gia, nhìn rất sang, giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị mua biếu ai ạ?",
                    product_codes=["DT-YDT70HQ"],
                )
        if line == "tu_vi":
            p = catalog.get_by_code("DT-YTV70HQ")
            if p:
                return CuratedAnswer(
                    "line_gift_color",
                    f"Dạ hộp quà tứ vị màu cam sang trọng, giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị mua biếu ai ạ?",
                    product_codes=["DT-YTV70HQ"],
                )
        if line in ("khanest", "duong_phen"):
            p = catalog.get_by_code("KN-YDP70HQ")
            if p:
                return CuratedAnswer(
                    "line_gift_color",
                    f"Dạ hộp quà KhaNest đường phèn màu đỏ sang trọng, giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị mua biếu ai ạ?",
                    product_codes=["KN-YDP70HQ"],
                )

    # 62 & 63. "loại canxi á" / "loại kia thì sao?" (yến cho bé)
    if line == "kids":
        age_known = bool((ctx.get("known_needs") or {}).get("child_age"))
        if _has(n, "canxi") and not _has(n, "hop", "hop qua", "dtnest", "loc"):
            hu = catalog.get_by_code("KN-YKC70")
            loc = catalog.get_by_code("KN-YKC70L6")
            if hu and loc:
                return CuratedAnswer(
                    "line_kids_canxi",
                    f"Dạ yến KhaNest Canxi cho bé có thêm vitamin D3, hũ {fmt_vnd(hu['price_vnd'])}, "
                    f"lốc 6 hũ {fmt_vnd(loc['price_vnd'])} ạ. " + ("Anh/chị lấy hũ lẻ hay lốc ạ?" if age_known else "Bé nhà mình mấy tuổi rồi ạ?"),
                    product_codes=["KN-YKC70", "KN-YKC70L6"],
                )
        if _has(n, "loai kia", "taurine", "lysine") and (
            _has(n, "taurine", "lysine") or any(c.startswith("KN-YKC") for c in recent_codes)
        ):
            hu = catalog.get_by_code("KN-YKT70")
            loc = catalog.get_by_code("KN-YKT70L6")
            if hu and loc:
                return CuratedAnswer(
                    "line_kids_taurine",
                    f"Dạ loại Taurine + Lysine cũng {fmt_vnd(hu['price_vnd'])}/hũ, lốc 6 hũ {fmt_vnd(loc['price_vnd'])}, "
                    "vị đường phèn dịu nhẹ ạ. Anh/chị lấy loại này hay loại Canxi cho bé ạ?",
                    product_codes=["KN-YKT70", "KN-YKT70L6"],
                )

    # 75. "ăn sao?" (đang xem rong nho)
    if line in _SEA_LINES and _has(n, "an sao", "cach an", "ngam sao", "an nhu nao", "an nhu the nao"):
        return CuratedAnswer(
            "line_rong_nho_eat",
            "Dạ mình ngâm nước sạch 3–5 phút cho nở, rồi ngâm nước đá 2 phút cho giòn, "
            "vớt ra chấm sốt mè rang hoặc trộn salad. Chấm tới đâu ăn tới đó để rong không xẹp ạ.",
            product_codes=[p["product_code"] for p in _stocked(catalog, ["DT-RT100"])],
        )

    # 77. Hỏi vị cụ thể hoặc "mấy vị vậy shop?" (đang xem thạch)
    if line == "thach" and not order_like(n):
        stick_p, b500_p, b1000_p, soft_p = (
            _vnd(catalog, "TTRN"),
            _vnd(catalog, "TTRN500"),
            _vnd(catalog, "TTRN1000"),
            _vnd(catalog, "TM4V"),
        )
        if (_has(n, "tao xanh", "vi tao xanh") or (_has(n, "vi tao", "tao") and not _has(n, "tao do"))) and stick_p:
            specs = ", ".join(
                x for x in (
                    f"hộp 15 cây {stick_p}",
                    f"túi lưới 500g {b500_p}" if b500_p else "",
                    f"túi 1kg {b1000_p}" if b1000_p else "",
                ) if x
            )
            return CuratedAnswer(
                "line_thach_flavor_pick",
                f"Dạ vị táo xanh có trong dòng Thạch thanh rong nho Okinawa 3 vị (mix sẵn dâu, táo xanh, xoài): {specs} ạ. Anh/chị lấy hộp hay túi ạ?",
                product_codes=[p["product_code"] for p in _stocked(catalog, ["TTRN", "TTRN500", "TTRN1000"])],
            )
        if (_has(n, "vi cam") or (_has(n, "cam") and not _has(n, "mau cam", "hop cam", "cam on"))) and soft_p:
            return CuratedAnswer(
                "line_thach_flavor_pick",
                f"Dạ vị cam có trong Okinawa Thạch mềm rong nho 4 vị (hộp 12 gói mix sẵn dâu, cam, xoài, vải), giá {soft_p} ạ. Anh/chị lấy mấy hộp ạ?",
                product_codes=["TM4V"],
            )
        if (_has(n, "vi vai") or (_has(n, "vai") and not re.search(r" vai (?:hop|tui|goi|cay|thanh|loai|mon|san pham) ", n))) and soft_p:
            return CuratedAnswer(
                "line_thach_flavor_pick",
                f"Dạ vị vải có trong Okinawa Thạch mềm rong nho 4 vị (hộp 12 gói mix sẵn dâu, cam, xoài, vải), giá {soft_p} ạ. Anh/chị lấy mấy hộp ạ?",
                product_codes=["TM4V"],
            )
        if _has(n, "vi dau", "dau", "vi xoai", "xoai") and stick_p and soft_p:
            fl_lbl = "dâu và xoài" if (_has(n, "vi dau", "dau") and _has(n, "vi xoai", "xoai")) else ("dâu" if _has(n, "vi dau", "dau") else "xoài")
            return CuratedAnswer(
                "line_thach_flavor_pick",
                f"Dạ vị {fl_lbl} đều có sẵn trong cả 2 dòng thạch rong nho Okinawa (mix chung vị trong hộp/túi) ạ:\n"
                f"- Thạch thanh 3 vị (dâu, táo xanh, xoài): hộp 15 cây {stick_p}" + (f", túi 500g {b500_p}" if b500_p else "") + "\n"
                f"- Thạch mềm 4 vị (dâu, cam, xoài, vải): hộp 12 gói {soft_p}\n"
                "Anh/chị thích dạng thạch thanh hay thạch mềm ạ?",
                product_codes=["TTRN", "TM4V"],
            )
        if _has(n, "may vi", "vi gi", "nhung vi", "vi nao", "gom vi"):
            wants_stick = _has(n, "thanh", "3 vi", "15 cay", "15 thanh", "500g", "500gr", "1000g", "1000gr", "1kg", "tui luoi") or (
                recent_codes[:1] and recent_codes[0].startswith("TTRN") and not _has(n, "mem", "4 vi", "12 goi")
            )
            wants_soft = _has(n, "mem", "4 vi", "12 goi", "12 tui") or (
                recent_codes == ["TM4V"] and not _has(n, "thanh", "3 vi")
            )
            if wants_stick and not _has(n, "mem") and stick_p:
                return CuratedAnswer(
                    "line_thach_flavors",
                    f"Dạ thạch thanh rong nho gồm 3 vị: dâu, táo xanh và xoài, hộp 15 cây giá {stick_p} ạ. Anh/chị lấy mấy hộp ạ?",
                    product_codes=["TTRN"],
                )
            if wants_soft and soft_p:
                return CuratedAnswer(
                    "line_thach_flavors",
                    f"Dạ thạch mềm rong nho gồm 4 vị: dâu, cam, xoài và vải, hộp 12 gói giá {soft_p} ạ. Anh/chị lấy 1 hộp cho cả nhà thử nhé ạ?",
                    product_codes=["TM4V"],
                )
            if stick_p and soft_p:
                return CuratedAnswer(
                    "line_thach_flavors",
                    "Dạ thạch rong nho Okinawa có 2 dòng mix sẵn vị trái cây ạ:\n"
                    f"- Thạch thanh 3 vị (dâu, táo xanh, xoài): hộp 15 cây {stick_p}"
                    + (f", túi 500g {b500_p}" if b500_p else "")
                    + (f", túi 1kg {b1000_p}" if b1000_p else "")
                    + "\n"
                    f"- Thạch mềm 4 vị (dâu, cam, xoài, vải): hộp 12 gói {soft_p}\n"
                    "Anh/chị muốn xem dạng thạch thanh hay thạch mềm ạ?",
                    product_codes=["TTRN", "TM4V"],
                )

    # 1) Chè yến: "Rong nho với ngũ vị hả?" -> xác nhận 2 vị chè, không đổ danh sách rong nho tách nước
    # Ngoại lệ: nếu khách chuyển hẳn sang hỏi dòng Rong nho ("Còn rong nho thì sao?", "Rong nho có loại nào?") thì nhường dòng rong nho.
    is_switch_to_rong_nho = (
        "rong nho" in n
        and not _has(n, "che", "ngu vi", "2 vi", "hai vi", "vi rong nho", "voi ngu vi")
        and bool(
            re.search(
                r"^(?:con|the|the con|a con|vay|vay con|hoi|doi sang)\b.*\brong nho\b"
                r"|\brong nho (?:thi sao|gia sao|bao nhieu|co (?:nhung |may )?loai nao|co may loai|co gi)\b",
                n,
            )
        )
    )
    if line == "che" and _has(n, "rong nho", "ngu vi") and _unit_cue(n) is None and not is_switch_to_rong_nho:
        chen = catalog.get_by_code("CYRN")
        hop2 = catalog.get_by_code("CYH2")
        reply = "Dạ đúng ạ, chè tổ yến DTNest có 2 vị: rong nho và ngũ vị"
        if chen:
            reply += f", chén lẻ {fmt_vnd(chen['price_vnd'])}"
        if hop2 and hop2.get("in_stock"):
            reply += f". Hộp 2 chén (1 rong nho, 1 ngũ vị): {fmt_vnd(hop2['price_vnd'])}"
        reply += " ạ."
        return CuratedAnswer("line_che_flavors", reply, product_codes=["CYRN", "CYNV"])

    # 2) Baby Joy: hỏi hộp 15 túi hoặc hỏi theo vị
    if line == "baby_joy":
        single_prods = [q for q in prods if q["product_code"] != "BJH15"]
        bj15 = catalog.get_by_code("BJH15")
        if _has(n, "15 tui", "hop 15", "mix", "5 vi", "nam vi") and bj15 and bj15.get("in_stock"):
            if any(c in n for c in _ORDER_CUES):
                return CuratedAnswer(
                    "line_baby_joy_15",
                    f"Dạ {_short(bj15)} giá {fmt_vnd(bj15['price_vnd'])}/hộp (mix đủ 5 vị dâu, xoài, vải, dưa lưới, việt quất) ạ. Anh/chị lấy mấy hộp để em lên đơn ạ?",
                    product_codes=["BJH15"],
                )
            return CuratedAnswer(
                "line_baby_joy_15",
                f"Dạ có {_short(bj15)}, giá {fmt_vnd(bj15['price_vnd'])}/hộp (gồm 5 vị: dâu, xoài, vải, dưa lưới, việt quất) ạ.",
                product_codes=["BJH15"],
            )
        flavor = next((code for key, code in _FLAVORS.items() if _has(n, key, "vi " + key)), None)
        if flavor:
            p = catalog.get_by_code(flavor)
            if p is None:
                return None
            if not p.get("in_stock"):
                others = ", ".join(_short(q).split("(")[-1].rstrip(")") for q in single_prods)
                return CuratedAnswer(
                    "line_baby_joy_flavor",
                    f"Dạ, {_short(p)} giá {fmt_vnd(p['price_vnd'])}/hộp, đang tạm hết hàng ạ. Hiện có các vị: {others}, cùng giá {fmt_vnd(single_prods[0]['price_vnd'])}/hộp ạ.",
                    product_codes=[q["product_code"] for q in single_prods[:3]],
                )
            if any(c in n for c in _ORDER_CUES):
                vi = _short(p).split("(")[-1].rstrip(")").replace("Vị", "vị")
                return CuratedAnswer(
                    "line_baby_joy_flavor",
                    f"Dạ Baby Joy {vi} {fmt_vnd(p['price_vnd'])}/hộp ạ. Anh/chị lấy mấy hộp để em lên đơn ạ?",
                    product_codes=[flavor],
                )
            return CuratedAnswer(
                "line_baby_joy_flavor",
                f"Dạ, có {_short(p)}, giá {fmt_vnd(p['price_vnd'])}/hộp ạ.",
                product_codes=[flavor],
            )
        if named and (_has(n, *_LIST_CUES) or _has(n, "khong", "ko", "hok", "k")):
            flavors = ", ".join(_short(q).split("(")[-1].rstrip(")").replace("Vị ", "") for q in single_prods)
            mix_tail = f", và hộp 15 túi mix 5 vị giá {fmt_vnd(bj15['price_vnd'])}/hộp" if bj15 and bj15.get("in_stock") else ""
            codes_out = [q["product_code"] for q in single_prods[:3]]
            if bj15 and bj15.get("in_stock") and _has(n, "loai nao", "nhung loai nao", "may loai", "co gi", "nhung gi"):
                codes_out = ["BJH15", *codes_out[:2]]
            return CuratedAnswer(
                "line_baby_joy_list",
                f"Dạ, nước trái cây yến sào rong nho Baby Joy có các vị lẻ: {flavors}, giá {fmt_vnd(single_prods[0]['price_vnd'])}/hộp{mix_tail} ạ.",
                product_codes=codes_out,
            )
        return None

    # Chè yến / Tứ vị hỏi vị ("có những vị nào", "gồm những vị gì"): để lớp câu mẫu xử lý
    if line == "che" and _has(n, "vi nao", "vi gi", "nhung vi", "may vi"):
        return None
    if line == "tu_vi" and _has(n, "vi gi", "nhung vi", "may vi", "gom"):
        return None

    if line == "duong_phen" and _has(n, "re nhat", "thap nhat"):
        return None  # lớp câu mẫu đã có câu trả lời loại rẻ nhất
    if line == "duong_phen" and not named and _has(n, "bieu", "tang"):
        return None  # đổi sang mục đích biếu: để luồng chính thu hẹp hộp quà

    # "hộp 12 gói thì sao", "hộp 15 cây": đúng một quy cách đóng gói
    pack = _PACK_RE.search(n)
    if pack and re.search(r" \d+ $", n[: pack.start() + 1]):
        return None  # "cho mình 1 hộp 12 gói" là đặt hàng: để luồng đơn ghi nhận
    if pack and not any(c in n for c in (" lay ", " dat ", " mua ", " chot ")):
        hit = [p for p in prods if f"{pack.group(1)} {pack.group(2)}" in normalize_vn(f"{p['unit']} {p['product_name']}")]
        if len(hit) == 1:
            p = hit[0]
            return CuratedAnswer(
                "line_pack",
                f"Dạ {_short(p)} giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị lấy mấy {_unit_word(p)} ạ?",
                product_codes=[p["product_code"]],
            )
        return None

    # "thế loại không đường thì sao?": trả lời đặc điểm, không tự cho là khách kiêng ngọt
    if line == "khong_duong" and named and _has(n, "thi sao", "the nao") and _unit_cue(n) is None:
        hu, hq = _vnd(catalog, "DT-YKD70"), _vnd(catalog, "DT-YKD70HQ")
        if hu and hq:
            return CuratedAnswer(
                "line_sugar_free_intro",
                f"Dạ yến không đường dùng đường ăn kiêng Isomalt, có 30% tổ yến ạ. Hũ {hu}, hộp quà 6 hũ {hq}. Anh/chị lấy hũ lẻ hay hộp quà ạ?",
                product_codes=["DT-YKD70", "DT-YKD70HQ"],
            )

    if line == "che" and _has(n, "hop 4 chen") and not order_like(n):
        return None  # "hộp 4 chén bao nhiêu", "Premium khác gì hộp 4 chén": để lớp câu mẫu trả lời đúng hộp

    # "yến đường phèn có mấy loại?": gộp theo hãng cho ngắn
    if line == "duong_phen" and named and _has(n, "may loai", "nhung loai nao", "loai nao") and not _has(n, "re", "nhat") and _unit_cue(n) is None:
        rows = []
        for brand, specs in (
            ("KhaNest", (("hũ", "KN-YDP70"), ("lốc 6 hũ", "KN-YDP70L6"), ("hộp quà", "KN-YDP70HQ"))),
            ("DTNest", (("hũ", "DT-YDP70"), ("khay 6 hũ", "DT-YDP70C"), ("lốc", "DT-YDP70L6"), ("hộp quà", "DT-YDP70HQ"))),
        ):
            have = [f"{w} {_vnd(catalog, c)}" for w, c in specs if _vnd(catalog, c)]
            if have:
                rows.append(f"- {brand}: {', '.join(have)}")
        if len(rows) == 2:
            return CuratedAnswer(
                "line_duong_phen_types",
                "Dạ yến đường phèn có 2 hãng:\n" + "\n".join(rows) + "\nAnh/chị mua nhà dùng hay đi biếu ạ?",
                product_codes=[p["product_code"] for p in prods],
            )

    unit = _unit_cue(n)
    if _has(n, *_LARGE_CUES) and unit and line in ("thach", "rong_nho", "okinawa_rong"):
        pool = [p for p in prods if _unit_norm(p).startswith(unit[0])]
        if len(pool) >= 2:
            p = max(pool, key=lambda q: q["price_vnd"])
            return CuratedAnswer(
                "line_large",
                f"Dạ {unit[1]} lớn là {_short(p)}, giá {fmt_vnd(p['price_vnd'])} ạ. Anh/chị lấy mấy {_unit_word(p)} để em lên đơn ạ?",
                product_codes=[p["product_code"]],
            )
    small = _has(n, *_SMALL_CUES)
    order = any(c in n for c in _ORDER_CUES)
    ref = any(c in n for c in _REF_CUES)

    # 3) "loại nhỏ thôi": mẫu nhỏ nhất trong các mẫu vừa xem của dòng này
    if small and line not in ("che",):
        pool = prods
        if unit:
            pool = [p for p in prods if _unit_norm(p).startswith(unit[0])] or prods
        recent = [c for c in (ctx.get("active_product_codes") or []) if c in codes]
        recent_pool = [p for p in pool if p["product_code"] in recent]
        if len(recent_pool) >= 2:
            pool = recent_pool
        if unit and unit[0] == "goi" and not any(_unit_norm(p).startswith("goi") for p in prods):
            return _missing_unit(label, unit[1], prods)
        p = min(pool, key=lambda q: q["price_vnd"])
        return CuratedAnswer(
            "line_small",
            f"Dạ, loại nhỏ nhất là {_short(p)}: {fmt_vnd(p['price_vnd'])} ạ. Anh/chị lấy mấy {_unit_word(p)} ạ?",
            product_codes=[p["product_code"]],
        )

    # Khách đang xem Sữa yến (Hũ 70ml vs Khay 4 hũ) và chọn gọn "loại 70ml" / "Sữa yến dành cho trẻ em 70ml"
    if (
        (line == "sua_yen" or (recent_codes and set(recent_codes) <= {"DT-STK70", "DT-STK70C4"}))
        and re.search(r"\b70\s*ml\b", n)
        and not _has(n, "khay", "4 hu", "500k", "ngan sach", "du ", "bao nhieu hu", "may hu", "thanh phan", "phan tram", "cach dung")
        and not re.search(r"\b\d{2,4}k\b", n)
    ):
        jar = catalog.get_by_code("DT-STK70")
        if jar and jar.get("in_stock"):
            return CuratedAnswer(
                "line_sua_yen_70ml",
                f"Dạ {_short(jar)} giá {fmt_vnd(jar['price_vnd'])}/hũ ạ. Anh/chị muốn lấy mấy hũ để em ghi đơn ạ?",
                product_codes=["DT-STK70"],
            )

    # 4) Hỏi/chọn quy cách: "Khay đi", "co hop 2 chen hok", "Lọc không đường thì sao?"
    if order and re.search(r"\d", raw):
        return None  # "lấy 2 chén": đã có số lượng, để luồng đặt hàng xử lý
    # Fail-closed: câu hỏi thuộc tính ("% tổ yến", "mấy hũ", "hàm lượng", "thành phần", "cách dùng", "bảo quản")
    # tuyệt đối không bắt nhầm chữ "hũ" thành báo giá hũ lẻ!
    asks_attr_fact = bool(
        "%" in message
        or _has(n, "may hu", "bao nhieu hu", "gom may", "phan tram", "ham luong", "ty le", "thanh phan", "cach dung", "bao quan", "han su dung", "calo", "kcal")
    )
    if asks_attr_fact:
        return None
    ask = order or _has(n, "co", "khong", "ko", "hok", "k", "hem", "thi sao", "sao", "nao", "may", "a", "chu", "chua") or ask_price
    if unit and named and not ask:
        return None
    if unit and not named and not allow_bare_format:
        return None  # "Thạch rong nho túi lưới": khách đang xem, để luồng chính giới thiệu
    if unit:
        prefix, ulabel = unit
        num = re.search(r" (\d+) (chen|hu|goi|tui|cay|thanh) ", n)
        if prefix == "hu" and num and num.group(2) == "hu" and num.group(1) in ("4", "6") and not _has(n, "hu le"):
            matches = [p for p in prods if f"{num.group(1)} hu" in _unit_norm(p)]
            ulabel = f"quy cách {num.group(1)} hũ"
        else:
            matches = [p for p in prods if _unit_norm(p).startswith(prefix)]
            if num and matches:
                exact = [p for p in matches if f"{num.group(1)} {num.group(2)}" in _unit_norm(p)]
                if exact:
                    matches = exact
        if ref:
            active = [c for c in (ctx.get("active_product_codes") or []) if c in {p["product_code"] for p in matches}]
            if active:
                matches = [p for p in matches if p["product_code"] == active[0]]
        if not matches:
            if line == "thach" and "thach" not in n and re.search(r"\b(?:menu|hop qua|qua bieu)\b", n):
                return None
            return _missing_unit(label, ulabel, prods)
        if len(matches) == 1:
            p = matches[0]
            if order:
                return CuratedAnswer(
                    "line_unit_order",
                    f"Dạ, {_short(p)} giá {fmt_vnd(p['price_vnd'])}. Anh/chị lấy mấy {_unit_word(p)} ạ?",
                    product_codes=[p["product_code"]],
                )
            return CuratedAnswer(
                "line_unit",
                f"Dạ, có {_short(p)}, giá {fmt_vnd(p['price_vnd'])} ạ.",
                product_codes=[p["product_code"]],
            )
        if not named and not order and not ask_price:
            return None  # nhiều mẫu, câu không nêu dòng: để luồng chính hỏi lại
        return CuratedAnswer(
            "line_unit",
            f"Dạ, {label} loại {ulabel} có:\n{_lines_text(matches[:5])}\nAnh/chị chọn mẫu nào ạ?",
            product_codes=[p["product_code"] for p in matches[:5]],
        )

    # 5) Nêu dòng + hỏi có những loại nào / có ... không
    if named and (_has(n, *_LIST_CUES) or (len(words) <= 9 and _has(n, "co") and _has(n, "khong", "ko", "hok", "k", "hem"))):
        if line in ("rong_nho", "okinawa_rong", "thach", "kids", "khanest") and not _has(n, *_LIST_CUES):
            return None  # "có rong nho không": để luồng chính giới thiệu kèm ưu đãi như cũ
        shown = prods[:7]
        if len(shown) == 1:
            p = shown[0]
            return CuratedAnswer("line_list", f"Dạ, có {_short(p)}, giá {fmt_vnd(p['price_vnd'])} ({p['unit']}) ạ.", product_codes=[p["product_code"]])
        return CuratedAnswer(
            "line_list",
            f"Dạ, {label} có:\n{_lines_text(shown)}\nAnh/chị muốn xem loại nào ạ?",
            product_codes=[p["product_code"] for p in shown[:5]],
        )
    return None


def _unit_word(p: dict[str, Any]) -> str:
    u = (p.get("unit") or "").split()
    if not u:
        return "phần"
    first = u[0].lower()
    if first == "hộp" and len(u) > 1 and u[1].lower() == "quà":
        return "hộp"
    return first


def _missing_unit(label: str, ulabel: str, prods: list[dict[str, Any]]) -> CuratedAnswer:
    have = ", ".join(f"{p['unit']} {fmt_vnd(p['price_vnd'])}" for p in prods[:4])
    return CuratedAnswer(
        "line_unit_missing",
        f"Dạ, {label} bên em chưa có loại {ulabel} ạ. Hiện có: {have}.",
        product_codes=[p["product_code"] for p in prods[:3]],
    )
