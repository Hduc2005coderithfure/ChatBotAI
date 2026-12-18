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
1. **Chỉ sửa đúng luồng của mình.** Tài: luồng 3. Lưu: luồng 6. duc: luồng 1, 2, 4, 5. Xem file cần sửa ở `docs/BANG_TRA_LUONG_FILE.md`. Việc ngoài luồng: hỏi duc trước.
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

## 5. Phân vai khi nhiều agent cùng làm
- **Claude** (quản lý): lập kế hoạch, chia việc, review, viết báo cáo Word cho duc duyệt trước khi đổi code.
- **Codex**: sửa code theo việc nhỏ, rõ ràng, có tiêu chí hoàn thành.
- **Gemini**: đọc khối lượng lớn (CSV, log phiên chat), rà soát, tìm lỗi, viết thêm test. Dùng ít để tiết kiệm hạn mức chung với bot.
- Mỗi agent làm trên **một nhánh/worktree riêng** (xem `scripts/giao_viec.ps1`), không sửa cùng một file cùng lúc.

## 6. Trạng thái hiện tại (cập nhật 18/12, sửa mục này khi tiến độ đổi)
- Đã merge: PR 29 (cảnh báo AI bận), PR 31 (luồng 4 GĐ1–4), PR 32 (quy tắc 12). PR 33 (sửa tiếp luồng 4 ở chế độ local, không AI) đang mở, duc tự merge.
- Đo local luồng 4 sau PR 33: kịch bản 33/38 Đạt, biến thể 109/176 Đạt, nghiệm thu 33/33, pytest đạt hết. Còn lỗi: câu hỏi về đơn đã có, quên hãng/loại, câu viết tắt, lỗi chính tả.
- Việc tiếp theo: duc merge PR 33, kéo `main` về, khởi động lại server rồi đo lại. Báo cáo duy nhất là file Word luồng 4 ở `docs/kiem_thu/` (nhánh `claude/luong4-bao-cao-word`), cập nhật chính file đó.
- Chờ duc quyết: mua 3 hộp quà có giảm không (bảng khuyến mãi nói giảm 5% và tặng 1 hũ, bảng chính sách nói không giảm).
- Server máy duc cổng 8000 đang để `ORCHESTRATOR_MODE=local` để test. Trước khi cho khách Fanpage dùng phải đổi về `n8n` (n8n ghi đơn vào Google Sheet).
- Chỉ giao sửa code ở một nơi tại một thời điểm để không đè file nhau. Vẫn áp dụng quy tắc 12 và không tạo/dời file khi sửa.
