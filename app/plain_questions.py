"""Lưới cuối cho câu hỏi rõ ý mà các lớp trước trả lạc (đưa danh sách hàng, chỉ báo giá, "ngoài chuyên môn").

Chỉ dùng dữ kiện trong Products.csv, Promotions.csv và Policies_FAQ.csv; thiếu dữ liệu thì trả câu chuẩn xin kiểm tra lại.
"""
from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import CatalogStore, extract_shipping_location_info, normalize_vn
from app.curated_answers import fmt_vnd
from app.promotions_engine import evaluate_cart_promotions, filter_live_promotions

MISS = "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"
ADDRESS = "Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa"
EASY_EAT = "Dạ các dòng yến bên em đều dễ ăn như nhau ạ. Anh/chị thích ngọt thanh thì chọn đường phèn, kiêng ngọt thì chọn không đường nhé."
TRANSFER = "Công ty Cổ phần DT Food, STK 56766666678, Vietcombank CN Khánh Hòa"
KEEP = "Dạ vâng ạ, em giữ đơn nháp cho mình, cần gì anh/chị cứ nhắn em nhé."
BYE = "Dạ cảm ơn anh/chị ạ! Anh/chị cứ xem thoải mái, khi nào cần hỗ trợ thêm cứ nhắn em nhé."

_WEAK_RE = re.compile(
    r"không có bán rồi|ngoài chuyên môn|chưa hiểu rõ ý|em gợi ý các mẫu phù hợp|kiểm tra lại với (?:bộ phận|nhà máy)|quy cách (?:niêm yết|mình chọn)"
    r"|^Dạ(?:,)?(?: có)? ?[^\n.]{5,90} giá \d|^Dạ,? có:|^Dạ bên em có:|bên em có sẵn|hợp yến hũ 70ml|yến hũ 70ml:|hình ảnh mẫu|^Dạ em chào|nhắn em, em giải quyết"
    r"|hình thức thanh toán|đúng ý mình|giao nhanh 2|chính sách giao hàng|hỗ trợ 24/7|chưa có loại|loại (?:hộp|hũ|túi|gói|lốc|khay)[^\n]* có:|hết lựa chọn|mã vạch|nơi nhận|loại giá thấp nhất|chưa có thông tin|không cần chuyển khoản trước|tạm hết hàng ạ\. Hiện có"
)
_NOT_NOW_RE = re.compile(
    r"\bchua (?:dat|mua|lay|chot|can|len don)\b|\bkhong (?:mua|dat|lay) (?:nua|dau|truoc)\b|\bcho (?:\w+ ){1,4}khong lay$|\bde sau\b|\bde (?:minh|em|toi|anh|chi) (?:xem|suy nghi|tinh|hoi|ban|can nhac)\b"
    r"|\b(?:chi hoi|hoi de tinh|hoi cho biet|hoi thoi|tu (?:ghe|lien he|qua)|khoi tao|dung len don|khong dat truoc|doc them nhan)\b|\bban (?:voi|lai voi) (?:gia dinh|nha)\b|\bdung len don\b"
)
_DONE_RE = re.compile(r"(?:(?:ok|oke|da|vang|vay|the|duoc roi|cam on|thoi|du roi|minh|em|toi|shop|nha|nhe|a|chua|khoi) ?)+")


def is_weak(reply: str) -> bool:
    return bool(_WEAK_RE.search(reply))


def _single(code: str, catalog: CatalogStore) -> dict[str, Any] | None:
    """Hũ lẻ cùng dòng với lốc, khay, hộp quà."""
    return catalog.get_by_code(re.sub(r"(?:HQ|L6|C4|C)$", "", code)) if code.startswith(("KN-Y", "DT-Y", "DT-S")) else None


def not_now(message: str, n: str, has_items: bool) -> str | None:
    """Khách chỉ hỏi, chưa mua, hoặc đã hỏi đủ: chào gọn, không mời thêm."""
    bye = KEEP if has_items else BYE
    if "?" in message or re.search(r"\d{6,}", message):
        return None
    if re.search(r"\b(?:chao|hi|hello|alo)\b", n) and re.search(r"\b(?:tim hieu|xem|tu van)\b", n):
        return None
    if _NOT_NOW_RE.search(n) and not re.search(r"\b(?:bao nhieu|gia(?! dinh)|may|the nao|khong a)\b", n):
        return bye
    if len(n.split()) <= 8 and _DONE_RE.fullmatch(n) and re.search(r"\b(?:du roi|thoi|chua|khoi|duoc roi)\b", n):
        return bye
    return None


def sure_answer(message: str, n: str, *, about: dict[str, Any] | None, has_items: bool, ticket: bool) -> tuple[str, str] | None:
    """Câu chỉ có một cách hiểu: trả luôn, kể cả khi câu trả lời trước đó không giống câu trả lạc."""
    code = str((about or {}).get("product_code") or "")
    name = str((about or {}).get("product_name") or "")
    if re.search(r"\b(?:chua bao (?:phi|cuoc)|bao (?:phi|cuoc) (?:xong|roi|truoc))\b.*\b(?:khoan|dung|moi) (?:gui|giao)\b", n):
        return "Dạ vâng ạ, bên em báo phí trước, anh/chị đồng ý rồi mới gửi ạ.", "CONSULTING"
    if re.search(r"\bđừng\b.*\bnhà xe\b|\bkhông (?:gửi|đi|qua) nhà xe\b", message.lower()):
        return "Dạ vâng ạ, em giữ giao hàng thường, không gửi nhà xe ạ.", "CONSULTING"
    if ticket and re.search(r"\b(?:cho o day|toi cho|em cho|minh cho|dang cho)\b", n) and len(n.split()) <= 6 and "chờ" in message.lower():
        return "Dạ vâng ạ, em đã chuyển yêu cầu cho nhân viên, anh/chị chờ giúp em nhé.", "CONSULTING"
    if not has_items and "?" in message and re.search(r"\bgui (?:\w+ ){0,2}(?:hop|mon|hang|cai) nao (?:khong|ko)\b|\bcon (?:hop|mon|don) nao (?:khong|ko)\b", n):
        return "Dạ không ạ, đơn đang trống nên bên em không gửi món nào.", "CONSULTING"
    if re.search(r"\bshowroom\b", n) and re.search(r"\bnha may\b", n):
        return f"Dạ nhà máy và showroom cùng ở {ADDRESS} ạ.", "CONSULTING"
    if code.startswith("DT-ST") and re.search(r"\bkhac\b.*\byen chung\b", n):
        return "Dạ sữa yến là thực phẩm bổ sung, ngoài tổ yến còn có bột sữa dinh dưỡng. Bảng thành phần yến chưng trẻ em không ghi sữa ạ.", "CONSULTING"
    if "Yến chưng" in name and re.search(r"\bco phai (?:la )?sua yen\b", n):
        return f"Dạ không ạ, {name} là yến chưng. Sữa yến là dòng riêng, có thêm bột sữa.", "CONSULTING"
    if about and re.search(r"\bgia\b", n) and re.search(r"\bmay hu\b", n) and re.search(r"\b(?:tui|quai)\b", n) and (m := re.search(r"\((\d+) hũ\)", name)):
        return f"Dạ {name.split(' (')[0]} giá {fmt_vnd(int(about['price_vnd']))}, gồm {m[1]} hũ, kèm quai hoặc túi xách ạ.", "CONSULTING"
    if code == "KN-YDP70" and re.search(r"\b(?:mo (?:nap|ra|roi)|khui)\b", n) and re.search(r"\b(?:de|giu|bao quan)\b", n):
        return "Dạ mở nắp rồi thì mình giữ lạnh 4–8°C và dùng trong 24 giờ ạ.", "CONSULTING"
    if re.search(r"\b(?:chi can|chi tim|chi lay) (?:loai )?(?:yen )?(?:kho|tho)\b", n):
        return "Dạ hiện bên em chưa kinh doanh yến thô, yến khô ạ.", "CONSULTING"
    return None


def plain_answer(
    message: str, n: str, catalog: CatalogStore, *, about: dict[str, Any] | None, recent: str, promotions: list[dict[str, Any]],
) -> tuple[str, str] | None:
    """(câu trả lời, trạng thái). n: tin đã chuẩn hóa; recent: vài lượt gần nhất đã bỏ dấu."""

    def has(p: str) -> bool:
        return bool(re.search(rf"\b(?:{p})\b", n))

    ok, missing = "CONSULTING", "CONSULT_MISSING_FIELD"
    name = str((about or {}).get("product_name") or "")
    nname = normalize_vn(name)
    code = str((about or {}).get("product_code") or "")
    jar = (_single(code, catalog) if about else None) or about
    rong = "thach" not in n and ("rong nho tach nuoc" in nname or "rong nho" in n)
    yen = not rong and "thach" not in nname

    # ----- Giờ mở cửa, địa chỉ -----
    if has("dong cua|mo cua|gio lam viec") or has("chu nhat|thu bay|cuoi tuan|ngay le") and (has("ghe|mo|khung|gio") or re.search(r"07.?30", recent)):
        if not has("ngay le"):
            return "Dạ shop mở cửa 07:30–21:00 hằng ngày, kể cả thứ Bảy và Chủ nhật ạ.", ok
    if has("ghe|den|toi|qua") and has("truc tiep|shop|cua hang|showroom|mua") and (m := re.search(r"\bsau (\d{1,2}) ?(?:h|gio|g)\b", n)) and int(m[1]) >= 21:
        return "Dạ shop đóng cửa lúc 21:00, mở lại 07:30 sáng hôm sau ạ.", ok
    if has("showroom|nha may") and has("hay|luon|chi co"):
        return f"Dạ nhà máy và showroom cùng ở {ADDRESS} ạ.", ok
    if has("so cong|cong vao|loi vao|duong vao|dau xe|do xe"):
        return MISS, missing
    if has("ghe|den xem|toi xem|den mua|qua xem|den showroom") and (has("khong (?:dat )?ship|khong giao|tu ghe|truc tiep") or has("showroom|shop|cua hang")) and not has("sau \\d+"):
        return f"Dạ vâng ạ, mình ghé {ADDRESS}, mở cửa 07:30–21:00 hằng ngày nhé.", ok

    # ----- Câu shop chưa có dữ liệu -----
    if has("xet nghiem|di nguyen|nhiem cheo|dat truoc|giu hang|ban giay|dau do|dong dau|co dau|bao gio (?:co|ve)|khi nao (?:co|ve)") and not has("tet"):
        return MISS, missing
    if has("hai quan|thong quan|kiem dich") or has("uc|my|nhat|han|nuoc ngoai") and has("bay|mang|may bay"):
        if has("my|uc"):
            return "Dạ mang lên máy bay đi nước ngoài thì rong nho Okinawa đạt chuẩn FDA dễ mang theo; riêng tổ yến cần kiểm tra quy định kiểm dịch hải quan từng nước (Mỹ, Úc kiểm soát chặt chế phẩm chim yến), em không dám bảo đảm hải quan cho qua ạ.", ok
        return "Dạ mang lên máy bay đi nước ngoài thì tổ yến cần kiểm tra quy định kiểm dịch của nước nhập cảnh ạ, em không dám bảo đảm hải quan cho qua.", ok
    if has("so quyet dinh|quyet dinh so") and "ocop" in recent:
        return "Dạ rong nho tách nước Okinawa đạt OCOP 4 sao theo QĐ 5004/QĐ-UBND ạ.", ok
    if has("doi bong|da bong|tran dau|bong da"):
        return "Dạ em chỉ hỗ trợ tư vấn và đặt mua sản phẩm của Siêu thị DT thôi ạ.", ok
    if (re.search(r"\bmã\b", message.lower()) or has("ma khach moi|ma giam")) and has("khach moi|chuoi|nhan rieng|gui rieng|xin|cho"):
        return "Dạ em không gửi mã qua chat được ạ. Em áp ưu đãi tốt nhất cho mình khi lên đơn nhé.", ok

    if has("chuyen khoan|ck|stk|so tai khoan") and has("gui|cho|xin|thong tin|anh") and not has("noi dung|bien lai|da chuyen|chuyen roi|chuyen xong"):
        return f"Dạ mình chuyển khoản vào {TRANSFER} ạ. Nội dung ghi số điện thoại hoặc mã đơn, chuyển xong gửi ảnh tại đây cho em nha.", ok
    if has("se gui (?:\\w+ ){0,3}(?:anh|hinh|bien lai|bill)|gui (?:\\w+ ){0,3}(?:bien lai|bill) sau"):
        return "Dạ vâng ạ, em giữ đơn cho mình. Chuyển xong anh/chị gửi ảnh tại đây cho em nha.", ok

    if re.search(r"\bp500000\b|\b500k\b|\b500 000\b", n) and has("giam|uu dai"):
        return "Dạ đơn từ 500.000đ được giảm 30.000đ ạ.", ok
    if has("calo|kcal") and "thach" in n and re.search(r"\brong nho\b", re.sub(r"\bthach (?:thanh )?rong nho\b", " ", n)):
        return "Dạ, 100g rong nho tách nước khoảng 40–45 kcal, hợp ăn chay và Eat Clean ạ. Thạch rong nho dùng được cho người ăn chay, nhưng bảng sản phẩm chưa ghi calo cụ thể của thạch ạ.", ok
    if not rong and has("calo|kcal"):
        text = "Dạ hiện bên em chưa có thông tin calo của sản phẩm này"
        # Để nhánh nhiều ý giữ thông tin của vế thành phần, giá hoặc bảo quản.
        if has(r"(?:va|voi|con) (?:\w+ ){0,4}?(?:thanh phan|gia|bao quan|han su dung)"):
            return f"{text} ạ.", missing
        return f"{text}. {MISS}", missing

    # ----- Đổi trả, hoàn tiền -----
    returning = bool(re.search(r"\b(?:doi tra|hoan tien|doi 1.1|giao nham|giao sai|bi mop|bi be|bi vo|nut|hang loi|doi moi|tra lai)\b", recent)) or has("doi tra|hoan tien|tra hang|tra lai")
    if has("khong loi|khong hong|doi y|khong dung") and has("tra|hoan|tra lai|hoan tien"):
        return "Dạ đổi trả trong 48 giờ áp dụng khi hàng giao sai, thiếu, lỗi bao bì hoặc nứt vỡ ạ. Hàng không lỗi mà muốn trả thì em xin phép kiểm tra lại rồi báo mình nhé.", missing
    if returning:
        if has("loi nao|loi gi|truong hop nao"):
            return "Dạ bên em xử lý khi giao sai mẫu, thiếu số lượng, rách bao bì hoặc nứt vỡ nắp ạ. Mình báo trong 48 giờ và giữ nguyên nhãn, bao bì gốc nhé.", ok
        if has("48 gio|48h") and has("ap dung|truong hop"):
            return "Dạ 48 giờ áp dụng cho hàng giao sai, thiếu, lỗi bao bì hoặc nứt vỡ ạ. Hàng không lỗi thì em cần kiểm tra lại rồi báo mình.", ok
        if has("con kip|kip khong"):
            return "Dạ mình báo trong 48 giờ kể từ lúc nhận hàng là kịp ạ. Giữ nguyên nhãn và bao bì giúp em nhé.", ok
        if has("tien") and has("ngay|bao lau|khi nao|bao gio"):
            return "Dạ tiền hoàn được chuyển khoản trong 07 ngày làm việc kể từ lúc nhận yêu cầu ạ.", ok
        if has("hoan|tra") and has("qua dau|bang gi|cach nao|the nao|tien mat"):
            return "Dạ bên em hoàn tiền qua chuyển khoản ạ, trong 07 ngày làm việc kể từ lúc nhận yêu cầu.", ok
        if has("gui|tra") and has("bao lau|may ngay|han"):
            return "Dạ mình gửi trả trong 14 ngày kể từ lúc nhận hàng, trực tiếp hoặc qua bưu điện ạ.", ok
        if has("gui (?:anh|hinh)|(?:anh|hinh) (?:chup )?(?:o|tai|ngay)"):
            return "Dạ anh/chị gửi ảnh ngay tại đây giúp em, em chuyển nhân viên kiểm tra ạ.", ok
        if has("yeu cau hoan|muon hoan|chon hoan|can hoan|hoan tien"):
            return "Dạ em ghi nhận mình chọn hoàn tiền ạ. Tiền được chuyển khoản trong 07 ngày làm việc kể từ lúc nhận yêu cầu.", ok
    if has("don (?:da dat|cu|hom truoc|truoc)") and has("khong nho|quen|mat") and has("ma"):
        return "Dạ anh/chị cho em số điện thoại đặt hàng, em nhờ nhân viên tra đơn giúp mình ạ.", ok

    # ----- Giao hàng -----
    place = extract_shipping_location_info(message)
    if not place:
        from app.curated_answers import _policy_place
        kind, where = _policy_place(message, n)
        place = {"zone": "provincial", "label": where} if kind == "city" and where else None
    if place and has("may ngay|bao lau|khi nao|cuoc|phi|ship|gui|giao") and not has("nha xe|how much|price|cost|gia|bao nhieu tien"):
        label = str(place.get("label") or "").strip()
        if place.get("zone") != "provincial":
            return "Dạ nội thành Nha Trang giao trong 2–4 giờ ạ. Đơn từ 300.000đ được miễn phí trong bán kính 5km.", ok
        return f"Dạ được ạ, giao {('về ' + label) if label else 'đi tỉnh'} khoảng 2–4 ngày làm việc. Phí ship tính theo đơn vị vận chuyển, bên em báo trước khi gửi.", ok
    if has("noi thanh") and not has("ngoai"):
        return "Dạ nội thành Nha Trang giao trong 2–4 giờ ạ. Đơn từ 300.000đ được miễn phí trong bán kính 5km.", ok
    if about and has("mien phi|freeship|free ship|mien ship"):
        price = int(about["price_vnd"])
        qty = int(m[1]) if (m := re.search(r"\b(\d{1,2}) (?:hop|hu|loc|khay|goi|tui|cai|chen)\b", n)) else 1
        total = price * qty
        if total >= 300_000:
            return f"Dạ {fmt_vnd(total)} là đủ mốc 300.000đ ạ, miễn phí giao nội thành Nha Trang trong bán kính 5km.", ok
        return f"Dạ {fmt_vnd(total)} chưa đủ mốc 300.000đ để miễn phí giao nội thành Nha Trang ạ.", ok

    # ----- Câu hỏi về đúng món đang nói -----
    kid = re.search(r"\b(\d{1,2}) tuoi\b", n) or re.search(r"\b(\d{1,2}) tuoi\b", recent)
    if kid and int(kid[1]) <= 12 and re.search(r"\b(?:be|con|chau|tre em)\b", recent + " " + n) and has("(?:an|uong|dung) (?:bao nhieu|may)"):
        return f"Dạ bé {kid[1]} tuổi dùng {'nửa hũ đến 1 hũ 70ml mỗi ngày, vào bữa phụ sáng hoặc xế chiều' if int(kid[1]) <= 3 else '1–2 hũ 70ml mỗi ngày'} ạ.", ok
    if yen and has("de (?:an|uong|dung)") and has("hon|bang|nhat|nhu nhau|loai nao|cai nao"):
        return EASY_EAT, ok
    if has("khay") and has("may hu|bao nhieu hu") and not has("sua yen|duong phen|ngay|tuan|tuoi"):
        k_milk = catalog.get_by_code("DT-STK70C4")
        k_kid = catalog.get_by_code("DT-YK70C")
        k_dp = catalog.get_by_code("DT-YDP70C")
        tail_ctx = f"{nname} {recent[-260:]}"
        is_kid_ctx = bool(re.search(r"\b(?:tre em|cho be|sua yen|be nha)\b", tail_ctx)) and "duong phen" not in tail_ctx
        if is_kid_ctx and k_milk and k_kid:
            return (
                f"Dạ dòng cho bé có 2 loại khay ạ: {k_milk['product_name']} gồm 4 hũ ({fmt_vnd(int(k_milk['price_vnd']))}), "
                f"còn {k_kid['product_name']} gồm 6 hũ ({fmt_vnd(int(k_kid['price_vnd']))}) ạ.",
                ok,
            )
        if k_milk and k_kid and k_dp:
            return (
                f"Dạ khay màng co yến chưng gồm 6 hũ (đường phèn {fmt_vnd(int(k_dp['price_vnd']))}, trẻ em {fmt_vnd(int(k_kid['price_vnd']))}), "
                f"riêng khay sữa yến trẻ em gồm 4 hũ ({fmt_vnd(int(k_milk['price_vnd']))}) ạ.",
                ok,
            )
    if not about:
        return None
    asking = "?" in message or bool(re.search(r"\b(?:khong|ko|k|chu|nhi|sao|bao lau|may (?:thang|ngay|tieng|gio)|duoc khong|the nao|duoc chu|duoc ko)(?: (?:em|shop|a|nhe|nha|vay|ha|nhi|chi|anh|ban))*\s*$", n))
    # ----- Đồng kiểm (POL_TOP_INSPECT), đóng gói chống sốc (POL_CTX_GIFT_PACKING) -----
    if asking and has("dong kiem|mo (?:kien|thung|hop|hang) (?:\\w+ ){0,3}?(?:kiem|coi|xem)|(?:kiem|coi|xem) (?:hang )?(?:truoc|roi) (?:moi )?(?:tra|thanh toan)|mo (?:kien|thung|hop|hang) (?:\\w+ ){0,2}?(?:roi )?moi tra"):
        jar_note = "" if rong else ", hũ yến nguyên nắp chân không"
        return f"Dạ được ạ. Trước khi nhận hàng và trả tiền COD, mình mở kiện đồng kiểm cùng shipper: đúng mẫu mã, đủ số lượng{jar_note} ạ.", ok
    if asking and has("chong soc|boc (?:hop|thung|chong|ky|can than|lai)|dong thung|khoi (?:mop|vo|be|bep)"):
        return "Dạ có ạ, khi gửi đi bên em bọc chống sốc và đóng thùng bảo vệ. Mình được mở kiện đồng kiểm cùng shipper trước khi thanh toán ạ.", ok
    # ----- Hũ yến chưa mở: hạn dùng, để ngoài (POL_TOP_SHELFLIFE) -----
    if asking and not rong and ("yen" in nname or has("hu|yen")) and "thach" not in n and has("chua mo|chua khui|chua boc|con nguyen") and has(
        "de ngoai|bo ngoai|de (?:duoc|dc) (?:bao lau|may)|giu duoc|bao quan|date|han dung|han su dung|hsd|bao lau|may thang|tu lanh"
    ) and not has("ngan da|tu dong|da mo|mo roi|mo nap"):
        return "Dạ hũ yến chưa mở dùng được 12 đến 24 tháng ở nơi khô thoáng, không cần để tủ lạnh ạ. Ngày cụ thể in trên nắp hoặc bao bì.", ok
    if rong:
        if has("calo|kcal|nang luong"):
            return "Dạ 100g rong nho tách nước khoảng 40–45 kcal ạ.", ok
        if has("ngam") and has("qua dem|sang mai|de toi|de chieu|de lau|tu lanh|ngan mat"):
            return "Dạ không nên ngâm rong nho để qua đêm ạ. Anh/chị chỉ ngâm nước sạch 3–5 phút và dùng trong vòng 30 phút, chấm tới đâu ăn tới đó để giữ độ giòn nhé.", ok
        if has("ngam (?:xong|roi|san)|da ngam") and has("de|den|bao lau|chieu|toi"):
            return "Dạ rong ngâm xong anh/chị dùng trong vòng 30 phút, chấm tới đâu ăn tới đó để không bị xẹp ạ.", ok
        if has("gion"):
            return "Dạ ngâm nước sạch 3–5 phút cho nở, rồi ngâm nước đá lạnh 2 phút cho giòn, vớt ra để ráo ạ.", ok
        if has("ngam|ngma"):
            return "Dạ ngâm nước sạch 3–5 phút cho nở, rồi nước đá lạnh 2 phút cho giòn ạ.", ok
        if has("ngan da|tu dong|dong da"):
            return "Dạ gói chưa mở để nơi thoáng mát 6 tháng hoặc ngăn mát 12 tháng ạ. Còn ngăn đá thì em xin phép kiểm tra lại rồi báo mình nhé.", missing
        if has("ngan mat|bao quan|de (?:duoc|dc|dx) bao lau|cat|de ngoai|bo ngoai") or has("chua mo|chua boc") and has("bao lau|may thang|date|han"):
            return "Dạ để ngăn mát được 12 tháng, nơi thoáng mát được 6 tháng ạ. Mở rồi thì khóa kín miệng túi.", ok
    if has("calo|kcal|may gam|bao nhieu (?:gam|g|gram|mg)") and not has("to nhat|lon nhat|dung tich lon nhat"):
        return MISS, missing
    if about and not about.get("in_stock") and has("co hang|con hang|het hang|co san|con ban") and not has("ngay|bao gio|khi nao|giao|ship|kho"):
        # Món đang xem đã hết hàng: nói rõ thay vì câu thiếu dữ liệu (món đang bán để luồng cũ trả lời)
        return f"Dạ {name} đang tạm hết hàng ạ.", ok
    if code == "DT-YT800" and has("may nguoi|may phan|bao nhieu (?:phan|nguoi|lan)|chia"):
        return f"Dạ mỗi lần dùng 70–100g, một thố 800g ({fmt_vnd(int(about['price_vnd']))}) được khoảng 8–11 phần ạ.", ok
    if has("ml|mi li|dung tich") and "70ml" in str((jar or {}).get("product_name") or ""):
        return "Dạ mỗi hũ 70ml ạ.", ok
    if has("nguyen ban") and "duong phen" in nname:
        return (f"Dạ đúng ạ, {name} là dòng nguyên bản." if "tu vi" not in nname else f"Dạ {name} là dòng tứ vị ạ, không phải nguyên bản."), ok
    if yen and has("thang") and has("chua ro|khong ro|chua biet") and re.search(r"\bbau\b", recent):
        return "Dạ bầu từ tháng thứ 4 mới nên dùng, 3 tháng đầu thì chưa nên tự dùng ạ. Mình hỏi bác sĩ sản khoa trước giúp em nhé.", ok
    if has("may hu|bao nhieu hu") and not has("ngay|tuan|tuoi") and (m := re.search(r"\((\d+) hũ\)", name)):
        asks_hsd = has("han (?:su )?dung|han dung|hsd|date|de (?:duoc|dc) bao lau|han bao lau")
        asks_bag_here = bool(re.search(r"(?<!\d )\b(?:tui(?!\s*tien\b)|quai|xach)\b", n)) and bool(re.search(r"hop (?:qua|che|[246]\b)", nname))
        bag_tail = ", kèm quai hoặc túi xách đi biếu lịch sự" if asks_bag_here else ""
        if asks_hsd and yen and code != "DT-YT800":
            open_h = "24 giờ" if code.startswith("KN-") else "24–48 giờ"
            return (
                f"Dạ {name} gồm {m[1]} hũ, giá {fmt_vnd(int(about['price_vnd']))}{bag_tail} ạ. "
                f"Hạn sử dụng 12–24 tháng kể từ ngày sản xuất (in trên nắp/thân hũ); mở nắp thì giữ lạnh 4–8°C và dùng hết trong {open_h} ạ.",
                ok,
            )
        return f"Dạ {name.split(' (')[0]} gồm {m[1]} hũ, giá {fmt_vnd(int(about['price_vnd']))}{bag_tail} ạ.", ok
    parts: list[str] = []
    asks_carry_bag = bool(re.search(r"(?<!\d )\b(?:tui(?!\s*tien\b)|quai|xach)\b", n))
    is_brand_compare = bool("khanest" in n and "dtnest" in n) or has("phan van|sang hon|dep hon|nen chon|so sanh")
    if has("gia|bao nhieu tien|nhieu tien") and (has("may hu|to yen") or asks_carry_bag) and not is_brand_compare:
        parts.append(f"giá {fmt_vnd(int(about['price_vnd']))}" + (f", gồm {m[1]} hũ" if (m := re.search(r"\((\d+) hũ\)", name)) else ""))
    if asks_carry_bag and not is_brand_compare and re.search(r"hop (?:qua|che|[246]\b)", nname):
        parts.append("kèm quai hoặc túi xách nên đem biếu được luôn")
    if parts:
        return f"Dạ {name} {', '.join(parts)} ạ.", ok
    if has("phan tram|ti le|ty le|ham luong|to yen bao nhieu|bao nhieu to yen|bao nhieu yen") and not has("giam|uu dai|khuyen mai"):
        if share := re.search(
            r"tổ yến[^,;.()]{0,35}?\((\d+)\s*%\)|(\d+)\s*%\s*(?:sợi\s+)?tổ yến",
            str(about.get("ingredients") or ""),
            re.IGNORECASE,
        ):
            return f"Dạ {name} có {share[1] or share[2]}% tổ yến ạ.", ok
        return MISS, missing
    if has("mo (?:nap|ra|hu|roi)|da mo|khui") and has("de|giu|bao quan|thi sao|bao lau|khong het"):
        return f"Dạ mở rồi thì mình giữ lạnh 4–8°C và dùng hết trong {'24 giờ' if code.startswith('KN-') else '24–48 giờ'} ạ." if yen and "che yen" not in nname else f"Dạ {str(about.get('storage_guide') or MISS).strip().rstrip('.')} ạ.", ok
    if has("bao quan|giu sao|de phong|ngoai ban|nhiet do phong|cat o dau|de (?:o )?dau"):
        src_p = jar or about
        store_txt = str(src_p.get("storage_guide") or "").strip().rstrip(".")
        use_txt = str(src_p.get("usage_guide") or "").strip().rstrip(".")
        if has("cach uong|cach dung|uong ngon|dung ngon") and use_txt:
            tail_s = f"; {store_txt[0].lower() + store_txt[1:]}" if store_txt else "; bảo quản nơi khô thoáng, tránh ánh nắng trực tiếp" if "baby joy" in nname else ""
            return f"Dạ {use_txt[0].lower() + use_txt[1:]}{tail_s} ạ.", ok
        if store_txt:
            return f"Dạ {store_txt.replace('Bảo quản', 'bảo quản', 1)} ạ.", ok
        if use_txt:
            return f"Dạ {use_txt[0].lower() + use_txt[1:]} ạ. Phần bảo quản chi tiết em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ.", ok
        return MISS, missing
    if has("nhat long|so che|nau lai|phai nau"):
        return f"Dạ không cần ạ, {name} dùng được ngay.", ok
    if has("qua tang|tang gi|goi tang|tang kem|duoc tang|duoc \\d+ goi") and rong:
        if re.search(r"\b(?:[2-9]|\d\d) (?:goi|phan|qua)(?: qua)? tang\b", n):
            return "Dạ từ 4 gói hoặc hộp rong nho tách nước được tặng 1 gói zip 100g ạ. Mua nhiều có được tặng thêm không thì em xin phép kiểm tra lại rồi báo mình nhé.", missing
        return "Dạ mua từ 4 gói hoặc hộp rong nho tách nước được tặng 1 gói zip 100g ạ.", ok
    live = [p for p in filter_live_promotions(promotions) if not p.get("voucher_code")]
    if has("sau (?:uu dai|giam|khuyen mai)|con (?:lai )?bao nhieu") and has("uu dai|giam|khuyen mai|hop|hu"):
        ev = evaluate_cart_promotions([{"product_code": code, "product_name": name, "qty": 1, "unit_price_vnd": int(about["price_vnd"]), "line_total_vnd": int(about["price_vnd"])}], catalog, promotions)
        if ev["discount_vnd"]:
            return f"Dạ {name} giảm {fmt_vnd(ev['discount_vnd'])}, còn {fmt_vnd(ev['subtotal_after_discount_vnd'])} (chưa gồm phí giao) ạ.", ok
    if has("khuyen mai|uu dai|giam gi|giam gia|giam combo|giam khong|co giam"):
        own = [p for p in live if p["scope_type"] != "ALL" and code in p["target_codes"]]
        if own:
            need = int(own[0].get("min_qty") or 1)
            text = f"Dạ có ạ: {str(own[0]['public_summary'])[:1].lower() + str(own[0]['public_summary'])[1:].rstrip('.')}."
            return text + (f" Mua 1 thì chưa đủ mức {need} ạ." if need > 1 and re.search(r"\b(?:1|mot) (?:hop|hu|loc|khay|goi|tui)\b", n) else ""), ok
        return f"Dạ {name} hiện chưa có chương trình khuyến mãi riêng ạ. Đơn từ 500.000đ thì được giảm 30.000đ.", ok
    return None


_QTY = {"mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5}
_KIND = {"hu": "hu", "hop": "hop", "loc": "loc", "khay": "khay", "tui": "tui", "goi": "goi", "tho": "tho", "chen": "chen"}


def order_in_focus(message: str, n: str, focus: dict[str, Any] | None, catalog: CatalogStore) -> str | None:
    """"chốt lốc đó một cái", "chốt 1 túi thui": khách đặt món vừa nói tới mà không gọi tên thì viết lại đủ tên món."""
    if not focus or not focus.get("in_stock") or "?" in message or re.search(r"\d{6,}|\bđừng\b", message.lower()):
        return None
    if re.search(r"\b\d{2,3}(?:[.,]000| ?(?:k|nghin|ngan)\b)", normalize_vn(message)) or re.search(r"\bp\d{4,}\b", n):
        return None  # "lấy 3 hũ loại 45k": khách chọn theo giá, để lớp sau so với danh sách vừa báo
    if not re.search(r"\b(?:chot|lay|dat|mua)\b", n) or re.search(
        r"\b(?:khong|ko|chua|cuoi|dau|thu|nua|huy|bo|doi|them|bot|neu|khac|moi|va|voi|bao nhieu|gia bao|yen|thach|rong|che|sua|baby|dtnest|khanest|okinawa|khasea|duong|premium|bieu|tang|thong tin|anh chuyen)\b", n
    ):
        return None
    if re.search(r"\bhu (?:le|don)\b", n):
        focus = _single(str(focus["product_code"]), catalog) or focus
    name = re.sub(r" \([^)]*,[^)]*\)", "", str(focus.get("product_name") or ""))  # "(1 rong nho, 1 ngũ vị)" dễ bị đọc thành món khác
    kinds = [k for k in _KIND if re.search(rf"\b{k}\b", n)]
    nname = normalize_vn(re.sub(r"\([^)]*\)", "", name + " " + str(focus.get("unit") or "")))
    nname = re.sub(r"\b\d+ (?:hu|goi|chen|cay)\b", " ", nname)  # đơn vị "khay 4 hũ" là khay, không phải hũ
    if any(not re.search(rf"\b{k}\b", nname) for k in kinds):
        return None
    pointing = bool(re.search(r"\b(?:do|nay|kia|dang xem|vua xem)\b", n))
    m = re.search(r"\b(\d{1,2}|mot|hai|ba|bon|nam)(?= (?:hu|hop|loc|khay|tui|goi|tho|chen|cai|phan|thoi|thui)\b)", n)
    if re.search(r"\bloai do\b", n) and not m:
        return f"lấy {name}"
    if not m and not (pointing and re.search(r"\bchot\b|\bgia do\b", n)):
        return None
    qty = (_QTY.get(m[1]) or int(m[1])) if m else 1
    return f"đặt {qty} {'hũ ' if name.endswith('70ml') else ''}{name}"
