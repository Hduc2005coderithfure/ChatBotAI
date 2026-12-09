# Hướng dẫn Cập nhật Dữ liệu Sản phẩm & Chính sách – Siêu thị DT

Tài liệu này hướng dẫn các thành viên trong nhóm cập nhật dữ liệu mẫu (trên `seed/*.csv`, `data/sheets/*.csv` hoặc trực tiếp trên Google Sheets) mà không làm sai lệch logic tra cứu và chốt đơn.

---

## 1. Nơi Lưu Dữ liệu Theo Chế độ Chạy

- **Chế độ `ORCHESTRATOR_MODE=local`:**
  - Dữ liệu gốc (lưu trong Git): thư mục `seed/`.
  - Dữ liệu đang chạy thực tế: thư mục `data/sheets/`. Hệ thống đọc trực tiếp `data/sheets/Products.csv` và `data/sheets/Policies_FAQ.csv` ở mỗi lượt hỏi/xác nhận đơn nên **sửa file và lưu lại là có hiệu lực ngay lập tức**, không cần khởi động lại server.
- **Chế độ `ORCHESTRATOR_MODE=n8n`:**
  - Cập nhật trực tiếp trên 4 tab của Google Spreadsheet (`Products`, `Policies_FAQ`, `Orders`, `Support`).

---

## 2. Quy tắc Cập nhật Tab `Products`

| Cột | Quy tắc bắt buộc | Ví dụ đúng | Ví dụ sai (cần tránh) |
| :--- | :--- | :--- | :--- |
| `product_code` | Duy nhất, viết in hoa theo mẫu `SP` + 3 chữ số | `SP017` | `sp 17`, trùng `SP001` |
| `product_name` | Tên đầy đủ kèm quy cách đóng gói | `Hạt hạnh nhân rang bơ DT 250g` | Để trống |
| `category` | Dùng thống nhất nhóm danh mục để lọc chính xác | `Thực phẩm dinh dưỡng` | Đặt mỗi dòng một tên nhóm tùy hứng |
| `keywords` | Các từ đồng nghĩa/nhu cầu ngăn cách bởi dấu phẩy | `hanh nhan, an vat, hat dinh duong` | Để trống hoàn toàn |
| `price_vnd` | **Số nguyên dương VND**, không ghi dấu chấm hay chữ `đ` | `125000` | `125.000đ`, `125k` |
| `in_stock` | Ghi rõ `TRUE` (còn hàng) hoặc `FALSE` (tạm hết hàng) | `TRUE` | `Còn`, `1`, `Yes` |
| `published_benefits` | **Chỉ ghi công dụng thực phẩm đã công bố trên nhãn**, tuyệt đối không ghi tác dụng điều trị/chữa bệnh | `Bổ sung chất xơ và năng lượng cho bữa phụ` | `Chữa khỏi tiểu đường, trị mất ngủ` |
| `ingredients`, `usage_guide`, `storage_guide` | Ghi rõ thông tin bao bì; nếu chưa có dữ liệu thì để trống `""` để bot tự báo thiếu và mời gặp nhân viên | `Bảo quản nơi khô ráo dưới 28°C` | Tự suy đoán khi chưa có nhãn |

---

## 3. Quy tắc Cập nhật Tab `Policies_FAQ`

- Mỗi chính sách có `policy_id` duy nhất (ví dụ `POL_SHIP_03`, `POL_VIP_01`).
- Cột `keywords` nên chứa các cụm từ khách hay hỏi bằng văn nói (ví dụ: `doi tra, hoan tien, hang loi, giao sai`).
- Cột `content` viết ngắn gọn 1–3 câu, nêu rõ điều kiện áp dụng và mốc thời gian/số tiền cụ thể.

---

## 4. Lưu ý Quan trọng Với Tab `Orders` và `Support`

1. **Không xóa dòng tiêu đề (Header)** ở dòng số 1 của cả 4 tab.
2. **Giữ số `0` đầu của số điện thoại:** Trên Google Sheets, luôn định dạng cột `customer_phone` (`Orders`) và `customer_contact` (`Support`) là **Plain text**.
3. **Cách thực hiện kịch bản đổi giá ngay trước khi xác nhận đơn:**
   - Bước 1: Trên Website, nhắn đặt `2 hộp SP001` kèm họ tên, SĐT, địa chỉ để hiện thẻ **Đơn hàng nháp** (`65.000đ x 2 = 130.000đ`, chưa bấm xác nhận).
   - Bước 2: Mở `data/sheets/Products.csv` (hoặc tab `Products` trên Google Sheets), đổi `price_vnd` của `SP001` từ `65000` thành `72000` rồi lưu lại.
   - Bước 3: Quay lại Website bấm **"Xác nhận đặt hàng"** → Hệ thống lập tức phát hiện giá mới, chuyển thẻ sang màu vàng cảnh báo (`v2`, tổng mới `144.000đ`) và chưa ghi vào `Orders` cho tới khi khách xác nhận lại!
