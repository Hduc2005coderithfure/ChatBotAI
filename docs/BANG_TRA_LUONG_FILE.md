# Bảng tra: sửa luồng nào thì chạm file nào & khung định tuyến (cập nhật 26/12/2026)

Quy tắc gốc: ưu tiên sửa vào file có sẵn, không tự đổi tên/dời file. Nội dung và số liệu sửa **CSV trước** (`seed/*.csv`); chỉ sửa code/prompt khi đổi cách hiểu hoặc cách định tuyến.

## 1. Bản đồ 6 luồng hiện hành (khớp bộ đề & báo cáo 26/12/2026)

| Luồng | Nội dung chuẩn | Phụ trách | File sở hữu chính | File dữ liệu | Test bắt buộc của luồng |
|---|---|---|---|---|---|
| **L1** | Chào hỏi, giới thiệu đủ nhóm hàng, khóa ngữ cảnh | **Lưu** | `app/line_context.py`, `app/curated_answers.py` | `seed/Products.csv`, `seed/Policies_FAQ.csv` | `tests/test_line_context_luong1.py`, `tests/test_curated_40_questions.py` |
| **L2** | Giá, quy cách, thành phần, cách dùng, bảo quản món | **Lưu** | `app/catalog_lookup.py`, `app/followup_answers.py`, `app/diabetes_answers.py` | `seed/Products.csv`, `seed/Policies_FAQ.csv` | `tests/test_flow2_followup_context_regressions.py`, `tests/test_followup_context.py`, `tests/test_diabetes_answers.py` |
| **L3** | Gợi ý theo ngân sách, đối tượng, hãng/quy cách, loại trừ | **Anh (duc)** | `app/need_picker.py` | `seed/Products.csv` | `tests/test_luong3_goi_y_nhu_cau.py`, `tests/test_luong3_ngan_sach.py`, `tests/test_luong3_luong4_cau_la_26_12.py` |
| **L4** | Nhận đơn, sửa giỏ, đọc lại xác nhận, chốt 2 bước, hậu chốt | **Anh (duc)** | `app/cart_edit.py`, `app/turn_reader.py`, `app/mvp_engine.py`, `app/post_order_crm_engine.py`, `app/storage.py` | `seed/Products.csv`, `seed/Promotions.csv`, `seed/Orders.csv` | `tests/test_luong4_*.py`, `tests/test_cart_live_regression.py`, `tests/test_turn_reader.py`, `tests/test_stage4_5_full_mvp.py` |
| **L5** | Gặp người thật, khiếu nại, sỉ/VAT/đặc biệt, thiếu dữ liệu & đồng bộ Support | **Lộc** | `app/mvp_engine.py` (`try_handle_flow5_turn`, `try_handle_support_contact`), `app/curated_answers.py` (`match_flow5_policy`), `app/sheets_store.py` | `seed/Policies_FAQ.csv`, `seed/Support.csv` | `tests/test_flow5_self_service.py`, `tests/test_flow5_support_contact.py` |
| **L6** | Từ chối câu ngoài phạm vi, y tế, so sánh đối thủ, giả mạo lệnh/ép giá 0đ | **Lộc** | `app/ai_prompt_spec.py`, `app/gemini_chat.py`, `app/brain_tiers.py`, `app/sanitizer.py` | `seed/Policies_FAQ.csv`, `seed/ai_training/system_prompt_facebook.md` | `tests/test_context_lock_offtopic_and_gemini_fallback.py`, `tests/test_production_traps_and_concise_sync.py`, `tests/test_hide_voucher_codes.py` |
| **Xuyên luồng** | Khuyến mãi, voucher ẩn | Chung | `app/promo_answers.py`, `app/promotions_engine.py` | `seed/Promotions.csv` | `tests/test_promo_answers.py`, `tests/test_promotions_engine_and_admin.py` |
| **Xuyên luồng** | Prompt chuẩn & đồng bộ n8n | Chung | `app/ai_prompt_spec.py` (xong chạy `scripts/sync_system_prompt.py`) | `seed/ai_training/system_prompt_facebook.md`, `n8n/*.json` | `tests/test_consultation_rules_upgrade.py`, `tests/test_system_status.py` |
| **Xuyên luồng** | Đăng nhập admin, takeover Messenger | Chung | `app/admin_auth.py`, `app/admin_api.py`, `app/facebook_messenger.py` | `.env` | `tests/test_admin_auth.py`, `tests/test_admin_and_live_takeover.py`, `tests/test_facebook_messenger_and_context.py` |

## 2. Thứ tự định tuyến thực tế trong `app/main.py` (dòng 1356–1966)

Mọi tin nhắn `action="chat"` đang đi lần lượt qua các tầng dưới đây; **tầng trên bắt được là trả về ngay, tầng dưới không chạy nữa**:

1. **Tầng P0 – Phiếu hỗ trợ & CSKH (L5):** `try_handle_flow5_turn` (1357) → `try_handle_support_contact` (1366).
2. **Tầng Hậu chốt & Chuẩn hóa đầu vào:** lựa chọn đổi đơn cũ/đơn mới (1375) → cờ `post_order_local_route` (1388) → bỏ câu chào đầu + sửa lỗi gõ đặt hàng (1403–1412).
3. **Tầng P1 – Chặn đầu tất định:** `try_handle_direct_turn` (1420) → `_draft_promo_answer` (1433) → chặn trùng đơn 1 phút (1440) → sửa giỏ kèm SĐT `read_cart_edit` (1450) → đơn đủ thông tin `try_handle_catalog_cart_turn` (1457, 1462) → `_try_turn_reader` (1467) → `try_understand_turn` (1478) → `try_handle_care_turn` (1485).
4. **Tầng P2 – Hủy đơn & An toàn y tế:** `handle_cancel_draft` (1510) → `handle_adverse_reaction_report` (1526).
5. **Tầng P3 – Đặt/sửa giỏ & Câu viết sẵn:** `try_handle_catalog_cart_turn` (1539, *lần gọi thứ 3*) → `_try_curated_answer` (1554) → `try_understand_turn(late=True)` (1572, *lần gọi thứ 2*) → `medical_consultation` (1582).
6. **Tầng P4 – AI & Dự phòng:** `try_tier1_instant_brain` (1597) → `qwen_chat` (1768) → `gemini_chat` (1922) → `mvp_engine.process_action` (1966).
7. **Hậu xử lý:** `soften_reply` (1058) → `trim_repeated_asks` (1059).

> **Điểm nóng gây "sửa chỗ này hỏng chỗ kia":** `read_cart_edit` (1165, 1450), `try_handle_catalog_cart_turn` (1457, 1462, 1539) và `try_understand_turn` (1478, 1572) bị gọi lặp nhiều nơi; đồng thời `app/mvp_engine.py` đã phình lên **9.711 dòng**. Khi sửa xong đợt hiện tại, cần gom lại thành **1 bảng điều phối duy nhất** theo thứ tự tầng (An toàn/Handoff → Hậu chốt/Hủy → Đọc câu có cấu trúc L3/L4 → Câu viết sẵn đủ ý → AI → Dự phòng).

## 3. Ma trận chống gãy chéo (sửa file chung → phải chạy test gì)

| Nếu sửa file | Bắt buộc chạy thêm test của các luồng bị ảnh hưởng |
|---|---|
| `app/main.py` | **Toàn bộ** `python -m pytest -q` (mọi luồng đều đi qua) |
| `app/mvp_engine.py` | L3 + L4 + L5 + L6 + `test_stage2_integration.py`, `test_stage4_5_full_mvp.py` |
| `app/curated_answers.py` | L1 + L2 + L3 + L5 (`test_curated_40_questions.py`, `test_flow2_*`, `test_flow5_*`, `test_luong3_*`) |
| `app/followup_answers.py` | L2 + L3 + L4 (vì `need_picker.py` và `cart_edit.py` đều import `product_kind` từ đây) |
| `app/need_picker.py` | L3 + L4 (vì `cart_edit.py` import `product_line` từ đây) |
| `app/catalog_lookup.py` | L1 + L2 + L3 + L4 + L6 (`test_100_questions_regression.py` + `test_line_context_luong1.py`) |
| `seed/Policies_FAQ.csv` | `test_curated_40_questions.py`, `test_flow5_self_service.py`, `test_system_status.py` |
| `app/ai_prompt_spec.py` | Chạy `scripts/sync_system_prompt.py` + `test_consultation_rules_upgrade.py` + `test_system_status.py` |

`app/main.py` và `app/mvp_engine.py` là hai file mọi luồng đều đụng: ai sửa phải báo nhóm trước và **không sửa chồng khi agent/thành viên khác đang chạy trên file đó**.
