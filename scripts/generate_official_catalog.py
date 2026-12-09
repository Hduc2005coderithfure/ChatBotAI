"""
Sinh dữ liệu chuẩn cho seed/Products.csv, seed/Policies_FAQ.csv (đồng bộ sang data/sheets/)
và tài liệu tổng hợp docs/DANH_MUC_HINH_ANH_CHATBOT.md dựa trên:
- Bảng giá chính thức: D:\datachinh\Bảng giá\Bảng giá 10_26.pdf (43 mã hàng chính thức + Khasea)
- Quy cách sản phẩm: D:\datachinh\Bảng giá\Quy cách sp.xlsx
- Toàn bộ kho 250 ảnh Web đã tối ưu trong frontend/media/
"""

from __future__ import annotations

import csv
import json
import shutil
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(r"d:\ChatBotAI_Management")
MEDIA_MANIFEST = BASE_DIR / "frontend" / "media" / "media_manifest.json"
SEED_DIR = BASE_DIR / "seed"
RUNTIME_SHEETS_DIR = BASE_DIR / "data" / "sheets"
DOCS_DIR = BASE_DIR / "docs"

manifest_items = json.loads(MEDIA_MANIFEST.read_text(encoding="utf-8-sig"))
by_slug: dict[str, list[str]] = defaultdict(list)
for it in manifest_items:
    key = f"{it['group']}/{it['subfolder_slug']}"
    by_slug[key].append(it["url"])


def imgs(slug: str, max_n: int = 5) -> list[str]:
    return by_slug.get(slug, [])[:max_n]


def thumb(row_idx_1based: int) -> list[str]:
    p = f"/static/media/pricelist_thumbs/sku_row_{row_idx_1based:02d}.jpg"
    full = BASE_DIR / "frontend" / "media" / "pricelist_thumbs" / f"sku_row_{row_idx_1based:02d}.jpg"
    return [p] if full.exists() else []


# 44 mã sản phẩm chính thức của Công ty Cổ phần DT Food (sieuthidt.com)
# Cột: product_code, barcode, product_name, category, keywords, price_vnd, unit, pack_spec, in_stock,
#       ingredients, published_benefits, usage_guide, storage_guide, image_list
RAW_PRODUCTS = [
    # --- DÒNG KHANEST ---
    (
        "KN-YDP70", "8938548844140", "KhaNest - Yến chưng đường phèn 70ml", "Yến chưng KhaNest",
        "khanest, yen chung duong phen, hu le, 70ml, duoi 50k, tiet kiem", 37000, "Hũ 70ml", "90 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, sợi yến Khánh Hòa tuyển chọn, đường phèn tinh luyện",
        "Bổ sung dưỡng chất thanh mát từ tổ yến chưng đường phèn dùng bồi bổ hằng ngày với chi phí tiết kiệm",
        "Lắc nhẹ trước khi uống, ngon hơn khi uống lạnh, dùng 1-2 hũ/ngày",
        "Bảo quản nơi khô ráo thoáng mát; sau khi mở nắp giữ lạnh 4-8°C và dùng trong 24 giờ",
        imgs("datachinh/khanest_to_yen_chung_duong_phen_hu_le"),
    ),
    (
        "KN-YDP70L6", "8938548844157", "KhaNest - Lốc yến chưng đường phèn (6 hũ)", "Yến chưng KhaNest",
        "khanest, loc 6 hu, yen duong phen, gia dinh", 216000, "Lốc 6 hũ", "16 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, sợi yến Khánh Hòa tuyển chọn, đường phèn tinh luyện",
        "Lốc 6 hũ yến chưng đường phèn tiện lợi dùng bồi bổ cho cả gia đình",
        "Lắc nhẹ trước khi uống, dùng trực tiếp 1-2 hũ/ngày",
        "Bảo quản nơi thoáng mát, tránh ánh nắng trực tiếp",
        imgs("datachinh/khanest_to_yen_chung_duong_phen_loc"),
    ),
    (
        "KN-YDP70HQ", "8938548844164", "KhaNest - Hộp quà yến chưng đường phèn (6 hũ)", "Hộp quà Yến sào",
        "khanest, hop qua, qua bieu, tham benh, duong phen, duoi 250k", 240000, "Hộp quà 6 hũ", "8 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, sợi yến Khánh Hòa tuyển chọn, đường phèn tinh luyện",
        "Hộp quà đỏ sang trọng gồm 6 hũ yến chưng đường phèn thích hợp biếu tặng người thân, thăm người ốm",
        "Lắc đều trước khi dùng, ngon hơn khi ướp lạnh",
        "Để hộp quà nơi khô mát, tránh va đập mạnh và nguồn nhiệt cao",
        imgs("datachinh/khanest_to_yen_chung_duong_phen_hop_qua"),
    ),
    (
        "KN-YKT70", "8938548844201", "KhaNest - Yến chưng dành cho trẻ em Taurine + Lysine 70ml", "Sản phẩm Trẻ em",
        "khanest, yen tre em, taurine, lysine, cho be, bieng an, hu le", 38000, "Hũ 70ml", "90 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, Lysine, Taurine, đường phèn dịu nhẹ",
        "Thực phẩm bổ sung dưỡng chất tổ yến kết hợp Taurine và Lysine hỗ trợ bữa phụ dinh dưỡng cho trẻ nhỏ",
        "Trẻ trên 1 tuổi dùng 1 hũ/ngày, lắc đều trước khi uống",
        "Bảo quản nơi khô thoáng; giữ lạnh và dùng hết trong ngày sau khi mở nắp",
        imgs("datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le"),
    ),
    (
        "KN-YKT70L6", "8938548844218", "KhaNest - Lốc yến chưng dành cho trẻ em Taurine + Lysine (6 hũ)", "Sản phẩm Trẻ em",
        "khanest, loc 6 hu, yen tre em, taurine, lysine, cho be", 228000, "Lốc 6 hũ", "16 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, Lysine, Taurine, đường phèn dịu nhẹ",
        "Lốc 6 hũ yến chưng trẻ em bổ sung Taurine và Lysine tiện lợi dùng trong tuần cho bé",
        "Dùng trực tiếp 1 hũ/ngày cho trẻ từ 1 tuổi trở lên, ngon hơn khi để mát",
        "Để nơi khô mát, tránh nắng trực tiếp",
        imgs("datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc"),
    ),
    (
        "KN-YKC70", "8938548844171", "KhaNest - Yến chưng dành cho trẻ em Canxi 70ml", "Sản phẩm Trẻ em",
        "khanest, yen tre em canxi, canxi, cho be, phat trien, hu le", 38000, "Hũ 70ml", "90 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, Canxi hòa tan, Vitamin D3, đường phèn",
        "Thực phẩm bổ sung tổ yến kết hợp Canxi cho khẩu phần bữa phụ hằng ngày của trẻ em",
        "Lắc nhẹ trước khi cho bé dùng, 1 hũ/ngày vào buổi sáng hoặc xế chiều",
        "Bảo quản nơi thoáng mát; giữ lạnh 4-8°C sau khi mở nắp",
        imgs("datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le"),
    ),
    (
        "KN-YKC70L6", "8938548844188", "KhaNest - Lốc yến chưng dành cho trẻ em Canxi (6 hũ)", "Sản phẩm Trẻ em",
        "khanest, loc 6 hu, yen tre em canxi, cho be", 228000, "Lốc 6 hũ", "16 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, Canxi hòa tan, Vitamin D3, đường phèn",
        "Lốc 6 hũ yến chưng trẻ em bổ sung Canxi tiết kiệm cho gia đình có trẻ nhỏ",
        "Lắc đều trước khi uống, ngon hơn khi ướp mát",
        "Bảo quản nơi khô ráo, thoáng mát",
        imgs("datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc"),
    ),

    # --- DÒNG DTNEST TỔ YẾN CHƯNG ---
    (
        "DT-YDP70", "8938548844010", "DTNest - Yến chưng đường phèn 70ml", "Yến chưng DTNest",
        "dtnest, yen chung duong phen, to yen khanh hoa, hu le, 70ml, dinh duong", 45000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa đạt chuẩn, đường phèn tinh khiết",
        "Bổ sung dưỡng chất tự nhiên từ sợi yến Khánh Hòa chưng đường phèn thanh nhẹ trên dây chuyền hấp tiệt trùng hiện đại",
        "Lắc nhẹ trước khi uống, dùng trực tiếp 1-2 hũ mỗi ngày, ngon hơn khi ướp lạnh",
        "Bảo quản nơi khô ráo thoáng mát; sau khi mở nắp giữ lạnh 4-8°C và dùng hết trong 24-48 giờ",
        imgs("datachinh/dtnest_to_yen_chung_duong_phen_hu_le"),
    ),
    (
        "DT-YDP70C", "8938548844638", "DTNest - Khay màng co yến chưng đường phèn (6 hũ)", "Yến chưng DTNest",
        "dtnest, khay 6 hu, mang co, yen duong phen, gia dinh", 254000, "Khay 6 hũ", "18 Khay/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa, đường phèn",
        "Quy cách khay màng co 6 hũ gọn gàng, tiết kiệm chi phí bao bì cho nhu cầu sử dụng tại nhà",
        "Dùng trực tiếp 1-2 hũ/ngày, ngon hơn khi để lạnh",
        "Để nơi khô thoáng, tránh ánh nắng trực tiếp",
        imgs("datachinh/dtnest_to_yen_chung_duong_phen_khay"),
    ),
    (
        "DT-YDP70L6", "8938548844089", "DTNest - Lốc yến chưng đường phèn (6 hũ)", "Yến chưng DTNest",
        "dtnest, loc 6 hu, yen duong phen, qua tang nhe", 264000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa, đường phèn",
        "Hộp lốc xách tay 6 hũ yến chưng đường phèn lịch sự dùng cho gia đình hoặc biếu tặng",
        "Lắc đều trước khi mở nắp, dùng 1-2 hũ/ngày",
        "Bảo quản nơi khô mát dưới 30°C",
        imgs("datachinh/dtnest_to_yen_chung_duong_phen_loc"),
    ),
    (
        "DT-YDP70HQ", "8938548844096", "DTNest - Hộp quà yến chưng đường phèn (6 hũ)", "Hộp quà Yến sào",
        "dtnest, hop qua, yen duong phen, qua bieu, tham nguoi om, duoi 300k", 290000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, sợi tổ yến nguyên chất Khánh Hòa, đường phèn",
        "Hộp quà cứng cao cấp gồm 6 hũ yến chưng đường phèn DTNest sang trọng dùng làm quà biếu sức khỏe",
        "Uống trực tiếp 1-2 hũ/ngày, ngon hơn khi ướp lạnh",
        "Bảo quản hộp quà nơi khô mát, tránh ẩm ướt",
        imgs("datachinh/dtnest_to_yen_chung_duong_phen_hop_qua"),
    ),
    (
        "DT-YK70", "8938548844041", "DTNest - Yến chưng dành cho trẻ em 70ml", "Sản phẩm Trẻ em",
        "dtnest, yen tre em, cho be, dinh duong tre em, hu le", 46000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến nguyên chất Khánh Hòa, Lysine, Canxi, Vitamin D3, hương trái cây tự nhiên dịu nhẹ",
        "Thực phẩm bổ sung từ tổ yến Khánh Hòa thiết kế riêng cho khẩu vị và nhu cầu dinh dưỡng của trẻ em",
        "Trẻ từ 1-3 tuổi dùng 1/2 - 1 hũ/ngày; trẻ trên 3 tuổi dùng 1-2 hũ/ngày",
        "Bảo quản nơi thoáng mát; giữ lạnh 4-8°C sau khi mở nắp và dùng trong ngày",
        imgs("datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le"),
    ),
    (
        "DT-YK70C", "8938548844645", "DTNest - Khay màng co yến chưng dành cho trẻ em (6 hũ)", "Sản phẩm Trẻ em",
        "dtnest, khay 6 hu, yen tre em, cho be", 266000, "Khay 6 hũ", "18 Khay/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến nguyên chất Khánh Hòa, Lysine, Canxi, Vitamin D3",
        "Khay 6 hũ yến chưng trẻ em DTNest tiện lợi bổ sung dinh dưỡng định kỳ cho bé tại nhà",
        "Lắc đều trước khi uống, ngon hơn khi để mát",
        "Bảo quản nơi khô thoáng tránh nắng",
        imgs("datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay"),
    ),
    (
        "DT-YK70L6", "8938548844065", "DTNest - Lốc yến chưng dành cho trẻ em (6 hũ)", "Sản phẩm Trẻ em",
        "dtnest, loc 6 hu, yen tre em, qua cho be", 276000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến nguyên chất Khánh Hòa, Lysine, Canxi, Vitamin D3",
        "Lốc xách 6 hũ yến chưng trẻ em bao bì sinh động bắt mắt dành tặng các bé",
        "Dùng trực tiếp 1 hũ/ngày, lắc nhẹ trước khi mở nắp",
        "Để nơi khô ráo, thoáng mát",
        imgs("datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc"),
    ),
    (
        "DT-YK70HQ", "8938548844072", "DTNest - Hộp quà yến chưng dành cho trẻ em (6 hũ)", "Hộp quà Yến sào",
        "dtnest, hop qua tre em, yen tre em, qua tang thieu nhi", 296000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến nguyên chất Khánh Hòa, Lysine, Canxi, Vitamin D3",
        "Hộp quà 6 hũ yến chưng trẻ em DTNest lịch sự dùng làm quà đầy tháng, sinh nhật hoặc thăm bé",
        "Lắc đều trước khi cho bé dùng",
        "Bảo quản hộp nơi thoáng mát dưới 30°C",
        imgs("datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc")[:2] + thumb(15),
    ),
    (
        "DT-YKD70", "8938548844614", "DTNest - Yến chưng không đường 70ml", "Yến chưng DTNest",
        "dtnest, yen khong duong, an kieng, tieu duong, isomalt, nguoi cao tuoi, hu le", 45000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến nguyên chất Khánh Hòa, chất tạo ngọt ăn kiêng Isomalt (không đường kính sucrose)",
        "Bổ sung dưỡng chất tổ yến nguyên chất không dùng đường tinh luyện, phù hợp người ăn kiêng đường và người lớn tuổi",
        "Lắc nhẹ trước khi uống, dùng 1-2 hũ mỗi ngày vào buổi sáng hoặc tối",
        "Bảo quản nơi khô thoáng; giữ lạnh 4-8°C và dùng hết trong 24-48 giờ sau khi mở nắp",
        imgs("datachinh/dtnest_to_yen_chung_khong_duong_hu_le"),
    ),
    (
        "DT-YKD70HQ", "8938548844621", "DTNest - Hộp quà yến chưng không đường (6 hũ)", "Hộp quà Yến sào",
        "dtnest, hop qua khong duong, qua bieu ong ba, an kieng, nguoi gia", 290000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến nguyên chất Khánh Hòa, đường ăn kiêng Isomalt",
        "Hộp quà 6 hũ yến chưng không đường thanh đạm, món quà sức khỏe tinh tế biếu ông bà, cha mẹ và người ăn kiêng",
        "Lắc nhẹ trước khi dùng, uống 1-2 hũ/ngày",
        "Bảo quản nơi khô ráo, tránh nắng trực tiếp",
        imgs("datachinh/dtnest_to_yen_chung_khong_duong_hop_qua"),
    ),
    (
        "DT-YTV70", "8938548844027", "DTNest - Yến chưng đường phèn tứ vị 70ml", "Yến chưng DTNest",
        "dtnest, yen chung tu vi, hat sen, tao do, ky tu, nhan nhuc, hu le, dinh duong", 50000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, tứ vị dưỡng sinh (hạt sen, táo đỏ, kỷ tử, nhãn nhục), đường phèn",
        "Sự hòa quyện giữa sợi yến Khánh Hòa và 4 vị thảo mộc tự nhiên thơm bùi giúp bồi bổ cơ thể",
        "Lắc nhẹ và dùng trực tiếp 1-2 hũ/ngày, rất ngon khi ướp lạnh",
        "Bảo quản nơi khô ráo thoáng mát; giữ lạnh 4-8°C sau khi mở nắp trong 48 giờ",
        imgs("datachinh/dtnest_to_yen_chung_tu_vi_hu_le"),
    ),
    (
        "DT-YTV70L6", "8938548844652", "DTNest - Lốc yến chưng đường phèn tứ vị (6 hũ)", "Yến chưng DTNest",
        "dtnest, loc 6 hu, yen tu vi, gia dinh, qua tang", 300000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, hạt sen, táo đỏ, kỷ tử, nhãn nhục, đường phèn",
        "Lốc xách 6 hũ tổ yến chưng tứ vị tiện lợi bồi bổ sức khỏe cho cả gia đình",
        "Dùng trực tiếp 1-2 hũ mỗi ngày",
        "Bảo quản nơi khô mát dưới 30°C",
        imgs("datachinh/dtnest_to_yen_chung_tu_vi_loc"),
    ),
    (
        "DT-YTV70HQ", "8938548844119", "DTNest - Hộp quà yến chưng đường phèn tứ vị (6 hũ)", "Hộp quà Yến sào",
        "dtnest, hop qua tu vi, hop qua cam, qua bieu cao cap, le tet", 320000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, hạt sen, táo đỏ, kỷ tử, nhãn nhục, đường phèn",
        "Hộp quà màu cam sang trọng gồm 6 hũ tổ yến chưng tứ vị được ưa chuộng hàng đầu để biếu tặng đối tác và người thân",
        "Lắc nhẹ trước khi mở nắp chân không, ngon hơn khi dùng lạnh",
        "Để hộp quà nơi thoáng mát, tránh ánh nắng trực tiếp",
        imgs("datachinh/dtnest_to_yen_chung_tu_vi_hop_qua"),
    ),
    (
        "DT-YDT70", "8938548844058", "DTNest - Yến chưng đông trùng hạ thảo 70ml", "Yến chưng DTNest",
        "dtnest, yen chung dong trung ha thao, dong trung, boi bo, dinh duong, hu le, 35% to yen", 60000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, Tổ yến Khánh Hòa (35%), Đông trùng hạ thảo, đường phèn tinh luyện",
        "Kết hợp 35% tổ yến Khánh Hòa cùng đông trùng hạ thảo giúp bồi bổ thể lực cho người làm việc mệt mỏi, mới ốm dậy",
        "Lắc nhẹ trước khi uống, dùng trực tiếp 1-2 hũ/ngày vào buổi sáng hoặc tối, ngon hơn khi uống lạnh",
        "Bảo quản nơi khô ráo thoáng mát. Sau khi mở nắp giữ lạnh 4-8°C và dùng hết trong 24-48 giờ",
        imgs("datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hu_le"),
    ),
    (
        "DT-YDT70L6", "8938548844126", "DTNest - Lốc yến đông trùng hạ thảo (6 hũ)", "Yến chưng DTNest",
        "dtnest, loc 6 hu, yen dong trung ha thao, boi bo", 360000, "Lốc 6 hũ", "20 Lốc/Thùng", "TRUE",
        "Nước tinh khiết, Tổ yến Khánh Hòa (35%), Đông trùng hạ thảo, đường phèn",
        "Lốc 6 hũ tổ yến chưng đông trùng hạ thảo tiện lợi dùng bồi bổ định kỳ",
        "Dùng trực tiếp 1-2 hũ/ngày, lắc nhẹ trước khi mở nắp",
        "Bảo quản nơi khô thoáng dưới 30°C",
        imgs("datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_loc"),
    ),
    (
        "DT-YDT70HQ", "8938548844133", "DTNest - Hộp quà yến đông trùng hạ thảo (6 hũ)", "Hộp quà Yến sào",
        "dtnest, hop qua dong trung ha thao, qua bieu sep, thuong hang, tham benh", 380000, "Hộp quà 6 hũ", "6 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, Tổ yến Khánh Hòa (35%), Đông trùng hạ thảo, đường phèn",
        "Hộp quà xanh hoàng gia gồm 6 hũ yến chưng đông trùng hạ thảo đẳng cấp dùng biếu tặng đối tác, cấp trên và cha mẹ",
        "Uống trực tiếp 1-2 hũ/ngày, ngon hơn khi ướp lạnh",
        "Để nơi khô mát, tránh va đập mạnh",
        imgs("datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua"),
    ),
    (
        "DT-STK70", "8938548844775", "DTNest - TPBS Sữa yến dành cho trẻ em 70ml", "Sản phẩm Trẻ em",
        "dtnest, sua yen, yen sua tre em, tpbs, cho be, hu le", 60000, "Hũ 70ml", "60 Hũ/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, bột sữa dinh dưỡng, Canxi, Vitamin tổng hợp",
        "Thực phẩm bổ sung kết hợp vị sữa thơm béo nhẹ cùng sợi yến mềm mịn giúp bé dễ ăn và hấp thu dưỡng chất",
        "Lắc đều trước khi uống, dùng 1 hũ/ngày cho trẻ từ 1 tuổi trở lên",
        "Bảo quản nơi thoáng mát; giữ lạnh 4-8°C và dùng ngay sau khi mở nắp",
        imgs("datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le"),
    ),
    (
        "DT-STK70C4", "8936150493718", "DTNest - Khay màng co TPBS Sữa yến dành cho trẻ em (4 hũ)", "Sản phẩm Trẻ em",
        "dtnest, khay 4 hu, sua yen tre em, yen sua", 230000, "Khay 4 hũ", "27 Khay/Thùng", "TRUE",
        "Nước tinh khiết, tổ yến Khánh Hòa, bột sữa dinh dưỡng, Canxi, Vitamin",
        "Khay 4 hũ sữa yến trẻ em DTNest gọn nhẹ tiện mang theo cho bé",
        "Lắc đều trước khi dùng, ngon hơn khi để mát",
        "Để nơi khô ráo, tránh nắng trực tiếp",
        imgs("datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_khay"),
    ),
    (
        "DT-YT800", "8936150492261", "DTNest - Yến tươi thố 800g", "Hộp quà Yến sào",
        "dtnest, yen tuoi tho, yen tho 800g, thuong hang, cao cap, gia dinh", 1200000, "Thố 800g", "18 Thố/Thùng", "TRUE",
        "Sợi tổ yến tươi nguyên chất Khánh Hòa hàm lượng cao chưng sẵn trong thố sứ/thủy tinh dung tích lớn 800g",
        "Thố yến tươi dung tích lớn 800g đậm đặc sợi yến dùng bồi bổ cho cả gia đình hoặc làm quà biếu thượng hạng",
        "Dùng muỗng sạch múc từng khẩu phần 70-100g dùng trực tiếp mỗi ngày",
        "Đậy kín nắp thố và bảo quản ngăn mát tủ lạnh 4-8°C ngay sau khi mở niêm phong",
        imgs("datachinh/dtnest_yen_tho_800g"),
    ),

    # --- DÒNG RONG NHO & THẠCH RONG NHO OKINAWA / KHASEA ---
    (
        "DT-RT100", "8936150492964", "Okinawa - Rong nho tách nước (Gói zip 100g)", "Rong nho & Thạch Okinawa",
        "okinawa, rong nho tach nuoc, goi zip 100g, sea grapes, huu co, dinh duong", 70000, "Gói zip 100g", "50 Túi/Thùng", "TRUE",
        "100% rong nho biển Khánh Hòa đạt chứng nhận Hữu cơ (TCVN 11041) tách nước công nghệ ly tâm",
        "Túi zip 100g tiện lợi nở ra khoảng 250-300g rong nho tươi giòn rụm, giàu khoáng chất tự nhiên cho bữa ăn xanh",
        "Ngâm rong nho vào nước sạch 3-5 phút cho nở tươi, sau đó ngâm qua nước đá lạnh 2 phút để giòn ngon rồi dùng với sốt mè rang",
        "Khóa kín miệng túi zip, bảo quản nơi thoáng mát (6 tháng) hoặc ngăn mát tủ lạnh",
        imgs("datachinh/rong_nho_tach_nuoc_okinawa_tui_zip_100gr"),
    ),
    (
        "DT-RH100", "8938505713038", "Okinawa - Rong nho tách nước 100gr (Hộp 5 gói)", "Rong nho & Thạch Okinawa",
        "okinawa, rong nho hop 100g, 5 goi nho, sea grapes, huu co, dinh duong", 85000, "Hộp 100g (5 gói)", "60 Hộp/Thùng", "TRUE",
        "100% rong nho biển hữu cơ Khánh Hòa tách nước chia sẵn 5 gói nhỏ 20g tiện bảo quản",
        "Chia sẵn 5 gói nhỏ trong hộp lịch sự, mỗi lần ăn chỉ cần mở 1 gói đủ cho cả đĩa salad giòn mát",
        "Ngâm nước sạch 3-5 phút cho nở đều, rửa lại với nước đá lạnh rồi thưởng thức trong vòng 30 phút",
        "Để nơi khô mát hoặc ngăn mát tủ lạnh",
        imgs("datachinh/rong_nho_tach_nuoc_okinawa_hop_100gr"),
    ),
    (
        "DT-RH240", "8938505713045", "Okinawa - Rong nho tách nước 240gr (Hộp 12 gói)", "Rong nho & Thạch Okinawa",
        "okinawa, rong nho 240g, hop 12 goi, qua tang dac san, gia dinh", 190000, "Hộp 240g (12 gói)", "40 Hộp/Thùng", "TRUE",
        "100% rong nho biển hữu cơ Khánh Hòa tách nước đóng hộp lớn 12 gói",
        "Hộp lớn 240g (12 gói) tiết kiệm phù hợp dùng thường xuyên trong gia đình hoặc làm quà đặc sản Nha Trang",
        "Ngâm nước sạch 3-5 phút rồi ướp đá lạnh trước khi chấm sốt mè rang, xì dầu mù tạt",
        "Bảo quản nơi khô thoáng hoặc ngăn mát tủ lạnh",
        imgs("datachinh/rong_nho_tach_nuoc_okinawa_hop_240gr"),
    ),
    (
        "KS-RN100", "8936150492900", "Khasea - Rong nho tách nước Khánh Hòa", "Rong nho & Thạch Okinawa",
        "khasea, rong nho tach nuoc, dac san khanh hoa", 75000, "Hộp tiêu chuẩn", "60 Hộp/Thùng", "TRUE",
        "100% rong nho biển sạch vùng biển Ninh Hòa - Khánh Hòa tách nước tiêu chuẩn",
        "Dòng rong nho tách nước thương hiệu Khasea tươi giòn dùng cho thực đơn ăn chay và thực dưỡng",
        "Ngâm nước ngọt 3-5 phút cho nở căng hạt rong rồi ngâm nước đá lạnh 2 phút",
        "Bảo quản nơi thoáng mát hoặc ngăn mát tủ lạnh",
        imgs("datachinh/rong_nho_tach_nuoc_khasea"),
    ),
    (
        "TTRN", "8938548844706", "Okinawa - Thạch thanh rong nho 3 vị (15 cây/Hộp)", "Rong nho & Thạch Okinawa",
        "thach thanh rong nho, okinawa, 15 cay, 3 vi, tre em, an vat, dinh duong", 70000, "Hộp 15 cây", "28 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, chiết xuất rong nho biển Okinawa, bột rau câu thực vật, hương trái cây tổng hợp 3 vị",
        "Thạch dạng thanh (stick) dẻo mát giàu chất xơ từ rong nho biển rất được trẻ em và khách tham quan yêu thích",
        "Xé đầu túi thanh và ăn trực tiếp, ngon tuyệt khi để ngăn mát tủ lạnh trước khi dùng",
        "Bảo quản nơi khô mát, tránh nắng trực tiếp",
        imgs("datachinh/okinawa_thach_rong_nho_3_vi")[:5],
    ),
    (
        "TTRN500", "", "Okinawa - Thạch thanh rong nho túi lưới 500gr", "Rong nho & Thạch Okinawa",
        "thach thanh 500g, tui luoi, thach rong nho, an vat", 60000, "Túi 500g", "Túi lưới", "TRUE",
        "Nước tinh khiết, chiết xuất rong nho biển Okinawa, bột rau câu thực vật, hương trái cây",
        "Túi lưới 500g thạch thanh rong nho tiết kiệm cho gia đình và các buổi liên hoan nhỏ",
        "Dùng ăn liền trực tiếp, ngon hơn khi ướp lạnh",
        "Để nơi thoáng mát hoặc ngăn mát tủ lạnh",
        imgs("datachinh/okinawa_thach_rong_nho_3_vi")[5:9],
    ),
    (
        "TTRN1000", "", "Okinawa - Thạch thanh rong nho túi lưới 1000gr", "Rong nho & Thạch Okinawa",
        "thach thanh 1kg, 1000g, tui luoi lon, thach rong nho", 120000, "Túi 1000g", "Túi lưới 1kg", "TRUE",
        "Nước tinh khiết, chiết xuất rong nho biển Okinawa, bột rau câu thực vật, hương trái cây",
        "Túi lớn 1kg thạch thanh rong nho siêu tiết kiệm dùng đãi tiệc hoặc quà cho trẻ nhỏ",
        "Xé gói ăn liền, ngon nhất khi bảo quản lạnh",
        "Bảo quản nơi khô ráo thoáng mát",
        imgs("datachinh/okinawa_thach_rong_nho_3_vi")[5:9],
    ),
    (
        "TM4V", "8938548844607", "Okinawa - Thạch mềm rong nho 4 vị (12 gói/Hộp)", "Rong nho & Thạch Okinawa",
        "thach mem rong nho, 4 vi, okinawa, 12 goi, an vat", 216000, "Hộp 12 gói", "12 Hộp/Thùng", "TRUE",
        "Chiết xuất rong nho biển Okinawa, nước cốt trái cây 4 vị tươi mát, bột thạch thực vật",
        "Hộp 12 gói thạch mềm rong nho 4 vị thơm ngon mềm mịn bổ sung chất xơ tự nhiên cho cả nhà",
        "Dùng ăn liền trực tiếp, ngon hơn khi để tủ lạnh",
        "Bảo quản nơi khô thoáng dưới 30°C",
        imgs("datachinh/okinawa_thach_mem_rong_nho_4_vi"),
    ),

    # --- DÒNG CHÈ TỔ YẾN CAO CẤP DTNEST ---
    (
        "CYRN", "8938548844683", "DTNest - Chè Yến Rong nho (Chén)", "Chè Tổ Yến DTNest",
        "che yen rong nho, chen le, dtnest, che to yen, ocop, fda", 110000, "Chén tiêu chuẩn", "45 Chén/Thùng", "TRUE",
        "Tổ yến Khánh Hòa nguyên chất, rong nho biển Okinawa, hạt sen, táo đỏ, đường phèn thanh nhẹ",
        "Chén chè tổ yến rong nho chưng sẵn tiện lợi kết hợp hai đặc sản trứ danh của vùng biển Khánh Hòa",
        "Mở nắp chén dùng trực tiếp ngay, ngon hơn khi ướp mát",
        "Bảo quản nơi khô ráo thoáng mát; dùng hết ngay sau khi mở nắp chén",
        imgs("datachinh/dtnest_che_to_yen_dtnest_che_to_yen_rong_nho"),
    ),
    (
        "CYNV", "8938548844676", "DTNest - Chè Yến Ngũ vị (Chén)", "Chè Tổ Yến DTNest",
        "che yen ngu vi, chen le, dtnest, hat sen, tao do, ky tu, nhan nhuc", 110000, "Chén tiêu chuẩn", "45 Chén/Thùng", "TRUE",
        "Tổ yến Khánh Hòa nguyên chất, ngũ vị dưỡng sinh (hạt sen, táo đỏ, kỷ tử, nhãn nhục, bạch quả), đường phèn",
        "Chén chè tổ yến ngũ vị thơm bùi giàu dinh dưỡng dùng làm bữa phụ bồi bổ nhanh chóng",
        "Khui nắp chén thưởng thức trực tiếp (có thể dùng mát hoặc hâm ấm nhẹ)",
        "Bảo quản nơi thoáng mát, tránh ánh nắng mặt trời",
        imgs("datachinh/dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi"),
    ),
    (
        "CYH2", "8936244910060", "DTNest - Hộp 2 chè yến cao cấp (1 rong nho, 1 ngũ vị)", "Hộp quà Yến sào",
        "hop 2 che yen, qua bieu tinh te, che to yen, cyh2", 250000, "Hộp quà 2 chén", "12 Hộp/Thùng", "TRUE",
        "Gồm 01 chén Chè Yến Rong nho (CYRN) và 01 chén Chè Yến Ngũ vị (CYNV)",
        "Hộp đôi 2 chén chè yến cao cấp nhỏ gọn, tinh tế phù hợp làm quà thăm hỏi sức khỏe",
        "Mở từng chén dùng trực tiếp, ngon hơn khi để lạnh",
        "Bảo quản nơi khô mát dưới 30°C",
        imgs("datachinh/dtnest_che_to_yen_hop_qua_che_yen_2_chen"),
    ),
    (
        "CYH4", "8938548844690", "DTNest - Hộp chè yến cao cấp 4 chén (2 rong nho, 2 ngũ vị)", "Hộp quà Yến sào",
        "hop 4 che yen, che yen cao cap, qua bieu, cyh4", 480000, "Hộp quà 4 chén", "6 Hộp/Thùng", "TRUE",
        "Gồm 02 chén Chè Yến Rong nho và 02 chén Chè Yến Ngũ vị đóng hộp quà sang trọng",
        "Hộp quà 4 chén chè tổ yến cao cấp kết hợp trọn vẹn 2 hương vị đặc trưng dùng biếu tặng lễ Tết",
        "Dùng ăn liền trực tiếp từng chén, ngon hơn khi ướp mát",
        "Để hộp quà nơi khô thoáng, tránh va đập mạnh",
        imgs("datachinh/dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen"),
    ),
    (
        "HCYTT", "8938548844690", "DTNest - Hộp chè yến cao cấp Premium (2 rong nho, 2 ngũ vị)", "Hộp quà Yến sào",
        "hop che yen premium, thuong hang, qua bieu vip, hcytt", 600000, "Hộp Premium 4 chén", "6 Hộp/Thùng", "TRUE",
        "Gồm 02 chén Chè Yến Rong nho tuyển chọn và 02 chén Chè Yến Ngũ vị trong thiết kế hộp cứng Premium",
        "Phiên bản Hộp quà Chè Tổ Yến Premium thiết kế mỹ thuật cao cấp nhất dành cho quà tặng doanh nghiệp & đối tác VIP",
        "Dùng trực tiếp từng chén, ngon nhất khi giữ mát",
        "Bảo quản nơi khô mát, tránh ánh nắng trực tiếp",
        imgs("datachinh/dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen"),
    ),

    # --- DÒNG NƯỚC TRÁI CÂY YẾN SÀO RONG NHO BABY JOY (ĐỂ TRỐNG INGREDIENTS Ở BJVD ĐỂ KIỂM THỬ THIẾU TRƯỜNG DỮ LIỆU) ---
    (
        "BJVD", "8936244910039", "Baby Joy - Nước trái cây yến sào rong nho (Vị Dâu)", "Sản phẩm Trẻ em",
        "baby joy, nuoc trai cay yen sao rong nho, vi dau, do uong tre em", 300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "",
        "Thức uống trái cây kết hợp yến sào và rong nho vị dâu thơm ngon dành cho trẻ em và gia đình",
        "Lắc đều trước khi uống, ngon hơn khi uống lạnh",
        "",
        thumb(37),
    ),
    (
        "BJVDL", "8936244910015", "Baby Joy - Nước trái cây yến sào rong nho (Vị Dưa lưới)", "Sản phẩm Trẻ em",
        "baby joy, nuoc trai cay yen sao, vi dua luoi, giai khat", 300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, nước ép dưa lưới tự nhiên, tổ yến sào, chiết xuất rong nho biển",
        "Thức uống giải khát bổ dưỡng hương dưa lưới thanh mát kết hợp yến sào và rong nho",
        "Uống trực tiếp, ngon hơn khi ướp lạnh",
        "Bảo quản nơi khô thoáng; giữ lạnh sau khi mở nắp",
        thumb(38),
    ),
    (
        "BJVX", "8936244910046", "Baby Joy - Nước trái cây yến sào rong nho (Vị Xoài)", "Sản phẩm Trẻ em",
        "baby joy, nuoc trai cay yen sao, vi xoai, giai khat", 300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, cốt xoài chín tự nhiên, tổ yến sào, chiết xuất rong nho biển",
        "Nước trái cây yến sào rong nho vị xoài nhiệt đới giàu vitamin cho bé năng động",
        "Lắc đều trước khi uống, dùng ngon nhất khi ướp lạnh",
        "Bảo quản nơi khô thoáng mát mẻ",
        thumb(39),
    ),
    (
        "BJVV", "8936244910022", "Baby Joy - Nước trái cây yến sào rong nho (Vị Vải)", "Sản phẩm Trẻ em",
        "baby joy, nuoc trai cay yen sao, vi vai, giai khat", 300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "TRUE",
        "Nước tinh khiết, nước ép vải thiều, tổ yến sào, chiết xuất rong nho biển",
        "Thức uống trái cây yến sào rong nho vị vải ngọt thanh sảng khoái",
        "Lắc nhẹ và uống trực tiếp khi lạnh",
        "Bảo quản nơi thoáng mát tránh nắng",
        thumb(40),
    ),
    (
        "BJVVQ", "8936244910053", "Baby Joy - Nước trái cây yến sào rong nho (Vị Việt quất)", "Sản phẩm Trẻ em",
        "baby joy, nuoc trai cay yen sao, vi viet quat, giai khat", 300000, "Hộp tiêu chuẩn", "10 Hộp/Thùng", "FALSE",
        "Nước tinh khiết, nước ép việt quất, tổ yến sào, chiết xuất rong nho biển",
        "Thức uống trái cây yến sào rong nho hương việt quất thơm dịu (hiện tạm hết hàng tại kho lẻ)",
        "Lắc đều trước khi uống, ngon hơn khi để lạnh",
        "Bảo quản nơi khô ráo thoáng mát",
        thumb(41),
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


def write_products_csv(target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with target_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=PRODUCT_HEADERS)
        w.writeheader()
        for row in RAW_PRODUCTS:
            (
                code, barcode, name, cat, kw, price, unit, pack_spec,
                in_stock, ing, ben, use, stor, image_list,
            ) = row
            hero = image_list[0] if image_list else ""
            gallery = "|".join(image_list)
            w.writerow(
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
                    "usage_guide": use,
                    "storage_guide": stor,
                    "image_url": hero,
                    "gallery_urls": gallery,
                }
            )


# Danh sách chính sách & tri thức nhà máy có gắn bộ sưu tập hình ảnh thực tế
cert_imgs = (
    imgs("datachinh/chung_nhan_iso_haccp_attp_huu_co_giay_dkkd_giay_chung_nhan_huu_co", 2)
    + [
        "/static/media/certificates_pdf/cert_02_iso_9001_2015.jpg",
        "/static/media/certificates_pdf/cert_03_iso_22000_2018.jpg",
        "/static/media/certificates_pdf/cert_04_haccp_codex.jpg",
        "/static/media/certificates_pdf/cert_01_attp_dtfood.jpg",
    ]
)

process_overview_imgs = [
    by_slug["quy_trinh/phong_rd"][0],
    by_slug["quy_trinh/nhat_long_yen"][4],
    by_slug["quy_trinh/san_xuat"][1],
    by_slug["quy_trinh/san_xuat"][4],
    by_slug["quy_trinh/dong_goi"][1],
    by_slug["quy_trinh/kho_bai"][1],
]

RAW_POLICIES = [
    (
        "POL_SHIP_01", "shipping", "Thời gian và phạm vi giao hàng",
        "giao hang, ship hang, bao lau nhan duoc, thoi gian giao, noi thanh, ngoai tinh, toan quoc",
        "Siêu thị DT (sieuthidt.com) giao nhanh trong 2-4 giờ tại nội thành Nha Trang (đơn đặt trước 17h00) và giao toàn quốc qua đơn vị vận chuyển trong 2-4 ngày làm việc.",
        "2026-12-04",
        [by_slug["khach_tham_quan/main"][2]] if len(by_slug["khach_tham_quan/main"]) > 2 else [],
    ),
    (
        "POL_SHIP_02", "shipping_fee", "Biểu phí giao hàng",
        "phi giao hang, phi ship, freeship, mien phi van chuyen",
        "Đơn hàng lẻ từ 300.000đ trở lên được miễn phí giao hàng nội thành trong bán kính 5km. Với đơn dưới 300.000đ, ngoài 5km hoặc giao đi tỉnh, nhân viên Siêu thị DT sẽ xác nhận phí vận chuyển chính xác trước khi gửi hàng.",
        "2026-12-04",
        [],
    ),
    (
        "POL_RET_01", "return", "Chính sách đổi trả trong 48 giờ",
        "doi tra, hoan tien, hang loi, be vo, mop meo, bao hanh, khui hang",
        "Công ty CP DT Food hỗ trợ đổi mới 1-1 hoặc hoàn tiền 100% trong vòng 48 giờ kể từ lúc nhận hàng nếu hũ yến/sản phẩm bị nứt vỡ nắp chân không do vận chuyển, lỗi bao bì nhà sản xuất hoặc giao sai mã hàng. Quý khách được đồng kiểm kiện hàng trước khi thanh toán.",
        "2026-12-04",
        [],
    ),
    (
        "POL_PAY_01", "payment", "Phương thức thanh toán & Thông tin chuyển khoản chính thức",
        "thanh toan, cod, chuyen khoan, so tai khoan, ngan hang, tien mat, quet qr",
        "Khách hàng có thể chọn Thanh toán tiền mặt khi nhận hàng (COD) hoặc Chuyển khoản ngân hàng chính thức của Công ty Cổ phần DT Food (STK: 56766666678 – Ngân hàng Vietcombank CN Khánh Hòa) sau khi nhân viên xác nhận đơn.",
        "2026-12-04",
        [],
    ),
    (
        "POL_HOUR_01", "store_hours", "Thông tin Liên hệ, Nhà máy & Website chính thức Siêu thị DT",
        "dia chi, o dau, gio mo cua, nha trang, khanh hoa, lien he, hotline, so dien thoai, website, sieuthidt",
        "Công ty Cổ phần DT Food (D&T Group – MST: 4201794039) vận hành Nhà máy Yến sào Duy Trang & Showroom tại Phường Bắc Nha Trang, Tỉnh Khánh Hòa. Website chính thức: sieuthidt.com | Phòng Kinh doanh: 0833.41.6868 | Điện thoại: (0258)6 53 54 55 - 0833 83 11 83 | Email: dtvietnam.k@gmail.com.",
        "2026-12-04",
        by_slug["khuon_vien/main"][:3],
    ),
    (
        "POL_CERT_01", "certifications", "Hồ sơ Chứng nhận ISO 9001, ISO 22000, HACCP, ATTP & Hữu cơ Quốc gia",
        "chung nhan, giay to, phap ly, iso, iso 9001, iso 22000, haccp, attp, huu co, organic, quacert, fda, halal, gmp, dkkd",
        "Sản phẩm của DT Food / D&T Group có đầy đủ hồ sơ pháp lý và chứng nhận chất lượng: (1) ISO 22000:2018 về An toàn thực phẩm (Số HA 765); (2) ISO 9001:2015 Quản lý chất lượng (Số HT 3775); (3) HACCP Codex Rev 2022 (Số HP 338); (4) Chứng nhận Sản phẩm Hữu cơ Việt Nam TCVN 11041 do QUACERT cấp cho vùng trồng 9,81 ha & chế biến rong nho tách nước; (5) Giấy chứng nhận ATTP số 301/2024/NNPTNT-KH cùng tiêu chuẩn FDA, GMP, HALAL.",
        "2026-12-04",
        cert_imgs,
    ),
    (
        "POL_PROC_01", "production_process", "Quy trình sản xuất Yến sào khép kín 5 công đoạn tại Nhà máy D&T",
        "quy trinh san xuat, quy trinh sx, 5 cong doan, 5 buoc, day chuyen san xuat, nha may yen, lam yen nhu the nao",
        "Quy trình sản xuất Yến sào tại Nhà máy Duy Trang (D&T Group) khép kín qua 5 công đoạn chuẩn ISO 22000 & HACCP: (1) Kiểm nghiệm nguyên liệu & vi sinh tại Phòng R&D; (2) Nghệ nhân nhặt lông yến thủ công trong phòng sạch chuẩn 5S; (3) Phối chế CIP, súc rửa - chiết rót - đóng nắp chân không tự động trên máy 3 trong 1 GOLDSEAL RCGF 24-24-8, soi dị vật đèn LED và tiệt trùng bằng Nồi hấp tiệt trùng công nghiệp (không dùng chất bảo quản độc hại); (4) Dán nhãn tự động & đóng gói hộp quà; (5) Bảo quản trên kệ pallet sàn Epoxy kháng khuẩn.",
        "2026-12-04",
        process_overview_imgs,
    ),
    (
        "POL_PROC_FEATHER", "feather_picking", "Công đoạn Sơ chế & Nhặt lông yến thủ công phòng sạch 5S",
        "nhat long yen, so che to yen, lam sach long, phong sach 5s",
        "Tổ yến nguyên chất Khánh Hòa được phân lô trong khay đậy kín và được các nghệ nhân mặc đồ bảo hộ vô trùng nhặt sạch lông, tạp chất hoàn toàn thủ công dưới đèn chiếu inox và vòi nước riêng từng bàn theo tiêu chuẩn 5S, ngăn cách với bên ngoài bằng vách kính một chiều chống nhiễm chéo.",
        "2026-12-04",
        by_slug["quy_trinh/nhat_long_yen"][:5],
    ),
    (
        "POL_RD_01", "rd_lab", "Phòng R&D và Kiểm nghiệm Vi sinh từng lô sản xuất",
        "phong rd, nghien cuu, kiem nghiem, vi sinh, tu cay vi sinh, phong thi nghiem, phong lab",
        "Phòng R&D (Khu vực Thí nghiệm) của nhà máy được trang bị Tủ cấy vi sinh luồng khí sạch một chiều LabTech, Tủ ấm vi sinh 37°C, kính hiển vi quang học, máy đo chỉ tiêu hóa lý điện tử và tủ lưu mẫu đối chứng nghiêm ngặt cho từng lô sản phẩm.",
        "2026-12-04",
        by_slug["quy_trinh/phong_rd"][:3],
    ),
    (
        "POL_PROC_MACHINE", "machinery_sterilize", "Hệ thống Máy chiết rót tự động & Nồi hấp tiệt trùng công nghiệp",
        "may moc, chiet rot, dong nap, noi hap tiet trung, tiệt trùng, chat bao quan, goldseal",
        "Khu sản xuất vận hành dây chuyền súc rửa - chiết rót định lượng - đóng nắp chân không tự động 3 trong 1 GOLDSEAL RCGF 24-24-8 tích hợp hệ thống vệ sinh CIP, băng tải đèn LED soi kiểm 100% hũ yến và Nồi hấp tiệt trùng công nghiệp công suất lớn giúp yến chín đều, giữ trọn dinh dưỡng tự nhiên mà không cần chất bảo quản độc hại.",
        "2026-12-04",
        [
            by_slug["quy_trinh/san_xuat"][1],
            by_slug["quy_trinh/san_xuat"][10],
            by_slug["quy_trinh/san_xuat"][13],
            by_slug["quy_trinh/san_xuat"][4],
            by_slug["quy_trinh/san_xuat"][7],
        ],
    ),
    (
        "POL_PROC_PACK", "packaging_warehouse", "Khu Đóng gói tự động & Hệ thống Kho bãi chuẩn ISO",
        "dong goi, dan nhan, kho bai, kho thanh pham, kho bao bi, bao quan kho",
        "Sau khi hấp tiệt trùng, hũ yến qua cửa thông phòng sạch sang máy phóng/dán nhãn cuộn tự động và đóng hộp quà. Hệ thống kho tách biệt Kho bao bì chống ẩm và Kho thành phẩm trên kệ thép nhiều tầng, đặt trên pallet nhựa cách ẩm và sàn sơn Epoxy kháng khuẩn.",
        "2026-12-04",
        by_slug["quy_trinh/dong_goi"][:3] + by_slug["quy_trinh/kho_bai"][:2],
    ),
    (
        "POL_CAMPUS_01", "campus", "Cổng chào & Khuôn viên Nhà máy Xanh Năng lượng Mặt trời",
        "cong nha may, khuon vien, nha may xanh, nang luong mat troi, dien mat troi, canh quan",
        "Nhà máy Sản xuất Yến sào - Rong biển D&T Group có cổng chào hiện đại mang biểu trưng vàng D&T Group, khuôn viên sinh thái cây xanh rộng lớn, nhà gỗ truyền thống tiếp khách và hệ thống điện năng lượng mặt trời áp mái (Solar Rooftop) phủ trên toàn bộ mái xưởng và tòa nhà điều hành.",
        "2026-12-04",
        by_slug["khuon_vien/main"][:5],
    ),
    (
        "POL_TOUR_01", "visitor_tour", "Đón đoàn Khách tham quan Nhà máy & Trải nghiệm tại Siêu thị DT",
        "khach tham quan, tham quan nha may, doan khach, du lich, sinh vien kien tap, dung thu, showroom",
        "Nhà máy D&T Group thường xuyên đón tiếp các đoàn lãnh đạo, doanh nghiệp, đoàn khách quốc tế và sinh viên Đại học/Cao đẳng đến tham quan thực tế qua hành lang kính vô trùng một chiều, kết hợp thưởng thức miễn phí yến chưng, thạch rong nho, rong nho tươi và mua sắm đặc sản niêm yết giá gốc tại Showroom Siêu thị DT. Để đặt lịch đón đoàn, anh/chị có thể bấm Gặp nhân viên hoặc liên hệ PKD 0833.41.6868.",
        "2026-12-04",
        by_slug["khach_tham_quan/main"][:6],
    ),
]

POLICY_HEADERS = [
    "policy_id",
    "topic",
    "title",
    "keywords",
    "content",
    "updated_at",
    "image_urls",
]


def write_policies_csv(target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with target_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=POLICY_HEADERS)
        w.writeheader()
        for pid, topic, title, kw, content, upd, img_list in RAW_POLICIES:
            w.writerow(
                {
                    "policy_id": pid,
                    "topic": topic,
                    "title": title,
                    "keywords": kw,
                    "content": content,
                    "updated_at": upd,
                    "image_urls": "|".join(img_list),
                }
            )


def write_image_catalog_doc(target_path: Path) -> None:
    lines = [
        "# Danh mục Tổng hợp Toàn bộ Hình ảnh Huấn luyện & Hiển thị Chatbot Siêu thị DT",
        "",
        f"- **Tổng số hình ảnh Web đã chuẩn hóa trong `frontend/media/`:** `{len(manifest_items) + 41}` ảnh (`209` ảnh gốc độ phân giải chuẩn Web `960px` + `41` ảnh đại diện trích xuất từ `Bảng giá 10_26.pdf`).",
        "- **Tự động hiển thị trực tiếp trong khung chat** kèm tính năng bấm phóng to (Lightbox chuyển ảnh Trước/Sau) và lưu giữ khi nhấn `F5` tải lại trang.",
        "",
        "---",
        "",
        "## 1. Thống kê Theo Nhóm Nguồn Dữ liệu",
        "",
        "| Nhóm dữ liệu nguồn | Thư mục con / Phân loại | Số lượng ảnh Web | Đường dẫn mẫu phục vụ trên Chatbot |",
        "| :--- | :--- | :---: | :--- |",
    ]
    for key in sorted(by_slug.keys()):
        urls = by_slug[key]
        grp, sub = key.split("/", 1)
        lines.append(f"| `{grp}` | `{sub}` | `{len(urls)}` | `{urls[0]}` |")
    lines.append("| `pricelist_thumbs` | `Bảng giá 10_26.pdf (SKU thumbnails)` | `41` | `/static/media/pricelist_thumbs/sku_row_01.jpg` |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Bảng Ánh xạ 44 Mã Sản phẩm Chính thức (`Bảng giá 10_26.pdf`) ↔ Kho Hình ảnh",
            "",
            "| STT | Mã hàng | Tên sản phẩm chính thức | Quy cách | Giá bán lẻ (VND) | Số ảnh gắn kèm | Ảnh đại diện chính (`image_url`) |",
            "| :---: | :--- | :--- | :--- | ---: | :---: | :--- |",
        ]
    )
    for idx, row in enumerate(RAW_PRODUCTS, start=1):
        code, _, name, _, _, price, unit, _, _, _, _, _, _, img_list = row
        hero = img_list[0] if img_list else "(Chưa có)"
        lines.append(
            f"| {idx} | `{code}` | {name} | {unit} | `{price:,}` | `{len(img_list)}` | `{hero}` |"
        )

    target_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_products_csv(SEED_DIR / "Products.csv")
    write_products_csv(RUNTIME_SHEETS_DIR / "Products.csv")
    write_policies_csv(SEED_DIR / "Policies_FAQ.csv")
    write_policies_csv(RUNTIME_SHEETS_DIR / "Policies_FAQ.csv")
    write_image_catalog_doc(DOCS_DIR / "DANH_MUC_HINH_ANH_CHATBOT.md")
    print(f"GENERATED PRODUCTS={len(RAW_PRODUCTS)} POLICIES={len(RAW_POLICIES)}")
