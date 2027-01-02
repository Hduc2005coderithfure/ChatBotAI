"""
Bộ tra cứu có cấu trúc (Structured Lookup) và kiểm soát quy tắc tư vấn cho MVP Siêu thị DT (sieuthidt.com).
Hỗ trợ:
- Tìm sản phẩm theo toàn bộ 45 mã hàng chính thức (DT-YDT70, KN-YDP70, CYRN, TTRN, BJVVQ...),
  tên, từ khóa không dấu/có dấu, danh mục và khoảng ngân sách VND.
- Kèm theo đường dẫn ảnh đại diện (image_url) và bộ sưu tập ảnh (gallery_urls) cho từng sản phẩm & chính sách.
- Phát hiện câu hỏi chữa bệnh / điều trị y khoa để áp dụng quy tắc chỉ nêu thông tin công bố.
- Phát hiện trường dữ liệu bị thiếu để báo rõ và đề nghị chuyển nhân viên.
- Giải quyết đại từ tham chiếu lượt trước ("loại đầu tiên", "sản phẩm đó", ...) theo từng session_id độc lập.
"""

from __future__ import annotations

import csv
from difflib import SequenceMatcher
from functools import lru_cache
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_BASE_PROJECT_DIR = Path(__file__).resolve().parent.parent
_CONTEXT_RULES_CACHE: dict[str, Any] = {"mtime": -1.0, "path": "", "data": None}

DEFAULT_SLANG_MAP: dict[str, str] = {
    "bn": "bao nhieu tien",
    "bnhiu": "bao nhieu tien",
    "bnh": "bao nhieu tien",
    "khanet": "khanest",
    "dtnes": "dtnest",
    "duog": "duong",
    "bnhieu": "bao nhieu tien",
    "nhiu": "nhieu",
    "ko": "khong",
    "hok": "khong",
    "khum": "khong",
    "hong": "khong",
    "sp": "san pham",
    "dc": "duoc",
    "dk": "duoc",
    "fs": "freeship mien phi van chuyen",
    "freeship": "mien phi van chuyen",
    "ck": "chuyen khoan",
    "ib": "tu van",
    "inbox": "tu van",
    "rep": "tu van",
    "sdt": "so dien thoai",
    "nsx": "quy trinh san xuat",
    "hsd": "bao quan",
}

STOPWORDS_VN = {
    "anh", "chi", "em", "minh", "toi", "shop", "sieu", "thi", "dt", "cho", "hoi",
    "co", "khong", "la", "gi", "cua", "va", "hoac", "nhu", "the", "nao", "sao",
    "giup", "voi", "nhe", "nha", "a", "da", "vui", "long", "muon", "can", "tim",
    "hieu", "gioi", "thieu", "nhung", "cac", "may", "dong",
    "mua", "xem", "loai", "san", "pham", "mon", "hop", "tui", "chai", "hu", "lon",
    "bao", "nhieu", "tien", "vay", "duoc", "khach", "ben", "nay", "do", "ay", "hinh", "anh", "kem",
}

MEDICAL_PATTERNS = [
    "chua benh",
    "chua khoi",
    "tri benh",
    "tri dut diem",
    "dieu tri",
    "thay thuoc",
    "thay the thuoc",
    "giam lieu thuoc",
    "khoi han",
    "khoi mat ngu",
    "khoi tieu duong",
    "benh tieu duong",
    "tieu duong tuyp",
    "tieu duong thai ky",
    "tiem insulin",
    "ha duong huyet",
    "dai thao duong",
    "cao huyet ap",
    "huyet ap cao",
    "benh gut",
    "benh gout",
    "mat ngu kinh nien",
    "mat ngu man tinh",
    "suy nhuoc than kinh",
    "sot cao",
    "tieu chay",
    "tuyen giap",
    "cuong giap",
    "buou co",
    "dau da day",
    "viem da day",
    "xuong khop",
    "ung thu",
    "ungthu",
    "hoa tri",
    "xa tri",
    "tieu duong",
    "chua duoc benh",
    "chua khoi benh",
    "tri ung thu",
    "chua ung thu",
    "gan nhiem mo",
    "mau nhiem mo",
    "uong bao lau thi khoi",
]

OUT_OF_SCOPE_POLICY_HINTS = [
    "hoa don vat",
    "hoa don do",
    "xuat vat",
    "xuat hoa don cong ty",
    "in logo",
    "logo rieng",
    "dai ly",
    "phan phoi doc quyen",
    "von nhap si",
    "chiet khau si",
    "bang chiet khau",
    "hop dong si",
    "tra gop",
    "the tin dung",
    "momo tra sau",
    "vi momo",
    "visa quoc te",
    "the visa",
    "paypal",
    "nhuong quyen",
    "tuyen dung",
    "saffron",
    "nhuy hoa nghe tay",
    "nhan sam han quoc",
    "collagen",
    "yen collagen",
    "yen sao collagen",
    "huyet yen",
    "yen huyet",
    "linh chi",
    "nhung huou",
    "nuoc yen lon",
    "ruou vang",
    "gio qua tet ket hop",
    "tich diem thanh vien",
    "thu doi vo hu",
    "vo hu thuy tinh",
    "kich thuoc dai rong cao",
    "bao nhieu cm",
    "lotte mart",
    "aeon mall",
    "he thong sieu thi",
    "rong bien say",
    "bun khoang",
    "my pham ania",
    "skin nest",
]

ATTRIBUTE_PATTERNS: dict[str, list[str]] = {
    "price": ["gia", "bao nhieu tien", "don gia", "muc gia"],
    "in_stock": ["con hang", "het hang", "con khong", "san hang", "het chua"],
    "ingredients": ["thanh phan", "nguyen lieu", "lam tu gi", "chua gi", "isomalt la gi"],
    "published_benefits": ["cong dung", "tac dung", "loi ich", "dung de lam gi"],
    "usage_guide": ["cach dung", "huong dan su dung", "su dung", "pha the nao", "uong the nao", "cach an"],
    "storage_guide": ["bao quan", "cat giu", "de duoc bao lau", "mo nap"],
}

ATTRIBUTE_LABELS_VI: dict[str, str] = {
    "in_stock": "tình trạng hàng",
    "ingredients": "thành phần",
    "published_benefits": "công dụng công bố",
    "usage_guide": "hướng dẫn sử dụng",
    "storage_guide": "cách bảo quản",
}

CATEGORY_SYNONYMS: dict[str, list[str]] = {
    "Yến chưng DTNest": ["yen sao", "to yen", "yen chung", "dtnest", "dong trung", "tu vi", "duong phen", "khong duong", "isomalt", "dinh duong", "boi bo"],
    "Yến chưng KhaNest": ["khanest", "yen khanest", "tiet kiem"],
    "Hộp quà Yến sào": ["hop qua", "qua bieu", "qua tang", "tham benh", "tham nguoi om", "yen tho"],
    "Chè Tổ Yến DTNest": ["che yen", "che to yen", "ngu vi", "chen yen", "premium"],
    "Rong nho & Thạch Okinawa": ["rong nho", "okinawa", "khasea", "thach", "thach thanh", "thach mem", "an vat", "huu co"],
    "Sản phẩm Trẻ em": ["tre em", "cho be", "sua yen", "yen sua", "baby joy", "nuoc trai cay", "canxi", "taurine", "lysine"],
}

# Cụm diễn đạt thực tế thường gặp được chuẩn hóa về các cụm đã có trong
# keywords/tên danh mục. Đây là lớp truy xuất tri thức, không phải dữ liệu
# để AI tự suy luận thêm về công dụng hay chính sách.
QUERY_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("đổi trả", "đổi hàng", "trả hàng", "hoàn tiền", "refund", "hàng lỗi", "giao sai", "bể vỡ"),
    ("phí ship", "tiền ship", "ship bao nhiêu", "phí giao hàng", "phí vận chuyển", "freeship", "miễn ship"),
    ("ship hàng", "giao hàng", "gửi hàng", "vận chuyển", "bao lâu nhận", "khi nào tới", "giao tới nhà"),
    ("thanh toán", "trả tiền", "trả bằng gì", "cod", "thu hộ", "chuyển khoản", "tiền mặt", "quét qr"),
    ("địa chỉ", "ở đâu", "chỗ nào", "nhà máy ở đâu", "showroom ở đâu", "hotline", "liên hệ"),
    ("giờ mở cửa", "mấy giờ mở", "mấy giờ đóng", "mở cửa đến mấy giờ", "mở cửa tới mấy giờ", "mở cửa mấy giờ", "giờ hoạt động", "mở cửa lúc nào"),
    ("tham quan", "đi xem nhà máy", "đến nhà máy", "đoàn tham quan", "đăng ký tham quan"),
    ("chứng nhận", "giấy chứng nhận", "đạt tiêu chuẩn gì", "iso", "haccp", "hữu cơ", "halal", "gmp"),
    ("quy trình sản xuất", "sản xuất thế nào", "làm ra sao", "các công đoạn", "quy trình làm yến"),
    ("thành phần", "nguyên liệu", "làm từ gì", "có những gì", "gồm những gì"),
    ("cách dùng", "cách sử dụng", "dùng thế nào", "uống thế nào", "ăn thế nào", "liều dùng"),
    ("bảo quản", "bảo quản sao", "cất giữ", "mở nắp rồi"),
    ("trẻ em", "trẻ nhỏ", "cho bé", "dành cho bé", "bé uống", "bé ăn"),
    ("quà biếu", "quà tặng", "biếu tặng", "đi thăm bệnh", "tặng người thân"),
    ("rong nho", "rong biển", "snack rong", "đồ ăn vặt", "ăn vặt"),
)


def load_context_rules() -> dict[str, Any]:
    """Đọc từ điển ngữ cảnh AI từ data/ai_training/context_rules.json hoặc seed/context_rules.json (có cache theo mtime)."""
    candidates = [
        _BASE_PROJECT_DIR / "data" / "ai_training" / "context_rules.json",
        _BASE_PROJECT_DIR / "seed" / "context_rules.json",
    ]
    for path in candidates:
        if path.exists():
            try:
                mtime = path.stat().st_mtime
                if _CONTEXT_RULES_CACHE["path"] == str(path) and _CONTEXT_RULES_CACHE["mtime"] == mtime and _CONTEXT_RULES_CACHE["data"]:
                    return _CONTEXT_RULES_CACHE["data"]
                data = json.loads(path.read_text(encoding="utf-8"))
                _CONTEXT_RULES_CACHE["path"] = str(path)
                _CONTEXT_RULES_CACHE["mtime"] = mtime
                _CONTEXT_RULES_CACHE["data"] = data
                return data
            except Exception:
                continue
    return {
        "slang_abbreviations": DEFAULT_SLANG_MAP,
        "customer_personas": [],
        "synonym_groups": [list(g) for g in QUERY_SYNONYM_GROUPS],
    }


_NUM_TENS = {"hai": 20, "ba": 30, "bốn": 40, "năm": 50, "sáu": 60, "bảy": 70, "tám": 80, "chín": 90}
_YEN_LINE_WORDS = r"(?:yến\s+)?(?:đường|tứ|đông|không|trẻ|canxi|taurine)"
_ORDER_TYPO_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p, re.IGNORECASE), r)
    for p, r in (
        # Sai chính tả / giọng nói thường gặp khi nhắn đặt hàng
        (r"\bđặc(?=\s+(?:cho\s+\w+\s+)?\d)", "đặt"), (r"\bhôp\b", "hộp"), (r"\bhủ\b(?!\s+tiếu)", "hũ"),
        (r"(?<=\d )lốt\b", "lốc"), (r"\bphèng\b", "phèn"), (r"\byếng\b", "yến"), (r"\bkhôg\b", "không"),
        (r"\bcan\s+xi\b", "canxi"), (r"\bđông\s+(?:chùng|trùn|chùn)\b", "đông trùng"), (r"\bđtht\b", "đông trùng hạ thảo"),
        (r"\buốn\b(?=\s+(?:yến|sao|lúc|khi|mấy|thế|như|được))", "uống"), (r"\bchẻ\s+em\b", "trẻ em"),
        (r"\bnhứt\b", "nhất"), (r"\bthàng\b(?=\s+\d)", "thành"), (r"\bxang\b", "sang"), (r"\btặn\b", "tặng"),
        (r"\bchốc(?=\s+(?:đơn|luôn))", "chốt"), (r"\bchụt\b", "chục"), (r"\bbõ\b", "bỏ"), (r"\brông\s+nho\b", "rong nho"),
        (r"(?<=\d )tủi\b", "tuổi"), (r"\bmả(?=\s+[A-Z]+\d)", "mã"),
        # Viết tắt
        (r"\bđp\b", "đường phèn"), (r"\bntn\b", "như thế nào"), (r"\bsl\b", "số lượng"), (r"\bmik\b", "mình"),
        (r"\bnhiu\b", "nhiêu"), (r"\bgiá\s+(?:nhiêu|bn)\b", "giá bao nhiêu"), (r"\b(gì|có|tặng)\s+j\b", r"\1 gì"), (r"(?<=\d )hq\b", "hộp quà"),
        (r"\brn(?=\s+\d{3}\s*g)", "rong nho"), (r"\bKN\b(?!-)", "KhaNest"),
        (rf"(?<!siêu thị )(?<!-)\bDT\b(?!-)(?=\s+{_YEN_LINE_WORDS})", "DTNest"),
        (r"(?<=đường )DT\b(?!-)|(?<=đường phèn )DT\b(?!-)|(?<=tứ vị )DT\b(?!-)", "DTNest"),
        # Tiếng địa phương (chỉ đổi khi gõ có dấu để không đụng tên người, địa chỉ)
        (r"\b(ở|chỗ|bên)\s+mô\b", r"\1 đâu"), (r"\b(loại|cái|món|hộp|hũ|hàng)\s+mô\b", r"\1 nào"), (r"\b(?:rứa|dzậy|zậy|dậy(?=\s*[?.!]|\s*$))", "vậy"),
        (r"\b(?:hông|hổng)\b(?!\s+\d)", "không"), (r"(?<!le )(?<!lê )(?<!thi )(?<!thị )\bhong(?=\s*(?:[?.!,]|$|(?:vay|em|con|co|shop|ban|chau)\b))", "không"), (r"\bkhác chi\b", "khác gì"), (r"\blà chi\b", "là gì"), (r"\bchừng nớ\b", "nhiêu đó"),
        (r"\bbao tiền\b", "bao nhiêu tiền"), (r"\bbây nhiêu(?=\s+(?:phút|tiền|ngày|hũ))", "bao nhiêu"), (r"\bloại ni\b", "loại này"),
        (r"\b(?:loại|cỡ)\s+(?:ký|kí|ki|kilo)\b", "loại 1kg"),
        # Động từ đặt hàng kiểu khác ở đầu câu: "Dành mình 2 hũ…", "Cột cho chị 1 túi…", "Em cần 2 hộp…"
        (r"^(?:dành|cột|gom|để)\s+(?:cho\s+)?(mình|chị|em|anh|tôi|tui)\b(?=\s+\d+\s+(?:hũ|hộp|lốc|khay|gói|túi|chén|thố|zip))", r"lấy cho \1"),
        (r"^((?:em|mình|tôi|tui|chị|anh)\s+)cần(?=\s+\d+\s+(?:hũ|hộp|lốc|khay|gói|túi|chén|thố|zip))", r"\1lấy"),
        (r"^(?=\d+\s+(?:hũ|hộp|lốc|khay|gói|túi|chén|thố|zip)\b[^?]*\bcho\s+(?:mình|em|chị|anh|tôi|tui)\b)", "lấy "),  # "2 hũ … cho mình"
        # Nối nhiều món trong một câu
        (r"\s+(?:với|vs|\+)\s+(?=\d+\s+(?:hộp|hũ|lốc|khay|thạch|túi|gói|chén|thố))", " và "),
        (r"\b(\d+)\s+thạch(?:\s+rong\s+nho)?\s+3\s+vị\b", r"\1 hộp thạch rong nho 3 vị"),
        (r"\bhộp\s+thạch\s+3\s+vị\b", "hộp thạch rong nho 3 vị"),
    )
)


def spell_money(message: str) -> str:
    """Tiền nói miệng thành số: "3 trăm" -> "300k", "trăm rưỡi" -> "150k", "1 xị" -> "100k", "từ 200 đến 300k" -> "từ 200k đến 300k"."""
    t = unicodedata.normalize("NFC", message or "")
    t = re.sub(r"(?i)\b(?:(\d|một|mot|hai|ba|bốn|bon|năm|nam) )?xị\b", lambda m: f"{_HUNDREDS.get((m.group(1) or '1').lower(), 1)}00k", t)
    t = re.sub(r"(?i)\b(?:(\d|một|hai|ba|bốn|năm|sáu|bảy|tám|chín) )?trăm rưỡi\b", lambda m: f"{_HUNDREDS.get((m.group(1) or '1').lower(), 1)}50k", t)
    t = re.sub(r"(?i)\b(\d) ?(?:trăm|tram)(?: ?(?:k|nghìn|ngàn|nghin|ngan|đồng))?\b(?! ?(?:hũ|hủ|hộp|lốc|khay|gói|túi|chén|gam|gram|g|ml|hu|hop|loc|goi|\d))", r"\g<1>00k", t)
    return re.sub(r"(?i)\b(\d{2,3})(?= ?(?:đến|tới|den|toi|-) ?\d{2,3} ?(?:k|nghìn|ngàn)\b)", r"\1k", t)


_HUNDREDS = {**{str(i): i for i in range(1, 10)}, "một": 1, "mot": 1, "hai": 2, "ba": 3, "bốn": 4, "bon": 4, "năm": 5, "nam": 5, "sáu": 6, "bảy": 7, "tám": 8, "chín": 9}


# Số lượng viết bằng chữ ngay trước quy cách: "hai hũ", "cặp hộp", "một túi" -> số.
# "hộp sáu hũ", "hộp bốn chén" là tên quy cách nên giữ nguyên; câu hỏi cũng giữ nguyên để không đổi câu trả lời tư vấn.
_ORDER_NUM_WORD_RE = re.compile(
    r"(?<!hộp )(?<!lốc )(?<!khay )\b(một|hai|cặp|đôi|ba|bốn|năm|sáu)\s+(?=(?:hũ|hộp|lốc|khay|gói|túi|chén|thố|cây|zip|bịch)\b)", re.IGNORECASE
)
_ORDER_NUM_WORDS = {"một": "1", "hai": "2", "cặp": "2", "đôi": "2", "ba": "3", "bốn": "4", "năm": "5", "sáu": "6"}


# Câu hỏi thông tin (kể cả một vế đã tách, không còn dấu "?") hoặc xin xem ảnh: không phải câu đặt món
_ASKING_RE = re.compile(r"\?|\b(?:gì|sao|khác|gồm|bao nhiêu|thế nào|loại nào|cái nào|coi|xem|hình|ảnh)\b", re.IGNORECASE)
_CHE_BOX_RE = re.compile(r"\bhộp\s+(?:đôi|2|hai|bốn|4)\s+(?:chè|chén)(?:\s+(?:yến|tổ yến))?(?:\s+cao cấp)?", re.IGNORECASE)
_CHE_FLAVOR_NOTE_RE = re.compile(
    r"\s*\(?\s*(?:\d|một|hai)\s+(?:chén\s+)?rong nho\s*(?:,|và|với|\+)?\s*(?:\d|một|hai)\s+(?:chén\s+)?ngũ vị\s*\)?", re.IGNORECASE
)


def canon_che_box(text: str) -> str:
    """"hộp đôi chè yến (1 rong nho, 1 ngũ vị)", "hộp 2 chè yến cao cấp" -> "hộp chè yến 2 chén"; bỏ phần ghi vị trong hộp
    (chữ "ngũ vị" trong phần ghi chú làm bot chọn nhầm chén lẻ ngũ vị)."""
    m = _CHE_BOX_RE.search(text or "")
    if not m or _ASKING_RE.search(text) or re.search(r"\bchén lẻ\b", text, re.IGNORECASE):
        return text  # "bỏ 2 chén lẻ, đổi thành 1 hộp 2 chè yến": khách đang tách chén lẻ với hộp, để bộ đọc giỏ xử lý
    n = 4 if re.search(r"\b(?:bốn|4)\b", m.group(0), re.IGNORECASE) else 2
    out = text[:m.start()] + f"hộp chè yến {n} chén" + text[m.end():]
    return re.sub(r"\s{2,}", " ", _CHE_FLAVOR_NOTE_RE.sub("", out, count=1)).strip()


def fix_order_typos(message: str) -> str:
    """Sửa lỗi gõ và viết tắt phổ biến trong câu đặt hàng trước khi mọi tầng xử lý đọc câu.

    Câu có SĐT, đường dẫn hoặc mã hàng thì giữ nguyên để không làm sai tên, địa chỉ, mã sản phẩm.
    """
    text = unicodedata.normalize("NFC", message or "")
    boxed = canon_che_box(text)  # tên hộp chè đổi được cả khi câu có SĐT
    if boxed != text and not re.search(r"https?://|\b[A-Z]{2}-[A-Z0-9]{3,}", text):
        text, message = boxed, boxed
    if not text or re.search(r"\d{8,}|https?://|\b[A-Z]{2}-[A-Z0-9]{3,}", text):
        return message
    out = spell_money(text)
    if not _ASKING_RE.search(text):
        out = _ORDER_NUM_WORD_RE.sub(lambda m: _ORDER_NUM_WORDS[m.group(1).lower()] + " ", out)
    for pattern, repl in _ORDER_TYPO_RULES:
        out = pattern.sub(repl, out)
    out = re.sub(
        r"\b(hai|ba|bốn|năm|sáu|bảy|tám|chín)\s+(?:chục|mươi)(?=\s+(?:hũ|hộp|lốc|khay|gói|túi|chén))",
        lambda m: str(_NUM_TENS[m.group(1).lower()]), out, flags=re.IGNORECASE,
    )
    return out if out != text else message


def normalize_messenger_slang(query: str) -> str:
    """Chuẩn hóa từ viết tắt / tiếng lóng thường gặp trên Facebook Messenger mà không làm hỏng mã SP hay số tiền."""
    if not query:
        return ""
    raw_cleaned = re.sub(r"\bđ/c\b|\bd/c\b", "dia chi", query, flags=re.IGNORECASE)
    norm_q = normalize_vn(raw_cleaned)
    rules = load_context_rules()
    slang_map: dict[str, str] = rules.get("slang_abbreviations") or DEFAULT_SLANG_MAP

    # Thay cụm 2 từ trước (ví dụ "dc shop", "gia bn"), sau đó thay từng từ đơn độc lập
    padded = f" {norm_q} "
    for k, v in slang_map.items():
        nk = normalize_vn(k)
        nv = normalize_vn(v)
        if " " in nk and f" {nk} " in padded:
            padded = padded.replace(f" {nk} ", f" {nv} ")

    out_tokens: list[str] = []
    for tok in padded.strip().split():
        if tok in slang_map and " " not in tok:
            out_tokens.append(normalize_vn(slang_map[tok]))
        else:
            out_tokens.append(tok)
    normalized = " ".join(out_tokens)
    # Từ lóng thường gặp khi đặt hàng. Dùng ranh giới token để không làm
    # thay đổi mã hàng hay các từ dài có chứa cùng ký tự.
    token_aliases = {
        "lot": "loc", "thang": "thanh",
        "rog": "rong", "iens": "yen",
        "k": "khong", "hq": "hop qua", "dp": "duong phen",
        "kn": "khanest", "dt": "dtnest",
        "nhiu": "nhieu", "ko": "khong", "hok": "khong",
        "khum": "khong", "hong": "khong", "dc": "duoc", "dk": "duoc",
        "mik": "minh",
    }
    for alias, replacement in token_aliases.items():
        if alias == "k":
            normalized = re.sub(r"(?<!\d)\bk\b(?!\d)", replacement, normalized)
        else:
            normalized = re.sub(rf"\b{alias}\b", replacement, normalized)
    normalized = re.sub(r"\bsh\s*$", "", normalized).strip()
    normalized = re.sub(r"\bdong chung\b", "dong trung", normalized)
    normalized = re.sub(r"\byen tui(?=\s+800\s*(?:g|gr|gram)\b)", "yen tuoi", normalized)
    return normalized


def expand_query_synonyms(query: str) -> str:
    """Bổ sung từ lóng Messenger, ngữ cảnh chân dung khách hàng (Personas) và cụm đồng nghĩa để truy xuất chính xác."""
    slang_norm = normalize_messenger_slang(query)
    raw_norm = normalize_vn(query)
    expansions = [raw_norm, slang_norm]
    padded_query = f" {slang_norm} "

    rules = load_context_rules()

    # 1. Mở rộng theo ngữ cảnh chân dung nhu cầu khách hàng (Customer Personas)
    for persona in rules.get("customer_personas") or []:
        triggers = [normalize_vn(t) for t in (persona.get("triggers") or []) if t]
        if any(f" {trig} " in padded_query for trig in triggers):
            mapped = normalize_vn(persona.get("mapped_keywords") or "")
            if mapped:
                expansions.append(mapped)

    # 2. Mở rộng theo nhóm từ đồng nghĩa
    raw_groups = rules.get("synonym_groups") or QUERY_SYNONYM_GROUPS
    for group in raw_groups:
        normalized_group = [normalize_vn(phrase) for phrase in group if phrase]
        if any(f" {phrase} " in padded_query for phrase in normalized_group):
            expansions.extend(normalized_group)

    return " ".join(dict.fromkeys(part for part in expansions if part))


def normalize_vn(text: str) -> str:
    """Chuyển chuỗi tiếng Việt về chữ thường không dấu, giữ chữ cái và chữ số."""
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", stripped).lower()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return _fix_typos(cleaned) if _TYPO_HINT.search(cleaned) else cleaned


# ---------- Danh mục tỉnh, huyện, xã Việt Nam (seed/Dia_Danh_VN.csv, lấy từ provinces.open-api.vn, tra tại máy) ----------
_PLACE_PREFIX_RE = re.compile(
    r"^(?:(?:thành phố|thanh pho|tp|tỉnh|tinh|quận|quan|huyện|huyen|thị xã|thi xa|tx|thị trấn|thi tran|tt|phường|phuong|xã|xa|đặc khu|dac khu)\s+|(?:tp|tx|tt|[qhpx])\.\s*)(?=[^\W\d_])", re.IGNORECASE
)
_PLACE_ALIAS = {"hcm": "Hồ Chí Minh", "tphcm": "Hồ Chí Minh", "sai gon": "Hồ Chí Minh", "sg": "Hồ Chí Minh", "hn": "Hà Nội", "vung tau": "Bà Rịa - Vũng Tàu", "ba ria": "Bà Rịa - Vũng Tàu"}
_TONES = "\u0300\u0301\u0303\u0309\u0323"


def _accent_key(text: str) -> str:
    """So tên có dấu mà không phân biệt kiểu bỏ dấu "Hòa"/"Hoà"."""
    out = []
    for word in re.findall(r"\w+", unicodedata.normalize("NFC", text).lower()):
        parts = unicodedata.normalize("NFD", word)
        out.append("".join(c for c in parts if c not in _TONES) + "".join(c for c in parts if c in _TONES))
    return " ".join(out)


@dataclass(frozen=True)
class VnPlace:
    level: str  # tinh, huyen, xa
    name: str
    province: str  # tên tỉnh theo bản 34 tỉnh
    accent: str


@lru_cache(maxsize=1)
def vn_places() -> dict[str, tuple[VnPlace, ...]]:
    found: dict[str, dict[VnPlace, None]] = {}

    def add(level: str, name: str, province: str) -> None:
        bare = _PLACE_PREFIX_RE.sub("", name)
        found.setdefault(normalize_vn(bare), {})[VnPlace(level, bare, province, _accent_key(bare))] = None

    try:
        with open(_BASE_PROJECT_DIR / "seed" / "Dia_Danh_VN.csv", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                add("tinh", row["tinh"], row["tinh_moi"])
                if row["huyen"]:
                    add("huyen", row["huyen"], row["tinh_moi"])
                for ward in row["xa"].split(";"):
                    add("xa", ward, row["tinh_moi"])
    except OSError:
        return {}  # thiếu file danh mục: các luật cũ vẫn chạy
    return {key: tuple(values) for key, values in found.items()}


def find_place(text: str) -> tuple[VnPlace, ...]:
    """Trọn cụm chữ là tên tỉnh/huyện/xã nào; khách gõ có dấu thì phải đúng dấu ("liên quân" không phải nơi nào)."""
    said = unicodedata.normalize("NFC", text or "").strip(" .,!-")
    bare = _PLACE_PREFIX_RE.sub("", said)
    if (alias := _PLACE_ALIAS.get(normalize_vn(bare))) is not None:
        bare = alias
    hits = vn_places().get(normalize_vn(bare), ())
    if bare.lower().replace("đ", "d") != normalize_vn(bare):
        hits = tuple(p for p in hits if p.accent == _accent_key(bare))
    return hits


# Lỗi gõ hay gặp với tên hãng/dòng yến: "khanet duog fen", "dtnes", "dg phen"
_TYPO_HINT = re.compile(r"\b(?:khanet|khanes|kanest|dtnes|dtnet|duog|duongg|dg|fen|yen phen)\b")
_TYPOS = (
    (re.compile(r"\b(?:khanet|khanes|kanest)\b"), "khanest"),
    (re.compile(r"\b(?:dtnes|dtnet)\b"), "dtnest"),
    (re.compile(r"\b(?:duog|duongg)\b"), "duong"),
    (re.compile(r"\b(?:duong|dg) (?:fen|phen)\b"), "duong phen"),
    (re.compile(r"\byen (?:fen|phen)\b"), "yen duong phen"),  # "2 lốc yến phèn KhaNest"
)


def _fix_typos(text: str) -> str:
    for pat, rep in _TYPOS:
        text = pat.sub(rep, text)
    return text


def extract_keywords(text: str) -> list[str]:
    norm = normalize_vn(text)
    return [
        tok
        for tok in norm.split()
        if len(tok) >= 2 and tok not in STOPWORDS_VN and not tok.isdigit()
    ]


def _parse_money_token(num_str: str, unit_str: str) -> int | None:
    raw = num_str.strip().replace(",", ".")
    unit = (unit_str or "").strip().lower()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
        return int(raw.replace(".", ""))
    try:
        val = float(raw)
    except ValueError:
        return None
    if unit in ("tr", "trieu"):
        return int(round(val * 1_000_000))
    if unit in ("k", "nghin", "ngan"):
        return int(round(val * 1_000))
    if unit in ("d", "dong", "vnd"):
        return int(round(val)) if val >= 1000 else int(round(val * 1000))
    if val >= 1000:
        return int(round(val))
    return None


def parse_budget_range(query: str) -> tuple[int | None, int | None]:
    # "1 dòng" (dòng sản phẩm) không phải "1 đồng": đổi trước khi bỏ dấu để không hiểu nhầm thành tiền
    query = re.sub(r"(?i)\bdòng\b", "loại", query)
    # "từ 1 đến 3 tuổi", "bé 6 tháng": số tuổi không phải tiền
    query = re.sub(r"(?i)(?:\b(?:từ|tu)\s*)?\b\d{1,2}\s*(?:(?:đến|tới|den|toi|-|–)\s*\d{1,2}\s*)?(?:tuổi|tuoi|tháng|thang)\b", " ", query)
    # Gộp số tiền có dấu chấm phân cách nghìn (250.000đ -> 250000đ) trước khi chuẩn hóa dấu
    dot_collapsed = re.sub(r"(?<=\d)\.(?=\d{3}(?!\d))", "", query)
    range_ready_query = re.sub(
        r"(\d\s*(?:k|nghin|ngan|tr|trieu|d|đ|dong|vnd)?)\s*[-–~]\s*(\d)",
        r"\1 den \2",
        dot_collapsed,
        flags=re.IGNORECASE,
    )
    norm = normalize_vn(range_ready_query)
    raw_lower = dot_collapsed.lower().replace("đ", "d")

    range_re = re.search(
        r"(?:tu|khoang|tam)?\s*(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)?\s+(?:den|toi)\s+(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)",
        norm,
    )
    if range_re:
        u1 = range_re.group(2) or range_re.group(4) or ""
        u2 = range_re.group(4) or range_re.group(2) or ""
        low = _parse_money_token(range_re.group(1), u1)
        high = _parse_money_token(range_re.group(3), u2)
        if low is not None and high is not None:
            return (min(low, high), max(low, high))

    # "cao hơn 250k chút, tầm dưới 300k": có cả mức sàn và mức trần
    both_re = re.search(
        r"\b(?:tren|cao hon|lon hon|nhinh)\s*(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)?\b.*?\b(?:duoi|toi da|khong qua|nho hon)\s*(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)?\b",
        norm,
    )
    if both_re and (both_re.group(2) or both_re.group(4)):
        low = _parse_money_token(both_re.group(1), both_re.group(2) or both_re.group(4) or "")
        high = _parse_money_token(both_re.group(3), both_re.group(4) or both_re.group(2) or "")
        if low is not None and high is not None and low < high:
            return (low, high)

    trailing_max_re = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)\s*(?:do lai|tro xuong|quay dau)",
        norm,
    )
    if trailing_max_re:
        amt = _parse_money_token(trailing_max_re.group(1), trailing_max_re.group(2) or "")
        if amt:
            return (None, amt)

    trailing_min_re = re.search(
        r"(?:tu|tren)?\s*(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)\s*(?:tro len|do len)",
        norm,
    )
    if trailing_min_re:
        amt = _parse_money_token(trailing_min_re.group(1), trailing_min_re.group(2) or "")
        if amt:
            return (amt, None)

    near_re = re.search(r"\b(?:gan|sat)\s*(\d{2,3})\s*(?:k|nghin|ngan)?\b", norm)
    if near_re:
        # Customers commonly omit the thousands marker in questions like
        # "lựa chọn gần 250 nhất"; in product-price context this means 250k.
        near_amount = int(near_re.group(1)) * 1_000
        return (near_amount, near_amount)

    ascii_raw = unicodedata.normalize("NFD", raw_lower).encode("ascii", "ignore").decode("ascii")
    dot_match = re.search(
        r"(?:duoi|toi da|khong qua|nho hon|ngan sach|tam|khoang|co)\s*(\d{4,9})\s*(d|dong|vnd)?",
        re.sub(r"[^\w\s.]", " ", ascii_raw),
    )
    if dot_match:
        amt = _parse_money_token(dot_match.group(1), dot_match.group(2) or "d")
        if amt:
            return (None, amt)

    max_re = re.search(
        r"(?:duoi|toi da|khong qua|nho hon|<=|ngan sach|tam|khoang|gan|co)\s*(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)?\b",
        norm,
    )
    if max_re:
        amt = _parse_money_token(max_re.group(1), max_re.group(2) or "")
        if amt:
            return (None, amt)

    min_re = re.search(
        r"(?:tren|tu|it nhat|>=)\s*(\d+(?:[.,]\d+)?)\s*(k|nghin|ngan|tr|trieu|d|dong|vnd)",
        norm,
    )
    if min_re:
        amt = _parse_money_token(min_re.group(1), min_re.group(2) or "")
        if amt:
            return (amt, None)

    return (None, None)


def is_medical_treatment_query(query: str) -> bool:
    words = f" {normalize_messenger_slang(query)} "
    return any(f" {pat} " in words for pat in MEDICAL_PATTERNS)


def is_out_of_scope_policy_query(
    query: str,
    policies: list[dict[str, Any]] | None = None,
) -> bool:
    norm = normalize_messenger_slang(query)
    # Hỏi chính xác bao nhiêu calo/kcal của yến chưng (bảng dữ liệu chỉ có calo rong nho, chưa có calo từng hũ yến)
    if any(k in norm for k in ("bao nhieu calo", "kcal")) and "rong nho" not in norm:
        return True
    matched_hints = [pat for pat in OUT_OF_SCOPE_POLICY_HINTS if pat in norm]
    if not matched_hints:
        return False
    if policies:
        for pol in policies:
            pol_kw_title = normalize_vn(f"{pol.get('title', '')} {pol.get('keywords', '')}")
            if any(pat in pol_kw_title for pat in matched_hints):
                return False
    return True


def detect_requested_attributes(query: str) -> list[str]:
    padded = f" {expand_query_synonyms(query)} "
    matched: list[str] = []
    for attr, patterns in ATTRIBUTE_PATTERNS.items():
        if any(f" {p} " in padded for p in patterns):
            matched.append(attr)
    return matched


def resolve_ordinal_reference(query: str, last_codes: list[str]) -> str | None:
    if not last_codes:
        return None
    norm = normalize_vn(query)
    if re.search(
        r"\b(?:khong thich|khong chon|doi loai|san pham khac|loai khac|mon khac|dong khac|xem loai khac|bo qua loai nay)\b",
        norm,
    ):
        return None
    if any(p in norm for p in ["dau tien", "thu nhat", "so 1", "loai 1", "mon dau"]):
        return last_codes[0]
    if len(last_codes) >= 2 and any(p in norm for p in ["thu hai", "thu 2", "so 2", "loai 2"]):
        return last_codes[1]
    if len(last_codes) >= 3 and any(p in norm for p in ["thu ba", "thu 3", "so 3", "loai 3"]):
        return last_codes[2]
    if "cuoi" in norm:
        return last_codes[-1]
    if len(last_codes) == 1 and any(
        p in norm
        for p in [
            "san pham do",
            "san pham nay",
            "sp do",
            "sp nay",
            "loai do",
            "loai nay",
            "hop do",
            "hop nay",
            "hu do",
            "hu nay",
            "goi do",
            "goi nay",
            "chai do",
            "chai nay",
            "chen do",
            "chen nay",
            "loc do",
            "loc nay",
        ]
    ):
        return last_codes[0]
    attrs = detect_requested_attributes(query)
    tokens = extract_keywords(query)
    attr_words = {
        "thanh", "phan", "cong", "dung", "tac", "huong", "dan", "su", "cach",
        "bao", "quan", "gia", "don", "muc", "con", "het", "hang", "san", "chua",
    }
    non_attr_tokens = [t for t in tokens if t not in attr_words]
    if attrs and not non_attr_tokens:
        return last_codes[0]
    return None


@dataclass
class CatalogStore:
    products: list[dict[str, Any]] = field(default_factory=list)
    policies: list[dict[str, Any]] = field(default_factory=list)
    _code_regex: re.Pattern[str] | None = field(default=None, repr=False)

    @classmethod
    def from_csv_dir(cls, seed_dir: str | Path) -> "CatalogStore":
        base = Path(seed_dir)
        products: list[dict[str, Any]] = []
        with (base / "Products.csv").open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                gal_raw = (row.get("gallery_urls") or "").strip()
                img_primary = (row.get("image_url") or "").strip()
                gallery = [u.strip() for u in gal_raw.split("|") if u.strip()]
                if img_primary and img_primary not in gallery:
                    gallery.insert(0, img_primary)
                norm_name = normalize_vn(row["product_name"])
                norm_kw = normalize_vn(row["keywords"])
                norm_kw_phrases = [normalize_vn(k) for k in row["keywords"].split(",") if normalize_vn(k)]
                norm_ben = normalize_vn(row["published_benefits"])
                products.append(
                    {
                        "product_code": row["product_code"].strip().upper(),
                        "barcode": (row.get("barcode") or "").strip(),
                        "product_name": row["product_name"].strip(),
                        "category": row["category"].strip(),
                        "keywords": row["keywords"].strip(),
                        "price_vnd": int(row["price_vnd"]),
                        "unit": row["unit"].strip(),
                        "pack_spec": (row.get("pack_spec") or "").strip(),
                        "in_stock": row["in_stock"].strip().upper() == "TRUE",
                        "ingredients": row["ingredients"].strip(),
                        "published_benefits": row["published_benefits"].strip(),
                        "usage_guide": row["usage_guide"].strip(),
                        "storage_guide": row["storage_guide"].strip(),
                        "image_url": img_primary or (gallery[0] if gallery else ""),
                        "gallery_urls": gallery,
                        "_norm_name": norm_name,
                        "_norm_kw": norm_kw,
                        "_norm_kw_phrases": norm_kw_phrases,
                        "_norm_cat": normalize_vn(row["category"]),
                        "_norm_ben": norm_ben,
                        "_norm_name_tokens": set(norm_name.split()),
                        "_norm_kw_tokens": set(norm_kw.split()),
                        "_norm_ben_tokens": set(norm_ben.split()),
                    }
                )

        policies: list[dict[str, Any]] = []
        with (base / "Policies_FAQ.csv").open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                img_raw = (row.get("image_urls") or "").strip()
                img_list = [u.strip() for u in img_raw.split("|") if u.strip()]
                raw_tier = (row.get("priority_tier") or "2").strip()
                tier_num = int(raw_tier) if raw_tier in ("1", "2", "3") else 2
                raw_hits = (row.get("hit_count") or "0").strip()
                hit_num = int(raw_hits) if raw_hits.isdigit() else 0
                policies.append(
                    {
                        "policy_id": row["policy_id"].strip(),
                        "topic": row["topic"].strip(),
                        "title": row["title"].strip(),
                        "keywords": row["keywords"].strip(),
                        "content": row["content"].strip(),
                        "image_urls": img_list,
                        "updated_at": row["updated_at"].strip(),
                        "priority_tier": tier_num,
                        "hit_count": hit_num,
                        "_norm_all": normalize_vn(
                            f"{row['topic']} {row['title']} {row['keywords']} {row['content']}"
                        ),
                    }
                )

        # Tạo biểu thức chính quy khớp chính xác mọi mã hàng chính thức (ưu tiên mã dài trước như DT-YDT70HQ trước DT-YDT70)
        sorted_codes = sorted((p["product_code"] for p in products), key=len, reverse=True)
        escaped = "|".join(re.escape(c) for c in sorted_codes)
        code_re = re.compile(rf"(?<![A-Za-z0-9-])({escaped})(?![A-Za-z0-9-])", re.IGNORECASE) if sorted_codes else None
        return cls(products=products, policies=policies, _code_regex=code_re)

    def find_explicit_codes(self, text: str) -> list[str]:
        if not self._code_regex or not text:
            return []
        found: list[str] = []
        for m in self._code_regex.finditer(text):
            c = m.group(1).upper()
            if c not in found:
                found.append(c)
        return found

    def extract_explicit_codes(self, text: str) -> list[str]:
        return self.find_explicit_codes(text)

    def get_by_code(self, code: str) -> dict[str, Any] | None:
        target = code.strip().upper()
        for p in self.products:
            if p["product_code"] == target:
                return p
        return None

    def match_single_product_by_name(self, text: str) -> dict[str, Any] | None:
        """Nhận diện chính xác 1 sản phẩm khi khách gọi đúng tên đầy đủ bằng tiếng Việt (không cần mã SKU)."""
        norm_text = normalize_vn(text)
        if not norm_text:
            return None
        padded = f" {norm_text} "
        # Ưu tiên tên dài nhất trước (ví dụ 'khanest loc yen chung duong phen 6 hu' trước 'khanest yen chung duong phen 70ml')
        for p in sorted(self.products, key=lambda x: len(x.get("_norm_name", "")), reverse=True):
            nname = p.get("_norm_name", "")
            if len(nname) >= 10 and f" {nname} " in padded:
                return p
        # Nhận diện nhanh các vị Baby Joy và hộp Baby Joy 15 túi kể cả khi khách đảo thứ tự chữ
        if "baby joy" in norm_text or ("nuoc trai cay" in norm_text and "yen" in norm_text):
            if re.search(r"\b15 tui\b|\bhop 15\b|\bmix 5 vi\b", norm_text):
                return self.get_by_code("BJH15")
        if "baby joy" in norm_text:
            flavor_map = {
                "vi dau": "BJVD",
                "vi dua luoi": "BJVDL",
                "vi xoai": "BJVX",
                "vi vai": "BJVV",
                "vi viet quat": "BJVVQ",
            }
            for f_kw, code in flavor_map.items():
                if f" {f_kw} " in padded:
                    return self.get_by_code(code)
        return None

    def _query_terms_with_typo_tolerance(self, query: str) -> tuple[str, list[str]]:
        """Chuẩn hóa đồng nghĩa và sửa rất thận trọng lỗi gõ một vài ký tự."""
        search_text = expand_query_synonyms(query)
        tokens = extract_keywords(search_text)
        catalog_terms: set[str] = set()
        for prod in self.products:
            for field_name in ("_norm_name", "_norm_cat", "_norm_kw"):
                catalog_terms.update(extract_keywords(prod.get(field_name, "")))
        for policy in self.policies:
            for value in (policy.get("title", ""), policy.get("keywords", "")):
                catalog_terms.update(extract_keywords(value))

        # Chỉ xét từ đủ dài, gần độ dài và có một ứng viên rõ ràng để tránh
        # biến một từ mang nghĩa khác thành từ khóa nghiệp vụ.
        for token in tokens:
            if len(token) < 5 or token in catalog_terms:
                continue
            candidates = [
                term for term in catalog_terms
                if abs(len(term) - len(token)) <= 1
            ]
            ranked = sorted(
                ((SequenceMatcher(None, token, term).ratio(), term) for term in candidates),
                reverse=True,
            )
            if ranked and ranked[0][0] >= 0.86 and (
                len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.08
            ):
                tokens.append(ranked[0][1])
                search_text += " " + ranked[0][1]
        return search_text, tokens

    def search_products(
        self,
        query: str,
        last_session_codes: list[str] | None = None,
        limit: int = 3,
        *,
        active_product_line: str | None = None,
        active_format: str | None = None,
    ) -> dict[str, Any]:
        # Keep flavor and quantity terms distinct before normalizing the search text.
        query = re.sub(r"(?iu)\b(?:vài|đầu|đâu)\b", " ", unicodedata.normalize("NFC", query))
        query = re.sub(r"(?i)\b(?:(?:mot|1)\s+vai\b|vai(?=\s+(?:sp|san\s*pham\w*|loai|mon|mau|hop|hu|goi|loc)\b))", " ", query)
        query = re.sub(r"(?i)\b(?:lan\s+dau|dau\s+tien|(?:loai|mon|cai|hop|hu|hinh|anh|o)\s+dau|dau\s+(?:anh|chi|em|minh|a|roi|coi|xem))\b", " ", query)
        raw_norm_q = normalize_vn(query)
        raw_slang_q = normalize_messenger_slang(query)
        padded_raw = f" {raw_norm_q} {raw_slang_q} "
        norm_q, query_tokens = self._query_terms_with_typo_tolerance(query)
        padded_norm_q = f" {norm_q} "
        explicit_codes = self.find_explicit_codes(query)
        min_budget, max_budget = parse_budget_range(query)

        if explicit_codes:
            exact = [p for p in self.products if p["product_code"] in explicit_codes]
            asks_for_alternative = bool(
                (min_budget is not None or max_budget is not None)
                and re.search(
                    r"\b(?:qua cao|hoi cao|vuot ngan sach|san pham khac|mau khac|doi sang|thay the|goi y khac|co qua nao)\b",
                    padded_raw,
                )
            )
            if not asks_for_alternative or not exact or any(
                (max_budget is None or int(p["price_vnd"]) <= max_budget)
                and (min_budget is None or int(p["price_vnd"]) >= min_budget)
                for p in exact
            ):
                return {
                    "matched": exact[:limit],
                    "min_budget": min_budget,
                    "max_budget": max_budget,
                    "resolved_from_memory": False,
                    "is_budget_only": False,
                    "asking_for_gift_box": False,
                }

        ref_code = resolve_ordinal_reference(query, last_session_codes or [])
        if ref_code:
            ref_prod = self.get_by_code(ref_code)
            if ref_prod:
                return {
                    "matched": [ref_prod],
                    "min_budget": min_budget,
                    "max_budget": max_budget,
                    "resolved_from_memory": True,
                    "is_budget_only": False,
                    "asking_for_gift_box": False,
                }

        # 0A. Khóa ngữ cảnh cho câu chọn quy cách ngắn ("hộp đi", "hop", "túi", "lốc", "hũ lẻ") khi đang xem 1 dòng sản phẩm
        short_fmt = detect_short_format_reply(query)
        if short_fmt and (active_product_line or last_session_codes):
            line_pool = get_line_products(self, active_product_line) if active_product_line else []
            if not line_pool and last_session_codes:
                inferred = infer_product_line_for_code(last_session_codes[0])
                line_pool = get_line_products(self, inferred) if inferred else [
                    p for c in last_session_codes if (p := self.get_by_code(c))
                ]
            if line_pool:
                fmt_matched = filter_products_by_format(line_pool, short_fmt)
                in_stock_fmt = [p for p in fmt_matched if p.get("in_stock")] or fmt_matched
                if in_stock_fmt:
                    return {
                        "matched": in_stock_fmt[:limit],
                        "min_budget": min_budget,
                        "max_budget": max_budget,
                        "resolved_from_memory": False,
                        "is_budget_only": False,
                        "asking_for_gift_box": short_fmt == "hop_qua",
                        "context_locked_format": short_fmt,
                    }

        # 0B. Phát hiện yêu cầu loại trừ Yến ("sản phẩm khác ngoài yến", "ngoài yến", "không lấy yến")
        exclude_yen = bool(
            re.search(
                r"\b(?:ngoai yen|khac ngoai yen|khong lay yen|khong phai yen|khong co yen|tru yen|ngoai to yen|khong an yen|khong dung yen)\b",
                padded_raw,
            )
        )
        if exclude_yen:
            non_yen_pool = [
                p
                for p in self.products
                if p.get("in_stock")
                and "Yến" not in p["category"]
                and "Chè" not in p["category"]
                and "yen" not in p["_norm_name_tokens"]
            ]
            if min_budget is not None:
                non_yen_pool = [p for p in non_yen_pool if p["price_vnd"] >= min_budget]
            if max_budget is not None:
                non_yen_pool = [p for p in non_yen_pool if p["price_vnd"] <= max_budget]
            preferred_order = ("DT-RT100", "DT-RH100", "TTRN", "DT-RH240", "TTRN500", "TM4V", "KS-RN100")
            non_yen_pool.sort(
                key=lambda x: (
                    preferred_order.index(x["product_code"]) if x["product_code"] in preferred_order else 99,
                    x["price_vnd"],
                )
            )
            return {
                "matched": non_yen_pool[:limit],
                "min_budget": min_budget,
                "max_budget": max_budget,
                "resolved_from_memory": False,
                "is_budget_only": False,
                "asking_for_gift_box": False,
                "excluded_yen": True,
            }

        matched_categories: set[str] = set()
        for cat_name, syns in CATEGORY_SYNONYMS.items():
            if any(f" {s} " in padded_norm_q for s in syns):
                matched_categories.add(cat_name)

        attr_words = {
            "thanh", "phan", "cong", "dung", "tac", "huong", "dan", "su",
            "cach", "bao", "quan", "gia", "don", "muc", "ngan", "sach",
            "duoi", "tren", "tam", "khoang", "tu", "van", "goi", "y",
            "gan", "nhat", "lua", "chon", "minh", "xem", "mau", "loai",
        }
        tokens = [
            t
            for t in query_tokens
            if t not in attr_words and not re.fullmatch(r"\d+(?:k|tr|d|vnd|nghin|ngan|trieu|dong)?", t)
        ]

        asking_for_kids = bool(
            re.search(r"\b(?:cho be|tre em|tre nho|baby joy|con minh|be nha minh|be \d+|chau \d+\s*(?:tuoi|thang))\b", padded_raw)
        )
        asking_for_colleague = bool(
            re.search(r"\b(?:dong nghiep|nhan vien|co quan)\b", padded_raw)
        )
        asking_for_adults_or_elderly = (
            bool(
                re.search(
                    r"\b(?:ong ba|cha me|bo me|nguoi gia|lon tuoi|cao tuoi|sep|doi tac|dong nghiep|nhan vien|nhac phu)\b",
                    padded_raw,
                )
            )
            and not asking_for_kids
        )
        asking_for_gift_box = bool(
            re.search(
                r"\b(?:hop qua|qua bieu|qua tang|sep|doi tac|yen hop|bieu nhan vien|bieu dong nghiep|cho dong nghiep|tang dong nghiep)\b",
                padded_raw,
            )
        )
        asking_for_thach = bool(re.search(r"\bthach\b", padded_raw))
        asking_thach_hop = asking_for_thach and bool(re.search(r"\bhop\b", padded_raw)) and not bool(
            re.search(r"\btui\b", padded_raw)
        )
        asking_thach_tui = asking_for_thach and bool(re.search(r"\btui\b", padded_raw)) and not bool(
            re.search(r"\bhop\b", padded_raw)
        )
        asking_for_canxi = bool(re.search(r"\b(?:canxi|chieu cao)\b", padded_raw))
        asking_for_rong_nho_only = (
            bool(re.search(r"\brong nho\b", padded_raw))
            and not asking_for_thach
            and not bool(re.search(r"\b(?:che|baby joy|nuoc trai cay)\b", padded_raw))
        )
        asking_both_yen_and_rongnho = (
            bool(re.search(r"\b(?:yen sao|yen chung|to yen)\b", padded_raw))
            and bool(re.search(r"\brong nho\b", padded_raw))
            and not asking_for_thach
        )
        neg_diet_search = bool(
            re.search(
                r"\b(?:khong can|chua can|chang can|khong phai|khong he|binh thuong khong|khong)\s+(?:kieng ngot|kieng duong|an kieng|it ngot)\b",
                padded_raw,
            )
        )
        asking_sugar_free = (not neg_diet_search) and bool(
            re.search(
                r"\b(?:khong duong|kieng ngot|kieng duong|it ngot|so ngot|tieu duong|dai thao duong|isomalt|sugar free)\b",
                padded_raw,
            )
        )

        # Kế thừa active_format == "hop_qua" khi khách đang xem hộp quà rồi hỏi tiếp theo ngân sách ("ngân sách dưới 300k")
        inherited_gift_box = bool(
            not asking_for_gift_box
            and active_format == "hop_qua"
            and (min_budget is not None or max_budget is not None)
            and not re.search(
                r"\b(?:hu le|loc|khay|chen le|goi zip|tui luoi|rong nho|thach|tre em|cho be|sua yen)\b",
                padded_raw,
            )
        )

        def _is_gift_sku(p: dict[str, Any]) -> bool:
            return (
                "hop qua" in p["_norm_cat"]
                or "hop qua" in normalize_vn(p["unit"])
                or "hop premium" in normalize_vn(p["unit"])
                or p["product_code"] in ("CYH2", "CYH4", "HCYTT", "DT-YT800")
            )

        q_weights = {int(w) for w in re.findall(r"\b(\d{2,4}) ?(?:g|gr|gram)\b", padded_norm_q)}
        q_weights |= {int(w) * 1000 for w in re.findall(r"\b([1-9]) ?(?:kg|ki|ky|kilo|can)\b", padded_norm_q)}
        q_packs = {int(w) for w in re.findall(r"\b(\d{1,2}) goi\b", padded_norm_q)}
        # Chữ riêng chỉ có trong tên một món ("premium"): khách nói chữ đó là chỉ đúng món đó
        tok_count: dict[str, int] = {}
        for prod in self.products:
            for tok in set(re.findall(r"[a-z]{5,}", prod.get("_norm_name") or "")):
                tok_count[tok] = tok_count.get(tok, 0) + 1
        q_unique = {tok for tok in re.findall(r"[a-z]{5,}", padded_norm_q) if tok_count.get(tok) == 1 and tok not in {"khanh", "trang", "thanh"}}  # bỏ chữ địa danh trong địa chỉ

        def _run_scoring(enforce_gift_only: bool) -> list[tuple[int, dict[str, Any]]]:
            out: list[tuple[int, dict[str, Any]]] = []
            for prod in self.products:
                if min_budget is not None and prod["price_vnd"] < min_budget:
                    continue
                if max_budget is not None and prod["price_vnd"] > max_budget:
                    continue

                # Tách cứng Thạch rong nho != Rong nho tách nước
                if asking_for_thach and prod["product_code"] not in ("TTRN", "TTRN500", "TTRN1000", "TM4V"):
                    continue
                if asking_thach_hop and prod["product_code"] not in ("TTRN", "TM4V"):
                    continue
                if asking_thach_tui and prod["product_code"] not in ("TTRN500", "TTRN1000"):
                    continue

                # Lọc cứng kiêng ngọt / ít ngọt / không đường -> chỉ trả dòng Isomalt không đường
                if asking_sugar_free and "khong duong" not in prod["_norm_name"]:
                    continue

                is_gift = _is_gift_sku(prod)
                if enforce_gift_only and not is_gift:
                    continue

                score = 0
                if prod.get("_norm_name") and f" {prod['_norm_name']} " in padded_norm_q:
                    score += 120
                if prod["category"] in matched_categories:
                    score += 25
                if q_weights:
                    # "hộp Okinawa 240g loại 12 gói": khối lượng khách nói quyết định quy cách, hơn số gói
                    p_weights = {int(w) for w in re.findall(r"\b(\d{2,4}) ?(?:g|gr|gram)\b", prod.get("_norm_name") or "")}
                    if p_weights & q_weights:
                        score += 80
                    elif p_weights:
                        score -= 40
                if " sua yen " in padded_norm_q or " yen sua " in padded_norm_q:
                    score += 60 if "sua yen" in (prod.get("_norm_name") or "") else -40  # "hũ sữa yến trẻ em": dòng sữa yến, không phải yến chưng trẻ em
                    p_khay = "khay" in (prod.get("_norm_name") or "") or "khay" in normalize_vn(str(prod.get("unit") or ""))
                    if " khay " in padded_norm_q:
                        score += 30 if p_khay else -30
                if q_unique and q_unique & set(re.findall(r"[a-z]{5,}", prod.get("_norm_name") or "")):
                    score += 150
                if q_packs:
                    p_packs = {int(w) for w in re.findall(r"\b(\d{1,2}) goi\b", prod.get("_norm_name") or "")}
                    if p_packs & q_packs:
                        score += 40
                if asking_for_thach:
                    score += 45
                    if asking_thach_hop and prod["product_code"] in ("TTRN", "TM4V"):
                        score += 35
                    if asking_thach_tui and prod["product_code"] in ("TTRN500", "TTRN1000"):
                        score += 35
                if asking_for_rong_nho_only:
                    if prod["product_code"] in ("DT-RT100", "KS-RN100", "DT-RH100", "DT-RH240"):
                        score += 45
                    elif prod["product_code"] in ("TTRN", "TTRN500", "TTRN1000", "TM4V"):
                        score -= 45
                if asking_sugar_free and "khong duong" in prod["_norm_name"]:
                    score += 60
                if asking_for_adults_or_elderly and prod["category"] == "Sản phẩm Trẻ em":
                    score -= 60
                elif (
                    (asking_for_gift_box or inherited_gift_box)
                    and not asking_for_kids
                    and prod["product_code"] == "DT-YK70HQ"
                ):
                    score -= 45
                elif (
                    not asking_for_kids
                    and prod["category"] == "Sản phẩm Trẻ em"
                    and max_budget is not None
                    and max_budget <= 100_000
                ):
                    score -= 18
                if asking_for_canxi and "canxi" in normalize_vn(
                    f"{prod['product_name']} {prod['ingredients']} {prod['keywords']}"
                ):
                    score += 45
                if (asking_for_gift_box or inherited_gift_box) and is_gift:
                    score += 55
                    if asking_for_colleague:
                        if 220_000 <= prod["price_vnd"] <= 340_000:
                            score += 40
                        elif prod["price_vnd"] >= 500_000 and (min_budget or 0) < 450_000:
                            score -= 30

                for kw_phrase in prod.get("_norm_kw_phrases") or []:
                    if len(kw_phrase) >= 4 and f" {kw_phrase} " in padded_norm_q:
                        score += 30

                name_toks = prod.get("_norm_name_tokens") or set(prod["_norm_name"].split())
                kw_toks = prod.get("_norm_kw_tokens") or set(prod["_norm_kw"].split())
                ben_toks = prod.get("_norm_ben_tokens") or set(prod["_norm_ben"].split())
                for tok in tokens:
                    if tok in name_toks:
                        score += 12
                    elif tok in kw_toks:
                        score += 8
                    elif tok in ben_toks:
                        score += 4

                is_budget_query = (
                    (min_budget is not None or max_budget is not None)
                    and (not tokens or len(tokens) <= 2)
                    and not matched_categories
                )
                if is_budget_query and prod["in_stock"]:
                    score += 10
                    if prod["category"] in ("Yến chưng KhaNest", "Yến chưng DTNest"):
                        score += 12

                min_score_threshold = (
                    1
                    if (
                        is_budget_query
                        or asking_for_gift_box
                        or inherited_gift_box
                        or asking_for_thach
                        or asking_sugar_free
                    )
                    else 12
                )
                if score >= min_score_threshold:
                    if prod["in_stock"]:
                        score += 3
                    out.append((score, prod))
            return out

        scored = _run_scoring(enforce_gift_only=bool(asking_for_gift_box or inherited_gift_box))
        # Nếu chỉ kế thừa active_format="hop_qua" mà ngân sách quá nhỏ (VD: "dưới 50k") không có hộp quà nào -> nới lỏng về tìm toàn danh mục
        if not scored and inherited_gift_box and not asking_for_gift_box:
            scored = _run_scoring(enforce_gift_only=False)

        scored.sort(key=lambda x: (-x[0], x[1]["price_vnd"]))

        results = [item[1] for item in scored]
        if len(results) > 1 and any(r["in_stock"] for r in results):
            in_stock_only = [r for r in results if r["in_stock"]]
            if len(in_stock_only) >= 1 and "nhan sam" not in norm_q:
                results = in_stock_only

        # Khi khách hỏi gộp cả "yến sào hoặc rong nho" dưới ngân sách -> chọn đa dạng cả 2 nhóm trong top 3
        if asking_both_yen_and_rongnho and len(results) >= 3:
            yen_items = [p for p in results if "Yến" in p["category"] or "Chè" in p["category"]]
            rn_items = [p for p in results if "Rong nho" in p["category"]]
            if yen_items and rn_items:
                mixed: list[dict[str, Any]] = [yen_items[0], rn_items[0]]
                for cand in (yen_items[1:] + rn_items[1:]):
                    if all(cand["product_code"] != m["product_code"] for m in mixed):
                        mixed.append(cand)
                    if len(mixed) >= limit:
                        break
                results = mixed

        return {
            "matched": results[:limit],
            "min_budget": min_budget,
            "max_budget": max_budget,
            "resolved_from_memory": False,
            "is_budget_only": (min_budget is not None or max_budget is not None) and not tokens,
            # Preserve inherited gift-box intent so the caller's no-match answer
            # does not fall back to unrelated jars or general catalog items.
            "asking_for_gift_box": bool(asking_for_gift_box or inherited_gift_box),
        }

    def search_policies_scored(self, query: str, limit: int = 3) -> list[tuple[int, int, dict[str, Any]]]:
        """
        Chấm điểm tất cả chính sách / FAQ theo độ khớp cụm từ trực tiếp trong câu hỏi của khách.
        Ưu tiên cụm từ dài khớp trực tiếp (tránh từ đồng nghĩa mơ hồ đè mất câu hỏi chuyên biệt)
        và không kích hoạt Hồ sơ Chứng nhận trừ khi khách thực sự hỏi về giấy tờ / chứng nhận.
        """
        raw_norm = normalize_vn(query)
        slang_norm = normalize_messenger_slang(query)
        padded_user = f" {raw_norm} {slang_norm} "

        rules = load_context_rules()
        raw_groups = rules.get("synonym_groups") or QUERY_SYNONYM_GROUPS
        syn_parts = [raw_norm, slang_norm]
        for group in raw_groups:
            norm_group = [normalize_vn(p) for p in group if p]
            if any(f" {p} " in padded_user for p in norm_group):
                syn_parts.extend(norm_group)
        padded_search = " " + " ".join(dict.fromkeys(x for x in syn_parts if x)) + " "

        explicit_cert_words = ("chung nhan", "giay to", "phap ly", "iso", "haccp", "attp", "quacert", "fda", "halal", "gmp", "ocop", "dkkd", "huu co", "organic", "hoi giao")
        user_asks_cert = any(f" {cw} " in padded_user for cw in explicit_cert_words)

        scored: list[tuple[int, int, dict[str, Any]]] = []
        for pol in self.policies:
            if pol.get("topic") == "certifications" and not user_asks_cert:
                continue
            # Khi khách hỏi về lịch sử/nguồn gốc rong nho -> không trộn hồ sơ thành lập tập đoàn (MST/công suất)
            if pol.get("policy_id") == "POL_COMP_PROFILE" and " rong nho " in padded_user and not any(
                w in padded_user for w in (" cong ty ", " tap doan ", " dt group ", " dt food ", " ma so thue ", " tong giam doc ")
            ):
                continue

            direct_score = 0
            syn_score = 0
            title_norm = normalize_vn(pol.get("title", ""))
            # So tiêu đề theo ranh giới từ; tiêu đề chỉ một chữ ("hú", "cậu") không dùng để khớp,
            # tránh "hu" lẫn trong "chưa / như / chuyển" làm bot chào lại giữa phiên.
            if (
                title_norm
                and len(title_norm.split()) >= 2
                and len(raw_norm) >= 10
                and (f" {raw_norm} " in f" {title_norm} " or f" {title_norm} " in f" {raw_norm} ")
            ):
                direct_score += 35

            raw_kws: list[tuple[int, int, str]] = []
            for kw_raw in pol["keywords"].split(","):
                kw_phrase = normalize_vn(kw_raw)
                # Từ khóa một chữ dưới 3 ký tự ("hu", "cu") trùng quá nhiều chữ khác ("hũ", "cứ"): bỏ qua
                if kw_phrase and not (" " not in kw_phrase and len(kw_phrase) < 3):
                    raw_kws.append((len(kw_phrase.split()), len(kw_phrase), kw_phrase))
            raw_kws.sort(key=lambda x: (-x[0], -x[1]))

            matched_direct_padded: list[str] = []
            matched_syn_padded: list[str] = []
            for word_cnt, _, kw_phrase in raw_kws:
                padded_kw = f" {kw_phrase} "
                if padded_kw in padded_user:
                    if word_cnt == 1 and any(padded_kw in prev for prev in matched_direct_padded):
                        continue
                    matched_direct_padded.append(padded_kw)
                    direct_score += 58 if word_cnt >= 4 else (48 if word_cnt == 3 else (34 if word_cnt == 2 else 18))
                elif padded_kw in padded_search:
                    if word_cnt == 1 and (
                        any(padded_kw in prev for prev in matched_direct_padded)
                        or any(padded_kw in prev for prev in matched_syn_padded)
                    ):
                        continue
                    matched_syn_padded.append(padded_kw)
                    syn_score += 18 if word_cnt >= 2 else 10

            # Giới hạn điểm đồng nghĩa để không đè mất cụm khớp trực tiếp chuyên sâu
            total_raw = direct_score + min(syn_score, 32)
            tier = int(pol.get("priority_tier") or 2)
            if total_raw >= 20:
                tier_bonus = 4 if tier == 1 else (2 if tier == 2 else 0)
                scored.append((total_raw + tier_bonus, direct_score, pol))

        scored.sort(key=lambda x: (-x[0], -x[1], int(x[2].get("priority_tier") or 2)))
        if not scored:
            return []

        top_total, _, top_pol = scored[0]
        selected: list[tuple[int, int, dict[str, Any]]] = [(top_total, scored[0][1], top_pol)]
        seen_topics = {top_pol.get("topic")}
        for total_sc, dir_sc, pol in scored[1:]:
            if len(selected) >= limit:
                break
            topic = pol.get("topic")
            if topic in seen_topics:
                continue
            # Chỉ ghép thêm câu chính sách thứ 2 khi khách thực sự hỏi gộp 2 ý độc lập rõ ràng
            if dir_sc >= 30 and total_sc >= max(34, int(top_total * 0.45)):
                selected.append((total_sc, dir_sc, pol))
                seen_topics.add(topic)
        return selected

    def search_policies(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        return [pol for _, _, pol in self.search_policies_scored(query, limit=limit)]

    def match_tier1_instant_policies(self, query: str, limit: int = 2) -> tuple[int, list[dict[str, Any]]]:
        """
        Kiểm tra khớp độ tin cậy cao với Kho Bộ não Cấp 1 (priority_tier == 1).
        Nếu câu hỏi khớp chính xác hơn với 1 FAQ chuyên sâu Cấp 2/3 (ví dụ: đổi ý trả hàng, mang máy bay,
        gói chống sốc đi tỉnh, quét mã vạch) -> nhường cho Cấp 2/3 trả lời đúng trọng tâm.
        """
        all_scored = self.search_policies_scored(query, limit=limit)
        if not all_scored:
            return (0, [])

        # Nếu top 1 là Cấp 2/3 hoặc có chính sách Cấp 2/3 cần ghép cùng -> nhường search_policies xử lý đầy đủ
        if any(int(pol.get("priority_tier") or 2) != 1 for _, _, pol in all_scored):
            return (0, [])

        top_score, top_direct, _ = all_scored[0]
        if top_direct < 25:
            return (0, [])
        return (top_score, [pol for _, _, pol in all_scored])


def format_policy_reply(policies: list[dict[str, Any]]) -> str:
    """
    Định dạng câu trả lời từ các mục Policies_FAQ theo văn phong tự nhiên, ngắn gọn, không lặp 'Dạ'
    và không chèn tiêu đề rườm rà khi chỉ có 1 chủ đề.
    """
    if not policies:
        return ""

    lowercase_after_da = (
        "Cả ", "Hiện ", "Người ", "Hai ", "Trẻ ", "Anh/chị ", "Tất cả ", "Đơn hàng ",
        "Hũ ", "Sản phẩm ", "Chính sách ", "Để ", "Với ", "Khi ", "Mẹ ", "Về ",
        "Đường ", "Yến ", "Nhà máy ", "Trợ lý ", "Em ",
        "Theo ", "Dòng ", "Phụ nữ ", "Các ", "Tại ",
    )

    def _prefix_da(text: str) -> str:
        t = (text or "").strip()
        if not t:
            return ""
        low = t.lower()
        if low.startswith(("dạ ", "dạ,", "chào ")):
            return t
        if any(t.startswith(w) for w in lowercase_after_da):
            return f"Dạ {t[0].lower()}{t[1:]}"
        return f"Dạ {t}"

    if len(policies) == 1:
        return _prefix_da(policies[0].get("content", ""))

    parts: list[str] = []
    seen: list[str] = []
    for idx, pol in enumerate(policies):
        content = (pol.get("content") or "").strip()
        if not content:
            continue
        # Hai mục FAQ gần như cùng nội dung (ví dụ 2 câu chào) -> chỉ giữ mục đầu, tránh lặp trong 1 tin nhắn
        norm_content = normalize_vn(content).strip(" -.")
        if any(SequenceMatcher(None, norm_content, s).ratio() >= 0.8 for s in seen):
            continue
        seen.append(norm_content)
        if not parts:
            parts.append(_prefix_da(content))
        else:
            parts.append(f"- {content}")
    return "\n".join(parts)


def build_product_images(products: list[dict[str, Any]], detailed: bool = False) -> list[dict[str, str]]:
    """Tạo danh sách thẻ hình ảnh trực quan từ các sản phẩm tìm được."""
    images: list[dict[str, str]] = []
    if detailed and len(products) == 1:
        p = products[0]
        urls = p.get("gallery_urls") or ([p["image_url"]] if p.get("image_url") else [])
        for idx, url in enumerate(urls[:4], start=1):
            caption = f"{p['price_vnd']:,}".replace(",", ".") + f"đ / {p['unit']}"
            if len(urls) > 1:
                caption += f" • Góc chụp {idx}/{min(len(urls), 4)}"
            images.append(
                {
                    "url": url,
                    "title": p["product_name"],
                    "caption": caption,
                    "category": "product",
                }
            )
        return images

    for p in products[:3]:
        if p.get("image_url"):
            images.append(
                {
                    "url": p["image_url"],
                    "title": p["product_name"],
                    "caption": f"{p['price_vnd']:,}".replace(",", ".") + f"đ / {p['unit']}",
                    "category": "product",
                }
            )
    return images


def build_policy_images(policies: list[dict[str, Any]], max_images: int = 6) -> list[dict[str, str]]:
    """Tạo bộ sưu tập hình ảnh thực tế từ chính sách / nhà máy / chứng nhận / khách tham quan."""
    images: list[dict[str, str]] = []
    seen: set[str] = set()
    for pol in policies:
        urls = pol.get("image_urls") or []
        for idx, url in enumerate(urls, start=1):
            if url in seen:
                continue
            seen.add(url)
            images.append(
                {
                    "url": url,
                    "title": pol["title"],
                    "caption": f"Tư liệu thực tế Siêu thị DT – Ảnh {idx}",
                    "category": pol["topic"],
                }
            )
            if len(images) >= max_images:
                return images
    return images


def build_product_gallery_items(prod: dict[str, Any], max_images: int = 4) -> list[dict[str, str]]:
    urls = prod.get("gallery_urls") or ([prod["image_url"]] if prod.get("image_url") else [])
    price_str = f"{prod['price_vnd']:,}".replace(",", ".") + "đ"
    items: list[dict[str, str]] = []
    for idx, u in enumerate(urls[:max_images], start=1):
        suffix = f" (Ảnh {idx}/{min(len(urls), max_images)})" if len(urls) > 1 and max_images > 1 else ""
        items.append(
            {
                "url": u,
                "title": f"{prod['product_name']}{suffix}",
                "caption": f"Giá bán lẻ: {price_str} / {prod['unit']}",
                "category": "product",
            }
        )
    return items


build_policy_gallery_items = build_policy_images


# ==================== BỘ NHẬN DIỆN & TRÌNH BÀY CHI TIẾT DÒNG SẢN PHẨM CỤ THỂ ====================

PRODUCT_LINE_FAQ_EXCLUSIONS: tuple[str, ...] = (
    "cach ngam",
    "ngam the nao",
    "ngam sao",
    "cho gion",
    "cach che bien",
    "so che",
    "co tanh khong",
    "bi man",
    "khu tanh",
    "an voi sot",
    "nuoc cham",
    "sot me rang",
    "ngam no ra",
    "bao nhieu gam",
    "bi xep",
    "bi teo",
    "ban an",
    "ngan da",
    "tu dong",
    "cat mieng tui",
    "dung khong het",
    "bi hong",
    "qua han",
    "nga vang",
    "han su dung",
    "bao quan nhiet do",
    "bao quan the nao",
    "bao quan o ngoai",
    "mo nap",
    "chua uong het",
    "de duoc bao lau",
    "duoc bao lau",
    "chua mo goi",
    "khong can tu lanh",
    "khong bo tu lanh",
    "khong de tu lanh",
    "ham luong to yen",
    "bao nhieu phan tram",
    "pha mu trom",
    "chat bao quan",
    "quy trinh san xuat",
    "5 cong doan",
    "nhat long yen",
    "phong rd",
    "noi hap tiet trung",
    "ba bau",
    "mang thai",
    "me bau",
    "be may thang",
    "be may tuoi",
    "tre may tuoi",
    "may tuoi dung duoc",
    "may tuoi an duoc",
    "bat dau dung duoc",
    "bat dau an duoc",
    "be 1 tuoi",
    "be 9 thang",
    "lieu luong",
    "moi tuan",
    "day thi som",
    "loai nao de uong",
    "so sanh sua yen",
    "isomalt la",
    "la chat gi",
    "isomalt co an toan",
    "dung lau dai co an toan",
    "uong yen luc nao",
    "uong yen sang hay toi",
    "uong yen truoc khi ngu",
    "khac gi nhau",
    "so sanh dtnest",
    "phan biet dtnest",
    "sanest",
    "yen viet",
    "hang khac",
    "thuong hieu khac",
    "ben nao tot hon",
    "giao mat bao lau",
    "ship mat bao lau",
    "bang gia cac san pham",
    "xin bang gia",
    "bao nhieu calo",
    "kcal",
    "co map khong",
    "an chay truong",
    "eat clean",
    "giam can",
    "so bi hoc",
    "may nguoi an",
    "to yen tho",
    "tinh che kho",
    "kich thuoc",
    "bao nhieu cm",
    "len may bay",
    "di nuoc ngoai",
    "kiem tra hang chinh hang",
    "ma vach",
    "nap chan khong",
    "tieng bup",
    "chung nhan",
    "halal",
    "hoi giao",
    "di ung",
    "sot cao",
    "tieu chay",
    "tuyen giap",
    "cuong giap",
    "buou co",
    "phi ship",
    "phi giao hang",
    "doi tra",
    "hoan tien",
    "thanh toan",
    "chuyen khoan",
    "dong kiem",
    "kiem tra hang truoc",
    "saffron",
    "nhan sam",
    "ho so nang luc",
    "nam thanh lap",
    "tong giam doc",
    "cong suat nha may",
    "quy mo nha may",
    "vung nuoi rong nho",
    "trang trai rong nho",
    "lich su rong nho",
    "lich su hinh thanh rong nho",
    "lich su hinh thanh",
    "nguon goc rong nho",
    "tieu chuan lua rong",
    "6 tieu chuan",
    "ky luc viet nam",
    "giai thuong",
    "xuat khau",
    "van phong dai dien",
    "ty le to yen",
    "ocop",
    "rong bien say",
    "bun khoang",
    "skin nest",
    "bao hanh",
    "bao mat",
    "quyen rieng tu",
    "khieu nai",
    "hoan hang",
)

PRODUCT_LINE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "line_id": "yen_duong_phen_tu_vi",
        "display_name": "Yến chưng đường phèn Tứ vị (Hạt sen, Táo đỏ, Kỷ tử, Nhãn nhục)",
        "intro": "kết hợp sợi tổ yến Khánh Hòa cùng 4 vị thảo mộc dưỡng sinh thơm bùi, dễ ngủ và bồi bổ cơ thể",
        "triggers": ("yen chung tu vi", "yen tu vi", "duong phen tu vi", "hop qua tu vi"),
        "exclusions": (),
        "groups": (
            (
                "Các quy cách dòng DTNest Yến chưng Tứ vị hiện có",
                (
                    ("DT-YTV70", "Hũ lẻ tiện dùng thử / bồi bổ mỗi ngày"),
                    ("DT-YTV70L6", "Lốc xách 6 hũ dùng cho gia đình"),
                    ("DT-YTV70HQ", "Hộp quà cứng màu cam sang trọng để biếu tặng"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị đang chọn dòng Tứ vị dùng hằng ngày hay làm quà biếu ạ?"
        ),
    },
    {
        "line_id": "yen_dong_trung",
        "display_name": "Yến chưng Đông trùng hạ thảo (35% tổ yến)",
        "intro": "dòng cao cấp kết hợp 35% sợi tổ yến thật Khánh Hòa và Đông trùng hạ thảo giúp phục hồi thể lực nhanh",
        "triggers": ("yen chung dong trung", "yen dong trung", "dong trung ha thao", "hop qua dong trung"),
        "exclusions": (),
        "groups": (
            (
                "Các quy cách dòng DTNest Yến chưng Đông trùng hạ thảo hiện có",
                (
                    ("DT-YDT70", "Hũ lẻ 35% tổ yến dùng bồi bổ chuyên sâu"),
                    ("DT-YDT70L6", "Lốc 6 hũ tiện dùng định kỳ trong tuần"),
                    ("DT-YDT70HQ", "Hộp quà xanh hoàng gia đẳng cấp để biếu tặng / thăm bệnh"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị chọn cho ông bà, cha mẹ dùng hằng ngày hay làm hộp quà biếu tặng ạ?"
        ),
    },
    {
        "line_id": "yen_khong_duong",
        "display_name": "Yến chưng không đường (Isomalt)",
        "intro": "thanh nhẹ cho người kiêng ngọt và người lớn tuổi",
        "triggers": (
            "yen chung khong duong",
            "yen khong duong",
            "hop qua khong duong",
            "yen an kieng",
            "yen isomalt",
            "kieng ngot",
            "it ngot",
            "khong ngot",
            "so ngot",
            "kieng duong",
            "an kieng duong",
            "nguoi gia an kieng",
        ),
        "exclusions": ("isomalt la gi", "eat clean", "an chay", "salad"),
        "include_full_details": True,
        "groups": (
            (
                "Các sản phẩm Yến chưng ít ngọt / không đường dành cho người lớn tuổi",
                (
                    ("DT-YKD70", "Hũ lẻ dùng hằng ngày tại nhà"),
                    ("DT-YKD70HQ", "Hộp quà cứng 6 hũ biếu ông bà, cha mẹ"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị muốn chọn Hũ lẻ dùng hằng ngày hay Hộp quà 6 hũ để biếu ông bà ạ?"
        ),
    },
    {
        "line_id": "yen_duong_phen",
        "display_name": "Yến chưng đường phèn nguyên bản",
        "intro": "chưng từ 100% sợi tổ yến thật Khánh Hòa cùng đường phèn thanh nhẹ trên dây chuyền hấp tiệt trùng chuẩn ISO 22000 & HACCP",
        "triggers": (
            "yen chung duong phen",
            "yen duong phen",
            "to yen chung duong phen",
            "yen sao duong phen",
            "hop qua duong phen",
        ),
        "exclusions": ("tu vi", "dong trung", "khong duong", "tre em", "cho be"),
        "groups": (
            (
                "1. Dòng KhaNest – Phổ thông, tiết kiệm",
                (
                    ("KN-YDP70", "Hũ lẻ tiết kiệm, dễ dùng thử"),
                    ("KN-YDP70L6", "Lốc 6 hũ tiện dùng cho cả gia đình"),
                    ("KN-YDP70HQ", "Hộp quà đỏ 6 hũ lịch sự đi thăm hỏi, biếu tặng"),
                ),
            ),
            (
                "2. Dòng DTNest – Cao cấp (tổ yến đậm đặc hơn)",
                (
                    ("DT-YDP70", "Hũ lẻ cao cấp sợi yến đậm đặc"),
                    ("DT-YDP70C", "Khay màng co 6 hũ tối ưu chi phí bao bì dùng tại nhà"),
                    ("DT-YDP70L6", "Hộp lốc xách tay 6 hũ gọn đẹp"),
                    ("DT-YDP70HQ", "Hộp quà cứng 6 hũ sang trọng biếu tặng sức khỏe"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị đang chọn để bồi bổ hằng ngày tại nhà hay làm quà biếu tặng ạ? Cần xem kỹ loại nào cứ nhắn em nha."
        ),
    },
    {
        "line_id": "sua_yen",
        "display_name": "TPBS Sữa yến dinh dưỡng dành cho Trẻ em",
        "intro": "kết hợp sợi tổ yến Khánh Hòa mềm mịn cùng vị sữa thơm béo, bổ sung Canxi & Vitamin giúp bé dễ uống",
        "triggers": ("sua yen", "yen sua"),
        "exclusions": (),
        "groups": (
            (
                "Các quy cách Sữa yến trẻ em DTNest hiện có",
                (
                    ("DT-STK70", "Hũ lẻ 70ml tiện cho bé uống thử"),
                    ("DT-STK70C4", "Khay màng co 4 hũ gọn nhẹ tiện mang đi học / đi chơi"),
                ),
            ),
        ),
        "purpose_question": (
            "Bé nhà mình mấy tuổi rồi ạ? Anh/chị lấy hũ lẻ dùng thử hay khay 4 hũ cho tiện nha?"
        ),
    },
    {
        "line_id": "yen_tre_em",
        "display_name": "Yến chưng dinh dưỡng dành riêng cho Trẻ em",
        "intro": "thiết kế công thức riêng cho trẻ từ 1 tuổi trở lên với vị ngọt dịu dễ uống, chia rõ theo nhu cầu dinh dưỡng của bé",
        "triggers": (
            "yen tre em",
            "yen chung tre em",
            "yen cho be",
            "yen chung cho be",
            "yen chung danh cho tre em",
            "hop qua tre em",
        ),
        "exclusions": (),
        "groups": (
            (
                "1. KhaNest Trẻ em Taurine + Lysine (ăn ngon)",
                (
                    ("KN-YKT70", "Hũ lẻ 70ml tiết kiệm"),
                    ("KN-YKT70L6", "Lốc 6 hũ dùng định kỳ cho bé"),
                ),
            ),
            (
                "2. KhaNest Trẻ em Canxi + D3 (chiều cao)",
                (
                    ("KN-YKC70", "Hũ lẻ 70ml bổ sung Canxi"),
                    ("KN-YKC70L6", "Lốc 6 hũ tiết kiệm cho gia đình"),
                ),
            ),
            (
                "3. DTNest Trẻ em Cao cấp (Lysine + Canxi + D3)",
                (
                    ("DT-YK70", "Hũ lẻ 70ml hương trái cây tự nhiên dịu nhẹ"),
                    ("DT-YK70C", "Khay màng co 6 hũ dùng tại nhà"),
                    ("DT-YK70L6", "Lốc xách 6 hũ bao bì sinh động"),
                    ("DT-YK70HQ", "Hộp quà 6 hũ lịch sự tặng sinh nhật / đầy tháng / thăm bé"),
                ),
            ),
        ),
        "purpose_question": (
            "Bé nhà mình mấy tuổi và anh/chị mua dùng hằng ngày hay tặng quà ạ?"
        ),
    },
    {
        "line_id": "che_to_yen",
        "display_name": "Chè Tổ Yến chưng sẵn cao cấp DTNest",
        "intro": "chén chè tổ yến nguyên chất Khánh Hòa chưng sẵn ăn liền chuẩn OCOP & FDA với 2 hương vị đặc sản (Rong nho & Ngũ vị)",
        "triggers": ("che to yen", "che yen", "hop che yen"),
        "exclusions": (),
        "groups": (
            (
                "1. Chén lẻ ăn liền",
                (
                    ("CYRN", "Kết hợp tổ yến Khánh Hòa, rong nho Okinawa, hạt sen, táo đỏ"),
                    ("CYNV", "Kết hợp tổ yến Khánh Hòa & ngũ vị dưỡng sinh: hạt sen, táo đỏ, kỷ tử, nhãn nhục, bạch quả"),
                ),
            ),
            (
                "2. Hộp quà Chè Tổ Yến cao cấp",
                (
                    ("CYH2", "Hộp đôi 2 chén nhỏ gọn: 1 Rong nho + 1 Ngũ vị"),
                    ("CYH4", "Hộp quà 4 chén sang trọng: 2 Rong nho + 2 Ngũ vị"),
                    ("HCYTT", "Phiên bản Hộp cứng mỹ thuật Premium cao cấp nhất biếu sếp / đối tác VIP"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị mua Chè Tổ Yến để gia đình thưởng thức hay làm hộp quà biếu tặng ạ?"
        ),
    },
    {
        "line_id": "thach_rong_nho",
        "display_name": "Thạch rong nho biển Okinawa",
        "intro": "là món ăn vặt dẻo mát giàu chất xơ tự nhiên từ chiết xuất rong nho biển Okinawa kết hợp hương trái cây tươi mát",
        "triggers": ("thach rong nho", "thach thanh", "thach mem"),
        "exclusions": (),
        "groups": (
            (
                "Các loại Thạch rong nho Okinawa hiện có",
                (
                    ("TTRN500", "Túi lưới 500g (3 vị dâu, táo xanh, xoài) tiết kiệm dùng tại nhà"),
                    ("TTRN", "Hộp 15 cây thạch thanh 3 vị (dâu, táo xanh, xoài) rất được trẻ em yêu thích"),
                    ("TTRN1000", "Túi lưới lớn 1kg (3 vị dâu, táo xanh, xoài) siêu tiết kiệm đãi tiệc / gia đình"),
                    ("TM4V", "Hộp 12 gói thạch mềm 4 vị (dâu, cam, xoài, vải) mềm mịn"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị chọn thạch cho bé ăn vặt ở nhà hay mua làm quà ạ? Cần xem kỹ loại nào nhắn em nha."
        ),
    },
    {
        "line_id": "rong_nho_tach_nuoc",
        "display_name": "Rong nho tách nước hữu cơ Okinawa & Khasea",
        "intro": "100% rong nho biển Khánh Hòa đạt chứng nhận Hữu cơ Quốc gia (TCVN 11041), ngâm 3–5 phút nở tươi giòn rụm",
        "triggers": ("rong nho tach nuoc", "rong nho okinawa", "rong nho khasea", "rong nho"),
        "exclusions": ("thach", "che yen", "baby joy"),
        "groups": (
            (
                "Các quy cách Rong nho tách nước hiện có",
                (
                    ("DT-RT100", "Gói zip 100g tiện lợi, nở ra ~250–300g rong tươi"),
                    ("KS-RN100", "Hộp tiêu chuẩn thương hiệu Khasea dùng ăn chay / thực dưỡng"),
                    ("DT-RH100", "Hộp 100g chia sẵn 5 gói nhỏ 20g rất tiện bảo quản từng bữa"),
                    ("DT-RH240", "Hộp lớn 240g chia 12 gói tiết kiệm cho gia đình & làm quà đặc sản"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị mua rong nho ăn gia đình hằng ngày hay làm quà đặc sản ạ? Cần hỏi cách ngâm giòn cứ nhắn em nha."
        ),
    },
    {
        "line_id": "baby_joy",
        "display_name": "Nước trái cây Yến sào Rong nho Baby Joy",
        "intro": "thức uống giải khát dinh dưỡng kết hợp cốt trái cây tự nhiên cùng tổ yến sào và chiết xuất rong nho biển",
        "triggers": ("baby joy", "nuoc trai cay yen sao"),
        "exclusions": ("vi dau", "vi dua luoi", "vi xoai", "vi vai", "vi viet quat", "15 tui", "hop 15", "thanh phan", "di ung"),
        "groups": (
            (
                "Các quy cách & hương vị dòng Baby Joy tại Siêu thị DT",
                (
                    ("BJH15", "Hộp 15 túi mix đủ 5 vị trái cây tiện lợi"),
                    ("BJVD", "Hương Dâu thơm ngọt"),
                    ("BJVDL", "Hương Dưa lưới thanh mát"),
                    ("BJVX", "Hương Xoài chín nhiệt đới"),
                    ("BJVV", "Hương Vải thiều sảng khoái"),
                    ("BJVVQ", "Hương Việt Quất"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị thích vị ngọt thơm (Dâu, Xoài) hay thanh mát (Dưa lưới, Vải) để em lấy mẫu nha?"
        ),
    },
    {
        "line_id": "yen_tuoi_tho",
        "display_name": "Yến tươi chưng sẵn Thố lớn 800g",
        "intro": "dòng thố dung tích lớn đậm đặc sợi tổ yến tươi nguyên chất Khánh Hòa chưng sẵn",
        "triggers": ("yen tuoi", "yen tho", "tho 800g"),
        "exclusions": (),
        "groups": (
            (
                "Sản phẩm Thố yến tươi thượng hạng",
                (
                    ("DT-YT800", "Thố 800g dung tích lớn dùng cho cả nhà hoặc biếu tặng thượng hạng"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị chọn Thố yến tươi 800g dùng cho cả nhà hay đi biếu ạ?"
        ),
    },
    {
        "line_id": "all_yen_chung_overview",
        "display_name": "Các dòng Tổ yến chưng sẵn chính hãng Siêu thị DT",
        "intro": "gồm đầy đủ 5 hương vị & phân khúc từ phổ thông tiết kiệm (KhaNest) đến cao cấp (DTNest), mỗi dòng đều có quy cách Hũ lẻ – Lốc/Khay 6 hũ – Hộp quà biếu",
        "triggers": (
            "tim hieu yen chung",
            "tim hieu san pham yen",
            "tim hieu to yen",
            "cac loai yen chung",
            "cac loai yen sao",
            "yen chung co nhung loai nao",
            "yen sao co nhung loai nao",
            "yen chung co may loai",
            "san pham yen chung",
            "san pham yen sao",
        ),
        "exclusions": (
            "duong phen",
            "khong duong",
            "tu vi",
            "dong trung",
            "tre em",
            "cho be",
            "sua yen",
            "che yen",
            "che to yen",
            "baby joy",
            "yen tuoi",
            "yen tho",
        ),
        "groups": (
            (
                "Các dòng Yến chưng tiêu biểu (kèm khung giá Hũ lẻ & Hộp quà 6 hũ)",
                (
                    ("KN-YDP70", "KhaNest tiết kiệm; Lốc 6 hũ 216.000đ, Hộp quà 240.000đ"),
                    ("DT-YDP70", "DTNest cao cấp; Lốc/Khay 254k–264k, Hộp quà 290.000đ"),
                    ("DT-YKD70", "Không đường Isomalt; Hộp quà 290.000đ"),
                    ("DT-YTV70", "Tứ vị thảo mộc; Hộp quà 320.000đ"),
                    ("DT-YDT70", "Đông trùng 35% yến; Hộp quà 380.000đ"),
                    ("KN-YKT70", "Yến trẻ em 38.000đ–46.000đ/hũ"),
                ),
            ),
        ),
        "purpose_question": (
            "Anh/chị đang tìm cho ông bà, cha mẹ, các bé dùng bồi bổ hằng ngày hay làm quà biếu tặng ạ?"
        ),
    },
)


def empty_known_needs() -> dict[str, Any]:
    return {
        "recipient": None,
        "child_age": None,
        "purpose": None,
        "dietary": None,
        "budget_min": None,
        "budget_max": None,
        "qty": None,
        "shipping_zone": None,
        "shipping_location": None,
    }


def empty_session_context() -> dict[str, Any]:
    return {
        "active_product_codes": [],
        "active_product_line": None,
        "active_format": None,
        "last_product_codes": [],
        "pending_handoff_reason": None,
        "awaiting_expiry_photo": False,
        "awaiting_shipping_location": False,
        "pending_support_id": None,
        "pending_voucher_code": None,
        "complaint_repeat_count": 0,
        "known_needs": empty_known_needs(),
    }


def detect_short_format_reply(query: str) -> str | None:
    """
    Nhận diện câu trả lời ngắn chọn quy cách khi đang xem 1 dòng sản phẩm (VD: 'hộp đi', 'hop', 'túi', 'lốc đi', 'hũ lẻ').
    Chỉ kích hoạt khi câu KHÔNG gọi tên một dòng sản phẩm khác (yến, rong nho, thạch, chè, baby joy...).
    """
    raw = normalize_vn(query)
    if not raw:
        return None
    words = raw.split()
    if len(words) > 5:
        return None
    if re.search(r"\b(?:dat|mua|lay|chot|them)\s+\d+\b", raw):
        return None
    if re.search(
        r"\b(?:yen|rong nho|thach|baby joy|dtnest|khanest|okinawa|khasea|che|sua|ship|giao|doi tra|bao hanh|thanh toan|huy)\b",
        raw,
    ):
        return None
    padded = f" {raw} "
    if " hop qua " in padded:
        return "hop_qua"
    if re.search(r"\b(?:hop|hop di|lay hop|chon hop|dang hop)\b", raw):
        return "hop"
    if re.search(r"\b(?:tui zip|goi zip)\b", raw):
        return "goi"
    if re.search(r"\b(?:tui|tui luoi|tui di|lay tui|chon tui|dang tui)\b", raw):
        return "tui"
    if re.search(r"\b(?:loc|loc 6 hu|loc di|lay loc)\b", raw):
        return "loc"
    if re.search(r"\b(?:khay|khay 6 hu|khay 4 hu|khay di)\b", raw):
        return "khay"
    if re.search(r"\b(?:hu le|hu|hu di|lay hu)\b", raw):
        return "hu"
    if re.search(r"\b(?:chen le|chen|chen di)\b", raw):
        return "chen"
    if re.search(r"\b(?:goi zip|goi|goi di)\b", raw):
        return "goi"
    return None


def get_line_products(catalog: CatalogStore, line_id: str | None) -> list[dict[str, Any]]:
    """Lấy toàn bộ sản phẩm thuộc một dòng PRODUCT_LINE_DEFINITIONS theo line_id."""
    if not line_id:
        return []
    alias_map = {
        "rong_nho_okinawa": "rong_nho_tach_nuoc",
        "yen_tu_vi": "yen_duong_phen_tu_vi",
        "nuoc_yen_baby_joy": "baby_joy",
    }
    target = alias_map.get(line_id, line_id)
    out: list[dict[str, Any]] = []
    for line_def in PRODUCT_LINE_DEFINITIONS:
        if line_def["line_id"] == target:
            for _, pairs in line_def["groups"]:
                for code, _ in pairs:
                    p = catalog.get_by_code(code)
                    if p and all(x["product_code"] != p["product_code"] for x in out):
                        out.append(p)
            break
    return out


def filter_products_by_format(products: list[dict[str, Any]], fmt: str) -> list[dict[str, Any]]:
    """Lọc danh sách sản phẩm thuộc cùng 1 dòng theo quy cách khách chọn (hop / hop_qua / tui / loc / khay / hu / chen / goi)."""
    if not products or not fmt:
        return []
    matched: list[dict[str, Any]] = []
    for p in products:
        u = normalize_vn(p.get("unit", ""))
        n = p.get("_norm_name", "")
        code = p.get("product_code", "")
        if fmt == "hop_qua":
            if "hop qua" in u or "hop premium" in u or code.endswith("HQ") or code in ("CYH2", "CYH4", "HCYTT"):
                matched.append(p)
        elif fmt == "hop":
            if "hop" in u or "hop" in n or code.endswith("HQ") or code in ("TTRN", "TM4V", "CYH2", "CYH4", "HCYTT"):
                matched.append(p)
        elif fmt == "tui":
            if "tui" in u or "tui" in n:
                matched.append(p)
        elif fmt == "loc":
            if "loc" in u or "loc" in n:
                matched.append(p)
        elif fmt == "khay":
            if "khay" in u or "khay" in n:
                matched.append(p)
        elif fmt == "hu":
            # A jar is the individual 70ml item; never treat a six-jar tray,
            # carry pack, or gift box as a jar merely because its name mentions jars.
            if "hu 70ml" in u or u == "hu":
                matched.append(p)
        elif fmt == "chen":
            if "chen" in u and "hop" not in u:
                matched.append(p)
        elif fmt == "goi":
            if "goi" in u or "zip" in u or "zip" in n:
                matched.append(p)
    return matched


def infer_active_format_for_products(products: list[dict[str, Any]]) -> str | None:
    """Suy luận quy cách chủ đạo đang xem ('hop_qua' | 'hu_le' | 'loc_khay' | 'tui_luoi' | None) để khóa ngữ cảnh lượt sau."""
    if not products:
        return None
    gift_cnt = 0
    jar_cnt = 0
    for p in products:
        u = normalize_vn(p.get("unit", ""))
        c = p.get("product_code", "")
        if "hop qua" in u or "hop premium" in u or c.endswith("HQ") or c in ("CYH2", "CYH4", "HCYTT"):
            gift_cnt += 1
        elif "hu 70ml" in u or u == "chen tieu chuan":
            jar_cnt += 1
    if gift_cnt == len(products):
        return "hop_qua"
    if jar_cnt == len(products):
        return "hu_le"
    return None


_STORE_LOCATION_INQUIRY_RE = re.compile(
    r"\b(?:dia chi (?:shop|cua hang|nha may|sieu thi|cong ty|showroom)"
    r"|(?:shop|cua hang|nha may|sieu thi|showroom|cong ty|vung nuoi|trang trai)\s+o\s+dau"
    r"|nuoi rong nho o dau|nguon goc rong nho)\b"
)

_NHA_TRANG_WARDS_RE = re.compile(
    r"\b(?:noi thanh nha trang|tp\s*nha trang|thanh pho nha trang|nha trang|bac nha trang"
    r"|vinh luong|vinh hai|vinh phuoc|vinh nguyen|vinh hoa|vinh tho|vinh ngoc|vinh thanh"
    r"|vinh trung|vinh hiep|vinh thai|loc tho|phuoc hai|phuoc long|phuoc tien|phuoc tan"
    r"|phuoc hoa|phuong sai|phuong son|tan lap|van thanh|van thang|xuong huan|ngoc hiep"
    r"|cho dam|thap ba|hon chong)\b"
)

_PROVINCIAL_PLACES_MAP: tuple[tuple[str, str], ...] = (
    (r"\b(?:tp\s*hcm|tphcm|tp\s*ho chi minh|ho chi minh(?: city)?|sai gon|hcm)\b", "TP. Hồ Chí Minh"),
    (r"\bha noi\b", "Hà Nội"),
    (r"\bda nang\b", "Đà Nẵng"),
    (r"\bcan tho\b", "Cần Thơ"),
    (r"\bhai phong\b", "Hải Phòng"),
    (r"\bcam ranh\b", "Cam Ranh, Khánh Hòa"),
    (r"\bninh hoa\b", "Ninh Hòa, Khánh Hòa"),
    (r"\bdien khanh\b", "Diên Khánh, Khánh Hòa"),
    (r"\bvan ninh\b", "Vạn Ninh, Khánh Hòa"),
    (r"\bcam lam\b", "Cam Lâm, Khánh Hòa"),
    (r"\bkhanh vinh\b", "Khánh Vĩnh, Khánh Hòa"),
    (r"\bkhanh son\b", "Khánh Sơn, Khánh Hòa"),
    (r"\bbinh duong\b", "Bình Dương"),
    (r"\bdong nai\b|\bbien hoa\b", "Đồng Nai"),
    (r"\bba ria\b|\bvung tau\b", "Bà Rịa – Vũng Tàu"),
    (r"\bphu yen\b|\btuy hoa\b", "Phú Yên"),
    (r"\bdak lak\b|\bbuon ma thuot\b", "Đắk Lắk"),
    (r"\blam dong\b|\bda lat\b|\bbao loc\b", "Lâm Đồng"),
    (r"\bgia lai\b|\bpleiku\b", "Gia Lai"),
    (r"\bkon tum\b", "Kon Tum"),
    (r"\bdak nong\b", "Đắk Nông"),
    (r"\bbinh dinh\b|\bquy nhon\b", "Bình Định"),
    (r"\bquang ngai\b", "Quảng Ngãi"),
    (r"\bquang nam\b|\bhoi an\b|\btam ky\b", "Quảng Nam"),
    (r"\bthua thien hue\b|\btp hue\b|\bo hue\b|\bve hue\b|\bra hue\b", "Huế"),
    (r"\bquang tri\b", "Quảng Trị"),
    (r"\bquang binh\b|\bdong hoi\b", "Quảng Bình"),
    (r"\bha tinh\b", "Hà Tĩnh"),
    (r"\bnghe an\b|\btp vinh\b", "Nghệ An"),
    (r"\bthanh hoa\b", "Thanh Hóa"),
    (r"\bninh thuan\b|\bphan rang\b", "Ninh Thuận"),
    (r"\bbinh thuan\b|\bphan thiet\b", "Bình Thuận"),
    (r"\blong an\b", "Long An"),
    (r"\btien giang\b|\bmy tho\b", "Tiền Giang"),
    (r"\bben tre\b", "Bến Tre"),
    (r"\bvinh long\b", "Vĩnh Long"),
    (r"\btra vinh\b", "Trà Vinh"),
    (r"\bsoc trang\b", "Sóc Trăng"),
    (r"\bbac lieu\b", "Bạc Liêu"),
    (r"\bca mau\b", "Cà Mau"),
    (r"\bkien giang\b|\brach gia\b|\bphu quoc\b", "Kiên Giang"),
    (r"\ban giang\b|\blong xuyen\b|\bchau doc\b", "An Giang"),
    (r"\bdong thap\b|\bcao lanh\b", "Đồng Tháp"),
    (r"\btay ninh\b", "Tây Ninh"),
    (r"\bbinh phuoc\b", "Bình Phước"),
    (r"\bbac ninh\b", "Bắc Ninh"),
    (r"\bbac giang\b", "Bắc Giang"),
    (r"\bhai duong\b", "Hải Dương"),
    (r"\bhung yen\b", "Hưng Yên"),
    (r"\bthai binh\b", "Thái Bình"),
    (r"\bnam dinh\b", "Nam Định"),
    (r"\bninh binh\b", "Ninh Bình"),
    (r"\bha nam\b", "Hà Nam"),
    (r"\bvinh phuc\b", "Vĩnh Phúc"),
    (r"\bphu tho\b|\bviet tri\b", "Phú Thọ"),
    (r"\bthai nguyen\b", "Thái Nguyên"),
    (r"\bquang ninh\b|\bha long\b", "Quảng Ninh"),
    (r"\blang son\b", "Lạng Sơn"),
    (r"\blao cai\b", "Lào Cai"),
    (r"\byen bai\b", "Yên Bái"),
    (r"\bson la\b", "Sơn La"),
    (r"\bdien bien\b", "Điện Biên"),
    (r"\bhoa binh\b", "Hòa Bình"),
    (r"\btuyen quang\b", "Tuyên Quang"),
    (r"\bha giang\b", "Hà Giang"),
    (r"\bcao bang\b", "Cao Bằng"),
    (r"\bbac kan\b", "Bắc Kạn"),
)

_SHIPPING_INQUIRY_RE = re.compile(
    r"\b(?:giao hang|ship hang|phi ship|tien ship|phi giao hang|phi van chuyen|freeship|mien phi van chuyen"
    r"|mien ship|chinh sach van chuyen|van chuyen va giao nhan|thoi gian giao|bao lau nhan duoc|bao lau toi"
    r"|ship bao lau|giao bao lau|ship tinh|giao di tinh|gui di tinh|gui ve tinh|ship ve tinh|giao ve tinh"
    r"|ship toan quoc|giao toan quoc|tien cuoc|cuoc van chuyen|cuoc phi|cuoc ship|co ship khong|co giao khong"
    r"|ship bao nhieu|ship nhu the nao|giao nhu the nao|mat may ngay"
    r"|ship cho toi|ship cho minh|ship den cho toi|giao den cho toi|ship toi cho toi|giao toi cho toi|ship ve day)\b"
)

_SHIPPING_SPECIAL_EDGE_RE = re.compile(
    r"\b(?:gui xe|xe do|xe khach|nha xe|chanh xe|ben xe|cuoc xe|cuoc nha xe|phi gui xe"
    r"|may bay|xach tay|ky gui|hai quan|nuoc ngoai|sang my|sang uc"
    r"|mop meo|rach goc|dong goi hop qua|chong soc"
    r"|toi khuya|ngoai gio lam viec|ban dem|may gio dong cua|mo cua"
    r"|chuyen khoan|so tai khoan|vietcombank|doi tra|hoan tien|bao hanh|dong kiem|kiem hang|mo hop kiem tra|kiem tra truoc|kiem tra hang truoc|truoc khi thanh toan)\b"
)


def _is_street_before(tail: str) -> bool:
    """Chữ đứng trước tên tỉnh là số nhà ("31 thai nguyen") hoặc "đường/phố": tên tỉnh đó là tên đường. Số quận/phường ("quan 10 tp hcm") thì không."""
    if re.search(r"\b(?:duong|pho|hem|kiet|ngo)\s+$", tail):
        return True
    return bool(re.search(r"(?:^|\s)\d+[a-z]?(?:/\d+)*\s+$", tail)) and not re.search(
        r"\b(?:quan|phuong|huyen|xa|thon|to|khu|lo|tang|km|q|p)\s+\d+[a-z]?(?:/\d+)*\s+$", tail
    )


def extract_shipping_location_info(message: str) -> dict[str, Any] | None:
    """
    Nhận diện địa chỉ hoặc khu vực/tỉnh thành nhận hàng khách cung cấp trong tin nhắn.
    Trả về dict {zone, label, is_detailed, outer_5km} hoặc None nếu tin nhắn chưa nêu rõ khu vực nhận.
    """
    if not message:
        return None
    raw_norm = normalize_vn(message)
    if not raw_norm or _STORE_LOCATION_INQUIRY_RE.search(raw_norm):
        return None
    if re.search(r"\b(?:vung nuoi|trang trai|xuat khau|nha phan phoi|van phong dai dien|kcn dac loc)\b", raw_norm):
        return None

    addr_prefix_m = re.search(
        r"(?:địa chỉ nhận hàng của mình ở|địa chỉ nhận hàng|địa chỉ giao hàng|địa chỉ|giao đến|giao tới|giao về|ship về|ship tới|nhận tại|nhận hàng ở|nhận hàng tại|mình ở|em ở|anh ở|chị ở|nhà mình ở)\s*(?:là|:|-)?\s*([^\n;?]{3,160})",
        message,
        re.IGNORECASE,
    )
    extracted_phrase = ""
    if addr_prefix_m:
        cand = addr_prefix_m.group(1).strip(" ,.-:")
        cand = re.split(
            r"\b(?:sđt|sdt|số điện thoại|người nhận|họ tên|thì phí|phí ship|bao lâu|mấy ngày|mất bao lâu)\b",
            cand,
            flags=re.IGNORECASE,
        )[0].strip(" ,.-:")
        cand_norm = normalize_vn(cand)
        if cand and cand_norm not in ("tinh", "ngoai tinh", "di tinh", "tinh khac", "xa", "nha", "day"):
            extracted_phrase = cand

    has_street_detail = bool(
        re.search(r"\b\d+[A-Za-z]?(?:/\d+)?\s+[A-Za-zÀ-ỹ]", message)
        or re.search(r"\b(?:duong|pho|hem|ngo|thon|to|chung cu|toa nha|so nha)\s+[a-z0-9]", raw_norm)
        or (
            re.search(r"\b(?:phuong|xa|thi tran)\s+[a-z0-9]", raw_norm)
            and re.search(r"\b(?:quan|huyen|thanh pho|tp|thi xa)\s+[a-z0-9]", raw_norm)
        )
    )
    outer_5km = bool(re.search(r"\b(?:ngoai 5\s*km|tren 5\s*km|hon 5\s*km|xa trung tam)\b", raw_norm))

    has_hotel = bool(re.search(r"\b(?:khach san|resort|sanh le tan)\b", raw_norm))
    has_nt = bool(_NHA_TRANG_WARDS_RE.search(raw_norm))
    if has_hotel and (has_nt or re.search(r"\b(?:tran phu|pham van dong|nguyen thien thuat|bai dai|cam ranh)\b", raw_norm)):
        label = extracted_phrase if (extracted_phrase and len(extracted_phrase) <= 70) else "Khách sạn / Resort tại Nha Trang"
        return {
            "zone": "nha_trang_hotel",
            "label": label,
            "is_detailed": bool(has_street_detail or len(extracted_phrase.split()) >= 4),
            "outer_5km": outer_5km,
        }

    for pat, city_label in _PROVINCIAL_PLACES_MAP:
        # "31 Thái Nguyên, Nha Trang", "đường Hà Nội": tên tỉnh đứng ngay sau số nhà hoặc chữ "đường/phố" là tên đường
        if any(not _is_street_before(raw_norm[:m.start()]) for m in re.finditer(pat, raw_norm)):
            dist_m = re.search(
                r"\b((?:quận|quan|huyện|huyen|thành phố|tp\.?)\s+[A-Za-zÀ-ỹ0-9]+(?:\s+[A-Za-zÀ-ỹ0-9]+)?)",
                message,
                re.IGNORECASE,
            )
            label = city_label
            if extracted_phrase and len(extracted_phrase) <= 80 and normalize_vn(city_label.split(",")[0]) in normalize_vn(extracted_phrase):
                label = extracted_phrase
            elif dist_m and normalize_vn(dist_m.group(1)) not in normalize_vn(city_label):
                label = f"{dist_m.group(1).strip()}, {city_label}"
            return {
                "zone": "provincial",
                "label": label,
                "is_detailed": bool(has_street_detail),
                "outer_5km": True,
            }

    if has_nt:
        label = "nội thành Nha Trang"
        if extracted_phrase and len(extracted_phrase) <= 80:
            label = extracted_phrase
        else:
            ward_m = re.search(
                r"\b(Vĩnh\s+\w+|Phước\s+\w+|Lộc\s+Thọ|Tân\s+Lập|Xương\s+Huân|Ngọc\s+Hiệp|Phương\s+\w+|Bắc\s+Nha\s+Trang)",
                message,
                re.IGNORECASE,
            )
            if ward_m:
                label = f"{ward_m.group(1).strip()}, Nha Trang"
        return {
            "zone": "nha_trang_local",
            "label": label,
            "is_detailed": bool(has_street_detail),
            "outer_5km": outer_5km,
        }

    generic_dist_m = re.search(
        r"\b(?:quận|quan)\s+(\d+|[A-Za-zÀ-ỹ]+(?:\s+[A-Za-zÀ-ỹ]+)?)\b",
        message,
        re.IGNORECASE,
    )
    if generic_dist_m:
        label = extracted_phrase if (extracted_phrase and len(extracted_phrase) <= 80) else f"Quận {generic_dist_m.group(1).strip()}"
        return {
            "zone": "provincial",
            "label": label,
            "is_detailed": bool(has_street_detail),
            "outer_5km": True,
        }

    return None


def is_pure_shipping_inquiry(message: str) -> bool:
    """
    Kiểm tra câu hỏi đang hỏi trọng tâm về giao hàng / thời gian ship / phí ship / freeship
    (không phải câu đặt hàng, không phải gửi xe đò / máy bay / đổi trả / thanh toán).
    """
    if not message:
        return False
    raw_norm = normalize_vn(message)
    slang_norm = normalize_messenger_slang(message)
    combined = f"{raw_norm} {slang_norm}".strip()
    if not _SHIPPING_INQUIRY_RE.search(combined):
        return False
    if _SHIPPING_SPECIAL_EDGE_RE.search(combined):
        return False
    if re.search(
        r"\b(?:yen|rong nho|thach|baby joy|hop qua|dtnest|khanest|che yen|sua yen|tim hieu|thanh phan|cong dung|cach dung)\b",
        combined,
    ):
        return False
    if re.search(r"\b(?:dat|mua|lay|chot|len don|tao don)\b", combined):
        return False
    return True


def build_shipping_consultation_reply(
    *,
    message: str,
    catalog: CatalogStore,
    location_info: dict[str, Any] | None,
    active_codes: list[str] | None = None,
    active_draft: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Trả lời ngắn gọn, rõ ràng về giao hàng & phí ship theo đúng 2 bước:
    - Bước 1 (Chưa rõ địa chỉ/tỉnh thành): Tóm tắt ngắn gọn Nội thành Nha Trang vs Đi tỉnh và bảo khách bổ sung địa chỉ.
    - Bước 2 (Đã có địa chỉ/tỉnh thành): Báo rõ đúng thời gian + quy định phí ship của khu vực đó, rồi dẫn sang bước tiếp theo.
    """
    raw_norm = normalize_vn(message or "")
    slang_norm = normalize_messenger_slang(message or "")
    combined = f"{raw_norm} {slang_norm}"
    asks_formal_policy = bool(
        re.search(r"\b(?:chinh sach van chuyen|van chuyen va giao nhan|giao tre|hu hong)\b", combined)
    )

    if not location_info:
        if asks_formal_policy:
            reply_txt = (
                "Dạ chính sách vận chuyển của Siêu thị DT như sau ạ:\n"
                "- Nội thành Nha Trang: giao nhanh 2–4 giờ (Khách sạn/Resort 2 giờ), miễn phí ship bán kính 5km cho đơn từ 300.000đ.\n"
                "- Ngoại thành (>5km) & Đi tỉnh toàn quốc: giao 2–4 ngày làm việc (xác nhận đơn trong 24h, đóng gói niêm phong; công ty chịu 100% rủi ro hư hỏng và hỗ trợ Hủy đơn nếu giao trễ).\n"
                "Anh/chị bổ sung giúp em địa chỉ hoặc tỉnh/thành nhận hàng để em báo cụ thể nhé ạ."
            )
        else:
            reply_txt = (
                "Dạ chính sách giao hàng & phí ship của Siêu thị DT như sau ạ:\n"
                "- Nội thành Nha Trang: giao nhanh 2–4 giờ (Khách sạn/Resort 2 giờ), miễn phí ship bán kính 5km cho đơn từ 300.000đ.\n"
                "- Ngoại thành (>5km) & Đi tỉnh toàn quốc: giao 2–4 ngày làm việc, cước tính theo đơn vị vận chuyển và báo chính xác trước khi gửi.\n"
                "Anh/chị bổ sung giúp em địa chỉ hoặc tỉnh/thành nhận hàng để em kiểm tra cụ thể nhé ạ."
            )
        return {
            "reply": reply_txt,
            "awaiting_shipping_location": True,
            "policy_ids": ["POL_SHIP_01", "POL_SHIP_02"],
        }

    zone = location_info["zone"]
    loc_label = location_info["label"]
    outer_5km = bool(location_info.get("outer_5km"))

    if zone == "nha_trang_hotel":
        ship_detail = (
            f"Dạ giao tới {loc_label}:\n"
            "- Thời gian giao: giao nhanh tận sảnh lễ tân trong 2 giờ (hỗ trợ đóng thùng ký gửi sân bay nếu cần).\n"
            "- Phí ship: miễn phí bán kính 5km cho đơn từ 300.000đ; đơn dưới 300.000đ hoặc ngoài 5km nhân viên báo phí trước khi giao."
        )
    elif zone == "nha_trang_local":
        fee_line = (
            "- Phí ship: khu vực ngoài bán kính 5km nhân viên sẽ xác nhận mức phí cụ thể theo khoảng cách thực tế trước khi giao."
            if outer_5km
            else "- Phí ship: miễn phí trong bán kính 5km cho đơn từ 300.000đ (đơn dưới 300.000đ hoặc ngoài 5km nhân viên báo phí cụ thể trước khi giao)."
        )
        ship_detail = (
            f"Dạ giao tại {loc_label}:\n"
            "- Thời gian giao: giao nhanh 2–4 giờ (đơn đặt trước 17h00), được đồng kiểm khi nhận.\n"
            f"{fee_line}"
        )
    else:
        policy_extra = (
            " (xác nhận trong 24h, đóng gói niêm phong; chịu 100% rủi ro hư hỏng và hỗ trợ Hủy đơn nếu giao trễ)"
            if asks_formal_policy
            else " (đóng gói chống sốc niêm phong, được mở hộp đồng kiểm COD)"
        )
        ship_detail = (
            f"Dạ giao về {loc_label}:\n"
            f"- Thời gian giao: 2–4 ngày làm việc{policy_extra}.\n"
            "- Phí ship: tính theo đơn vị vận chuyển tùy khối lượng đơn và nhân viên sẽ báo chính xác trước khi gửi (ưu đãi freeship 300.000đ chỉ áp dụng nội thành Nha Trang 5km)."
        )

    act_codes = [str(c).upper() for c in (active_codes or []) if c]
    act_prod = catalog.get_by_code(act_codes[0]) if act_codes else None
    if active_draft and active_draft.get("items"):
        if not active_draft.get("shipping_address") and not location_info.get("is_detailed"):
            next_step = f"Anh/chị cho em xin địa chỉ chi tiết (số nhà, tên đường, phường/xã tại {loc_label}) để em cập nhật vào đơn nháp ạ."
        elif not active_draft.get("customer_name"):
            next_step = "Anh/chị cho em xin họ tên người nhận để em hoàn tất đơn nháp ạ."
        elif not active_draft.get("customer_phone"):
            next_step = "Anh/chị cho em xin số điện thoại nhận hàng (10 chữ số) để em hoàn tất đơn nháp ạ."
        else:
            next_step = "Anh/chị kiểm tra đơn nháp bên dưới và bấm nút 'Xác nhận đặt hàng' để hoàn tất nhé ạ."
    elif act_prod and act_prod.get("in_stock"):
        next_step = (
            f"Anh/chị dự định đặt mấy {act_prod['unit'].lower()} {act_prod['product_name']} giao về {loc_label} để em lên đơn nháp ạ?"
        )
    else:
        next_step = (
            f"Anh/chị đang muốn chọn sản phẩm nào (Yến chưng sẵn, Hộp quà biếu hay Rong nho Okinawa) giao về {loc_label} để em tư vấn và lên đơn ạ?"
        )

    return {
        "reply": f"{ship_detail}\n{next_step}",
        "awaiting_shipping_location": False,
        "policy_ids": ["POL_SHIP_01", "POL_SHIP_02"],
    }


def extract_needs_from_message(
    message: str,
    current_needs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Trích xuất nhu cầu khách hàng (known_needs) bằng regex ranh giới từ (không dùng substring thô).
    Giữ lại các trường đã biết trước đó trừ khi khách chủ động cập nhật giá trị mới.
    """
    needs = empty_known_needs()
    if isinstance(current_needs, dict):
        for k in needs:
            if current_needs.get(k) is not None:
                needs[k] = current_needs[k]

    raw_norm = normalize_vn(message or "")
    slang_norm = normalize_messenger_slang(message or "")
    combined = f"{raw_norm} {slang_norm}".strip()
    if not combined:
        return needs

    # Đối tượng sử dụng (recipient)
    if re.search(r"\b(?:ong ba|ong ba noi|ong ba ngoai)\b", combined):
        needs["recipient"] = "ong_ba"
    elif re.search(r"\b(?:cha me|bo me|ba me)\b", combined):
        needs["recipient"] = "cha_me"
    elif re.search(r"\b(?:nguoi gia|nguoi lon tuoi|lon tuoi|cao tuoi)\b", combined):
        needs["recipient"] = "ong_ba"
    elif re.search(
        r"\b(?:cho be|tre em|tre nho|con nho|be nha minh|con minh|be \d+\s*(?:tuoi|thang)|chau \d+\s*(?:tuoi|thang))\b",
        combined,
    ):
        needs["recipient"] = "be"

    elif re.search(r"\b(?:ba bau|me bau|mang thai|phu nu sau sinh)\b", combined):
        needs["recipient"] = "ba_bau"
    elif re.search(r"\b(?:nguoi om|tham nguoi om|moi om day|phau thuat|nguoi benh)\b", combined):
        needs["recipient"] = "nguoi_om"
    elif re.search(r"\b(?:bieu sep|tang sep|doi tac|cap tren)\b", combined):
        needs["recipient"] = "sep_doi_tac"
    elif re.search(r"\b(?:dong nghiep|nhan vien|co quan)\b", combined):
        needs["recipient"] = "dong_nghiep"
    elif re.search(r"\b(?:gia dinh|ca nha|nha minh)\b", combined) and not needs.get("recipient"):
        needs["recipient"] = "gia_dinh"

    ages = list(re.finditer(r"\b(\d+)\s*(tuoi|thang)\b", combined))
    # "chị 30 tuổi mua cho bé 3 tuổi": tuổi của bé mới là tuổi người dùng
    age_match = next((a for a in ages if a.group(2) == "thang" or int(a.group(1)) < 18), None)
    if ages and not age_match:
        says_child = re.search(r"\b(?:be|tre em|tre nho|con nho)\b", combined)
        if needs.get("recipient") in (None, "be") and not says_child:
            needs["recipient"] = (
                "ba_bau" if re.search(r"\bbau\b", combined)
                else "ong_ba" if int(ages[0].group(1)) >= 55
                else "nguoi_lon"
            )
        needs["child_age"] = None
    elif age_match:
        needs["child_age"] = f"{age_match.group(1)} {age_match.group(2)}"
        if re.search(r"\b(?:be|chau|con nho)\b", combined):
            # In phrases such as "đổi sang cho cháu 5 tuổi", the new recipient
            # takes precedence over an older recipient mentioned earlier.
            needs["recipient"] = "be"

    # Mục đích (purpose)
    if re.search(
        r"\b(?:hop qua|qua bieu|qua tang|bieu tang|di bieu|lam qua|tang sep|bieu sep|bieu ong ba|bieu bo me|qua tet|bieu nhan vien|bieu dong nghiep|cho dong nghiep|tang dong nghiep)\b",
        combined,
    ):
        needs["purpose"] = "bieu_tang"
    elif re.search(r"\b(?:tham benh|tham nguoi om|di tham)\b", combined):
        needs["purpose"] = "tham_benh"
    elif re.search(r"\b(?:hang ngay|moi ngay|thuong xuyen|dinh ky|tai nha|o nha|boi bo hang ngay)\b", combined):
        needs["purpose"] = "hang_ngay"
    elif re.search(r"\b(?:dung thu|uong thu|an thu)\b", combined):
        needs["purpose"] = "dung_thu"

    # Chế độ ăn / kiêng (dietary) — tránh bắt nhầm phủ định ("không cần kiêng ngọt")
    neg_dietary_re = re.compile(
        r"\b(?:khong can|chua can|chang can|khong phai|khong he|binh thuong khong|khong)\s+(?:kieng ngot|kieng duong|an kieng|it ngot)\b"
        r"|\b(?:khong bi|khong mac)\s+tieu duong\b"
    )
    if neg_dietary_re.search(combined) and needs.get("dietary") == "khong_duong":
        needs["dietary"] = None
    dietary_text = neg_dietary_re.sub(" ", combined)
    if re.search(
        r"\b(?:khong duong|kieng ngot|kieng duong|it ngot|so ngot|an kieng|isomalt|tieu duong|sugar free)\b",
        dietary_text,
    ):
        needs["dietary"] = "khong_duong"
    elif re.search(r"\b(?:an chay|thuc duong)\b", combined):
        needs["dietary"] = "an_chay"
    elif re.search(r"\b(?:eat clean|giam can|salad)\b", combined):
        needs["dietary"] = "eat_clean"

    # Ngân sách (budget)
    b_min, b_max = parse_budget_range(message or "")
    if b_min is not None or b_max is not None:
        needs["budget_min"] = b_min
        needs["budget_max"] = b_max

    # Khu vực / địa chỉ giao hàng đã biết (shipping_zone, shipping_location)
    loc_info = extract_shipping_location_info(message or "")
    if loc_info:
        needs["shipping_zone"] = loc_info["zone"]
        needs["shipping_location"] = loc_info["label"]

    # Số lượng đặt mua (qty) — loại bỏ thông số dung tích/quy cách/liều dùng & bỏ qua câu hỏi/B2B
    cleaned = re.sub(r"\(\s*\d+\s*(?:hu|goi|chen|cay|vi)\s*\)", " ", raw_norm)
    cleaned = re.sub(
        r"\b(?:loc|khay|hop qua|hop|tui|tho)\s+\d+\s*(?:hu|goi|chen|cay|vi|g|gr|kg|ml)\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(
        r"\b(?:uong|an|dung|tang|xin|hoi)\s+them\s+\d+\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(
        r"\b\d+\s*(?:vi|loai|phan tram|%|ml|g|gr|gram|kg|k|nghin|ngan|tr|trieu|d|dong|vnd|tuoi|thang|nam|ngay|gio|tieng|km)\b",
        " ",
        cleaned,
    )
    is_b2b_oos = bool(re.search(r"\b(?:in logo|dai ly|hoa don vat|hoa don do|xuat vat|chiet khau si)\b", raw_norm))
    has_strong_order = bool(
        re.search(r"\b(?:doi sang|thay bang|chuyen sang)\b.*\b(?:lay|dat|mua|chot)\b", raw_norm)
    )
    is_interrogative_qty = (
        ("?" in (message or ""))
        or bool(
            re.search(
                r"\b(?:co duoc|co sao khong|co bi|co can|co phai|xach tay|ky gui|may bay|tang them|bot tien|bao nhieu|the nao|ra sao|hay phai|moi ngay)\b",
                raw_norm,
            )
        )
    ) and not has_strong_order
    if not is_b2b_oos and not is_interrogative_qty:
        qty_m = re.search(
            r"\b(?:dat|mua|lay|chot|chon|them)\s+(?:(?:cho\s+(?:minh|em|anh|chi)|giup\s+(?:minh|em|anh|chi)|them)\s+)*(\d+)\b",
            cleaned,
        )
        if not qty_m and len(cleaned.split()) <= 4:
            qty_m = re.match(
                r"^\s*(\d+)\s*(?:hop qua|hop|hu|loc|khay|chen|goi|tui|chai|tho|thung)\s*$",
                cleaned,
            )
        if qty_m:
            raw_q = qty_m.group(1)
            if raw_q and int(raw_q) > 0:
                needs["qty"] = int(raw_q)

    return needs


def infer_product_line_for_code(product_code: str) -> str | None:
    target = (product_code or "").strip().upper()
    if not target:
        return None
    for line_def in PRODUCT_LINE_DEFINITIONS:
        if line_def["line_id"] == "all_yen_chung_overview":
            continue
        for _, pairs in line_def["groups"]:
            for code, _ in pairs:
                if code == target:
                    return str(line_def["line_id"])
    return None


def format_session_context_tag(ctx: dict[str, Any] | None) -> str:
    """Đóng gói thẻ siêu gọn <ngu_canh_phien> (~40-60 tokens); bỏ qua hoàn toàn nếu chưa có ngữ cảnh."""
    if not isinstance(ctx, dict):
        return ""
    codes = [
        str(c).strip().upper()
        for c in (ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        if str(c).strip()
    ][:4]
    line_id = ctx.get("active_product_line") or None
    active_fmt = ctx.get("active_format") or None
    raw_needs = ctx.get("known_needs") if isinstance(ctx.get("known_needs"), dict) else {}
    compact_needs = {k: v for k, v in raw_needs.items() if v is not None and v != ""}
    payload: dict[str, Any] = {}
    if codes:
        payload["active_product_codes"] = codes
    if line_id:
        payload["active_product_line"] = line_id
    if active_fmt:
        payload["active_format"] = active_fmt
    if ctx.get("awaiting_shipping_location"):
        payload["awaiting_shipping_location"] = True
    if compact_needs:
        payload["known_needs"] = compact_needs
    if not payload:
        return ""
    return "<ngu_canh_phien>\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n</ngu_canh_phien>"


def reconstruct_session_context_from_history(
    history: list[dict[str, Any]],
    catalog: CatalogStore,
) -> dict[str, Any]:
    """Khôi phục active_product và known_needs từ tối đa 30 tin nhắn gần nhất khi DB chưa có session_context_json."""
    ctx = empty_session_context()
    if not history:
        return ctx
    recent = history[-30:]
    prods_by_name_len = sorted(
        [p for p in catalog.products if p.get("_norm_name")],
        key=lambda x: len(x["_norm_name"]),
        reverse=True,
    )
    last_user_msg = ""
    for msg in recent:
        role = msg.get("role")
        content = str(msg.get("content") or "")
        if msg.get("business_state") == "CONSULT_MEDICAL_DISCLAIMER":
            continue
        if role == "user":
            if is_medical_treatment_query(content):
                continue
            last_user_msg = content
            ctx["known_needs"] = extract_needs_from_message(content, ctx["known_needs"])
            exp_codes = catalog.extract_explicit_codes(content)
            if exp_codes:
                ctx["active_product_codes"] = exp_codes[:3]
                ctx["last_product_codes"] = exp_codes[:3]
                ctx["active_product_line"] = infer_product_line_for_code(exp_codes[0])
            else:
                named = catalog.match_single_product_by_name(content)
                if named:
                    ctx["active_product_codes"] = [named["product_code"]]
                    ctx["last_product_codes"] = [named["product_code"]]
                    ctx["active_product_line"] = infer_product_line_for_code(named["product_code"])
                else:
                    sc = match_product_line_showcase(catalog, content)
                    if sc is not None:
                        ctx["active_product_codes"] = list(sc["codes"][:4])
                        ctx["last_product_codes"] = list(sc["codes"][:4])
                        ctx["last_product_line_codes"] = list(sc["codes"])
                        ctx["active_product_line"] = sc["line_id"]
        elif role == "assistant":
            b_state = str(msg.get("business_state") or "")
            if b_state == "AWAITING_EXPIRY_PHOTO":
                ctx["awaiting_expiry_photo"] = True
            else:
                ctx["awaiting_expiry_photo"] = False
            if b_state in ("CONSULT_MISSING_FIELD", "CONSULT_SUGGEST_HANDOFF") and last_user_msg:
                ctx["pending_handoff_reason"] = last_user_msg
            elif b_state == "HANDOFF_SAVED":
                ctx["pending_handoff_reason"] = None
            norm_rep = f" {normalize_vn(content)} "
            if "bo sung giup em dia chi" in norm_rep or "tinh thanh nhan hang de em" in norm_rep:
                ctx["awaiting_shipping_location"] = True
            else:
                ctx["awaiting_shipping_location"] = False
            found_in_reply: list[str] = []
            for p in prods_by_name_len:
                if len(p["_norm_name"]) >= 10 and f" {p['_norm_name']} " in norm_rep:
                    if p["product_code"] not in found_in_reply:
                        found_in_reply.append(p["product_code"])
                    if len(found_in_reply) >= 4:
                        break
            if found_in_reply:
                ctx["active_product_codes"] = found_in_reply[:3]
                ctx["last_product_codes"] = found_in_reply[:3]
                if not ctx.get("active_product_line"):
                    ctx["active_product_line"] = infer_product_line_for_code(found_in_reply[0])
    return ctx


def _classify_product_unit_family(products: list[dict[str, Any]]) -> str:
    """Phân loại nhóm đơn vị thật của danh sách sản phẩm để đặt câu hỏi cuối đúng quy cách."""
    codes = {str(p.get("product_code") or "").upper() for p in products if p}
    cats = {str(p.get("category") or "") for p in products if p}
    if not codes and not cats:
        return "yen_jar"
    if codes and codes.issubset({"DT-RT100", "DT-RH100", "DT-RH240", "KS-RN100"}):
        return "rong_nho"
    if codes and codes.issubset({"TTRN", "TTRN500", "TTRN1000", "TM4V"}):
        return "thach"
    if cats == {"Rong nho & Thạch Okinawa"}:
        if any(c in codes for c in ("DT-RT100", "DT-RH100", "DT-RH240", "KS-RN100")):
            return "rong_nho"
        return "thach"
    if cats == {"Chè Tổ Yến DTNest"} or (codes and codes.issubset({"CYRN", "CYNV", "CYH2", "CYH4", "HCYTT"})):
        return "che_yen"
    if codes and all(c.startswith("BJ") for c in codes):
        return "baby_joy"
    if codes == {"DT-YT800"}:
        return "yen_tho"
    if codes and codes.issubset({"DT-STK70", "DT-STK70C4"}):
        return "sua_yen"
    return "yen_jar"


def sanitize_known_needs_for_products(
    known_needs: dict[str, Any] | None,
    products: list[dict[str, Any]],
    switched_line: bool = False,
) -> dict[str, Any]:
    """
    Khi khách chuyển sang nhóm sản phẩm khác (ví dụ từ Yến không đường sang Rong nho / Thạch / Baby Joy),
    xóa các thuộc tính đặc thù của dòng cũ không còn áp dụng (như 'khong_duong' Isomalt hay số lượng cũ),
    nhưng giữ lại thông tin chung (đối tượng, ngân sách).
    """
    cleaned = dict(known_needs or {})
    family = _classify_product_unit_family(products)
    if family in ("rong_nho", "thach", "baby_joy", "che_yen", "sua_yen", "yen_tho"):
        if cleaned.get("dietary") == "khong_duong":
            cleaned["dietary"] = None
    if switched_line:
        cleaned["qty"] = None
    return cleaned


_FRACTIONAL_PACK_RE = re.compile(
    r"(?:"
    r"\b(?:nua|1\s*/\s*2|0[.,]\d+|[1-9]\d*[.,]\d+)\s*(?:hop qua|hop|goi|tui|loc|khay|hu|chen|tho|thung|chai|kg|ky|can)\b"
    r"|\b\d+\s*(?:hop qua|hop|goi|tui|loc|khay|hu|chen|tho|thung|chai|kg|ky|can)\s*ruoi\b"
    r"|\b(?:mua|ban|lay|dat|tach|xe)\s+(?:cho\s+(?:minh|em|anh|chi)\s+)?(?:le\s+)?(?:nua|1\s*/\s*2|0[.,]\d+)\b"
    r"|\b(?:tach le|xe le|ban le|mua le)\s+(?:1|2|vai|tung)?\s*(?:goi nho|goi 20g|cay thach|thanh thach)\b"
    r")"
)
_DOSAGE_HALF_JAR_GUARD_RE = re.compile(
    r"\b(?:an|uong|dung)\s+1\s*/\s*2\s*(?:den\s*1\s*)?hu\s*(?:/|\s*moi\s*)?(?:ngay|lan|bua)\b"
    r"|\bbe\s+\d+\s*(?:tuoi|thang)\b.*\b1\s*/\s*2\b"
)


def _strip_accents_keep_math(text: str) -> str:
    """Bỏ dấu tiếng Việt nhưng GIỮ NGUYÊN dấu chấm, phẩy, gạch chéo (0.5, 0,5, 1/2) để bắt số thập phân/phân số."""
    t = (text or "").lower().replace("đ", "d")
    t = unicodedata.normalize("NFD", t)
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", t).strip()


def detect_fractional_or_split_request(message: str) -> bool:
    """Nhận diện câu hỏi hoặc yêu cầu đặt số lượng lẻ / tách nửa hộp ('nửa hộp rong nho', '0.5 hộp', '1/2 lốc', '1 hộp rưỡi')."""
    if not message:
        return False
    norm = _strip_accents_keep_math(message)
    if not norm:
        return False
    if _DOSAGE_HALF_JAR_GUARD_RE.search(norm):
        return False
    norm = re.sub(r"\bnua (?:ky|ki|kg|kilo|can)\b", "500g", norm)  # "nửa ký" là khối lượng 500g, không phải nửa hộp
    return bool(_FRACTIONAL_PACK_RE.search(norm))


def build_fractional_pack_reply(
    message: str,
    catalog: CatalogStore,
    active_codes: list[str] | None = None,
    is_order_intent: bool = False,
) -> dict[str, Any]:
    """
    Trả lời trực tiếp, ngắn gọn (< 100 từ) và bám 100% giá động từ Products.csv khi khách hỏi mua nửa hộp / số lẻ,
    đồng thời gợi ý đúng quy cách nhỏ nhất hoặc chia sẵn tiện dùng của dòng sản phẩm đó.
    """
    slang_q = normalize_messenger_slang(message)
    act_codes = [str(c).upper() for c in (active_codes or []) if c]
    act_prods = [p for c in act_codes if (p := catalog.get_by_code(c))]

    # Xác định nhóm sản phẩm từ câu hỏi hiện tại trước; nếu câu hỏi không nêu tên SP thì dựa vào active_codes
    family = ""
    if "thach" in slang_q:
        family = "thach"
    elif "che yen" in slang_q or "che to yen" in slang_q:
        family = "che_yen"
    elif "baby joy" in slang_q or "nuoc trai cay" in slang_q:
        family = "baby_joy"
    elif "rong nho" in slang_q:
        family = "rong_nho"
    elif "tho" in slang_q or "800g" in slang_q:
        family = "yen_tho"
    elif "sua yen" in slang_q:
        family = "sua_yen"
    elif any(k in slang_q for k in ("yen", "dtnest", "khanest", "hop qua", "loc")):
        family = "yen_jar"
    elif act_prods:
        family = _classify_product_unit_family(act_prods)
    else:
        family = "yen_jar"

    def _fmt(p: dict[str, Any]) -> str:
        return f"{p['price_vnd']:,}".replace(",", ".") + f"đ/{p['unit']}"

    suggested_codes: list[str] = []
    line_id: str | None = None
    lines: list[str] = []

    if is_order_intent:
        lines.append(
            "Dạ Siêu thị DT chỉ lên đơn theo số lượng nguyên dương (1, 2, 3...) ứng với nguyên đơn vị quy cách niêm yết, chưa tách lẻ nửa hộp/lốc hay số thập phân ạ."
        )
    else:
        lines.append(
            "Dạ hiện Siêu thị DT chỉ bán theo nguyên đơn vị quy cách niêm yết (tối thiểu từ 1 gói, 1 hộp hoặc 1 hũ nguyên, chưa bán tách lẻ nửa hộp ạ)."
        )

    if family == "rong_nho":
        line_id = "rong_nho_okinawa"
        p_zip = catalog.get_by_code("DT-RT100")
        p_box5 = catalog.get_by_code("DT-RH100")
        lines.append("Nếu muốn chia nhỏ từng bữa cho tiện bảo quản, anh/chị có thể chọn:")
        if p_zip and p_zip.get("in_stock"):
            suggested_codes.append("DT-RT100")
            lines.append(f"- {p_zip['product_name']}: {_fmt(p_zip)} (dùng tới đâu khóa kín túi zip tới đó).")
        if p_box5 and p_box5.get("in_stock"):
            suggested_codes.append("DT-RH100")
            lines.append(f"- {p_box5['product_name']}: {_fmt(p_box5)} (chia sẵn 5 gói nhỏ 20g, mỗi bữa mở 1 gói).")
        lines.append(
            "Anh/chị muốn chốt số lượng nguyên là 1 gói zip 100g hay 1 hộp 5 gói nhỏ để em ghi nhận đơn nháp ạ?"
            if is_order_intent
            else "Anh/chị muốn lấy 1 gói zip 100g hay 1 hộp 5 gói nhỏ dùng thử ạ?"
        )
    elif family == "thach":
        line_id = "thach_rong_nho"
        p_500 = catalog.get_by_code("TTRN500")
        p_box = catalog.get_by_code("TTRN")
        lines.append("Để mua quy cách nhỏ gọn vừa ăn, anh/chị có thể chọn:")
        if p_500 and p_500.get("in_stock"):
            suggested_codes.append("TTRN500")
            lines.append(f"- {p_500['product_name']}: {_fmt(p_500)}.")
        if p_box and p_box.get("in_stock"):
            suggested_codes.append("TTRN")
            lines.append(f"- {p_box['product_name']}: {_fmt(p_box)} (gồm 15 cây thanh nhỏ tiện ăn dần).")
        lines.append("Anh/chị muốn chọn 1 túi 500g hay 1 hộp 15 cây ạ?")
    elif family == "che_yen":
        line_id = "che_to_yen"
        p_rn = catalog.get_by_code("CYRN")
        p_nv = catalog.get_by_code("CYNV")
        p_h2 = catalog.get_by_code("CYH2")
        lines.append("Nếu chưa cần lấy hộp lớn, anh/chị có thể mua Chén lẻ ăn liền hoặc Hộp đôi 2 chén:")
        if p_rn and p_rn.get("in_stock"):
            suggested_codes.append("CYRN")
            lines.append(f"- {p_rn['product_name']}: {_fmt(p_rn)}.")
        if p_nv and p_nv.get("in_stock"):
            suggested_codes.append("CYNV")
            lines.append(f"- {p_nv['product_name']}: {_fmt(p_nv)}.")
        if p_h2 and p_h2.get("in_stock"):
            suggested_codes.append("CYH2")
            lines.append(f"- {p_h2['product_name']}: {_fmt(p_h2)}.")
        lines.append("Anh/chị muốn lấy mấy chén lẻ hay chọn 1 hộp 2 chén ạ?")
    elif family == "baby_joy":
        line_id = "nuoc_yen_baby_joy"
        p_bj = catalog.get_by_code("BJVD") or catalog.get_by_code("BJVDL")
        if p_bj and p_bj.get("in_stock"):
            suggested_codes.append(p_bj["product_code"])
            lines.append(
                f"Dòng Nước trái cây yến sào rong nho Baby Joy hiện bán theo Hộp tiêu chuẩn nguyên ({_fmt(p_bj)}) với các vị Dâu, Dưa lưới, Xoài, Vải đang sẵn hàng."
            )
        lines.append("Anh/chị muốn lấy 1 hộp Baby Joy vị nào để em ghi nhận ạ?")
    elif family == "yen_tho":
        line_id = "yen_duong_phen"
        p_tho = catalog.get_by_code("DT-YT800")
        p_hu = catalog.get_by_code("DT-YDP70")
        if p_tho and p_tho.get("in_stock"):
            suggested_codes.append("DT-YT800")
        if p_hu and p_hu.get("in_stock"):
            suggested_codes.append("DT-YDP70")
            lines.append(
                f"Thố yến tươi 800g chỉ bán nguyên thố ({_fmt(p_tho)}). Nếu muốn dùng khẩu phần nhỏ, anh/chị có thể chọn hũ lẻ {p_hu['product_name']} ({_fmt(p_hu)}) ạ."
            )
        lines.append("Anh/chị muốn lấy mấy hũ lẻ 70ml hay chọn nguyên 1 thố 800g ạ?")
    elif family == "sua_yen":
        line_id = "yen_tre_em"
        p_hu = catalog.get_by_code("DT-STK70")
        if p_hu and p_hu.get("in_stock"):
            suggested_codes.append("DT-STK70")
            lines.append(
                f"Nếu chưa muốn lấy nguyên khay 4 hũ, anh/chị có thể mua Hũ lẻ {p_hu['product_name']}: {_fmt(p_hu)} (mua lẻ 1, 2 hoặc 3 hũ đều được ạ)."
            )
        lines.append("Anh/chị muốn lấy mấy hũ lẻ Sữa yến cho bé dùng thử ạ?")
    else:
        # Dòng Yến chưng hũ / lốc / hộp quà -> gợi ý đúng Hũ lẻ 70ml tương ứng với dòng đang hỏi
        cand_codes = ["KN-YDP70", "DT-YDP70"]
        if "khong duong" in slang_q or any(c.startswith("DT-YKD") for c in act_codes):
            cand_codes = ["DT-YKD70"]
            line_id = "yen_khong_duong"
        elif "dong trung" in slang_q or any(c.startswith("DT-YDT") for c in act_codes):
            cand_codes = ["DT-YDT70"]
            line_id = "yen_dong_trung"
        elif "tu vi" in slang_q or any(c.startswith("DT-YTV") for c in act_codes):
            cand_codes = ["DT-YTV70"]
            line_id = "yen_tu_vi"
        elif any(k in slang_q for k in ("tre em", "cho be", "canxi", "taurine")) or any(
            c.startswith(("KN-YK", "DT-YK")) for c in act_codes
        ):
            cand_codes = ["KN-YKT70", "DT-YK70"]
            line_id = "yen_tre_em"
        else:
            line_id = "yen_duong_phen"

        lines.append("Nếu chưa cần lấy nguyên lốc hay hộp quà 6 hũ, anh/chị có thể mua Hũ lẻ 70ml (lấy 1, 2 hay 3 hũ tùy ý):")
        for c in cand_codes:
            p = catalog.get_by_code(c)
            if p and p.get("in_stock"):
                suggested_codes.append(c)
                lines.append(f"- {p['product_name']}: {_fmt(p)}.")
        lines.append(
            "Anh/chị muốn chốt mấy hũ lẻ 70ml (ví dụ 2 hoặc 3 hũ) để em ghi nhận đơn nháp ạ?"
            if is_order_intent
            else "Anh/chị muốn chọn mấy hũ lẻ 70ml dùng thử hay lấy nguyên 1 lốc/hộp ạ?"
        )

    suggested_prods = [p for c in suggested_codes if (p := catalog.get_by_code(c))]
    imgs: list[dict[str, str]] = []
    for p in suggested_prods:
        imgs.extend(build_product_gallery_items(p, max_images=2))

    return {
        "reply": "\n".join(lines),
        "codes": suggested_codes,
        "line_id": line_id,
        "products": suggested_prods,
        "images": imgs[:6],
    }


def _is_kids_shown_product(p: dict[str, Any]) -> bool:
    name = normalize_vn(str(p.get("product_name") or ""))
    return str(p.get("category") or "") == "Sản phẩm Trẻ em" or "tre em" in name or "baby joy" in name


def _is_gift_box_unit(p: dict[str, Any]) -> bool:
    return normalize_vn(str(p.get("unit") or "")).startswith(("hop qua", "hop premium"))


def build_friendly_recipient_and_need_question(
    products: list[dict[str, Any]],
    user_message: str = "",
    known_needs: dict[str, Any] | None = None,
) -> str:
    """Câu hỏi dẫn dắt cuối câu trả lời, luôn khớp với các sản phẩm vừa gợi ý.

    - Không nhắc "cho bé" khi danh sách vừa gợi ý không có sản phẩm trẻ em.
    - Danh sách toàn hộp quà thì hỏi chọn mẫu và số hộp, không hỏi "hũ lẻ hay lốc".
    - Không nhắc "Lốc 6 hũ" khi các sản phẩm vừa gợi ý không có quy cách lốc.
    """
    question = _build_friendly_recipient_and_need_question_raw(products, user_message, known_needs)
    shown = [p for p in products if p]
    if not shown:
        return question
    norm_q = normalize_vn(question)
    kids_shown = any(_is_kids_shown_product(p) for p in shown)
    if not kids_shown and re.search(r"\b(be|cho be|cac be)\b", norm_q) and "cac be" not in norm_q:
        question = _build_friendly_recipient_and_need_question_raw(
            products, user_message, {**(known_needs or {}), "recipient": None}, drop_kids=True
        )
        norm_q = normalize_vn(question)
    # Khách đã nói rõ người dùng ("ba mình", "mẹ mình"...) hoặc đang xem dòng không đường: không hỏi lại "chọn cho ai"
    if re.search(r"cho ong ba,? cha me", norm_q):
        msg_n = f" {normalize_vn(user_message or '')} "
        named_person = any(f" {k} " in msg_n for k in ("ba minh", "bo minh", "me minh", "cha minh", "ong minh", "ba noi", "ba ngoai", "ong noi", "ong ngoai", "bo me", "ong ba"))
        sugar_free_shown = all("khong duong" in normalize_vn(str(p.get("product_name") or "")) for p in shown)
        if sugar_free_shown or (named_person and (known_needs or {}).get("dietary") == "khong_duong"):
            return "Anh/chị muốn chọn Hũ lẻ dùng hằng ngày hay Hộp quà 6 hũ để biếu ạ?"
        if named_person:
            return "Anh/chị muốn mua dùng bồi bổ hằng ngày tại nhà hay làm quà biếu tặng ạ?"
    yen_like = all(normalize_vn(str(p.get("unit") or "")).startswith(("hu", "loc", "khay", "hop qua")) for p in shown)
    if yen_like and all(_is_gift_box_unit(p) for p in shown):
        return "Anh/chị chọn mẫu nào và lấy mấy hộp ạ?" if len(shown) > 1 or not re.search(r"\b(?:tam|khoang|duoi|tren|toi da|co|cam)\b.*\d+ ?(?:k|nghin|ngan|tram|trieu|tr|000)\b", normalize_vn(user_message or "")) else ""
    if yen_like and "loc" in norm_q.split():
        has_loc = False
        for p in shown:
            code = str(p.get("product_code") or "")
            base = re.sub(r"(L6|HQ|C4|C)$", "", code)
            if code.endswith("L6") or (base + "L6") in _KNOWN_CODES_WITH_LOC:
                has_loc = True
                break
        if not has_loc:
            return "Anh/chị muốn lấy hũ lẻ hay hộp quà, và mấy phần ạ?" if any(_is_gift_box_unit(p) for p in shown) else "Anh/chị dự định lấy mấy hũ ạ?"
    return question


# Mã có quy cách lốc 6 hũ (dựa theo danh mục hiện tại); cập nhật khi thêm mã lốc mới
_KNOWN_CODES_WITH_LOC = frozenset({"KN-YDP70L6", "KN-YKT70L6", "KN-YKC70L6", "DT-YDP70L6", "DT-YK70L6", "DT-YTV70L6", "DT-YDT70L6"})


def _build_friendly_recipient_and_need_question_raw(
    products: list[dict[str, Any]],
    user_message: str = "",
    known_needs: dict[str, Any] | None = None,
    drop_kids: bool = False,
) -> str:
    """
    Tạo tối đa MỘT câu hỏi tiếp theo ngắn gọn, đúng bước kế tiếp và ĐÚNG ĐƠN VỊ THẬT của sản phẩm đang xem,
    tuyệt đối không hỏi lại thông tin đã có trong known_needs và không gán nhầm 'Hũ lẻ / Hộp quà 6 hũ' cho Rong nho / Thạch / Chè yến.
    """
    family = _classify_product_unit_family(products)
    safe_prior = sanitize_known_needs_for_products(known_needs, products, switched_line=False)
    merged_needs = sanitize_known_needs_for_products(
        extract_needs_from_message(user_message or "", safe_prior),
        products,
        switched_line=False,
    )
    norm_msg = normalize_vn(user_message or "")
    recipient = merged_needs.get("recipient")
    if drop_kids and recipient == "be":
        recipient = None
        if dietary_hint := merged_needs.get("dietary"):
            if dietary_hint == "khong_duong":
                return "Anh/chị muốn chọn Hũ lẻ dùng hằng ngày hay Hộp quà 6 hũ để biếu ạ?"
    purpose = merged_needs.get("purpose")
    dietary = merged_needs.get("dietary")
    child_age = merged_needs.get("child_age")
    qty = merged_needs.get("qty")

    # Nhánh riêng theo đơn vị thật cho Rong nho, Thạch, Chè yến, Baby Joy, Yến thố
    if family == "rong_nho":
        if purpose in ("bieu_tang", "tham_benh"):
            return "Anh/chị muốn chọn Hộp 100g (5 gói nhỏ) hay Hộp lớn 240g (12 gói) để làm quà tặng và lấy mấy hộp ạ?"
        if purpose or dietary in ("an_chay", "eat_clean") or recipient:
            return "Anh/chị muốn chọn Gói zip 100g, Hộp 5 gói nhỏ hay Hộp lớn 240g và lấy mấy gói/hộp ạ?"
        return "Anh/chị chọn rong nho cho bữa ăn gia đình, ăn chay hằng ngày hay làm quà đặc sản ạ?"

    if family == "thach":
        if recipient or purpose:
            return "Anh/chị muốn lấy Túi lưới 500g, Hộp 15 cây thạch thanh hay Hộp 12 gói thạch mềm ạ?"
        return "Anh/chị chọn thạch rong nho cho bé ăn vặt ở nhà hay mua đãi tiệc / làm quà ạ?"

    if family == "che_yen":
        if purpose in ("bieu_tang", "tham_benh") or recipient == "sep_doi_tac":
            return "Anh/chị muốn chọn Hộp quà 2 chén, Hộp 4 chén hay bản Premium 4 chén để đi biếu ạ?"
        if purpose == "hang_ngay" or recipient:
            return "Anh/chị muốn lấy Chén lẻ ăn liền (Rong nho / Ngũ vị) hay Hộp quà 2–4 chén ạ?"
        return "Anh/chị đang chọn Chè tổ yến để dùng bữa phụ tại nhà hay tìm hộp quà biếu tặng ạ?"

    if family == "baby_joy":
        return "Anh/chị muốn chọn Baby Joy vị nào (Dâu, Dưa lưới, Xoài, Vải) và lấy mấy hộp ạ?"

    if family == "yen_tho":
        return "Anh/chị chọn Thố yến tươi 800g để cả gia đình dùng hay làm quà biếu, và dự định lấy mấy thố ạ?"

    if family == "sua_yen":
        return "Anh/chị muốn lấy Hũ lẻ 70ml cho bé dùng thử hay Khay 4 hũ tiện dùng trong tuần ạ?"

    # Từ đây trở xuống là nhóm Yến chưng hũ 70ml / Lốc 6 hũ / Hộp quà 6 hũ
    if recipient in ("ong_ba", "cha_me") and not dietary:
        return "Ông bà nhà mình có cần kiêng ngọt không ạ?"

    if recipient == "be":
        if child_age or re.search(r"\b\d+\s*(?:tuoi|thang)\b", norm_msg) or (purpose and qty is None):
            return "Anh/chị muốn chọn hũ lẻ cho bé dùng thử hay Lốc 6 hũ dùng định kỳ ạ?"
        return "Bé nhà mình hiện mấy tuổi để em gợi ý dòng và liều dùng phù hợp ạ?"

    if purpose == "tham_benh" and not qty:
        return "Anh/chị muốn chọn Hộp quà có túi xách đi thăm hay Lốc 6 hũ dùng tại nhà ạ?"

    if recipient == "dong_nghiep":
        return "Anh/chị dự kiến tầm ngân sách khoảng bao nhiêu và cần lấy mấy hộp để em chọn mẫu gọn đẹp nhất ạ?"

    if recipient == "sep_doi_tac" or (recipient and purpose):
        if purpose == "hang_ngay":
            return "Anh/chị muốn chọn hũ lẻ hay Lốc 6 hũ tiết kiệm và lấy mấy phần ạ?"
        return "Anh/chị dự định lấy mấy hộp/hũ để em hỗ trợ ghi nhận đơn nháp ạ?"

    if dietary == "khong_duong" and not purpose:
        return "Anh/chị muốn chọn Hũ lẻ dùng hằng ngày hay Hộp quà 6 hũ để biếu ạ?"

    if purpose and not recipient:
        return "Anh/chị dự định chọn cho ông bà, cha mẹ, người cần bồi bổ hay các bé ạ?"

    if recipient and not purpose:
        return "Anh/chị muốn mua dùng bồi bổ hằng ngày tại nhà hay làm quà biếu tặng ạ?"

    cats = {str(p.get("category") or "") for p in products if p}
    if cats == {"Sản phẩm Trẻ em"}:
        if child_age:
            return "Anh/chị chọn dùng hằng ngày hay làm quà tặng cho bé ạ?"
        return "Bé nhà mình hiện mấy tuổi và anh/chị chọn dùng hằng ngày hay làm quà tặng ạ?"

    return "Anh/chị đang chọn cho ông bà, cha mẹ, các bé dùng hằng ngày hay làm quà biếu tặng ạ?"


def match_product_line_showcase(
    catalog: CatalogStore,
    query: str,
    known_needs: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Nhận diện khi khách hàng muốn tìm hiểu / xem các phân loại, giá cả và hình ảnh của một dòng sản phẩm cụ thể
    (ví dụ: "Tôi muốn tìm hiểu sản phẩm yến chưng đường phèn", "Rong nho tách nước có những loại nào?").
    Trả về dict {line_id, reply, codes, images} từ dữ liệu sống của CatalogStore hoặc None nếu không thuộc mẫu này.
    """
    if not query:
        return None
    if detect_fractional_or_split_request(query):
        return None
    if re.search(
        r"\b(?:chat tao dong|thuc vat|dong vat|gelatin|thuan chay|an chay|chenh nhau|lech nhau|so voi|khac nhau|thuong hieu con"
        r"|khong co tu lanh|khong tu lanh|cam trai|du lich|mang di|dau giam|co sao khong|de ngoai|qua dem)\b",
        normalize_vn(query),
    ):
        return None
    if catalog.find_explicit_codes(query):
        return None
    min_b, max_b = parse_budget_range(query)
    if min_b is not None or max_b is not None:
        return None

    slang_norm = normalize_messenger_slang(query)
    padded = f" {slang_norm} "

    if any(excl in slang_norm for excl in PRODUCT_LINE_FAQ_EXCLUSIONS):
        return None

    # Rào chắn an toàn trẻ sơ sinh / độ tuổi ăn được chưa -> nhường FAQ/Y tế trả lời cảnh báo dưới 1 tuổi
    if re.search(
        r"\b(?:[1-9]|1[01])\s*thang(?:\s*tuoi)?\b|\b(?:be|tre)\s+may\s+thang\b|\bduoi\s+1\s*tuoi\b|\b(?:an|uong|dung)\s+duoc\s+chua\b",
        slang_norm,
    ):
        return None

    # Nếu câu hỏi khớp mạnh với 1 mục FAQ chuyên sâu trong Policies_FAQ -> nhường FAQ trả lời trực tiếp thay vì liệt kê dòng SP
    pol_scored = catalog.search_policies_scored(query, limit=1)
    if pol_scored and pol_scored[0][1] >= 34:
        top_pol = pol_scored[0][2]
        top_pol_topic = top_pol.get("topic", "")
        if top_pol_topic not in ("greeting_intro", "price_overview"):
            # Không để customer_faq của dòng khác (VD yến chưng) chặn câu hỏi tìm hiểu dòng rong nho / thạch / chè yến
            pol_norm = top_pol.get("_norm_all", "")
            conflict_other_line = (
                ("rong nho" in slang_norm and "rong nho" not in pol_norm)
                or ("che to yen" in slang_norm and "che" not in pol_norm)
                or ("baby joy" in slang_norm and "baby joy" not in pol_norm)
            )
            if not conflict_other_line:
                return None

    matched_def: dict[str, Any] | None = None
    for line_def in PRODUCT_LINE_DEFINITIONS:
        if any(ex in slang_norm for ex in line_def["exclusions"]):
            continue
        if any(f" {trig} " in padded or trig in slang_norm for trig in line_def["triggers"]):
            matched_def = line_def
            break

    # Hỗ trợ thêm cách hỏi gộp "yến" + "đường phèn" tách rời (ví dụ "yến sào vị đường phèn")
    if matched_def is None and "duong phen" in slang_norm and any(w in slang_norm for w in ("yen", "dtnest", "khanest")):
        if not any(ex in slang_norm for ex in ("tu vi", "dong trung", "khong duong", "tre em", "cho be")):
            matched_def = next((d for d in PRODUCT_LINE_DEFINITIONS if d["line_id"] == "yen_duong_phen"), None)

    if matched_def is None:
        return None

    req_attrs = [a for a in detect_requested_attributes(query) if a not in ("price", "in_stock")]
    is_explicit_full_showcase = any(
        k in slang_norm
        for k in ("tim hieu", "co nhung loai nao", "co may loai", "bang gia", "cac loai")
    )
    if req_attrs and not is_explicit_full_showcase and not matched_def.get("include_full_details"):
        return None

    # Nếu khách đã thu hẹp quy cách cụ thể của Thạch rong nho ("hộp thạch rong nho" / "thạch rong nho túi lưới")
    # mà không hỏi bảng đầy đủ -> nhường search_products lọc đúng 2 mẫu quy cách đó thay vì đổ cả 4 mã
    if matched_def["line_id"] == "thach_rong_nho" and not is_explicit_full_showcase:
        asks_hop = bool(re.search(r"\bhop\b", slang_norm))
        asks_tui = bool(re.search(r"\btui\b", slang_norm))
        if asks_hop != asks_tui:
            return None

    # Khách đang hỏi/chọn riêng Hũ lẻ 70ml Sữa yến (không hỏi bảng đầy đủ / khay) -> nhường lớp chọn mã đơn lẻ DT-STK70
    if matched_def["line_id"] == "sua_yen" and not is_explicit_full_showcase:
        if re.search(r"\b(?:70\s*ml|hu le)\b", slang_norm) and not re.search(r"\b(?:khay|4 hu)\b", slang_norm):
            return None

    # Khách chỉ hỏi riêng "hộp quà" của 1 dòng yến (VD: "tôi muốn hộp quà yến chưng đường phèn") mà không hỏi bảng đầy đủ
    # -> lọc chỉ giữ các mã Hộp quà (HQ), tránh đổ tràn cả 7 quy cách (hũ lẻ, lốc, khay)
    gift_only_filtered = False
    if (
        not is_explicit_full_showcase
        and re.search(r"\bhop qua\b", slang_norm)
        and not re.search(r"\b(?:hu le|loc|khay|tat ca|cac quy cach)\b", slang_norm)
        and matched_def["line_id"] in ("yen_duong_phen", "yen_tre_em", "yen_tu_vi", "yen_dong_trung", "yen_khong_duong")
    ):
        hq_groups = [
            (label, [(c, t) for c, t in pairs if c.endswith("HQ")])
            for label, pairs in matched_def["groups"]
        ]
        hq_groups = [(label, pairs) for label, pairs in hq_groups if pairs]
        if hq_groups:
            matched_def = {
                **matched_def,
                "groups": hq_groups,
                "purpose_question": "Anh/chị muốn chọn mẫu hộp quà nào ạ?",
            }
            gift_only_filtered = True

    # Khách nêu đúng một hãng (DTNest / KhaNest): chỉ liệt kê quy cách của hãng đó.
    brand_prefix = None
    if re.search(r"\bdt ?nest\b", slang_norm) and not re.search(r"\bkha ?nest\b", slang_norm):
        brand_prefix = "DT-"
    elif re.search(r"\bkha ?nest\b", slang_norm) and not re.search(r"\bdt ?nest\b", slang_norm):
        brand_prefix = "KN-"
    if brand_prefix:
        kept = [(label, [(c, t) for c, t in pairs if c.startswith(brand_prefix)]) for label, pairs in matched_def["groups"]]
        kept = [(label, pairs) for label, pairs in kept if pairs]
        if kept and len(kept) < len(matched_def["groups"]) or sum(len(x[1]) for x in kept) < sum(len(x[1]) for x in matched_def["groups"]):
            matched_def = {**matched_def, "groups": kept}

    total_variants = 0
    for _, code_pairs in matched_def["groups"]:
        for code, _ in code_pairs:
            if catalog.get_by_code(code) is not None:
                total_variants += 1
    if total_variants == 0:
        return None

    if matched_def.get("include_full_details"):
        lines = [
            f"Dạ dòng {matched_def['display_name']} {matched_def['intro']}. Hiện có {total_variants} quy cách niêm yết:"
        ]
    elif matched_def["line_id"] == "all_yen_chung_overview":
        lines = [
            f"Dạ các dòng tổ yến chưng sẵn tại Siêu thị DT hiện có {total_variants} nhóm chính:"
        ]
    elif gift_only_filtered:
        lines = [
            f"Dạ dòng {matched_def['display_name']} dạng hộp quà 6 hũ hiện có {total_variants} mẫu:"
        ]
    else:
        lines = [
            f"Dạ dòng {matched_def['display_name']} hiện có {total_variants} quy cách niêm yết:"
        ]

    shown_codes: list[str] = []
    shown_prods: list[dict[str, Any]] = []
    images: list[dict[str, str]] = []
    sample_prod: dict[str, Any] | None = None
    keep_role_note = matched_def["line_id"] == "all_yen_chung_overview"

    for group_title, code_pairs in matched_def["groups"]:
        group_lines: list[str] = []
        for code, role_note in code_pairs:
            prod = catalog.get_by_code(code)
            if not prod:
                continue
            if sample_prod is None and prod.get("in_stock"):
                sample_prod = prod
            shown_codes.append(prod["product_code"])
            shown_prods.append(prod)
            price_str = f"{prod['price_vnd']:,}".replace(",", ".") + "đ"
            unit_txt = str(prod.get("unit") or "").strip()
            name_norm = normalize_vn(prod["product_name"])
            unit_norm = normalize_vn(unit_txt)
            has_unit_already = bool(
                unit_norm
                and (
                    unit_norm in name_norm
                    or (
                        "(" in prod["product_name"]
                        and any(
                            k in name_norm and k in unit_norm
                            for k in ("hop", "goi", "hu", "loc", "khay", "tui", "chen")
                        )
                    )
                )
            )
            price_unit = price_str if has_unit_already else f"{price_str}/{unit_txt}"
            stock_flag = "" if prod["in_stock"] else " (tạm hết hàng)"
            note_part = f" ({role_note})" if (keep_role_note and role_note) else ""
            group_lines.append(
                f"- {prod['product_name']}: {price_unit}{note_part}{stock_flag}"
            )
            if prod.get("image_url") and len(images) < 8:
                max_imgs_per_prod = 2 if matched_def.get("include_full_details") else 1
                prod_imgs = build_product_gallery_items(prod, max_images=max_imgs_per_prod)
                for p_img in prod_imgs:
                    if len(images) < 8:
                        images.append(p_img)
        if group_lines:
            if len(matched_def["groups"]) > 1:
                lines.append(f"\n{group_title}:")
            lines.extend(group_lines)

    attrs_to_render = (
        ["ingredients", "usage_guide"]
        if matched_def.get("include_full_details")
        else req_attrs
    )
    if attrs_to_render and sample_prod is not None:
        for attr in attrs_to_render:
            val = sample_prod.get(attr, "")
            if val:
                if matched_def.get("include_full_details"):
                    short_val = str(val).split(";")[0].split(".")[0].strip()
                    lines.append(f"- {ATTRIBUTE_LABELS_VI[attr].capitalize()}: {short_val}.")
                else:
                    lines.append(f"- {ATTRIBUTE_LABELS_VI[attr].capitalize()}: {val}.")

    safe_needs = sanitize_known_needs_for_products(known_needs, shown_prods, switched_line=False)
    if matched_def.get("include_full_details") and not is_explicit_full_showcase:
        lines.append(matched_def["purpose_question"])
    elif safe_needs and (safe_needs.get("recipient") or safe_needs.get("purpose")):
        lines.append(build_friendly_recipient_and_need_question(shown_prods, query, known_needs=safe_needs))
    else:
        lines.append(matched_def["purpose_question"])

    return {
        "line_id": matched_def["line_id"],
        "display_name": matched_def["display_name"],
        "reply": "\n".join(lines),
        "codes": shown_codes,
        "images": images,
    }


def build_contextual_quick_replies(
    reply_text: str,
    business_state: str = "CONSULTING",
    images: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    Sinh danh sách nút bấm trả lời nhanh (Quick Replies) dạng văn bản chuyên nghiệp, không lạm dụng icon/emoji,
    khớp trực tiếp với câu hỏi cuối cùng của trợ lý.
    """
    if business_state in ("CONSULT_MEDICAL_DISCLAIMER", "BROWSE_PAUSED", "BROWSE_CLARIFY"):
        return []
    if business_state == "BROWSE_LIST":
        count = len(re.findall(r"(?m)^\s*[1-6]\. ", reply_text))
        return _browse_buttons(range(count)) if count else []
    if business_state == "BROWSE_DETAIL":
        return _browse_detail_buttons()
    if business_state == "AWAITING_EXPIRY_PHOTO":
        return [
            {"label": "📷 Tải ảnh nắp / hạn sử dụng", "message": "", "action": "open_image_picker"},
            {"label": "Gặp nhân viên hỗ trợ", "message": "Cho mình gặp nhân viên hỗ trợ kiểm tra hạn sử dụng"},
        ]

    if business_state == "HANDOFF_SAVED":
        norm_handoff = normalize_vn(reply_text or "")
        if any(k in norm_handoff for k in ("da cap nhat", "da bo sung", "da ghi chu")):
            return [
                {"label": "📷 Gửi thêm ảnh sản phẩm", "message": "", "action": "open_image_picker"},
            ]
        return [
            {"label": "Cung cấp SĐT hoặc Mã đơn hàng", "message": "", "prefill": "SĐT liên hệ của mình: 09"},
            {"label": "📷 Gửi thêm ảnh sản phẩm", "message": "", "action": "open_image_picker"},
        ]

    if business_state == "HUMAN_TAKEOVER_WAITING":
        return []

    if business_state == "ORDER_CONFIRMED":
        return [
            {"label": "📝 Thêm ghi chú giờ giao hàng", "message": "", "prefill": "Ghi chú giao hàng: "},
            {"label": "💳 Đổi sang chuyển khoản", "message": "Đổi sang chuyển khoản giúp mình"},
            {"label": "🛍️ Xem & đặt thêm sản phẩm khác", "message": "Cho mình xin bảng giá các dòng sản phẩm"},
        ]

    if business_state in ("CONSULT_MISSING_FIELD", "CONSULT_SUGGEST_HANDOFF"):
        return [
            {"label": "Đồng ý chuyển nhân viên hỗ trợ", "message": "Đồng ý"},
            {"label": "Tìm hiểu Yến chưng đường phèn", "message": "Tôi muốn tìm hiểu sản phẩm yến chưng đường phèn"},
            {"label": "Yến ít ngọt cho người lớn tuổi", "message": "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi"},
        ]

    if business_state == "DRAFT_COLLECTING":
        return [
            {"label": "Điền nhanh Họ tên, SĐT và Địa chỉ", "message": "", "prefill": "Tên: , SĐT: 09, Địa chỉ: "},
            {"label": "Xem thêm sản phẩm khác", "message": "Cho mình xin bảng giá các dòng sản phẩm khác"},
            {"label": "Nhờ nhân viên hỗ trợ đơn hàng", "message": "Cho mình gặp nhân viên hỗ trợ chốt đơn"},
        ]

    if business_state in ("DRAFT_READY", "PRICE_CHANGED"):
        return [
            {"label": "Thêm sản phẩm khác vào đơn", "message": "Tôi muốn tìm hiểu sản phẩm rong nho tách nước"},
            {"label": "Xem thời gian giao hàng", "message": "Thời gian giao hàng bao lâu nhận được?"},
        ]

    if business_state == "CONSULT_NO_BUDGET_MATCH":
        return [
            {"label": "Xem sản phẩm dưới 50.000đ", "message": "Tư vấn giúp mình sản phẩm dưới 50k"},
            {"label": "Xem Hộp quà dưới 300.000đ", "message": "Tư vấn hộp quà biếu dưới 300k"},
            {"label": "Gặp nhân viên tư vấn thêm", "message": "Cho mình gặp nhân viên tư vấn"},
        ]

    norm_rep = normalize_vn(reply_text or "")
    prod_names: list[str] = []
    for img in (images or []):
        if isinstance(img, dict) and img.get("category") == "product" and img.get("title"):
            clean_t = re.sub(r"\s*\(Ảnh\s+\d+/\d+\)\s*$", "", str(img["title"]), flags=re.IGNORECASE).strip()
            clean_t = re.sub(r"^\[[A-Z0-9-]{3,16}\]\s*", "", clean_t).strip()
            if clean_t and clean_t not in prod_names:
                prod_names.append(clean_t)

    def _short(name: str) -> str:
        return name[:32] + "…" if len(name) > 34 else name

    if "bo sung giup em dia chi" in norm_rep or "tinh thanh nhan hang de em" in norm_rep:
        return [
            {"label": "Nội thành Nha Trang", "message": "Mình nhận hàng ở nội thành Nha Trang"},
            {"label": "Khách sạn / Resort tại Nha Trang", "message": "Mình nhận hàng tại Khách sạn / Resort ở Nha Trang"},
            {"label": "Giao về TP. Hồ Chí Minh", "message": "Mình muốn giao hàng về TP. Hồ Chí Minh"},
            {"label": "Giao về Hà Nội", "message": "Mình muốn giao hàng về Hà Nội"},
            {"label": "Nhập địa chỉ tỉnh / thành khác", "message": "", "prefill": "Địa chỉ nhận hàng của mình ở: "},
        ]

    if "co can kieng ngot khong" in norm_rep:
        return [
            {"label": "Có, ông bà kiêng ngọt / ít ngọt", "message": "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi"},
            {"label": "Dùng được vị đường phèn thanh nhẹ", "message": "Ông bà uống được vị đường phèn thanh nhẹ, mình muốn mua dùng hằng ngày tại nhà"},
            {"label": "Chọn Hộp quà lịch sự biếu ông bà", "message": "Mình muốn chọn Hộp quà lịch sự để biếu ông bà"},
            {"label": "Xem dòng Yến Đông trùng bồi bổ", "message": "Cho mình tìm hiểu sản phẩm yến chưng đông trùng hạ thảo"},
        ]

    if ("yen chung khong duong" in norm_rep or "it ngot" in norm_rep) and (
        ("hu le" in norm_rep and "hop qua" in norm_rep)
        or ("yen chung khong duong 70ml" in norm_rep and "hop qua yen chung khong duong" in norm_rep)
    ):
        return [
            {"label": "Đặt 1 Hộp quà Yến không đường 6 hũ (290k)", "message": "Cho mình đặt 1 DTNest - Hộp quà yến chưng không đường (6 hũ)"},
            {"label": "Đặt 2 Hộp quà Yến không đường (580k)", "message": "Cho mình đặt 2 DTNest - Hộp quà yến chưng không đường (6 hũ)"},
            {"label": "Đặt 6 Hũ lẻ Yến không đường (270k)", "message": "Cho mình đặt 6 DTNest - Yến chưng không đường 70ml"},
            {"label": "Đặt 10 Hũ lẻ Yến không đường (450k)", "message": "Cho mình đặt 10 DTNest - Yến chưng không đường 70ml"},
            {"label": "Chính sách giao hàng và đồng kiểm", "message": "Nhận hàng có được kiểm tra hàng trước khi thanh toán không?"},
        ]

    if "be nha minh" in norm_rep and "may tuoi" in norm_rep:
        return [
            {"label": "Bé 1–3 tuổi · Hỗ trợ ăn ngon miệng", "message": "Bé nhà mình 2 tuổi biếng ăn, tư vấn dòng yến trẻ em hỗ trợ ăn ngon giúp mình"},
            {"label": "Bé trên 3 tuổi · Bổ sung Canxi", "message": "Bé nhà mình 5 tuổi, muốn bổ sung Canxi phát triển chiều cao cho bé"},
            {"label": "Xem dòng Sữa yến trẻ em", "message": "Cho mình tìm hiểu sản phẩm sữa yến trẻ em"},
            {"label": "Đặt 1 Hộp quà Yến trẻ em (6 hũ)", "message": "Cho mình đặt 1 DTNest - Hộp quà yến chưng dành cho trẻ em (6 hũ)"},
        ]

    if "gia niem yet" in norm_rep and "yen hu 70ml" in norm_rep:
        return [
            {"label": "Xem Yến hũ 70ml", "message": "Cho mình xem giá chi tiết nhóm Yến hũ 70ml"},
            {"label": "Xem Hộp quà yến", "message": "Cho mình xem giá các mẫu Hộp quà yến 6 hũ"},
            {"label": "Xem Rong nho", "message": "Cho mình xem bảng giá Rong nho tách nước"},
            {"label": "Xem Chè yến & Thạch", "message": "Cho mình xem giá Chè tổ yến và Thạch rong nho"},
        ]

    if (
        "che to yen" in norm_rep
        and ("rong nho" in norm_rep or "ngu vi" in norm_rep)
        and "han su dung 12 24 thang" not in norm_rep
        and "gia niem yet" not in norm_rep
    ):
        return [
            {"label": "Đặt 2 Chén lẻ Chè Yến Rong nho", "message": "Cho mình đặt 2 DTNest - Chè Yến Rong nho (Chén)"},
            {"label": "Đặt 2 Chén lẻ Chè Yến Ngũ vị", "message": "Cho mình đặt 2 DTNest - Chè Yến Ngũ vị (Chén)"},
            {"label": "Đặt Hộp quà 2 chén (250k)", "message": "Cho mình đặt 1 DTNest - Hộp 2 chè yến cao cấp (1 rong nho, 1 ngũ vị)"},
            {"label": "Đặt Hộp quà 4 chén (480k)", "message": "Cho mình đặt 1 DTNest - Hộp chè yến cao cấp 4 chén (2 rong nho, 2 ngũ vị)"},
        ]

    if "baby joy" in norm_rep and "dua luoi" in norm_rep:
        return [
            {"label": "Chọn Vị Dâu", "message": "Cho mình đặt 1 Baby Joy - Nước trái cây yến sào rong nho (Vị Dâu)"},
            {"label": "Chọn Vị Dưa lưới", "message": "Cho mình đặt 1 Baby Joy - Nước trái cây yến sào rong nho (Vị Dưa lưới)"},
            {"label": "Chọn Vị Xoài", "message": "Cho mình đặt 1 Baby Joy - Nước trái cây yến sào rong nho (Vị Xoài)"},
            {"label": "Chọn Vị Vải", "message": "Cho mình đặt 1 Baby Joy - Nước trái cây yến sào rong nho (Vị Vải)"},
        ]

    if "thach thanh rong nho 3 vi" in norm_rep and "thach mem rong nho 4 vi" in norm_rep and "tui luoi" not in norm_rep:
        return [
            {"label": "Đặt 1 Hộp 15 cây thạch thanh (77k)", "message": "Cho mình đặt 1 Okinawa - Thạch thanh rong nho 3 vị (15 cây/Hộp)"},
            {"label": "Đặt 1 Hộp 12 gói thạch mềm 4 vị (238k)", "message": "Cho mình đặt 1 Okinawa - Thạch mềm rong nho 4 vị (12 gói/Hộp)"},
            {"label": "Xem thêm dạng Túi lưới tiết kiệm", "message": "Cho mình xem thạch rong nho túi lưới"},
        ]

    if "thach rong nho" in norm_rep and ("an vat" in norm_rep or "tui luoi" in norm_rep or "tiet kiem" in norm_rep):
        thach_qrs = [
            {"label": "Đặt 1 Hộp Thạch 77k", "message": "Cho mình đặt 1 Okinawa - Thạch thanh rong nho 3 vị (15 cây/Hộp)"},
            {"label": "Đặt 1 Túi 500g 66k", "message": "Cho mình đặt 1 Okinawa - Thạch thanh rong nho túi lưới 500gr"},
        ]
        if "thach mem" in norm_rep:
            thach_qrs.append({"label": "Đặt 1 Hộp Thạch mềm 4 vị (238k)", "message": "Cho mình đặt 1 Okinawa - Thạch mềm rong nho 4 vị (12 gói/Hộp)"})
        elif "1000gr" in norm_rep or "1000g" in norm_rep:
            thach_qrs.append({"label": "Đặt 1 Túi 1kg 132k", "message": "Cho mình đặt 1 Okinawa - Thạch thanh rong nho túi lưới 1000gr"})
        return thach_qrs

    if "hu le hay" in norm_rep and "hop qua 6 hu" in norm_rep and "khanest" in norm_rep and "dtnest" in norm_rep:
        return [
            {"label": "Đặt 2 Hũ lẻ KhaNest (37k/hũ)", "message": "Cho mình đặt 2 KhaNest - Yến chưng đường phèn 70ml"},
            {"label": "Đặt 2 Hũ lẻ DTNest (45k/hũ)", "message": "Cho mình đặt 2 DTNest - Yến chưng đường phèn 70ml"},
            {"label": "Đặt 1 Hộp quà KhaNest 6 hũ (240k)", "message": "Cho mình đặt 1 KhaNest - Hộp quà yến chưng đường phèn (6 hũ)"},
            {"label": "Đặt 1 Hộp quà DTNest không đường (290k)", "message": "Cho mình đặt 1 DTNest - Hộp quà yến chưng không đường (6 hũ)"},
        ]

    if "da huy don" in norm_rep or "chuc anh chi ngu ngon" in norm_rep:
        return [
            {"label": "Xem bảng giá Siêu thị DT", "message": "Cho mình xin bảng giá các dòng sản phẩm"},
            {"label": "Tư vấn Hộp quà biếu sức khỏe", "message": "Tư vấn hộp quà biếu sức khỏe"},
        ]

    if "rong nho" in norm_rep and ("bua an" in norm_rep or "an chay" in norm_rep):
        return [
            {"label": "Đặt 2 Gói zip 100g ăn tại nhà", "message": "Cho mình đặt 2 Okinawa - Rong nho tách nước (Gói zip 100g)"},
            {"label": "Đặt 2 Hộp 100g chia 5 gói nhỏ", "message": "Cho mình đặt 2 Okinawa - Rong nho tách nước 100gr (Hộp 5 gói)"},
            {"label": "Đặt 1 Hộp lớn 240g làm quà (190k)", "message": "Cho mình đặt 1 Okinawa - Rong nho tách nước 240gr (Hộp 12 gói)"},
            {"label": "Cách ngâm rong nho giòn không tanh", "message": "Cách ngâm rong nho tách nước không bị tanh thế nào shop?"},
        ]

    if ("tam het hang" in norm_rep or "het hang" in norm_rep) and len(prod_names) >= 1:
        alt_list = prod_names[1:4] if (len(prod_names) >= 2 and normalize_vn(prod_names[0]) in norm_rep.split("tam het hang")[0]) else prod_names[:3]
        opts = [
            {"label": f"Đổi sang {_short(alt_name)}", "message": f"Cho mình đặt 1 {alt_name}"}
            for alt_name in alt_list
        ]
        opts.append({"label": "Để lại SĐT chờ hàng về", "message": "", "prefill": "Khi nào có hàng nhắn giúp mình qua SĐT: 09"})
        return opts

    if "du dinh bieu ong ba" in norm_rep:
        opts = [
            {"label": "Biếu ông bà, cha mẹ (cần ít ngọt)", "message": "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi"},
            {"label": "Đi thăm người mới ốm dậy", "message": "Mình mua hộp quà đi thăm người mới ốm dậy cần phục hồi sức khỏe"},
            {"label": "Biếu sếp / đối tác VIP", "message": "Gợi ý hộp quà VIP sang trọng biếu sếp dịp lễ Tết từ 450k trở lên"},
        ]
        if prod_names:
            opts.append({"label": f"Đặt 1 {_short(prod_names[0])}", "message": f"Cho mình đặt 1 {prod_names[0]}"})
        return opts

    if "tham hoi hay boi bo nguoi moi om day" in norm_rep:
        return [
            {"label": "Đặt 1 Hộp quà Yến Đông trùng 35% (380k)", "message": "Cho mình đặt 1 DTNest - Hộp quà yến đông trùng hạ thảo (6 hũ)"},
            {"label": "Đặt 1 Lốc 6 hũ Yến Đông trùng (360k)", "message": "Cho mình đặt 1 DTNest - Lốc yến đông trùng hạ thảo (6 hũ)"},
            {"label": "Đặt 1 Hộp quà Yến đường phèn (290k)", "message": "Cho mình đặt 1 DTNest - Hộp quà yến chưng đường phèn (6 hũ)"},
            {"label": "Xem dòng ít ngọt / không đường", "message": "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi"},
        ]

    def _compact_label(name: str) -> str:
        s = str(name or "").strip()
        s = re.sub(r"\s*-\s*Khay màng co TPBS Sữa yến dành cho trẻ em\s*\(4 hũ\)", " Khay 4 hũ Sữa yến", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*-\s*TPBS Sữa yến dành cho trẻ em\s*70ml", " Hũ 70ml Sữa yến", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*-\s*Hộp quà yến chưng\s+", " Hộp quà ", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*-\s*Hộp quà yến\s+", " Hộp quà ", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*-\s*Yến chưng dành cho trẻ em\s*", " Yến trẻ em ", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*-\s*Yến chưng\s+", " Yến ", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*\(6 hũ\)\s*$", "", s)
        s = re.sub(r"\s+", " ", s).strip()
        return _short(s)

    # Khi bot đang hỏi khách chọn giữa 2–3 mẫu/hãng cụ thể (VD: KhaNest vs DTNest, Hũ 70ml vs Khay 4 hũ, hoặc phương án ngân sách):
    # sinh nút chọn trực tiếp từng mẫu thay vì đổ 5 nút đối tượng chung chung
    budget_plan_opts: list[dict[str, Any]] = []
    for line_txt in (reply_text or "").splitlines():
        m_plan = re.match(
            r"^\s*-\s+(?:Hoặc chọn tiết kiệm hơn:\s*)?(?:(\d+)\s+(hũ|khay|lốc|hộp|gói|túi|chén)\s+)?([^:=\n]{6,85})(?::\s*(\d+)\s+(hũ|khay|lốc|hộp|gói|túi|chén)\s*[×x])?",
            line_txt.strip(),
        )
        if m_plan and ("×" in line_txt or "tiết kiệm hơn:" in line_txt):
            qty_s = m_plan.group(1) or m_plan.group(4)
            unit_s = m_plan.group(2) or m_plan.group(5) or ""
            prod_s = m_plan.group(3).strip()
            prod_s = re.sub(r"\s*=\s*\d.*$", "", prod_s).strip()
            if qty_s and prod_s:
                budget_plan_opts.append(
                    {
                        "label": f"Đặt {qty_s} {unit_s} {_compact_label(prod_s)}".strip(),
                        "message": f"Cho mình đặt {qty_s} {prod_s}",
                    }
                )
    if len(budget_plan_opts) >= 2:
        return budget_plan_opts[:3]

    listed_names = list(prod_names)
    if len(listed_names) < 2:
        for line_txt in (reply_text or "").splitlines():
            m_row = re.match(r"^\s*-\s+([^:\n]{6,85}):\s*(?:\d{1,3}(?:\.\d{3})+đ|\d+\s+\w+)", line_txt.strip())
            if m_row:
                cand_n = re.sub(r"\s*\((?:Hũ|Hộp|Lốc|Khay|Gói|Túi|Chén)[^)]*\)\s*$", "", m_row.group(1)).strip()
                if cand_n and cand_n not in listed_names:
                    listed_names.append(cand_n)
    asks_pick_choice = bool(
        re.search(
            r"\b(?:chon (?:mau|loai|hang|phuong an) nao|lay (?:loai|mau|hang|phuong an) nao|thich (?:mau|loai) nao|muon chon|muon xem mau nao|muon lay hu le|chon hang nao)\b",
            norm_rep,
        )
    )
    if asks_pick_choice and 2 <= len(listed_names) <= 4:
        has_budget_cap = bool(
            re.search(r"\b(?:toi da|duoi|khong qua|trong muc|muc|ngan sach)\s+\d", norm_rep)
        )
        if has_budget_cap:
            return [
                {"label": f"Đặt 1 {_compact_label(nm)}", "message": f"Cho mình đặt 1 {nm}"}
                for nm in listed_names[:3]
            ]
        return [
            {"label": f"Chọn {_compact_label(nm)}", "message": f"Cho mình chọn {nm}"}
            for nm in listed_names[:3]
        ]

    # Khi bot đã khoanh đúng 1 sản phẩm và đang hỏi số lượng ("lấy mấy hũ/lốc/hộp/khay/gói/túi/chén?")
    # -> sinh nút chọn số lượng 1 chạm thay vì lặp lại nút "Chọn <chính sản phẩm đó>" gây vòng lặp!
    # Ngoại lệ: câu giới thiệu dòng/hộp quà lần đầu ("hiện có 1 mẫu" / "ưu đãi hiện có") giữ nút chọn đối tượng.
    ask_qty_m = re.search(r"\b(?:lay|muon lay) may (hu|loc|hop|khay|goi|tui|chen)\b", norm_rep)
    if (
        ask_qty_m
        and len(prod_names) == 1
        and not re.search(r"\b(?:hien co \d+ mau|quy cach niem yet|uu dai hien co)\b", norm_rep)
    ):
        unit_map = {
            "hu": "hũ",
            "loc": "lốc",
            "hop": "hộp",
            "khay": "khay",
            "goi": "gói",
            "tui": "túi",
            "chen": "chén",
        }
        u_key = ask_qty_m.group(1)
        u_vi = unit_map.get(u_key, "phần")
        single_name = prod_names[0]
        qtys = (2, 6, 10) if u_key == "hu" else (1, 2, 3)
        return [
            {"label": f"Đặt {q} {u_vi}", "message": f"Cho mình đặt {q} {single_name}"}
            for q in qtys
        ]

    # Nếu câu trả lời đang tập trung riêng vào dòng Trẻ em / Sữa yến (không lẫn dòng người lớn) -> không đổ nút ông bà/kiêng ngọt
    if (
        any(k in norm_rep for k in ("tre em", "sua yen", "cho be"))
        and not any(k in norm_rep for k in ("ong ba", "nguoi lon tuoi", "kieng ngot", "dong trung", "tu vi"))
        and prod_names
    ):
        opts = [
            {"label": f"Chọn {_compact_label(nm)}", "message": f"Cho mình chọn {nm}"}
            for nm in prod_names[:3]
        ]
        if "sua yen" not in norm_rep:
            opts.append({"label": "Xem dòng Sữa yến trẻ em", "message": "Cho mình tìm hiểu sản phẩm sữa yến trẻ em"})
        return opts

    if prod_names or "cho ai" in norm_rep or "ong ba lon tuoi" in norm_rep:
        opts = [
            {"label": "Cho ông bà, cha mẹ lớn tuổi", "message": "Mình muốn mua cho ông bà, cha mẹ lớn tuổi dùng bồi bổ sức khỏe"},
            {"label": "Ông bà kiêng ngọt / ít ngọt", "message": "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi"},
            {"label": "Cho bé nhỏ ở nhà", "message": "Mình muốn mua cho bé nhỏ ở nhà dùng"},
            {"label": "Cả gia đình dùng hằng ngày", "message": "Mình muốn mua dùng bồi bổ hằng ngày cho gia đình, tư vấn quy cách tiết kiệm giúp mình"},
            {"label": "Mua Hộp quà đi biếu tặng", "message": "Mình muốn mua làm hộp quà đi biếu tặng lịch sự"},
        ]
        if prod_names:
            first_price = 0
            if images and isinstance(images[0], dict):
                cap_txt = str(images[0].get("price_caption") or images[0].get("caption") or "")
                pm = re.search(r"(\d{1,3}(?:\.\d{3})+)", cap_txt)
                if pm:
                    first_price = int(pm.group(1).replace(".", ""))
            budget_cap = 0
            bm = re.search(r"\b(?:toi da|duoi|khong qua|trong muc|muc)\s+(\d{1,3}(?:[ .]\d{3})+|\d{2,4}k)(?:d|đ)?\b", norm_rep)
            if bm:
                raw_b = bm.group(1).replace(" ", "")
                budget_cap = int(raw_b[:-1]) * 1000 if raw_b.endswith("k") else int(raw_b.replace(".", ""))
            default_qty = 1 if ((budget_cap and first_price and first_price * 2 > budget_cap) or first_price >= 500_000) else 2
            opts.append({"label": f"Đặt {default_qty} {_short(prod_names[0])}", "message": f"Cho mình đặt {default_qty} {prod_names[0]}"})
        return opts

    return [
        {"label": "Tìm hiểu Yến chưng đường phèn", "message": "Tôi muốn tìm hiểu sản phẩm yến chưng đường phèn"},
        {"label": "Yến ít ngọt cho ông bà, người lớn tuổi", "message": "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi"},
        {"label": "Yến dinh dưỡng và Sữa yến cho bé", "message": "Tôi muốn tìm hiểu sản phẩm yến chưng cho bé"},
        {"label": "Rong nho tách nước Okinawa", "message": "Tôi muốn tìm hiểu sản phẩm rong nho tách nước"},
        {"label": "Tư vấn Hộp quà biếu sức khỏe", "message": "Mình muốn mua làm hộp quà đi biếu tặng lịch sự"},
    ]


# Product browsing: complete requests only, never starts a draft.
_BROWSE_ITEM = '(?:san pham|mon|loai|mat hang|mau|dong|lua chon)'
_BROWSE_MORE = f'(?:con |co |con co |xem |doi |them )?(?:(?:{_BROWSE_ITEM} )?(?:nao |gi )?khac(?: nua)?|{_BROWSE_ITEM} nao nua|gi nua|nua|them|xem them(?: {_BROWSE_ITEM})?|them {_BROWSE_ITEM}|tiep|re hon|(?:{_BROWSE_ITEM} )?(?:nao )?re hon)'
_BROWSE_INTRO = f'(?:(?:cho |gui |xin |tu van |goi y |gioi thieu |xem |tham khao )+(?:(?:mot |1 )?(?:vai |so )|may |cac |nhung )?{_BROWSE_ITEM}(?: {_BROWSE_ITEM})?(?: tieu bieu| noi bat)?|(?:shop |ben minh |ben ban |ben em )?(?:ban gi|co ban (?:nhung )?gi|co (?:nhung )?gi|co (?:nhung |cac )?{_BROWSE_ITEM}(?: nao| gi)?|ban (?:nhung )?{_BROWSE_ITEM} nao)|(?:mot |1 )?vai {_BROWSE_ITEM}|danh muc san pham)'
_BROWSE_ORDER = {'dau': 1, 'dau tien': 1, 'nhat': 1, 'mot': 1, 'hai': 2, 'ba': 3, 'bon': 4, 'tu': 4}
_BROWSE_REF = f'(?:{_BROWSE_ITEM} |cai |hang )?(?:(?:thu |so )?(?:[1-9]|dau tien|dau|nhat|mot|hai|ba|bon|tu)|cuoi cung|cuoi|nay|do|ay)'
_BROWSE_ASK = '(?:gia|bao nhieu|bao nhieu tien|gia bao nhieu(?: tien)?|gia sao|thanh phan|cach dung|dung the nao|bao quan|quy cach|hinh|anh|chi tiet|thong tin|con hang|co gi|nhu the nao|thi sao)'

def _browse_clean(message):
    s = re.sub('\\b(?:sp|san pham[tmsrfx]|sanpham|san pham t)\\b', 'san pham', normalize_vn(message))
    s = re.sub('^(?:cho |gui )(?:minh |em |anh |chi |toi )?(?:xem )?them ', 'them ', s)
    s = re.sub('^(?:cho |gui )(?:minh |em |anh |chi |toi )?xem them$', 'xem them', s)
    s = re.sub('\\b(?:j)\\b', 'gi', s)
    s = re.sub(' (?:cho (?:minh|toi|em|anh|chi)|giup minh)(?: nhe| voi)?$', '', s)
    s = re.sub('^(?:cho |gui |xem |goi y |gioi thieu )+(?:(?:mot |1 )?vai )?(?=(?:san pham|loai|mon|mau) khac\\b)', '', s)
    s = re.sub('\\b(?:ko|k|khong|hong|khum|kh)\\b', 'khong', s)
    s = re.sub('\\b(?:bn|bnhiu|nhieu tien)\\b', 'bao nhieu tien', s) if 'bao nhieu' not in s else s
    return re.sub('(?: (?:a|nhe|nha|di+|voi|ha|shop|khong|duoc|em|ad|nhi|nua a|vay|the|ne))+$', '', re.sub('^(?:da |minh |toi |anh |chi |em |ban (?!gi)|shop oi |shop |ben em |ben minh )+', '', re.sub('\\b(cho|gui|tu van|gioi thieu|goi y) (?:giup |cho )?(?:minh|toi|anh|chi|em|tui) ', '\\1 ', s)))

def _browse_price(p):
    return f"{p['price_vnd']:,}".replace(',', '.') + 'đ/' + p['unit']

def _browse_description(p):
    name = p['_norm_name']
    guide = normalize_vn(p.get('usage_guide') or '')
    if 'hop qua' in p['_norm_cat']:
        return 'Tiện làm quà biếu'
    if 'ngam' in guide and 'rong nho' in name:
        return 'Ngâm trước khi ăn'
    if 'thach' in name and 'ngan mat' in guide:
        return 'Ngon hơn khi ăn lạnh'
    if 'lac nhe' in guide:
        return 'Lắc nhẹ trước khi uống'
    if 'an truc tiep' in guide:
        return 'Có thể ăn ngay'
    return ''

def _browse_choice(i, p):
    hint = _browse_description(p)
    return f"- Số {i} · {p['product_name']} — {_browse_price(p)}" + (f'\n   {hint}.' if hint else '')

def _browse_buttons(rows):
    return [{'label': f'Xem số {i}', 'message': f'Xem sản phẩm số {i}'} for i in range(1, len(rows) + 1)] + [{'label': 'Xem thêm', 'message': 'Còn sản phẩm khác không?'}]

def _browse_detail_buttons():
    return [{'label': label, 'message': label + ' sản phẩm này'} for label in ('Thành phần', 'Cách dùng')] + [_browse_buttons([])[0]]

def product_flavor_reply(product: dict) -> str:
    code = product["product_code"]
    if code in ("TTRN", "TTRN500", "TTRN1000"):
        return (
            "Dạ Thạch thanh rong nho Okinawa gồm sẵn 3 vị trái cây mix chung là dâu, táo xanh và xoài "
            "(30g/thanh, bên em chưa tách bán riêng lẻ từng vị) ạ."
        )
    if code == "TM4V":
        return (
            "Dạ Thạch mềm rong nho Okinawa là hộp 12 gói gồm sẵn 4 vị trái cây: dâu, cam, xoài và vải "
            "(mix chung trong hộp, chưa tách bán riêng từng vị) ạ."
        )
    if code == "BJH15":
        return "Dạ Baby Joy hộp 15 túi gồm sẵn 5 vị trái cây: dâu, xoài, vải, dưa lưới và việt quất ạ."
    return f"Dạ về vị của {product['product_name']}, em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ."


def browse_products(message, catalog, ctx, session_id):
    """Return a grounded answer, cards, buttons and references, or delegate."""
    from hashlib import blake2s
    s = _browse_clean(re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", message))
    if is_medical_treatment_query(message):
        return None
    if len(s) > 180:
        return None
    if message.strip().lower().strip('!?. ') != 'vải' and re.fullmatch('(?:cho |gui |xem |gioi thieu )?(?:(?:1|mot) )?vai', s):
        return ('Ý anh/chị là muốn xem vài sản phẩm hay đang tìm sản phẩm vị vải ạ?', [], [], [])
    if re.fullmatch('(?:vi vai|baby joy vi vai|nuoc trai cay vi vai|baby joy vai)', s) or message.strip().lower().strip('!?. ') == 'vải':
        exact = [p for p in catalog.products if 'baby joy' in p['_norm_name'] and 'vi vai' in p['_norm_name']]
        if len(exact) == 1:
            ctx.update(active_product_codes=[exact[0]['product_code']], browse_page=[])
            s = 'san pham nay'
    current = ctx.get('active_product_codes') or ctx.get('last_product_codes') or []
    old = ctx.get('browse_page') or []
    linked = bool(current and all((c in old for c in current)))
    rows = [p for c in (old if linked else current) if (p := catalog.get_by_code(c))]
    compare = re.fullmatch('(?:so sanh |phan biet )?(?:hai |2 )?(?:loai|mon|san pham|cai)? ?(?:so )?([1-6]) (?:va|voi) (?:loai |mon |san pham |cai )?(?:so )?([1-6])(?: khac nhau (?:the nao|cho nao|gi))?', s)
    if compare and ('so sanh' in s or 'khac nhau' in s or 'phan biet' in s):
        a, b = map(int, compare.groups())
        if a == b or max(a, b) > len(rows):
            return ('Anh/chị chọn giúp em hai số khác nhau trong danh sách nhé.', [], _browse_buttons(rows), [])
        pair = [rows[a - 1], rows[b - 1]]
        lines = [f"{i}. {p['product_name']} • {_browse_price(p)}" for i, p in zip([a, b], pair)]
        delta = abs(pair[0]['price_vnd'] - pair[1]['price_vnd'])
        if delta:
            cheaper = a if pair[0]['price_vnd'] < pair[1]['price_vnd'] else b
            lines.append(f'Món số {cheaper} thấp hơn ' + f'{delta:,}'.replace(',', '.') + 'đ theo quy cách trên.')
        else:
            lines.append('Hai món có cùng giá bán theo quy cách trên.')
        ctx['active_product_codes'] = [p['product_code'] for p in rows]
        ctx.update(active_product_line=None, active_format=None, last_product_codes=ctx['active_product_codes'])
        return ('\n'.join(lines), build_product_images(pair), _browse_buttons(rows), [p['product_code'] for p in pair])
    if s in ('gia bao nhieu tien', 'gia bao nhieu', 'bao nhieu tien', 'cach dung', 'thanh phan', 'bao quan', 'quy cach', 'xem anh', 'gia sao') and rows:
        # Chỉ hỏi tiếp kiểu "sản phẩm số mấy" khi khách đang duyệt browse_page; còn khi đang xem danh sách L2/L3 (VD hộp quà) thì nhường tầng sau trả lời tự nhiên
        if s in ('gia sao', 'gia bao nhieu', 'gia bao nhieu tien', 'bao nhieu tien') and len(rows) > 1 and not linked:
            return None
        s += ' san pham nay'
    ref = re.fullmatch(f'(?:(?:cho |xin |gui |xem |tu van |gioi thieu |hoi |ve |cua |{_BROWSE_ASK} ){{1,5}})?(?P<ref>{_BROWSE_REF})(?: {_BROWSE_ASK})?', s)
    if ref and (not s.isdigit()) and re.search('\\b(?:loai|san pham|mon|cai|mau|thu|so|mat hang|dong)\\b', s):
        token = ref['ref'].split()[-1]
        index = int(token) if token.isdigit() else _BROWSE_ORDER.get(token)
        if 'cuoi' in s:
            index = len(rows)
        if not rows:
            return ('Dạ anh/chị cho em xin tên hoặc hình món mình đang xem, em báo giá liền ạ.', [], [], [])
        if not index and len(current) == 1:
            index = next((i for i, p in enumerate(rows, 1) if p['product_code'] == current[0]), None)
        if not index or index > len(rows):
            return ('Anh/chị muốn xem sản phẩm số mấy ạ?\n' + '\n'.join((f"{i}. {p['product_name']}" for i, p in enumerate(rows, 1))), [], _browse_buttons(rows), [])
        p = rows[index - 1]
        code = p['product_code']
        if not linked:
            ctx['browse_seen'] = [x['product_code'] for x in rows]
        ctx.update(active_product_codes=[code], last_product_codes=[code], active_product_line=infer_product_line_for_code(code), active_format=infer_active_format_for_products([p]), browse_page=[x['product_code'] for x in rows])
        text = f"{p['product_name']} hiện có giá {_browse_price(p)}." if p['price_vnd'] else p['product_name']
        if not p['in_stock']:
            text += ' Hiện sản phẩm này đã hết hàng.'
        attrs = {'thanh phan': 'ingredients', 'cach dung': 'usage_guide', 'dung the nao': 'usage_guide', 'bao quan': 'storage_guide', 'quy cach': 'unit'}
        field = next((v for k, v in attrs.items() if k in s), None)
        if not field and (not re.search('\\b(gia|bao nhieu|con hang|anh|hinh)\\b', s)):
            field = 'ingredients'
        if field:
            text += '\n' + (p.get(field) or 'Em chưa có thông tin này trong danh mục.')
        images = build_product_gallery_items(p, max_images=2)
        if not images and re.search('\\b(anh|hinh)\\b', s):
            text += '\nEm chưa có ảnh cho sản phẩm này.'
        return (text, images, _browse_detail_buttons(), [code])
    needs = ctx.setdefault('known_needs', {})
    cap = re.search(' (duoi|toi da|khong qua) (\\d+)\\s*(k|nghin|ngan|d|dong)?$', s)
    if cap:
        limit = int(cap[2]) * (1000 if cap[3] in ('k', 'nghin', 'ngan') else 1)
        s = s[:cap.start()]
    if re.fullmatch('(?:1 |mot )?vai (?:la |ma )(?:1|mot)(?: ha| thoi| vay| a)?', s):
        s = 'cho vai san pham'
    if s in ('nua', 'them', 'tiep') and (not rows):
        return None
    flavor = bool(re.fullmatch('(?:(?:con|co|cho xem) )?vi (?:nao )?khac(?: nua)?', s))
    if flavor and not (current and all(
        (item := catalog.get_by_code(code)) and "baby joy" in item["_norm_name"]
        for code in current
    )):
        last_codes = ctx.get("last_product_codes") or current
        if len(last_codes) == 1 and (product := catalog.get_by_code(last_codes[0])):
            return (product_flavor_reply(product), [], [], last_codes)
        return ('Anh/chị muốn xem các vị của sản phẩm nào ạ?', [], [], [])
    discard = re.fullmatch('(?:khong thich|bo qua|khong lay|doi) (?:mon|loai|san pham|cai) (?:nay|do|nay di|khac di)', s)
    more = bool(discard or flavor or re.fullmatch(_BROWSE_MORE, s))
    if not more and not re.fullmatch(_BROWSE_INTRO, s):
        if re.search('\\b(?:(?:1|mot) vai|vai (?:san pham|loai|mon))\\b', s) and (not re.search('\\b(?:yen|rong nho|thach|baby joy|gia|dat|mua|hop|hu|goi|loc|qua|be|giao|ship|doi tra|khuyen mai)\\b', s)):
            return ('Anh/chị muốn em gợi ý nhóm sản phẩm nào, hoặc trong khoảng giá bao nhiêu ạ?', [], [], [])
        return None
    if more and (not rows) and (s in ('re hon', 'loai re hon')):
        return ('Anh/chị muốn tìm sản phẩm dưới mức giá nào ạ?', [], [], [])
    if needs.get('recipient') not in (None, 'gia_dinh', 'ong_ba', 'cha_me', 'be') or needs.get('dietary') not in (None, 'khong_duong') or needs.get('purpose') == 'tham_benh':
        return None
    if cap:
        needs['budget_max'] = limit - (cap[1] == 'duoi')
        needs['budget_min'] = None
    top = needs.get('budget_max')
    if 're hon' in s and any((p['product_code'] in current for p in rows)):
        target = min((p['price_vnd'] for p in rows if p['product_code'] in current))
        top = min(top, target - 1) if top is not None else target - 1
        needs['budget_max'] = top
    skip = set(ctx.get('browse_seen', []) if linked else [])
    if more:
        skip.update(current)
    elif linked and skip:
        more = True
    else:
        skip.clear()

    def eligible(p):
        if flavor and 'baby joy' not in p['_norm_name']:
            return False
        if not p['in_stock'] or (p.get('price_vnd') or 0) <= 0 or p['product_code'] in skip:
            return False
        if top is not None and p['price_vnd'] > top or p['price_vnd'] < (needs.get('budget_min') or 0):
            return False
        if needs.get('dietary') and 'khong duong' not in p['_norm_name']:
            return False
        if needs.get('purpose') == 'bieu_tang' and 'hop qua' not in p['_norm_cat']:
            return False
        child = 'tre em' in p['_norm_cat']
        if needs.get('recipient') == 'be':
            return child
        if needs.get('recipient') in ('ong_ba', 'cha_me'):
            # Không dùng trang gợi ý ngẫu nhiên để tư vấn bồi bổ ông bà.
            return not child and 'yen chung' in p['_norm_name'] and 'tre em' not in p['_norm_name']
        return True

    def rank(p):
        tie = blake2s((session_id + '|' + p['product_code']).encode()).digest()
        specific_audience = not needs.get('recipient') and 'tre em' in p['_norm_cat']
        return (p['price_vnd'] if 're hon' in s else 0, specific_audience,
                not bool(p.get('image_url')), tie)
    pool = sorted((p for p in catalog.products if eligible(p)), key=rank)
    if 're hon' not in s and more and (len(current) == 1) and rows and (current[0] in [p['product_code'] for p in rows]):
        family = next((p['_norm_cat'] for p in rows if p['product_code'] == current[0]), None)
        pool.sort(key=lambda p: p['_norm_cat'] != family)
    illustrated = [p for p in pool if p.get("image_url")]
    if len(illustrated) >= 3:
        pool = illustrated
    choices = []
    for p in pool:
        group = p['_norm_cat'] if 'thach' not in p['_norm_cat'] else 'thach' if 'thach' in p['_norm_name'] else 'rong'
        if 'yen chung' in group:
            group = 'yen chung'
        if not any((g == group for g, _ in choices)):
            choices.append((group, p))
        if len(choices) == 3:
            break
    picks = [p for _, p in choices]
    picks.extend([p for p in pool if p not in picks][:3 - len(picks)])
    if not picks:
        if skip and top is None:
            return ('Em đã giới thiệu hết các lựa chọn phù hợp. Anh/chị muốn xem lại nhóm nào ạ?', [], [], [])
        return ('Em chưa tìm thấy thêm sản phẩm phù hợp. Anh/chị muốn đổi nhóm sản phẩm hay điều chỉnh mức giá ạ?', [], [], [])
    codes = [p['product_code'] for p in picks]
    ctx.update(browse_page=codes, browse_seen=sorted(skip.union(codes)), active_product_codes=codes, last_product_codes=codes, last_product_line_codes=[], active_product_line=None, active_format=None)
    lines = ['Dạ, em gợi ý thêm cho anh/chị ạ.' if more and rows else 'Dạ, anh/chị tham khảo các món này nhé.']
    lines.extend((_browse_choice(i, p) for i, p in enumerate(picks, 1)))
    lines.append('Anh/chị muốn xem kỹ món nào ạ?' if len(picks) > 1 else 'Anh/chị muốn xem thành phần hay cách dùng ạ?')
    return ('\n'.join(lines), build_product_images(picks), _browse_buttons(picks), codes)
