# Bảng tra: train luồng nào thì sửa file nào

Quy tắc: sửa vào file có sẵn, không tạo file mới, không đổi tên, không dời file. Nội dung và số liệu thì sửa CSV trước. Cách nói và cách chọn thì mới sửa code hoặc prompt.

| Luồng | Nội dung | File code | File dữ liệu | Người phụ trách |
|---|---|---|---|---|
| 1 | Chào hỏi, khám phá dòng sản phẩm, khóa ngữ cảnh | `app/line_context.py`, `app/curated_answers.py`, `app/catalog_lookup.py` | `seed/Products.csv`, `seed/ai_training/context_rules.json` | duc |
| 2 | Tư vấn theo đối tượng (người già, trẻ nhỏ, kiêng ngọt, ngân sách) | `app/diabetes_answers.py`, `app/followup_answers.py`, `app/curated_answers.py` | `seed/Products.csv`, `seed/ai_training/context_rules.json` | duc |
| 3 | Chính sách bán hàng, giao hàng 2 bước, hết hàng | `app/curated_answers.py`, `app/catalog_lookup.py` | `seed/Policies_FAQ.csv`, `seed/Products.csv` (cột `in_stock`) | Tài |
| 4 | Đơn nháp nhiều lượt, đơn mơ hồ, hủy đơn | `app/mvp_engine.py`, `app/main.py`, `app/post_order_crm_engine.py` | `seed/Orders.csv`, `seed/Customers.csv` | duc |
| 5 | Chốt đơn 2 bước, chống ghi trùng | `app/mvp_engine.py`, `app/storage.py`, `app/sheets_store.py` | `seed/Orders.csv` | duc |
| 6 | Ngoài lề, y tế, ảnh HSD, khiếu nại, chuyển nhân viên | `app/catalog_lookup.py`, `app/mvp_engine.py`, `app/brain_tiers.py`, `app/vision_inspector.py` | `seed/Policies_FAQ.csv` | Lưu |
| Xuyên luồng | Giảm giá | `app/promo_answers.py`, `app/promotions_engine.py` | `seed/Promotions.csv` | duc |
| Xuyên luồng | Giọng văn AI (câu khó) | `app/ai_prompt_spec.py` (sửa xong chạy `scripts/sync_system_prompt.py` rồi dán vào n8n) | `seed/ai_training/system_prompt_facebook.md` | duc |
| Xuyên luồng | Khóa trang admin | `app/admin_auth.py` | `.env` | duc |

`app/main.py` và `app/mvp_engine.py` là hai file mọi luồng đều đụng: ai sửa phải báo nhóm trước.
