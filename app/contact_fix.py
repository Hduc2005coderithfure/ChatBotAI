"""Khách báo nhập sai / muốn nhập lại SĐT, địa chỉ, tên; và địa chỉ quá sơ sài để giao."""

from __future__ import annotations

import re

from app.catalog_lookup import find_place, normalize_vn
from app.followup_answers import _ADDR_PLACE_RE, clean_address

FIELD_LABELS = {
    "customer_name": "họ tên người nhận",
    "customer_phone": "số điện thoại",
    "shipping_address": "địa chỉ nhận hàng",
}
FULLER_ADDRESS_ASK = "số nhà, tên đường và tỉnh/thành để giao hàng"

_FIELD_RES = (
    ("customer_name", r"\b(?:ho ten|ten (?:nguoi nhan|nhan hang|cua (?:anh|chi|em|minh))|ten (?=(?:anh |chi |em |minh |a |c )?(?:nhap|ghi|go|viet) ))"),
    ("customer_phone", r"\b(?:so dien thoai|so dt|sdt|dien thoai|dt)\b"),
    ("shipping_address", r"\b(?:dia chi|dc|noi nhan|cho giao|cho nhan)\b"),
)
_BOTH_RE = re.compile(r"\b(?:thong tin (?:nhan hang|giao hang|nguoi nhan|lien he))\b")
_WRONG = r"(?:nhap|ghi|go|gui|dien|viet|dua|bam|cho) (?:bi )?(?:sai|nham|lon|sao|lai|thieu)|(?:bi )?(?:sai|nham) (?:roi|mat|het)|sai$|nham$|(?:sai|nham|lon)(?: mat| het| cai| ca)? (?:dia chi|dc|so dien thoai|so dt|sdt|dien thoai|dt|ho ten|ten|thong tin)\b"
_AGAIN = r"(?:muon|can|cho|de|xin)(?: \w+){0,3} (?:nhap|sua|doi|ghi|gui|thay|cap nhat)(?: lai)?|(?:nhap|sua|doi|ghi|gui|dien|cap nhat) lai"
_REENTER_RE = re.compile(rf"\b(?:{_WRONG}|{_AGAIN})")
# "shop giao nhầm địa chỉ": lỗi của bên giao -> để luồng khiếu nại xử lý
_SHOP_FAULT_RE = re.compile(r"(?<!thong tin )(?<!dia chi )\b(?:giao|ship|phat)(?: hang| don)? (?:bi )?(?:nham|sai|lon)\b|\b(?:shop|ben (?:em|ban|shop))(?: \w+)? (?:gui|ghi) (?:nham|sai|lon)\b")


_POLITE = r"(?:lai|giup|gium|dum|ho|cho|anh|chi|em|minh|toi|tui|a|c|cai|cua|di|nhe|nha|nhen|nghen|voi|shop|oi|da|duoc|khong|nhan|giao|hang|don|nay|muon|can|la|thong tin)"
# "Đổi địa chỉ cho anh": cả tin chỉ xin đổi, chưa có nơi mới
_CHANGE_ONLY_RE = re.compile(rf"(?:{_POLITE} )*(?:doi|sua|thay|cap nhat)(?: {_POLITE})* (?:dia chi|dc|so dien thoai|so dt|sdt|dien thoai|ho ten|ten nguoi nhan|noi nhan|cho giao|cho nhan)(?: (?:va|dia chi|so dien thoai|sdt|{_POLITE}))*")


def fields_to_reenter(message: str) -> list[str]:
    """Các ô khách muốn nhập lại mà CHƯA kèm giá trị mới. Có giá trị mới thì để luồng ghi đơn xử lý."""
    norm = normalize_vn(message)
    if not norm or len(norm.split()) > 22 or _SHOP_FAULT_RE.search(norm):
        return []
    if not wants_change(message) and not _REENTER_RE.search(norm):
        return []
    fields = [key for key, pattern in _FIELD_RES if re.search(pattern, norm)]
    if _BOTH_RE.search(norm):
        fields = list(FIELD_LABELS)
    if not fields or re.search(r"\d", norm):
        return []
    if "shipping_address" in fields:
        # "đổi địa chỉ sang Vĩnh Hải, Nha Trang": đã có nơi mới
        tail = re.split(r"địa chỉ|dia chi", message.lower())[-1]
        if re.search(r"(?:sang|thành|thanh|là|la|về|ve|qua|:)\s+\S", tail) or (
            _ADDR_PLACE_RE.search(normalize_vn(tail)) and not _REENTER_RE.search(normalize_vn(tail))
        ):
            return []
    if "customer_name" in fields and re.search(r"(?:thành|thanh|sang|là|:)\s+\S", message.lower()):
        return []
    if re.search(r"\b(?:hop|hu|loc|khay|tui|goi|chen|yen|rong nho|thach)\b", norm):
        return []  # kèm đổi món: để lớp sửa giỏ đọc
    return fields


def wants_change(message: str) -> bool:
    return "?" not in message and bool(_CHANGE_ONLY_RE.fullmatch(normalize_vn(message).strip(" .,!")))


def reenter_reply(fields: list[str], *, changing: bool = False) -> str:
    if changing:
        short = {"customer_name": "tên người nhận", "customer_phone": "số điện thoại", "shipping_address": "địa chỉ"}
        return f"Dạ được ạ. Anh/chị gửi giúp em {' và '.join(short[f] for f in fields)} mới nhé."
    labels = [FIELD_LABELS[f] for f in fields]
    joined = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " và " + labels[-1]
    return f"Dạ được ạ. Anh/chị gửi lại giúp em {joined} đúng nhé."


def address_line(message: str) -> str | None:
    """Tin nhiều dòng có dòng ghi rõ "địa chỉ ...": lấy đúng dòng đó."""
    lines = [x.strip() for x in (message or "").splitlines() if x.strip()]
    for line in lines if len(lines) > 1 else []:
        found = re.match(r"(?:địa chỉ|dia chi|đ/c)\s*(?:là|:)?\s+([^?]+)$", line, re.IGNORECASE)
        if found and not fields_to_reenter(line):
            return found[1].strip()
    return None


def is_vague_address(address: str | None) -> bool:
    """"Nih Thân": không số nhà, không tên phường/tỉnh nào -> chưa giao được."""
    addr = (address or "").strip()
    if not addr or re.search(r"\d", addr) or "," in addr:
        return False
    norm = normalize_vn(addr)
    return len(norm.split()) <= 4 and not _ADDR_PLACE_RE.search(norm)


def is_area_only(address: str | None) -> bool:
    """Mới có một tên tỉnh/huyện/xã ("đà lạt", "xã Ninh Thọ"): vẫn ghi vào đơn nhưng xin thêm số nhà, tên đường một lần."""
    return bool(address) and not re.search(r"\d", str(address)) and bool(find_place(str(address)))


def unknown_ward(address: str | None) -> tuple[str, str] | None:
    """"phường Vĩnh Hải, Hà Nội": khách ghi rõ phường/xã mà tỉnh đó không có -> ("phường Vĩnh Hải", "Hà Nội"). Nhận cả tên trước và sau sáp nhập."""
    parts = [x.strip() for x in re.split(r"[,;\n]| - ", address or "") if x.strip()]
    province = next((hits[0] for x in reversed(parts) if (hits := [p for p in find_place(x) if p.level == "tinh"])), None)
    ward = next((m[0].strip() for x in parts if (m := re.search(r"(?:phường|xã|thị trấn|đặc khu)\s+[^\W\d_][^\d]*$", x, re.IGNORECASE))), None)
    if province is None or ward is None or len(ward.split()) > 6:
        return None
    return None if any(p.province == province.province for p in find_place(ward) if p.level != "tinh") else (ward, province.name)


def join_vague_address(old: str | None, new: str) -> str:
    """Bot vừa xin thêm chi tiết: ghép "12 Trần Phú" với nơi khách đã gửi trước đó."""
    if not old or not re.search(r"\d", new) or _ADDR_PLACE_RE.search(normalize_vn(new)):
        return new
    if normalize_vn(old) in normalize_vn(new):
        return new
    return clean_address(f"{new}, {old}") or new
