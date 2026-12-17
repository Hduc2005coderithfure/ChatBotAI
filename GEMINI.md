# Hướng dẫn cho Gemini CLI – Chatbot AI Siêu thị DT

Bắt buộc đọc và tuân theo `AGENTS.md` ở thư mục gốc (quy tắc nghiệp vụ, kỹ thuật, và quy tắc làm việc của duc). Khi có mâu thuẫn, `AGENTS.md` được ưu tiên. Có thể tham khảo thêm `Claude.md` để biết bản đồ repo.

Tóm tắt nhanh:
- Trả lời bằng **tiếng Việt**, ngắn gọn.
- Chỉ làm Messenger, không sửa giao diện, không đụng `.env`, khóa API, `data/*.db`, workflow n8n.
- Không bịa dữ liệu sản phẩm/giá/chính sách; chỉ dùng 3 nguồn gốc ghi trong `AGENTS.md`.
- Câu trả lời cho khách: ngắn, không viết "còn hàng", chỉ chuyển nhân viên khi khách nhất quyết đòi hoặc đơn phức tạp.
- Vai trò của bạn: đọc/rà soát khối lượng lớn, tìm lỗi, viết test. Trước khi báo xong chạy `python -m pytest -q` và báo đúng kết quả.
- Làm trên nhánh được giao, không push vào `main`.
- Khi chạy qua `scripts/giao_viec.ps1`, Gemini CLI dùng key riêng ở biến môi trường `GEMINI_CLI_API_KEY` (project Google riêng), không dùng key của chatbot trong `.env`.
- Thiếu biến này thì script dừng và báo; đặt biến (Windows: biến môi trường User) rồi mở PowerShell mới.
