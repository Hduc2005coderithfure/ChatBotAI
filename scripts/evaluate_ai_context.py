"""
Công cụ Đánh giá & Huấn luyện Độ hiểu Ngữ cảnh AI – Siêu thị DT (D&T Group).
Cách chạy trên Windows PowerShell:
    .\.venv\Scripts\python.exe scripts\evaluate_ai_context.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.ai_training import resolve_ai_training_file
from app.mvp_engine import MvpBusinessEngine
from app.sanitizer import hash_session_token
from app.sheets_store import LocalCsvSheetsStore
from app.storage import build_storage


async def run_evaluation() -> int:
    cases_path = resolve_ai_training_file("golden_test_cases.json")
    if not cases_path.exists():
        print(f"[LỖI] Không tìm thấy tệp bài kiểm thử mẫu: {cases_path}")
        return 1

    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        storage = build_storage("", str(tmp_path / "eval.db"))
        await storage.init()
        sheets = LocalCsvSheetsStore(seed_dir=BASE_DIR / "seed", runtime_dir=tmp_path / "sheets")
        engine = MvpBusinessEngine(storage=storage, sheets_store=sheets)
        catalog = sheets.load_catalog()

        passed = 0
        print("=" * 82)
        print("BÁO CÁO ĐÁNH GIÁ ĐỘ HIỂU NGỮ CẢNH AI – CHATBOT FANPAGE SIÊU THỊ DT")
        print("=" * 82)

        try:
            for tc in cases:
                cid = tc["id"]
                query = tc["query"]
                sid = await storage.create_session(hash_session_token(cid, "eval-secret-key-32-characters-min"))
                res = await engine.process_action("chat", sid, {"message": query})
                reply = res["reply"]
                state = res["business_state"]

                exp_state = tc.get("expected_state")
                exp_codes = tc.get("expected_codes") or []
                exp_pols = tc.get("expected_policy_ids") or []

                state_ok = (not exp_state) or (state == exp_state)
                code_ok = True
                if exp_codes:
                    reply_lower = reply.lower()
                    code_ok = any(
                        c in reply
                        or (
                            catalog.get_by_code(c) is not None
                            and catalog.get_by_code(c)["product_name"].lower() in reply_lower
                        )
                        for c in exp_codes
                    )

                pol_ok = True
                if exp_pols:
                    matched_pols = [p["policy_id"] for p in catalog.search_policies(query, limit=3)]
                    pol_ok = any(pid in matched_pols for pid in exp_pols)

                ok = state_ok and code_ok and pol_ok
                if ok:
                    passed += 1
                badge = "PASS" if ok else "FAIL"
                print(f"[{badge}] {cid} ({tc['category']}): \"{query}\"")
                if not ok:
                    print(f"   -> State thực tế: {state} (mong đợi: {exp_state})")
                    print(f"   -> Trả lời: {reply[:180]}...")

            total = len(cases)
            pct = (passed / total * 100.0) if total else 0.0
            print("-" * 82)
            print(f"KẾT QUẢ ĐÀO TẠO NGỮ CẢNH: {passed}/{total} kịch bản đạt chuẩn ({pct:.1f}%)")
            print("=" * 82)
            return 0 if passed == total else 1
        finally:
            await storage.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_evaluation()))
