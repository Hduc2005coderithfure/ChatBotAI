"""Câu trả lời viết sẵn chỉ được dùng khi trả lời đủ mọi ý khách hỏi.

Lỗi gốc (chạy thật 25/12/2026, luồng 2): lớp câu viết sẵn bắt được một ý rồi trả lời luôn, ví dụ
khách hỏi "giá và ml sao" thì chỉ báo "mỗi hũ 70ml", hỏi "mỗi ngày dùng mấy hũ" thì báo giá,
hỏi "cất kệ đồ khô được không" thì nói về mở kiện khi giao. Thiếu ý thì nhường lớp sau trả lời.
"""
from __future__ import annotations

import re

from app.catalog_lookup import normalize_vn

# Các ý khách hỏi (trên câu đã bỏ dấu) và dấu hiệu câu trả lời đã đáp ý đó.
_ASKS: dict[str, re.Pattern[str]] = {
    "price": re.compile(r"\b(?:gia|bao nhieu tien|bn tien|nhieu tien|het bao nhieu|bao gia|tinh tien)\b"),
    "volume": re.compile(
        r"\b(?:may|bao nhieu) (?:ml|gam|gram|gr|g|ky|kg)\b|\bdung tich\b|\bml (?:sao|the nao|bao nhieu|hay)\b|\bkhoi luong\b"
        r"|\bnang bao nhieu\b|\bra (?:tam |khoang |duoc )?bao nhieu\b"
    ),
    "ingredients": re.compile(
        r"\bthanh phan\b|\bgom (?:nhung )?(?:gi|chat gi)\b|\bco (?:them )?(?:nhung )?chat gi\b|\blam tu\b|\bcot \w+ hay\b|\bnuoc ep\b|\bnguyen lieu\b"
    ),
    "dose": re.compile(
        r"\b(?:may|bao nhieu|chung nao|chung nay) hu (?:\w+ ){0,3}?(?:mot |trong |moi |1 )?ngay\b"
        r"|\b(?:mot|moi|trong|1) ngay (?:\w+ ){0,3}?(?:may|bao nhieu|chung nao) hu\b|\bdung (?:chung nao|bao nhieu|the nao|ra sao)\b"
        r"|\bcach dung\b|\blieu dung\b|\bham (?:nong|nhe|am|lai|qua|duoc)\b|\b(?:co the|duoc|nen) ham\b"  # "hàm lượng" cũng bỏ dấu thành "ham"
    ),
    "storage": re.compile(
        r"\bbao quan\b|\bde (?:ngoai|o ngoai|tu lanh|ngan mat|ke|nhiet do phong)\b|\bcat (?:giu|o|vao|ngay)\b|\bngan mat\b|\btu lanh\b"
        r"|\blam lanh\b|\bdoi (?:\w+ ){0,4}?vao ngan\b|\bduoi bao nhieu do\b|\bnhiet do\b|\bcach day\b|\bde (?:danh|hom sau)\b|\bke do kho\b"
    ),
    "expiry": re.compile(r"\bhan (?:su dung|dung|tinh)\b|\bhsd\b|\bdate\b|\bhet han\b|\b(?:de|giu|bao quan) (?:duoc )?bao lau\b|\bthoi gian bao quan\b"),
    "percent": re.compile(r"\bphan tram\b|\bty le\b|%"),
}
_COVERS: dict[str, re.Pattern[str]] = {
    "price": re.compile(r"\d[\d.]*\s?(?:đ|d|đồng|vnd|k)\b", re.IGNORECASE),
    "volume": re.compile(r"\d+\s?(?:ml|g|gr|gam|gram|kg|ký)\b", re.IGNORECASE),
    # chỉ tính từ không nằm trong tên món ("đông trùng", "đường phèn", "Canxi" có sẵn trong tên)
    "ingredients": re.compile(r"\b(?:thanh phan|gom|chiet xuat|cot|nuoc ep|isomalt|lysine|taurine|vitamin|dha|nuoc yen|duong kinh)\b"),
    "dose": re.compile(r"\b(?:ngay|uong|ham|am|lanh|buoi|sang|toi|chieu|truoc khi|sau khi|cach dung)\b"),
    "storage": re.compile(r"\b(?:bao quan|kho rao|thoang mat|ngan mat|tu lanh|lanh|nhiet do|do c|anh nang|day kin|dong kin)\b"),
    "expiry": re.compile(
        r"\d+\s?(?:-|đến|den)?\s?\d*\s?(?:tháng|thang|năm|nam|ngày|ngay|giờ|gio)\b|\b(?:het|dung) trong (?:ngay|buoi|bua)\b|\bdung ngay\b|\bngay sau khi mo\b",
        re.IGNORECASE,
    ),
    "percent": re.compile(r"%|\bty le\b|\bphan tram\b"),
}
# Chỉ kiểm các câu trả lời thông tin món/chính sách (giá, quy cách, thành phần, bảo quản). Câu so sánh hãng, ngoài phạm vi,
# sự cố, khiếu nại, chuyển nhân viên, khuyến mãi (luồng 5, 6 và các quy tắc riêng) không kiểm ở đây.
_CHECK_RULE = re.compile(
    r"^(?:product_|plain$|talk_(?:price|pack_|lines_price|line_list|which|quote_all)|pick_|policy_|line_|followup_|price_|storage_|fact$"
    r"|multi_intent$|dong_trung$|che_yen$|thach$|rong_nho_|list_by_pack$|cheapest_line$|small_jar_try$)"
)
_SKIP_STATES = {"CONSULT_SUGGEST_HANDOFF", "CONSULT_MISSING_FIELD", "CONSULT_MEDICAL_DISCLAIMER", "HANDOFF_SAVED", "BROWSE_PAUSED"}
_PACK = r"(?:hu|hop|loc|khay|chen|goi|tui|tho)"
_COUNTED = re.compile(r"\b(?:\d{1,3}|mot|hai|ba|bon|nam|sau|tam|muoi|dung|cung) " + _PACK + r"\b")


def asked_aspects(message: str) -> set[str]:
    """Các ý khách hỏi trong câu (giá, dung tích, thành phần, cách dùng, bảo quản, hạn dùng, %)."""
    n = normalize_vn(message or "")
    found = {k for k, rx in _ASKS.items() if rx.search(n)}
    # "Sao giá cao hơn ngoài chợ, có bớt không": chê đắt / trả giá, không phải hỏi giá niêm yết
    if "price" in found and re.search(r"\bgia (?:\w+ ){0,5}?(?:cao|dat|mac|chenh)\b|\b(?:bot|tra gia|giam them|bot them|giam gia)\b", n) and not re.search(
        r"\bgia (?:\w+ ){0,3}?(?:bao nhieu|bn|sao|the nao|nhieu)\b|\bbao nhieu tien\b", n
    ):
        found.discard("price")
    return found


def _price_formats_asked(message: str) -> int:
    """Số quy cách được hỏi giá cùng lúc ("khay … với lốc …", "lốc với hộp"); "6 hũ" là số hũ trong hộp, không tính."""
    n = _COUNTED.sub(" ", normalize_vn(message or ""))
    if re.search(r"\btheo " + _PACK + r" hay (?:theo )?", n):
        return 1  # "tính theo hộp hay theo gói lẻ": hỏi đơn vị tính, một giá
    kinds = set(re.findall(r"\b" + _PACK + r"\b", n))
    joined = re.search(r"\b" + _PACK + r"\b.*\b(?:voi|va|lan|hay|hoac|cung)\b.*\b" + _PACK + r"\b", n)
    return len(kinds) if joined else min(len(kinds), 1)


def missing_aspects(message: str, reply: str) -> set[str]:
    """Ý khách hỏi mà câu trả lời chưa đáp."""
    reply_n = normalize_vn(reply or "")
    gaps = {k for k in asked_aspects(message) if not (_COVERS[k].search(reply or "") or _COVERS[k].search(reply_n))}
    if "price" in asked_aspects(message) and "price" not in gaps:
        prices = set(re.findall(r"\d{1,3}(?:\.\d{3})+\s?đ", reply or ""))
        if len(prices) < min(_price_formats_asked(message), 2):
            gaps.add("price")
    return gaps


def curated_covers_question(message: str, reply: str, rule: str = "", business_state: str = "") -> bool:
    """True nếu câu trả lời viết sẵn đáp đủ các ý khách hỏi (hoặc là loại câu không kiểm ở đây)."""
    if not _CHECK_RULE.search(rule or "") or business_state in _SKIP_STATES:
        return True
    return not missing_aspects(message, reply)


def is_product_info_rule(rule: str, business_state: str = "") -> bool:
    """Câu trả lời thông tin món/chính sách (không phải sự cố, chuyển nhân viên, ngoài phạm vi): nói về món nào thì kèm ảnh món đó."""
    return bool(_CHECK_RULE.search(rule or "") or re.match(r"talk_", rule or "")) and business_state not in _SKIP_STATES
