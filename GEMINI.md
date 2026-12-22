# Hướng dẫn cho Gemini CLI và Antigravity – Chatbot AI Siêu thị DT

Bắt buộc đọc và tuân theo `AGENTS.md` ở thư mục gốc (quy tắc nghiệp vụ, kỹ thuật, và quy tắc làm việc của duc). Khi có mâu thuẫn, `AGENTS.md` được ưu tiên. Xem thêm `Claude.md` để biết bản đồ repo và quy trình dữ liệu.

## Quy tắc chung (mọi agent)
- Trả lời duc bằng **tiếng Việt**, ngắn gọn; gọi duc là "anh", xưng "em". Xong việc chỉ báo: nguyên nhân (1 câu), file đã sửa, kết quả test.
- Không đụng `.env`, khóa API, `data/*.db`, `n8n/*.json`. Không dán key/token. Không ghi vào Google Sheet thật, không POST webhook n8n khi duc chưa đồng ý.
- Không bịa sản phẩm/giá/tồn kho/chính sách: chỉ dùng `seed/Products.csv`, `seed/Policies_FAQ.csv`, `seed/Promotions.csv`, `docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md`. Thiếu dữ liệu thì dùng nguyên văn câu "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ".
- Câu trả lời cho khách: dưới 60 từ (trừ bảng giá/danh sách), không viết "còn hàng", không nêu mã giảm giá, tối đa một câu hỏi dẫn dắt. Chuyển nhân viên khi khách đòi người thật, nhắc lại nhiều lần, hoặc đơn phức tạp (sỉ, VAT, lỗi đơn).
- CSV chỉ sửa bằng Python `csv.DictWriter(quoting=csv.QUOTE_MINIMAL)`. Giữ `BJVVQ` in_stock=FALSE, `POL_EDGE_FLIGHT` priority_tier=3 có cụm "máy bay". Khớp tiếng Việt không dấu theo ranh giới từ (`\byen\b`), không dùng substring.
- Không xóa, tắt hay nới test cho qua. Sửa hành vi thì thêm test mới trong `tests/` (fixture ở `tests/fixtures/`).
- Git: làm trên nhánh riêng được giao, không push vào `main`, không `git add .`, không viết lại lịch sử, không commit file Word/runtime/bí mật. duc tự merge PR.
- Không tự dừng server cổng 8000 của duc; chỉ dừng chương trình mình mở.

## Phân vai giữa các agent
| Agent | Việc | Vùng file |
|---|---|---|
| Antigravity | Việc khó, độc lập: tính năng mới trọn gói, lỗi ngữ cảnh nhiều lượt, đóng vai khách thật trên trình duyệt (không cần chụp màn hình, chỉ gửi lại khuyến nghị sửa: câu khách, bot trả lời, nên trả lời thế nào), giao diện | Nhánh riêng `antigravity/<tên-việc>` |
| Claude | Chủ chốt: duyệt mọi thay đổi, sửa lõi hội thoại, chạy toàn bộ test trước khi gộp | Lõi `app/mvp_engine.py`, `turn_reader.py`, `catalog_lookup.py` |
| Codex / Gemini CLI | Việc dễ, lặp lại: ra đề, đóng vai khách, chấm điểm, viết thêm ca test, rà văn bản | Chỉ đọc hoặc `tests/` |

Hai agent không sửa cùng một file cùng lúc. Nếu việc của Antigravity buộc phải sửa file lõi đang có người sửa, dừng lại và báo duc.

## Cách Antigravity làm một việc khó
1. Đọc `AGENTS.md`, phần liên quan của `Claude.md`, và test hiện có của luồng đó trước khi sửa.
2. Lần theo luồng thật: endpoint (`app/main.py`) → engine (`app/mvp_engine.py`) → dữ liệu/lưu trữ → câu trả lời/giao diện. Xem trường `integration_mode` trong phản hồi để biết lớp nào đang trả lời.
3. Gửi duc kế hoạch ngắn (việc gì, file nào, test nào), chờ duc duyệt rồi mới sửa.
4. Chạy thử ở chế độ local: `create_app` với `ORCHESTRATOR_MODE=local` qua `httpx.ASGITransport`, hoặc trình duyệt tại `http://127.0.0.1:8000/` nếu duc đã bật server. Hội thoại nhiều lượt dùng cùng một phiên.
5. Kiểm tra: `.venv\Scripts\python.exe -m pytest -q`, phải đạt hết; báo đúng số đạt/lỗi. Chạy `git diff --check`.
6. Commit trên nhánh riêng, kết thúc bằng mô tả ngắn tiếng Việt; báo duc để Claude duyệt trước khi duc merge.

## Gemini CLI qua `scripts/giao_viec.ps1`
- Dùng key riêng ở biến môi trường `GEMINI_CLI_API_KEY` (project Google riêng), không dùng key của chatbot trong `.env`. Thiếu biến này thì script dừng và báo; đặt biến (Windows: biến môi trường User) rồi mở PowerShell mới.
