"""
Chấm bộ câu hỏi mẫu (golden_test_cases.json). Dùng chung cho scripts/evaluate_ai_context.py và trang Admin.
Ngoài trạng thái / mã sản phẩm / chính sách, chấm thêm độ đúng trọng tâm: max_words, must_include, must_not_include.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from app.brain_tiers import try_tier1_instant_brain
from app.mvp_engine import MvpBusinessEngine
from app.sanitizer import hash_session_token
from app.sheets_store import LocalCsvSheetsStore
from app.storage import build_storage


def _check_case(tc: dict[str, Any], reply: str, state: str, catalog: Any) -> list[str]:
    problems: list[str] = []
    lowered = reply.lower()

    exp_state = tc.get("expected_state")
    if exp_state and state != exp_state:
        problems.append(f"state {state} (mong đợi {exp_state})")

    exp_codes = tc.get("expected_codes") or []
    if exp_codes and not any(
        c in reply
        or (catalog.get_by_code(c) is not None and catalog.get_by_code(c)["product_name"].lower() in lowered)
        for c in exp_codes
    ):
        problems.append("không nhắc đúng sản phẩm")

    exp_pols = tc.get("expected_policy_ids") or []
    if exp_pols:
        matched = [p["policy_id"] for p in catalog.search_policies(tc["query"], limit=3)]
        if not any(pid in matched for pid in exp_pols):
            problems.append("không khớp đúng chính sách")

    max_words = tc.get("max_words")
    if max_words and len(reply.split()) > max_words:
        problems.append(f"dài {len(reply.split())} từ (tối đa {max_words})")
    problems += [f"thiếu '{s}'" for s in tc.get("must_include") or [] if s.lower() not in lowered]
    problems += [f"thừa '{s}'" for s in tc.get("must_not_include") or [] if s.lower() in lowered]
    return problems


async def evaluate_cases(cases: list[dict[str, Any]], source_dir: Path) -> list[dict[str, Any]]:
    """
    Chạy từng câu theo đúng thứ tự của server (Bộ não Cấp 1 trước, rồi tới Engine), không gọi LLM.
    Dữ liệu được sao từ source_dir sang thư mục tạm để việc chấm điểm không ghi vào dữ liệu thật.
    """
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        storage = build_storage("", str(tmp_path / "eval.db"))
        await storage.init()
        sheets = LocalCsvSheetsStore(seed_dir=source_dir, runtime_dir=tmp_path / "sheets")
        engine = MvpBusinessEngine(storage=storage, sheets_store=sheets)
        try:
            for tc in cases:
                query = tc["query"]
                sid = await storage.create_session(hash_session_token(tc["id"], "eval-secret-key-32-characters-min"))
                res = await try_tier1_instant_brain(
                    session_id=sid,
                    message=query,
                    catalog=sheets.load_catalog(),
                    mvp_engine=engine,
                    storage=storage,
                    sheets_store=sheets,
                )
                if res is None:
                    res = await engine.process_action("chat", sid, {"message": query})
                reply, state = res["reply"], res["business_state"]
                problems = _check_case(tc, reply, state, sheets.load_catalog())
                results.append(
                    {
                        "id": tc["id"],
                        "category": tc.get("category", ""),
                        "query": query,
                        "passed": not problems,
                        "problems": problems,
                        "actual_state": state,
                        "reply": reply,
                    }
                )
        finally:
            await storage.close()
    return results
