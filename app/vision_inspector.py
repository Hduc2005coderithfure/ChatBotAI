"""
Bộ nhận diện ảnh đa phương thức Google Gemini Vision & Kiểm định Hạn sử dụng (NSX / HSD) cho Siêu thị DT:
1. Giải mã, kiểm tra định dạng thực (magic bytes JPEG/PNG/WEBP, giới hạn <= 6 MB) và lưu bằng chứng ảnh khách gửi vào `data/uploads/`.
2. Tải an toàn ảnh đính kèm từ Facebook Messenger CDN (chặn địa chỉ IP nội bộ chống SSRF).
3. Nhận diện phản ánh sản phẩm hết hạn / cận date bằng văn bản (không bắt nhầm câu hỏi FAQ chung như "HSD bao lâu?", "Làm sao nhận biết...").
4. Gọi Google Gemini Multimodal Vision API trích xuất cấu trúc JSON chuẩn:
   - Xác thực bao bì thương hiệu Siêu thị DT / D&T Group (DTNest, KhaNest, Okinawa, Khasea, Baby Joy).
   - Khớp mã sản phẩm (`matched_product_code`) trong 44 SKU chính thức của `Products.csv`.
   - Đọc ngày sản xuất (`NSX`) và hạn sử dụng (`HSD / EXP`) in trên nắp hũ / bao bì, chuẩn hóa về ISO `YYYY-MM-DD`.
   - Phát hiện hư hỏng vật lý (bể vỡ hũ, bung nắp chân không, chảy nước, móp rách hộp quà).
5. Phân loại trạng thái hạn sử dụng tất định bằng Python theo múi giờ Việt Nam (UTC+7):
   - `EXPIRED` (< hôm nay) | `NEAR_EXPIRY` (còn 0–30 ngày) | `VALID` (còn > 30 ngày) | `UNKNOWN` (mờ / khuất).
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import logging
import re
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.catalog_lookup import CatalogStore, normalize_messenger_slang, normalize_vn
from app.storage import VN_TZ

logger = logging.getLogger("chatbot_dt.vision")

MAX_IMAGE_BYTES = 6 * 1024 * 1024  # 6 MB

_DATA_URL_RE = re.compile(
    r"^data:(image/(?:jpeg|jpg|png|webp));base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)

# Các cụm từ hỏi kiến thức / chính sách chung (KHÔNG phải phản ánh hàng nhận được bị hết hạn)
_EXPIRY_FAQ_EXCLUSIONS: tuple[str, ...] = (
    "bao lau",
    "duoc may thang",
    "bao nhieu thang",
    "may nam",
    "lam sao nhan biet",
    "cach nhan biet",
    "dau hieu nhan biet",
    "chinh sach doi tra",
    "quy dinh doi tra",
    "chua khui co can",
    "chua mo goi bao quan",
    "nhiet do phong duoc",
)

# Cụm từ khẳng định mạnh khách đang cầm/nhận sản phẩm bị hết hạn hoặc cận date
_STRONG_EXPIRY_COMPLAINT_RE = re.compile(
    r"\b(?:"
    r"het\s+han\s+(?:tu\s+ngay|lau\s+roi|roi|su\s+dung\s+roi|mat\s+roi)"
    r"|han\s+su\s+dung\s+het(?:\s+tu)?"
    r"|hsd\s+het(?:\s+tu)?"
    r"|giao\s+(?:hang|hu|hop|goi|thung)\s+(?:bi\s+)?(?:het\s+han|qua\s+han|het\s+date|qua\s+date|can\s+date|sat\s+date)"
    r")\b"
)

_EXPIRY_COMPLAINT_RE = re.compile(
    r"\b(?:"
    r"het\s+han(?:\s+su\s+dung|\s+roi|\s+lau|\s+tu)?"
    r"|qua\s+han(?:\s+su\s+dung|\s+roi|\s+lau)?"
    r"|het\s+hsd|qua\s+hsd"
    r"|het\s+date|qua\s+date|can\s+date|sat\s+date"
    r"|han\s+su\s+dung\s+het(?:\s+tu)?"
    r"|hsd\s+het(?:\s+tu)?"
    r"|date\s+het|date\s+cu|hang\s+cu\s+het\s+han|sap\s+het\s+han|gan\s+het\s+han"
    r")\b"
)

_EXPIRY_HINT_IN_CAPTION_RE = re.compile(
    r"\b(?:hsd|nsx|date|han\s+su\s+dung|het\s+han|qua\s+han|can\s+date|sat\s+date|nap\s+hu)\b"
)


def detect_expiry_complaint_text(message: str) -> bool:
    """
    Phát hiện tin nhắn khách hàng phản ánh sản phẩm nhận được / đang cầm bị hết hạn hoặc cận date.
    Tránh bắt nhầm câu hỏi tra cứu chính sách trước mua ("HSD yến hũ bao lâu?", "Làm sao nhận biết rong nho quá hạn?").
    """
    if not message or not message.strip():
        return False
    low_raw = message.lower()
    if not message.isascii() and "hết hẳn" in low_raw and not re.search(r"hết hạn|quá hạn|cận date|sát date|hết date|quá date|\bhsd\b", low_raw):
        return False
    norm = normalize_vn(message)
    slang = normalize_messenger_slang(message)
    combined = f"{norm} {slang}".strip()
    if not combined:
        return False

    if _STRONG_EXPIRY_COMPLAINT_RE.search(combined):
        return True

    if any(excl in combined for excl in _EXPIRY_FAQ_EXCLUSIONS):
        return False

    return bool(_EXPIRY_COMPLAINT_RE.search(combined))


def has_expiry_inspection_caption(message: str) -> bool:
    """Kiểm tra chú thích đi kèm ảnh có nhắc tới kiểm tra hạn / date / NSX / HSD hay không."""
    if not message or not message.strip():
        return False
    combined = f"{normalize_vn(message)} {normalize_messenger_slang(message)}"
    return bool(_EXPIRY_HINT_IN_CAPTION_RE.search(combined))


def _detect_image_magic(raw_bytes: bytes) -> tuple[str, str] | None:
    """Kiểm tra chữ ký nhị phân thật của tệp ảnh. Trả về (mime_type, extension) hoặc None."""
    if len(raw_bytes) < 16:
        return None
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return ("image/jpeg", "jpg")
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("image/png", "png")
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return ("image/webp", "webp")
    return None


def save_validated_image_bytes(raw_bytes: bytes, uploads_dir: str | Path) -> dict[str, Any]:
    """Xác thực kích thước + magic bytes và lưu tệp ảnh vào thư mục uploads."""
    if not raw_bytes:
        raise ValueError("Tệp hình ảnh trống.")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("Ảnh tải lên vượt quá dung lượng tối đa 6MB. Anh/chị vui lòng chọn ảnh nhỏ hơn ạ.")

    magic = _detect_image_magic(raw_bytes)
    if magic is None:
        raise ValueError("Định dạng ảnh chưa hỗ trợ. Anh/chị vui lòng gửi ảnh JPG, PNG hoặc WEBP nhé ạ.")

    mime_type, ext = magic
    target_dir = Path(uploads_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    date_part = datetime.now(VN_TZ).strftime("%Y%m%d_%H%M%S")
    filename = f"cust_{date_part}_{uuid.uuid4().hex[:8]}.{ext}"
    file_path = target_dir / filename
    file_path.write_bytes(raw_bytes)

    return {
        "bytes": raw_bytes,
        "mime_type": mime_type,
        "filename": filename,
        "url": f"/uploads/{filename}",
        "path": str(file_path),
    }


def decode_and_save_customer_image(image_data_url: str, uploads_dir: str | Path) -> dict[str, Any]:
    """Giải mã chuỗi Data URL base64 từ trình duyệt Web Chat và lưu an toàn vào `data/uploads/`."""
    cleaned = (image_data_url or "").strip()
    if not cleaned:
        raise ValueError("Không tìm thấy dữ liệu hình ảnh.")

    m = _DATA_URL_RE.match(cleaned)
    b64_part = m.group(2) if m else cleaned
    try:
        raw_bytes = base64.b64decode(b64_part, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Dữ liệu hình ảnh tải lên không hợp lệ.") from exc

    return save_validated_image_bytes(raw_bytes, uploads_dir)


def _is_safe_external_url(url: str) -> bool:
    """Chỉ cho phép tải ảnh từ URL HTTPS công khai (chặn localhost / mạng nội bộ chống SSRF)."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("https", "http"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "0.0.0.0") or host.endswith(".internal") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        pass
    return True


async def download_messenger_image_attachment(
    image_url: str,
    uploads_dir: str | Path,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    """Tải ảnh khách gửi từ Facebook Messenger CDN và lưu vào `data/uploads/` để AI kiểm tra."""
    if not image_url or not _is_safe_external_url(image_url):
        return None
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0, follow_redirects=False)
    try:
        resp = await client.get(image_url)
        if resp.status_code != 200 or not resp.content:
            return None
        if len(resp.content) > MAX_IMAGE_BYTES:
            return None
        return save_validated_image_bytes(resp.content, uploads_dir)
    except Exception as exc:
        logger.warning("Không thể tải ảnh đính kèm từ Messenger: %s", exc)
        return None
    finally:
        if owns_client:
            await client.aclose()


def parse_flexible_date(raw_val: str | None) -> date | None:
    """Chuyển đổi chuỗi ngày (`YYYY-MM-DD`, `DD/MM/YYYY`, `DD.MM.YYYY`, `DD-MM-YYYY`, `DDMMYY`) sang `datetime.date`."""
    if not raw_val:
        return None
    s = str(raw_val).strip()
    if not s:
        return None

    # 1. Định dạng chuẩn ISO YYYY-MM-DD hoặc YYYY/MM/DD
    m_iso = re.search(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", s)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass

    # 2. Định dạng Việt Nam DD/MM/YYYY, DD.MM.YYYY, DD-MM-YYYY
    m_vn = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b", s)
    if m_vn:
        try:
            return date(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1)))
        except ValueError:
            pass

    # 3. Định dạng rút gọn DD/MM/YY hoặc DD.MM.YY (ví dụ 05/12/26)
    m_short = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2})\b", s)
    if m_short:
        try:
            return date(2000 + int(m_short.group(3)), int(m_short.group(2)), int(m_short.group(1)))
        except ValueError:
            pass

    # 4. Định dạng in phun liền 6 số DDMMYY hoặc 8 số DDMMYYYY
    m_8 = re.fullmatch(r"(\d{2})(\d{2})(20\d{2})", s)
    if m_8:
        try:
            return date(int(m_8.group(3)), int(m_8.group(2)), int(m_8.group(1)))
        except ValueError:
            pass
    m_6 = re.fullmatch(r"(\d{2})(\d{2})(\d{2})", s)
    if m_6:
        try:
            return date(2000 + int(m_6.group(3)), int(m_6.group(2)), int(m_6.group(1)))
        except ValueError:
            pass

    return None


def format_date_vn(d: date | None) -> str:
    if d is None:
        return ""
    return d.strftime("%d/%m/%Y")


def classify_expiry_status(
    exp_date_str: str | None,
    *,
    today: date | None = None,
    near_expiry_days: int = 30,
) -> dict[str, Any]:
    """
    Đối chiếu hạn sử dụng tất định theo ngày hiện tại tại Việt Nam:
    - `EXPIRED`: `exp_date < today`
    - `NEAR_EXPIRY`: `0 <= (exp_date - today).days <= near_expiry_days`
    - `VALID`: `(exp_date - today).days > near_expiry_days`
    - `UNKNOWN`: Không đọc được ngày hợp lệ
    """
    ref_today = today or datetime.now(VN_TZ).date()
    exp_d = parse_flexible_date(exp_date_str)
    if exp_d is None:
        return {
            "status": "UNKNOWN",
            "exp_date": None,
            "exp_date_vn": "",
            "today_vn": format_date_vn(ref_today),
            "days_delta": None,
            "days_overdue": 0,
            "days_remaining": 0,
        }

    delta = (exp_d - ref_today).days
    if delta < 0:
        status = "EXPIRED"
    elif delta <= near_expiry_days:
        status = "NEAR_EXPIRY"
    else:
        status = "VALID"

    return {
        "status": status,
        "exp_date": exp_d,
        "exp_date_vn": format_date_vn(exp_d),
        "today_vn": format_date_vn(ref_today),
        "days_delta": delta,
        "days_overdue": abs(delta) if delta < 0 else 0,
        "days_remaining": delta if delta >= 0 else 0,
    }


def _extract_json_dict(raw_text: str) -> dict[str, Any] | None:
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
    return None


def _build_vision_prompt(
    catalog: CatalogStore,
    user_message: str,
    awaiting_expiry_photo: bool,
) -> str:
    sku_lines = [
        f"- {p['product_code']}: {p['product_name']} ({p['unit']})"
        for p in catalog.products
    ]
    catalog_block = "\n".join(sku_lines)
    context_note = (
        "Khách hàng đang gửi ảnh để KIỂM TRA HẠN SỬ DỤNG (NSX / HSD)."
        if awaiting_expiry_photo
        else "Khách hàng gửi ảnh sản phẩm để kiểm tra hạn sử dụng, phản ánh lỗi bao bì hoặc hỏi thông tin sản phẩm."
    )
    msg_note = f"Lời nhắn kèm theo của khách: {user_message!r}" if user_message else "Khách chỉ gửi ảnh, không kèm chữ."

    return (
        "Bạn là chuyên gia kiểm định hình ảnh bao bì & hạn sử dụng của Siêu thị DT (Công ty CP DT Food / D&T Group Khánh Hòa).\n"
        "Các thương hiệu chính hãng của Siêu thị DT gồm: DTNest, KhaNest, Okinawa, Khasea, Baby Joy, D&T Group, DT Food.\n"
        f"{context_note}\n"
        f"{msg_note}\n\n"
        "DANH MỤC 44 MÃ SẢN PHẨM CHÍNH THỨC:\n"
        f"{catalog_block}\n\n"
        "QUY TẮC BẮT BUỘC (CHỐNG BỊA ĐẶT TUYỆT ĐỐI):\n"
        "1. Đọc kỹ chữ in phun / dập trên viền nắp hũ, cổ chai, đáy hộp hoặc mặt sau túi để tìm Ngày sản xuất (NSX / MFG) và Hạn sử dụng (HSD / EXP).\n"
        "2. Bao bì Việt Nam LUÔN in theo thứ tự Ngày/Tháng/Năm (DD/MM/YYYY hoặc DD.MM.YYYY hoặc DDMMYY). Ví dụ '05.12.2026' là ngày 05 tháng 12 năm 2026 -> chuẩn hóa thành '2026-12-05'.\n"
        "3. Nếu ảnh chỉ chụp mặt trước nhãn chung chung, bị lóa sáng nắp thiếc, bị mờ hoặc KHÔNG thấy rõ dòng số NSX/HSD thì BẮT BUỘC đặt \"date_visibility\": \"blurry_or_missing\", \"exp_date_iso\": null. TUYỆT ĐỐI KHÔNG tự đoán ngày.\n"
        "4. Nếu thấy rõ thương hiệu hãng khác không thuộc D&T Group (ví dụ Sanest, Win'sNest, NutriNest, nước ngọt khác...), đặt \"is_dt_product\": false. Nếu thấy thương hiệu DTNest/KhaNest/Okinawa/Khasea/Baby Joy thì đặt \"is_dt_product\": true. Nếu chỉ chụp cận cảnh nắp kim loại không thấy logo thì đặt \"is_dt_product\": null.\n"
        "5. Nếu nhận diện được đúng sản phẩm trong 44 mã ở trên, điền đúng mã vào \"matched_product_code\"; nếu không chắc chắn quy cách thì để null.\n"
        "6. Quan sát xem sản phẩm có hư hỏng vật lý rõ ràng không (vỡ nứt hũ thủy tinh, bung/bể nắp, chảy rỉ nước, móp rách nát hộp quà) -> \"damage_detected\": true/false.\n\n"
        "CHỈ TRẢ VỀ ĐÚNG 1 ĐỐI TƯỢNG JSON THEO MẪU SAU (KHÔNG THÊM GIẢI THÍCH BÊN NGOÀI):\n"
        "{\n"
        '  "is_dt_product": true,\n'
        '  "matched_product_code": "DT-YDP70",\n'
        '  "detected_product_label": "Tên ngắn gọn nhìn thấy trên nhãn hoặc rỗng",\n'
        '  "date_visibility": "clear",\n'
        '  "mfg_date_raw": "chuỗi NSX gốc trên ảnh hoặc rỗng",\n'
        '  "mfg_date_iso": "YYYY-MM-DD hoặc null",\n'
        '  "exp_date_raw": "chuỗi HSD gốc trên ảnh hoặc rỗng",\n'
        '  "exp_date_iso": "YYYY-MM-DD hoặc null",\n'
        '  "damage_detected": false,\n'
        '  "damage_summary": "mô tả ngắn gọn vết hư hỏng bằng tiếng Việt nếu có, hoặc rỗng"\n'
        "}"
    )


def resolve_gemini_generate_content_url(model: str, *, use_vertex_express: bool = False) -> str:
    """
    Trả về URL gọi Gemini REST API:
    - Mặc định ưu tiên `generativelanguage.googleapis.com` (hỗ trợ trực tiếp cả khóa `AIza...` và `AQ....` từ AI Studio mà không cần bật GCP Billing/Vertex API).
    - Nếu khóa `AQ....` chỉ cấp riêng cho Vertex AI Express (`use_vertex_express=True`), dùng `aiplatform.googleapis.com`.
    """
    clean_model = (model or "gemini-3.5-flash-lite").strip()
    if clean_model.startswith("models/"):
        clean_model = clean_model[len("models/") :]
    if use_vertex_express:
        return f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_model}:generateContent"
    return f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent"


async def analyze_customer_image_with_gemini(
    *,
    image_bytes: bytes,
    mime_type: str,
    catalog: CatalogStore,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    timeout_seconds: float = 20.0,
    user_message: str = "",
    awaiting_expiry_photo: bool = False,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """
    Gọi Google Gemini Multimodal Vision API (hỗ trợ cả khóa `AIza...` và `AQ....`)
    để phân tích ảnh khách gửi. Tự động chuyển dự phòng sang model ổn định kế tiếp nếu gặp 404/429/503.
    """
    clean_key = (api_key or "").strip()
    if not clean_key:
        return {
            "vision_status": "no_api_key",
            "is_dt_product": None,
            "matched_product_code": None,
            "detected_product_label": "",
            "date_visibility": "blurry_or_missing",
            "mfg_date_raw": "",
            "mfg_date_iso": None,
            "exp_date_raw": "",
            "exp_date_iso": None,
            "damage_detected": False,
            "damage_summary": "",
        }

    primary_model = (model or "gemini-3.5-flash-lite").strip()
    prompt_text = _build_vision_prompt(catalog, user_message, awaiting_expiry_photo)
    b64_img = base64.b64encode(image_bytes).decode("ascii")

    req_body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": prompt_text},
                    {
                        "inlineData": {
                            "mimeType": mime_type,
                            "data": b64_img,
                        }
                    },
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=timeout_seconds)
    try:
        headers = {
            "x-goog-api-key": clean_key,
            "Content-Type": "application/json",
        }
        candidate_models = list(
            dict.fromkeys(
                [primary_model, "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-flash-lite-latest"]
            )
        )
        resp: httpx.Response | None = None
        for idx, cand_m in enumerate(candidate_models):
            cand_url = resolve_gemini_generate_content_url(cand_m, use_vertex_express=False)
            resp = await client.post(cand_url, headers=headers, json=req_body)
            if resp.status_code == 200:
                break
            if resp.status_code not in (404, 429, 503) or idx == len(candidate_models) - 1:
                break

        # Dự phòng sang Vertex AI Express nếu khóa AQ. bị từ chối quyền trên generativelanguage
        if resp is not None and resp.status_code in (401, 403) and clean_key.startswith("AQ."):
            vertex_url = resolve_gemini_generate_content_url(primary_model, use_vertex_express=True)
            v_resp = await client.post(vertex_url, headers=headers, json=req_body)
            if v_resp.status_code == 200:
                resp = v_resp

        assert resp is not None

        if resp.status_code != 200:
            logger.warning("Gemini Vision trả mã lỗi HTTP %s", resp.status_code)
            return {
                "vision_status": "api_error",
                "error_detail": f"HTTP_{resp.status_code}",
                "is_dt_product": None,
                "matched_product_code": None,
                "detected_product_label": "",
                "date_visibility": "blurry_or_missing",
                "mfg_date_raw": "",
                "mfg_date_iso": None,
                "exp_date_raw": "",
                "exp_date_iso": None,
                "damage_detected": False,
                "damage_summary": "",
            }

        data = resp.json()
        candidates = data.get("candidates") or []
        parts = (((candidates[0] if candidates else {}).get("content") or {}).get("parts")) or []
        answer_parts = [
            str(p.get("text") or "")
            for p in parts
            if isinstance(p, dict) and not p.get("thought")
        ]
        raw_text = "\n".join(answer_parts) if answer_parts else "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
        parsed = _extract_json_dict(raw_text)
        if not parsed:
            return {
                "vision_status": "parse_error",
                "is_dt_product": None,
                "matched_product_code": None,
                "detected_product_label": "",
                "date_visibility": "blurry_or_missing",
                "mfg_date_raw": "",
                "mfg_date_iso": None,
                "exp_date_raw": "",
                "exp_date_iso": None,
                "damage_detected": False,
                "damage_summary": "",
            }

        raw_code = str(parsed.get("matched_product_code") or "").strip().upper()
        valid_code = raw_code if (raw_code and catalog.get_by_code(raw_code) is not None) else None

        is_dt_raw = parsed.get("is_dt_product")
        is_dt: bool | None = is_dt_raw if isinstance(is_dt_raw, bool) else None
        if valid_code is not None and is_dt is None:
            is_dt = True

        mfg_raw = str(parsed.get("mfg_date_raw") or "").strip()
        exp_raw = str(parsed.get("exp_date_raw") or "").strip()
        mfg_d = parse_flexible_date(str(parsed.get("mfg_date_iso") or "") or mfg_raw)
        exp_d = parse_flexible_date(str(parsed.get("exp_date_iso") or "") or exp_raw)

        vis = str(parsed.get("date_visibility") or "").strip().lower()
        if exp_d is None:
            vis = "blurry_or_missing"
        elif vis not in ("clear", "blurry_or_missing"):
            vis = "clear"

        return {
            "vision_status": "ok",
            "is_dt_product": is_dt,
            "matched_product_code": valid_code,
            "detected_product_label": str(parsed.get("detected_product_label") or "").strip()[:120],
            "date_visibility": vis,
            "mfg_date_raw": mfg_raw[:40],
            "mfg_date_iso": mfg_d.isoformat() if mfg_d else None,
            "exp_date_raw": exp_raw[:40],
            "exp_date_iso": exp_d.isoformat() if exp_d else None,
            "damage_detected": bool(parsed.get("damage_detected", False)),
            "damage_summary": str(parsed.get("damage_summary") or "").strip()[:180],
        }
    except Exception as exc:
        logger.warning("Lỗi kết nối Gemini Vision API: %s", exc)
        return {
            "vision_status": "api_error",
            "error_detail": type(exc).__name__,
            "is_dt_product": None,
            "matched_product_code": None,
            "detected_product_label": "",
            "date_visibility": "blurry_or_missing",
            "mfg_date_raw": "",
            "mfg_date_iso": None,
            "exp_date_raw": "",
            "exp_date_iso": None,
            "damage_detected": False,
            "damage_summary": "",
        }
    finally:
        if owns_client:
            await client.aclose()
