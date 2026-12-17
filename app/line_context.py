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
    r")\s*[,.!:;~\-]+\s*",
    re.IGNORECASE,
)


def strip_leading_greeting(message: str) -> str:
    """'Chào shop, sữa yến cho bé có loại nào?' -> 'sữa yến cho bé có loại nào?'.

    Chỉ bỏ khi lời chào có dấu câu ngăn cách và phần còn lại có ít nhất 3 từ.
    """
    if not message:
        return message
    m = _GREETING_PREFIX_RE.match(message)
    if not m:
        return message
    rest = message[m.end():].strip()
    if len(rest.split()) < 3:
        return message
    return rest


# ==================== DÒNG SẢN PHẨM ====================

LINES: dict[str, tuple[str, list[str]]] = {
    "sua_yen": ("sữa yến cho bé", ["DT-STK70", "DT-STK70C4"]),
    "baby_joy": ("nước trái cây yến sào rong nho Baby Joy", ["BJVD", "BJVDL", "BJVX", "BJVV", "BJVVQ"]),
    "che": ("chè tổ yến DTNest", ["CYRN", "CYNV", "CYH2", "CYH4", "HCYTT"]),
    "thach": ("thạch rong nho", ["TTRN500", "TTRN", "TTRN1000", "TM4V"]),
    "khong_duong": ("yến chưng không đường", ["DT-YKD70", "DT-YKD70HQ"]),
    "tu_vi": ("yến chưng tứ vị", ["DT-YTV70", "DT-YTV70L6", "DT-YTV70HQ"]),
    "dong_trung": ("yến đông trùng hạ thảo", ["DT-YDT70", "DT-YDT70L6", "DT-YDT70HQ"]),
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


def _unit_norm(p: dict[str, Any]) -> str:
    return normalize_vn(p.get("unit") or "")


def _detect_line(n: str, topic: str | None) -> str | None:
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
    if _has(n, "khasea") or (_has(n, "khanh hoa") and (_has(n, "rong nho", "rong") or topic in _SEA_LINES)):
        return "khasea"
    if _has(n, "rong nho"):
        if topic == "che" and not _has(n, "tach nuoc", "goi", "zip", "okinawa", "khasea", "an voi", "tron"):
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


def match_line_context(
    message: str, catalog: Any, ctx: dict[str, Any], allow_bare_format: bool = True
) -> CuratedAnswer | None:
    """Trả lời câu hỏi/gõ cụt theo dòng sản phẩm đang hỏi; ghi ctx["topic_line"] khi đã trả lời."""
    found: dict[str, str] = {}
    ans = _match(message, catalog, ctx, found, allow_bare_format)
    if ans is not None and found.get("line"):
        ctx["topic_line"] = found["line"]
    return ans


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
    if not words or len(words) > 12 or re.search(r"\d{5,}", n):
        return None
    raw = normalize_vn(message)
    if re.search(r"\d", raw) and not re.fullmatch(r"[^\d]*\b\d chen\b[^\d]*", raw):
        return None  # có số lượng/giá: để luồng đặt hàng/ngân sách xử lý
    if _has(n, "nua", "nua hop", "tach le", "ban le", "bo nhat", "tot nhat"):
        return None  # nửa hộp / so sánh công dụng: để luồng chính xử lý
    n = _strip_comparison(n)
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
    if not prods:
        return None

    # 1) Chè yến: "Rong nho với ngũ vị hả?" -> xác nhận 2 vị chè, không đổ danh sách rong nho tách nước
    if line == "che" and _has(n, "rong nho", "ngu vi") and _unit_cue(n) is None:
        chen = catalog.get_by_code("CYRN")
        hop2 = catalog.get_by_code("CYH2")
        reply = "Dạ đúng ạ, chè tổ yến DTNest có 2 vị: rong nho và ngũ vị"
        if chen:
            reply += f", chén lẻ {fmt_vnd(chen['price_vnd'])}"
        if hop2 and hop2.get("in_stock"):
            reply += f". Hộp 2 chén (1 rong nho, 1 ngũ vị): {fmt_vnd(hop2['price_vnd'])}"
        reply += " ạ."
        return CuratedAnswer("line_che_flavors", reply, product_codes=["CYRN", "CYNV"])

    # 2) Baby Joy: hỏi theo vị
    if line == "baby_joy":
        flavor = next((code for key, code in _FLAVORS.items() if _has(n, key, "vi " + key)), None)
        if flavor:
            p = catalog.get_by_code(flavor)
            if p is None:
                return None
            if not p.get("in_stock"):
                others = ", ".join(_short(q).split("(")[-1].rstrip(")") for q in prods)
                return CuratedAnswer(
                    "line_baby_joy_flavor",
                    f"Dạ, {_short(p)} tạm hết hàng ạ. Hiện có các vị: {others}, cùng giá {fmt_vnd(prods[0]['price_vnd'])}/hộp ạ.",
                    product_codes=[q["product_code"] for q in prods[:3]],
                )
            return CuratedAnswer(
                "line_baby_joy_flavor",
                f"Dạ, có {_short(p)}, giá {fmt_vnd(p['price_vnd'])}/hộp ạ.",
                product_codes=[flavor],
            )
        if named and (_has(n, *_LIST_CUES) or _has(n, "khong", "ko", "hok", "k")):
            flavors = ", ".join(_short(q).split("(")[-1].rstrip(")").replace("Vị ", "") for q in prods)
            return CuratedAnswer(
                "line_baby_joy_list",
                f"Dạ, nước trái cây yến sào rong nho Baby Joy có các vị: {flavors}, giá {fmt_vnd(prods[0]['price_vnd'])}/hộp ạ.",
                product_codes=[q["product_code"] for q in prods[:3]],
            )
        return None

    # Chè yến hỏi vị ("có những vị nào", "Premium có vị gì"): để câu trả lời chè yến sẵn có xử lý
    if line == "che" and _has(n, "vi nao", "vi gi", "nhung vi", "may vi"):
        return None

    unit = _unit_cue(n)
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

    # 4) Hỏi/chọn quy cách: "Khay đi", "co hop 2 chen hok", "Lọc không đường thì sao?"
    if order and re.search(r"\d", raw):
        return None  # "lấy 2 chén": đã có số lượng, để luồng đặt hàng xử lý
    ask = order or _has(n, "co", "khong", "ko", "hok", "k", "hem", "thi sao", "sao", "nao", "may", "a", "chu", "chua")
    if unit and named and not ask:
        return None
    if unit and not named and not allow_bare_format:
        return None  # "Thạch rong nho túi lưới": khách đang xem, để luồng chính giới thiệu
    if unit:
        prefix, ulabel = unit
        matches = [p for p in prods if _unit_norm(p).startswith(prefix)]
        num = re.search(r" (\d+) (chen|hu|goi) ", n)
        if num and matches:
            exact = [p for p in matches if f"{num.group(1)} {num.group(2)}" in _unit_norm(p)]
            if exact:
                matches = exact
        if ref:
            active = [c for c in (ctx.get("active_product_codes") or []) if c in {p["product_code"] for p in matches}]
            if active:
                matches = [p for p in matches if p["product_code"] == active[0]]
        if not matches:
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
        if not named and not order:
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
