# Nâng cấp bộ não AI – Chatbot Siêu thị DT

## Trạng thái vận hành

Trong cấu hình hiện tại, `ORCHESTRATOR_MODE=local`, nên tin nhắn được xử lý bởi `MvpBusinessEngine` và `CatalogStore`. Đây là bộ xử lý theo quy tắc và truy xuất dữ liệu, không phải Gemini đang tự học từ hội thoại. Workflow n8n/Gemini có trong dự án nhưng chỉ được dùng khi chuyển cấu hình sang `ORCHESTRATOR_MODE=n8n` và các dịch vụ tương ứng hoạt động.

Nguồn tri thức local là `data/sheets/Products.csv` và `data/sheets/Policies_FAQ.csv`. Bộ dữ liệu đang có 44 sản phẩm và 13 chủ đề chính sách/FAQ. Local engine tải lại catalog khi xử lý tin nhắn, vì vậy chỉnh dữ liệu runtime có hiệu lực ở các lượt sau mà không cần huấn luyện mô hình.

## Khi bật Gemini (`ORCHESTRATOR_MODE=n8n`, cập nhật 22/12/2026)

- Lớp tại máy trả lời trước: câu trả lời mẫu, lớp hiểu hội thoại (kể cả liệt kê dòng, so sánh, tư vấn theo người dùng) và bộ đọc câu tại máy. Gemini chỉ nhận những câu các lớp này không khớp.
- Prompt gửi Gemini có thêm **danh mục đầy đủ** (mã, tên, giá, quy cách của mọi sản phẩm) ngoài vài sản phẩm tìm được, để Gemini không suy ra sai "chỉ có", "không có" (`full_catalog_block` trong `app/gemini_chat.py`; Qwen không nhận khối này để khỏi chậm thêm).
- Câu Gemini trả về bị bỏ nếu tự khẳng định "chỉ có", "duy nhất", "không có loại…" hoặc nêu giá lệch với đúng món nó nhắc (`contradicts_catalog`). Khi bị bỏ, hệ thống thử Qwen rồi dùng engine tại máy.

## Phần vừa nâng cấp

`app/catalog_lookup.py` nay bổ sung lớp mở rộng câu hỏi trước khi tìm dữ liệu:

- Chuẩn hóa một số cách hỏi thường gặp về đổi trả, vận chuyển, phí giao hàng, thanh toán, địa chỉ/giờ mở cửa, tham quan, chứng nhận, quy trình sản xuất, thuộc tính sản phẩm, trẻ em, quà biếu và rong nho.
- Dùng phần mở rộng khi tìm sản phẩm, chính sách và thuộc tính được khách hỏi; kết quả cuối vẫn lấy từ catalog, không tạo thêm dữ kiện.
- Sửa rất thận trọng một số lỗi gõ đơn giản ở từ đủ dài nếu có một từ khóa catalog gần nhất rõ ràng. Từ ngắn, mã sản phẩm và trường hợp mơ hồ không bị tự sửa.
- Giữ các nhánh nghiệp vụ hiện có: giá/tồn kho lấy từ bảng, yêu cầu đặt hàng vẫn qua kiểm tra riêng, câu hỏi y tế vẫn bị giới hạn, và thiếu dữ liệu vẫn dẫn tới hỏi lại/chuyển nhân viên.

## Cách bổ sung tri thức an toàn

1. Thêm dữ kiện đã xác nhận vào đúng nguồn: sản phẩm ở `Products`, chính sách ở `Policies_FAQ`.
2. Thêm từ đồng nghĩa và cách khách thường hỏi vào cột `keywords` của bản ghi tương ứng.
3. Nếu cách hỏi chưa ánh xạ được tới bản ghi nào, bổ sung cụm vào `QUERY_SYNONYM_GROUPS` trong `app/catalog_lookup.py`.
4. Nếu bot trả lời sai, ghi lại câu hỏi, bản ghi lẽ ra phải tìm, kết quả thực tế và câu trả lời được nhân viên duyệt.
5. Không đưa nội dung chưa xác minh hoặc tuyên bố chữa bệnh vào dữ liệu sản phẩm/chính sách.

## Lộ trình tiếp theo

1. **Tạo tập câu hỏi chuẩn:** mỗi FAQ/sản phẩm có nhiều biến thể có dấu, không dấu, viết tắt và lỗi gõ; ghi mã sản phẩm/chính sách mong đợi.
2. **Chạy thử có người duyệt:** kiểm tra các biến thể, nhất là câu hỏi có nhiều ý, từ đồng nghĩa chồng lấn và ngân sách. Ghi nhận lỗi thay vì tự bổ sung câu trả lời.
3. **Đưa từ điển ra file dữ liệu:** khi danh sách đồng nghĩa thường xuyên thay đổi, chuyển `QUERY_SYNONYM_GROUPS` sang CSV/JSON có kiểm duyệt để người vận hành cập nhật mà không sửa mã.
4. **Bật Gemini qua n8n:** làm sau khi có API/credentials và quy trình giám sát. Giữ lookup có cấu trúc cho giá, tồn kho, đặt hàng và dùng Gemini chủ yếu để diễn đạt/phân loại.
5. **Bổ sung RAG:** khi tri thức vượt quá bảng FAQ, lập chỉ mục tài liệu đã duyệt, lấy các đoạn liên quan làm ngữ cảnh, và yêu cầu câu trả lời bám nguồn. Cập nhật giá/tồn kho vẫn lấy từ bảng dữ liệu trực tiếp.
6. **Fine-tuning chỉ khi cần:** dùng ví dụ đã duyệt để cải thiện giọng văn/định dạng/nhận diện ý định; không dùng làm nơi lưu dữ kiện hay giá có thể thay đổi.

## Giới hạn hiện tại

Mở rộng đồng nghĩa và sửa lỗi gõ giúp tăng khả năng tìm thấy tri thức đã có; chúng chưa phải tìm kiếm ngữ nghĩa bằng embeddings. Từ điển hiện được quản lý trong mã. Hội thoại không tự biến thành dữ liệu huấn luyện; cần người duyệt rồi mới bổ sung vào catalog hoặc từ điển.
