---
name: chatbotai-test-luong
description: Use when duc says 'Bắt đầu test luồng N' or asks to test one of the 6 conversation flows of the ChatBotAI chatbot with Codex, following docs/KE_HOACH_TEST_6_LUONG.md.
---

# Test từng luồng hội thoại (ít token)

Làm đúng theo docs/KE_HOACH_TEST_6_LUONG.md. Trả lời duc bằng tiếng Việt, mỗi bước một tin ngắn.

## Nguyên tắc tiết kiệm token
- Codex làm việc đọc nhiều (soạn kịch bản, chấm, tìm nguyên nhân, sửa code, viết test). Script làm việc lặp lại (chạy test, bắt lỗi chắc chắn, xuất Word).
- Claude chỉ đọc test_luong/luong_N_tom_tat.md (≤ 1 trang) và git diff --stat. Không đọc cả file kết quả, file chấm, kịch bản.
- duc tự chạy các lệnh copy sẵn trên máy. Không mở Remote Control, không dùng trình duyệt nếu script làm được.
- CI trên GitHub chạy pytest; Claude không chạy lại cả bộ test trừ khi CI lỗi.

## Vòng mỗi luồng
0. Lần đầu: Codex viết scripts/chay_luong.py, scripts/kiem_tu_dong.py, scripts/xuat_word.py (mục C0 của kế hoạch).
1. Codex soạn kịch bản → duc duyệt.
2. duc chạy chay_luong.py rồi kiem_tu_dong.py.
3. Codex chấm → duc chạy xuat_word.py.
4. Claude soát các câu Lỗi/Tạm đạt trong bản tóm tắt với dữ liệu gốc, gửi file Word → duc duyệt.
5. Codex sửa từng nhóm lỗi, Codex viết test hồi quy, Claude review diff, mở 1 PR cho luồng.
6. Chạy lại luồng; qua luồng khi 0 Lỗi, Tạm đạt ≤ 10%, CI xanh, duc đồng ý. Tối đa 2 vòng sửa.

Giao việc: .\scripts\giao_viec.ps1 -Agent codex -Ten <ten> -Viec "..." (không dùng dấu ngoặc kép trong nội dung việc). Tiêu chí chấm và quy tắc y tế ở mục 4 của kế hoạch.
