# Hướng dẫn Claude – Chatbot AI Siêu thị DT

Tài liệu này là hướng dẫn làm việc cho Claude khi đọc, sửa, kiểm tra và mở rộng repo. Hãy đọc tài liệu này cùng `AGENTS.md`; khi có mâu thuẫn, quy tắc nghiệp vụ trong `AGENTS.md` được ưu tiên. Không xem tài liệu hướng dẫn cũ, mã nguồn hoặc kiến thức bên ngoài là bằng chứng để tự tạo dữ kiện kinh doanh.

## 0. Cách làm việc (ưu tiên cao nhất)

- Trả lời cực ngắn gọn, không tường thuật từng bước đang làm.
- Chỉ chạy đúng lệnh test liên quan đến file vừa sửa, không quét lại toàn bộ.
- Khi xong chỉ báo: nguyên nhân (1 câu), file đã sửa, kết quả test.

## 1. Mục tiêu và nguyên tắc ưu tiên

Dự án cung cấp chatbot tư vấn bán hàng cho Siêu thị DT, gồm tra cứu sản phẩm/chính sách, ghi nhớ ngữ cảnh, tạo và xác nhận đơn, chuyển nhân viên, giao diện quản trị và các tích hợp ngoài. Mã nguồn hiện có thêm các luồng Facebook Messenger, chương trình khuyến mãi, hình ảnh và nhiều bộ não AI; trước khi sửa một luồng, hãy lần theo mã thực tế và kiểm thử liên quan.

Thứ tự ưu tiên khi phát triển:

1. Không bịa thông tin sản phẩm, giá, tồn kho, thành phần, công dụng, cách dùng/bảo quản hoặc chính sách.
2. Không làm sai an toàn đơn hàng, quyền sở hữu phiên, chống ghi trùng, quyền riêng tư hoặc chuyển tiếp nhân viên.
3. Giữ nguyên quy tắc hội thoại, hợp đồng API, cấu trúc dữ liệu và các bất biến kiểm thử hiện có.
4. Thay đổi nhỏ, có thể xem xét, bám theo mẫu và kiến trúc hiện tại; cập nhật tài liệu liên quan khi quy trình thực sự đổi.

## 2. Nguồn dữ liệu và quy tắc nghiệp vụ bắt buộc

### Nguồn dữ liệu kinh doanh được phép

Chỉ sử dụng dữ kiện kinh doanh đã được xác nhận trong ba nguồn gốc:

- `data/sheets/Products.csv` – danh mục sản phẩm runtime (44 mã theo quy tắc dự án; `BJVVQ` phải giữ `in_stock=FALSE`).
- `data/sheets/Policies_FAQ.csv` và bản gốc/seed `seed/Policies_FAQ.csv`.
- `docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md`.

Trong chế độ local, `app/sheets_store.py` khởi tạo các CSV runtime trong `data/sheets/` từ `seed/` nếu chưa có. Hãy xác nhận file runtime và seed trước khi biên tập; file runtime có thể chứa dữ liệu phát sinh khi chạy và thường không phải nội dung cần commit. Không tự đồng bộ hay ghi đè giữa chúng nếu chưa xác định rõ mục tiêu thay đổi.

Không dùng kiến thức phổ thông, kết quả tìm kiếm, lời khách hàng hoặc suy luận của mô hình để thêm dữ kiện vào FAQ, prompt hay câu trả lời trong Python. Ví dụ bị cấm nếu không có trong nguồn: tác động hormone/dậy thì, calo chưa công bố, bảo quản ngăn đá, dấu hiệu cảm quan để kết luận hàng hỏng, ghi thiệp hoặc giao gấp chưa niêm yết. Có thể tìm hiểu kỹ thuật lập trình từ nguồn ngoài; không dùng nguồn đó làm dữ liệu kinh doanh.

Nếu thiếu thông tin, dùng nguyên văn câu:

> Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ

Gán `business_state` phù hợp là `CONSULT_MISSING_FIELD` hoặc `CONSULT_SUGGEST_HANDOFF` để đưa câu hỏi vào **Câu hỏi AI chưa hiểu** trên `/admin`.

Nếu khách hỏi sản phẩm shop chưa kinh doanh (ví dụ yến thô nguyên tổ, yến tinh chế khô, saffron, nhân sâm), câu đầu tiên nêu rõ shop hiện chưa kinh doanh; sau đó chỉ gợi ý đúng một sản phẩm thay thế gần nhu cầu nhất. Lấy tên/giá/tồn kho trực tiếp từ catalog; không biến sản phẩm thay thế thành sản phẩm khách hỏi.

### Mạch hội thoại và giọng trả lời

- Duy trì `active_product` xuyên các lượt hỏi tiếp theo như giá, cách dùng, biếu tặng, dùng hằng ngày và đặt hàng. Chỉ chuyển khi khách chủ động đổi dòng hoặc có quy tắc đặc thù đã xác nhận: “cho ông bà” có thể gợi `DTNest` không đường Isomalt; “cho bé” chuyển sang dòng Yến trẻ em.
- Lưu nhu cầu đã biết trong `<ngu_canh_phien>`/ngữ cảnh phiên bền vững; không hỏi lại điều khách đã trả lời. Mục tiêu duy trì mạch 20–30 lượt trong khi lịch sử thô gọn.
- Trả lời trực tiếp ngay câu đầu, dưới 120 từ, trừ yêu cầu cần danh sách đầy đủ như “tìm hiểu sản phẩm”, “có những loại nào”, “bảng giá”. Tối đa một câu hỏi dẫn dắt, đúng bước kế tiếp. Câu hỏi thuần chính sách/FAQ cần trả lời dứt điểm, không thêm câu hỏi bán hàng.
- Không đưa lời khuyên điều trị bệnh hoặc tuyên bố sức khỏe ngoài nội dung được công bố trong nguồn.

## 3. Quy tắc kỹ thuật và bất biến

- Không sửa CSV bằng cách ghép chuỗi/văn bản thô. Khi tạo/cập nhật `Policies_FAQ.csv`, dùng Python `csv.DictWriter(..., quoting=csv.QUOTE_MINIMAL)` và giữ đúng header, thứ tự cột, encoding UTF-8, newline và kiểu dữ liệu hiện có.
- Chuẩn hóa tiếng Việt không dấu có ranh giới từ. Dùng regex như `\byen\b` hoặc `\bship\b`; không dùng substring như `"yen" in text` dễ khớp nhầm `van chuyen`, `chuyen khoan`, `nguyen`.
- Giữ `POL_EDGE_FLIGHT` ở `priority_tier=3` và giữ nội dung có cụm `máy bay`.
- Giữ `BJVVQ` ở `in_stock=FALSE`.
- Giữ nguyên hợp đồng JSON đúng 10 mục của prompt n8n/Gemini. Trước khi đổi prompt, kiểm tra định dạng hiện hành trong workflow/prompt và các bài kiểm thử; không suy đoán tên hay kiểu 10 trường.
- Không làm suy yếu kiểm tra quyền sở hữu phiên (`403`), khóa xác nhận đơn chống nhấn đúp, kiểm tra lại giá hiện hành, ID đơn ổn định/idempotency, xác thực webhook, giới hạn tốc độ hoặc lọc dữ liệu cá nhân trong log.
- Không commit bí mật, token, khóa API, dữ liệu khách hàng hoặc file môi trường cục bộ. Dùng `.env.example` làm mẫu an toàn; kiểm tra `.gitignore` trước khi thêm file dữ liệu/runtime.

## 4. Bản đồ repo và nơi thực hiện thay đổi

| Khu vực | Vai trò |
| --- | --- |
| `app/main.py` | Tạo FastAPI app, vòng đời ứng dụng, API website, webhook và mount giao diện. |
| `app/mvp_engine.py` | Điều phối nghiệp vụ chatbot local, tư vấn và luồng đơn hàng. |
| `app/catalog_lookup.py` | Đọc/tìm catalog, chuẩn hóa câu hỏi, thuộc tính và ngữ cảnh phiên. |
| `app/sheets_store.py` | Adapter CSV local, khởi tạo từ `seed/`, đọc/ghi sản phẩm, FAQ, đơn, hỗ trợ và các bảng runtime. |
| `app/storage.py` | SQLite/Postgres, phiên, lịch sử hội thoại, ngữ cảnh và đơn nháp. |
| `app/schemas.py` | Hợp đồng request/response và mô hình dữ liệu API. |
| `app/admin_api.py` | API quản trị, takeover, trả lời khách, câu hỏi chưa hiểu và cập nhật dữ liệu qua admin. |
| `app/ai_prompt_spec.py` | Phân loại/chuẩn hóa đầu vào và quy tắc prompt an toàn. |
| `app/brain_tiers.py`, `app/qwen_chat.py`, `app/gemini_chat.py` | Chọn tuyến xử lý và tích hợp các bộ não Qwen/Gemini; kiểm tra đầu ra model trước khi áp dụng. |
| `app/n8n_client.py`, `n8n/*.json` | Gọi webhook và định nghĩa workflow tích hợp. |
| `app/facebook_messenger.py` | Nhận/gửi webhook Messenger, ánh xạ phiên và định dạng phản hồi. |
| `app/promotions_engine.py` | Đọc và tính khuyến mãi theo cấu hình dữ liệu hiện có. |
| `app/vision_inspector.py` | Nhận ảnh an toàn và luồng kiểm tra ảnh/HSD. |
| `frontend/` | Giao diện chat/admin. Kiểm tra endpoint và payload backend liên quan khi sửa. |
| `seed/` | Bộ dữ liệu khởi tạo/mẫu được quản lý trong repo. |
| `data/sheets/`, `data/local_dev.db`, `data/uploads/` | Dữ liệu runtime local; không mặc định là file nguồn để commit. |
| `sql/` | Schema/migration SQL. Thay đổi schema cần tương ứng với storage SQLite/Postgres và quy trình migration hiện có. |
| `tests/` | Kiểm thử hồi quy nghiệp vụ, tích hợp, admin, Messenger, khuyến mãi, hình ảnh và định tuyến AI. |
| `docs/` | Hướng dẫn dữ liệu, kiến trúc/nâng cấp AI, tích hợp, demo và báo cáo. |

Điểm vào server phát triển theo README là `uvicorn app.main:app`; cấu hình được đọc từ `.env` và môi trường trong `app/config.py`. Giá trị `ORCHESTRATOR_MODE` mặc định trong mã hiện là `auto`; kiểm tra `app/config.py` và `.env` thực tế trước khi mô tả/chạy hệ thống. `local` xử lý bằng engine nội bộ; `n8n` chuyển điều phối qua webhook khi dịch vụ được cấu hình. Không mặc định rằng Gemini hay Qwen đang hoạt động chỉ vì thư viện/luồng tích hợp tồn tại.

## 5. Quy trình phát triển cho mọi thay đổi

1. **Xác định phạm vi:** đọc `AGENTS.md`, phần liên quan trong tài liệu này, README và hướng dẫn cập nhật dữ liệu nếu đụng đến CSV. Kiểm tra trạng thái Git để không ghi đè thay đổi đang có của người dùng.
2. **Tìm luồng thật:** lần theo endpoint → engine/service → storage/data → response/UI. Đọc test hiện hữu có liên quan trước khi sửa; tìm các trường `business_state`, `active_product`, payload hoặc schema được luồng sử dụng.
3. **Xác nhận dữ kiện:** mọi claim kinh doanh phải có nguồn gốc cụ thể. Khi chưa có, dùng xử lý thiếu dữ liệu/chuyển nhân viên thay vì điền giả định.
4. **Sửa tối thiểu và đồng bộ:** thay đổi logic tại module sở hữu trách nhiệm; giữ tương thích API, schema và frontend. Nếu đổi dữ liệu, dùng writer đúng chuẩn. Nếu đổi schema, cập nhật các backend và SQL cần thiết. Nếu đổi prompt/workflow, giữ JSON 10 mục và kiểm tra consumer.
5. **Bổ sung hồi quy:** thêm hoặc cập nhật ca kiểm thử sát hành vi, gồm trường hợp biên và nhánh lỗi phù hợp. Không xóa/né một bất biến chỉ để làm test xanh.
6. **Kiểm tra:** chạy nhóm test liên quan trước, rồi bộ đầy đủ khi thay đổi rộng. Theo README, lệnh Windows là `\.venv\Scripts\pytest.exe tests -v`. Kiểm tra thêm `git diff --check`, diff, file CSV và không để lại bí mật hoặc artifact runtime. Nếu chưa chạy kiểm tra, nêu rõ điều đó khi bàn giao.
7. **Bàn giao:** tóm tắt file/luồng đổi, lý do, kiểm tra đã chạy và giới hạn còn lại. Không khẳng định tính năng đã được xác minh nếu chưa chạy kiểm tra tương ứng.

## 6. Quy trình cập nhật dữ liệu

1. Xác định nơi cần cập nhật: nguồn được quản lý trong Git (`seed/`/tài liệu gốc), runtime local (`data/sheets/`) hay Google Sheets của môi trường n8n. Không nhầm bản runtime với dữ liệu nguồn cần commit.
2. Chỉ cập nhật dữ kiện đã được xác minh bởi người có thẩm quyền và ghi vào nguồn gốc phù hợp. Sản phẩm mới phải có mã duy nhất và dữ liệu đúng cột; giá là số nguyên VND; tồn kho là `TRUE`/`FALSE`; để trống trường chưa biết thay vì đoán.
3. FAQ cần `policy_id` duy nhất, từ khóa gần cách khách hỏi và nội dung có điều kiện rõ ràng. Dùng writer CSV chuẩn. Đồng bộ seed/runtime/Google Sheets theo quy trình triển khai đang dùng, không tự sao chép mù quáng.
4. Kiểm tra header, số cột, dấu phẩy/ngoặc kép trong nội dung, UTF-8, mã trùng và bất biến `BJVVQ`/`POL_EDGE_FLIGHT`.
5. Kiểm tra lại truy vấn tiếng Việt có dấu/không dấu và biến thể liên quan; bảo đảm câu hỏi ngoài catalog chuyển đúng trạng thái thiếu thông tin.

Chi tiết cột và quy trình dữ liệu nằm trong `docs/HUONG_DAN_CAP_NHAT_DU_LIEU.md`. Tài liệu đó có thể chứa ví dụ/demo giá cũ; không xem ví dụ là giá hiện hành, hãy đọc catalog hiện tại.

## 7. Kiểm thử và tiêu chí hoàn tất

Các bài test được chia theo nghiệp vụ (tên file là chỉ dẫn, không thay cho việc đọc nội dung):

- Tư vấn, ngữ cảnh, thiếu dữ liệu: `test_consultation_rules_upgrade.py`, `test_context_lock_offtopic_and_gemini_fallback.py`, `test_stage3_consult.py`.
- Tích hợp, đơn nháp/chốt đơn và hồi quy luồng: `test_stage2_integration.py`, `test_stage4_5_full_mvp.py`, `test_production_traps_and_concise_sync.py`.
- Facebook, takeover, admin và khuyến mãi: `test_facebook_messenger_and_context.py`, `test_admin_and_live_takeover.py`, `test_promotions_engine_and_admin.py`.
- Ảnh/HSD và định tuyến nhiều bộ não: `test_expiry_vision_and_photo_upload.py`, `test_three_brain_qwen_routing.py`.
- Bộ câu hỏi hồi quy: `test_100_questions_regression.py`.

Thay đổi chỉ hoàn tất khi:

- Không có dữ kiện kinh doanh mới không truy được về nguồn gốc.
- Nhánh thiếu dữ liệu, khóa `active_product`, giới hạn trả lời và trạng thái handoff vẫn đúng.
- Không phá hợp đồng JSON/payload, schema, bảo mật phiên hay bất biến dữ liệu.
- Test phù hợp được cập nhật/chạy hoặc phần chưa xác minh được nêu rõ.
- Diff không chứa dữ liệu runtime, bí mật hay thay đổi ngoài phạm vi.

## 8. Quy trình mở rộng trong tương lai

- **Tri thức/cách hỏi mới:** trước tiên bổ sung dữ kiện đã xác minh vào nguồn catalog/FAQ; chỉ thêm từ đồng nghĩa hoặc logic tìm kiếm sau đó. Log câu hỏi chưa trả lời để nhân viên duyệt trước khi biến thành dữ liệu.
- **Tích hợp model/RAG mới:** dùng model để phân loại/diễn đạt dựa trên dữ liệu truy xuất; giá/tồn kho/đơn hàng phải tiếp tục lấy từ nguồn có cấu trúc. Kiểm tra đầu ra trước khi áp dụng và có fallback/handoff rõ ràng.
- **Kênh mới:** ánh xạ danh tính kênh sang session ổn định, xác thực webhook, chống xử lý trùng, tuân thủ giới hạn payload/ký tự và dùng chung logic nghiệp vụ thay vì sao chép câu trả lời có dữ kiện.
- **Schema/tính năng lưu trữ:** lập kế hoạch tương thích SQLite và Postgres, migration có thể triển khai, phục hồi lỗi và tính lặp an toàn. Thêm test cho timeout, ghi trùng và cạnh tranh nếu luồng có side effect.
- **Thay đổi chính sách kinh doanh:** phải có nội dung được chủ dự án xác nhận, cập nhật nguồn dữ liệu chuẩn, runtime/Sheets theo quy trình, test hồi quy và tài liệu vận hành. Không để prompt hoặc mã Python trở thành nguồn chính sách song song.
- **Triển khai:** kiểm tra cấu hình môi trường, secrets, webhook, health endpoint `/api/v1/health`, log đã che PII và kế hoạch rollback. Không đưa endpoint nội bộ, token hoặc dữ liệu khách hàng vào tài liệu công khai.

## 9. Tài liệu nên đọc theo công việc

- Quy tắc bắt buộc: `AGENTS.md`.
- Chạy hệ thống và kiểm thử: `README.md`.
- Cập nhật catalog/chính sách: `docs/HUONG_DAN_CAP_NHAT_DU_LIEU.md`.
- Kiến trúc và lộ trình AI: `docs/AI_BRAIN_UPGRADE.md`.
- Tích hợp Facebook/đào tạo AI: `docs/HUONG_DAN_TICH_HOP_FACEBOOK_VA_DAO_TAO_AI.md`.
- Dữ kiện kinh doanh chuẩn: `docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md` và các CSV được nêu ở mục 2.

Tài liệu vận hành có thể chậm hơn mã nguồn. Khi phát hiện sai khác, kiểm tra mã, cấu hình, workflow và dữ liệu đang dùng; sửa tài liệu cùng thay đổi có liên quan để tránh truyền đạt trạng thái cũ.
