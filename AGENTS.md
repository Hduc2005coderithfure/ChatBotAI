# Quy tắc Dự án – Chatbot AI Siêu thị DT (sieuthidt.com)

## 1. Nguyên tắc Tuyệt đối Không bịa đặt Dữ liệu (Ưu tiên cao nhất)
- Chỉ sử dụng các thông số, giá bán, tồn kho, thành phần, công dụng, hướng dẫn sử dụng/bảo quản và chính sách có trong **3 nguồn dữ liệu gốc của dự án**:
  1. `data/sheets/Products.csv` (44 mã sản phẩm niêm yết, `BJVVQ` tạm hết hàng `FALSE`).
  2. `data/sheets/Policies_FAQ.csv` (và bản sao `seed/Policies_FAQ.csv`).
  3. `docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md`.
- **Cấm tuyệt đối** dùng kiến thức phổ thông bên ngoài để tự thêm vào FAQ, prompt hay câu trả lời Python các chi tiết không có trong dữ liệu gốc (ví dụ: khẳng định hormone/dậy thì sớm, số calo chưa công bố, hướng dẫn bảo quản ngăn đá, dấu hiệu cảm quan hàng hỏng, lời hứa dịch vụ ghi thiệp hay ship gấp chưa niêm yết).
- Khi thiếu dữ liệu khách hỏi: dùng câu chuẩn *"Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"* và gán `business_state` là `CONSULT_MISSING_FIELD` hoặc `CONSULT_SUGGEST_HANDOFF` để câu hỏi tự động đẩy lên mục **Câu hỏi AI chưa hiểu** trên `/admin`.
- Khi khách hỏi sản phẩm chưa kinh doanh (yến thô nguyên tổ, yến tinh chế khô, saffron, nhân sâm...): **câu đầu tiên** phải nói rõ shop hiện chưa kinh doanh, sau đó chỉ gợi ý **đúng 1 sản phẩm thay thế** sát nhu cầu nhất (lấy giá động từ `Products.csv`, cấm đánh tráo khái niệm).

## 2. Quy tắc Ngữ cảnh, Khóa mạch & Phong cách Trả lời
- **Khóa mạch `active_product`**: Mọi lượt hỏi nối tiếp (*dùng hằng ngày, biếu tặng, giá bao nhiêu, cách dùng, đặt hàng...*) phải bám chặt sản phẩm/dòng đang xem; chỉ tự chuyển/gợi mở thêm khi gặp đối tượng đặc thù (*cho ông bà* → gợi thêm `DTNest` không đường Isomalt; *cho bé* → chuyển sang dòng Yến trẻ em) hoặc khi khách chủ động đổi dòng.
- **Trí nhớ tiết kiệm Token**: Giữ cửa sổ lịch sử thô gọn nhẹ kết hợp khối `<ngu_canh_phien>` lưu bền vững trong DB (`active_product` + nhu cầu đã biết) để giữ đủ mạch 20–30 lượt và **không bao giờ hỏi lại** thông tin khách đã trả lời.
- **Độ dài & Dẫn dắt**: Trả lời thẳng câu hỏi ngay câu đầu tiên, giữ gọn **dưới 120 từ** (ngoại lệ: khi khách hỏi *"tìm hiểu sản phẩm..."*, *"có những loại nào"* hoặc *"bảng giá"* thì giữ đủ danh sách quy cách). Cuối câu đặt tối đa 1 câu hỏi dẫn dắt theo đúng bước tiếp theo; riêng câu hỏi thuần chính sách/FAQ (ship, giờ mở cửa, HSD, chứng nhận) trả lời dứt điểm, không chèn câu hỏi bán hàng.

## 3. Ràng buộc Kỹ thuật Bắt buộc
- **Không sửa tay CSV bằng văn bản thô**: Luôn sinh/cập nhật `Policies_FAQ.csv` bằng `csv.DictWriter(..., quoting=csv.QUOTE_MINIMAL)` để tránh dấu phẩy trong `title`/`content` làm lệch cột.
- **Khớp từ khóa tiếng Việt không dấu**: Dùng ranh giới từ regex (`\byen\b`, `\bship\b`), không dùng substring `"yen" in text` vì sẽ khớp nhầm `"van chuyen"`, `"chuyen khoan"`, `"nguyen"`.
- **Giữ bất biến kiểm thử**: Duy trì `POL_EDGE_FLIGHT` ở `priority_tier=3` (nội dung có `"máy bay"`), giữ `BJVVQ` `in_stock=FALSE`, và luôn giữ nguyên định dạng JSON 10 mục trong prompt n8n/Gemini.

## 4. Quy tắc làm việc của duc (áp dụng cho mọi agent: Claude, Codex, Gemini)
- **Phạm vi**: chỉ làm tích hợp Facebook Messenger. Không thêm Telegram/Zalo/nền tảng khác, admin chỉ có đăng nhập tài khoản + mật khẩu khi mở qua tunnel (`app/admin_auth.py`, duc chốt 17/12), **không sửa giao diện** (frontend/) nếu chưa được duc yêu cầu.
- **Câu trả lời cho khách phải ngắn**: khách không đọc tin dài. Không viết "còn hàng"; chỉ nói khi hết hàng.
- **Chuyển nhân viên**: chỉ khi khách nhất quyết đòi, hoặc đơn hàng thật sự phức tạp. Còn lại cứ trả lời.
- **Không bịa dữ liệu sản phẩm** (xem mục 1). Thiếu dữ liệu thì dùng câu chuẩn, không đoán.
- **Không đụng vào**: `.env`, khóa API, `data/*.db`, workflow n8n (duc tự dán prompt vào n8n).
- **Trước khi báo xong**: chạy `python -m pytest -q` và nêu rõ kết quả. Test hỏng thì báo đúng sự thật, không tắt/bỏ qua test.
- **Git**: làm trên nhánh riêng, không push vào `main`, không viết lại lịch sử. Cả team cùng pull repo nên sửa ít, đúng chỗ, tránh xung đột. duc tự merge PR.
- **Báo cáo**: tóm tắt ngắn bằng tiếng Việt: đã đổi file nào, vì sao, test ra sao.

## 4b. Quy tắc cho cả nhóm khi vibe-code (bắt buộc, duc chốt 18/12)
1. **Chỉ sửa đúng luồng của mình (cập nhật 28/12):** **Lưu:** luồng 1, 2. **duc (anh):** luồng 3, 4. **Lộc:** luồng 5, 6. Xem file cần sửa ở `docs/BANG_TRA_LUONG_FILE.md`. Việc ngoài luồng: chỉ test và báo lỗi, không tự sửa đè.
2. **Không tạo file mới, không đổi tên, không dời, không xóa file.** Sửa vào file có sẵn. Thật sự cần file mới thì hỏi duc trước. Tên file CSV, `.py`, `.json`, ảnh sản phẩm đều được code gọi bằng tên cố định, đổi là hỏng.
3. **Sửa nhỏ, đúng chỗ.** Mỗi PR một việc, không "tiện tay" sửa chỗ khác, không format lại cả file, không đổi tên hàm hoặc biến đang dùng ở nơi khác.
4. **`app/main.py` và `app/mvp_engine.py` là file chung của mọi luồng.** Muốn sửa phải báo cả nhóm trước, và chỉ sửa đoạn nhỏ cần thiết. Không sắp xếp lại, không tách file.
5. **Sửa nội dung thì ưu tiên sửa CSV** (`seed/*.csv`) trước khi sửa code. Không bịa dữ liệu sản phẩm, giá hoặc chính sách ngoài những gì có trong CSV.
6. **Mỗi lỗi sửa xong phải có test đi kèm**, thêm vào file test có sẵn của luồng đó. Không xóa, không tắt, không sửa test cũ cho vừa với code mới. Test cũ hỏng nghĩa là code mới sai.
7. **Chạy `python -m pytest -q` trước khi mở PR** và ghi kết quả vào PR. Không mở PR khi còn test hỏng.
8. **Không dán key, mật khẩu, token vào code, vào tin nhắn hay vào PR.** Không commit `.env`, `data/*.db`, `data/ai_training/review/`.
9. **Không tự sửa prompt AI** (`app/ai_prompt_spec.py`) và không sửa workflow n8n. Đề xuất cho duc, duc quyết định.
10. **Không merge PR của mình.** duc merge. Không push vào `main`, không viết lại lịch sử.
11. **Khi nhờ AI (Claude, Codex, Gemini) sửa code:** dán nguyên quy tắc 1 đến 12 vào lời nhờ, và kiểm tra lại danh sách file đã đổi (`git status`) trước khi commit. Thấy file lạ nằm ngoài luồng của mình thì hoàn tác file đó.
12. **Báo cáo và kết quả test chỉ gộp vào MỘT file Word cho mỗi đợt, viết cho người đọc.** Cột bắt buộc: câu hỏi của khách, kết quả thực tế của bot, kết quả cần đạt, Đạt hay Lỗi, ô để duc duyệt. Không đưa duc file `.json` hay `.tsv` để đọc. Kết quả chạy thử từng lần (json, log) ghi vào thư mục tạm ngoài dự án, xong việc thì xóa. Mỗi lần cập nhật thì ghi đè lên đúng file Word đó, không tạo thêm file mới mỗi lần test. Không commit file báo cáo hay file kết quả test vào dự án chính khi duc chưa duyệt.

## 4c. Khung định tuyến & 7 quy tắc chống "sửa chỗ này sai chỗ kia" (bắt buộc từ 26/12/2026)
Bám sát báo cáo `docs/kiem_thu/LOI_6_LUONG_CHIEU_26_12.docx` (**173 lỗi / 564 lượt**, hơn nửa số lỗi đến từ lớp câu trả lời viết sẵn bắt từ khóa khi chưa đủ ý). Mọi người và mọi agent phải tuân thủ **7 luật khóa kiến trúc** sau:

1. **Một thứ tự ưu tiên duy nhất (Single Routing Contract):** An toàn & Sức khỏe / Handoff bắt buộc (L5 sự cố thật, đòi người thật, y tế) → Hậu chốt & Hủy đơn → Đọc cấu trúc có điều kiện đầy đủ (L3 `need_picker`, L4 `cart_edit` / `turn_reader`) → Câu trả lời viết sẵn đủ ý (FAQ/L1/L2) → AI (Qwen/Gemini) → Dự phòng. Cấm chèn thêm nhánh early-return cắt ngang ở `app/main.py` ngoài thứ tự trong `docs/BANG_TRA_LUONG_FILE.md`.
2. **Đủ ý mới được bắt (Fail-Closed Rule Matching):** Một rule regex/viết sẵn **chỉ được trả lời** khi đã phủ hết mọi ý khách hỏi trong câu (giá, dung tích, thành phần, cách dùng, điều kiện tiền/đối tượng, ngoại lệ). Nếu chỉ khớp một phần hoặc còn vế chưa hiểu → **bắt buộc trả `None`**, nhường tầng sau hoặc AI. Không trả lời bảng giá cho câu hỏi cách dùng; không cắt bỏ vế giá trong câu trộn bẫy.
3. **Không đụng vào giỏ hàng khi chưa có ý định đặt rõ:** Câu hỏi giá/so sánh/gợi ý/có `?`/từ nghi vấn (`có ngọt`, `mấy hũ`, `ngân sách`, `tham khảo`, `để xem`) **tuyệt đối không** thêm/đổi/xóa món trong `draft_order`. SĐT/địa chỉ trong luồng **phiếu CSKH** (`pending_support_id`, `flow5_pending`) và câu **ngoài lề** (vd: *"mai Đà Lạt có lạnh không"*) **cấm rò sang** tên/địa chỉ đơn nháp.
4. **Một nguồn dữ liệu & một giọng xưng hô:** Không hardcode giá, quy cách, thời hạn (`48 giờ`, `14 ngày`, `07 ngày làm việc`, `03 ngày làm việc`, `07:30–21:00`) rải rác ở nhiều file Python. Thống nhất bot xưng **"em"**, gọi khách **"anh/chị"** (biết giới tính thì gọi đúng anh/chị; tránh gọi khách là `"mình"`). Thiếu dữ liệu phải gắn `CONSULT_MISSING_FIELD` / `CONSULT_SUGGEST_HANDOFF` kèm xin SĐT/lập phiếu nếu khách cần kiểm tra (tránh hẹn suông).
5. **Tách lõi logic khỏi `app/mvp_engine.py` (không phình thêm):** `app/mvp_engine.py` đã ~9.700 dòng. Mỗi luồng đã có module riêng (`need_picker.py` cho L3, `cart_edit.py` cho L4, `line_context.py` cho L1, `curated_answers.py` cho FAQ/L5); khi sửa logic luồng nào thì đặt vào module sở hữu luồng đó, chỉ giữ phần gọi mỏng trong `mvp_engine.py` / `main.py`.
6. **Sửa một luồng → kiểm tra chéo theo ma trận (Anti-Regression Gate):** Không chỉ chạy 1 file test vừa thêm. Phải chạy toàn bộ test của luồng bị ảnh hưởng theo bảng **Ma trận chống gãy chéo** ở `docs/BANG_TRA_LUONG_FILE.md` (đặc biệt khi chạm `followup_answers.py`, `need_picker.py`, `curated_answers.py`, `catalog_lookup.py`, `mvp_engine.py`, `main.py`). Khi thêm bản sửa lỗi mới cho một luồng, **bắt buộc** thêm ít nhất 1 ca đối chứng âm (*negative test* — đảm bảo luồng bên cạnh không bị bắt nhầm).
7. **Cấm âm thầm thất bại & cấm lệch bản sao:**
   - Khi sửa `app/ai_prompt_spec.py` → bắt buộc chạy `scripts/sync_system_prompt.py` để đồng bộ `system_prompt_facebook.md` + `n8n/*.json` và kiểm tra `test_system_status.py` (`prompt_sync == ok`).
   - Ghi đơn/phiếu lên Google Sheets lỗi phải ghi log cảnh báo & giữ outbox retry, tuyệt đối không nuốt lỗi im lặng.
   - Đang có agent khác sửa file lõi (`git status` bẩn) → dừng, không sửa đè cùng file.

## 5. Phân vai khi nhiều agent cùng làm
- **Claude** (quản lý): lập kế hoạch, chia việc, review, viết báo cáo Word cho duc duyệt trước khi đổi code.
- **Codex**: sửa code theo việc nhỏ, rõ ràng, có tiêu chí hoàn thành.
- **Gemini**: đọc khối lượng lớn (CSV, log phiên chat), rà soát, tìm lỗi, viết thêm test. Dùng ít để tiết kiệm hạn mức chung với bot.
- Mỗi agent làm trên **một nhánh/worktree riêng** (xem `scripts/giao_viec.ps1`), không sửa cùng một file cùng lúc.

## 6. Trạng thái hiện tại (cập nhật 26/12/2026)
- Báo cáo mới nhất (`docs/kiem_thu/LOI_6_LUONG_CHIEU_26_12.docx`, 564 lượt): **149 Đạt / 242 Tạm / 173 Lỗi (31%)**.
  - **L5 (Chuyển nhân viên):** 58/114 Lỗi (51%) — yếu nhất (20 lượt thiếu dữ liệu hẹn kiểm tra suông không lập phiếu, 16 lượt sỉ/VAT không lập phiếu, 10 lượt đòi gặp người không chuyển).
  - **L3 (Tư vấn theo đối tượng/ngân sách):** 27/60 Lỗi (45%) — chạy tại máy không Gemini.
  - **L6 (Ngoài phạm vi/bẫy):** 34/104 Lỗi (33%).
  - **L1 (Chào/hỏi nhu cầu):** 28/106 Lỗi (26%).
  - **L2 (Giá/thông tin món):** 20/108 Lỗi (19%).
  - **L4 (Nhận đơn):** 6/72 Lỗi (8%) — đã cải thiện rõ rệt (đã tách `app/cart_edit.py` và sửa lỗi mất địa chỉ).
- Nhánh đang mở trên máy duc: `claude/luong3-4-sua` (đang có thay đổi chưa commit ở `app/cart_edit.py`, `app/followup_answers.py`, `app/main.py`, `app/mvp_engine.py`, `app/need_picker.py`, `app/turn_reader.py`). **Không sửa đè các file này cho tới khi phiên Claude kết thúc.**
- Việc ưu tiên khung kế tiếp (sau khi Claude chốt nhánh hiện tại): (1) đồng bộ `prompt_sync` (`ai_prompt_spec.py` + 48h/QĐ5 → `scripts/sync_system_prompt.py`), (2) gom các điểm gọi lặp trong `app/main.py` thành 1 chuỗi định tuyến duy nhất theo mục 4c, (3) thêm cảnh báo khi ghi Google Sheets lỗi + sửa nhóm lỗi L5 & L3.
