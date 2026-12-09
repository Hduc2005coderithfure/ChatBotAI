# Danh mục Tổng hợp Toàn bộ Hình ảnh Huấn luyện & Hiển thị Chatbot Siêu thị DT

- **Tổng số hình ảnh Web đã chuẩn hóa trong `frontend/media/`:** `250` ảnh (`209` ảnh gốc độ phân giải chuẩn Web `960px` + `41` ảnh đại diện trích xuất từ `Bảng giá 10_26.pdf`).
- **Tự động hiển thị trực tiếp trong khung chat** kèm tính năng bấm phóng to (Lightbox chuyển ảnh Trước/Sau) và lưu giữ khi nhấn `F5` tải lại trang.

---

## 1. Thống kê Theo Nhóm Nguồn Dữ liệu

| Nhóm dữ liệu nguồn | Thư mục con / Phân loại | Số lượng ảnh Web | Đường dẫn mẫu phục vụ trên Chatbot |
| :--- | :--- | :---: | :--- |
| `certificates_pdf` | `certificates_pdf` | `5` | `/static/media/certificates_pdf/cert_01_attp_dtfood.jpg` |
| `datachinh` | `chung_nhan_iso_haccp_attp_huu_co_giay_dkkd_giay_chung_nhan_huu_co` | `4` | `/static/media/datachinh/chung_nhan_iso_haccp_attp_huu_co_giay_dkkd_giay_chung_nhan_huu_co/chung_nhan_iso_haccp_attp_huu_co_giay_dkkd_giay_chung_nhan_huu_co_01.jpg` |
| `datachinh` | `dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi` | `7` | `/static/media/datachinh/dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi/dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi_01.jpg` |
| `datachinh` | `dtnest_che_to_yen_dtnest_che_to_yen_rong_nho` | `5` | `/static/media/datachinh/dtnest_che_to_yen_dtnest_che_to_yen_rong_nho/dtnest_che_to_yen_dtnest_che_to_yen_rong_nho_01.jpg` |
| `datachinh` | `dtnest_che_to_yen_hop_qua_che_yen_2_chen` | `5` | `/static/media/datachinh/dtnest_che_to_yen_hop_qua_che_yen_2_chen/dtnest_che_to_yen_hop_qua_che_yen_2_chen_01.jpg` |
| `datachinh` | `dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen` | `4` | `/static/media/datachinh/dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen/dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen_01.jpg` |
| `datachinh` | `dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen` | `3` | `/static/media/datachinh/dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen/dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua/dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_dong_trung_ha_thao_hu_le` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hu_le/dtnest_to_yen_chung_dong_trung_ha_thao_hu_le_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_dong_trung_ha_thao_loc` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_loc/dtnest_to_yen_chung_dong_trung_ha_thao_loc_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_duong_phen_hop_qua` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_hop_qua/dtnest_to_yen_chung_duong_phen_hop_qua_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_duong_phen_hu_le` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_hu_le/dtnest_to_yen_chung_duong_phen_hu_le_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_duong_phen_khay` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_khay/dtnest_to_yen_chung_duong_phen_khay_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_duong_phen_loc` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_loc/dtnest_to_yen_chung_duong_phen_loc_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_khong_duong_hop_qua` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_khong_duong_hop_qua/dtnest_to_yen_chung_khong_duong_hop_qua_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_khong_duong_hu_le` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_khong_duong_hu_le/dtnest_to_yen_chung_khong_duong_hu_le_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_tu_vi_hop_qua` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_tu_vi_hop_qua/dtnest_to_yen_chung_tu_vi_hop_qua_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_tu_vi_hu_le` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_tu_vi_hu_le/dtnest_to_yen_chung_tu_vi_hu_le_01.jpg` |
| `datachinh` | `dtnest_to_yen_chung_tu_vi_loc` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_tu_vi_loc/dtnest_to_yen_chung_tu_vi_loc_01.jpg` |
| `datachinh` | `dtnest_yen_tho_800g` | `4` | `/static/media/datachinh/dtnest_yen_tho_800g/dtnest_yen_tho_800g_01.jpg` |
| `datachinh` | `khanest_to_yen_chung_duong_phen_hop_qua` | `2` | `/static/media/datachinh/khanest_to_yen_chung_duong_phen_hop_qua/khanest_to_yen_chung_duong_phen_hop_qua_01.jpg` |
| `datachinh` | `khanest_to_yen_chung_duong_phen_hu_le` | `5` | `/static/media/datachinh/khanest_to_yen_chung_duong_phen_hu_le/khanest_to_yen_chung_duong_phen_hu_le_01.jpg` |
| `datachinh` | `khanest_to_yen_chung_duong_phen_loc` | `2` | `/static/media/datachinh/khanest_to_yen_chung_duong_phen_loc/khanest_to_yen_chung_duong_phen_loc_01.jpg` |
| `datachinh` | `okinawa_thach_mem_rong_nho_4_vi` | `5` | `/static/media/datachinh/okinawa_thach_mem_rong_nho_4_vi/okinawa_thach_mem_rong_nho_4_vi_01.jpg` |
| `datachinh` | `okinawa_thach_rong_nho_3_vi` | `9` | `/static/media/datachinh/okinawa_thach_rong_nho_3_vi/okinawa_thach_rong_nho_3_vi_01.jpg` |
| `datachinh` | `rong_nho_tach_nuoc_khasea` | `6` | `/static/media/datachinh/rong_nho_tach_nuoc_khasea/rong_nho_tach_nuoc_khasea_01.jpg` |
| `datachinh` | `rong_nho_tach_nuoc_okinawa_hop_100gr` | `6` | `/static/media/datachinh/rong_nho_tach_nuoc_okinawa_hop_100gr/rong_nho_tach_nuoc_okinawa_hop_100gr_01.jpg` |
| `datachinh` | `rong_nho_tach_nuoc_okinawa_hop_240gr` | `4` | `/static/media/datachinh/rong_nho_tach_nuoc_okinawa_hop_240gr/rong_nho_tach_nuoc_okinawa_hop_240gr_01.jpg` |
| `datachinh` | `rong_nho_tach_nuoc_okinawa_tui_zip_100gr` | `4` | `/static/media/datachinh/rong_nho_tach_nuoc_okinawa_tui_zip_100gr/rong_nho_tach_nuoc_okinawa_tui_zip_100gr_01.jpg` |
| `datachinh` | `tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le` | `5` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le_01.jpg` |
| `datachinh` | `tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay` | `3` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay_01.jpg` |
| `datachinh` | `tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc` | `3` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc_01.jpg` |
| `datachinh` | `tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le` | `5` | `/static/media/datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le/tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le_01.jpg` |
| `datachinh` | `tpbs_dtnest_yen_sua_danh_cho_tre_em_khay` | `3` | `/static/media/datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_khay/tpbs_dtnest_yen_sua_danh_cho_tre_em_khay_01.jpg` |
| `datachinh` | `tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le` | `6` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le_01.jpg` |
| `datachinh` | `tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc` | `3` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc_01.jpg` |
| `datachinh` | `tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le` | `5` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le_01.jpg` |
| `datachinh` | `tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc` | `3` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc_01.jpg` |
| `khach_tham_quan` | `main` | `11` | `/static/media/khach_tham_quan/main/main_01.jpg` |
| `khuon_vien` | `main` | `5` | `/static/media/khuon_vien/main/main_01.jpg` |
| `quy_trinh` | `dong_goi` | `4` | `/static/media/quy_trinh/dong_goi/dong_goi_01.jpg` |
| `quy_trinh` | `kho_bai` | `2` | `/static/media/quy_trinh/kho_bai/kho_bai_01.jpg` |
| `quy_trinh` | `nhat_long_yen` | `5` | `/static/media/quy_trinh/nhat_long_yen/nhat_long_yen_01.jpg` |
| `quy_trinh` | `phong_rd` | `3` | `/static/media/quy_trinh/phong_rd/phong_rd_01.jpg` |
| `quy_trinh` | `san_xuat` | `15` | `/static/media/quy_trinh/san_xuat/san_xuat_01.jpg` |
| `pricelist_thumbs` | `Bảng giá 10_26.pdf (SKU thumbnails)` | `41` | `/static/media/pricelist_thumbs/sku_row_01.jpg` |

---

## 2. Bảng Ánh xạ 44 Mã Sản phẩm Chính thức (`Bảng giá 10_26.pdf`) ↔ Kho Hình ảnh

| STT | Mã hàng | Tên sản phẩm chính thức | Quy cách | Giá bán lẻ (VND) | Số ảnh gắn kèm | Ảnh đại diện chính (`image_url`) |
| :---: | :--- | :--- | :--- | ---: | :---: | :--- |
| 1 | `KN-YDP70` | KhaNest - Yến chưng đường phèn 70ml | Hũ 70ml | `37,000` | `5` | `/static/media/datachinh/khanest_to_yen_chung_duong_phen_hu_le/khanest_to_yen_chung_duong_phen_hu_le_01.jpg` |
| 2 | `KN-YDP70L6` | KhaNest - Lốc yến chưng đường phèn (6 hũ) | Lốc 6 hũ | `216,000` | `2` | `/static/media/datachinh/khanest_to_yen_chung_duong_phen_loc/khanest_to_yen_chung_duong_phen_loc_01.jpg` |
| 3 | `KN-YDP70HQ` | KhaNest - Hộp quà yến chưng đường phèn (6 hũ) | Hộp quà 6 hũ | `240,000` | `2` | `/static/media/datachinh/khanest_to_yen_chung_duong_phen_hop_qua/khanest_to_yen_chung_duong_phen_hop_qua_01.jpg` |
| 4 | `KN-YKT70` | KhaNest - Yến chưng dành cho trẻ em Taurine + Lysine 70ml | Hũ 70ml | `38,000` | `5` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_hu_le_01.jpg` |
| 5 | `KN-YKT70L6` | KhaNest - Lốc yến chưng dành cho trẻ em Taurine + Lysine (6 hũ) | Lốc 6 hũ | `228,000` | `3` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc/tpbs_khanest_to_yen_chung_danh_cho_tre_em_taurin_lysine_loc_01.jpg` |
| 6 | `KN-YKC70` | KhaNest - Yến chưng dành cho trẻ em Canxi 70ml | Hũ 70ml | `38,000` | `5` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_hu_le_01.jpg` |
| 7 | `KN-YKC70L6` | KhaNest - Lốc yến chưng dành cho trẻ em Canxi (6 hũ) | Lốc 6 hũ | `228,000` | `3` | `/static/media/datachinh/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc/tpbs_khanest_to_yen_chung_danh_cho_tre_em_canxi_loc_01.jpg` |
| 8 | `DT-YDP70` | DTNest - Yến chưng đường phèn 70ml | Hũ 70ml | `45,000` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_hu_le/dtnest_to_yen_chung_duong_phen_hu_le_01.jpg` |
| 9 | `DT-YDP70C` | DTNest - Khay màng co yến chưng đường phèn (6 hũ) | Khay 6 hũ | `254,000` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_khay/dtnest_to_yen_chung_duong_phen_khay_01.jpg` |
| 10 | `DT-YDP70L6` | DTNest - Lốc yến chưng đường phèn (6 hũ) | Lốc 6 hũ | `264,000` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_loc/dtnest_to_yen_chung_duong_phen_loc_01.jpg` |
| 11 | `DT-YDP70HQ` | DTNest - Hộp quà yến chưng đường phèn (6 hũ) | Hộp quà 6 hũ | `290,000` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_duong_phen_hop_qua/dtnest_to_yen_chung_duong_phen_hop_qua_01.jpg` |
| 12 | `DT-YK70` | DTNest - Yến chưng dành cho trẻ em 70ml | Hũ 70ml | `46,000` | `5` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_hu_le_01.jpg` |
| 13 | `DT-YK70C` | DTNest - Khay màng co yến chưng dành cho trẻ em (6 hũ) | Khay 6 hũ | `266,000` | `3` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_khay_01.jpg` |
| 14 | `DT-YK70L6` | DTNest - Lốc yến chưng dành cho trẻ em (6 hũ) | Lốc 6 hũ | `276,000` | `3` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc_01.jpg` |
| 15 | `DT-YK70HQ` | DTNest - Hộp quà yến chưng dành cho trẻ em (6 hũ) | Hộp quà 6 hũ | `296,000` | `3` | `/static/media/datachinh/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc/tpbs_dtnest_to_yen_chung_danh_cho_tre_em_loc_01.jpg` |
| 16 | `DT-YKD70` | DTNest - Yến chưng không đường 70ml | Hũ 70ml | `45,000` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_khong_duong_hu_le/dtnest_to_yen_chung_khong_duong_hu_le_01.jpg` |
| 17 | `DT-YKD70HQ` | DTNest - Hộp quà yến chưng không đường (6 hũ) | Hộp quà 6 hũ | `290,000` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_khong_duong_hop_qua/dtnest_to_yen_chung_khong_duong_hop_qua_01.jpg` |
| 18 | `DT-YTV70` | DTNest - Yến chưng đường phèn tứ vị 70ml | Hũ 70ml | `50,000` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_tu_vi_hu_le/dtnest_to_yen_chung_tu_vi_hu_le_01.jpg` |
| 19 | `DT-YTV70L6` | DTNest - Lốc yến chưng đường phèn tứ vị (6 hũ) | Lốc 6 hũ | `300,000` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_tu_vi_loc/dtnest_to_yen_chung_tu_vi_loc_01.jpg` |
| 20 | `DT-YTV70HQ` | DTNest - Hộp quà yến chưng đường phèn tứ vị (6 hũ) | Hộp quà 6 hũ | `320,000` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_tu_vi_hop_qua/dtnest_to_yen_chung_tu_vi_hop_qua_01.jpg` |
| 21 | `DT-YDT70` | DTNest - Yến chưng đông trùng hạ thảo 70ml | Hũ 70ml | `60,000` | `5` | `/static/media/datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hu_le/dtnest_to_yen_chung_dong_trung_ha_thao_hu_le_01.jpg` |
| 22 | `DT-YDT70L6` | DTNest - Lốc yến đông trùng hạ thảo (6 hũ) | Lốc 6 hũ | `360,000` | `3` | `/static/media/datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_loc/dtnest_to_yen_chung_dong_trung_ha_thao_loc_01.jpg` |
| 23 | `DT-YDT70HQ` | DTNest - Hộp quà yến đông trùng hạ thảo (6 hũ) | Hộp quà 6 hũ | `380,000` | `4` | `/static/media/datachinh/dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua/dtnest_to_yen_chung_dong_trung_ha_thao_hop_qua_01.jpg` |
| 24 | `DT-STK70` | DTNest - TPBS Sữa yến dành cho trẻ em 70ml | Hũ 70ml | `60,000` | `5` | `/static/media/datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le/tpbs_dtnest_yen_sua_danh_cho_tre_em_hu_le_01.jpg` |
| 25 | `DT-STK70C4` | DTNest - Khay màng co TPBS Sữa yến dành cho trẻ em (4 hũ) | Khay 4 hũ | `230,000` | `3` | `/static/media/datachinh/tpbs_dtnest_yen_sua_danh_cho_tre_em_khay/tpbs_dtnest_yen_sua_danh_cho_tre_em_khay_01.jpg` |
| 26 | `DT-YT800` | DTNest - Yến tươi thố 800g | Thố 800g | `1,200,000` | `4` | `/static/media/datachinh/dtnest_yen_tho_800g/dtnest_yen_tho_800g_01.jpg` |
| 27 | `DT-RT100` | Okinawa - Rong nho tách nước (Gói zip 100g) | Gói zip 100g | `70,000` | `4` | `/static/media/datachinh/rong_nho_tach_nuoc_okinawa_tui_zip_100gr/rong_nho_tach_nuoc_okinawa_tui_zip_100gr_01.jpg` |
| 28 | `DT-RH100` | Okinawa - Rong nho tách nước 100gr (Hộp 5 gói) | Hộp 100g (5 gói) | `85,000` | `5` | `/static/media/datachinh/rong_nho_tach_nuoc_okinawa_hop_100gr/rong_nho_tach_nuoc_okinawa_hop_100gr_01.jpg` |
| 29 | `DT-RH240` | Okinawa - Rong nho tách nước 240gr (Hộp 12 gói) | Hộp 240g (12 gói) | `190,000` | `4` | `/static/media/datachinh/rong_nho_tach_nuoc_okinawa_hop_240gr/rong_nho_tach_nuoc_okinawa_hop_240gr_01.jpg` |
| 30 | `KS-RN100` | Khasea - Rong nho tách nước Khánh Hòa | Hộp tiêu chuẩn | `75,000` | `5` | `/static/media/datachinh/rong_nho_tach_nuoc_khasea/rong_nho_tach_nuoc_khasea_01.jpg` |
| 31 | `TTRN` | Okinawa - Thạch thanh rong nho 3 vị (15 cây/Hộp) | Hộp 15 cây | `70,000` | `5` | `/static/media/datachinh/okinawa_thach_rong_nho_3_vi/okinawa_thach_rong_nho_3_vi_01.jpg` |
| 32 | `TTRN500` | Okinawa - Thạch thanh rong nho túi lưới 500gr | Túi 500g | `60,000` | `0` | `(Chưa có)` |
| 33 | `TTRN1000` | Okinawa - Thạch thanh rong nho túi lưới 1000gr | Túi 1000g | `120,000` | `0` | `(Chưa có)` |
| 34 | `TM4V` | Okinawa - Thạch mềm rong nho 4 vị (12 gói/Hộp) | Hộp 12 gói | `216,000` | `5` | `/static/media/datachinh/okinawa_thach_mem_rong_nho_4_vi/okinawa_thach_mem_rong_nho_4_vi_01.jpg` |
| 35 | `CYRN` | DTNest - Chè Yến Rong nho (Chén) | Chén tiêu chuẩn | `110,000` | `5` | `/static/media/datachinh/dtnest_che_to_yen_dtnest_che_to_yen_rong_nho/dtnest_che_to_yen_dtnest_che_to_yen_rong_nho_01.jpg` |
| 36 | `CYNV` | DTNest - Chè Yến Ngũ vị (Chén) | Chén tiêu chuẩn | `110,000` | `5` | `/static/media/datachinh/dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi/dtnest_che_to_yen_dtnest_che_to_yen_ngu_vi_01.jpg` |
| 37 | `CYH2` | DTNest - Hộp 2 chè yến cao cấp (1 rong nho, 1 ngũ vị) | Hộp quà 2 chén | `250,000` | `5` | `/static/media/datachinh/dtnest_che_to_yen_hop_qua_che_yen_2_chen/dtnest_che_to_yen_hop_qua_che_yen_2_chen_01.jpg` |
| 38 | `CYH4` | DTNest - Hộp chè yến cao cấp 4 chén (2 rong nho, 2 ngũ vị) | Hộp quà 4 chén | `480,000` | `4` | `/static/media/datachinh/dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen/dtnest_che_to_yen_hop_qua_che_yen_cao_cap_4_chen_01.jpg` |
| 39 | `HCYTT` | DTNest - Hộp chè yến cao cấp Premium (2 rong nho, 2 ngũ vị) | Hộp Premium 4 chén | `600,000` | `3` | `/static/media/datachinh/dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen/dtnest_che_to_yen_hop_qua_che_yen_premium_4_chen_01.jpg` |
| 40 | `BJVD` | Baby Joy - Nước trái cây yến sào rong nho (Vị Dâu) | Hộp tiêu chuẩn | `300,000` | `1` | `/static/media/pricelist_thumbs/sku_row_37.jpg` |
| 41 | `BJVDL` | Baby Joy - Nước trái cây yến sào rong nho (Vị Dưa lưới) | Hộp tiêu chuẩn | `300,000` | `1` | `/static/media/pricelist_thumbs/sku_row_38.jpg` |
| 42 | `BJVX` | Baby Joy - Nước trái cây yến sào rong nho (Vị Xoài) | Hộp tiêu chuẩn | `300,000` | `1` | `/static/media/pricelist_thumbs/sku_row_39.jpg` |
| 43 | `BJVV` | Baby Joy - Nước trái cây yến sào rong nho (Vị Vải) | Hộp tiêu chuẩn | `300,000` | `1` | `/static/media/pricelist_thumbs/sku_row_40.jpg` |
| 44 | `BJVVQ` | Baby Joy - Nước trái cây yến sào rong nho (Vị Việt quất) | Hộp tiêu chuẩn | `300,000` | `1` | `/static/media/pricelist_thumbs/sku_row_41.jpg` |
