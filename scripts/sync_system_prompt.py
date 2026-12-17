"""
Đồng bộ System Prompt chuẩn (OFFICIAL_DT_SYSTEM_PROMPT trong app/ai_prompt_spec.py)
sang các bản sao: tệp hướng dẫn system_prompt_facebook.md và node "AI Agent" trong workflow n8n.

Chạy sau mỗi lần sửa prompt trong app/ai_prompt_spec.py:
    .\\.venv\\Scripts\\python.exe scripts\\sync_system_prompt.py

Sau đó import lại workflow n8n đã thay đổi vào n8n để bot thật dùng prompt mới.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.ai_prompt_spec import OFFICIAL_DT_SYSTEM_PROMPT  # noqa: E402
from app.ai_training import RUNTIME_AI_TRAINING_DIR, SEED_AI_TRAINING_DIR  # noqa: E402

PROMPT_MD_NAME = "system_prompt_facebook.md"
N8N_WORKFLOWS = ("workflow_website_mvp.json", "workflow_unified_active.json")
PROMPT_PREFIX = "Bạn là trợ lý tư vấn và hỗ trợ khách hàng của Siêu thị DT"
FENCE_OPEN = "```text\n"
FENCE_CLOSE = "\n```"


def _sync_markdown(path: Path) -> bool:
    raw = path.read_bytes().decode("utf-8")
    uses_crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")
    start = text.find(FENCE_OPEN)
    if start < 0:
        print(f"[BỎ QUA] {path}: không tìm thấy khối ```text chứa prompt")
        return False
    start += len(FENCE_OPEN)
    end = text.find(FENCE_CLOSE, start)
    if end < 0:
        print(f"[BỎ QUA] {path}: khối ```text không có dấu đóng")
        return False
    if text[start:end] == OFFICIAL_DT_SYSTEM_PROMPT:
        return False
    new_text = text[:start] + OFFICIAL_DT_SYSTEM_PROMPT + text[end:]
    if uses_crlf:
        new_text = new_text.replace("\n", "\r\n")
    path.write_bytes(new_text.encode("utf-8"))
    return True


def _sync_workflow(path: Path) -> bool:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    # Tệp export n8n có thể là 1 workflow (dict) hoặc danh sách nhiều workflow (list)
    workflows = data if isinstance(data, list) else [data]
    nodes = [n for wf in workflows if isinstance(wf, dict) for n in wf.get("nodes", []) if isinstance(n, dict)]
    changed = False
    for node in nodes:
        options = (node.get("parameters") or {}).get("options") or {}
        old = options.get("systemMessage")
        if not isinstance(old, str) or not old.startswith(PROMPT_PREFIX) or old == OFFICIAL_DT_SYSTEM_PROMPT:
            continue
        # Thay đúng chuỗi trong tệp gốc để giữ nguyên định dạng, không làm xáo trộn cả file
        old_encoded = json.dumps(old, ensure_ascii=False)
        if raw.count(old_encoded) != 1:
            print(f"[BỎ QUA] {path} node '{node.get('name')}': không định vị được prompt cũ duy nhất")
            continue
        raw = raw.replace(old_encoded, json.dumps(OFFICIAL_DT_SYSTEM_PROMPT, ensure_ascii=False))
        changed = True
    if changed:
        json.loads(raw)  # đảm bảo JSON vẫn hợp lệ trước khi ghi
        path.write_text(raw, encoding="utf-8")
    return changed


def main() -> int:
    updated: list[Path] = []
    for folder in (SEED_AI_TRAINING_DIR, RUNTIME_AI_TRAINING_DIR):
        md_path = folder / PROMPT_MD_NAME
        if md_path.exists() and _sync_markdown(md_path):
            updated.append(md_path)
    for name in N8N_WORKFLOWS:
        wf_path = BASE_DIR / "n8n" / name
        if wf_path.exists() and _sync_workflow(wf_path):
            updated.append(wf_path)

    if not updated:
        print("Prompt đã đồng bộ, không có tệp nào cần cập nhật.")
        return 0
    print("Đã cập nhật prompt trong:")
    for path in updated:
        print(f"  - {path.relative_to(BASE_DIR)}")
    if any(p.suffix == ".json" for p in updated):
        print("Nhớ import lại workflow n8n đã đổi vào n8n để bot thật dùng prompt mới.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
