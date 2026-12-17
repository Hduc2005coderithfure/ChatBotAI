import hashlib
import re

PHONE_PATTERN = re.compile(r"\b(0\d{2})\d{4}(\d{3})\b")


def hash_session_token(raw_token: str, secret_key: str) -> str:
    """Băm token phiên kèm khóa bí mật trước khi lưu cơ sở dữ liệu."""
    material = f"{secret_key}:{raw_token}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def short_session_id(session_id: str) -> str:
    """Rút gọn mã phiên khi ghi log kỹ thuật."""
    if not session_id:
        return "unknown"
    return f"{session_id[:8]}..."


# Khách không cần biết bot dùng mô hình nào: thay tên mô hình nội bộ trong câu báo lỗi bằng "hệ thống"
_INTERNAL_AI_NAME_RE = re.compile(
    r"(?:trợ lý\s+)?(?:AI\s+)?\b(?:Gemini|Qwen)\b(?:\s+hoặc\s+kết nối dữ liệu)?",
    re.IGNORECASE,
)


def hide_internal_ai_names(reply: str) -> str:
    """Bỏ tên mô hình AI nội bộ (Gemini/Qwen) khỏi câu trả lời gửi khách."""
    if not reply or not _INTERNAL_AI_NAME_RE.search(reply):
        return reply
    return _INTERNAL_AI_NAME_RE.sub("hệ thống", reply)


def mask_pii_for_log(text: str) -> str:
    """Che số điện thoại và giới hạn độ dài chuỗi nếu cần ghi log chẩn đoán."""
    if not text:
        return ""
    masked = PHONE_PATTERN.sub(r"\1****\2", text)
    if len(masked) > 80:
        return masked[:80] + "..."
    return masked
