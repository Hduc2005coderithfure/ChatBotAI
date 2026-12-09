# Hướng dẫn Tích hợp Chatbot vào Fanpage Facebook bằng n8n & Đào tạo AI Hiểu Sâu Ngữ Cảnh – Siêu thị DT

Tài liệu này hướng dẫn bạn từng bước đưa toàn bộ 44 sản phẩm **Siêu thị DT (KhaNest, DTNest, Rong nho & Thạch Okinawa, Baby Joy)** và 13 chủ đề chính sách/nhà máy lên **Fanpage Facebook Messenger**, đồng thời hướng dẫn phương pháp chuẩn để **huấn luyện, đào tạo AI hiểu rõ ngữ cảnh thực tế của khách hàng**.

---

## Phần 1: Các thành phần đã được xây dựng sẵn cho bạn

1. **Workflow n8n chuyên dụng cho Fanpage Facebook:** `n8n/workflow_facebook_messenger.json`
   - Tự động xác minh Webhook với Meta (`GET /webhook/facebook-messenger`).
   - Nhận tin nhắn & nút bấm của khách (`POST /webhook/facebook-messenger`), phản hồi `200 EVENT_RECEIVED` tức thì để Meta không bao giờ báo lỗi timeout.
   - Tự động chặn tin nhắn lặp (`is_echo`) của chính Fanpage.
   - Ánh xạ cố định mỗi khách Facebook (`PSID`) sang một `session_id` riêng trong PostgreSQL để nhớ mạch trò chuyện và đơn hàng nháp.
   - Hiển thị **📋 TÓM TẮT ĐƠN NHÁP** ngay trong khung chat Messenger kèm các nút bấm nhanh **Quick Replies** (`✅ Xác nhận đặt hàng`, `🎁 Quà biếu <300k`, `👶 Yến cho bé`, `🌿 Rong nho Okinawa`, `👩‍💼 Gặp nhân viên`).
2. **Cổng Facebook Webhook trên FastAPI (Tùy chọn song song):** `/api/v1/webhooks/facebook` trong `app/main.py` & `app/facebook_messenger.py`
   - Cho phép chạy thử luồng Facebook ngay ở chế độ `ORCHESTRATOR_MODE=local` hoặc nối sang `n8n` kèm phục vụ trực tiếp toàn bộ kho ảnh sản phẩm `/static/media/...`.
3. **Bộ Đào tạo Ngữ cảnh AI & Công cụ Chấm điểm:**
   - `data/ai_training/context_rules.json`: Từ điển tiếng lóng Messenger (`bn`, `ko`, `fs`, `sp`, `ck`...) + 6 chân dung nhu cầu ẩn của khách hàng (Personas).
   - `data/ai_training/system_prompt_facebook.md`: Bản System Prompt + Few-Shot Examples chuẩn cho Gemini trong n8n.
   - `data/ai_training/golden_test_cases.json` & `scripts/evaluate_ai_context.py`: Bộ bài test chấm điểm độ hiểu ngữ cảnh AI tự động.

---

## Phần 2: Hướng dẫn Kết nối Fanpage Facebook với n8n (Từng bước sau khi đăng nhập n8n)

### Bước 1: Tạo Ứng dụng Meta & Lấy `Page Access Token`
1. Truy cập [Meta for Developers](https://developers.facebook.com/) → **My Apps** → **Create App**.
2. Chọn Use case: **Other** → Kiểu ứng dụng: **Business** → Đặt tên (ví dụ: `Trợ lý AI Siêu thị DT`).
3. Trong trang quản trị App, tìm mục **Messenger** → bấm **Set up**.
4. Kéo xuống mục **Access Tokens** → bấm **Connect** để chọn Trang Facebook (Fanpage) của bạn → bấm **Generate** để lấy chuỗi **Page Access Token** (`EAA...`). Sao chép và lưu giữ cẩn thận chuỗi này.

### Bước 2: Import Workflow & Cấu hình Credentials trong n8n
1. Trong giao diện n8n bạn vừa đăng nhập:
   - Vào mục **Credentials** → **Add Credential** và tạo kết nối cho Facebook:
     - Loại: **Header Auth**
     - Đặt tên gợi nhớ: `Facebook Page Access Token (Bearer)`
     - **Name:** `Authorization`
     - **Value:** `Bearer EAA...` *(dán chuỗi Page Access Token vào sau chữ `Bearer ` có 1 dấu cách)*.
   - Đảm bảo bạn đã tạo 3 kết nối dữ liệu của dự án:
     - **Google Gemini (PaLM) API:** dán Gemini API Key.
     - **Google Sheets OAuth2 API:** đăng nhập tài khoản Google chứa file Sheets 4 tab (`Products`, `Policies_FAQ`, `Orders`, `Support`).
     - **Postgres:** kết nối tới database `chatbot_dt` (chạy file `sql/001_init_schema.sql` để có đủ 4 bảng).
2. Vào **Workflows** → bấm biểu tượng `...` góc trên bên phải → **Import from File** → chọn file:
   `d:\ChatBotAI_Management\n8n\workflow_facebook_messenger.json`
3. Mở node **`Edit FB & Sheets Config`**, kiểm tra ô `google_sheets_doc_id` đã đúng ID file Google Sheets của bạn chưa.
   - *(Tùy chọn gửi ảnh sản phẩm)*: Nếu bạn mở cổng FastAPI (`port 8000`) ra HTTPS công khai (ví dụ `https://abc.ngrok-free.app`), điền URL đó vào ô `public_media_base_url` để bot gửi kèm hình ảnh thật của từng hũ yến, gói rong nho vào khung chat Messenger.
4. Chọn lại các Credentials vừa tạo vào các node Postgres, Google Sheets, Google Gemini và node cuối **`HTTP Send Facebook Message`**.
5. Bấm **Save** và gạt công tắc **Active** (Publish) góc trên bên phải workflow!

### Bước 3: Lấy địa chỉ HTTPS Webhook gắn lên Meta
Facebook bắt buộc Callback URL phải là **`https://`**.
- **Trường hợp A – Bạn đăng nhập trên n8n Cloud (`*.app.n8n.cloud`):**
  n8n Cloud đã có sẵn HTTPS! Bấm vào node **`Webhook GET Facebook Verify`** → chọn tab **Production URL** → copy đường dẫn có dạng:
  `https://<ten-workspace>.app.n8n.cloud/webhook/facebook-messenger`
- **Trường hợp B – Bạn chạy n8n ngay trên máy tính Windows (`http://localhost:5678`):**
  Mở một cửa sổ PowerShell mới để tạo đường hầm HTTPS miễn phí bằng `ngrok` (hoặc Cloudflare Tunnel):
  ```powershell
  ngrok http 5678
  ```
  *(Lưu ý: khi chạy n8n local với ngrok, khởi động n8n kèm biến `$env:WEBHOOK_URL="https://<ma-ngrok>.ngrok-free.app/"` để n8n nhận đúng domain HTTPS).*
  Callback URL của bạn sẽ là:
  `https://<ma-ngrok>.ngrok-free.app/webhook/facebook-messenger`

### Bước 4: Xác minh Webhook trên Meta Developer Portal
1. Quay lại trang **Meta for Developers** → **Messenger** → **Messenger API Settings** → mục **Webhooks** → bấm **Configure Webhooks**:
   - **Callback URL:** dán URL HTTPS ở Bước 3 (`/webhook/facebook-messenger`).
   - **Verify Token:** nhập chính xác `sieu_thi_dt_fb_verify_2026` *(khớp với node `Edit Verify Config` trong n8n)*.
   - Bấm **Verify and Save** (n8n sẽ tự trả mã `hub.challenge` và Meta báo tích xanh ngay lập tức).
2. Ngay bên dưới mục Fanpage đã kết nối, bấm **Manage Subscriptions** → tích chọn **`messages`** và **`messaging_postbacks`** → bấm **Save**.
3. Dùng tài khoản Facebook Admin/Tester nhắn tin thử vào Fanpage: *"Shop ơi tư vấn quà biếu ông bà kiêng ngọt dưới 300k"* → Chatbot sẽ trả lời tự động ngay trên Messenger!
   *(Lưu ý: Ở chế độ Development của Meta App, tài khoản Admin/Developer/Tester nhắn được ngay; muốn mọi khách hàng công khai nhắn được, bạn bật App Mode sang **Live** sau khi điền Privacy Policy URL trên Meta).*

---

## Phần 3: Phương pháp Huấn luyện & Đào tạo AI Hiểu Rõ Ngữ Cảnh (Context Engineering)

> **Nguyên tắc vàng trong AI Bán hàng:**
> Tuyệt đối **KHÔNG** huấn luyện (fine-tune) giá tiền hay tồn kho cứng vào trọng số mô hình AI, vì khi Siêu thị DT đổi giá từ `60.000đ` sang `65.000đ` hoặc tạm hết hàng, mô hình fine-tune sẽ bị "ảo giác" báo giá cũ gây thiệt hại.
> Thay vào đó, các hệ thống AI thương mại hiện đại đào tạo độ hiểu ngữ cảnh qua **5 Tầng Kiến trúc Ngữ cảnh** dưới đây:

### Tầng 1: Đào tạo Tri thức Gốc Có Cấu trúc (`Products` & `Policies_FAQ`)
AI chỉ thông minh khi bảng dữ liệu giàu từ khóa thực tế. Khi thêm hoặc sửa sản phẩm trên Google Sheets (hoặc `data/sheets/Products.csv`):
- **Cột `keywords`:** Đừng chỉ ghi tên sản phẩm! Hãy ghi **nhu cầu, dịp mua, đối tượng sử dụng và cách gọi dân dã** ngăn cách bằng dấu phẩy.
  - *Ví dụ tốt cho `DT-YKD70HQ`:* `dtnest, hop qua khong duong, qua bieu ong ba, an kieng, nguoi gia, so ngot, isomalt`
  - *Ví dụ tốt cho `KN-YKT70`:* `khanest, yen tre em, taurine, lysine, cho be, bieng an, bua phu`
- **Cột `published_benefits`:** Viết rõ điểm khác biệt cốt lõi (ví dụ *"Kết hợp 35% tổ yến Khánh Hòa cùng đông trùng hạ thảo giúp bồi bổ thể lực cho người làm việc mệt mỏi, mới ốm dậy"*). AI sẽ dùng chính câu này làm **lý do thuyết phục khách**!

### Tầng 2: Đào tạo Tiếng lóng Messenger & Chân dung Nhu cầu Ẩn (`context_rules.json`)
Khách nhắn Fanpage hiếm khi gõ tròn vành rõ chữ. Họ hay viết tắt (*"sp này bn ad, đơn nhiu đc fs?"*) hoặc chỉ nói hoàn cảnh (*"mua đi thăm người mới mổ"*, *"mình ăn chay eat clean"*).
Bạn mở tệp `data/ai_training/context_rules.json` (và cập nhật mảng `SLANG_MAP` / `PERSONAS` trong node **`Code Context & Synonym Lookup`** trên n8n):
1. **Dạy từ viết tắt mới (`slang_abbreviations`):**
   ```json
   "bnhiu": "bao nhieu tien",
   "fs": "freeship mien phi van chuyen",
   "khum": "khong"
   ```
2. **Dạy ngữ cảnh nhu cầu ẩn (`customer_personas`):**
   Khi phát hiện cụm từ hoàn cảnh (`triggers`), hệ thống tự động bơm nhóm từ khóa chuyên biệt (`mapped_keywords`) vào bộ tìm kiếm trước khi đưa cho Gemini:
   - Khách nhắn *"bé biếng ăn, chậm lớn"* → tự động mở rộng ngữ cảnh sang `taurine, lysine, canxi, sua yen`.
   - Khách nhắn *"biếu sếp dịp Tết"* → tự động mở rộng ngữ cảnh sang `hop qua cao cap, thuong hang, premium, HCYTT, CYH4, DT-YT800`.

### Tầng 3: Đào tạo Phong cách & Xử lý Tình huống bằng System Prompt + Few-Shot (`system_prompt_facebook.md`)
Trong n8n, node **`AI Agent Consult & Draft`** là nơi quyết định "IQ giao tiếp" của bot:
- **Temperature = `0.15` (trong node `Google Gemini Chat Model`):** Giữ ở mức thấp (`0.1` – `0.2`) để AI bám chặt bảng giá và quy tắc, không tự sáng tác thông tin sai sự thật.
- **Kỹ thuật Few-Shot Prompting (Dạy bằng Ví dụ Mẫu):** Khi bạn muốn AI xử lý khéo léo một tình huống khó (ví dụ: khách chê đắt, khách hỏi so sánh `KhaNest 37k` với `DTNest 45k`, khách gộp nhiều món vào đơn nháp), cách dạy hiệu quả nhất là **thêm 1 cặp Ví dụ Khách hỏi → JSON Mẫu chuẩn** vào cuối ô `System Message` (xem mẫu sẵn tại `data/ai_training/system_prompt_facebook.md`). Chỉ cần 3–5 ví dụ mẫu thực tế, Gemini sẽ bắt chước chính xác cấu trúc lập luận của nhân viên bán hàng giỏi nhất!

### Tầng 4: Bộ nhớ Mạch Hội thoại Nhiều lượt (`Postgres Chat Memory` + `draft_orders`)
Để AI không bị "mất trí nhớ" sau mỗi câu chat trên Facebook:
- Node **`Postgres Chat Memory`** trong n8n lưu `12` lượt tin nhắn gần nhất vào bảng `n8n_chat_histories` theo khóa `session_id` (được băm cố định từ `PSID` Facebook của từng khách).
- Nhờ vậy, khi lượt 1 khách hỏi *"Tư vấn quà biếu ông bà kiêng ngọt dưới 300k"*, sang lượt 2 khách chỉ nhắn gọn *"Lấy cho chị 2 hộp đó nhé, chị Lan 0905112233"*, Gemini nhìn vào `Chat Memory` + `current_draft` sẽ hiểu ngay *"hộp đó"* chính là `DT-YKD70HQ`!
- Nếu khách thường trò chuyện rất dài (15–20 câu mới chốt đơn), bạn có thể bấm vào node **`Postgres Chat Memory`** trên n8n và tăng `Context Window Length` từ `12` lên `20`.

### Tầng 5: Vòng lặp Kiểm thử & Huấn luyện Thực tế Hàng tuần (Human-in-the-Loop)
AI bán hàng giỏi nhất được rèn luyện qua vòng lặp 4 bước hàng tuần:
1. **Thu thập câu hỏi thực tế:** Xem lại tab `Support` trên Google Sheets và hộp thư Fanpage để lọc ra những câu khách hỏi mà bot chưa hiểu ý.
2. **Bổ sung bài kiểm thử chuẩn:** Thêm câu hỏi đó cùng mã sản phẩm/chính sách mong đợi vào tệp `data/ai_training/golden_test_cases.json`.
3. **Cập nhật tri thức:** Bổ sung từ khóa vào `Products` / `Policies_FAQ`, hoặc thêm từ đồng nghĩa/persona vào `data/ai_training/context_rules.json` (và node `Code Context & Synonym Lookup` trên n8n).
4. **Chạy công cụ chấm điểm tự động:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\evaluate_ai_context.py
   ```
   Khi màn hình báo **`100.0% kịch bản đạt chuẩn`**, bộ tri thức mới của bạn đã sẵn sàng phục vụ khách hàng an toàn!
