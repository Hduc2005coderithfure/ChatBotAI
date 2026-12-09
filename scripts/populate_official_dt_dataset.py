"""
Sinh bộ dữ liệu chính thức (Products.csv, Policies_FAQ.csv) và tài liệu danh mục ảnh
từ Bảng giá 10_26.pdf, Quy cách sp.xlsx và 250 tệp ảnh đã chuẩn hóa trong frontend/media/.
"""

from __future__ import annotations

import csv
import json
import shutil
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(r"d:\ChatBotAI_Management")
MEDIA_DIR = BASE_DIR / "frontend" / "media"
SEED_DIR = BASE_DIR / "seed"
RUNTIME_SHEETS_DIR = BASE_DIR / "data" / "sheets"
DOCS_DIR = BASE_DIR / "docs"

manifest = json.loads((MEDIA_DIR / "media_manifest.json").read_text(encoding="utf-8-sig"))
by_slug: dict[str, list[str]] = defaultdict(list)
for item in manifest:
    key = f"{item['group']}/{item['subfolder_slug']}"
    by_slug[key].append(item["url"])


def imgs(key: str, limit: int = 4) -> tuple[str, str]:
    urls = by_slug.get(key, [])[:limit]
    primary = urls[0] if urls else ""
    return primary, "|".join(urls)


# Danh sách 45 SKU chính thức từ Bảng giá 10_26.pdf + Quy cách sp.xlsx + Khasea
# Cột: product_code, barcode, product_name, category, keywords, price_vnd, unit, pack_spec, in_stock, ingredients, published_benefits, usage_guide, storage_guide, media_key_or_thumb
RAW_PRODUCTS = [
    # --- DÒNG KHANEST ---
    (
        "KN-YDP70", "8938548844140", "KhaNest - Yến chưng đường phèn 70ml",
        "Yến chưng KhaNest", "khanest, yen chung duong phen, hu le, duoi 50k, tiet kiem",
        37000, "Hũ 70ml", "90 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, sợi yến Khánh Hòa chưng sẵn, đường phèn thanh mát",
        "Bổ sung dưỡng chất nhẹ nhàng hằng ngày với mức giá tiết kiệm dễ tiếp cận",
        "Lắc nhẹ trước khi uống, dùng trực tiếp 1-2 hũ/ngày, ngon hơn khi ướp lạnh",
        "Bảo quản nơi khô ráo thoáng mát; giữ lạnh 4-8°C và dùng trong 24 giờ sau khi mở nắp",
        "datachinh/khanest_to_yen_chung_duong_phen_hu_le",
    ),
    (
        "KN-YDP70L6", "8938548844157", "KhaNest - Lốc yến chưng đường phèn (6 hũ)",
        "Yến chưng KhaNest", "khanest, loc 6 hu, yen chung duong phen, gia dinh",
        216000, "Lốc 6 hũ", "16 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, sợi yến Khánh Hòa chưng sẵn, đường phèn",
        "Lốc 6 hũ tiện lợi dùng bồi bổ hằng ngày cho cả gia đình",
        "Uống trực tiếp 1-2 hũ/ngày, lắc đều trước khi mở nắp",
        "Bảo quản nơi thoáng mát, tránh ánh nắng trực tiếp",
        "datachinh/khanest_to_yen_chung_duong_phen_loc",
    ),
    (
        "KN-YDP70HQ", "8938548844164", "KhaNest - Hộp quà yến chưng đường phèn (6 hũ)",
        "Yến chưng KhaNest", "khanest, hop qua, qua bieu, duoi 250k, yen duong phen",
        240000, "Hộp quà 6 hũ", "8 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, sợi yến Khánh Hòa chưng sẵn, đường phèn",
        "Hộp quà đỏ trang nhã phù hợp biếu tặng người thân, thăm hỏi sức khỏe với ngân sách hợp lý",
        "Dùng trực tiếp 1-2 hũ/ngày, ngon hơn khi để lạnh",
        "Để hộp quà nơi khô mát, tránh va đập mạnh",
        "datachinh/khanest_to_yen_chung_duong_phen_hop_qua",
    ),
    (
        "KN-YKT70", "8938548844201", "KhaNest - Yến chưng dành cho trẻ em Taurine + Lysine 70ml",
        "Sản phẩm Trẻ em", "khanest, tre em, cho be, taurine, lysine, bieng an, duoi 50k",
        38000, "Hũ 70ml", "90 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến chưng sẵn, bổ sung Lysine và Taurine, đường phèn dịu nhẹ",
        "Thực phẩm bổ sung dưỡng chất hỗ trợ bữa phụ thơm ngon cho trẻ nhỏ",
        "Trẻ trên 1 tuổi dùng 1 hũ/ngày, lắc nhẹ trước khi uống",
        "Bảo quản nơi khô thoáng; cất tủ lạnh và dùng hết trong ngày sau khi mở nắp",
        "datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le",
    ),
    (
        "KN-YKT70L6", "8938548844218", "KhaNest - Lốc yến chưng dành cho trẻ em Taurine + Lysine (6 hũ)",
        "Sản phẩm Trẻ em", "khanest, loc 6 hu, tre em, taurine, lysine",
        228000, "Lốc 6 hũ", "16 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến chưng sẵn, bổ sung Lysine và Taurine, đường phèn",
        "Lốc 6 hũ dinh dưỡng tiện lợi cho bé dùng đều đặn trong tuần",
        "Trẻ từ 1 tuổi dùng 1 hũ/ngày, ngon hơn khi ướp mát",
        "Bảo quản nơi thoáng mát, tránh ánh nắng",
        "datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc",
    ),
    (
        "KN-YKC70", "8938548844171", "KhaNest - Yến chưng dành cho trẻ em Canxi 70ml",
        "Sản phẩm Trẻ em", "khanest, tre em, canxi, chieu cao, cho be, duoi 50k",
        38000, "Hũ 70ml", "90 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến chưng sẵn, bổ sung Canxi dễ hấp thu, đường phèn dịu nhẹ",
        "Thực phẩm bổ sung canxi và dưỡng chất từ yến sào cho khẩu phần bữa phụ của trẻ",
        "Dùng trực tiếp 1 hũ/ngày vào buổi sáng hoặc bữa xế chiều",
        "Bảo quản nơi khô mát; giữ lạnh sau khi mở nắp",
        "datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le",
    ),
    (
        "KN-YKC70L6", "8938548844188", "KhaNest - Lốc yến chưng dành cho trẻ em Canxi (6 hũ)",
        "Sản phẩm Trẻ em", "khanest, loc 6 hu, tre em, canxi",
        228000, "Lốc 6 hũ", "16 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến chưng sẵn, bổ sung Canxi, đường phèn",
        "Lốc 6 hũ yến chưng bổ sung Canxi tiện lợi cho trẻ nhỏ",
        "Uống trực tiếp 1 hũ/ngày, lắc đều trước khi dùng",
        "Để nơi khô thoáng dưới 30°C",
        "datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc",
    ),
    # --- DÒNG DTNEST TỔ YẾN CHƯNG ---
    (
        "DT-YDP70", "8938548844010", "DTNest - Yến chưng đường phèn 70ml",
        "Yến sào DTNest", "dtnest, to yen chung duong phen, hu le, dinh duong, duoi 50k",
        45000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa tuyển chọn, đường phèn tinh luyện",
        "Giữ trọn hương vị thanh mát truyền thống của tổ yến Khánh Hòa chưng đường phèn tiệt trùng",
        "Lắc nhẹ trước khi uống, dùng 1-2 hũ/ngày vào buổi sáng hoặc tối trước khi ngủ 1 giờ",
        "Bảo quản nơi khô ráo thoáng mát; giữ lạnh 4-8°C và dùng trong 24-48 giờ sau khi mở nắp",
        "datachinh/dtnest_to_yen_chung_duong_phen_hu_le",
    ),
    (
        "DT-YDP70C", "8938548844638", "DTNest - Khay màng co yến chưng đường phèn (6 hũ)",
        "Yến sào DTNest", "dtnest, khay 6 hu, yen duong phen, gia dinh",
        254000, "Khay 6 hũ", "18 Khay/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa, đường phèn",
        "Khay 6 hũ bọc màng co gọn nhẹ, tiết kiệm chi phí bao bì khi mua dùng tại gia đình",
        "Uống trực tiếp 1-2 hũ/ngày, ngon hơn khi để ngăn mát",
        "Bảo quản nơi khô ráo, tránh nắng trực tiếp",
        "datachinh/dtnest_to_yen_chung_duong_phen_khay",
    ),
    (
        "DT-YDP70L6", "8938548844089", "DTNest - Lốc yến chưng đường phèn (6 hũ)",
        "Yến sào DTNest", "dtnest, loc 6 hu, yen chung duong phen",
        264000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa, đường phèn",
        "Hộp lốc xách tay 6 hũ lịch sự, tiện mang đi thăm hỏi người thân hoặc dùng hằng tuần",
        "Lắc nhẹ trước khi uống, dùng trực tiếp 1-2 hũ/ngày",
        "Bảo quản nơi thoáng mát dưới 30°C",
        "datachinh/dtnest_to_yen_chung_duong_phen_loc",
    ),
    (
        "DT-YDP70HQ", "8938548844096", "DTNest - Hộp quà yến chưng đường phèn (6 hũ)",
        "Hộp quà Yến sào DTNest", "dtnest, hop qua, qua bieu, yen duong phen, duoi 300k",
        290000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa, đường phèn",
        "Hộp quà cứng sang trọng kèm túi xách, thích hợp làm quà biếu sức khỏe trang trọng",
        "Uống trực tiếp 1-2 hũ/ngày, ngon hơn khi ướp lạnh",
        "Để hộp quà nơi khô mát, tránh ẩm ướt",
        "datachinh/dtnest_to_yen_chung_duong_phen_hop_qua",
    ),
    (
        "DT-YK70", "8938548844041", "DTNest - Yến chưng dành cho trẻ em 70ml",
        "Sản phẩm Trẻ em", "dtnest, tre em, yen kids, cho be, dinh duong, duoi 50k",
        46000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa nguyên chất, Lysine, Canxi, đường phèn thanh dịu",
        "Thực phẩm bổ sung dưỡng chất từ tổ yến thiên nhiên dành riêng cho khẩu vị trẻ em",
        "Trẻ từ 1-3 tuổi dùng 1/2 - 1 hũ/ngày; trẻ trên 3 tuổi dùng 1-2 hũ/ngày",
        "Bảo quản thoáng mát; cất lạnh 4-8°C và dùng hết trong ngày sau khi mở nắp",
        "datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le",
    ),
    (
        "DT-YK70C", "8938548844645", "DTNest - Khay màng co yến chưng dành cho trẻ em (6 hũ)",
        "Sản phẩm Trẻ em", "dtnest, khay 6 hu, tre em, cho be",
        266000, "Khay 6 hũ", "18 Khay/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa nguyên chất, Lysine, Canxi, đường phèn",
        "Khay 6 hũ tiết kiệm để bố mẹ chuẩn bị bữa phụ dinh dưỡng hằng ngày cho bé",
        "Lắc đều trước khi cho bé uống trực tiếp",
        "Bảo quản nơi khô mát, tránh ánh nắng",
        "datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay",
    ),
    (
        "DT-YK70L6", "8938548844065", "DTNest - Lốc yến chưng dành cho trẻ em (6 hũ)",
        "Sản phẩm Trẻ em", "dtnest, loc 6 hu, tre em, qua cho be",
        276000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa nguyên chất, Lysine, Canxi, đường phèn",
        "Lốc 6 hũ bao bì tươi sáng bắt mắt được các bé yêu thích",
        "Uống trực tiếp 1 hũ/ngày, ngon hơn khi để mát",
        "Bảo quản nhiệt độ phòng nơi khô thoáng",
        "datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc",
    ),
    (
        "DT-YK70HQ", "8938548844072", "DTNest - Hộp quà yến chưng dành cho trẻ em (6 hũ)",
        "Sản phẩm Trẻ em", "dtnest, hop qua tre em, qua tang cho be, duoi 300k",
        296000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa nguyên chất, Lysine, Canxi, đường phèn",
        "Hộp quà 6 hũ thiết kế đáng yêu làm quà tặng đầy tháng, sinh nhật hoặc dịp lễ cho bé",
        "Cho bé dùng trực tiếp 1 hũ/ngày sau bữa ăn chính 1-2 giờ",
        "Để hộp nơi khô ráo, thoáng mát",
        "datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc",
    ),
    (
        "DT-YKD70", "8938548844614", "DTNest - Yến chưng không đường 70ml",
        "Yến sào DTNest", "dtnest, yen khong duong, an kieng, tieu duong, nguoi lon tuoi, duoi 50k",
        45000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa nguyên chất chưng tiệt trùng, chất tạo ngọt ăn kiêng (không dùng đường tinh luyện sucrose)",
        "Bổ sung dưỡng chất từ tổ yến cho người ăn kiêng đường, người kiểm soát cân nặng và người cao tuổi",
        "Lắc nhẹ trước khi uống, dùng 1-2 hũ/ngày giữa các bữa ăn",
        "Bảo quản nơi khô mát; giữ lạnh 4-8°C và dùng trong 24-48 giờ sau khi mở nắp",
        "datachinh/dtnest_to_yen_chung_khong_duong_hu_le",
    ),
    (
        "DT-YKD70HQ", "8938548844621", "DTNest - Hộp quà yến chưng không đường (6 hũ)",
        "Hộp quà Yến sào DTNest", "dtnest, hop qua khong duong, an kieng, qua bieu ong ba, tham benh",
        290000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa nguyên chất, công thức không đường tinh luyện",
        "Món quà sức khỏe tinh tế dành tặng ông bà, cha mẹ và người có chế độ ăn kiêng đường",
        "Dùng trực tiếp 1-2 hũ/ngày, ngon hơn khi ướp lạnh",
        "Bảo quản nơi thoáng mát, tránh ánh nắng trực tiếp",
        "datachinh/dtnest_to_yen_chung_khong_duong_hop_qua",
    ),
    (
        "DT-YTV70", "8938548844027", "DTNest - Yến chưng đường phèn tứ vị 70ml",
        "Yến sào DTNest", "dtnest, to yen tu vi, hat sen, tao do, ky tu, nhan nhuc, dinh duong",
        50000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, kết hợp tứ vị thảo mộc tự nhiên (hạt sen, táo đỏ, kỷ tử, nhãn nhục) và đường phèn",
        "Hương vị thơm bùi hài hòa từ tổ yến và tứ vị dưỡng sinh, bồi bổ cơ thể và thư giãn nhẹ nhàng",
        "Lắc nhẹ và dùng trực tiếp 1-2 hũ/ngày, rất ngon khi dùng lạnh",
        "Bảo quản nơi khô thoáng; giữ lạnh 4-8°C trong 24-48 giờ sau khi bật nắp",
        "datachinh/dtnest_to_yen_chung_tu_vi_hu_le",
    ),
    (
        "DT-YTV70L6", "8938548844652", "DTNest - Lốc yến chưng đường phèn tứ vị (6 hũ)",
        "Yến sào DTNest", "dtnest, loc 6 hu, to yen tu vi",
        300000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, hạt sen, táo đỏ, kỷ tử, nhãn nhục, đường phèn",
        "Lốc 6 hũ yến chưng tứ vị tiện dụng cho gia đình hoặc làm quà thăm hỏi lịch sự",
        "Uống trực tiếp 1-2 hũ/ngày",
        "Để nơi khô mát, tránh va đập",
        "datachinh/dtnest_to_yen_chung_tu_vi_loc",
    ),
    (
        "DT-YTV70HQ", "8938548844119", "DTNest - Hộp quà yến chưng đường phèn tứ vị (6 hũ)",
        "Hộp quà Yến sào DTNest", "dtnest, hop qua tu vi, hop qua cam, qua bieu, qua tet",
        320000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, hạt sen, táo đỏ, kỷ tử, nhãn nhục, đường phèn",
        "Hộp quà sắc cam sang trọng nổi bật tại Showroom Siêu thị DT, được ưa chuộng làm quà biếu đối tác và gia đình",
        "Lắc nhẹ trước khi mở nắp hút chân không, dùng 1-2 hũ/ngày",
        "Bảo quản hộp quà nơi khô ráo thoáng mát",
        "datachinh/dtnest_to_yen_chung_tu_vi_hop_qua",
    ),
    (
        "DT-YDT70", "8938548844058", "DTNest - Yến chưng đông trùng hạ thảo 70ml",
        "Yến sào DTNest", "dtnest, yen dong trung ha thao, to yen chung, boi bo, dinh duong",
        60000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, Tổ yến Khánh Hòa (35%), Đông trùng hạ thảo tuyển chọn, đường phèn tinh luyện",
        "Sự kết hợp cao cấp giữa 35% tổ yến Khánh Hòa và đông trùng hạ thảo giúp bồi bổ thể lực cho người làm việc mệt mỏi",
        "Lắc nhẹ trước khi uống, dùng trực tiếp 1-2 hũ mỗi ngày, ngon hơn khi ướp lạnh",
        "Bảo quản nơi khô ráo thoáng mát. Sau khi mở nắp giữ lạnh 4-8°C và dùng hết trong 24-48 giờ",
        "datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hu_le",
    ),
    (
        "DT-YDT70L6", "8938548844126", "DTNest - Lốc yến đông trùng hạ thảo (6 hũ)",
        "Yến sào DTNest", "dtnest, loc 6 hu, yen dong trung ha thao",
        360000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, Tổ yến Khánh Hòa (35%), Đông trùng hạ thảo, đường phèn",
        "Lốc 6 hũ yến chưng đông trùng hạ thảo sắc xanh dương sang trọng tiện dùng hằng tuần",
        "Uống 1-2 hũ/ngày vào buổi sáng hoặc chiều",
        "Bảo quản nơi khô mát dưới 30°C",
        "datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_loc",
    ),
    (
        "DT-YDT70HQ", "8938548844133", "DTNest - Hộp quà yến đông trùng hạ thảo (6 hũ)",
        "Hộp quà Yến sào DTNest", "dtnest, hop qua dong trung, qua bieu cao cap, qua tang sep",
        380000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, Tổ yến Khánh Hòa (35%), Đông trùng hạ thảo, đường phèn",
        "Hộp quà cao cấp kết hợp tổ yến và đông trùng hạ thảo, món quà tri ân đẳng cấp dành tặng cấp trên, khách hàng và cha mẹ",
        "Dùng trực tiếp 1-2 hũ/ngày, lắc nhẹ trước khi uống",
        "Để nơi khô thoáng, tránh ánh nắng trực tiếp",
        "datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua",
    ),
    (
        "DT-STK70", "8938548844775", "DTNest - TPBS Sữa yến dành cho trẻ em 70ml",
        "Sản phẩm Trẻ em", "dtnest, sua yen, yen sua tre em, cho be, dinh duong",
        60000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến Khánh Hòa kết hợp sữa dinh dưỡng thơm béo dịu nhẹ phù hợp trẻ nhỏ",
        "Thực phẩm bổ sung kết hợp hương vị sữa thơm ngậy cùng sợi yến mềm mượt giúp trẻ hào hứng dùng bữa phụ",
        "Lắc đều trước khi uống, dùng 1-2 hũ/ngày cho trẻ từ 1 tuổi",
        "Bảo quản thoáng mát; giữ lạnh và dùng hết trong ngày sau khi mở nắp",
        "datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le",
    ),
    (
        "DT-STK70C4", "8936150493718", "DTNest - Khay màng co TPBS Sữa yến dành cho trẻ em (4 hũ)",
        "Sản phẩm Trẻ em", "dtnest, khay 4 hu, sua yen tre em, cho be",
        230000, "Khay 4 hũ", "27 Khay/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến Khánh Hòa kết hợp sữa dinh dưỡng dành cho trẻ em",
        "Khay 4 hũ sữa yến gọn gàng tiện mua dùng thử hoặc mang theo khi gia đình đi chơi",
        "Lắc kỹ trước khi uống, ngon hơn khi để mát",
        "Bảo quản nơi khô thoáng dưới 30°C",
        "datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_khay",
    ),
    (
        "DT-YT800", "8936150492261", "DTNest - Yến tươi thố 800g",
        "Hộp quà Yến sào DTNest", "dtnest, yen tho 800g, yen tuoi tho, gia dinh, thuong hang",
        1200000, "Thố 800g", "18 Thố/Thùng", "TRUE",
        "Tổ yến Khánh Hòa hàm lượng cao chưng tươi đóng thố lớn 800g tiệt trùng công nghệ nhà máy D&T",
        "Thố lớn 800g đậm đặc sợi yến dùng chia khẩu phần bồi bổ cho cả gia đình hoặc làm quà biếu đặc biệt",
        "Dùng muỗng sạch múc từng khẩu phần vừa ăn, ngon hơn khi dùng lạnh hoặc hâm ấm nhẹ",
        "Đậy kín nắp và bảo quản trong ngăn mát tủ lạnh 4-8°C ngay sau khi mở niêm phong",
        "datachinh/dtnest_yen_tho_800g",
    ),
    # --- DÒNG CHÈ TỔ YẾN DTNEST ---
    (
        "CYRN", "8938548844683", "DTNest - Chè Yến Rong nho (chén)",
        "Chè tổ yến DTNest", "che yen rong nho, che to yen, chen le, ocop, thanh mat",
        110000, "Chén tiêu chuẩn", "45 Chén/Thùng", "TRUE",
        "Tổ yến Khánh Hòa kết hợp rong nho biển hữu cơ Khánh Hòa, táo đỏ, hạt sen và nước đường phèn thanh nhẹ",
        "Đặc sản chè dưỡng nhan độc đáo kết hợp hai tinh hoa Khánh Hòa là tổ yến và rong nho biển",
        "Mở chén dùng ăn liền theo hướng dẫn kèm bên trong, ngon tuyệt khi ướp mát",
        "Bảo quản nơi khô thoáng mát mẻ; dùng ngay sau khi mở nắp chén",
        "datachinh/dtnest_che_to_yen_dtnest_che_to_yen_rong_nho",
    ),
    (
        "CYNV", "8938548844676", "DTNest - Chè Yến Ngũ vị (chén)",
        "Chè tổ yến DTNest", "che yen ngu vi, che to yen, duong nhan, chen le",
        110000, "Chén tiêu chuẩn", "45 Chén/Thùng", "TRUE",
        "Tổ yến Khánh Hòa chưng cùng 5 vị hạt và quả thảo mộc (hạt sen, táo đỏ, kỷ tử, nhãn nhục, bạch quả/đậu) và đường phèn",
        "Món chè tổ yến ngũ vị bùi thơm giàu dưỡng chất dùng làm bữa phụ cao cấp",
        "Dùng trực tiếp ngay sau khi mở chén, ngon hơn khi dùng lạnh hoặc hâm ấm",
        "Để nơi khô thoáng, tránh ánh nắng mặt trời",
        "datachinh/dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi",
    ),
    (
        "CYH2", "8936244910060", "DTNest - Hộp 2 chè yến cao cấp (1 rong nho, 1 ngũ vị)",
        "Chè tổ yến DTNest", "hop 2 che yen, qua tang, che yen rong nho ngu vi",
        250000, "Hộp quà 2 chén", "12 Hộp/Thùng", "TRUE",
        "Gồm 01 chén Chè Yến Rong nho và 01 chén Chè Yến Ngũ vị đóng hộp quà tinh tế",
        "Set quà 2 chén vừa vặn giúp người nhận thưởng thức trọn vẹn cả 2 hương vị chè yến đặc trưng của DTNest",
        "Mở từng chén dùng trực tiếp, ngon hơn khi để ngăn mát tủ lạnh",
        "Bảo quản nơi khô mát, tránh đè nặng",
        "datachinh/dtnest_che_to_yen_hop_qua_che_yen_2_chen",
    ),
    (
        "CYH4", "8938548844690", "DTNest - Hộp chè yến cao cấp 4 chén (2 rong nho, 2 ngũ vị)",
        "Chè tổ yến DTNest", "hop 4 che yen, hop qua che yen cao cap, qua bieu",
        480000, "Hộp quà 4 chén", "6 Hộp/Thùng", "TRUE",
        "Gồm 02 chén Chè Yến Rong nho và 02 chén Chè Yến Ngũ vị trong hộp quà đỏ vàng sang trọng",
        "Hộp quà 4 chén cao cấp mang đậm dấu ấn đặc sản Nha Trang - Khánh Hòa dùng biếu tặng lễ Tết",
        "Sử dụng trực tiếp từng chén theo hướng dẫn trên bao bì",
        "Bảo quản nơi khô ráo, thoáng mát",
        "datachinh/dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen",
    ),
    (
        "HCYTT", "8938548844690", "DTNest - Hộp chè yến cao cấp Premium (2 rong nho, 2 ngũ vị)",
        "Chè tổ yến DTNest", "hop che yen premium, qua bieu thuong hang, trung thu, vip",
        600000, "Hộp Premium 4 chén", "6 Hộp/Thùng", "TRUE",
        "Gồm 02 chén Chè Yến Rong nho và 02 chén Chè Yến Ngũ vị phiên bản hộp cứng nghệ thuật Premium cao cấp",
        "Phiên bản hộp quà Premium thiết kế sang trọng bậc nhất dành biếu tặng đối tác VIP và dịp lễ lớn",
        "Thưởng thức trực tiếp từng chén, ngon hơn khi ướp lạnh",
        "Cất giữ nơi khô mát, tránh ẩm và ánh nắng",
        "datachinh/dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen",
    ),
    # --- DÒNG RONG NHO & THẠCH OKINAWA / KHASEA ---
    (
        "DT-RT100", "8936150492964", "Okinawa - Rong nho tách nước (Gói zip 100g)",
        "Rong nho & Thạch Okinawa", "rong nho tach nuoc, okinawa, tui zip 100g, huu co, duoi 100k, dinh duong",
        70000, "Gói zip 100g", "50 Túi/Thùng", "TRUE",
        "100% rong nho biển tách nước đạt chứng nhận Hữu cơ Quốc gia (TCVN 11041) tại vùng trồng Ninh Hòa - Khánh Hòa",
        "Rau xanh hữu cơ từ biển giòn tan giàu khoáng chất tự nhiên, gói zip gọn nhẹ dễ mang đi xa",
        "Ngâm rong nho vào nước sạch 3-5 phút cho nở tươi, sau đó ngâm nước đá lạnh 2 phút cho giòn rụm và dùng ngay với sốt mè rang",
        "Khóa kín túi zip để nơi thoáng mát (6 tháng) hoặc ngăn mát tủ lạnh",
        "datachinh/rong_nho_tach_nuoc_okinawa_tui_zip_100gr",
    ),
    (
        "DT-RH100", "8938505713038", "Okinawa - Rong nho tách nước 100gr (Hộp 5 gói)",
        "Rong nho & Thạch Okinawa", "rong nho tach nuoc, hop 100g, 5 goi nho, okinawa, duoi 100k, dinh duong",
        85000, "Hộp 100g (5 gói)", "60 Hộp/Thùng", "TRUE",
        "100% rong nho biển tách nước chuẩn hữu cơ đóng thành 5 gói nhỏ tiện chia từng bữa ăn gia đình",
        "Chia sẵn từng gói nhỏ 20g tiện lợi, mở gói nào ngâm nở gói đó luôn tươi ngon giòn rụm",
        "Ngâm 1 gói trong tô nước sạch 3-5 phút cho nở tròn, vớt qua nước đá lạnh trước khi chấm sốt",
        "Bảo quản nơi khô mát hoặc ngăn mát tủ lạnh",
        "datachinh/rong_nho_tach_nuoc_okinawa_hop_100gr",
    ),
    (
        "DT-RH240", "8938505713045", "Okinawa - Rong nho tách nước 240gr (Hộp 12 gói)",
        "Rong nho & Thạch Okinawa", "rong nho 240g, hop 12 goi, okinawa, gia dinh, qua dac san",
        190000, "Hộp 240g (12 gói)", "40 Hộp/Thùng", "TRUE",
        "100% rong nho biển tách nước chuẩn hữu cơ Khánh Hòa quy cách hộp lớn 12 gói tiết kiệm",
        "Hộp lớn 240g thích hợp cho gia đình dùng thường xuyên hoặc mua làm quà đặc sản biển Nha Trang",
        "Ngâm nước sạch 3-5 phút cho rong nở tươi rồi ướp đá lạnh 2 phút trước khi ăn",
        "Bảo quản nơi thoáng mát hoặc ngăn mát tủ lạnh",
        "datachinh/rong_nho_tach_nuoc_okinawa_hop_240gr",
    ),
    (
        "KS-RN100", "8938505713099", "Khasea - Rong nho tách nước Khánh Hòa 100g",
        "Rong nho & Thạch Okinawa", "khasea, rong nho tach nuoc, dac san khanh hoa, duoi 100k",
        75000, "Hộp 100g", "60 Hộp/Thùng", "TRUE",
        "100% rong nho biển Khánh Hòa tách nước công nghệ ly tâm giữ nguyên hạt rong tròn đều",
        "Dòng rong nho tách nước thương hiệu Khasea tươi giòn dùng trộn salad, ăn kèm hải sản hoặc đồ nướng",
        "Ngâm nước sạch 3-5 phút rồi xả qua nước đá lạnh để khử vị mặn tự nhiên và tăng độ giòn",
        "Bảo quản nơi khô thoáng hoặc ngăn mát tủ lạnh",
        "datachinh/rong_nho_tach_nuoc_khasea",
    ),
    (
        "TTRN", "8938548844706", "Okinawa - Thạch thanh rong nho 3 vị (15 cây/Hộp)",
        "Rong nho & Thạch Okinawa", "thach thanh rong nho, thach 3 vi, stick, an vat, tre em, duoi 100k",
        70000, "Hộp 15 cây", "28 Hộp/Thùng", "TRUE",
        "Chiết xuất rong nho biển Okinawa kết hợp hương trái cây 3 vị thanh mát, bột rau câu thực vật",
        "Thạch dạng cây (stick) tiện lợi, dẻo mát được khách tham quan và trẻ nhỏ đặc biệt yêu thích tại Siêu thị DT",
        "Xé đầu túi thanh và ăn trực tiếp, ngon nhất khi để lạnh hoặc ngăn mát tủ lạnh",
        "Bảo quản nơi khô mát, tránh ánh nắng trực tiếp",
        "datachinh/okinawa_thach_rong_nho_3_vi",
    ),
    (
        "TTRN500", "8938548844775", "Okinawa - Thạch thanh rong nho túi 500gr",
        "Rong nho & Thạch Okinawa", "thach thanh 500g, tui luoi, thach rong nho, duoi 100k",
        60000, "Túi 500g", "30 Túi/Thùng", "TRUE",
        "Thạch thanh rong nho nhiều vị trái cây đóng túi 500g tiết kiệm",
        "Túi 500g kinh tế dùng liên hoan lớp học, văn phòng hoặc để sẵn trong tủ lạnh gia đình",
        "Ướp lạnh trước khi bóc ăn trực tiếp",
        "Để nơi thoáng mát hoặc ngăn mát tủ lạnh",
        "datachinh/okinawa_thach_rong_nho_3_vi",
    ),
    (
        "TTRN1000", "8938548844768", "Okinawa - Thạch thanh rong nho túi lớn 1000gr",
        "Rong nho & Thạch Okinawa", "thach thanh 1kg, 1000g, thach rong nho gia dinh",
        120000, "Túi 1000g", "15 Túi/Thùng", "TRUE",
        "Thạch thanh rong nho tổng hợp các vị trái cây đóng túi lớn 1kg siêu tiết kiệm",
        "Túi đại 1000g tiết kiệm chi phí cho gia đình đông người và làm quà cho trẻ nhỏ",
        "Ướp lạnh trong tủ mát rồi xé đầu thanh thưởng thức",
        "Bảo quản nơi khô thoáng mát mẻ",
        "datachinh/okinawa_thach_rong_nho_3_vi",
    ),
    (
        "TM4V", "8938548844607", "Okinawa - Thạch mềm rong nho 4 vị (12 gói/Hộp)",
        "Rong nho & Thạch Okinawa", "thach mem rong nho 4 vi, hop 12 goi, okinawa, qua tang",
        216000, "Hộp 12 gói", "12 Hộp/Thùng", "TRUE",
        "Rong nho biển Okinawa kết hợp 4 hương vị trái cây nhiệt đới tự nhiên tạo kết cấu thạch mềm thanh mát",
        "Hộp xách 12 gói thạch mềm 4 vị lịch sự, giàu chất xơ tự nhiên, thích hợp làm quà tặng gia đình",
        "Dùng ăn liền trực tiếp, ngon hơn khi làm lạnh",
        "Bảo quản nơi khô mát dưới 30°C",
        "datachinh/okinawa_thach_mem_rong_nho_4_vi",
    ),
    # --- DÒNG BABY JOY (NƯỚC TRÁI CÂY YẾN SÀO RONG NHO) ---
    (
        "BJVD", "8936244910039", "Baby Joy - Nước trái cây yến sào rong nho (Vị Dâu)",
        "Sản phẩm Trẻ em", "baby joy, nuoc trai cay yen sao rong nho, vi dau, cho be",
        300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước ép vị dâu tây tự nhiên kết hợp tổ yến sào và chiết xuất rong nho biển Khánh Hòa",
        "Thức uống trái cây yến sào rong nho vị dâu thơm ngọt giúp bé giải khát và bổ sung dinh dưỡng",
        "Lắc đều trước khi uống, ngon hơn khi uống lạnh",
        "Bảo quản nơi khô ráo thoáng mát; dùng ngay sau khi mở túi/hộp uống",
        "THUMB:/static/media/pricelist_thumbs/sku_row_37.jpg",
    ),
    (
        "BJVDL", "8936244910015", "Baby Joy - Nước trái cây yến sào rong nho (Vị Dưa Lưới)",
        "Sản phẩm Trẻ em", "baby joy, nuoc trai cay yen sao rong nho, vi dua luoi, cho be",
        300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước ép vị dưa lưới thanh mát kết hợp tổ yến sào và chiết xuất rong nho biển",
        "Thức uống dinh dưỡng vị dưa lưới thơm dịu dành cho trẻ nhỏ và cả gia đình",
        "Lắc nhẹ và uống trực tiếp, ngon hơn khi ướp mát",
        "Để nơi thoáng mát, tránh ánh nắng trực tiếp",
        "THUMB:/static/media/pricelist_thumbs/sku_row_38.jpg",
    ),
    (
        "BJVX", "8936244910046", "Baby Joy - Nước trái cây yến sào rong nho (Vị Xoài)",
        "Sản phẩm Trẻ em", "baby joy, nuoc trai cay yen sao rong nho, vi xoai, cho be",
        300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước ép xoài chín thơm ngọt kết hợp sợi yến sào và rong nho biển Khánh Hòa",
        "Bổ sung vitamin từ trái cây cùng dưỡng chất yến sào - rong nho cho ngày năng động của bé",
        "Lắc đều trước khi dùng, ngon hơn khi uống lạnh",
        "Bảo quản nơi khô mát dưới 30°C",
        "THUMB:/static/media/pricelist_thumbs/sku_row_39.jpg",
    ),
    (
        "BJVV", "8936244910022", "Baby Joy - Nước trái cây yến sào rong nho (Vị Vải)",
        "Sản phẩm Trẻ em", "baby joy, nuoc trai cay yen sao rong nho, vi vai, cho be",
        300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước ép vải thiều thanh ngọt kết hợp tổ yến sào và rong nho biển",
        "Thức uống giải khát bổ dưỡng hương vải tự nhiên dễ uống cho trẻ em",
        "Uống trực tiếp, ngon nhất khi để ngăn mát tủ lạnh",
        "Bảo quản nơi khô thoáng",
        "THUMB:/static/media/pricelist_thumbs/sku_row_40.jpg",
    ),
    # BJVVQ để trống chi tiết tỷ lệ thành phần trên nhãn để kiểm thử chuẩn xác quy tắc "thiếu dữ liệu -> đề nghị chuyển nhân viên"
    (
        "BJVVQ", "8936244910053", "Baby Joy - Nước trái cây yến sào rong nho (Vị Việt Quất)",
        "Sản phẩm Trẻ em", "baby joy, nuoc trai cay yen sao rong nho, vi viet quat",
        300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "",
        "Thức uống trái cây kết hợp yến sào và rong nho biển hương việt quất cho trẻ nhỏ",
        "Lắc đều trước khi uống, ngon hơn khi ướp lạnh",
        "",
        "THUMB:/static/media/pricelist_thumbs/sku_row_41.jpg",
    ),
    # DT-YS70 có trong Quy cách sp.xlsx nhưng tạm ngừng trong Bảng giá bán lẻ tháng 10 -> in_stock = FALSE
    (
        "DT-YS70", "8936150492810", "DTNest - Yến chưng đường phèn nhân sâm 70ml",
        "Yến sào DTNest", "dtnest, yen nhan sam, hong sam, boi bo",
        52000, "Hũ 70ml", "60 Hũ/Thùng", "FALSE",
        "Nước tinh khiết, tổ yến Khánh Hòa, chiết xuất nhân sâm, đường phèn",
        "Dòng yến chưng nhân sâm bồi bổ sức khỏe (hiện tạm hết hàng lẻ theo đợt sản xuất)",
        "Lắc nhẹ trước khi dùng, uống 1 hũ vào buổi sáng",
        "Bảo quản nơi khô ráo thoáng mát",
        "datachinh/dtnest_to_yen_chung_duong_phen_hu_le",
    ),
]

PRODUCT_HEADERS = [
    "product_code",
    "barcode",
    "product_name",
    "category",
    "keywords",
    "price_vnd",
    "unit",
    "pack_spec",
    "in_stock",
    "ingredients",
    "published_benefits",
    "usage_guide",
    "storage_guide",
    "image_url",
    "gallery_urls",
]

product_rows = []
for row in RAW_PRODUCTS:
    (
        code, barcode, name, cat, kw, price, unit, pack_spec,
        in_stock, ing, ben, usage, storage, mkey,
    ) = row
    if mkey.startswith("THUMB:"):
        p_img = mkey.replace("THUMB:", "")
        gal = p_img
    else:
        p_img, gal = imgs(mkey, limit=4)
    product_rows.append(
        {
            "product_code": code,
            "barcode": barcode,
            "product_name": name,
            "category": cat,
            "keywords": kw,
            "price_vnd": price,
            "unit": unit,
            "pack_spec": pack_spec,
            "in_stock": in_stock,
            "ingredients": ing,
            "published_benefits": ben,
            "usage_guide": usage,
            "storage_guide": storage,
            "image_url": p_img,
            "gallery_urls": gal,
        }
    )

for target_dir in (SEED_DIR, RUNTIME_SHEETS_DIR):
    target_dir.mkdir(parents=True, exist_ok=True)
    with (target_dir / "Products.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=PRODUCT_HEADERS)
        w.writeheader()
        w.writerows(product_rows)

# --- XÂY DỰNG BẢNG POLICIES_FAQ KÈM BỘ ẢNH THỰC TẾ ---
POLICY_HEADERS = ["policy_id", "topic", "title", "keywords", "content", "image_urls", "updated_at"]

process_overview_imgs = "|".join(
    [
        by_slug["quy_trinh/phong_rd"][0],
        by_slug["quy_trinh/nhat_long_yen"][4],
        by_slug["quy_trinh/san_xuat"][1],
        by_slug["quy_trinh/san_xuat"][4],
        by_slug["quy_trinh/dong_goi"][2],
        by_slug["quy_trinh/kho_bai"][0],
    ]
)

cert_imgs = "|".join(
    [
        "/static/media/certificates_pdf/cert_03_iso_22000_2018.jpg",
        "/static/media/certificates_pdf/cert_04_haccp_codex.jpg",
        "/static/media/certificates_pdf/cert_02_iso_9001_2015.jpg",
        "/static/media/certificates_pdf/cert_01_attp_dtfood.jpg",
        by_slug["datachinh/chung_nhan_iso_haccp_attp_huu_co_giay_dkkd_giay_chung_nhan_huu_co"][0],
        "/static/media/certificates_pdf/cert_05_dkkd_dtfood.jpg",
    ]
)

campus_imgs = "|".join(by_slug["khuon_vien/main"])
visitor_imgs = "|".join(by_slug["khach_tham_quan/main"][:6])
rd_imgs = "|".join(by_slug["quy_trinh/phong_rd"])
nhat_long_imgs = "|".join(by_slug["quy_trinh/nhat_long_yen"])
may_moc_imgs = "|".join(by_slug["quy_trinh/san_xuat"][:6])
dong_goi_kho_imgs = "|".join(by_slug["quy_trinh/dong_goi"] + by_slug["quy_trinh/kho_bai"])

policy_rows = [
    {
        "policy_id": "POL_SHIP_01",
        "topic": "shipping",
        "title": "Thời gian và phạm vi giao hàng",
        "keywords": "giao hang, ship hang, bao lau nhan duoc, thoi gian giao, noi thanh, ngoai tinh, toan quoc",
        "content": "Siêu thị DT (sieuthidt.com) hỗ trợ giao nhanh trong 2-4 giờ tại nội thành Nha Trang (đơn đặt trước 17h00) và vận chuyển đóng chống sốc an toàn đi toàn quốc trong 2-4 ngày làm việc.",
        "image_urls": by_slug["khach_tham_quan/main"][2],
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_SHIP_02",
        "topic": "shipping_fee",
        "title": "Biểu phí giao hàng",
        "keywords": "phi giao hang, phi ship, freeship, mien phi van chuyen",
        "content": "Đơn hàng từ 300.000đ trở lên được miễn phí giao hàng nội thành trong bán kính 5km. Với đơn dưới 300.000đ, trên 5km hoặc giao đi tỉnh, nhân viên Siêu thị DT sẽ xác nhận phí vận chuyển chính xác trước khi gửi hàng.",
        "image_urls": "",
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_RET_01",
        "topic": "return",
        "title": "Chính sách đổi trả trong 48 giờ",
        "keywords": "doi tra, hoan tien, hang loi, be vo, nut vo, mop meo, bao hanh",
        "content": "Công ty CP DT Food cam kết đổi mới 1-1 hoặc hoàn tiền 100% trong vòng 48 giờ kể từ khi nhận hàng nếu hũ yến/sản phẩm bị nứt vỡ mất chân không do vận chuyển, lỗi bao bì nhà sản xuất hoặc giao sai mã hàng.",
        "image_urls": "",
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_RET_02",
        "topic": "return_condition",
        "title": "Điều kiện áp dụng đổi trả",
        "keywords": "dieu kien doi tra, quay video, dong kiem, khui hang",
        "content": "Anh/chị được đồng kiểm kiện hàng khi nhận và vui lòng giữ mã đơn cùng ảnh/video lúc mở hộp để được đổi mới nhanh nhất. Không áp dụng đổi trả với sản phẩm đã mở nắp sử dụng vì lý do thay đổi nhu cầu cá nhân.",
        "image_urls": "",
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_PAY_01",
        "topic": "payment",
        "title": "Phương thức thanh toán chính thức",
        "keywords": "thanh toan, cod, chuyen khoan, tai khoan ngan hang, vietcombank, quet qr, tien mat",
        "content": "Khách đặt hàng có thể chọn Thanh toán tiền mặt khi nhận hàng (COD) hoặc Chuyển khoản qua tài khoản công ty sau khi nhân viên xác nhận đơn (Ngân hàng Vietcombank CN Khánh Hòa - Công ty CP DT Food). Tại Showroom hỗ trợ cả tiền mặt và quét QR.",
        "image_urls": "",
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_HOUR_01",
        "topic": "store_hours",
        "title": "Thông tin Liên hệ, Địa chỉ Nhà máy & Website sieuthidt.com",
        "keywords": "dia chi, o dau, gio mo cua, sieuthidt, cong ty dt food, hotline, so dien thoai cong ty, email, nha trang",
        "content": "Công ty Cổ phần DT Food (D&T Group) – Nhà máy Yến sào Duy Trang tọa lạc tại Thôn Cát Lợi / Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa. Website: sieuthidt.com | Phòng Kinh doanh: 0833.41.6868 | ĐT: (0258)6 53 54 55 - 0833 83 11 83 | Email: dtvietnam.k@gmail.com. Mở cửa 07h30 - 21h30 hằng ngày.",
        "image_urls": f"{by_slug['khuon_vien/main'][0]}|{by_slug['khuon_vien/main'][4]}",
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_PROC_01",
        "topic": "production_process",
        "title": "Quy trình sản xuất Yến sào khép kín 5 công đoạn tại Nhà máy D&T",
        "keywords": "quy trinh san xuat, quy trinh sx, 5 cong doan, 5 buoc, nha may yen, lam yen nhu the nao, chat bao quan",
        "content": "Quy trình sản xuất Yến sào tại Nhà máy D&T Group gồm 5 công đoạn khép kín chuẩn ISO 22000:2018 & HACCP: (1) Kiểm nghiệm nguyên liệu & vi sinh tại Phòng R&D; (2) Nghệ nhân nhặt lông yến thủ công trong phòng sạch 5S; (3) Phối chế CIP, súc rửa - chiết rót - đóng nắp chân không tự động trên máy 3-trong-1 GOLDSEAL RCGF 24-24-8, soi đèn LED kiểm dị vật và hấp chín bằng Nồi hấp tiệt trùng công nghiệp (không dùng chất bảo quản độc hại); (4) Dán nhãn tự động & đóng gói hộp quà; (5) Lưu kho kệ pallet trên sàn Epoxy kháng khuẩn.",
        "image_urls": process_overview_imgs,
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_NHATLONG_01",
        "topic": "feather_picking",
        "title": "Công đoạn Nhặt lông Yến thủ công trong Phòng sạch 5S",
        "keywords": "nhat long yen, so che to yen, phong sach 5s, lam sach long",
        "content": "Tổ yến Khánh Hòa được phân loại trong khay đậy kín theo lô; đội ngũ nghệ nhân mặc đồ bảo hộ trắng kín đầu, khẩu trang, găng tay nhặt sạch lông và tạp chất hoàn toàn thủ công dưới đèn inox chuyên dụng và vòi nước riêng từng bàn theo tiêu chuẩn 5S, ngăn cách với bên ngoài bằng vách kính một chiều chống nhiễm chéo.",
        "image_urls": nhat_long_imgs,
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_MAY_01",
        "topic": "machinery_sterilization",
        "title": "Dây chuyền Chiết rót Tự động, Đóng gói & Kho Thành phẩm",
        "keywords": "may moc, chiet rot, goldseal, noi hap tiet trung, dong goi, dan nhan, kho bai, kho thanh pham",
        "content": "Nhà máy vận hành hệ thống bồn phối trộn inox 304 có vệ sinh tại chỗ CIP, máy súc rửa - chiết rót - đóng nắp chân không 3 trong 1 GOLDSEAL RCGF 24-24-8, băng tải đèn LED soi kiểm 100% hũ yến, Nồi hấp tiệt trùng công nghiệp công suất lớn, máy phóng nhãn tự động và hệ thống kho kệ pallet thép nhiều tầng tách biệt Kho bao bì và Kho thành phẩm.",
        "image_urls": f"{may_moc_imgs[:3] and '|'.join(by_slug['quy_trinh/san_xuat'][:4])}|{dong_goi_kho_imgs}",
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_RD_01",
        "topic": "rd_lab",
        "title": "Phòng R&D và Kiểm nghiệm Vi sinh",
        "keywords": "phong rd, nghien cuu, kiem nghiem, vi sinh, tu cay vi sinh, phong thi nghiem",
        "content": "Khu vực Thí nghiệm (Phòng R&D) của D&T Group trang bị Tủ cấy vi sinh luồng khí sạch một chiều LabTech, hệ thống Tủ ấm vi sinh 37°C, kính hiển vi quang học, máy đo độ nhớt/pH điện tử và tủ lưu mẫu đối chứng để kiểm soát nghiêm ngặt từng lô sản phẩm trước khi xuất xưởng.",
        "image_urls": rd_imgs,
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_CERT_01",
        "topic": "certifications",
        "title": "Hồ sơ Chứng nhận ISO 9001, ISO 22000, HACCP, ATTP & Hữu cơ QUACERT",
        "keywords": "chung nhan, giay to, phap ly, iso, iso 9001, iso 22000, haccp, attp, huu co, organic, quacert, dkkd, fda",
        "content": "Công ty CP DT Food & Công ty CP Rong biển DT Khánh Hòa sở hữu đầy đủ chứng nhận chính quy: ISO 9001:2015 (Số HT 3775), ISO 22000:2018 (Số HA 765), HACCP Codex Rev 2022 (Số HP 338), Giấy chứng nhận ATTP (Số 301/2024/NNPTNT-KH), Chứng nhận Hữu cơ Quốc gia TCVN 11041 do QUACERT cấp cho 9,81 ha vùng trồng & chế biến rong nho (Số 11/01/CN HC 041.26.01) cùng Giấy ĐKKD MST 4201794039. Các sản phẩm là thực phẩm bổ sung dinh dưỡng, không phải là thuốc chữa bệnh.",
        "image_urls": cert_imgs,
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_CAMPUS_01",
        "topic": "campus",
        "title": "Cổng & Khuôn viên Nhà máy Xanh Điện mặt trời D&T Group",
        "keywords": "cong nha may, khuon vien, nha may xanh, dien mat troi, hinh anh nha may",
        "content": "Nhà máy Sản xuất Yến sào - Rong biển D&T Group được xây dựng trong khuôn viên sinh thái xanh rộng lớn với cổng chào hiện đại, nhà gỗ truyền thống tiếp khách, khu vườn thực nghiệm và hệ thống điện năng lượng mặt trời áp mái (Solar Rooftop) thân thiện môi trường.",
        "image_urls": campus_imgs,
        "updated_at": "2026-12-04",
    },
    {
        "policy_id": "POL_TOUR_01",
        "topic": "visitor_tour",
        "title": "Đón đoàn Khách tham quan Nhà máy & Trải nghiệm tại Siêu thị DT",
        "keywords": "khach tham quan, tham quan nha may, doan khach, sinh vien, du lich, dung thu, showroom",
        "content": "Nhà máy D&T Group mở cửa đón tiếp khách du lịch, đoàn cơ quan, sinh viên kiến tập và đoàn khách quốc tế. Khách được trang bị mũ trùm tóc & bọc giày vệ sinh, tham quan trực tiếp khu nhặt lông yến 5S và dây chuyền chiết rót qua hành lang kính cường lực một chiều, thưởng thức miễn phí yến chưng, thạch rong nho và mua sắm tại Showroom Siêu thị DT. Để đặt lịch đón đoàn, anh/chị có thể bấm Gặp nhân viên ạ.",
        "image_urls": visitor_imgs,
        "updated_at": "2026-12-04",
    },
]

for target_dir in (SEED_DIR, RUNTIME_SHEETS_DIR):
    with (target_dir / "Policies_FAQ.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=POLICY_HEADERS)
        w.writeheader()
        w.writerows(policy_rows)

# --- XUẤT BÁO CÁO DANH MỤC HÌNH ẢNH TOÀN DIỆN CHO NHÓM ĐỒ ÁN ---
lines = [
    "# Danh mục Tổng hợp Toàn bộ Hình ảnh Huấn luyện & Hiển thị trên Chatbot Siêu thị DT",
    "",
    f"- **Tổng số hình ảnh Web đã chuẩn hóa trong `frontend/media/`:** `250` ảnh (`209` ảnh chụp sản phẩm/nhà máy/chứng nhận/khách tham quan + `41` ảnh đại diện trích từ bảng báo giá PDF).",
    f"- **Tổng số mã sản phẩm chính thức (`Products.csv`):** `{len(product_rows)}` mã hàng (theo đúng `Bảng giá 10_26.pdf` & `Quy cách sp.xlsx` của Công ty Cổ phần DT Food – `sieuthidt.com`).",
    f"- **Tổng số chủ đề Chính sách, Quy trình, Chứng nhận & Tham quan (`Policies_FAQ.csv`):** `{len(policy_rows)}` chủ đề có gắn kèm bộ sưu tập ảnh trực quan.",
    "",
    "## 1. Thống kê Kho ảnh theo Phân nhóm Thư mục",
    "",
    "| Nhóm dữ liệu | Thư mục con | Số lượng ảnh Web | Đường dẫn mẫu trên Chatbot |",
    "| :--- | :--- | :---: | :--- |",
]

for key in sorted(by_slug.keys()):
    urls = by_slug[key]
    g, s = key.split("/", 1)
    lines.append(f"| `{g}` | `{s}` | `{len(urls)}` | `{urls[0]}` |")
lines.append("| `pricelist_thumbs` | `Bảng giá 10_26.pdf` | `41` | `/static/media/pricelist_thumbs/sku_row_37.jpg` |")

lines.extend(
    [
        "",
        "## 2. Ánh xạ 45 Mã Sản phẩm Chính thức sang Giá bán lẻ & Hình ảnh Hiển thị",
        "",
        "| STT | Mã hàng | Tên sản phẩm | Quy cách | Giá bán lẻ (VND) | Ảnh chính trên Chatbot |",
        "| :---: | :--- | :--- | :--- | ---: | :--- |",
    ]
)

for idx, p in enumerate(product_rows, start=1):
    lines.append(
        f"| {idx} | `{p['product_code']}` | {p['product_name']} | {p['unit']} ({p['pack_spec']}) | `{p['price_vnd']:,}` | `{p['image_url']}` |"
    )

(DOCS_DIR / "DANH_MUC_HINH_ANH_CHATBOT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"POPULATED_PRODUCTS={len(product_rows)} POPULATED_POLICIES={len(policy_rows)}")
