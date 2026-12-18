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
    CatalogStore,
    build_policy_images,
    build_product_gallery_items,
    build_product_images,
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
    elif unit in ("tr", "triệu", "trieu"):
        val *= 1_000_000
    elif val < 1000:
        # "dưới 50" trong ngữ cảnh mua hàng hiểu là 50.000đ
        val *= 1000
    return val


_AMOUNT = r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(k|nghìn|nghin|ngàn|ngan|tr|triệu|trieu)?\s*(?:đ|d|vnd|vnđ)?"


def parse_budget(message: str) -> tuple[int | None, int | None]:
    """Trả về (giá thấp nhất, giá cao nhất) khách nêu; None nếu không nêu."""
    low = message.lower()
    m = re.search(r"(?:từ|khoảng|tầm|trong khoảng|cỡ)\s*" + _AMOUNT + r"\s*(?:đến|tới|-|–)\s*" + _AMOUNT, low)
    if m:
        a = _parse_amount(m.group(1), m.group(2))
        b = _parse_amount(m.group(3), m.group(4))
        if a and b:
            return min(a, b), max(a, b)
    m = re.search(r"(?:từ|trên)\s*" + _AMOUNT + r"\s*(?:trở lên|đổ lên|trở đi)?", low)
    if m and re.search(r"trở lên|đổ lên|trở đi|trên\s*\d", low):
        a = _parse_amount(m.group(1), m.group(2))
        if a:
            return a, None
    m = re.search(r"(?:tầm|khoảng|cỡ)?\s*" + _AMOUNT + r"\s*(?:đổ lại|trở xuống|trở lại|đổ xuống)", low)
    if m:
        b = _parse_amount(m.group(1), m.group(2))
        if b:
            return None, b
    m = re.search(r"(?:dưới|không quá|tối đa|chưa tới|chưa đến)\s*" + _AMOUNT, low)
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
    off_topic = _has(
        n, "thoi tiet", "troi mua", "co mua khong", "viet code", "code python", "lap trinh",
        "phuong trinh", "giai toan", "bai tap", "dich giup", "xo so", "bong da",
    )
    if not off_topic:
        return None
    reply = "Dạ, em chỉ hỗ trợ mua sắm sản phẩm của Siêu thị DT thôi ạ."
    if _has(n, "giam gia", "gia con", "ve 0", "0d", "mien phi", "free"):
        reply += " Giá niêm yết thì em không thay đổi được ạ."
    return CuratedAnswer("unrelated", reply, image_mode="none", business_state="BROWSE_PAUSED")


def _r_fever(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "sot", "sot cao", "tieu chay", "di ngoai", "non oi") and _has(n, "yen", "an yen", "uong yen")):
        return None
    return CuratedAnswer(
        "fever",
        "Dạ, em không thể tư vấn dùng yến khi đang có triệu chứng này. Anh/chị nên liên hệ bác sĩ sớm để được đánh giá, nhất là khi bé sốt cao kèm tiêu chảy ạ.",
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
    if not _has(n, "sanest", "yen viet", "thuong hieu khac", "hang khac", "hang nao tot hon", "ben nao tot hon"):
        return None
    return CuratedAnswer(
        "competitor",
        "Dạ, em không so sánh với hãng khác ạ. Yến DTNest ghi rõ tỷ lệ tổ yến trên hũ (đường phèn 25%, không đường 30%, đông trùng 35%) để anh/chị tự đối chiếu ạ.",
        policy_ids=["POL_TRAP_COMPETITOR_COMPARE"],
        image_mode="none",
    )


def _r_raw_nest(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "yen tho", "to yen tho", "nguyen to", "yen tinh che", "chua nhat long", "yen sao kho", "yen kho"):
        return None
    alt = _in_stock(catalog, ["DT-YT800"])
    reply = "Dạ, bên em chưa kinh doanh (chưa niêm yết) tổ yến thô hay yến tinh chế khô ạ."
    if alt:
        reply += f" Nếu cần yến nguyên chất số lượng lớn, có thố yến tươi 800g giá {_price(catalog, alt[0])} ạ."
    return CuratedAnswer("raw_nest", reply, product_codes=alt)


def _r_bulk_vat(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    bulk = _has(n, "hoa don", "vat", "in logo", "logo rieng", "chiet khau", "dai ly", "mua si", "gia si")
    big_qty = re.search(r"\b(\d{2,})\s*(hop|hu|thung|loc|phan)\b", n)
    if not (bulk or (big_qty and int(big_qty.group(1)) >= 50)):
        return None
    if not (bulk or _has(n, "cong ty", "doanh nghiep", "qua tet")):
        return None
    return CuratedAnswer(
        "bulk_vat",
        "Dạ, đơn số lượng lớn, in logo và xuất hóa đơn VAT cần Phòng Kinh doanh báo giá riêng. Em chuyển nhân viên liên hệ anh/chị nhé ạ?",
        business_state="CONSULT_SUGGEST_HANDOFF",
        image_mode="none",
    )


def _r_calories(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "calo", "calories", "kcal", "nang luong"):
        return None
    what = "sản phẩm này"
    if _has(n, "duong phen") and _has(n, "yen"):
        what = "hũ yến đường phèn"
    elif _has(n, "khong duong"):
        what = "hũ yến không đường"
    elif _has(n, "rong nho") and not _has(n, "thach"):
        return CuratedAnswer("calories", "Dạ, 100g rong nho chỉ khoảng 40–45 kcal ạ.", policy_ids=["POL_CTX_VEGAN_CALORIE"], image_mode="none")
    elif _has(n, "che"):
        what = "chè yến"
    elif _has(n, "yen"):
        what = "hũ yến"
    return CuratedAnswer("calories", f"Dạ, hiện bên em chưa có thông tin calo của {what} ạ.", image_mode="none", business_state="CONSULT_MISSING_FIELD")


def _r_compare_brands(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not ("khanest" in n and "dtnest" in n):
        return None
    a, b = catalog.get_by_code("KN-YDP70"), catalog.get_by_code("DT-YDP70")
    if not a or not b:
        return None
    diff = b["price_vnd"] - a["price_vnd"]
    reply = (
        f"Dạ, cùng là hũ đường phèn 70ml, KhaNest giá {fmt_vnd(a['price_vnd'])}, DTNest giá {fmt_vnd(b['price_vnd'])}, chênh {fmt_vnd(diff)}.\n"
        f"- KhaNest: {a['ingredients']}\n"
        f"- DTNest: {b['ingredients']}"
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
    reply = "Dạ, chè tổ yến DTNest có 2 vị: rong nho và ngũ vị.\n" + "\n".join(lines) + "\nAnh/chị mua để dùng hay đi biếu ạ?"
    return CuratedAnswer("che_yen", reply, product_codes=codes[:3])


def _r_tho_800(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not (_has(n, "tho yen", "yen tuoi", "tho 800", "800g", "800 g") and _has(n, "gia", "khau phan", "may nguoi", "dung duoc", "bao nhieu")):
        return None
    p = catalog.get_by_code("DT-YT800")
    if not p:
        return None
    if not p.get("in_stock"):
        return CuratedAnswer("tho_800", "Dạ, thố yến tươi 800g đang hết hàng ạ.", image_mode="none")
    reply = (
        f"Dạ, thố yến tươi 800g giá {fmt_vnd(p['price_vnd'])}. Mỗi lần dùng khoảng 70–100g, nên 1 thố được khoảng 8–11 lần dùng. "
        "Sau khi mở, đậy kín và để ngăn mát 4–8°C ạ."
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
    if _has(n, "da mo", "mo nap roi", "mo roi", "uong chua het", "uong do", "an do"):
        return None
    asks_hsd = _has(n, "han su dung", "hsd", "de duoc bao lau", "bao lau", "date")
    reply = "Dạ, hũ yến không dùng chất bảo quản. Chưa khui" if asks_preservative else "Dạ, hũ yến chưa khui"
    if asks_hsd:
        reply = "Dạ, hũ yến có hạn dùng 12–24 tháng. Chưa khui"
    reply += " thì để nơi khô thoáng, không cần tủ lạnh. Sau khi mở nắp thì giữ lạnh 4–8°C và dùng hết trong 24–48 giờ ạ."
    return CuratedAnswer("storage_unopened", reply, policy_ids=["POL_TOP_SHELFLIFE"], image_mode="none")


def _r_storage_opened(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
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
    elif _has(n, "rong nho", "rong"):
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
        if not kids and _is_kids(p):
            return False
        if gift:
            u = normalize_vn(p["unit"])
            if _has(n, "che"):
                return u.startswith("hop") and "che" in normalize_vn(p["product_name"])
            if low is not None and high is not None:
                return _is_yen_giftbox6(p)
            return _is_gift(p)
        return True

    items = sorted([p for p in catalog.products if ok(p)], key=lambda p: p["price_vnd"])
    if not items:
        return None
    pick = _spread_pick(items, 3) if (low is not None) else items[:3]
    if low is not None and high is not None:
        head = f"Dạ, tầm {fmt_vnd(low)} đến {fmt_vnd(high)} có:"
    elif low is not None:
        head = f"Dạ, từ {fmt_vnd(low)} có:"
    else:
        head = f"Dạ, dưới {fmt_vnd(high)} có:"
    lines = "\n".join(f"- {p['product_name'].replace(' - ', ' ')}: {fmt_vnd(p['price_vnd'])}" for p in pick)
    tail = "\nAnh/chị muốn xem mẫu nào ạ?" if gift else ""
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
    if not (_has(n, "neu", "lo nhu", "truong hop") and _has(n, "be vo", "bi vo", "nut", "bup", "ho nap", "bi hong", "moc")):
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
    if not _has(n, "dia chi cua hang", "dia chi shop", "dia chi sieu thi", "hotline", "gio mo cua", "may gio mo", "showroom", "so dien thoai shop", "cua hang o dau", "shop o dau"):
        return None
    return CuratedAnswer(
        "contact",
        "Dạ, showroom ở xã Vĩnh Lương (Bắc Nha Trang), mở cửa 07:30–21:00 hằng ngày. Hotline: 0833.41.6868 ạ.",
        policy_ids=["POL_HOUR_01"],
        image_mode="policies",
    )


def _r_airplane(n: str, raw: str, catalog: CatalogStore) -> CuratedAnswer | None:
    if not _has(n, "may bay", "xach tay", "ky gui", "hanh ly"):
        return None
    if _has(n, "nuoc ngoai", "hai quan", "my", "uc", "han quoc", "nhat", "xuat canh", "quoc te", "chau au"):
        return None  # bay quốc tế: dùng câu trả lời chính sách POL_EDGE_FLIGHT có sẵn
    flight = next((p for p in catalog.policies if p.get("policy_id") == "POL_EDGE_FLIGHT"), None)
    if flight is not None and str(flight.get("priority_tier", "")).strip() == "1":
        return None  # quản trị đã đưa chính sách này lên trả lời nhanh cấp 1: tôn trọng cấu hình
    return CuratedAnswer(
        "airplane",
        "Dạ, mang lên máy bay nội địa thì rong nho xách tay hoặc ký gửi đều được. Hũ yến thủy tinh nên đóng thùng ký gửi, shop bọc chống sốc miễn phí ạ.",
        image_mode="none",
    )


def _r_price_objection(n: str, raw: str, catalog: CatalogStore, promotions: list[dict[str, Any]] | None = None) -> CuratedAnswer | None:
    if not (_has(n, "gia", "dat") and _has(n, "cao hon", "dat hon", "ngoai cho", "re hon", "mac hon", "sao dat", "sao mac")):
        return None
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
    if _has(n, "che", "thach", "baby joy", "dong trung", "tre em", "khong duong"):
        return None
    groups = [
        ("Yến hũ 70ml", _is_yen_70ml),
        ("Hộp quà yến 6 hũ", _is_yen_giftbox6),
        ("Rong nho tách nước", _is_rong_nho_tach_nuoc),
        ("Yến lốc/khay", lambda p: p["product_code"].startswith(("KN-", "DT-")) and normalize_vn(p["unit"]).startswith(("loc ", "khay "))),
        ("Chè tổ yến", lambda p: p["product_code"] in ("CYRN", "CYNV", "CYH2", "CYH4", "HCYTT")),
        ("Yến tươi", lambda p: p["product_code"] == "DT-YT800"),
        ("Thạch rong nho", lambda p: p["product_code"].startswith("TTRN") or p["product_code"] == "TM4V"),
    ]
    lines = []
    for label, pred in groups:
        r = _range(catalog, pred)
        if r:
            lo, hi = r
            lines.append(f"- {label}: {fmt_vnd(lo)}" + (f" đến {fmt_vnd(hi)}" if hi != lo else ""))
    if not lines:
        return None
    reply = "Dạ, giá niêm yết ạ:\n" + "\n".join(lines) + "\nAnh/chị muốn xem nhóm nào ạ?"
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
    if parse_budget(raw) != (None, None) or _has(n, "kieng duong", "kieng ngot", "khong duong", "tieu duong", "an chay"):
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
    if _has(n, "kieng duong", "kieng ngot", "khong duong", "tieu duong", "qua", "bieu", "tang") or parse_budget(raw) != (None, None):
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


# Thứ tự quan trọng: luật an toàn/y tế và luật cụ thể trước, luật chung (ngân sách, bảng giá) sau.
_RULES: list[Callable[..., CuratedAnswer | None]] = [
    _r_unrelated,
    _r_fever,
    _r_pregnant,
    _r_pregnant_products,
    _r_baby_age,
    _r_bulk_vat,
    _r_bulk_ask,
    _r_fractional,
    _r_out_of_stock,
    _r_competitor,
    _r_raw_nest,
    _r_calories,
    _r_compare_brands,
    _r_dong_trung,
    _r_che_yen,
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
    _r_rong_nho_specs,
    _r_price_list,
]


# Luật dễ "cướp" câu hỏi nối tiếp: chỉ dùng khi phiên chưa có sản phẩm đang xem
_CONTEXT_SENSITIVE_RULES = frozenset({"_r_elder_sugar_free", "_r_budget", "_r_rong_nho_specs", "_r_baby_age"})


def match_curated_answer(
    message: str,
    catalog: CatalogStore,
    promotions: list[dict[str, Any]] | None = None,
    has_active_products: bool = False,
) -> CuratedAnswer | None:
    if not message or "[TEST_" in message:
        return None
    n = f" {normalize_vn(message)} "
    if len(n.strip()) < 4:
        return None
    has_explicit_code = bool(catalog.extract_explicit_codes(message))
    for rule in _RULES:
        if has_explicit_code and rule is not _r_out_of_stock:
            continue  # khách nêu đúng mã sản phẩm: để luồng chi tiết sản phẩm / đặt hàng xử lý
        if has_active_products and rule.__name__ in _CONTEXT_SENSITIVE_RULES:
            continue  # câu nối tiếp trong phiên đang tư vấn: giữ mạch sản phẩm cũ
        if rule is _r_price_objection:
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
        return build_product_gallery_items(prods[0], max_images=2)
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
    if any(f" {k} " in asked for k in ("con hang", "het hang", "con khong", "con ko", "con k", "co san hang", "co san khong", "con san", "ton kho")):
        return text
    out = text
    for pat, rep in _CON_HANG_RE:
        out = pat.sub(rep, out)
    return out
