# Kế hoạch tối ưu hóa bộ não local – Siêu thị DT (18/12/2026)

## Mục tiêu
Local (FastAPI, không gọi AI) tự xử lý trọn luồng tư vấn → đặt đơn → chốt đơn. Gemini/Qwen chỉ còn trả lời câu tư vấn mở. n8n vẫn bật để ghi đơn lên Google Sheet.

| Chỉ số | Hiện tại | Mốc cần đạt |
|---|---|---|
| 38 kịch bản đặt đơn (chạy local) | 13 Đạt | ≥ 32 Đạt |
| 176 biến thể (chạy local) | 41 Đạt | ≥ 140 Đạt |
| Câu "ngoài chuyên môn" khi đang có đơn | 45 lượt | 0 |
| Tỷ lệ lượt local tự trả lời trên server thật | 16/103 (~15%) | ≥ 70% |

Nguồn số liệu: `docs/kiem_thu/luong4_local_toan_bo_2026-12-18.json`, `luong4_bien_the_chay_lai_2026-12-18.json`.

## Thứ tự tầng của local (sửa đúng tầng)
1. `try_handle_catalog_cart_turn` (mvp_engine.py): thao tác giỏ/đơn.
2. Câu mẫu: curated_answers.py, promo_answers.py, diabetes_answers.py, followup_answers.py.
3. Tầng 1: `seed/Policies_FAQ.csv` + `seed/context_rules.json`.
4. Engine local: mvp_engine.py + catalog_lookup.py.
5. Chỉ khi tất cả bỏ qua mới gọi n8n → Gemini (→ Qwen → local).

Mỗi câu trả về có `integration_mode`. Đây là chỉ dẫn câu đang đi vào tầng nào.

## Các giai đoạn

### GĐ0 – Bộ đo cố định (0,5 giờ)
- `scripts/test_luong4_local.py`: tạo app `ORCHESTRATOR_MODE=local` trong bộ nhớ, chạy 38 kịch bản + 176 biến thể, chấm theo seed, in Đạt/Tạm đạt/Lỗi và so với lần chạy trước. Chạy dưới 1 phút, không tốn lượt AI, không ghi Sheet.
- Quy tắc: sau mỗi sửa, số Đạt không giảm, pytest phải xanh.

### GĐ1 – Nhận thông tin khách, chốt được đơn (2 giờ) – 30 ca lỗi
- Tách tên / SĐT / địa chỉ từ một câu không nhãn ("Nguyen Van A, 0911111111, 12 Tran Phu, Nha Trang").
- SĐT không đủ 10 số thì báo lại. Đơn trống thì không mời bấm xác nhận.
- Sửa: `_extract_unlabeled_contact`, `_extract_shipping_address` (mvp_engine.py).
- Đo: S22, S24, S36, S37, RLEAK, RLEAK2.

### GĐ2 – Câu hỏi về đơn đang có (2 giờ) – 45 lượt "ngoài chuyên môn"
- Khi phiên có đơn nháp: "xem đơn", "đơn còn gì", "tổng bao nhiêu", "có tặng gì", "lấy 3", "áp mã …" phải vào nhánh đơn hàng, trước bộ lọc ngoài lề.
- Mã giảm giá: áp qua promotions_engine rồi báo tổng mới (không nhắc mã trong câu chủ động).
- Đo: S05, S06, S07, S11, S12, S13, S25, S28.

### GĐ3 – Chọn đúng sản phẩm và quy cách (3–4 giờ) – 46 ca lỗi
- Giữ dòng khách nói (DTNest ≠ KhaNest) và `active_product`.
- Khớp quy cách: hũ / lốc / khay / hộp quà / chén / hộp 4 chén. "500 hũ" giữ là hũ.
- "Đổi sang X" thì thay món, giữ số lượng.
- "Rẻ nhất" là hũ rẻ nhất còn hàng. Có ngân sách thì chỉ gợi ý món ≤ ngân sách.
- Loại đã chọn trước ("canxi") phải giữ khi khách nói "lấy 1 lốc".
- Sửa: catalog_lookup.py (điểm khớp tên/quy cách), mvp_engine.py (`_extract_item_requests`, nhánh đổi món).
- Đo: S01, S02, S10, S16, S17, S18, S32, S33, S35.

### GĐ4 – Từ lóng, số bằng chữ, nhiều món một câu (1–2 giờ) – 16 ca
- `seed/context_rules.json`: thêm hok, nhìu, đp, hq, lốt, thàng, hủ…
- Số bằng chữ: một … mười, chục, hai chục, hai mươi.
- Tách "2 hộp A, 1 thố B, 3 hũ C" thành 3 món. Câu mẫu "quà cho bé" không chặn câu đặt hàng.
- Đo: S08, S29 + biến thể.

### GĐ5 – Vòng tự học có kiểm duyệt (1 giờ, sau PR 29)
- Câu local bỏ qua mà phải gọi AI: ghi vào /admin (câu khách, tầng, câu AI trả lời).
- Nhân viên duyệt rồi mới thêm vào FAQ / context_rules / câu mẫu. Không tự chép lời AI thành dữ liệu (AGENTS.md).
- Mỗi tuần lấy các câu đã duyệt đưa vào bộ đo GĐ0.

### GĐ6 – Kiểm tra trọn vòng trên server thật (0,5 giờ)
- Sau khi merge: khởi động lại server (n8n bật), gửi khoảng 20 câu đại diện, cách nhau 10 giây.
- 1 đơn test chốt trọn vòng để xác nhận n8n ghi đúng lên Sheet, rồi xóa đơn test.
- Đo tỷ lệ lượt local tự trả lời.

## Việc cần chủ shop quyết
- POL_CTX_BULK_PACK ("chưa có ưu đãi 3 hộp quà") mâu thuẫn KM_HOPQUA_COMBO3. Cần chốt nội dung đúng.
- Xóa đơn test DT-20261218-D33007.
- Qwen: đã bật trong .env, cần khởi động lại server để có hiệu lực.

## Cách làm
- Mỗi giai đoạn 1 nhánh `claude/…`, 1 PR, có test hồi quy trong file test sẵn có. duc tự merge.
- Không sửa workflow n8n, không đụng .env, data/.
- Tổng: khoảng 1,5–2 ngày.
