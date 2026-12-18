---
name: chatbotai-sua-cau-tra-loi
description: Use when fixing or tuning answers of the Siêu thị DT sales chatbot (ChatBotAI repo): test questions, Word report, duc's approval, then code fix and PR.
---

# Sửa câu trả lời chatbot Siêu thị DT

Trả lời duc bằng tiếng Việt, ngắn gọn.

## Quy tắc của shop (luôn áp dụng)
- Chỉ dùng dữ liệu trong seed/Products.csv, seed/Policies_FAQ.csv, seed/Promotions.csv, docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md. Không bịa (calo, thành phần, thời gian ship...).
- Trả lời ngắn: tối đa 3 câu, dưới 60 từ (trừ bảng giá, danh sách). Xưng em, gọi anh/chị.
- Không viết "còn hàng"; chỉ báo khi hết hàng.
- Không bao giờ ghi mã voucher (DTFOOD10, KHACHMOI20...).
- Không chuyển nhân viên trừ khi khách đòi hoặc đơn phức tạp (sỉ, VAT, lỗi đơn).
- Y tế: ốm mới khỏi, mệt, thiếu chất, tiểu đường → tư vấn sản phẩm phù hợp (tiểu đường → yến không đường). Muốn chữa bệnh/thay thuốc → từ chối khéo (thực phẩm bồi bổ, theo bác sĩ) rồi vẫn mời dùng để bồi bổ.

## Quy trình
1. Gửi kế hoạch ngắn, chờ duc duyệt trước khi làm.
2. Chạy thử câu hỏi ở chế độ local (create_app với ORCHESTRATOR_MODE=local, GEMINI_API_KEY rỗng, qua httpx ASGITransport: POST /api/v1/sessions reset=true rồi /api/v1/chat/messages). Hội thoại nhiều lượt dùng cùng một phiên.
3. Làm file Word 3 cột: Câu hỏi / Câu trả lời thực tế / Câu trả lời đề xuất sau khi sửa. Chờ duc duyệt trước khi sửa code.
4. Sửa đúng lớp đang trả lời (xem integration_mode): curated_answer:* → app/curated_answers.py, promo_answers.py, diabetes_answers.py, followup_answers.py, line_context.py; tier1_instant_brain → seed/Policies_FAQ.csv; local_mvp_engine → app/catalog_lookup.py, app/mvp_engine.py; Gemini → app/ai_prompt_spec.py (OFFICIAL_DT_SYSTEM_PROMPT, rồi chạy scripts/sync_system_prompt.py). Không sửa workflow n8n.
5. So khớp từ khóa tiếng Việt không dấu theo ranh giới từ (_has). Ghi CSV bằng csv.DictWriter. Giữ POL_EDGE_FLIGHT ở priority_tier 3, BJVVQ in_stock FALSE.
6. Thêm test cho từng câu đã sửa trong tests/ (fixture đặt ở tests/fixtures/, không đặt trong tests/data). Chạy python -m pytest -q; khi lỗi chỉ chạy lại test lỗi.
7. Mở PR trên nhánh riêng, duc tự merge. Không git add ., không đụng .env, outputs/, file workflow n8n chưa commit.
