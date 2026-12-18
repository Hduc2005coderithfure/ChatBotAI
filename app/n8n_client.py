import asyncio
import logging
import time
import uuid
from typing import Any
import httpx

from app.config import Settings
from app.sanitizer import short_session_id
from app.storage import now_iso_vn

logger = logging.getLogger("chatbot_dt.n8n")


N8N_BUSY_FALLBACK_MARKER = "vừa bận trong giây lát"


def is_n8n_busy_fallback_reply(reply: str) -> bool:
    """Nhận diện câu dự phòng cố định của node Code Error Fallback trong workflow n8n."""
    return N8N_BUSY_FALLBACK_MARKER in reply.lower()


class UpstreamServiceError(Exception):
    """Ngoại lệ chuẩn hóa khi giao tiếp với n8n gặp lỗi hoặc quá thời gian."""

    def __init__(self, status_code: int, error_code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


class N8nWebhookClient:
    """Client nội bộ gọi sang n8n Webhook POST kèm Header Auth và kiểm soát timeout."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        timeout = httpx.Timeout(
            timeout=settings.N8N_READ_TIMEOUT_SECONDS,
            connect=settings.N8N_CONNECT_TIMEOUT_SECONDS,
        )
        self._client = httpx.AsyncClient(timeout=timeout)
        self._unhealthy_until: float = 0.0

    def is_circuit_open(self) -> bool:
        """Trả về True nếu n8n vừa báo ConnectError và đang trong thời gian tạm nghỉ thăm dò (Circuit Breaker)."""
        return time.monotonic() < self._unhealthy_until

    def reset_circuit(self) -> None:
        self._unhealthy_until = 0.0

    async def close(self) -> None:
        await self._client.aclose()

    async def dispatch(
        self,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if self.is_circuit_open():
            raise UpstreamServiceError(
                status_code=503,
                error_code="UPSTREAM_UNAVAILABLE",
                message="Dịch vụ n8n đang tạm ngắt kết nối (circuit breaker đang kích hoạt).",
            )
        request_id = str(uuid.uuid4())
        body = {
            "action": action,
            "session_id": session_id,
            "request_id": request_id,
            "timestamp": now_iso_vn(),
            **payload,
        }
        headers = {
            "Content-Type": "application/json",
            "X-Internal-Token": self.settings.N8N_WEBHOOK_SECRET,
            "X-Request-Id": request_id,
        }

        total_budget = (
            self.settings.N8N_CONNECT_TIMEOUT_SECONDS
            + self.settings.N8N_READ_TIMEOUT_SECONDS
        )
        try:
            resp = await asyncio.wait_for(
                self._client.post(
                    self.settings.N8N_WEBHOOK_URL,
                    json=body,
                    headers=headers,
                ),
                timeout=total_budget,
            )
        except (httpx.TimeoutException, TimeoutError) as exc:
            logger.warning(
                "n8n timeout | req=%s sess=%s action=%s",
                request_id[:8],
                short_session_id(session_id),
                action,
            )
            raise UpstreamServiceError(
                status_code=504,
                error_code="UPSTREAM_TIMEOUT",
                message=(
                    "Hệ thống xử lý quá thời gian chờ. Anh/chị vui lòng thử lại sau giây lát "
                    "(nếu đang xác nhận đơn, hệ thống sẽ kiểm tra mã đơn để không tạo trùng)."
                ),
            ) from exc
        except httpx.RequestError as exc:
            cooldown = float(getattr(self.settings, "N8N_CIRCUIT_BREAKER_SECONDS", 45.0) or 0.0)
            if cooldown > 0 and isinstance(getattr(self._client, "_transport", None), httpx.AsyncHTTPTransport):
                self._unhealthy_until = time.monotonic() + cooldown
            logger.warning(
                "n8n connection failed | req=%s sess=%s action=%s err=%s cooldown=%.0fs",
                request_id[:8],
                short_session_id(session_id),
                action,
                type(exc).__name__,
                cooldown,
            )
            raise UpstreamServiceError(
                status_code=503,
                error_code="UPSTREAM_UNAVAILABLE",
                message=(
                    "Hiện chưa kết nối được tới dịch vụ điều phối n8n. "
                    "Anh/chị vui lòng thử lại sau hoặc kiểm tra dịch vụ n8n trên máy."
                ),
            ) from exc

        # Kết nối thành công -> đóng lại Circuit Breaker nếu trước đó vừa mở
        self._unhealthy_until = 0.0

        # Phân tích JSON trả về từ n8n
        try:
            data = resp.json()
        except ValueError as exc:
            logger.error(
                "n8n non-JSON response | req=%s status=%s",
                request_id[:8],
                resp.status_code,
            )
            raise UpstreamServiceError(
                status_code=502,
                error_code="UPSTREAM_INVALID_JSON",
                message="Phản hồi từ bộ điều phối n8n không đúng định dạng JSON chuẩn.",
            ) from exc

        if resp.status_code in (401, 403):
            if isinstance(data, dict) and data.get("error_code") == "DRAFT_FORBIDDEN":
                raise UpstreamServiceError(
                    status_code=403,
                    error_code="DRAFT_FORBIDDEN",
                    message=data.get("message", "Không có quyền thao tác trên đơn nháp này."),
                )
            raise UpstreamServiceError(
                status_code=502,
                error_code="UPSTREAM_AUTH_FAILED",
                message="Xác thực nội bộ giữa FastAPI và n8n không khớp (kiểm tra N8N_WEBHOOK_SECRET).",
            )

        if resp.status_code in (400, 409, 422):
            err_code = data.get("error_code", "BUSINESS_ERROR") if isinstance(data, dict) else "BUSINESS_ERROR"
            err_msg = (
                data.get("message") or data.get("reply") or "Dữ liệu yêu cầu chưa hợp lệ."
                if isinstance(data, dict)
                else "Dữ liệu yêu cầu chưa hợp lệ."
            )
            raise UpstreamServiceError(
                status_code=resp.status_code,
                error_code=err_code,
                message=err_msg,
            )

        if resp.status_code >= 500:
            err_code = data.get("error_code", "UPSTREAM_ERROR") if isinstance(data, dict) else "UPSTREAM_ERROR"
            err_msg = (
                data.get("message")
                or data.get("reply")
                or "Dịch vụ xử lý nghiệp vụ đang gặp sự cố tạm thời, anh/chị vui lòng thử lại ạ."
                if isinstance(data, dict)
                else "Dịch vụ xử lý nghiệp vụ đang gặp sự cố tạm thời."
            )
            raise UpstreamServiceError(
                status_code=503 if resp.status_code == 503 else 502,
                error_code=err_code,
                message=err_msg,
            )

        if not isinstance(data, dict) or not data.get("reply"):
            raise UpstreamServiceError(
                status_code=502,
                error_code="UPSTREAM_SCHEMA_ERROR",
                message="Phản hồi từ n8n thiếu trường bắt buộc 'reply'.",
            )

        # Node "Code Error Fallback" của n8n trả HTTP 200 kèm câu "vừa bận trong giây lát" khi Gemini
        # (429/hết hạn mức) hoặc Postgres lỗi. Đó là lỗi thật, không phải câu trả lời cho khách:
        # coi như n8n hỏng để FastAPI tự chuyển sang Gemini trực tiếp / Qwen / engine trong máy.
        if is_n8n_busy_fallback_reply(str(data.get("reply") or "")):
            logger.warning(
                "n8n trả câu dự phòng 'bận' | req=%s sess=%s action=%s -> chuyển dự phòng",
                request_id[:8],
                short_session_id(session_id),
                action,
            )
            raise UpstreamServiceError(
                status_code=502,
                error_code="UPSTREAM_ERROR",
                message="n8n báo bận (Gemini hết lượt hoặc Postgres lỗi), chuyển sang dự phòng.",
            )

        handoff_raw = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
        images_raw = data.get("images") if isinstance(data.get("images"), list) else []
        out: dict[str, Any] = {
            "status": "ok",
            "reply": str(data["reply"]),
            "handoff": {
                "requested": bool(handoff_raw.get("requested", False)),
                "support_id": handoff_raw.get("support_id"),
                "saved_to_queue": bool(handoff_raw.get("saved_to_queue", False)),
                "staff_notified": bool(handoff_raw.get("staff_notified", False)),
            },
            "business_state": str(data.get("business_state", "TECHNICAL_READY")),
            "reference_id": data.get("reference_id"),
            "session_id": session_id,
            "draft_order": data.get("draft_order") if isinstance(data.get("draft_order"), dict) else None,
            "images": images_raw,
            "integration_mode": str(data.get("integration_mode", "n8n_webhook")),
        }
        if isinstance(data.get("session_context"), dict):
            out["session_context"] = data["session_context"]
        return out
