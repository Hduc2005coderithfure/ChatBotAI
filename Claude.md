# CLAUDE.md – Hướng dẫn & Bản đồ Hệ thống Chatbot AI Siêu thị DT (`sieuthidt.com`)

> **Bắt buộc đọc [AGENTS.md](AGENTS.md) trước khi sửa bất kỳ file nào.** Khi có mâu thuẫn, `AGENTS.md` được ưu tiên cao nhất.

---

## 1. Tổng quan Hệ thống
Chatbot AI tư vấn & hỗ trợ bán hàng cho **Siêu thị DT (Công ty CP DT Food / D&T Group Khánh Hòa)** trên 2 kênh: **Web Chat (`/`)** và **Facebook Messenger Fanpage** (`/api/v1/webhooks/facebook`, `/api/v1/webhooks/bridge`).

### Kiến trúc 3 Bộ não (tối ưu tốc độ & chi phí token)
1. **Bộ não cấp 1 (Local `< 20ms`, 0 token)**: `app/brain_tiers.py` + `app/curated_answers.py` + `app/line_context.py` + `app/diabetes_answers.py` + `app/followup_answers.py` + `app/promo_answers.py` — trả lời tức thì các câu hỏi chuẩn, khóa ngữ cảnh dòng sản phẩm, FAQ & khuyến mãi.
2. **Bộ não cấp 2 (Qwen)**: `app/qwen_chat.py` — xử lý câu hỏi mở, ngoài lề nhẹ hoặc dự phòng khi Gemini/n8n bận.
3. **Bộ não cấp 3 (Google Gemini / n8n)**: `app/gemini_chat.py` + `app/n8n_client.py` + `n8n/workflow_website_mvp.json` — xử lý ca phức tạp, suy luận đa lượt, lên đơn & Vision kiểm tra ảnh hạn sử dụng (`app/vision_inspector.py`).

### Dữ liệu gốc (Chỉ được dùng 3 nguồn này – CẤM bịa đặt)
1. `data/sheets/Products.csv` (và `seed/Products.csv`) — 44 mã sản phẩm niêm yết (`BJVVQ` tạm hết hàng `FALSE`).
2. `data/sheets/Policies_FAQ.csv` (và `seed/Policies_FAQ.csv`) — giữ `POL_EDGE_FLIGHT` ở `priority_tier=3` (có `"máy bay"`).
3. `docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md`.

*(Dữ liệu bổ trợ: `seed/Promotions.csv` / `data/sheets/Promotions.csv`, `seed/Customers.csv` / `data/sheets/Customers.csv`, `seed/ai_training/context_rules.json`.)*

---

## 2. Bản đồ File Chính (Đọc đúng chỗ, không quét lại cả repo)

| Nhóm chức năng | File chính | Ghi chú |
|---|---|---|
| Điều phối API & Webhook Web/FB | `app/main.py`, `app/facebook_messenger.py` | `app/main.py` là file chung mọi luồng, sửa phải báo nhóm trước |
| Nghiệp vụ tư vấn, đơn nháp, chốt đơn 2 bước | `app/mvp_engine.py`, `app/catalog_lookup.py` | `app/mvp_engine.py` là file chung mọi luồng |
| Hậu chốt đơn & CRM khách quen | `app/post_order_crm_engine.py` | 9 tình huống sau chốt đơn, hoàn tác 1 chạm, khóa trạng thái `PACKING`/`SHIPPING` |
| Khuyến mãi động | `app/promotions_engine.py`, `app/promo_answers.py` | Đọc từ `Promotions.csv` |
| Prompt AI & đồng bộ n8n | `app/ai_prompt_spec.py` | Giữ nguyên cấu trúc JSON 10 mục; sửa xong chạy `scripts/sync_system_prompt.py` |
| Lưu trữ DB & CSV / Google Sheets | `app/storage.py`, `app/sheets_store.py`, `sql/002_facebook_catalog_tables.sql` | Hỗ trợ PostgreSQL + SQLite fallback + CSV runtime |
| Trang quản trị `/admin` | `app/admin_api.py`, `app/admin_auth.py`, `frontend/admin.html`, `frontend/js/admin.js` | Không sửa `frontend/` nếu chưa được `duc` yêu cầu |
| Phân công file theo 6 luồng | `docs/BANG_TRA_LUONG_FILE.md` | Tra đúng luồng & người phụ trách trước khi sửa |

---

## 3. Quy tắc Kỹ thuật & Làm việc Bắt buộc
- **Phạm vi**: Chỉ làm tích hợp Facebook Messenger & Web hiện tại; không thêm Zalo/Telegram; không sửa `.env`, khóa API, `data/*.db`, không tự sửa `n8n/workflow_website_mvp.json` nếu `duc` chưa duyệt.
- **Không tạo/đổi tên/xóa file tùy tiện**: Sửa vào file có sẵn theo `docs/BANG_TRA_LUONG_FILE.md`.
- **Không sửa tay CSV bằng text thô**: Luôn ghi CSV qua Python `csv.DictWriter(..., quoting=csv.QUOTE_MINIMAL)` và đồng bộ cả `seed/*.csv` lẫn `data/sheets/*.csv`.
- **Khớp từ khóa tiếng Việt không dấu**: Dùng regex word boundary (`\byen\b`, `\bship\b`), tránh substring (`"yen" in text`).
- **Câu trả lời cho khách**: Ngắn gọn, đi thẳng trọng tâm, không viết `"còn hàng"` (chỉ báo khi hết hàng), giữ đúng câu chuẩn khi thiếu dữ liệu.
- **Kiểm thử & Git**: Trước khi báo xong phải chạy `python -m pytest -q` (hoặc `.\.venv\Scripts\pytest.exe -q`) và báo đúng sự thật; làm trên nhánh riêng, không push vào `main`, không tự merge PR.

---

## 4. Lệnh Chạy & Kiểm thử Thường dùng

```powershell
# Chạy toàn bộ test (bắt buộc trước khi báo xong / mở PR)
.\.venv\Scripts\pytest.exe -q

# Khởi động server FastAPI
.\.venv\Scripts\python.exe scripts\run_server.py --host 127.0.0.1 --port 8000

# Hoặc dùng script khởi động nhanh của dự án
.\CHAY_HE_THONG.bat
.\MO_LINK_HTTPS_FACEBOOK.bat
```

### Giao việc song song cho Codex / Gemini (vai trò Quản lý của Claude)
Dự án đã có sẵn script `scripts/giao_viec.ps1` để chạy song song nhiều agent trên `git worktree` riêng (`..\agent_worktrees\<agent>-<ten>`):

```powershell
.\scripts\giao_viec.ps1 -Agent gemini -Ten ra-soat -Viec "Đọc app/curated_answers.py, liệt kê câu trả lời > 60 từ. Không sửa file."
.\scripts\giao_viec.ps1 -Agent codex  -Ten sua-luong-3 -Viec "Sửa lỗi X trong app/catalog_lookup.py và thêm test"
```

---

## 5. Trạng thái Bàn giao Hiện tại (Cập nhật gần nhất)
- **Đã hoàn thành trước đó**: Hệ thống 3 Bộ não, Facebook Messenger Webhook + cache ảnh CDN, Động cơ Khuyến mãi (`Promotions.csv`), Bộ 42 câu hỏi kiểm định (`Bo_30_Cau_Hoi` trên Google Sheets `1cmJPXBQXA-99zi60ydSwiUmKjoFH1HFqHjTXRDbpklo`).
- **Đang triển khai dở (tính năng Hội thoại liên tục sau chốt đơn & CRM Khách hàng)**:
  - *Đã xong*: `sql/002_facebook_catalog_tables.sql`, `app/schemas.py`, `seed/Customers.csv`, `data/sheets/Customers.csv`, `app/sheets_store.py`, `app/storage.py`, `app/post_order_crm_engine.py`, `app/mvp_engine.py`, `app/brain_tiers.py`, `app/gemini_chat.py`, `app/catalog_lookup.py`, `app/facebook_messenger.py`, `frontend/js/app.js`.
  - *Còn cần làm tiếp*: nối luồng CRM & hậu chốt đơn vào `app/main.py` (cookie `dt_visitor_token` + `dispatch_action` cho chế độ `n8n`), đồng bộ `app/ai_prompt_spec.py` -> `system_prompt_facebook.md` & n8n, bổ sung tab Khách hàng + nhật ký sửa đơn trên `/admin`, đẩy tab `Customers` lên Google Sheets, viết test `pytest` mới và khởi động lại server/tunnel.
