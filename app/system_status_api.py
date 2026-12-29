"""Trang /status và API kiểm tra hệ thống, chỉ mở được từ chính máy chạy server.

- GET  /status                          : giao diện kiểm tra (frontend/status.html)
- GET  /api/v1/system/status?live=1     : trạng thái từng module
- POST /api/v1/system/tests/{test_name} : chạy thử một chức năng
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.ai_prompt_spec import classify_message_domain
from app.mvp_engine import MvpBusinessEngine
from app.sanitizer import hash_session_token
from app.storage import build_storage
from app.system_check import collect_system_status

BASE_DIR = Path(__file__).resolve().parent.parent
STATUS_PAGE = BASE_DIR / "frontend" / "status.html"
DEFAULT_TEST_MESSAGE = "Yến chưng đường phèn hũ lẻ giá bao nhiêu vậy shop?"
TEST_PSID = "TEST_TRANG_KIEM_TRA"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
# Đường hầm (Cloudflare / ngrok) chuyển tiếp từ 127.0.0.1 nhưng luôn gắn các header này
FORWARDING_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "cf-connecting-ip", "forwarded")

system_router = APIRouter(tags=["system-status"])


def require_local_request(request: Request) -> None:
    host = (request.client.host if request.client else "") or ""
    forwarded = any(request.headers.get(h) for h in FORWARDING_HEADERS)
    if host not in LOOPBACK_HOSTS or forwarded:
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "LOCAL_ONLY",
                "message": "Trang kiểm tra hệ thống chỉ mở được trên chính máy đang chạy server (http://127.0.0.1:8000/status).",
            },
        )


class SystemTestRequest(BaseModel):
    message: str = Field(default="", max_length=500)


@contextmanager
def _capture_warnings(logger_name: str) -> Iterator[list[str]]:
    """Gom các dòng cảnh báo mà client Qwen/Gemini ghi ra để hiện lý do lỗi trên trang."""
    records: list[str] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    target = logging.getLogger(logger_name)
    handler = _Collector(level=logging.WARNING)
    target.addHandler(handler)
    try:
        yield records
    finally:
        target.removeHandler(handler)


def _result(passed: bool, summary: str, started: float, *, status: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "passed": passed,
        "status": status or ("ok" if passed else "error"),
        "summary": summary,
        "duration_ms": round((time.perf_counter() - started) * 1000),
        **extra,
    }


async def _test_brain1(request: Request, message: str) -> dict[str, Any]:
    started = time.perf_counter()
    sheets = request.app.state.sheets_store
    with tempfile.TemporaryDirectory() as tmp:
        storage = build_storage("", str(Path(tmp) / "status_test.db"))
        await storage.init()
        try:
            engine = MvpBusinessEngine(storage=storage, sheets_store=sheets)
            sid = await storage.create_session(hash_session_token("status-page-test", "status-page-test-secret-32-chars!"))
            res = await engine.process_action("chat", sid, {"message": message})
        finally:
            await storage.close()
    reply = str(res.get("reply") or "")
    return _result(
        bool(reply),
        "Bộ não cục bộ trả lời được." if reply else "Bộ não cục bộ không trả lời.",
        started,
        reply=reply,
        details={"business_state": res.get("business_state")},
    )


async def _run_llm_brain_like_customer(request: Request, client: Any, message: str, *, diagnostic: bool = False) -> dict[str, Any] | None:
    """Chạy một bộ não LLM theo đúng đường khách thật: có dữ liệu sản phẩm, chính sách, khuyến mãi và hậu kiểm.

    Dùng phiên tạm trong kho lưu trữ tạm để không ghi lịch sử chạy thử vào dữ liệu thật.
    """
    sheets = request.app.state.sheets_store
    catalog = sheets.load_catalog()
    with tempfile.TemporaryDirectory() as tmp:
        storage = build_storage("", str(Path(tmp) / "status_llm_test.db"))
        await storage.init()
        try:
            engine = MvpBusinessEngine(storage=storage, sheets_store=sheets)
            sid = await storage.create_session(hash_session_token("status-page-llm-test", "status-page-test-secret-32-chars!"))
            ctx = await engine._load_ctx(sid, catalog)
            domain_kind = classify_message_domain(message, catalog=catalog, ctx=ctx)
            return await client.generate_chat_turn(
                session_id=sid,
                user_message=message,
                catalog=catalog,
                storage=storage,
                mvp_engine=engine,
                ctx=ctx,
                active_draft=None,
                domain_kind=domain_kind,
                **({"diagnostic": True} if diagnostic else {}),
            )
        finally:
            await storage.close()


def _llm_result(res: dict[str, Any] | None, brain_name: str, warnings: list[str], started: float) -> dict[str, Any]:
    reply = str((res or {}).get("reply") or "").strip()
    if reply:
        return _result(
            True,
            f"{brain_name} trả lời được (đã qua hậu kiểm với dữ liệu sản phẩm).",
            started,
            reply=reply,
            details={"business_state": (res or {}).get("business_state")},
        )
    reason = warnings[-1] if warnings else "Không nhận được JSON hợp lệ."
    return _result(False, f"{brain_name} không trả lời được: {reason}", started)


async def _test_qwen(request: Request, message: str) -> dict[str, Any]:
    started = time.perf_counter()
    client = request.app.state.qwen_chat
    if not client.is_available:
        hint = (
            "Qwen đang tắt (QWEN_ENABLED=false trong .env), câu hỏi chuyển thẳng sang Gemini."
            if not request.app.state.settings.QWEN_ENABLED
            else "Qwen chưa bật: điền QWEN_API_BASE_URL trong .env."
        )
        return _result(False, hint, started, status="off")
    # Không reset circuit của khách thật chỉ vì quản trị viên chạy thử.
    with _capture_warnings("chatbot_dt.qwen_chat") as warnings:
        res = await _run_llm_brain_like_customer(request, client, message, diagnostic=True)
    result = _llm_result(res, "Qwen", warnings, started)
    budget_ms = round(client.interactive_timeout_seconds() * 1000)
    if result["passed"] and result["duration_ms"] > budget_ms:
        result["status"] = "warn"
        result["summary"] += (
            f" Chậm hơn ngân sách khách thật ({budget_ms} ms); "
            "chatbot sẽ ưu tiên dự phòng thay vì chờ lâu."
        )
    return result


async def _test_gemini(request: Request, message: str) -> dict[str, Any]:
    started = time.perf_counter()
    client = request.app.state.gemini_chat
    if not client.is_available:
        return _result(False, "Gemini chưa bật: điền GEMINI_API_KEY trong .env.", started, status="off")
    with _capture_warnings("chatbot_dt.gemini_chat") as warnings:
        res = await _run_llm_brain_like_customer(request, client, message)
    return _llm_result(res, "Gemini", warnings, started)


async def _test_messenger(request: Request, message: str) -> dict[str, Any]:
    """Gửi một tin nhắn Messenger giả lập vào webhook của chính server (không gửi gì ra Facebook)."""
    started = time.perf_counter()
    cfg = request.app.state.settings
    now_ms = int(time.time() * 1000)
    event = {
        "object": "page",
        "entry": [
            {
                "id": "PAGE_TEST",
                "time": now_ms,
                "messaging": [
                    {
                        "sender": {"id": TEST_PSID},
                        "recipient": {"id": "PAGE_TEST"},
                        "timestamp": now_ms,
                        "message": {"mid": f"m_status_{now_ms}", "text": message},
                    }
                ],
            }
        ],
    }
    raw = json.dumps(event, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-FB-Simulator": "1"}
    secret = (cfg.FB_APP_SECRET or "").strip()
    if secret:
        headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        resp = await client.post("/api/v1/webhooks/facebook", content=raw, headers=headers, timeout=60.0)
    if resp.status_code != 200:
        return _result(False, f"Webhook Facebook trả HTTP {resp.status_code}.", started)
    data = resp.json()
    texts = [
        str((m.get("message") or {}).get("text") or "").strip()
        for m in data.get("preview_messages") or []
        if isinstance(m, dict)
    ]
    texts = [t for t in texts if t]
    images = sum(1 for m in data.get("preview_messages") or [] if isinstance(m, dict) and (m.get("message") or {}).get("attachment"))
    if not texts:
        return _result(False, "Webhook nhận tin nhưng không tạo câu trả lời.", started)
    summary = f"Webhook xử lý được, bot sẽ gửi {len(texts)} tin chữ"
    summary += f" và {images} ảnh." if images else "."
    return _result(True, summary, started, reply="\n\n".join(texts), details={"note": f"Phiên thử hiện trong Hộp thư admin với mã khách {TEST_PSID}."})


async def _test_evaluate(request: Request, _message: str) -> dict[str, Any]:
    started = time.perf_counter()
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        resp = await client.post("/api/v1/admin/evaluate-ai", timeout=120.0)
    if resp.status_code != 200:
        return _result(False, f"Chấm điểm lỗi HTTP {resp.status_code}.", started)
    data = resp.json()
    total = int(data.get("total") or 0)
    passed = int(data.get("passed") or 0)
    if total == 0:
        return _result(False, "Không tìm thấy bộ câu hỏi mẫu golden_test_cases.json.", started)
    failed = [d for d in data.get("details") or [] if not d.get("passed")]
    return _result(
        passed == total,
        f"Đạt {passed}/{total} câu ({data.get('score_percent')}%).",
        started,
        status="ok" if passed == total else "warn",
        details={"failed": [{"query": d.get("query"), "actual_state": d.get("actual_state")} for d in failed]},
    )


SYSTEM_TESTS = {
    "brain1": _test_brain1,
    "qwen": _test_qwen,
    "gemini": _test_gemini,
    "messenger": _test_messenger,
    "evaluate": _test_evaluate,
}


@system_router.get("/status", include_in_schema=False, dependencies=[Depends(require_local_request)])
async def serve_status_page() -> FileResponse:
    return FileResponse(STATUS_PAGE, headers={"Cache-Control": "no-store"})


@system_router.get("/api/v1/system/status", dependencies=[Depends(require_local_request)])
async def get_system_status(request: Request, live: bool = True) -> dict[str, Any]:
    state = request.app.state
    return await collect_system_status(
        settings=state.settings,
        storage=state.storage,
        sheets_store=state.sheets_store,
        live=live,
        qwen_client=getattr(state, "qwen_chat", None),
        brain_metrics=getattr(state, "brain_metrics", None),
    )


@system_router.post("/api/v1/system/tests/{test_name}", dependencies=[Depends(require_local_request)])
async def run_system_test(test_name: str, request: Request, payload: SystemTestRequest | None = None) -> dict[str, Any]:
    runner = SYSTEM_TESTS.get(test_name)
    if runner is None:
        raise HTTPException(status_code=404, detail={"error_code": "UNKNOWN_TEST", "message": "Không có bài kiểm tra này."})
    message = ((payload.message if payload else "") or "").strip() or DEFAULT_TEST_MESSAGE
    started = time.perf_counter()
    try:
        result = await runner(request, message)
    except Exception as exc:  # noqa: BLE001
        result = _result(False, f"Lỗi khi chạy thử: {type(exc).__name__}: {str(exc)[:200]}", started)
    return {"test": test_name, "message": message, **result}
