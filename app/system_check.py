"""Lõi kiểm tra tình trạng hệ thống Chatbot Siêu thị DT.

Dùng chung cho trang /status (app/system_status_api.py) và lệnh
`scripts/check_system.py`. Mỗi mục trả về một trong 4 trạng thái:

- "ok":    đang hoạt động
- "warn":  chạy được nhưng cần chú ý
- "error": đã cấu hình nhưng lỗi
- "off":   chưa bật (kèm hướng dẫn bật)

Không bao giờ trả về giá trị khóa bí mật, chỉ báo "đã điền" hay "chưa".
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.ai_prompt_spec import OFFICIAL_DT_SYSTEM_PROMPT
from app.ai_training import RUNTIME_AI_TRAINING_DIR, SEED_AI_TRAINING_DIR, resolve_ai_training_file
from app.config import Settings
from app.gemini_chat import is_live_gemini_key
from app.promotions_engine import filter_live_promotions
from app.qwen_chat import resolve_qwen_chat_completions_url

BASE_DIR = Path(__file__).resolve().parent.parent
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_SESSION_SECRET = "dev-only-change-me-in-env-32-chars-minimum"
DEFAULT_FB_VERIFY_TOKEN = "sieu_thi_dt_fb_verify_2026"
DEFAULT_N8N_SECRET = "dev-internal-n8n-token"
N8N_PROMPT_WORKFLOWS = ("workflow_website_mvp.json", "workflow_unified_active.json")
LIVE_TIMEOUT = httpx.Timeout(6.0, connect=4.0)

STATUS_LABELS = {
    "ok": "Hoạt động",
    "warn": "Cần chú ý",
    "error": "Lỗi",
    "off": "Chưa bật",
}


def _item(item_id: str, name: str, status: str, detail: str, fix: str = "") -> dict[str, str]:
    return {
        "id": item_id,
        "name": name,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "detail": detail,
        "fix": fix,
    }


def _short_error(exc: Exception) -> str:
    if isinstance(exc, httpx.ConnectError):
        return "không kết nối được tới máy chủ"
    if isinstance(exc, httpx.TimeoutException):
        return "quá thời gian chờ phản hồi"
    if isinstance(exc, httpx.TransportError):
        return f"lỗi mạng ({type(exc).__name__}), kiểm tra Internet, proxy hoặc tường lửa"
    return f"lỗi {type(exc).__name__}"


def _api_error_message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except Exception:
        return f"HTTP {resp.status_code}"
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return f"HTTP {resp.status_code}: {str(err['message'])[:160]}"
    return f"HTTP {resp.status_code}"


# ---------------------------------------------------------------------------
# Cấu hình chung & bảo mật
# ---------------------------------------------------------------------------


def _check_general(settings: Settings) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if settings.use_n8n_webhook:
        items.append(_item("orchestrator", "Chế độ điều phối", "ok", "Dùng n8n (ORCHESTRATOR_MODE=n8n): tin nhắn đi qua workflow n8n."))
    else:
        items.append(
            _item(
                "orchestrator",
                "Chế độ điều phối",
                "ok",
                f"Dùng bộ xử lý nội bộ của FastAPI (ORCHESTRATOR_MODE={settings.ORCHESTRATOR_MODE}). Bộ não 1 → Qwen → Gemini.",
            )
        )

    secret = (settings.SESSION_SECRET_KEY or "").strip()
    if secret == DEFAULT_SESSION_SECRET or secret.startswith("replace_me") or len(secret) < 32:
        items.append(
            _item(
                "session_secret",
                "Khóa bảo mật phiên chat",
                "warn",
                "Đang dùng khóa mặc định hoặc quá ngắn.",
                "Đặt SESSION_SECRET_KEY trong .env thành chuỗi ngẫu nhiên từ 32 ký tự trở lên.",
            )
        )
    else:
        items.append(_item("session_secret", "Khóa bảo mật phiên chat", "ok", "Đã đặt khóa riêng."))

    if (settings.STAFF_NOTIFY_WEBHOOK_URL or "").strip():
        items.append(_item("staff_notify", "Báo nhân viên khi bot chuyển", "ok", "Đã đặt kênh báo: mỗi phiếu chuyển nhân viên được gửi tới kênh này."))
    else:
        items.append(
            _item(
                "staff_notify",
                "Báo nhân viên khi bot chuyển",
                "warn",
                "Chưa đặt STAFF_NOTIFY_WEBHOOK_URL: bot chuyển nhân viên nhưng không ai nhận được báo, phải tự mở /admin mới thấy.",
                "Đặt STAFF_NOTIFY_WEBHOOK_URL trong .env tới kênh nhân viên (webhook n8n gửi Zalo/Telegram/email).",
            )
        )

    pub_url = (settings.PUBLIC_BASE_URL or "").strip().lower()
    if pub_url.startswith("https://") and not settings.SESSION_COOKIE_SECURE:
        items.append(
            _item(
                "session_cookie_secure",
                "Cookie bảo mật HTTPS",
                "warn",
                "Đang chạy HTTPS công khai nhưng SESSION_COOKIE_SECURE=false.",
                "Đặt SESSION_COOKIE_SECURE=true trong .env khi chạy qua HTTPS.",
            )
        )
    return items


# ---------------------------------------------------------------------------
# Cơ sở dữ liệu
# ---------------------------------------------------------------------------


async def _check_database(storage: Any) -> dict[str, str]:
    if storage is None:
        return _item("database", "Cơ sở dữ liệu", "error", "Chưa khởi tạo được kho lưu trữ.")
    is_pg = getattr(storage, "mode_label", "") == "postgresql"
    name = "Cơ sở dữ liệu PostgreSQL" if is_pg else "Cơ sở dữ liệu SQLite (máy cục bộ)"
    started = time.perf_counter()
    try:
        await storage.list_admin_sessions(limit=1)
    except Exception as exc:  # noqa: BLE001
        return _item(
            "database",
            name,
            "error",
            f"Truy vấn thử thất bại: {_short_error(exc)}.",
            "Kiểm tra DATABASE_URL trong .env và PostgreSQL đã chạy chưa." if is_pg else "Kiểm tra quyền ghi thư mục data/.",
        )
    ms = round((time.perf_counter() - started) * 1000)
    detail = f"Đọc/ghi bình thường ({ms} ms)."
    if not is_pg:
        detail += " Dữ liệu phiên và đơn nháp lưu trong data/local_dev.db."
    return _item("database", name, "ok", detail)


# ---------------------------------------------------------------------------
# Dữ liệu sản phẩm, chính sách, dạy AI
# ---------------------------------------------------------------------------


def _check_catalog(sheets_store: Any) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if sheets_store is None:
        return [_item("catalog", "Dữ liệu sản phẩm", "error", "Chưa đọc được thư mục CSV.")]
    try:
        products = sheets_store.list_products_raw()
        policies = sheets_store.list_policies_raw()
        promotions = sheets_store.load_promotions()
    except Exception as exc:  # noqa: BLE001
        return [_item("catalog", "Dữ liệu sản phẩm", "error", f"Đọc CSV thất bại: {_short_error(exc)}.")]

    out_of_stock = sum(1 for p in products if str(p.get("in_stock", "")).strip().upper() != "TRUE")
    items.append(
        _item(
            "products",
            "Sản phẩm (Products.csv)",
            "ok" if products else "error",
            f"{len(products)} sản phẩm, {out_of_stock} đang hết hàng." if products else "Không có sản phẩm nào.",
            "" if products else "Kiểm tra seed/Products.csv rồi xóa data/sheets/Products.csv để chép lại.",
        )
    )
    items.append(
        _item(
            "policies",
            "Chính sách & câu hỏi thường gặp (Policies_FAQ.csv)",
            "ok" if policies else "error",
            f"{len(policies)} mục." if policies else "Không có mục nào.",
        )
    )
    items.append(_check_policy_keywords(policies))
    live = filter_live_promotions(promotions)
    items.append(
        _item(
            "promotions",
            "Khuyến mãi (Promotions.csv)",
            "ok" if live else "warn",
            f"{len(live)}/{len(promotions)} chương trình đang chạy."
            if promotions
            else "Chưa có chương trình nào.",
            "" if live else "Bật chương trình ở tab Khuyến mãi trên trang quản trị nếu cần.",
        )
    )
    if hasattr(sheets_store, "compare_seed_vs_runtime"):
        try:
            cmp_res = sheets_store.compare_seed_vs_runtime()
            if cmp_res.get("in_sync"):
                items.append(
                    _item(
                        "catalog_sync",
                        "Đồng bộ nguồn dữ liệu gốc (seed ↔ data/sheets)",
                        "ok",
                        "0 dòng lệch giữa seed/*.csv và data/sheets/*.csv (Products, Policies_FAQ, Promotions).",
                    )
                )
            else:
                drifted = [
                    f"{fname}: {info['diff_count']} lệch"
                    for fname, info in (cmp_res.get("files") or {}).items()
                    if info.get("diff_count")
                ]
                items.append(
                    _item(
                        "catalog_sync",
                        "Đồng bộ nguồn dữ liệu gốc (seed ↔ data/sheets)",
                        "warn",
                        f"Phát hiện {cmp_res.get('total_diffs', 0)} dòng lệch ({', '.join(drifted)}).",
                        "Vào trang /admin -> nút 'Kiểm tra & Đồng bộ dữ liệu' hoặc POST /api/v1/admin/data-sync/reconcile để đồng bộ từ seed/.",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            items.append(
                _item(
                    "catalog_sync",
                    "Đồng bộ nguồn dữ liệu gốc (seed ↔ data/sheets)",
                    "warn",
                    f"Không đối chiếu được dữ liệu gốc: {_short_error(exc)}.",
                )
            )
    return items


def _check_policy_keywords(policies: list[dict[str, Any]]) -> dict[str, str]:
    """Mã chính sách trùng và từ khóa quá ngắn (dưới 3 chữ cái sau khi bỏ dấu) dễ khớp nhầm câu khách."""
    from app.catalog_lookup import normalize_vn

    seen: set[str] = set()
    dup: list[str] = []
    short: list[str] = []
    for pol in policies:
        pid = str(pol.get("policy_id") or "").strip()
        if pid in seen:
            dup.append(pid)
        seen.add(pid)
        for kw in str(pol.get("keywords") or "").split(","):
            norm = normalize_vn(kw).strip()
            if norm and len(norm.replace(" ", "")) < 3:
                short.append(f"{pid} ('{kw.strip()}')")
    if not dup and not short:
        return _item("policy_keywords", "Từ khóa chính sách", "ok", "Không có mã trùng hay từ khóa quá ngắn.")
    parts = []
    if dup:
        parts.append(f"mã trùng: {', '.join(dup[:5])}")
    if short:
        parts.append(f"từ khóa dưới 3 chữ cái: {', '.join(short[:5])}" + (f" và {len(short) - 5} mục khác" if len(short) > 5 else ""))
    return _item(
        "policy_keywords",
        "Từ khóa chính sách",
        "warn",
        "Có " + "; ".join(parts) + ". Từ khóa quá ngắn dễ khớp nhầm câu khách (ví dụ 'hu' khớp 'hũ').",
        "Sửa từ khóa trên tab Policies_FAQ (Google Sheet hoặc /admin) thành cụm từ đủ dài.",
    )


def _source_label(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(BASE_DIR)
        return str(rel).replace("\\", "/")
    except ValueError:
        return str(path)


def _check_ai_training() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []

    cases_path = resolve_ai_training_file("golden_test_cases.json")
    if cases_path.exists():
        try:
            count = len(json.loads(cases_path.read_text(encoding="utf-8")))
            items.append(
                _item("golden_cases", "Bộ câu hỏi chấm điểm AI", "ok", f"{count} câu mẫu, đọc từ {_source_label(cases_path)}.")
            )
        except Exception as exc:  # noqa: BLE001
            items.append(_item("golden_cases", "Bộ câu hỏi chấm điểm AI", "error", f"File lỗi định dạng: {_short_error(exc)}."))
    else:
        items.append(
            _item(
                "golden_cases",
                "Bộ câu hỏi chấm điểm AI",
                "error",
                "Không tìm thấy golden_test_cases.json.",
                "Chạy git pull để lấy seed/ai_training/.",
            )
        )

    runtime_rules = RUNTIME_AI_TRAINING_DIR / "context_rules.json"
    seed_rules = BASE_DIR / "seed" / "context_rules.json"
    if runtime_rules.exists() and seed_rules.exists():
        same = runtime_rules.read_text(encoding="utf-8").strip() == seed_rules.read_text(encoding="utf-8").strip()
        if same:
            items.append(_item("context_rules", "Từ điển tiếng lóng & chân dung khách", "ok", "Bản trên máy khớp bản trên GitHub."))
        else:
            items.append(
                _item(
                    "context_rules",
                    "Từ điển tiếng lóng & chân dung khách",
                    "warn",
                    "data/ai_training/context_rules.json khác seed/context_rules.json. Bot đang dùng bản trong data/.",
                    "Nếu bản trong data/ là bản đúng, chép đè sang seed/context_rules.json rồi commit.",
                )
            )
    elif seed_rules.exists():
        items.append(_item("context_rules", "Từ điển tiếng lóng & chân dung khách", "ok", "Đọc từ seed/context_rules.json."))
    else:
        items.append(_item("context_rules", "Từ điển tiếng lóng & chân dung khách", "warn", "Không có file, đang dùng từ điển mặc định trong code."))

    # Prompt trong code phải khớp file hướng dẫn .md và workflow n8n
    out_of_sync: list[str] = []
    for folder in (SEED_AI_TRAINING_DIR, RUNTIME_AI_TRAINING_DIR):
        md = folder / "system_prompt_facebook.md"
        if md.exists() and OFFICIAL_DT_SYSTEM_PROMPT not in md.read_text(encoding="utf-8").replace("\r\n", "\n"):
            out_of_sync.append(_source_label(md))
    for name in N8N_PROMPT_WORKFLOWS:
        wf = BASE_DIR / "n8n" / name
        if not wf.exists():
            continue
        try:
            data = json.loads(wf.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            out_of_sync.append(f"n8n/{name} (lỗi JSON)")
            continue
        workflows = data if isinstance(data, list) else [data]
        for w in workflows:
            for node in w.get("nodes", []) if isinstance(w, dict) else []:
                msg = ((node.get("parameters") or {}).get("options") or {}).get("systemMessage")
                if isinstance(msg, str) and msg.startswith("Bạn là trợ lý") and msg != OFFICIAL_DT_SYSTEM_PROMPT:
                    out_of_sync.append(f"n8n/{name}")
    if out_of_sync:
        items.append(
            _item(
                "prompt_sync",
                "System prompt đồng bộ",
                "warn",
                "Prompt trong app/ai_prompt_spec.py khác: " + ", ".join(sorted(set(out_of_sync))) + ".",
                "Chạy: .\\.venv\\Scripts\\python.exe scripts\\sync_system_prompt.py rồi import lại workflow n8n.",
            )
        )
    else:
        items.append(_item("prompt_sync", "System prompt đồng bộ", "ok", "Code, file .md và workflow n8n dùng cùng một prompt."))
    return items


# ---------------------------------------------------------------------------
# Bộ não AI
# ---------------------------------------------------------------------------


async def _check_qwen(
    settings: Settings,
    client: httpx.AsyncClient,
    live: bool,
    qwen_client: Any | None = None,
) -> dict[str, Any]:
    name = "Bộ não 2: Qwen"
    if not settings.QWEN_ENABLED:
        return _item("qwen", name, "off", "Đang tắt (QWEN_ENABLED=false). Câu hỏi sẽ chuyển thẳng sang Gemini.", "Đặt QWEN_ENABLED=true trong .env.")
    endpoint = resolve_qwen_chat_completions_url(settings.QWEN_API_BASE_URL)
    if not endpoint:
        return _item(
            "qwen",
            name,
            "off",
            "Chưa điền địa chỉ máy chủ Qwen. Câu hỏi sẽ chuyển thẳng sang Gemini.",
            "Điền QWEN_API_BASE_URL (và QWEN_API_KEY nếu có) trong .env.",
        )
    host = urlparse(endpoint).netloc
    key_note = "có khóa API" if (settings.QWEN_API_KEY or "").strip() else "không dùng khóa API"
    if qwen_client is not None and qwen_client.is_circuit_open():
        remaining = int(qwen_client.circuit_seconds_remaining())
        item: dict[str, Any] = _item(
            "qwen",
            name,
            "warn",
            f"Máy chủ {host} vừa quá thời gian chờ hoặc lỗi mạng nên đang tạm ngắt, còn {remaining} giây. "
            "Trong lúc này câu hỏi chuyển thẳng sang Gemini.",
            f"Ngân sách Qwen cho khách thật: {min(settings.QWEN_TIMEOUT_SECONDS or 12.0, settings.QWEN_INTERACTIVE_TIMEOUT_SECONDS):g} giây. "
            "Hỏi thử Qwen để đo độ trễ độc lập; không tăng thời gian chờ khách nếu máy chủ chậm.",
        )
        item["circuit_seconds"] = remaining
        return item
    if not live:
        if settings.QWEN_TIMEOUT_SECONDS > 20.0:
            return _item(
                "qwen",
                name,
                "warn",
                f"Đã cấu hình máy chủ {host}, model {settings.QWEN_MODEL}, {key_note}. "
                f"QWEN_TIMEOUT_SECONDS={settings.QWEN_TIMEOUT_SECONDS:g}s khá cao cho Messenger.",
                "Giảm QWEN_TIMEOUT_SECONDS xuống 10–15 giây trong .env để tránh chờ lâu trên Messenger.",
            )
        return _item("qwen", name, "ok", f"Đã cấu hình máy chủ {host}, model {settings.QWEN_MODEL}, {key_note}. Chưa thử kết nối.")
    try:
        resp = await client.get(endpoint)
    except Exception as exc:  # noqa: BLE001
        return _item("qwen", name, "error", f"Máy chủ {host}: {_short_error(exc)}.", "Kiểm tra máy chủ Qwen đã bật và QWEN_API_BASE_URL đúng.")
    if resp.status_code >= 500:
        return _item("qwen", name, "error", f"Máy chủ {host} báo lỗi HTTP {resp.status_code}.")
    return _item(
        "qwen",
        name,
        "ok",
        f"Máy chủ {host} phản hồi (model {settings.QWEN_MODEL}, {key_note}). Bấm “Hỏi thử Qwen” để kiểm tra trả lời thật.",
    )


async def _check_gemini_model(
    settings: Settings,
    client: httpx.AsyncClient,
    live: bool,
    *,
    item_id: str,
    name: str,
    model: str,
    purpose_when_off: str,
    env_name: str,
    enabled: bool = True,
) -> dict[str, str]:
    key = (settings.GEMINI_API_KEY or "").strip()
    if not enabled:
        return _item(item_id, name, "off", "Đang tắt (GEMINI_DIRECT_FALLBACK_ENABLED=false).", "Đặt GEMINI_DIRECT_FALLBACK_ENABLED=true trong .env.")
    if not key:
        return _item(item_id, name, "off", f"Chưa điền khóa Gemini. {purpose_when_off}", "Lấy khóa tại aistudio.google.com/apikey rồi điền GEMINI_API_KEY trong .env.")
    if not is_live_gemini_key(key):
        return _item(item_id, name, "warn", "Khóa Gemini trông như khóa mẫu/khóa test.", "Thay GEMINI_API_KEY bằng khóa thật.")
    if not live:
        return _item(item_id, name, "ok", f"Đã điền khóa, model {model}. Chưa thử kết nối.")
    # Gọi thử generateContent siêu ngắn: model "còn trong danh sách" vẫn có thể đã ngừng cho khóa mới (HTTP 404)
    ping_body = {"contents": [{"role": "user", "parts": [{"text": "ping"}]}], "generationConfig": {"maxOutputTokens": 1}}
    try:
        resp = await client.post(
            f"{GEMINI_API_BASE}/models/{model}:generateContent",
            headers={"x-goog-api-key": key},
            json=ping_body,
        )
    except Exception as exc:  # noqa: BLE001
        return _item(item_id, name, "error", f"Gọi Google thất bại: {_short_error(exc)}.")
    if resp.status_code == 200:
        return _item(item_id, name, "ok", f"Khóa hợp lệ, model “{model}” trả lời được.")
    if resp.status_code == 404:
        return _item(
            item_id,
            name,
            "error",
            f"Model “{model}” không dùng được (Google đã ngừng hoặc không có). Bot phải thử model dự phòng nên chậm hơn.",
            f"Đổi {env_name} trong .env (ví dụ gemini-3.5-flash-lite).",
        )
    if resp.status_code in (429, 503):
        return _item(item_id, name, "warn", f"Model “{model}” đang quá tải hoặc hết hạn mức. {_api_error_message(resp)}")
    if resp.status_code in (400, 401, 403):
        return _item(item_id, name, "error", f"Khóa bị từ chối. {_api_error_message(resp)}", "Kiểm tra lại GEMINI_API_KEY.")
    return _item(item_id, name, "error", _api_error_message(resp))


# ---------------------------------------------------------------------------
# n8n, Facebook, link công khai, Google Sheets
# ---------------------------------------------------------------------------


async def _check_n8n(settings: Settings, client: httpx.AsyncClient, live: bool) -> list[dict[str, str]]:
    name = "n8n"
    if not settings.use_n8n_webhook:
        return [
            _item(
                "n8n",
                name,
                "off",
                "Không dùng: tin nhắn đang xử lý trực tiếp trong FastAPI.",
                "Muốn chuyển sang n8n: đặt ORCHESTRATOR_MODE=n8n và N8N_TARGET_WEBHOOK_URL trong .env.",
            )
        ]
    items: list[dict[str, str]] = []
    if (settings.N8N_WEBHOOK_SECRET or "").strip() in ("", DEFAULT_N8N_SECRET) or settings.N8N_WEBHOOK_SECRET.startswith("replace_me"):
        items.append(
            _item("n8n_secret", "Khóa nội bộ FastAPI → n8n", "warn", "Đang dùng khóa mặc định.", "Đặt N8N_WEBHOOK_SECRET riêng, trùng với Header Auth trong n8n.")
        )
    parsed = urlparse(settings.N8N_WEBHOOK_URL)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if not live:
        items.insert(0, _item("n8n", name, "ok", f"Webhook {settings.N8N_WEBHOOK_URL}. Chưa thử kết nối."))
        return items
    try:
        resp = await client.get(f"{origin}/healthz")
        ok = resp.status_code == 200
        items.insert(
            0,
            _item(
                "n8n",
                name,
                "ok" if ok else "error",
                f"n8n tại {parsed.netloc} đang chạy." if ok else f"n8n tại {parsed.netloc} trả HTTP {resp.status_code}.",
                "" if ok else "Mở n8n và kiểm tra workflow đã bật Active.",
            ),
        )
    except Exception as exc:  # noqa: BLE001
        items.insert(0, _item("n8n", name, "error", f"n8n tại {parsed.netloc}: {_short_error(exc)}.", "Bật n8n (npx n8n) rồi kiểm tra lại."))
    return items


async def _check_facebook(settings: Settings, client: httpx.AsyncClient, live: bool) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    token = (settings.FB_PAGE_ACCESS_TOKEN or "").strip()
    if not token:
        items.append(
            _item(
                "fb_token",
                "Kết nối Fanpage (Page Access Token)",
                "off",
                "Chưa điền token: bot chưa trả lời được trên Messenger.",
                "Lấy Page Access Token ở Meta for Developers rồi điền FB_PAGE_ACCESS_TOKEN trong .env.",
            )
        )
    elif not token.startswith("EAA"):
        items.append(_item("fb_token", "Kết nối Fanpage (Page Access Token)", "warn", "Token không có dạng EAA… của Meta.", "Kiểm tra lại FB_PAGE_ACCESS_TOKEN."))
    elif not live:
        items.append(_item("fb_token", "Kết nối Fanpage (Page Access Token)", "ok", "Đã điền token. Chưa thử kết nối."))
    else:
        url = f"https://graph.facebook.com/{settings.FB_GRAPH_API_VERSION}/me"
        try:
            resp = await client.get(url, params={"fields": "id,name"}, headers={"Authorization": f"Bearer {token}"})
            if resp.status_code == 200:
                page = resp.json()
                items.append(_item("fb_token", "Kết nối Fanpage (Page Access Token)", "ok", f"Token hợp lệ cho trang “{page.get('name', '?')}”."))
            else:
                items.append(
                    _item(
                        "fb_token",
                        "Kết nối Fanpage (Page Access Token)",
                        "error",
                        f"Meta từ chối token. {_api_error_message(resp)}",
                        "Token có thể đã hết hạn: tạo token mới trong Meta for Developers.",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            items.append(_item("fb_token", "Kết nối Fanpage (Page Access Token)", "error", f"Gọi Meta thất bại: {_short_error(exc)}."))

    if token:
        if (settings.FB_APP_SECRET or "").strip():
            items.append(_item("fb_signature", "Kiểm tra chữ ký tin nhắn Facebook", "ok", "Đã điền App Secret: tin nhắn giả mạo sẽ bị chặn."))
        else:
            items.append(
                _item(
                    "fb_signature",
                    "Kiểm tra chữ ký tin nhắn Facebook",
                    "warn",
                    "Chưa điền App Secret nên bất kỳ ai biết địa chỉ webhook đều giả được tin nhắn.",
                    "Điền FB_APP_SECRET (Meta for Developers → Cài đặt ứng dụng → Thông tin cơ bản).",
                )
            )
        if (settings.FB_VERIFY_TOKEN or "").strip() == DEFAULT_FB_VERIFY_TOKEN:
            items.append(
                _item(
                    "fb_verify",
                    "Mã xác minh webhook",
                    "warn",
                    "Đang dùng mã mặc định có sẵn trong code.",
                    "Đổi FB_VERIFY_TOKEN trong .env và nhập lại mã mới trên Meta for Developers.",
                )
            )
        else:
            items.append(_item("fb_verify", "Mã xác minh webhook", "ok", "Đã đặt mã riêng."))
    return items


async def _check_public_url(settings: Settings, client: httpx.AsyncClient, live: bool) -> dict[str, str]:
    name = "Link HTTPS công khai (gửi ảnh qua Messenger)"
    url = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not url:
        return _item(
            "public_url",
            name,
            "off",
            "Chưa điền: Messenger chưa gửi được ảnh sản phẩm.",
            "Chạy MO_LINK_HTTPS_FACEBOOK.bat rồi điền link https vào PUBLIC_BASE_URL.",
        )
    if not url.startswith("https://"):
        return _item("public_url", name, "warn", "Link không phải https, Facebook sẽ không tải được ảnh.", "Dùng link https từ Cloudflare Tunnel / ngrok.")
    host = urlparse(url).netloc
    is_ephemeral_tunnel = host.lower().endswith(".trycloudflare.com")
    if not live:
        if is_ephemeral_tunnel:
            return _item(
                "public_url",
                name,
                "warn",
                f"Đang dùng link tạm {host} (sẽ đổi mỗi lần khởi động lại máy).",
                "Chuyển sang Cloudflare Named Tunnel hoặc tên miền HTTPS cố định để ổn định webhook Facebook.",
            )
        return _item("public_url", name, "ok", f"Đã điền {host}. Chưa thử kết nối.")
    try:
        resp = await client.get(f"{url}/api/v1/health")
    except Exception as exc:  # noqa: BLE001
        return _item("public_url", name, "error", f"{host}: {_short_error(exc)}.", "Đường hầm có thể đã tắt: chạy lại MO_LINK_HTTPS_FACEBOOK.bat và cập nhật link mới.")
    if resp.status_code == 200:
        if is_ephemeral_tunnel:
            return _item(
                "public_url",
                name,
                "warn",
                f"{host} trỏ đúng về server này, nhưng là link trycloudflare tạm.",
                "Chuyển sang Cloudflare Named Tunnel hoặc tên miền HTTPS cố định khi chạy chính thức.",
            )
        return _item("public_url", name, "ok", f"{host} trỏ đúng về server này.")
    return _item("public_url", name, "error", f"{host} trả HTTP {resp.status_code}.", "Link có thể đã đổi: chạy lại đường hầm và cập nhật PUBLIC_BASE_URL.")


def _check_google_sheets() -> dict[str, str]:
    name = "Đồng bộ Google Sheets (Orders, Customers)"
    if shutil.which("gsheets"):
        return _item("gsheets", name, "ok", "Đã cài công cụ gsheets: đơn hàng mới tự đẩy lên Google Sheets.")
    return _item(
        "gsheets",
        name,
        "off",
        "Chưa cài công cụ dòng lệnh gsheets: đơn hàng chỉ lưu trong data/sheets/*.csv.",
        "Cài gsheets và thêm vào PATH nếu muốn tự đồng bộ lên Google Sheets.",
    )


# ---------------------------------------------------------------------------
# Tổng hợp
# ---------------------------------------------------------------------------


def summarize_brain_metrics(raw: dict[str, Any] | None) -> dict[str, Any]:
    data = raw or {}
    local_hits = int(data.get("local_hits") or 0)
    qwen_hits = int(data.get("qwen_hits") or 0)
    gemini_hits = int(data.get("gemini_hits") or 0)
    n8n_hits = int(data.get("n8n_hits") or 0)
    total = int(data.get("total_turns") or (local_hits + qwen_hits + gemini_hits + n8n_hits))
    llm_hits = qwen_hits + gemini_hits + n8n_hits
    local_pct = round((local_hits / total) * 100.0, 1) if total > 0 else 0.0
    llm_pct = round((llm_hits / total) * 100.0, 1) if total > 0 else 0.0
    return {
        "total_turns": total,
        "local_hits": local_hits,
        "qwen_hits": qwen_hits,
        "gemini_hits": gemini_hits,
        "n8n_hits": n8n_hits,
        "llm_hits": llm_hits,
        "local_hit_rate_pct": local_pct,
        "llm_hit_rate_pct": llm_pct,
    }


async def collect_system_status(
    *,
    settings: Settings,
    storage: Any,
    sheets_store: Any,
    live: bool = True,
    http_client: httpx.AsyncClient | None = None,
    qwen_client: Any | None = None,
    brain_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Chạy toàn bộ kiểm tra. `live=False` chỉ đọc cấu hình, không gọi mạng."""
    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=LIVE_TIMEOUT)
    try:
        (
            db_item,
            qwen_item,
            gemini_chat_item,
            gemini_vision_item,
            n8n_items,
            fb_items,
            public_item,
        ) = await asyncio.gather(
            _check_database(storage),
            _check_qwen(settings, client, live, qwen_client),
            _check_gemini_model(
                settings,
                client,
                live,
                item_id="gemini_chat",
                name="Bộ não 3: Gemini (tư vấn khó, lên đơn)",
                model=settings.GEMINI_CHAT_MODEL,
                purpose_when_off="Câu hỏi khó chỉ được trả lời bằng luật cục bộ.",
                env_name="GEMINI_CHAT_MODEL",
                enabled=settings.GEMINI_DIRECT_FALLBACK_ENABLED,
            ),
            _check_gemini_model(
                settings,
                client,
                live,
                item_id="gemini_vision",
                name="Gemini Vision (đọc ảnh NSX/HSD)",
                model=settings.GEMINI_VISION_MODEL,
                purpose_when_off="Bot chưa đọc được ảnh khách gửi.",
                env_name="GEMINI_VISION_MODEL",
            ),
            _check_n8n(settings, client, live),
            _check_facebook(settings, client, live),
            _check_public_url(settings, client, live),
        )
    finally:
        if own_client:
            await client.aclose()

    metrics_summary = summarize_brain_metrics(brain_metrics)
    if metrics_summary["total_turns"] > 0:
        routing_detail = (
            f"Đã xử lý {metrics_summary['total_turns']} lượt: "
            f"Local {metrics_summary['local_hits']} ({metrics_summary['local_hit_rate_pct']}%), "
            f"Qwen {metrics_summary['qwen_hits']}, Gemini {metrics_summary['gemini_hits']}, "
            f"n8n {metrics_summary['n8n_hits']} (LLM {metrics_summary['llm_hit_rate_pct']}%)."
        )
    else:
        routing_detail = "Chưa ghi nhận lượt hội thoại nào kể từ khi khởi động server."

    brains = [
        _item("brain1", "Bộ não 1: luật cục bộ", "ok", "Luôn bật. Trả lời tức thì các câu hỏi sản phẩm, giá, chính sách có sẵn."),
        qwen_item,
        gemini_chat_item,
        gemini_vision_item,
        _item("brain_routing_metrics", "Tỷ lệ phân tải Local vs AI", "ok", routing_detail),
    ]
    groups = [
        {"id": "general", "title": "Cấu hình chung", "items": _check_general(settings)},
        {"id": "storage", "title": "Lưu trữ", "items": [db_item, _check_google_sheets()]},
        {"id": "data", "title": "Dữ liệu sản phẩm & dạy AI", "items": _check_catalog(sheets_store) + _check_ai_training()},
        {"id": "brains", "title": "Bộ não AI", "items": brains},
        {"id": "channels", "title": "Kênh Messenger & kết nối ngoài", "items": fb_items + [public_item] + n8n_items},
    ]
    summary = {key: 0 for key in STATUS_LABELS}
    for group in groups:
        for it in group["items"]:
            summary[it["status"]] += 1
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "live": live,
        "summary": summary,
        "status_labels": STATUS_LABELS,
        "brain_metrics": metrics_summary,
        "groups": groups,
    }
