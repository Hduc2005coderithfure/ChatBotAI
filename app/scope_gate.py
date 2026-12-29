"""Cổng phạm vi: đứng trước mọi lớp trả lời và trước Gemini/Qwen.

Trả về một trong ba kết quả cho mỗi tin của khách:
- "pass":    liên quan sản phẩm, chính sách, đơn hàng, khiếu nại, chào hỏi, thông tin nhận hàng,
             hoặc là câu trả lời cho điều bot vừa hỏi -> đi tiếp như cũ.
- "out":     việc ngoài siêu thị -> từ chối đúng một câu, không gọi AI.
- "unclear": gõ bừa, không đọc ra ý -> hỏi lại một câu, để không chặn nhầm khách mua.
Nguyên tắc: phân vân thì cho qua. Chỉ chặn khi thấy rõ một việc ngoài lề và tin không nhắc gì tới hàng của shop.
"""

from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import normalize_vn
from app.followup_answers import _GREET_WORDS

OUT_REPLY = "Dạ em chỉ hỗ trợ sản phẩm và đơn hàng của Siêu thị DT, việc này em xin phép không giúp được ạ."
UNCLEAR_REPLY = "Dạ em chưa hiểu ý anh/chị, anh/chị cần xem sản phẩm hay hỏi về đơn hàng ạ?"
SPAM_REPLY = "Dạ khi nào cần xem hàng hoặc đặt đơn, anh/chị nhắn em nhé."
SPAM_FROM = 3  # từ lần thứ 3 liên tiếp chỉ nhắc ngắn

# Có nhắc tới hàng hoặc việc mua bán của shop -> luôn cho qua (kể cả khi kèm việc ngoài lề, lớp sau tự tách)
_STORE_RE = re.compile(
    r"\b(?:rong nho|rong bien|thach|dtnest|khanest|okinawa|khasea|baby joy|sieu thi dt|dt food|sieuthidt"
    r"|che (?:yen|ngu vi|rong)|sua yen|to yen|hop qua|qua (?:bieu|tang)|bieu|duong phen|khong duong|ko duong|isomalt|dong trung|tu vi hu|ngu vi"
    r"|canxi|taurine|lysine|don hang|don nhap|don cua|ma don|dat hang|dat mua|chot don|len don|huy don|gio hang"
    r"|giao hang|van chuyen|ship|freeship|phi giao|cod|doi tra|hoan tien|khieu nai|nhan vien|tu van vien|voucher|khuyen mai|uu dai"
    r"|giam gia|ma giam|hoa don|vat|san pham|bang gia|hsd|han su dung|nha may|showroom|cua hang|hotline"
    r"|\d+ ?(?:hop|hu|loc|khay|tui|goi|chen|cay|thung|set))\b"
)
_YEN_RE = re.compile(r"(?<!\w)yến(?!\w)", re.IGNORECASE)
_YEN_PLAIN_RE = re.compile(r"\byen\b(?! (?:tam|binh|on|lang|tinh|nghi|giac|vi|xe|ngua|bai|phi)\b)")

# Các nhóm việc ngoài siêu thị. Mỗi nhóm bắt theo loại việc, không theo từng câu.
_OUT_RES: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in (
    # viết mã, máy tính
    r"\b(?:html|css|javascript|js|java|python|php|sql|c\+\+|excel|word|powerpoint|docker|windows|ubuntu|github|source code|ma nguon|lap trinh|thuat toan|fibonacci)\b",
    r"\b(?:viet|lam|sua|chay|go|debug)(?: \w+){0,3} (?:code|phan mem|ung dung|script|chatbot|app|website|trang web)\b(?! (?:cua )?(?:shop|ben (?:em|minh)|sieu thi))",
    # toán, bài tập
    r"\b(?:giai|lam|tinh)(?: \w+){0,3} (?:toan|phuong trinh|bai tap|bai \d+\w*|dao ham|tich phan|giai thua)\b|\b(?:phuong trinh|dao ham|tich phan|giai thua|can bac|bai tap)\b",
    # ngày giờ, thời tiết
    r"\bhom nay (?:la )?(?:thu may|ngay (?:may|bao nhieu|gi)|am lich)\b|\bbay gio (?:la )?may gio\b(?! (?:shop|dong|mo|giao))|\bmay gio roi\b(?! .*\bgiao\b)|\bam lich\b(?=.*\b(?:may|bao nhieu)\b)",
    r"\b(?:thoi tiet|du bao|nhiet do ngoai troi|troi (?:co )?(?:mua|nang|lanh)|bao so \d+)\b|\b(?:chieu|toi|mai|hom nay)\b.{0,25}\bco (?:mua|lanh|nang) khong\b",
    # kiến thức chung, tin tức, người nổi tiếng
    r"\b(?:thu do|dan so|dien tich|quoc gia nao|nuoc nao|tong thong|chu tich nuoc|thu tuong|quoc hoi|chien tranh|lich su viet nam|the ky|vu tru|hanh tinh|trai dat|mat troi|mat trang)\b",
    r"\b(?:ca si|dien vien|showbiz|bo phim|phim gi|xem phim|bai hat|hat (?:mot|1|cho|di|nghe)|nghe nhac|youtube|tiktok|game|lien quan mobile|pubg|free fire)\b",
    r"\b(?:choi|danh|leo rank) (?:lien quan|lol|lmht|co|bai|bong|cau|da banh|the thao)\b|\bdi (?:da (?:cau|bong|banh)|boi loi|nhau (?:khong|hong|hok|di|nao|thoi))\b|^(?:da cau|nhau) (?:khong|hong|hok|di|nao)\b",
    # thể thao, tài chính, may rủi
    r"\b(?:bong da|da banh|da bong|world cup|ngoai hang anh|cau long|doi tuyen|ty so|viet nam (?:thang|thua|da)|messi|ronaldo)\b",
    r"\b(?:gia vang|vang sjc|vang mieng|bitcoin|crypto|coin|chung khoan|co phieu|ty gia|ngoai te|do la my|do singapore|\d+ do (?:la|hom nay|my)|doi \d+ do|lai suat|vay tien|xo so|so xo|vietlott|danh de|lo de|soi cau|xem boi|boi bai|cung hoang dao|phong thuy)\b",
    # viết lách, dịch, kể chuyện
    r"\b(?:lam|viet|sang tac|doc|soan)(?: \w+){0,3} (?:tho|luc bat|bai van|doan van|truyen|status|caption|email|don xin|cv|tieu luan|bai bao)\b|\bbai (?:tho|luc bat|van)\b",
    r"\bke(?: \w+){0,5} (?:chuyen|truyen)\b|\b(?:chuyen|truyen) (?:cuoi|vui|ma|co tich)\b",
    r"\b(?:dich|phien dich)(?: \w+){0,12} (?:sang|tieng) (?:tieng )?(?:anh|viet|trung|han|nhat|phap)\b|\bdich (?:giup|ho|gium|cau|doan)\b",
    # dịch vụ, địa điểm khác
    r"\bquan (?:an|bun|pho|com|ca phe|cafe|nhau|hai san|nuoc|tra sua)\b|\b(?:dat|book|thue|tim) (?:phong|khach san|xe may|xe|taxi|grab|ve)\b|\b(?:ve may bay|vinwonders|cap treo|dat tour|di duong nao|duong nao nhanh|chi duong)\b",
    # số liệu nội bộ
    r"\bai (?:la|dang la) (?:nguoi|vua|chu tich|vo|chong)\b(?! (?:nhan|giao|lien he))|\b(?:the gioi|giau nhat|cao nhat|nghia la gi)\b|\b(?:cong thuc|cach) nau (?!yen|che|rong)",
    r"\b(?:doanh thu|loi nhuan|loi lai|luong nhan vien)\b",
    # mặt hàng khác hẳn
    r"\b(?:ban|mua|co)(?: \w+){0,2} (?:iphone|samsung|dien thoai|laptop|may tinh|xe may|o to|quan ao|giay (?:dep|the thao|chay|da)|dep|vot|son moi|do choi|bat dong san|dat nen|nha dat|thuoc la)\b",
    # tán gẫu, hỏi chuyện riêng của bot
    r"\b(?:nguoi yeu|ny|lam vo|lam chong|hen ho|di (?:an|choi|nhau|uong|ca phe|cafe|xem phim)(?: \w+)? voi (?:anh|chi|minh|em|tui))\b",
))
# Trọn tin chỉ là phép tính: "1 + 1", "100!", "12*5 bằng mấy"
_MATH_RE = re.compile(
    r"^\s*(?:(?:\w+\s+){0,3}?)(?:\d+(?:[.,]\d+)?\s*!|\d+(?:[.,]\d+)?(?:\s*(?:[+*/^:÷]|-|x|cộng|trừ|nhân|chia)\s*\d+(?:[.,]\d+)?)+)\s*(?:=|bằng|là)?\s*(?:mấy|bao nhiêu|nhiêu|\?)?[\s\w?]{0,12}$",
    re.IGNORECASE,
)
_MATH_ASK_RE = re.compile(r"\b(?:bằng (?:mấy|bao nhiêu|nhiêu)|cộng|nhân|chia|trừ|bang may|bang bao nhieu)\b", re.IGNORECASE)
_PLACE_ANSWER_RE = re.compile(r"\b(?:duong|phuong|xa|quan|huyen|tinh|thanh pho|tp|hem|ngo|thon|ap|so nha|chung cu|dia chi|nguoi nhan|ten (?:la|minh|anh|chi|em)|sdt|so dien thoai)\b")
_LETTERS_RE = re.compile(r"[^\W\d_]+")
_VOWELS = set("aeiouy")


def _has_store_word(message: str, norm: str) -> bool:
    if _STORE_RE.search(norm):
        return True
    if _YEN_RE.search(message):
        return True
    return bool(_YEN_PLAIN_RE.search(norm)) and message.isascii()


def _is_gibberish(message: str, norm: str) -> bool:
    """"asdkjh", "qwrtp zxcv", "?????": không có chữ nào đọc được thành tiếng Việt."""
    words = _LETTERS_RE.findall(norm)
    if not words:
        return bool(re.fullmatch(r"[\s?!.,;:*#@%&()\-_/\\~^+=<>|'\"]{4,}", message))
    if re.search(r"\d", norm):
        return False
    long_words = [w for w in words if len(w) >= 5]
    if not long_words or len(long_words) < len(words) / 2:
        return False
    # Tiếng Việt không có từ đơn dài quá 7 chữ cái hay cụm 4 phụ âm liền
    def odd(word: str) -> bool:
        return bool(re.search(r"[^aeiouy]{4,}", word)) or not (set(word) & _VOWELS) or bool(re.fullmatch(r"(\w)\1{4,}", word))
    return all(odd(w) for w in long_words)


_HI_WORDS = {"hi", "hii", "hello", "helo", "hallo", "hey", "alo", "chao"}
_CASUAL_WORDS = _GREET_WORDS | _HI_WORDS | {"b", "iu", "yeu", "dai", "ly", "nha", "nhe", "sop", "ad", "admin"}
# "2 bạn", "2b", "hai shop": viết kiểu "hi bạn", đúng một người được gọi, không kèm gì khác
_TWO_AS_HI_RE = re.compile(r"(?:2|hai) ?(?:b|ban|shop|sop|em|ad|admin|anh|chi)(?: (?:oi|iu|yeu|nha|nhe|a))*")


def reads_two_as_hi(message: str) -> bool:
    return bool(_TWO_AS_HI_RE.fullmatch(normalize_vn(message)))


def is_casual_greeting(message: str) -> bool:
    """Cả tin chỉ là lời chào kiểu nói chuyện: "2 bạn", "hi em iu", "chào b"."""
    words = normalize_vn(message).split()
    if not words or len(words) > 6:
        return False
    return reads_two_as_hi(message) or (bool(set(words) & _HI_WORDS) and set(words) <= _CASUAL_WORDS)


def judge_scope(message: str, *, waiting_for_info: bool = False) -> str:
    """waiting_for_info: bot vừa xin tên/SĐT/địa chỉ hoặc vừa hỏi khách một câu."""
    message = (message or "").strip()
    norm = normalize_vn(message)
    if not message or "[TEST_" in message:
        return "pass"
    if re.search(r"(?<!\d)0\d{8,10}(?!\d)", re.sub(r"[\s.\-]", "", message)) or _has_store_word(message, norm):
        return "pass"
    if _MATH_RE.match(message) and (re.search(r"[+*÷=^!]", message) or _MATH_ASK_RE.search(message)):
        return "out"
    if waiting_for_info and _PLACE_ANSWER_RE.search(norm):
        return "pass"
    if any(p.search(norm) for p in _OUT_RES):
        return "out"
    if _is_gibberish(message, norm):
        return "unclear"
    return "pass"


def scope_reply(kind: str, ctx: dict[str, Any], viewing: str = "") -> str:
    """Câu trả lời cho tin bị chặn; tự đếm số lần liên tiếp trong ctx."""
    count = int(ctx.get("off_scope_count") or 0) + 1
    ctx["off_scope_count"] = count
    if count >= SPAM_FROM:
        return SPAM_REPLY
    if kind == "unclear":
        return UNCLEAR_REPLY
    return OUT_REPLY + (f" Anh/chị xem tiếp {viewing} chứ ạ?" if viewing and count == 1 else "")
