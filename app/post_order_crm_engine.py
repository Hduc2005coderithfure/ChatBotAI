"""
Engine Quản lý Hồ sơ Khách hàng Đa kênh (CRM) & Xử lý 9 Tình huống Hậu Chốt Đơn Thông Minh:
1. Nhận diện khách quen qua Facebook PSID, Cookie Web bền vững (web_visitor_hash) hoặc SĐT 10 số.
2. Luồng xác nhận thông tin tự nhiên khi khách quen lên đơn mới: "Đây có phải là thông tin của anh/chị không ạ?"
   (Hỗ trợ Đúng / Không phải / Chỉ sửa 1 mục).
3. Xử lý 8 tình huống chỉnh sửa/hủy đơn đã chốt khi chưa xuất kho (NEW / CONFIRMED) + tách đơn mới khi mua thêm:
   - Chốt chặn 1: Phân biệt Câu hỏi thăm dò vs. Lệnh chốt.
   - Chốt chặn 2: Phát hiện đổi địa chỉ lệch vùng ship / mất Freeship để nâng lên xác nhận 1 bước.
   - Chốt chặn 3: Chống đoán mò khi khách có >= 2 đơn chưa xuất kho (Disambiguation) & Atomic State Guard khóa kho.
   - Chốt chặn 4: Hoàn tác 1 chạm (Undo) + Nhật ký thay đổi (Audit Log Cũ -> Mới) + Đồng bộ 3 lớp chịu lỗi.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.catalog_lookup import (
    CatalogStore,
    extract_shipping_location_info,
    normalize_messenger_slang,
    normalize_vn,
)
from app.promotions_engine import (
    evaluate_cart_promotions,
    evaluate_promotion_status,
    extract_voucher_action_from_message,
)
from app.storage import UNSHIPPED_EDITABLE_ORDER_STATUSES, now_iso_vn

ORDER_ID_EXTRACT_RE = re.compile(r"\b(DT-\d{8}-[A-Z0-9]{4,8})\b", re.IGNORECASE)
VALID_PHONE_10_RE = re.compile(r"(?<!\d)(0\d{9})(?!\d)")
_PHONE_84_RE = re.compile(r"(?<![\d+])\+?84(\d{9})(?!\d)")


def find_valid_phone(message: str) -> str | None:
    """SĐT bắt đầu bằng 0 hoặc 84/+84; luôn trả dạng 10 số bắt đầu bằng 0."""
    m = VALID_PHONE_10_RE.search(message or "")
    if m:
        return m.group(1)
    m84 = _PHONE_84_RE.search(message or "")
    return "0" + m84.group(1) if m84 else None

OFFICIAL_BANK_TRANSFER_INFO = (
    "Ngân hàng Vietcombank CN Khánh Hòa – STK: 56766666678 – Chủ TK: Công ty Cổ phần DT Food"
)

# Dấu hiệu câu hỏi thăm dò / điều kiện (KHÔNG tự ý sửa đơn ngay mà giải đáp + hỏi xác nhận)
_PROBE_QUESTION_RE = re.compile(
    r"\b(?:"
    r"co duoc khong|duoc khong|co sao khong|co mat phi|mat them tien|them bao nhieu|bu bao nhieu"
    r"|co tinh phi|tinh phi sao|phi bao nhieu|giam duoc bao nhieu|co ap duoc|ap duoc khong"
    r"|neu doi|neu huy|neu hen|thi sao|thi may gio|co kip khong|co ho tro"
    r")\b"
)

_PROFILE_CONFIRM_YES_RE = re.compile(
    r"^(?:da\s+)?(?:dung(?:\s+roi|\s+thong\s+tin(?:\s+cua\s+(?:minh|anh|chi|em))?)?|phai(?:\s+roi)?|chinh\s+xac|chuan(?:\s+roi)?|ok(?:\s+dung|\s+em)?|vang(?:\s+dung)?|oke)(?:\s+a|\s+nhe|\s+nha|\s+shop)?$"
)

_PROFILE_DECLINE_ALL_RE = re.compile(
    r"\b(?:khong phai|ko phai|sai thong tin|khong phai thong tin cua|nguoi khac|nhap moi tu dau|xoa thong tin cu)\b"
)

_UNDO_TRIGGER_RE = re.compile(
    r"\b(?:hoan tac(?: lai(?: nhu cu)?)?|quay lai nhu cu|tra ve nhu cu|undo)\b"
)

_POST_CONFIRM_YES_RE = re.compile(
    r"\b(?:xac nhan cap nhat|xac nhan huy don|xac nhan doi|dong y sua|dong y huy|ok sua luon|ok huy luon|ok cap nhat|dung roi sua giup|xac nhan sua)\b"
)
# "đúng rồi hủy giúp mình", "ừ hủy đi", "ok đổi luôn": đáp lại câu bot vừa hỏi xác nhận
_POST_CONFIRM_YES_LOOSE_RE = re.compile(
    r"^(?:(?:da|vang|u|uh|um|ok|oke|okay|dung|dung roi|chinh xac|chac|chac chan|chac roi|co|duoc|dong y|xac nhan|vay|roi|ua|a)(?: |$))+(?:(?:huy|sua|doi|cap nhat|lam) )?(?:(?:ca|nguyen|toan bo|don|dia chi|luon|di|giup|gium|nhe|nha|minh|em|a|ak|shop|cho|anh|chi) ?)*$"
    r"|^(?:huy|sua|doi|cap nhat) (?:(?:ca|nguyen|toan bo) )?(?:don )?(?:luon|di|giup|gium|nhe|nha)(?: \w+){0,3}$"
)
# Bot vừa hỏi "đổi đơn cũ hay đặt thêm đơn mới": khách chọn đơn mới / chọn sửa đơn cũ
REORDER_NEW_CHOICE_RE = re.compile(
    r"\b(?:don moi|dat (?:them|moi|rieng)(?: don)?|them (?:1 |mot )?don|tao (?:1 |mot )?don(?: moi)?|don (?:khac|rieng|nua)|mua them|len don moi|dat lan nua)\b"
)
_REORDER_MODIFY_CHOICE_RE = re.compile(
    r"\b(?:doi|sua|cap nhat|gop)(?: (?:lai|vao|luon))? (?:don|vao don)\b|\bdon (?:cu|nay|do|truoc|kia|vua (?:dat|chot))\b|\bdoi don\b"
)
_POST_CONFIRM_NEG_RE = re.compile(r"\b(?:khong|ko|chua|khoan|dung huy|thoi|giu)\b")
_POST_CONFIRM_NO_RE = re.compile(
    r"\b(?:giu nguyen don|giu lai don|giu dia chi cu|thoi khong sua|thoi khong huy|khong huy nua|khong doi nua|huy thao tac)\b"
)

# Tình huống 9: Mua thêm sản phẩm mới -> Luôn tách ra tạo Đơn nháp mới độc lập
_BUY_MORE_NEW_ORDER_RE = re.compile(
    r"\b(?:mua them|lay them|dat them|order them|cho (?:minh|anh|chi|em) them \d+|lay cho (?:minh|anh|chi|em) them)\b"
)

# 8 Nhóm ý định tác động lên đơn vừa chốt
_CANCEL_CONFIRMED_RE = re.compile(
    r"\b(?:huy (?:(?:ca|nguyen|toan bo) )?don|cho (?:minh|anh|chi|em) huy|khong lay don(?: nay| vua chot| vua dat)? nua|bo don vua dat|huy giup (?:minh|anh|chi|em) (?:(?:ca|nguyen|toan bo) )?don)\b"
)

_DELIVERY_SCHEDULE_RE = re.compile(
    r"\b(?:hen giao|hen ngay giao|hoan giao|lui ngay giao|doi ngay giao|tuan sau(?: hay)? giao|thu (?:hai|ba|tu|nam|sau|bay|\d)(?: tuan sau)?(?: hay)? giao|chu nhat(?: hay)? giao|ngay mai(?: hay)? giao|qua le(?: hay)? giao|chieu mai giao|sang mai giao)\b"
)

_DELIVERY_NOTE_RE = re.compile(
    r"\b(?:ghi chu(?: giao hang| them| don)?|dan shipper|nhan shipper|giao gio hanh chinh|gio hanh chinh|ngoai gio hanh chinh|goi truoc khi giao|alo truoc khi giao|giao buoi sang|giao buoi chieu|giao buoi toi|de o le tan|gui le tan|gui bao ve|de o bao ve|khong bam chuong|dung bam chuong)\b"
)

_COMPLAINS_TEXT_RE = re.compile(r"\b(?:doc roi|roi (?:ca )?mat|kho doc|kho hieu|dai (?:dong|qua)|ruom ra|nhieu chu)\b")

_SWITCH_TO_BANK_RE = re.compile(
    r"\b(?:doi sang chuyen khoan|chuyen sang chuyen khoan|doi thanh chuyen khoan|thanh toan chuyen khoan|tra chuyen khoan|muon chuyen khoan|doi hinh thuc sang chuyen khoan|doi phuong thuc sang chuyen khoan)\b"
)
_SWITCH_TO_COD_RE = re.compile(
    r"\b(?:doi sang cod|chuyen sang cod|doi sang tien mat|thanh toan khi nhan hang|tra tien mat khi nhan|thanh toan cod|doi hinh thuc sang cod)\b"
)

_EDIT_PHONE_RE = re.compile(
    r"\b(?:doi sdt|doi so dien thoai|sua sdt|sua so dien thoai|nhap nham so|nham sdt|nham so dien thoai|cap nhat sdt"
    r"|(?:nhan|nhap|ghi|gui|de) (?:sai|nham|lon) (?:so|sdt)|sai (?:so dien thoai|sdt)|(?:so|sdt)(?: dien thoai)? dung (?:la|ne))\b"
)
_EDIT_NAME_RE = re.compile(r"\b(?:doi|sua|thay)(?: lai)? (?:ten )?(?:nguoi nhan|ten(?: nhan| tren don)?)\b(?! (?:mon|san pham))|\bnguoi nhan (?:doi|sua|chuyen) (?:lai )?(?:thanh|sang|la)\b")
_EDIT_ADDRESS_RE = re.compile(
    r"\b(?:doi dia chi|sua dia chi|cap nhat dia chi|nhap nham dia chi|giao qua dia chi|doi sang dia chi|giao sang|chuyen dia chi|doi noi nhan)\b"
)

_MODIFY_ORDER_ITEMS_RE = re.compile(
    r"\b(?:doi sang|doi thanh|(?:doi|sua) don(?: hang)?(?: (?:vua|moi) (?:dat|chot)| nay| do| cu| luc nay| cua (?:minh|anh|chi|em|toi))?(?: lai)? (?:thanh|sang)|doi vi|doi phan loai|doi mau|thay bang|sua don|tang len|tang so luong|giam xuong|giam con|giam so luong|bot di \d+|sua so luong"
    r"|(?:bot|giam) (?:cho (?:minh|anh|chi|em) )?(?:di |bo )?(?:\d{1,2}|mot|hai|ba) (?:hu|hop|loc|khay|goi|tui|chen|tho)"
    r"|bo (?:\w+ ){1,6}?(?:ra|khoi don)|giu lai (?:\w+ ){1,6}?thoi|them (?:\w+ ){1,8}?vao don"
    r"|(?:doi|chuyen) (?:giup |gium |cho minh |giup minh )?(?:sang|qua) (?:vi|loai|mau|hop|hu|loc))\b"
)

_ORDER_STATUS_CHECK_RE = re.compile(
    r"\bdon(?: hang)?(?: (?:nay|do|kia|vua roi|cua (?:minh|anh|chi|em)))? (?:het |tong |tat ca |la )*bao nhieu(?: tien)?\b(?! (?:tien )?(?:thi|duoc|moi|la)\b)|\b(?:don(?: hang)?(?: (?:cua |nay|do|vua dat|vua chot|minh|anh|chi|em|toi|tui)+)* ?(?:khi nao|bao gio|luc nao|chung nao|hom nao|may ngay|bao lau)(?: nua)?(?: thi)? (?:giao|toi|den|nhan|co)|don(?: hang)? (?:minh|anh|chi|em) vua (?:dat|chot)|kiem tra don|trang thai don|don vua chot|bao gio giao don"
    # "bạn có nhớ tôi chốt đơn nào không", "xác nhận đơn hàng trước", "đơn cũ của tôi"
    r"|(?:co )?nho\b.{0,30}\b(?:chot|dat) don|(?:da|tung) (?:chot|dat) don (?:hang )?nao"
    r"|xac nhan (?:lai )?don(?: hang)? (?:truoc|cu|hom truoc|lan truoc)"
    r"|don(?: hang)? (?:truoc|cu|hom truoc|lan truoc) cua (?:toi|minh|tui|em|anh|chi))\b"
)


_ORDER_RECALL_RE = re.compile(
    r"\b(?:(?:co )?nho\b.{0,30}\b(?:chot|dat) don|(?:da|tung) (?:chot|dat) don (?:hang )?nao"
    r"|xac nhan (?:lai )?don(?: hang)? (?:truoc|cu|hom truoc|lan truoc)"
    r"|don(?: hang)? (?:truoc|cu|hom truoc|lan truoc) cua (?:toi|minh|tui|em|anh|chi))\b"
)


# "đơn giao tới đâu rồi", "đơn hôm qua đi tới đâu", "hàng tới chưa"
_TRACKING_RE = re.compile(
    r"\b(?:giao|di|ve|chay|dang)? ?(?:toi|den) dau (?:roi|vay|the|a)\b|\bdon\b.{0,30}\b(?:giao|di) (?:toi|den) dau\b"
    r"|\b(?:don|hang)(?: hang)?(?: cua (?:minh|toi|em|anh|chi))? (?:da |sap )?(?:giao|gui|di|toi|den|ve)(?: di| toi| den)? chua\b"
)
_SKU_PREFIX_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+ - |(\d+x )[A-Z][A-Z0-9-]{3,} \(([^()]*(?:\([^()]*\))?[^()]*)\)")


def is_order_tracking_question(message: str) -> bool:
    return bool(_TRACKING_RE.search(normalize_vn(message or "")))


def public_items_text(items: list[dict[str, Any]] | None, summary: Any = "") -> str:
    """Danh sách món để nói với khách: không có mã nội bộ, không có mã giảm giá."""
    if items:
        return ", ".join(f"{it['qty']} x {it['product_name']}" for it in items)
    return _SKU_PREFIX_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}" if m.group(1) else "", str(summary or "")).split(" | [ƯU ĐÃI")[0]


def _status_text(status: Any) -> str:
    """Trạng thái đơn nói với khách, không lộ mã nội bộ."""
    return {
        "NEW": "đã ghi nhận, chưa giao", "CONFIRMED": "đã xác nhận, chưa giao", "PROCESSING": "đang chuẩn bị hàng", "PACKING": "đang chuẩn bị hàng",
        "SHIPPING": "đang giao", "DELIVERING": "đang giao", "DELIVERED": "đã giao", "COMPLETED": "đã giao", "CANCELLED": "đã hủy",
    }.get(str(status or "").upper(), "đã ghi nhận")


def _fmt_vnd(amount: int) -> str:
    return f"{int(amount):,}".replace(",", ".") + "đ"


def _new_recipient_name(message: str) -> str | None:
    """"đổi người nhận là chị Lê Hiếu nhé" -> "Lê Hiếu"."""
    m = re.search(r"(?:người nhận|nguoi nhan|tên|ten)(?: nhận| trên đơn| người nhận)?(?: (?:đổi|sửa|chuyển|doi|sua))?(?: (?:lại|thành|sang|là|lai|thanh|sang|la))+ (?:(?:anh|chị|cô|chú|bác|em|ông|bà|chi|co) )?([^,.;\d\n]{2,40})", message, re.IGNORECASE)
    name = re.sub(r"(?: (?:nhé|nha|nhe|ạ|giúp|cho|em|mình|anh|chị|shop|luôn|với))+$", "", m[1].strip(), flags=re.IGNORECASE).strip() if m else ""
    return name if name and 1 <= len(name.split()) <= 5 and all(w[:1].isupper() for w in name.split()) else None


def has_post_order_signal(message: str) -> bool:
    """Kiểm tra nhanh (<0.05ms) xem tin nhắn có chứa tín hiệu sửa/ghi chú/hẹn giao/đổi CK/hủy/hoàn tác đơn vừa chốt không."""
    if not message:
        return False
    raw_norm = normalize_vn(message)
    slang_norm = normalize_messenger_slang(message)
    combined = f"{raw_norm} {slang_norm}".strip()
    if _UNDO_TRIGGER_RE.search(raw_norm):
        return True
    if _BUY_MORE_NEW_ORDER_RE.search(combined) and not _MODIFY_ORDER_ITEMS_RE.search(combined):
        return False
    return bool(
        _CANCEL_CONFIRMED_RE.search(combined)
        or _DELIVERY_SCHEDULE_RE.search(combined)
        or _DELIVERY_NOTE_RE.search(combined)
        or _SWITCH_TO_BANK_RE.search(combined)
        or _SWITCH_TO_COD_RE.search(combined)
        or _EDIT_PHONE_RE.search(combined)
        or _EDIT_NAME_RE.search(raw_norm)
        or _EDIT_ADDRESS_RE.search(combined)
        or _MODIFY_ORDER_ITEMS_RE.search(combined)
        or _ORDER_STATUS_CHECK_RE.search(combined)
        or _TRACKING_RE.search(raw_norm)
    )


def classify_shipping_zone_bucket(address: str | None, subtotal_after_discount: int) -> tuple[str, bool, str]:
    """
    Trả về (zone_bucket, freeship_eligible, human_label):
    - zone_bucket: 'NHA_TRANG_INNER' | 'PROVINCIAL_OR_OUTER' | 'UNKNOWN'
    - freeship_eligible: True nếu nội thành Nha Trang <= 5km và đơn sau giảm >= 300.000đ
    """
    loc = extract_shipping_location_info(address or "")
    if not loc:
        return ("UNKNOWN", False, "Chưa rõ khu vực tỉnh/thành")
    if loc["zone"] in ("nha_trang_local", "nha_trang_hotel") and not loc.get("outer_5km"):
        fs = int(subtotal_after_discount) >= 300_000
        lbl = f"{loc['label']} (Nội thành Nha Trang, giao 2–4h" + (", Freeship <=5km)" if fs else ", đơn <300k tính ship nội thành)")
        return ("NHA_TRANG_INNER", fs, lbl)
    return (
        "PROVINCIAL_OR_OUTER",
        False,
        f"{loc['label']} (Giao 2–4 ngày làm việc, cước tính theo đơn vị vận chuyển)",
    )


def format_profile_confirmation_block(profile: dict[str, Any]) -> str:
    return (
        "Thông tin nhận hàng của mình:\n"
        f"- Họ tên: {profile.get('customer_name') or ''}\n"
        f"- SĐT: {profile.get('customer_phone') or ''}\n"
        f"- Địa chỉ: {profile.get('shipping_address') or ''}\n"
        "Đây có phải là thông tin của anh/chị không ạ?"
    )


def classify_profile_confirmation_reply(
    message: str,
    *,
    extracted_name: str | None,
    valid_phone: str | None,
    extracted_addr: str | None,
    has_new_items: bool,
) -> str:
    """
    Phân loại câu trả lời của khách khi hệ thống đang hỏi 'Đây có phải là thông tin của anh/chị không ạ?':
    - 'DECLINE_ALL': Khách báo Không phải (người khác dùng chung máy) -> Xóa toàn bộ gợi ý cũ.
    - 'PARTIAL_UPDATE': Khách cung cấp 1 trường mới (VD đổi địa chỉ hoặc SĐT) -> Giữ các mục còn lại & cập nhật mục mới.
    - 'CONFIRM_YES': Khách xác nhận Đúng / Phải -> Chuyển đơn sang READY_TO_CONFIRM.
    - 'UNRELATED': Khách hỏi sang chuyện khác hoặc thêm món.
    """
    norm = normalize_messenger_slang(message)
    raw_norm = normalize_vn(message)
    if _PROFILE_DECLINE_ALL_RE.search(raw_norm) and not (extracted_addr or valid_phone or extracted_name):
        return "DECLINE_ALL"
    if extracted_addr or valid_phone or extracted_name:
        if _PROFILE_DECLINE_ALL_RE.search(raw_norm) and not (
            (1 if extracted_name else 0) + (1 if valid_phone else 0) + (1 if extracted_addr else 0) == 1
            and any(k in raw_norm for k in ("doi dia chi", "doi sdt", "doi so", "giao qua", "giao ve", "giao toi"))
        ):
            # Khách nói 'Không phải, mình tên X...' -> ưu tiên thay mới những gì khách nhập nhưng xóa phần cũ không thuộc khách
            if not (extracted_name and valid_phone and extracted_addr):
                return "DECLINE_WITH_NEW_FIELDS"
        return "PARTIAL_UPDATE"
    if not has_new_items and (
        _PROFILE_CONFIRM_YES_RE.match(raw_norm)
        or _PROFILE_CONFIRM_YES_RE.match(norm)
        or raw_norm in ("dung", "dung roi", "phai", "phai roi", "dung thong tin cua minh", "dung thong tin", "chinh xac")
    ):
        return "CONFIRM_YES"
    return "UNRELATED"


async def resolve_customer_profile(
    *,
    storage: Any,
    sheets_store: Any,
    customer_phone: str | None = None,
    fb_psid: str | None = None,
    web_visitor_hash: str | None = None,
) -> dict[str, Any] | None:
    prof = None
    if hasattr(storage, "find_customer_profile"):
        prof = await storage.find_customer_profile(
            customer_phone=customer_phone,
            fb_psid=fb_psid,
            web_visitor_hash=web_visitor_hash,
        )
    if prof is None and customer_phone and hasattr(sheets_store, "find_customer_by_phone"):
        csv_prof = sheets_store.find_customer_by_phone(customer_phone)
        if csv_prof and csv_prof.get("customer_name") and csv_prof.get("shipping_address"):
            prof = dict(csv_prof)
    if prof and prof.get("customer_name") and prof.get("customer_phone") and prof.get("shipping_address"):
        return prof
    return None


async def sync_customer_profile_on_order(
    *,
    storage: Any,
    sheets_store: Any,
    customer_name: str,
    customer_phone: str,
    shipping_address: str,
    fb_psid: str = "",
    web_visitor_hash: str = "",
    last_order_id: str = "",
    order_total_delta_vnd: int = 0,
    order_count_delta: int = 0,
) -> dict[str, Any] | None:
    if not customer_phone or not customer_name:
        return None
    loc = extract_shipping_location_info(shipping_address or "")
    zone_code = str(loc["zone"]) if loc else ""
    saved_db = None
    if hasattr(storage, "upsert_customer_profile"):
        saved_db = await storage.upsert_customer_profile(
            customer_phone=customer_phone,
            customer_name=customer_name,
            shipping_address=shipping_address,
            shipping_zone=zone_code,
            fb_psid=fb_psid,
            web_visitor_hash=web_visitor_hash,
            last_order_id=last_order_id,
            order_total_delta_vnd=order_total_delta_vnd,
            order_count_delta=order_count_delta,
        )
    if saved_db and hasattr(sheets_store, "upsert_customer_row"):
        try:
            sheets_store.upsert_customer_row(saved_db)
        except Exception:
            pass
    return saved_db


def _build_items_summary(items: list[dict[str, Any]], promo_eval: dict[str, Any]) -> str:
    base = "; ".join(f"{it['qty']}x {it['product_code']} ({it['product_name']})" for it in items)
    extra_tags: list[str] = []
    disc = int(promo_eval.get("discount_vnd") or 0)
    v_code = promo_eval.get("voucher_code")
    if disc > 0:
        v_lbl = f" ({v_code})" if v_code else ""
        extra_tags.append(f"Giảm {_fmt_vnd(disc)}{v_lbl}")
    for fg in (promo_eval.get("free_gifts") or []):
        extra_tags.append(f"Tặng {fg['qty']}x {fg['product_code']} ({fg['product_name']})")
    if extra_tags:
        return f"{base} | [ƯU ĐÃI: {'; '.join(extra_tags)}]"
    return base


def _is_probe_inquiry(message: str, norm_msg: str) -> bool:
    if _PROBE_QUESTION_RE.search(norm_msg):
        return True
    if "?" in (message or "") and not re.search(
        r"\b(?:doi giup|sua giup|huy giup|ghi chu giup|cap nhat giup|ap ma giup)\b",
        norm_msg,
    ):
        return True
    return False


def _extract_delivery_note_text(message: str) -> str:
    cleaned = re.sub(
        r"^(?:dạ\s+|ờ\s+|à\s+|ơi\s+|shop\s+ơi\s+|em\s+ơi\s+)*"
        r"(?:cho\s+(?:mình|anh|chị|em)\s+)?(?:thêm\s+|sửa\s+|cập\s+nhật\s+)?"
        r"(?:ghi\s+chú(?:\s+giao\s+hàng|\s+đơn)?|dặn\s+shipper|nhắn\s+shipper)\s*(?:là|:|-)?\s*",
        "",
        message.strip(),
        flags=re.IGNORECASE,
    ).strip(" .,-;!?")
    return cleaned if len(cleaned) >= 3 else message.strip()


def _extract_new_address_for_post_order(message: str) -> str | None:
    both = re.search(r"\b(?:đổi|sửa|chuyển)\s+(?:sang|thành|qua|về|lại)\s+(\d{1,4}[^,\n]*(?:,\s*[^,\n\d]{2,40}){0,3})", message, re.IGNORECASE)
    if both and re.search(r"(?:địa chỉ|dia chi)", message, re.IGNORECASE):
        cand = re.sub(r"[,\s]*(?:sđt|sdt|số|so)\b.*$", "", both.group(1), flags=re.IGNORECASE).strip(" .,;-")
        cand = re.sub(r"\s+(?:giúp|nhé|nha|ạ|với)(?:\s+(?:mình|anh|chị|em|ạ|nhé|nha))*$", "", cand, flags=re.IGNORECASE).strip(" .,;-")
        if len(cand) >= 8:
            return cand
    m = re.search(
        r"(?:đổi địa chỉ(?:\s+(?:nhận|giao)(?:\s+hàng)?)?(?:\s+sang|\s+thành|\s+về|\s+qua|\s+là)?|sửa địa chỉ(?:\s+(?:nhận|giao)(?:\s+hàng)?)?(?:\s+sang|\s+thành|\s+là)?|cập nhật địa chỉ(?:\s+(?:nhận|giao)(?:\s+hàng)?)?(?:\s+là|\s+thành|\s+sang)?|giao\s+(?:qua|sang|về|tới)(?:\s+địa\s+chỉ)?|đổi\s+nơi\s+nhận(?:\s+sang|\s+về)?)\s*[:\-]?\s*([^\n;?]{5,180})",
        message,
        re.IGNORECASE,
    )
    if m:
        cand = re.sub(r"\s*\((?:đơn|don)\s+[A-Za-z0-9-]+\)", "", m.group(1)).strip(" .,;-")
        cand = re.sub(
            r"^(?:cho\s+)?(?:đơn|don)(?:\s+(?:hàng|hang|vừa đặt|vua dat|vừa chốt|vua chot|mới đặt|moi dat|cũ|cu|này|nay|trước|truoc))*\s*(?:sang|thành|về|qua|là|tới|:)?\s*",
            "",
            cand,
            flags=re.IGNORECASE,
        ).strip(" .,;-")
        cand = re.sub(r"^(?:địa chỉ|dia chi)(?:\s+(?:mới|moi|nhận hàng|giao hàng))?\s*(?:là|la|:)\s*", "", cand, flags=re.IGNORECASE).strip(" .,;-")
        cand = re.sub(r"\s+(?:giúp|nhé|nha|ạ|với)(?:\s+(?:mình|anh|chị|em|ạ|nhé|nha))*$", "", cand, flags=re.IGNORECASE).strip(" .,;-")
        if len(cand) >= 5 and not re.fullmatch(
            r"(?:giao|nhan|gui|ship)(?: hang)?|(?:giao|nhan) hang(?: moi)?|moi|khac|(?:dia chi )?(?:nhan|giao) hang|(?:dia chi )?(?:moi|khac)|cai khac",
            normalize_vn(cand),
        ):
            return cand
    return None


def _match_product_from_segment(seg: str, catalog: CatalogStore) -> dict[str, Any] | None:
    codes = catalog.extract_explicit_codes(seg)
    if codes:
        return catalog.get_by_code(codes[0])
    exact = catalog.match_single_product_by_name(seg)
    if exact:
        return exact
    norm_s = normalize_vn(seg)
    if not norm_s:
        return None
    # Hỗ trợ khách nói tắt hương vị / phân loại phổ biến ('vị xoài', 'vị dâu', 'chè yến ngũ vị', 'yến không đường')
    quick_flavor_aliases = (
        ("vi dau", "BJVD"),
        ("vi dua luoi", "BJVDL"),
        ("vi xoai", "BJVX"),
        ("vi vai", "BJVV"),
        ("vi viet quat", "BJVVQ"),
        ("che yen ngu vi", "CYNV"),
        ("ngu vi", "CYNV"),
        ("che yen rong nho", "CYRN"),
        ("hop qua yen khong duong", "DT-YKD70HQ"),
        ("hop qua khong duong", "DT-YKD70HQ"),
        ("yen khong duong", "DT-YKD70"),
        ("hop qua yen duong phen", "DT-YDP70HQ"),
        ("hop qua dong trung", "DT-YDT70HQ"),
        ("hop qua tu vi", "DT-YTV70HQ"),
    )
    padded = f" {norm_s} "
    for alias_kw, sku in quick_flavor_aliases:
        if f" {alias_kw} " in padded:
            return catalog.get_by_code(sku)
    res = catalog.search_products(seg, limit=1)
    matched = res.get("matched") or []
    return matched[0] if len(matched) == 1 else None


_SKU_PARTS_RE = re.compile(r"^(DT|KN)-([A-Z]+\d+)([A-Z0-9]*)$")


def _keep_brand_and_pack(target: dict[str, Any], current_item: dict[str, Any], seg: str, catalog: CatalogStore) -> dict[str, Any]:
    """Khách chỉ nói vị ("đổi thành yến có đường") khi đơn đang là hộp quà DTNest: giữ hãng và quy cách đang đặt."""
    t = _SKU_PARTS_RE.match(str(target.get("product_code") or ""))
    c = _SKU_PARTS_RE.match(str(current_item.get("product_code") or ""))
    if not t or not c:
        return target
    n = normalize_vn(seg)
    said_brand = bool(re.search(r"\b(?:dtnest|dt nest|khanest|kha nest|dt|kn)\b", n))
    said_pack = bool(re.search(r"\b(?:hop|hu|loc|khay|goi|tui|le|70ml|6 hu)\b", n))
    code = f"{t.group(1) if said_brand else c.group(1)}-{t.group(2)}{t.group(3) if said_pack else c.group(3)}"
    alt = catalog.get_by_code(code)
    if alt and alt.get("in_stock") and alt["product_code"] != current_item.get("product_code"):
        return alt
    return target


def _parse_post_order_items_modification(
    message: str,
    current_items: list[dict[str, Any]],
    catalog: CatalogStore,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """
    Phân tích yêu cầu đổi phân loại / đổi mẫu / tăng giảm số lượng trên đơn vừa chốt.
    Trả về (new_items, error_message).
    """
    if not current_items:
        return (None, None)
    norm = normalize_vn(message)

    # 0. "đổi đơn thành 2 hũ yến tứ vị": thay cả đơn bằng danh sách mới
    whole = re.search(r"(?:đổi|sửa|doi|sua)\s+(?:đơn|don)(?:\s+(?:hàng|hang))?(?:\s+(?:vừa|mới)\s+(?:đặt|chốt)|\s+(?:này|đó|cũ|lúc nãy))?(?:\s+(?:lại|lai))?\s+(?:thành|sang|thanh)\s+([^\n?]+)", message, re.IGNORECASE)
    if whole and re.search(r"\d+\s*[^\W\d]+\s+[^\W\d]+", whole.group(1)):
        from app.mvp_engine import _extract_item_requests

        found, err = _extract_item_requests("đặt " + whole.group(1).strip(), catalog, [], False, None)
        if found:
            return (
                [
                    {
                        "product_code": p["product_code"], "product_name": p["product_name"], "qty": int(q),
                        "unit_price_vnd": int(p["price_vnd"]), "line_total_vnd": int(p["price_vnd"]) * int(q), "image_url": p.get("image_url"),
                    }
                    for p, q in found
                ],
                None,
            )
        if err:
            return (None, err)

    def _line(p: dict[str, Any], q: int) -> dict[str, Any]:
        return {"product_code": p["product_code"], "product_name": p["product_name"], "qty": int(q), "unit_price_vnd": int(p["price_vnd"]),
                "line_total_vnd": int(p["price_vnd"]) * int(q), "image_url": p.get("image_url")}

    def _which(seg: str) -> int | None:
        """Món trong đơn khớp đoạn khách nói ("hộp thạch thanh"): theo mã khớp, rồi theo số từ trùng tên."""
        prod = _match_product_from_segment(seg, catalog)
        for i, it in enumerate(current_items):
            if prod and it["product_code"] == prod["product_code"]:
                return i
        words = set(normalize_vn(seg).split()) - {"hop", "hu", "loc", "khay", "goi", "tui", "chen", "cai", "mon", "luon", "di", "nha", "shop", "ra", "thoi"}
        scores = [(len(words & set(normalize_vn(str(it.get("product_name") or "")).split())), i) for i, it in enumerate(current_items)]
        scores.sort(reverse=True)
        if scores and scores[0][0] >= 1 and (len(scores) == 1 or scores[0][0] > scores[1][0]):
            return scores[0][1]
        return None

    # "bớt 1 lốc": đơn một món thì trừ bớt, còn ít nhất 1
    less = re.search(r"\b(?:bot|giam) (?:cho (?:minh|anh|chi|em) )?(?:di |bo )?(\d{1,2}|mot|hai|ba) (hu|hop|loc|khay|goi|tui|chen|tho)\b", norm)
    if less and len(current_items) == 1:
        cur = catalog.get_by_code(current_items[0]["product_code"]) or {}
        unit_head = normalize_vn(str(cur.get("unit") or "")).split()[:1]
        left = int(current_items[0]["qty"]) - (int(less[1]) if less[1].isdigit() else {"mot": 1, "hai": 2, "ba": 3}[less[1]])
        if cur and unit_head == [less[2]] and left >= 1:
            return ([_line(cur, left)], None)

    # "bỏ hộp thạch thanh ra luôn", "giữ lại hộp chè 4 chén thôi": bỏ món khỏi đơn đã chốt
    drop_m = re.search(r"\bbo (.+?) (?:ra|khoi don)\b", norm)
    keep_m = re.search(r"\bgiu lai (.+?) thoi\b", norm)
    if (drop_m or keep_m) and len(current_items) >= 2:
        keep_idx = _which(keep_m.group(1)) if keep_m else None
        drop_idx = _which(drop_m.group(1)) if drop_m else None
        if keep_idx is not None and (drop_idx is None or drop_idx != keep_idx):
            return ([dict(current_items[keep_idx])], None)
        if drop_idx is not None:
            return ([dict(x) for i, x in enumerate(current_items) if i != drop_idx], None)
        return (None, "Dạ mình muốn bỏ món nào trong đơn ạ? Đơn đang có: " + ", ".join(f"{it['product_name']} x{it['qty']}" for it in current_items) + ".")

    # "thêm 1 lốc trẻ em KhaNest canxi vào đơn vừa rồi": thêm món vào đơn đã chốt
    add_m = re.search(r"(?:thêm|them)\s+(.+?)\s+(?:vào|vao)\s+(?:đơn|don)\b", message, re.IGNORECASE)
    if add_m:
        from app.mvp_engine import _extract_item_requests

        bare = re.fullmatch(r"(\d{1,3}) ?(hu|hop|loc|khay|goi|tui|chen|tho|cai|phan)?(?: (?:nua|nhe|nha|a))*", normalize_vn(add_m.group(1)).strip())
        if bare:
            def _unit_head(code: str) -> str:
                u = normalize_vn(str((catalog.get_by_code(code) or {}).get("unit") or "")).split()
                return u[0] if u else ""
            cands = [i for i, it in enumerate(current_items) if bare.group(2) in (None, "cai", "phan") or _unit_head(it["product_code"]) == bare.group(2)]
            if len(cands) == 1:
                merged = [dict(x) for x in current_items]
                hit = merged[cands[0]]
                cur = catalog.get_by_code(hit["product_code"])
                if cur:
                    merged[cands[0]] = _line(cur, int(hit["qty"]) + int(bare.group(1)))
                    return (merged, None)
        found, err = _extract_item_requests("đặt " + add_m.group(1).strip(), catalog, [], False, None)
        if found:
            merged = [dict(x) for x in current_items]
            for p, q in found:
                hit = next((x for x in merged if x["product_code"] == p["product_code"]), None)
                if hit:
                    hit.update(_line(p, int(hit["qty"]) + int(q)))
                else:
                    merged.append(_line(p, q))
            return (merged, None)
        return (None, err or "Dạ mình muốn thêm món nào vào đơn ạ? Mình nhắn giúp em tên món và số lượng nhé.")

    # 1. Mẫu 'đổi [A] sang/thành [B]' hoặc 'đổi sang [B]'
    swap_m = re.search(
        r"(?:đổi|thay)\s+(?:từ\s+|món\s+|vị\s+|loại\s+)?(.*?)\s*(?:sang|thành|bằng|qua)\s+([^\n?]+)",
        message,
        re.IGNORECASE,
    )
    # "đổi thành 2 hũ được không": chỉ đổi số lượng, cùng quy cách đang có trong đơn
    qty_only = re.search(r"\b(?:doi|sua|chuyen)(?: don(?: hang)?(?: (?:vua|moi) (?:dat|chot)| nay| do| cu| luc nay)?)?(?: (?:thanh|sang|lai|qua))* (\d{1,3}) ?(hu|hop|loc|khay|goi|tui|chen|tho|cai|phan)?(?: (?:duoc|dc|khong|ko|k|nhe|nha|a|di|giup|minh|em|anh|chi|shop|voi|cho|gium|luon|nhen))*$", normalize_vn(re.split(r"[,.;!?]", message)[0]).strip())
    if qty_only and len(current_items) == 1:
        unit_word = normalize_vn(str((catalog.get_by_code(current_items[0]["product_code"]) or {}).get("unit") or "")).split()
        if qty_only.group(2) in (None, "cai", "phan") or (unit_word and unit_word[0] == qty_only.group(2)):
            cur = catalog.get_by_code(current_items[0]["product_code"]) or {}
            q_new = int(qty_only.group(1))
            if q_new >= 1 and cur:
                return ([_line(cur, q_new)], None)
            swap_m = None
    if swap_m:
        src_seg = swap_m.group(1).strip()
        dst_seg = swap_m.group(2).strip()
        dst_seg_clean = re.sub(r"\s+(?:giúp|nhé|nha|ạ|cho\s+(?:mình|anh|chị|em)).*$", "", dst_seg, flags=re.IGNORECASE).strip()
        target_prod = _match_product_from_segment(dst_seg_clean or dst_seg, catalog)
        if target_prod is None:
            return (None, "Dạ anh/chị muốn đổi sang tên sản phẩm hoặc hương vị cụ thể nào để em kiểm tra tồn kho và giá cho đơn ạ?")
        if not target_prod.get("in_stock"):
            return (
                None,
                f"Dạ rất tiếc mẫu {target_prod['product_name']} hiện đang tạm hết hàng nên chưa đổi sang mã này được ạ. Anh/chị muốn chọn vị/mẫu khác đang còn hàng không ạ?",
            )

        src_prod = _match_product_from_segment(src_seg, catalog) if src_seg else None
        idx_to_replace = 0
        if src_prod:
            for idx, it in enumerate(current_items):
                if it["product_code"] == src_prod["product_code"]:
                    idx_to_replace = idx
                    break
        elif len(current_items) > 1:
            # Nếu đơn có nhiều món, ưu tiên món cùng danh mục với target_prod
            t_cat = target_prod.get("category")
            same_cat_idxs = [
                i for i, it in enumerate(current_items)
                if (cp := catalog.get_by_code(it["product_code"])) and cp.get("category") == t_cat
            ]
            if len(same_cat_idxs) == 1:
                idx_to_replace = same_cat_idxs[0]

        target_prod = _keep_brand_and_pack(target_prod, current_items[idx_to_replace], dst_seg_clean or dst_seg, catalog)
        qty_m = re.search(r"\b(\d+)\s*(?:hộp|hũ|gói|lốc|khay|chén|thố|túi)\b", dst_seg_clean, re.IGNORECASE)
        new_items = [dict(x) for x in current_items]
        new_qty = int(qty_m.group(1)) if qty_m else int(new_items[idx_to_replace]["qty"])
        u_price = int(target_prod["price_vnd"])
        new_items[idx_to_replace] = {
            "product_code": target_prod["product_code"],
            "product_name": target_prod["product_name"],
            "qty": max(1, new_qty),
            "unit_price_vnd": u_price,
            "line_total_vnd": u_price * max(1, new_qty),
            "image_url": target_prod.get("image_url"),
        }
        return (new_items, None)

    # 2. Tăng / Giảm / Đổi số lượng ('tăng lên 4 hộp', 'giảm còn 1 hộp', 'sửa số lượng thành 3', 'bớt đi 1 hộp')
    qty_set_m = re.search(
        r"\b(?:tang len|giam xuong|giam con|doi thanh|doi sang|doi lai|sua thanh|sua so luong(?:\s+(?:don(?:\s+(?:vua|moi)\s+(?:dat|chot))?|hang|nay|cu))?(?:\s+(?:len|xuong|thanh|la|con))?|lay)\s+(\d+)\b",
        norm,
    )
    qty_delta_sub_m = re.search(r"\b(?:bot(?: di)?|giam(?: di)?)\s+(\d+)\b", norm)
    qty_delta_add_m = re.search(r"\b(?:tang(?: them)?)\s+(\d+)\b", norm)
    if qty_set_m or qty_delta_sub_m or qty_delta_add_m:
        mentioned_prod = _match_product_from_segment(message, catalog)
        idx_target = 0
        if mentioned_prod:
            for i, it in enumerate(current_items):
                if it["product_code"] == mentioned_prod["product_code"]:
                    idx_target = i
                    break
        elif len(current_items) > 1:
            return (
                None,
                "Dạ đơn hàng hiện có nhiều sản phẩm, anh/chị muốn điều chỉnh số lượng của sản phẩm nào ạ?",
            )

        new_items = [dict(x) for x in current_items]
        old_qty = int(new_items[idx_target]["qty"])
        if qty_set_m:
            next_qty = int(qty_set_m.group(1))
        elif qty_delta_sub_m:
            next_qty = old_qty - int(qty_delta_sub_m.group(1))
        else:
            next_qty = old_qty + int(qty_delta_add_m.group(1))  # type: ignore[union-attr]

        if next_qty <= 0:
            if len(new_items) == 1:
                return (
                    None,
                    "Dạ nếu giảm số lượng về 0 thì tương đương hủy đơn — anh/chị nhắn 'Hủy đơn' nếu muốn hủy toàn bộ đơn hàng nhé ạ.",
                )
            new_items.pop(idx_target)
            return (new_items, None)

        u_price = int(new_items[idx_target]["unit_price_vnd"])
        new_items[idx_target]["qty"] = next_qty
        new_items[idx_target]["line_total_vnd"] = u_price * next_qty
        return (new_items, None)

    return (None, None)


def _undo_quick_replies(order_id: str) -> list[dict[str, Any]]:
    return [
        {"label": "↩️ Hoàn tác lại như cũ", "message": f"Hoàn tác lại như cũ cho đơn {order_id}"},
        {"label": "Kiểm tra lại thông tin đơn", "message": f"Kiểm tra đơn {order_id}"},
        {"label": "Xem thêm sản phẩm khác", "message": "Cho mình xin bảng giá các dòng sản phẩm"},
    ]


async def _locked_order_handoff_response(
    *,
    mvp_engine: Any,
    session_id: str,
    order_rec: dict[str, Any],
    user_request: str,
) -> dict[str, Any]:
    oid = order_rec["order_id"]
    st = order_rec["order_status"]
    st_vi = {
        "PACKING": "đang được bộ phận kho đóng gói",
        "SHIPPING": "đã xuất kho và bàn giao cho đơn vị vận chuyển",
        "COMPLETED": "đã hoàn tất giao hàng",
        "CANCELLED": "đã được hủy trước đó",
    }.get(st, f"đang ở trạng thái {st}")

    if st == "CANCELLED":
        return {
            "status": "ok",
            "reply": (
                f"Dạ đơn hàng {oid} đã ở trạng thái ĐÃ HỦY trước đó nên không thể chỉnh sửa thêm ạ. "
                "Nếu muốn mua lại, anh/chị nhắn tên sản phẩm để em lên đơn mới ngay cho mình nhé ạ!"
            ),
            "business_state": "CONSULTING",
            "reference_id": oid,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": None,
            "images": [],
            "integration_mode": "local_mvp_engine",
        }

    handoff_res = await mvp_engine._handle_support_handoff(
        session_id=session_id,
        trigger_type="POST_ORDER_LOCKED_CHANGE",
        reason=f"[Đơn {oid} - {st}] Khách yêu cầu sau chốt đơn: {user_request}",
        contact_phone=order_rec.get("customer_phone"),
    )
    sup_id = handoff_res.get("reference_id") or ""
    handoff_res["reply"] = (
        f"Dạ đơn hàng {oid} của anh/chị hiện {st_vi} nên hệ thống đã khóa sửa tự động để tránh sai lệch kiện hàng ạ.\n"
        f"Em đã chuyển gấp yêu cầu của anh/chị kèm mã đơn {oid} sang nhân viên phụ trách (Mã phiếu: {sup_id}) "
        "để kiểm tra trực tiếp với bộ phận kho/vận chuyển và báo lại anh/chị ngay nhé ạ!"
    )
    if st == "SHIPPING" and re.search(r"\b(?:huy|khong (?:nhan|lay|mua) nua|tu choi)\b", normalize_vn(user_request)):
        handoff_res["reply"] += " Hàng đúng đơn, không lỗi mà mình từ chối nhận lúc giao thì chịu phí hoàn hàng bằng phí ship ạ."
    return handoff_res


async def _apply_confirmed_order_mutation_and_sync(
    *,
    storage: Any,
    sheets_store: Any,
    mvp_engine: Any,
    ctx: dict[str, Any],
    session_id: str,
    order_id: str,
    action_type: str,
    change_summary: str,
    user_request: str,
    mutator_fn: Any,
    success_reply_builder: Any,
    allow_undo_button: bool = True,
) -> dict[str, Any]:
    status_code, updated_order, rev_id = await storage.atomic_mutate_confirmed_order(
        order_id=order_id,
        session_id=session_id,
        action_type=action_type,
        change_summary=change_summary,
        mutator_fn=mutator_fn,
    )
    if status_code == "LOCKED_WAREHOUSE" and updated_order is not None:
        ctx["pending_post_order_confirm"] = None
        await mvp_engine._save_ctx(session_id, ctx)
        return await _locked_order_handoff_response(
            mvp_engine=mvp_engine,
            session_id=session_id,
            order_rec=updated_order,
            user_request=user_request,
        )
    if status_code != "UPDATED" or updated_order is None:
        return {
            "status": "ok",
            "reply": f"Dạ em chưa tìm thấy đơn hàng {order_id} trên hệ thống để cập nhật ạ.",
            "business_state": "CONSULTING",
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": None,
            "images": [],
            "integration_mode": "local_mvp_engine",
        }

    # Đồng bộ lớp 2 & 3: CSV runtime (/admin đọc realtime) -> Google Sheet bất đồng bộ chịu lỗi
    try:
        sheets_store.upsert_order_row(updated_order)
    except Exception:
        pass

    ctx["pending_post_order_confirm"] = None
    ctx["last_order_revision_id"] = rev_id if allow_undo_button else None
    await mvp_engine._save_ctx(session_id, ctx)

    reply_text = success_reply_builder(updated_order, rev_id)
    qrs = _undo_quick_replies(order_id) if allow_undo_button else [
        {"label": "Xem thêm sản phẩm khác", "message": "Cho mình xin bảng giá các dòng sản phẩm"},
    ]
    return {
        "status": "ok",
        "reply": reply_text,
        "business_state": "POST_ORDER_UPDATED",
        "reference_id": order_id,
        "session_id": session_id,
        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
        "draft_order": None,
        "images": [],
        "quick_replies": qrs,
        "integration_mode": "local_mvp_engine",
    }


async def try_handle_post_order_turn(
    *,
    session_id: str,
    message: str,
    ctx: dict[str, Any],
    catalog: CatalogStore,
    promotions: list[dict[str, Any]],
    storage: Any,
    sheets_store: Any,
    mvp_engine: Any,
) -> dict[str, Any] | None:
    """
    Xử lý các yêu cầu liên quan đến đơn hàng ĐÃ CHỐT trong cùng cuộc hội thoại (khi không có đơn nháp đang mở).
    Trả về None nếu tin nhắn là tư vấn sản phẩm/chính sách thông thường hoặc là lệnh 'Mua thêm sản phẩm mới'.
    """
    if not message or not message.strip():
        return None

    raw_norm = normalize_vn(message)
    slang_norm = normalize_messenger_slang(message)
    combined_norm = f"{raw_norm} {slang_norm}".strip()
    said_norm = re.sub(r"[^\w]+", " ", raw_norm).strip()  # "chắc rồi, hủy giúp chị": dấu phẩy không làm trượt câu đồng ý

    # 1. XỬ LÝ HOÀN TÁC 1 CHẠM (UNDO)
    if _UNDO_TRIGGER_RE.search(raw_norm) and ctx.get("last_order_revision_id"):
        rev_id = str(ctx["last_order_revision_id"])
        u_status, restored_order, rev_info = await storage.atomic_undo_order_revision(rev_id)
        if u_status == "LOCKED_WAREHOUSE" and restored_order is not None:
            ctx["last_order_revision_id"] = None
            await mvp_engine._save_ctx(session_id, ctx)
            return await _locked_order_handoff_response(
                mvp_engine=mvp_engine,
                session_id=session_id,
                order_rec=restored_order,
                user_request=f"Hoàn tác thay đổi trên đơn {restored_order['order_id']}",
            )
        if u_status == "UNDONE" and restored_order is not None:
            try:
                sheets_store.upsert_order_row(restored_order)
            except Exception:
                pass
            await sync_customer_profile_on_order(
                storage=storage,
                sheets_store=sheets_store,
                customer_name=restored_order["customer_name"],
                customer_phone=restored_order["customer_phone"],
                shipping_address=restored_order["shipping_address"],
                fb_psid=str(ctx.get("fb_psid") or ""),
                web_visitor_hash=str(ctx.get("web_visitor_hash") or ""),
            )
            ctx["last_order_revision_id"] = None
            await mvp_engine._save_ctx(session_id, ctx)
            oid = restored_order["order_id"]
            sum_txt = (rev_info or {}).get("change_summary") or "thay đổi vừa rồi"
            return {
                "status": "ok",
                "reply": (
                    f"Dạ em đã hoàn tác ({sum_txt}) và khôi phục đơn hàng {oid} về nguyên trạng trước đó rồi ạ:\n"
                    f"- Người nhận: {restored_order['customer_name']} ({restored_order['customer_phone']}) – {restored_order['shipping_address']}\n"
                    f"- Sản phẩm: {public_items_text(restored_order.get('items'), restored_order['items_summary'])}\n"
                    f"- Tổng thanh toán: {_fmt_vnd(restored_order['total_vnd'])} ({restored_order['payment_method']})"
                ),
                "business_state": "POST_ORDER_UNDONE",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "quick_replies": [
                    {"label": "Xem thêm sản phẩm khác", "message": "Cho mình xin bảng giá các dòng sản phẩm"},
                ],
                "integration_mode": "local_mvp_engine",
            }

    # 2. XỬ LÝ PHẢN HỒI XÁC NHẬN 1 BƯỚC HOẶC CHỌN ĐƠN (PENDING POST-ORDER ACTION)
    pending = ctx.get("pending_post_order_confirm")
    if isinstance(pending, dict) and pending.get("action"):
        p_action = pending["action"]

        # 2Z. Bot vừa hỏi "đổi đơn cũ hay đặt thêm đơn mới" (khách đặt lại đúng món của đơn vừa chốt)
        if pending.get("reorder_message") and not REORDER_NEW_CHOICE_RE.search(raw_norm) and (
            _REORDER_MODIFY_CHOICE_RE.search(raw_norm)
            or _POST_CONFIRM_YES_LOOSE_RE.match(said_norm) and not _POST_CONFIRM_NEG_RE.search(raw_norm)
        ):
            ctx["pending_post_order_confirm"] = None
            await mvp_engine._save_ctx(session_id, ctx)
            cmd = str(pending.get("probe_command") or "")
            if cmd:
                probe = await try_handle_post_order_turn(
                    session_id=session_id, message=cmd, ctx=ctx, catalog=catalog, promotions=promotions,
                    storage=storage, sheets_store=sheets_store, mvp_engine=mvp_engine,
                )
                # Khách đã chọn "đổi đơn" rồi: chỉ hỏi khách một lần, áp luôn thay vì hỏi xác nhận lần hai
                if probe and (ctx.get("pending_post_order_confirm") or {}).get("action") in ("CONFIRM_PROBE_APPLY", "CONFIRM_REPRICE_ITEMS"):
                    return await try_handle_post_order_turn(
                        session_id=session_id, message="đúng rồi", ctx=ctx, catalog=catalog, promotions=promotions,
                        storage=storage, sheets_store=sheets_store, mvp_engine=mvp_engine,
                    ) or probe
                return probe
            oid_r = str(pending.get("order_id") or "")
            return {
                "status": "ok",
                "reply": f"Dạ mình nhắn giúp em muốn đổi đơn {oid_r} thành loại nào hoặc số lượng bao nhiêu nhé.",
                "business_state": "CONSULTING",
                "reference_id": oid_r or None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 2A. Khách đang chọn 1 trong >= 2 đơn chưa xuất kho
        if p_action == "SELECT_ORDER":
            cands: list[str] = list(pending.get("candidate_order_ids") or [])
            m_oid = ORDER_ID_EXTRACT_RE.search(message)
            chosen_oid = None
            if m_oid and m_oid.group(1).upper() in cands:
                chosen_oid = m_oid.group(1).upper()
            elif any(k in raw_norm for k in ("don 1", "don dau", "don moi nhat")) and cands:
                chosen_oid = cands[0]
            elif any(k in raw_norm for k in ("don 2", "don thu hai", "don thu 2")) and len(cands) >= 2:
                chosen_oid = cands[1]

            if chosen_oid:
                orig_msg = str(pending.get("original_message") or "")
                ctx["pending_post_order_confirm"] = None
                await mvp_engine._save_ctx(session_id, ctx)
                return await try_handle_post_order_turn(
                    session_id=session_id,
                    message=f"{orig_msg} (đơn {chosen_oid})",
                    ctx=ctx,
                    catalog=catalog,
                    promotions=promotions,
                    storage=storage,
                    sheets_store=sheets_store,
                    mvp_engine=mvp_engine,
                )
            if _POST_CONFIRM_NO_RE.search(raw_norm):
                ctx["pending_post_order_confirm"] = None
                await mvp_engine._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": "Dạ vâng, em vẫn giữ nguyên các đơn hàng hiện tại cho anh/chị ạ!",
                    "business_state": "CONSULTING",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }

        # 2A-2. Bot vừa xin SĐT/địa chỉ mới cho đơn đã chốt: tin kế tiếp chỉ cần gửi đúng thông tin đó
        if p_action in ("AWAIT_NEW_PHONE", "AWAIT_NEW_ADDR") and pending.get("order_id"):
            oid_w = str(pending["order_id"])
            if p_action == "AWAIT_NEW_PHONE":
                ph_new = find_valid_phone(message)
                synth = f"đổi sđt sang {ph_new} (đơn {oid_w})" if ph_new else ""
            else:
                addr_like = len(message.strip()) >= 8 and "?" not in message and (
                    re.search(r"\d", message) or re.search(r"\b(?:phuong|quan|huyen|duong|xa|thi tran|thanh pho|tinh|tp|ap|thon|khom)\b", raw_norm)
                )
                synth = f"đổi địa chỉ sang {message.strip()} (đơn {oid_w})" if addr_like else ""
            ctx["pending_post_order_confirm"] = None
            await mvp_engine._save_ctx(session_id, ctx)
            return await try_handle_post_order_turn(
                session_id=session_id, message=synth or message, ctx=ctx, catalog=catalog, promotions=promotions,
                storage=storage, sheets_store=sheets_store, mvp_engine=mvp_engine,
            )

        # 2B. Khách bấm Từ chối / Giữ nguyên đơn cũ ở bước xác nhận 1 bước
        if _POST_CONFIRM_NO_RE.search(raw_norm) or raw_norm in ("khong", "thoi", "giu nguyen"):
            oid_keep = str(pending.get("order_id") or "")
            ctx["pending_post_order_confirm"] = None
            await mvp_engine._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": f"Dạ vâng, em vẫn giữ nguyên đơn hàng {oid_keep} như cũ cho anh/chị ạ! Anh/chị cần hỗ trợ thêm gì cứ nhắn em nhé.",
                "business_state": "CONSULTING",
                "reference_id": oid_keep or None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 2C. Khách bấm Đồng ý / Xác nhận ở bước xác nhận 1 bước
        is_yes = bool(
            _POST_CONFIRM_YES_RE.search(raw_norm)
            or (_POST_CONFIRM_YES_LOOSE_RE.match(said_norm) and not _POST_CONFIRM_NEG_RE.search(raw_norm))
            or raw_norm in ("dong y", "ok", "oke", "vang", "dung", "dung roi", "xac nhan", "co", "sua luon", "huy luon")
            # "ok cảm ơn shop, để đợt sau mình đặt lại" khi bot vừa hỏi xác nhận hủy: đồng ý hủy
            or p_action == "CONFIRM_CANCEL" and bool(re.match(r"(?:ok|oke|okay|u|uh|vang|da|duoc|dong y)\b", raw_norm))
            and bool(re.search(r"\b(?:dot sau|lan sau|de sau|hom khac|dip khac)\b|\bdat lai\b", raw_norm)) and not _POST_CONFIRM_NEG_RE.search(raw_norm)
        )
        if is_yes and pending.get("order_id"):
            target_oid = str(pending["order_id"])
            if p_action == "CONFIRM_CANCEL":
                old_ord_before = await storage.get_confirmed_order_by_id(target_oid)
                old_tot = int(old_ord_before["total_vnd"]) if old_ord_before else 0

                def _cancel_mut(rec: dict[str, Any]) -> dict[str, Any]:
                    rec["order_status"] = "CANCELLED"
                    return rec

                res = await _apply_confirmed_order_mutation_and_sync(
                    storage=storage,
                    sheets_store=sheets_store,
                    mvp_engine=mvp_engine,
                    ctx=ctx,
                    session_id=session_id,
                    order_id=target_oid,
                    action_type="CANCEL_ORDER",
                    change_summary=f"Trạng thái: {old_ord_before['order_status'] if old_ord_before else 'NEW'} → CANCELLED",
                    user_request=f"Hủy đơn hàng {target_oid}",
                    mutator_fn=_cancel_mut,
                    success_reply_builder=lambda u, _r: (
                        f"Dạ em đã hủy thành công đơn hàng {target_oid} trên hệ thống theo yêu cầu của anh/chị rồi ạ "
                        "(nếu đổi ý ngay lập tức anh/chị có thể bấm Hoàn tác bên dưới). "
                        + ("Em cảm ơn anh/chị, khi nào cần đặt lại anh/chị cứ nhắn em nhé!" if re.search(r"\b(?:cam on|thank|thanks|tks)\b", normalize_vn(message)) else "Khi nào muốn đặt mẫu khác anh/chị cứ nhắn em nhé!")
                    ),
                    allow_undo_button=True,
                )
                if res.get("business_state") == "POST_ORDER_UPDATED" and old_ord_before:
                    await sync_customer_profile_on_order(
                        storage=storage,
                        sheets_store=sheets_store,
                        customer_name=old_ord_before["customer_name"],
                        customer_phone=old_ord_before["customer_phone"],
                        shipping_address=old_ord_before["shipping_address"],
                        order_total_delta_vnd=-old_tot,
                        order_count_delta=-1,
                    )
                return res

            if p_action == "CONFIRM_CROSS_ZONE_ADDR":
                new_addr = str(pending["new_address"])
                old_addr = str(pending.get("old_address") or "")
                new_zone_lbl = str(pending.get("new_zone_label") or "")

                def _addr_mut(rec: dict[str, Any]) -> dict[str, Any]:
                    rec["shipping_address"] = new_addr
                    rec["shipping_fee_vnd"] = "CAN_XAC_NHAN"
                    return rec

                res = await _apply_confirmed_order_mutation_and_sync(
                    storage=storage,
                    sheets_store=sheets_store,
                    mvp_engine=mvp_engine,
                    ctx=ctx,
                    session_id=session_id,
                    order_id=target_oid,
                    action_type="CHANGE_ADDRESS_ZONE",
                    change_summary=f"Địa chỉ: '{old_addr}' → '{new_addr}'",
                    user_request=f"Đổi địa chỉ đơn {target_oid} sang {new_addr}",
                    mutator_fn=_addr_mut,
                    success_reply_builder=lambda u, _r: (
                        f"Dạ em đã cập nhật địa chỉ nhận hàng của đơn {target_oid} từ '{old_addr}' → '{new_addr}' rồi ạ!\n"
                        f"- Giao nhận mới: {new_zone_lbl}."
                    ),
                )
                if res.get("business_state") == "POST_ORDER_UPDATED":
                    ord_after = await storage.get_confirmed_order_by_id(target_oid)
                    if ord_after:
                        await sync_customer_profile_on_order(
                            storage=storage,
                            sheets_store=sheets_store,
                            customer_name=ord_after["customer_name"],
                            customer_phone=ord_after["customer_phone"],
                            shipping_address=new_addr,
                            fb_psid=str(ctx.get("fb_psid") or ""),
                            web_visitor_hash=str(ctx.get("web_visitor_hash") or ""),
                        )
                return res

            if p_action == "CONFIRM_REPRICE_ITEMS":
                new_items = list(pending["new_items"])
                old_summary = str(pending.get("old_items_summary") or "")
                old_total = int(pending.get("old_total_vnd") or 0)
                new_sub = int(pending["new_subtotal_vnd"])
                new_disc = int(pending["new_discount_vnd"])
                new_total = int(pending["new_total_vnd"])
                new_vcode = str(pending.get("new_voucher_code") or "")
                new_summary = str(pending["new_items_summary"])

                def _items_mut(rec: dict[str, Any]) -> dict[str, Any]:
                    rec["items"] = new_items
                    rec["items_json"] = json.dumps(new_items, ensure_ascii=False)
                    rec["items_summary"] = new_summary
                    rec["subtotal_vnd"] = new_sub
                    rec["discount_vnd"] = new_disc
                    rec["voucher_code"] = new_vcode
                    rec["total_vnd"] = new_total
                    return rec

                res = await _apply_confirmed_order_mutation_and_sync(
                    storage=storage,
                    sheets_store=sheets_store,
                    mvp_engine=mvp_engine,
                    ctx=ctx,
                    session_id=session_id,
                    order_id=target_oid,
                    action_type="CHANGE_ITEMS_REPRICE",
                    change_summary=f"Sản phẩm/Tổng tiền: '{old_summary}' ({_fmt_vnd(old_total)}) → '{new_summary}' ({_fmt_vnd(new_total)})",
                    user_request=f"Cập nhật sản phẩm đơn {target_oid}",
                    mutator_fn=_items_mut,
                    success_reply_builder=lambda u, _r: (
                        f"Dạ em đã cập nhật đơn hàng {target_oid} thành công ạ:\n"
                        f"- Chi tiết mới: {public_items_text((u or {}).get('items'), new_summary)}\n"
                        f"- Tổng tiền thanh toán: {_fmt_vnd(old_total)} → {_fmt_vnd(new_total)}"
                    ),
                )
                if res.get("business_state") == "POST_ORDER_UPDATED":
                    ord_after = await storage.get_confirmed_order_by_id(target_oid)
                    if ord_after:
                        await sync_customer_profile_on_order(
                            storage=storage,
                            sheets_store=sheets_store,
                            customer_name=ord_after["customer_name"],
                            customer_phone=ord_after["customer_phone"],
                            shipping_address=ord_after["shipping_address"],
                            order_total_delta_vnd=(new_total - old_total),
                        )
                return res

            if p_action == "CONFIRM_PROBE_APPLY" and pending.get("probe_command"):
                cmd_msg = str(pending["probe_command"])
                ctx["pending_post_order_confirm"] = None
                await mvp_engine._save_ctx(session_id, ctx)
                return await try_handle_post_order_turn(
                    session_id=session_id,
                    message=cmd_msg,
                    ctx=ctx,
                    catalog=catalog,
                    promotions=promotions,
                    storage=storage,
                    sheets_store=sheets_store,
                    mvp_engine=mvp_engine,
                )

    # 3. TÌNH HUỐNG 9: MUA THÊM SẢN PHẨM MỚI -> LUÔN NHƯỜNG CHO MVP_ENGINE TẠO ĐƠN NHÁP MỚI ĐỘC LẬP
    if _BUY_MORE_NEW_ORDER_RE.search(combined_norm) and not _MODIFY_ORDER_ITEMS_RE.search(combined_norm):
        return None

    # 4. KIỂM TRA XEM TIN NHẮN CÓ PHẢI LÀ YÊU CẦU TÁC ĐỘNG ĐƠN ĐÃ CHỐT KHÔNG
    explicit_oid_m = ORDER_ID_EXTRACT_RE.search(message)
    explicit_oid = explicit_oid_m.group(1).upper() if explicit_oid_m else None

    v_code_turn, _ = extract_voucher_action_from_message(message, promotions)
    has_new_purchase_verb = bool(
        re.search(r"\b(?:dat|mua|lay|len don|tao don)\s+(?:cho\s+(?:minh|anh|chi|em)\s+)?\d+\b", combined_norm)
        or any(p in combined_norm for p in ("cho minh dat", "cho anh dat", "cho chi dat", "muon dat"))
    )

    wants_cancel = bool(_CANCEL_CONFIRMED_RE.search(combined_norm))
    wants_schedule = bool(_DELIVERY_SCHEDULE_RE.search(combined_norm))
    wants_note = bool(_DELIVERY_NOTE_RE.search(combined_norm)) and not _COMPLAINS_TEXT_RE.search(combined_norm)  # "sao ghi chú nhiều đọc rối" là góp ý cách trình bày, không phải ghi chú giao hàng
    wants_bank = bool(_SWITCH_TO_BANK_RE.search(combined_norm))
    wants_cod = bool(_SWITCH_TO_COD_RE.search(combined_norm))
    wants_phone_edit = bool(_EDIT_PHONE_RE.search(combined_norm))
    wants_addr_edit = bool(_EDIT_ADDRESS_RE.search(combined_norm))
    new_name = _new_recipient_name(message) if _EDIT_NAME_RE.search(raw_norm) else None
    wants_item_mod = bool(_MODIFY_ORDER_ITEMS_RE.search(combined_norm)) and not has_new_purchase_verb
    wants_voucher = bool(v_code_turn) and not has_new_purchase_verb
    is_tracking_shipper_query = bool(re.search(r"\b(?:dang toi dau|vi tri shipper|tra cuu don hang|kiem tra don hang)\b", combined_norm))
    wants_status_check = bool(
        (not is_tracking_shipper_query)
        and (_ORDER_STATUS_CHECK_RE.search(combined_norm) or (explicit_oid and not has_new_purchase_verb))
    )
    wants_tracking = bool(_TRACKING_RE.search(raw_norm)) and not explicit_oid

    any_post_order_signal = (
        wants_cancel
        or wants_schedule
        or wants_note
        or wants_bank
        or wants_cod
        or wants_phone_edit
        or new_name
        or wants_addr_edit
        or wants_item_mod
        or wants_voucher
        or wants_status_check
        or wants_tracking
    )
    if not any_post_order_signal:
        return None

    # Lấy danh sách đơn hàng đã chốt gắn với phiên hoặc khách hàng này
    prof = await resolve_customer_profile(
        storage=storage,
        sheets_store=sheets_store,
        fb_psid=str(ctx.get("fb_psid") or "") or None,
        web_visitor_hash=str(ctx.get("web_visitor_hash") or "") or None,
    )
    known_phone = str(prof["customer_phone"]) if prof else None
    session_orders: list[dict[str, Any]] = []
    if hasattr(storage, "list_session_confirmed_orders"):
        session_orders = await storage.list_session_confirmed_orders(
            session_id,
            customer_phone=known_phone,
            fb_psid=str(ctx.get("fb_psid") or "") or None,
        )
        # Đơn chỉ trùng SĐT mà khác tên người nhận là đơn của người khác: không đưa ra cho khách này
        own_name = normalize_vn(str((prof or {}).get("customer_name") or ""))
        own_psid = str(ctx.get("fb_psid") or "")
        session_orders = [
            o for o in session_orders
            if str(o.get("session_id") or "") == str(session_id)
            or (own_psid and str(o.get("customer_psid") or "") == own_psid)
            or (own_name and normalize_vn(str(o.get("customer_name") or "")) == own_name)
        ]

    target_order: dict[str, Any] | None = None
    if explicit_oid:
        target_order = await storage.get_confirmed_order_by_id(explicit_oid)
        if target_order is None:
            csv_o = sheets_store.find_order_by_id(explicit_oid)
            if csv_o:
                target_order = await storage.upsert_confirmed_order_record(csv_o)
        if target_order is None:
            return {
                "status": "ok",
                "reply": f"Dạ em kiểm tra chưa thấy mã đơn hàng {explicit_oid} trên hệ thống. Anh/chị kiểm tra lại mã đơn hoặc SĐT đặt hàng giúp em nhé ạ!",
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
    else:
        if wants_tracking and not (wants_cancel or wants_item_mod or wants_addr_edit or wants_phone_edit):
            latest = session_orders[0] if session_orders else None
            if latest is None:
                track = "Dạ anh/chị cho em xin mã đơn hoặc số điện thoại đặt hàng, em nhờ nhân viên kiểm tra rồi báo mình ngay ạ."
            elif latest["order_status"] == "CANCELLED":
                track = "Dạ đơn gần nhất của mình đã hủy rồi ạ. Anh/chị cần đặt lại thì nhắn em nhé."
            else:
                loc = extract_shipping_location_info(str(latest.get("shipping_address") or ""))
                local = bool(loc and loc["zone"] in ("nha_trang_local", "nha_trang_hotel"))
                place = loc["label"] if loc else str(latest.get("shipping_address") or "").split(",")[-1].strip()
                if len(place.split()) > 4 or re.search(r"\d", place):
                    place = ""
                eta = "giao nội thành Nha Trang khoảng 2–4 giờ" if local else f"{'về ' + place if place else 'giao đi tỉnh'} khoảng 2–4 ngày làm việc"
                if latest["order_status"] in ("NEW", "CONFIRMED", "NEW_FACEBOOK"):
                    track = f"Dạ đơn {latest['order_id']} bên em đã nhận, đang chuẩn bị và chưa giao ạ. Thời gian giao {eta.replace('giao ', '', 1)} ạ."
                else:
                    track = f"Dạ đơn của mình đã được ghi nhận, {eta} ạ. Đang giao tới đâu em xin phép kiểm tra rồi báo anh/chị nhé."
            return {
                "status": "ok",
                "reply": track,
                "business_state": "CONSULT_MISSING_FIELD",
                "reference_id": latest["order_id"] if latest else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        if not session_orders:
            if wants_status_check and _ORDER_RECALL_RE.search(combined_norm):
                # Khách hỏi lại đơn cũ nhưng phiên/hồ sơ này chưa có đơn đã chốt -> nói rõ, xin mã đơn (không đoán, không lộ đơn người khác)
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ em chưa thấy đơn hàng nào đã chốt trong cuộc trò chuyện này ạ. "
                        "Anh/chị nhắn giúp em mã đơn (dạng DT-2026xxxx-xxxx) để em tra cứu ngay nhé ạ."
                    ),
                    "business_state": "CONSULT_CLARIFY",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            # Chưa có đơn nào đã chốt trong phiên/hồ sơ -> nhường cho luồng thường xử lý
            return None

        # Chỉ tra cứu trạng thái đơn vừa chốt (không sửa/hủy)
        is_mutation_intent = (
            wants_cancel or wants_schedule or wants_note or wants_bank or wants_cod
            or wants_phone_edit or new_name or wants_addr_edit or wants_item_mod or wants_voucher
        )
        if not is_mutation_intent and wants_status_check:
            latest = session_orders[0]
            note_line = f"\n- Ghi chú giao hàng: {latest['delivery_note']}" if latest.get("delivery_note") else ""
            return {
                "status": "ok",
                "reply": (
                    f"Dạ đơn hàng gần nhất của anh/chị là {latest['order_id']} ({_status_text(latest['order_status'])}):\n"
                    f"- Người nhận: {latest['customer_name']} ({latest['customer_phone']}) – {latest['shipping_address']}\n"
                    f"- Chi tiết: {latest['items_summary']}\n"
                    f"- Tổng thanh toán: {_fmt_vnd(latest['total_vnd'])} ({latest['payment_method']}){note_line}\n"
                    "Dự kiến giao 2–4 giờ tại nội thành Nha Trang hoặc 2–4 ngày làm việc đi tỉnh. Anh/chị cần ghi chú hay hỗ trợ gì thêm cứ nhắn em nhé ạ!"
                ),
                "business_state": "CONSULTING",
                "reference_id": latest["order_id"],
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        unshipped = [o for o in session_orders if o["order_status"] in UNSHIPPED_EDITABLE_ORDER_STATUSES]
        # Chốt chặn 3A: Có >= 2 đơn chưa xuất kho -> BẮT BUỘC hỏi khách chọn đúng mã đơn, tuyệt đối không đoán mò!
        if len(unshipped) >= 2:
            cand_ids = [o["order_id"] for o in unshipped[:4]]
            ctx["pending_post_order_confirm"] = {
                "action": "SELECT_ORDER",
                "original_message": message,
                "candidate_order_ids": cand_ids,
            }
            await mvp_engine._save_ctx(session_id, ctx)
            lines = ["Dạ hiện anh/chị đang có nhiều hơn 1 đơn hàng chưa xuất kho trên hệ thống:"]
            qrs = []
            for idx, uo in enumerate(unshipped[:4], start=1):
                lines.append(f"{idx}. {uo['order_id']}: {public_items_text(uo.get('items'), uo['items_summary'])} – Tổng {_fmt_vnd(uo['total_vnd'])}")
                qrs.append({"label": f"Chọn đơn {uo['order_id']}", "message": uo["order_id"]})
            qrs.append({"label": "Giữ nguyên không sửa nữa", "message": "Giữ nguyên đơn cũ"})
            lines.append("Anh/chị muốn áp dụng thay đổi vừa rồi cho mã đơn nào ạ?")
            return {
                "status": "ok",
                "reply": "\n".join(lines),
                "business_state": "POST_ORDER_SELECT_TARGET",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "quick_replies": qrs,
                "integration_mode": "local_mvp_engine",
            }
        if len(unshipped) == 1:
            target_order = unshipped[0]
        else:
            # Không còn đơn nào chưa xuất kho -> lấy đơn gần nhất (đã PACKING/SHIPPING/COMPLETED/CANCELLED)
            target_order = session_orders[0]

    assert target_order is not None
    oid = target_order["order_id"]

    # Nếu chỉ hỏi kiểm tra đơn cụ thể DT-... mà không có lệnh sửa
    is_mutation_intent = (
        wants_cancel or wants_schedule or wants_note or wants_bank or wants_cod
        or wants_phone_edit or new_name or wants_addr_edit or wants_item_mod or wants_voucher
    )
    if not is_mutation_intent:
        note_line = f"\n- Ghi chú giao hàng: {target_order['delivery_note']}" if target_order.get("delivery_note") else ""
        return {
            "status": "ok",
            "reply": (
                f"Dạ thông tin đơn hàng {oid} ({_status_text(target_order['order_status'])}):\n"
                f"- Người nhận: {target_order['customer_name']} ({target_order['customer_phone']}) – {target_order['shipping_address']}\n"
                f"- Chi tiết: {public_items_text(target_order.get('items'), target_order['items_summary'])}\n"
                f"- Tổng thanh toán: {_fmt_vnd(target_order['total_vnd'])} ({target_order['payment_method']}){note_line}"
            ),
            "business_state": "CONSULTING",
            "reference_id": oid,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": None,
            "images": [],
            "integration_mode": "local_mvp_engine",
        }

    # Chốt chặn 3B: Nếu đơn đã chuyển sang PACKING / SHIPPING / COMPLETED / CANCELLED -> Chặn sửa & đẩy Support
    if target_order["order_status"] not in UNSHIPPED_EDITABLE_ORDER_STATUSES:
        return await _locked_order_handoff_response(
            mvp_engine=mvp_engine,
            session_id=session_id,
            order_rec=target_order,
            user_request=message,
        )

    is_probe = _is_probe_inquiry(message, combined_norm)

    # ==================== XỬ LÝ 8 TÌNH HUỐNG KHI ĐƠN CHƯA XUẤT KHO ====================

    # A. YÊU CẦU HỦY ĐƠN VỪA CHỐT -> Luôn hỏi xác nhận 1 bước
    if wants_cancel:
        ctx["pending_post_order_confirm"] = {
            "action": "CONFIRM_CANCEL",
            "order_id": oid,
        }
        await mvp_engine._save_ctx(session_id, ctx)
        probe_prefix = (
            "Dạ đơn hàng chưa xuất kho thì mình hủy hoàn toàn không mất phí ạ. "
            if is_probe
            else ""
        )
        return {
            "status": "ok",
            "reply": (
                f"{probe_prefix}{'Anh/chị' if probe_prefix else 'Dạ anh/chị'} xác nhận muốn hủy đơn hàng {oid} ({public_items_text(target_order.get('items'), target_order['items_summary'])} – Tổng {_fmt_vnd(target_order['total_vnd'])}) đúng không ạ?"
            ),
            "business_state": "POST_ORDER_AWAIT_CONFIRM",
            "reference_id": oid,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": None,
            "images": [],
            "quick_replies": [
                {"label": f"✅ Xác nhận hủy đơn {oid}", "message": "Xác nhận hủy đơn"},
                {"label": "Giữ lại đơn hàng", "message": "Giữ lại đơn hàng"},
            ],
            "integration_mode": "local_mvp_engine",
        }

    # B. ĐỔI HÌNH THỨC THANH TOÁN (COD <-> CHUYỂN KHOẢN)
    if wants_bank or wants_cod:
        new_pm = "BANK_TRANSFER" if wants_bank else "COD"
        old_pm = target_order.get("payment_method") or "COD"
        pm_vi = {"COD": "Thanh toán khi nhận hàng (COD)", "BANK_TRANSFER": "Chuyển khoản ngân hàng"}
        if is_probe:
            ctx["pending_post_order_confirm"] = {
                "action": "CONFIRM_PROBE_APPLY",
                "order_id": oid,
                "probe_command": f"Đổi giúp mình sang {'chuyển khoản' if new_pm == 'BANK_TRANSFER' else 'COD'} cho đơn {oid}",
            }
            await mvp_engine._save_ctx(session_id, ctx)
            bank_hint = f"\nThông tin TK công ty: {OFFICIAL_BANK_TRANSFER_INFO} (Nội dung: {oid} {target_order['customer_phone']})." if new_pm == "BANK_TRANSFER" else ""
            return {
                "status": "ok",
                "reply": (
                    f"Dạ đơn {oid} hiện chưa xuất kho nên mình đổi sang {pm_vi[new_pm]} hoàn toàn được và tổng tiền không đổi ({_fmt_vnd(target_order['total_vnd'])}) ạ.{bank_hint}\n"
                    f"Anh/chị có muốn em cập nhật luôn cho đơn {oid} không ạ?"
                ),
                "business_state": "POST_ORDER_AWAIT_CONFIRM",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "quick_replies": [
                    {"label": f"Đồng ý đổi sang {pm_vi[new_pm][:18]}", "message": "Đồng ý sửa"},
                    {"label": "Giữ nguyên như cũ", "message": "Giữ nguyên đơn cũ"},
                ],
                "integration_mode": "local_mvp_engine",
            }

        def _pm_mut(rec: dict[str, Any]) -> dict[str, Any]:
            rec["payment_method"] = new_pm
            return rec

        extra_ck = (
            f"\n- Thông tin chuyển khoản: {OFFICIAL_BANK_TRANSFER_INFO}\n"
            f"- Nội dung CK: {oid} {target_order['customer_phone']} (Số tiền: {_fmt_vnd(target_order['total_vnd'])})"
            if new_pm == "BANK_TRANSFER"
            else "\n- Lưu ý: Nếu anh/chị đã lỡ chuyển khoản trước đó thì nhắn em kiểm tra hoàn đối soát với kế toán nhé ạ."
        )
        return await _apply_confirmed_order_mutation_and_sync(
            storage=storage,
            sheets_store=sheets_store,
            mvp_engine=mvp_engine,
            ctx=ctx,
            session_id=session_id,
            order_id=oid,
            action_type="CHANGE_PAYMENT_METHOD",
            change_summary=f"Thanh toán: {old_pm} → {new_pm}",
            user_request=message,
            mutator_fn=_pm_mut,
            success_reply_builder=lambda u, _r: (
                f"Dạ em đã cập nhật hình thức thanh toán của đơn {oid} từ {pm_vi.get(old_pm, old_pm)} → {pm_vi[new_pm]} rồi ạ!{extra_ck}"
            ),
        )

    # C. QUÊN ÁP MÃ GIẢM GIÁ / VOUCHER
    if wants_voucher and v_code_turn:
        v_pol = next((p for p in promotions if p.get("voucher_code") == v_code_turn), None)
        if not v_pol:
            return {
                "status": "ok",
                "reply": f"Dạ mã giảm giá '{v_code_turn}' hiện không tồn tại trên hệ thống ạ. Anh/chị nhắn 'khuyến mãi' để xem các mã đang mở cho đơn {oid} nhé ạ!",
                "business_state": "CONSULTING",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        v_live, v_st = evaluate_promotion_status(v_pol)
        if not v_live:
            st_vi = "đã hết hạn" if v_st == "EXPIRED" else ("chưa tới ngày mở" if v_st == "SCHEDULED" else "đang tạm dừng")
            return {
                "status": "ok",
                "reply": f"Dạ mã '{v_code_turn}' hiện {st_vi} nên chưa áp dụng bổ sung vào đơn {oid} được ạ.",
                "business_state": "CONSULTING",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        promo_eval = evaluate_cart_promotions(target_order["items"], catalog, promotions, voucher_code=v_code_turn)
        if promo_eval["voucher_code"] != v_code_turn:
            reason = promo_eval.get("voucher_notice") or f"Đơn {oid} chưa đủ điều kiện áp dụng mã {v_code_turn}."
            return {
                "status": "ok",
                "reply": f"Dạ chưa áp được mã {v_code_turn} vào đơn {oid} ạ: {reason}",
                "business_state": "CONSULTING",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        old_total = int(target_order["total_vnd"])
        new_total = int(promo_eval["subtotal_after_discount_vnd"])
        new_disc = int(promo_eval["discount_vnd"])
        new_sum = _build_items_summary(target_order["items"], promo_eval)
        saved_diff = old_total - new_total

        if is_probe:
            ctx["pending_post_order_confirm"] = {
                "action": "CONFIRM_PROBE_APPLY",
                "order_id": oid,
                "probe_command": f"Áp giúp mình mã {v_code_turn} vào đơn {oid}",
            }
            await mvp_engine._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    f"Dạ mã {v_code_turn} hợp lệ cho đơn {oid}! Nếu áp mã này, tổng đơn sẽ giảm thêm {_fmt_vnd(max(0, saved_diff))} "
                    f"(từ {_fmt_vnd(old_total)} → còn {_fmt_vnd(new_total)}). Anh/chị có muốn em áp luôn vào đơn {oid} không ạ?"
                ),
                "business_state": "POST_ORDER_AWAIT_CONFIRM",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "quick_replies": [
                    {"label": f"Áp mã {v_code_turn} ngay", "message": "Đồng ý sửa"},
                    {"label": "Giữ nguyên đơn cũ", "message": "Giữ nguyên đơn cũ"},
                ],
                "integration_mode": "local_mvp_engine",
            }

        old_v = target_order.get("voucher_code") or "Không có"

        def _voucher_mut(rec: dict[str, Any]) -> dict[str, Any]:
            rec["voucher_code"] = v_code_turn
            rec["discount_vnd"] = new_disc
            rec["total_vnd"] = new_total
            rec["items_summary"] = new_sum
            return rec

        res = await _apply_confirmed_order_mutation_and_sync(
            storage=storage,
            sheets_store=sheets_store,
            mvp_engine=mvp_engine,
            ctx=ctx,
            session_id=session_id,
            order_id=oid,
            action_type="APPLY_VOUCHER",
            change_summary=f"Voucher: {old_v} ({_fmt_vnd(old_total)}) → {v_code_turn} ({_fmt_vnd(new_total)})",
            user_request=message,
            mutator_fn=_voucher_mut,
            success_reply_builder=lambda u, _r: (
                f"Dạ đơn {oid} chưa xuất kho nên em đã áp bổ sung mã {v_code_turn} thành công cho mình rồi ạ!\n"
                f"- Tổng thanh toán: {_fmt_vnd(old_total)} → giảm còn {_fmt_vnd(new_total)} (tiết kiệm thêm {_fmt_vnd(max(0, saved_diff))})."
            ),
        )
        if res.get("business_state") == "POST_ORDER_UPDATED" and saved_diff != 0:
            await sync_customer_profile_on_order(
                storage=storage,
                sheets_store=sheets_store,
                customer_name=target_order["customer_name"],
                customer_phone=target_order["customer_phone"],
                shipping_address=target_order["shipping_address"],
                order_total_delta_vnd=-saved_diff,
            )
        return res

    # D0. ĐỔI TÊN NGƯỜI NHẬN
    if new_name and not wants_phone_edit and not wants_addr_edit:
        old_name = str(target_order["customer_name"])

        def _name_mut(rec: dict[str, Any]) -> dict[str, Any]:
            rec["customer_name"] = new_name
            return rec

        return await _apply_confirmed_order_mutation_and_sync(
            storage=storage,
            sheets_store=sheets_store,
            mvp_engine=mvp_engine,
            ctx=ctx,
            session_id=session_id,
            order_id=oid,
            action_type="UPDATE_RECIPIENT_NAME",
            change_summary=f"Người nhận: {old_name} → {new_name}",
            user_request=message,
            mutator_fn=_name_mut,
            success_reply_builder=lambda u, _r: f"Dạ em đã đổi người nhận đơn {oid} từ {old_name} thành {new_name} rồi ạ. Số điện thoại và địa chỉ vẫn giữ như cũ.",
        )

    # D. ĐỔI SĐT HOẶC ĐỊA CHỈ NHẬN HÀNG
    if wants_phone_edit or wants_addr_edit:
        new_phone = find_valid_phone(message)
        new_addr = _extract_new_address_for_post_order(message) if wants_addr_edit else None

        if wants_phone_edit and not new_phone and not wants_addr_edit:
            ctx["pending_post_order_confirm"] = {"action": "AWAIT_NEW_PHONE", "order_id": oid}
            await mvp_engine._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": f"Dạ đơn {oid} vẫn chưa xuất kho ạ. Anh/chị nhắn giúp em số điện thoại mới (bắt đầu bằng 0 hoặc 84, ví dụ: Đổi SĐT sang 0905123456) để em cập nhật ngay nhé!",
                "business_state": "CONSULTING",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        if wants_addr_edit and not new_addr and not new_phone:
            ctx["pending_post_order_confirm"] = {"action": "AWAIT_NEW_ADDR", "order_id": oid}
            await mvp_engine._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": f"Dạ đơn {oid} vẫn chưa xuất kho ạ. Anh/chị nhắn giúp em địa chỉ nhận hàng mới chi tiết (kèm quận/huyện, tỉnh/thành) để em cập nhật ngay nhé!",
                "business_state": "CONSULTING",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        if new_addr:
            old_addr = target_order["shipping_address"]
            if not extract_shipping_location_info(new_addr) and "," not in new_addr and "," in str(old_addr) and extract_shipping_location_info(str(old_addr)):
                new_addr = f"{new_addr}, {str(old_addr).split(',', 1)[1].strip()}"  # "17 Quang Trung mới đúng": chỉ sửa số nhà, giữ phường/thành phố cũ
            sub_after = int(target_order["total_vnd"])
            old_bucket, old_fs, _ = classify_shipping_zone_bucket(old_addr, sub_after)
            new_bucket, new_fs, new_zone_lbl = classify_shipping_zone_bucket(new_addr, sub_after)
            zone_or_fee_changed = (
                new_bucket == "UNKNOWN"
                or old_bucket != new_bucket
                or old_fs != new_fs
            )
            if zone_or_fee_changed or is_probe:
                ctx["pending_post_order_confirm"] = {
                    "action": "CONFIRM_CROSS_ZONE_ADDR",
                    "order_id": oid,
                    "old_address": old_addr,
                    "new_address": new_addr,
                    "new_zone_label": new_zone_lbl,
                }
                await mvp_engine._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ đổi địa chỉ đơn {oid} từ '{old_addr}' sang '{new_addr}' sẽ thay đổi khu vực giao nhận:\n"
                        f"- Thời gian & phí ship dự kiến mới: {new_zone_lbl}.\n"
                        "Anh/chị xác nhận đổi sang địa chỉ mới này đúng không ạ?"
                    ),
                    "business_state": "POST_ORDER_AWAIT_CONFIRM",
                    "reference_id": oid,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None,
                    "images": [],
                    "quick_replies": [
                        {"label": "✅ Xác nhận đổi địa chỉ", "message": "Xác nhận đổi"},
                        {"label": "Giữ địa chỉ cũ", "message": "Giữ địa chỉ cũ"},
                    ],
                    "integration_mode": "local_mvp_engine",
                }

        # Cùng khu vực ship & không đổi phí (hoặc chỉ đổi SĐT) -> Cập nhật ngay + nút Hoàn tác
        old_phone = target_order["customer_phone"]
        old_addr = target_order["shipping_address"]
        final_phone = new_phone or old_phone
        final_addr = new_addr or old_addr
        diff_parts = []
        if final_phone != old_phone:
            diff_parts.append(f"SĐT: {old_phone} → {final_phone}")
        if final_addr != old_addr:
            diff_parts.append(f"Địa chỉ: '{old_addr}' → '{final_addr}'")
        diff_str = "; ".join(diff_parts) or "Cập nhật thông tin liên hệ"

        def _contact_mut(rec: dict[str, Any]) -> dict[str, Any]:
            rec["customer_phone"] = final_phone
            rec["shipping_address"] = final_addr
            return rec

        res = await _apply_confirmed_order_mutation_and_sync(
            storage=storage,
            sheets_store=sheets_store,
            mvp_engine=mvp_engine,
            ctx=ctx,
            session_id=session_id,
            order_id=oid,
            action_type="UPDATE_CONTACT_SAME_ZONE",
            change_summary=diff_str,
            user_request=message,
            mutator_fn=_contact_mut,
            success_reply_builder=lambda u, _r: (
                f"Dạ đơn {oid} chưa xuất kho nên em đã cập nhật ngay {diff_str} cho mình rồi ạ!"
            ),
        )
        if res.get("business_state") == "POST_ORDER_UPDATED":
            await sync_customer_profile_on_order(
                storage=storage,
                sheets_store=sheets_store,
                customer_name=target_order["customer_name"],
                customer_phone=final_phone,
                shipping_address=final_addr,
                fb_psid=str(ctx.get("fb_psid") or ""),
                web_visitor_hash=str(ctx.get("web_visitor_hash") or ""),
            )
        return res

    # E. ĐỔI PHÂN LOẠI ĐỒNG GIÁ / TĂNG GIẢM SỐ LƯỢNG / ĐỔI MẪU KHÁC GIÁ
    if wants_item_mod:
        new_items, parse_err = _parse_post_order_items_modification(
            message,
            target_order["items"],
            catalog,
        )
        if parse_err:
            return {
                "status": "ok",
                "reply": parse_err,
                "business_state": "CONSULTING",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }
        if new_items is not None:
            curr_vcode = target_order.get("voucher_code") or None
            promo_eval = evaluate_cart_promotions(new_items, catalog, promotions, voucher_code=curr_vcode)
            new_sub = int(promo_eval["subtotal_vnd"])
            new_disc = int(promo_eval["discount_vnd"])
            new_total = int(promo_eval["subtotal_after_discount_vnd"])
            new_vcode = str(promo_eval["voucher_code"] or "")
            new_summary = _build_items_summary(new_items, promo_eval)

            old_total = int(target_order["total_vnd"])
            old_summary = target_order["items_summary"]
            is_same_price = (new_total == old_total)

            if is_probe or not is_same_price:
                diff = new_total - old_total
                diff_txt = (
                    "đồng giá (không phát sinh thêm chi phí)"
                    if diff == 0
                    else (f"tăng thêm {_fmt_vnd(diff)}" if diff > 0 else f"giảm {_fmt_vnd(abs(diff))}")
                )
                ctx["pending_post_order_confirm"] = {
                    "action": "CONFIRM_REPRICE_ITEMS",
                    "order_id": oid,
                    "old_items_summary": old_summary,
                    "old_total_vnd": old_total,
                    "new_items": new_items,
                    "new_items_summary": new_summary,
                    "new_subtotal_vnd": new_sub,
                    "new_discount_vnd": new_disc,
                    "new_total_vnd": new_total,
                    "new_voucher_code": new_vcode,
                }
                await mvp_engine._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ nếu cập nhật đơn {oid} theo yêu cầu của anh/chị:\n"
                        f"- Hiện tại: {public_items_text(target_order['items'])} ({_fmt_vnd(old_total)})\n"
                        f"- Sau khi đổi: {public_items_text(new_items)} ({_fmt_vnd(new_total)}, chưa gồm phí giao – {diff_txt})"
                        + ("".join(f", tặng kèm {g.get('product_name')} x{g.get('qty', 1)}" for g in promo_eval.get("free_gifts") or [] if g.get("product_name")) + ".\n")
                        + "Anh/chị xác nhận cập nhật đơn theo chi tiết mới này đúng không ạ?"
                    ),
                    "business_state": "POST_ORDER_AWAIT_CONFIRM",
                    "reference_id": oid,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": None,
                    "images": [],
                    "quick_replies": [
                        {"label": "✅ Xác nhận cập nhật đơn", "message": "Xác nhận cập nhật"},
                        {"label": "Giữ nguyên đơn cũ", "message": "Giữ nguyên đơn cũ"},
                    ],
                    "integration_mode": "local_mvp_engine",
                }

            # Đổi phân loại ĐỒNG GIÁ + Lệnh chốt rõ ràng -> Cập nhật ngay + nút Hoàn tác 1 chạm!
            def _same_price_mut(rec: dict[str, Any]) -> dict[str, Any]:
                rec["items"] = new_items
                rec["items_json"] = json.dumps(new_items, ensure_ascii=False)
                rec["items_summary"] = new_summary
                rec["subtotal_vnd"] = new_sub
                rec["discount_vnd"] = new_disc
                rec["voucher_code"] = new_vcode
                rec["total_vnd"] = new_total
                return rec

            return await _apply_confirmed_order_mutation_and_sync(
                storage=storage,
                sheets_store=sheets_store,
                mvp_engine=mvp_engine,
                ctx=ctx,
                session_id=session_id,
                order_id=oid,
                action_type="SWAP_SAME_PRICE_VARIANT",
                change_summary=f"Đổi phân loại đồng giá: '{old_summary}' → '{new_summary}'",
                user_request=message,
                mutator_fn=_same_price_mut,
                success_reply_builder=lambda u, _r: (
                    f"Dạ hai phân loại này đồng giá nên em đã cập nhật ngay đơn {oid} từ '{old_summary}' → '{new_summary}' "
                    f"(tổng tiền giữ nguyên {_fmt_vnd(new_total)}) rồi ạ!"
                ),
            )

    # F. THÊM / SỬA GHI CHÚ GIAO HÀNG HOẶC HẸN NGÀY GIAO / HOÃN GIAO
    if wants_schedule or wants_note:
        note_val = _extract_delivery_note_text(message)
        old_note = (target_order.get("delivery_note") or "").strip()
        action_lbl = "lịch hẹn giao hàng" if wants_schedule else "ghi chú giao hàng"

        if is_probe:
            ctx["pending_post_order_confirm"] = {
                "action": "CONFIRM_PROBE_APPLY",
                "order_id": oid,
                "probe_command": f"Ghi chú giao hàng cho đơn {oid}: {note_val}",
            }
            await mvp_engine._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    f"Dạ bên em giao hàng từ 07:30 – 21:00 tất cả các ngày trong tuần (kể cả T7, CN) và đơn {oid} hiện chưa xuất kho nên hoàn toàn hỗ trợ ghi chú/hẹn lịch giao được ạ.\n"
                    f"Anh/chị có muốn em cập nhật {action_lbl} '{note_val}' vào đơn {oid} luôn không ạ?"
                ),
                "business_state": "POST_ORDER_AWAIT_CONFIRM",
                "reference_id": oid,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "quick_replies": [
                    {"label": f"Cập nhật vào đơn {oid}", "message": "Đồng ý sửa"},
                    {"label": "Giữ nguyên như cũ", "message": "Giữ nguyên đơn cũ"},
                ],
                "integration_mode": "local_mvp_engine",
            }

        merged_note = f"{old_note} | {note_val}".strip(" |") if (old_note and note_val not in old_note) else note_val

        def _note_mut(rec: dict[str, Any]) -> dict[str, Any]:
            rec["delivery_note"] = merged_note
            return rec

        old_disp = f"'{old_note}'" if old_note else "(Trống)"
        return await _apply_confirmed_order_mutation_and_sync(
            storage=storage,
            sheets_store=sheets_store,
            mvp_engine=mvp_engine,
            ctx=ctx,
            session_id=session_id,
            order_id=oid,
            action_type="UPDATE_DELIVERY_SCHEDULE" if wants_schedule else "UPDATE_DELIVERY_NOTE",
            change_summary=f"Ghi chú giao hàng: {old_disp} → '{merged_note}'",
            user_request=message,
            mutator_fn=_note_mut,
            success_reply_builder=lambda u, _r: (
                f"Dạ đơn {oid} hiện chưa xuất kho nên em đã cập nhật {action_lbl} từ {old_disp} → '{merged_note}' cho bộ phận kho & shipper rồi ạ!"
            ),
        )

    return None
