"""
Công cụ Đánh giá & Huấn luyện Độ hiểu Ngữ cảnh AI – Siêu thị DT (D&T Group).
Cách chạy trên Windows PowerShell:
    .\.venv\Scripts\python.exe scripts\evaluate_ai_context.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.ai_evaluation import evaluate_cases
from app.ai_training import resolve_ai_training_file


async def run_evaluation() -> int:
    cases_path = resolve_ai_training_file("golden_test_cases.json")
    if not cases_path.exists():
        print(f"[LỖI] Không tìm thấy tệp bài kiểm thử mẫu: {cases_path}")
        return 1

    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    results = await evaluate_cases(cases, BASE_DIR / "seed")

    print("=" * 82)
    print("BÁO CÁO ĐÁNH GIÁ ĐỘ HIỂU NGỮ CẢNH AI – CHATBOT FANPAGE SIÊU THỊ DT")
    print("=" * 82)
    for r in results:
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['id']} ({r['category']}): \"{r['query']}\"")
        if not r["passed"]:
            print(f"   -> Lỗi: {'; '.join(r['problems'])}")
            print(f"   -> Trả lời: {r['reply'][:180]}...")

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    words = sum(len(r["reply"].split()) for r in results)
    print("-" * 82)
    print(f"KẾT QUẢ ĐÀO TẠO NGỮ CẢNH: {passed}/{total} kịch bản đạt chuẩn ({passed / max(total, 1) * 100:.1f}%)")
    print(f"ĐỘ DÀI TRUNG BÌNH: {words / max(total, 1):.0f} từ/câu trả lời")
    print("=" * 82)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_evaluation()))
