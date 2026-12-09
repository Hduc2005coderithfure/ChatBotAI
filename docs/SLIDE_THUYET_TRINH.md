# Nội dung Slide Thuyết trình Báo cáo Đồ án (10 Slides)
**Chủ đề:** Thiết kế & Triển khai Chatbot AI Tư vấn và Hỗ trợ Bán hàng – Siêu thị DT

---

## Slide 1: Trang bìa
- **Tên đề tài:** Chatbot AI Tư vấn và Hỗ trợ Bán hàng – Siêu thị DT
- **Công nghệ cốt lõi:** HTML/CSS/JS • Python FastAPI • n8n Workflow • Google Gemini • PostgreSQL • Google Sheets
- **Thông tin nhóm thực hiện & Giảng viên hướng dẫn**

---

## Slide 2: Bài toán Thực tế & Mục tiêu MVP
- **Nỗi đau tại siêu thị vừa & nhỏ:** Khách hỏi lặp lại về giá, thành phần, cách bảo quản, phí ship ngoài giờ hành chính; nhân viên dễ sót đơn hoặc tư vấn sai giá khi cập nhật bảng giá.
- **Mục tiêu MVP:**
  - Tư vấn tự động 24/7 dựa trên dữ liệu chuẩn xác (không tự bịa giá, không tư vấn chữa bệnh).
  - Thu thập đơn nháp có kiểm tra tính hợp lệ và chỉ ghi đơn khi khách bấm xác nhận rõ ràng.
  - Chuyển tiếp yêu cầu khó/khiếu nại sang hàng đợi nhân viên (`Support`).

---

## Slide 3: Kiến trúc Tổng thể Hệ thống
- Luồng đi chuẩn: `Website → FastAPI → n8n Webhook POST → Nghiệp vụ (Gemini / Postgres / Sheets) → Respond to Webhook → FastAPI → Website`.
- **Vai trò phân lớp rõ ràng:**
  - **Website:** Giao diện tiếng Việt responsive, hiển thị thẻ đơn nháp & nút xác nhận.
  - **FastAPI:** Cấp/xác thực phiên (`HttpOnly` cookie), giới hạn tần suất (`429`), che giấu thông tin xác thực nội bộ (`X-Internal-Token`) và kiểm soát timeout (`504`).
  - **n8n:** Điều phối phân nhánh nghiệp vụ và quản lý khóa API tập trung trong Credential Store.

---

## Slide 4: Chiến lược Tra cứu Có cấu trúc & Kiểm soát AI
- **Vì sao chọn Tra cứu có cấu trúc cho MVP?**
  - Chính xác tuyệt đối với bài toán lọc số nguyên ngân sách (`<= 100.000đ`, `dưới 200k`) và mã hàng `SPxxx`.
  - Dễ kiểm chứng, chi phí thấp, nhân viên siêu thị sửa Google Sheets là cập nhật ngay.
- **Rào chắn an toàn cho AI Agent:**
  - Gợi ý tối đa `3` sản phẩm còn hàng kèm lý do từ dữ liệu.
  - Báo rõ trường bị khuyết (ví dụ thiếu thành phần) thay vì suy đoán.
  - Câu hỏi bệnh lý: khẳng định không phải là thuốc và từ chối tư vấn điều trị.

---

## Slide 5: Thiết kế Cơ sở Dữ liệu Kép (PostgreSQL + Google Sheets)
- **PostgreSQL (Trạng thái thời gian thực & giao dịch nguyên tử):**
  - `sessions`, `chat_messages`: cách ly tuyệt đối giữa các khách, khôi phục tức thì khi bấm `F5`.
  - `n8n_chat_histories`: bộ nhớ ngữ cảnh hội thoại cho AI Agent theo `session_id`.
  - `draft_orders`: quản lý phiên bản `version` và khóa đồng thời `SELECT ... FOR UPDATE`.
- **Google Sheets (4 Tab vận hành cho nhân viên siêu thị):**
  - Đọc: `Products`, `Policies_FAQ`.
  - Ghi: `Orders` (đơn đã xác nhận), `Support` (hàng đợi hỗ trợ).

---

## Slide 6: Cơ chế Đặt hàng An toàn 2 Bước & Chống Ghi Trùng
- **Bước 1 – Đơn nháp (`DRAFT_COLLECTING` → `DRAFT_READY`):** AI chỉ được đề xuất đơn nháp; tính tiền bằng phép toán số nguyên VND; kiểm tra SĐT `^0\d{9}$`.
- **Bước 2 – Nhánh xác nhận riêng (`confirm_order`):**
  1. Kiểm tra quyền sở hữu phiên (`403` nếu khác phiên).
  2. Khóa trạng thái `CONFIRMING` chống bấm đúp song song.
  3. Đối chiếu lại giá hiện hành trên `Products` → nếu đổi giá thì tăng `version` và yêu cầu xác nhận lại.
  4. Đối chiếu `order_id` ổn định trên `Orders` trước khi ghi → chống ghi trùng khi retry sau timeout (`ORDER_PENDING_VERIFY`).

---

## Slide 7: Nghiệp vụ Chuyển Nhân viên & Xử lý Sự cố Dịch vụ
- Lưu vào tab `Support` trong cả 3 tình huống: khách bấm nút *Gặp nhân viên*, khách khiếu nại, hoặc khách đồng ý chuyển tiếp khi bot thiếu dữ liệu.
- **Cô lập lỗi thông báo:** Tách bạch `saved_to_queue` (đã vào bảng `Support`) và `staff_notified` (gửi cảnh báo phụ). Dù kênh thông báo phụ lỗi, yêu cầu của khách vẫn không bị mất.

---

## Slide 8: Bảo mật, Cấu hình & Khả năng Vận hành
- Trình duyệt chỉ giao tiếp với FastAPI; toàn bộ Gemini API Key và Google OAuth nằm trong **n8n Credential Store**.
- File workflow export (`workflow_website_mvp.json`) chỉ chứa tham chiếu cấu hình, an toàn khi đưa lên Git.
- Giới hạn kích thước tin nhắn (`<= 1000` ký tự), chống gửi chồng chéo cùng phiên và che số điện thoại khi ghi log.

---

## Slide 9: Kết quả Kiểm thử Nghiệm thu
- **14/14 bộ kiểm thử tự động (`pytest`) vượt qua 100%** trong `< 3 giây`.
- **`0` lỗi mức Nguy hiểm:** Không ghi đơn khi chưa xác nhận, không ghi trùng khi bấm xác nhận 2 lần hoặc timeout, không rò rỉ dữ liệu giữa 2 phiên.
- Giao diện hiển thị tốt trên màn hình điện thoại di động (`375px`).

---

## Slide 10: Demo Trực tiếp & Hướng Mở rộng
- **Demo trực tiếp:** Tư vấn ngân sách → Câu hỏi y tế/thiếu dữ liệu → Đặt hàng đổi giá → Chốt đơn vào bảng `Orders`.
- **Hướng mở rộng tương lai:**
  - Bổ sung Hybrid Search (kết hợp lọc có cấu trúc + Embeddings/pgvector khi danh mục lên hàng chục nghìn SKU).
  - Tích hợp tính phí giao hàng tự động theo khoảng cách bản đồ và thanh toán QR động.
