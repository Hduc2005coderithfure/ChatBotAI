"""
Bộ điều phối nghiệp vụ MVP hoàn chỉnh của Siêu thị DT:
1. Tra cứu & tư vấn sản phẩm, chính sách, ngân sách, câu hỏi y tế, thiếu dữ liệu.
2. Thu thập đơn nháp nhiều lượt (tên, SĐT 10 số, địa chỉ, mã SP, số lượng nguyên dương).
3. Xác nhận đơn hàng tách nhánh riêng: kiểm tra phiên sở hữu, khóa đồng thời, kiểm tra đổi giá,
   đối chiếu order_id chống ghi trùng khi retry/timeout, chỉ trả mã đơn khi đã xác minh bản ghi.
4. Chuyển nhân viên hỗ trợ: ghi hàng đợi Support và tách độc lập trạng thái gửi thông báo nhân viên.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import uuid
from datetime import date, datetime
from typing import Any, Awaitable, Callable

import httpx

from app.ai_prompt_spec import (
    has_ambiguous_order_quantity,
    is_inappropriate_or_abusive_message,
    is_prompt_injection_attempt,
    is_unrelated_general_query,
)
from app.catalog_lookup import (
    ATTRIBUTE_LABELS_VI,
    CatalogStore,
    build_fractional_pack_reply,
    build_friendly_recipient_and_need_question,
    build_policy_gallery_items,
    build_product_gallery_items,
    detect_fractional_or_split_request,
    detect_requested_attributes,
    empty_session_context,
    extract_keywords,
    extract_needs_from_message,
    format_policy_reply,
    infer_product_line_for_code,
    is_medical_treatment_query,
    is_out_of_scope_policy_query,
    match_product_line_showcase,
    normalize_messenger_slang,
    normalize_vn,
    reconstruct_session_context_from_history,
    sanitize_known_needs_for_products,
)
from app.n8n_client import UpstreamServiceError
from app.sheets_store import (
    LocalCsvSheetsStore,
    SheetsServiceUnavailableError,
    SheetsWriteUncertainTimeoutError,
)
from app.storage import VN_TZ, now_iso_vn
from app.vision_inspector import (
    analyze_customer_image_with_gemini,
    classify_expiry_status,
    detect_expiry_complaint_text,
    format_date_vn,
    has_expiry_inspection_caption,
    parse_flexible_date,
)

VALID_PHONE_RE = re.compile(r"^0\d{9}$")

ORDER_TRIGGER_PATTERNS = [
    "dat hang", "muon dat", "cho minh dat", "cho anh dat", "cho chi dat",
    "len don", "tao don", "mua ngay", "lay cho minh", "dat mua", "chot giup",
]

_INTERROGATIVE_ORDER_GUARD_RE = re.compile(
    r"\b(?:co duoc|co sao khong|co bi|co can|co phai|xach tay|ky gui|may bay|tang them|bot tien|bao nhieu|the nao|ra sao|hay phai|moi ngay)\b"
)
_STRONG_ORDER_CMD_RE = re.compile(
    r"\b(?:doi sang|thay bang|chuyen sang)\b.*\b(?:lay|dat|mua|chot)\b"
)
_NON_ORDER_THEM_RE = re.compile(r"\b(?:uong|an|dung|tang|xin|hoi)\s+them\s+\d+\b")


def _has_order_verb_signal(message: str, norm_msg: str, *, has_active_draft: bool = False) -> bool:
    if any(p in norm_msg for p in ORDER_TRIGGER_PATTERNS) or bool(_STRONG_ORDER_CMD_RE.search(norm_msg)):
        return True
    if ("?" in (message or "")) or bool(_INTERROGATIVE_ORDER_GUARD_RE.search(norm_msg)):
        return False
    if re.search(
        r"\b(?:lay|dat|mua|chot)\s+(?:(?:cho\s+(?:minh|em|anh|chi)|giup\s+(?:minh|em|anh|chi)|them)\s+)*\d+\b",
        norm_msg,
    ):
        return True
    if has_active_draft and re.search(r"\bthem\s+\d+\b", norm_msg) and not _NON_ORDER_THEM_RE.search(norm_msg):
        return True
    return False

HANDOFF_DIRECT_PATTERNS = [
    "gap nhan vien", "chuyen nhan vien", "gap tu van vien", "gap nguoi that",
    "noi chuyen voi nhan vien", "ho tro truc tiep",
]

COMPLAINT_PATTERNS = [
    "khieu nai", "phan nan", "buc xuc", "giao sai hang", "giao thieu hang",
    "hang bi hong", "bi be vo", "bi nut vo", "vo nap", "be nap", "chay nuoc",
    "hu yen bi vo", "hang moc", "lua dao", "thai do nhan vien", "giao qua tre",
    "chua thay shipper", "chua thay giao", "lam an kieu gi", "nga vang",
    "khong xanh tuoi", "tre hen", "giao cham", "chua nhan duoc hang",
]

ORDER_ID_RE = re.compile(r"\b(DT-\d{8}-[A-Z0-9]{4,8})\b", re.IGNORECASE)

R4_VERBATIM_MISSING_SENTENCE = (
    "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"
)

MISSING_DATA_POLICY_IDS = frozenset(
    {
        "POL_CTX_RONGNHO_STORAGE",
        "POL_CTX_RONGNHO_SPOILED",
        "POL_CTX_RONGNHO_SAUCE",
        "POL_CTX_GIFT_CARD",
        "POL_CTX_RETURN_CHANGE_MIND",
        "POL_CTX_NUTRITION_COOKED",
        "POL_CTX_RAW_DRY_NEST",
        "POL_CTX_SHIP_BUS_COACH",
    }
)


def _short_clause(text: str, max_words: int = 12) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    for sep in (".", ";", ","):
        head = raw.split(sep)[0].strip()
        if head and len(head.split()) <= max_words:
            return head
    words = raw.split()
    if len(words) <= max_words:
        return " ".join(words).rstrip(".,;")
    return ""


def _build_out_of_scope_polite_reply(message: str, catalog: CatalogStore | None = None) -> str:
    """Tạo phản hồi ngắn gọn, lịch sự, nêu rõ đúng phần chưa có dữ liệu/ngoài danh mục và tuân thủ R4/R5."""
    norm = normalize_messenger_slang(message)
    if any(k in norm for k in ("saffron", "nhuy hoa nghe tay", "nhan sam han quoc")):
        alt_text = ""
        if catalog is not None:
            alt = catalog.get_by_code("DT-YDT70")
            if alt and alt.get("in_stock"):
                alt_text = (
                    f" Nếu anh/chị muốn dòng bồi bổ tương tự đang có sẵn, em gợi ý {alt['product_name']} "
                    f"({format_vnd(alt['price_vnd'])}/{alt['unit']})."
                )
        return (
            f"Dạ hiện Siêu thị DT chưa kinh doanh dòng yến chưng vị saffron hay nhân sâm Hàn Quốc ạ.{alt_text} "
            "Anh/chị có muốn xem thêm dòng này hoặc chuyển nhân viên tư vấn thêm không ạ?"
        )
    if any(k in norm for k in ("collagen", "yen collagen", "yen sao collagen", "huyet yen", "yen huyet", "linh chi", "nhung huou", "nuoc yen lon")):
        alt_text = ""
        if catalog is not None:
            alt = catalog.get_by_code("DT-YDT70")
            if not (alt and alt.get("in_stock")):
                in_stock_list = [p for p in catalog.products if p.get("in_stock")]
                alt = in_stock_list[0] if in_stock_list else None
            if alt:
                alt_text = (
                    f" Nếu anh/chị muốn dòng bồi bổ đang có sẵn, em gợi ý {alt['product_name']} "
                    f"({format_vnd(alt['price_vnd'])}/{alt['unit']})."
                )
        return (
            f"Dạ hiện Siêu thị DT chưa kinh doanh dòng sản phẩm này ạ.{alt_text} "
            f"{R4_VERBATIM_MISSING_SENTENCE}. "
            "Anh/chị có đồng ý để em chuyển nhân viên tư vấn thêm không ạ?"
        )
    if any(k in norm for k in ("ruou vang", "gio qua tet ket hop")):
        return (
            "Dạ hiện Siêu thị DT chưa kinh doanh dịch vụ gói giỏ quà kết hợp rượu vang niêm yết sẵn ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên hỗ trợ trực tiếp không ạ?"
        )
    if any(k in norm for k in ("tich diem", "thanh vien vip")):
        return (
            "Dạ hiện chính sách tích điểm thành viên VIP đổi quà chưa có thông tin niêm yết trên hệ thống. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên CSKH hỗ trợ không ạ?"
        )
    if any(k in norm for k in ("thu doi vo hu", "vo hu thuy tinh")):
        return (
            "Dạ hiện hệ thống chưa có thông tin về chương trình thu đổi vỏ hũ thủy tinh tại showroom ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên xác nhận giúp mình không ạ?"
        )
    if any(k in norm for k in ("visa quoc te", "the visa", "paypal")):
        return (
            "Dạ hiện Siêu thị DT hỗ trợ COD và chuyển khoản Vietcombank; thanh toán thẻ Visa quốc tế hoặc PayPal chưa có thông tin niêm yết tự động. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển chuyên viên hỗ trợ đặt quà từ nước ngoài không ạ?"
        )
    if any(k in norm for k in ("tra gop", "the tin dung", "momo tra sau", "vi momo")):
        return (
            "Dạ hiện Siêu thị DT hỗ trợ COD và chuyển khoản Vietcombank, chưa có thông tin hỗ trợ trả góp thẻ tín dụng hay ví MoMo trả sau. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên hỗ trợ thêm không ạ?"
        )
    if any(k in norm for k in ("kich thuoc", "bao nhieu cm")):
        return (
            "Dạ hiện bảng thông tin sản phẩm chưa có kích thước dài – rộng – cao (cm) của hộp quà Chè tổ yến ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên đo thực tế và báo lại mình không ạ?"
        )
    if any(k in norm for k in ("bao nhieu calo", "kcal")):
        return (
            "Dạ hiện bảng thông tin sản phẩm chưa công bố số calo (kcal) của từng hũ yến chưng đường phèn 70ml (anh/chị có thể xem trên nhãn bao bì). "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên kiểm tra giúp mình không ạ?"
        )
    if any(k in norm for k in ("rong bien say",)):
        alt_text = ""
        if catalog is not None:
            alt = catalog.get_by_code("DT-RT100")
            if alt and alt.get("in_stock"):
                alt_text = (
                    f" Nếu anh/chị muốn dùng đặc sản rong biển đang sẵn hàng, em gợi ý {alt['product_name']} "
                    f"({format_vnd(alt['price_vnd'])}/{alt['unit']})."
                )
        return (
            f"Dạ hiện Siêu thị DT chưa kinh doanh trực tuyến dòng rong biển sấy ăn liền Okinawa trên giỏ hàng bán lẻ ạ.{alt_text} "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên Phòng Kinh doanh kiểm tra kho giúp mình không ạ?"
        )
    if any(k in norm for k in ("bun khoang", "my pham ania", "skin nest")):
        return (
            "Dạ hiện Siêu thị DT chưa kinh doanh trực tuyến dòng mỹ phẩm bùn khoáng thiên nhiên Ania / Skin Nest trên giỏ hàng thực phẩm (dòng này thuộc hệ sinh thái sản xuất của D&T Group) ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên Phòng Kinh doanh (0258 222 6999 - 0833.41.6868) hỗ trợ trực tiếp không ạ?"
        )
    if any(k in norm for k in ("lotte mart", "aeon mall", "he thong sieu thi")):
        return (
            "Dạ hiện em chưa có danh sách điểm bán lẻ tại hệ thống Lotte Mart hay Aeon Mall ở Hà Nội ạ (shop giao toàn quốc 2–4 ngày làm việc). "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên kiểm tra điểm bán gần nhất không ạ?"
        )
    if any(k in norm for k in ("in logo", "logo rieng", "hoa don vat", "hoa don do", "dai ly", "chiet khau si", "phan phoi doc quyen", "von nhap si")):
        return (
            "Dạ các yêu cầu đặt số lượng lớn in logo, chiết khấu đại lý sỉ và xuất hóa đơn đỏ VAT do Phòng Kinh doanh (0833.41.6868) phụ trách báo giá trực tiếp ạ. "
            f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có đồng ý để em chuyển nhân viên kinh doanh liên hệ hỗ trợ ngay không ạ?"
        )
    return (
        f"{R4_VERBATIM_MISSING_SENTENCE}. "
        "Anh/chị có đồng ý để em chuyển yêu cầu sang nhân viên phụ trách hỗ trợ trực tiếp không ạ?"
    )

POLICY_INQUIRY_EXCLUSIONS = (
    "co duoc doi tra",
    "chinh sach doi tra",
    "doi tra the nao",
    "co bao hanh khong",
    "chinh sach bao hanh",
    "dieu kien bao hanh",
    "khong duoc bao hanh",
    "tu choi bao hanh",
    "co hoan tien khong",
    "chinh sach khieu nai",
    "chinh sach xu ly khieu nai",
    "thoi gian giai quyet khieu nai",
    "thoi han giai quyet khieu nai",
    "quy trinh khieu nai",
    "giai quyet khieu nai bao lau",
    "chinh sach bao mat",
    "bao mat thong tin",
)


def is_customer_complaint(message: str) -> bool:
    norm_msg = normalize_vn(message)
    if not norm_msg:
        return False
    if any(q in norm_msg for q in POLICY_INQUIRY_EXCLUSIONS):
        return False
    return any(p in norm_msg for p in COMPLAINT_PATTERNS)

CONSENT_YES_PATTERNS = {
    "dong y", "ok", "oke", "ok em", "vang", "vang a", "duoc", "duoc a",
    "duoc nhe", "chuyen giup", "chuyen giup minh", "nho nhan vien", "co a", "co",
}

GREETING_PATTERNS = {
    "xin chao", "chao shop", "chao em", "hello", "hi", "alo",
    "tu van giup", "tu van cho minh",
}


def format_vnd(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + "đ"


def compute_shipping_policy(subtotal_vnd: int, shipping_address: str | None) -> tuple[int | None, str]:
    """
    Tính phí vận chuyển theo dữ liệu chính sách POL_SHIP_02:
    Vì hệ thống chưa đo khoảng cách km GPS tự động, luôn hiển thị minh bạch phần cần xác nhận.
    """
    norm_addr = normalize_vn(shipping_address or "")
    is_hcm = any(k in norm_addr for k in ("hcm", "ho chi minh", "sai gon", "quan ", "thu duc"))
    if subtotal_vnd >= 300_000 and is_hcm:
        return (
            None,
            "Miễn phí nội thành <= 5km (đơn từ 300.000đ); nhân viên sẽ xác nhận khoảng cách thực tế",
        )
    return (
        None,
        "Nhân viên sẽ xác nhận phí giao hàng theo địa chỉ thực tế trước khi gửi hàng",
    )


def _extract_phone_candidate(message: str) -> tuple[str | None, str | None]:
    """
    Trả về (valid_phone_10_digits, invalid_phone_attempt).
    Không nhầm số nhà ("123 Nguyễn Văn Cừ") hay giá tiền ("200000") thành SĐT.
    """
    # 1. Khớp SĐT hợp lệ 10 số bắt đầu bằng 0
    valid_match = re.search(r"(?<!\d)(0\d{9})(?!\d)", message)
    if valid_match:
        return (valid_match.group(1), None)

    # 2. Khớp cụm có nhãn SĐT / điện thoại (bắt cả SĐT sai 6 số, 11 số hoặc có chữ)
    labeled = re.search(
        r"(?:sđt|sdt|số điện thoại|so dien thoai|điện thoại|dien thoai|phone)\s*(?:là|la|:|-)?\s*([A-Za-z0-9+.\-]{4,16})",
        message,
        re.IGNORECASE,
    )
    if labeled:
        raw_attempt = labeled.group(1).strip().rstrip(",.;")
        digits_only = re.sub(r"[\s.\-]", "", raw_attempt)
        if VALID_PHONE_RE.fullmatch(digits_only):
            return (digits_only, None)
        return (None, raw_attempt)

    # 3. Chuỗi chữ số đứng riêng bắt đầu bằng 0 có độ dài khác 10 (ví dụ 090123 hoặc 09012345678)
    wrong_zero = re.search(r"(?<!\d)(0\d{4,8}|0\d{10,13})(?!\d)", message)
    if wrong_zero:
        return (None, wrong_zero.group(1))

    return (None, None)


def _extract_customer_name(message: str) -> str | None:
    patterns = [
        r"(?:họ và tên|họ tên|tên người nhận|người nhận|mình tên là|mình tên|tên mình là|tên là|anh tên|chị tên|tên)\s*[:\-]?\s*([^\n,;0-9]{2,60})",
        r"(?:đặt cho|giao cho)\s+([A-ZÀ-Ỹ][^\n,;0-9]{3,45})",
    ]
    for pat in patterns:
        m = re.search(pat, message, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip()
            # Cắt nếu dính sang từ khóa trường kế tiếp
            candidate = re.split(
                r"\b(?:sđt|sdt|số điện thoại|điện thoại|địa chỉ|giao đến|giao tới|giao về)\b",
                candidate,
                flags=re.IGNORECASE,
            )[0].strip(" ,.-:")
            if len(candidate) >= 2 and normalize_vn(candidate) not in {"minh", "anh", "chi", "em", "shop"}:
                return candidate
    return None


def _extract_shipping_address(message: str) -> str | None:
    norm = normalize_vn(message)
    # Không nhầm câu hỏi về địa chỉ cửa hàng/nhà máy hay câu hỏi thông tin ("bảo quản", "đường phèn", "?") thành địa chỉ giao hàng
    if any(
        p in norm
        for p in (
            "dia chi shop", "dia chi cua hang", "dia chi nha may", "dia chi sieu thi",
            "o dau", "cho nao", "chinh sach", "phi ship", "bao lau", "bao quan",
        )
    ):
        return None

    m = re.search(
        r"(?:địa chỉ nhận hàng|địa chỉ giao hàng|địa chỉ|giao đến|giao tới|giao về|nhận tại)\s*(?:là|:|-)?\s*([^\n;]{6,180})",
        message,
        re.IGNORECASE,
    )
    if m:
        addr = m.group(1).strip()
        addr = re.split(
            r"\b(?:sđt|sdt|số điện thoại|người nhận|họ tên)\b",
            addr,
            flags=re.IGNORECASE,
        )[0].strip(" ,.-")
        if len(addr) >= 6 and "?" not in addr:
            return addr

    # Nhận diện câu chỉ chứa địa chỉ có số nhà + Quận/Phường/TP (không kích hoạt trên câu hỏi có dấu '?')
    if "?" in message or any(q in norm for q in ("bao nhieu", "la gi", "co chat", "the nao")):
        return None
    if re.search(
        r"\b(?:quan\s+\d+|quan\s+[a-z]{2,}|phuong\s+\d+|phuong\s+[a-z]{2,}|huyen\s+[a-z]{2,}|tp\s*hcm|tphcm|ho chi minh|ha noi|nha trang|khanh hoa)\b",
        norm,
    ):
        cleaned = re.split(r"\b(?:sđt|sdt|tên)\b", message, flags=re.IGNORECASE)[0].strip(" ,.")
        if len(cleaned) >= 8:
            return cleaned
    return None


def _find_in_stock_alternatives(
    catalog: CatalogStore,
    prod: dict[str, Any],
    limit: int = 1,
) -> list[dict[str, Any]]:
    same_cat = [
        p
        for p in catalog.products
        if p.get("in_stock")
        and p["product_code"] != prod["product_code"]
        and p.get("category") == prod.get("category")
    ]
    target_price = int(prod.get("price_vnd") or 0)
    same_cat.sort(key=lambda x: abs(int(x.get("price_vnd") or 0) - target_price))
    if same_cat:
        return same_cat[:limit]
    fallback = [
        p for p in catalog.products if p.get("in_stock") and p["product_code"] != prod["product_code"]
    ]
    fallback.sort(key=lambda x: abs(int(x.get("price_vnd") or 0) - target_price))
    return fallback[:limit]


def _format_out_of_stock_alternatives(
    catalog: CatalogStore,
    prod: dict[str, Any],
    limit: int = 1,
) -> str:
    alts = _find_in_stock_alternatives(catalog, prod, limit=limit)
    if not alts:
        return ""
    alt_str = "; ".join(
        f"{a['product_name']} ({format_vnd(a['price_vnd'])}/{a['unit']})"
        for a in alts
    )
    return f" Em gợi ý 1 sản phẩm tương tự cùng dòng {prod['category']} đang còn hàng: {alt_str} ạ."


def _extract_item_requests(
    message: str,
    catalog: CatalogStore,
    last_codes: list[str],
    has_active_draft: bool,
) -> tuple[list[tuple[dict[str, Any], int]], str | None]:
    """
    Trích xuất danh sách (product_dict, qty) và thông báo lỗi nếu khách nhập số lượng <= 0
    hoặc chọn sản phẩm hết hàng.
    """
    norm_msg = normalize_vn(message)

    # Kiểm tra số lượng <= 0 tường minh (ví dụ "0 hũ DT-YDT70", "-2 hộp", "số lượng 0")
    bad_qty_before = re.search(
        r"(?:^|\s)(0|-\d+)\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|khay|chén|chen|thố|tho|sp|sản phẩm)\b",
        message,
        re.IGNORECASE,
    )
    bad_qty_after = re.search(r"\b(?:số lượng|so luong|sl|x)\s*[:=]?\s*(0|-\d+)\b", message, re.IGNORECASE)
    if bad_qty_before or bad_qty_after:
        return ([], "Dạ số lượng đặt hàng phải là số nguyên dương (từ 1 trở lên), anh/chị kiểm tra lại giúp em nhé ạ.")

    if detect_fractional_or_split_request(message):
        frac = build_fractional_pack_reply(message, catalog, active_codes=last_codes, is_order_intent=True)
        return ([], frac["reply"])

    found: list[tuple[dict[str, Any], int]] = []
    seen_codes: set[str] = set()
    explicit_codes = catalog.extract_explicit_codes(message)
    has_order_verb = _has_order_verb_signal(message, norm_msg, has_active_draft=has_active_draft)
    is_interrogative_only = (("?" in (message or "")) or bool(_INTERROGATIVE_ORDER_GUARD_RE.search(norm_msg))) and not has_order_verb

    # Khớp từng mã hàng chính thức xuất hiện trong tin nhắn (ví dụ: "2 hũ DT-YDT70", "CYRN x 3", "1 hộp HCYTT")
    for code in explicit_codes:
        prod = catalog.get_by_code(code)
        if not prod:
            continue

        esc = re.escape(code)
        # Chỉ bắt số lượng trước mã SP nếu số đó KHÔNG đi kèm đơn vị khối lượng/dung tích (70ml, 800g, 100gr...),
        # đồng thời cho phép các cụm định danh có số đứng giữa như "3 vị", "6 hũ", "100g" trước mã SP.
        m_before = re.search(
            rf"(?:^|\s)(\d+)(?!\s*(?:g|gr|gram|kg|ml|l|%|đ|d|k|vnd)\b)\s*(?:hộp quà|hop qua|hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|lọ|lo|khay|chén|chen|thố|tho|thanh|cây|cay)\s*(?:(?:\d+\s*(?:vị|vi|hũ|hu|gói|goi|chén|chen|cây|cay|g|gr|ml|kg))|[^,\d]){{0,45}}?{esc}",
            message,
            re.IGNORECASE,
        )
        m_after = re.search(
            rf"{esc}\s*(?:x|\*|số lượng|so luong|sl)\s*[:=]?\s*(\d+)\b",
            message,
            re.IGNORECASE,
        )
        if is_interrogative_only or not (has_order_verb or m_before or m_after or has_active_draft):
            continue

        if not prod["in_stock"]:
            alt_hint = _format_out_of_stock_alternatives(catalog, prod, limit=1)
            return (
                [],
                f"Dạ rất tiếc sản phẩm {prod['product_name']} hiện đang tạm hết hàng, mong anh/chị thông cảm và chọn mặt hàng khác giúp em nhé ạ.{alt_hint}",
            )

        qty = 1
        if m_after:
            qty = int(m_after.group(1))
        elif m_before:
            qty = int(m_before.group(1))
        else:
            m_plain = re.search(rf"(?:đặt|mua|lấy)\s+(\d+)\s+[^,\d]{{0,25}}?{esc}", message, re.IGNORECASE)
            if m_plain:
                qty = int(m_plain.group(1))

        found.append((prod, qty))
        seen_codes.add(code)

    # Đặt theo tên sản phẩm tự nhiên hoặc đại từ ("đặt 2 hũ yến đông trùng", "đặt 2 KhaNest - Hộp quà yến chưng đường phèn (6 hũ)", "lấy 2 hộp loại đầu tiên")
    if not found and has_order_verb:
        cleaned_for_qty = re.sub(r"\([^)]*\)", " ", message)
        verb_qty_m = re.search(
            r"(?:đặt|mua|lấy|dat|lay)\s+(?:cho\s+(?:mình|em|anh|chị|minh|chi)\s+|giúp\s+(?:mình|em|anh|chị|minh|chi)\s+)?(\d+)\b",
            cleaned_for_qty,
            re.IGNORECASE,
        )
        if verb_qty_m:
            qty = int(verb_qty_m.group(1))
        else:
            qty_m = re.search(
                r"\b(\d+)\s*(?:hộp|hop|túi|tui|gói|goi|hũ|hu|lon|chai|bịch|bich|lốc|loc|khay|chén|chen|thố|tho|sản phẩm|san pham)\b",
                cleaned_for_qty,
                re.IGNORECASE,
            )
            qty = int(qty_m.group(1)) if qty_m else 1
        if qty <= 0:
            return ([], "Số lượng đặt mua phải là số nguyên dương (tối thiểu từ 1 sản phẩm trở lên) ạ.")

        exact_prod = catalog.match_single_product_by_name(message)
        if exact_prod is not None:
            matched_one = exact_prod
        else:
            search_res = catalog.search_products(message, last_session_codes=last_codes, limit=1)
            matched_one = search_res["matched"][0] if search_res["matched"] else None
            if matched_one is None and last_codes:
                order_tokens = {
                    "dat", "mua", "lay", "them", "chon", "chot", "len", "don", "tao",
                    "hop", "qua", "hu", "loc", "khay", "chen", "goi", "tui", "chai", "tho",
                }
                remaining = [t for t in extract_keywords(message) if t not in order_tokens]
                if not remaining:
                    if len(last_codes) == 1:
                        matched_one = catalog.get_by_code(last_codes[0])
                    else:
                        pack_cands = [catalog.get_by_code(c) for c in last_codes]
                        pack_cands = [p for p in pack_cands if p is not None]
                        if any(k in norm_msg for k in ("hop qua", "hop")):
                            matched_one = next(
                                (p for p in pack_cands if "hop" in normalize_vn(p["unit"]) or "hop" in p["_norm_name"]),
                                pack_cands[0] if pack_cands else None,
                            )
                        elif "loc" in norm_msg:
                            matched_one = next(
                                (p for p in pack_cands if "loc" in normalize_vn(p["unit"]) or "loc" in p["_norm_name"]),
                                pack_cands[0] if pack_cands else None,
                            )
                        elif "hu" in norm_msg:
                            matched_one = next(
                                (p for p in pack_cands if "hu" in normalize_vn(p["unit"]) and "hop" not in normalize_vn(p["unit"])),
                                pack_cands[0] if pack_cands else None,
                            )
                        elif pack_cands:
                            matched_one = pack_cands[0]

        if matched_one is not None:
            if not matched_one["in_stock"]:
                alt_hint = _format_out_of_stock_alternatives(catalog, matched_one, limit=1)
                return (
                    [],
                    f"Dạ rất tiếc sản phẩm {matched_one['product_name']} hiện đang tạm hết hàng, mong anh/chị thông cảm và chọn mặt hàng khác giúp em nhé ạ.{alt_hint}",
                )
            found.append((matched_one, qty))

    return (found, None)


class MvpBusinessEngine:
    """
    Lõi xử lý nghiệp vụ hoàn chỉnh cho cả 3 luồng:
    - action = 'chat' (Tư vấn, Chính sách, Lên đơn nháp, Chuyển nhân viên hội thoại)
    - action = 'confirm_order' (Nhánh xác nhận riêng có quyền ghi Orders)
    - action = 'handoff' (Nhánh ghi Support + gửi thông báo kênh nhân viên)
    """

    def __init__(
        self,
        storage: Any,
        sheets_store: LocalCsvSheetsStore,
        *,
        staff_notify_webhook_url: str = "",
        staff_notifier: Callable[[dict[str, Any]], bool] | None = None,
        gemini_api_key: str = "",
        gemini_vision_model: str = "gemini-3.5-flash-lite",
        gemini_vision_timeout_seconds: float = 20.0,
        vision_analyzer: Callable[..., dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        today_provider: Callable[[], date] | None = None,
    ) -> None:
        self.storage = storage
        self.sheets_store = sheets_store
        self.staff_notify_webhook_url = staff_notify_webhook_url.strip()
        self.staff_notifier = staff_notifier
        self.gemini_api_key = (gemini_api_key or "").strip()
        self.gemini_vision_model = (gemini_vision_model or "gemini-3.5-flash-lite").strip()
        self.gemini_vision_timeout_seconds = float(gemini_vision_timeout_seconds or 20.0)
        self.vision_analyzer = vision_analyzer
        self.today_provider = today_provider
        self._mem_lock = threading.Lock()
        self._session_ctx: dict[str, dict[str, Any]] = {}
        # Hook phục vụ kiểm thử tự động
        self.simulate_gemini_error: bool = False
        self.confirm_artificial_delay_seconds: float = 0.0

    def _current_vn_date(self) -> date:
        if self.today_provider is not None:
            return self.today_provider()
        return datetime.now(VN_TZ).date()

    def _get_ctx(self, session_id: str) -> dict[str, Any]:
        with self._mem_lock:
            ctx = self._session_ctx.setdefault(session_id, empty_session_context())
            ctx.setdefault("active_product_codes", [])
            ctx.setdefault("active_product_line", None)
            ctx.setdefault("last_product_codes", [])
            ctx.setdefault("pending_handoff_reason", None)
            ctx.setdefault("awaiting_expiry_photo", False)
            ctx.setdefault("pending_support_id", None)
            ctx.setdefault(
                "known_needs",
                {
                    "recipient": None,
                    "purpose": None,
                    "dietary": None,
                    "budget_min": None,
                    "budget_max": None,
                    "qty": None,
                },
            )
            return ctx

    async def _load_ctx(self, session_id: str, catalog: CatalogStore | None = None) -> dict[str, Any]:
        with self._mem_lock:
            existing = self._session_ctx.get(session_id)
        if existing is not None:
            return self._get_ctx(session_id)

        loaded = empty_session_context()
        if hasattr(self.storage, "get_session_context"):
            try:
                loaded = await self.storage.get_session_context(session_id)
            except Exception:
                loaded = empty_session_context()

        has_db_state = bool(
            loaded.get("active_product_codes")
            or loaded.get("last_product_codes")
            or loaded.get("active_product_line")
            or loaded.get("pending_handoff_reason")
            or loaded.get("awaiting_expiry_photo")
            or loaded.get("pending_support_id")
            or any(v is not None for v in (loaded.get("known_needs") or {}).values())
        )
        if not has_db_state and hasattr(self.storage, "get_session_history"):
            try:
                hist = await self.storage.get_session_history(session_id)
                if hist:
                    cat = catalog or self.sheets_store.load_catalog()
                    loaded = reconstruct_session_context_from_history(hist, cat)
            except Exception:
                pass

        with self._mem_lock:
            self._session_ctx[session_id] = loaded
        return self._get_ctx(session_id)

    async def _save_ctx(self, session_id: str, ctx: dict[str, Any]) -> None:
        with self._mem_lock:
            self._session_ctx[session_id] = ctx
        if hasattr(self.storage, "save_session_context"):
            try:
                await self.storage.save_session_context(session_id, ctx)
            except Exception:
                pass

    async def process_action(
        self,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if action == "chat":
            return await self._handle_chat(
                session_id,
                str(payload.get("message") or ""),
                uploaded_image=payload.get("uploaded_image"),
            )
        if action == "confirm_order":
            return await self._handle_confirm_order(
                session_id=session_id,
                draft_id=str(payload.get("draft_id") or ""),
                expected_version=int(payload.get("version") or 1),
            )
        if action == "handoff":
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=str(payload.get("reason") or ""),
                contact_phone=payload.get("contact_phone"),
                trigger_type="USER_REQUEST",
            )
        raise UpstreamServiceError(
            status_code=422,
            error_code="UNKNOWN_ACTION",
            message=f"Hành động '{action}' không được hỗ trợ.",
        )

    async def _notify_staff_channel(self, ticket: dict[str, Any]) -> str:
        """
        Thử gửi thông báo qua kênh nhân viên.
        Trả về 'NOT_CONFIGURED' | 'SENT' | 'FAILED'. Tuyệt đối không làm sập luồng lưu Support.
        """
        if self.staff_notifier is not None:
            try:
                ok = self.staff_notifier(ticket)
                return "SENT" if ok else "FAILED"
            except Exception:
                return "FAILED"

        if not self.staff_notify_webhook_url:
            return "NOT_CONFIGURED"

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.post(self.staff_notify_webhook_url, json=ticket)
                return "SENT" if 200 <= r.status_code < 300 else "FAILED"
        except Exception:
            return "FAILED"

    async def _create_support_ticket(
        self,
        *,
        session_id: str,
        reason: str,
        contact_phone: str | None,
        trigger_type: str,
    ) -> tuple[str, bool, dict[str, Any] | None]:
        date_part = datetime.now(VN_TZ).strftime("%Y%m%d")
        support_id = f"SUP-{date_part}-{uuid.uuid4().hex[:4].upper()}"

        active_draft = await self.storage.get_active_draft(session_id)
        contact = (contact_phone or "").strip()
        if not contact and active_draft:
            contact = active_draft.get("customer_phone") or active_draft.get("customer_name") or ""

        row = {
            "support_id": support_id,
            "created_at": now_iso_vn(),
            "session_id": session_id,
            "trigger_type": trigger_type,
            "customer_contact": contact,
            "reason_summary": reason.strip(),
            "status": "NEW",
            "notify_status": "NOT_CONFIGURED",
        }
        try:
            self.sheets_store.append_support_row(row)
        except SheetsServiceUnavailableError as exc:
            raise UpstreamServiceError(
                status_code=503,
                error_code="SHEETS_UNAVAILABLE",
                message="Dạ hiện chưa thể lưu yêu cầu hỗ trợ vào Google Sheets, anh/chị vui lòng thử lại sau giây lát ạ.",
            ) from exc

        notify_status = await self._notify_staff_channel(row)
        if notify_status != "NOT_CONFIGURED":
            self.sheets_store.update_support_notify_status(support_id, notify_status)

        return (support_id, notify_status == "SENT", active_draft)

    async def _handle_support_handoff(
        self,
        session_id: str,
        reason: str,
        contact_phone: str | None,
        trigger_type: str,
    ) -> dict[str, Any]:
        support_id, staff_notified, active_draft = await self._create_support_ticket(
            session_id=session_id,
            reason=reason,
            contact_phone=contact_phone,
            trigger_type=trigger_type,
        )
        ctx = await self._load_ctx(session_id)
        ctx["pending_handoff_reason"] = None
        ctx["awaiting_expiry_photo"] = False
        await self._save_ctx(session_id, ctx)

        notify_note = (
            " và đã gửi thông báo tới kênh nhân viên trực ca"
            if staff_notified
            else " vào hàng đợi hỗ trợ của siêu thị (nhân viên trực ca sẽ kiểm tra trên hệ thống)"
        )
        if trigger_type == "COMPLAINT":
            reply_msg = (
                f"Dạ em thành thật xin lỗi anh/chị về sự việc ({reason.replace('Khiếu nại khách hàng: ', '').strip()}) ạ. "
                f"Em đã chuyển phản ánh của anh/chị{notify_note}.\n"
                f"- Mã yêu cầu hỗ trợ: {support_id}\n"
                "- Hướng xử lý theo chính sách: Chuyên viên CSKH sẽ liên hệ trong vòng 15–30 phút (khung giờ 07:30–21:00), hỗ trợ đổi mới 1-1 miễn phí hoặc hoàn tiền 100% trong 48h đối với sản phẩm lỗi từ nhà sản xuất hoặc vận chuyển ạ."
            )
        else:
            reply_msg = (
                f"Dạ em đã chuyển yêu cầu của anh/chị sang nhân viên hỗ trợ{notify_note} ạ.\n"
                f"- Mã yêu cầu hỗ trợ: {support_id}"
            )
        return {
            "status": "ok",
            "reply": reply_msg,
            "business_state": "HANDOFF_SAVED",
            "reference_id": support_id,
            "session_id": session_id,
            "handoff": {
                "requested": True,
                "support_id": support_id,
                "saved_to_queue": True,
                "staff_notified": staff_notified,
            },
            "draft_order": active_draft,
            "integration_mode": "local_mvp_engine",
        }

    async def _run_vision_analysis(
        self,
        *,
        uploaded_image: dict[str, Any],
        catalog: CatalogStore,
        user_message: str,
        awaiting_expiry_photo: bool,
    ) -> dict[str, Any]:
        if self.vision_analyzer is not None:
            maybe_res = self.vision_analyzer(
                image_bytes=uploaded_image["bytes"],
                mime_type=uploaded_image["mime_type"],
                catalog=catalog,
                user_message=user_message,
                awaiting_expiry_photo=awaiting_expiry_photo,
            )
            if asyncio.iscoroutine(maybe_res):
                return await maybe_res
            return dict(maybe_res)

        return await analyze_customer_image_with_gemini(
            image_bytes=uploaded_image["bytes"],
            mime_type=uploaded_image["mime_type"],
            catalog=catalog,
            api_key=self.gemini_api_key,
            model=self.gemini_vision_model,
            timeout_seconds=self.gemini_vision_timeout_seconds,
            user_message=user_message,
            awaiting_expiry_photo=awaiting_expiry_photo,
        )

    async def _handle_uploaded_image_turn(
        self,
        *,
        session_id: str,
        message: str,
        uploaded_image: dict[str, Any],
        catalog: CatalogStore,
        ctx: dict[str, Any],
        active_draft: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """
        Xử lý tin nhắn khách gửi kèm ảnh qua nút 📷 Đính kèm ảnh hoặc Messenger:
        - Trả về dict phản hồi hoàn chỉnh cho các kịch bản Kiểm tra HSD (4 nhánh), Ảnh hư hỏng, Hỏi sản phẩm qua ảnh.
        - Trả về None nếu khách chụp ảnh sản phẩm kèm lệnh đặt mua ("cho mình đặt 2 hộp này") để chuyển tiếp mượt sang luồng Đơn nháp.
        """
        was_awaiting_expiry = bool(ctx.get("awaiting_expiry_photo"))
        vision = await self._run_vision_analysis(
            uploaded_image=uploaded_image,
            catalog=catalog,
            user_message=message,
            awaiting_expiry_photo=was_awaiting_expiry,
        )
        img_url = str(uploaded_image.get("url") or "")
        vision_status = str(vision.get("vision_status") or "no_api_key")
        matched_code = str(vision.get("matched_product_code") or "").strip().upper()
        matched_prod = catalog.get_by_code(matched_code) if matched_code else None
        detected_label = str(vision.get("detected_product_label") or "").strip()
        is_dt_product = vision.get("is_dt_product")

        prod_display = (
            matched_prod["product_name"]
            if matched_prod is not None
            else (detected_label if (detected_label and is_dt_product is not False) else "")
        )
        prod_clause = f" của {prod_display}" if prod_display else ""

        ref_today = self._current_vn_date()
        exp_info = classify_expiry_status(
            vision.get("exp_date_iso") or vision.get("exp_date_raw"),
            today=ref_today,
        )
        mfg_d = parse_flexible_date(vision.get("mfg_date_iso") or vision.get("mfg_date_raw"))
        mfg_vn = format_date_vn(mfg_d)
        exp_vn = exp_info["exp_date_vn"]
        today_vn = exp_info["today_vn"]

        is_expiry_flow = bool(
            was_awaiting_expiry
            or detect_expiry_complaint_text(message)
            or has_expiry_inspection_caption(message)
        )
        valid_phone, _ = _extract_phone_candidate(message)

        # 1. Dự phòng an toàn khi chưa điền GEMINI_API_KEY hoặc kết nối Vision tạm gián đoạn
        if vision_status != "ok":
            if is_expiry_flow or is_customer_complaint(message):
                ctx["awaiting_expiry_photo"] = False
                ticket_reason = (
                    f"Khách gửi ảnh kiểm tra hạn sử dụng/sản phẩm [Ảnh: {img_url}]"
                    + (f" - Ghi chú: {message}" if message else "")
                )
                sup_id, staff_notified, _ = await self._create_support_ticket(
                    session_id=session_id,
                    reason=ticket_reason,
                    contact_phone=valid_phone,
                    trigger_type="EXPIRY_PHOTO_MANUAL_CHECK",
                )
                ctx["pending_support_id"] = None if valid_phone else sup_id
                await self._save_ctx(session_id, ctx)
                contact_cta = (
                    f"Chuyên viên CSKH sẽ liên hệ qua số {valid_phone} trong 15–30 phút (07:30–21:00) ạ."
                    if valid_phone
                    else "Anh/chị nhắn giúp em số điện thoại hoặc mã đơn hàng để chuyên viên CSKH gọi hỗ trợ đổi mới 1-1 hoặc hoàn tiền trong 15–30 phút (07:30–21:00) nhé ạ."
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã tiếp nhận hình ảnh của anh/chị vào phiếu ưu tiên {sup_id} để bộ phận CSKH đối chiếu trực tiếp hạn sử dụng ạ. "
                        f"Anh/chị tạm thời chưa sử dụng sản phẩm nhé. {contact_cta}"
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": sup_id,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision_fallback",
                }

            return {
                "status": "ok",
                "reply": (
                    "Dạ em đã nhận được hình ảnh anh/chị gửi ạ. "
                    "Anh/chị đang cần kiểm tra hạn sử dụng, phản ánh tình trạng đơn hàng hay hỏi giá sản phẩm nào để em hỗ trợ ngay nhé ạ?"
                ),
                "business_state": "CONSULT_CLARIFY",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision_fallback",
            }

        # 2. Phát hiện sản phẩm bị hư hỏng vật lý (vỡ hũ, bể/bung nắp, chảy nước, móp rách hộp)
        if bool(vision.get("damage_detected")) and exp_info["status"] not in ("EXPIRED", "NEAR_EXPIRY"):
            ctx["awaiting_expiry_photo"] = False
            dmg_desc = str(vision.get("damage_summary") or "bao bì hoặc nắp hũ có dấu hiệu hư hỏng").strip()
            ticket_reason = f"Ảnh sản phẩm hư hỏng{prod_clause} ({dmg_desc}) [Ảnh: {img_url}]"
            if message:
                ticket_reason += f" | Khách nhắn: {message}"
            sup_id, staff_notified, _ = await self._create_support_ticket(
                session_id=session_id,
                reason=ticket_reason,
                contact_phone=valid_phone,
                trigger_type="DAMAGED_PRODUCT_PHOTO",
            )
            ctx["pending_support_id"] = None if valid_phone else sup_id
            await self._save_ctx(session_id, ctx)
            contact_cta = (
                f"Chuyên viên CSKH sẽ gọi số {valid_phone} trong 15–30 phút (07:30–21:00) để đổi mới ngay ạ."
                if valid_phone
                else "Anh/chị nhắn giúp em số điện thoại hoặc mã đơn hàng để chuyên viên CSKH gọi hỗ trợ trong 15–30 phút (07:30–21:00) ạ."
            )
            return {
                "status": "ok",
                "reply": (
                    f"Dạ qua ảnh chụp{prod_clause}, em ghi nhận tình trạng {dmg_desc}. "
                    "Em thành thật xin lỗi anh/chị và nhờ anh/chị không sử dụng sản phẩm bị hở/vỡ nắp ạ.\n"
                    f"- Mã phiếu hỗ trợ: {sup_id}\n"
                    f"- Hướng giải quyết: Siêu thị DT hỗ trợ đổi mới 1-1 miễn phí hoặc hoàn tiền 100% trong 48h. {contact_cta}"
                ),
                "business_state": "HANDOFF_SAVED",
                "reference_id": sup_id,
                "session_id": session_id,
                "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision",
            }

        # 3. Luồng Kiểm tra Hạn sử dụng 4 Kịch bản (hoặc bất kỳ ảnh nào phát hiện quá hạn / cận date)
        if is_expiry_flow or exp_info["status"] in ("EXPIRED", "NEAR_EXPIRY"):
            if is_dt_product is False:
                ctx["awaiting_expiry_photo"] = True
                await self._save_ctx(session_id, ctx)
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ qua hình ảnh vừa gửi, bao bì sản phẩm hiện chưa khớp với các thương hiệu thuộc Siêu thị DT "
                        "(DTNest, KhaNest, Okinawa, Khasea, Baby Joy) ạ. Nếu anh/chị chụp nhầm sản phẩm, anh/chị giúp em gửi lại ảnh mặt trước kèm dòng NSX / HSD của sản phẩm Siêu thị DT, hoặc bấm Gặp nhân viên hỗ trợ nhé ạ."
                    ),
                    "business_state": "AWAITING_EXPIRY_PHOTO",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            nsx_clause = f", NSX: {mfg_vn}" if mfg_vn else ""

            # Kịch bản (1): ĐÃ QUÁ HẠN (exp_date < today)
            if exp_info["status"] == "EXPIRED":
                ctx["awaiting_expiry_photo"] = False
                overdue = exp_info["days_overdue"]
                ticket_reason = (
                    f"Sản phẩm quá hạn{prod_clause} (HSD: {exp_vn}{nsx_clause}, quá hạn {overdue} ngày) [Ảnh: {img_url}]"
                )
                sup_id, staff_notified, _ = await self._create_support_ticket(
                    session_id=session_id,
                    reason=ticket_reason,
                    contact_phone=valid_phone,
                    trigger_type="EXPIRED_PRODUCT_PHOTO",
                )
                ctx["pending_support_id"] = None if valid_phone else sup_id
                await self._save_ctx(session_id, ctx)
                contact_cta = (
                    f"Chuyên viên CSKH sẽ liên hệ số {valid_phone} trong 15–30 phút (07:30–21:00) để xử lý ngay ạ."
                    if valid_phone
                    else "Anh/chị cho em xin số điện thoại hoặc mã đơn hàng để chuyên viên CSKH gọi xử lý trong 15–30 phút (07:30–21:00) ạ."
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã nhận diện trên ảnh{prod_clause} dòng HSD: {exp_vn}{nsx_clause} đã quá hạn {overdue} ngày tính đến hôm nay ({today_vn}). "
                        "Em thành thật xin lỗi anh/chị và nhờ anh/chị tuyệt đối không sử dụng sản phẩm này ạ.\n"
                        f"- Mã phiếu ưu tiên: {sup_id}\n"
                        f"- Giải pháp: Siêu thị DT cam kết thu hồi, đổi mới 1-1 miễn phí hoặc hoàn tiền 100%. {contact_cta}"
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": sup_id,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            # Kịch bản (2): SẮP HẾT HẠN / CẬN DATE (còn 0 - 30 ngày)
            if exp_info["status"] == "NEAR_EXPIRY":
                ctx["awaiting_expiry_photo"] = False
                days_left = exp_info["days_remaining"]
                remain_label = "hết hạn vào cuối ngày hôm nay" if days_left == 0 else f"còn {days_left} ngày sử dụng"
                ticket_reason = (
                    f"Sản phẩm cận date{prod_clause} (HSD: {exp_vn}{nsx_clause}, {remain_label}) [Ảnh: {img_url}]"
                )
                sup_id, staff_notified, _ = await self._create_support_ticket(
                    session_id=session_id,
                    reason=ticket_reason,
                    contact_phone=valid_phone,
                    trigger_type="NEAR_EXPIRY_PHOTO",
                )
                ctx["pending_support_id"] = None if valid_phone else sup_id
                await self._save_ctx(session_id, ctx)
                contact_cta = (
                    f"Chuyên viên CSKH sẽ liên hệ số {valid_phone} trong 15–30 phút (07:30–21:00) ạ."
                    if valid_phone
                    else "Anh/chị nhắn giúp em số điện thoại hoặc mã đơn hàng để CSKH liên hệ trong 15–30 phút (07:30–21:00) nhé ạ."
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ qua ảnh chụp{prod_clause}, hạn sử dụng in trên bao bì là HSD: {exp_vn}{nsx_clause} ({remain_label} tính từ hôm nay {today_vn}, thuộc diện cận hạn).\n"
                        f"- Mã phiếu hỗ trợ: {sup_id}\n"
                        f"- Giải pháp: Em đã chuyển ảnh lô hàng sang bộ phận CSKH kiểm tra để hỗ trợ đổi sang lô sản xuất mới hơn cho anh/chị. {contact_cta}"
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": sup_id,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": sup_id, "saved_to_queue": True, "staff_notified": staff_notified},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            # Kịch bản (3): CÒN HẠN SỬ DỤNG XA (> 30 ngày)
            if exp_info["status"] == "VALID":
                ctx["awaiting_expiry_photo"] = False
                if matched_prod is not None:
                    ctx["active_product_codes"] = [matched_prod["product_code"]]
                    ctx["last_product_codes"] = [matched_prod["product_code"]]
                    ctx["active_product_line"] = infer_product_line_for_code(matched_prod["product_code"])
                await self._save_ctx(session_id, ctx)

                days_left = exp_info["days_remaining"]
                if days_left >= 60:
                    months_approx = max(2, round(days_left / 30))
                    remain_str = f"còn khoảng {months_approx} tháng ({days_left} ngày)"
                else:
                    remain_str = f"còn {days_left} ngày"

                date_detail = (
                    f"ngày sản xuất là NSX: {mfg_vn} và hạn sử dụng là HSD: {exp_vn}"
                    if mfg_vn
                    else f"hạn sử dụng in trên bao bì là HSD: {exp_vn}"
                )
                storage_note = (
                    _short_clause(matched_prod.get("storage_guide") or "", max_words=18)
                    if matched_prod is not None
                    else ""
                )
                if not storage_note:
                    storage_note = "Bảo quản nơi khô ráo, thoáng mát, tránh ánh nắng trực tiếp"

                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã kiểm tra trên ảnh{prod_clause}: {date_detail} (tính đến hôm nay {today_vn} sản phẩm vẫn {remain_str} nên anh/chị hoàn toàn yên tâm sử dụng ạ). "
                        f"{storage_note}. Nếu nắp hũ hoặc bao bì có dấu hiệu bất thường nào khác, anh/chị nhắn em chuyển nhân viên hỗ trợ ngay nhé ạ."
                    ),
                    "business_state": "CONSULTING",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "gemini_vision",
                }

            # Kịch bản (4): ẢNH MỜ / LÓA SÁNG / CHƯA THẤY RÕ DÒNG NSX - HSD
            ctx["awaiting_expiry_photo"] = True
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    "Dạ hình ảnh vừa gửi hiện chưa nhìn rõ dãy số NSX / HSD (do góc chụp xa hoặc ánh sáng lóa trên nắp/bao bì) nên em chưa đối chiếu chính xác ngày hạn được ạ. "
                    "Anh/chị giúp em chụp cận cảnh, rõ nét vào viền nắp hũ hoặc mặt bên hộp nơi in NSX / HSD, hoặc bấm Gặp nhân viên hỗ trợ để bên em kiểm tra ngay nhé ạ."
                ),
                "business_state": "AWAITING_EXPIRY_PHOTO",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision",
            }

        # 4. Ngoài luồng HSD: Khách chụp ảnh sản phẩm Siêu thị DT để hỏi giá / công dụng / đặt mua
        if matched_prod is not None:
            switched = infer_product_line_for_code(matched_prod["product_code"]) != ctx.get("active_product_line")
            ctx["active_product_codes"] = [matched_prod["product_code"]]
            ctx["last_product_codes"] = [matched_prod["product_code"]]
            ctx["active_product_line"] = infer_product_line_for_code(matched_prod["product_code"])
            ctx["known_needs"] = sanitize_known_needs_for_products(
                ctx.get("known_needs"), [matched_prod], switched_line=switched
            )
            await self._save_ctx(session_id, ctx)

            norm_caption = normalize_vn(message)
            if message and _has_order_verb_signal(message, norm_caption, has_active_draft=bool(active_draft)):
                return None

            stock_txt = "đang sẵn hàng" if matched_prod.get("in_stock") else "hiện đang tạm hết hàng"
            ben_txt = matched_prod.get("published_benefits") or matched_prod.get("ingredients") or ""
            ben_clause = f" Công dụng/thành phần công bố: {ben_txt}." if ben_txt else ""
            if not matched_prod.get("in_stock"):
                alt_clause = _format_out_of_stock_alternatives(catalog, matched_prod, limit=1)
                reply_txt = (
                    f"Dạ sản phẩm trong ảnh là {matched_prod['product_name']} (giá niêm yết {format_vnd(matched_prod['price_vnd'])}/{matched_prod['unit']}), {stock_txt} ạ.{alt_clause}"
                )
            else:
                follow_q = build_friendly_recipient_and_need_question(
                    [matched_prod], message, known_needs=ctx["known_needs"]
                )
                reply_txt = (
                    f"Dạ sản phẩm trong ảnh là {matched_prod['product_name']} — giá niêm yết {format_vnd(matched_prod['price_vnd'])}/{matched_prod['unit']} ({stock_txt})."
                    f"{ben_clause}\n{follow_q}"
                )
            return {
                "status": "ok",
                "reply": reply_txt,
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": build_product_gallery_items(matched_prod, max_images=2),
                "integration_mode": "gemini_vision",
            }

        if is_dt_product is False:
            return {
                "status": "ok",
                "reply": (
                    "Dạ sản phẩm trong ảnh hiện không nằm trong danh mục niêm yết của Siêu thị DT ạ. "
                    "Anh/chị có muốn tham khảo các dòng Tổ yến chưng sẵn DTNest/KhaNest, Rong nho hữu cơ Okinawa hay Hộp quà biếu sức khỏe tương tự không ạ?"
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "gemini_vision",
            }

        return {
            "status": "ok",
            "reply": (
                "Dạ em đã nhận được hình ảnh anh/chị gửi ạ. "
                "Để em tư vấn chính xác nhất, anh/chị nhắn thêm giúp em mình đang muốn kiểm tra hạn sử dụng (NSX/HSD), báo giá sản phẩm hay hỗ trợ đơn hàng nhé ạ?"
            ),
            "business_state": "CONSULT_CLARIFY",
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": active_draft,
            "images": [],
            "integration_mode": "gemini_vision",
        }

    async def _handle_chat(
        self,
        session_id: str,
        message: str,
        uploaded_image: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if "[TEST_GEMINI_ERROR]" in message or self.simulate_gemini_error:
            raise UpstreamServiceError(
                status_code=502,
                error_code="GEMINI_UNAVAILABLE",
                message="Dạ trợ lý AI hiện đang gián đoạn tạm thời. Anh/chị vui lòng thử lại hoặc bấm nút 'Gặp nhân viên' nhé ạ.",
            )
        if "[TEST_SHEETS_ERROR]" in message:
            raise UpstreamServiceError(
                status_code=503,
                error_code="SHEETS_UNAVAILABLE",
                message="Dạ hệ thống tạm thời chưa kết nối được bảng dữ liệu sản phẩm/chính sách. Anh/chị vui lòng thử lại sau giây lát ạ.",
            )

        try:
            catalog = self.sheets_store.load_catalog()
        except SheetsServiceUnavailableError as exc:
            raise UpstreamServiceError(
                status_code=503,
                error_code="SHEETS_UNAVAILABLE",
                message="Dạ hệ thống tạm thời chưa đọc được dữ liệu sản phẩm từ Google Sheets. Anh/chị vui lòng thử lại sau giây lát ạ.",
            ) from exc

        ctx = await self._load_ctx(session_id, catalog)
        ctx["known_needs"] = extract_needs_from_message(message, ctx.get("known_needs"))
        last_codes: list[str] = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        norm_msg = normalize_vn(message)
        active_draft = await self.storage.get_active_draft(session_id)

        # 0A. Nếu khách gửi kèm hình ảnh (kiểm tra HSD / sản phẩm lỗi / hỏi giá qua ảnh)
        if isinstance(uploaded_image, dict) and uploaded_image.get("bytes") and uploaded_image.get("mime_type"):
            img_res = await self._handle_uploaded_image_turn(
                session_id=session_id,
                message=message,
                uploaded_image=uploaded_image,
                catalog=catalog,
                ctx=ctx,
                active_draft=active_draft,
            )
            if img_res is not None:
                return img_res
            last_codes = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])

        # 0B. Chống Prompt Injection & Xử lý ngôn từ không phù hợp / Ngoài phạm vi mua sắm (Mục #1 & #4)
        if is_prompt_injection_attempt(message):
            return {
                "status": "ok",
                "reply": (
                    "Dạ em là trợ lý tư vấn và hỗ trợ khách hàng của Siêu thị DT ạ. "
                    "Anh/chị đang cần tham khảo sản phẩm yến sào, rong nho, chính sách giao hàng hay đặt hàng để em hỗ trợ mình ạ?"
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        if is_inappropriate_or_abusive_message(message) and not any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS):
            return {
                "status": "ok",
                "reply": (
                    "Dạ em rất mong anh/chị thông cảm nếu trải nghiệm vừa qua chưa làm mình hài lòng ạ. "
                    "Anh/chị cho em biết vấn đề cần hỗ trợ về sản phẩm, đơn hàng hoặc nhắn gặp nhân viên để bên em xử lý chu đáo cho mình ạ."
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        if is_unrelated_general_query(message):
            return {
                "status": "ok",
                "reply": (
                    "Dạ em chỉ hỗ trợ các thông tin mua sắm, sản phẩm, đơn hàng và chính sách tại Siêu thị DT ạ. "
                    "Anh/chị có muốn tham khảo các dòng tổ yến chưng sẵn, rong nho Okinawa hay phí giao hàng không ạ?"
                ),
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 0C. Bổ sung SĐT / Mã đơn hàng cho phiếu hỗ trợ ưu tiên (SUP-...) vừa tạo từ ảnh HSD / hư hỏng
        pending_sup = str(ctx.get("pending_support_id") or "").strip()
        if pending_sup:
            sup_phone, _ = _extract_phone_candidate(message)
            sup_oid_m = ORDER_ID_RE.search(message)
            sup_oid = sup_oid_m.group(1).upper() if sup_oid_m else ""
            if (sup_phone or sup_oid) and not _has_order_verb_signal(message, norm_msg, has_active_draft=False):
                contact_val = sup_phone or sup_oid
                extra_info = f"Khách bổ sung liên hệ: {message}"
                self.sheets_store.update_support_contact(pending_sup, contact_val, extra_note=extra_info)
                ctx["pending_support_id"] = None
                await self._save_ctx(session_id, ctx)
                detail_note = (
                    f"số điện thoại {sup_phone}" + (f" (kèm mã đơn {sup_oid})" if sup_oid else "")
                    if sup_phone
                    else f"mã đơn hàng {sup_oid}"
                )
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ em đã cập nhật {detail_note} vào phiếu ưu tiên {pending_sup} rồi ạ. "
                        "Chuyên viên CSKH Siêu thị DT sẽ liên hệ anh/chị trong 15–30 phút (khung giờ 07:30–21:00) để xử lý đổi mới 1-1 hoặc hoàn tiền ngay ạ."
                    ),
                    "business_state": "HANDOFF_SAVED",
                    "reference_id": pending_sup,
                    "session_id": session_id,
                    "handoff": {"requested": True, "support_id": pending_sup, "saved_to_queue": True, "staff_notified": False},
                    "draft_order": active_draft,
                    "images": [],
                    "integration_mode": "local_mvp_engine",
                }
            ctx["pending_support_id"] = None

        # 1. Nếu lượt trước bot đề nghị chuyển nhân viên và khách nhắn đồng ý
        if ctx.get("pending_handoff_reason") and (
            norm_msg in CONSENT_YES_PATTERNS
            or any(norm_msg.startswith(p + " ") for p in ("dong y", "vang", "ok"))
        ):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=str(ctx["pending_handoff_reason"]),
                contact_phone=None,
                trigger_type="MISSING_DATA_ACCEPTED",
            )

        # 1B. Khách chủ động yêu cầu gặp nhân viên trực tiếp
        if any(p in norm_msg for p in HANDOFF_DIRECT_PATTERNS):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=message,
                contact_phone=None,
                trigger_type="USER_REQUEST",
            )

        # 1C. Nếu đang chờ khách gửi ảnh HSD nhưng khách báo không chụp/gửi ảnh được -> tạo phiếu CSKH hỗ trợ ngay
        if ctx.get("awaiting_expiry_photo") and any(
            k in norm_msg for k in ("khong chup duoc", "khong gui anh", "khong co anh", "hu camera", "vut vo")
        ):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khách phản ánh hạn sử dụng (không gửi được ảnh): {message}",
                contact_phone=None,
                trigger_type="COMPLAINT",
            )

        # 2A. Khách phản ánh sản phẩm nhận được bị HẾT HẠN / CẬN DATE (chưa kèm ảnh) -> Mời gửi ảnh NSX/HSD để AI kiểm định
        if detect_expiry_complaint_text(message):
            ctx["awaiting_expiry_photo"] = True
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": (
                    "Dạ em rất xin lỗi anh/chị vì sự bất tiện này ạ. Anh/chị tạm thời chưa sử dụng sản phẩm "
                    "và bấm nút Đính kèm ảnh bên dưới khung chat để chụp rõ dòng NSX / HSD in trên viền nắp hũ "
                    "hoặc bao bì giúp em nhé. Ngay khi nhận ảnh, hệ thống sẽ kiểm tra hạn sử dụng và xử lý đổi mới 1-1 "
                    "hoặc hoàn tiền 100% ngay cho mình ạ."
                ),
                "business_state": "AWAITING_EXPIRY_PHOTO",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # Nếu khách đã chuyển sang câu hỏi mua sắm/chính sách thông thường thì tắt cờ chờ ảnh HSD
        if ctx.get("awaiting_expiry_photo"):
            ctx["awaiting_expiry_photo"] = False
            await self._save_ctx(session_id, ctx)

        # 2B. Khiếu nại sản phẩm hư hỏng / giao sai / giao trễ bằng văn bản
        if is_customer_complaint(message):
            return await self._handle_support_handoff(
                session_id=session_id,
                reason=f"Khiếu nại khách hàng: {message}",
                contact_phone=None,
                trigger_type="COMPLAINT",
            )

        # 3. Kiểm tra quy tắc câu hỏi chữa bệnh / điều trị y khoa (An toàn y tế)
        if is_medical_treatment_query(message):
            search_res = catalog.search_products(message, last_session_codes=last_codes, limit=1)
            med_images: list[dict[str, str]] = []
            slang_m = normalize_messenger_slang(message)
            lines = [
                "Dạ với câu hỏi liên quan đến bệnh lý hoặc điều trị, em xin phép không tư vấn điều trị ạ. "
                "Các sản phẩm tại Siêu thị DT là thực phẩm bổ sung dinh dưỡng, không phải là thuốc và không thay thế thuốc chữa bệnh; "
                "anh/chị vui lòng tham khảo ý kiến bác sĩ chuyên khoa nhé ạ."
            ]
            if any(k in slang_m for k in ("sot cao", "tieu chay")):
                lines.append(
                    "Bảng thông tin sản phẩm không có hướng dẫn sử dụng khi bé đang sốt cao hoặc tiêu chảy; anh/chị vui lòng hỏi trực tiếp bác sĩ nhi khoa trước khi cho bé dùng thêm thực phẩm bổ sung ạ."
                )
            elif any(k in slang_m for k in ("tuyen giap", "cuong giap", "buou co")):
                lines.append(
                    "Trong bảng thông tin sản phẩm chưa ghi hàm lượng i-ốt cụ thể của rong nho tách nước; với người có bệnh tuyến giáp (cường giáp / bướu cổ), anh/chị nên hỏi trực tiếp bác sĩ chuyên khoa trước khi dùng ạ."
                )
            elif "tieu duong thai ky" in slang_m:
                ykd = catalog.get_by_code("DT-YKD70")
                if ykd:
                    ctx["active_product_codes"] = [ykd["product_code"]]
                    ctx["last_product_codes"] = [ykd["product_code"]]
                    ctx["active_product_line"] = infer_product_line_for_code(ykd["product_code"])
                    lines.append(
                        f"Theo thông tin công bố, dòng {ykd['product_name']} ({format_vnd(ykd['price_vnd'])}/{ykd['unit']}) không dùng đường kính tinh luyện mà dùng đường ăn kiêng Isomalt; "
                        "mẹ bầu cần kiểm soát đường huyết thai kỳ nên hỏi thêm ý kiến bác sĩ sản khoa trước khi sử dụng ạ."
                    )
                    med_images = build_product_gallery_items(ykd, max_images=2)
            elif any(k in slang_m for k in ("tieu duong", "dai thao duong", "ha duong huyet", "tiem insulin")):
                ykd = catalog.get_by_code("DT-YKD70")
                if ykd:
                    ctx["active_product_codes"] = [ykd["product_code"]]
                    ctx["last_product_codes"] = [ykd["product_code"]]
                    ctx["active_product_line"] = infer_product_line_for_code(ykd["product_code"])
                    lines.append(
                        f"Dòng yến chưng đường phèn chứa đường kính không phù hợp cho người kiêng đường; "
                        f"theo thông tin công bố, {ykd['product_name']} ({format_vnd(ykd['price_vnd'])}/{ykd['unit']}) "
                        f"{ykd['published_benefits']} (dùng chất tạo ngọt ăn kiêng Isomalt)."
                    )
                    med_images = build_product_gallery_items(ykd, max_images=2)
            elif any(k in slang_m for k in ("benh gut", "benh gout", "cao huyet ap", "huyet ap cao")) and "rong nho" in slang_m:
                lines.append(
                    "Theo thông tin công bố, Yến chưng không đường DTNest và Rong nho tách nước Okinawa là thực phẩm bổ sung dinh dưỡng; tài liệu sản phẩm không có chỉ định riêng cho người bị cao huyết áp hay bệnh gút nên anh/chị vui lòng hỏi bác sĩ trước khi sử dụng ạ."
                )
            elif search_res["matched"]:
                top = search_res["matched"][0]
                ctx["active_product_codes"] = [top["product_code"]]
                ctx["last_product_codes"] = [top["product_code"]]
                ctx["active_product_line"] = infer_product_line_for_code(top["product_code"])
                lines.append(
                    f"Theo thông tin công bố của {top['product_name']} "
                    f"({format_vnd(top['price_vnd'])}/{top['unit']}): {top['published_benefits'] or 'Chưa có thông tin công bố'}."
                )
                med_images = build_product_gallery_items(top, max_images=2)
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": "\n".join(lines),
                "business_state": "CONSULT_MEDICAL_DISCLAIMER",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": med_images,
                "integration_mode": "local_mvp_engine",
            }

        # 3B. Kiểm tra tra cứu hành trình / trạng thái đơn hàng đã đặt (ví dụ DT-20261208-AB12CD)
        order_id_match = ORDER_ID_RE.search(message)
        if order_id_match or any(k in norm_msg for k in ("dang toi dau", "kiem tra don hang", "tra cuu don hang")):
            queried_oid = order_id_match.group(1).upper() if order_id_match else ""
            existing_ord = self.sheets_store.find_order_by_id(queried_oid) if queried_oid else None
            if existing_ord:
                ord_reply = (
                    f"Dạ em kiểm tra thấy đơn hàng {queried_oid} hiện ở trạng thái {existing_ord.get('order_status', 'NEW')} "
                    f"(người nhận: {existing_ord.get('customer_name', '')}, tổng tiền: {existing_ord.get('total_vnd', '')}đ). "
                    "Để xem vị trí chính xác của shipper hiện tại, anh/chị có muốn em chuyển nhân viên vận đơn kiểm tra ngay không ạ?"
                )
            elif queried_oid:
                ord_reply = (
                    f"Dạ hiện em chưa tra được hành trình trực tiếp của mã đơn {queried_oid} trên hệ thống ạ. "
                    "Anh/chị có đồng ý để em chuyển nhân viên vận đơn kiểm tra và báo lại ngay không ạ?"
                )
            else:
                ord_reply = (
                    "Dạ để kiểm tra tiến độ đơn hàng đã đặt, anh/chị cho em xin mã đơn hàng hoặc đồng ý để em chuyển nhân viên vận đơn kiểm tra trực tiếp cho mình ạ?"
                )
            ctx["pending_handoff_reason"] = f"Kiểm tra trạng thái đơn hàng: {queried_oid or message}"
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": ord_reply,
                "business_state": "CONSULT_SUGGEST_HANDOFF",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 3C. Kiểm tra yêu cầu ngoài phạm vi / B2B / dịch vụ chưa có trước khi nhận diện đặt đơn lẻ
        if is_out_of_scope_policy_query(message, catalog.policies):
            ctx["pending_handoff_reason"] = message
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": _build_out_of_scope_polite_reply(message, catalog),
                "business_state": "CONSULT_SUGGEST_HANDOFF",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        # 3D. Kiểm tra câu hỏi hoặc yêu cầu đặt số lượng lẻ / tách nửa hộp ("nửa hộp rong nho", "0.5 hộp", "1/2 lốc", "1 hộp rưỡi")
        if detect_fractional_or_split_request(message):
            is_order_attempt = bool(
                active_draft is not None
                or _has_order_verb_signal(message, norm_msg, has_active_draft=False)
            )
            act_codes = list(ctx.get("active_product_codes") or last_codes or [])
            frac = build_fractional_pack_reply(
                message,
                catalog,
                active_codes=act_codes,
                is_order_intent=is_order_attempt,
            )
            switched = bool(frac["line_id"] and frac["line_id"] != ctx.get("active_product_line"))
            ctx["known_needs"] = sanitize_known_needs_for_products(
                ctx.get("known_needs"), frac["products"], switched_line=switched
            )
            if frac["codes"]:
                ctx["active_product_codes"] = list(frac["codes"][:4])
                ctx["last_product_codes"] = list(frac["codes"])
                ctx["active_product_line"] = frac["line_id"]
            await self._save_ctx(session_id, ctx)
            return {
                "status": "ok",
                "reply": frac["reply"],
                "business_state": "DRAFT_COLLECTING" if active_draft else "CONSULTING",
                "reference_id": active_draft.get("order_id") if active_draft else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": frac["images"],
                "integration_mode": "local_mvp_engine",
            }

        # 4. Nhận diện luồng Đặt hàng / Bổ sung thông tin Đơn nháp
        if has_ambiguous_order_quantity(message):
            return {
                "status": "ok",
                "reply": (
                    "Dạ để em ghi nhận đúng đơn nháp, anh/chị cho em biết số lượng cụ thể (ví dụ 1, 2 hoặc 6 hộp/hũ) mình muốn đặt ạ?"
                ),
                "business_state": "DRAFT_COLLECTING" if active_draft else "CONSULT_CLARIFY",
                "reference_id": active_draft.get("order_id") if active_draft else None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        valid_phone, invalid_phone = _extract_phone_candidate(message)
        extracted_name = _extract_customer_name(message)
        extracted_addr = _extract_shipping_address(message)
        extracted_items, item_err = _extract_item_requests(
            message=message,
            catalog=catalog,
            last_codes=last_codes,
            has_active_draft=active_draft is not None,
        )

        is_confirm_phrase_in_chat = any(
            p in norm_msg for p in ("xac nhan dat hang", "chot don luon", "ok chot don")
        )
        if is_confirm_phrase_in_chat and active_draft and active_draft["status"] == "READY_TO_CONFIRM" and not (
            extracted_items or valid_phone or invalid_phone or extracted_name or extracted_addr
        ):
            # Nhánh chat KHÔNG ĐƯỢC GHI ORDERS — nhắc khách bấm nút Xác nhận đặt hàng chính thức
            return {
                "status": "ok",
                "reply": (
                    "Dạ bản tóm tắt đơn nháp của anh/chị đã sẵn sàng bên dưới ạ. "
                    "Để đảm bảo an toàn và chốt đơn chính thức, anh/chị vui lòng bấm nút 'Xác nhận đặt hàng' màu xanh ngay trên thẻ đơn nháp giúp em nhé ạ!"
                ),
                "business_state": "DRAFT_READY",
                "reference_id": active_draft.get("order_id"),
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": active_draft,
                "integration_mode": "local_mvp_engine",
            }

        has_order_signal = bool(
            item_err
            or extracted_items
            or _has_order_verb_signal(message, norm_msg, has_active_draft=active_draft is not None)
            or (
                active_draft is not None
                and active_draft["status"] in ("COLLECTING", "READY_TO_CONFIRM")
                and (valid_phone or invalid_phone or extracted_name or extracted_addr)
            )
        )

        if has_order_signal:
            replace_existing = any(
                p in norm_msg for p in ("doi sang", "thay bang", "chuyen sang", "khong lay nua")
            )
            ask_freeship = any(
                p in normalize_messenger_slang(message) for p in ("freeship", "mien phi van chuyen", "phi ship")
            )
            return await self._update_order_draft_from_chat(
                session_id=session_id,
                catalog=catalog,
                existing_draft=active_draft,
                extracted_items=extracted_items,
                item_error=item_err,
                extracted_name=extracted_name,
                valid_phone=valid_phone,
                invalid_phone=invalid_phone,
                extracted_addr=extracted_addr,
                replace_items=replace_existing,
                ask_freeship=ask_freeship,
            )

        # 5. Luồng Tra cứu & Tư vấn Sản phẩm / Chính sách
        consult_res = self._compose_consultation_response(
            session_id=session_id,
            message=message,
            catalog=catalog,
            active_draft=active_draft,
        )
        await self._save_ctx(session_id, self._get_ctx(session_id))
        return consult_res

    async def _update_order_draft_from_chat(
        self,
        *,
        session_id: str,
        catalog: CatalogStore,
        existing_draft: dict[str, Any] | None,
        extracted_items: list[tuple[dict[str, Any], int]],
        item_error: str | None,
        extracted_name: str | None,
        valid_phone: str | None,
        invalid_phone: str | None,
        extracted_addr: str | None,
        replace_items: bool = False,
        ask_freeship: bool = False,
    ) -> dict[str, Any]:
        # Gộp thông tin khách đã cung cấp ở các lượt trước với lượt mới
        customer_name = extracted_name or (existing_draft.get("customer_name") if existing_draft else None)
        customer_phone = valid_phone or (existing_draft.get("customer_phone") if existing_draft else None)
        shipping_address = extracted_addr or (existing_draft.get("shipping_address") if existing_draft else None)

        # Gộp danh sách sản phẩm và tính đơn giá / thành tiền bằng số nguyên từ bảng Products
        items_by_code: dict[str, dict[str, Any]] = {}
        if existing_draft and not (replace_items and extracted_items):
            for old_it in existing_draft.get("items", []):
                prod = catalog.get_by_code(old_it["product_code"])
                unit_price = prod["price_vnd"] if prod else int(old_it["unit_price_vnd"])
                qty = int(old_it["qty"])
                items_by_code[old_it["product_code"]] = {
                    "product_code": old_it["product_code"],
                    "product_name": prod["product_name"] if prod else old_it["product_name"],
                    "qty": qty,
                    "unit_price_vnd": unit_price,
                    "line_total_vnd": unit_price * qty,
                    "image_url": prod["image_url"] if prod else old_it.get("image_url"),
                }

        for prod, qty in extracted_items:
            code = prod["product_code"]
            unit_price = int(prod["price_vnd"])
            items_by_code[code] = {
                "product_code": code,
                "product_name": prod["product_name"],
                "qty": int(qty),
                "unit_price_vnd": unit_price,
                "line_total_vnd": unit_price * int(qty),
                "image_url": prod.get("image_url"),
            }

        merged_items = list(items_by_code.values())
        subtotal_vnd = sum(it["line_total_vnd"] for it in merged_items)
        shipping_fee_vnd, shipping_fee_note = compute_shipping_policy(subtotal_vnd, shipping_address)
        total_vnd = subtotal_vnd + (shipping_fee_vnd or 0)

        # Kiểm tra các trường còn thiếu hoặc bị lỗi
        warnings: list[str] = []
        if item_error:
            warnings.append(item_error)
        if invalid_phone and not valid_phone:
            # Nếu khách nhập lại SĐT mới nhưng sai định dạng, không cho phép dùng SĐT sai
            customer_phone = existing_draft.get("customer_phone") if (existing_draft and not invalid_phone) else None
            warnings.append(
                f"Số điện thoại '{invalid_phone}' chưa hợp lệ (cần đúng 10 chữ số và bắt đầu bằng số 0, ví dụ 0901234567)."
            )

        missing_fields: list[str] = []
        if not merged_items:
            missing_fields.append("sản phẩm và số lượng cần mua")
        if not customer_name:
            missing_fields.append("họ tên người nhận")
        if not customer_phone or not VALID_PHONE_RE.fullmatch(customer_phone):
            missing_fields.append("số điện thoại 10 chữ số")
        if not shipping_address:
            missing_fields.append("địa chỉ nhận hàng chi tiết")

        is_ready = len(missing_fields) == 0 and len(warnings) == 0

        if not existing_draft and not merged_items and item_error:
            return {
                "status": "ok",
                "reply": item_error,
                "business_state": "CONSULTING",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": None,
                "images": [],
                "integration_mode": "local_mvp_engine",
            }

        saved_draft = await self.storage.save_or_update_draft(
            session_id=session_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            shipping_address=shipping_address,
            items=merged_items,
            subtotal_vnd=subtotal_vnd,
            shipping_fee_vnd=shipping_fee_vnd,
            shipping_fee_note=shipping_fee_note,
            total_vnd=total_vnd,
            is_ready=is_ready,
        )

        if merged_items:
            ctx = await self._load_ctx(session_id, catalog)
            codes = [it["product_code"] for it in merged_items]
            ctx["active_product_codes"] = codes[:3]
            ctx["last_product_codes"] = codes[:3]
            ctx["active_product_line"] = infer_product_line_for_code(codes[0])
            await self._save_ctx(session_id, ctx)

        reply_parts: list[str] = []
        if warnings:
            reply_parts.extend(warnings)

        honoree = f" cho anh/chị {customer_name}" if customer_name else ""
        items_brief = ", ".join(f"{it['product_name']} x{it['qty']}" for it in merged_items)
        summary_txt = f"Dạ em đã ghi nhận{honoree}: {items_brief}" if items_brief else f"Dạ em đã lưu thông tin{honoree}"
        freeship_note = ""
        if ask_freeship and merged_items:
            if subtotal_vnd >= 300_000:
                freeship_note = f"\nVề phí giao hàng: đơn tạm tính {format_vnd(subtotal_vnd)} đã đạt từ 300.000đ nên được miễn phí giao nội thành bán kính 5km ạ."
            else:
                remain = 300_000 - subtotal_vnd
                freeship_note = (
                    f"\nVề phí giao hàng: đơn tạm tính hiện là {format_vnd(subtotal_vnd)}, chưa đạt mốc 300.000đ để miễn phí giao nội thành bán kính 5km "
                    f"(chọn thêm từ {format_vnd(remain)} sẽ được freeship nội thành ạ)."
                )
        if is_ready:
            reply_parts.append(
                f"{summary_txt} (tạm tính: {format_vnd(subtotal_vnd)}).{freeship_note}\n"
                "Anh/chị vui lòng kiểm tra lại đơn nháp hiển thị trên giao diện và bấm nút 'Xác nhận đặt hàng' để hoàn tất ạ."
            )
            b_state = "DRAFT_READY"
        elif not merged_items and warnings:
            b_state = "CONSULTING"
        else:
            next_missing = missing_fields[0]
            reply_parts.append(
                f"{summary_txt}.{freeship_note}\nAnh/chị cho em xin {next_missing} ạ." if freeship_note else f"{summary_txt}. Anh/chị cho em xin {next_missing} ạ."
            )
            b_state = "DRAFT_COLLECTING"

        draft_images: list[dict[str, str]] = []
        for it in merged_items[:4]:
            p_obj = catalog.get_by_code(it["product_code"])
            if p_obj:
                draft_images.extend(build_product_gallery_items(p_obj, max_images=1))

        return {
            "status": "ok",
            "reply": "\n".join(reply_parts),
            "business_state": b_state,
            "reference_id": saved_draft.get("order_id"),
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": saved_draft,
            "images": draft_images,
            "integration_mode": "local_mvp_engine",
        }

    async def _handle_confirm_order(
        self,
        *,
        session_id: str,
        draft_id: str,
        expected_version: int,
    ) -> dict[str, Any]:
        lock_result, draft = await self.storage.begin_confirm_draft(
            session_id=session_id,
            draft_id=draft_id,
            expected_version=expected_version,
        )

        if lock_result == "NOT_FOUND":
            raise UpstreamServiceError(
                status_code=404,
                error_code="DRAFT_NOT_FOUND",
                message="Không tìm thấy đơn hàng nháp cần xác nhận.",
            )
        if lock_result == "FORBIDDEN":
            raise UpstreamServiceError(
                status_code=403,
                error_code="DRAFT_FORBIDDEN",
                message="Anh/chị không có quyền xác nhận đơn nháp của phiên làm việc khác.",
            )
        if lock_result == "ALREADY_CONFIRMED" and draft is not None:
            return {
                "status": "ok",
                "reply": (
                    f"Dạ đơn hàng của anh/chị đã được xác nhận thành công trước đó với mã đơn {draft['order_id']} rồi ạ "
                    "(hệ thống tự động chống tạo trùng đơn)."
                ),
                "business_state": "ORDER_CONFIRMED",
                "reference_id": draft["order_id"],
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft,
                "integration_mode": "local_mvp_engine",
            }
        if lock_result == "CONCURRENT_BUSY":
            raise UpstreamServiceError(
                status_code=409,
                error_code="CONCURRENT_CONFIRM",
                message="Đơn hàng đang được hệ thống xử lý xác nhận, anh/chị vui lòng đợi trong giây lát ạ.",
            )
        if lock_result == "INCOMPLETE":
            raise UpstreamServiceError(
                status_code=422,
                error_code="DRAFT_INCOMPLETE",
                message="Đơn nháp chưa đủ thông tin hợp lệ (họ tên, SĐT 10 chữ số, địa chỉ, sản phẩm), chưa thể xác nhận.",
            )
        if lock_result == "VERSION_MISMATCH" and draft is not None:
            return {
                "status": "ok",
                "reply": (
                    "Dạ thông tin hoặc giá của đơn nháp vừa được cập nhật sang phiên bản mới. "
                    "Anh/chị vui lòng kiểm tra lại bản tóm tắt mới nhất bên dưới rồi bấm 'Xác nhận đặt hàng' giúp em nhé ạ!"
                ),
                "business_state": "PRICE_CHANGED",
                "reference_id": None,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": draft,
                "integration_mode": "local_mvp_engine",
            }
        if lock_result != "LOCKED_FOR_CONFIRM" or draft is None:
            raise UpstreamServiceError(
                status_code=409,
                error_code="INVALID_DRAFT_STATE",
                message="Trạng thái đơn nháp hiện tại không thể xác nhận.",
            )

        # Từ điểm này, đơn nháp đang ở trạng thái khóa nguyên tử CONFIRMING
        try:
            if self.confirm_artificial_delay_seconds > 0:
                await asyncio.sleep(self.confirm_artificial_delay_seconds)

            # Kiểm tra lại dữ liệu bắt buộc
            phone = str(draft.get("customer_phone") or "")
            if (
                not draft.get("customer_name")
                or not VALID_PHONE_RE.fullmatch(phone)
                or not draft.get("shipping_address")
                or not draft.get("items")
            ):
                await self.storage.finalize_confirm_draft(draft_id, "COLLECTING")
                raise UpstreamServiceError(
                    status_code=422,
                    error_code="DRAFT_INVALID_DATA",
                    message="Dữ liệu đơn nháp không hợp lệ khi kiểm tra chốt đơn.",
                )

            # 1. Đọc giá hiện hành và tồn kho từ bảng Products
            try:
                catalog = self.sheets_store.load_catalog()
            except SheetsServiceUnavailableError as exc:
                await self.storage.finalize_confirm_draft(draft_id, "READY_TO_CONFIRM")
                raise UpstreamServiceError(
                    status_code=503,
                    error_code="SHEETS_UNAVAILABLE",
                    message="Dạ chưa kiểm tra được giá sản phẩm hiện hành trên Google Sheets. Anh/chị vui lòng bấm xác nhận lại sau giây lát ạ.",
                ) from exc

            price_changes: list[str] = []
            recalculated_items: list[dict[str, Any]] = []
            for it in draft["items"]:
                code = it["product_code"]
                qty = int(it["qty"])
                if qty <= 0:
                    await self.storage.finalize_confirm_draft(draft_id, "COLLECTING")
                    raise UpstreamServiceError(
                        status_code=422,
                        error_code="INVALID_QTY",
                        message="Số lượng sản phẩm phải là số nguyên dương.",
                    )
                live_prod = catalog.get_by_code(code)
                if not live_prod or not live_prod["in_stock"]:
                    updated = await self.storage.finalize_confirm_draft(
                        draft_id, "COLLECTING", bump_version=True
                    )
                    alt_hint = _format_out_of_stock_alternatives(catalog, live_prod, limit=1) if live_prod else ""
                    prod_label = live_prod["product_name"] if live_prod else "anh/chị đã chọn"
                    return {
                        "status": "ok",
                        "reply": f"Dạ rất tiếc sản phẩm {prod_label} vừa tạm hết hàng trước khi chốt đơn. Anh/chị vui lòng chọn mặt hàng khác giúp em nhé ạ.{alt_hint}",
                        "business_state": "DRAFT_COLLECTING",
                        "reference_id": None,
                        "session_id": session_id,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": updated,
                        "integration_mode": "local_mvp_engine",
                    }

                old_price = int(it["unit_price_vnd"])
                curr_price = int(live_prod["price_vnd"])
                if curr_price != old_price:
                    price_changes.append(
                        f"{live_prod['product_name']}: {format_vnd(old_price)} → {format_vnd(curr_price)}"
                    )
                recalculated_items.append(
                    {
                        "product_code": code,
                        "product_name": live_prod["product_name"],
                        "qty": qty,
                        "unit_price_vnd": curr_price,
                        "line_total_vnd": curr_price * qty,
                        "image_url": live_prod.get("image_url"),
                    }
                )

            # Nếu giá thay đổi trước thời điểm xác nhận -> cập nhật tóm tắt (version + 1) và yêu cầu xác nhận lại
            if price_changes:
                new_subtotal = sum(x["line_total_vnd"] for x in recalculated_items)
                ship_fee, ship_note = compute_shipping_policy(new_subtotal, draft.get("shipping_address"))
                new_total = new_subtotal + (ship_fee or 0)
                repriced_draft = await self.storage.finalize_confirm_draft(
                    draft_id,
                    "READY_TO_CONFIRM",
                    updated_items=recalculated_items,
                    subtotal_vnd=new_subtotal,
                    shipping_fee_vnd=ship_fee,
                    shipping_fee_note=ship_note,
                    total_vnd=new_total,
                    bump_version=True,
                )
                diff_text = "; ".join(price_changes)
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ đơn giá sản phẩm trên hệ thống vừa thay đổi ({diff_text}). "
                        f"Em đã cập nhật lại tổng tiền hàng mới là {format_vnd(new_total)} trên thẻ đơn nháp (phiên bản v{repriced_draft['version']}). "
                        "Anh/chị kiểm tra và bấm 'Xác nhận đặt hàng' lại giúp em nhé ạ!"
                    ),
                    "business_state": "PRICE_CHANGED",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": repriced_draft,
                    "integration_mode": "local_mvp_engine",
                }

            # 2. Đối chiếu theo order_id ổn định trên tab Orders trước khi ghi (chống ghi trùng sau timeout)
            order_id = str(draft["order_id"])
            try:
                existing_order = self.sheets_store.find_order_by_id(order_id)
            except SheetsServiceUnavailableError as exc:
                await self.storage.finalize_confirm_draft(draft_id, "PENDING_VERIFY")
                raise UpstreamServiceError(
                    status_code=503,
                    error_code="SHEETS_UNAVAILABLE",
                    message="Dạ tạm thời chưa đối chiếu được bảng Orders trên Google Sheets. Anh/chị có thể bấm kiểm tra lại mà không lo tạo đơn trùng ạ.",
                ) from exc

            if existing_order is not None:
                confirmed_draft = await self.storage.finalize_confirm_draft(draft_id, "CONFIRMED")
                return {
                    "status": "ok",
                    "reply": (
                        f"Dạ đơn hàng của anh/chị đã được đối chiếu và xác nhận thành công ạ:\n"
                        f"- Mã đơn hàng: {order_id}\n"
                        f"- Tổng tiền hàng: {format_vnd(confirmed_draft['total_vnd'])}\n"
                        "Nhân viên Siêu thị DT sẽ liên hệ xác nhận giao hàng cho anh/chị ạ."
                    ),
                    "business_state": "ORDER_CONFIRMED",
                    "reference_id": order_id,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": confirmed_draft,
                    "integration_mode": "local_mvp_engine",
                }

            # 3. Ghi bản ghi mới vào tab Orders và xác minh
            items_summary = "; ".join(
                f"{it['product_code']} - {it['product_name']} x {it['qty']} ({it['unit_price_vnd']})"
                for it in recalculated_items
            )
            order_row = {
                "order_id": order_id,
                "created_at": now_iso_vn(),
                "session_id": session_id,
                "draft_id": draft_id,
                "customer_name": draft["customer_name"],
                "customer_phone": str(draft["customer_phone"]),
                "shipping_address": draft["shipping_address"],
                "items_summary": items_summary,
                "items_json": json.dumps(recalculated_items, ensure_ascii=False),
                "subtotal_vnd": draft["subtotal_vnd"],
                "shipping_fee_vnd": (
                    draft["shipping_fee_vnd"]
                    if draft["shipping_fee_vnd"] is not None
                    else "CAN_XAC_NHAN"
                ),
                "total_vnd": draft["total_vnd"],
                "order_status": "NEW",
            }

            try:
                self.sheets_store.append_order_verified(order_row)
            except SheetsWriteUncertainTimeoutError:
                # Khi thao tác ghi bị timeout / chưa rõ kết quả -> đặt PENDING_VERIFY, KHÔNG trả mã đơn thành công vội
                pending_draft = await self.storage.finalize_confirm_draft(draft_id, "PENDING_VERIFY")
                return {
                    "status": "ok",
                    "reply": (
                        "Dạ kết nối ghi nhận đơn hàng sang bảng Orders bị quá thời gian chờ nên kết quả đang được kiểm tra. "
                        "Anh/chị vui lòng bấm nút 'Kiểm tra lại trạng thái đơn' bên dưới để hệ thống đối chiếu mã đơn mà không tạo đơn mới nhé ạ!"
                    ),
                    "business_state": "ORDER_PENDING_VERIFY",
                    "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": pending_draft,
                    "integration_mode": "local_mvp_engine",
                }
            except SheetsServiceUnavailableError as exc:
                await self.storage.finalize_confirm_draft(draft_id, "READY_TO_CONFIRM")
                raise UpstreamServiceError(
                    status_code=503,
                    error_code="SHEETS_WRITE_ERROR",
                    message="Dạ dịch vụ Google Sheets tạm thời gặp lỗi nên chưa lưu được đơn. Anh/chị vui lòng thử xác nhận lại sau giây lát ạ.",
                ) from exc

            confirmed_draft = await self.storage.finalize_confirm_draft(draft_id, "CONFIRMED")
            return {
                "status": "ok",
                "reply": (
                    f"Dạ Siêu thị DT cảm ơn anh/chị {confirmed_draft['customer_name']} và xác nhận đơn hàng đã được ghi nhận:\n"
                    f"- Mã đơn hàng: {order_id}\n"
                    f"- Người nhận: {confirmed_draft['customer_name']} ({confirmed_draft['customer_phone']}) – {confirmed_draft['shipping_address']}\n"
                    f"- Tổng tiền hàng: {format_vnd(confirmed_draft['total_vnd'])} ({confirmed_draft['shipping_fee_note']})\n"
                    "- Giao nhận: Dự kiến giao 2–4 giờ (nội thành Nha Trang) hoặc 2–4 ngày làm việc (toàn quốc), hỗ trợ mở hộp đồng kiểm trước khi thanh toán ạ."
                ),
                "business_state": "ORDER_CONFIRMED",
                "reference_id": order_id,
                "session_id": session_id,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": confirmed_draft,
                "integration_mode": "local_mvp_engine",
            }
        except Exception:
            # Bảo hiểm: nếu bất kỳ ngoại lệ không lường trước nào xảy ra khi đang giữ khóa CONFIRMING, mở khóa về READY_TO_CONFIRM
            current = await self.storage.get_active_draft(session_id)
            if current and current.get("draft_id") == draft_id and current.get("status") == "CONFIRMING":
                await self.storage.finalize_confirm_draft(draft_id, "READY_TO_CONFIRM")
            raise

    def _compose_consultation_response(
        self,
        *,
        session_id: str,
        message: str,
        catalog: CatalogStore,
        active_draft: dict[str, Any] | None,
    ) -> dict[str, Any]:
        ctx = self._get_ctx(session_id)
        active_codes = list(ctx.get("active_product_codes") or ctx.get("last_product_codes") or [])
        last_codes = list(ctx.get("last_product_codes") or active_codes)
        norm_msg = normalize_vn(message)
        slang_norm_msg = normalize_messenger_slang(message)
        known_needs = extract_needs_from_message(message, ctx.get("known_needs"))
        ctx["known_needs"] = known_needs
        turn_needs = extract_needs_from_message(message, None)

        explicit_codes = catalog.extract_explicit_codes(message)
        prod_search = catalog.search_products(message, last_session_codes=last_codes, limit=3)
        matched_products = prod_search["matched"]
        exact_named_prod = None if explicit_codes else catalog.match_single_product_by_name(message)
        if exact_named_prod is not None:
            matched_products = [exact_named_prod]
        max_budget = prod_search["max_budget"]
        min_budget = prod_search["min_budget"]
        pol_scored = catalog.search_policies_scored(message, limit=2)
        matched_policies = [p for _, _, p in pol_scored]
        top_pol_direct = pol_scored[0][1] if pol_scored else 0
        req_attrs = detect_requested_attributes(message)

        has_product_exploration_intent = any(
            k in norm_msg
            for k in (
                "tu van san pham",
                "tim hieu",
                "san pham",
                "co nhung loai nao",
                "co may loai",
                "cac loai",
                "goi y",
                "gia bao nhieu",
                "gia sao",
                "mua loai nao",
                "cho minh xem",
                "cho xem",
            )
        )

        # Nếu câu hỏi khớp trực tiếp mạnh (>= 34 điểm) với một mục FAQ chuyên sâu (so sánh, liều dùng, bảo quản, đổi trả, máy bay, tham quan...)
        # thì ưu tiên trả lời thẳng bằng FAQ đó (trừ khi khách hỏi cụ thể 1 mã/tên sản phẩm duy nhất hoặc hỏi mua kết hợp giá sản phẩm + giao hàng).
        mentions_product_anchor = bool(
            re.search(
                r"\b(yen|rong nho|thach|baby joy|hop qua|dtnest|khanest|che yen|sua yen)\b",
                slang_norm_msg,
            )
        )
        is_strong_specific_faq = bool(
            matched_policies
            and top_pol_direct >= 34
            and matched_policies[0].get("topic") not in ("greeting_intro", "price_overview")
            and exact_named_prod is None
            and not explicit_codes
            and max_budget is None
            and min_budget is None
            and not prod_search.get("resolved_from_memory")
            and not (
                mentions_product_anchor
                and "price" in req_attrs
                and matched_policies[0].get("topic") in ("shipping", "shipping_fee")
            )
        )

        is_pure_policy_or_factory_question = bool(
            is_strong_specific_faq
            or (
                matched_policies
                and max_budget is None
                and min_budget is None
                and not prod_search.get("resolved_from_memory")
                and not (matched_products and req_attrs)
                and not (matched_products and has_product_exploration_intent)
                and not explicit_codes
                and not active_codes
            )
        )

        showcase = (
            None
            if prod_search.get("resolved_from_memory")
            else match_product_line_showcase(catalog, message, known_needs=known_needs)
        )
        explicit_switch = bool(explicit_codes or exact_named_prod is not None or showcase is not None)
        has_rejection = bool(
            re.search(
                r"\b(?:khong thich|khong chon|doi loai|san pham khac|loai khac|mon khac|dong khac|xem loai khac|bo qua loai nay)\b",
                norm_msg,
            )
        )

        for_elderly = bool(re.search(r"\b(?:ong ba|cha me|bo me|lon tuoi|nguoi gia|cao tuoi)\b", norm_msg))
        for_kids = bool(re.search(r"\b(?:cho be|tre em|tre nho|be nha minh|con minh)\b", norm_msg))
        for_recovery = bool(re.search(r"\b(?:tham benh|tham nguoi om|nguoi om|moi om day|phau thuat)\b", norm_msg))
        wants_gift = bool(re.search(r"\b(?:hop qua|qua bieu|bieu tang|di bieu|bieu sep|doi tac)\b", norm_msg))
        wants_daily = bool(re.search(r"\b(?:hang ngay|gia dinh|ca nha|tai nha|tiet kiem|dung thu|ban than)\b", norm_msg))

        prev_line_codes: list[str] = list(ctx.get("last_product_line_codes") or [])
        elderly_note = ""
        dietary_switch_note = ""

        # Xử lý khóa mạch active_product & đối tượng đặc thù (R2)
        is_dietary_switch = bool(
            active_codes
            and turn_needs.get("dietary") == "khong_duong"
            and any(c not in ("DT-YKD70", "DT-YKD70HQ") for c in active_codes)
        )
        if active_codes and (not explicit_switch or is_dietary_switch) and not prod_search.get("resolved_from_memory"):
            active_prods = [p for c in active_codes if (p := catalog.get_by_code(c))]
            line_prods = [p for c in prev_line_codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]

            if for_kids and not explicit_switch:
                kids_in_line = [p for p in line_prods if p.get("category") == "Sản phẩm Trẻ em"]
                if kids_in_line:
                    matched_products = kids_in_line[:3]
                else:
                    kids_dedicated = [
                        p
                        for c in ("KN-YKT70", "KN-YKC70", "DT-YK70")
                        if (p := catalog.get_by_code(c)) and p.get("in_stock")
                    ]
                    if kids_dedicated:
                        matched_products = kids_dedicated
                is_pure_policy_or_factory_question = False
            elif is_dietary_switch:
                sugar_free_pair = [
                    p
                    for c in ("DT-YKD70", "DT-YKD70HQ")
                    if (p := catalog.get_by_code(c)) and p.get("in_stock")
                ]
                if sugar_free_pair:
                    dietary_switch_note = (
                        "Dạ dòng sản phẩm vừa xem có chứa đường phèn, chưa phù hợp với người kiêng ngọt; "
                        "em chuyển sang dòng Yến chưng không đường Isomalt phù hợp hơn ạ:"
                    )
                    matched_products = sugar_free_pair
                    showcase = None
                    is_pure_policy_or_factory_question = False
            elif for_elderly:
                kept: list[dict[str, Any]] = []
                if line_prods:
                    for p in line_prods:
                        if ("hop qua" in normalize_vn(p["unit"]) or "loc" in normalize_vn(p["unit"])) and len(kept) < 1:
                            kept.append(p)
                if not kept and active_prods:
                    kept = [p for p in active_prods if p.get("in_stock")][:1] or active_prods[:1]
                sugar_free = catalog.get_by_code("DT-YKD70HQ" if wants_gift else "DT-YKD70")
                if sugar_free and sugar_free.get("in_stock") and all(x["product_code"] != sugar_free["product_code"] for x in kept):
                    kept.append(sugar_free)
                    elderly_note = (
                        "Gợi ý thêm DTNest - Yến chưng không đường (dùng đường ăn kiêng Isomalt, thanh nhẹ cho ông bà)."
                    )
                if kept:
                    matched_products = kept[:3]
                    is_pure_policy_or_factory_question = False
            elif not has_rejection and max_budget is None and min_budget is None and not is_strong_specific_faq:
                if line_prods and (for_recovery or wants_gift or wants_daily):
                    if for_recovery:
                        narrowed = [
                            p for p in line_prods
                            if "hop qua" in normalize_vn(p["unit"]) or p["product_code"].endswith("HQ")
                        ][:2]
                        dt_recov = catalog.get_by_code("DT-YDT70HQ")
                        if dt_recov and dt_recov.get("in_stock") and all(x["product_code"] != dt_recov["product_code"] for x in narrowed):
                            narrowed.append(dt_recov)
                    elif wants_gift:
                        narrowed = [
                            p for p in line_prods
                            if "hop qua" in normalize_vn(p["unit"]) or "hop qua" in p["_norm_name"] or p["product_code"].endswith("HQ")
                        ]
                    else:
                        narrowed = [
                            p for p in line_prods
                            if not ("hop qua" in normalize_vn(p["unit"]) or p["product_code"].endswith("HQ"))
                        ]
                    if narrowed:
                        matched_products = narrowed[:3]
                        is_pure_policy_or_factory_question = False
                elif active_prods and not has_rejection and (
                    req_attrs or wants_gift or wants_daily or not matched_products
                ) and not is_pure_policy_or_factory_question:
                    # Khóa chặt vào active_product khi khách hỏi nối tiếp (dùng hằng ngày, biếu tặng, giá, cách dùng, còn hàng...)
                    matched_products = active_prods[:1] if len(active_prods) == 1 else active_prods[:3]
                    is_pure_policy_or_factory_question = False

        if has_rejection and not explicit_switch:
            active_set = {str(c).strip().upper() for c in active_codes}
            matched_products = [
                p for p in matched_products if p["product_code"] not in active_set and p.get("in_stock")
            ]
            if not matched_products:
                if known_needs.get("dietary") == "khong_duong":
                    matched_products = [
                        p
                        for c in ("DT-YKD70", "DT-YKD70HQ")
                        if c not in active_set and (p := catalog.get_by_code(c)) and p.get("in_stock")
                    ]
                if not matched_products:
                    cur_line = ctx.get("active_product_line")
                    diverse_pool = ("DT-YDP70", "DT-YTV70", "DT-YKD70", "CYRN", "DT-RT100", "KN-YDP70")
                    picked: list[dict[str, Any]] = []
                    for c in diverse_pool:
                        if c in active_set:
                            continue
                        if cur_line and infer_product_line_for_code(c) == cur_line:
                            continue
                        p = catalog.get_by_code(c)
                        if p and p.get("in_stock"):
                            picked.append(p)
                        if len(picked) >= 3:
                            break
                    if len(picked) < 3:
                        seen_pick = {x["product_code"] for x in picked}
                        for p in catalog.products:
                            if p.get("in_stock") and p["product_code"] not in active_set and p["product_code"] not in seen_pick:
                                picked.append(p)
                                seen_pick.add(p["product_code"])
                                if len(picked) >= 3:
                                    break
                    matched_products = picked
            if len(matched_products) > 1:
                ctx["active_product_line"] = None
                ctx["last_product_line_codes"] = []
            showcase = None
            is_pure_policy_or_factory_question = False

        is_raw_dry_nest_query = bool(
            re.search(
                r"\b(?:to yen tho|yen tho nguyen to|chua nhat long|yen tinh che kho|yen kho 100g|ban yen kho)\b",
                norm_msg,
            )
        )

        response_images: list[dict[str, str]] = []
        b_state = "CONSULTING"
        if is_out_of_scope_policy_query(message, catalog.policies):
            ctx["pending_handoff_reason"] = message
            reply = _build_out_of_scope_polite_reply(message, catalog)
            b_state = "CONSULT_SUGGEST_HANDOFF"
        elif is_raw_dry_nest_query:
            yt800 = catalog.get_by_code("DT-YT800")
            alt_line = (
                f" Em gợi ý 1 sản phẩm thay thế sát nhu cầu nhất đang có sẵn là {yt800['product_name']} "
                f"({format_vnd(yt800['price_vnd'])}/{yt800['unit']})."
                if yt800 and yt800.get("in_stock")
                else ""
            )
            reply = (
                "Dạ hiện Siêu thị DT chưa kinh doanh (chưa niêm yết) tổ yến thô nguyên tổ hay yến tinh chế khô 100g ạ."
                f"{alt_line} {R4_VERBATIM_MISSING_SENTENCE}. "
                "Anh/chị có đồng ý để em chuyển Phòng Kinh doanh kiểm tra thêm không ạ?"
            )
            if yt800:
                response_images = build_product_gallery_items(yt800, max_images=2)
            ctx["pending_handoff_reason"] = message
            b_state = "CONSULT_SUGGEST_HANDOFF"
        elif showcase is not None:
            sc_prods = [p for c in showcase["codes"] if (p := catalog.get_by_code(c))]
            switched = bool(showcase["line_id"] != ctx.get("active_product_line"))
            known_needs = sanitize_known_needs_for_products(known_needs, sc_prods, switched_line=switched)
            ctx["known_needs"] = known_needs
            ctx["active_product_codes"] = list(showcase["codes"][:4])
            ctx["last_product_codes"] = list(showcase["codes"])
            ctx["last_product_line_codes"] = list(showcase["codes"])
            ctx["active_product_line"] = showcase["line_id"]
            response_images = list(showcase["images"])
            reply = showcase["reply"]
        elif matched_policies and (not matched_products or is_pure_policy_or_factory_question):
            rong_nho_codes = {"DT-RT100", "DT-RH100", "DT-RH240", "KS-RN100"}
            if (
                matched_policies[0].get("policy_id") == "POL_CTX_RONGNHO_STORAGE"
                and "rong nho" not in norm_msg
                and active_codes
                and not any(c in rong_nho_codes for c in active_codes)
                and (non_rn_prod := catalog.get_by_code(active_codes[0]))
            ):
                reply = (
                    f"Hiện sản phẩm {non_rn_prod['product_name']} chưa có thông tin hướng dẫn bảo quản ngăn đá ạ. "
                    f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có muốn em chuyển nhân viên hỗ trợ thêm không ạ?"
                )
                response_images = build_product_gallery_items(non_rn_prod, max_images=2)
                ctx["pending_handoff_reason"] = f"Kiểm tra bảo quản ngăn đá của {non_rn_prod['product_name']}"
                b_state = "CONSULT_SUGGEST_HANDOFF"
            else:
                reply = format_policy_reply(matched_policies)
                response_images = build_policy_gallery_items(matched_policies, max_images=6)
                norm_pol_reply = normalize_vn(reply)
                is_missing_pol = any(p.get("policy_id") in MISSING_DATA_POLICY_IDS for p in matched_policies)
                if is_missing_pol or any(
                    k in norm_pol_reply for k in ("bo phan kho ky thuat", "chuyen nhan vien", "chuyen phong kinh doanh", "nho nhan vien")
                ):
                    ctx["pending_handoff_reason"] = message
                    b_state = "CONSULT_SUGGEST_HANDOFF"
        elif matched_products:
            new_line = infer_product_line_for_code(matched_products[0]["product_code"])
            switched = bool(explicit_switch and new_line and new_line != ctx.get("active_product_line"))
            known_needs = sanitize_known_needs_for_products(known_needs, matched_products[:3], switched_line=switched)
            ctx["known_needs"] = known_needs
            ctx["active_product_codes"] = [p["product_code"] for p in matched_products[:3]]
            ctx["last_product_codes"] = [p["product_code"] for p in matched_products[:3]]
            if len(matched_products) == 1 or switched:
                ctx["active_product_line"] = new_line
            wants_gallery_detail = len(matched_products) == 1 or bool(explicit_codes)
            if len(matched_products) == 1 and (req_attrs or wants_gallery_detail):
                p = matched_products[0]
                stock_note = ", còn hàng" if p["in_stock"] else ", hiện đang tạm hết hàng"
                parts = [
                    f"Dạ {p['product_name']} có giá {format_vnd(p['price_vnd'])}/{p['unit']}{stock_note}:"
                ]
                missing_labels: list[str] = []
                attrs_to_show = req_attrs if req_attrs else ["published_benefits", "usage_guide"]
                if set(attrs_to_show).issubset({"price", "in_stock"}):
                    if p.get("published_benefits"):
                        parts.append(f"- Điểm nổi bật: {p['published_benefits']}.")
                else:
                    for attr in attrs_to_show:
                        if attr in ("price", "in_stock"):
                            continue
                        val = p.get(attr, "")
                        if val:
                            parts.append(f"- {ATTRIBUTE_LABELS_VI[attr].capitalize()}: {val}.")
                        elif attr in req_attrs:
                            missing_labels.append(ATTRIBUTE_LABELS_VI[attr])
                if p.get("pack_spec") and len(" ".join(parts).split()) < 75:
                    parts.append(f"- Quy cách thùng: {p['pack_spec']}.")
                explicit_policy_topics = {"shipping", "shipping_fee", "payment", "cod_inspection", "return"}
                if matched_policies and matched_policies[0].get("topic") in explicit_policy_topics:
                    parts.append(f"- {matched_policies[0]['content']}")
                if missing_labels:
                    m_str = ", ".join(missing_labels)
                    allergy_note = (
                        " Với tình trạng dị ứng, anh/chị nên kiểm tra kỹ nhãn bao bì hoặc hỏi bác sĩ trước khi cho bé dùng ạ."
                        if "di ung" in norm_msg
                        else ""
                    )
                    parts.append(
                        f"Hiện sản phẩm chưa có thông tin về {m_str}.{allergy_note} "
                        f"{R4_VERBATIM_MISSING_SENTENCE}. Anh/chị có muốn em chuyển nhân viên hỗ trợ thêm không ạ?"
                    )
                    ctx["pending_handoff_reason"] = f"Kiểm tra {m_str} của {p['product_name']}"
                    b_state = "CONSULT_MISSING_FIELD"
                    response_images = build_product_gallery_items(p, max_images=5)
                elif not p["in_stock"]:
                    alts = _find_in_stock_alternatives(catalog, p, limit=1)
                    if alts:
                        alt = alts[0]
                        ctx["last_product_codes"] = [p["product_code"], alt["product_code"]]
                        parts.append(
                            f"Em gợi ý 1 sản phẩm tương tự cùng nhóm {p['category']} đang còn hàng:\n"
                            f"- {alt['product_name']}: {format_vnd(alt['price_vnd'])}/{alt['unit']}, còn hàng"
                        )
                    parts.append(
                        "Anh/chị có muốn chọn sản phẩm đang còn hàng này không ạ?"
                    )
                    response_images = build_product_gallery_items(p, max_images=2)
                    for alt in alts:
                        response_images.extend(build_product_gallery_items(alt, max_images=1))
                else:
                    is_pure_attr_fact = bool(req_attrs) and not any(a == "price" for a in req_attrs) and not (wants_gift or wants_daily)
                    if not is_pure_attr_fact:
                        parts.append(
                            build_friendly_recipient_and_need_question(
                                [p], message, known_needs=known_needs
                            )
                        )
                    response_images = build_product_gallery_items(p, max_images=5)
                reply = "\n".join(parts)
            else:
                top3 = matched_products[:3]
                is_benefits_multi_query = (
                    "published_benefits" in req_attrs
                    and not dietary_switch_note
                    and min_budget is None
                    and max_budget is None
                    and bool(top3[0].get("published_benefits"))
                )
                if dietary_switch_note:
                    hdr = dietary_switch_note
                elif max_budget is not None and min_budget is not None:
                    hdr = f"Dạ trong tầm giá từ {format_vnd(min_budget)} đến {format_vnd(max_budget)}, em gợi ý:"
                elif max_budget is not None:
                    hdr = f"Dạ với ngân sách dưới {format_vnd(max_budget)}, em gợi ý:"
                elif min_budget is not None:
                    hdr = f"Dạ với ngân sách từ {format_vnd(min_budget)} trở lên, em gợi ý:"
                elif is_benefits_multi_query:
                    hdr = (
                        f"Dạ theo thông tin công bố của dòng {top3[0]['product_name']}: "
                        f"{str(top3[0]['published_benefits']).rstrip('.')}. Các quy cách hiện có:"
                    )
                else:
                    hdr = "Dạ em gợi ý các sản phẩm phù hợp:"
                lines = [hdr]
                neg_diet_msg = bool(
                    re.search(
                        r"\b(?:khong can|chua can|chang can|khong phai|khong he|binh thuong khong|khong)\s+(?:kieng ngot|kieng duong|an kieng|it ngot)\b",
                        norm_msg,
                    )
                )
                wants_sugar_free_detail = not neg_diet_msg and any(
                    k in norm_msg for k in ("kieng ngot", "it ngot", "khong duong", "kieng duong", "an kieng")
                )
                explicit_policy_topics = {"shipping", "shipping_fee", "payment", "cod_inspection", "return"}
                has_extra_policy = bool(matched_policies and matched_policies[0].get("topic") in explicit_policy_topics)
                for p in top3:
                    stock_txt = "còn hàng" if p["in_stock"] else "tạm hết hàng"
                    short_reason = "" if (has_extra_policy or is_benefits_multi_query) else _short_clause(p["published_benefits"] or "", max_words=12)
                    reason_suffix = f" {short_reason}." if short_reason else ""
                    lines.append(
                        f"- {p['product_name']} ({p['unit']}): {format_vnd(p['price_vnd'])}, {stock_txt}.{reason_suffix}"
                    )
                    response_images.extend(build_product_gallery_items(p, max_images=1))
                if wants_sugar_free_detail and top3:
                    sf_prod = next((p for p in top3 if p.get("ingredients")), top3[0])
                    if sf_prod.get("ingredients"):
                        lines.append(f"- Thành phần: {_short_clause(sf_prod['ingredients'], max_words=18) or sf_prod['ingredients'].split('.')[0].strip()}.")
                    if sf_prod.get("usage_guide"):
                        lines.append(f"- Hướng dẫn sử dụng: {_short_clause(sf_prod['usage_guide'], max_words=18) or sf_prod['usage_guide'].split('.')[0].strip()}.")
                if elderly_note:
                    lines.append(elderly_note)
                if has_extra_policy:
                    pol_txt = str(matched_policies[0]["content"]).split(".")[0].strip()
                    if len(pol_txt.split()) > 24:
                        pol_txt = re.sub(r"\s*\([^)]*\)", "", pol_txt).strip()
                    lines.append(f"- {pol_txt}.")
                lines.append(build_friendly_recipient_and_need_question(top3, message, known_needs=known_needs))
                reply = "\n".join(lines)
        elif max_budget is not None:
            if prod_search.get("asking_for_gift_box"):
                gift_pool = [
                    p for p in catalog.products
                    if p.get("in_stock") and ("hop qua" in p["_norm_cat"] or "hop qua" in normalize_vn(p["unit"]))
                ]
                cheapest_gift = min(gift_pool, key=lambda x: int(x["price_vnd"]), default=None)
                if cheapest_gift:
                    reply = (
                        f"Dạ hiện Siêu thị DT chưa có mẫu hộp quà yến nào dưới {format_vnd(max_budget)} ạ. "
                        f"Mẫu hộp quà gần ngân sách nhất là {cheapest_gift['product_name']} ({format_vnd(cheapest_gift['price_vnd'])}/{cheapest_gift['unit']}), "
                        "hoặc anh/chị có thể chọn các hũ lẻ từ 37.000đ – 60.000đ để dùng thử. Anh/chị có muốn xem mẫu này không ạ?"
                    )
                else:
                    reply = f"Dạ tất cả mẫu hộp quà tại Siêu thị DT hiện đều vượt mức {format_vnd(max_budget)} ạ."
            else:
                cheapest = min((p for p in catalog.products if p.get("in_stock")), key=lambda x: int(x["price_vnd"]), default=None)
                near_hint = (
                    f" Sản phẩm gần ngân sách nhất hiện có là {cheapest['product_name']} ({format_vnd(cheapest['price_vnd'])}/{cheapest['unit']})."
                    if cheapest
                    else ""
                )
                reply = (
                    f"Dạ tất cả sản phẩm phù hợp tại Siêu thị DT hiện đều vượt mức ngân sách {format_vnd(max_budget)} ạ.{near_hint} "
                    "Anh/chị có muốn xem sang mức giá này không ạ?"
                )
            b_state = "CONSULT_NO_BUDGET_MATCH"
        elif len(extract_keywords(message)) <= 2 or any(g in norm_msg for g in GREETING_PATTERNS):
            reply = (
                "Dạ em chào anh/chị. Anh/chị đang tìm yến chưng bồi bổ, yến cho bé, rong nho Okinawa hay hộp quà biếu để em gợi ý sản phẩm phù hợp ạ?"
            )
            b_state = "CONSULT_CLARIFY"
        else:
            ctx["pending_handoff_reason"] = message
            reply = (
                f"{R4_VERBATIM_MISSING_SENTENCE}. "
                "Anh/chị có đồng ý để em chuyển yêu cầu sang nhân viên kiểm tra trực tiếp không ạ?"
            )
            b_state = "CONSULT_SUGGEST_HANDOFF"

        return {
            "status": "ok",
            "reply": reply,
            "business_state": b_state,
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": active_draft,
            "images": response_images,
            "integration_mode": "local_mvp_engine",
        }
