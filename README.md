# Chatbot AI Tư vấn và Hỗ trợ Bán hàng – Siêu thị DT (MVP)

Dự án MVP xây dựng hệ thống trợ lý bán hàng trên Website cho **Siêu thị DT**, vận hành ổn định trên **Windows 10 + VS Code**, hỗ trợ đầy đủ 4 nhóm nghiệp vụ cốt lõi:
1. **Tra cứu & Tư vấn có cấu trúc:** Tìm sản phẩm theo mã (`SPxxx`), tên, từ khóa, danh mục, khoảng ngân sách VND; tra cứu chính sách giao hàng/đổi trả; nhớ ngữ cảnh theo phiên; từ chối tư vấn điều trị bệnh lý (chỉ nêu thông tin đã công bố).
2. **Đơn hàng nháp nhiều lượt:** Thu thập họ tên, SĐT 10 chữ số bắt đầu bằng `0`, địa chỉ, sản phẩm & số lượng nguyên dương; tính tiền bằng số nguyên VND; khôi phục nguyên vẹn khi tải lại trang (`F5`).
3. **Xác nhận đặt hàng an toàn:** Tách nhánh xác nhận riêng; kiểm tra phiên sở hữu (`403`), khóa đồng thời nguyên tử chống bấm đúp, kiểm tra đổi giá hiện hành trước khi chốt, đối chiếu `order_id` ổn định chống ghi trùng khi timeout.
4. **Chuyển nhân viên hỗ trợ:** Ghi hàng đợi `Support` và tách biệt độc lập trạng thái *đã lưu hàng đợi* (`saved_to_queue`) với *đã gửi thông báo kênh nhân viên* (`staff_notified`).

---

## 1. Yêu cầu Hệ thống trên Windows 10

- **Python 3.11+** (khuyến nghị Python `3.11` 64-bit qua `py -3.11`).
- **Visual Studio Code** (cài extension *Python*).
- *(Khi nối dịch vụ ngoài)*: **PostgreSQL 15/16+**, **n8n** (`npx n8n` / Docker / n8n Cloud), tài khoản **Google Gemini API** và **Google Sheets**.

---

## 2. Cài đặt & Chạy Ngay Sản phẩm Hoàn chỉnh (Chưa cần API Key ngoài)

Hệ thống được thiết kế để nhóm sinh viên có thể **chạy và demo trọn luồng sản phẩm ngay bằng 1 lệnh** ở chế độ `ORCHESTRATOR_MODE=local` trước khi gắn API ngoài:

```powershell
# 1. Mở PowerShell tại thư mục dự án
cd d:\ChatBotAI_Management

# 2. Tạo môi trường ảo Python 3.11 và cài đặt thư viện
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\pip.exe install -r requirements.txt

# 3. Khởi chạy Website + FastAPI tại cổng 8000
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
```

- Mở trình duyệt truy cập: **`http://127.0.0.1:8000`**
- Kiểm tra trạng thái kỹ thuật tại: **`http://127.0.0.1:8000/api/v1/health`**
- Ở chế độ `local`, dữ liệu 4 tab bảng tính được khởi tạo tự động từ `seed/*.csv` sang `data/sheets/*.csv` (`Products.csv`, `Policies_FAQ.csv`, `Orders.csv`, `Support.csv`) và phiên/đơn nháp lưu tại `data/local_dev.db`.

### Cách Reset Sạch Dữ liệu Trước Buổi Demo
Tắt server (`Ctrl + C`), chạy lệnh dưới đây để xóa dữ liệu tạm và khôi phục lại bộ dữ liệu mẫu gốc từ `seed/`:
```powershell
Remove-Item -Recurse -Force .\data -ErrorAction SilentlyContinue
```

---

## 3. Hướng dẫn Nối API Thật (`Website → FastAPI → n8n → Gemini / PostgreSQL / Google Sheets`)

Khi nhóm đã chuẩn bị xong tài khoản dịch vụ ngoài, thực hiện 4 bước sau (không cần sửa bất kỳ dòng code nào):

### Bước 1: Chuẩn bị PostgreSQL
1. Tạo database tên `chatbot_dt` trong PostgreSQL.
2. Khi FastAPI khởi động với `DATABASE_URL`, ứng dụng sẽ **tự động thực thi** `sql/001_init_schema.sql` để tạo đủ 4 bảng: `sessions`, `chat_messages`, `draft_orders`, `n8n_chat_histories`.

### Bước 2: Chuẩn bị Google Sheets (4 Tab)
1. Tạo một Google Spreadsheet mới và đặt tên chính xác 4 tab: `Products`, `Policies_FAQ`, `Orders`, `Support`.
2. Vào **File → Import → Upload** lần lượt 4 tệp trong thư mục `seed/` tương ứng từng tab.
3. Chọn toàn bộ cột `customer_phone` (tab `Orders`) và `customer_contact` (tab `Support`) → vào **Format → Number → Plain text** để giữ số `0` ở đầu số điện thoại.
4. Sao chép chuỗi `Spreadsheet ID` trên thanh địa chỉ trình duyệt (`/spreadsheets/d/<GOOGLE_SHEETS_DOC_ID>/edit`).

### Bước 3: Cấu hình n8n & Import Workflow
1. Khởi chạy n8n (ví dụ đặt biến môi trường rồi mở n8n):
   ```powershell
   $env:GOOGLE_SHEETS_DOC_ID="dien_spreadsheet_id_cua_nhom"
   npx n8n
   ```
2. Truy cập `http://127.0.0.1:5678`, vào mục **Credentials** tạo 4 kết nối trong Credential Store của n8n:
   - **Header Auth:** Name = `X-Internal-Token`, Value = `<chuỗi bí mật trùng với N8N_WEBHOOK_SECRET trong .env>`
   - **Google Gemini (PaLM) API:** Điền Gemini API Key của nhóm.
   - **Google Sheets OAuth2 API:** Đăng nhập tài khoản Google sở hữu file Sheets.
   - **Postgres:** Kết nối tới database `chatbot_dt`.
3. Vào **Workflows → Import from File**, chọn tệp `n8n/workflow_website_mvp.json`.
4. Chọn lại 4 credentials vừa tạo vào các node tương ứng, bấm **Save** và gạt công tắc **Active**.
   *(Lưu ý: Nếu trên n8n của nhóm đang có sẵn workflow tích hợp kênh nhắn tin khác, cứ giữ nguyên vì workflow Website dùng đường dẫn riêng `/webhook/website-mvp`)*.

### Bước 4: Cấu hình `.env` cho FastAPI
1. Sao chép tệp mẫu:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Mở `.env` và cập nhật:
   ```ini
   ORCHESTRATOR_MODE=n8n
   SESSION_SECRET_KEY=chuoi_bi_mat_ngau_nhien_toi_thieu_32_ky_tu
   DATABASE_URL=postgresql://postgres:mat_khau@127.0.0.1:5432/chatbot_dt
   N8N_WEBHOOK_URL=http://127.0.0.1:5678/webhook/website-mvp
   N8N_WEBHOOK_SECRET=chuoi_bi_mat_trung_voi_header_auth_trong_n8n
   ```
3. Chạy lại FastAPI:
   ```powershell
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

---

## 4. Kiểm tra Hệ thống & Chạy Bộ Kiểm thử Tự động

### Trang kiểm tra hệ thống
- Bật server rồi mở **`http://127.0.0.1:8000/status`**: xem từng phần (cơ sở dữ liệu, dữ liệu sản phẩm, Qwen, Gemini, Fanpage, link HTTPS, n8n…) đang **Hoạt động / Cần chú ý / Lỗi / Chưa bật**, kèm cách xử lý, và bấm **Chạy thử** từng bộ não, giả lập tin nhắn Messenger, chấm điểm bộ câu hỏi mẫu.
- Trang chỉ mở được trên chính máy chạy server (bị chặn khi truy cập qua đường hầm Cloudflare/ngrok) và không bao giờ hiện khóa bí mật.
- Không cần bật server, kiểm tra nhanh trong PowerShell:

```powershell
.\.venv\Scripts\python.exe scripts\check_system.py
.\.venv\Scripts\python.exe scripts\check_system.py --khong-ket-noi   # chỉ đọc .env, không gọi mạng
```

### Bộ kiểm thử tự động

```powershell
.\.venv\Scripts\pytest.exe tests -v
```

- Test chạy trong thư mục tạm, không ghi vào `data/sheets/` hay `seed/`. GitHub Actions tự chạy lại toàn bộ test mỗi lần push lên `main` và mỗi Pull Request.
- Bộ dữ liệu dạy AI gốc nằm trong `seed/ai_training/` (`golden_test_cases.json`, `system_prompt_facebook.md`) và `seed/context_rules.json`. Nếu máy có bản riêng trong `data/ai_training/` thì ứng dụng ưu tiên dùng bản đó.
- **Sau khi sửa prompt** `OFFICIAL_DT_SYSTEM_PROMPT` trong `app/ai_prompt_spec.py`, chạy lệnh dưới để chép prompt mới sang `system_prompt_facebook.md` và workflow n8n, rồi import lại workflow vào n8n:

```powershell
.\.venv\Scripts\python.exe scripts\sync_system_prompt.py
```

---

## 5. Tài liệu Đính kèm trong Thư mục `docs/`

- `docs/HUONG_DAN_CAP_NHAT_DU_LIEU.md`: Quy tắc thêm/sửa sản phẩm, chính sách và cách giả lập đổi giá khi demo.
- `docs/HUONG_DAN_TICH_HOP_FACEBOOK_VA_DAO_TAO_AI.md`: Hướng dẫn từng bước kết nối Fanpage Facebook Messenger với n8n (`n8n/workflow_facebook_messenger.json`) và giáo trình 5 tầng đào tạo AI hiểu rõ ngữ cảnh.
- `docs/KICH_BAN_DEMO.md`: Kịch bản demo từng bước cho buổi bảo vệ đồ án.
- `docs/SLIDE_THUYET_TRINH.md`: Đề cương chi tiết 10 slide thuyết trình báo cáo.
- `docs/BAO_CAO_KIEM_THU_MVP.md`: Bảng kết quả thực thi bộ ca kiểm thử nghiệm thu.
