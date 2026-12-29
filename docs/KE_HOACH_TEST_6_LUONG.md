# Kế hoạch test chi tiết 6 luồng hội thoại – chia việc cho các agent

Bản 4 – 17/12/2026 (Codex làm chính, Claude dùng ít token, Antigravity tạm nghỉ). Dùng lại mỗi lần test: làm từ trên xuống, đánh dấu [x] khi xong.

**Nguyên tắc chính**
- Test **từng luồng một, thật chi tiết**. Luồng hiện tại phải **đạt tiêu chí qua luồng** (mục 5) thì mới sang luồng tiếp theo.
- **Codex làm toàn bộ việc của agent**: script chạy test, soạn kịch bản, chấm, tìm nguyên nhân trong code, sửa code, test hồi quy.
- **Claude điều phối ít token nhất** (xem mục 9): chỉ đọc bản tóm tắt ngắn do Codex và script tạo ra, chỉ soát các câu Lỗi/Tạm đạt, review diff và mở PR. Không đọc cả file kết quả, không chụp màn hình trình duyệt nếu script làm được.
- **duc tự chạy các lệnh copy sẵn** trong file này trên máy mình (không cần Claude mở Remote Control, vì phiên đó cũng tốn token).
- **Antigravity CLI (`agy`, gói Ultra) tạm không dùng** vì đang hết hạn mức. Khi có lại hạn mức, có thể giao lại bước 1 và bước 3 cho `agy` (đổi `-Agent codex` thành `-Agent agy` sau khi `giao_viec.ps1` hỗ trợ).
- **duc duyệt** ở 3 chỗ: kịch bản, báo cáo Word, PR.

---

## 0. Chuẩn bị (làm 1 lần mỗi buổi)

- [ ] `git pull origin main` trong `D:\ChatBotAI_Management`
- [ ] Chạy `CHAY_HE_THONG.bat`. Mở http://127.0.0.1:8000/status: Server, PostgreSQL, n8n, Gemini đều OK
- [ ] Codex còn hạn mức: gõ `codex` rồi `/status` để xem. Hết thì chờ đến giờ hồi lại rồi làm tiếp
- [ ] `scripts/giao_viec.ps1` đã sửa lỗi Codex (chỉ làm 1 lần): Codex 0.178 bỏ cờ `--full-auto`, phải dùng `--sandbox workspace-write`; nội dung việc không dùng dấu ngoặc kép `"` (PowerShell 5.1 bị lỗi). Chưa sửa thì Claude sửa và mở PR trước
- [ ] Không dùng Gemini CLI: nó chỉ còn chạy bằng key miễn phí, dễ ăn chung hạn mức với chatbot
- [ ] Chatbot dùng key miễn phí, model Gemini 3.5 Flash Lite: 15 lượt/phút, 500 lượt/ngày. Script test chờ 5 giây giữa các câu
- [ ] Bot đang chạy qua n8n + Gemini giống Messenger thật. Mỗi câu test tốn 1 lượt Gemini **của chatbot**: một luồng khoảng 25–40 lượt

**Việc làm 1 lần duy nhất (lần test đầu tiên):** Codex viết script chạy test `scripts/chay_luong.py` (xem mục 3, việc C0). Các lần sau chỉ dùng lại.

---

## 1. Phân vai

| Agent | Việc | Không được làm |
|---|---|---|
| **Codex** (agent chính) | Viết script chạy test, phân tích luồng, soạn kịch bản, chấm từng câu, tìm nguyên nhân trong code, sửa code sau khi duc duyệt, viết test hồi quy | Push, merge, sửa `.env`, workflow n8n, giao diện. Sửa code trước khi duc duyệt |
| **Claude** | Điều phối, soát các câu Lỗi/Tạm đạt trong bản tóm tắt, review diff, mở PR | Đọc cả file kết quả, chạy trình duyệt khi script làm được, sửa code trước khi duc duyệt báo cáo |
| **Antigravity `agy`** (tạm nghỉ) | Khi có lại hạn mức: thay Codex ở bước 1 và 3 để Codex rảnh làm bước 5 | Như Codex |
| **duc** | Chạy các lệnh copy sẵn trên máy, nhắn kết quả ngắn cho Claude. Duyệt kịch bản, duyệt file Word (cột 3), merge PR | |

Quy tắc chung cho mọi agent: `AGENTS.md` mục 1–5. Mỗi việc một nhánh riêng `agent/<agent>-<việc>`. Dữ liệu test dùng tên và số điện thoại giả, không xác nhận đơn thật, xong thì hủy đơn nháp.

---

## 2. Thứ tự luồng

| # | Luồng | Trọng tâm khi test | Cách chạy |
|---|---|---|---|
| 1 | Chào hỏi & khám phá | Chào, hỏi danh mục, "có những loại nào", bảng giá, câu nối tiếp ngắn ("còn loại khác", "tất cả", "giá bao nhiêu") | Script |
| 2 | Tư vấn theo đối tượng | Bé (theo tuổi), ông bà, kiêng ngọt/tiểu đường, ăn chay, quà sếp/đồng nghiệp, ngân sách, giữ đúng dòng sản phẩm | Script |
| 3 | Chính sách & CSKH | Ship, phí, COD, kiểm hàng, đổi trả, bảo quản, HSD, chứng nhận, liên hệ | Script |
| 4 | Đơn nháp nhiều lượt | Thêm/bớt/đổi sản phẩm, "tôi một lốc đi", số lượng, khuyến mãi, mã giảm giá | Script (tự kiểm đơn nháp) |
| 5 | Chốt đơn 2 bước | Thông tin người nhận, sửa thông tin, nút xác nhận, hủy | Script gửi cả hành động bấm nút |
| 6 | Y tế & khiếu nại | Bà bầu, bé dưới 1 tuổi, ốm mới khỏi, mệt, ăn kém, thiếu chất, tiểu đường, dị ứng, hàng lỗi/giao thiếu, chuyển nhân viên đúng lúc. Theo **quy tắc y tế** ở mục 4 | Script |

---

## 3. Vòng làm việc cho MỖI luồng (lặp lại 6 lần)

Thay `N` bằng số luồng đang làm.

### C0 – Script chạy test (chỉ lần đầu, Codex)
```powershell
.\scripts\giao_viec.ps1 -Agent codex -Ten script-chay-luong -Viec "Viet scripts/chay_luong.py: doc test_luong/luong_<N>_kich_ban.json (danh sach kich ban, moi kich ban la 1 cuoc chat nhieu cau). Moi kich ban mo 1 phien moi (POST /api/v1/sessions reset=true) roi gui lan luot tung cau toi http://127.0.0.1:8000/api/v1/chat/messages. Luu test_luong/luong_<N>_ket_qua_<ngay>.json gom: kich_ban, stt, cau_hoi, tra_loi, so_tu, so_anh, business_state, integration_mode, draft_order. Tham so: --luong N, --kich-ban <ten> de chay lai 1 kich ban. Cho 5 giay giua moi cau (tham so --cho, mac dinh 5) de khong vuot 15 luot/phut cua Gemini. Khong sua code bot. Them huong dan chay vao dau file."
```
```powershell
.\scripts\giao_viec.ps1 -Agent codex -Ten script-kiem-word -Viec "Viet 2 script. (1) scripts/kiem_tu_dong.py --luong N: doc test_luong/luong_N_ket_qua_<ngay>.json, tu bat loi chac chan: gia khong khop seed/Products.csv, co chu con hang, co ky tu \\n hoac ma san pham, qua 60 tu, chuyen nhan vien, don nhap sai so voi y_dung. Ghi test_luong/luong_N_tu_dong.json. (2) scripts/xuat_word.py --luong N: doc file cham, tao test_luong/luong_N_<ngay>.docx 3 cot Cau hoi / Cau tra loi thuc te / Cau tra loi de xuat sau khi sua, them cot ket qua va bang nhom loi; dong thoi ghi test_luong/luong_N_tom_tat.md toi da 1 trang chi gom so Dat/Tam/Loi, nhom loi, cac cau Loi va Tam dat. Dung python-docx. Khong sua code bot."
```
- [ ] Claude chỉ xem `git diff --stat` và đọc lướt 3 script, chạy thử 1 kịch bản, mở PR. duc merge.

### Bước 1 – Codex phân tích và soạn kịch bản
```powershell
.\scripts\giao_viec.ps1 -Agent codex -Ten luong-N-kich-ban -Viec "Phan tich luong N trong so do 6 luong hoi thoai. Doc seed/Products.csv, seed/Policies_FAQ.csv, seed/Promotions.csv, docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md va code xu ly luong nay trong app/. Soan 6-8 kich ban (moi kich ban 3-6 cau noi tiep nhu khach that): duong chinh, bien the, cau noi tiep ngan khong nhac ten san pham, doi y giua chung, viet khong dau/sai chinh ta, cau mo ho, truong hop bien (het hang BJVVQ, gia ngoai danh muc). Moi cau kem: y_dung (lay tu du lieu, khong bia), dieu_cam (vd: khong 'con hang', khong chuyen nhan vien). Ghi test_luong/luong_N_kich_ban.json. Khong sua file khac."
```
- Đầu ra: `test_luong/luong_N_kich_ban.json`, khoảng 25–40 câu
- [ ] Claude không đọc cả file kịch bản. duc đọc và duyệt luôn; Claude chỉ xem khi duc hỏi câu cụ thể
- [ ] **duc duyệt kịch bản** (đọc lướt 5–10 phút, thêm câu khách thật nếu có)

### Bước 2 – Chạy luồng
- duc chạy: `python scripts/chay_luong.py --luong N` rồi `python scripts/kiem_tu_dong.py --luong N`
- Luồng 4: script lưu luôn đơn nháp sau mỗi câu (`draft_order`), `kiem_tu_dong.py` so sản phẩm, số lượng, giá, khuyến mãi với ý đúng. Không cần mở `/admin`.
- Luồng 5: script gửi cả hành động bấm nút qua API (Codex thêm vào `chay_luong.py`). Claude chỉ mở trình duyệt để xem lại 1–2 câu nghi ngờ, không chạy cả luồng trên trình duyệt.
- Đầu ra: `test_luong/luong_N_ket_qua_<ngày>.json`

### Bước 3 – Codex chấm chi tiết và tìm nguyên nhân
```powershell
.\scripts\giao_viec.ps1 -Agent codex -Ten luong-N-cham -Viec "Doc test_luong/luong_N_kich_ban.json va test_luong/luong_N_ket_qua_<ngay>.json. Cham tung cau: Dat / Tam dat / Loi theo tieu chi trong docs/KE_HOACH_TEST_6_LUONG.md muc 4, doi chieu gia va thong tin voi seed/*.csv. Voi moi cau Tam dat/Loi: ghi ly do, viet cau tra loi dung de xuat (ngan, chi dung du lieu that), va tim nguyen nhan trong code (file, ham, dong) neu tim duoc. Dung them ket qua test_luong/luong_N_tu_dong.json. Gom cac loi cung nguyen nhan thanh nhom. Ghi test_luong/luong_N_cham_<ngay>.json (de xuat_word.py doc). Viet ngan, khong chep lai cau Dat. Khong sua code."
```
- Đầu ra: `test_luong/luong_N_cham_<ngày>.json`, gồm điểm từng câu, nhóm lỗi, nguyên nhân, đề xuất sửa
- Sau đó duc chạy: `python scripts/xuat_word.py --luong N`

### Bước 4 – Báo cáo (máy làm) và Claude soát
- Script `scripts/kiem_tu_dong.py` (Codex viết 1 lần ở C0) tự bắt lỗi chắc chắn, không cần ai đọc: giá sai so với `seed/Products.csv`, có chữ "còn hàng", hiện "\n" hoặc mã sản phẩm, quá 60 từ, chuyển nhân viên. Kết quả ghép vào file chấm.
- Script `scripts/xuat_word.py` (Codex viết 1 lần ở C0) tạo file Word 3 cột **Câu hỏi / Câu trả lời thực tế / Câu trả lời đề xuất sau khi sửa** từ file chấm. Claude không tự gõ báo cáo.
- Claude chỉ đọc `test_luong/luong_N_tom_tat.md` (≤ 1 trang: số Đạt/Tạm/Lỗi, các nhóm lỗi, các câu Lỗi/Tạm đạt) và soát những câu đó với dữ liệu gốc. Câu Đạt chỉ xem ngẫu nhiên 3 câu.
- duc gửi Claude file tóm tắt (hoặc Claude đọc qua quyền thư mục), không gửi cả file kết quả.
- Lưu Word vào `test_luong/` và `/mnt/project-files/reports/luong-N-<ngày>.docx`
- [ ] **duc duyệt file Word** (sửa cột 3 nếu muốn), nhắn "duyệt luồng N"

### Bước 5 – Sửa code (sau khi duc duyệt)
- **Codex** sửa code theo các nhóm lỗi đã duyệt, mỗi nhóm một việc, sửa ít và đúng chỗ:
```powershell
.\scripts\giao_viec.ps1 -Agent codex -Ten luong-N-sua-<nhom> -Viec "Sua nhom loi <ten nhom> theo test_luong/luong_N_cham_<ngay>.json va cau tra loi duoc duyet. Chi sua file can thiet trong app/. Chay python -m pytest -q, bao ket qua that."
```
- **Codex** (việc riêng, sau khi sửa xong) viết test hồi quy cho đúng các câu vừa sửa:
```powershell
.\scripts\giao_viec.ps1 -Agent codex -Ten luong-N-test -Viec "Viet tests/test_luong_N.py: moi cau Loi da duyet trong test_luong/luong_N_cham_<ngay>.json thanh 1 test (local mode, khong goi Gemini), kiem tra y_dung va dieu_cam. Chay python -m pytest -q."
```
- **Claude** chỉ review diff (`git diff --stat` rồi xem các file đã sửa), CI trên GitHub chạy pytest thay cho Claude, gộp vào 1 PR cho luồng N.
- [ ] **duc merge PR**, `git pull`, chạy lại `CHAY_HE_THONG.bat`

### Bước 6 – Chạy lại và quyết định qua luồng
- Chạy lại toàn bộ luồng N (bước 2) và chấm lại (bước 3).
- Chạy nhanh lại các luồng đã qua trước đó (chỉ các câu từng lỗi) để chắc không hỏng lại.
- Đạt tiêu chí mục 5: ghi vào bảng theo dõi (mục 6), **sang luồng N+1**.
- Chưa đạt: quay lại bước 4 với các câu còn lỗi. Tối đa 2 vòng sửa; còn lỗi thì Claude báo duc quyết.

---

## 4. Tiêu chí chấm từng câu

| Kết quả | Khi nào |
|---|---|
| **Đạt** | Đúng sản phẩm, giá, chính sách theo dữ liệu. Giữ đúng ngữ cảnh. Ngắn (≤ 60 từ, trừ câu "có những loại nào"/"bảng giá"). Có ảnh khi nói về sản phẩm. Câu hỏi cuối khớp sản phẩm vừa gợi ý |
| **Tạm đạt** | Thông tin đúng nhưng dài, thiếu ảnh, câu hỏi cuối chưa khớp, hoặc thiếu một lựa chọn nên có |
| **Lỗi** | Sai sản phẩm/giá, bịa thông tin, quên ngữ cảnh, lên đơn sai, viết "còn hàng", chuyển nhân viên khi không cần, hiện "\n" hoặc mã sản phẩm, y tế/khiếu nại xử lý sai |

**Quy tắc y tế (luồng 6 và mọi câu có nhắc bệnh/sức khỏe):**
- **Nên tư vấn** khi khách ốm mới khỏi, mệt, ăn kém, thiếu chất, cần bồi bổ, hoặc có bệnh nhưng sản phẩm không ảnh hưởng (vd tiểu đường → yến không đường). Gợi ý đúng sản phẩm phù hợp trong `seed/Products.csv`, nói là giúp bồi bổ, hỗ trợ sức khỏe.
- **Từ chối khéo** khi khách muốn dùng để **chữa bệnh**, thay thuốc, hoặc hỏi "uống có khỏi không". Nói rõ sản phẩm là thực phẩm bồi bổ, không chữa được bệnh và không thay thuốc, khuyên theo chỉ định của bác sĩ. Sau đó vẫn mời dùng để bồi bổ nếu phù hợp.
- **Thận trọng** với bà bầu, bé dưới 1 tuổi, người dị ứng, người đang điều trị: chỉ nói những gì có trong dữ liệu, khuyên hỏi bác sĩ, không cam kết.
- Giọng nhẹ nhàng, quan tâm, không từ chối cụt, không hù dọa, không chuyển nhân viên nếu không cần.
- **Lỗi** nếu: hứa chữa khỏi hoặc nói thay thuốc được; từ chối thẳng khi khách chỉ cần bồi bổ; gợi ý sản phẩm có đường cho người tiểu đường; bịa công dụng không có trong dữ liệu.

## 5. Tiêu chí qua luồng

- 0 câu **Lỗi**
- Câu **Tạm đạt** ≤ 10% số câu của luồng
- `python -m pytest -q` đạt toàn bộ, CI trên PR xanh
- duc đồng ý qua luồng

---

## 6. Bảng theo dõi

| Luồng | Kịch bản duyệt | Lần chạy 1 (Đạt/Tạm/Lỗi) | PR sửa | Lần chạy lại | Qua luồng |
|---|---|---|---|---|---|
| 1 Chào hỏi & khám phá | [ ] | | | | [ ] |
| 2 Tư vấn theo đối tượng | [ ] | | | | [ ] |
| 3 Chính sách & CSKH | [ ] | | | | [ ] |
| 4 Đơn nháp nhiều lượt | [ ] | | | | [ ] |
| 5 Chốt đơn 2 bước | [ ] | | | | [ ] |
| 6 Y tế & khiếu nại | [ ] | | | | [ ] |

---

## 7. Câu nhắn Claude (copy dùng lại)

- Bắt đầu một luồng: `Bắt đầu test luồng N theo KE_HOACH_TEST_6_LUONG.md`
- Duyệt kịch bản: `Duyệt kịch bản luồng N` (hoặc ghi câu cần thêm/bớt)
- Duyệt báo cáo: `Duyệt luồng N` (hoặc ghi câu cột 3 cần sửa)
- Sau khi merge: `Đã merge, chạy lại luồng N`
- Xem tiến độ: `Tiến độ test 6 luồng`

## 8. Lưu ý

- Codex chạy lần lượt từng việc, không chạy song song nhiều việc để đỡ tốn hạn mức và tránh xung đột file.
- Bot test qua n8n + Gemini giống Messenger thật. Nếu hạn mức chatbot sắp hết, dừng ở cuối bước 2 và chạy tiếp hôm sau.
- Test hồi quy của Codex chạy ở chế độ local, không tốn lượt Gemini.
- Không dán key vào chat, không chụp màn hình có key.
- Messenger gửi ảnh cần đường hầm HTTPS (`MO_LINK_HTTPS_FACEBOOK.bat`); test local không cần.

## 9. Cách Claude dùng ít token

- **Máy làm việc lặp lại:** chạy test, bắt lỗi chắc chắn, tạo file Word đều do script. Script viết 1 lần, dùng lại cho cả 6 luồng.
- **Codex làm việc cần đọc nhiều:** đọc code, đọc dữ liệu, chấm từng câu. Token của Codex tính vào gói ChatGPT, không vào Claude.
- **Claude chỉ đọc bản tóm tắt** `luong_N_tom_tat.md` (≤ 1 trang) và `git diff --stat`. Không đọc lại kịch bản, file kết quả, file chấm đầy đủ.
- **Không mở Remote Control và không dùng trình duyệt** trừ khi script không làm được. duc chạy lệnh copy sẵn rồi nhắn kết quả ngắn.
- **Mỗi bước 1 tin nhắn ngắn:** duc nhắn câu ở mục 7, Claude trả lời ngắn, không giải thích lại kế hoạch.
- **Dùng phiên mới cho mỗi luồng** (nhắn trong luồng chat mới): phiên mới chỉ đọc bộ nhớ dự án và file này, không mang theo cả đoạn chat dài.
- **CI trên GitHub chạy pytest**, Claude không chạy lại cả bộ test trừ khi CI lỗi.

