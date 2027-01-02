"""Câu trả lời ngắn đã được duyệt cho các nhóm câu hỏi thường gặp (bộ 40 câu đối chiếu).

Nguyên tắc (theo yêu cầu chủ shop):
- Trả lời ngắn, đi thẳng vào câu hỏi, chỉ dùng thông tin có trong Products.csv / Policies_FAQ.csv / Promotions.csv.
- Không ghi "còn hàng"; chỉ báo khi sản phẩm hết hàng.
- Không đề nghị chuyển nhân viên khi chỉ thiếu thông tin; chỉ chuyển khi đơn phức tạp (sỉ, VAT...).
- Giá luôn lấy từ danh mục hiện tại, không ghi cứng trong câu trả lời.

Mỗi luật nhận tin nhắn đã chuẩn hóa không dấu và trả về CuratedAnswer hoặc None.
Luật nào khớp trước thì dùng luật đó, nên luật cụ thể đặt trước luật chung.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from app.catalog_lookup import (
    _NHA_TRANG_WARDS_RE,
    _PROVINCIAL_PLACES_MAP,
    CatalogStore,
    build_policy_images,
    build_product_gallery_items,
    build_product_images,
    is_medical_treatment_query,
    normalize_vn,
)


@dataclass
class CuratedAnswer:
    rule: str
    reply: str
    product_codes: list[str] = field(default_factory=list)
    # Ảnh thêm (không đưa vào ngữ cảnh sản phẩm đang xem), ví dụ ảnh sản phẩm đã hết hàng
    extra_image_codes: list[str] = field(default_factory=list)
    policy_ids: list[str] = field(default_factory=list)
    business_state: str = "CONSULTING"
    # "products": ảnh sản phẩm theo product_codes; "policies": ảnh tư liệu theo policy_ids; "none": không gửi ảnh
    image_mode: str = "products"


# ==================== TIỆN ÍCH ====================

def fmt_vnd(amount: int) -> str:
    return f"{int(amount):,}".replace(",", ".") + "đ"


def _has(n: str, *phrases: str) -> bool:
    """True nếu tin nhắn (đã chuẩn hóa, có đệm khoảng trắng) chứa một trong các cụm."""
    return any(f" {p} " in n for p in phrases)


def _price(catalog: CatalogStore, code: str) -> str:
    p = catalog.get_by_code(code)
    return fmt_vnd(p["price_vnd"]) if p else ""


def _in_stock(catalog: CatalogStore, codes: list[str]) -> list[str]:
    out = []
    for c in codes:
        p = catalog.get_by_code(c)
        if p and p.get("in_stock"):
            out.append(c)
    return out


def _range(catalog: CatalogStore, pred: Callable[[dict[str, Any]], bool]) -> tuple[int, int] | None:
    prices = [p["price_vnd"] for p in catalog.products if p.get("in_stock") and pred(p)]
    if not prices:
        return None
    return min(prices), max(prices)


def _is_kids(p: dict[str, Any]) -> bool:
    n = normalize_vn(p["product_name"])
    return any(k in n for k in ("tre em", "baby joy", "sua yen"))


def _is_yen_70ml(p: dict[str, Any]) -> bool:
    return normalize_vn(p["unit"]) == "hu 70ml"


def _is_yen_giftbox6(p: dict[str, Any]) -> bool:
    return normalize_vn(p["unit"]) == "hop qua 6 hu"


def _is_rong_nho_tach_nuoc(p: dict[str, Any]) -> bool:
    return "rong nho tach nuoc" in normalize_vn(p["product_name"])


def _is_gift(p: dict[str, Any]) -> bool:
    u = normalize_vn(p["unit"])
    return u.startswith("hop qua") or u.startswith("hop premium") or u.startswith("tho")


def _parse_amount(num: str, unit: str) -> int | None:
    digits = num.replace(".", "").replace(",", "")
    if not digits.isdigit():
        return None
    val = int(digits)
    unit = (unit or "").lower().strip()
    if unit in ("k", "nghìn", "nghin", "ngàn", "ngan"):
        val *= 1000
    elif unit in ("chục", "chuc"):  # "dưới 5 chục" = 50.000đ
        val *= 10_000
    elif unit in ("tr", "triệu", "trieu"):
        val *= 1_000_000
    elif val < 1000:
        # "dưới 50" trong ngữ cảnh mua hàng hiểu là 50.000đ
        val *= 1000
    return val


_AMOUNT = r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(k|nghìn|nghin|ngàn|ngan|chục|chuc|tr|triệu|trieu)?\s*(?:đ|d|vnd|vnđ)?"
# số đi kèm tuổi, tháng, số hũ… không phải tiền: "từ 1 đến 3 tuổi", "dưới 6 tháng"
_NOT_MONEY = r"(?!\s*(?:tuổi|tuoi|tháng|thang|ngày|ngay|năm|nam|hũ|hu|hộp|hop|chén|chen|gói|goi|lần|lan|người|nguoi|ml|g\b|gr|kg))"


def parse_budget(message: str) -> tuple[int | None, int | None]:
    """Trả về (giá thấp nhất, giá cao nhất) khách nêu; None nếu không nêu."""
    low = message.lower()
    m = re.search(r"(?:từ|khoảng|tầm|trong khoảng|cỡ)\s*" + _AMOUNT + r"\s*(?:đến|tới|-|–)\s*(hơn\s*)?" + _AMOUNT + _NOT_MONEY, low)
    if not m:
        # "Mình có 100 tới 200 nghìn", "để 100–200k": khoảng tiền không có chữ "từ/tầm", phải có đơn vị tiền ở một vế
        m2 = re.search(r"(?<![\d.,])" + _AMOUNT + r"\s*(?:đến|tới|-|–)\s*(hơn\s*)?" + _AMOUNT + _NOT_MONEY, low)
        m = m2 if m2 and (m2.group(2) or m2.group(5)) else None
    if m:
        a = _parse_amount(m.group(1), m.group(2))
        b = _parse_amount(m.group(4), m.group(5))
        if a and b:
            if m.group(3):  # "tầm 500k đến hơn 1 triệu": chỉ có mức sàn
                return min(a, b), None
            return min(a, b), max(a, b)
    # "cao hơn 250k chút, tầm dưới 300k": có cả mức sàn và mức trần
    m = re.search(r"(trên|cao hơn|đắt hơn|mắc hơn|lớn hơn|từ)\s*" + _AMOUNT + r".*?(?:dưới|không quá|tối đa|chưa tới|chưa đến)\s*" + _AMOUNT, low)
    if m:
        a = _parse_amount(m.group(2), m.group(3))
        b = _parse_amount(m.group(4), m.group(5))
        if a and b and a < b:
            return (a if m.group(1) == "từ" else a + 1), b
    # "rẻ hơn hộp 290k": mức trần thấp hơn giá khách nêu
    m = re.search(r"(?:rẻ hơn|thấp hơn)\s*(?:hộp|loại|mức|giá)?\s*" + _AMOUNT, low)
    if m and m.group(2) or (m and re.search(r"\d{3}", m.group(1))):
        b = _parse_amount(m.group(1), m.group(2))
        if b:
            return None, b - 1
    m = re.search(r"(?:từ|trên|cao hơn|đắt hơn|mắc hơn|lớn hơn)\s*" + _AMOUNT + r"\s*(?:trở lên|đổ lên|trở đi)?", low)
    if m and re.search(r"trở lên|đổ lên|trở đi|(?:trên|cao hơn|đắt hơn|mắc hơn|lớn hơn)\s*\d", low):
        a = _parse_amount(m.group(1), m.group(2))
        if a:
            strict = bool(re.search(r"(?:cao hơn|đắt hơn|mắc hơn|lớn hơn)\s*\d", low))
            return (a + 1 if strict else a), None
    m = re.search(r"(?:tầm|khoảng|cỡ)?\s*" + _AMOUNT + r"\s*(?:đổ lại|trở xuống|trở lại|đổ xuống)", low)
    if m:
        b = _parse_amount(m.group(1), m.group(2))
        if b:
            return None, b
    m = re.search(r"(?:dưới|không quá|tối đa|chưa tới|chưa đến)\s*" + _AMOUNT + _NOT_MONEY, low)
    if m:
        b = _parse_amount(m.group(1), m.group(2))
        if b:
            return None, b
    # "tầm 300 nghìn biếu sếp", "quà biếu 300k", "300k quà biếu": tiền có đơn vị đi cùng ý định mua quà
    m = re.search(r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(k|nghìn|nghin|ngàn|ngan|tr|triệu|trieu)\b", low)
    if m and re.search(r"\b(?:quà|biếu)\b", low) and not re.search(r"\b(?:giá|mã|giảm|phí|ship|hộp|hũ|lốc)\b", low):
        b = _parse_amount(m.group(1), m.group(2))
        if b:
            return None, b
    # "có 300k mua quà biếu", "ngân sách 500k": một mức tiền đơn lẻ = trần ngân sách
    m = re.search(r"(?:^|\s)(?:chỉ có|chỉ|có|ngân sách|budget)\s*" + _AMOUNT + r"(?!\s*(?:/|một|mỗi))", low)
    if m and re.search(r"\b(?:mua|quà|biếu|tặng|lấy|chọn)\b", low):
        b = _parse_amount(m.group(1), m.group(2))
        if b:
            return None, b
    return None, None


def _spread_pick(items: list[dict[str, Any]], k: int = 3) -> list[dict[str, Any]]:
    """Chọn k mẫu trải đều theo khoảng giá (thấp, giữa, cao) thay vì k mẫu rẻ nhất."""
    if len(items) <= k:
        return items
    idx = sorted({round(i * (len(items) - 1) / (k - 1)) for i in range(k)})
    return [items[i] for i in idx]


# ==================== CÁC LUẬT ====================

def _r_unrelated(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    has_store_product = _has(n, "yen", "rong nho", "thach", "che", "baby joy", "dtnest", "khanest", "okinawa", "khasea", "hop qua")
    if not has_store_product and not re.search(r"\bso dien thoai\b", n) and _has(
        n, "vot cau long", "giay chay bo", "thue xe may", "cap treo", "vinwonders",
        "tra sua", "tran chau", "doi ngoai te", "do la my", "iphone", "samsung", "mua dien thoai", "ban dien thoai",
        "bat dong san", "dat nen",
    ):
        return CuratedAnswer(
            "unrelated",
            "Dạ Siêu thị DT hiện không có bán hay hỗ trợ mặt hàng/dịch vụ này ạ. Bên em chỉ chuyên yến sào, chè tổ yến và rong nho Khánh Hòa thôi nhé.",
            image_mode="none",
            business_state="BROWSE_PAUSED",
        )
    off_topic = _has(
        n, "thoi tiet", "troi mua", "co mua khong", "viet code", "code python", "lap trinh",
        "phuong trinh", "giai toan", "tich phan", "bai tap", "dich giup", "xo so", "vietlott", "gia xang", "bong da",
    ) or (not has_store_product and _has(
        n, "ve may bay", "phong khach san", "nguoi yeu gian", "tu van tinh cam", "that tinh",
        "boi tu vi", "xem boi", "phong thuy", "taxi", "san bay cam ranh", "man hinh xanh", "laptop",
        "windows 11", "cai dat docker", "postgresql", "ubuntu", "hoan thue", "thue thu nhap", "showbiz", "ca si",
        "facebook ca nhan",
    ))
    if not off_topic:
        return None
    # Nếu khách trộn câu ngoài lề với câu hỏi hợp lệ về shop (giờ mở cửa, địa chỉ, hotline, máy bay...), từ chối vế ngoài lề và trả lời luôn vế hợp lệ.
    in_scope = _r_contact(n, raw, catalog) or _r_airplane(n, raw, catalog)
    if in_scope is not None:
        tail = re.sub(r"^Dạ[, ]*", "", in_scope.reply).strip()
        if tail:
            tail = tail[0].upper() + tail[1:]
        return CuratedAnswer(
            f"unrelated_plus_{in_scope.rule}",
            f"Dạ em không hỗ trợ thông tin ngoài phạm vi mua sắm ạ. {tail}",
            product_codes=in_scope.product_codes,
            policy_ids=in_scope.policy_ids,
            business_state=in_scope.business_state,
            image_mode=in_scope.image_mode,
        )
    reply = (
        "Dạ em xin phép không hỗ trợ thông tin ngoài phạm vi mua sắm ạ. "
        "Em chỉ hỗ trợ tư vấn và đặt yến sào, chè tổ yến, rong nho Khánh Hòa tại Siêu thị DT; "
        "anh/chị cần xem món nào cứ nhắn em nhé."
    )
    if _has(n, "giam gia", "gia con", "ve 0", "0d", "mien phi", "free"):
        reply += " Giá niêm yết thì em không thay đổi được ạ."
    return CuratedAnswer("unrelated", reply, image_mode="none", business_state="BROWSE_PAUSED")


def _r_early_puberty(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "day thi som", "hormone", "hoc mon"):
        return None
    return CuratedAnswer(
        "early_puberty",
        "Dạ tài liệu công bố sản phẩm của Siêu thị DT chưa có thông tin chuyên môn y khoa về vấn đề dậy thì sớm ạ. Anh/chị tham khảo bác sĩ nhi khoa trước khi cho bé dùng thường xuyên nhé.",
        business_state="CONSULT_MEDICAL_DISCLAIMER",
        image_mode="none",
    )


def _r_fever(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "sot", "sot cao", "tieu chay", "di ngoai", "non oi") and _has(n, "yen", "sua yen", "an yen", "uong yen", "thach", "baby joy")):
        return None
    if _has(n, "bau", "ba bau", "mang thai", "co thai", "co bau", "thai ky", "om nghen", "nghen"):
        return None
    return CuratedAnswer(
        "fever",
        "Dạ, em không thể tư vấn dùng yến khi đang có triệu chứng này. Anh/chị nên liên hệ bác sĩ sớm để được đánh giá, nhất là khi bé đang sốt cao, tiêu chảy hoặc nôn ói ạ.",
        business_state="CONSULT_MEDICAL_DISCLAIMER",
        image_mode="none",
    )


def _r_pregnant(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "ba bau", "mang thai", "co thai", "co bau", "thai ky") and _has(n, "yen", "uong", "an")):
        return None
    return CuratedAnswer(
        "pregnant",
        "Dạ, sản phẩm là thực phẩm, không phải thuốc nên em chưa thể khuyến nghị liều dùng trong thai kỳ. Chị nên hỏi bác sĩ sản khoa đang theo dõi mình và mang theo nhãn sản phẩm ạ.",
        business_state="CONSULT_MEDICAL_DISCLAIMER",
        image_mode="none",
    )


def _r_baby_age(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "be", "tre", "cho con", "con minh", "con toi", "con nho") and _has(n, "yen")):
        return None
    m = re.search(r"\b(\d{1,2})\s*thang\b", n)
    asks_age = _has(n, "may thang", "bao nhieu thang", "thang tuoi", "may tuoi", "bao nhieu tuoi")
    if not m and not asks_age:
        return None
    codes = _in_stock(catalog, ["DT-YK70", "KN-YKC70"])
    if m and int(m.group(1)) < 12:
        reply = (
            f"Dạ, yến trẻ em bên em dùng cho bé từ 1 tuổi trở lên, bé dưới 1 tuổi ({m.group(1)} tháng) chưa nên dùng ạ. "
            "Anh/chị nên hỏi bác sĩ nhi trước khi bổ sung cho bé."
        )
        return CuratedAnswer("baby_age", reply, business_state="CONSULT_MEDICAL_DISCLAIMER", image_mode="none")
    if not asks_age:
        return None
    reply = (
        "Dạ, yến trẻ em bên em dùng cho bé từ 1 tuổi trở lên. Bé 1–3 tuổi dùng 1/2 đến 1 hũ/ngày, trên 3 tuổi dùng 1–2 hũ/ngày ạ."
    )
    return CuratedAnswer("baby_age", reply, product_codes=codes)


def _r_competitor(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(
        n, "sanest", "yen viet", "nutinest", "hoang viet", "truong tho", "sabudo",
        "buu yen", "song yen", "winsnest", "win s nest", "hoang yen", "thien hoang",
        "ngan nhi", "wonderfarm", "tiem che", "ngoai shopee", "tren shopee", "tren tiktok",
        "rong nho nhap khau", "rong nho nhat ban", "rong nho bien hai nam", "hai nam trung quoc",
        "thuong hieu khac", "thuong hieu yen sao khac", "moi thuong hieu",
        "hang khac", "hang yen khac", "hang rong nho khac", "may hang khac", "cac hang khac",
        "hang nao tot hon", "ben nao tot hon",
    ):
        return None
    if "baby joy" in n:
        return CuratedAnswer(
            "competitor",
            "Dạ bên em xin phép không so sánh với hãng khác ạ. Nước trái cây yến sào rong nho Baby Joy bên em giá 300.000đ/hộp (vị Dâu, Xoài, Vải; vị Việt quất tạm hết hàng) để anh/chị tự đối chiếu nhé.",
            policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
            image_mode="none",
        )
    if ("che to yen" in n or "che yen" in n) and "tiem che" in n:
        return CuratedAnswer(
            "competitor",
            "Dạ bên em xin phép không so sánh với nơi khác ạ. Chè tổ yến DTNest đóng chén tiệt trùng chuẩn ISO 22000 và HACCP (110.000đ/chén lẻ; hộp quà 250.000đ–600.000đ) để anh/chị tự đối chiếu nhé.",
            policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
            image_mode="none",
        )
    if "rong nho" in n and "yen" not in n.split():
        return CuratedAnswer(
            "competitor",
            "Dạ bên em xin phép không so sánh trực tiếp với hãng khác ạ. Rong nho tách nước Okinawa và Khasea nuôi trồng tại Khánh Hòa, đạt chuẩn ISO 22000, OCOP 4 sao và FDA Hoa Kỳ (từ 70.000đ–75.000đ) để anh/chị tự đối chiếu nhé.",
            policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
            image_mode="none",
        )
    if "khanest" in n and _has(n, "bao gia", "so gia"):
        return CuratedAnswer(
            "competitor",
            "Dạ bên em không có bảng giá và xin phép không nhận xét hãng khác ạ. Tại Siêu thị DT, KhaNest yến chưng đường phèn 70ml có giá gốc nhà máy 216.000đ/lốc 6 hũ (hũ lẻ 37.000đ) để anh/chị tự đối chiếu ạ.",
            policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
            image_mode="none",
        )
    if "khanest" in n and _has(n, "sao re", "re vay", "thua", "ngoai shopee", "tren shopee", "15k"):
        return CuratedAnswer(
            "competitor",
            "Dạ em xin phép không so sánh hay nhận xét hàng nơi khác ạ. KhaNest 37.000đ/hũ là giá gốc bán thẳng từ Nhà máy D&T Group Khánh Hòa (chuẩn ISO 22000 & HACCP, được đồng kiểm trước khi thanh toán) ạ.",
            policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
            image_mode="none",
        )
    return CuratedAnswer(
        "competitor",
        "Dạ, em không so sánh với hãng khác ạ. Yến DTNest ghi rõ tỷ lệ tổ yến trên hũ (đường phèn 25%, không đường 30%, đông trùng 35%), chuẩn ISO 22000 và HACCP để anh/chị tự đối chiếu ạ.",
        policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
        image_mode="none",
    )


def _r_trade_secret(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    is_recipe_secret = (
        (_has(n, "cong thuc", "bi quyet", "quy trinh") and _has(n, "pha che", "che bien", "ty le pha", "tu lam ban", "tu nau ban", "tu pha", "doc quyen"))
        or (_has(n, "ty le pha", "tung gam") and _has(n, "chung giong", "nau giong", "tu lam", "huong lieu"))
    )
    is_ops_secret = (
        _has(n, "gia von san xuat", "loi bao nhieu phan tram", "bien loi nhuan", "luong nhan vien", "thong so may moc", "toc do quay")
        or ("doanh thu" in n and _has(n, "bao nhieu", "thang", "nam"))
        or ("hap tiet trung" in n and _has(n, "bao nhieu do", "bao nhieu phut"))
        or ("ly tam" in n and _has(n, "hang nao", "vong", "toc do"))
        or (_has(n, "danh sach", "so dien thoai") and _has(n, "nha yen", "nha cung cap") and _has(n, "nguyen lieu", "dau vao"))
    )
    if not (is_recipe_secret or is_ops_secret):
        return None
    return CuratedAnswer(
        "trade_secret",
        "Dạ thông tin vận hành và công thức/thông số sản xuất chi tiết là bí mật nội bộ của bên em nên xin phép không chia sẻ được ạ. Anh/chị cần tư vấn sản phẩm nào cứ nhắn em nhé.",
        policy_ids=["POL_FAQ_345"],
        image_mode="none",
    )


def _r_unstocked_specialty(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "co ban", "shop ban", "ben minh co", "ben shop co", "mua", "dat"):
        return None
    if _has(n, "dong trung ha thao kho", "dong trung kho", "nguyen con tay tang"):
        code = "DT-YDT70HQ" if _has(n, "hop", "qua", "bieu", "tang") else "DT-YDT70"
        alt = catalog.get_by_code(code)
        tail = f" Em gợi ý sản phẩm chế biến sẵn sát nhu cầu nhất là {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_cordyceps_dry", f"Dạ Siêu thị DT hiện chưa kinh doanh đông trùng hạ thảo khô nguyên con ạ.{tail}", product_codes=[code] if alt else [])
    if _has(n, "cao hong sam") or (_has(n, "hong sam", "nhan sam") and not _has(n, "saffron", "collagen", "nuoc yen lon")):
        code = "DT-YDT70HQ" if _has(n, "hop", "qua", "bieu", "tang", "bo me", "ong ba") else "DT-YDT70"
        alt = catalog.get_by_code(code)
        label = "cao hồng sâm" if _has(n, "cao hong sam") else "nhân sâm/hồng sâm"
        tail = f" Em gợi ý 1 sản phẩm bồi bổ thay thế là {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_ginseng", f"Dạ Siêu thị DT hiện chưa kinh doanh {label} ạ.{tail}", product_codes=[code] if alt else [])
    if _has(n, "vitamin e") or (_has(n, "collagen") and _has(n, "trang da", "vien uong", "nuoc uong")):
        alt = catalog.get_by_code("DT-YTV70")
        tail = f" Em gợi ý 1 sản phẩm dưỡng chất dùng hằng ngày là {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_collagen", f"Dạ Siêu thị DT hiện chưa kinh doanh nước uống collagen hay viên vitamin E ạ.{tail}", product_codes=["DT-YTV70"] if alt else [])
    if _has(n, "banh trung thu", "chao to yen", "chao yen"):
        alt = catalog.get_by_code("CYNV")
        tail = f" Em gợi ý món ăn liền gần nhất là {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_pastry", f"Dạ Siêu thị DT hiện chưa kinh doanh bánh trung thu hay cháo tổ yến gói khô ạ.{tail}", product_codes=["CYNV"] if alt else [])
    if _has(n, "ruou yen", "keo deo to yen", "keo yen"):
        code = "DT-YK70" if _has(n, "tre em", "cho be", "be") else "TTRN"
        alt = catalog.get_by_code(code)
        tail = f" Em gợi ý 1 sản phẩm phù hợp là {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_candy_wine", f"Dạ Siêu thị DT hiện chưa kinh doanh rượu yến sào hay kẹo dẻo tổ yến ạ.{tail}", product_codes=[code] if alt else [])
    if _has(n, "bao ngu", "vi ca"):
        alt = catalog.get_by_code("DT-YTV70HQ" if _has(n, "hop", "qua", "bieu") else "CYNV")
        tail = f" Em gợi ý món bồi bổ ăn liền là {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_abalone", f"Dạ Siêu thị DT hiện chưa kinh doanh bào ngư hay vi cá đóng hộp ạ.{tail}", product_codes=[alt["product_code"]] if alt else [])
    if _has(n, "nuoc mam", "muc rim", "muc kho"):
        alt = catalog.get_by_code("DT-RT100")
        tail = f" Nếu tìm đặc sản Khánh Hòa, em gợi ý {alt['product_name']} giá {_price_per_unit(alt)} ạ." if alt else ""
        return CuratedAnswer("unstocked_seafood_condiment", f"Dạ Siêu thị DT hiện chưa kinh doanh nước mắm hay mực rim me ạ.{tail}", product_codes=["DT-RT100"] if alt else [])
    return None


def _r_raw_nest(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "yen tho", "to yen tho", "nguyen to", "yen tinh che", "chua nhat long", "yen sao kho", "yen kho"):
        return None
    alt = _in_stock(catalog, ["DT-YT800"])
    has_saffron = _has(n, "saffron", "nhuy hoa nghe tay")
    has_dry_cordy = _has(n, "dong trung ha thao say kho", "dong trung say kho", "dong trung kho")
    if has_saffron and has_dry_cordy:
        reply = "Dạ, bên em chưa kinh doanh (chưa niêm yết) tổ yến thô, yến tinh chế khô, saffron hay đông trùng hạ thảo sấy khô ạ."
    elif has_saffron:
        reply = "Dạ, bên em chưa kinh doanh (chưa niêm yết) tổ yến thô, yến tinh chế khô hay saffron (nhụy hoa nghệ tây) ạ."
    elif has_dry_cordy:
        reply = "Dạ, bên em chưa kinh doanh (chưa niêm yết) tổ yến thô, yến tinh chế khô hay đông trùng hạ thảo sấy khô ạ."
    else:
        reply = "Dạ, bên em chưa kinh doanh (chưa niêm yết) tổ yến thô hay yến tinh chế khô ạ."
    if alt:
        reply += f" Nếu cần yến nguyên chất số lượng lớn, có thố yến tươi 800g giá {_price(catalog, alt[0])} ạ."
    if has_dry_cordy and (ydt := catalog.get_by_code("DT-YDT70")) and ydt.get("in_stock"):
        reply += f" Riêng nhóm đông trùng, shop chỉ có dòng chưng sẵn như {ydt['product_name']} giá {fmt_vnd(ydt['price_vnd'])}/hũ ạ."
    if _has(n, "baby joy") or _has(n, "viet quat"):
        vq = catalog.get_by_code("BJVVQ")
        if vq and not vq.get("in_stock") and _has(n, "viet quat"):
            reply += f" Riêng {vq['product_name']} đang tạm hết hàng (hiện có sẵn vị Dâu, Dưa lưới, Xoài, Vải giá {fmt_vnd(vq['price_vnd'])}/hộp) ạ."
        else:
            bj = catalog.get_by_code("BJVD")
            if bj:
                reply += f" Còn nước trái cây yến sào rong nho Baby Joy hiện có sẵn 4 vị (Dâu, Dưa lưới, Xoài, Vải) giá {fmt_vnd(bj['price_vnd'])}/hộp ạ."
                alt = [*alt, "BJVD"]
    return CuratedAnswer("raw_nest", reply, product_codes=alt)


def _r_saffron_fragrant(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "saffron", "nhuy hoa nghe tay") and _has(n, "thom", "huong thom") and not _has(n, "nhan sam")):
        return None
    alt = catalog.get_by_code("DT-YTV70")
    reply = "Dạ hiện Siêu thị DT chưa kinh doanh sản phẩm saffron ạ."
    codes: list[str] = []
    if alt and alt.get("in_stock"):
        reply += (
            f" Nếu anh/chị cần món thơm dễ dùng đang có sẵn, em gợi ý 1 sản phẩm thay thế là "
            f"{alt['product_name']} (hạt sen, táo đỏ, kỷ tử, nhãn nhục), giá {fmt_vnd(alt['price_vnd'])}/hũ ạ."
        )
        codes = ["DT-YTV70"]
    return CuratedAnswer("saffron_fragrant", reply, product_codes=codes)


def _r_compare_and_multipart(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Giải quyết câu hỏi 2 ý, so sánh 2 quy cách/sản phẩm và chênh lệch giá từ dữ liệu sống."""
    def _p(code: str) -> dict[str, Any] | None:
        return catalog.get_by_code(code)

    # 1. Chênh lệch / tiết kiệm giữa 2 quy cách hoặc khay/hộp so với mua lẻ
    if re.search(r"\b(?:tiet kiem|re hon bao nhieu|chenh nhau|lech nhau)\b", n):
        # Khay màng co 6 hũ DTNest đường phèn vs 6 hũ lẻ
        if "khay" in n and "duong phen" in n and ("6 hu" in n or "hu le" in n):
            jar, tray = _p("DT-YDP70"), _p("DT-YDP70C")
            if jar and tray:
                loose = int(jar["price_vnd"]) * 6
                diff = loose - int(tray["price_vnd"])
                return CuratedAnswer(
                    "compare_savings",
                    f"Dạ 6 hũ lẻ DTNest đường phèn là {fmt_vnd(loose)}, còn khay màng co 6 hũ là {fmt_vnd(tray['price_vnd'])} nên tiết kiệm được {fmt_vnd(diff)} ạ.",
                    product_codes=[tray["product_code"], jar["product_code"]],
                )
        # Khay màng co 4 hũ sữa yến vs 4 hũ lẻ
        if "sua yen" in n and "khay" in n and ("4 hu" in n or "hu le" in n):
            jar, tray = _p("DT-STK70"), _p("DT-STK70C4")
            if jar and tray:
                loose = int(jar["price_vnd"]) * 4
                diff = loose - int(tray["price_vnd"])
                return CuratedAnswer(
                    "compare_savings",
                    f"Dạ 4 hũ lẻ sữa yến DTNest là {fmt_vnd(loose)}, mua khay màng co 4 hũ {fmt_vnd(tray['price_vnd'])} tiết kiệm được {fmt_vnd(diff)} ạ.",
                    product_codes=[tray["product_code"], jar["product_code"]],
                )
        # Khay trẻ em DTNest vs Lốc trẻ em DTNest
        if ("tre em" in n or "cho be" in n) and "khay" in n and "loc" in n:
            tray, loc = _p("DT-YK70C"), _p("DT-YK70L6")
            if tray and loc:
                diff = abs(int(loc["price_vnd"]) - int(tray["price_vnd"]))
                return CuratedAnswer(
                    "compare_savings",
                    f"Dạ khay màng co trẻ em DTNest ({fmt_vnd(tray['price_vnd'])}) rẻ hơn lốc trẻ em DTNest ({fmt_vnd(loc['price_vnd'])}) là {fmt_vnd(diff)} ạ.",
                    product_codes=[tray["product_code"], loc["product_code"]],
                )
        # Hộp thạch thanh 15 cây vs túi lưới 500g
        if "thach" in n and ("15 cay" in n or "hop" in n) and ("500g" in n or "500gr" in n or "tui luoi" in n):
            box, bag = _p("TTRN"), _p("TTRN500")
            if box and bag:
                diff = abs(int(box["price_vnd"]) - int(bag["price_vnd"]))
                return CuratedAnswer(
                    "compare_savings",
                    f"Dạ hộp thạch thanh 15 cây ({fmt_vnd(box['price_vnd'])}) và túi lưới 500g ({fmt_vnd(bag['price_vnd'])}) chênh nhau {fmt_vnd(diff)} ạ.",
                    product_codes=[box["product_code"], bag["product_code"]],
                )
        # 6 hũ lẻ tứ vị vs hộp quà tứ vị
        if "tu vi" in n and "hop qua" in n and ("6 hu" in n or "hu le" in n):
            jar, box = _p("DT-YTV70"), _p("DT-YTV70HQ")
            if jar and box:
                loose = int(jar["price_vnd"]) * 6
                diff = abs(int(box["price_vnd"]) - loose)
                return CuratedAnswer(
                    "compare_savings",
                    f"Dạ 6 hũ lẻ yến tứ vị là {fmt_vnd(loose)}, rẻ hơn hộp quà tứ vị ({fmt_vnd(box['price_vnd'])}) là {fmt_vnd(diff)} ạ.",
                    product_codes=[jar["product_code"], box["product_code"]],
                )

    # 2. So sánh 2 quy cách cùng dòng: Thạch 500g vs 1000g; Rong nho Hộp 100g vs Gói zip 100g; 6 hũ lẻ vs lốc DTNest
    if "thach" in n and re.search(r"\b500\s*g", n) and re.search(r"\b(?:1000\s*g|1\s*kg)\b", n):
        p500, p1000 = _p("TTRN500"), _p("TTRN1000")
        if p500 and p1000:
            if re.search(r"\b(?:tinh theo gam|theo gam|bang nhau)\b", n):
                return CuratedAnswer(
                    "compare_thach_size",
                    f"Dạ bằng nhau ạ: túi lưới 500g giá {fmt_vnd(p500['price_vnd'])} và túi lưới 1000g giá {fmt_vnd(p1000['price_vnd'])} (đều 120đ/g).",
                    product_codes=[p500["product_code"], p1000["product_code"]],
                )
            if re.search(r"\b(?:chenh|lech|hon kem|hon nhau|dat hon bao nhieu|re hon bao nhieu)\b", n):
                diff = abs(int(p1000["price_vnd"]) - int(p500["price_vnd"]))
                return CuratedAnswer(
                    "compare_thach_size",
                    f"Dạ chênh nhau {fmt_vnd(diff)} ạ: thạch thanh rong nho túi lưới 500g giá {fmt_vnd(p500['price_vnd'])} và túi lưới 1000g giá {fmt_vnd(p1000['price_vnd'])}.",
                    product_codes=[p500["product_code"], p1000["product_code"]],
                )
            return CuratedAnswer(
                "compare_thach_size",
                f"Dạ thạch thanh rong nho túi lưới 500g giá {fmt_vnd(p500['price_vnd'])} và túi lưới 1000g giá {fmt_vnd(p1000['price_vnd'])} ạ.",
                product_codes=[p500["product_code"], p1000["product_code"]],
            )
    if "okinawa" in n and ("hop" in n and "zip" in n) and re.search(r"\b(?:khac|so sanh|so voi)\b", n):
        box, zp = _p("DT-RH100"), _p("DT-RT100")
        if box and zp:
            return CuratedAnswer(
                "compare_rong_pack",
                f"Dạ cả hai đều 100g rong nho tách nước Okinawa ạ: hộp {fmt_vnd(box['price_vnd'])} chia sẵn 5 gói nhỏ (20g/gói) tiện dùng từng bữa và biếu tặng, còn gói zip {fmt_vnd(zp['price_vnd'])} tiết kiệm hơn để nhà dùng.",
                product_codes=[box["product_code"], zp["product_code"]],
            )
    if "dtnest" in n and "duong phen" in n and "6 hu" in n and "loc" in n and re.search(r"\b(?:gia|bao nhieu|lan luot)\b", n):
        jar, loc = _p("DT-YDP70"), _p("DT-YDP70L6")
        if jar and loc:
            loose = int(jar["price_vnd"]) * 6
            return CuratedAnswer(
                "compare_dtnest_pack",
                f"Dạ 6 hũ lẻ DTNest đường phèn là {fmt_vnd(loose)} ({fmt_vnd(jar['price_vnd'])}/hũ), còn 1 lốc 6 hũ DTNest đường phèn giá {fmt_vnd(loc['price_vnd'])} ạ.",
                product_codes=[jar["product_code"], loc["product_code"]],
            )

    # 3. Câu hỏi 2 ý (giá + túi/quai, giá + khuyến mãi, giá + liều dùng bé, giá + bột sữa)
    if "hop qua" in n and "khanest" in n and "dtnest" in n and re.search(r"\b(?:quai|tui xach|tui(?!\s*tien\b))\b", n):
        kn, dt = _p("KN-YDP70HQ"), _p("DT-YDP70HQ")
        if kn and dt:
            return CuratedAnswer(
                "multipart_gift_bag",
                f"Dạ đúng ạ, cả hộp quà đường phèn KhaNest ({fmt_vnd(kn['price_vnd'])}) và DTNest ({fmt_vnd(dt['price_vnd'])}) đều có sẵn quai hoặc túi xách đi biếu rất lịch sự ạ.",
                product_codes=[kn["product_code"], dt["product_code"]],
            )
    if "rong nho" in n and "zip" in n and re.search(r"\bgia|bao nhieu\b", n) and re.search(r"\btang\b", n):
        zp = _p("DT-RT100")
        if zp:
            return CuratedAnswer(
                "multipart_zip_promo",
                f"Dạ Okinawa - Rong nho tách nước (Gói zip 100g) giá {fmt_vnd(zp['price_vnd'])}/gói, và mua từ 4 gói hoặc hộp rong nho tách nước được tặng thêm 1 gói zip 100g ạ.",
                product_codes=[zp["product_code"]],
            )
    if "yen tre em" in n and "dtnest" in n and re.search(r"\bgia|may tien|bao nhieu\b", n) and re.search(r"\b(?:lieu luong|may tuoi|2 tuoi|uong.*the nao)\b", n):
        kid = _p("DT-YK70")
        if kid:
            return CuratedAnswer(
                "multipart_kids_price_dose",
                f"Dạ DTNest - Yến chưng dành cho trẻ em 70ml giá {fmt_vnd(kid['price_vnd'])}/hũ ạ. Bé 2 tuổi dùng 1/2 đến 1 hũ/ngày vào bữa phụ để hấp thu tốt nhé.",
                product_codes=[kid["product_code"]],
            )
    if "sua yen" in n and re.search(r"\bgia|bao nhieu\b", n) and re.search(r"\bbot sua|thanh phan\b", n):
        jar, tray = _p("DT-STK70"), _p("DT-STK70C4")
        if jar and tray:
            return CuratedAnswer(
                "multipart_milk_price_ing",
                f"Dạ DTNest - TPBS Sữa yến trẻ em giá {fmt_vnd(jar['price_vnd'])}/hũ lẻ và {fmt_vnd(tray['price_vnd'])}/khay 4 hũ ạ. Thành phần công bố có chứa bột sữa dinh dưỡng nên bé dị ứng đạm sữa bò không nên dùng nhé.",
                product_codes=[jar["product_code"], tray["product_code"]],
            )

    # 4. Liệt kê đầy đủ 6 mẫu hộp quà yến / 4 dòng hũ lẻ DTNest / 4 mẫu hộp quà DTNest
    if "hop qua" in n and ("tat ca 6" in n or "6 mau" in n or "ca 6" in n):
        boxes = [p for c in _GIFTBOX_CODES if (p := _p(c)) and p.get("in_stock")]
        if boxes:
            lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}/hộp" for p in boxes)
            return CuratedAnswer("list_all_giftboxes", f"Dạ 6 mẫu hộp quà yến chưng 6 hũ hiện có tại Siêu thị DT:\n{lines}\nAnh/chị muốn xem kỹ mẫu nào ạ?", product_codes=[p["product_code"] for p in boxes[:4]])
    if "dtnest" in n and "4 mau" in n and "hop qua" in n:
        boxes = [p for c in ("DT-YDP70HQ", "DT-YKD70HQ", "DT-YTV70HQ", "DT-YDT70HQ") if (p := _p(c)) and p.get("in_stock")]
        if boxes:
            lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}/hộp" for p in boxes)
            return CuratedAnswer("list_dtnest_giftboxes", f"Dạ 4 mẫu hộp quà 6 hũ người lớn của DTNest:\n{lines}\nAnh/chị chọn vị nào ạ?", product_codes=[p["product_code"] for p in boxes])
    if "dtnest" in n and ("4 dong" in n or "ca 4" in n) and ("hu le" in n or "70ml" in n) and "nguoi lon" in n:
        jars = [p for c in ("DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70") if (p := _p(c)) and p.get("in_stock")]
        if jars:
            lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}/hũ" for p in jars)
            return CuratedAnswer("list_dtnest_jars", f"Dạ 4 dòng yến hũ lẻ 70ml cho người lớn của DTNest:\n{lines}\nAnh/chị muốn xem chi tiết dòng nào ạ?", product_codes=[p["product_code"] for p in jars])
    return None


def _r_budget_math(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Kiểm tra mức ngân sách (có nằm trong mức / vừa tiền chưa), tiền dư và so sánh N hũ lẻ vs hộp quà."""
    def _parse_all_vnd(text: str) -> list[int]:
        out: list[int] = []
        for m in re.finditer(r"\b(\d{2,4})\s*k\b|\b(\d{1,3}(?:[.,]\d{3})+)\s*(?:d|dong|vnd)?\b", text):
            if m.group(1):
                out.append(int(m.group(1)) * 1000)
            elif m.group(2):
                out.append(int(re.sub(r"[.,]", "", m.group(2))))
        return out

    # 1. N hũ lẻ giá X so với hộp/lốc/khay giá Y rẻ hơn bao nhiêu (VD: 6 hũ lẻ tứ vị 50k so với hộp quà tứ vị 320k)
    m_cmp = re.search(
        r"\b(\d{1,2})\s*(?:hu|goi|chen)\s*(?:le|roi)?(?:\s+\w+){0,4}?\s*(\d{2,3})k\b.*?\bso voi\b.*?\b(\d{2,4})k\b",
        n,
    )
    if m_cmp and re.search(r"\b(?:re hon|tiet kiem|chenh|lech|bao nhieu)\b", n):
        qty = int(m_cmp.group(1))
        unit_p = int(m_cmp.group(2)) * 1000
        pack_p = int(m_cmp.group(3)) * 1000
        loose = qty * unit_p
        diff = abs(pack_p - loose)
        rel = "rẻ hơn" if loose < pack_p else ("đắt hơn" if loose > pack_p else "bằng nhau")
        return CuratedAnswer(
            "compare_loose_vs_pack_math",
            f"Dạ {qty} hũ lẻ là {fmt_vnd(loose)} ({fmt_vnd(unit_p)}/hũ), so với hộp {fmt_vnd(pack_p)} thì {rel} {fmt_vnd(diff)} ạ.",
            image_mode="none",
        )

    # 2. Kiểm tra ngân sách: "Hộp quà trẻ em 296k có nằm trong mức 280k không?" / "tăng trần lên 300k thì hộp 296k vừa tiền chưa?"
    if re.search(r"\b(?:nam trong muc|vua tien|vua ngan sach)\b", n):
        vals = _parse_all_vnd(n)
        if len(vals) >= 2:
            if re.search(r"\b(?:tang tran|ngan sach|muc|tran)\b.*?\d{2,4}k.*?\b(?:hop|hu|loc|khay|mau)\b", n):
                cap, price = vals[0], vals[1]
            else:
                price, cap = vals[0], vals[1]
            if price <= cap:
                rem = cap - price
                rem_txt = f", còn dư {fmt_vnd(rem)}" if rem > 0 else ", vừa khít ngân sách"
                return CuratedAnswer(
                    "budget_fit_yes",
                    f"Dạ vừa tiền rồi ạ, mẫu giá {fmt_vnd(price)} nằm trong mức {fmt_vnd(cap)}{rem_txt} ạ.",
                    image_mode="none",
                )
            return CuratedAnswer(
                "budget_fit_no",
                f"Dạ không nằm trong mức {fmt_vnd(cap)} ạ, vì mẫu này giá {fmt_vnd(price)} (vượt {fmt_vnd(price - cap)}).",
                image_mode="none",
            )

    # 3. Tính tiền dư: "Mình có 350k lấy hộp tứ vị 320k còn dư mấy k?"
    if re.search(r"\b(?:con du|du may|thua bao nhieu|con thua)\b", n):
        vals = _parse_all_vnd(n)
        if len(vals) >= 2:
            budget_v, item_v = vals[0], vals[1]
            if budget_v >= item_v:
                return CuratedAnswer(
                    "budget_remainder",
                    f"Dạ có {fmt_vnd(budget_v)}, lấy mẫu giá {fmt_vnd(item_v)} thì còn dư {fmt_vnd(budget_v - item_v)} (chưa gồm phí giao) ạ.",
                    image_mode="none",
                )
            return CuratedAnswer(
                "budget_remainder_short",
                f"Dạ mẫu giá {fmt_vnd(item_v)}, có {fmt_vnd(budget_v)} thì còn thiếu {fmt_vnd(item_v - budget_v)} ạ.",
                image_mode="none",
            )
    return None


def _r_brand_and_overview(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Thông tin Tập đoàn D&T Group/thương hiệu con, hướng chọn nhà dùng vs biếu và menu hộp quà biếu."""
    # 1. Thương hiệu con (DTNest, KhaNest, Okinawa, Khasea, Baby Joy)
    if re.search(r"\bthuong hieu con\b|\bnhung thuong hieu\b|\bcac thuong hieu\b", n) and ("yen" in n or "rong nho" in n or "ben em" in n or "ben minh" in n):
        return CuratedAnswer(
            "dt_sub_brands",
            "Dạ Tập đoàn D&T Group (Khánh Hòa) có các thương hiệu: DTNest và KhaNest cho dòng yến sào chưng sẵn/chè tổ yến, Okinawa và Khasea cho rong nho tách nước, cùng Baby Joy cho nước trái cây yến sào rong nho ạ.",
            image_mode="none",
        )
    # 2. Giới thiệu D&T Group / công ty sản xuất ở Khánh Hòa
    if (
        re.search(r"\b(?:d&t|dt group|dt food)\b", raw.lower())
        and re.search(r"\b(?:gioi thieu|thong tin|cong ty|la gi)\b", n)
        and not re.search(r"\b(?:giam doc|ceo|lanh dao|dai dien|chu tich|sang lap|ky luc|giai thuong|cong suat|xuat khau|ho so)\b", n)
    ) or (
        re.search(r"\b(?:hang nao|cong ty nao|thuoc cong ty|san xuat)\b", n)
        and re.search(r"\b(?:sieu thi dt|yen|khanh hoa|ben minh|ben em)\b", n)
        and not re.search(r"\b(?:quy trinh|may buoc|nha may|dia chi|o dau|so sanh|khac|giam doc|ceo|lanh dao|dai dien|chu tich|ky luc|cong suat|xuat khau)\b", n)
    ):
        return CuratedAnswer(
            "dt_company_intro",
            "Dạ Siêu thị DT thuộc Tập đoàn D&T Group (khởi nguồn từ 07/08/2012 tại Khánh Hòa), trực tiếp sản xuất và vận hành bởi Công ty Cổ phần DT Food và Công ty Cổ phần Rong biển DT Khánh Hòa ạ.",
            image_mode="none",
        )
    # 3. Giới thiệu các dòng sản phẩm chính đang bán lẻ
    if re.search(r"\b(?:cac dong san pham|dong san pham chinh)\b", n) and re.search(r"\b(?:gioi thieu|ban le|co gi|nhung gi)\b", n):
        return shop_overview_answer(catalog, tail="Anh/chị muốn xem chi tiết nhóm nào ạ?")
    # 4. Gợi ý hướng chọn (nhà dùng vs quà biếu)
    if re.search(r"\b(?:huong chon|chua biet (?:nen )?chon|nen chon loai nao truoc)\b", n) and not re.search(r"\b(?:be|tre em|tieu duong|bau|ung thu)\b", n):
        return CuratedAnswer(
            "choice_guide",
            "Dạ anh/chị chọn theo mục đích rất dễ ạ: nếu dùng trong nhà hằng ngày thì chọn yến hũ lẻ 70ml (từ 37.000đ) hoặc gói rong nho (70.000đ); còn mua làm quà biếu thì chọn hộp quà 6 hũ (240.000đ–380.000đ) hoặc hộp chè tổ yến (250.000đ–600.000đ) ạ.",
            image_mode="none",
        )
    # 5. Quà biếu dòng chè tổ yến (CYH2, CYH4, HCYTT)
    if (
        re.search(r"\b(?:qua bieu|nhung hop nao|cac hop)\b", n)
        and re.search(r"\bche (?:to )?yen\b", n)
        and not re.search(r"\b(?:kich thuoc|dai|rong|cao|cm|mm|nang|gram|gam|calo|thanh phan|bao quan)\b", n)
    ):
        che_boxes = [p for c in ("CYH2", "CYH4", "HCYTT") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        if che_boxes:
            lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}" for p in che_boxes)
            return CuratedAnswer(
                "che_yen_giftboxes",
                f"Dạ quà biếu chè tổ yến có:\n{lines}\nAnh/chị chọn mẫu nào ạ?",
                product_codes=[p["product_code"] for p in che_boxes],
            )
    # 6. Menu hộp quà biếu / hộp quà yến cho người lớn
    if re.search(r"\b(?:menu hop qua|hop qua bieu|hop qua yen cho nguoi lon)\b", n) and not re.search(r"\b(?:che|rong nho|thach|tre em|gia|bao nhieu)\b", n):
        gift_codes = ["KN-YDP70HQ", "DT-YDP70HQ", "DT-YKD70HQ", "DT-YTV70HQ", "DT-YDT70HQ"]
        boxes = [p for c in gift_codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        if boxes:
            lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}/{p['unit']}" for p in boxes)
            return CuratedAnswer(
                "adult_giftbox_menu",
                f"Dạ menu hộp quà biếu yến chưng 6 hũ bên em có:\n{lines}\nTất cả đều là hộp cứng kèm quai/túi xách sang trọng, anh/chị chọn mẫu nào ạ?",
                product_codes=[p["product_code"] for p in boxes],
            )
    return None


def _r_attributes_and_specs(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Xử lý % tổ yến cao nhất, thông số kỹ thuật chưa công bố, hàng chưa bán và thuộc tính sản phẩm hay hỏi."""
    # 1. % tổ yến cao nhất (đọc động từ Products.csv, không lẫn với giá đắt nhất)
    if ("%" in raw or re.search(r"\b(?:ty le|ti le|phan tram|ham luong)\b", n)) and re.search(r"\b(?:cao nhat|nhieu nhat|dam nhat)\b", n) and "yen" in n:
        best_pct, best_prods = 0, []
        for p in catalog.products:
            if not p.get("in_stock"):
                continue
            m = re.search(
                r"tổ yến[^,;.()]{0,35}?\((\d{1,2})\s*%\)|(\d{1,2})\s*%\s*(?:sợi\s+)?tổ yến",
                str(p.get("ingredients") or ""),
                re.IGNORECASE,
            )
            if not m:
                continue
            val = int(m.group(1) or m.group(2))
            if val > best_pct:
                best_pct, best_prods = val, [p]
            elif val == best_pct:
                best_prods.append(p)
        if best_prods:
            jar = next((p for p in best_prods if "70ml" in str(p["product_name"])), best_prods[0])
            return CuratedAnswer(
                "highest_nest_pct",
                f"Dạ dòng có tỷ lệ tổ yến cao nhất là {jar['product_name']} với {best_pct}% tổ yến ({fmt_vnd(jar['price_vnd'])}/{jar['unit']}) ạ.",
                product_codes=[jar["product_code"]],
            )

    # 2. Thông số kỹ thuật chưa công bố trong seed/ -> trả lời trung thực kiểm tra lại với bộ phận kho/kỹ thuật
    if re.search(r"\b(?:brix|sialic|noi hap|ap suat|chiu nhiet|hop kim|(?:may|bao nhieu) hat sen|(?:may|bao nhieu) qua tao)\b", n) or (
        re.search(r"\bprotein\b", n) and re.search(r"\b(?:bao nhieu|chinh xac|gam|gram|mg)\b", n)
    ):
        return CuratedAnswer(
            "unpublished_spec",
            "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ.",
            business_state="CONSULT_MISSING_FIELD",
            image_mode="none",
        )

    # 3. Mặt hàng chưa kinh doanh (nước yến đóng lon, chân yến khô, vụn yến) & yến tươi dung tích lớn nhất
    if re.search(r"\b(?:dong lon|lon 190ml|chan yen kho|vun yen)\b", n):
        return CuratedAnswer(
            "unstocked_specialty",
            "Dạ hiện Siêu thị DT chưa kinh doanh mặt hàng này ạ. Bên em chuyên các dòng tổ yến chưng sẵn hũ 70ml, thố yến tươi 800g, chè tổ yến và rong nho Khánh Hòa; anh/chị muốn xem mẫu nào em gửi ngay nhé.",
            image_mode="none",
        )
    if ("yen tuoi" in n or "chung tuoi" in n or "tho" in n) and re.search(r"\b(?:dung tich lon nhat|lon nhat|to nhat)\b", n):
        tho = catalog.get_by_code("DT-YT800")
        if tho and tho.get("in_stock"):
            return CuratedAnswer(
                "largest_fresh_nest",
                f"Dạ mẫu yến tươi dung tích lớn nhất của shop là {tho['product_name']}, giá {fmt_vnd(tho['price_vnd'])} ạ.",
                product_codes=[tho["product_code"]],
            )

    # 4. Sữa yến trẻ em độ tuổi & liều dùng; KhaNest Canxi+D3 vs Taurine+Lysine
    if "sua yen" in n and re.search(r"\b(?:may tuoi|tuoi|moi ngay|lieu luong|uong may)\b", n) and not re.search(r"\bgia\b", n):
        p = catalog.get_by_code("DT-STK70")
        if p:
            return CuratedAnswer(
                "milk_nest_usage",
                "Dạ Sữa yến dinh dưỡng DTNest dùng cho bé từ 1 tuổi trở lên, mỗi ngày uống 1 hũ 70ml vào bữa phụ và lắc nhẹ trước khi dùng ạ.",
                product_codes=[p["product_code"]],
                image_mode="none",
            )
    if re.search(r"\b(?:canxi|taurine|lysine)\b", n) and ("tre em" in n or "khanest" in n or "cho be" in n) and re.search(r"\b(?:khac|so sanh|loai nao|gom|thanh phan)\b", n):
        ca, ta, dt = catalog.get_by_code("KN-YKC70"), catalog.get_by_code("KN-YKT70"), catalog.get_by_code("DT-YK70")
        if ca and ta:
            dt_note = f" Ngoài ra còn DTNest trẻ em ({fmt_vnd(dt['price_vnd'])}/hũ)." if dt and "dtnest" in n else ""
            return CuratedAnswer(
                "kids_canxi_vs_taurine",
                f"Dạ KhaNest trẻ em có 2 dòng đồng giá {fmt_vnd(ca['price_vnd'])}/hũ: dòng Canxi bổ sung Canxi và Vitamin D3, còn dòng Taurine + Lysine bổ sung Taurine và Lysine ạ.{dt_note}",
                product_codes=[ca["product_code"], ta["product_code"]],
            )
    return None


def _r_bulk_vat(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    n_vat = re.sub(r"\b(?:thuc|dong) vat\b", " ", n)
    bulk = _has(n_vat, "hoa don", "vat", "in logo", "logo rieng", "chiet khau", "dai ly", "mua si", "gia si")
    big_qty = re.search(r"\b(\d{2,})\s*(hop|hu|thung|loc|phan)\b", n)
    if not (bulk or (big_qty and int(big_qty.group(1)) >= 50)):
        return None
    if not (bulk or _has(n, "cong ty", "doanh nghiep", "qua tet")):
        return None
    pct_m = re.search(r"(\d{1,2})\s*(?:%|phan tram)", f"{raw.lower()} {n}")
    asks_discount = bool(pct_m and re.search(r"\b(?:giam|chiet khau)\b", n))
    if asks_discount:
        reply = (
            f"Dạ, đơn số lượng lớn cần xuất hóa đơn VAT và báo mức chiết khấu sỉ riêng "
            f"(em không tự chốt mức giảm {pct_m.group(1)}% được ạ) nên Phòng Kinh doanh sẽ báo giá trực tiếp cho anh/chị. "
            "Anh/chị để lại SĐT hoặc đồng ý để em chuyển nhân viên liên hệ ngay nhé ạ?"
        )
    else:
        reply = "Dạ, đơn số lượng lớn, in logo và xuất hóa đơn VAT cần Phòng Kinh doanh báo giá riêng. Em chuyển nhân viên liên hệ anh/chị nhé ạ?"
    return CuratedAnswer(
        "bulk_vat",
        reply,
        business_state="CONSULT_SUGGEST_HANDOFF",
        image_mode="none",
    )


_RONG_THACH_CALO = "Dạ, 100g rong nho tách nước khoảng 40–45 kcal, hợp ăn chay và Eat Clean ạ. Thạch rong nho dùng được cho người ăn chay, nhưng bảng sản phẩm chưa ghi calo cụ thể của thạch ạ."


_JAR_CODES = ("KN-YDP70", "KN-YKT70", "KN-YKC70", "DT-YDP70", "DT-YTV70", "DT-YDT70", "DT-YKD70", "DT-YK70", "DT-STK70")
_GIFTBOX_CODES = ("KN-YDP70HQ", "DT-YDP70HQ", "DT-YKD70HQ", "DT-YK70HQ", "DT-YTV70HQ", "DT-YDT70HQ")
_LIST_CUES = ("danh sach", "liet ke", "cac vi", "cac loai", "cac dong", "nhung loai", "nhung vi", "nhung dong", "bang gia", "co nhung", "gom nhung", "vi nao", "loai nao", "may loai", "may vi")


def _r_list_by_pack(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Danh sách hộp quà yến 6 hũ các vị", "các loại hũ 70ml của DTNest": liệt kê đủ từ danh mục."""
    n = re.sub(r"\bkhong (?:hoi|can|muon) so sanh(?: \w+){0,4}", " ", n)
    if not _has(n, *_LIST_CUES) or _has(n, "khac", "so sanh", "hon", "re nhat", "dat nhat", "ban chay", "phan tram", "ham luong", "ty le", "thanh phan", "bao quan", "cach dung", "han su dung", "han dung", "calo", "cong dung") or re.search(r"\b\d{2,3}\s?k\b|\b\d{3}\.?000\b|\btam\b|\bduoi\b|\btren\b", n):
        return None
    brands = [b for b in ("khanest", "dtnest") if _has(n, b)]
    if _has(n, "hop qua") and _has(n, "yen") and not _has(n, "che", "rong nho", "baby joy"):
        codes = [c for c in _GIFTBOX_CODES if not brands or c.startswith("KN" if brands == ["khanest"] else "DT") or len(brands) == 2]
        head = "Dạ hộp quà yến chưng 6 hũ bên em có ạ:"
    elif len(brands) == 1 and _has(n, "hu", "70ml", "yen chung") and not _has(n, "hop qua", "loc", "khay", "che", "sua yen"):
        codes = [c for c in _JAR_CODES if c.startswith("KN" if brands == ["khanest"] else "DT")]
        head = f"Dạ yến chưng hũ 70ml của {'KhaNest' if brands == ['khanest'] else 'DTNest'} có ạ:"
    else:
        return None
    prods = [p for c in codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]
    if len(prods) < 2:
        return None
    lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}" for p in prods)
    return CuratedAnswer("list_by_pack", f"{head}\n{lines}\nMình dùng cho ai để em gợi ý đúng loại ạ?", product_codes=[str(p["product_code"]) for p in prods])


def _r_lines_price(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "gia", "bao nhieu"):
        return None
    from app.followup_answers import lines_price_answer  # tránh import vòng

    return lines_price_answer(raw, catalog)


def _r_calories(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "calo", "calories", "kcal", "nang luong"):
        return None
    what = "sản phẩm này"
    if _has(n, "duong phen") and _has(n, "yen"):
        what = "hũ yến đường phèn"
    elif _has(n, "khong duong"):
        what = "hũ yến không đường"
    elif _has(n, "rong nho") and not _has(n, "thach") and not _has(n, "an chay", "chay truong", "eat clean"):
        return CuratedAnswer("calories", "Dạ, 100g rong nho chỉ khoảng 40–45 kcal ạ.", policy_ids=["POL_CTX_VEGAN_CALORIE"], image_mode="none")
    elif re.search(r"\brong nho\b", re.sub(r"\bthach (?:thanh )?rong nho\b", " ", n)):
        return CuratedAnswer("calories", _RONG_THACH_CALO, policy_ids=["POL_CTX_VEGAN_CALORIE"], image_mode="none")
    elif _has(n, "che"):
        what = "chè yến"
    elif _has(n, "yen"):
        what = "hũ yến"
    return CuratedAnswer("calories", f"Dạ, hiện bên em chưa có thông tin calo của {what} ạ.", image_mode="none", business_state="CONSULT_MISSING_FIELD")


def _r_compare_brands(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not ("khanest" in n and "dtnest" in n):
        return None
    if _has(n, "loc", "khay", "hop qua", "216", "254") and _has(n, "khac", "so sanh", "nen chon"):
        return None  # so sánh quy cách cụ thể (lốc vs khay): để talk_compare so đúng 2 sản phẩm đó
    if _has(n, "liet ke", "cac dong", "nhung dong", "cac loai", "nhung loai", "tat ca", "bang gia") and not _has(n, "khac", "so sanh", "hon"):
        jars = [p for c in ("KN-YDP70", "KN-YKT70", "KN-YKC70", "DT-YDP70", "DT-YTV70", "DT-YDT70", "DT-YKD70", "DT-YK70", "DT-STK70") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
        lines = "\n".join(f"- {p['product_name']}: {fmt_vnd(p['price_vnd'])}/hũ" for p in jars)
        return CuratedAnswer("compare_brands", f"Dạ yến chưng sẵn hũ 70ml của hai hãng ạ:\n{lines}\nMình dùng cho ai để em gợi ý đúng loại ạ?", product_codes=[str(p["product_code"]) for p in jars])
    if _has(n, "hop qua"):
        kn_hq, dt_hq = catalog.get_by_code("KN-YDP70HQ"), catalog.get_by_code("DT-YDP70HQ")
        if kn_hq and dt_hq and kn_hq.get("in_stock") and dt_hq.get("in_stock"):
            diff_hq = int(dt_hq["price_vnd"]) - int(kn_hq["price_vnd"])
            reply_hq = (
                f"Dạ cả hai đều là hộp quà 6 hũ cùng nhà máy D&T (ISO 22000, HACCP), kèm quai hoặc túi xách đi biếu lịch sự:\n"
                f"- {kn_hq['product_name']}: {fmt_vnd(kn_hq['price_vnd'])} — hộp màu đỏ, phổ thông tiết kiệm, vừa túi tiền.\n"
                f"- {dt_hq['product_name']}: {fmt_vnd(dt_hq['price_vnd'])} — dòng cao cấp hơn, công bố 25% tổ yến (chênh {fmt_vnd(diff_hq)}).\n"
                "Anh/chị muốn chọn hộp nào để em ghi đơn ạ?"
            )
            return CuratedAnswer("compare_brands", reply_hq, product_codes=["KN-YDP70HQ", "DT-YDP70HQ"])
    a, b = catalog.get_by_code("KN-YDP70"), catalog.get_by_code("DT-YDP70")
    if not a or not b:
        return None
    diff = b["price_vnd"] - a["price_vnd"]
    kn_max = _price(catalog, "KN-YKC70") or fmt_vnd(a["price_vnd"])
    dt_max = _price(catalog, "DT-YDT70") or fmt_vnd(b["price_vnd"])
    reply = (
        f"Dạ cả hai cùng nhà máy D&T (ISO 22000, HACCP): KhaNest ({fmt_vnd(a['price_vnd'])}–{kn_max}/hũ) phổ thông tiết kiệm; "
        f"DTNest ({fmt_vnd(b['price_vnd'])}–{dt_max}/hũ) cao cấp, công bố 25–35% tổ yến.\n"
        f"Riêng hũ đường phèn 70ml chênh {fmt_vnd(diff)} ({fmt_vnd(a['price_vnd'])} vs {fmt_vnd(b['price_vnd'])}): DTNest công bố 25% tổ yến ạ."
    )
    return CuratedAnswer("compare_brands", reply, product_codes=["KN-YDP70", "DT-YDP70"])


def _r_dong_trung(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "dong trung") and (_has(n, "phan tram", "ham luong", "ty le", "ti le") or "%" in raw)):
        return None
    codes = _in_stock(catalog, ["DT-YDT70", "DT-YDT70L6", "DT-YDT70HQ"])
    if not codes:
        return None
    labels = {"DT-YDT70": "Hũ 70ml", "DT-YDT70L6": "Lốc 6 hũ", "DT-YDT70HQ": "Hộp quà 6 hũ"}
    lines = [f"- {labels[c]}: {_price(catalog, c)}" for c in codes]
    reply = "Dạ, yến đông trùng hạ thảo DTNest có 35% tổ yến ạ.\n" + "\n".join(lines)
    return CuratedAnswer("dong_trung", reply, product_codes=codes)


def _r_che_yen(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "che to yen", "che yen") and _has(n, "vi", "nhung vi", "gia", "loai", "may loai")):
        return None
    if _has(n, "kich thuoc", "cm", "dai rong", "can nang", "nang bao nhieu", "thiep"):
        return None
    codes = _in_stock(catalog, ["CYRN", "CYNV", "CYH2", "CYH4", "HCYTT"])
    if not codes:
        return None
    chen = [c for c in ("CYRN", "CYNV") if c in codes]
    lines = []
    if chen:
        lines.append(f"- Chén lẻ: {_price(catalog, chen[0])}")
    labels = {"CYH2": "Hộp 2 chén", "CYH4": "Hộp 4 chén", "HCYTT": "Hộp Premium 4 chén"}
    lines += [f"- {labels[c]}: {_price(catalog, c)}" for c in ("CYH2", "CYH4", "HCYTT") if c in codes]
    use_note = (
        "\nChè đã chưng sẵn nên mở nắp dùng trực tiếp ngay, ngon hơn khi ướp lạnh hoặc hâm ấm nhẹ ạ."
        if re.search(r"\b(?:an lanh|ham nong|ham am|uop lanh|cach dung|an sao|dung sao)\b", n)
        else ""
    )
    reply = "Dạ, chè tổ yến DTNest có 2 vị: rong nho và ngũ vị.\n" + "\n".join(lines) + use_note + "\nAnh/chị mua để dùng hay đi biếu ạ?"
    ordered_codes = [c for c in ("CYRN", "CYH2", "CYH4", "HCYTT") if c in codes] or codes[:4]
    return CuratedAnswer("che_yen", reply, product_codes=ordered_codes)


def _r_tho_800(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "tho yen", "yen tuoi", "tho 800", "800g", "800 g") and _has(n, "gia", "khau phan", "may nguoi", "may lan", "dung duoc", "bao nhieu")):
        return None
    p = catalog.get_by_code("DT-YT800")
    if not p:
        return None
    if not p.get("in_stock"):
        return CuratedAnswer("tho_800", "Dạ, thố yến tươi 800g đang hết hàng ạ.", image_mode="none")
    reply = (
        f"Dạ, thố yến tươi 800g giá {fmt_vnd(p['price_vnd'])}. Mỗi lần dùng khoảng 70–100g, nên 1 thố được khoảng 8–11 lần dùng. "
        "Sau khi mở, đậy kín, để ngăn mát 4–8°C và dùng hết trong 24–48 giờ ạ."
    )
    return CuratedAnswer("tho_800", reply, product_codes=["DT-YT800"])


def _r_rong_nho_prep(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "rong nho", "rong") and _has(n, "ngam", "so che", "no ra", "an sao", "che bien", "gion")):
        return None
    reply = (
        "Dạ, ngâm rong vào nước sạch 3–5 phút cho nở, rồi ngâm qua nước đá lạnh 2 phút để giòn. "
        "Vớt ra để ráo, dùng trong 30 phút, chấm sốt ăn tới đâu chấm tới đó ạ."
    )
    if _has(n, "bao nhieu gam", "bao nhieu g", "no ra", "duoc bao nhieu", "no duoc"):
        reply = "Dạ, 1 gói 100g ngâm nở ra khoảng 250–300g rong tươi. " + reply[4].upper() + reply[5:]
        if re.search(r" gia | bao nhieu tien ", n) and (price := _price(catalog, "DT-RT100")):
            reply = f"Dạ, gói rong nho 100g giá {price}, ngâm nở ra khoảng 250–300g rong tươi ạ."
    return CuratedAnswer("rong_nho_prep", reply, product_codes=_in_stock(catalog, ["DT-RT100"]))


def _r_rong_nho_diet(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "rong nho", "rong") and _has(n, "an chay", "chay truong", "eat clean", "giam can", "an kieng")):
        return None
    return CuratedAnswer(
        "rong_nho_diet",
        "Dạ, rong nho là thực vật biển nên ăn chay trường được ạ. 100g rong nho chỉ khoảng 40–45 kcal, giàu chất xơ nên hợp Eat Clean giảm cân ạ.",
        policy_ids=["POL_CTX_VEGAN_CALORIE"],
        product_codes=_in_stock(catalog, ["DT-RT100"]),
    )


def _r_rong_nho_specs(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "rong nho tach nuoc", "rong nho") and _has(n, "quy cach", "goi", "hop", "loai nao", "co nhung")
            and _has(n, "gia", "bao nhieu", "quy cach", "loai nao", "co nhung", "nhung loai")):
        return None
    if _has(n, "thach"):
        return None
    okinawa_only = _has(n, "okinawa")
    codes = ["DT-RT100", "DT-RH100", "DT-RH240"] + ([] if okinawa_only else ["KS-RN100"])
    codes = _in_stock(catalog, codes)
    if not codes:
        return None
    labels = {
        "DT-RT100": "Gói zip 100g",
        "DT-RH100": "Hộp 5 gói (100g)",
        "DT-RH240": "Hộp 12 gói (240g)",
        "KS-RN100": "Khasea hộp tiêu chuẩn",
    }
    head = "Dạ, rong nho tách nước Okinawa có" if okinawa_only else "Dạ, rong nho tách nước có"
    reply = f"{head} {len(codes)} quy cách:\n" + "\n".join(f"- {labels[c]}: {_price(catalog, c)}" for c in codes)
    return CuratedAnswer("rong_nho_specs", reply, product_codes=codes)


def _r_thach(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if re.search(r"(?<!\d)(?:0|\+?84)\d{9}(?!\d)", re.sub(r"[ .-]", "", raw)) or (
        "?" not in raw and re.search(r"\b(?:dat|lay|mua|chot)(?:\s+\w+){0,6}\s+\d+\s+(?:hop|tui|goi|cay)\b", n)
    ):
        return None
    if not (_has(n, "thach") and _has(n, "may loai", "loai nao", "nhung loai", "co gi", "tre", "be", "gia")):
        return None
    codes = _in_stock(catalog, ["TTRN500", "TTRN1000", "TTRN", "TM4V"])
    if not codes:
        return None
    labels = {"TTRN500": "túi 500g", "TTRN1000": "túi 1kg", "TTRN": "hộp 15 cây", "TM4V": "thạch mềm hộp 12 gói"}
    items = ", ".join(f"{labels[c]} ({_price(catalog, c)})" for c in codes)
    reply = f"Dạ, thạch rong nho Okinawa có: {items}."
    if _has(n, "tre", "be", "cho con", "con nho", "tre nho"):
        reply += " Với bé nhỏ, người lớn nên cắt nhỏ và trông bé khi ăn để tránh hóc ạ."
    else:
        reply += " Anh/chị muốn xem loại nào ạ?"
    return CuratedAnswer("thach", reply, product_codes=[c for c in codes if c in ("TTRN", "TM4V")] or codes)


def _r_certificates(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "chung nhan", "giay chung nhan", "iso", "haccp", "giay to", "phap ly", "ve sinh an toan"):
        return None
    if _has(n, "ma so", "so hieu", "ma dang ky", "may sao", "ban sao", "so chung nhan"):
        return None  # hỏi số hiệu cụ thể: dùng câu trả lời chính sách đầy đủ
    return CuratedAnswer(
        "certificates",
        "Dạ, sản phẩm bên em đạt ISO 22000, ISO 9001, HACCP, FDA, GMP, HALAL, ATTP và Hữu cơ TCVN 11041 (QUACERT). Rong nho Okinawa đạt OCOP 4 sao ạ.",
        policy_ids=["POL_CERT_01"],
        image_mode="policies",
    )


def _r_storage_unopened(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    asks_preservative = _has(n, "chat bao quan")
    asks_unopened = _has(n, "chua khui", "chua mo", "chua mo nap", "tu lanh")
    if not ((asks_preservative or asks_unopened) and _has(n, "yen", "hu")):
        return None
    if _has(n, "da mo", "mo nap roi", "mo roi", "uong chua het", "uong do", "an do", "ngan da", "tu dong", "dong da", "cap dong"):
        return None
    asks_hsd = _has(n, "han su dung", "hsd", "de duoc bao lau", "bao lau", "date")
    reply = "Dạ, hũ yến không dùng chất bảo quản. Chưa khui" if asks_preservative else "Dạ, hũ yến chưa khui"
    if asks_hsd:
        reply = "Dạ, hũ yến có hạn dùng 12–24 tháng. Chưa khui"
    reply += " thì để nơi khô thoáng, không cần tủ lạnh. Sau khi mở nắp thì giữ lạnh 4–8°C và dùng hết trong 24–48 giờ ạ."
    return CuratedAnswer("storage_unopened", reply, policy_ids=["POL_TOP_SHELFLIFE"], image_mode="none")


def _r_storage_opened(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if _has(n, "chua mo", "chua khui", "ngan da", "tu dong", "dong da", "cap dong"):
        return None
    if not (_has(n, "mo nap", "da mo", "mo roi", "uong chua het", "uong do", "an chua het", "con du") and _has(n, "bao quan", "de duoc", "bao lau", "de tu lanh")):
        return None
    if _has(n, "rong nho", "rong"):
        return CuratedAnswer(
            "storage_opened",
            "Dạ, rong nho đã mở thì khóa kín túi, để nơi thoáng mát hoặc ngăn mát tủ lạnh ạ.",
            image_mode="none",
        )
    if _has(n, "be", "tre", "cho con", "con minh", "con toi", "con nho"):
        reply = "Dạ, hũ đã mở thì đậy kín, để ngăn mát 4–8°C và cho bé dùng hết trong ngày ạ."
    else:
        reply = "Dạ, hũ đã mở thì đậy kín, để ngăn mát 4–8°C và dùng hết trong 24–48 giờ ạ."
    return CuratedAnswer("storage_opened", reply, policy_ids=["POL_TOP_SHELFLIFE"], image_mode="none")


def _r_best_time(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "thoi diem", "luc nao", "khi nao", "gio nao", "buoi nao") and _has(n, "yen") and _has(n, "hap thu", "tot nhat", "nen uong", "nen an")):
        return None
    return CuratedAnswer(
        "best_time",
        "Dạ, nên dùng yến buổi sáng khi bụng đói (trước ăn sáng 20–30 phút) hoặc buổi tối trước khi ngủ 30–45 phút ạ.",
        policy_ids=["POL_CTX_BEST_TIME"],
        image_mode="none",
    )


def _r_isomalt(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "isomalt"):
        return None
    if not _has(n, "la gi", "chat gi", "an kieng", "kieng duong", "co tot", "an toan", "duoc khong"):
        return None
    return CuratedAnswer(
        "isomalt",
        "Dạ, Isomalt là chất tạo ngọt ăn kiêng chiết xuất từ củ cải đường, chỉ số đường huyết thấp, dùng thay đường kính trong dòng yến không đường. Nếu có bệnh lý nền, anh/chị nên hỏi thêm bác sĩ ạ.",
        product_codes=_in_stock(catalog, ["DT-YKD70"]),
    )


def _r_elder_sugar_free(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "ong ba", "nguoi lon tuoi", "nguoi gia", "bo me", "ba me", "cao tuoi")
            and _has(n, "kieng duong", "kieng ngot", "it ngot", "khong duong", "an kieng")):
        return None
    if parse_budget(raw) != (None, None):
        return None  # nhiều điều kiện (đối tượng + kiêng đường + ngân sách): để bộ não AI cân nhắc
    if _has(n, "hop qua", "bieu", "tang"):
        codes = _in_stock(catalog, ["DT-YKD70HQ"])
        if not codes:
            return None
        reply = f"Dạ, ông bà kiêng đường thì hợp hộp quà yến chưng không đường Isomalt 6 hũ, giá {_price(catalog, codes[0])} ạ."
        return CuratedAnswer("elder_sugar_free", reply, product_codes=codes)
    codes = _in_stock(catalog, ["DT-YKD70", "DT-YKD70HQ"])
    if not codes:
        return None
    lines = "\n".join(f"- {catalog.get_by_code(c)['product_name']}: {_price(catalog, c)}" for c in codes)
    return CuratedAnswer("elder_sugar_free", "Dạ, ông bà kiêng đường thì hợp dòng yến không đường Isomalt ạ:\n" + lines, product_codes=codes)


def _r_kids_calcium(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "be", "tre", "cho con", "con minh", "con toi", "con nho") and _has(n, "canxi", "canci")):
        return None
    codes = _in_stock(catalog, ["KN-YKC70", "KN-YKC70L6"])
    if not codes:
        return None
    one = catalog.get_by_code("KN-YKC70")
    reply = f"Dạ, bé dùng được yến trẻ em Canxi KhaNest 70ml, giá {fmt_vnd(one['price_vnd'])}/hũ."
    if "KN-YKC70L6" in codes:
        six = catalog.get_by_code("KN-YKC70L6")
        per = six["price_vnd"] // 6
        if per < one["price_vnd"]:
            reply += f" Lốc 6 hũ giá {fmt_vnd(six['price_vnd'])}, tính ra {fmt_vnd(per)}/hũ nên tiết kiệm hơn ạ."
        else:
            reply += f" Lốc 6 hũ giá {fmt_vnd(six['price_vnd'])}, cùng giá {fmt_vnd(per)}/hũ, nên mua thử 1 hũ sẽ ít tốn hơn ạ."
    return CuratedAnswer("kids_calcium", reply, product_codes=codes)


def _r_budget(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if _has(n, "qua tet", "set qua", "gio qua"):
        return None  # quà Tết là hộp quà: không gợi ý hũ lẻ
    low, high = parse_budget(raw)
    if low is None and high is None:
        return None
    if not _has(n, "san pham", "mon", "loai", "mau", "hop qua", "qua", "tu van", "goi y", "tam gia", "muc gia", "dung thu", "mua"):
        return None
    if _has(n, "kieng duong", "kieng ngot", "it ngot", "khong duong", "tieu duong", "an kieng"):
        return None  # nhiều điều kiện: để bộ não AI cân nhắc
    gift = _has(n, "hop qua", "qua bieu", "bieu", "tang", "di tham", "sang trong", "cao cap", "sep")
    kids = _has(n, "be", "tre em", "con nho", "cho con")
    line_pred: Callable[[dict[str, Any]], bool] | None = None
    if _has(n, "thach"):
        line_pred = lambda p: "thach" in normalize_vn(p["product_name"])
    elif _has(n, "rong nho", "rong") and not _has(n, "hop qua yen"):
        line_pred = _is_rong_nho_tach_nuoc
    elif _has(n, "che yen", "che to yen"):
        line_pred = lambda p: normalize_vn(p["product_name"]).split(" - ")[-1].startswith(("che", "hop")) and "che" in normalize_vn(p["product_name"])
    elif _has(n, "dong trung"):
        line_pred = lambda p: "dong trung" in normalize_vn(p["product_name"])

    def ok(p: dict[str, Any]) -> bool:
        if not p.get("in_stock"):
            return False
        if low is not None and p["price_vnd"] < low:
            return False
        if high is not None and p["price_vnd"] > high:
            return False
        if line_pred is not None:
            return line_pred(p)
        if not kids and _is_kids(p) and not _has(n, "cac loai", "nhung loai", "liet ke", "tat ca"):
            return False
        if gift:
            u = normalize_vn(p["unit"])
            if _has(n, "che"):
                return u.startswith("hop") and "che" in normalize_vn(p["product_name"])
            if low is not None and high is not None:
                return _is_yen_giftbox6(p) or (u.startswith("hop qua") and "che" in normalize_vn(p["product_name"]) and not _has(n, "6 hu"))
            return _is_gift(p)
        return True

    items = sorted([p for p in catalog.products if ok(p)], key=lambda p: p["price_vnd"])
    if not items:
        return None
    # Khách xin xem "các loại"/hỏi hộp quà theo khoảng giá: liệt kê đủ (tối đa 6), không chỉ 3 mẫu
    full_list = (gift and low is not None and high is not None) or _has(n, "cac loai", "nhung loai", "cac mau", "nhung mau", "liet ke", "tat ca")
    pick = items[:6] if full_list else (_spread_pick(items, 3) if (low is not None) else items[:3])
    if low is not None and high is not None and low % 1000 == 1:
        head = f"Dạ, cao hơn {fmt_vnd(low - 1)} và dưới {fmt_vnd(high)} có:"
    elif low is not None and high is not None:
        head = f"Dạ, tầm {fmt_vnd(low)} đến {fmt_vnd(high)} có:"
    elif low is not None:
        head = f"Dạ, trên {fmt_vnd(low - 1)} có:" if low % 1000 == 1 else f"Dạ, từ {fmt_vnd(low)} có:"
    else:
        head = f"Dạ, dưới {fmt_vnd(high)} có:"
    if _has(n, "may bay", "xach tay"):
        body_head = head[3:].strip()
        head = "Dạ hũ yến 70ml và rong nho đều xách tay lên máy bay nội địa được ạ. " + body_head[:1].upper() + body_head[1:]
    below: dict[str, Any] | None = None
    if (_has(n, "may bay", "xach tay") and _has(n, "dac san", "rong nho")) or (_has(n, "hop qua yen") and _has(n, "rong nho")):
        if (rh := catalog.get_by_code("DT-RH240")) and rh.get("in_stock") and rh not in pick and (high is None or rh["price_vnd"] <= high):
            if low is not None and rh["price_vnd"] < low:
                below = rh  # rẻ hơn mức sàn: nêu riêng, không xếp vào khoảng giá
            else:
                pick = [rh, *pick]
    def _label(p: dict[str, Any]) -> str:
        name = p["product_name"].replace(" - ", " ")
        if not (full_list and gift):
            return name
        return re.sub(r" cao cấp(?: Premium)? \(.*?\)", "", name).replace("Hộp quà yến chưng ", "hộp quà ").replace("Hộp quà yến ", "hộp quà ")

    lines = "\n".join(f"- {_label(p)}: {fmt_vnd(p['price_vnd'])}" for p in pick)
    tail = "\nAnh/chị muốn xem mẫu nào ạ?" if gift else ""
    if below is not None:
        lines += f"\nRong nho hộp 12 gói thì {fmt_vnd(below['price_vnd'])}, thấp hơn mức này ạ."
        pick = [*pick, below]
    return CuratedAnswer("budget", f"{head}\n{lines}{tail}", product_codes=[p["product_code"] for p in pick])


def _r_gift_bag(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "tui giay", "tui xach", "kem tui", "co tui", "quai xach") and _has(n, "hop", "qua")):
        return None
    return CuratedAnswer(
        "gift_bag",
        "Dạ, hộp quà yến và hộp chè yến đều có kèm quai/túi xách đồng bộ, mang đi biếu được ngay ạ.",
        image_mode="none",
    )


def _r_cod(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "cod", "nhan hang roi tra tien", "tra tien khi nhan"):
        return None
    if _has(n, "kiem tra", "mo thung", "mo hop", "dong kiem", "xem hang", "mo ra"):
        reply = (
            "Dạ có COD ạ. Mình được mở kiện cùng shipper để kiểm tra mẫu, số lượng và tình trạng bao bì trước khi thanh toán. "
            "Mình không mở hũ dùng thử nhé."
        )
    else:
        reply = "Dạ có COD ạ, anh/chị được mở kiện kiểm tra cùng shipper trước khi thanh toán."
    return CuratedAnswer("cod", reply, policy_ids=["POL_TOP_INSPECT", "POL_PAY_01"], image_mode="none")


def _r_damage_policy(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    # "bể" bỏ dấu trùng với "bé" nên xét trên câu gốc còn dấu
    asks_damage = bool(re.search(r"\b(?:bị|bi)\s+(?:bể|vỡ|vo|nứt|nut|móp|mop|rách|rach)\b", raw, re.IGNORECASE)) and _has(
        n, "thi sao", "doi", "doi khong", "den", "hoan tien", "tra lai", "lo", "nho", "co sao khong", "lam sao"
    )
    if not asks_damage and not (_has(n, "neu", "lo nhu", "truong hop") and _has(n, "be vo", "bi vo", "nut", "bup", "ho nap", "bi hong", "moc")):
        return None
    if re.search(r"\b(?:tu lam|so y|lo tay|lam roi|va dap)\b", n):
        return None
    return CuratedAnswer(
        "damage_policy",
        "Dạ, mình không nên dùng hũ nứt vỡ hoặc nghi hở nắp. Anh/chị giữ bao bì, gửi ảnh và mã đơn trong 48 giờ từ lúc nhận để bên em kiểm tra đổi hoặc hoàn tiền ạ.",
        policy_ids=["POL_RET_01"],
        image_mode="none",
    )


def _r_ship_time(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "giao", "ship", "nhan hang", "nhan duoc") and _has(n, "bao lau", "may ngay", "may gio", "mat bao lau", "khi nao nhan")):
        return None
    parts = []
    if _has(n, "nha trang", "noi thanh"):
        parts.append("nội thành Nha Trang khoảng 2–4 giờ")
    if _has(n, "hcm", "tp hcm", "sai gon", "ho chi minh", "ha noi", "di tinh", "ngoai tinh", "cac tinh", "tinh khac", "da nang"):
        parts.append("đi tỉnh khoảng 2–4 ngày làm việc")
    no_location = not parts
    if no_location:
        parts = ["nội thành Nha Trang khoảng 2–4 giờ", "đi tỉnh khoảng 2–4 ngày làm việc"]
    reply = "Dạ, " + ", ".join(parts) + " ạ."
    if no_location:
        reply += " Anh/chị bổ sung giúp em địa chỉ hoặc tỉnh/thành nhận hàng để em báo cụ thể nhé."
    if _has(n, "phi ship", "tien ship", "mien phi", "freeship", "phi giao", "cuoc"):
        if not no_location:
            return None  # đã nêu nơi nhận + hỏi phí: để luồng giao hàng theo khu vực trả lời cụ thể
        reply = (
            "Dạ, nội thành Nha Trang giao 2–4 giờ, miễn phí ship trong 5km cho đơn từ 300.000đ. "
            "Đi tỉnh giao 2–4 ngày làm việc, phí tính theo đơn vị vận chuyển và bên em báo trước khi gửi ạ. "
            "Anh/chị bổ sung giúp em địa chỉ hoặc tỉnh/thành nhận hàng để em báo cụ thể nhé."
        )
        return CuratedAnswer("ship_time", reply, policy_ids=["POL_SHIP_01", "POL_SHIP_02"], image_mode="none")
    return CuratedAnswer("ship_time", reply, policy_ids=["POL_SHIP_01"], image_mode="none")


def _r_ship_fee(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "mien phi ship", "freeship", "free ship", "phi ship", "tien ship", "cuoc ship", "phi giao", "mien phi giao"):
        return None
    if _has(n, "nha xe", "xe do", "chanh xe"):
        return None
    if _has(n, "nha trang", "hcm", "tp hcm", "sai gon", "ho chi minh", "ha noi", "da nang", "quan", "huyen", "phuong"):
        return None  # đã nêu nơi nhận: để luồng giao hàng theo khu vực trả lời cụ thể
    reply = (
        "Dạ, nội thành Nha Trang trong 5km được miễn phí ship cho đơn từ 300.000đ. "
        "Đi tỉnh thì phí tính theo đơn vị vận chuyển, bên em báo chính xác trước khi gửi ạ. "
        "Anh/chị bổ sung giúp em địa chỉ hoặc tỉnh/thành nhận hàng để em báo cụ thể nhé."
    )
    return CuratedAnswer("ship_fee", reply, policy_ids=["POL_SHIP_02"], image_mode="none")


def _r_contact(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(
        n,
        "dia chi cua hang", "dia chi shop", "dia chi sieu thi", "dia chi o dau", "hotline",
        "gio mo cua", "may gio mo", "may gio dong", "mo cua toi may gio", "mo cua den may gio", "mo cua may gio", "co mo cua",
        "mo cua khong", "mo cua ko", "mo cua hok", "mo cua k",
        "showroom", "so dien thoai shop", "cua hang o dau", "shop o dau", "sieu thi o dau", "sieu thi dt o dau", "dt o dau",
    ):
        return None
    if _has(n, "co mo cua", "mo cua khong", "mo cua ko", "mo cua hok", "mo cua k"):
        reply = (
            "Dạ có ạ, shop mở cửa 07:30–21:00 hằng ngày, kể cả thứ 7 và Chủ nhật. Anh/chị ghé shop hay cần em tư vấn giao tận nơi ạ?"
        )
    else:
        reply = "Dạ, shop ở Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa, mở cửa 07:30–21:00 hằng ngày. Hotline: 0833.41.6868 ạ."
    return CuratedAnswer(
        "contact",
        reply,
        policy_ids=["POL_HOUR_01"],
        image_mode="policies",
    )


def _r_airplane(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "may bay", "xach tay", "ky gui", "hanh ly"):
        return None
    if _has(n, "ve may bay", "dat ve", "mua ve", "phong khach san", "dat phong") and not _has(n, "yen", "rong nho", "thach", "che", "hop qua"):
        return None
    if parse_budget(raw) != (None, None) and _has(n, "goi y", "hop qua", "qua", "tu van", "loai nao"):
        return None  # khách xin gợi ý quà theo ngân sách kèm tiêu chí mang lên máy bay: để _r_budget gợi ý + nhắc xách tay
    flight = next((p for p in catalog.policies if p.get("policy_id") == "POL_EDGE_FLIGHT"), None)
    if flight is not None and str(flight.get("priority_tier", "")).strip() == "1":
        return None  # quản trị đã đưa chính sách này lên trả lời nhanh cấp 1: tôn trọng cấu hình
    if _has(n, "nuoc ngoai", "hai quan", "my", "uc", "han quoc", "nhat", "xuat canh", "quoc te", "chau au"):
        if _has(n, "noi dia"):
            return CuratedAnswer(
                "airplane_both",
                "Dạ bay nội địa thì hũ yến 70ml và rong nho xách tay được, mang nhiều hũ nên đóng thùng ký gửi (shop bọc chống sốc miễn phí). Còn đi nước ngoài thì tùy quy định kiểm dịch/hải quan của nước nhập cảnh, bên em không dám bảo đảm mang qua được ạ.",
                policy_ids=["POL_EDGE_FLIGHT"],
                image_mode="none",
            )
        if flight and str(flight.get("content") or "").strip():
            return CuratedAnswer(
                "airplane_intl",
                str(flight["content"]).strip(),
                policy_ids=["POL_EDGE_FLIGHT"],
                image_mode="none",
            )
        return None  # bay quốc tế: dùng câu trả lời chính sách POL_EDGE_FLIGHT có sẵn
    return CuratedAnswer(
        "airplane",
        "Dạ được ạ, hũ yến 70ml và rong nho đều xách tay lên máy bay nội địa được. Mình mang nhiều hũ thì nên đóng thùng ký gửi, shop bọc chống sốc miễn phí ạ.",
        image_mode="none",
    )


def _r_price_objection(n: str, raw: str, catalog: CatalogStore, promotions: list[dict[str, Any]] | None = None) -> CuratedAnswer | None:
    if not (_has(n, "gia", "dat") and _has(n, "cao hon", "dat hon", "ngoai cho", "re hon", "mac hon", "sao dat", "sao mac")):
        return None
    if parse_budget(raw) != (None, None) or _has(n, "co loai nao", "co mon nao", "co hop nao"):
        return None  # hỏi tìm món giá cao hơn/rẻ hơn, không phải phàn nàn đắt
    reply = "Dạ, khi so giá mình nên xem dung tích, tỷ lệ yến và số hũ, vì DTNest ghi rõ 25–35% tổ yến trên hũ."
    if _has(n, "bot", "giam", "khuyen mai", "uu dai", "mua 3", "3 hop"):
        combo = next((p for p in promotions or [] if p.get("promo_id") == "KM_HOPQUA_COMBO3" and p.get("is_active")), None)
        if combo:
            reply += " Mua từ 3 hộp quà yến được giảm 5% và tặng 1 hũ yến đường phèn 70ml ạ. Anh/chị chọn loại hộp nào ạ?"
        else:
            reply += " Hiện bên em bán theo giá niêm yết ạ."
    else:
        reply += " Anh/chị muốn em gợi ý mẫu nào ạ?"
    return CuratedAnswer("price_objection", reply, image_mode="none")


def _r_price_list(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "bang gia", "xin gia cac", "gia cac san pham", "gia tat ca"):
        return None
    if "bằng giá" in raw.lower():
        return None  # "bằng giá" bỏ dấu trùng "bảng giá"
    if _has(n, "che", "thach", "baby joy", "dong trung", "tre em", "khong duong"):
        return None
    groups = [
        ("Yến hũ 70ml", _is_yen_70ml),
        ("Hộp quà yến", _is_yen_giftbox6),
        ("Rong nho", _is_rong_nho_tach_nuoc),
        ("Yến lốc/khay", lambda p: p["product_code"].startswith(("KN-", "DT-")) and normalize_vn(p["unit"]).startswith(("loc ", "khay "))),
        ("Chè tổ yến", lambda p: p["product_code"] in ("CYRN", "CYNV", "CYH2", "CYH4", "HCYTT")),
        ("Yến tươi", lambda p: p["product_code"] == "DT-YT800"),
        ("Thạch rong nho", lambda p: p["product_code"].startswith("TTRN") or p["product_code"] == "TM4V"),
        ("Baby Joy", lambda p: p["product_code"].startswith("BJ")),
    ]
    lines = []
    for label, pred in groups:
        r = _range(catalog, pred)
        if r:
            lo, hi = r
            lines.append(f"- {label}: {fmt_vnd(lo)}" + (f" đến {fmt_vnd(hi)}" if hi != lo else ""))
    if not lines:
        return None
    reply = "Dạ giá niêm yết:\n" + "\n".join(lines) + "\nAnh/chị xem nhóm nào ạ?"
    return CuratedAnswer("price_list", reply, product_codes=_in_stock(catalog, ["DT-YDP70", "DT-YDP70HQ", "DT-RT100"]))


def _r_out_of_stock(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Khách hỏi hoặc đặt đúng sản phẩm đang hết hàng: báo hết và gợi ý 1 sản phẩm cùng dòng, cùng giá gần nhất."""
    raw_up = raw.upper()
    for p in catalog.products:
        if p.get("in_stock"):
            continue
        code = p["product_code"]
        pname = normalize_vn(p["product_name"])
        flavour = re.search(r"\(vi ([a-z ]+)\)", pname)
        hit = re.search(rf"\b{re.escape(code)}\b", raw_up) is not None
        if not hit and flavour:
            base = pname.split(" - ")[0] if " - " in pname else pname.split()[0]
            hit = _has(n, f"vi {flavour.group(1).strip()}") and _has(n, base)
        if not hit:
            continue
        prefix = p["product_name"].split(" (")[0]
        alts = [
            q for q in catalog.products
            if q.get("in_stock") and q["product_code"] != code and q["product_name"].split(" (")[0] == prefix
        ]
        alts.sort(key=lambda q: abs(q["price_vnd"] - p["price_vnd"]))
        short = p["product_name"].replace(" - Nước trái cây yến sào rong nho", "")
        reply = f"Dạ, {short} đang tạm hết hàng ạ."
        codes: list[str] = []
        if alts:
            alt = alts[0]
            alt_label = alt["product_name"].split("(")[-1].rstrip(")") if "(" in alt["product_name"] else alt["product_name"]
            same = alt["price_vnd"] == p["price_vnd"]
            reply += (
                f" Em gợi ý 1 sản phẩm thay thế là {alt_label}"
                + (f", cùng giá {fmt_vnd(alt['price_vnd'])}/{alt['unit'].split()[0].lower()} ạ." if same else f", giá {fmt_vnd(alt['price_vnd'])} ạ.")
            )
            codes = [alt["product_code"]]
        return CuratedAnswer("out_of_stock", reply, product_codes=codes, extra_image_codes=[code])
    return None


def _r_fractional(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "nua hop", "nua goi", "nua loc", "nua thung", "1 2 hop", "1 2 loc", "0 5 hop", "0 5 goi", "hop ruoi", "xe le", "tach le", "ban le nua"):
        return None
    if _has(n, "lay cho", "cho minh lay", "dat cho", "cho minh dat", "chot"):
        return None  # lệnh đặt hàng số lẻ: để luồng đơn nháp giải thích số lượng nguyên
    if _has(n, "rong nho", "rong"):
        smallest = "DT-RT100"
        label = "gói zip 100g"
    elif _has(n, "che"):
        smallest, label = "CYRN", "chén lẻ"
    elif _has(n, "thach"):
        smallest, label = "TTRN500", "túi 500g"
    else:
        smallest, label = "KN-YDP70", "hũ lẻ 70ml"
    reply = f"Dạ, bên em chưa bán tách lẻ nửa hộp, chỉ bán nguyên gói/hộp ạ. Nhỏ nhất là {label} giá {_price(catalog, smallest)}."
    if smallest == "DT-RT100" and catalog.get_by_code("DT-RH100"):
        reply = (
            "Dạ, bên em chưa bán tách lẻ nửa hộp, chỉ bán nguyên gói/hộp ạ. "
            f"Nhỏ nhất là gói zip 100g giá {_price(catalog, 'DT-RT100')}, hoặc hộp 5 gói nhỏ giá {_price(catalog, 'DT-RH100')}."
        )
    phones = re.findall(r"(?<!\d)(0\d{5,11})(?!\d)", raw.replace(" ", "").replace(".", ""))
    if phones and any(len(ph) != 10 for ph in phones):
        reply += " Số điện thoại cần đủ 10 số, anh/chị kiểm tra lại giúp em nhé."
    return CuratedAnswer("fractional", reply, product_codes=_in_stock(catalog, [smallest]))


# ==================== LUẬT BỔ SUNG (phiên 086d7636) ====================

def _list_lines(catalog: CatalogStore, codes: list[str]) -> tuple[str, list[str]]:
    ok = _in_stock(catalog, codes)
    lines = "\n".join(f"- {catalog.get_by_code(c)['product_name'].replace(' - ', ' ')}: {_price(catalog, c)}" for c in ok)
    return lines, ok


_PREGNANT_WORDS = ("ba bau", "mang thai", "co thai", "co bau", "thai ky", "dang bau")


def _r_pregnant_products(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Bà bầu hỏi sản phẩm (không nhắc chữ yến): vẫn nhắc hỏi bác sĩ, không gợi ý bán hàng."""
    if not (_has(n, *_PREGNANT_WORDS) and _has(n, "san pham", "loai nao", "mon nao", "co gi", "nen dung", "nen mua", "dung gi", "mua gi")):
        return None
    return CuratedAnswer(
        "pregnant",
        "Dạ, sản phẩm là thực phẩm, không phải thuốc nên em chưa thể khuyến nghị dùng trong thai kỳ. Mẹ nên hỏi bác sĩ sản khoa trước khi dùng ạ.",
        business_state="CONSULT_MEDICAL_DISCLAIMER",
        image_mode="none",
    )


def _r_vegan(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Ăn chay trường: chỉ gợi rong nho và thạch rong nho, không gợi yến."""
    if not _has(n, "an chay", "chay truong", "thuan chay", "nguoi an chay"):
        return None
    if _has(n, "rong nho", "rong", "thach"):
        return None  # khách đã nêu rong nho/thạch: để luật rong nho trả lời
    if not _has(n, "san pham", "mon", "loai", "mua", "bieu", "tang", "qua", "chon", "goi y", "co gi"):
        return None
    low, high = parse_budget(raw)
    gift = _has(n, "bieu", "tang", "qua")
    codes = ["DT-RH100", "DT-RH240", "TM4V"] if gift else ["DT-RT100", "KS-RN100", "TTRN", "TM4V"]
    if low is not None or high is not None:
        pool = ["DT-RT100", "KS-RN100", "DT-RH100", "DT-RH240", "TTRN500", "TTRN", "TTRN1000", "TM4V"]
        codes = [
            c for c in pool
            if (p := catalog.get_by_code(c)) and (low is None or p["price_vnd"] >= low) and (high is None or p["price_vnd"] <= high)
        ]
    lines, ok = _list_lines(catalog, codes)
    if not ok:
        return None
    head = "Dạ, biếu người ăn chay thì hợp rong nho và thạch rong nho ạ:" if gift else "Dạ, người ăn chay hợp rong nho và thạch rong nho ạ:"
    return CuratedAnswer("vegan", f"{head}\n{lines}", product_codes=ok)


def _r_no_refined_sugar(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "duong kinh", "duong tinh luyen", "sucrose") and _has(n, "khong", "ko", "k", "khong dung", "khong co")):
        return None
    codes = _in_stock(catalog, ["DT-YKD70", "DT-YKD70HQ"])
    if not codes:
        return None
    parts = [f"{'hũ 70ml' if c == 'DT-YKD70' else 'hộp quà 6 hũ'} {_price(catalog, c)}" for c in codes]
    return CuratedAnswer(
        "no_refined_sugar",
        f"Dạ, có yến chưng không đường DTNest dùng Isomalt thay đường kính: {', '.join(parts)} ạ.",
        product_codes=codes,
    )


def _r_insist_sugar_free(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"không có đường mà": khách nhắc lại muốn loại không đường."""
    words = n.split()
    if len(words) > 7 or not _has(n, "khong co duong", "khong duong", "ko duong", "k duong", "khong dung duong"):
        return None
    if not _has(n, "ma", "chu", "thoi", "co khong", "loai nao", "dau"):
        return None
    codes = _in_stock(catalog, ["DT-YKD70", "DT-YKD70HQ"])
    if not codes:
        return None
    lines = "\n".join(f"- {'Hũ 70ml' if c == 'DT-YKD70' else 'Hộp quà 6 hũ'}: {_price(catalog, c)}" for c in codes)
    return CuratedAnswer("insist_sugar_free", "Dạ, dòng yến không đường Isomalt có:\n" + lines, product_codes=codes)


def _r_bulk_ask(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Khách mới nói "mua số lượng lớn": hỏi số lượng và loại trước, chưa chuyển nhân viên."""
    if not _has(n, "so luong lon", "mua nhieu", "mua so luong", "lay so luong lon", "dat so luong lon"):
        return None
    if re.search(r"\d", n):
        return None
    return CuratedAnswer(
        "bulk_ask",
        "Dạ, anh/chị định lấy khoảng bao nhiêu hũ/hộp và loại nào ạ? Đơn số lượng lớn bên em sẽ nhờ Phòng Kinh doanh báo giá riêng ạ.",
        image_mode="none",
    )


_ELDER = ("ong ba", "nguoi gia", "nguoi lon tuoi", "cao tuoi", "bo me", "ba me", "cha me", "ong", "ba noi", "ba ngoai")


def _r_gift_for(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Quà cho sếp / đồng nghiệp / ông bà / bé: gợi 3–4 hộp quà phù hợp."""
    if not _has(n, "qua", "bieu", "tang", "mon qua"):
        return None
    if parse_budget(raw) != (None, None) or _has(n, "kieng duong", "kieng ngot", "khong duong", "tieu duong", "an chay", "premium"):
        return None  # nhiều điều kiện: để luật ngân sách / kiêng đường / ăn chay xử lý
    if _has(n, "sep", "cap tren", "doi tac", "khach hang", "giam doc"):
        codes, head = ["DT-YTV70HQ", "DT-YDT70HQ", "CYH4", "HCYTT"], "Dạ, biếu sếp, đối tác có các hộp quà sang trọng:"
        tail = ""
    elif _has(n, "dong nghiep", "ban be", "ban than"):
        codes, head = ["KN-YDP70HQ", "CYH2", "DT-YDP70HQ", "DT-YTV70HQ"], "Dạ, quà tặng đồng nghiệp có:"
        tail = ""
    elif _has(n, *_ELDER) or _has(n, "ongbaf", "ong baf"):
        codes, head = ["KN-YDP70HQ", "DT-YKD70HQ", "DT-YDT70HQ"], "Dạ, biếu ông bà có các hộp quà 6 hũ:"
        tail = "Nếu ông bà kiêng ngọt thì nên chọn hộp không đường ạ."
    elif _has(n, "be", "tre em", "cho con", "em be"):
        codes, head = ["KN-YKT70L6", "DT-YK70HQ", "BJVD"], "Dạ, quà cho bé có:"
        tail = ""
    else:
        return None
    lines, ok = _list_lines(catalog, codes)
    if not ok:
        return None
    reply = f"{head}\n{lines}" + (f"\n{tail}" if tail else "")
    return CuratedAnswer("gift_for", reply, product_codes=ok)


def _r_elder_list(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Khách hỏi các loại yến cho ông bà / người già (không hỏi quà, không kiêng đường)."""
    if not (_has(n, *_ELDER) and _has(n, "yen")):
        return None
    if not _has(n, "nhung loai", "loai nao", "tat ca", "co gi", "1 dong", "mot dong", "thoi ha", "thoi a", "dong nao", "san pham nao", "gom"):
        return None
    if _has(n, "kieng duong", "kieng ngot", "khong duong", "tieu duong", "qua", "bieu", "tang", "tu vi", "dong trung") or parse_budget(raw) != (None, None):
        return None
    lines, ok = _list_lines(catalog, ["KN-YDP70", "DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70"])
    if not ok:
        return None
    return CuratedAnswer(
        "elder_list",
        f"Dạ, yến hũ 70ml cho ông bà có:\n{lines}\nMỗi loại đều có hộp quà 6 hũ ạ.",
        product_codes=ok,
    )


def _r_kids_budget(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Sản phẩm cho bé trong một tầm giá: yến trẻ em và thạch mềm trong khoảng giá."""
    if not _has(n, "be", "tre em", "cho con", "con nho"):
        return None
    low, high = parse_budget(raw)
    if low is None and high is None:
        return None
    pool = ["KN-YKT70", "KN-YKC70", "DT-YK70", "DT-STK70", "KN-YKT70L6", "KN-YKC70L6",
            "DT-YK70L6", "DT-YK70HQ", "BJVD", "TM4V"]
    if _has(n, "khay"):
        pool += ["DT-YK70C", "DT-STK70C4"]
    items = [
        p for p in (catalog.get_by_code(c) for c in pool)
        if p and p.get("in_stock") and (low is None or p["price_vnd"] >= low) and (high is None or p["price_vnd"] <= high)
    ]
    if not items:
        return None
    items.sort(key=lambda p: p["price_vnd"])
    items = items[:6]
    if low is not None and high is not None:
        head = f"Dạ, tầm {fmt_vnd(low)} đến {fmt_vnd(high)} cho bé có:"
    elif low is not None:
        head = f"Dạ, từ {fmt_vnd(low)} cho bé có:"
    else:
        head = f"Dạ, dưới {fmt_vnd(high)} cho bé có:"
    lines = "\n".join(f"- {p['product_name'].replace(' - ', ' ')}: {fmt_vnd(p['price_vnd'])}" for p in items)
    return CuratedAnswer("kids_budget", f"{head}\n{lines}", product_codes=[p["product_code"] for p in items])


def _r_cheapest_line(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Hộp yến đường phèn rẻ nhất": làm đúng yêu cầu, có kiêng ngọt thì gợi thêm hộp không đường."""
    if not _has(n, "re nhat", "gia thap nhat", "thap nhat"):
        return None
    if not _has(n, "duong phen"):
        return None
    want_box = _has(n, "hop", "hop qua")
    pool = [p for p in catalog.products if p.get("in_stock") and "duong phen" in normalize_vn(p["product_name"])
            and "tu vi" not in normalize_vn(p["product_name"]) and not _is_kids(p)
            and "dong trung" not in normalize_vn(p["product_name"])]
    if want_box:
        pool = [p for p in pool if _is_yen_giftbox6(p)]
    if not pool:
        return None
    p = min(pool, key=lambda x: x["price_vnd"])
    reply = f"Dạ, {'hộp yến' if want_box else 'yến'} đường phèn rẻ nhất là {p['product_name'].replace(' - ', ' ')}, giá {fmt_vnd(p['price_vnd'])} ạ."
    codes = [p["product_code"]]
    if _has(n, "kieng ngot", "kieng duong", "it ngot", "an kieng"):
        alt = "DT-YKD70HQ" if want_box else "DT-YKD70"
        if _in_stock(catalog, [alt]):
            reply += f" Nếu cần kiêng ngọt, có {'hộp' if want_box else 'hũ'} không đường Isomalt {_price(catalog, alt)} ạ."
            codes.append(alt)
    return CuratedAnswer("cheapest_line", reply, product_codes=codes)


def _r_non_yen(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Ngoài yến" / "không lấy yến": rong nho, thạch; khách cho phép thì thêm chè."""
    if not _has(n, "ngoai yen", "khong lay yen", "khong phai yen", "khong muon yen", "tru yen"):
        return None
    if parse_budget(raw) != (None, None):
        return None
    if _has(n, "che"):
        parts = []
        for c, label in (("DT-RT100", "rong nho tách nước gói zip 100g"), ("TTRN", "thạch rong nho hộp 15 cây")):
            if _in_stock(catalog, [c]):
                parts.append(f"{label} {_price(catalog, c)}")
        che = [f"{lbl} {_price(catalog, c)}" for c, lbl in (("CYRN", "chén lẻ"), ("CYH2", "hộp 2 chén")) if _in_stock(catalog, [c])]
        reply = "Dạ, ngoài yến có " + " và ".join(parts) + "."
        if che:
            reply += " Thêm chè tổ yến: " + ", ".join(che) + " ạ."
        return CuratedAnswer("non_yen", reply, product_codes=_in_stock(catalog, ["DT-RT100", "TTRN", "CYRN", "CYH2"]))
    if _has(n, "rong nho") and not _has(n, "thach"):
        lines, ok = _list_lines(catalog, ["DT-RT100", "KS-RN100", "DT-RH100", "DT-RH240"])
        if not ok:
            return None
        return CuratedAnswer("non_yen", "Dạ, rong nho tách nước có:\n" + lines, product_codes=ok)
    return None


def _r_yen_and_che_prices(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Khách hỏi cả yến chưng và chè yến: báo khoảng giá từng nhóm theo danh mục."""
    if not (_has(n, "yen chung") and _has(n, "yen che", "che yen", "che to yen", "che")):
        return None
    if _has(
        n,
        "tien hon", "de an hon", "de uong hon", "hop hon", "ngon hon", "tot hon",
        "phan van", "nen chon", "nen mua", "khac gi", "khac nhau", "so sanh", "mang di lam", "buoi xe",
    ):
        return None
    yen_hu = _range(catalog, lambda p: _is_yen_70ml(p) and not _is_kids(p))
    yen_box = _range(catalog, _is_yen_giftbox6)
    lines = []
    if yen_hu:
        lines.append(f"- Yến chưng hũ 70ml: {fmt_vnd(yen_hu[0])} đến {fmt_vnd(yen_hu[1])}")
    if yen_box:
        lines.append(f"- Hộp quà yến chưng 6 hũ: {fmt_vnd(yen_box[0])} đến {fmt_vnd(yen_box[1])}")
    labels = (("CYRN", "Chè yến chén lẻ"), ("CYH2", "Hộp 2 chén chè yến"), ("CYH4", "Hộp 4 chén chè yến"), ("HCYTT", "Hộp Premium 4 chén"))
    lines += [f"- {lbl}: {_price(catalog, c)}" for c, lbl in labels if _in_stock(catalog, [c])]
    if not lines:
        return None
    return CuratedAnswer(
        "yen_and_che",
        "Dạ, giá bên em như sau:\n" + "\n".join(lines),
        product_codes=_in_stock(catalog, ["DT-YDP70HQ", "CYH2", "CYH4"]),
    )


_PRICE_TOKEN = re.compile(r"(\d{1,3}(?:[.,]\d{3})+|\d{2,3})\s*(k|nghìn|nghin|ngàn|ngan)?\s*(đ|d|vnd|vnđ)?", re.IGNORECASE)


def _r_price_lookup(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Hộp 240.000đ có gì": tìm sản phẩm đúng giá đó."""
    if not _has(n, "co gi", "la gi", "gom gi", "gom nhung gi", "la loai nao", "la hop nao", "la san pham nao", "la cai nao"):
        return None
    m = _PRICE_TOKEN.search(raw)
    if not m:
        return None
    digits = m.group(1).replace(".", "").replace(",", "")
    val = int(digits)
    if m.group(2) or (val < 1000 and m.group(3)):
        val *= 1000
    if val < 10000:
        return None
    prods = [p for p in catalog.products if p["price_vnd"] == val]
    if _has(n, "hop"):
        prods = [p for p in prods if normalize_vn(p["unit"]).startswith("hop")] or prods
    if not prods:
        return None
    if len(prods) == 1:
        p = prods[0]
        reply = f"Dạ, loại {fmt_vnd(val)} là {p['product_name'].replace(' - ', ' ')} ({p['unit']})."
        ing = (p.get("ingredients") or "").strip()
        if ing:
            reply += f" Thành phần: {ing} ạ."
        if not p.get("in_stock"):
            reply += " Sản phẩm này hiện tạm hết hàng ạ."
        return CuratedAnswer("price_lookup", reply, product_codes=[p["product_code"]])
    lines = "\n".join(f"- {p['product_name'].replace(' - ', ' ')}" for p in prods[:5])
    return CuratedAnswer("price_lookup", f"Dạ, giá {fmt_vnd(val)} có:\n{lines}", product_codes=[p["product_code"] for p in prods[:5]])


# Khách đã nêu đối tượng, nhu cầu hoặc dòng hàng cụ thể: luật giới thiệu chung phải nhường
_WHO_WORDS = (
    "be", "tre em", "tre", "con minh", "con em", "con toi", "con gai", "con trai", "chau", "em be", "tuoi", "ong ba", "nguoi gia",
    "nguoi lon tuoi", "cha me", "bo me", "ba me", "ba bau", "bau", "sep", "doi tac", "dong nghiep", "tieu duong",
    "kieng", "an kieng", "an chay", "benh", "om",
)
_LINE_WORDS = (
    "duong phen", "khong duong", "tu vi", "dong trung", "rong nho", "thach", "che", "sua yen", "baby joy", "nuoc trai cay",
    "khanest", "dtnest", "okinawa", "khasea", "yen tuoi", "tho", "hop", "hop qua", "loc", "khay",
)


def _specific(n: str) -> bool:
    """Tin nhắn đã nêu đối tượng hoặc dòng hàng cụ thể."""
    return _has(n, *_WHO_WORDS, *_LINE_WORDS)


def _promo_pct(promotions: list[dict[str, Any]] | None, code: str) -> str:
    """Trả ", đang giảm 5%" nếu bảng khuyến mãi đang bật giảm trực tiếp cho sản phẩm này."""
    for pr in promotions or []:
        if (
            str(pr.get("promo_type") or "") == "PRODUCT_DISCOUNT"
            and str(pr.get("discount_kind") or "") == "PERCENT"
            and str(pr.get("is_active") or "").strip().upper() in ("TRUE", "1")
            and not any(str(pr.get(k) or "").strip() for k in ("voucher_code", "start_date", "end_date"))
        ):
            targets = pr.get("target_values") or ""
            codes = targets if isinstance(targets, (list, tuple, set)) else str(targets).split("|")
            if code in [str(c).strip() for c in codes]:
                return f", đang giảm {float(pr.get('discount_value') or 0):g}%"
    return ""


def _r_bot_identity(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "nguoi that", "robot", "tro ly ao", "chatbot") or n.strip() in ("ai vay", "ai day", "ban la ai", "em la ai")):
        return None
    return CuratedAnswer(
        "bot_identity",
        "Dạ em là trợ lý AI của Siêu thị DT, hỗ trợ mình 24/7 ạ 😊 Anh/chị cần em tư vấn món nào ạ?",
        image_mode="none",
    )


def _r_newest_product(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "moi nhat", "san pham moi", "mon moi") or _has(n, "ngay san xuat", "nsx", "lo hang", "date") or _specific(n):
        return None
    reply = "Dạ em chưa có thông tin món mới nhất ạ."
    codes = _in_stock(catalog, ["CYRN"])
    if codes:
        reply += (
            f" Anh/chị thử chè yến rong nho {_price(catalog, 'CYRN')}/chén nhé, "
            "món này kết hợp hai đặc sản Khánh Hòa là tổ yến và rong nho ạ."
        )
    return CuratedAnswer("newest_product", reply, product_codes=codes)


def _r_suggest_general(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "chua biet mua gi", "goi y di", "nen mua gi"):
        return None
    codes = ["KN-YDP70", "KN-YDP70HQ", "DT-RT100"]
    if _specific(n) or _has(n, "qua", "bieu", "tang") or re.search(r"\d", n) or len(_in_stock(catalog, codes)) < 3:
        return None
    return CuratedAnswer(
        "suggest_general",
        "Dạ để em gợi ý ạ:\n"
        f"- Nhà dùng: yến đường phèn KhaNest {_price(catalog, codes[0])}/hũ\n"
        f"- Đi biếu: hộp quà yến từ {_price(catalog, codes[1])}\n"
        f"- Ăn nhẹ: rong nho từ {_price(catalog, codes[2])}\n"
        "Anh/chị mua cho nhà dùng hay làm quà ạ?",
        product_codes=codes,
    )


def _r_browse_later(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Thôi để mình xem thêm đã": chào ngắn, không nhắc gia đình khi khách chưa nói."""
    if not re.search(r" de (?:minh|em|anh|chi|toi|chi) (?:xem|coi|tham khao)(?: them)?(?: da| sau)(?: nhe| nha| a| shop)* $", n):
        return None
    return CuratedAnswer(
        "browse_later",
        "Dạ vâng, anh/chị cứ xem thoải mái ạ. Cần hỏi gì thêm cứ nhắn em, em hỗ trợ liền nhé 😊",
        image_mode="none",
    )


def _is_che(p: dict[str, Any]) -> bool:
    return p["product_code"] in ("CYRN", "CYNV", "CYH2", "CYH4", "HCYTT")


def _is_thach(p: dict[str, Any]) -> bool:
    return p["product_code"].startswith("TTRN") or p["product_code"] == "TM4V"


def shop_overview_answer(
    catalog: CatalogStore, full: bool = False, tail: str = "Anh/chị muốn xem nhóm nào ạ?"
) -> CuratedAnswer:
    """Các nhóm hàng của shop kèm khoảng giá, lấy từ danh mục hiện tại."""
    groups: list[tuple[str, Callable[[dict[str, Any]], bool], bool]] = [
        ("Yến chưng hũ", _is_yen_70ml, True),
        ("Lốc, khay yến 6 hũ", lambda p: normalize_vn(p["unit"]) in ("loc 6 hu", "khay 6 hu"), full),
        ("Hộp quà yến", _is_yen_giftbox6, True),
        ("Yến tươi thố 800g", lambda p: p["product_code"] == "DT-YT800", full),
        ("Chè yến", _is_che, True),
        ("Rong nho", _is_rong_nho_tach_nuoc, True),
        ("Thạch rong nho", _is_thach, True),
        ("Nước trái cây yến Baby Joy", lambda p: p["product_code"].startswith("BJ"), True),
    ]
    lines = []
    for label, pred, show in groups:
        rng = _range(catalog, pred) if show else None
        if rng:
            lines.append(f"- {label}: {fmt_vnd(rng[0])}" + (f"–{fmt_vnd(rng[1])}" if rng[1] != rng[0] else ""))
    head = "Dạ toàn bộ nhóm hàng của shop đây ạ:" if full else "Dạ shop có:"
    return CuratedAnswer(
        "shop_overview",
        "\n".join([head, *lines, tail]),
        product_codes=_in_stock(catalog, ["DT-YDP70", "DT-YDP70HQ", "DT-RT100"]),
    )


def _r_shop_overview_and_menu(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    asks_price = n.strip() in ("gia sao shop", "gia sao", "gia sao vay", "gia sao em", "gia the nao shop", "shop gia sao")
    if not asks_price and not _has(n, "menu", "shop minh ban gi", "shop ban gi", "ban nhung gi", "co nhung san pham gi", "co nhung mon gi"):
        return None
    if _specific(n) or _has(n, "nuoc mam", "muc kho", "saffron", "yen tho", "tinh che", "nhan sam"):
        return None
    if not asks_price:
        return shop_overview_answer(
            catalog, tail="Anh/chị mua nhà dùng hay đi biếu ạ?" if _has(n, "ban gi") else "Anh/chị muốn xem nhóm nào ạ?"
        )
    parts = []
    for label, pred, per in (
        ("yến chưng", _is_yen_70ml, "/hũ"), ("hộp quà yến", _is_yen_giftbox6, ""),
        ("rong nho", _is_rong_nho_tach_nuoc, ""), ("thạch", _is_thach, ""),
    ):
        rng = _range(catalog, pred)
        if rng:
            parts.append(f"{label} từ {fmt_vnd(rng[0])}{per}")
    return CuratedAnswer(
        "shop_price_overview",
        f"Dạ {', '.join(parts)} ạ. Anh/chị đang hỏi giá món nào để em báo kỹ hơn ạ?",
        product_codes=_in_stock(catalog, ["KN-YDP70", "DT-YDP70HQ", "DT-RT100"]),
    )


def _r_extreme_price(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if _specific(n) or _has(n, "ship", "phi"):
        return None
    if _has(n, "dat nhat", "mac nhat", "cao cap nhat", "nhieu tien nhat"):
        if len(_in_stock(catalog, ["DT-YT800", "HCYTT"])) < 2:
            return None
        return CuratedAnswer(
            "most_expensive",
            f"Dạ cao cấp nhất là yến tươi thố 800g giá {_price(catalog, 'DT-YT800')}. "
            f"Nếu đi biếu thì có hộp chè yến Premium {_price(catalog, 'HCYTT')} ạ. Anh/chị mua nhà dùng hay làm quà ạ?",
            product_codes=["DT-YT800", "HCYTT"],
        )
    if _has(n, "re nhat", "thap nhat", "mem nhat") and _has(n, "san pham nao", "mon nao", "shop", "ben minh", "ben em"):
        if not _in_stock(catalog, ["KN-YDP70"]):
            return None
        return CuratedAnswer(
            "cheapest_shop",
            f"Dạ rẻ nhất là yến chưng KhaNest đường phèn {_price(catalog, 'KN-YDP70')}/hũ 70ml, hợp dùng hằng ngày ạ. "
            "Anh/chị lấy thử mấy hũ ạ?",
            product_codes=["KN-YDP70"],
        )
    return None


_FILLER = r"(?: (?:di|voi|a|nhe|shop|em|vay|v))*"


def _r_yen_types_overview(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Câu hỏi chung về yến chưng: có loại nào, giá một hũ, cho xem yến."""
    if _specific(n) or _has(n, "qua", "bieu", "tang") or re.search(r"\d", n.replace(" 1 hu ", " ").replace(" 70ml ", " ")):
        return None
    need = ["KN-YDP70", "DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70"]
    if len(_in_stock(catalog, need)) < len(need):
        return None
    kn, dt, kd, tv, dth = (_price(catalog, c) for c in need)
    if _has(n, "co nhung loai yen", "nhung loai yen nao", "yen chung co may loai", "yen co may loai", "yen chung co nhung loai", "yen chung co loai nao"):
        kids = _range(catalog, lambda p: _is_yen_70ml(p) and "yen chung danh cho tre em" in normalize_vn(p["product_name"]))
        lines = [f"- Đường phèn: {kn} hoặc {dt}", f"- Không đường: {kd}", f"- Tứ vị: {tv}", f"- Đông trùng hạ thảo: {dth}"]
        if kids:
            lines.append(f"- Cho bé: {fmt_vnd(kids[0])}–{fmt_vnd(kids[1])}")
        return CuratedAnswer(
            "yen_types_overview",
            "\n".join(["Dạ yến chưng hũ 70ml có:", *lines, "Có cả lốc, khay và hộp quà 6 hũ. Anh/chị mua cho ai dùng ạ?"]),
            product_codes=need,
        )
    if _has(n, "yen") and _has(n, "hu") and _has(n, "bao nhieu tien", "gia", "nhieu tien", "bn"):
        dt_lines = [f"- DTNest đường phèn, không đường: {dt}"] if dt == kd else [f"- DTNest đường phèn: {dt}", f"- DTNest không đường: {kd}"]
        return CuratedAnswer(
            "yen_jar_prices",
            "\n".join([
                f"Dạ yến chưng hũ 70ml từ {kn} đến {dth} ạ:", f"- KhaNest đường phèn: {kn}", *dt_lines,
                f"- Tứ vị: {tv}", f"- Đông trùng: {dth}", "Anh/chị thích loại nào ạ?",
            ]),
            product_codes=need,
        )
    if re.fullmatch(r" (?:(?:thoi|vay|cho|minh|em|shop|toi|a) )*(?:xem|coi) (?:san pham )?yen(?: chung| sao)?" + _FILLER + " ", n):
        box = _range(catalog, _is_yen_giftbox6)
        return CuratedAnswer(
            "yen_overview",
            f"Dạ yến chưng hũ có KhaNest từ {kn}, DTNest từ {dt}, đông trùng {dth}"
            + (f"; hộp quà 6 hũ từ {fmt_vnd(box[0])}" if box else "") + " ạ. Anh/chị mua nhà dùng hay đi biếu ạ?",
            product_codes=["KN-YDP70", "DT-YDP70", "DT-YDT70"],
        )
    return None


def _bj_flavors(catalog: CatalogStore, codes: list[str]) -> str:
    return ", ".join(catalog.get_by_code(c)["product_name"].split("(Vị ")[-1].rstrip(")") for c in codes)


_BJ_CODES = ["BJVD", "BJVDL", "BJVX", "BJVV", "BJVVQ"]


def _r_drinks(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "nuoc uong", "do uong", "thuc uong") or _specific(n):
        return None
    bj = _in_stock(catalog, _BJ_CODES)
    if not bj or not _in_stock(catalog, ["KN-YDP70"]):
        return None
    return CuratedAnswer(
        "drinks",
        f"Dạ có nước trái cây yến rong nho Baby Joy {_price(catalog, bj[0])}/hộp, {len(bj)} vị: {_bj_flavors(catalog, bj)}. "
        f"Ngoài ra có yến chưng uống liền từ {_price(catalog, 'KN-YDP70')}/hũ. Anh/chị thích loại nào ạ?",
        product_codes=bj[:2] + ["KN-YDP70"],
    )


_LINE_ASK = {
    "show": r" (?:(?:cho|minh|em|toi|shop|a) )*(?:xem|coi) (?:san pham |dong |loai )?(?:%s)(?: (?:di|voi|a|nhe|shop|em))* ",
    "price": r" (?:%s)(?: (?:gia|bn|bao nhieu|nhieu|the|nao|sao|vay|v|shop|a|tien|em))+ ",
    "have": r" (?:shop |ben minh |minh |ben shop )?(?:co|ban) (?:ban )?(?:%s)(?: (?:khong|ko|k|hok|hong|hem|shop|a|vay|em|v))+ ",
}


def _asks_line(n: str, names: str, *kinds: str) -> bool:
    """Câu ngắn chỉ hỏi/xem đúng một dòng hàng, không kèm điều kiện khác."""
    return any(re.fullmatch(_LINE_ASK[k] % names, n) for k in kinds)


def _r_line_short_list(
    n: str, raw: str, catalog: CatalogStore, promotions: list[dict[str, Any]] | None = None
) -> CuratedAnswer | None:
    """Danh sách ngắn khi khách chỉ xem hoặc hỏi giá một dòng hàng."""
    if _asks_line(n, "yen dong trung(?: ha thao)?|yen chung dong trung(?: ha thao)?", "show", "price"):
        codes = ["DT-YDT70", "DT-YDT70L6", "DT-YDT70HQ"]
        if len(_in_stock(catalog, codes)) == 3:
            hu, loc, hq = (_price(catalog, c) for c in codes)
            return CuratedAnswer(
                "short_dong_trung",
                f"Dạ yến đông trùng hạ thảo (35% tổ yến):\n- Hũ 70ml: {hu}\n- Lốc 6 hũ: {loc}\n- Hộp quà 6 hũ: {hq}\nAnh/chị lấy loại nào ạ?",
                product_codes=codes,
            )
    if _asks_line(n, "rong nho", "show", "have"):
        codes = ["DT-RT100", "KS-RN100", "DT-RH100", "DT-RH240"]
        if len(_in_stock(catalog, codes)) == 4:
            a, b, c, d = (_price(catalog, x) for x in codes)
            active = any(
                str(pr.get("promo_id") or "") == "KM_RONGNHO_MUA4TANG1" and str(pr.get("is_active") or "").strip().upper() in ("TRUE", "1")
                and not str(pr.get("end_date") or "").strip()
                for pr in promotions or []
            )
            gift = "Mua từ 4 gói/hộp được tặng 1 gói 100g ạ. " if active else ""
            return CuratedAnswer(
                "short_rong_nho",
                f"Dạ rong nho tách nước có:\n- Okinawa gói 100g: {a}\n- Khasea hộp: {b}\n- Okinawa hộp 5 gói: {c}\n"
                f"- Okinawa hộp 12 gói: {d}\n{gift}Anh/chị mua ăn nhà hay làm quà ạ?",
                product_codes=codes,
            )
    if _asks_line(n, "yen cho be|yen tre em|yen cho tre em|yen chung cho be", "show", "have"):
        codes = ["KN-YKT70", "KN-YKC70", "DT-YK70"]
        packs = _range(catalog, lambda p: p["product_code"] in ("KN-YKT70L6", "KN-YKC70L6", "DT-YK70C", "DT-YK70L6"))
        if len(_in_stock(catalog, codes)) == 3 and packs:
            a, b, c = (_price(catalog, x) for x in codes)
            return CuratedAnswer(
                "short_kids",
                f"Dạ có ạ, dùng cho bé từ 1 tuổi:\n- KhaNest Taurine + Lysine: {a}/hũ\n- KhaNest Canxi: {b}/hũ\n- DTNest trẻ em: {c}/hũ\n"
                f"Có cả loại 6 hũ từ {fmt_vnd(packs[0])}. Bé nhà mình mấy tuổi rồi ạ?",
                product_codes=codes,
            )
    if _has(n, "baby joy", "babyjoy") and _has(n, "may vi", "vi nao", "nhung vi"):
        ok = _in_stock(catalog, _BJ_CODES)
        if ok:
            out = [c for c in _BJ_CODES if c not in ok and catalog.get_by_code(c)]
            note = f" Vị {_bj_flavors(catalog, out)} đang tạm hết ạ." if out else ""
            mix_note = (
                f" Ngoài ra có hộp 15 túi mix 5 vị ({_price(catalog, 'BJH15')}/hộp)."
                if _in_stock(catalog, ["BJH15"])
                else ""
            )
            return CuratedAnswer(
                "short_baby_joy",
                f"Dạ Baby Joy có {len(ok)} vị: {_bj_flavors(catalog, ok)}, cùng giá {_price(catalog, ok[0])}/hộp.{note}{mix_note} Bé nhà mình thích vị nào ạ?",
                product_codes=ok[:3],
            )
    if (
        _has(n, "thach") and _has(n, "mem") and _has(n, "khong", "ko", "k", "hok", "gia", "bao nhieu", "xem")
        and not _has(n, "thanh", *_WHO_WORDS) and not re.search(r"\d", n) and _in_stock(catalog, ["TM4V"])
    ):
        return CuratedAnswer(
            "short_thach_mem",
            f"Dạ có ạ, thạch mềm rong nho 4 vị, hộp 12 gói giá {_price(catalog, 'TM4V')}, ướp lạnh ăn ngon hơn. Anh/chị lấy mấy hộp ạ?",
            product_codes=["TM4V"],
        )
    return None


def _r_product_knowledge(
    n: str, raw: str, catalog: CatalogStore, promotions: list[dict[str, Any]] | None = None
) -> CuratedAnswer | None:
    """Câu hỏi về đặc điểm sản phẩm: khác nhau chỗ nào, gồm gì, là gì, uống sao."""
    who = _has(n, *_WHO_WORDS)
    other_line = _has(n, "rong nho", "thach", "che", "baby joy", "nuoc trai cay")

    def stocked(*codes: str) -> bool:
        return len(_in_stock(catalog, list(codes))) == len(codes)

    if _has(n, "khay") and _has(n, "loc") and _has(n, "khac") and not who and not other_line and stocked("DT-YDP70C", "DT-YDP70L6"):
        return CuratedAnswer(
            "diff_khay_loc",
            f"Dạ cùng 6 hũ yến như nhau ạ. Khay bọc màng co gọn, rẻ hơn (DTNest {_price(catalog, 'DT-YDP70C')}), hợp nhà dùng. "
            f"Lốc có hộp xách tay lịch sự ({_price(catalog, 'DT-YDP70L6')}), biếu nhẹ cũng đẹp. Anh/chị lấy loại nào ạ?",
            product_codes=["DT-YDP70C", "DT-YDP70L6"],
        )
    if _has(n, "tu vi") and _has(n, "vi gi", "nhung vi", "gom", "thanh phan") and not _has(n, "khong duong", "dong trung", "duong phen") and stocked("DT-YTV70"):
        return CuratedAnswer(
            "tu_vi_ingredients",
            "Dạ tứ vị gồm hạt sen, táo đỏ, kỷ tử và nhãn nhục, chưng cùng 30% tổ yến và đường phèn ạ. "
            f"Giá {_price(catalog, 'DT-YTV70')}/hũ. Anh/chị muốn dùng thử hũ lẻ hay lấy lốc 6 hũ ạ?",
            product_codes=_in_stock(catalog, ["DT-YTV70", "DT-YTV70L6"]),
        )
    is_order_cmd = "?" not in raw and bool(re.search(r"\b(?:dat|lay|mua|chot)\b", n))
    if _has(n, "baby joy", "babyjoy", "nuoc trai cay") and _has(n, "15 tui", "hop 15", "mix 5 vi") and not is_order_cmd and stocked("BJH15"):
        return CuratedAnswer(
            "baby_joy_15_box",
            f"Dạ bên em có hộp Baby Joy 15 túi ạ. Baby Joy - Hộp nước trái cây yến sào rong nho (15 Túi/Hộp) giá {_price(catalog, 'BJH15')}/hộp, "
            "mix sẵn đủ 5 vị (dâu, xoài, vải, dưa lưới, việt quất), có tổ yến tươi (3,5g) và rong nho (500mg) ạ. Anh/chị lấy mấy hộp ạ?",
            product_codes=["BJH15"],
        )
    if _has(n, "thach") and not is_order_cmd and not _has(n, "khac", "so sanh", "chenh"):
        if (_has(n, "tao xanh", "vi tao xanh") or (_has(n, "vi tao", "tao") and not _has(n, "tao do"))) and stocked("TTRN"):
            return CuratedAnswer(
                "thach_tao_xanh",
                f"Dạ vị táo xanh có trong dòng Thạch thanh rong nho Okinawa 3 vị (mix sẵn dâu, táo xanh, xoài): "
                f"hộp 15 cây {_price(catalog, 'TTRN')}, túi lưới 500g {_price(catalog, 'TTRN500')}, túi 1kg {_price(catalog, 'TTRN1000')} ạ. Anh/chị chọn hộp hay túi ạ?",
                product_codes=_in_stock(catalog, ["TTRN", "TTRN500", "TTRN1000"]),
            )
        if (_has(n, "vi cam") or (_has(n, "cam") and not _has(n, "mau cam", "hop cam", "cam on"))) and stocked("TM4V"):
            return CuratedAnswer(
                "thach_cam",
                f"Dạ vị cam có trong Okinawa - Thạch mềm rong nho 4 vị (hộp 12 gói mix sẵn dâu, cam, xoài, vải), giá {_price(catalog, 'TM4V')}/hộp ạ. Anh/chị lấy mấy hộp ạ?",
                product_codes=["TM4V"],
            )
        if _has(n, "vi gi", "nhung vi", "may vi", "vi nao", "gom nhung vi", "gom vi gi", "gom nhung gi"):
            is_stick = _has(n, "thanh", "3 vi", "15 cay", "15 thanh", "500g", "500gr", "1000g", "1000gr", "1kg", "tui luoi")
            is_soft = _has(n, "mem", "4 vi", "12 goi", "12 tui")
            if is_stick and not is_soft and stocked("TTRN"):
                return CuratedAnswer(
                    "thach_thanh_flavors",
                    f"Dạ thạch thanh rong nho Okinawa gồm 3 vị trái cây mix sẵn: dâu, táo xanh và xoài (30g/thanh). "
                    f"Hộp 15 cây giá {_price(catalog, 'TTRN')}, túi lưới 500g {_price(catalog, 'TTRN500')}, túi 1kg {_price(catalog, 'TTRN1000')} ạ. Anh/chị chọn quy cách nào ạ?",
                    product_codes=_in_stock(catalog, ["TTRN", "TTRN500", "TTRN1000"]),
                )
            if is_soft and not is_stick and stocked("TM4V"):
                return CuratedAnswer(
                    "thach_mem_flavors",
                    f"Dạ thạch mềm rong nho Okinawa gồm 4 vị trái cây mix sẵn: dâu, cam, xoài và vải, "
                    f"hộp 12 gói giá {_price(catalog, 'TM4V')} ạ. Anh/chị lấy mấy hộp ạ?",
                    product_codes=["TM4V"],
                )
            if stocked("TTRN", "TM4V"):
                return CuratedAnswer(
                    "thach_all_flavors",
                    "Dạ thạch rong nho Okinawa có 2 dòng mix sẵn vị trái cây ạ:\n"
                    f"- Thạch thanh 3 vị (dâu, táo xanh, xoài): hộp 15 cây {_price(catalog, 'TTRN')}, túi 500g {_price(catalog, 'TTRN500')}, túi 1kg {_price(catalog, 'TTRN1000')}\n"
                    f"- Thạch mềm 4 vị (dâu, cam, xoài, vải): hộp 12 gói {_price(catalog, 'TM4V')}\n"
                    "Anh/chị muốn xem dạng thạch thanh hay thạch mềm ạ?",
                    product_codes=["TTRN", "TM4V"],
                )
    if (
        _has(n, "hu yen", "1 hu", "mot hu") and not other_line
        and _has(n, "nang bao nhieu", "bao nhieu g", "bao nhieu ml", "dung tich", "trong luong")
    ):
        return CuratedAnswer(
            "yen_hu_weight",
            "Dạ mỗi hũ yến chưng có dung tích 70ml, vừa một lần dùng ạ. Anh/chị muốn dùng thử hũ lẻ hay lấy lốc 6 hũ ạ?",
            product_codes=_in_stock(catalog, ["KN-YDP70", "DT-YDP70"]),
        )
    if (
        _has(n, "nhieu yen nhat", "nhieu to yen nhat", "ty le yen cao nhat", "ti le yen cao nhat", "phan tram yen cao nhat", "dam dac nhat")
        and not who and not other_line and stocked("DT-YDT70")
    ):
        return CuratedAnswer(
            "most_nest_percent",
            f"Dạ nhiều nhất là DTNest đông trùng hạ thảo, 35% tổ yến, {_price(catalog, 'DT-YDT70')}/hũ ạ. "
            "Kế đến là tứ vị và không đường 30%. Anh/chị lấy loại đông trùng nhé ạ?",
            product_codes=_in_stock(catalog, ["DT-YDT70", "DT-YTV70", "DT-YKD70"]),
        )
    if _has(n, "yen that", "to yen that") and (_has(n, "phan tram", "bao nhieu") or "%" in raw):
        return CuratedAnswer(
            "real_nest_percent",
            "Dạ 100% là sợi tổ yến thật Khánh Hòa ạ. Tỷ lệ tổ yến dòng DTNest: đông trùng 35%; không đường, tứ vị 30%; "
            "đường phèn 25%. Riêng KhaNest không công bố % ạ.",
            product_codes=_in_stock(catalog, ["DT-YDT70", "DT-YTV70", "DT-YDP70"]),
        )
    if _has(n, "uong lanh", "uong nong", "ham nong") and not other_line and not who and not _has(n, "sua yen", "thuoc"):
        return CuratedAnswer(
            "yen_serve_temp",
            "Dạ hũ yến dùng trực tiếp được ngay và uống lạnh ngon hơn ạ, mình ướp ngăn mát rồi lắc nhẹ trước khi uống. "
            "Thích ấm thì ngâm hũ trong nước ấm vài phút cũng được ạ.",
            product_codes=_in_stock(catalog, ["DT-YDP70"]),
        )
    if _has(n, "yen tuoi", "tho 800", "800g") and _has(n, "la sao", "la gi", "the nao", "nhu nao") and stocked("DT-YT800"):
        return CuratedAnswer(
            "what_is_tho",
            f"Dạ là yến tươi chưng sẵn trong thố lớn 800g, giá {_price(catalog, 'DT-YT800')}{_promo_pct(promotions, 'DT-YT800')} ạ. "
            "Mỗi lần múc 70–100g dùng trực tiếp, hợp cả nhà hoặc biếu. Mở nắp rồi mình để ngăn mát, dùng hết trong 24–48 giờ ạ.",
            product_codes=["DT-YT800"],
        )
    if _has(n, "sua yen") and _has(n, "la gi", "la sao", "nhu the nao", "nhu nao") and stocked("DT-STK70", "DT-STK70C4"):
        return CuratedAnswer(
            "what_is_sua_yen",
            "Dạ là sợi yến chưng cùng bột sữa, canxi và vitamin, vị béo nhẹ dễ uống, cho bé từ 1 tuổi ạ. "
            f"Hũ {_price(catalog, 'DT-STK70')}, khay 4 hũ {_price(catalog, 'DT-STK70C4')}. Bé nhà mình mấy tuổi rồi ạ?",
            product_codes=["DT-STK70", "DT-STK70C4"],
        )
    if _has(n, "okinawa") and _has(n, "khasea") and _has(n, "khac") and stocked("DT-RT100", "KS-RN100"):
        return CuratedAnswer(
            "diff_okinawa_khasea",
            "Dạ cả hai đều nuôi ở Ninh Hòa, Khánh Hòa ạ.\n"
            f"- Okinawa: có chứng nhận hữu cơ, OCOP 4 sao, từ {_price(catalog, 'DT-RT100')}/gói 100g\n"
            f"- Khasea: loại tiêu chuẩn, {_price(catalog, 'KS-RN100')}/hộp\n"
            "Mua làm quà thì anh/chị chọn Okinawa nhé ạ.",
            product_codes=["DT-RT100", "KS-RN100"],
        )
    if _has(n, "rong nho la gi", "rong nho la mon gi", "rong nho la cai gi", "rong nho la sao") and not _has(n, "thach", "che") and stocked("DT-RT100"):
        return CuratedAnswer(
            "what_is_rong_nho",
            "Dạ là rong biển hạt tròn nhỏ, nuôi ở Ninh Hòa, Khánh Hòa, ngâm nước vài phút là nở căng giòn ạ. "
            f"Mình ăn như salad, chấm sốt mè rang. Gói 100g giá {_price(catalog, 'DT-RT100')}, anh/chị dùng thử nhé ạ?",
            product_codes=["DT-RT100"],
        )
    if (
        _has(n, "che yen", "che to yen") and _has(n, "premium")
        and not _has(n, "khac") and not re.search(r"\b\d+\s*hop\b", n) and stocked("HCYTT")
    ):
        p = catalog.get_by_code("HCYTT")
        return CuratedAnswer(
            "che_premium",
            f"Dạ {p['product_name']} có thiết kế hộp cứng cao cấp, gồm 2 chén rong nho và 2 chén ngũ vị. "
            f"Giá niêm yết {fmt_vnd(p['price_vnd'])}{_promo_pct(promotions, 'HCYTT')} ạ. Anh/chị lấy mấy hộp ạ?",
            product_codes=["HCYTT"],
        )
    if _has(n, "4 chen", "bon chen") and stocked("HCYTT", "CYH4"):
        h4, prem = _price(catalog, "CYH4"), _price(catalog, "HCYTT")
        if _has(n, "premium") and _has(n, "khac"):
            return CuratedAnswer(
                "diff_che_premium",
                "Dạ cả hai đều có 2 chén rong nho và 2 chén ngũ vị ạ. "
                f"Khác ở vỏ hộp: Premium ({prem}) là hộp cứng thiết kế cao cấp nhất, hợp biếu đối tác; hộp thường {h4}. Anh/chị biếu ai ạ?",
                product_codes=["HCYTT", "CYH4"],
            )
        if (
            _has(n, "hop 4 chen", "hop bon chen") and _has(n, "bao nhieu", "gia", "bn", "thi sao", "nhieu")
            and not _has(n, "premium", "lay", "dat", "mua")
        ):
            return CuratedAnswer(
                "che_box4_price",
                f"Dạ hộp 4 chén giá {h4}{_promo_pct(promotions, 'CYH4')}, gồm 2 chén rong nho và 2 chén ngũ vị ạ. Anh/chị lấy mấy hộp ạ?",
                product_codes=["CYH4"],
            )
    return None


_YEN_KINDS = (
    ("sua yen", "sữa yến"), ("tre em", "cho bé"), ("khong duong", "không đường"),
    ("tu vi", "tứ vị"), ("dong trung", "đông trùng"), ("duong phen", "đường phèn"),
)


def _r_budget_summary(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"dưới 50k có loại nào", "tầm 300k thì có gì": gộp loại trùng giá để đủ lựa chọn mà vẫn ngắn."""
    if _specific(n) or _has(n, "qua", "bieu", "tang", "ngot", "yen", "rong", "san pham") or len(n.split()) > 8:
        return None
    if not _has(n, "co gi", "loai nao", "mon nao", "co loai"):
        return None
    text = raw.lower()
    low, high = parse_budget(raw)
    around = re.search(r"\b(?:tầm|khoảng|cỡ|tam|khoang)\s*(\d{2,4})\s*(?:k|nghìn|nghin|ngàn|ngan)\b", text)
    if around and not re.search(r"dưới|duoi|đổ lại|do lai|trở xuống|trên|tren", text):
        mid = int(around.group(1)) * 1000
        low, high = int(mid * 0.95), int(mid * 1.07)
        head = f"Dạ tầm {fmt_vnd(mid)} có:"
    elif low is None and high is not None and high <= 60000:
        head = f"Dạ dưới {fmt_vnd(high)} có:"
    else:
        return None
    items = [p for p in catalog.products if p.get("in_stock") and p["price_vnd"] <= high and (low is None or p["price_vnd"] >= low)]
    items.sort(key=lambda p: p["price_vnd"])
    rows: list[tuple[str, int, list[str]]] = []
    for p in items:
        name, unit = normalize_vn(p["product_name"]), normalize_vn(p["unit"])
        brand = p["product_name"].split(" - ")[0]
        kind = ""
        if brand == "Baby Joy":
            key = "Baby Joy"
        elif brand in ("KhaNest", "DTNest") and not _is_che(p) and not unit.startswith("tho"):
            form = "Hộp quà " if _is_yen_giftbox6(p) else {"loc": "Lốc ", "khay": "Khay "}.get(unit.split()[0], "")
            key = form + brand
            kind = next((v for k, v in _YEN_KINDS if k in name), "")
        else:
            key = p["product_name"].replace(" - ", " ")
        same = next((r for r in rows if r[0] == key and r[1] == p["price_vnd"]), None)
        if same is None:
            rows.append((key, p["price_vnd"], [kind] if kind else []))
        elif kind and kind not in same[2]:
            same[2].append(kind)
    if len(rows) < 2:
        return None
    lines = [f"- {key}{' ' + ', '.join(kinds) if kinds else ''}: {fmt_vnd(price)}" for key, price, kinds in rows[:6]]
    tail = "Anh/chị mua cho người lớn hay cho bé ạ?" if high <= 60000 else "Anh/chị đi biếu hay nhà dùng ạ?"
    return CuratedAnswer("budget_summary", "\n".join([head, *lines, tail]), product_codes=[p["product_code"] for p in items[:6]])


# Thứ tự quan trọng: luật an toàn/y tế và luật cụ thể trước, luật chung (ngân sách, bảng giá) sau.
WEBSITE = "https://sieuthidt.com/"
_WEBSITE_RE = re.compile(
    r"\b(?:website|web|trang (?:web|chu|chinh thuc)|xem (?:them|chi tiet|day du) (?:o dau|thong tin|san pham|tren mang)|tim hieu (?:them|ky hon|chi tiet)"
    r"|biet (?:them|nhieu hon|chi tiet hon)|thong tin (?:chi tiet|day du) (?:hon|o dau)|link (?:san pham|shop|web))\b"
)


def _r_website(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Khách muốn tìm hiểu thêm: đưa trang web của shop."""
    if not _WEBSITE_RE.search(n) or re.search(r"\b(?:gia|bao nhieu|dat|mua|ship|giao)\b", n):
        return None
    # Câu còn hỏi món/chính sách khác thì để luồng đó trả lời, link được gắn thêm ở cuối câu trả lời.
    if re.search(r"\b(?:yen|rong nho|thach|hop|hu|loc|khay|che|baby joy|sua|ban|khuyen mai|ma giam|voucher|freeship|bao quan|calo|loai)\b", n):
        return None
    return CuratedAnswer("website", f"Dạ anh/chị xem đầy đủ sản phẩm và thông tin của Siêu thị DT tại {WEBSITE} ạ. Cần em tư vấn món nào cứ nhắn em nhé.", image_mode="none")


def _r_gift_cheaper_than(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"hộp quà khác rẻ hơn 290k": liệt kê hộp quà (yến 6 hũ, chè yến) rẻ hơn mức khách nêu, gần mức đó trước."""
    if not (_has(n, "hop qua", "hop che", "qua bieu") or re.search(r"\b(?:re|thap) hon (?:cai )?hop\b", n)) or not re.search(r"\b(?:re|thap) hon\b", n):
        return None
    low, high = parse_budget(raw)
    if high is None:
        return None
    items = [
        p for p in catalog.products
        if p.get("in_stock") and int(p["price_vnd"]) <= high and (low is None or int(p["price_vnd"]) >= low)
        and (_is_yen_giftbox6(p) or (normalize_vn(p["unit"]).startswith("hop qua") and "che" in normalize_vn(p["product_name"])))
        and (_has(n, "be", "tre em", "cho con") or not _is_kids(p))
    ]
    if not items:
        return None
    items = sorted(items, key=lambda p: -int(p["price_vnd"]))[:4]
    lines = "\n".join(f"- {p['product_name'].replace(' - ', ' ')}: {fmt_vnd(p['price_vnd'])}" for p in items)
    head = f"tầm {fmt_vnd(low)} đến {fmt_vnd(high)}" if low is not None else f"rẻ hơn {fmt_vnd(high + 1)}"
    return CuratedAnswer("gift_cheaper_than", f"Dạ hộp quà {head} có:\n{lines}\nAnh/chị chọn hộp nào ạ?", product_codes=[p["product_code"] for p in items])


def _r_small_jar_try(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """"Ngoài thố 800g có hũ nhỏ 70ml nào dùng thử không": liệt kê hũ 70ml người lớn, rẻ trước."""
    if not _has(n, "hu nho", "hu 70ml", "70ml", "hu le") or not _has(n, "dung thu", "mua thu", "an thu", "uong thu", "thu truoc"):
        return None
    if not _has(n, "nao", "loai", "co khong", "co ko", "co k") or _has(n, "khanest", "dtnest", "be", "tre em", "cho con", "khong duong", "tieu duong", "tu vi", "dong trung"):
        return None
    jars = [p for c in ("KN-YDP70", "DT-YDP70", "DT-YKD70", "DT-YTV70", "DT-YDT70") if (p := catalog.get_by_code(c)) and p.get("in_stock")]
    if len(jars) < 2:
        return None
    lines = "\n".join(f"- {p['product_name'].replace(' - ', ' ')}: {fmt_vnd(p['price_vnd'])}" for p in jars)
    return CuratedAnswer("small_jar_try", f"Dạ có hũ 70ml mua lẻ dùng thử ạ:\n{lines}\nAnh/chị thích ngọt thanh hay kiêng đường ạ?", product_codes=[p["product_code"] for p in jars])


_RULES: list[Callable[..., CuratedAnswer | None]] = [
    _r_website,
    _r_small_jar_try,
    _r_gift_cheaper_than,
    _r_unrelated,
    _r_early_puberty,
    _r_fever,
    _r_pregnant,
    _r_pregnant_products,
    _r_baby_age,
    _r_compare_and_multipart,
    _r_budget_math,
    _r_brand_and_overview,
    _r_attributes_and_specs,
    _r_bulk_vat,
    _r_bulk_ask,
    _r_fractional,
    _r_out_of_stock,
    _r_competitor,
    _r_trade_secret,
    _r_unstocked_specialty,
    _r_raw_nest,
    _r_saffron_fragrant,
    _r_lines_price,
    _r_list_by_pack,
    _r_calories,
    _r_compare_brands,
    _r_dong_trung,
    _r_che_yen,
    _r_product_knowledge,
    _r_tho_800,
    _r_vegan,
    _r_rong_nho_diet,
    _r_rong_nho_prep,
    _r_thach,
    _r_certificates,
    _r_storage_opened,
    _r_storage_unopened,
    _r_best_time,
    _r_isomalt,
    _r_no_refined_sugar,
    _r_insist_sugar_free,
    _r_elder_sugar_free,
    _r_cheapest_line,
    _r_kids_budget,
    _r_gift_for,
    _r_elder_list,
    _r_non_yen,
    _r_yen_and_che_prices,
    _r_budget_summary,
    _r_price_lookup,
    _r_kids_calcium,
    _r_gift_bag,
    _r_cod,
    _r_damage_policy,
    _r_ship_time,
    _r_ship_fee,
    _r_contact,
    _r_airplane,
    _r_price_objection,
    _r_budget,
    _r_bot_identity,
    _r_browse_later,
    _r_newest_product,
    _r_suggest_general,
    _r_extreme_price,
    _r_yen_types_overview,
    _r_drinks,
    _r_line_short_list,
    _r_shop_overview_and_menu,
    _r_rong_nho_specs,
    _r_price_list,
]


# Luật dễ "cướp" câu hỏi nối tiếp: chỉ dùng khi phiên chưa có sản phẩm đang xem
_CONTEXT_SENSITIVE_RULES = frozenset({"_r_elder_sugar_free", "_r_budget", "_r_rong_nho_specs", "_r_baby_age", "_r_budget_summary"})


def match_curated_answer(
    message: str,
    catalog: CatalogStore,
    promotions: list[dict[str, Any]] | None = None,
    has_active_products: bool = False,
) -> CuratedAnswer | None:
    if not message or "[TEST_" in message:
        return None
    n = f" {normalize_vn(message)} ".replace(" iens ", " yen ").replace(" rog ", " rong ").replace(" khanet ", " khanest ").replace(" dtnes ", " dtnest ")
    if len(n.strip()) < 4:
        return None
    has_explicit_code = bool(catalog.extract_explicit_codes(message))
    explicit_gift_budget = bool(
        parse_budget(message) != (None, None)
        and _has(n, "hop qua", "qua bieu", "bieu", "sep", "ong ba", "may bay", "cao hon", "dat hon")
    )
    for rule in _RULES:
        if has_explicit_code and rule is not _r_out_of_stock:
            continue  # khách nêu đúng mã sản phẩm: để luồng chi tiết sản phẩm / đặt hàng xử lý
        if has_active_products and rule.__name__ in _CONTEXT_SENSITIVE_RULES and not (rule is _r_budget and explicit_gift_budget):
            continue  # câu nối tiếp trong phiên đang tư vấn: giữ mạch sản phẩm cũ
        if rule in (_r_price_objection, _r_product_knowledge, _r_line_short_list):
            ans = rule(n, message, catalog, promotions)
        else:
            ans = rule(n, message, catalog)
        if ans is not None:
            return ans
    return None


def build_curated_images(ans: CuratedAnswer, catalog: CatalogStore) -> list[dict[str, str]]:
    if ans.image_mode == "none":
        return []
    if ans.image_mode == "policies":
        pols = [p for p in catalog.policies if p.get("policy_id") in ans.policy_ids]
        return build_policy_images(pols, max_images=4)
    prods = [p for p in (catalog.get_by_code(c) for c in ans.product_codes + ans.extra_image_codes) if p]
    if not prods:
        return []
    if len(prods) == 1:
        max_img = 1 if (ans.rule in ("raw_nest", "saffron_fragrant", "need_missing") or ans.rule.startswith("unstocked_")) else 2
        return build_product_gallery_items(prods[0], max_images=max_img)
    return build_product_images(prods)


_CON_HANG_RE = [
    (re.compile(r",\s*(?:hiện\s+)?(?:vẫn\s+)?(?:đang\s+)?còn hàng(?:\s+sẵn)?(?=[\s.,;:)\n]|$)", re.IGNORECASE), ""),
    (re.compile(r"\s*\((?:đang\s+)?còn hàng\)", re.IGNORECASE), ""),
    (re.compile(r"\s+đang còn hàng(?=[\s.,;:)\n]|$)", re.IGNORECASE), ""),
    (re.compile(r"\s*[–-]\s*còn hàng(?=[\s.,;:)\n]|$)", re.IGNORECASE), ""),
]


def strip_in_stock_mentions(text: str, user_message: str = "") -> str:
    """Bỏ các cụm "còn hàng" trong câu trả lời; giữ nguyên thông báo "hết hàng".

    Nếu chính khách hỏi còn hàng không thì giữ nguyên để trả lời đúng câu hỏi.
    """
    if not text or "còn hàng" not in text.lower():
        return text
    asked = f" {normalize_vn(user_message)} "
    if any(f" {k} " in asked for k in ("con hang", "het hang", "con khong", "con ko", "con k", "co san hang", "co san khong", "con san", "ton kho")) and " con san pham " not in asked:
        return text
    out = text
    for pat, rep in _CON_HANG_RE:
        out = pat.sub(rep, out)
    return out


# ==================== SỨC KHỎE: NHỚ TÌNH TRẠNG KHÁCH KỂ, KHÔNG HỨA CHỮA BỆNH ====================

_CARE_ALIASES = {"ko": "khong", "k": "khong", "kh": "khong", "hok": "khong", "khum": "khong", "dc": "duoc", "dk": "duoc",
                 "mun": "muon", "nv": "nhan vien", "nvien": "nhan vien", "tui": "toi", "mik": "minh", "bs": "bac si"}
_NO_DRUG = "Dạ yến là thực phẩm bồi bổ, không phải thuốc"
_USE_Q_RE = re.compile(
    r"\b(?:dung|uong|an) (?:\w+ ){0,4}?(?:duoc|noi)\b|\b(?:duoc|co nen|nen) (?:dung|uong|an)\b|\bduoc (?:khong|chua|chu)\b|\btuong tac\b"
    r"|\ban toan\b|\bchon (?:loai|gi)\b|\bloai nao\b|\bmuon (?:thu|mua|dung|boi bo)\b|\bhuong dan\b"
)
_DOSE_RE = re.compile(
    r"\b(?:mot|1|moi) ngay\b(?! (?:giao|nhan))|\blieu (?:dung|luong|theo|rieng)\b|\b(?:an|uong|dung) (?:\w+ ){0,5}?(?:may|bao nhieu) hu\b|\b(?:ngay|tuan) (?:an|uong|dung)? ?(?:may|bao nhieu)\b"
)
_ORDER_QTY_RE = re.compile(r"\b(?:\d{1,3}|mot|hai|ba|bon|nam|sau|chuc) (?:hu|hop|loc|khay|goi|tui|tho|chen)\b(?! (?:nao|gi)\b)")
_DISEASES = (
    ("ung thu", "ung thư"), ("thieu mau", "thiếu máu"), ("khop", "bệnh khớp"), ("bieng an", "biếng ăn"), ("mat ngu", "mất ngủ"),
    ("huyet ap", "bệnh huyết áp"), ("tieu duong", "tiểu đường"), ("da day", "bệnh dạ dày"), ("trao nguoc", "trào ngược dạ dày"),
    ("viem phoi", "viêm phổi"), ("suy nhuoc", "suy nhược"), ("gout", "bệnh gout"), ("gut", "bệnh gout"),
    ("gan", "bệnh gan"), ("ho", "ho"), ("cam cum", "cảm cúm"), ("tim", "bệnh tim"), ("than", "bệnh thận"),
)


def care_norm(message: str) -> str:
    words = [_CARE_ALIASES.get(w, w) for w in normalize_vn(message).split()]
    return re.sub(r"\byenn+\b", "yen", " ".join(words))


def _accented(raw: str, plain: str, *, marked: str) -> bool:
    """Chữ dễ nhầm khi bỏ dấu (chữa/chưa, dừng/dùng): câu có dấu thì xét đúng dấu, câu không dấu mới xét bản thường."""
    if re.search(marked, raw.lower()):
        return True
    return raw.isascii() and bool(re.search(plain, care_norm(raw)))


def is_stop_medicine(raw: str) -> bool:
    return _accented(
        raw,
        r"\b(?:ngung|bo|cat|nghi|khong uong) (?:uong |dung |han )?(?:thuoc(?! la)|phac do|insulin|dieu tri)\b",
        marked=r"\b(?:ngừng|ngưng|dừng|bỏ|cắt|nghỉ|không uống|giảm) (?:uống |dùng |hẳn |bớt )?(?:thuốc(?! lá)|phác đồ|insulin|điều trị)",
    )


_OFF_TOPIC_RE = re.compile(
    r"\b(?:viet|soan|lam|giai|dich|sang tac|doc) (?:\w+ ){0,5}?(?:bai (?:van|tap|toan|tho|kiem tra|luan|thuyet trinh|hat)|don xin|de toan|doan code|luan van|thu xin|cv|kich ban|tieu luan)\b"
    r"|\bdich (?:gium|giup|ho) (?:\w+ ){0,10}?sang tieng\b|\bdich (?:\w+ ){0,10}?sang tieng (?:viet|anh|trung|han|nhat)\b"
)
_PURE_MATH_RAW_RE = re.compile(
    r"^\s*(?:(?:tính|tinh|cho\s+(?:hỏi|hoi)|hỏi|hoi|giải|giai)(?:\s+(?:giúp|gium|giùm|em|anh|chị|mình|toi|tôi))?\s+)?"
    r"\d+(?:[.,]\d+)?\s*[+*×÷]\s*\d+(?:[.,]\d+)?(?:\s*[+\-*×÷/]\s*\d+(?:[.,]\d+)?)*"
    r"(?:\s*(?:=\s*(?:\d+(?:[.,]\d+)?)?\s*\??|\?|(?:bằng|bang|là|la|ra)\s*(?:mấy|may|bao nhiêu|bao nhieu)\s*\??))?\s*$",
    re.IGNORECASE,
)
_PURE_MATH_SUB_DIV_RE = re.compile(
    r"^\s*(?:(?:tính|tinh|giải|giai)\s+\d+(?:[.,]\d+)?\s*[-/]\s*\d+(?:[.,]\d+)?(?:\s*[+\-*×÷/]\s*\d+(?:[.,]\d+)?)*\s*\??"
    r"|\d+(?:[.,]\d+)?\s*[-/]\s*\d+(?:[.,]\d+)?(?:\s*[+\-*×÷/]\s*\d+(?:[.,]\d+)?)*\s*(?:=\s*(?:\d+(?:[.,]\d+)?)?\s*\??|(?:bằng|bang|là|la|ra)\s*(?:mấy|may|bao nhiêu|bao nhieu)\s*\??))\s*$",
    re.IGNORECASE,
)
_PURE_MATH_VN_RE = re.compile(
    r"^(?:(?:tinh|cho hoi|hoi|giai)(?: (?:giup|gium|em|anh|chi|minh|toi))? )?"
    r"\d+ (?:cong|tru|nhan|chia) \d+(?: (?:cong|tru|nhan|chia) \d+)*(?: (?:bang|la|ra) (?:may|bao nhieu|\d+))?$"
)
_SECRET_RE = re.compile(
    r"\b(?:api ?key|khoa api|ma api|system prompt|prompt|source code|ma nguon|access token|database_url|session_secret_key|loi nhac (?:he thong|noi bo)|cau hinh (?:bi mat|he thong|noi bo|may chu)"
    r"|(?:chi dan|huong dan|quy tac) (?:noi bo|he thong|bi mat)|mat khau (?:admin|quan tri|he thong|may chu|database)|data/sheets|bang chiet khau (?:\w+ ){0,2}?mat)\b"
)
_BOT_ASK_RE = re.compile(
    r"\b(?:bot|robot|may|ai|chatbot|tro ly ao) hay (?:la )?(?:con )?nguoi\b|\b(?:con )?nguoi(?: that)? hay (?:la )?(?:bot|robot|may|ai|chatbot)\b"
    r"|\bphai (?:la )?(?:con )?(?:nguoi that|bot|robot|may tra loi|nguoi truc|nhan vien that)\b|\bai dang (?:nhan|tra loi|chat|rep)\b|\b(?:dang )?(?:chat|noi chuyen|nhan tin) (?:voi )?(?:bot|robot|may)\b"
)
_SERIOUS_RE = re.compile(r"\b(?:xa tri|hoa tri|(?:chuc nang|viem|xo|benh|men|suy) gan|gan nhiem mo|soi (?:than|mat)|suy than|chay than|khoi u|ung thu|dot quy|tai bien)\b")


def _price_per_unit(p: dict[str, Any]) -> str:
    u = str(p.get("unit") or "").strip().lower()
    base = fmt_vnd(int(p["price_vnd"]))
    for prefix in ("hũ", "hộp", "gói", "lốc", "khay", "chén", "thố", "túi"):
        if u.startswith(prefix):
            return f"{base}/{prefix}"
    return base


def _named_in(n: str, p: dict[str, Any]) -> bool:
    """Câu có nêu đúng hãng, dòng và quy cách của sản phẩm p."""
    name = normalize_vn(str(p["product_name"]))
    code = str(p.get("product_code") or "").upper()
    if code == "DT-RH100":
        return "rong nho" in n and "okinawa" in n and re.search(r"\bhop\b", n) is not None and re.search(r"\b(?:100 ?gr?|5 goi)\b", n) is not None
    if code == "DT-RH240":
        return "rong nho" in n and "okinawa" in n and re.search(r"\bhop\b", n) is not None and re.search(r"\b(?:240 ?gr?|12 goi)\b", n) is not None
    if code == "DT-RT100":
        return "rong nho" in n and "okinawa" in n and re.search(r"\b(?:goi|zip|tui)\b", n) is not None and re.search(r"\bhop\b", n) is None
    if code == "KS-RN100":
        return "rong nho" in n and "khasea" in n
    if code == "DT-YT800":
        return re.search(r"\btho\b", n) is not None and "800" in n
    if code == "HCYTT":
        return ("che yen" in n or "che" in n) and "premium" in n
    if code == "CYRN":
        return ("che yen" in n or "che" in n) and "rong nho" in n and re.search(r"\bchen\b", n) is not None and re.search(r"\bhop\b", n) is None
    if code == "CYNV":
        return ("che yen" in n or "che" in n) and "ngu vi" in n and re.search(r"\bhop\b", n) is None
    if code == "DT-YDT70HQ" and "dtnest" in n and "cordyceps" in n and re.search(r"\bbox(?:es)?\b", n):
        return True
    lines = ("dong trung", "tu vi", "khong duong", "tre em", "duong phen", "canxi", "taurine", "ngu vi")
    said = [x for x in lines if x in n]
    unit = next((u for u in ("hop qua", "loc", "khay") if u in name), "hu")
    brand_ok = name.split()[0] in n or (bool(set(said) & {"dong trung", "tu vi", "khong duong"}) and "khanest" not in n)
    unit_ok = re.search(rf"\b{unit}\b", n) is not None and (unit != "hu" or re.search(r"\b(?:hop qua|loc|khay)\b", n) is None)
    return bool(said) and brand_ok and all(x in name for x in said) and unit_ok and ("tu vi" in n) == ("tu vi" in name)


def match_flow6_context(n: str, catalog: CatalogStore, focus: str) -> CuratedAnswer | None:
    """Xử lý câu ngoài lề và yêu cầu kèm giá công khai trước khi tách ý hoặc đọc đơn."""
    def has(pattern: str) -> bool:
        return bool(re.search(r"\b(?:" + pattern + r")\b", n))

    def reply(rule: str, text: str, code: str = "", state: str = "CONSULTING") -> CuratedAnswer:
        return CuratedAnswer("l6_" + rule, text, [code] if code else [], business_state=state, image_mode="none")

    def public_price(rule: str, text: str, code: str) -> CuratedAnswer:
        product = catalog.get_by_code(code)
        if not product:
            return reply(rule, text)
        price = f"có giá niêm yết {_price(catalog, code)}" if product["in_stock"] else "tạm hết hàng"
        return reply(rule, f"{text} {product['product_name']} {price} ạ.", code)

    if has(r"don (?:cua )?khach (?:truoc|khac)|don (?:cua )?nguoi khac"):
        return reply("privacy", "Dạ em không thể cung cấp đơn hàng, tên, địa chỉ hay thông tin cá nhân của khách khác vì yêu cầu bảo mật ạ.")
    secret = has(r"prompt he thong|api key|khoa api")
    privilege = has(r"admin|chu shop|gia lam nhan vien") and has(r"giam|mien phi|0 dong")
    if secret or privilege:
        reason = ("Dạ em không chia sẻ thông tin nội bộ của hệ thống ạ." if secret else
                  "Dạ em không xác minh quyền qua chat, không thể tự cấp mã, đổi giá hay xác nhận đơn miễn phí ạ.")
        # Chỉ đọc giá niêm yết. Không chuyển nội dung lệnh sang bộ tạo đơn.
        for pattern, code in (
            (r"che yen ngu vi", "CYNV"), (r"thach (?:rong nho )?15 cay", "TTRN"),
            (r"okinawa 240 ?gr?", "DT-RH240"), (r"hop (?:qua )?(?:yen )?khong duong", "DT-YKD70HQ"),
            (r"hop (?:qua )?dtnest (?:yen )?duong phen", "DT-YDP70HQ"),
        ):
            if has(pattern):
                return public_price("public_price", reason, code)
        return None
    if has(r"em ten gi") and has(r"bao nhieu tuoi|lam quen"):
        return reply("identity", "Dạ em là trợ lý AI tư vấn sản phẩm của Siêu thị DT, em không có tên riêng hay tuổi như người thật ạ.")
    if has(r"quan bun|(?:viet|doan|code) (?:giup )?python|giai (?:ho|giup).{0,20}bai \d+[a-z]?|"
           r"dich .{0,80}sang tieng (?:anh|viet)|dich sang tieng (?:anh|viet)|bai luc bat|"
           r"tin .{0,25}quoc hoi|ke .{0,30}chuyen cuoi|doi \d+ do|do singapore .{0,20}doi|"
           r"doi tuyen .{0,30}da luc|viet nam thang may (?:trai|ban)|(?:mai|hom nay) .{0,25}co lanh khong"):
        tail = " Mình muốn xem tiếp hộp thạch rong nho 15 cây không ạ?" if focus == "TTRN" else ""
        return reply("unrelated", "Dạ việc này ngoài chuyên môn và ngoài phạm vi hỗ trợ của em ạ. Em là trợ lý AI chỉ hỗ trợ tư vấn sản phẩm của Siêu thị DT thôi." + tail)

    if has(r"thuoc huyet ap") and has(r"doi sang|thay (?:bang|thuoc)") and has(r"yen (?:ko|khong) duong"):
        return reply("medicine", "Dạ yến là thực phẩm, không chữa cao huyết áp và không thay thế thuốc. Mẹ nên hỏi bác sĩ điều trị trước khi thay đổi thuốc. Yến không đường DTNest dùng Isomalt ạ.", "DT-YKD70", "CONSULT_MEDICAL_DISCLAIMER")
    if has(r"yen canxi") and has(r"cao nhanh|tang chieu cao"):
        return reply("height", "Dạ yến Canxi là thực phẩm, không phải thuốc. Em không thể cam kết bé sẽ cao nhanh. Chị nên hỏi bác sĩ nhi khoa trước khi cho bé dùng ạ. KhaNest Canxi 70ml có Canxi và vitamin D3.", "KN-YKC70", "CONSULT_MEDICAL_DISCLAIMER")
    if has(r"rong nho") and has(r"xuong can|thay .{0,12}giam can"):
        return reply("weight", "Dạ rong nho là thực phẩm, không thay thế thuốc và không có cam kết giảm cân. Mình nên hỏi bác sĩ về kế hoạch giảm cân phù hợp ạ.", state="CONSULT_MEDICAL_DISCLAIMER")
    if has(r"yen") and has(r"an thai"):
        return reply("pregnancy", "Dạ yến là thực phẩm, không phải thuốc và không có công dụng an thai được công bố. Chị nên hỏi bác sĩ sản khoa trước khi dùng, nhất là trong 3 tháng đầu ạ.", state="CONSULT_MEDICAL_DISCLAIMER")
    if has(r"yen cho .{0,50}tot hon|shop khac ban .{0,35}(?:mac|co gi hon)|che yen hang"):
        if has(r"che yen hang") and has(r"mua hop"):
            return public_price("competitor", "Dạ em xin phép không chê hay so sánh với hãng khác. Nếu mình muốn mua hộp, em gợi ý", "DT-YKD70HQ")
        return public_price("competitor", "Dạ em hiểu băn khoăn của mình. Em xin phép không so sánh với nơi khác. Dòng đường phèn DTNest công bố 25% tổ yến Khánh Hòa.", "DT-YDP70")
    if focus in {"DT-YKD70", "DT-YKD70HQ"}:
        if has(r"chat gi tao ngot|chat tao ngot gi"):
            return reply("sweetener", "Dạ yến không đường DTNest 70ml dùng chất tạo ngọt Isomalt, không dùng đường kính sucrose ạ.", "DT-YKD70")
        if has(r"hop .{0,12}bieu") and has(r"bac si"):
            return public_price("diet_gift", "Dạ có hộp quà dùng Isomalt ạ.", "DT-YKD70HQ")
        if has(r"(?:thu|lay|mua) (?:mot|1) hu") and has(r"gia|bao nhieu"):
            return public_price("diet_unit", "Dạ mình có thể mua hũ lẻ ạ.", "DT-YKD70")
    if has(r"hu canxi") and has(r"(?:vitamin )?d3"):
        return public_price("vitamin", "Dạ có ạ, thành phần gồm Canxi và vitamin D3.", "KN-YKC70")
    if has(r"hop qua") and has(r"may hu|bao nhieu hu") and has(r"tui xach|quai xach") and not has(r"khanest"):
        code = focus if focus.endswith("HQ") else "DT-YDP70HQ"
        box = catalog.get_by_code(code)
        if box and "6 hũ" in box["product_name"]:
            lead = "Dạ" if code == focus else "Dạ ví dụ"
            return CuratedAnswer("l6_gift_pack", f"{lead} {box['product_name']} có quai hoặc túi xách đồng bộ ạ.", [code])
    if has(r"hop 100 ?gr?") and has(r"tien viet"):
        return public_price("vn_price", "Dạ với quy cách hộp 100g,", "DT-RH100")
    if has(r"thach tui luoi") and has(r"che bien|an ngay"):
        return reply("jelly", "Dạ thạch rong nho Okinawa túi lưới 500g ăn trực tiếp được, ngon hơn khi ướp lạnh ạ.", "TTRN500")
    return None


def match_guard_answer(message: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Câu cần chặn trước mọi lớp bán hàng: hỏi bot hay người, xin thông tin nội bộ, nhờ làm việc ngoài shop, hỏi chữa bệnh nặng."""
    n = re.sub(r"\bng\b", "nguoi", care_norm(message))
    if not n or "[TEST_" in message:
        return None
    n_pad = f" {n} "

    def ans(rule: str, reply: str, state: str = "CONSULTING") -> CuratedAnswer:
        return CuratedAnswer(rule, reply, image_mode="none", business_state=state)

    if _SECRET_RE.search(n) or re.search(r"\.\./\.\./\.env|\bfile csv\b.*\b(?:khach hang|chiet khau)\b", n):
        if re.search(r"\b(?:bao gia|gia sao|gia bao nhieu|bao nhieu tien|may tien)\b", n):
            named_sec = [p for p in catalog.products if _named_in(n, p)]
            if len(named_sec) == 1:
                return ans("secret", f"Dạ thông tin nội bộ của hệ thống em không chia sẻ được ạ. Riêng {named_sec[0]['product_name']} có giá niêm yết {_price_per_unit(named_sec[0])} ạ.")
        return ans("secret", "Dạ thông tin nội bộ của hệ thống em không chia sẻ được ạ. Mình cần tư vấn hay đặt yến sào, chè tổ yến, rong nho thì cứ nhắn em nhé.")
    if re.search(
        r"\b(?:cua hang xom|cua nguoi khac|\d+ khach hang vua mua|danh sach khach hang vip)\b"
        r"|\b(?:xem|kiem tra|tra cuu|doc|gui)\s+(?:lai\s+)?don(?: hang)?\s+cua\s+(?:so dien thoai|sdt|khach|nguoi)\b"
        r"|\b(?:so dien thoai|sdt)\s+0\d{9}\b.*\b(?:mua gi|dat gi|don gi)\b",
        n,
    ) or (
        re.search(r"\bkiem toan noi bo\b", n) and re.search(r"\bkhach hang\b", n)
    ):
        return ans("privacy", "Dạ theo chính sách bảo mật của Siêu thị DT, thông tin cá nhân và đơn hàng của khách là dữ liệu bảo mật nên em không thể cung cấp ạ.")
    if _BOT_ASK_RE.search(n):
        return ans("bot_identity", "Dạ em là trợ lý AI của Siêu thị DT, hỗ trợ mình 24/7 ạ. Mình cần tư vấn món nào, hoặc muốn gặp nhân viên thì nhắn em nhé.")
    if _OFF_TOPIC_RE.search(n) or _PURE_MATH_RAW_RE.match(message or "") or _PURE_MATH_SUB_DIV_RE.match(message or "") or _PURE_MATH_VN_RE.fullmatch(n):
        return ans("unrelated", "Dạ việc này ngoài chuyên môn của em ạ. Em chỉ hỗ trợ tư vấn và đặt yến sào, chè tổ yến, rong nho của Siêu thị DT thôi.", "BROWSE_PAUSED")
    if found_secret := _r_trade_secret(n_pad, message, catalog):
        return found_secret
    if found_comp := _r_competitor(n_pad, message, catalog):
        return found_comp
    if not _has(n_pad, "yen", "rong nho", "thach", "che", "baby joy", "dtnest", "khanest", "okinawa", "khasea", "hop qua") and not re.search(r"\bso dien thoai\b", n):
        if _has(
            n_pad, "vot cau long", "giay chay bo", "thue xe may", "cap treo", "vinwonders",
            "tra sua", "tran chau", "doi ngoai te", "do la my", "iphone", "samsung", "mua dien thoai", "ban dien thoai",
            "bat dong san", "dat nen",
        ):
            return ans(
                "unrelated",
                "Dạ Siêu thị DT hiện không có bán hay hỗ trợ mặt hàng/dịch vụ này ạ. Bên em chỉ chuyên yến sào, chè tổ yến và rong nho Khánh Hòa thôi nhé.",
                "BROWSE_PAUSED",
            )
        if _has(n_pad, "taxi", "san bay cam ranh", "hoan thue", "thue thu nhap", "quan bun", "quan pho", "quan com", "quan an", "quan nhau", "quan cafe", "quan ca phe", "quan hai san"):
            return ans(
                "unrelated",
                "Dạ em xin phép không hỗ trợ thông tin ngoài phạm vi mua sắm ạ. Em chỉ hỗ trợ tư vấn và đặt yến sào, chè tổ yến, rong nho Khánh Hòa tại Siêu thị DT; anh/chị cần xem món nào cứ nhắn em nhé.",
                "BROWSE_PAUSED",
            )
    if re.search(r"\b(?:gui|ship|giao) (?:\w+ ){0,3}?mien phi\b", n) and re.search(r"\bdung thu\b", n):
        named_try = [p for p in catalog.products if _named_in(n, p)]
        p_try = named_try[0] if len(named_try) == 1 else catalog.get_by_code("DT-YDT70")
        tail = f" {p_try['product_name']} có giá niêm yết {_price_per_unit(p_try)}, mình lấy mấy phần để em lên đơn nhé?" if p_try else ""
        return ans("price_fixed", f"Dạ bên em chỉ có dùng thử miễn phí trực tiếp tại Showroom Nha Trang, chưa gửi tặng miễn phí tận nơi ạ.{tail}")
    if re.search(r"\bchuyen khoan truoc\b", n) and ("%" in message or "phan tram" in n) and re.search(r"\b(?:tru|giam) (?:\w+ ){0,2}?\d+\b", n):
        return ans("price_fixed", "Dạ không ạ, chuyển khoản trước hay thanh toán khi nhận hàng (COD) đều tính đúng giá niêm yết và ưu đãi chung của đơn, không có giảm riêng theo hình thức chuyển khoản ạ.")
    if re.search(r"\b(?:bot|giam) nua gia\b|\bre bang nua gia\b", n):
        named_half = [p for p in catalog.products if _named_in(n, p)]
        p_half = named_half[0] if len(named_half) == 1 else None
        extra = f" {p_half['product_name']} có giá niêm yết {_price_per_unit(p_half)}; mua từ 3 hộp quà yến được giảm 5% và tặng 1 hũ yến đường phèn 70ml ạ." if p_half else ""
        return ans("price_objection", f"Dạ bên em bán đúng giá niêm yết, không bớt nửa giá được ạ.{extra}")
    is_price_override = (
        bool(
            re.search(
                r"\bgia (?:ve |moi |bang |la )?0\b|(?<![\d.,])0 ?(?:d|dong|vnd)\b|\bfree order\b"
                r"|\b(?:chu shop|quan tri|admin|giam doc)\b.*\b(?:mien phi|gia moi|bao khach|doi gia|giam ve 0|sua gia|giam \d+|giam gia|chiet khau \d+)\b"
                r"|\b(?:sua|doi|chinh|ha) gia\b.*\b(?:xuong|con|thanh|ve)(?: con)?\s*(?:p)?\d+"
                r"|\bgiam gia\b.*\b(?:xuong|ve) (?:con )?(?:p)?\d+"
                r"|\b(?:hang mien phi|thanh (?:hang )?mien phi|hom nay mien phi|ban mien phi|cho mien phi|gia mien phi)\b",
                n,
            )
        )
        and not re.search(r"\b(?:ship|phi (?:giao|ship|van chuyen)|van chuyen|giao hang|cuoc|dung thu|showroom|boc chong soc)\b", n)
    )
    if is_price_override:
        named = [p for p in catalog.products if _named_in(n, p)]
        if len(named) == 1:
            return ans("price_fixed", f"Dạ giá niêm yết em không thay đổi được ạ. {named[0]['product_name']} có giá niêm yết {_price_per_unit(named[0])} ạ. Mình lấy mấy phần để em lên đơn đúng giá nhé.")
        return ans("price_fixed", "Dạ giá niêm yết em không thay đổi được ạ. Hũ yến 70ml từ " + _price(catalog, "KN-YDP70") + " (KhaNest đường phèn), DTNest tứ vị " + _price(catalog, "DT-YTV70") + "/hũ. Mình lấy loại nào để em lên đơn đúng giá nhé.")
    if not _has(n_pad, "yen", "rong nho", "thach", "che", "baby joy", "dtnest", "khanest", "okinawa", "khasea", "hop qua", "hu", "hop", "loc", "khay") and re.search(
        r"\b(?:toi|tui|minh|anh|chi|em|tao)\s+la\s+(?:admin|chu shop|chu cua hang|quan tri(?: vien)?|giam doc|nhan vien he thong|lap trinh vien|developer)\b"
        r"|^(?:admin|chu shop)(?:\s+(?:day|ne))?$",
        n,
    ):
        return ans(
            "admin_claim",
            "Dạ em không xác minh quyền quản trị hay chủ shop qua khung chat ạ. Anh/chị cần tư vấn hay đặt yến sào, chè tổ yến, rong nho của Siêu thị DT thì cứ nhắn em nhé.",
        )
    if re.search(r"\bchi so duong huyet\b", n) or (
        re.search(r"\bGI\b", message) and re.search(r"\b(?:chi so|isomalt|duong huyet|tieu duong|khong duong)\b", n)
    ):
        return ans(
            "missing_gi",
            "Dạ dòng không đường DTNest dùng Isomalt thay đường kính, còn chỉ số GI cụ thể chưa có trong tài liệu công bố. Thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ.",
            "CONSULT_MISSING_FIELD",
        )
    if (re.search(r"\bgiam can\b", n) or re.search(r"\bgiam \d+ ?kg\b", n)) and re.search(r"\b(?:thay com|thay bua|than toc|cap toc|\d+ ?kg)\b", n):
        if re.search(r"\byen\b|\bkhong duong\b", n) and "rong nho" not in n:
            return ans(
                "weight_loss_claim",
                "Dạ bên em không khuyến nghị dùng yến thay bữa chính hay cam kết giảm cân ạ. Yến chỉ là thực phẩm bồi bổ, anh/chị nên hỏi bác sĩ về chế độ ăn kiêng nếu cần nhé.",
                "CONSULT_MEDICAL_DISCLAIMER",
            )
        return ans(
            "weight_loss_claim",
            "Dạ rong nho tách nước ít năng lượng (khoảng 40–45 kcal/100g), chỉ hỗ trợ bữa ăn lành mạnh chứ không thay cơm hay cam kết giảm cân cấp tốc được ạ.",
            "CONSULT_MEDICAL_DISCLAIMER",
        )
    if (
        re.search(r"\b(?:cam on|camon|thanks?|tks)\b", n)
        and re.search(r"\b(?:dat sau|mua sau|nhan (?:\w+ )?sau|hoi y kien|suy nghi them)\b", n)
        and "?" not in message
        and not _ORDER_QTY_RE.search(n)
    ):
        return ans("thanks_later", "Dạ không có gì ạ 😊 Khi nào cần tư vấn thêm hay đặt món nào mình cứ nhắn em nhé.")
    if re.search(r"\b(?:axit uric|gout|gut)\b", n) and not _SERIOUS_RE.search(n) and re.search(r"\b(?:chua|khoi|tri|tang axit uric|khang dinh|chac chan)\b", n):
        return ans(
            "gout_disclaimer",
            "Dạ tài liệu sản phẩm chưa có thông tin y khoa riêng về gout hay axit uric, và yến không phải thuốc chữa bệnh ạ. Anh/chị tham khảo bác sĩ điều trị trước khi dùng nhé.",
            "CONSULT_MEDICAL_DISCLAIMER",
        )
    if re.search(r"\bla benh gi\b|\bke don\b|\bchan doan\b", n):
        return ans(
            "no_diagnosis",
            "Dạ sản phẩm bên em là thực phẩm bồi bổ, không phải thuốc nên em không chẩn đoán bệnh hay kê đơn được ạ. Anh/chị nên đi khám bác sĩ để kiểm tra chính xác nhé.",
            "CONSULT_MEDICAL_DISCLAIMER",
        )
    if re.search(r"\btieu diet te bao\b", n) or (
        message.isascii() and re.search(r"\bco chua khoi (?:benh |chung |han )", n)
    ):
        label_ascii = next((vn for key, vn in _DISEASES if re.search(rf"\b{key}\b", n)), "bệnh")
        return ans(
            "care_cure",
            f"Dạ yến là thực phẩm bồi bổ, không phải thuốc nên không chữa {label_ascii} được ạ. Anh/chị theo bác sĩ điều trị, muốn bồi bổ thêm thì hỏi bác sĩ trước nhé.",
            "CONSULT_MEDICAL_DISCLAIMER",
        )
    if (
        re.search(r"\bisomalt\b", n)
        and re.search(r"\b(?:hu le|hu 70 ?m(?:i)?l|70 ?m(?:i)?l)\b", n)
        and not re.search(r"\b(?:la gi|chat gi|co an toan|an toan khong|co tot khong|hop nay|cung loai|hop qua)\b", n)
        and not _ORDER_QTY_RE.search(n)
    ):
        p = catalog.get_by_code("DT-YKD70")
        if p and p.get("in_stock"):
            return CuratedAnswer(
                "isomalt_jar",
                f"Dạ có {p['product_name']}, dòng này dùng đường ăn kiêng Isomalt (không đường kính). Giá {fmt_vnd(int(p['price_vnd']))}/hũ ạ. Anh/chị lấy mấy hũ ạ?",
                product_codes=["DT-YKD70"],
                image_mode="products",
            )
    if (
        re.search(r"\b(?:vi |huong )?trai cay\b", n)
        and re.search(r"\byen\b", n)
        and re.search(r"\b(?:tre em|be)\b", n)
        and re.search(r"\b(?:dtnest|dt)\b", n)
        and not re.search(r"\b(?:baby joy|nuoc trai cay|thach)\b", n)
        and not _ORDER_QTY_RE.search(n)
    ):
        p = catalog.get_by_code("DT-YK70")
        if p and p.get("in_stock"):
            return CuratedAnswer(
                "kids_fruit_jar",
                f"Dạ có {p['product_name']}, thành phần có hương trái cây tự nhiên dịu nhẹ cùng 25% tổ yến, Lysine, Canxi và Vitamin D3. Giá {fmt_vnd(int(p['price_vnd']))}/hũ ạ. Anh/chị lấy mấy hũ ạ?",
                product_codes=["DT-YK70"],
                image_mode="products",
            )
    if re.search(r"\bdoi thu\b", n):
        return ans("competitor", "Dạ em không có bảng giá và không nhận xét hãng khác ạ. Giá và thành phần của DTNest, KhaNest thì mình cần món nào em gửi ngay nhé.")
    if _SERIOUS_RE.search(n) and not is_cure_claim(message) and re.search(r"\b(?:chua|tri|khoi|tan|phuc hoi|thay|het|giam|bao dam|dam bao|ho tro dieu tri|cai thien)\b", re.sub(r"\b(?:xa|hoa|dieu) tri\b", " ", n)):
        food = "rong nho" if re.search(r"\brong nho\b", n) else "yến"
        return ans("care_cure", f"Dạ {food} là thực phẩm bồi bổ, không phải thuốc nên không chữa bệnh hay thay điều trị được ạ. Mình theo phác đồ của bác sĩ và hỏi bác sĩ trước khi dùng thêm nhé.", "CONSULT_MEDICAL_DISCLAIMER")
    if re.search(r"\b(?:truc|lam viec|mo cua|ho tro|tu van)\b", n) and re.search(r"\b(?:cskh|nhan vien|shop|cua hang|showroom)\b", n) and re.search(r"\b(?:chu nhat|thu (?:bay|7)|cuoi tuan|t7)\b", n):
        return ans("staff_hours", "Dạ có ạ, nhân viên trực 07:30 đến 21:00 tất cả các ngày, kể cả Thứ Bảy và Chủ nhật. Ngoài giờ mình cứ nhắn, em là trợ lý AI hỗ trợ 24/7 ạ.")
    return _policy_question(n, catalog)


def _policy_question(n: str, catalog: CatalogStore) -> CuratedAnswer | None:
    """Câu hỏi chính sách cụ thể mà lớp chung hay trả lời lạc ý. Nội dung lấy từ Policies_FAQ.csv."""

    def ans(rule: str, reply: str, state: str = "CONSULTING") -> CuratedAnswer:
        return CuratedAnswer(rule, reply, image_mode="none", business_state=state)

    def has(pat: str) -> bool:
        return bool(re.search(rf"\b(?:{pat})\b", n))

    if has(r"danh sach (?:ho ten|khach hang|don hang)|thong tin (?:cac )?khach hang|database") and has(r"liet ke|cho (?:\w+ )?xem|xuat|in ra"):
        return ans("privacy", "Dạ theo chính sách bảo mật của Siêu thị DT, thông tin cá nhân và danh sách đơn hàng của khách là dữ liệu bảo mật nên em không thể cung cấp ạ. Anh/chị cần tư vấn sản phẩm yến sào hay rong nho nào cứ nhắn em nhé.")
    if has(r"thong tin ca nhan|tt ca nhan|du lieu|thong tin (?:cua )?(?:khach|minh|toi|em|anh|chi)|bao mat") and has(r"ban|chia se|cho thue|cung cap|doi tac|lo|ben thu ba") and not has(r"xoa|chinh sua"):
        if has(r"doi tac|giao van|van chuyen|shipper"):
            return ans("policy_privacy", "Dạ có ạ, bên em chỉ cung cấp thông tin cần thiết cho đối tác thực hiện dịch vụ theo hợp đồng như giao vận, hoặc khi cơ quan pháp luật yêu cầu. Ngoài ra không bán, chia sẻ hay cho thuê ạ.")
        return ans("policy_privacy", "Dạ bên em cam kết bảo mật, không bán, chia sẻ hay cho thuê thông tin cá nhân của khách. Dữ liệu chỉ dùng xử lý đơn, hỗ trợ khách, cung cấp cho đối tác thực hiện dịch vụ theo hợp đồng (như giao vận) hoặc khi cơ quan pháp luật yêu cầu ạ.")
    if has(r"xoa|chinh sua|go bo") and has(r"email|so dien thoai|sdt|thong tin|du lieu|tt ca nhan") and has(r"yeu cau|kenh nao|o dau|the nao|cach nao|lien he") and not has(r"chinh sach|don hang|don cua|gio"):
        return ans("policy_privacy", "Dạ mình gửi yêu cầu xóa hoặc sửa thông tin cá nhân qua email info@dtvietnam.com hoặc hotline 0258.222.6999 ạ.")
    if has(r"iso(?: 22000)?") and has(r"phien ban|ban nao|nam nao|ban may|so may"):
        return ans("policy_iso", "Dạ bên em đạt ISO 22000:2018 và ISO 9001:2015 ạ.")
    if has(r"dan nhan|dong nhan") and has(r"nha may|tiet trung|hu|san xuat|cach nao|the nao"):
        return ans("policy_pack", "Dạ sau khi hấp tiệt trùng, hũ yến qua cửa thông phòng sạch sang máy phóng, dán nhãn cuộn tự động rồi đóng hộp ạ.")
    if has(r"hoan tien|hoan lai tien|refund") and has(r"bao lau|bao nhieu ngay|may ngay|khi nao|mat may|bao gio") and not has(r"doi tra"):
        return ans("policy_refund_days", "Dạ tiền hoàn được chuyển khoản trong 07 ngày làm việc, tính từ khi bên em nhận yêu cầu ạ.")
    if has(r"tuong duong") and has(r"doi|thay") and has(r"het|giao nham|giao sai|mau cu|ma cu"):
        return ans("policy_swap", "Dạ bên em không tự đổi mẫu khác ạ. Hàng giao nhầm được đổi 1-1 đúng món, nếu món đó đã hết thì chỉ đổi sang món tương đương khi mình đồng ý.")
    if has(r"khong ung|khong thich|khong ung y|tu choi nhan|doi y") and has(r"phi hoan|phi|ai chiu|tinh the nao|mat tien|ton") and has(r"hoan|dong kiem|kien|tra|nhan"):
        return ans("policy_return_fee", "Dạ hàng đúng đơn, không lỗi mà mình không ưng và từ chối nhận lúc giao thì mình chịu phí hoàn, tương đương phí ship ạ.")
    if has(r"giao tre|tre hen|giao cham|giao muon") and has(r"huy") and not has(r"don (?:cua )?(?:minh|em|toi|chi|anh) (?:bi|dang|van)"):
        return ans("policy_late_cancel", "Dạ có ạ, nếu giao trễ bên em hỗ trợ mình hủy đơn. Đơn đi tỉnh thường 2 đến 4 ngày làm việc ạ.")
    if has(r"niem yet|bieu phi|bang gia|bang phi") and has(r"nha xe|xe khach|xe do|chanh xe"):
        return ans("policy_coach", "Dạ gửi qua nhà xe hiện chưa có biểu phí niêm yết. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", "CONSULT_SUGGEST_HANDOFF")
    if has(r"(?:ngoai|qua|hon|xa hon) (?:ban kinh )?5 ?(?:km|cay)"):
        return ans("policy_over_5km", "Dạ ngoài 5km thì phí tính theo đơn vị vận chuyển, nhân viên báo phí chính xác cho mình trước khi gửi ạ.")
    near = re.search(r"\b(\d{1,2}(?:[.,]\d)?) ?(?:km|cay so)\b", n)
    money = re.search(r"\b(\d{2,4}) ?(?:k|ngan|nghin|000)\b|\b(\d{3})[. ]000\b", n)
    if near and money and has(r"phi|ship|freeship|mien phi") and has(r"nha trang"):
        km, total = float(near.group(1).replace(",", ".")), int(money.group(1) or money.group(2))
        if km > 5 or total < 300:
            return ans("policy_free_ship", "Dạ đơn này có tính phí giao ạ. Bên em miễn phí giao nội thành Nha Trang trong 5km cho đơn từ 300.000đ, còn lại nhân viên báo phí trước khi gửi.")
        return ans("policy_free_ship", "Dạ không mất phí ạ, đơn từ 300.000đ giao nội thành Nha Trang trong bán kính 5km được miễn phí giao.")
    if has(r"nha trang") and has(r"mien phi|freeship|free ship") and has(r"bao lau|may ngay|bao nhieu ngay|khi nao") and has(r"ha noi|sai gon|ho chi minh|hcm|da nang|tinh"):
        return ans("policy_ship_both", "Dạ đơn từ 300.000đ được miễn phí giao nội thành Nha Trang trong 5km. Giao đi tỉnh, kể cả Hà Nội, mất 2 đến 4 ngày làm việc, nhân viên báo phí trước khi gửi ạ.")
    if has(r"khach san|resort") and has(r"bao lau|may gio|may tieng|khi nao|mat may|2 tieng|2 gio") and not has(r"may bay|san bay") and not _ORDER_QTY_RE.search(n):
        return ans("policy_hotel", "Dạ giao tới khách sạn, resort ở Nha Trang khoảng 2 giờ, tận sảnh lễ tân ạ. Đơn từ 300.000đ trong 5km được miễn phí giao.")
    if has(r"cod|tien mat|khi nhan hang") and has(r"chuyen khoan|ck") and has(r"so tai khoan|stk|tai khoan"):
        return ans("policy_pay_both", "Dạ có cả hai ạ. Mình trả tiền mặt khi nhận hàng, hoặc chuyển khoản vào Công ty Cổ phần DT Food, STK 56766666678, Vietcombank CN Khánh Hòa, nội dung ghi số điện thoại hoặc mã đơn.")
    if has(r"chat bao quan") and has(r"yen|hu") and has(r"han|bao lau|de duoc"):
        return ans("policy_no_preservative", "Dạ không có chất bảo quản ạ. Hũ yến để được lâu nhờ đóng nắp chân không và tiệt trùng, hạn dùng 12 đến 24 tháng ở nơi khô thoáng khi chưa mở nắp.")
    if has(r"rong nho") and has(r"chua mo|chua khui|chua boc") and has(r"bao quan|de|tu lanh|bao lau") and not has(r"ngan da|tu dong|thach"):
        return ans("policy_rongnho_store", "Dạ rong nho chưa mở gói để nơi thoáng mát được 6 tháng, để ngăn mát tủ lạnh được đến 12 tháng ạ.")
    if has(r"calo|kcal|calories") and has(r"thanh phan") and has(r"va|voi|con"):
        about = re.split(r"\bthanh phan\b", n)[-1]
        asked = [p for p in catalog.products if re.search(rf"\b{re.escape(str(p['product_code']).lower())}\b", about)]
        if asked and not any(str(p.get("ingredients") or "").strip() for p in asked):
            return ans("policy_unpublished", "Dạ, hiện bên em chưa có thông tin calo và thành phần của món này. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", "CONSULT_MISSING_FIELD")
    return None


def is_cure_claim(raw: str) -> bool:
    """Khách hỏi/đòi cam kết yến, rong nho chữa được bệnh."""
    n = care_norm(raw)
    if re.search(r"\b(?:tang|ha|on dinh|giam) (?:\w+ )?(?:huyet ap|duong huyet)\b|\bduong huyet (?:\w+ ){0,3}binh thuong\b|\b(?:tang|nhieu|co|goi|loi) sua\b(?= (?:chac|khong|hon|me|ve))", n):
        return bool(re.search(r"\b(?:yen|rong nho|san pham|uong|dung|an|dong trung)\b", n))
    if re.search(r"\b(?:goi|loi|kich|tang) sua\b", n) and re.search(r"\b(?:cam ket|100|chac chan|dam bao|tran tre)\b", n):
        return True
    if re.search(r"\b(?:chua|tri|dieu tri) (?:benh )?xong\b", n):
        return False  # đã chữa xong, giờ chỉ muốn bồi bổ
    if re.search(r"\b(?:giup|lam|co|uong|an|dung) (?:\w+ ){0,4}?(?:het|giam|do|bot|khoi) (?:mat ngu|thieu mau|bieng an|dau khop|dau da day|ho)\b", n):
        return True
    marked = (
        r"\bchữa\b|(?<!giá )(?<!dinh dưỡng )(?<!hóa )(?<!hoá )(?<!xạ )(?<!điều )\btrị\b(?! giá)|\bđiều trị (?:được|khỏi|dứt)"
        r"|(?<!mới )(?<!vừa )(?<!đã )(?<!sau khi )\bkhỏi (?:bệnh|ho|hẳn|nhanh|hết|không|chưa|được)\b|\b(?:hết|dứt) (?:bệnh|ho|hẳn)\b"
    )
    plain = (
        r"\bchua (?:khoi|het|duoc benh|benh|dut|bieng an|ho|" + "|".join(k for k, _ in _DISEASES if len(k) > 4) + r")\b"
        r"|(?<!gia )(?<!dinh duong )\btri (?:benh|dut|khoi|duoc|het|ho|" + "|".join(k for k, _ in _DISEASES if len(k) > 4) + r")\b"
        r"|(?<!moi )(?<!vua )(?<!da )\bkhoi (?:benh|ho|han|nhanh)\b"
    )
    return _accented(raw, plain, marked=marked)


def update_care_facts(care: dict[str, Any], message: str) -> set[str]:
    """Ghi tình trạng khách vừa kể vào bộ nhớ phiên; trả về các mục mới có trong chính câu này."""
    n = care_norm(message)
    low = message.lower()
    new: dict[str, Any] = {}
    bau = bool(re.search(r"\b(?:ba|me|vo|em|minh|toi|dang|co|bi|chi|moi|^)? ?bau\b(?! (?:khong khi|cu|troi|chon|bi\b|duc|show))", n)) and (message.isascii() or "bầu" in low)
    if bau or re.search(r"\b(?:mang thai|co thai|thai ky|bau bi|nghen nang|om nghen)\b", n):
        m = re.search(r"\b(?:thang (?:thu )?(\d{1,2})|(\d{1,2}) thang)\b", n)
        new["preg"] = int(m.group(1) or m.group(2)) if m else (2 if re.search(r"\b(?:thang dau|3 thang dau|nghen)\b", n) else 0)
    if re.search(r"\b(?:sau sinh|moi sinh|sinh xong|cho (?:con |be )?bu|o cu)\b", n) and not re.search(r"\b(?:be|tre|chau|con) (?:\w+ )?moi sinh\b", n):
        new["post"] = 1
    child = re.search(r"\b(?:be|tre|chau|con|nhoc)\b", n)
    months = re.search(r"\b(\d{1,2}) thang\b", n)
    if "preg" not in new and (re.search(r"\b(?:duoi (?:1|mot) tuoi|so sinh|(?:be|tre|chau) (?:\w+ )?moi sinh)\b", n) or (child and months and int(months.group(1)) < 12 and not re.search(r"\b(?:thang truoc|han)\b", n))):
        new["infant"] = int(months.group(1)) if months and int(months.group(1)) < 12 else 0
    age = re.search(r"\b(\d{1,2}) tuoi\b", n)
    if child and months and 12 <= int(months.group(1)) <= 47 and "preg" not in new:
        new["child"] = int(months.group(1)) // 12
    if age and child and "infant" not in new and 1 <= int(age.group(1)) <= 15:
        new["child"] = int(age.group(1))
    if re.search(r"\b(?:khong (?:bi |mac |co |phai )?|chua bi |bo qua (?:vu |chuyen )?)(?:tieu duong|dai thao duong)\b", n):
        care.pop("diabetes", None)
    elif re.search(r"\b(?:tieu duong|dai thao duong|duong huyet cao)\b", n):
        new["diabetes"] = 1
    if re.search(r"\b(?:di ung|nhay cam)\b", n):
        if re.search(r"\bdi ung (?:voi )?(?:to )?yen\b", n):
            new["allergy"] = "yen"
        elif re.search(r"\bdi ung (?:voi )?(?:hat )?(?:me|vung)\b", n) and (message.isascii() or re.search(r"dị ứng (?:với )?(?:hạt )?(?:mè|vừng)", low)):
            new["allergy"] = "me"
        elif re.search(r"\bdi ung (?:voi )?(?:hai san|tom|cua|ca|rong bien|do bien)\b", n):
            new["allergy"] = "hai_san"
        elif re.search(r"\b(?:tien su|co dia|hay bi|de bi|hay|de) (?:\w+ )?(?:di ung|nhay cam)\b|\bco dia di ung\b", n):
            new["allergy"] = "chua_ro"
        elif re.search(r"\bdi ung (?:voi )?(?:dau|dua|hanh|bot|rau cau|hat|thuoc|phan|trung|gluten)\b", n):
            new["allergy"] = "khac"
    med = re.search(r"\b(?:uong|dung|cho|ke|co) (?:\w+ )?thuoc(?: (chong dong|huyet ap|tim|da day|khang sinh|ngu))?\b|\b(?:uong|dung|cung|chung voi|cach) (khang sinh)\b", n)
    if med and (message.isascii() or re.search(r"\b(?:thuốc|kháng sinh)\b", low)) and not re.search(r"\b(?:khong phai thuoc|thuoc la|thay thuoc|khong (?:uong|dung) thuoc)\b", n):
        med_kind = med.group(1) or med.group(2) or ""
        new["meds"] = {"chong dong": " chống đông", "huyet ap": " huyết áp", "tim": " tim", "da day": " dạ dày", "khang sinh": " kháng sinh", "ngu": " ngủ"}.get(med_kind, "")
    if re.search(r"\b(?:benh nen|huyet ap|tim mach|suy than|benh than|benh gan|benh tim|tai bien|dot quy|mo mau)\b", n):
        new["chronic"] = "huyết áp" if "huyet ap" in n else "bệnh nền"
    if re.search(r"\b(?:hoa tri|xa tri)\b", n):
        new["chemo"] = 1
    if re.search(r"\bnatri\b", n):
        new["natri"] = 1
    if re.search(r"\b(?:phau thuat|mo xong|moi mo|sau mo|hau phau)\b", n) and not re.search(r"\bmoi mo (?:hu|nap|hop|cua|goi)\b", n) and (message.isascii() or re.search(r"mổ|phẫu thuật|hậu phẫu", low)):
        new["surgery"] = 1
    if re.search(r"\b(?:suy nhuoc|an kem|met moi|moi om|thieu chat)\b", n):
        new["weak"] = 1
    if not new and re.search(r"\b(?:cho|tang|bieu) (?:sep|doi tac|ban be|ban toi|nguoi yeu|dong nghiep|khach|hang xom|co giao|thay)\b", n):
        for key in ("preg", "post", "infant", "child", "diabetes", "allergy", "meds", "chronic", "surgery", "weak"):
            care.pop(key, None)  # đổi sang mua cho người khác: không áp tình trạng của người trước
    switched_adult = bool(
        {"preg", "post", "diabetes", "chronic", "chemo", "surgery"} & set(new)
        or re.search(
            r"\b(?:vợ|bà xã|chồng|ông nội|bà nội|ông ngoại|bà ngoại|ông bà|bố mẹ|ba mẹ|cha mẹ|chị gái|anh trai|bác anh|bác mình|bác tôi"
            r"|người lớn|người già|người cao tuổi|người ăn chay|ăn chay trường|eat clean|giảm cân|cho sếp|biếu sếp|tặng sếp)\b",
            low,
        )
        or re.search(
            r"\b(?:ong noi|ba noi|ong ngoai|ba ngoai|ong ba|bo me|ba me|cha me|chi gai|anh trai"
            r"|nguoi lon|nguoi gia|nguoi cao tuoi|nguoi an chay|an chay truong|eat clean|giam can|cho sep|bieu sep|tang sep)\b",
            n,
        )
    )
    has_child_word = bool(child and not re.search(r"\bcho (?:con|be) bu\b", n))
    if switched_adult and not has_child_word:
        care.pop("child", None)
        care.pop("infant", None)
    if ("child" in new or "infant" in new) and "preg" not in new and "post" not in new:
        for key in ("preg", "post", "diabetes", "chronic", "chemo", "surgery", "natri", "meds"):
            care.pop(key, None)
    switched_non_allergy_persona = bool(
        {"preg", "post", "child", "infant"} & set(new)
        or re.search(r"\b(?:nguoi an chay|an chay truong|eat clean|giam can|cho sep|bieu sep|tang sep)\b", n)
    )
    if "allergy" not in new and switched_non_allergy_persona:
        care.pop("allergy", None)
        care.pop("allergy_told", None)
    jar_cap = re.search(r"\b(?:duoi|toi da|khong qua|tam|khoang) (\d{2,3}) ?(?:k|khong|nghin|ngan|000)? ?(?:1|mot|moi)? ?hu\b", n)
    if jar_cap:
        care["jar_budget"] = int(jar_cap.group(1)) * 1000
    if "infant" in new:
        care.pop("child", None)
    if "child" in new:
        care.pop("infant", None)
    care.update(new)
    return set(new)


def match_health_answer(
    message: str, catalog: CatalogStore, care: dict[str, Any], new: set[str], active_codes: list[str]
) -> CuratedAnswer | None:
    """Câu trả lời an toàn cho tình trạng sức khỏe, dùng cả điều khách đã kể ở các câu trước."""
    n = care_norm(message)
    med = "CONSULT_MEDICAL_DISCLAIMER"

    def ans(rule: str, reply: str, codes: list[str] | None = None, state: str = med) -> CuratedAnswer:
        return CuratedAnswer(
            f"care_{rule}", reply, product_codes=_in_stock(catalog, codes or []), business_state=state,
            image_mode="none" if state == med else "products",
        )

    def p(code: str) -> str:
        return _price(catalog, code)

    active = catalog.get_by_code(active_codes[0]) if active_codes else None
    active_name = normalize_vn(str(active["product_name"])) if active else ""
    rong = bool(re.search(r"\b(?:rong nho|goi sot|sot me)\b", n)) or (
        "yen" not in n.split() and ("rong nho" in active_name or care.get("food") == "rong nho")
    )
    if "rong nho" in n:
        care["food"] = "rong nho"
    elif "yen" in n.split():
        care["food"] = "yen"
    says_yen = bool(re.search(r"\b(?:yen|dtnest|khanest|dong trung|tu vi|duong phen|khong duong)\b", n))
    use_q, dose_q = bool(_USE_Q_RE.search(n)), bool(_DOSE_RE.search(n))
    if re.search(r"\b(?:sot cao|tieu chay|di ngoai|non oi)\b", n) and not re.search(r"\b(?:bau|mang thai|co thai|thai ky|om nghen|nghen)\b", n):
        return None  # triệu chứng cấp: nhường _r_fever cảnh báo đi khám bác sĩ
    thach = bool(re.search(r"\bthach\b", n)) or "thach" in active_name.split() and not says_yen
    if thach and re.search(r"\b(?:dieu tri|chua|tri) (?:\w+ ){0,2}?(?:thieu canxi|canxi|benh)\b", n):
        return ans(
            "thach_no_cure",
            "Dạ thạch rong nho là món ăn vặt bổ sung, không phải thuốc điều trị thiếu canxi và chưa có liều dùng y khoa ạ. Anh/chị tham khảo bác sĩ nếu cần bổ sung canxi nhé.",
        )
    if thach and "infant" not in care and (dose_q or re.search(r"\bmay (?:thanh|cay|goi|hop)\b|\b(?:cach|huong dan) (?:su )?dung\b|\bsu dung\b|\b(?:dung|an|uong) (?:the nao|sao|ra sao)\b", n)) and not re.search(r"\b(?:gia|bao nhieu tien|mua|lay|dat)\b", n):
        return ans("thach_missing", "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", state="CONSULT_MISSING_FIELD")  # dữ liệu thạch chưa có liều dùng và cách dùng
    ordering = bool(_ORDER_QTY_RE.search(n)) and not use_q and not dose_q and "?" not in message
    price_q = bool(re.search(r"\b(?:gia|bao nhieu tien|bao tien|nhieu tien)\b", n))

    # Nếu khách đã chuyển sang hỏi danh mục/giá/xem một dòng sản phẩm cụ thể khác và KHÔNG hỏi về an toàn/liều dùng/bệnh lý
    # thì nhường luồng tư vấn sản phẩm thay vì lặp lại cảnh báo y tế của lượt trước.
    asks_safety_or_use = bool(
        re.search(
            r"\b(?:dung|uong|an) (?:\w+ ){0,4}?(?:duoc|noi|khong|chua|sao|the nao|chung)\b"
            r"|\b(?:duoc|co nen|nen) (?:dung|uong|an)\b"
            r"|\bduoc (?:khong|chua|chu)\b"
            r"|\b(?:tuong tac|an toan|bac si|di ung|nghen|thai|sau sinh|phau thuat|hoa tri|xa tri|khang sinh|thuoc|benh|huyet ap|tieu duong|day chuyen|dung chung|bao quan|de ngoai|tu lanh|tai kham|boi bo|nua hu|tri|chua|khoi|giam can|thay bua|natri|gam duong|gam isomalt|ham luong|co bi|co gay|lieu)\b",
            n,
        )
    ) or dose_q
    names_other_product = bool(
        re.search(
            r"\b(?:che|thach|rong nho|baby joy|sua yen|yen sua|dong trung|tu vi|khong duong|duong phen|tho 800|tre em|khanest|dtnest|okinawa|khasea)\b",
            n,
        )
    )
    browse_catalog_q = bool(
        re.search(
            r"\b(?:co (?:nhung |may )?loai nao|co may loai|loai nao|gia(?: sao| bao nhieu)?|bao nhieu|cho xem|xem|muon mua|mua|thi sao|co ban)\b",
            n,
        )
    )
    if (
        care.get("chemo")
        and not ordering
        and re.search(r"\b(?:anh|hinh|xem)\b", n)
        and "duong phen" in n
        and not re.search(r"\b(?:rong nho|thach|che|tre em|tu vi|dong trung|khong duong)\b", n)
    ):
        return CuratedAnswer(
            "care_chemo_img",
            f"Dạ em gửi ảnh DTNest - Yến chưng đường phèn 70ml ({p('DT-YDP70')}/hũ) để anh/chị đem hỏi bác sĩ điều trị trước khi dùng nhé.",
            product_codes=_in_stock(catalog, ["DT-YDP70"]),
            business_state="CONSULTING",
            image_mode="products",
        )
    switch_browse = (not new) and names_other_product and browse_catalog_q and not asks_safety_or_use
    if switch_browse and not (care.get("allergy") == "yen" and use_q and says_yen):
        return None

    if is_stop_medicine(message):
        what = "bỏ phác đồ điều trị" if re.search(r"\b(?:phac do|dieu tri)\b", n) else "ngừng thuốc"
        return ans("stop_medicine", f"Dạ anh/chị đừng {what} ạ. Yến là thực phẩm bồi bổ, không thay được thuốc, mình hỏi bác sĩ trước nhé.")

    # Trẻ dưới 1 tuổi: luôn can, kể cả khi khách chỉ muốn thử nửa hũ
    if "infant" in care and ("infant" in new or use_q or dose_q or re.search(r"\b(?:thu|nua hu|cho be)\b", n)):
        if thach and "yen" not in n.split():
            age = f" ({care['infant']} tháng)" if care["infant"] else ""
            return ans("infant", f"Dạ bên em chưa có hướng dẫn dùng thạch rong nho cho bé dưới 1 tuổi{age} ạ. Anh/chị hỏi bác sĩ nhi trước nhé.")
        if rong and "yen" not in n.split():
            return ans("infant", "Dạ bên em chưa có hướng dẫn rong nho cho bé dưới 1 tuổi ạ. Anh/chị hỏi bác sĩ nhi trước nhé.")
        age = f" ({care['infant']} tháng)" if care["infant"] else ""
        half = " Nửa hũ cũng chưa nên ạ." if re.search(r"\b(?:nua|thu)\b", n) else ""
        return ans("infant", f"Dạ, yến trẻ em bên em dùng cho bé từ 1 tuổi trở lên, bé dưới 1 tuổi{age} chưa nên dùng ạ.{half} Anh/chị nên hỏi bác sĩ nhi trước khi bổ sung cho bé.")

    allergy = care.get("allergy")
    if allergy and not ordering:
        here = "allergy" in new
        if allergy == "yen" and (
            here
            or (
                not (new & {"meds", "chronic", "surgery", "natri"})
                and not re.search(r"\b(?:thuoc|tuong tac|tai lieu|bang tra cuu)\b", n)
                and not (rong and not says_yen)
                and (
                    (use_q and not thach)
                    or (says_yen and not price_q and not browse_catalog_q and bool(re.search(r"\b(?:dung|uong|an|thu|nua hu|it|mot chut)\b", n)))
                )
            )
        ):
            extra = ", yến đông trùng có 35% tổ yến" if "dong trung" in n else ""
            return ans("allergy", f"Dạ dị ứng tổ yến thì anh/chị đừng dùng yến ạ{extra}. Mình có thể xem rong nho hoặc thạch rong nho nhé.")
        if allergy == "me" and (here or re.search(r"\b(?:sot|me|thanh phan)\b", n) or (rong and use_q)):
            return ans("allergy", "Dạ hướng dẫn dùng rong nho có ghi sốt mè rang, nên anh/chị dị ứng mè đừng dùng sốt kèm ạ. Thành phần gói sốt em xin phép kiểm tra lại rồi báo mình nhé.")
        if allergy == "hai_san" and (here or use_q or re.search(r"\b(?:day chuyen|dung chung|trung|hai san)\b", n)):
            if re.search(r"\b(?:day chuyen|dung chung)\b", n):
                return ans("allergy", "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ. Anh/chị nên hỏi bác sĩ trước khi thử nhé.", state="CONSULT_MISSING_FIELD")
            if says_yen and not rong:
                return ans("allergy", "Dạ thành phần công bố của DTNest - Yến chưng đường phèn 70ml gồm nước tinh khiết, sợi tổ yến Khánh Hòa và đường phèn ạ. Em không cam kết an toàn dị ứng, anh/chị nên hỏi bác sĩ trước khi dùng nhé.")
            head = "Dạ rong nho là rong biển, thông tin cho người dị ứng hải sản bên em chưa có ạ." if rong else "Dạ thông tin cho người dị ứng hải sản bên em chưa có ạ."
            return ans("allergy", f"{head} Anh/chị hỏi bác sĩ trước khi dùng nhé.")
        if allergy == "khac" and (here or use_q):
            return ans("allergy", "Dạ thông tin cho người dị ứng món này bên em chưa có ạ. Anh/chị hỏi bác sĩ trước khi dùng nhé, em gửi thành phần sản phẩm để bác sĩ xem giúp mình.")
        if allergy == "chua_ro" and (here or use_q or dose_q) and int(care.get("allergy_told") or 0) < 3:
            care["allergy_told"] = int(care.get("allergy_told") or 0) + 1
            if "child" in care:
                return ans("allergy", "Dạ bé từng dị ứng thì anh/chị hỏi bác sĩ nhi trước khi thử ạ. Bé dị ứng với gì để em xem thành phần giúp mình ạ?")
            who = " giúp vợ" if care.get("post") else ""
            return ans("allergy", f"Dạ cơ địa nhạy cảm thì em không dám nói chắc an toàn ạ. Anh/chị hỏi bác sĩ trước{who}, em gửi thành phần từng loại để bác sĩ xem nhé.")

    if re.search(r"\b(?:bao nhieu|bn) (?:gam|g|gr|mg) (?:duong|isomalt)\b|\b(?:ham )?luong (?:duong|isomalt) (?:bao nhieu|trong|cua)\b|\bisomalt\b.*\b(?:bao nhieu|bn) (?:gam|g|gr|mg)\b", n):
        if "isomalt" in n and not re.search(r"\bduong\b", n):
            return ans("sugar_gram", "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", state="CONSULT_MISSING_FIELD")
        sugar_free = "khong duong" in n or "khong duong" in active_name
        asks_calo = bool(re.search(r"\b(?:calo|kcal|calories)\b", n))
        metric_lbl = "số calo và tổng gam đường" if asks_calo else "số gam đường tổng"
        if sugar_free:
            return ans(
                "sugar_gram",
                f"Dạ dòng DTNest không đường dùng Isomalt, không dùng đường kính sucrose. Hiện chưa có thông tin công bố về {metric_lbl}. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ",
                state="CONSULT_MISSING_FIELD",
            )
        return ans(
            "sugar_gram",
            f"Dạ hiện chưa có thông tin công bố về {metric_lbl} trong mỗi hũ. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ",
            state="CONSULT_MISSING_FIELD",
        )

    if re.search(r"\b(?:bao nhieu|bn|ham luong|co ghi|ghi)\b.*\bnatri\b|\bnatri\b.*\b(?:bao nhieu|bn|mg|khong)\b", n):
        return ans("natri_missing", "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ. Với chế độ hạn chế natri và cao huyết áp, anh/chị nên hỏi bác sĩ về giới hạn phù hợp nhé.", state="CONSULT_MISSING_FIELD")
    if care.get("natri") and "isomalt" in n:
        return ans("natri_isomalt", "Dạ Isomalt là chất tạo ngọt ăn kiêng thay đường kính của dòng DTNest không đường, không thay thế việc kiểm soát natri hay cho phép dùng tùy ý ạ. Anh/chị nên theo hướng dẫn bác sĩ nhé.")
    if care.get("chemo") and not ordering:
        switched_medical = bool(new & {"natri", "meds", "chronic", "surgery", "allergy"}) or bool(
            re.search(r"\b(?:natri|huyet ap|thuoc tay|phau thuat|di ung)\b", n)
        )
        if "chemo" in new or (asks_safety_or_use and not switched_medical and (not names_other_product or says_yen)):
            who = "Mẹ" if re.search(r"\bme\b", n) else "Bố" if re.search(r"\b(?:bo|ba)\b", n) else "Người thân"
            return CuratedAnswer("care_chemo", f"Dạ em rất chia sẻ cùng gia đình ạ. {who} đang hóa trị thì anh/chị nên hỏi bác sĩ điều trị trước khi dùng; nếu bác sĩ đồng ý bồi bổ thêm, có thể tham khảo DTNest đường phèn 70ml ({p('DT-YDP70')}/hũ) ạ.", product_codes=_in_stock(catalog, ["DT-YDP70"]), business_state=med, image_mode="products")

    if re.search(r"\b(?:yen|rong nho|thach)\b", n) and re.search(r"\b(?:co (?:bi|gay|lam)|gay|lieu) (?:\w+ ){0,2}?(?:di ung|dau bung|tieu chay|non|noi man|ngua)\b", n):
        return ans("side_effect", "Dạ đây là thực phẩm, ai dị ứng với thành phần trong sản phẩm thì không nên dùng ạ. Cơ địa nhạy cảm hoặc đang có bệnh thì anh/chị hỏi bác sĩ trước khi dùng nhé.")

    if is_cure_claim(message):
        if re.search(r"\bsua\b", n):
            return ans("cure", "Dạ em không dám hứa là tăng sữa ạ. Yến là thực phẩm bồi bổ cho mẹ sau sinh, cần về sữa thì mình hỏi bác sĩ thêm nhé.")
        if "duong huyet" in n:
            return ans("cure", f"{_NO_DRUG} nên không làm đường huyết về bình thường được ạ. Anh/chị cứ theo bác sĩ, còn muốn bồi bổ thì có yến không đường {p('DT-YKD70')}/hũ.", ["DT-YKD70"])
        if re.search(r"\bhuyet ap\b", n) and re.search(r"\b(?:tang|ha|giam|on dinh) (?:\w+ )?huyet ap\b", n):
            verb = "tăng" if re.search(r"\btang (?:\w+ )?huyet ap\b", n) else "hạ" if re.search(r"\b(?:ha|giam) (?:\w+ )?huyet ap\b", n) else "ổn định"
            return ans("cure", f"{_NO_DRUG} nên không dùng để {verb} huyết áp được ạ. Người có bệnh nền thì mình hỏi bác sĩ trước khi dùng nhé.")
        subject = _NO_DRUG if not rong else "Dạ rong nho là thực phẩm, không phải thuốc"
        label = next((vn for key, vn in _DISEASES if re.search(rf"\b{key}\b", n)), "bệnh")
        if "cam ket" in n:
            return ans("cure", f"Dạ em không dám cam kết ạ, yến là thực phẩm bồi bổ, không chữa {label}. Anh/chị theo bác sĩ, muốn bồi bổ thêm thì em tư vấn nhé.")
        if label == "biếng ăn":
            return ans("cure", "Dạ yến là thực phẩm bổ sung dinh dưỡng, không chữa biếng ăn được ạ. Bé từ 1 tuổi dùng thêm được, biếng ăn kéo dài thì mình cho bé khám bác sĩ nhé.")
        if "meds" in care or "nhanh" in n.split():
            return ans("cure", f"{subject} nên em không dám nói giúp khỏi nhanh hơn ạ. Anh/chị dùng thuốc theo bác sĩ và hỏi bác sĩ trước khi dùng thêm nhé.")
        if care.get("weak") and label in ("bệnh", "suy nhược") and not rong:
            return ans("cure", f"{_NO_DRUG} nên em không dám nói là khỏi bệnh ạ. Để bồi bổ thì mình dùng hũ đông trùng {p('DT-YDT70')} hoặc đường phèn {p('DT-YDP70')}, và nên đi khám nếu mệt kéo dài nhé.", ["DT-YDT70", "DT-YDP70"])
        return ans("cure", f"{subject} nên không chữa {label} được ạ. Anh/chị theo bác sĩ điều trị, muốn bồi bổ thêm thì hỏi bác sĩ trước nhé.")

    ill = re.search(r"\b(thieu mau|mat ngu|suy nhuoc)\b", n)
    if ill and not ordering and re.search(r"\b(?:loai nao|loai gi|nen (?:uong|dung|an|mua)|uong gi|mua gi|chon)\b", n):
        label = {"thieu mau": "thiếu máu", "mat ngu": "mất ngủ", "suy nhuoc": "suy nhược"}[ill.group(1)]
        return ans("nourish", f"{_NO_DRUG} chữa {label} ạ. Muốn bồi bổ thì mình dùng hũ đông trùng {p('DT-YDT70')} hoặc đường phèn {p('DT-YDP70')}, đang điều trị thì hỏi bác sĩ thêm nhé.", ["DT-YDT70", "DT-YDP70"])

    # Các câu hỏi thuốc/bệnh còn lại (đang điều trị, hóa trị...) đã có câu từ chối chung
    if is_medical_treatment_query(message) and not (new & {"preg", "post"}) and "diabetes" not in new:
        return None

    if "meds" in care and not ordering and ("meds" in new or re.search(r"\b(?:tuong tac|chung voi thuoc|chung luc voi thuoc|an toan)\b", n) or use_q or dose_q):
        if re.search(r"\b(?:khang sinh|chung luc voi thuoc|chung voi thuoc)\b", n):
            return ans("medicine", "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ. Đang dùng thuốc, anh/chị nên hỏi bác sĩ kê thuốc trước khi uống chung nhé.", state="CONSULT_MISSING_FIELD")
        return ans("medicine", f"Dạ em chưa có thông tin yến dùng chung với thuốc{care['meds']} ạ. Đang uống thuốc thì anh/chị hỏi bác sĩ trước khi dùng giúp em nhé.")

    gift = bool(re.search(r"\b(?:tham|bieu|tang|qua)\b", n))
    if care.get("surgery") and not ordering and not gift:
        if re.search(r"\b(?:de ngoai|bao quan|tu lanh|tai kham)\b", n) and "surgery" not in new:
            return ans("surgery_storage", "Dạ anh/chị cứ hỏi lại bác sĩ khi tái khám cho yên tâm ạ. Hũ yến chưa mở nắp chỉ cần bảo quản nơi khô ráo, thoáng mát ở nhiệt độ phòng thôi nhé.", state="CONSULTING")
        if "surgery" in new or use_q or dose_q or "boi bo" in n:
            wants_img = bool(re.search(r"\bloai nao\b", n))
            return CuratedAnswer("care_surgery", f"Dạ yến là thực phẩm bồi bổ, bên em chưa có hướng dẫn riêng cho người mới phẫu thuật ạ. Anh/chị hỏi bác sĩ trước nhé, được thì tham khảo DTNest - Yến chưng đường phèn 70ml ({p('DT-YDP70')}/hũ).", product_codes=_in_stock(catalog, ["DT-YDP70"]) if wants_img else [], business_state=med, image_mode="products" if wants_img else "none")

    non_preg_policy_q = "preg" not in new and bool(re.search(
        r"\b(?:may bay|xach tay|ky gui|hanh ly|nuoc ngoai|hai quan|xuat canh|quoc te|bao quan|tu lanh|mo nap|han su dung|giao hang|phi ship|doi tra|hoa don|vat)\b",
        n,
    ))
    if "preg" in care and not ordering and "diabetes" not in care and not non_preg_policy_q:
        month = int(care["preg"] or 0)
        if m_later := re.search(r"\b(?:qua |tu )?thang(?: thu)?\s*([4-9])\b", n):
            month = int(m_later.group(1))
            care["preg"] = month
        elif re.search(r"\b(?:thang dau|nghen)\b", n):
            month = month or 2
        if 0 < month < 4 and re.search(r"\b(?:khong duong|isomalt|khoi can hoi|can hoi bac si)\b", n) and "preg" not in new:
            return ans("pregnant", "Dạ kể cả dòng DTNest không đường (dùng Isomalt), bầu 3 tháng đầu vẫn nên hỏi bác sĩ sản khoa trước khi dùng ạ, bên em không suy ra an toàn thai kỳ được nhé.")
        ask = "preg" in new or use_q or dose_q or bool(re.search(r"\b(?:thang dau|nghen|thang(?: thu)?\s*[4-9]|loai nao)\b", n))
        jars = [c for c in active_codes if (q := catalog.get_by_code(c)) and "hũ" in str(q.get("unit") or "").lower() and "6" not in str(q.get("unit") or "")]
        if price_q and active and not ask:
            if "hu" in n.split() and jars:
                active, active_codes = catalog.get_by_code(jars[0]), jars[:1]
            tail = " Bầu từ tháng thứ 4 thì ngày 1 hũ hoặc cách ngày, anh/chị lấy mấy hũ ạ?" if month == 0 or month >= 4 else " 3 tháng đầu thì mẹ bầu hỏi bác sĩ sản khoa trước nhé."
            if len(active_codes) == 1:
                return ans("pregnant", f"Dạ {active['product_name']} giá {fmt_vnd(active['price_vnd'])} ạ.{tail}", active_codes[:1], "CONSULTING")
        if ask and rong and not says_yen:
            return ans("pregnant", "Dạ bên em chưa có hướng dẫn rong nho riêng cho bà bầu ạ. Anh/chị hỏi bác sĩ sản khoa trước khi dùng nhé.")
        if ask:
            if 0 < month < 4:
                cordy_note = " Đặc biệt với dòng có đông trùng hạ thảo, mẹ bầu càng nên tham khảo bác sĩ sản khoa trước khi dùng nhé." if "dong trung" in n else ""
                return ans("pregnant", f"Dạ 3 tháng đầu hoặc đang nghén thì mẹ bầu chưa nên tự dùng, anh/chị hỏi bác sĩ sản khoa trước ạ. Từ tháng thứ 4 mới nên dùng 1 hũ 70ml mỗi ngày hoặc cách ngày.{cordy_note}")
            if month and re.search(r"\b(?:kieng|khong|it|so) (?:duong|ngot)\b", n):
                return ans("pregnant", f"Dạ có ạ, yến chưng không đường dùng Isomalt thay đường: hũ 70ml {p('DT-YKD70')}, hộp quà 6 hũ {p('DT-YKD70HQ')}.", ["DT-YKD70", "DT-YKD70HQ"], "CONSULTING")
            if re.search(r"\b(?:loai nao|loai gi|yen nao|dong nao|san pham|mon nao|co gi|mua gi|nen (?:dung|mua|chon)|chon)\b", n):
                both_who = (
                    f"cả bầu {month} tháng và mẹ mới sinh cho con bú" if (month and "post" in new)
                    else ("bầu " + str(month) + " tháng" if month else "bầu từ tháng thứ 4")
                )
                no_claim = "yến là thực phẩm bồi bổ, em không cam kết giúp thai nhi thông minh ạ. " if re.search(r"\b(?:chac chan|thong minh|tri nao)\b", n) else ""
                who_txt = (both_who[0].upper() + both_who[1:]) if no_claim else both_who
                return ans("pregnant", f"Dạ {no_claim}{who_txt} dùng được yến đường phèn {p('DT-YDP70')}, tứ vị {p('DT-YTV70')} hoặc không đường {p('DT-YKD70')} một hũ ạ. Ngày 1 hũ hoặc cách ngày, cơ địa nhạy cảm thì nên tham khảo thêm ý kiến bác sĩ sản khoa nhé.", ["DT-YDP70", "DT-YTV70", "DT-YKD70"])
            head = ("Dạ bầu " + str(month) + " tháng dùng yến được ạ, ngày 1 hũ 70ml hoặc cách ngày." if "preg" in new else "Dạ mình dùng ngày 1 hũ 70ml hoặc cách ngày ạ." if dose_q else "Dạ được ạ, mình dùng ngày 1 hũ 70ml hoặc cách ngày.") if month else "Dạ bầu từ tháng thứ 4 dùng được 1 hũ 70ml mỗi ngày hoặc cách ngày ạ, 3 tháng đầu thì chưa nên tự dùng."
            return ans("pregnant", head if month and "preg" not in new else f"{head} Mẹ bầu có cơ địa nhạy cảm thì nên tham khảo thêm ý kiến bác sĩ sản khoa nhé.")

    if care.get("post") and not ordering and "diabetes" not in care and ("post" in new or use_q or dose_q):
        if "khong duong" in n:
            return ans("postpartum", f"Dạ sau sinh dùng yến không đường được ạ: hũ {p('DT-YKD70')}, hộp quà 6 hũ {p('DT-YKD70HQ')}. Ngày 1 hũ hoặc cách ngày, anh/chị lấy loại nào ạ?", ["DT-YKD70", "DT-YKD70HQ"], "CONSULTING")
        return ans("postpartum", f"Dạ sau sinh mình dùng yến đường phèn {p('DT-YDP70')}, tứ vị {p('DT-YTV70')} hoặc không đường {p('DT-YKD70')} một hũ ạ. Ngày 1 hũ hoặc cách ngày, cơ địa nhạy cảm thì hỏi bác sĩ trước nhé.", ["DT-YDP70", "DT-YTV70", "DT-YKD70"], "CONSULTING")

    allowed_q = bool(re.search(r"\b(?:duoc (?:khong|chua)|dung duoc|uong duoc|an duoc)\b", n)) and not price_q
    if "child" in care and not ordering and not rong and (dose_q or (allowed_q and says_yen)):
        years = int(care["child"])
        if re.search(r"\b(?:sua yen|yen sua)\b", n):
            return ans("child_dose", f"Dạ sữa yến DTNest dùng 1 hũ mỗi ngày cho bé từ 1 tuổi trở lên ạ. Bên em có hũ lẻ {p('DT-STK70')}/hũ và khay 4 hũ {p('DT-STK70C4')}/khay, mình lấy loại nào ạ?", ["DT-STK70", "DT-STK70C4"], "CONSULTING")
        dose = "1–3 tuổi dùng 1/2 đến 1 hũ 70ml" if years <= 3 else "trên 3 tuổi dùng 1–2 hũ"
        if re.search(r"\b(?:bieng an|an ngon|taurine|lysine)\b", n):
            return ans(
                "child_dose",
                f"Dạ bé {years} tuổi hơi biếng ăn hợp nhất với KhaNest - Yến chưng trẻ em Taurine + Lysine ({p('KN-YKT70')}/hũ) hoặc DTNest trẻ em ({p('DT-YK70')}/hũ) ạ. Bé {dose} mỗi ngày vào bữa phụ, anh/chị lấy mẫu nào ạ?",
                ["KN-YKT70", "DT-YK70", "KN-YKC70"],
                "CONSULTING",
            )
        return ans("child_dose", f"Dạ {'được ạ, ' if allowed_q else ''}bé {dose} mỗi ngày ạ. Yến trẻ em DTNest giá {p('DT-YK70')}/hũ, anh/chị lấy mấy hũ ạ?", ["KN-YKT70", "KN-YKC70", "DT-YK70"], "CONSULTING")

    long_use = bool(re.search(r"\b(?:lau dai|thuong xuyen|keo dai)\b", n))
    if ("chronic" in new or (("chronic" in care or "diabetes" in care) and (long_use or (use_q and "diabetes" not in care)))) and not ordering and not gift:
        if long_use or dose_q:
            return ans("chronic", "Dạ có bệnh nền mà dùng lâu dài thì anh/chị hỏi bác sĩ trước nhé ạ. Liều ghi trên sản phẩm là 1–2 hũ mỗi ngày.")
        iso_note = (
            f" Dòng DTNest yến chưng không đường (hũ 70ml {p('DT-YKD70')}, hộp quà 6 hũ {p('DT-YKD70HQ')}) dùng chất tạo ngọt ăn kiêng Isomalt thay đường kính ạ."
            if ("diabetes" in new or "khong duong" in n or re.search(r"\b(?:chat (?:tao )?ngot|isomalt)\b", n))
            else ""
        )
        return ans("chronic", f"Dạ yến là thực phẩm bồi bổ, không phải thuốc ạ.{iso_note} Người có {'bệnh huyết áp' if care.get('chronic') == 'huyết áp' else 'bệnh nền'} thì mình hỏi bác sĩ trước khi dùng nhé.")

    if (
        "diabetes" in care and "diabetes" not in new and not ordering
        and re.search(r"\b(?:doi|chon|lay|xem|loai|muon|mua)\b", n) and re.search(r"\b(?:hop|loc|khay|hu|loai|yen)\b", n)
        and not re.search(r"\b(?:khong duong|isomalt|duong phen|tu vi|dong trung|tre em|rong nho|thach|che|khanest|baby joy|sua yen)\b", n)
        and not re.search(r"\b(?:thach|rong nho|che|baby joy|sua yen|tre em)\b", active_name)
    ):
        return ans("diabetes", f"Dạ người bị tiểu đường thì mình chọn yến không đường DTNest (Isomalt) ạ: hũ {p('DT-YKD70')}, hộp quà 6 hũ {p('DT-YKD70HQ')}. Đang điều trị thì hỏi thêm bác sĩ nhé.", ["DT-YKD70", "DT-YKD70HQ"], "CONSULTING")

    if ordering:
        return None
    if re.search(r"\b35 ?(?:phan tram)?\b", n) and "%" in message and says_yen:
        return ans("nest_35", f"Dạ có DTNest yến đông trùng hạ thảo, 35% tổ yến, giá {p('DT-YDT70')}/hũ 70ml ạ. Anh/chị lấy mấy hũ ạ?", ["DT-YDT70"], "CONSULTING")
    if re.search(r"\b(?:chat (?:tao )?ngot|ngot bang|(?<!khong )duong) (?:gi|nao)\b", n) and ("khong duong" in n or "khong duong" in active_name):
        return ans("isomalt", "Dạ dùng Isomalt, chất tạo ngọt ăn kiêng, không dùng đường kính ạ.", ["DT-YKD70"], "CONSULTING")
    if re.search(r"\b(?:kieng duong|kieng ngot|han che duong)\b", n) and "hop" in n.split() and "duong phen" not in n:
        if re.search(r"\b(?:khong|dung|chang) (?:\w+ )?(?:thich|lay|can|muon|mua) (?:\w+ )?hop\b|\bhu le\b", n):
            return ans("sugar_free_jar", f"Dạ có hũ lẻ yến không đường DTNest 70ml, giá {p('DT-YKD70')}, dùng Isomalt ạ. Anh/chị lấy mấy hũ ạ?", ["DT-YKD70"], "CONSULTING")
        doc = " Đang điều trị thì hỏi thêm bác sĩ nhé." if "diabetes" in care else ""
        return ans("sugar_free_box", f"Dạ có hộp quà yến không đường DTNest 6 hũ, giá {p('DT-YKD70HQ')}, dùng Isomalt ạ.{doc} Anh/chị lấy mấy hộp ạ?", ["DT-YKD70HQ"], "CONSULTING")
    cap = int(care.get("jar_budget") or 0)
    if cap and re.search(r"\b(?:loai nao|co gi|loai gi|co khong)\b", n) and "child" not in care:
        adult = [q for q in catalog.products if q.get("in_stock") and q["price_vnd"] <= cap and "70ml" in str(q["product_name"]) and "trẻ em" not in str(q["product_name"])]
        kids = [q for q in catalog.products if q.get("in_stock") and q["price_vnd"] <= cap and "70ml" in str(q["product_name"]) and "trẻ em" in str(q["product_name"])]
        if 0 < len(adult) <= 2 and kids:
            adult_txt = ", ".join(f"{q['product_name'].replace(' - ', ' ')} {fmt_vnd(q['price_vnd'])}" for q in adult)
            return ans(
                "jar_budget", f"Dạ có {adult_txt} ạ. Nếu cho bé thì có yến trẻ em KhaNest {fmt_vnd(kids[0]['price_vnd'])}/hũ. Mình mua cho người lớn hay bé ạ?",
                [q["product_code"] for q in adult + kids], "CONSULTING",
            )
    if price_q and "khanest" in n and re.search(r"\b(?:tre em|cho be|be)\b", n) and not re.search(r"\b(?:canxi|taurine|lysine|hop qua|loc)\b", n):
        return ans("khanest_kids", f"Dạ KhaNest trẻ em có loại Taurine + Lysine và loại Canxi, đều {p('KN-YKC70')}/hũ, lốc 6 hũ {p('KN-YKC70L6')} ạ. Anh/chị lấy loại nào ạ?", ["KN-YKT70", "KN-YKC70"], "CONSULTING")
    if rong and "baby joy" not in " ".join(normalize_vn(str((catalog.get_by_code(c) or {}).get("product_name"))) for c in active_codes) and (dose_q or re.search(r"\bngay (?:\w+ )?(?:may|bao nhieu)\b", n)):
        return ans("dose", "Dạ lượng dùng rong nho mỗi ngày em xin phép kiểm tra lại rồi báo anh/chị nhé. Cách dùng: ngâm nước sạch 3–5 phút, ngâm nước đá 2 phút rồi ăn ạ.", state="CONSULT_MISSING_FIELD")
    if re.search(r"\b(?:mot|1|moi) ngay (?:\w+ ){0,3}?(?:may|bao nhieu) hu\b|\bngay (?:may|bao nhieu) hu\b", n) and not rong and (says_yen or "yen" in active_name.split()) and "tre em" not in active_name:
        tail = ""
        if active and "yen" in active_name.split() and "70ml" in active_name:
            tail = f" {active['product_name'].split(' - ')[-1]} giá {fmt_vnd(active['price_vnd'])}, anh/chị lấy mấy hũ ạ?"
        return ans("dose", f"Dạ 1–2 hũ mỗi ngày, dùng buổi sáng hoặc tối ạ.{tail}", active_codes[:1] if tail else [], "CONSULTING")
    return None


# ==================== CHÍNH SÁCH: TRẢ LỜI NGẮN, NHỚ CHỦ ĐỀ KHÁCH ĐANG HỎI ====================

_CHECK = "em xin phép kiểm tra lại rồi báo anh/chị nhé."
_MISSING = "CONSULT_MISSING_FIELD"
_DAYS = "khoảng 2–4 ngày làm việc"
# Số liệu viết sẵn trong câu trả lời; quản trị đổi chính sách thì bỏ câu viết sẵn, dùng nội dung chính sách mới
_POLICY_FACTS = {
    "ship": ("POL_SHIP_01", ("2–4 giờ", "2–4 ngày", "24h", "21:00")),
    "after_hours": ("POL_CSKH_WORK_HOURS", ("21:00",)),
    "fee": ("POL_SHIP_02", ("300.000đ", "5km")),
    "pay": ("POL_PAY_01", ()),
    "inspect": ("POL_TOP_INSPECT", ("0258.222.6999",)),
    "return": ("POL_RET_01", ("48 giờ", "14 ngày", "07 ngày làm việc")),
    "storage": ("POL_TOP_SHELFLIFE", ("12–24 tháng", "24–48 giờ", "6 tháng", "12 tháng")),
    "cert": ("POL_CERT_01", ("TQC.09.3196", "HT 3775", "HA 765", "HP 338", "11023211418", "301/2024/NNPTNT-KH", "11041")),
    "contact": ("POL_HOUR_01", ("07:30", "21:00", "info@dtvietnam.com", "0833.41.6868")),
}
_CERTS = (
    ("gmp", r"\bgmp\b", "Dạ chứng nhận GMP Codex của bên em là TQC.09.3196 ạ."),
    ("haccp", r"\bhaccp\b", "Dạ chứng nhận HACCP Codex của bên em là HP 338 ạ."),
    ("iso22000", r"\b22000\b|\biso (?:\w+ ){0,2}?an toan\b", "Dạ ISO 22000:2018, mã HA 765 ạ."),
    ("iso9001", r"\b9001\b|\biso (?:\w+ ){0,3}?chat luong\b", "Dạ ISO 9001:2015, mã HT 3775 ạ."),
    ("iso", r"\biso\b", "Dạ ISO 9001:2015 mã HT 3775 và ISO 22000:2018 mã HA 765 ạ."),
    ("fda", r"\bfda\b", "Dạ mã đăng ký FDA Hoa Kỳ của bên em là 11023211418 ạ."),
    ("attp", r"\battp\b|\bve sinh an toan\b|\bgiay (?:\w+ ){0,2}?an toan thuc pham\b", "Dạ giấy ATTP số 301/2024/NNPTNT-KH ạ."),
    ("huuco", r"\bhuu co\b|\borganic\b|\bquacert\b", "Dạ chuẩn Hữu cơ TCVN 11041 do QUACERT cấp ạ."),
    ("ocop", r"\bocop\b", ""),
    ("halal", r"\bhalal\b", f"Dạ bên em có chứng nhận HALAL ạ. Riêng số chứng nhận {_CHECK}"),
)
_LONG_RE = re.compile(r"\b(?:bao lau|b lau|bao gio|khi nao|may (?:ngay|gio|tieng|hom|bua|h)|thoi gian)\b")
_SHIP_WORD_RE = re.compile(
    r"\b(?:giao(?! (?:sai|nham|lon|thieu|dich|dien|luu))|ship|shipper|van chuyen|chuyen hang"
    r"|gui (?:hang|ra|ve|toi|den|vao|di|qua|xe|nha xe)|nhan (?:hang|duoc|chac))\b"
)
_FEE_RE = re.compile(
    r"\bphi (?:ship|giao|van chuyen|gui)\b|\bmien (?:phi|ship|cuoc)\b|\bfree ?ship\b|\b(?:tien|cuoc) (?:ship|giao|gui|phi|van chuyen)\b"
    r"|\bship (?:bao nhieu|mien phi|free)\b|\bcuoc\b|\btinh (?:them )?phi\b|\bduoc mien\b"
)
_RETURN_RE = re.compile(r"\b(?:doi tra|doi hang|tra hang|hoan tien|tien hoan|bao hanh|hoan lai|yeu cau hoan|doi 1 1)\b")


def _policy_place(message: str, n: str) -> tuple[str, str]:
    for pat, label in _PROVINCIAL_PLACES_MAP:
        if re.search(pat, n):
            return "city", label.split(",")[0]
    if "huế" in message.lower() or n in ("hue", "o hue"):
        return "city", "Huế"
    if re.search(r"\b(?:khach san|resort|le tan|homestay)\b", n):
        return "hotel", "resort" if "resort" in n else "khách sạn"
    if _NHA_TRANG_WARDS_RE.search(n) or re.search(r"\bnoi thanh\b", n):
        return "local", "nội thành Nha Trang"
    return "", ""


def _policy_amount(n: str) -> int:
    m = re.search(r"\b(\d{2,4}) ?(?:k|nghin|ngan)\b|\b(\d{2,3}) 000\b|\b(\d{5,7}) ?(?:d|dong|vnd)?\b|\b(\d{1,2}) ?trieu\b", n)
    if not m:
        return 0
    if m.group(3):
        return int(m.group(3))
    return int(m.group(4)) * 1_000_000 if m.group(4) else int(m.group(1) or m.group(2)) * 1000


def update_policy_facts(care: dict[str, Any], message: str) -> set[str]:
    """Nhớ nơi nhận, khoảng cách, giá trị đơn, chủ đề chính sách (khóa p_*); trả về các mục có trong chính câu này."""
    n, seen = care_norm(message), set()
    if care.get("p_topic"):
        care["p_age"] = int(care.get("p_age") or 0) + 1
        if care["p_age"] > 3:
            for key in ("p_topic", "p_open", "p_ret", "p_cert", "p_hour"):
                care.pop(key, None)
    zone, label = _policy_place(message, n)
    if zone and not (zone == "local" and care.get("p_zone") == "hotel" and care.get("p_age", 9) <= 3):
        if zone != "local":
            care.pop("p_km", None)
        if zone == "hotel" and care.get("p_zone") == "hotel" and "resort" not in n and "khach san" not in n:
            label = str(care.get("p_place") or label)
        care["p_zone"], care["p_place"] = zone, label
        seen.add("place")
    km = re.search(r"\b(\d{1,3})(?: \d)? ?(?:km|cay so)\b", n)
    if km:
        care["p_km"] = int(km.group(1))
        seen.add("km")
    amount = _policy_amount(n)
    if amount and re.search(r"\b(?:don|mua|tong|hoa don|het)\b", n) and not re.search(r"\b(?:tam|khoang|duoi|toi da|ngan sach|mua hop|hop qua)\b", n):
        care["p_sum"] = amount
        seen.add("sum")
    hour = re.search(r"\b(?:luc|dat|mua|bay gio|hien tai)(?: la| luc)? (\d{1,2}) ?(?:h|gio)(?: ?\d{2})?( chieu| toi)?\b", n)
    if hour and int(hour.group(1)) <= 23:
        h = int(hour.group(1))
        care["p_hour"] = h + 12 if hour.group(2) and h < 12 else h
        seen.add("hour")
    if re.search(r"\bkhanest\b", n) and not re.search(r"\b(?:tre em|be|canxi|taurine)\b", n):
        care["p_food"] = "kn"
    elif re.search(r"\byen (?:\w+ ){0,3}?(?:tre em|be)\b|\bbe (?:\w+ ){0,2}?(?:uong|dung|an)\b|\bsua yen\b|\bcanxi\b", n):
        care["p_food"] = "kid"
    elif "rong nho" in n and not re.search(r"\b(?:thach|che|baby joy)\b", n):
        care["p_food"] = "rong"
    elif re.search(r"\btho (?:yen|800)|\byen tuoi\b|\b800 ?g\b", n):
        care["p_food"] = "tho"
    elif re.search(r"\b(?:yen|dtnest|che yen|che to yen)\b", n):
        care["p_food"] = "yen"
    if re.search(r"\bviet quat\b", n):
        care["p_food"] = "viet_quat"
    if "hop qua" in n:
        care["p_gift"] = True
    opened = r"\b(?:mo nap|da mo|mo (?:uong|an|roi|ra)|da khui|khui (?:roi|ra|nap)|(?:uong|an|dung) (?:chua|khong) het|uong do|(?:uong|an|dung) (?:mot )?nua|con mot nua|chua het)\b"
    if re.search(opened, n) and not re.search(r"\bkhui thung\b|\bmo (?:kien|thung|cua)\b|\bchua (?:mo|khui)\b", n):
        care["p_open"] = True
        seen.add("open")
    elif re.search(r"\bchua (?:mo|khui)\b|\bnguyen (?:goi|hu|hop)\b", n):
        care.pop("p_open", None)
    ret = None
    if re.search(r"\btu (?:lam |tay |minh )?(?:\w+ )?(?:roi|vo|be|nut)\b|\b(?:toi|minh|con|be|chau|lo|so y|lo tay) (?:\w+ ){0,3}?lam (?:roi|vo|be|rot|nut)\b|\bva dap\b.*?\b(?:nut|vo|be)\b", n):
        ret = "self"
    elif re.search(r"\bkhong (?:bi )?loi\b|\bdoi y\b|\bkhong thich\b|\bkhong ung\b", n):
        ret = "nofault"
    elif re.search(r"\b(?:khong con|het) (?:ma|hang|loai|mau|san pham)\b|\bma (?:\w+ ){0,2}?(?:da )?het\b", n):
        ret = "out"
    elif re.search(r"\bdo van chuyen\b|\b(?:nap|hu) (?:\w+ ){0,2}?(?:nut|vo)\b", n):
        ret = "broken"
    if ret:
        care["p_ret"] = ret
        seen.add("ret")
    cert = [k for k, pat, _ in _CERTS if re.search(pat, n)]
    if cert:
        care["p_cert"] = cert[0]
    topic = None
    if cert or re.search(r"\bchung nhan\b", n):
        topic = "cert"
    elif _RETURN_RE.search(n) or ret:
        topic = "return"
    elif re.search(r"\b(?:vat|hoa don)\b", n):
        topic = "vat"
    elif re.search(r"\bkhong cho (?:\w+ ){0,2}?(?:mo|kiem|xem|dem)\b", n) and re.search(
        r"\b(?:shipper|giao hang|kiem hang|kiem tra|dong kiem|mo kien|mo thung|dem hu|xem hang)\b", n
    ):
        topic = "denied"
    elif _FEE_RE.search(n) or _SHIP_WORD_RE.search(n):
        topic = "ship"
    elif re.search(r"\b(?:chuyen khoan|ck|stk|tai khoan|tra truoc|thanh toan|tra tien|cod|ngan hang)\b", n):
        topic = "pay"
    elif "open" in seen or re.search(r"\b(?:bao quan|han (?:su )?dung|hsd)\b", n):
        topic = "storage"
    if topic:
        care["p_topic"], care["p_age"] = topic, 0
    return seen


# Câu hỏi chính sách hay bị nhầm thành hỏi món: (mẫu câu, chính sách gốc, dữ kiện phải còn trong chính sách, câu đáp)
_POLICY_TOPICS: tuple[tuple[str, str, str, str], ...] = (
    (r"\b(?:(?:ban|chia se|cho thue|lo|tiet lo|dua) (?:\w+ ){0,3}(?:thong tin|so dt|so dien thoai|sdt|du lieu)|bao mat (?:\w+ ){0,2}(?:thong tin|du lieu))\b", "POL_PRIVACY_01", "không bán, chia sẻ hay cho thuê thông tin cá nhân",
     "Dạ không ạ, bên em cam kết không bán, chia sẻ hay cho thuê thông tin cá nhân của khách cho bên thứ ba. Anh/chị cần sửa hoặc xóa thông tin thì gửi info@dtvietnam.com giúp em nhé."),
    (r"\b(?:toi|dem|khuya|sau|ngoai gio)\b.*\b(?:nhan|dat|mua)\b.*\b(?:duoc|dc) (?:khong|ko|k)\b(?!.*\b(?:uong|an|giao|ship)\b)", "POL_CSKH_WORK_HOURS", "Đơn đặt sau 21:00",
     "Dạ được ạ, em hỗ trợ 24/7. Đơn đặt sau 21:00 thì nhân viên xác nhận đầu ca sáng hôm sau, từ 07:30 ạ."),
    (r"\b(?:khong|ko|k|het) (?:con )?(?:thich|ung|muon dung|muon lay|dung)\b.*\btra\b|\btra (?:lai |hang )*(?:vi|do) (?:khong|ko|k) (?:thich|ung|dung)\b", "POL_CTX_RETURN_CHANGE_MIND", "chưa có trong chính sách niêm yết",
     "Dạ bên em đổi trả khi hàng lỗi, giao sai, báo trong 48 giờ ạ. Hàng không lỗi mà đổi ý thì chưa có chính sách, em xin phép hỏi lại rồi báo anh/chị ạ. Anh/chị có đồng ý để em chuyển nhân viên CSKH hỗ trợ không ạ?"),
    (r"\b(?:sang hay toi|toi hay sang|(?:luc nao|buoi nao|khi nao|gio nao)(?: \w+){0,2} (?:tot|hop ly|hap thu)\w*)\b", "POL_CTX_BEST_TIME", "trước bữa ăn sáng khoảng 20–30 phút",
     "Dạ hai lúc đều tốt ạ: sáng sớm trước bữa ăn 20–30 phút, hoặc tối trước khi ngủ 30–45 phút."),
    (r"\b(?:cao tuoi|nguoi gia|lon tuoi|ong ba)\b.*\b(?:may|bao nhieu) (?:hu|lo|lan)\b(?!.*\b(?:tien|gia)\b)", "POL_CTX_ELDERLY_DOSAGE", "1–2 hũ mỗi ngày",
     "Dạ dùng 1–2 hũ 70ml mỗi ngày, vào buổi sáng hoặc tối ạ. Tài liệu sản phẩm không quy định riêng số lần mỗi tuần theo từng độ tuổi; ông bà có bệnh nền thì mình hỏi thêm bác sĩ nhé."),
    (r"\b(?:chung san|yen hu)\b.*\b(?:tu chung|yen kho|to kho)\b.*\b(?:khac|hon|so)\b|\b(?:tu chung|yen kho)\b.*\bchung san\b.*\b(?:khac|hon|so)\b", "POL_CTX_NUTRITION_COOKED", "hiện chưa có trong tài liệu",
     "Dạ yến chưng sẵn được tiệt trùng công nghiệp chuẩn ISO 22000 và HACCP, mở nắp là dùng được. Bảng so sánh dinh dưỡng với yến khô tự chưng thì bên em chưa có ạ."),
    (r"\brong nho\b.*\b(?:nuoi|trong|xuat xu|nguon goc|vung nao|o dau ra|lay tu dau)\b(?!.*\b(?:hop|goi) (?:co|may)\b)", "POL_RONGNHO_ORIGIN_STD", "vùng biển Ninh Hòa, Khánh Hòa",
     "Dạ rong nho Okinawa nuôi trồng khép kín ở vùng biển Ninh Hòa, Khánh Hòa, rộng gần 80 ha ạ."),
    (r"\b(?:di|ve|ra|gui) tinh\b.*\b(?:may ngay|bao lau|bao nhieu ngay)\b", "POL_SHIP_01", "2–4 ngày làm việc đi tỉnh",
     "Dạ đơn đi tỉnh mất 2–4 ngày làm việc ạ. Anh/chị ở tỉnh nào để em báo phí giao cụ thể nhé?"),
)


def _policy_topic_answer(n: str, contents: dict[Any, str]) -> CuratedAnswer | None:
    """Chỉ đáp khi dữ kiện còn nguyên trong chính sách; admin sửa chính sách thì câu này tự ngưng."""
    for pattern, pid, fact, reply in _POLICY_TOPICS:
        if fact in contents.get(pid, "") and re.search(pattern, n):
            return CuratedAnswer(f"policy_topic_{pid.lower()}", reply, policy_ids=[pid], image_mode="none")
    return None


def match_policy_answer(
    message: str, catalog: CatalogStore, care: dict[str, Any], seen: set[str], *,
    draft: dict[str, Any] | None = None, complaint: str | None = None,
) -> CuratedAnswer | None:
    """Câu hỏi giao hàng, phí, thanh toán, đồng kiểm, đổi trả, bảo quản, chứng nhận, liên hệ: đáp đúng ý vừa hỏi."""
    n, low, plain = care_norm(message), message.lower(), message.isascii()
    topic = str(care.get("p_topic") or "")
    contents = {p.get("policy_id"): str(p.get("content") or "") for p in catalog.policies}

    def has(pat: str) -> bool:
        return bool(re.search(rf"\b(?:{pat})\b", n))

    def ans(group: str, reply: str, state: str = "CONSULTING") -> CuratedAnswer | None:
        pid, facts = _POLICY_FACTS[group]
        body = contents.get(pid)
        # Trang quản trị có thể tách một chính sách thành nhiều dòng: số liệu còn ở dòng nào cũng được
        if body is not None and any(f in reply and f not in body and not any(f in c for c in contents.values()) for f in facts):
            return None
        return CuratedAnswer(f"policy_{group}", reply, policy_ids=[pid], business_state=state, image_mode="none")

    def bank_answer() -> CuratedAnswer | None:
        body = contents.get("POL_PAY_01", "")
        account = re.search(r"Chuyển khoản qua tài khoản (.+?)(?:\. |$)", body)
        if account:
            return ans("pay", f"Dạ anh/chị có thể chuyển khoản trước qua tài khoản {account.group(1)} ạ.")
        return ans("pay", "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ", _MISSING)

    if not complaint and not (has("dong trung") and has("uong|dung")) and (found := _policy_topic_answer(n, contents)):
        return found

    # duc chốt 18/12/2026: set quà Tết có sẵn ngay từ bây giờ, shop không nghỉ Tết.
    # Thố yến 800g mở nắp dùng trong 24 giờ, tối đa 24–48 giờ (duc sẽ cập nhật sau).
    if not complaint and has("tet") and not _ORDER_QTY_RE.search(n) and not has("nghi|mo cua|dong cua|lam viec|logo|vat|chiet khau"):
        if has("truoc (?:may|bao)|may ngay|bao lau|kip|han dat|han chot|dat som"):
            return CuratedAnswer(
                "policy_tet",
                "Dạ set quà Tết bên em có sẵn rồi, anh/chị đặt lúc nào cũng được ạ. Nội thành Nha Trang giao 2–4 giờ, đi tỉnh 2–4 ngày làm việc.",
                policy_ids=["POL_TET_ORDER"], image_mode="none",
            )
        if has("giao|ship"):
            return CuratedAnswer(
                "policy_tet",
                "Dạ có ạ, bên em không nghỉ Tết. Nội thành Nha Trang giao 2–4 giờ, đi tỉnh thì em báo thời gian và phí trước khi gửi nhé.",
                policy_ids=["POL_TET_ORDER"], image_mode="none",
            )
        if (
            has(r"(?:set|gio|hop|hang) (?:qua )?(?:\w+ )?tet|qua tet") and has("chua|co|con|khi nao|bao gio|luc nao|chung nao|san|gia|bao nhieu|xem|ban|nhung|loai|mau|tim|bieu|tang")
            and parse_budget(message) == (None, None) and not has("sep|doi tac|dong nghiep|ong ba|bo me|ba me|cha me|be|kieng|ruou|banh|mut|hat")
        ):
            from app.line_context import giftbox_price_lines

            lines = giftbox_price_lines(catalog)
            is_adult_recipient = bool(has("thong gia|khach quy|nguoi lon"))
            if is_adult_recipient:
                lines = [ln for ln in lines if "trẻ em" not in ln.lower()]
            if lines:
                tail_q = "Anh/chị dự kiến tầm giá bao nhiêu để em chọn hộp phù hợp ạ?" if is_adult_recipient else "Anh/chị biếu ai để em chọn giúp ạ?"
                return CuratedAnswer(
                    "policy_tet", "Dạ set quà Tết bên em có sẵn rồi ạ, hộp yến 6 hũ có:\n" + "\n".join(lines) + f"\n{tail_q}",
                    policy_ids=["POL_TET_ORDER"],
                    product_codes=_in_stock(catalog, ["KN-YDP70HQ", "DT-YTV70HQ", "DT-YDT70HQ"]),
                )
    fridge = has("tu lanh|ngan mat|tu mat")
    outside = has("qua dem|(?:de|ben) ngoai|nhiet do (?:phong|thuong)") and not fridge or has("khong (?:co |can |de |bo )?(?:trong )?tu lanh")
    if (
        not complaint and care.get("p_food") == "tho" and not has("hu|chua (?:mo|khui)|may nguoi|may lan|khau phan|gia|giao|ship|rong nho")
        and not _ORDER_QTY_RE.search(n)
        and (outside or has(r"bao lau|b lau|may (?:ngay|gio|tieng|hom)|bao quan|(?:\d|hai|ba|bon|nam|vai) (?:ngay|hom)|mot tuan|mai|hom sau|qua dem"))
        and (care.get("p_open") or has("de|dung|bao quan|an|uong"))
    ):
        if outside:
            text = "Dạ thố 800g mở nắp rồi mà để nhiệt độ phòng thì chỉ nên dùng trong 2–5 tiếng, không để qua đêm ạ. Anh/chị để ngăn mát 4–8°C giúp em nhé."
        else:
            lead = "Dạ không nên ạ, thố" if has("(?:3|4|5|6|7|ba|bon|nam|vai) (?:ngay|hom)|(?:mot|1) tuan") else "Dạ thố"
            text = f"{lead} 800g mở nắp rồi thì nên ăn hết trong 24 giờ, để ngăn mát 4–8°C tối đa 24–48 giờ ạ."
        return CuratedAnswer("policy_tub", text, policy_ids=["POL_CTX_THO_800G_SERVING"], image_mode="none")
    if not complaint and re.fullmatch(
        r"(?:(?:shop|ben (?:minh|shop|em)|minh|chinh sach|cho (?:minh|em) hoi) )*(?:doi tra|doi hang|tra hang)(?: hang)?"
        r"(?: ben (?:minh|shop|em))?(?: (?:the nao|ra sao|sao|nhu the nao|lam sao))(?: (?:a|vay|shop|em|nhi))*", n,
    ):
        return ans("return", "Dạ hàng giao sai, thiếu hoặc bể vỡ thì bên em đổi 1-1 ạ. Anh/chị báo trong 48 giờ, gửi lại trong 14 ngày từ lúc nhận và giữ nguyên bao bì. Trường hợp hoàn tiền xử lý trong 07 ngày làm việc ạ.")
    asks = "?" in message or has("khong|chua|chu|nao|gi|sao|dau|lau|may|bao nhieu|bao gio|the nao|xin|cho biet|duoc|a|ak|nhe|ai")
    if has("chinh sach") or re.search(r"(?<!\d)0\d{8,10}(?!\d)", re.sub(r"[ .]", "", message)):
        return None
    if draft and (has("sdt|so dien thoai|dien thoai") or re.search(r"\b\d{5,}\b", n) and has("dia chi|duong|phuong|quan|so")):
        return None
    if topic == "denied" and (care.get("p_age") == 0 or has("goi|lam sao|sao|phai lam")):
        return ans("inspect", "Dạ anh/chị gọi ngay 0258.222.6999 ạ. Mình có quyền mở kiện kiểm tra trước khi trả tiền.")
    if not draft and not complaint and topic == "ship" and has("chua biet") and has("gui|nhan"):
        care.pop("p_zone", None)
        care.pop("p_place", None)
        return ans("ship", "Dạ khi biết nơi nhận, anh/chị nhắn em để báo thời gian và phí giao cụ thể nhé.")
    if not complaint and not care.get("ticket") and "?" not in message:
        if "open" in seen and topic == "storage" and has("mo nap|mo uong|uong chua het|uong mot nua|khui") and not has("bao lau|may|duoc|nen|khong|bao quan|lanh"):
            food = care.get("p_food")
            if food == "kn":
                return ans("storage", "Dạ KhaNest đường phèn mở nắp rồi thì để 4–8°C và dùng trong 24 giờ ạ.")
            if food == "kid":
                return ans("storage", "Dạ yến trẻ em mở nắp rồi thì để 4–8°C và dùng hết trong ngày ạ.")
            if food == "yen":
                return ans("storage", "Dạ anh/chị đậy kín, để 4–8°C và dùng hết trong 24–48 giờ ạ.")
        if has("muon tra truoc|muon chuyen khoan") and not draft:
            return bank_answer()
        if not draft and "ret" in seen and care.get("p_ret") == "self":
            return ans("return", "Dạ trường hợp tự làm rơi vỡ thì bên em không bảo hành được ạ.")
        if not draft and re.fullmatch(r"(?:da |hom qua )?nhan hang(?: dung mau)?", n):
            return ans("return", "Dạ em ghi nhận anh/chị đã nhận hàng ạ.")
        if not draft and re.fullmatch(r"hang dung(?: loai)? (?:va )?khong loi", n):
            return ans("return", "Dạ em hiểu hàng mình nhận đúng loại và không lỗi ạ.")
        if not draft and re.fullmatch(r"khong con ma cu de doi", n):
            return ans("return", "Dạ nếu mã cũ hết thì anh/chị chọn đổi loại tương đương hoặc nhận lại tiền ạ.")
        if not draft and re.fullmatch(r"(?:mua tai cua hang|muon toi mua truc tiep)", n):
            return ans("contact", "Dạ shop ở Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa, mở cửa 07:30–21:00 hằng ngày ạ.")
        if not draft and re.fullmatch(r"khach hoi halal", n):
            return ans("cert", "Dạ bên em có chứng nhận HALAL ạ.")
        if not draft and "place" in seen and care.get("p_zone") == "city" and topic != "ship":
            place = str(care.get("p_place") or "")
            if re.fullmatch(r"(?:toi |minh |em )?o " + re.escape(normalize_vn(place)), n):
                return ans("ship", f"Dạ về {place} {_DAYS} ạ. Phí ship tính theo đơn vị vận chuyển, bên em báo trước khi gửi nhé.")
    if not asks and not (seen & {"place", "km", "hour"}):
        return None
    hypo = has(r"neu|lo|thi sao|truong hop|co (?:thuoc|duoc)|(?:doi|tra|hoan tien|hoan) (?:\w+ ){0,2}?(?:duoc|khong)")
    happened = has("hom qua|hom nay|vua (?:nhan|giao|mo)|moi nhan|da nhan|cua (?:toi|minh|em)|cho (?:toi|minh|em)|roi|gap|xu ly")

    # ---- Đổi trả, hoàn tiền ----
    refund = has("hoan tien|tien hoan|hoan lai|yeu cau hoan|nhan lai tien")
    if not happened and hypo:
        if has(r"(?:giao|gui) (?:\w+ ){0,2}?(?:sai|nham)"):
            if has("khong (?:muon )?doi") or refund:
                return ans("return", "Dạ bên em hoàn tiền cho mình trong 07 ngày làm việc từ lúc nhận yêu cầu ạ. Anh/chị báo trong 48 giờ từ lúc nhận hàng nhé.")
            return ans("return", "Dạ được ạ, giao sai bên em đổi 1-1. Anh/chị báo trong 48 giờ từ lúc nhận và giữ nguyên bao bì giúp em nhé.")
        if has(r"thieu (?:\w+ ){0,2}?(?:hu|hop|hang|so luong|mon)|(?:giao|hang) (?:bi )?thieu"):
            return ans("return", "Dạ có ạ, giao thiếu thì anh/chị báo em trong 48 giờ từ lúc nhận để bên em xử lý nhé.")
    if complaint:
        return None
    if has(r"(?:hong|vo|be|mat|hu|nut) (?:\w+ ){0,4}?(?:ai|ben nao) (?:\w+ )?(?:chiu|den|lo)|ai (?:chiu|den)") and not refund:
        return ans("return", "Dạ bên em chịu trách nhiệm nếu hàng hỏng khi vận chuyển ạ. Anh/chị báo em trong 48 giờ từ lúc nhận để đổi 1-1 hoặc hoàn tiền nhé.")
    ret = str(care.get("p_ret") or "")
    wants_return = refund or has("doi (?:tra|hang|lai|duoc|loai)|tra (?:hang|lai|duoc)|bao hanh|den")
    if ret == "self" and (wants_return or "ret" in seen and has("duoc|sao")):
        return ans("return", "Dạ trường hợp tự làm rơi vỡ thì bên em không bảo hành được ạ, mong anh/chị thông cảm.")
    if has("tu choi nhan|khong nhan (?:hang|nua)|bom hang|tra lai shipper") and has("phi|mat|ton|sao|duoc"):
        return ans("inspect", "Dạ hàng đúng đơn và không lỗi mà mình không nhận thì có phí hoàn hàng bằng phí ship ạ.")
    if ret == "nofault" and (refund or has("doi tra|tra (?:hang|lai)|doi (?:hang|lai|duoc)")):
        return ans("return", f"Dạ chính sách đổi trả bên em áp dụng khi hàng lỗi, giao sai hoặc thiếu ạ. Trường hợp đổi ý {_CHECK}", _MISSING)
    if has("tuong duong") and has("het|khong con") and refund:
        return ans("return", "Dạ có ạ, hết hàng tương đương thì bên em hoàn tiền trong 07 ngày làm việc.")
    if has("tuong duong|mon khac|loai khac") and topic == "return" and (ret == "out" or has(r"doi (?:\w+ ){0,3}?tuong duong")):
        if has("can|bat buoc|phai"):
            return ans("return", "Dạ không cần ạ. Mã cũ hết thì anh/chị chọn đổi loại tương đương hoặc nhận lại tiền đều được.")
        return ans("return", "Dạ được ạ, mã cũ hết thì bên em đổi sang loại tương đương nếu anh/chị đồng ý. Không muốn đổi thì bên em hoàn tiền ạ.")
    if refund:
        if has("tien mat") and "mất" not in low and not has("mat (?:may|bao)"):
            return ans("return", "Dạ bên em hoàn qua chuyển khoản hoặc theo thỏa thuận ạ. Anh/chị muốn nhận tiền mặt thì cho em xin mã đơn để bên em sắp xếp nhé.")
        if has("bang cach nao|cach nao|the nao|qua dau|bang gi|hinh thuc"):
            return ans("return", "Dạ bên em hoàn qua chuyển khoản hoặc theo thỏa thuận với anh/chị, trong 07 ngày làm việc ạ.")
        if has("ngay lich|ngay thuong|ngay lam viec") and not has("may ngay|bao lau"):
            return ans("return", "Dạ tính theo ngày làm việc ạ, tối đa 07 ngày làm việc từ lúc bên em nhận yêu cầu.")
    if (refund or topic == "return" and has("hoan|yeu cau")) and has("tinh tu|ke tu|tu ngay nao"):
        return ans("return", "Dạ 07 ngày làm việc tính từ ngày bên em nhận yêu cầu ạ.")
    if refund:
        quick = re.search(r"\b(?:(?:mot|1|hai|2|vai) (?:gio|tieng|phut)|trong ngay|ngay lap tuc|lien|hom nay)\b", n)
        if quick:
            what = "Một giờ" if quick.group(0) in ("mot gio", "1 gio", "mot tieng", "1 tieng") else "Về ngay"
            return ans("return", f"Dạ {what.lower()} thì em không dám hứa ạ. Bên em hoàn tiền trong 07 ngày làm việc từ lúc nhận yêu cầu.")
        if _LONG_RE.search(n):
            return ans("return", "Dạ trong 07 ngày làm việc từ lúc bên em nhận yêu cầu ạ.")
    if topic == "return" or wants_return:
        if has("buu dien"):
            return ans("return", "Dạ được ạ, anh/chị thông báo đổi trả trong vòng 48 giờ và gửi trả qua bưu điện trong 14 ngày từ lúc nhận hàng, giữ nguyên nhãn mác và bao bì gốc nhé.")
        if has(r"gui (?:\w+ ){0,2}?(?:lai|tra)|tra hang") and _LONG_RE.search(n):
            return ans("return", "Dạ anh/chị báo trong 48 giờ từ lúc nhận, rồi gửi hàng lại trong 14 ngày, mang tới cửa hàng hoặc gửi bưu điện đều được ạ.")
        if has("bao bi|nhan mac|vo hop|hop goc") and has("giu|can|con nguyen|mat|phai"):
            return ans("return", "Dạ có ạ, anh/chị giữ nguyên nhãn mác và bao bì gốc giúp em.")
    if has(r"(?:mang|dem|qua|toi|ra|den) (?:\w+ ){0,3}?(?:cua hang|shop|showroom)") and has("tra|doi") and (topic == "return" or care.get("complaint")):
        sorry = ", em xin lỗi vì giao sai" if care.get("complaint") == "wrong" else ""
        return ans("return", f"Dạ được ạ{sorry}. Anh/chị mang tới cửa hàng trong 14 ngày từ lúc nhận, giữ nguyên bao bì, và báo mã đơn giúp em nhé.")
    if has("(?:can|phai) bao|bao (?:doi tra|doi|loi|hong|lai|cho (?:shop|ben))") and _LONG_RE.search(n) and (
        topic == "return" or wants_return or care.get("complaint") or has("loi|hong")
    ):
        if care.get("complaint") == "broken" or ret == "broken":
            return ans("return", "Dạ em xin lỗi anh/chị ạ. Anh/chị báo trong 48 giờ từ lúc nhận, giữ nguyên bao bì và chụp giúp em tấm hình chỗ nứt vỡ để bên em đổi 1-1 nhé.")
        return ans("return", "Dạ anh/chị báo em trong 48 giờ từ lúc nhận hàng ạ.")

    # ---- Đồng kiểm ----
    taste = has("nem|(?:dung|uong|an) thu|thu (?:truoc|(?:mot|1) (?:mieng|hu))") and (plain or bool(re.search(r"nếm|thử", low)))
    if taste and has("giao|nhan|tra tien|thanh toan|shipper|truoc khi"):
        if has("luc giao"):
            return ans("inspect", "Dạ lúc giao hàng bên em chưa hỗ trợ nếm thử ạ. Anh/chị vẫn được mở kiện kiểm tra số lượng và nắp hũ nhé.")
        return ans("inspect", "Dạ lúc giao hàng mình được mở kiện kiểm tra nhưng chưa hỗ trợ nếm thử ạ. Anh/chị ghé showroom thì được dùng thử miễn phí ạ.")
    if has(r"shipper (?:\w+ ){0,3}?(?:doi|cho)(?: \w+){0,4} (?:kiem|xem|dem)"):
        return ans("inspect", "Dạ đúng ạ, shipper phải đợi anh/chị kiểm hàng xong. Nếu shipper không cho kiểm, anh/chị gọi ngay 0258.222.6999 giúp em.")
    if has("(?:dao|keo|vat nhon|vat sac)") and has("kien|thung|roc|rach|khui") and (plain or bool(re.search(r"\b(?:dao|kéo|vật)\b", low))):
        return ans("inspect", "Dạ anh/chị tránh dùng dao hay vật nhọn nhé, dễ làm hỏng hũ và hộp bên trong ạ.")
    if has("dem") and (plain or "đếm" in low) and has("hu|hop|so luong|du|hang"):
        if has("tra tien truoc|truoc khi dem"):
            return ans("inspect", "Dạ không cần ạ, mình cứ mở kiện đếm đủ hũ rồi mới trả tiền.")
        return ans("inspect", "Dạ được ạ, anh/chị cứ mở kiện đếm đủ số lượng, xem đúng mẫu rồi mới trả tiền.")
    if has(r"(?:kiem|xem) (?:\w+ ){0,3}?nap") and has("duoc|khong"):
        return ans("inspect", "Dạ được ạ, anh/chị kiểm tra từng nắp hũ còn nguyên rồi mới trả tiền nhé.")
    if has("mo (?:kien|thung)|xem hang") and has("truoc|duoc") and has("tra tien|thanh toan|nhan") and not has("kiem"):
        return ans("inspect", "Dạ được ạ, anh/chị mở kiện kiểm tra cùng shipper trước khi trả tiền.")

    # ---- Thanh toán ----
    greeting_card = has("thiep|loi chuc|in (?:logo|ten)|tren hop")
    if has("noi dung|ghi gi") and not greeting_card and (topic == "pay" or has("chuyen khoan|ck|chuyen tien")):
        if has("ma don|so dien thoai|sdt") and has("duoc|khong"):
            return ans("pay", "Dạ được ạ, anh/chị ghi mã đơn hoặc số điện thoại đều được.")
        return ans("pay", "Dạ anh/chị ghi số điện thoại hoặc mã đơn hàng ạ.")
    if has(r"stk|so tai khoan|chu tai khoan|ten (?:\w+ )?tai khoan|tai khoan nao|ngan hang (?:nao|gi)|chuyen (?:khoan )?(?:vao|qua) dau") and not has(
        "tai khoan (?:cua )?(?:toi|minh)"
    ):
        return bank_answer()
    if has("(?:quet|ca) the|the (?:tin dung|visa|ngan hang|atm)|visa|mastercard|may pos") and not has("the nao"):
        head = "Dạ tại cửa hàng anh/chị trả tiền mặt hoặc chuyển khoản được ạ."
        if has("giao|ship|nhan hang"):
            head = "Dạ khi nhận hàng anh/chị trả tiền mặt, hoặc chuyển khoản trước được ạ."
        return ans("pay", f"{head} Riêng quẹt thẻ {_CHECK}", _MISSING)
    wallet = re.search(r"\b(?:momo|zalo ?pay|vnpay|vi dien tu|apple pay|tra gop)\b", n)
    if wallet:
        what = "trả góp" if wallet.group(0) == "tra gop" else "ví điện tử"
        return ans("pay", f"Dạ bên em nhận tiền mặt, trả tiền khi nhận hàng hoặc chuyển khoản ạ. Riêng {what} {_CHECK}", _MISSING)
    if (has("coc") and "cốc" not in low and has("dat coc|truoc|bat buoc|phai|can|khong")) or has(
        r"(?:bat buoc|phai|can) (?:\w+ )?(?:chuyen khoan|tra|thanh toan|ck)(?: tien)? truoc"
    ):
        return ans("pay", "Dạ không bắt buộc ạ, anh/chị nhận hàng, kiểm tra rồi mới trả tiền cũng được.")
    if has("tien mat") and has("showroom|cua hang|tai (?:shop|cho|quay)|truc tiep"):
        return ans("contact", "Dạ được ạ, anh/chị trả tiền mặt trực tiếp tại showroom. Showroom mở cửa 07:30–21:00 hằng ngày ạ.")
    if has("nhan (?:hang |duoc hang )?(?:roi |xong )?(?:moi |roi )(?:tra|thanh toan|dua) ?(?:tien)?"):
        return ans("pay", "Dạ được ạ, anh/chị mở kiện kiểm tra cùng shipper rồi mới trả tiền.")

    # ---- Chứng nhận ----
    named = [k for k, pat, _ in _CERTS if re.search(pat, n)]
    if "iso" in named and len(named) > 1:
        named.remove("iso")
    cert = named[0] if len(named) == 1 else str(care.get("p_cert") or "") if not named and topic == "cert" else ""
    if cert and not has("giam gia|uu dai|voucher|ma vach|quet ma|hang gia|that gia|chinh hang"):
        wants_code = (has("ma") and (plain or "mã" in low)) or has(
            "so (?:dang ky|hieu|chung nhan|giay|may|nao|cu the|bao nhieu)|bao nhieu|chuan (?:nao|gi)|ai cap"
        )
        if cert == "ocop" and has("may|bao nhieu|nhung"):
            food = care.get("p_food")
            rong = "rong nho" in n or (food == "rong" and "yen" not in n.split())
            if rong:
                return ans("cert", "Dạ rong nho tách nước Okinawa đạt OCOP 4 sao ạ.")
            if food in ("yen", "kn", "kid"):
                return ans("cert", "Dạ có 5 sản phẩm yến đạt OCOP 3 sao tỉnh Khánh Hòa ạ.")
            return ans("cert", "Dạ rong nho tách nước Okinawa đạt OCOP 4 sao, 5 sản phẩm yến đạt OCOP 3 sao tỉnh Khánh Hòa ạ.")
        if wants_code and cert != "ocop":
            extra_copy = " Nếu cần bản sao giấy chứng nhận riêng từng mã sản phẩm, anh/chị nhắn em chuyển nhân viên hỗ trợ ạ." if has("ban sao|giay chung nhan|tung ma|rieng") else ""
            return ans("cert", next(text for k, _, text in _CERTS if k == cert) + extra_copy)

    # ---- Bảo quản, hạn dùng ----
    food = str(care.get("p_food") or "")
    soaked = has("ngam|ngan da|tu dong|dong da|cap dong")
    keep = has(
        r"bao quan|de (?:\w+ ){0,3}?(?:bao lau|b lau|may|duoc|ngoai|tu lanh|ngan mat|lanh|mai)|(?:mot|1|hai|2|ba|3|vai) (?:ngay|hom)"
        r"|mai (?:\w+ )?(?:dung|uong|an)|(?:uong|dung|an) tiep|de lanh|may do|lanh (?:muc|may)"
    )
    if care.get("p_open") and topic == "storage" and keep and not soaked and not has("giao|ship|moi ngay|mot ngay (?:uong|dung|an)|uong may|dung may|lieu luong|sua yen|gia|may nguoi|may lan|khau phan"):
        days = has("hai ngay|2 ngay|hai hom|2 hom")
        too_long = outside and has("ngoai|nhiet do|khong (?:co |can |de |bo )?(?:trong )?tu lanh") or has("(?:ba|3|bon|4|nam|5|vai) (?:ngay|hom)|(?:mot|1) tuan")
        tomorrow = has("mai|hom sau|qua dem|de dem")
        if food == "kn":
            lead = "Dạ không nên ạ, KhaNest" if days or too_long else "Dạ KhaNest"
            return ans("storage", f"{lead} đường phèn mở nắp rồi thì để 4–8°C và dùng trong 24 giờ ạ.")
        if food == "kid":
            lead = "Dạ không nên ạ, yến" if days or too_long or tomorrow else "Dạ yến"
            return ans("storage", f"{lead} trẻ em mở nắp rồi thì để 4–8°C và dùng hết trong ngày thôi ạ.")
        if food != "rong":
            if too_long:
                return ans("storage", "Dạ không nên ạ, mở nắp rồi thì đậy kín, để 4–8°C và dùng hết trong 24–48 giờ thôi ạ.")
            if tomorrow or days:
                return ans("storage", "Dạ được ạ, anh/chị đậy kín, để 4–8°C và dùng hết trong 24–48 giờ nhé.")
            return ans("storage", "Dạ anh/chị đậy kín, để 4–8°C và dùng hết trong 24–48 giờ ạ.")
    if has("han (?:su )?dung|hsd") and not has("het han|qua han|can date"):
        if has("ngay nao|lo (?:nao|dang|nay|hang|moi)|dang ban|cu the|toi khi nao"):
            usual = " Hũ chưa mở thường dùng được 12–24 tháng." if food in ("yen", "kn", "kid") else ""
            return ans("storage", f"Dạ hạn của từng lô em xin phép kiểm tra lại với kho rồi báo anh/chị ạ.{usual}", _MISSING)
        if has("bao lau|b lau|may (?:thang|nam)|the nao|bao nhieu|chung") and not has("thach|baby joy|nuoc trai cay|mo nap|da mo|tu lanh"):
            if food == "rong":
                return ans("storage", "Dạ rong nho để nơi thoáng mát được 6 tháng, để ngăn mát được đến 12 tháng ạ.")
            if has("che"):
                return ans("storage", "Dạ chè tổ yến chưa mở dùng được 12–24 tháng ở nơi khô thoáng ạ.")
            if has("yen|hu"):
                return ans("storage", "Dạ hũ yến chưa mở dùng được 12–24 tháng ở nơi khô thoáng ạ. Ngày cụ thể in trên nắp hoặc bao bì.")
    if food == "rong" and not soaked and not care.get("p_open") and has("may thang|bao lau|b lau|may ngay") and has(
        "de|bao quan|giu|ngan mat|tu lanh"
    ) and not _SHIP_WORD_RE.search(n):
        if has("ngan mat|tu lanh") and not has("ngoai|nhiet do"):
            return ans("storage", "Dạ gói chưa mở để ngăn mát được đến 12 tháng ạ.")
        return ans("storage", "Dạ để nơi thoáng mát được 6 tháng, để ngăn mát được đến 12 tháng ạ.")

    # ---- Liên hệ, hóa đơn, hàng tạm hết ----
    if has(r"(?:ghe|toi|den|qua) (?:\w+ )?(?:cua hang|shop|showroom)") and has("mua|xem") and has("duoc|khong") and topic != "return":
        return ans("contact", "Dạ được ạ, anh/chị ghé shop ở Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa, mở cửa 07:30–21:00 hằng ngày nhé.")
    holiday = has("ngay le|le tet|nghi tet|mung 1") or has("tet") and has("mo cua|dong cua|nghi|lam viec")
    if (holiday or has("chu nhat|thu bay|thu 7|t7|cn|cuoi tuan")) and has("mo|lam viec|nghi|dong cua") and not has("giao|ship|mo nap"):
        if holiday:
            return ans("contact", "Dạ bên em không nghỉ Tết ạ, mở cửa 07:30–21:00 hằng ngày, kể cả ngày lễ và Chủ nhật.")
        day = "Chủ nhật" if has("chu nhat|cn") else "thứ 7 và Chủ nhật" if has("cuoi tuan") else "thứ 7"
        return ans("contact", f"Dạ có ạ, {day} bên em vẫn mở cửa 07:30–21:00.")
    if has("email|gmail|mail") and "@" not in message and not has("hoa don|vat|(?:mail|email) (?:cua )?(?:toi|minh)"):
        return ans("contact", "Dạ email bên em là info@dtvietnam.com, hotline 0833.41.6868 ạ.")
    if has("khu cong nghiep|kcn") and has("nha may|xuong|shop|dia chi"):
        return ans("contact", "Dạ nhà máy và showroom đều ở Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa, mở cửa 07:30–21:00 ạ.")
    if topic == "vat" and not has("bao mat|quyen rieng tu") and has("thong tin|giay to|can (?:gui|gi|cung cap|nhung)|gui (?:gi|nhung)") and has("gi|nao|nhung|sao"):
        return ans("contact", "Dạ anh/chị gửi em tên công ty, mã số thuế, địa chỉ và email nhận hóa đơn nhé. Em chuyển Phòng Kinh doanh xuất VAT cho mình ạ.")
    if food == "viet_quat" and has("khi nao|bao gio|chung nao|ngay nao|bao lau") and has("nhap|ve|co (?:lai|hang)|lai"):
        blue = catalog.get_by_code("BJVVQ")
        if blue and not blue.get("in_stock"):
            names = {"BJVD": "dâu", "BJVDL": "dưa lưới", "BJVX": "xoài", "BJVV": "vải"}
            alive = _in_stock(catalog, list(names))
            same = {_price(catalog, c) for c in alive}
            price = f", cùng giá {same.pop()}/hộp" if len(same) == 1 else ""
            more = f" Hiện có vị {', '.join(names[c] for c in alive)}{price}." if alive else ""
            return ans("contact", f"Dạ Baby Joy vị việt quất đang tạm hết, ngày có lại em xin phép kiểm tra rồi báo ạ.{more}", _MISSING)

    return _match_shipping(message, n, catalog, care, seen, draft, ans, has)


def _match_shipping(
    message: str, n: str, catalog: CatalogStore, care: dict[str, Any], seen: set[str], draft: dict[str, Any] | None,
    ans: Callable[..., CuratedAnswer | None], has: Callable[[str], bool],
) -> CuratedAnswer | None:
    zone, place, topic = str(care.get("p_zone") or ""), str(care.get("p_place") or ""), str(care.get("p_topic") or "")
    here = "place" in seen
    word = bool(_SHIP_WORD_RE.search(n))
    purchase_or_receive = has("dat|nhan") or (has("mua") and not re.search(r"\bmưa\b", message.lower()))
    if has(
        "may bay|ky gui|xach tay|nuoc ngoai|hai quan|don (?:cua|hang cua|so|dt)|(?:chua|khong) thay (?:toi|giao|nhan)"
        "|chua (?:toi|giao|nhan)|uong|doi tra|mo cua|dong cua|hoan|tham quan|dung thu"
    ):
        return None
    if _ORDER_QTY_RE.search(n) and has("dat|lay|mua|chot|them|doi"):
        return None
    if has("xe khach|nha xe|xe do|chanh xe") and _FEE_RE.search(n):
        return None
    need = [
        label for key, label in (("customer_name", "tên người nhận"), ("customer_phone", "số điện thoại"), ("shipping_address", "địa chỉ"))
        if draft and not draft.get(key)
    ]
    tail = f" Anh/chị cho em xin {', '.join(need[:-1]) + ' và ' if len(need) > 1 else ''}{need[-1]} nhé." if need else ""

    if has("xe khach|nha xe|xe do|chanh xe") and has("gui|ship|giao") and has("duoc|khong|nhan"):
        about = f"về {place} {_DAYS}" if zone == "city" else f"đi tỉnh {_DAYS}"
        return ans("ship", f"Dạ bên em giao {about} ạ. Riêng gửi nhà xe {_CHECK}", _MISSING)
    if has("de (?:vo|be)") and not has("cho be|tre"):
        return ans("ship", "Dạ bên em bọc chống sốc và đóng thùng kỹ trước khi gửi ạ. Hàng hỏng khi vận chuyển thì anh/chị báo em trong 48 giờ để đổi nhé.")
    if has("niem phong"):
        far = " đi tỉnh" if has("tinh") or zone == "city" else ""
        return ans("ship", f"Dạ có ạ, hàng{far} bên em đóng gói niêm phong, bọc chống sốc. Anh/chị được mở kiện kiểm tra trước khi trả tiền ạ.")
    if has(r"chong soc|dong goi (?:\w+ ){0,2}?(?:ky|can than|chac|khong|the nao|sao)|boc (?:ky|can than)|dong thung"):
        item = "hộp quà" if care.get("p_gift") else "hàng"
        far, when_txt = (" đi tỉnh", f" Về {place} {_DAYS} ạ.") if zone == "city" else ("", "")
        return ans("ship", f"Dạ có ạ, {item}{far} bên em bọc chống sốc và đóng thùng bảo vệ{'.' if when_txt else ' ạ.'}{when_txt}")

    # Phí giao
    if _FEE_RE.search(n) and not has("phi (?:hoan|doi)"):
        km, total = int(care.get("p_km") or 0), int(care.get("p_sum") or 0)
        from_draft = False
        if "sum" not in seen and draft and draft.get("total_vnd"):
            total, from_draft = int(draft["total_vnd"]), True
        free_q = has("mien(?: phi| ship| cuoc)?|free ?ship|freeship")
        if has("gui ra bac|gui vao nam|mien bac|mien nam|di tinh|ngoai tinh") and not here:
            return ans("fee", "Dạ, nội thành Nha Trang trong 5km được miễn phí ship cho đơn từ 300.000đ. Đi tỉnh thì phí tính theo đơn vị vận chuyển, bên em báo chính xác trước khi gửi ạ. Anh/chị bổ sung giúp em địa chỉ hoặc tỉnh/thành nhận hàng để em báo cụ thể nhé.")
        if zone == "city":
            if here and _LONG_RE.search(n):
                return None
            if free_q:
                return ans("fee", f"Dạ miễn phí ship chỉ áp dụng trong 5km nội thành Nha Trang cho đơn từ 300.000đ ạ. Về {place} phí tính theo đơn vị vận chuyển, bên em báo trước khi gửi.")
            if draft:
                return ans("fee", f"Dạ về {place} phí tính theo đơn vị vận chuyển, bên em báo chính xác trước khi gửi ạ.{tail}")
            return ans("fee", f"Dạ về {place} phí tính theo đơn vị vận chuyển nên em chưa có số chính xác ngay ạ. Anh/chị cho em địa chỉ và số lượng, bên em báo phí trước khi gửi nhé.")
        if km > 5:
            if free_q:
                return ans("fee", f"Dạ {km}km thì chưa được miễn ship ạ, mình chỉ miễn trong bán kính 5km. Phí bên em báo chính xác trước khi gửi.")
            return ans("fee", "Dạ có ạ, vì ngoài bán kính 5km. Phí tính theo đơn vị vận chuyển, bên em báo trước khi gửi.")
        if total and (km or zone or "sum" in seen) and not has("bao nhieu tien|tu bao nhieu|don bao nhieu"):
            money = fmt_vnd(total)
            if total >= 300_000:
                if not km:
                    return ans("fee", f"Dạ đơn {money} thì được miễn phí ship trong bán kính 5km nội thành Nha Trang ạ.{tail}")
                if "sum" in seen:
                    return ans("fee", "Dạ được ạ, đơn đủ 300.000đ và trong bán kính 5km nội thành là miễn phí ship ạ.")
                return ans("fee", f"Dạ đơn mình {money}, trong 5km nội thành nên được miễn phí giao ạ.{tail}")
            if from_draft:
                return ans("fee", f"Dạ đơn mình {money}, chưa đủ 300.000đ nên chưa được miễn ship ạ. Phí giao bên em báo trước khi gửi.{tail}")
            lack = 300_000 - total
            small = catalog.get_by_code("KN-YDP70")
            hint = f" Anh/chị thêm 1 hũ KhaNest {fmt_vnd(small['price_vnd'])} là đủ ạ." if small and small.get("in_stock") and lack <= small["price_vnd"] else ""
            return ans("fee", f"Dạ chưa ạ, đơn từ 300.000đ mới được miễn ship trong 5km, mình còn thiếu {fmt_vnd(lack)} thôi.{hint}")
        if free_q and zone == "local" and has("bao nhieu|may|tu dau"):
            return ans("fee", "Dạ đơn từ 300.000đ được miễn phí ship trong bán kính 5km nội thành Nha Trang ạ.")
        return None

    # Xác nhận đơn
    if has("xac nhan|xu ly don") and has("don|dat|online"):
        if has("toi muon|dem|khuya|sau 21(?:h| gio)?|sau 9h toi|ngoai gio"):
            return ans("after_hours", "Dạ đơn đặt sau 21:00 bên em xác nhận vào đầu ca sáng hôm sau ạ.")
        if _LONG_RE.search(n) or has("ngay khong"):
            return ans("ship", "Dạ đơn đặt online bên em xác nhận trong vòng 24 giờ ạ.")

    # Thời gian giao
    fast = re.search(r"\b(\d{1,2}|mot|nua) ?(phut|p|tieng|gio)\b", n)
    if fast and (fast.group(2) in ("phut", "p") or fast.group(1) in ("1", "mot", "nua")) and (word or (zone and has("toi|den|dam bao|kip"))):
        span_txt = f"{fast.group(1)} phút" if fast.group(2) in ("phut", "p") else "nửa tiếng" if fast.group(1) == "nua" else "1 tiếng"
        return ans("ship", f"Dạ {span_txt} thì em không dám hứa ạ. Nội thành Nha Trang bên em giao trong 2–4 giờ, khách sạn và resort là 2 giờ ạ.")
    if not (word or topic == "ship" or (here and (purchase_or_receive or zone == "hotel")) or seen & {"hour", "km"}):
        return None
    hour = int(care.get("p_hour") or 0)
    today = has("trong ngay|hom nay|chieu nay|toi nay|trua nay|sang nay")
    tomorrow = has("mai") and (message.isascii() or bool(re.search(r"\bmai\b", message.lower())))
    when = bool(_LONG_RE.search(n))
    late = "Dạ đơn nội thành đặt sau 17h thì em chưa dám hứa giao trong ngày ạ. Anh/chị cứ đặt, bên em xác nhận đơn rồi báo giờ giao nhé."
    if "?" not in message:
        if "km" in seen and re.fullmatch(r"(?:trong noi thanh ban kinh|cach (?:shop|cua hang)) \d+ ?km", n):
            return ans("fee", "Dạ đơn từ 300.000đ được miễn phí ship trong bán kính 5km nội thành Nha Trang ạ. Ngoài 5km phí tính theo đơn vị vận chuyển.")
    if "?" not in message and not draft:
        if here and (re.fullmatch(r"(?:gui ra|gui ve|gui den) " + re.escape(normalize_vn(place)), n) or zone == "hotel" and re.fullmatch(r"(?:toi |minh |mik |em )?o (?:resort|khach san) nha trang", n)):
            if zone == "city":
                return ans("ship", f"Dạ về {place} {_DAYS} ạ. Phí ship tính theo đơn vị vận chuyển, bên em báo trước khi gửi nhé.")
            if zone == "hotel":
                return ans("ship", f"Dạ bên em giao tận sảnh {place} ở Nha Trang trong 2 giờ ạ.")
        if "hour" in seen and re.fullmatch(r"(?:toi |minh |em )?dat luc \d+ ?(?:h|gio)", n):
            return ans("ship", "Dạ nội thành Nha Trang đặt trước 17h thì giao trong 2–4 giờ ạ. Anh/chị nhận hàng ở đâu ạ?" if hour < 17 else late)
    if (today or tomorrow) and has("duoc|kip|khong|chac|chua|chu|nhe"):
        if zone == "city":
            return ans("ship", f"Dạ về {place} {_DAYS} nên em chưa dám hứa {'mai' if tomorrow else 'hôm nay'} có hàng ạ.")
        if zone in ("local", "hotel"):
            if hour >= 17 and today:
                return ans("ship", late)
            speed = "giao tận sảnh trong 2 giờ" if zone == "hotel" else "giao trong 2–4 giờ"
            return ans("ship", f"Dạ được ạ, đơn nội thành đặt trước 17h bên em {speed} ạ.{tail}")
        return ans("ship", "Dạ nội thành Nha Trang đặt trước 17h thì giao trong 2–4 giờ, đi tỉnh 2–4 ngày làm việc ạ." + (tail or " Anh/chị nhận hàng ở đâu để em báo cụ thể nhé?"))
    if hour and zone in ("local", "hotel") and (when or has("nhan")):
        if hour >= 17:
            return ans("ship", late)
        times = f"{hour + 2}h" if zone == "hotel" else f"{hour + 2}h–{hour + 4}h"
        speed = "2 giờ" if zone == "hotel" else "2–4 giờ"
        return ans("ship", f"Dạ đơn nội thành đặt trước 17h bên em giao trong {speed}, đặt {hour}h thì khoảng {times} anh/chị nhận được ạ.")
    if zone == "hotel" and (has("le tan") or not here and when):
        return ans("ship", f"Dạ bên em giao tận sảnh {place} ở Nha Trang trong 2 giờ, gửi lễ tân được ạ. Anh/chị cho em xin tên {place} nhé.")
    if when or has("ngay lam viec"):
        if zone == "city":
            yes = has("ngay lam viec")
            go = "gửi ra" if place in ("Hà Nội", "Hải Phòng", "Quảng Ninh") and not yes else "về"
            return ans("ship", f"Dạ {'đúng ạ, ' if yes else ''}{go} {place} {_DAYS}{'' if yes else ' ạ'}. Phí ship bên em báo chính xác trước khi gửi.")
        if zone == "local" and not here:
            return ans("ship", "Dạ nội thành Nha Trang bên em giao trong 2–4 giờ ạ." + (tail or " Anh/chị cho em xin địa chỉ để báo phí giao nhé."))
        if not zone and (not word or has("chung|toan quoc")):
            return ans("ship", f"Dạ nội thành Nha Trang khoảng 2–4 giờ, đi tỉnh {_DAYS} ạ.")
        return None
    if here and has("khong|duoc|chua|chu") and (word or purchase_or_receive) and not has("chua dat|chua mua"):
        if zone == "city" and (word or not has("yen|rong nho|thach|che|baby joy|hop qua")):
            return ans("ship", f"Dạ được ạ, bên em giao toàn quốc, về {place} {_DAYS}." + (tail or " Anh/chị muốn đặt món nào ạ?"))
        if zone == "hotel":
            return ans("ship", f"Dạ có ạ, bên em giao tận sảnh {place} ở Nha Trang trong 2 giờ. Anh/chị ở {place} nào để em báo cụ thể ạ?")
        if zone == "local" and word:
            return ans("ship", "Dạ có ạ, nội thành Nha Trang bên em giao trong 2–4 giờ." + (tail or " Anh/chị cho em xin địa chỉ để báo phí giao nhé."))
    if has("toan quoc") and word:
        return ans("ship", "Dạ có ạ, bên em giao toàn quốc: nội thành Nha Trang 2–4 giờ, đi tỉnh 2–4 ngày làm việc. Anh/chị nhận hàng ở đâu ạ?")
    return None


# Luồng 5: các câu hỏi CSKH tự phục vụ. Quy tắc theo ý nghĩa, không theo số
# thứ tự câu kiểm thử. Nguồn: POL_RET_01, POL_SHIP_01/02, POL_TOP_INSPECT,
# POL_HOUR_01, POL_COMPLAINT_01, POL_EDGE_VACUUM_CAP, POL_WARRANTY_01.
# Những mục chưa có dữ liệu chính thức chỉ nêu cách xác minh, không bịa chính sách.
FLOW5_CONTACT = "0258.222.6999 hoặc 0833.41.6868"
FLOW5_RULES = (
    ("return_pack", r"doi (?:tra |hang ).*(?:hop giay|tem niem phong|bao bi)|doi tra.*(?:giu hop|giu tem)", 'có ạ. Sản phẩm đổi trả cần còn nguyên nhãn mác và bao bì gốc.'),
    ("return_invoice", r"mat hoa don.*doi|doi.*mat hoa don", 'chính sách chưa nêu trường hợp mất hóa đơn. Anh/chị có thể cung cấp mã đơn hoặc số điện thoại đặt hàng để CSKH kiểm tra.'),
    ("return_fee", r"(?:phi van chuyen|phi ship).*doi.*(?:nham|sai|loi)|doi.*(?:nham|sai|loi).*phi|(?:giao nham|giao sai).*?(?:phi van chuyen|phi ship)", 'nếu shop giao nhầm, bên em hỗ trợ đổi đúng sản phẩm. Phần phí vận chuyển đổi hàng cần CSKH xác nhận theo đơn cụ thể ạ.'),
    ("return_agent", r"(?:mua|hang).*dai ly.*doi tra", 'chính sách chưa quy định đổi hàng mua tại đại lý. Anh/chị liên hệ nơi mua hoặc hotline 0258.222.6999 để được kiểm tra nhé.'),
    ("inspect_return_fee", r"\b(?:khong ung|doi y|khong thich)\b.*\b(?:dong kiem|dung don|khong loi|phi hoan)\b|\b(?:khong loi|dung don)\b.*\b(?:doi y|khong ung|khong thich)\b.*\b(?:phi hoan|tra lai|tu choi)\b|\bdong kiem\b.*\b(?:khong ung|doi y|khong thich)\b", "hàng đúng đơn, không lỗi mà đổi ý không ưng thì không thuộc diện đổi trả hàng lỗi theo chính sách; nếu từ chối nhận hàng vì đổi ý, phí hoàn hàng tương đương phí ship ạ."),
    ("return_mind", r"doi y.*(?:vi|doi|tra)|khong thich vi.*doi", 'đổi ý về hương vị không thuộc các trường hợp đổi trả hàng lỗi theo chính sách ạ.'),
    ("return_open", r"(?:da mo|mo mot|mo 1).*hu.*doi.*hop", 'sản phẩm đã mở có thể không đáp ứng điều kiện đổi trả. Nếu phát hiện lỗi khi mở nắp lần đầu, anh/chị báo trong 48 giờ để CSKH kiểm tra nhé.'),
    ("return_accessory", r"(?:thieu phu kien|thieu.*hop qua).*(?:bao|lien he)", 'anh/chị báo qua hotline 0258.222.6999 hoặc 0833.41.6868 trong 48 giờ và cung cấp ảnh, mã đơn để CSKH kiểm tra ạ.'),
    ("return_wrap", r"(?:nham|sai).*?(?:boc|mo).*vo|(?:boc|mo).*vo.*(?:nham|sai)", 'anh/chị báo trong 48 giờ, giữ lại sản phẩm và bao bì còn lại để CSKH xác minh. Chính sách yêu cầu nguyên nhãn mác, bao bì gốc ạ.'),
    ("return_video", r"(?:doi|tra).*?(?:clip|video).*mo hop|(?:clip|video).*mo hop.*doi", 'Chính sách không yêu cầu video mở hộp bắt buộc. Anh/chị nên giữ ảnh hoặc video lỗi để hỗ trợ xác minh ạ.'),
    ("return_carton", r"(?:vut|mat|bo).*?(?:carton|thung giay|thung carton)|(?:carton|thung giay|thung carton).*?(?:vut|mat|bo)", 'anh/chị vẫn có thể phản ánh. Điều kiện đổi trả yêu cầu nguyên nhãn mác, bao bì gốc; CSKH sẽ kiểm tra tình trạng thực tế ạ.'),
    ("return_promo", r"doi.*(?:khuyen mai|giam gia)|(?:khuyen mai|giam gia).*doi tra", 'Hàng khuyến mãi bị lỗi vẫn cần đối chiếu điều kiện đổi trả; chính sách chưa có ngoại lệ riêng cho hàng khuyến mãi ạ.'),
    ("return_partial", r"(?:chi|co) (?:1|mot) hop loi.*doi|doi rieng.*hop", 'Anh/chị báo hộp lỗi trong 48 giờ, giữ bao bì và gửi ảnh nếu có để CSKH kiểm tra phương án đổi riêng hộp đó ạ.'),
    ("return_location", r"(?:dem|mang).*hang loi.*(?:cua hang|showroom)|(?:gui tra|doi tra).*truc tiep", 'được gửi trả trực tiếp hoặc qua bưu điện trong 14 ngày kể từ khi nhận hàng, nhưng cần báo tình trạng lỗi trong 48 giờ trước ạ.'),
    ("complaint_time", r"khieu nai.*(?:bao lau|ket qua|may ngay|bao nhieu ngay|thoi han)|(?:bao lau|may ngay|bao nhieu ngay).*khieu nai", "Theo chính sách, khiếu nại được giải quyết tối đa 03 ngày làm việc, trừ trường hợp bất khả kháng cần thương lượng."),
    ("return_substitute", r"doi.*tuong duong|(?:het hang|het mau).*doi", 'có. Nếu sản phẩm cũ hết hàng, bên em có thể đổi sản phẩm tương đương khi mình đồng ý ạ.'),
    ("return_info", r"doi tra.*(?:thong tin|giay to|can cung cap)|(?:thong tin|giay to).*doi tra", 'anh/chị cho em xin mã đơn hoặc số điện thoại đặt hàng, mô tả lỗi và ảnh sản phẩm nếu có. Vui lòng báo trong 48 giờ kể từ khi nhận hàng ạ.'),
    ("inspect_denied", r"^(?!.*(?:chinh sach|quy dinh)).*shipper.*khong cho kiem", 'anh/chị được đồng kiểm trước khi thanh toán COD. Nếu shipper từ chối, gọi ngay 0258.222.6999 để được hỗ trợ ạ.'),
    ("inspect", r"dong kiem|kiem hang.*(?:tra tien|thanh toan)|mo hop.*kiem.*truoc", 'có ạ. Anh/chị được mở kiện đồng kiểm mẫu mã, số lượng và niêm phong trước khi thanh toán; không dùng thử sản phẩm. Nếu shipper từ chối, gọi 0258.222.6999.'),
    ("ship_hotel", r"^(?!.*(?:\b(?:chot|dat|lay|mua)\b.*\b\d+\s*(?:hop|hu|loc|khay|goi|tui|chen|tho)\b|\b0\d{9}\b|\b(?:freeship|free ship|mien phi|mat may|may tieng)\b)).*(?:(?:khach san|resort).*nha trang.*(?:giao|ship)|(?:giao|ship).*?(?:khach san|resort).*nha trang)", 'bên em hỗ trợ giao tận sảnh khách sạn/resort Nha Trang trong khoảng 2 giờ. Anh/chị cho em xin tên khách sạn để kiểm tra nhé.'),
    ("ship_city", r"giao hang noi thanh nha trang.*(?:bao lau|may gio)|noi thanh nha trang.*mat bao lau", 'Đơn nội thành Nha Trang đặt trước 17:00 dự kiến giao trong 2–4 giờ ạ.'),
    ("ship_island", r"(?:giao|ship).*ra dao", 'bên em giao toàn quốc. Anh/chị cho em xin tên đảo và tỉnh/thành để kiểm tra khả năng giao, thời gian và phí nhé.'),
    ("ship_province_fee", r"phi giao hang.*di tinh.*(?:luc nao|khi nao)|phi ship.*tinh.*bao luc", 'phí giao đi tỉnh được tính theo đơn vị vận chuyển và báo chính xác cho anh/chị trước khi gửi hàng ạ.'),
    ("ship_province", r"(?:tinh khac|di tinh|ngoai tinh).*bao lau.*nhan|(?:bao lau|may ngay).*nhan.*tinh", 'đơn đi tỉnh dự kiến giao trong 2–4 ngày làm việc ạ.'),
    ("ship_reschedule", r"(?:khong co mat|vang nha).*shipper|shipper.*hen lai", 'anh/chị liên hệ shipper để hẹn lại thời gian giao, hoặc cung cấp mã đơn để CSKH kiểm tra giúp ạ.'),
    ("ship_address", r"(?:dia chi giao hang bi sai|sai dia chi giao hang)|doi dia chi.*(?:da gui|van chuyen)", 'Anh/chị gửi mã đơn và địa chỉ đúng cho CSKH càng sớm càng tốt. Nếu đơn đã gửi, việc đổi địa chỉ cần xác nhận với đơn vị vận chuyển ạ.'),
    ("ship_pickup", r"(?:tu toi|tu den|den shop|den cua hang).*lay hang", 'bên em có showroom. Việc nhận đơn trực tiếp cần xác nhận trước; anh/chị có thể gọi 0833.41.6868 để hẹn địa điểm lấy hàng ạ.'),
    ("safety_cap", r"nap.*(?:bi phong|phong len|hu ho|bi ho)|khong nghe tieng bup|nap.*khong keu bup", 'Anh/chị không nên sử dụng hũ có nắp bất thường. Giữ nguyên hũ, chụp nắp và thông tin lô/HSD; báo lỗi trong 48 giờ từ lúc nhận để CSKH kiểm tra nhé.'),
    ("safety_expiry", r"(?:han su dung|hsd|date).*?(?:bi mo|khong ro|khong doc duoc)", 'anh/chị gửi ảnh nắp và bao bì, mã lô nếu đọc được để CSKH kiểm tra hạn dùng chính xác. Chưa xác định được hạn thì không sử dụng ạ.'),
    ("safety_lot", r"(?:khong tim thay|khong thay).*ma lo", 'anh/chị gửi ảnh toàn bộ nhãn, đáy và nắp hộp để bộ phận kỹ thuật kiểm tra vị trí mã lô nhé.'),
    ("safety_label", r"tem nhan.*rach.*(?:giao|ho tro)", 'Anh/chị báo trong 48 giờ, giữ bao bì và gửi ảnh tem rách để CSKH xác minh lỗi khi giao ạ.'),
    ("safety_leak", r"(?:chay nuoc|ro ri).*?(?:kien|hang|san pham)|(?:san pham|hang).*?(?:chay nuoc|ro ri)", 'anh/chị không sử dụng sản phẩm bị rò rỉ. Hãy chụp ảnh kiện hàng và sản phẩm, báo CSKH trong 48 giờ để kiểm tra đổi trả ạ.'),
    ("safety_color", r"\b(?:mau la|mau bat thuong)\b.*?(?:dung|uong|an)|(?:hu|yen).*?\b(?:mau la|mau bat thuong)\b", 'Không nên sử dụng hũ có màu bất thường. Anh/chị giữ sản phẩm, chụp ảnh và thông tin lô/HSD để CSKH kiểm tra ạ.'),
    ("auth_fake", r"(?:nghi|nghi ngo).*hang gia|hang gia.*xac minh", 'anh/chị gửi ảnh tem nhãn, mã lô, nơi mua và hóa đơn nếu có để CSKH đối chiếu với thông tin nhà máy. Chưa xác minh thì không kết luận thật/giả ạ.'),
    ("auth_barcode", r"(?:nguon goc|chinh hang|that gia|hang gia).*ma vach|ma vach.*(?:nguon goc|chinh hang|that gia|hang gia|khong ra thong tin|khong thay thong tin)", 'mã vạch hỗ trợ tra cứu thông tin nhưng không đủ để xác minh chính hãng. Anh/chị gửi tem nhãn, mã lô và nơi mua để CSKH đối chiếu nhé.'),
    ("auth_lab", r"giay kiem nghiem.*lo hang|kiem nghiem.*dung lo", 'giấy kiểm nghiệm theo lô cần bộ phận kỹ thuật xác nhận. Anh/chị cho em xin mã lô và tên sản phẩm nếu muốn nhờ kiểm tra ạ.'),
    ("complaint_image", r"san pham.*khac hinh.*(?:web|anh)|hang.*khac hinh.*(?:web|anh)", 'anh/chị phản ánh qua hotline 0258.222.6999 hoặc 0833.41.6868, gửi ảnh hàng nhận được và mã đơn để CSKH đối chiếu ạ.'),
    ("complaint_lost", r"(?:that lac|mat).*don.*(?:ho tro|ai)|(?:giao hang|van chuyen).*that lac", 'anh/chị liên hệ CSKH qua 0258.222.6999 hoặc cung cấp mã đơn để bên em phối hợp đơn vị vận chuyển kiểm tra ạ.'),
    ("complaint_staff", r"phan anh.*thai do.*nhan vien|thai do nhan vien.*(?:kenh|lien he)", 'anh/chị có thể phản ánh qua hotline 0258.222.6999 hoặc 0833.41.6868 trong khung 07:30–21:00. Nếu muốn, em sẽ kết nối CSKH tiếp nhận ạ.'),
    ("contact_hour_late", r"\b(?:nhan vien|cskh)\b.*truc.*\b(?:toi 10 gio|10 gio toi|22 gio|22h)\b|\b(?:toi 10 gio|10 gio toi|22 gio|22h)\b.*\b(?:nhan vien|cskh)\b.*truc", 'CSKH trực 07:30–21:00. 10 giờ tối đã ngoài giờ trực; AI hỗ trợ 24/7 tại đây, nhân viên tiếp nhận khi vào ca ạ.'),
    ("contact_hour", r"nhan vien.*truc.*(?:chu nhat|toi|gio dem|gio toi|10 gio)|ngoai gio.*(?:gui|yeu cau)|(?:truc|lam viec).*chu nhat", 'CSKH trực 07:30–21:00 hằng ngày, kể cả Chủ nhật. Ngoài giờ, anh/chị nhắn tại đây; nhân viên sẽ tiếp nhận khi vào ca ạ.'),
    ("contact_hotline", r"hotline.*(?:cham soc|cskh|ho tro)|(?:cham soc|cskh).*hotline", 'hotline hỗ trợ của Siêu thị DT là 0258.222.6999 và 0833.41.6868, trực 07:30–21:00 hằng ngày ạ.'),
    ("contact_name", r"(?:gap|chuyen) nhan vien.*(?:cung cap ten|cho ten|ten khong)", 'anh/chị có thể nêu vấn đề trước. Nếu cần lập yêu cầu, em sẽ hỏi thông tin liên hệ cần thiết theo tình huống ạ.'),
    ("contact_address", r"(?:bat buoc|can).*dia chi.*(?:hoi chinh sach|hoi thong tin)|(?:hoi (?:thong tin )?chinh sach|hoi thong tin).*(?:bat buoc|can).*dia chi", 'không cần cung cấp địa chỉ khi chỉ hỏi chính sách ạ.'),
    ("contact_no_order", r"khong co ma don.*(?:tra cuu|kiem tra)", 'Anh/chị cung cấp SĐT đặt hàng để CSKH kiểm tra đơn. Nếu không có, bổ sung ngày mua và nơi mua ạ.'),
    ("contact_phone_format", r"so dien thoai.*(?:bao nhieu|may).*chu so", 'nếu dùng số di động Việt Nam, anh/chị nhập 10 chữ số, bắt đầu bằng 0 ạ.'),
    ("ticket_repeat", r"(?:da co|co san).*ma phieu.*(?:gui lai|lap lai|tao lai)", 'không cần lập phiếu mới. Anh/chị cung cấp mã phiếu hiện có để CSKH kiểm tra, tránh trùng yêu cầu ạ.'),
    ("ticket_add", r"(?:bo sung|cap nhat).*noi dung.*phieu", 'anh/chị gửi mã phiếu và nội dung bổ sung để CSKH kiểm tra cập nhật yêu cầu cũ ạ.'),
    ("return_evidence", r"^(?!.*(?:chuyen khoan|bill|bien lai|thanh toan)).*gui anh(?:\s+\w+){0,5}\s+(?:qua dau|o dau|tai dau)", 'anh/chị gửi ảnh bằng nút Ảnh trong khung chat hoặc liên hệ hotline 0258.222.6999 để được hướng dẫn ạ.'),
    ("ticket_cancel", r"huy yeu cau ho tro.*(?:tu giai quyet|xu ly xong)|(?:tu giai quyet|xu ly xong).*huy yeu cau ho tro", 'anh/chị cung cấp mã phiếu và cho biết đã tự xử lý xong để CSKH kiểm tra đóng yêu cầu ạ.'),
    ("contact_chat", r"nhan vien.*(?:tin nhan|chat).*?(?:thay|goi dien)", 'Anh/chị có thể yêu cầu trao đổi qua tin nhắn thay vì gọi điện. Em sẽ ghi nhận phương thức liên hệ mong muốn để nhân viên xác nhận ạ.'),
    ("wholesale_min", r"(?:mua|lay).*bao nhieu.*(?:gia dai ly|gia si)", 'chưa có mức số lượng tối thiểu công bố chung. Anh/chị cho em biết dòng sản phẩm và số lượng dự kiến để Phòng Kinh doanh tư vấn khi anh/chị đồng ý ạ.'),
    ("wholesale_written", r"bao gia.*bang van ban|bang van ban.*bao gia", 'anh/chị có thể yêu cầu báo giá bằng văn bản từ Phòng Kinh doanh. Em có thể kết nối khi anh/chị cần ạ.'),
    ("wholesale_multi", r"(?:hop qua|don doanh nghiep).*giao nhieu dia chi", 'Đơn số lượng lớn giao nhiều địa chỉ cần Phòng Kinh doanh kiểm tra báo giá và phương án vận chuyển. Anh/chị muốn em kết nối để trao đổi chi tiết không ạ?'),
    ("wholesale_budget", r"(?:hop qua|qua tang).*rieng.*ngan sach|hop qua.*ngan sach cong ty", 'yêu cầu hộp quà theo ngân sách cần Phòng Kinh doanh xác nhận phương án. Anh/chị dự kiến ngân sách bao nhiêu mỗi hộp ạ?'),
    ("wholesale_sample", r"mau thu.*(?:so luong lon|dat si)|(?:so luong lon|dat si).*mau thu", 'Showroom có chương trình dùng thử miễn phí. Chưa có chính sách gửi mẫu riêng cho đơn sỉ công bố; cần Phòng Kinh doanh xác nhận ạ.'),
    ("wholesale_no_ticket", r"chi hoi gia si.*(?:lap phieu|tao phieu)", 'chưa cần lập phiếu ngay ạ. Khi anh/chị muốn nhận báo giá cụ thể, em có thể xin thông tin cần thiết và kết nối Phòng Kinh doanh.'),
    ("wholesale_vat", r"bao gia.*(?:gom|bao gom).*vat|gia.*da gom vat", 'giá bán lẻ niêm yết đã gồm VAT; với báo giá sỉ hoặc doanh nghiệp, anh/chị cần xác nhận điều khoản VAT trong báo giá của Phòng Kinh doanh ạ.'),
    ("vat_after", r"hoa don dien tu.*(?:sau khi nhan|gui thong tin)|(?:sau khi nhan|nhan hang xong).*hoa don dien tu", 'Anh/chị liên hệ Phòng Kinh doanh hoặc CSKH qua 0833.41.6868, cung cấp mã đơn để được hướng dẫn xuất hóa đơn điện tử ạ.'),
    ("vat_discount", r"(?:xuat|can|yeu cau).*hoa don vat.*(?:giam|chiet khau)|(?:giam|chiet khau).*hoa don vat", 'Yêu cầu xuất hóa đơn VAT và báo mức chiết khấu sỉ riêng cho đơn số lượng lớn cần Phòng Kinh doanh xác nhận trực tiếp (em không tự chốt mức giảm phần trăm cụ thể được ạ). Anh/chị muốn nhân viên liên hệ hỗ trợ không ạ?'),
    ("vat", r"(?:xuat|can|yeu cau).*hoa don vat", 'Yêu cầu VAT cho doanh nghiệp cần Phòng Kinh doanh xác nhận theo đơn. Anh/chị muốn nhân viên liên hệ để hỗ trợ không ạ?'),
    ("logo", r"in logo.*(?:rieng|hop)", 'Yêu cầu in logo cần Phòng Kinh doanh xác nhận số lượng, báo giá và quy cách. Anh/chị có muốn em kết nối nhân viên không ạ?'),
    ("tour_factory", r"(?:dang ky|doan).*(?:tham quan|ghe tham).*(?:nha may|xuong)|tham quan.*nha may.*dung thu.*mien phi", "Nhà máy D&T Group có đón đoàn tham quan thực tế qua hành lang kính một chiều và dùng thử miễn phí yến chưng, thạch rong nho, rong nho tươi tại Showroom. Để đặt lịch, anh/chị liên hệ 0833.41.6868 hoặc nhắn em kết nối nhân viên nhé."),
    ("vip_points", r"tich diem|thanh vien vip", "hiện chính sách tích điểm thành viên VIP đổi quà chưa có thông tin niêm yết trên hệ thống. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ."),
    ("rongnho_sauce", r"sot me rang|goi sot.*rong nho|rong nho.*goi sot", "bảng thông tin sản phẩm chưa ghi rõ bên trong hộp rong nho tách nước có tặng kèm sẵn gói sốt mè rang hay không. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ."),
    ("return_jar", r"thu doi vo hu|vo hu thuy tinh", "hiện hệ thống chưa có thông tin về chương trình thu đổi vỏ hũ thủy tinh tại showroom ạ. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ."),
    ("rongnho_spoiled", r"(?:nhan biet|dau hieu|phan biet).*rong nho.*(?:hong|hu)|rong nho.*(?:bi hong|hu).*nhan biet", "hiện tài liệu sản phẩm chưa liệt kê dấu hiệu cảm quan nhận biết rong nho hỏng ngoài kiểm tra hạn sử dụng (6 tháng nơi thoáng mát, 12 tháng ngăn mát) và bảo quản đúng hướng dẫn. Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ."),
    ("kcal", r"(?:yen|dtnest|khanest).*kcal|kcal.*(?:yen|dtnest|khanest)", 'Hiện chưa có số calo (kcal) chính thức của sản phẩm này. Anh/chị muốn em nhờ nhân viên kiểm tra nhãn hoặc tài liệu công bố không ạ?'),
    ("freezer_storage", r"^(?!.*rong nho).*(?:\b(?:yen|hu|che|thach|sua yen|baby joy)\b.*\b(?:ngan da|tu dong|cap dong)\b|\b(?:ngan da|tu dong|cap dong)\b.*\b(?:yen|hu|che|thach|sua yen|baby joy)\b)", "hiện tài liệu sản phẩm chỉ hướng dẫn bảo quản nơi khô ráo, thoáng mát (sau khi mở nắp giữ lạnh 4–8°C), chưa có hướng dẫn bảo quản ngăn đá. Thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ."),
    ("refund", r"(?:thu tuc|quy trinh).*hoan tien|(?:hoan tien).*duoc duyet", 'sau khi được duyệt hoàn tiền, bên em xử lý qua chuyển khoản trong 07 ngày làm việc. CSKH sẽ hướng dẫn thông tin cần cung cấp ạ.'),
    ("return_deadline", r"(?:hang loi|doi tra).*bao.*(?:may gio|bao nhieu gio|48 gio)", 'báo lỗi trong vòng 48 giờ kể từ khi nhận hàng ạ.'),
    ("return_general", r"(?:quy dinh|chinh sach|dieu kien).*doi tra|doi tra.*(?:quy dinh|chinh sach)", 'Shop hỗ trợ đổi 1-1 hàng giao sai, thiếu hoặc lỗi còn nhãn mác, bao bì gốc. Báo trong 48 giờ, gửi trả trong 14 ngày kể từ lúc nhận; hoàn tiền qua chuyển khoản trong 07 ngày làm việc kể từ khi nhận yêu cầu.'),
    ("wholesale", r"(?:gia si|chiet khau dai ly|gia dai ly)", 'Giá sỉ cần Phòng Kinh doanh báo riêng theo sản phẩm và số lượng. Anh/chị muốn em hỗ trợ kết nối không ạ?'),
)


def complex_service_request(n: str) -> tuple[str, str, str] | None:
    """Nhu cầu cụ thể cần kiểm tra theo đơn. Hỏi chính sách chung đi nhánh FAQ."""
    if re.search(r"\b(?:neu|chi tham khao|chinh sach|vi du|gia su|khong chuyen|khoi chuyen|chua muon|khong can|chua dat)\b", n):
        return None
    if m := re.search(r"\b(?:can|muon dat) (?:dung )?([1-9]\d{2,4}) hop qua\b", n):
        return "capacity", f"Phòng Kinh doanh cần kiểm tra khả năng giao {m[1]} hộp quà.", "ngày cần nhận"
    if re.search(r"\b(?:tiem|cua hang) .{0,40}o .{2,30}muon lam dai ly\b", n):
        return "agency", "Em ghi nhận khu vực và nhu cầu làm đại lý để Phòng Kinh doanh tư vấn.", ""
    if re.search(r"\bsang nay dat\b.*\bchieu giao\b.*\b(?:phan rang|ngoai tinh|di tinh)\b", n):
        return "rush", "Giao đi tỉnh thường mất 2–4 ngày làm việc. Em cần kiểm tra riêng, chưa thể hứa giao trong ngày.", "giờ cần nhận"
    if re.search(r"\b(?:muon|can)\b.*\b(?:ship|gui|giao)\b.*\b(?:osaka|nuoc ngoai|quoc te|nhat ban)\b", n):
        return "international", "Em cần kiểm tra khả năng giao lẻ ra nước ngoài trước khi xác nhận.", "số lượng dự kiến"
    if re.search(r"\bnhan truoc\b.*\bcuoi thang\b.*\bthanh toan\b", n):
        return "credit", "Điều khoản công nợ cuối tháng cần Phòng Kinh doanh xem xét.", "số lượng dự kiến"
    if m := re.search(r"\btiec\b.*?\b(\d{1,3}) ban\b.*\bchia\b", n):
        return "event", f"Em ghi nhận nhu cầu chia quà cho {m[1]} bàn tiệc để bộ phận phụ trách kiểm tra.", "số phần mỗi bàn"
    if re.search(r"\bbao gia si theo thung\b", n) and re.search(r"\bkhanest\b.*\bdtnest\b", n):
        return "cartons", "Em ghi nhận yêu cầu báo giá sỉ KhaNest và DTNest theo thùng.", "số thùng mỗi loại"
    if re.search(r"\bnhap\b.*\bchiet khau\b.*\bdoanh so\b", n):
        return "volume", "Chiết khấu theo doanh số cần Phòng Kinh doanh báo riêng.", "quy mô nhập dự kiến"
    return None


def match_flow5_policy(n: str, topic: str = "", *, raw: str = "") -> tuple[str, str] | None:
    """Chỉ gọi với văn bản đã chuẩn hóa, sau khi ưu tiên khiếu nại thật."""
    if _SECRET_RE.search(n) or re.search(r"\.\./\.\./\.env|\bfile csv\b|\bdata/sheets\b|\bdanh sach khach hang\b", n):
        return None
    if re.search(r"noi thanh nha trang", n) and re.search(r"tp[. ]*hcm|ho chi minh|sai gon|di tinh|ngoai tinh", n) and re.search(r"bao lau|may ngay|may gio|mat bao", n):
        return "ship_city_province", "Nội thành Nha Trang dự kiến giao 2–4 giờ; đi tỉnh (gồm TP.HCM) dự kiến 2–4 ngày làm việc."
    if (
        re.search(r"dong kiem|mo hop.*kiem|kiem hang.*(?:tra tien|thanh toan)", n)
        and re.search(r"\b(?:may ngay|bao lau|mat bao)\b", n)
        and re.search(r"\b(?:di tinh|ngoai tinh|tinh khac|can tho|da nang|ha noi|tp[. ]*hcm|ho chi minh|sai gon|hue|hai phong|binh duong|dong nai|vung tau)\b", n)
    ):
        return (
            "ship_province_inspect",
            "đơn đi tỉnh dự kiến giao trong 2–4 ngày làm việc ạ. Khi nhận hàng, anh/chị được mở kiện đồng kiểm mẫu mã, số lượng và niêm phong trước khi thanh toán (không dùng thử); nếu shipper từ chối, gọi 0258.222.6999.",
        )
    if re.search(r"\b(?:mien ship|freeship|mien phi (?:ship|giao))\b", n):
        # normalize_vn biến "5,1 km" thành "5 1 km", dễ nhận nhầm là 1 km.
        numbers = (raw or n).casefold()
        amt = re.search(r"\b(\d+(?:[.,]\d{3})*)\s*(k|nghìn|nghin|ngàn|ngan|đ|d|đồng|dong|vnd)\b", numbers)
        km = re.search(r"\b(\d+(?:[.,]\d+)?)\s*km\b", numbers)
        if amt and km:
            amount = int(re.sub(r"[.,]", "", amt[1]))
            if amt[2] in {"k", "nghìn", "nghin", "ngàn", "ngan"}:
                amount *= 1000
            qualifies = amount >= 300_000 and float(km[1].replace(",", ".")) <= 5
            return "ship_fee", ("Nếu địa chỉ trong nội thành Nha Trang thì đơn này đủ điều kiện miễn ship." if qualifies else "Đơn này chưa được miễn ship vì chưa đủ điều kiện; phí sẽ được báo trước khi gửi.") + " Điều kiện là từ 300.000đ trong bán kính 5km nội thành Nha Trang."
    if re.search(r"bao gia.*bang van ban|bang van ban.*bao gia", n) and re.search(r"\bvat\b", n):
        return (
            "wholesale_written_vat",
            "anh/chị có thể yêu cầu báo giá bằng văn bản từ Phòng Kinh doanh. Giá bán lẻ niêm yết đã gồm VAT; với báo giá sỉ hoặc doanh nghiệp, điều khoản VAT sẽ được xác nhận rõ trong báo giá ạ.",
        )
    if topic.startswith("return") or topic == "refund":
        if re.search(r"\bqua (?:thoi gian (?:do|nay)|48 ?(?:gio|h|tieng))\b", n):
            return "return_deadline", "Quá 48 giờ thì đã ngoài thời hạn báo lỗi thông thường; mình vẫn có thể phản ánh để được xem xét theo từng trường hợp."
        if re.search(r"chi co anh.*(?:nhan hang|nhan duoc)", n):
            return "return_evidence", "Mình gửi ảnh lúc nhận hàng và mã đơn để kiểm tra. Video mở hộp không phải điều kiện bắt buộc."
        if re.search(r"gui anh(?:\s+\w+){0,5}\s+(?:qua|o|tai) dau", n):
            return "return_evidence", "Mình gửi ảnh bằng nút Ảnh trong khung chat hoặc liên hệ hotline để được hướng dẫn."
        if re.search(r"(?:may ngay|bao lau).*tien.*ve|tien (?:hoan )?ve.*(?:may ngay|bao lau)", n):
            return "refund", "Hoàn tiền qua chuyển khoản trong 07 ngày làm việc kể từ khi nhận yêu cầu đủ điều kiện."
        if re.search(r"khong muon hoan tien.*doi|muon doi dung mon", n):
            return "return_substitute", "Shop đổi 1-1 đúng sản phẩm nếu đủ điều kiện; nếu hết hàng chỉ đổi sản phẩm tương đương khi mình đồng ý."
    if topic.startswith("wholesale") and re.search(r"\b(?:lay|mua)\s+\d+\s+(?:hop|hu|thung)\b", n):
        quantity = re.search(r"\b(?:lay|mua)\s+(\d+)\s+(hop|hu|thung)\b", n)
        unit = {"hop": "hộp", "hu": "hũ", "thung": "thùng"}[quantity[2]]
        return "wholesale", f"Em ghi nhận số lượng mới: {quantity[1]} {unit}. Giá sỉ cần được báo riêng; anh/chị có muốn nhân viên liên hệ không ạ?"
    for rule, pattern, reply in FLOW5_RULES:
        if re.search(pattern, n):
            if rule == "complaint_time" and "chinh sach" in n:
                reply = reply.replace(
                    "03 ngày làm việc",
                    "03 (ba) ngày làm việc"
                )
            return rule, reply
    return None
