---
name: sync-chatbot-knowledge
description: >-
  Use this skill whenever updating Siêu thị DT chatbot FAQ policies, product
  catalog, context rules, or AI system prompts so that local CSVs, seed files,
  n8n workflow JSON, live Google Sheets (SieuThiDT_Database), and automated
  pytest suites remain 100% synchronized without column corruption or regressions.
---

# Đồng bộ Kho Tri thức & Prompt Chatbot Siêu thị DT

## Bước 1: Kiểm duyệt dữ liệu nguồn & Ghi CSV an toàn
1. Đối chiếu mọi thông số mới với `data/sheets/Products.csv` và `docs/TONG_HOP_DU_LIEU_HUAN_LUYEN_DT.md`; loại bỏ mọi suy luận ngoài dữ liệu gốc.
2. Ghi `Policies_FAQ.csv` bằng Python `csv.DictWriter(..., quoting=csv.QUOTE_MINIMAL, encoding="utf-8", newline="")` vào **cả hai nơi**:
   - `d:\ChatBotAI_Management\data\sheets\Policies_FAQ.csv`
   - `d:\ChatBotAI_Management\seed\Policies_FAQ.csv`
3. Nếu có sửa `Products.csv` hoặc `data/ai_training/context_rules.json`, đồng bộ bản giống hệt sang `seed/Products.csv` và `seed/context_rules.json`.

## Bước 2: Đồng bộ System Prompt & Workflow n8n
1. Khi sửa `OFFICIAL_DT_SYSTEM_PROMPT` trong `app/ai_prompt_spec.py`, cập nhật khớp nguyên văn vào:
   - `data/ai_training/system_prompt_facebook.md`
   - Node `AI Agent Consult & Draft` (`parameters.options.systemMessage`) trong `n8n/workflow_website_mvp.json` bằng `json.loads` / `json.dumps` (không sửa tay chuỗi JSON escape).
2. Kiểm tra tính hợp lệ JSON của `n8n/workflow_website_mvp.json` bằng Python `json.loads`.

## Bước 3: Đồng bộ Google Sheets thật (`SieuThiDT_Database`)
- Spreadsheet ID: `1cmJPXBQXA-99zi60ydSwiUmKjoFH1HFqHjTXRDbpklo`
- Đẩy tab `Policies_FAQ` (hoặc `Products`) bằng CLI `gsheets`:
  ```powershell
  gsheets mutate import-csv 1cmJPXBQXA-99zi60ydSwiUmKjoFH1HFqHjTXRDbpklo d:\ChatBotAI_Management\data\sheets\Policies_FAQ.csv --sheet Policies_FAQ
  ```
- Xác nhận dòng tiêu đề `A1` không bị dính ký tự UTF-8 BOM.

## Bước 4: Kiểm thử & Nhắc vận hành
1. Chạy toàn bộ bộ kiểm thử tự động:
   ```powershell
   .\.venv\Scripts\pytest.exe -q
   ```
2. Xác nhận 100% test pass (không có hồi quy) trước khi kết thúc.
3. Nhắc người dùng khởi động lại tiến trình `uvicorn` (để tự đồng bộ PostgreSQL) và import lại `n8n/workflow_website_mvp.json` nếu file workflow có thay đổi.
   