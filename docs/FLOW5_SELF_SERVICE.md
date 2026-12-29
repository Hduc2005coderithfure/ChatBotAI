# Luồng 5 — Tự phục vụ và chuyển nhân viên đúng tình huống

## Thay đổi
* Trả lời trực tiếp các câu hỏi chính sách, giao hàng, đổi trả, hotline, giờ trực, xác minh nguồn gốc. Luật theo cụm ý, có nhớ chủ đề hội thoại. Nội dung dùng dữ liệu đã có và câu trả lời chuẩn trong bộ kiểm tra, không thay đổi giá hoặc quy định.
* Khi dữ liệu chưa có (kcal, giá sỉ, in logo, giấy kiểm nghiệm theo lô...), nêu trường thiếu và cách xác minh, không tự bịa. Chỉ lập phiếu khi phát sinh sự cố hoặc khách xác nhận cần hỗ trợ.
* Khi có sự cố thật, thu thập mã đơn/SĐT trong phiếu Support, không đưa vào đơn nháp. Nếu người dùng chỉ hỏi giả định hoặc từ chối, không tạo yêu cầu mới. Mã SUP cũ phải xác minh đúng phiên.
* Giữ nguyên P0, không thay đổi workflow website chính, PostgreSQL, đơn hàng hay khóa API.

## Đồng bộ Support
Tùy chọn: import `n8n/workflow_support_sync.json` vào n8n, không thay workflow website đã Published.
1. Chọn credential Header Auth tại Support Webhook: header name `X-Webhook-Secret`, value bằng N8N_WEBHOOK_SECRET đang có trong .env (không công khai).
2. Chọn credential Google Sheets của thành viên được chia sẻ quyền chỉnh sửa Google Sheet nhóm trưởng ở cả 2 node Find existing Support / Upsert Support by ID. Kiểm tra Document ID đúng bảng vận hành của nhóm, tab Support, đủ 8 cột theo Support.csv. Đổi Doc ID ở cả hai node nếu nhóm dùng bảng khác.
3. Publish workflow riêng. Thêm vào .env:
   N8N_SUPPORT_SYNC_URL=http://127.0.0.1:5678/webhook/support-sync
4. Khởi động lại FastAPI. Phiếu tạo/cập nhật sau khi bật tích hợp sẽ vào outbox cục bộ, worker gửi đến n8n theo mã support_id. Không tự đồng bộ hàng loạt dữ liệu cũ. Lỗi mạng giữ outbox; worker thử lại mỗi 10 giây. Google Sheets dùng upsert, không append trùng; giữ trạng thái nhân viên đã cập nhật nếu giá trị local vẫn NEW.
5. Cần xác minh thực tế bằng Execution, Support tab và cùng một support_id trước/sau khi bổ sung SĐT. Nếu chưa cấu hình URL, app chỉ ghi phiếu local như trước. Không đánh dấu đồng bộ thành công trước khi nhận ACK đúng mã. Không gửi thông báo nhân viên khi yêu cầu ghi rõ TEST nội bộ và không xử lý thật; nếu bật đồng bộ, các phiếu thử vẫn có thể vào bảng Support. Không xóa các phiếu đã có.

## Kiểm thử
`python -m pytest -q tests/test_flow5_self_service.py tests/test_flow5_support_contact.py`
Bộ 100 câu gốc giữ nguyên ngữ cảnh, chạy cả local và cấu hình n8n nhưng không dùng mạng thật. Các phiếu ID mô phỏng không phải phiếu trong Google Sheets.
Sau khi áp dụng và khởi động thật trên máy thành viên: chạy `python DT_Test_Flow5_Live_100.py --start-row 8 --end-row 107 --output DT_Flow5_After.jsonl --confirm-live`. Script có thể tạo phiếu thực tế. Kiểm tra log và Google Sheets trước khi cập nhật cột kết quả thực tế.
