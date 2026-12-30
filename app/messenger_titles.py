"""Tên nút trên Messenger: Facebook chỉ hiện tối đa 20 ký tự nên mỗi nút cần tên ngắn riêng.

Nút có sẵn tên ngắn thì dùng tên ngắn. Nút theo tên sản phẩm dài thì ghi đủ tên trong tin nhắn,
đánh số 1, 2, 3 và nút chỉ ghi "Chọn số 1". Giao diện web giữ nguyên tên dài.
"""

from __future__ import annotations

import re

MAX_TITLE = 20

SHORT_TITLES: dict[str, str] = {
    "📷 Tải ảnh nắp / hạn sử dụng": "📷 Gửi ảnh hạn dùng",
    "Cung cấp SĐT hoặc Mã đơn hàng": "Gửi SĐT / mã đơn",
    "📷 Gửi thêm ảnh sản phẩm": "📷 Gửi thêm ảnh",
    "📝 Thêm ghi chú giờ giao hàng": "📝 Ghi chú giờ giao",
    "💳 Đổi sang chuyển khoản": "💳 Đổi chuyển khoản",
    "🛍️ Xem & đặt thêm sản phẩm khác": "🛍️ Đặt thêm món",
    "Đồng ý chuyển nhân viên hỗ trợ": "Gặp nhân viên",
    "Nhờ nhân viên hỗ trợ đơn hàng": "Nhờ nhân viên",
    "Gặp nhân viên tư vấn thêm": "Gặp nhân viên",
    "👩‍💼 Gặp nhân viên ngay": "👩‍💼 Gặp nhân viên",
    "Tìm hiểu Yến chưng đường phèn": "Yến đường phèn",
    "Yến ít ngọt cho người lớn tuổi": "Yến ít ngọt",
    "Yến ít ngọt cho ông bà, người lớn tuổi": "Yến ít ngọt ông bà",
    "Yến dinh dưỡng và Sữa yến cho bé": "Yến cho bé",
    "Xem dòng ít ngọt / không đường": "Yến không đường",
    "Điền nhanh Họ tên, SĐT và Địa chỉ": "Gửi tên, SĐT, đ/chỉ",
    "Xem thêm sản phẩm khác": "Xem sản phẩm khác",
    "Thêm sản phẩm khác vào đơn": "Thêm món vào đơn",
    "Xem thời gian giao hàng": "Thời gian giao hàng",
    "Xem sản phẩm dưới 50.000đ": "Món dưới 50.000đ",
    "Xem Hộp quà dưới 300.000đ": "Quà dưới 300.000đ",
    "Khách sạn / Resort tại Nha Trang": "Khách sạn Nha Trang",
    "Giao về TP. Hồ Chí Minh": "Giao về TP.HCM",
    "Nhập địa chỉ tỉnh / thành khác": "Tỉnh / thành khác",
    "Có, ông bà kiêng ngọt / ít ngọt": "Có, cần kiêng ngọt",
    "Ông bà kiêng ngọt / ít ngọt": "Ông bà kiêng ngọt",
    "Ông bà không cần kiêng ngọt": "Không cần kiêng ngọt",
    "Dùng được vị đường phèn thanh nhẹ": "Dùng được đường phèn",
    "Chọn Hộp quà lịch sự biếu ông bà": "Hộp quà biếu ông bà",
    "Xem dòng Yến Đông trùng bồi bổ": "Yến đông trùng",
    "Chính sách giao hàng và đồng kiểm": "Giao hàng, đồng kiểm",
    "Bé 1–3 tuổi · Hỗ trợ ăn ngon miệng": "Bé 1–3 tuổi: ăn ngon",
    "Bé trên 3 tuổi · Bổ sung Canxi": "Bé >3 tuổi: Canxi",
    "Xem dòng Sữa yến trẻ em": "Sữa yến trẻ em",
    "Xem thêm dạng Túi lưới tiết kiệm": "Xem thạch túi lưới",
    "Xem bảng giá Siêu thị DT": "Xem bảng giá",
    "Tư vấn Hộp quà biếu sức khỏe": "Tư vấn hộp quà biếu",
    "Mua Hộp quà đi biếu tặng": "Mua hộp quà biếu",
    "Cách ngâm rong nho giòn không tanh": "Cách ngâm rong nho",
    "Rong nho tách nước Okinawa": "Rong nho Okinawa",
    "Để lại SĐT chờ hàng về": "Để lại SĐT",
    "Biếu ông bà, cha mẹ (cần ít ngọt)": "Biếu ông bà, cha mẹ",
    "Cho ông bà, cha mẹ lớn tuổi": "Cho ông bà, cha mẹ",
    "Đi thăm người mới ốm dậy": "Thăm người ốm dậy",
    "Biếu sếp / đối tác VIP": "Biếu sếp, đối tác",
    "Cả gia đình dùng hằng ngày": "Cả nhà dùng mỗi ngày",
    "Xem thêm yến cho ông bà": "Yến cho ông bà",
    "Đặt 1 Hộp quà Yến không đường 6 hũ (290k)": "1 hộp không đường",
    "Đặt 2 Hộp quà Yến không đường (580k)": "2 hộp không đường",
    "Đặt 1 Hộp quà DTNest không đường (290k)": "1 hộp không đường",
    "Đặt 6 Hũ lẻ Yến không đường (270k)": "6 hũ không đường",
    "Đặt 10 Hũ lẻ Yến không đường (450k)": "10 hũ không đường",
    "Đặt 1 Hộp quà Yến trẻ em (6 hũ)": "1 hộp yến trẻ em",
    "Đặt 1 Hộp quà Yến Đông trùng 35% (380k)": "1 hộp đông trùng",
    "Đặt 1 Lốc 6 hũ Yến Đông trùng (360k)": "1 lốc đông trùng",
    "Đặt 1 Hộp quà Yến đường phèn (290k)": "1 hộp đường phèn",
    "Đặt 1 Hộp quà KhaNest 6 hũ (240k)": "1 hộp quà KhaNest",
    "Đặt 2 Hũ lẻ KhaNest (37k/hũ)": "2 hũ lẻ KhaNest",
    "Đặt 2 Hũ lẻ DTNest (45k/hũ)": "2 hũ lẻ DTNest",
    "Đặt 2 Chén lẻ Chè Yến Rong nho": "2 chén chè rong nho",
    "Đặt 2 Chén lẻ Chè Yến Ngũ vị": "2 chén chè ngũ vị",
    "Đặt Hộp quà 2 chén (250k)": "1 hộp chè 2 chén",
    "Đặt Hộp quà 4 chén (480k)": "1 hộp chè 4 chén",
    "Đặt 1 Hộp 15 cây thạch thanh (70k)": "1 hộp thạch 15 cây",
    "Đặt 1 Hộp 15 cây thạch thanh (77k)": "1 hộp thạch 15 cây",
    "Đặt 2 Hộp Thạch thanh 3 vị 15 cây": "2 hộp thạch 15 cây",
    "Đặt 1 Hộp 12 gói thạch mềm 4 vị (216k)": "1 hộp thạch mềm",
    "Đặt 1 Hộp 12 gói thạch mềm 4 vị (238k)": "1 hộp thạch mềm",
    "Đặt 1 Hộp Thạch mềm 4 vị (216k)": "1 hộp thạch mềm",
    "Đặt 1 Hộp Thạch mềm 4 vị (238k)": "1 hộp thạch mềm",
    "Đặt 2 Túi lưới 500g tiết kiệm": "2 túi lưới 500g",
    "Đặt 2 Gói zip 100g ăn tại nhà": "2 gói zip 100g",
    "Đặt 2 Hộp 100g chia 5 gói nhỏ": "2 hộp 100g (5 gói)",
    "Đặt 1 Hộp lớn 240g làm quà (190k)": "1 hộp lớn 240g",
    "✅ Đúng thông tin của mình": "✅ Đúng thông tin",
    "✏️ Đổi địa chỉ nhận hàng": "✏️ Đổi địa chỉ",
    "🔄 Không phải thông tin của mình": "🔄 Không phải tôi",
    "↩️ Hoàn tác lại như cũ": "↩️ Hoàn tác",
    "Kiểm tra lại thông tin đơn": "Kiểm tra lại đơn",
    "Giữ nguyên không sửa nữa": "Giữ nguyên",
    "✅ Xác nhận đổi địa chỉ": "✅ Đổi địa chỉ",
    "✅ Xác nhận cập nhật đơn": "✅ Cập nhật đơn",
}


_BUY_RE = re.compile(r"^Đặt (\d+) (.+)$")
_UNIT_RE = re.compile(r"\b(hộp|hũ|lốc|khay|gói|túi|chén|thố|set|thùng)\b", re.IGNORECASE)


def _buy_this(label: str, reply: str) -> str:
    """Tin chỉ nói về một món: "Đặt 2 hộp này" là đủ rõ, không cần danh sách đánh số."""
    found = _BUY_RE.match(label)
    if not found or sum(1 for line in reply.splitlines() if re.match(r"\s*[-•]", line) and re.search(r"\d{3}đ", line)) > 1:
        return ""
    unit = _UNIT_RE.search(found[2])
    return f"Đặt {found[1]} {unit[1].lower() if unit else 'phần'} này"


def fit_titles(buttons: list[dict[str, str]], reply: str = "") -> tuple[list[dict[str, str]], str]:
    """Trả về các nút đã đủ ngắn và đoạn danh sách đánh số cần ghi thêm vào tin nhắn (nếu có)."""
    out: list[dict[str, str]] = []
    listed: list[str] = []
    used: set[str] = set()
    for button in buttons:
        label = str(button.get("title") or "").strip()
        title = label if len(label) <= MAX_TITLE else SHORT_TITLES.get(label) or _buy_this(label, reply)
        if not title or title in used:
            if len(label) <= MAX_TITLE:
                continue  # hai nút trùng tên ngắn sẵn có: giữ một
            listed.append(label)
            title = f"Chọn số {len(listed)}"
        used.add(title)
        out.append({**button, "title": title})
    text = "\n".join(f"{i}. {label}" for i, label in enumerate(listed, 1))
    return out, text
