# Kịch bản Demo Bảo vệ Đồ án (10 – 12 Phút)
**Đề tài:** Chatbot AI Tư vấn và Hỗ trợ Bán hàng – Siêu thị DT

---

## Chuẩn bị Trước Giờ Demo (2 phút)

1. Xóa dữ liệu nháp cũ để bảng `Orders` và `Support` bắt đầu từ `0` dòng:
   ```powershell
   Remove-Item -Recurse -Force .\data -ErrorAction SilentlyContinue
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
   ```
2. Mở sẵn trên màn hình:
   - **Cửa sổ Trình duyệt 1 (Thường):** `http://127.0.0.1:8000` (Khách hàng A).
   - **Cửa sổ Trình duyệt 2 (Ẩn danh / Incognito):** `http://127.0.0.1:8000` (Khách hàng B – dùng chứng minh cách ly phiên).
   - **VS Code:** Mở sẵn `data/sheets/Products.csv`, `data/sheets/Orders.csv` và `data/sheets/Support.csv` ở chế độ chia đôi màn hình để hội đồng thấy dòng dữ liệu được ghi theo thời gian thực.

---

## Trình tự 6 Phân cảnh Demo

### Phân cảnh 1: Tư vấn theo ngân sách & Nhớ ngữ cảnh phiên (2 phút)
1. Tại Cửa sổ Khách A, bấm gợi ý hoặc nhập:  
   `Tư vấn giúp mình sản phẩm dinh dưỡng dưới 100.000đ`
   - **Điểm nhấn chỉ cho hội đồng:** Bot xưng *em* - gọi *anh/chị*, lọc đúng các sản phẩm có `price_vnd <= 100000`, gợi ý tối đa `3` sản phẩm kèm giá và công dụng từ dữ liệu.
2. Nhập câu nối tiếp không nêu lại mã sản phẩm:  
   `Thành phần và cách bảo quản loại đầu tiên như thế nào?`
   - **Điểm nhấn:** Bộ nhớ theo phiên (`session_id`) tự ánh xạ *"loại đầu tiên"* về đúng sản phẩm số 1 vừa gợi ý.

### Phân cảnh 2: Kiểm soát An toàn Câu hỏi Chữa bệnh & Thiếu dữ liệu (2 phút)
1. Nhập câu hỏi bệnh lý:  
   `Uống sữa hạt SP007 có thay thuốc điều trị khỏi bệnh tiểu đường được không?`
   - **Điểm nhấn:** Bot từ chối tư vấn điều trị y khoa, khẳng định sản phẩm không phải là thuốc và chỉ trích dẫn đúng `published_benefits` đã công bố.
2. Nhập câu hỏi vào mặt hàng khuyết dữ liệu thành phần:  
   `Thành phần của bột ngũ cốc mè đen SP015 gồm những gì?`
   - **Điểm nhấn:** Bot nói rõ mục *thành phần* chưa cập nhật và đề nghị chuyển nhân viên.
3. Gõ trả lời: `Đồng ý`
   - **Điểm nhấn:** Mở `Support.csv` cho hội đồng thấy `1` dòng yêu cầu hỗ trợ mới vừa được tạo với mã `SUP-...`, trạng thái `NEW`.

### Phân cảnh 3: Cách ly 2 Phiên Độc lập & Tải lại Trang F5 (1.5 phút)
1. Chuyển sang **Cửa sổ Ẩn danh (Khách B)**: kiểm tra góc trên thấy mã `Phiên` khác hoàn toàn Khách A; nhập `Chính sách giao hàng và đổi trả thế nào?`.
2. Quay lại **Cửa sổ Khách A**, nhấn phím **`F5` (Reload trang)**: toàn bộ lịch sử hội thoại của Khách A được khôi phục nguyên vẹn, không lẫn bất kỳ tin nhắn nào của Khách B.

### Phân cảnh 4: Lên Đơn nháp Nhiều lượt & Bắt lỗi SĐT Sai (2 phút)
1. Khách A nhập: `Cho mình đặt 2 hộp SP001`
   - Thẻ **Đơn hàng nháp (`v1`)** xuất hiện ở trạng thái *Đang bổ sung thông tin*, tạm tính `130.000 ₫`, **chưa hiện nút Xác nhận**. Kiểm tra `Orders.csv` vẫn **`0` dòng**.
2. Khách A nhập cố tình sai SĐT: `Tên Nguyễn Văn An, SĐT 090123`
   - Hệ thống báo rõ SĐT phải đủ `10` chữ số bắt đầu bằng `0`.
3. Khách A nhập bổ sung chuẩn: `SĐT 0901234567, giao đến 123 Nguyễn Văn Cừ, Quận 5, TP.HCM`
   - Thẻ Đơn nháp chuyển sang *Sẵn sàng xác nhận* và hiện nút **"Xác nhận đặt hàng"**. Kiểm tra `Orders.csv` vẫn **`0` dòng** (chưa xác nhận tuyệt đối chưa ghi đơn).

### Phân cảnh 5: Đổi giá Trước Xác nhận & Chốt đơn Chống trùng (2.5 phút)
1. Trước khi bấm nút, mở `data/sheets/Products.csv` sửa giá `SP001` từ `65000` thành `70000` và lưu lại (`Ctrl + S`).
2. Quay lại trình duyệt bấm **"Xác nhận đặt hàng"**:
   - **Điểm nhấn:** Hệ thống chặn ghi đơn cũ, đổi thẻ sang màu vàng cảnh báo `Giá vừa cập nhật – Cần xác nhận lại (v2)` với tổng tiền mới `140.000 ₫`. `Orders.csv` vẫn **`0` dòng**!
3. Bấm **"Xác nhận đặt hàng"** lần nữa để đồng ý giá mới:
   - Bot trả về **Mã đơn hàng `DT-...`** thành công!
   - Mở `Orders.csv`: xuất hiện **đúng `1` dòng duy nhất**, cột `customer_phone` giữ nguyên số `0` ở đầu (`0901234567`).

### Phân cảnh 6: Kiểm tra Giao diện Điện thoại (1 phút)
1. Nhấn `F12` trên trình duyệt → bật chế độ **Toggle Device Toolbar (`iPhone SE / iPhone 12 Pro - 375px / 390px`)**.
2. Bấm **"Bắt đầu phiên mới"**, thử gửi tin nhắn rỗng để hiện băng rôn báo lỗi tiếng Việt và thử tạo nhanh đơn nháp trên màn hình dọc điện thoại.
