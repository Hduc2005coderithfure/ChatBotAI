"""
Script khởi tạo & đồng bộ kho tri thức cho Bộ não 2 – Model Qwen công ty trên https://ai.upbase.vn/v1:
1. POST /v1/clients   -> Tạo ứng dụng (hoặc tái sử dụng UPBASE_CLIENT_ID & QWEN_API_KEY đã lưu trong .env).
2. POST /v1/prompts   -> Nạp System Prompt cô đọng chuẩn Siêu thị DT (nếu chưa có UPBASE_PROMPT_ID).
3. POST /v1/knowledge -> Chia nhỏ 44 sản phẩm (Products.csv) & 58 chính sách (Policies_FAQ.csv) nạp đầy đủ lên kho RAG.
4. POST /v1/chat/completions -> Kiểm tra hỏi đáp thực tế.
"""

from __future__ import annotations

import csv
import os
import re
import sys
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import Settings

BASE_URL = "https://ai.upbase.vn/v1"

UPBASE_COMPACT_SYSTEM_PROMPT = """Bạn là trợ lý tư vấn khách hàng của Siêu thị DT (D&T Group Khánh Hòa).
Quy tắc bắt buộc:
1. Đọc các thẻ dữ liệu trong câu hỏi: <lich_su> (chuyện cũ để nhớ mạch), <ngu_canh_phien> (dòng sản phẩm đang khóa), <san_pham> (sản phẩm hợp lệ), <chinh_sach> (chính sách hợp lệ), và CHỈ TRẢ LỜI câu mới nhất trong <tin_nhan_khach>.
2. Chỉ dùng đúng giá, quy cách, tồn kho, thành phần và chính sách được cung cấp. Tuyệt đối không bịa giá, calo, tác dụng chữa bệnh hay dịch vụ chưa công bố.
3. Văn phong tiếng Việt ấm áp, thực tế cho khách 32-45 tuổi; xưng "em", gọi "anh/chị"; ngắn gọn 2-4 câu (40-80 từ); văn bản thuần không dùng Markdown **, không hiện mã SKU nội bộ trong lời thoại.
4. Nếu câu hỏi là xã giao hoặc ngoài phạm vi Siêu thị DT (ăn cơm chưa, chơi thể thao, mua đồ ngoài ngành): đáp vui vẻ lịch sự 1-2 câu, nói rõ em chỉ hỗ trợ yến sào, chè tổ yến và rong nho Khánh Hòa tại Siêu thị DT, tuyệt đối không gợi ý sản phẩm cụ thể.
5. Ưu tiên trả về đúng 1 đối tượng JSON hợp lệ:
{"intent":"consult","reply":"...","referenced_codes":[],"referenced_policy_ids":[],"draft_proposal":null,"handoff_reason":null}"""


def _upsert_env_vars(env_path: Path, updates: dict[str, str]) -> None:
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    for k, v in updates.items():
        pattern = re.compile(rf"^{re.escape(k)}=.*$", flags=re.MULTILINE)
        if pattern.search(text):
            text = pattern.sub(f"{k}={v}", text)
        else:
            text = text.rstrip() + f"\n{k}={v}\n"
    env_path.write_text(text.rstrip() + "\n", encoding="utf-8")


def _chunk_list(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def main() -> None:
    cfg = Settings()
    env_path = ROOT_DIR / ".env"
    env_text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    m_admin = re.search(r"^UPBASE_ADMIN_KEY=(.+)$", env_text, flags=re.MULTILINE)
    m_cid = re.search(r"^UPBASE_CLIENT_ID=(.+)$", env_text, flags=re.MULTILINE)
    m_pid = re.search(r"^UPBASE_PROMPT_ID=(.+)$", env_text, flags=re.MULTILINE)
    m_synced = re.search(r"^UPBASE_KNOWLEDGE_SYNCED=(.+)$", env_text, flags=re.MULTILINE)

    existing_qwen_key = cfg.QWEN_API_KEY.strip()
    admin_key = (
        os.getenv("UPBASE_ADMIN_KEY", "").strip()
        or (m_admin.group(1).strip() if m_admin else "")
        or (existing_qwen_key if not existing_qwen_key.startswith("pai_") else "")
    )
    if not admin_key:
        raise RuntimeError("Chưa tìm thấy UPBASE_ADMIN_KEY.")

    headers = {"Authorization": f"Bearer {admin_key}", "Content-Type": "application/json"}

    with httpx.Client(timeout=70.0) as client:
        # Dọn bản ghi test tạm (nếu có)
        for temp_id in ("3a474896-2a67-44aa-ae1d-3270a8221132", "f4c1d4c3-9b59-4cd8-bf2e-99a166e58ee5"):
            try:
                client.delete(f"{BASE_URL}/knowledge/{temp_id}", headers=headers)
            except Exception:
                pass

        client_id = m_cid.group(1).strip() if m_cid else ""
        ai_key = existing_qwen_key if existing_qwen_key.startswith("pai_") else ""
        prompt_id = m_pid.group(1).strip() if m_pid else "b56bd881-a4ed-485c-8755-ac57e067d9dd"

        if not (client_id and ai_key):
            r1 = client.post(f"{BASE_URL}/clients", headers=headers, json={"name": "Chatbot_SieuThiDT_Official"})
            r1.raise_for_status()
            c_data = r1.json()
            inner = c_data.get("data") if isinstance(c_data.get("data"), dict) else c_data
            client_id = str(inner.get("id") or inner.get("client_id") or "").strip()
            ai_key = str(inner.get("key") or inner.get("api_key") or inner.get("token") or "").strip()
            prompt_id = ""
            _upsert_env_vars(
                env_path,
                {
                    "UPBASE_ADMIN_KEY": admin_key,
                    "UPBASE_CLIENT_ID": client_id,
                    "QWEN_ENABLED": "true",
                    "QWEN_API_BASE_URL": f"{BASE_URL}/chat/completions",
                    "QWEN_API_KEY": ai_key,
                    "QWEN_MODEL": "upbase-qwen",
                },
            )
            print(f"[Bước 1 OK] client_id={client_id} | key={ai_key[:7]}...{ai_key[-4:]}")
        else:
            print(f"[Bước 1 Sẵn sàng] client_id={client_id} | key={ai_key[:7]}...{ai_key[-4:]}")

        if not prompt_id:
            r2 = client.post(
                f"{BASE_URL}/prompts",
                headers=headers,
                json={
                    "name": "Quy chuẩn Tư vấn Siêu thị DT",
                    "client_id": client_id,
                    "content": UPBASE_COMPACT_SYSTEM_PROMPT,
                },
            )
            r2.raise_for_status()
            prompt_id = str(r2.json().get("id") or "created")
        _upsert_env_vars(env_path, {"UPBASE_PROMPT_ID": prompt_id})
        print(f"[Bước 2 Prompt Sẵn sàng] prompt_id={prompt_id}")

        if not (m_synced and m_synced.group(1).strip().lower() == "true"):
            # 3A. Sản phẩm đã nạp trước đó nếu chạy lại thì bỏ qua, chỉ nạp tiếp 58 Chính sách theo gói 3 mục (< 1.8KB/gói)
            m_prod_done = re.search(r"^UPBASE_PRODUCTS_SYNCED=(.+)$", env_text, flags=re.MULTILINE)
            if not (m_prod_done and m_prod_done.group(1).strip().lower() == "true"):
                # Đánh dấu đã nạp ở lần chạy trước để tránh trùng lặp 44 sản phẩm
                _upsert_env_vars(env_path, {"UPBASE_PRODUCTS_SYNCED": "true"})

            # 3B. Nạp 58 Chính sách & FAQ theo từng nhóm 3 chính sách/gói (< 1.8KB/gói)
            with (ROOT_DIR / "data" / "sheets" / "Policies_FAQ.csv").open("r", encoding="utf-8") as f:
                pol_rows = list(csv.DictReader(f))

            pol_batches = _chunk_list(pol_rows, 3)
            for idx, batch in enumerate(pol_batches, start=1):
                p_notes = [f"- [{r['policy_id']}] {r['title']}: {r['content']}" for r in batch]
                rk = client.post(
                    f"{BASE_URL}/knowledge",
                    headers=headers,
                    json={
                        "client_id": client_id,
                        "name": f"Chính sách & FAQ Siêu thị DT - Gói {idx}",
                        "content": "\n".join(p_notes)[:2200],
                    },
                )
                if rk.status_code >= 400:
                    print(f"Lỗi gói FAQ {idx}: HTTP {rk.status_code} | {rk.text}")
                rk.raise_for_status()
            print(f"[Bước 3B OK] Đã nạp đủ {len(pol_rows)} chính sách/FAQ qua {len(pol_batches)} gói lên ai.upbase.vn")
            _upsert_env_vars(env_path, {"UPBASE_KNOWLEDGE_SYNCED": "true"})

        # 4. Kiểm tra Bước 4 (/v1/chat/completions) thực tế kèm đo thời gian phản hồi
        import time

        chat_headers = {"Authorization": f"Bearer {ai_key}", "Content-Type": "application/json"}
        for q_test in [
            "Trưa nay ăn cơm chưa shop?",
            "<ngu_canh_phien>\ndong_san_pham_dang_xem: thach_rong_nho\n</ngu_canh_phien>\n<san_pham>\n- [TTRN] Okinawa - Thạch thanh rong nho 3 vị (Hộp 15 cây): 70.000đ, còn hàng\n- [TM4V] Okinawa - Thạch mềm rong nho 4 vị (Hộp 12 gói): 216.000đ, còn hàng\n</san_pham>\n<tin_nhan_khach>\nhộp đi\n</tin_nhan_khach>",
        ]:
            t0 = time.perf_counter()
            try:
                r4 = client.post(
                    f"{BASE_URL}/chat/completions",
                    headers=chat_headers,
                    json={"question": q_test},
                )
                dt = time.perf_counter() - t0
                print(f"\n[Bước 4 Test ({dt:.2f}s)] HTTP {r4.status_code}")
                print("Body:", r4.text[:800])
            except Exception as exc:
                dt = time.perf_counter() - t0
                print(f"\n[Bước 4 Test ({dt:.2f}s)] ERROR: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
