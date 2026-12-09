"""
Bộ giả lập Webhook n8n Giai đoạn 2 (chạy độc lập ở cổng 5679 khi máy chưa bật n8n thật).
Thực thi đúng hợp đồng của n8n/workflow_stage2_website_ping.json:
- Kiểm tra Header X-Internal-Token
- Kiểm tra session_id & action (trả 422 nếu thiếu)
- Trả JSON chuẩn {status, reply, handoff, business_state, reference_id, session_id}
"""

import os
from typing import Any
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

EXPECTED_SECRET = os.getenv("N8N_WEBHOOK_SECRET", "dev-internal-n8n-token")

mock_n8n_app = FastAPI(title="Mock n8n Stage 2 Webhook Simulator")


@mock_n8n_app.post("/webhook/website-mvp")
async def website_mvp_webhook(
    request: Request,
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
):
    if x_internal_token != EXPECTED_SECRET:
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "error_code": "UNAUTHORIZED_WEBHOOK",
                "message": "Invalid X-Internal-Token.",
            },
        )

    body: dict[str, Any] = await request.json()
    session_id = str(body.get("session_id") or "").strip()
    action = str(body.get("action") or "").strip()
    request_id = str(body.get("request_id") or "no-req")

    if not session_id or not action:
        return JSONResponse(
            status_code=422,
            content={
                "status": "error",
                "error_code": "INVALID_N8N_PAYLOAD",
                "message": "Payload gửi tới n8n thiếu session_id hoặc action.",
            },
        )

    short_sess = session_id[:8]
    short_req = request_id[:8].upper()

    if action == "handoff":
        sup_id = f"SUP-S2-{short_req}"
        return {
            "status": "ok",
            "reply": (
                f"Dạ [GĐ 2 - Kết nối Webhook OK] Hệ thống đã nhận yêu cầu gặp nhân viên "
                f"của anh/chị (Phiên: {short_sess}, Mã kiểm tra: {sup_id}). "
                f"Lưu ý: Đang chạy bộ giả lập kỹ thuật (Chưa chạy tích hợp n8n/Sheets thật)."
            ),
            "business_state": "STAGE2_HANDOFF_ECHO",
            "reference_id": sup_id,
            "session_id": session_id,
            "handoff": {
                "requested": True,
                "support_id": sup_id,
                "saved_to_queue": False,
                "staff_notified": False,
            },
            "draft_order": None,
            "integration_mode": "mock_n8n_webhook_simulator",
        }

    msg = str(body.get("message") or "")
    return {
        "status": "ok",
        "reply": (
            f"Dạ [GĐ 2 - Kết nối Webhook OK] Em đã nhận tin nhắn \"{msg}\" "
            f"từ phiên {short_sess} (Mã phản hồi: REQ-{short_req}). "
            f"Lưu ý: Đang chạy bộ giả lập kỹ thuật (Chưa chạy tích hợp n8n/Gemini thật)."
        ),
        "business_state": "STAGE2_TECHNICAL_OK",
        "reference_id": f"REQ-{short_req}",
        "session_id": session_id,
        "handoff": {
            "requested": False,
            "support_id": None,
            "saved_to_queue": False,
            "staff_notified": False,
        },
        "draft_order": None,
        "integration_mode": "mock_n8n_webhook_simulator",
    }
