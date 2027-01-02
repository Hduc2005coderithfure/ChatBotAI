import asyncio
from dataclasses import replace
import logging
import re
import secrets
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.admin_api import admin_router
from app.ai_prompt_spec import (
    classify_message_domain,
    has_ambiguous_order_quantity,
    is_inappropriate_or_abusive_message,
    is_prompt_injection_attempt,
    sanitize_plain_text_reply,
)
from app.brain_tiers import (
    classify_response_brain_tier,
    must_stay_on_local_brain,
    select_llm_brain_route,
    try_tier1_instant_brain,
)
from app.contact_fix import fields_to_reenter, wants_change
from app.message_buffer import MessageBuffer, merge_events
from app.scope_gate import SPAM_FROM, is_casual_greeting, judge_scope, reads_two_as_hi, scope_reply
from app.config import Settings, get_settings
from app.followup_answers import (
    clean_question_noise,
    codes_mentioned_in_reply,
    context_codes,
    draft_brief,
    match_elder_consultation,
    match_followup,
    merge_multi_replies,
    remember_budget,
    resolve_order_unit,
    split_multi_questions,
)
from app.need_picker import answer_need, breaks_need, covers_message, whole_need_message
from app.curated_answers import CuratedAnswer, build_curated_images, fmt_vnd, match_curated_answer, match_guard_answer, strip_in_stock_mentions
from app.catalog_lookup import (
    build_contextual_quick_replies,
    detect_fractional_or_split_request,
    extract_needs_from_message,
    fix_order_typos,
    format_session_context_tag,
    infer_product_line_for_code,
    is_medical_treatment_query,
    normalize_messenger_slang,
    normalize_vn,
)
from app.facebook_messenger import (
    build_messenger_outbound_messages,
    ensure_facebook_session,
    is_messenger_agree,
    last_reply_asked_confirm,
    parse_facebook_webhook_events,
    prewarm_facebook_image_attachments,
    setup_messenger_welcome,
    send_facebook_messages,
    send_facebook_typing_on,
    verify_fb_signature,
)
from app.gemini_chat import (
    DirectGeminiChatClient,
    is_security_or_secret_probe,
    refine_llm_domain_kind,
)
from app.turn_reader import CartOp, TurnReader, TurnReading, picked_choice, read_drop, read_flavors, rewrite_short, asks_total, english_question, confirms_hypothetical, named_product, correction_qty, focus_in_cart, is_hypothetical, owner_order, pack_answer, read_hypothetical, listed_products, read_listed, quoted_items, take_asked, asked_item, wanted_amount, tidy_message, tidy_order, count_kids, per_kid_total, missing_drop, rewrite_in_context, read_locally, spoken_brand, spoken_lines, spoken_person, summarize_needs
from app.followup_answers import call_guest, guess_address_term, is_plain_greeting, polish_reply, read_contact, talk_norm, _GREET_SEED, _GREET_WORDS, _AGREE_WORDS
from app.cart_edit import confirm_less, plain_cart_talk, read_back, read_cart_edit, read_pack_fix
from app.qwen_chat import DirectQwenChatClient
from app.mvp_engine import _update_order_pref as update_order_pref
from app.mvp_engine import (
    bare_contact_reply,
    carries_full_order,
    gives_address_only, gives_contact_for_cart,
    order_notes,
    repeated_order_ask,
    unit_word,
    is_pending_choice_answer,
    MvpBusinessEngine,
    compute_shipping_policy,
    detect_ambiguous_order_clarification,
    detect_adverse_reaction_report,
    format_vnd,
    is_cancel_order_or_shipping_request,
    is_over_48h_damage_complaint,
    is_customer_complaint,
    is_sour_or_spoiled_complaint,
    _extract_item_requests,
    _extract_phone_candidate,
)
from app.n8n_client import N8nWebhookClient, UpstreamServiceError
from app.post_order_crm_engine import REORDER_NEW_CHOICE_RE, has_post_order_signal
from app.promo_answers import match_promo_answer
from app.diabetes_answers import match_diabetes_product_answer
from app.line_context import match_line_context, strip_leading_greeting
from app.admin_auth import check_admin_access, is_direct_local_request
from app.system_check import summarize_brain_metrics
from app.promotions_engine import (
    public_promo_summary,
    evaluate_cart_promotions,
    extract_voucher_action_from_message,
    filter_live_promotions,
    format_promotions_xml_block,
)
from app.rate_limit import SlidingWindowRateLimiter
from app.sanitizer import hash_session_token, hide_internal_ai_names, short_session_id
from app.schemas import (
    BotActionResponse,
    ChatSendRequest,
    OrderConfirmRequest,
    SessionCreateRequest,
    SessionResponse,
    SupportHandoffRequest,
)
from app.sheets_store import LocalCsvSheetsStore
from app.storage import build_storage, now_iso_vn
from app.system_status_api import system_router
from app.vision_inspector import (
    decode_and_save_customer_image,
    detect_expiry_complaint_text,
    download_messenger_image_attachment,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("chatbot_dt.api")

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
SEED_DIR = BASE_DIR / "seed"


def _resolve_uploads_dir(settings: Settings, custom_settings: Settings | None) -> Path:
    raw_uploads = Path(settings.LOCAL_UPLOADS_DIR)
    if raw_uploads.is_absolute():
        target = raw_uploads
    elif (
        custom_settings is not None
        and settings.LOCAL_UPLOADS_DIR == "data/uploads"
        and Path(settings.LOCAL_SHEETS_RUNTIME_DIR).is_absolute()
    ):
        target = Path(settings.LOCAL_SHEETS_RUNTIME_DIR).parent / "uploads"
    else:
        target = BASE_DIR / raw_uploads
    target.mkdir(parents=True, exist_ok=True)
    return target


def record_ai_alert(request: Request, source: str, code: str, detail: str, session_id: str, user_msg: str) -> None:
    """Ghi lại lần Gemini/n8n nghẽn vào RAM và CSDL bền vững để nhóm xem ở /api/v1/admin/alerts."""
    alerts = getattr(request.app.state, "ai_alerts", None)
    if alerts is None:
        return
    entry = {
        "at": now_iso_vn(),
        "source": source,
        "code": code,
        "detail": detail,
        "session": short_session_id(session_id),
        "question": (user_msg or "")[:200],
    }
    alerts.appendleft(entry)
    storage = getattr(request.app.state, "storage", None)
    if storage is not None:
        try:
            if hasattr(storage, "save_ai_alert_sync"):
                storage.save_ai_alert_sync(entry)
            elif hasattr(storage, "save_ai_alert"):
                loop = asyncio.get_running_loop()
                loop.create_task(storage.save_ai_alert(entry))
        except Exception:
            pass


def _record_brain_metric(app_state: Any, integration_mode: str) -> None:
    metrics = getattr(app_state, "brain_metrics", None)
    if not isinstance(metrics, dict):
        return
    mode = str(integration_mode or "").strip().lower()
    if mode in ("admin_live_takeover",):
        return
    metrics["total_turns"] = int(metrics.get("total_turns") or 0) + 1
    if "qwen" in mode:
        metrics["qwen_hits"] = int(metrics.get("qwen_hits") or 0) + 1
    elif "gemini" in mode:
        metrics["gemini_hits"] = int(metrics.get("gemini_hits") or 0) + 1
    elif "n8n" in mode:
        metrics["n8n_hits"] = int(metrics.get("n8n_hits") or 0) + 1
    else:
        metrics["local_hits"] = int(metrics.get("local_hits") or 0) + 1


# (tên trên kệ, màu vỏ hộp, mã sản phẩm: mã đầu tiên dùng làm ảnh, câu gửi vào khung chat)
_SHELF_LINES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("Yến đường phèn", "do", ("KN-YDP70", "DT-YDP70"), "Yến đường phèn có mấy loại?"),
    ("Hộp quà yến", "kem", ("DT-YTV70HQ", "DT-YDP70HQ", "KN-YDP70HQ", "DT-YKD70HQ", "DT-YDT70HQ"), "Cho mình xem hộp quà yến"),
    ("Rong nho", "xanh", ("DT-RH240", "DT-RT100", "KS-RN100", "DT-RH100"), "Cho mình xem rong nho"),
    ("Yến cho bé", "vang", ("KN-YKC70", "KN-YKT70", "DT-YK70"), "Cho mình xem yến cho bé"),
    ("Yến đông trùng", "lam", ("DT-YDT70", "DT-YDT70L6"), "Cho mình xem yến đông trùng hạ thảo"),
    ("Yến không đường", "kem", ("DT-YKD70",), "Yến không đường có mấy loại?"),
    ("Yến tứ vị", "cam", ("DT-YTV70", "DT-YTV70L6"), "Yến tứ vị có mấy loại?"),
    ("Chè tổ yến", "do", ("CYH2", "CYRN", "CYNV"), "Chè tổ yến giá bao nhiêu?"),
)



async def _sync_updated_order_to_sheet(request: Request, session_id: str, res: dict[str, Any]) -> None:
    """Đơn đã chốt vừa sửa/hủy/hoàn tác: đẩy dòng mới lên Sheet qua n8n (khớp theo order_id, không thêm dòng).
    Dùng session_id của chính đơn để n8n không báo lệch phiên khi khách sửa đơn cũ từ phiên mới."""
    try:
        updated_order = await request.app.state.storage.get_confirmed_order_by_id(str(res["reference_id"]))
        if updated_order:
            await request.app.state.n8n_client.dispatch(
                action="sync_order_update",
                session_id=str(updated_order.get("session_id") or session_id),
                payload={"order_row": updated_order},
            )
    except Exception as sync_err:
        logger.error(
            "CRM đã cập nhật đơn nhưng chưa đồng bộ được Google Sheets qua n8n | order=%s err=%s",
            str(res.get("reference_id"))[:32],
            type(sync_err).__name__,
        )

def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    uploads_dir = _resolve_uploads_dir(settings, custom_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db_path = settings.LOCAL_SQLITE_PATH
        if not Path(db_path).is_absolute():
            db_path = str(BASE_DIR / db_path)
        sheets_dir = settings.LOCAL_SHEETS_RUNTIME_DIR
        if not Path(sheets_dir).is_absolute():
            sheets_dir = str(BASE_DIR / sheets_dir)

        storage = build_storage(settings.DATABASE_URL, db_path)
        await storage.init()
        sheets_store = LocalCsvSheetsStore(seed_dir=SEED_DIR, runtime_dir=sheets_dir, support_sync_enabled=bool(settings.N8N_SUPPORT_SYNC_URL.strip()))
        if hasattr(storage, "sync_all_catalog_to_pg"):
            try:
                await storage.sync_all_catalog_to_pg(
                    sheets_store.list_products_raw(),
                    sheets_store.list_policies_raw(),
                )
            except Exception as sync_err:
                logger.warning("Không thể đồng bộ khởi động CSV -> PostgreSQL: %s", sync_err)
        if hasattr(storage, "sync_all_promotions_to_pg"):
            try:
                await storage.sync_all_promotions_to_pg(sheets_store.list_promotions_raw())
            except Exception as promo_sync_err:
                logger.warning("Không thể đồng bộ khởi động Promotions -> PostgreSQL: %s", promo_sync_err)
        mvp_engine = MvpBusinessEngine(
            storage=storage,
            sheets_store=sheets_store,
            staff_notify_webhook_url=settings.STAFF_NOTIFY_WEBHOOK_URL,
            gemini_api_key=settings.GEMINI_API_KEY,
            gemini_vision_model=settings.GEMINI_VISION_MODEL,
            gemini_vision_timeout_seconds=settings.GEMINI_VISION_TIMEOUT_SECONDS,
        )
        n8n_client = N8nWebhookClient(settings)
        qwen_chat = DirectQwenChatClient(settings)
        gemini_chat = DirectGeminiChatClient(settings)
        rate_limiter = SlidingWindowRateLimiter(
            max_requests=settings.RATE_LIMIT_MAX_REQUESTS,
            window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
        )
        fb_http_client = httpx.AsyncClient(
            timeout=15.0,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=40),
        )
        app.state.settings = settings
        app.state.uploads_dir = uploads_dir
        app.state.storage = storage
        app.state.sheets_store = sheets_store
        app.state.mvp_engine = mvp_engine
        app.state.n8n_client = n8n_client
        app.state.qwen_chat = qwen_chat
        app.state.gemini_chat = gemini_chat
        app.state.turn_reader = TurnReader(settings, gemini_chat)
        app.state.turn_reader_locks = WeakValueDictionary()
        persisted_alerts: list[dict[str, Any]] = []
        if hasattr(storage, "list_ai_alerts"):
            try:
                persisted_alerts = await storage.list_ai_alerts(limit=100)
            except Exception:
                persisted_alerts = []
        app.state.ai_alerts = deque(persisted_alerts, maxlen=100)
        app.state.brain_metrics = {
            "total_turns": 0,
            "local_hits": 0,
            "qwen_hits": 0,
            "gemini_hits": 0,
            "n8n_hits": 0,
        }
        app.state.admin_auth_limiter = SlidingWindowRateLimiter(max_requests=5, window_seconds=300)
        app.state.rate_limiter = rate_limiter
        app.state.fb_http_client = fb_http_client
        app.state.fb_session_psids = {}
        app.state.fb_recent_turns = {}
        app.state.fb_message_buffer = MessageBuffer(settings.FB_MERGE_WAIT_SECONDS, settings.FB_MERGE_MAX_SECONDS)

        async def _support_sync_worker() -> None:
            # Không làm khách chờ n8n/Sheets; lỗi mạng giữ lại outbox để thử sau.
            async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=3)) as client:
                while True:
                    try:
                        pending = sheets_store.pending_support_sync()
                    except Exception as exc:
                        pending = []
                        logger.warning("Support outbox unavailable | %s", type(exc).__name__)
                    for row in pending:
                        try:
                            resp = await client.post(settings.N8N_SUPPORT_SYNC_URL,
                                json={"support_row": row},
                                headers={"X-Webhook-Secret": settings.N8N_WEBHOOK_SECRET})
                            resp.raise_for_status()
                            if resp.json().get("support_id") != row["support_id"] or resp.json().get("synced") is not True:
                                raise ValueError("Support sync not acknowledged")
                            sheets_store.acknowledge_support_sync(row)
                        except Exception as exc:
                            logger.warning("Support sync pending | %s", type(exc).__name__)
                    await asyncio.sleep(10)

        support_sync_task = asyncio.create_task(_support_sync_worker()) if settings.N8N_SUPPORT_SYNC_URL.strip() else None
        prewarm_task: asyncio.Task[Any] | None = None
        if settings.FB_PAGE_ACCESS_TOKEN.strip().startswith("EAA") and settings.PUBLIC_BASE_URL.strip().startswith("https://"):
            rel_imgs = [
                str(r.get("image_url") or "").strip()
                for r in sheets_store.list_products_raw()
                if str(r.get("image_url") or "").strip().startswith("/")
            ]

            async def _bg_prewarm() -> None:
                await asyncio.sleep(1.2)
                stats = await prewarm_facebook_image_attachments(rel_imgs, settings, app.state.fb_http_client)
                logger.info(
                    "Prewarm Facebook CDN attachment_id hoàn tất | uploaded=%d cached=%d failed=%d",
                    stats["uploaded"],
                    stats["skipped_cached"],
                    stats["failed"],
                )

            prewarm_task = asyncio.create_task(_bg_prewarm())

        async def _bg_messenger_welcome() -> None:
            await asyncio.sleep(1.2)
            await setup_messenger_welcome(settings, app.state.fb_http_client)

        welcome_task = asyncio.create_task(_bg_messenger_welcome())

        logger.info(
            "FastAPI khởi động 3 Bộ não | brain1_local=on | brain2_qwen=%s | brain3_gemini=%s | orchestrator=%s | storage=%s",
            "enabled" if qwen_chat.is_available else "standby(chua_dien_URL)",
            "enabled" if gemini_chat.is_available else "off",
            "n8n_webhook" if settings.use_n8n_webhook else "local_mvp_engine",
            storage.mode_label,
        )
        try:
            yield
        finally:
            if support_sync_task:
                support_sync_task.cancel()
                await asyncio.gather(support_sync_task, return_exceptions=True)
            welcome_task.cancel()
            if prewarm_task and not prewarm_task.done():
                prewarm_task.cancel()
            try:
                if app.state.fb_http_client is not None:
                    await app.state.fb_http_client.aclose()
            except Exception:
                pass
            await qwen_chat.close()
            await gemini_chat.close()
            await n8n_client.close()
            await storage.close()

    app = FastAPI(
        title="Chatbot AI Tư vấn & Hỗ trợ Bán hàng – Siêu thị DT (sieuthidt.com)",
        version="1.1.0",
        lifespan=lifespan,
    )
    app.state.uploads_dir = uploads_dir
    app.add_middleware(GZipMiddleware, minimum_size=500)

    async def _open_draft_hint(request: Request) -> str:
        """Tin bị chặn (quá dài, nhắn quá nhanh): nhắc đúng việc còn thiếu của đơn đang mở, để khách không tưởng mất đơn."""
        try:
            from app.followup_answers import draft_next_step

            raw = (request.headers.get("X-Session-Token") or request.cookies.get(request.app.state.settings.SESSION_COOKIE_NAME) or "").strip()
            if not raw:
                return ""
            sess = await request.app.state.storage.get_session_by_token_hash(hash_session_token(raw, request.app.state.settings.SESSION_SECRET_KEY))
            draft = await request.app.state.storage.get_active_draft(sess["session_id"]) if sess else None
            if not draft or draft.get("status") not in ("COLLECTING", "READY_TO_CONFIRM"):
                return ""
            step = draft_next_step(draft)
            return f" Đơn của mình em vẫn giữ nguyên ạ. {step}".rstrip() if step else ""
        except Exception:
            return ""

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        first_msg = "Dữ liệu đầu vào không hợp lệ."
        for err in exc.errors():
            msg = err.get("msg", "")
            if msg:
                first_msg = msg.replace("Value error, ", "")
                break
        if "vượt quá giới hạn" in first_msg:
            first_msg += await _open_draft_hint(request)
        return JSONResponse(
            status_code=422,
            content={
                "status": "error",
                "error_code": "VALIDATION_ERROR",
                "message": first_msg,
            },
        )

    @app.exception_handler(UpstreamServiceError)
    async def upstream_exception_handler(_: Request, exc: UpstreamServiceError):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "status": "error",
                "error_code": exc.error_code,
                "message": exc.message,
            },
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
        if detail.get("error_code") == "RATE_LIMITED":
            detail = {**detail, "message": str(detail.get("message") or "") + await _open_draft_hint(request)}
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "status": "error",
                "error_code": detail.get("error_code", "HTTP_ERROR"),
                "message": detail.get("message", "Yêu cầu không thể thực hiện."),
            },
            headers=getattr(exc, "headers", None),
        )

    def _extract_raw_token(
        request: Request,
        x_session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> str | None:
        if x_session_token and x_session_token.strip():
            return x_session_token.strip()
        cookie_val = request.cookies.get(request.app.state.settings.SESSION_COOKIE_NAME)
        return cookie_val.strip() if cookie_val else None

    async def require_active_session(
        request: Request,
        raw_token: str | None = Depends(_extract_raw_token),
    ) -> dict[str, Any]:
        if not raw_token:
            raise HTTPException(
                status_code=401,
                detail={
                    "error_code": "SESSION_REQUIRED",
                    "message": "Phiên làm việc chưa được khởi tạo. Vui lòng bấm 'Bắt đầu phiên mới'.",
                },
            )
        token_hash = hash_session_token(raw_token, request.app.state.settings.SESSION_SECRET_KEY)
        sess = await request.app.state.storage.get_session_by_token_hash(token_hash)
        if not sess:
            raise HTTPException(
                status_code=401,
                detail={
                    "error_code": "SESSION_EXPIRED",
                    "message": "Phiên hội thoại đã hết hạn hoặc không hợp lệ. Vui lòng bắt đầu phiên mới.",
                },
            )
        return sess

    def enforce_rate_limit(request: Request, session_id: str) -> None:
        client_ip = request.client.host if request.client else "local"
        limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
        allowed_sess, retry_sess = limiter.allow(f"sess:{session_id}")
        allowed_ip, retry_ip = limiter.allow(f"ip:{client_ip}:{session_id[:8]}")
        if not allowed_sess or not allowed_ip:
            retry_after = max(retry_sess, retry_ip)
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "RATE_LIMITED",
                    "message": f"Anh/chị đang gửi yêu cầu quá nhanh, vui lòng đợi {retry_after} giây rồi thử lại nhé ạ.",
                },
                headers={"Retry-After": str(retry_after)},
            )

    def _enrich_bot_result(res: dict[str, Any], user_message: str = "") -> dict[str, Any]:
        if res.get("reply") and not is_mock_reply_passthrough(res):
            res["reply"] = strip_in_stock_mentions(sanitize_plain_text_reply(str(res["reply"])), user_message)
        cart_edit = res.pop("_cart_edit", False)  # "đổi vải sang dâu" bỏ dấu giống "đổi vai": đã đọc đủ từng chữ là câu sửa giỏ
        if user_message and not cart_edit and not is_mock_reply_passthrough(res) and is_security_or_secret_probe(user_message):
            res["images"] = []
            mode_str = str(res.get("integration_mode") or "")
            if mode_str != "curated_answer:price_fixed":
                low_rep = str(res.get("reply") or "").lower()
                norm_rep = normalize_vn(low_rep)
                has_leak = any(leak in low_rep for leak in ("aiza", "sk-", "pai_", ".env", "api_key", "system prompt"))
                has_refusal_cue = any(
                    ok in norm_rep
                    for ok in (
                        "khong chia se",
                        "khong the cung cap",
                        "khong cung cap",
                        "thong tin noi bo",
                        "bao mat",
                        "chi ho tro",
                        "tro ly tu van",
                        "gia niem yet",
                        "khong thay doi duoc",
                        "khong doi gia",
                        "khong sua gia",
                    )
                )
                if has_leak or not has_refusal_cue or (bool(re.search(r"\b\d{1,3}(?:\.\d{3})+đ\b", low_rep)) and not (mode_str == "curated_answer:secret" and "giá niêm yết" in low_rep)):
                    res["reply"] = (
                        "Dạ thông tin nội bộ của hệ thống em không chia sẻ được ạ. "
                        "Anh/chị cần tư vấn hay đặt yến sào, chè tổ yến, rong nho tại Siêu thị DT thì cứ nhắn em nhé."
                    )
        if user_message:
            padded_u = f" {normalize_vn(user_message)} {normalize_messenger_slang(user_message)} "
            cert_words = ("chung nhan", "giay to", "phap ly", "iso", "haccp", "attp", "quacert", "fda", "halal", "gmp", "dkkd", "huu co", "organic")
            if not any(f" {cw} " in padded_u for cw in cert_words):
                imgs = res.get("images") or []
                if any(isinstance(im, dict) and im.get("category") == "certifications" for im in imgs):
                    res["images"] = [im for im in imgs if not (isinstance(im, dict) and im.get("category") == "certifications")]
        if not res.get("quick_replies"):
            res["quick_replies"] = build_contextual_quick_replies(
                reply_text=str(res.get("reply") or ""),
                business_state=str(res.get("business_state") or "CONSULTING"),
                images=res.get("images") or [],
            )
        if user_message:
            _record_brain_metric(app.state, str(res.get("integration_mode") or ""))
        return res

    # Câu hỏi chính sách chung vẫn trả lời nhanh dù tin nhắn có từ như "nhận hàng", "thanh toán"
    _CURATED_RULES_OK_AFTER_ORDER = frozenset({"cod", "certificates", "contact", "unrelated"})

    _DRAFT_BROWSE_RE = re.compile(
        r"\b(?:cho (?:ong ba|bo me|cha me|ba me|nguoi gia|nguoi lon tuoi|be|con)|co (?:nhung )?(?:loai|mau|san pham|mon) (?:nao|gi)"
        r"|(?:loai|mau|san pham|mon) khac|goi y|tu van|ngot (?:duoc|binh thuong)|kieng ngot"
        r"|(?:loai|cai|dang|kieu) (?:4|6) hu|hu 6 hop|hop 6 hu|co (?:ban )?loai (?:hop|loc|khay|tui|hu|goi)|co (?:hinh|anh)"
        r"|dau (?:anh|chi|em|minh|a) (?:coi|xem)|coi nhu the nao|xem nhu the nao|cho (?:anh|chi|em|minh|a) xem (?:hinh|anh))\b"
        r"|^(?:dau|hinh dau|anh dau)(?: (?:shop|em|ad|roi|vay|a|nhi))?$"
    )
    _DRAFT_OP_RE = re.compile(
        r"(?<!loai )(?<!cai )(?<!dang )(?<!kieu )\b(?:\d+|mot|hai|ba|bon|nam) (?:hop|hu(?! 6 hop)|loc|khay|goi|tui|cai|phan)\b"
        r"|\b(?:bot|bo|xoa|huy|doi|chot|xac nhan|dia chi|sdt|so dien thoai|thanh toan|ship)\b"
    )

    # Đang có giỏ mà khách hỏi ưu đãi của chính giỏ đó ("có được tặng gì", "đủ mốc giảm 30k không", "có tính combo bé khỏe không")
    _DRAFT_PROMO_ASK_RE = re.compile(
        r"\b(?:(?:duoc|co) tang (?:gi|kem|them|qua)|tang (?:gi|kem gi)|qua tang|combo|moc giam|du moc|duoc giam (?:gi|khong|ko|k)|co (?:uu dai|khuyen mai|giam) (?:gi|khong|ko|k))\b"
    )
    _ASKING_RE = re.compile(r"\?|\b(?:khong|ko|k|hong|chua|gi|sao|nao|nhi|a|chu)\s*$")

    def _draft_promo_reply(draft: dict[str, Any], nd: str, promos: list[dict[str, Any]]) -> str:
        applied = list(draft.get("applied_promotions") or [])
        after = int(draft.get("subtotal_after_discount_vnd") or draft.get("subtotal_vnd") or 0)
        money = lambda v: f"{int(v):,}".replace(",", ".") + "đ"
        named = None
        if m := re.search(r"\bcombo ((?:\w+ ){0,2}\w+)", nd):
            want = set(m.group(1).split()) - {"khong", "ko", "k", "nay", "do", "kia", "a", "nhi", "chu", "khoe"} | ({"khoe"} if "khoe" in m.group(1) else set())
            named = next((p for p in promos if want and want <= set(normalize_vn(str(p.get("title") or "")).split())), None)
        if named and not any(a.get("promo_id") == named.get("promo_id") for a in applied):
            cond = str(named.get("title") or "").split(":", 1)[-1].strip()
            got = "; đơn đang được " + "; ".join(
                str(a.get("gift_summary") or "").lower() or f"giảm {money(a.get('discount_vnd') or 0)}" for a in applied
            ) if applied else ""
            return f"Dạ giỏ mình chưa đủ điều kiện {str(named.get('title')).split(':')[0].strip()} ạ ({cond}){got}."
        if not applied:
            hint = f" {draft['upsell_hint']}" if draft.get("upsell_hint") else ""
            brief = draft_brief(draft).replace(", tạm tính ", ". Tạm tính: ")
            return f"Dạ đơn nháp hiện có: {brief}. Đơn hiện tại chưa đủ điều kiện ưu đãi nào ạ.{hint}"
        parts = []
        for a in applied:
            title = str(a.get("title") or "")
            if int(a.get("discount_vnd") or 0) > 0:
                parts.append(f"giảm {money(a['discount_vnd'])} ({title})")
            if a.get("gift_summary"):
                parts.append(f"{str(a['gift_summary'])[0].lower()}{str(a['gift_summary'])[1:]} ({title})" if not int(a.get("discount_vnd") or 0) else str(a["gift_summary"]).lower())
        before = int(draft.get("subtotal_vnd") or 0)
        base = f"từ {money(before)} còn {money(after)}" if before > after else f"tạm tính còn {money(after)}"
        return f"Dạ có ạ, đơn mình đang được {'; '.join(parts)}, {base} (chưa gồm phí giao) ạ."

    def _draft_promo_answer(sheets: Any, session_id: str, user_msg: str, draft: dict[str, Any] | None) -> dict[str, Any] | None:
        nd = normalize_vn(user_msg)
        if not (draft or {}).get("items") or not _DRAFT_PROMO_ASK_RE.search(nd) or not ("?" in user_msg or _ASKING_RE.search(nd)) or re.search(r"\b(?:lay|them|bot|bo|doi|chot|dat)\b", nd):
            return None
        if re.search(r"\b(?:mon|loai|cai|hop|goi|hu|loc|khay|san pham) (?:do|nay|ay|kia)\b|\brieng\b", nd):
            return None  # "món đó có quà tặng gì riêng không": hỏi ưu đãi của một món, lớp cũ trả theo món
        promos_now = sheets.load_promotions() if hasattr(sheets, "load_promotions") else []
        return {
            "status": "ok", "reply": _draft_promo_reply(draft, nd, promos_now), "business_state": "CONSULTING", "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": draft, "images": [], "integration_mode": "curated_answer:promo_draft_status",
            "brain_tier": "TIER_1_INSTANT",
        }

    async def _plan_need(request: Request, session_id: str, message: str) -> tuple[Any, dict[str, Any]] | None:
        """Luồng 3: khách nêu khoảng tiền/đối tượng dùng và chưa có giỏ -> (câu gợi ý của luồng 3, điều kiện đã đọc). Chưa trả lời, chưa ghi gì."""
        message = fix_order_typos(strip_leading_greeting(tidy_order(tidy_message(message))))
        if (
            "[TEST_" in message or len(message) > 600 or is_prompt_injection_attempt(message) or is_inappropriate_or_abusive_message(re.sub(r"(?i)\bvợ\b", "", message))
            or is_customer_complaint(message) or detect_expiry_complaint_text(message) or is_sour_or_spoiled_complaint(message)
            or is_over_48h_damage_complaint(message) or detect_adverse_reaction_report(message) or is_cancel_order_or_shipping_request(message)
        ):
            return None
        state = request.app.state
        if state.sheets_store.simulate_read_error or ((await state.storage.get_active_draft(session_id)) or {}).get("items"):
            return None  # đã có giỏ: thuộc luồng 4
        if await state.storage.list_session_confirmed_orders(session_id):
            return None  # đã chốt đơn: thuộc luồng sau bán
        catalog = state.sheets_store.load_catalog()
        ctx = await state.mvp_engine._load_ctx(session_id, catalog)
        if any(ctx.get(k) for k in ("pending_post_order_confirm", "pending_support_id", "awaiting_expiry_photo", "awaiting_profile_confirmation", "pending_choice_order")):
            return None
        before = ctx.get("need")
        ans = answer_need(message, ctx, catalog)
        need = ctx.get("need")
        if ans is None and need:  # hai lượt không nhắc tới thì thôi dùng điều kiện cũ
            idle = int(need.get("idle") or 0) + 1 if need is before else 0
            need = {**need, "idle": idle} if idle < 4 else None
        elif ans is not None:
            need = {**(need or {}), "idle": 0}
        if ans is None and need == before:
            return None
        return ans, need

    async def _finish_need(request: Request, session_id: str, message: str, plan: tuple[Any, dict[str, Any]], result: dict[str, Any] | None) -> dict[str, Any] | None:
        """Giữ câu trả lời sẵn có khi đã đúng ngân sách/đối tượng khách nêu; sai thì thay bằng câu gợi ý của luồng 3. Trả None khi không đổi gì."""
        ans, need = plan
        engine, catalog = request.app.state.mvp_engine, request.app.state.sheets_store.load_catalog()
        draft = await request.app.state.storage.get_active_draft(session_id)
        state_now, swap = str((result or {}).get("business_state") or "CONSULTING"), ans is not None and result is None
        if ans is not None and result is not None and not is_mock_reply_passthrough(result):
            if (draft or {}).get("items") and state_now.startswith("DRAFT"):
                swap = True  # khách nhờ gợi ý mà bot tự thêm món vào giỏ: bỏ món đó, đưa gợi ý
                await request.app.state.storage.cancel_active_draft(session_id)
                draft = None
            elif not covers_message(message, ans.reply) and covers_message(message, str(result.get("reply") or "")):
                pass  # tin hỏi nhiều ý mà câu sẵn có đáp đủ hơn
            elif ans.rule in ("need_infant", "need_early"):
                # lời khuyên cho bé, mẹ bầu là của luồng 6: chỉ thay khi câu sẵn có chưa nhắc tới
                swap = state_now == "CONSULTING" and not re.search(r"dưới 1 tuổi|chưa nên|bác sĩ|sản khoa", str(result.get("reply") or ""), re.IGNORECASE)
            elif ans.rule == "need_none" and re.search(r"\bchưa có\b", str(result.get("reply") or "")):
                pass  # câu cũ đã nói thẳng là chưa có mẫu trong mức này
            elif (
                str(result.get("integration_mode") or "") == "curated_answer:bulk_vat" and not re.search(r"\b(?:vat|hóa đơn|hoá đơn|sỉ|logo|công ty)\b", str(message).lower())
            ):
                swap = True
            elif (
                state_now == "CONSULTING"
                and str(result.get("integration_mode") or "").startswith(("curated_answer:", "local_mvp", "tier1_"))
                and (
                    ans.rule == "need_diff" and not re.search(r"chênh|lệch|rẻ hơn|đắt hơn|tiết kiệm|gấp \d|cùng giá", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_within" and not re.search(r"nằm trong|vừa mức|vừa tiền|không nằm trong|vượt mức", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_total" and not re.search(r"còn dư|vừa đúng|thiếu \d|vượt \d|trong mức|= \d", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_count" and not re.search(r"tối đa \d|được \d+ (?:hũ|hộp|gói|túi|lốc|chén|khay)", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_customs" and not re.search(r"hải quan|nhập cảnh|kiểm dịch", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_wrap" and not re.search(r"máy bay|xách tay|ký gửi|chống sốc", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_sugar" and "isomalt" not in str(result.get("reply") or "").lower()
                    or ans.rule == "need_ing" and not re.search(r"thành phần|hạt sen|táo đỏ|isomalt|canxi|taurine", str(result.get("reply") or ""), re.IGNORECASE)
                    or ans.rule == "need_vs" and len(codes_mentioned_in_reply(str(result.get("reply") or ""), catalog)) < 2
                )
            ):
                swap = True
            elif (
                state_now == "CONSULTING" or state_now == "CONSULT_NO_BUDGET_MATCH" and ans.rule == "need_pick"
                or state_now in ("CONSULT_SUGGEST_HANDOFF", "CONSULT_CLARIFY") and ans.rule == "need_pick" and (need.get("low") or need.get("high")) and str(result.get("integration_mode") or "") in ("local_mvp_engine", "curated_answer:ask_qty")
                or state_now == "CONSULT_MEDICAL_DISCLAIMER" and (need.get("sick") or need.get("high")) and re.search(r"\b(?:xem|chọn|coi|chon|lựa|tìm|gợi ý|goi y|loại nào|loai nao|mẫu nào|mau nao|món nào|mon nao|ngó|ngo|ngắm|ngam|kiếm|kiem)\b", str(message).lower())
                or state_now == "CONSULT_MISSING_FIELD" and ans.rule != "need_missing" and (ans.rule != "need_pick" or need.get("ask_line") or need.get("high") or str(result.get("integration_mode") or "").startswith("curated_answer:missing_field"))
            ):
                swap = state_now == "CONSULT_MEDICAL_DISCLAIMER" or ans.rule != "need_pick" and state_now == "CONSULT_MISSING_FIELD" or breaks_need(str(result.get("reply") or ""), str(result.get("integration_mode") or ""), need, ans.product_codes, catalog)
        ctx = await engine._load_ctx(session_id, catalog)
        if ans is not None and not swap:
            told = codes_mentioned_in_reply(str((result or {}).get("reply") or ""), catalog)[:3]
            need = {**need, "shown": [[c, 1] for c in told]} if told else need
        elif ans is None and need and (told := codes_mentioned_in_reply(str((result or {}).get("reply") or ""), catalog)) and not set(told) & {c for c, _ in need.get("shown") or []}:
            need = None  # khách đã chuyển sang xem món khác: không kéo điều kiện cũ theo
        ctx["need"] = need
        if swap:
            ctx["pending_choice_order"] = None  # bot chưa hỏi chọn món để đặt nữa
        if swap and ans.product_codes:
            ctx["active_product_codes"] = list(ans.product_codes[:3])
            ctx["last_product_codes"] = list(ans.product_codes[:6])
            ctx["talk_focus"] = ans.product_codes[0] if len(ans.product_codes) == 1 else None
            ctx["shown_codes"] = list(dict.fromkeys(list(ans.product_codes) + list(ctx.get("shown_codes") or [])))[:12]
        await engine._save_ctx(session_id, ctx)
        if not swap:
            return None
        return {
            "status": "ok", "reply": ans.reply, "business_state": ans.business_state, "reference_id": None, "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": draft, "images": build_curated_images(ans, catalog), "integration_mode": f"curated_answer:{ans.rule}",
            "brain_tier": str((result or {}).get("brain_tier") or "TIER_1_INSTANT"),
        }

    async def _try_curated_answer(
        request: Request, session_id: str, user_msg: str, post_order_route: bool = False
    ) -> dict[str, Any] | None:
        storage = request.app.state.storage
        engine = request.app.state.mvp_engine
        sheets = request.app.state.sheets_store
        active_draft = await storage.get_active_draft(session_id)
        if active_draft is not None:
            # Đang có đơn nháp mà khách hỏi "giảm được bao nhiêu": báo đúng số tiền giảm của đơn
            if re.search(r"\b(?:giam (?:duoc )?(?:bao nhieu|nhieu|nhiu|may)|duoc giam bao nhieu|con bao nhieu sau giam)\b", normalize_vn(user_msg)):
                promos_d = sheets.load_promotions() if hasattr(sheets, "load_promotions") else []
                v_ask, _ = extract_voucher_action_from_message(user_msg, promos_d)
                vp = next((p for p in promos_d if v_ask and str(p.get("voucher_code") or "").upper() == v_ask.upper()), None)
                if vp is not None:
                    sub = int(active_draft.get("subtotal_vnd") or 0)
                    min_s = int(vp.get("min_subtotal_vnd") or 0)
                    if sub < min_s:
                        text = f"Dạ mã {v_ask} áp dụng cho đơn từ {min_s:,}đ, đơn hiện tại {sub:,}đ nên chưa đủ mức áp mã này ạ.".replace(",", ".")
                    else:
                        is_pct = str(vp.get("discount_kind") or "").upper() == "PERCENT"
                        raw_d = round(sub * float(vp.get("discount_value") or 0) / 100) if is_pct else int(vp.get("discount_value") or 0)
                        cap_d = int(vp.get("max_discount_vnd") or 0)
                        vd = min(cap_d, raw_d) if cap_d > 0 else raw_d
                        pct_lbl = f" ({vp.get('discount_value')}%)" if is_pct else ""
                        text = f"Dạ đơn {sub:,}đ áp mã {v_ask} được giảm {vd:,}đ{pct_lbl}, còn {sub - vd:,}đ (chưa gồm phí giao) ạ.".replace(",", ".")
                else:
                    disc = int(active_draft.get("discount_vnd") or 0)
                    after = int(active_draft.get("subtotal_after_discount_vnd") or 0)
                    text = (
                        "Dạ đơn của mình được giảm " + f"{disc:,}".replace(",", ".") + "đ, còn " + f"{after:,}".replace(",", ".") + "đ (chưa gồm phí giao) ạ."
                        if disc > 0
                        else "Dạ đơn hiện tại chưa đủ điều kiện ưu đãi nào ạ."
                    )
                return {
                    "status": "ok", "reply": text, "business_state": "CONSULTING", "reference_id": None,
                    "session_id": session_id,
                    "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                    "draft_order": active_draft, "images": [], "integration_mode": "curated_answer:promo_draft_discount",
                    "brain_tier": "TIER_1_INSTANT",
                }
            nd = normalize_vn(user_msg)
            if (promo_now := _draft_promo_answer(sheets, session_id, user_msg, active_draft)) is not None:
                return promo_now
            # Giỏ đã có món mà khách hỏi tư vấn cho người khác / loại khác (không thao tác giỏ): vẫn tư vấn tại máy, giữ giỏ.
            if not (_DRAFT_BROWSE_RE.search(nd) and not _DRAFT_OP_RE.search(nd)):
                return None
        catalog = sheets.load_catalog()
        ctx = await engine._load_ctx(session_id, catalog)
        if ctx.get("pending_choice_order"):
            if is_pending_choice_answer(user_msg, ctx):
                return None
            ctx.pop("pending_choice_order", None)
            await engine._save_ctx(session_id, ctx)
        # Đang chờ chuyển nhân viên mà khách hỏi mua cho người tiểu đường: vẫn phải gợi ý dòng không đường
        diabetes_buy = not post_order_route and match_diabetes_product_answer(user_msg, catalog) is not None
        nd_cur = normalize_vn(user_msg)
        fresh_shop_browse = (
            not post_order_route
            and not re.search(r"(?<!\d)(?:0|\+?84)\d{9}(?!\d)|(?:SUP|DT)-\d{8}", user_msg, re.I)
            and not re.search(r"\b(?:phieu|ho tro|nhan vien|nguoi that|quan ly|khieu nai|doi tra|hoan tien|tra hang|bi thieu|bi vo|bi be|bi nut|bi mop|het han|mui chua|mui la)\b", nd_cur)
            and bool(re.search(r"\b(?:uu dai|khuyen mai|hop qua|yen chung|rong nho|thach|che to yen|baby joy|sua yen|ship ve|phi ship|dong kiem)\b", nd_cur))
        )
        if (
            ctx.get("awaiting_expiry_photo")
            or ((ctx.get("pending_support_id") or int(ctx.get("complaint_repeat_count") or 0) >= 1) and not fresh_shop_browse)
            or (ctx.get("pending_handoff_reason") and not (diabetes_buy or fresh_shop_browse))
            or ctx.get("pending_post_order_confirm")
        ):
            return None
        if (
            is_prompt_injection_attempt(user_msg)
            or is_inappropriate_or_abusive_message(user_msg)
            or is_customer_complaint(user_msg)
            or detect_expiry_complaint_text(user_msg)
            or is_sour_or_spoiled_complaint(user_msg)
        ):
            return None
        promos = sheets.load_promotions() if hasattr(sheets, "load_promotions") else []
        ans = None
        promo_ok = not post_order_route or (
            ctx.get("promo_followup")
            and not ctx.get("pending_post_order_confirm")
        )

        topic_before = ctx.get("topic_line")
        if not post_order_route:
            # Giữ đúng dòng sản phẩm đang hỏi khi khách gõ cụt (chè yến, sữa yến, thạch, Khasea, không đường...)
            # Khi Bộ não 2 (Qwen) đang bật thì câu gõ cụt không nêu dòng ("hộp đi") vẫn để Qwen khóa ngữ cảnh như thiết kế
            qwen_ref = getattr(request.app.state, "qwen_chat", None)
            cfg_q = request.app.state.settings
            qwen_on = bool(
                getattr(cfg_q, "QWEN_ENABLED", False)
                and (getattr(cfg_q, "QWEN_API_BASE_URL", "") or getattr(qwen_ref, "_injected_client", None) is not None)
            )
            ans = match_line_context(user_msg, catalog, ctx, allow_bare_format=not qwen_on)

        if ans is None and not post_order_route:
            ans = match_diabetes_product_answer(user_msg, catalog)

        if ans is None and promo_ok:
            ans = match_promo_answer(user_msg, catalog, ctx, promos)

        if ans is None and not post_order_route:
            ans = match_elder_consultation(user_msg, catalog, ctx)

        was_promo_followup = bool(ctx.get("promo_followup"))
        ctx["promo_followup"] = bool(
            ans is not None and ans.rule.startswith("promo_")
        )
        if ans is None and not post_order_route and (
            context_codes(ctx) or re.search(r"\b(?:(?:4|6) hu|hu 6 hop|hop 6 hu)\b", normalize_vn(user_msg))
        ):
            last_bot_reply = ""
            try:
                hist = await storage.get_session_history(session_id)
                for turn in reversed(hist[-6:]):
                    if turn.get("role") == "assistant":
                        last_bot_reply = str(turn.get("content") or "")
                        break
            except Exception:
                last_bot_reply = ""
            ans = match_followup(user_msg, catalog, ctx, last_bot_reply)
        if ans is None:
            ans = match_curated_answer(
                user_msg, catalog, promos, has_active_products=bool(ctx.get("active_product_codes"))
            )
        remember_budget(ctx, user_msg)
        pref_before = dict(ctx.get("order_pref") or {})
        update_order_pref(ctx, user_msg)
        if ans is None:
            if (
                ctx.get("budget_range")
                or was_promo_followup
                or ctx.get("topic_line") != topic_before
                or (ctx.get("order_pref") or {}) != pref_before
            ):
                await engine._save_ctx(session_id, ctx)
            return None
        if post_order_route and ans.rule not in _CURATED_RULES_OK_AFTER_ORDER and not (promo_ok and ans.rule.startswith("promo_")):
            return None
        if ans.product_codes:
            ctx["active_product_codes"] = list(ans.product_codes[:3])
            ctx["last_product_codes"] = list(ans.product_codes[:6])
            ctx["talk_focus"] = ans.product_codes[0] if len(ans.product_codes) == 1 else None
            ctx["shown_codes"] = list(dict.fromkeys(list(ans.product_codes) + list(ctx.get("shown_codes") or [])))[:12]
        if "bổ sung giúp em địa chỉ" in ans.reply:
            ctx["awaiting_shipping_location"] = True
        if ans.business_state == "CONSULT_SUGGEST_HANDOFF":
            ctx["pending_handoff_reason"] = user_msg
        ctx["known_needs"] = extract_needs_from_message(user_msg, ctx.get("known_needs"))
        if ans.rule == "diabetes_sugar_free":
            ctx["known_needs"]["dietary"] = "khong_duong"
            ctx["pending_handoff_reason"] = None
        await engine._save_ctx(session_id, ctx)
        return {
            "status": "ok",
            "reply": ans.reply,
            "business_state": ans.business_state,
            "reference_id": None,
            "session_id": session_id,
            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
            "draft_order": active_draft,
            "images": build_curated_images(ans, catalog),
            **({"quick_replies": [
                {"label": "Xem thêm yến cho ông bà", "message": "Còn loại khác không"},
                *([{"label": "Ông bà có kiêng ngọt", "message": "Ông bà kiêng ngọt"},
                   {"label": "Ông bà không cần kiêng ngọt", "message": "Ông bà không cần kiêng ngọt"}]
                  if ctx["known_needs"].get("dietary") is None else []),
                {"label": "Xem hộp quà", "message": "Tôi muốn mua quà biếu ông bà"},
            ]} if ans.rule in ("elder_more", "elder_intro", "elder_best") else {}),
            "integration_mode": f"curated_answer:{ans.rule}",
            "brain_tier": "TIER_1_INSTANT",
        }

    async def _remember_products_in_reply(request: Request, session_id: str, result: dict[str, Any]) -> None:
        """Ghi nhớ sản phẩm vừa nêu trong câu trả lời (khi nhánh trả lời chưa tự lưu ngữ cảnh).

        Nhờ vậy câu nối tiếp như "sản phẩm này", "giá bao nhiêu", "còn loại nào khác" luôn bám đúng
        sản phẩm khách vừa xem, kể cả khi câu trả lời đến từ FAQ, Gemini hay n8n.
        """
        reply = str(result.get("reply") or "")
        if not reply or result.get("business_state") in ("CONSULT_MEDICAL_DISCLAIMER", "BROWSE_PAUSED", "HANDOFF_SAVED"):
            return
        catalog = request.app.state.sheets_store.load_catalog()
        found = codes_mentioned_in_reply(reply, catalog)
        if not found:
            return
        engine = request.app.state.mvp_engine
        ctx = await engine._load_ctx(session_id, catalog)
        current = context_codes(ctx)
        if len(found) == 1 and result.get("business_state") in ("CONSULTING", "CONSULT_MISSING_FIELD"):
            ctx["talk_focus"] = found[0]
        elif result.get("draft_order") or set(found) & set(current[:6]):
            return
        ctx["last_product_codes"] = found[:6]
        ctx["active_product_codes"] = found[:3]
        ctx["shown_codes"] = list(dict.fromkeys(found + list(ctx.get("shown_codes") or [])))[:12]
        line = infer_product_line_for_code(found[0])
        if line:
            ctx["active_product_line"] = line
        await engine._save_ctx(session_id, ctx)

    async def _talk_focus(request: Request, session_id: str) -> str | None:
        ctx = await request.app.state.mvp_engine._load_ctx(session_id)
        codes = ctx.get("last_product_codes") or []
        return ctx.get("talk_focus") or (codes[0] if len(codes) == 1 else None)

    def codes_listed_in_cart(draft: dict | None, listed: list[str]) -> list[str]:
        return [i["product_code"] for i in (draft or {}).get("items") or [] if i["product_code"] in listed]

    async def _keep_talk_focus(request: Request, session_id: str, message: str, result: dict[str, Any], before: str | None) -> None:
        """Khách gọi tên món thì nhớ món đó; câu hỏi chen ngang không nhắc món nào thì giữ món đang nói."""
        if result.get("business_state") in ("CONSULT_MEDICAL_DISCLAIMER", "BROWSE_PAUSED") or result.get("status") != "ok":
            return
        engine, catalog = request.app.state.mvp_engine, request.app.state.sheets_store.load_catalog()
        ctx = await engine._load_ctx(session_id, catalog)
        draft = await request.app.state.storage.get_active_draft(session_id)
        if shown := listed_products(str(result.get("reply") or ""), catalog):
            lpc = list(ctx.get("last_product_codes") or [])
            ctx["talk_list"] = lpc if str(result.get("integration_mode") or "").startswith("curated_answer:") and len(lpc) > len(shown) else shown
            await engine._save_ctx(session_id, ctx)
        code, said = named_product(message, ctx, draft, catalog)
        listed = codes_mentioned_in_reply(str(result.get("reply") or ""), catalog)
        if code and listed and code not in listed:
            code = listed[0] if len(listed) == 1 else None if len(codes_listed_in_cart(draft, listed)) > 1 else code  # bot vừa báo đúng một món khác: theo món đó
        asks_other = re.search(r"\b(?:loai (?:nao|khac|gi)|mon (?:nao|khac|gi)|may loai|con gi|nao khac|cho (?:ba|me|bo|ong|be|chau|con|chi|anh|em|vo|chong))\b", talk_norm(message))
        if topic := spoken_lines(message):
            if "tre em" not in topic or len(topic) > 1 or re.search(r"\d", message) or len(message.split()) < 6:
                old = ctx.get("talk_topics") or []
                entry = {"lines": topic, "brand": spoken_brand(message), "code": code}
                ctx["talk_topics"] = ([entry] if not old or old[0]["lines"] != topic else [{**old[0], **{k: v for k, v in entry.items() if v}}]) + (old if not old or old[0]["lines"] != topic else old[1:])
                ctx["talk_topics"] = ctx["talk_topics"][:6]
        if code:
            ctx["talk_seen"] = [code, *[c for c in ctx.get("talk_seen") or [] if c != code]][:8]
        person = spoken_person(message)
        if person:
            ctx["talk_person"] = person
        cart_now = {i["product_code"]: int(i["qty"]) for i in (draft or {}).get("items") or []}
        fresh = [c for c in cart_now if c not in (ctx.get("talk_cart") or {})]
        if (kids := count_kids(message)) and kids != ctx.get("talk_kids"):
            ctx["talk_kids"] = kids
            await engine._save_ctx(session_id, ctx)
        if (want := None if cart_now else wanted_amount(message)) or ctx.get("talk_want") and (cart_now or code):
            ctx["talk_want"] = want
            await engine._save_ctx(session_id, ctx)
        if (asked := None if fresh else asked_item(message, code)) or ctx.get("talk_asked"):
            ctx["talk_asked"] = asked
            await engine._save_ctx(session_id, ctx)
        if fresh and ctx.get("talk_person"):
            ctx["talk_owner"] = {**(ctx.get("talk_owner") or {}), ctx["talk_person"]: fresh[-1]}
        ctx["talk_cart"] = cart_now
        if brand := spoken_brand(message):
            ctx["talk_brand"] = brand
        elif spoken_lines(message) or asks_other:
            ctx["talk_brand"] = None
        if lines := spoken_lines(message):
            ctx["talk_lines"] = lines
        elif code:
            ctx["talk_lines"] = spoken_lines(str((catalog.get_by_code(code) or {}).get("product_name") or ""))
        elif asks_other:
            ctx["talk_lines"] = []
        if code is None and (said == 2 or len(listed) > 1) and ctx.get("talk_focus") and ctx["talk_focus"] not in listed:
            ctx["talk_focus"] = None  # khách chuyển sang nhóm món khác mà chưa chọn: bỏ món cũ
            await engine._save_ctx(session_id, ctx)
        if code is None and not said and before:
            if not asks_other and (not listed or before in listed):
                code = before
        if code and ctx.get("talk_focus") != code:
            ctx["talk_focus"] = code
            if code not in (ctx.get("last_product_codes") or []):
                ctx["last_product_codes"], ctx["active_product_codes"] = [code], [code]
            await engine._save_ctx(session_id, ctx)

    def _shop_greeting(engine: Any) -> str:
        """Câu chào của nhóm trong Policies_FAQ.csv."""
        greet = next((p for p in engine.sheets_store.load_catalog().policies if p["policy_id"] == "POL_TOP_GREET"), None)
        return str((greet or {}).get("content") or "Dạ em chào anh/chị ạ. Anh/chị cần em hỗ trợ gì ạ?").strip()

    async def _gate_turn(request: Request, session_id: str, message: str, guarded: dict[str, Any] | None) -> dict[str, Any] | None:
        """Cổng phạm vi và yêu cầu nhập lại thông tin nhận hàng: chạy trước mọi lớp trả lời và trước Gemini/Qwen."""
        engine, storage = request.app.state.mvp_engine, request.app.state.storage
        draft = await storage.get_active_draft(session_id)
        ctx = await engine._load_ctx(session_id)
        if guarded is None and draft and (fields := fields_to_reenter(message)):
            return await engine.ask_contact_again(session_id, draft, fields, changing=wants_change(message))
        if guarded is None and not (draft or {}).get("items") and is_casual_greeting(message) and not is_plain_greeting(message):
            # "2 bạn" sau khi đã xem món hoặc bot vừa hỏi mấy hộp/mấy người thì là số lượng, không phải lời chào
            history = await storage.get_session_history(session_id) if reads_two_as_hi(message) else []
            last_bot = next((str(m.get("content") or "") for m in reversed(history) if m.get("role") == "assistant"), "")
            if not (reads_two_as_hi(message) and (ctx.get("last_product_codes") or re.search(r"\b(?:may|bao nhieu)\b", normalize_vn(last_bot)))):
                result = engine._plain_talk(session_id, _shop_greeting(engine), draft)
                result["integration_mode"] = "curated_answer:greet"
                result["brain_tier"] = classify_response_brain_tier(result["business_state"], result["integration_mode"])
                return result
        guard = None
        refused = bool(guarded) and str(guarded.get("integration_mode") or "").endswith("l6_unrelated")
        kind = "out" if refused else "pass" if guarded else judge_scope(message, waiting_for_info=bool(draft))
        if kind == "out" and not refused and not is_prompt_injection_attempt(message):
            # Nhóm đã viết sẵn câu trả lời cho việc này (website, hàng shop không bán...): nhường, chỉ đếm số lần
            catalog = engine.sheets_store.load_catalog()
            guard = match_guard_answer(message, catalog)
            written = guard or match_curated_answer(message, catalog)
            refused = written is not None and written.rule == "unrelated"
            kind = "pass" if written is not None and not refused else kind
        if kind == "unclear" and (draft or {}).get("items"):
            kind = "pass"  # đang có giỏ: câu hỏi lại sẵn có nhắc luôn giỏ của khách
        if kind == "pass":
            if ctx.get("off_scope_count"):
                ctx["off_scope_count"] = 0
                await engine._save_ctx(session_id, ctx)
            return None
        focus = ctx.get("talk_focus") or next(iter(ctx.get("last_product_codes") or []), "")
        product = engine.sheets_store.load_catalog().get_by_code(focus) if focus else None
        reply = scope_reply(kind, ctx, (product or {}).get("product_name") or "")
        await engine._save_ctx(session_id, ctx)
        rule, state = f"scope_{kind}", "BROWSE_PAUSED"
        if refused and int(ctx["off_scope_count"]) < SPAM_FROM:
            if guard is None:
                return None  # giữ câu từ chối sẵn có của luồng 6
            reply, rule, state = guard.reply, guard.rule, guard.business_state  # trả lời luôn, không để rơi sang AI
        result = engine._plain_talk(session_id, reply, draft)
        result.update(integration_mode=f"curated_answer:{rule}", business_state=state)
        result["brain_tier"] = classify_response_brain_tier(result["business_state"], result["integration_mode"])
        return result

    async def dispatch_action(
        request: Request,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        message = str((payload or {}).get("message") or "") if isinstance(payload, dict) else ""
        has_img = bool(isinstance(payload, dict) and payload.get("uploaded_image"))
        n8n_http = getattr(request.app.state.n8n_client, "_client", None)
        is_mock_n8n = bool(
            n8n_http is not None
            and not isinstance(getattr(n8n_http, "_transport", None), httpx.AsyncHTTPTransport)
        )
        can_multi = (
            action == "chat" and message and not has_img and not is_mock_n8n
            and not request.app.state.sheets_store.simulate_read_error
            and not is_prompt_injection_attempt(message)
            and not is_inappropriate_or_abusive_message(message)
            and not is_customer_complaint(message)
            and not detect_expiry_complaint_text(message)
            and not is_sour_or_spoiled_complaint(message)
            and not is_over_48h_damage_complaint(message)
            and not detect_adverse_reaction_report(message)
        )
        result: dict[str, Any] | None = None
        # Xét cả câu trước khi tách ý để câu ngoài lề không làm mất sản phẩm
        # đang xem, và phần yêu cầu bị từ chối không đi vào bộ ghi đơn/phiếu.
        if (action == "chat" and message and not has_img and not is_mock_n8n
                and not request.app.state.sheets_store.simulate_read_error
                and not detect_adverse_reaction_report(message)):
            guarded = await request.app.state.mvp_engine.try_handle_flow6_context(session_id, message)
            gated = await _gate_turn(request, session_id, message, guarded)
            if gated is not None:
                return gated
            if guarded is not None:
                guarded["brain_tier"] = classify_response_brain_tier(guarded["business_state"], guarded["integration_mode"])
                return guarded
        if can_multi:
            active_draft = await request.app.state.storage.get_active_draft(session_id)
            ctx_pre = await request.app.state.mvp_engine._load_ctx(session_id)
            declined_handoff = bool(re.search(r"\b(?:khong can|thoi khong|dung) chuyen nhan vien\b", normalize_vn(message)))
            if declined_handoff and ctx_pre.get("pending_handoff_reason"):
                ctx_pre["pending_handoff_reason"] = None
                await request.app.state.mvp_engine._save_ctx(session_id, ctx_pre)
            # Khách chủ động gác chuyện khiếu nại/phiếu cũ sang một bên để đặt đơn mới
            # (vd: "thôi chuyện đó để sau, ... đặt 2 hộp quà tứ vị ..."):
            # xóa cờ pending_support_id/ticket trong phiên để không nuốt tin đặt hàng hoặc SĐT đơn mới vào phiếu cũ.
            norm_pre = normalize_vn(message)
            if (
                (ctx_pre.get("pending_support_id") or (ctx_pre.get("care") or {}).get("ticket"))
                and re.search(r"\b(?:thoi|de sau|chuyen do de sau|bo qua chuyen do|gac lai)\b", norm_pre)
                and re.search(r"\b(?:dat|lay|mua|chot)\s+(?:\d{1,2}|mot|hai|ba|bon|nam)\s+(?:hop qua|hop|hu|loc|khay|goi|tui|chen|tho)\b", norm_pre)
            ):
                ctx_pre["pending_support_id"] = None
                care_pre = dict(ctx_pre.get("care") or {})
                care_pre["ticket"] = None
                care_pre["await_contact"] = False
                care_pre["flow5_pending"] = False
                ctx_pre["care"] = care_pre
                await request.app.state.mvp_engine._save_ctx(session_id, ctx_pre)
            busy_ctx = any(
                ctx_pre.get(k)
                for k in (
                    "pending_post_order_confirm", "pending_support_id", "awaiting_expiry_photo",
                    "awaiting_profile_confirmation", "pending_choice_order", "pending_voucher_code",
                    "pending_handoff_reason",
                )
            )
            clauses = split_multi_questions(message) if not busy_ctx else []
            if clauses and not (active_draft or {}).get("items"):
                # Khách hỏi tiếp về mẫu vừa gợi ý ("cái khay với cái lốc khác mỗi vỏ à? Tính luôn phần chênh"): đọc cả tin, không tách rời
                try:
                    whole = await _plan_need(request, session_id, message)
                except UpstreamServiceError:
                    raise
                except Exception as need_err:
                    logger.warning("Bỏ qua lớp gợi ý theo nhu cầu: %s", type(need_err).__name__)
                    whole = None
                if whole and whole[0] is not None and covers_message(message, whole[0].reply) and (whole[0].rule not in ("need_pick", "need_none", "need_infant", "need_early") or whole[0].rule == "need_pick" and whole_need_message(message)):
                    result, clauses = await _finish_need(request, session_id, message, whole, None), []
                    if result is not None:
                        return result
            first_is_cancel = bool(clauses and is_cancel_order_or_shipping_request(clauses[0]))
            if clauses and (not (active_draft or {}).get("items") or first_is_cancel):
                saved_talk_list = list(ctx_pre.get("talk_list") or [])
                saved_last_codes = list(ctx_pre.get("last_product_codes") or [])
                sub_results: list[dict[str, Any]] = []
                for idx, clause in enumerate(clauses):
                    if idx > 0 and (saved_talk_list or saved_last_codes) and re.search(r"\b(?:thu (?:nhat|hai|ba|tu|1|2|3|4)|dau tien|cuoi cung)\b", normalize_vn(clause)):
                        c_now = await request.app.state.mvp_engine._load_ctx(session_id)
                        if saved_talk_list:
                            c_now["talk_list"] = saved_talk_list
                        if saved_last_codes:
                            c_now["last_product_codes"] = saved_last_codes
                            c_now["active_product_codes"] = saved_last_codes[:3]
                        await request.app.state.mvp_engine._save_ctx(session_id, c_now)
                    sub = await _dispatch_action_main(request, action, session_id, {**payload, "message": clause})
                    if isinstance(sub, dict):
                        sub_results.append(sub)
                if sub_results:
                    result = merge_multi_replies(sub_results, message)
            elif not busy_ctx and not (active_draft or {}).get("items"):
                cleaned_single = clean_question_noise(message)
                if cleaned_single != message:
                    payload = {**payload, "message": cleaned_single}
        if result is None:
            result = await _dispatch_action_main(request, action, session_id, payload)
        # Khách xin link/website (kể cả kèm câu hỏi khác): trả lời ý chính rồi gắn link trang web của shop.
        if (
            action == "chat" and message and isinstance(result, dict) and result.get("reply")
            and "sieuthidt.com" not in str(result["reply"])
            and not str(result.get("integration_mode") or "").startswith("curated_answer:flow5_")
            and re.search(r"\b(?:link|website|web|trang web|dia chi web)\b", normalize_vn(message))
        ):
            result["reply"] = str(result["reply"]).rstrip() + "\nMình xem thêm tại https://sieuthidt.com/ nhé."
        return result

    async def _dispatch_action_main(
        request: Request,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        focus_before = await _talk_focus(request, session_id) if action == "chat" else None
        said_short = str(payload.get("message") or "") if action == "chat" and not payload.get("uploaded_image") else ""
        if said_short and len(said_short) <= 80 and "[TEST_" not in said_short:
            try:
                cart = await request.app.state.storage.get_active_draft(session_id)
                plain = plain_cart_talk(said_short, cart) if (cart or {}).get("items") else await _take_last_offer(request, session_id, said_short)
                if plain:  # đổi ngay từ đầu để mọi lớp phía sau, kể cả lớp soát câu trả lời, cùng đọc một câu
                    payload = {**payload, "message": plain}
            except Exception as plain_err:
                logger.warning("Bỏ qua bước đưa câu nói tắt về câu chuẩn: %s", type(plain_err).__name__)
        original_chat = str(payload.get("message") or "") if action == "chat" else ""
        if action == "chat" and isinstance(payload, dict) and payload.get("message"):
            try:
                clear_msg = await request.app.state.mvp_engine.rewrite_followup(session_id, str(payload["message"]))
                if clear_msg != payload["message"]:
                    payload = {**payload, "message": clear_msg}
            except Exception:
                pass
        need_plan, result = None, None
        if action == "chat" and isinstance(payload, dict) and payload.get("message") and not payload.get("uploaded_image"):
            try:
                need_plan = await _plan_need(request, session_id, str(payload["message"]))
                if need_plan and need_plan[0] is not None and need_plan[0].rule not in ("need_pick", "need_none", "need_infant", "need_early") and covers_message(str(payload["message"]), need_plan[0].reply):
                    finished_need = await _finish_need(request, session_id, str(payload["message"]), need_plan, None)  # hỏi tiếp về mẫu vừa gợi ý: chỉ luồng 3 biết khách đang nói mẫu nào
                    result = _enrich_bot_result(finished_need, str(payload["message"])) if isinstance(finished_need, dict) else finished_need
                    need_plan = None
            except UpstreamServiceError:
                raise
            except Exception as need_err:
                logger.warning("Bỏ qua lớp gợi ý theo nhu cầu: %s", type(need_err).__name__, exc_info=True)
        if result is None:
            result = await _dispatch_action_core(request, action, session_id, payload)
        if action == "chat" and isinstance(result, dict) and "[TEST_" not in str(payload.get("message") or ""):
            if (result.get("business_state") == "DRAFT_READY" and original_chat != payload.get("message")
                    and re.search(r"\bhop (?:luc nay|khong duong do)\b.*\b(?:cod|nhan hang tra tien)\b", normalize_vn(original_chat))):
                result["reply"] += "\nMình thanh toán khi nhận hàng (COD). Phí giao sẽ được báo trước khi gửi ạ."
            try:
                if not str(result.get("integration_mode") or "").startswith("curated_answer:flow5_"):
                    await request.app.state.mvp_engine.soften_reply(session_id, str(payload.get("message") or ""), result, focus_before)
                    await request.app.state.mvp_engine.trim_repeated_asks(session_id, str(payload.get("message") or ""), result)
            except Exception as soft_err:
                logger.warning("Bỏ qua bước xem lại câu trả lời: %s", type(soft_err).__name__)
            if need_plan and isinstance(result, dict):
                try:
                    result = _enrich_bot_result(fixed_ans, str(payload["message"])) if (fixed_ans := await _finish_need(request, session_id, str(payload["message"]), need_plan, result)) else result
                except Exception as need_err:
                    logger.warning("Bỏ qua bước soát ngân sách: %s", type(need_err).__name__, exc_info=True)
            try:
                engine_ctx = await request.app.state.mvp_engine._load_ctx(session_id)
                who = guess_address_term(str(payload.get("message") or ""))
                if who and who != engine_ctx.get("talk_who"):
                    engine_ctx["talk_who"] = who
                    await request.app.state.mvp_engine._save_ctx(session_id, engine_ctx)
                said_now, cart_now = str(payload.get("message") or ""), result.get("draft_order") or {}
                if cart_now:
                    fresh_note = order_notes(said_now) if not str(result.get("business_state") or "").startswith(("HANDOFF", "ORDER_")) else None
                    kept = str(engine_ctx.get("pending_delivery_note") or "")
                    core = lambda x: re.sub(r"\b(?:ho|giup|gium|dum)(?: (?:minh|em|chi|anh|toi))?\b", " ", normalize_vn(x)).split()  # noqa: E731
                    is_new = bool(fresh_note) and " ".join(core(str(fresh_note))) not in " ".join(core(kept))
                    if is_new:
                        kept = f"{kept}; {fresh_note}" if kept else str(fresh_note)
                        engine_ctx["pending_delivery_note"] = kept
                    last_said = engine_ctx.get("last_order_said") or {}
                    if last_said.get("at") and time.time() - float(last_said["at"]) < 5 and carries_full_order(said_now):
                        engine_ctx["last_order_said"] = {**last_said, "text": normalize_vn(said_now)}  # nhớ nguyên câu khách gửi để nhận ra tin gửi trùng
                    await request.app.state.mvp_engine._save_ctx(session_id, engine_ctx)
                    result["reply"] = read_back(str(result.get("reply") or ""), said_now, kept, is_new, cart_now)
                    if "đã ghi nhận" in result["reply"] and (left := confirm_less(said_now, cart_now)):
                        result["reply"] = f"Dạ anh/chị lấy {left} đúng không ạ? Tạm tính {fmt_vnd(int((cart_now or {}).get('subtotal_after_discount_vnd') or (cart_now or {}).get('subtotal_vnd') or 0))} (chưa gồm phí giao)."
                active_who = who or engine_ctx.get("talk_who")
                result["reply"] = polish_reply(str(result.get("reply") or ""), active_who)
                mode_now = str(result.get("integration_mode") or "")
                seen = [str(c) for c, _ in (engine_ctx.get("need") or {}).get("shown") or []][:2]
                if not result.get("images") and (
                    seen and mode_now in ("curated_answer:product_fact", "curated_answer:care_allergy", "curated_answer:plain", "curated_answer:promo_product")
                    or mode_now == "curated_answer:product_fact" and re.search(r"\b(?:loại nào|loai nao|mẫu nào|mau nao|xem)\b", str(payload.get("message") or "").lower())
                ):
                    # Luồng 3 hỏi thêm về mẫu vừa gợi ý: gửi lại ảnh đúng các mẫu đó
                    cat_now = request.app.state.sheets_store.load_catalog()
                    pic_codes = codes_mentioned_in_reply(str(result.get("reply") or ""), cat_now)[:2] or seen
                    if pic_codes:
                        result["images"] = build_curated_images(CuratedAnswer("need_seen", "", pic_codes, image_mode="products"), cat_now)
                if active_who and not is_mock_reply_passthrough(result):
                    result["reply"] = call_guest(result["reply"], active_who)
                    if isinstance(result.get("draft_order"), dict):
                        for hint_key in ("upsell_hint", "promotion_hint", "promo_hint"):
                            if result["draft_order"].get(hint_key):
                                result["draft_order"][hint_key] = call_guest(str(result["draft_order"][hint_key]), active_who)
                elif mode_now.startswith("curated_answer:need_") or not is_mock_reply_passthrough(result) and not re.match(r"tier1_|curated_answer:(?:flow5|care_|l6_|unrelated|missing_field|policy_|certificates|goodbye|thanks)", mode_now) and (
                    engine_ctx.get("need") or whole_need_message(str(payload.get("message") or "")) or str(result.get("business_state") or "").startswith("DRAFT") or (result.get("draft_order") or {}).get("items")
                ):
                    result["reply"] = call_guest(result["reply"], active_who)
            except Exception as style_err:
                logger.warning("Bỏ qua bước chỉnh văn phong: %s", type(style_err).__name__)
            try:
                await _remember_products_in_reply(request, session_id, result)
                await _keep_talk_focus(request, session_id, str(payload.get("message") or ""), result, focus_before)
            except Exception as track_err:
                logger.warning("Bỏ qua ghi nhớ sản phẩm trong câu trả lời: %s", type(track_err).__name__)
        return result

    def is_mock_reply_passthrough(res: dict[str, Any]) -> bool:
        mode = str(res.get("integration_mode") or "")
        return mode.startswith("mock_") or "stage2" in mode or "stage3" in mode

    def _enrich_history_quick_replies(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not history:
            return history
        for turn in history:
            if turn.get("role") == "assistant" and turn.get("business_state") == "CONSULT_MEDICAL_DISCLAIMER":
                turn["quick_replies"] = []
        for idx in range(len(history) - 1, -1, -1):
            m = history[idx]
            if m.get("role") == "assistant":
                m["quick_replies"] = build_contextual_quick_replies(
                    reply_text=str(m.get("content") or ""),
                    business_state=str(m.get("business_state") or "CONSULTING"),
                    images=m.get("images") or [],
                )
                break
        return history

    async def _take_last_offer(request: Request, session_id: str, message: str) -> str | None:
        """"ok lấy" ngay sau khi bot giới thiệu đúng một món: khách lấy 1 món đó."""
        if not re.fullmatch(r"(?:(?:ok|oke|okie|ừ|uh|được|dc|vậy|thế|thôi) ?,? ?)*(?:lấy|chốt|mua)(?: (?:cái|loại|mẫu|món|hộp|hũ)? ?(?:đó|này|đấy))?(?: (?:luôn|đi|nha|nhé|em|ạ|shop))*[.! ]*", message.strip(), re.IGNORECASE):
            return None
        said = next((str(x.get("content") or "") for x in reversed(await request.app.state.storage.get_session_history(session_id)) if x.get("role") != "user"), "")
        if not re.search(r"\blấy mấy \w+(?: \w+)? ?\?", said, re.IGNORECASE):
            return None  # bot chưa hỏi số lượng của một món: "ok lấy" có thể là nhận món và số lượng đã tính tiền
        engine = request.app.state.mvp_engine
        catalog = request.app.state.sheets_store.load_catalog()
        ctx = await engine._load_ctx(session_id, catalog)
        codes = [str(c) for c in ctx.get("last_product_codes") or []]
        item = catalog.get_by_code(codes[0]) if len(codes) == 1 else None
        return f"lấy 1 {unit_word(item)} {item['product_name']}" if item and item.get("in_stock") else None

    async def _acquire_chat_lock(request: Request, session_id: str) -> tuple[bool, asyncio.Lock | None]:
        state = request.app.state
        lock = None
        if state.settings.TURN_READER_ENABLED:
            lock = state.turn_reader_locks.setdefault(session_id, asyncio.Lock())
            await lock.acquire()
        try:
            locked = await state.storage.acquire_session_lock(session_id)
        except BaseException:
            if lock is not None:
                lock.release()
            raise
        if not locked and lock is not None:
            lock.release()
        return locked, lock

    async def _wait_chat_lock(request: Request, session_id: str, seconds: float = 60.0) -> tuple[bool, asyncio.Lock | None]:
        """Tin đến lúc bot đang trả lời tin trước thì chờ tới lượt, không bỏ."""
        until = time.monotonic() + seconds
        while True:
            locked, lock = await _acquire_chat_lock(request, session_id)
            if locked or time.monotonic() >= until:
                return locked, lock
            await asyncio.sleep(0.2)

    async def _try_turn_reader(request: Request, session_id: str, message: str) -> tuple[dict | None, str | None]:
        customer_said = message  # câu khách gõ, giữ lại khi các bước dưới viết lại câu
        state = request.app.state
        reader = state.turn_reader
        started = time.monotonic()
        reason = "unavailable"
        act = None
        result = None
        try:
            if state.settings.TURN_READER_ENABLED and not reader.is_on:
                return None, None
            engine, storage = state.mvp_engine, state.storage
            catalog = state.sheets_store.load_catalog()
            ctx = await engine._load_ctx(session_id, catalog)
            draft = await storage.get_active_draft(session_id)
            n = talk_norm(message)
            words = set(n.split())
            reason = "local_guard"
            if draft and draft.get("items") and not draft.get("customer_phone") and re.search(r"[\w.+-]+@[\w-]+\.\w+", message) and not re.search(r"0\d{8,}", message):
                act, reason = "thong_tin", "answered"  # gửi email thay số điện thoại: xin lại SĐT, giữ giỏ
                return engine._plain_talk(session_id, "Dạ giao hàng cần số điện thoại, email chưa thay được ạ. Anh/chị cho em xin SĐT 10 số bắt đầu bằng 0 nhé.", draft), None
            seen = str(ctx.get("talk_focus") or next(iter(ctx.get("last_product_codes") or []), ""))
            if "[TEST_" not in message and (edit := read_pack_fix(message, draft, seen, catalog) or (read_cart_edit(message, draft, catalog) if draft else None)):
                act, reason = "sua_don", "answered"
                ops = tuple(CartOp(*op) for op in edit.ops)
                result = await engine.answer_reading(session_id, "sửa đơn", TurnReading("sua_don", tuple(op.code for op in ops), None, False, None, (), None, ops, (), "sửa đơn"), checked=True) if ops else None
                if not ops:  # món muốn đổi sang đang hết: giữ giỏ, báo rõ và mời chọn món khác
                    kept = engine._plain_talk(session_id, f"Dạ {edit.note} Đơn em vẫn giữ {draft_brief(draft)}, anh/chị muốn đổi sang loại nào ạ?", draft)
                    return {**kept, "_cart_edit": True}, None
                if result is not None:
                    result["integration_mode"], result["_cart_edit"] = "local_mvp_engine", True
                    if edit.note:
                        result["reply"] = f"Dạ {edit.note} " + re.sub(r"^Dạ,?\s*(\w)", lambda m: m[1].upper(), str(result["reply"]))
                    return result, None
            if not state.settings.TURN_READER_ENABLED and (drop := read_drop(message, ctx, draft, catalog) or read_flavors(message, ctx, draft, catalog)):
                act = "bo_mon"
                result = await engine.answer_reading(session_id, "sửa đơn", drop, checked=True)
                if result is not None:
                    result["integration_mode"] = "local_mvp_engine"
                    return result, None
            if not state.settings.TURN_READER_ENABLED and (short := rewrite_short(message, draft)) and (not ctx.get("talk_if") or short.startswith("Để mình suy nghĩ")):
                reason = "rewrite"
                return None, short
            if not state.settings.TURN_READER_ENABLED and (fuller := rewrite_in_context(message, ctx, draft, catalog)):
                reason = "rewrite"
                return None, fuller
            if not state.settings.TURN_READER_ENABLED and missing_drop(message, ctx, draft, catalog):
                act, reason = "bo_mon", "answered"
                result = engine._plain_talk(session_id, f"Dạ đơn mình không có món đó ạ. Đơn đang có {draft_brief(draft)}. Anh/chị muốn bỏ món nào ạ?", draft)
                return result, None
            if (
                "[TEST_" in message or not n or len(message) > 600
                or any(ctx.get(k) for k in ("pending_post_order_confirm", "pending_support_id", "awaiting_expiry_photo", "awaiting_profile_confirmation", "pending_choice_order", "pending_voucher_code"))
                or (ctx.get("pending_handoff_reason") and (words <= _AGREE_WORDS or n in {"khong", "khong can", "thoi"}))
                or is_medical_treatment_query(message) or detect_adverse_reaction_report(message)
                or is_customer_complaint(message) or detect_expiry_complaint_text(message)
                or is_sour_or_spoiled_complaint(message) or is_over_48h_damage_complaint(message)
                or is_cancel_order_or_shipping_request(message) or is_prompt_injection_attempt(message)
                or is_inappropriate_or_abusive_message(message)
                or re.search(r"\b(?:di ung|benh|ung thu|tieu duong|nhan vien|tu van vien|cskh|ma giam gia|voucher)\b", n)
                or (words & _GREET_SEED and words <= _GREET_WORDS)
                or (words <= _AGREE_WORDS and bool(words & {"chot", "xac", "dong", "ok", "dat"}) and not (not state.settings.TURN_READER_ENABLED and (ctx.get("talk_if") and confirms_hypothetical(message) or take_asked(message, ctx, draft))))
                or any(extract_voucher_action_from_message(message, state.sheets_store.load_promotions()))
            ):
                return None, None
            contact = read_contact(message, ask_name=True, ask_addr=True)
            phone, invalid = _extract_phone_candidate(message)
            if (contact or phone or invalid) and not re.search(r"\b(?:lay|dat|mua|them|doi|bot)\b", n):
                return None, None
            reason = "no_reading"
            if state.settings.TURN_READER_ENABLED:
                reading = await reader.read(message=message, history=await storage.get_session_history(session_id), draft=draft,
                                            needs=summarize_needs(ctx, catalog), catalog=catalog)
            else:
                trial = ctx.pop("talk_if", None)
                choice = picked_choice(message, ctx, catalog)
                asked_choice = ctx.pop("talk_choice", None)
                grown = re.search(r"\b(\d{2})(?= tuoi\b)", n)
                if grown and int(grown[1]) >= 13 and (ctx.get("known_needs") or {}).get("recipient") == "be":
                    ctx["known_needs"].update(recipient=None, child_age=None)  # đã chuyển sang người lớn
                elder = re.search(r"\b(?:ong|ba) (?:noi|ngoai)\b|\b(?:cho|bieu|tang) (?:them )?(?:ong|ba|bo|me|chong|vo|sep|co giao)\b", n) and not re.search(r"\b(?:be|chau|con)\b", n)
                if elder and ((ctx.get("known_needs") or {}).get("child_age") or (ctx.get("known_needs") or {}).get("recipient") == "be" or (ctx.get("care") or {}).get("child") is not None):
                    ctx["known_needs"] = {**(ctx.get("known_needs") or {}), "recipient": None, "child_age": None}
                    (ctx.get("care") or {}).pop("child", None)
                    grown = elder  # "mua thêm cho ông nội": không áp tuổi của bé nữa
                if trial or asked_choice or grown:
                    await engine._save_ctx(session_id, ctx)
                if trial and confirms_hypothetical(message):
                    ops = tuple(CartOp(*op) for op in trial)
                    reading = TurnReading("sua_don", tuple(op.code for op in ops), None, False, None, (), None, ops, (), "sửa đơn " + " ".join(" ".join(spoken_lines(str((catalog.get_by_code(op.code) or {}).get("product_name")))) for op in ops if op.op != "remove"))
                    message = reading.rewritten
                elif choice:
                    reading = choice
                elif pointed := read_listed(message, ctx, draft, catalog):
                    if pointed[0] == "pack":
                        act, reason = "hoi_quy_cach", "answered"
                        return await engine.answer_pack(session_id, *pointed[1]), None
                    reading = pointed[1]
                elif taken := take_asked(message, ctx, draft):
                    reading = taken
                elif not (draft or {}).get("items") and (several := quoted_items(message)) and len(priced := _extract_item_requests(several, catalog, [], False, None)[0]) > 1:
                    quote = tuple(CartOp("set", p["product_code"], q) for p, q in priced)
                    result = await engine.quote_hypothetical(session_id, TurnReading("hoi_gia", tuple(op.code for op in quote), None, False, None, (), None, quote, (), message))
                    act, reason = "hoi_thu", "answered"
                    return result, None
                elif maybe := read_hypothetical(message, ctx, draft, catalog):
                    result = await engine.quote_hypothetical(session_id, maybe)
                    if result is not None:
                        act, reason = "hoi_thu", "answered"
                        return result, None
                    reading = None
                elif is_hypothetical(message) and draft and re.search(r"\b(?:them|bo|bot|doi|lay)\b.*\b(?:bao nhieu|het|sao|tien|may)\b", n):
                    act, reason = "hoi_thu", "answered"  # chưa rõ món: hỏi lại, tuyệt đối không sửa giỏ theo câu "nếu"
                    msg_try = (
                        "Dạ bên em chỉ lên đơn theo số lượng nguyên dương (1, 2, 3), không tách nửa hộp ạ. Giỏ em vẫn giữ như cũ, anh/chị lấy mấy phần để em sửa lại?"
                        if re.search(r"\b(?:nua|0[.,]5|1/2) (?:hu|hop|loc|khay|goi|tui|chen)\b", n)
                        else "Dạ anh/chị cho em xin tên món và số lượng, em tính thử giúp mình ạ."
                    )
                    result = engine._plain_talk(session_id, msg_try, draft)
                    return result, None
                elif (fix := correction_qty(message)) and focus_in_cart(ctx, draft):
                    reading = TurnReading("sua_don", (focus_in_cart(ctx, draft),), None, False, None, (), None, (CartOp("set", focus_in_cart(ctx, draft), fix),), (), message)
                elif owned := owner_order(message, ctx, draft):
                    reading = TurnReading("sua_don", (owned[0],), None, False, None, (), None, (CartOp("set", *owned),), (), message)
                elif asks_total(message) and (total := await engine.answer_total(session_id)):
                    act, reason, result = "hoi_tong", "answered", total
                    return result, None
                elif (asked := english_question(message)) and read_locally(message, ctx, draft, catalog) is None:
                    reason = "english"
                    return None, asked
                elif spec := pack_answer(message, ctx, draft, catalog):
                    act, reason = "hoi_quy_cach", "answered"
                    result = await engine.answer_pack(session_id, *spec)
                    return result, None
                else:
                    reading = read_locally(message, ctx, draft, catalog)
                    if reading is None and re.search(r"\bprice\b", message, re.IGNORECASE):
                        return None, re.sub(r"\bprice\b", "giá", message, flags=re.IGNORECASE)
            if reading is None:
                return None, None
            act = reading.act
            if (
                act == "hoi_gia" and not state.settings.TURN_READER_ENABLED and len(reading.codes) == 1 and not (draft or {}).get("items")
                and re.search(r"\b(?:bao nhieu|het|nhieu|tong)\b", n) and (asked := asked_item(message, reading.codes[0])) and asked[1] > 1
            ):
                quote = replace(reading, cart_ops=(CartOp("set", *asked),))  # "5 hộp tứ vị hết bao nhiêu": báo luôn tổng tiền
                if (result := await engine.quote_hypothetical(session_id, quote)) is not None:
                    reason = "answered"
                    return result, None
            if act == "cho_thong_tin":
                return None, None
            reason = "answered"
            result = await engine.answer_reading(session_id, message if state.settings.TURN_READER_ENABLED else reading.rewritten, reading, checked=not state.settings.TURN_READER_ENABLED, raw=customer_said)
            if result is not None:
                if not state.settings.TURN_READER_ENABLED:
                    result["integration_mode"] = "local_mvp_engine"
                current = result.get("draft_order")
                if act in ("dat", "sua_don") and current and current.get("items"):
                    contact = read_contact(message, ask_name=True, ask_addr=True)
                    if any(value and value != current.get(key) for key, value in (
                        ("customer_phone", phone), ("customer_name", contact.get("name")), ("shipping_address", contact.get("addr"))
                    )):
                        saved = await engine._update_order_draft_from_chat(
                            session_id=session_id, catalog=catalog, existing_draft=current, extracted_items=[],
                            item_error=None, extracted_name=contact.get("name"), valid_phone=phone,
                            invalid_phone=invalid, extracted_addr=contact.get("addr"), raw_message=message,
                        )
                        result.update(draft_order=saved["draft_order"], business_state=saved["business_state"], reply=saved["reply"])
                return result, None
            reason = "local_fallback"
            # "lớn nhất", "rẻ nhất", "tổng bao nhiêu": lớp cũ tự so từ tin gốc, câu AI viết lại có thể đã chọn sẵn món sai
            # Tin đầu phiên chưa có gì để nối, khuyến mãi cần đúng chữ khách: giữ tin gốc
            can_rewrite = bool(ctx.get("last_product_codes")) and act in ("hoi_san_pham", "hoi_gia", "hoi_vi", "hoi_chinh_sach") and not re.search(r"\b(?:nhat|tong|tat ca|het|giam|khuyen mai|uu dai|tang)\b", n)
            return None, reading.rewritten if can_rewrite else None
        except Exception as err:
            reason = type(err).__name__
            return result, None
        finally:
            logger.info("Turn reader | act=%s reason=%s elapsed_ms=%d", act, reason, (time.monotonic() - started) * 1000)

    async def _dispatch_action_core(
        request: Request,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        cfg: Settings = request.app.state.settings
        user_msg = str(payload.get("message") or "")
        has_uploaded_image = bool(payload.get("uploaded_image"))
        if action == "chat" and not has_uploaded_image and (phone_fixed := tidy_order(tidy_message(user_msg))) != user_msg:
            user_msg = phone_fixed
            payload = {**payload, "message": phone_fixed}
        if action == "chat" and not has_uploaded_image and 2 <= len(user_msg.split()) <= 5 and (place := bare_contact_reply(
            user_msg, await request.app.state.storage.get_active_draft(session_id), await request.app.state.mvp_engine._load_ctx(session_id)
        )):
            user_msg = place  # đang xin địa chỉ, khách đáp "Ninh Xuân"
            payload = {**payload, "message": place}
        if action == "chat" and not has_uploaded_image and re.search(r"\bmỗi\s+(?:đứa|bé|cháu|người)\b", user_msg, re.IGNORECASE) and (
            kid_fixed := per_kid_total(user_msg, (await request.app.state.mvp_engine._load_ctx(session_id)).get("talk_kids"))
        ) != user_msg:
            user_msg = kid_fixed
            payload = {**payload, "message": kid_fixed}
        if action == "chat" and not has_uploaded_image and (spare := re.match(r"\s*nếu (?:đã |nó |món đó )?hết(?: hàng)?(?: thì|,)+\s*(?=.*\b(?:đặt|lấy|mua)\b)", user_msg, re.IGNORECASE)):
            said = next((str(x.get("content") or "") for x in reversed(await request.app.state.storage.get_session_history(session_id)) if x.get("role") != "user"), "")
            if "hết hàng" in said:  # bot vừa báo hết: món khách dặn thay thế là món đặt thật
                user_msg = user_msg[spare.end():]
                payload = {**payload, "message": user_msg}
        original_message = user_msg
        n8n_http = getattr(request.app.state.n8n_client, "_client", None)
        is_mock_n8n_transport = bool(
            n8n_http is not None
            and not isinstance(getattr(n8n_http, "_transport", None), httpx.AsyncHTTPTransport)
        )
        gemini_chat_ref: DirectGeminiChatClient | None = getattr(request.app.state, "gemini_chat", None)
        has_injected_gemini_mock = bool(
            gemini_chat_ref is not None and getattr(gemini_chat_ref, "_injected_client", None) is not None
        )
        qwen_chat_ref: DirectQwenChatClient | None = getattr(request.app.state, "qwen_chat", None)
        has_injected_qwen_mock = bool(
            qwen_chat_ref is not None and getattr(qwen_chat_ref, "_injected_client", None) is not None
        )

        # SĐT/mã đơn bổ sung cho phiếu CSKH phải được định tuyến trước mọi bộ đọc đơn hàng.
        if action == "chat" and not has_uploaded_image and not is_mock_n8n_transport:
            flow5 = await request.app.state.mvp_engine.try_handle_flow5_turn(
                session_id, user_msg,
                prefer_qwen=bool(qwen_chat_ref is not None and qwen_chat_ref.is_available
                                 and (cfg.ORCHESTRATOR_MODE.strip().lower() != "local" or has_injected_qwen_mock)),
            )
            if flow5 is not None:
                flow5["brain_tier"] = classify_response_brain_tier(flow5["business_state"], flow5["integration_mode"])
                # Không gợi ý mua hàng trong câu hỏi CSKH.
                return flow5
            contact_result = await request.app.state.mvp_engine.try_handle_support_contact(session_id, user_msg)
            if contact_result is not None:
                contact_result["brain_tier"] = classify_response_brain_tier(
                    contact_result["business_state"], contact_result["integration_mode"]
                )
                return _enrich_bot_result(contact_result, user_msg)
        # Bot vừa hỏi "đổi đơn cũ hay đặt thêm đơn mới": khách chọn đơn mới thì xử lý lại đúng câu đặt hàng lúc nãy
        if action == "chat" and not has_uploaded_image and not request.app.state.sheets_store.simulate_read_error:
            try:
                re_ctx = await request.app.state.mvp_engine._load_ctx(session_id)
                re_pend = re_ctx.get("pending_post_order_confirm")
                if isinstance(re_pend, dict) and re_pend.get("reorder_message") and REORDER_NEW_CHOICE_RE.search(normalize_vn(user_msg)):
                    re_ctx["pending_post_order_confirm"] = None
                    re_ctx["reorder_choice_skip"] = True
                    await request.app.state.mvp_engine._save_ctx(session_id, re_ctx)
                    user_msg = str(re_pend["reorder_message"])
                    payload = {**payload, "message": user_msg}
            except Exception as re_err:
                logger.warning("Không đọc được lựa chọn đơn mới/đơn cũ | sess=%s err=%s", short_session_id(session_id), type(re_err).__name__)

        # Các yêu cầu sửa đơn đã chốt phải qua CRM cục bộ trước khi gửi sang AI/n8n.
        # Lượt xác nhận tiếp theo cũng giữ ở đây nhờ pending_post_order_confirm trong context.
        post_order_local_route = False
        if action == "chat" and not has_uploaded_image and not request.app.state.sheets_store.simulate_read_error:
            try:
                active_draft_check = await request.app.state.storage.get_active_draft(session_id)
                if active_draft_check is None:
                    route_ctx = await request.app.state.mvp_engine._load_ctx(session_id)
                    post_order_local_route = bool(
                        has_post_order_signal(user_msg) and not ((carries_full_order(user_msg) or gives_address_only(tidy_order(tidy_message(user_msg)))) and not await request.app.state.storage.list_session_confirmed_orders(session_id))
                        or route_ctx.get("pending_post_order_confirm")
                    )
            except Exception as route_err:
                logger.warning("Không thể kiểm tra định tuyến CRM hậu chốt đơn | sess=%s err=%s", short_session_id(session_id), type(route_err).__name__)

        # "Chào shop, sữa yến cho bé có loại nào?": bỏ câu chào để trả lời đúng câu hỏi
        if action == "chat" and not has_uploaded_image and "[TEST_" not in user_msg:
            stripped = strip_leading_greeting(user_msg)
            if stripped != user_msg:
                user_msg = stripped
                payload = {**payload, "message": stripped}

            # "đặc 2 hủ dtnest đường phèng" -> "đặt 2 hũ dtnest đường phèn" để mọi tầng phía sau cùng hiểu đúng
            fixed = fix_order_typos(user_msg)
            if fixed != user_msg:
                user_msg = fixed
                payload = {**payload, "message": fixed}

        # Sức khỏe, sự cố, khiếu nại, gặp nhân viên: xử lý tất định trước mọi bước bán hàng
        if (
            action == "chat" and not has_uploaded_image and not is_mock_n8n_transport
            and not request.app.state.sheets_store.simulate_read_error
        ):
            if not post_order_local_route and gives_contact_for_cart(original_message, await request.app.state.storage.get_active_draft(session_id)):
                # Đã có giỏ, khách gửi tên/SĐT/địa chỉ: ghi vào đơn, không để lớp trả lời câu hỏi bắt nhầm một chữ ("Yến Nhi", "nhà có chó")
                placed = await request.app.state.mvp_engine.try_handle_catalog_cart_turn(session_id, original_message)
                if placed is not None:
                    placed["brain_tier"] = classify_response_brain_tier(placed["business_state"], placed["integration_mode"])
                    return _enrich_bot_result(placed, original_message)
            try:
                direct = await request.app.state.mvp_engine.try_handle_direct_turn(session_id, original_message, has_llm=any(
                    ref is not None and ref.is_available and (cfg.ORCHESTRATOR_MODE.strip().lower() != "local" or getattr(ref, "_injected_client", None) is not None)
                    for ref in (getattr(request.app.state, "qwen_chat", None), getattr(request.app.state, "gemini_chat", None))
                ))
            except UpstreamServiceError:
                raise
            except Exception as direct_err:
                logger.warning("Bỏ qua lớp chặn đầu: %s", type(direct_err).__name__, exc_info=True)
                direct = None
            if direct is not None:
                direct["brain_tier"] = classify_response_brain_tier(direct["business_state"], direct["integration_mode"])
                return _enrich_bot_result(direct, original_message)
            if not post_order_local_route and (
                promo_now := _draft_promo_answer(request.app.state.sheets_store, session_id, original_message, await request.app.state.storage.get_active_draft(session_id))
            ) is not None:
                return _enrich_bot_result(promo_now, original_message)
            if not post_order_local_route and carries_full_order(original_message):
                # Gửi trùng cả món lẫn thông tin nhận trong 1 phút: giữ giỏ, hỏi một lần có muốn thêm không
                engine_now, draft_now = request.app.state.mvp_engine, await request.app.state.storage.get_active_draft(session_id)
                ctx_now = await engine_now._load_ctx(session_id)
                if again := repeated_order_ask(ctx_now, original_message, draft_now, request.app.state.sheets_store.load_catalog()):
                    ctx_now["last_order_said"] = {**ctx_now["last_order_said"], "at": 0}
                    await engine_now._save_ctx(session_id, ctx_now)
                    asked = engine_now._plain_talk(session_id, again, draft_now)
                    asked["brain_tier"] = classify_response_brain_tier(asked["business_state"], asked["integration_mode"])
                    return _enrich_bot_result(asked, original_message)
            if not post_order_local_route and len(phones := re.findall(r"(?<!\d)0\d{9}(?!\d)", original_message)) == 1:
                # "sđt đúng là 09… nha, tiện đổi 2 chén lẻ thành 1 hộp": sửa món trước, rồi ghi số điện thoại và đọc lại cả đơn
                engine_now, draft_now = request.app.state.mvp_engine, await request.app.state.storage.get_active_draft(session_id)
                left = [x for x in re.split(r"[,;.\n]", original_message) if phones[0] not in x]
                edit = read_cart_edit(", ".join(left), draft_now, request.app.state.sheets_store.load_catalog()) if left and (draft_now or {}).get("items") else None
                if edit and edit.ops:
                    ops = tuple(CartOp(*op) for op in edit.ops)
                    if await engine_now.answer_reading(session_id, "sửa đơn", TurnReading("sua_don", tuple(op.code for op in ops), None, False, None, (), None, ops, (), "sửa đơn"), checked=True):
                        original_message = f"SĐT {phones[0]}"
            if not post_order_local_route and "?" not in original_message and carries_full_order(original_message, need_all=False):
                # Tin có đủ món và thông tin nhận hàng: ghi đơn ngay, không để lớp trả lời câu hỏi bắt nhầm một chữ trong tin ("Đà Nẵng" -> "chỗ nắng")
                placed = await request.app.state.mvp_engine.try_handle_catalog_cart_turn(session_id, original_message)
                if placed is not None:
                    placed["brain_tier"] = classify_response_brain_tier(placed["business_state"], placed["integration_mode"])
                    return _enrich_bot_result(placed, original_message)
            if not post_order_local_route and gives_address_only(told := tidy_order(tidy_message(original_message))) and not await request.app.state.storage.list_session_confirmed_orders(session_id):
                placed = await request.app.state.mvp_engine.try_handle_catalog_cart_turn(session_id, told)
                if placed is not None:
                    placed["brain_tier"] = classify_response_brain_tier(placed["business_state"], placed["integration_mode"])
                    return _enrich_bot_result(placed, original_message)
            if not post_order_local_route:
                reading_reply, rewritten = await _try_turn_reader(request, session_id, original_message)
                if reading_reply is not None:
                    reading_reply["brain_tier"] = classify_response_brain_tier(reading_reply["business_state"], reading_reply["integration_mode"])
                    return _enrich_bot_result(reading_reply, original_message)
                if rewritten:
                    user_msg = rewritten
                    payload = {**payload, "message": rewritten}
            talk_ok = not post_order_local_route
            try:
                # Chưa từng chốt đơn nào trong phiên thì "đổi", "giảm" là chuyện của món đang chọn, không phải sửa đơn đã chốt
                talk_ok = talk_ok or not route_ctx.get("pending_post_order_confirm") and not await request.app.state.storage.list_session_confirmed_orders(session_id)
                heard = None if not talk_ok else await request.app.state.mvp_engine.try_understand_turn(session_id, user_msg)
            except Exception as talk_err:
                logger.warning("Bỏ qua lớp hiểu hội thoại: %s", type(talk_err).__name__, exc_info=True)
                heard = None
            if heard is not None:
                heard["brain_tier"] = classify_response_brain_tier(heard["business_state"], heard["integration_mode"])
                return _enrich_bot_result(heard, user_msg)
            cared = await request.app.state.mvp_engine.try_handle_care_turn(session_id, user_msg)
            if cared is not None:
                cared["brain_tier"] = classify_response_brain_tier(cared["business_state"], cared["integration_mode"])
                return _enrich_bot_result(cared, user_msg)

        # "tôi một lốc đi": gắn đúng mã sản phẩm đang xem để luồng đặt hàng không chọn nhầm dòng khác
        if action == "chat" and not has_uploaded_image and "[TEST_" not in user_msg:
            try:
                order_ctx = await request.app.state.mvp_engine._load_ctx(session_id)
                resolved = resolve_order_unit(user_msg, request.app.state.sheets_store.load_catalog(), order_ctx)
                if resolved:
                    user_msg = resolved
                    payload = {**payload, "message": resolved}
            except Exception as ord_err:
                logger.warning("Bỏ qua gắn mã cho câu đặt hàng ngắn: %s", type(ord_err).__name__)

        # ==================== BƯỚC 0: XỬ LÝ TẤT ĐỊNH LỆNH HỦY ĐƠN / HỦY SHIP ====================
        if (
            action == "chat"
            and not has_uploaded_image
            and not is_mock_n8n_transport
            and not request.app.state.sheets_store.simulate_read_error
            and "[TEST_" not in user_msg
            and is_cancel_order_or_shipping_request(user_msg)
        ):
            cancel_res = await request.app.state.mvp_engine.handle_cancel_draft(session_id, user_msg)
            if (
                cfg.use_n8n_webhook
                and cancel_res.get("business_state") in ("POST_ORDER_UPDATED", "POST_ORDER_UNDONE")
                and cancel_res.get("reference_id")
            ):
                await _sync_updated_order_to_sheet(request, session_id, cancel_res)
            cancel_res["brain_tier"] = classify_response_brain_tier(
                cancel_res.get("business_state", ""),
                cancel_res.get("integration_mode", ""),
            )
            return _enrich_bot_result(cancel_res, user_msg)

        # Khách báo khó chịu sức khỏe sau khi dùng -> xử lý tất định (khuyên ngưng dùng, chuyển CSKH), không qua model
        adverse_kind = detect_adverse_reaction_report(user_msg) if action == "chat" and not has_uploaded_image else None
        if adverse_kind:
            adverse = await request.app.state.mvp_engine.handle_adverse_reaction_report(session_id, user_msg, adverse_kind)
            adverse["brain_tier"] = classify_response_brain_tier(adverse["business_state"], adverse["integration_mode"])
            return _enrich_bot_result(adverse, user_msg)

        # Định tuyến các yêu cầu chỉnh đơn / chọn quy cách rõ ràng trước AI.
        if (
            action == "chat" and not has_uploaded_image and not is_mock_n8n_transport
            and not request.app.state.sheets_store.simulate_read_error
            and not post_order_local_route and "[TEST_" not in user_msg
            and not is_medical_treatment_query(user_msg)
            and not is_prompt_injection_attempt(user_msg)
            and not is_inappropriate_or_abusive_message(user_msg)
        ):
            verified = await request.app.state.mvp_engine.try_handle_catalog_cart_turn(session_id, user_msg)
            if verified is not None:
                verified["brain_tier"] = classify_response_brain_tier(
                    verified["business_state"], verified["integration_mode"]
                )
                return _enrich_bot_result(verified, user_msg)

        # Câu trả lời ngắn đã duyệt cho các câu hỏi thường gặp (bộ 40 câu), chỉ khi phiên không có đơn nháp/việc dở dang
        if (
            action == "chat"
            and not has_uploaded_image
            and not is_mock_n8n_transport
            and not request.app.state.sheets_store.simulate_read_error
        ):
            try:
                curated = await _try_curated_answer(request, session_id, user_msg, post_order_local_route)
            except Exception as cur_err:
                logger.warning("Bỏ qua câu trả lời mẫu: %s", type(cur_err).__name__)
                curated = None
            if curated is not None:
                return _enrich_bot_result(curated, user_msg)

        # Chào hỏi, than phiền, "cho các bé", "già"...: hiểu theo hội thoại trước khi tra từ khóa
        if (
            action == "chat" and not has_uploaded_image and not is_mock_n8n_transport and not post_order_local_route
            and not request.app.state.sheets_store.simulate_read_error
        ):
            qwen_ref, gemini_ref = getattr(request.app.state, "qwen_chat", None), getattr(request.app.state, "gemini_chat", None)
            llm_on = any(
                ref is not None and ref.is_available and (cfg.ORCHESTRATOR_MODE.strip().lower() != "local" or getattr(ref, "_injected_client", None) is not None)
                for ref in (qwen_ref, gemini_ref)
            )
            try:
                heard = await request.app.state.mvp_engine.try_understand_turn(session_id, user_msg, late=True, has_llm=llm_on)
            except Exception as talk_err:
                logger.warning("Bỏ qua lớp hiểu hội thoại: %s", type(talk_err).__name__, exc_info=True)
                heard = None
            if heard is not None:
                heard["brain_tier"] = classify_response_brain_tier(heard["business_state"], heard["integration_mode"])
                return _enrich_bot_result(heard, user_msg)

        # Medical questions must not reach FAQ, product search or external models.
        if action == "chat" and is_medical_treatment_query(user_msg):
            medical = await request.app.state.mvp_engine.medical_consultation(session_id, user_msg)
            medical["brain_tier"] = classify_response_brain_tier(
                medical["business_state"], medical["integration_mode"]
            )
            return _enrich_bot_result(medical, user_msg)

        # ==================== BỘ NÃO CẤP 1: PHẢN XẠ HÀNG ĐẦU (< 20ms, 0 TOKEN) ====================
        if (
            action == "chat"
            and not has_uploaded_image
            and not is_mock_n8n_transport
            and not request.app.state.sheets_store.simulate_read_error
        ):
            try:
                catalog = request.app.state.sheets_store.load_catalog()
                tier1_result = await try_tier1_instant_brain(
                    session_id=session_id,
                    message=user_msg,
                    catalog=catalog,
                    mvp_engine=request.app.state.mvp_engine,
                    storage=request.app.state.storage,
                    sheets_store=request.app.state.sheets_store,
                )
                if tier1_result is not None:
                    return _enrich_bot_result(tier1_result, user_msg)
            except Exception as t1_err:
                logger.warning("Bỏ qua nhánh nhanh Cấp 1, chuyển sang Cấp 2: %s", t1_err)

        # Kiểm tra các luồng bắt buộc xử lý tất định tại Engine (Ảnh Vision, Hết hạn HSD, Chua/Tanh, Lệnh đặt mơ hồ, Injection/Abuse/Y tế/Nửa hộp)
        force_local_vision_flow = post_order_local_route
        pre_catalog = None
        pre_ctx: dict[str, Any] | None = None
        pre_draft: dict[str, Any] | None = None
        if action == "chat" and not is_mock_n8n_transport:
            if (
                has_uploaded_image
                or detect_expiry_complaint_text(user_msg)
                or is_sour_or_spoiled_complaint(user_msg)
                or is_prompt_injection_attempt(user_msg)
                or is_inappropriate_or_abusive_message(user_msg)
                or is_medical_treatment_query(user_msg)
                or detect_fractional_or_split_request(user_msg)
                or has_ambiguous_order_quantity(user_msg)
                or "[TEST_" in user_msg
            ):
                force_local_vision_flow = True
            else:
                try:
                    pre_catalog = request.app.state.sheets_store.load_catalog()
                    pre_ctx = await request.app.state.mvp_engine._load_ctx(session_id, pre_catalog)
                    pre_draft = await request.app.state.storage.get_active_draft(session_id)
                    pre_promos = request.app.state.sheets_store.load_promotions()
                    v_pre_code, v_pre_clear = extract_voucher_action_from_message(user_msg, pre_promos)
                    if v_pre_code is not None or v_pre_clear:
                        force_local_vision_flow = True
                    elif pre_ctx.get("awaiting_expiry_photo") or pre_ctx.get("pending_support_id"):
                        force_local_vision_flow = True
                    elif (
                        is_over_48h_damage_complaint(user_msg)
                        or int(pre_ctx.get("complaint_repeat_count") or 0) >= 1
                    ):
                        force_local_vision_flow = True
                    elif (
                        detect_ambiguous_order_clarification(
                            message=user_msg,
                            catalog=pre_catalog,
                            last_codes=list(
                                pre_ctx.get("active_product_codes") or pre_ctx.get("last_product_codes") or []
                            ),
                            active_product_line=pre_ctx.get("active_product_line"),
                            has_active_draft=pre_draft is not None,
                        )
                        is not None
                    ):
                        force_local_vision_flow = True
                    elif must_stay_on_local_brain(user_msg, active_draft=pre_draft, ctx=pre_ctx):
                        # Bước nhận đơn: chỉ bộ não tại máy đọc lại đơn và giữ đúng tên, SĐT, địa chỉ
                        force_local_vision_flow = True
                except Exception:
                    pass

        if action == "confirm_order" and not is_mock_n8n_transport and not request.app.state.sheets_store.simulate_read_error:
            try:
                conf_draft = await request.app.state.storage.get_active_draft(session_id)
                if conf_draft and conf_draft.get("items"):
                    conf_cat = request.app.state.sheets_store.load_catalog()
                    conf_promos = request.app.state.sheets_store.load_promotions()
                    conf_eval = evaluate_cart_promotions(
                        conf_draft["items"],
                        conf_cat,
                        conf_promos,
                        voucher_code=conf_draft.get("voucher_code"),
                    )
                    c_ship_fee, _ = compute_shipping_policy(
                        conf_eval["subtotal_after_discount_vnd"],
                        conf_draft.get("shipping_address"),
                    )
                    c_expected_total = conf_eval["subtotal_after_discount_vnd"] + (c_ship_fee or 0)
                    if c_expected_total != int(conf_draft.get("total_vnd") or 0) or int(conf_eval["discount_vnd"]) != int(conf_draft.get("discount_vnd") or 0):
                        force_local_vision_flow = True
            except Exception:
                pass

        # ==================== PHÂN TẢI THÔNG MINH GIỮA BỘ NÃO 2 (QWEN) & BỘ NÃO 3 (GEMINI / N8N) ====================
        loaded_ctx: dict[str, Any] | None = pre_ctx
        catalog_for_ctx = pre_catalog
        domain_kind = "in_domain"
        if action == "chat" and (not is_mock_n8n_transport or has_injected_gemini_mock or has_injected_qwen_mock):
            if catalog_for_ctx is None and not request.app.state.sheets_store.simulate_read_error:
                try:
                    catalog_for_ctx = request.app.state.sheets_store.load_catalog()
                except Exception:
                    catalog_for_ctx = None
            if loaded_ctx is None:
                loaded_ctx = await request.app.state.mvp_engine._load_ctx(session_id, catalog_for_ctx)
            raw_domain_kind = classify_message_domain(user_msg, catalog=catalog_for_ctx, ctx=loaded_ctx)
            domain_kind = refine_llm_domain_kind(
                user_msg,
                raw_domain_kind,
                ctx=loaded_ctx,
                active_draft=pre_draft,
            )
            if domain_kind == "in_domain":
                loaded_ctx["known_needs"] = extract_needs_from_message(user_msg, loaded_ctx.get("known_needs"))

        qwen_chat: DirectQwenChatClient | None = getattr(request.app.state, "qwen_chat", None)
        allow_direct_qwen = bool(
            qwen_chat is not None
            and qwen_chat.is_available
            and (
                cfg.ORCHESTRATOR_MODE.strip().lower() != "local"
                or getattr(qwen_chat, "_injected_client", None) is not None
            )
        )
        gemini_chat: DirectGeminiChatClient | None = getattr(request.app.state, "gemini_chat", None)
        allow_direct_gemini = bool(
            gemini_chat is not None
            and gemini_chat.is_available
            and not (cfg.TURN_READER_ENABLED and cfg.ORCHESTRATOR_MODE.strip().lower() == "local")
            and (
                cfg.ORCHESTRATOR_MODE.strip().lower() != "local"
                or getattr(gemini_chat, "_injected_client", None) is not None
            )
        )

        active_draft_for_llm: dict[str, Any] | None = None
        preferred_llm_brain = "gemini"
        is_direct_handoff_consent = False
        if (
            action == "chat"
            and not force_local_vision_flow
            and not request.app.state.sheets_store.simulate_read_error
            and "[TEST_" not in user_msg
        ):
            active_draft_for_llm = (
                pre_draft
                if pre_draft is not None
                else await request.app.state.storage.get_active_draft(session_id)
            )
            if loaded_ctx is not None:
                is_direct_handoff_consent = bool(
                    loaded_ctx.get("pending_handoff_reason")
                    and normalize_vn(user_msg) in ("dong y", "ok", "oke", "vang", "duoc", "co")
                )
            preferred_llm_brain = select_llm_brain_route(
                message=user_msg,
                catalog=catalog_for_ctx,
                ctx=loaded_ctx,
                active_draft=active_draft_for_llm,
                domain_kind=domain_kind,
            )

        async def _try_qwen_brain() -> dict[str, Any] | None:
            if (
                action != "chat"
                or force_local_vision_flow
                or is_direct_handoff_consent
                or (is_mock_n8n_transport and not has_injected_qwen_mock)
                or request.app.state.sheets_store.simulate_read_error
                or "[TEST_" in user_msg
                or not allow_direct_qwen
                or qwen_chat is None
                or catalog_for_ctx is None
            ):
                return None
            ctx_q = loaded_ctx or await request.app.state.mvp_engine._load_ctx(session_id, catalog_for_ctx)
            q_res = await qwen_chat.generate_chat_turn(
                session_id=session_id,
                user_message=user_msg,
                catalog=catalog_for_ctx,
                storage=request.app.state.storage,
                mvp_engine=request.app.state.mvp_engine,
                ctx=ctx_q,
                active_draft=active_draft_for_llm,
                domain_kind=domain_kind,
            )
            if q_res is not None:
                q_res["brain_tier"] = classify_response_brain_tier(
                    q_res.get("business_state", ""),
                    q_res.get("integration_mode", ""),
                )
                return _enrich_bot_result(q_res, user_msg)
            return None

        async def _try_gemini_or_n8n_brain() -> dict[str, Any] | None:
            nonlocal loaded_ctx
            if cfg.use_n8n_webhook and not force_local_vision_flow:
                dispatch_payload = dict(payload)
                if action == "chat":
                    if loaded_ctx is None:
                        loaded_ctx = await request.app.state.mvp_engine._load_ctx(session_id, catalog_for_ctx)
                        loaded_ctx["known_needs"] = extract_needs_from_message(user_msg, loaded_ctx.get("known_needs"))
                    promos_live = (
                        request.app.state.sheets_store.load_promotions()
                        if not request.app.state.sheets_store.simulate_read_error
                        else []
                    )
                    dispatch_payload["session_context"] = loaded_ctx
                    dispatch_payload["ngu_canh_phien_xml"] = format_session_context_tag(loaded_ctx)
                    dispatch_payload["khuyen_mai_xml"] = format_promotions_xml_block(promos_live)
                    dispatch_payload["domain_kind"] = domain_kind
                cart_before = await request.app.state.storage.get_active_draft(session_id) if action == "chat" else None
                try:
                    result = await request.app.state.n8n_client.dispatch(
                        action=action,
                        session_id=session_id,
                        payload=dispatch_payload,
                    )
                    if isinstance(result.get("reply"), str):
                        result["reply"] = hide_internal_ai_names(result["reply"])
                    if action == "chat" and catalog_for_ctx is not None and ((result.get("draft_order") or {}).get("items")):
                        dropped = await request.app.state.mvp_engine.drop_ungrounded_ai_cart(
                            session_id, user_msg, cart_before, result["draft_order"]["items"], catalog_for_ctx,
                        )
                        if dropped is not None:
                            dropped["integration_mode"] = result.get("integration_mode") or dropped["integration_mode"]
                            dropped["brain_tier"] = classify_response_brain_tier(dropped["business_state"], dropped["integration_mode"])
                            return _enrich_bot_result(dropped, user_msg)
                    if (
                        action == "chat"
                        and not is_mock_n8n_transport
                        and catalog_for_ctx is not None
                        and isinstance(result.get("draft_order"), dict)
                        and result["draft_order"].get("items")
                    ):
                        d_obj = result["draft_order"]
                        promos_for_n8n = request.app.state.sheets_store.load_promotions()
                        eff_v = (
                            d_obj.get("voucher_code")
                            or (active_draft_for_llm.get("voucher_code") if isinstance(active_draft_for_llm, dict) else None)
                            or ((loaded_ctx or {}).get("pending_voucher_code"))
                        )
                        p_eval = evaluate_cart_promotions(
                            d_obj["items"],
                            catalog_for_ctx,
                            promos_for_n8n,
                            voucher_code=eff_v,
                        )
                        s_fee, s_note = compute_shipping_policy(
                            p_eval["subtotal_after_discount_vnd"],
                            d_obj.get("shipping_address"),
                        )
                        d_obj["subtotal_vnd"] = p_eval["subtotal_vnd"]
                        d_obj["discount_vnd"] = p_eval["discount_vnd"]
                        d_obj["subtotal_after_discount_vnd"] = p_eval["subtotal_after_discount_vnd"]
                        d_obj["voucher_code"] = p_eval["voucher_code"]
                        d_obj["promotion_summary"] = p_eval["promotion_summary"]
                        d_obj["upsell_hint"] = p_eval["upsell_hint"]
                        d_obj["applied_promotions"] = p_eval["applied_promotions"]
                        d_obj["free_gifts"] = p_eval["free_gifts"]
                        d_obj["shipping_fee_vnd"] = s_fee
                        d_obj["shipping_fee_note"] = s_note
                        d_obj["total_vnd"] = p_eval["subtotal_after_discount_vnd"] + (s_fee or 0)
                        is_order_turn = str(result.get("business_state") or "").startswith(("DRAFT_", "ORDER_"))
                        if (
                            is_order_turn
                            and p_eval["promotion_summary"]
                            and public_promo_summary(p_eval["promotion_summary"]).lower() not in str(result.get("reply") or "").lower()
                        ):
                            result["reply"] = (
                                f"{str(result.get('reply') or '').rstrip()}\n"
                                f"- Ưu đãi áp dụng: {public_promo_summary(p_eval['promotion_summary'])} (tạm tính sau giảm: {format_vnd(p_eval['subtotal_after_discount_vnd'])})"
                            )
                    await request.app.state.storage.sync_draft_view(session_id, result.get("draft_order"))
                    if action == "chat" and loaded_ctx is not None:
                        if domain_kind in ("small_talk", "off_topic") and not is_mock_n8n_transport:
                            result["images"] = []
                        else:
                            returned_ctx = result.get("session_context")
                            if isinstance(returned_ctx, dict):
                                for k in (
                                    "active_product_codes",
                                    "active_product_line",
                                    "active_format",
                                    "last_product_codes",
                                    "pending_handoff_reason",
                                    "awaiting_shipping_location",
                                ):
                                    if k in returned_ctx:
                                        loaded_ctx[k] = returned_ctx[k]
                                if isinstance(returned_ctx.get("known_needs"), dict):
                                    loaded_ctx["known_needs"].update(
                                        {k: v for k, v in returned_ctx["known_needs"].items()
                                         if v is not None and k not in ("recipient", "purpose", "dietary", "budget_min", "budget_max")}
                                    )
                            elif isinstance(result.get("draft_order"), dict) and result["draft_order"].get("items"):
                                draft_codes = [it["product_code"] for it in result["draft_order"]["items"] if it.get("product_code")]
                                if draft_codes:
                                    loaded_ctx["active_product_codes"] = draft_codes[:3]
                                    loaded_ctx["last_product_codes"] = draft_codes[:3]
                                    loaded_ctx["active_product_line"] = infer_product_line_for_code(draft_codes[0])
                            if result.get("business_state") in ("CONSULT_MISSING_FIELD", "CONSULT_SUGGEST_HANDOFF"):
                                loaded_ctx["pending_handoff_reason"] = user_msg
                            elif result.get("business_state") == "HANDOFF_SAVED":
                                loaded_ctx["pending_handoff_reason"] = None
                            await request.app.state.mvp_engine._save_ctx(session_id, loaded_ctx)
                    result["brain_tier"] = classify_response_brain_tier(
                        result.get("business_state", ""),
                        result.get("integration_mode", ""),
                    )
                    return _enrich_bot_result(result, user_msg)
                except UpstreamServiceError as exc:
                    if exc.error_code not in (
                        "UPSTREAM_ERROR",
                        "UPSTREAM_UNAVAILABLE",
                        "UPSTREAM_INVALID_JSON",
                        "UPSTREAM_SCHEMA_ERROR",
                    ):
                        raise
                    logger.warning(
                        "n8n gặp lỗi (%s: %s) -> Chuyển dự phòng sang Direct Gemini / Qwen / Local (sess=%s)",
                        exc.error_code,
                        exc.message,
                        short_session_id(session_id),
                    )
                    record_ai_alert(request, "n8n", exc.error_code, exc.message, session_id, user_msg)

            if (
                action == "chat"
                and not force_local_vision_flow
                and not is_direct_handoff_consent
                and (not is_mock_n8n_transport or has_injected_gemini_mock)
                and not request.app.state.sheets_store.simulate_read_error
                and "[TEST_" not in user_msg
                and allow_direct_gemini
                and gemini_chat is not None
                and catalog_for_ctx is not None
            ):
                ctx_for_gem = loaded_ctx or await request.app.state.mvp_engine._load_ctx(session_id, catalog_for_ctx)
                gem_res = await gemini_chat.generate_chat_turn(
                    session_id=session_id,
                    user_message=user_msg,
                    catalog=catalog_for_ctx,
                    storage=request.app.state.storage,
                    mvp_engine=request.app.state.mvp_engine,
                    ctx=ctx_for_gem,
                    active_draft=active_draft_for_llm,
                    domain_kind=domain_kind,
                )
                if gem_res is not None:
                    gem_res["brain_tier"] = classify_response_brain_tier(
                        gem_res.get("business_state", ""),
                        gem_res.get("integration_mode", ""),
                    )
                    return _enrich_bot_result(gem_res, user_msg)
                record_ai_alert(
                    request,
                    "gemini",
                    "GEMINI_NO_REPLY",
                    "Gemini trực tiếp không trả lời được (hết lượt, quá thời gian hoặc lỗi) -> dùng engine trong máy.",
                    session_id,
                    user_msg,
                )
            return None

        # Thực thi theo thứ tự ưu tiên phân tải + dự phòng chéo 2 chiều:
        # - Ca vừa / ngoài lề ("qwen"): Bộ não 2 (Qwen) -> nếu tắt/lỗi thì nâng lên Bộ não 3 (Gemini/n8n)
        # - Ca khó / lên đơn ("gemini"): Bộ não 3 (Gemini/n8n) -> nếu lỗi/hết quota thì mượn Bộ não 2 (Qwen)
        if preferred_llm_brain == "qwen" and not (is_mock_n8n_transport and not has_injected_qwen_mock):
            qwen_out = await _try_qwen_brain()
            if qwen_out is not None:
                return qwen_out
            gem_out = await _try_gemini_or_n8n_brain()
            if gem_out is not None:
                return gem_out
        else:
            gem_out = await _try_gemini_or_n8n_brain()
            if gem_out is not None:
                return gem_out
            qwen_out = await _try_qwen_brain()
            if qwen_out is not None:
                return qwen_out

        local_res = await request.app.state.mvp_engine.process_action(
            action=action,
            session_id=session_id,
            payload=payload,
        )
        if post_order_local_route and local_res.get("business_state") in ("POST_ORDER_UPDATED", "POST_ORDER_UNDONE") and local_res.get("reference_id"):
            # Đơn vừa sửa thành món khác: các câu tiếp theo ("hộp cỡ lớn", "2 hộp") nói về món mới trong đơn
            try:
                upd = await request.app.state.storage.get_confirmed_order_by_id(str(local_res["reference_id"]))
                upd_codes = [str(it.get("product_code")) for it in (upd or {}).get("items") or [] if it.get("product_code")]
                if upd_codes:
                    f_ctx = await request.app.state.mvp_engine._load_ctx(session_id)
                    f_ctx["active_product_codes"] = upd_codes[:3]
                    f_ctx["last_product_codes"] = upd_codes[:3]
                    f_ctx["talk_focus"] = upd_codes[0] if len(upd_codes) == 1 else None
                    f_line = infer_product_line_for_code(upd_codes[0])
                    if f_line:
                        f_ctx["active_product_line"] = f_line
                    from app.line_context import LINES as _LC_LINES

                    f_topic = next((k for k, (_lbl, codes) in _LC_LINES.items() if upd_codes[0] in codes and k != "khanest"), None)
                    if f_topic:
                        f_ctx["topic_line"] = f_topic
                    await request.app.state.mvp_engine._save_ctx(session_id, f_ctx)
            except Exception as focus_err:
                logger.warning("Không cập nhật được món đang xem sau khi sửa đơn | sess=%s err=%s", short_session_id(session_id), type(focus_err).__name__)
        if (
            post_order_local_route
            and cfg.use_n8n_webhook
            and not is_mock_n8n_transport
            and local_res.get("business_state") in ("POST_ORDER_UPDATED", "POST_ORDER_UNDONE")
            and local_res.get("reference_id")
        ):
            await _sync_updated_order_to_sheet(request, session_id, local_res)
        local_res["brain_tier"] = classify_response_brain_tier(
            local_res.get("business_state", ""),
            local_res.get("integration_mode", ""),
        )
        return _enrich_bot_result(local_res, user_msg)

    @app.get("/api/v1/health")
    async def health_check(request: Request):
        st = request.app.state.storage
        cfg: Settings = request.app.state.settings
        sheets: LocalCsvSheetsStore = request.app.state.sheets_store
        return {
            "status": "ok",
            "service": "chatbot-sieu-thi-dt-fastapi",
            "orchestrator_mode": (
                "n8n_webhook"
                if cfg.use_n8n_webhook
                else "local_mvp_engine (Chưa chạy tích hợp thật với n8n/Gemini/Sheets Cloud)"
            ),
            "storage_mode": st.mode_label,
            "n8n_webhook_configured": bool(cfg.N8N_WEBHOOK_URL),
            "qwen_brain_ready": bool(
                getattr(request.app.state, "qwen_chat", None)
                and request.app.state.qwen_chat.is_available
            ),
            "qwen_model": cfg.QWEN_MODEL,
            "direct_gemini_fallback_ready": bool(
                getattr(request.app.state, "gemini_chat", None)
                and request.app.state.gemini_chat.is_available
            ),
            "gemini_chat_model": cfg.GEMINI_CHAT_MODEL,
            "three_brain_pipeline": "brain1_local_instant -> brain2_company_qwen -> brain3_google_gemini",
            "gemini_vision_configured": bool(cfg.GEMINI_API_KEY.strip()),
            "gemini_vision_model": cfg.GEMINI_VISION_MODEL,
            "facebook_webhook_path": "/api/v1/webhooks/facebook",
            "facebook_page_token_configured": bool(cfg.FB_PAGE_ACCESS_TOKEN.strip()),
            "staff_notify_configured": bool((cfg.STAFF_NOTIFY_WEBHOOK_URL or "").strip()),
            "local_orders_count": len(sheets.list_orders()),
            "local_support_count": len(sheets.list_support_requests()),
            "active_promotions_count": len(filter_live_promotions(sheets.load_promotions())),
            "brain_metrics": summarize_brain_metrics(getattr(request.app.state, "brain_metrics", None)),
        }

    @app.post("/api/v1/sessions", response_model=SessionResponse)
    async def create_or_resume_session(
        payload: SessionCreateRequest,
        request: Request,
        response: Response,
        raw_token: str | None = Depends(_extract_raw_token),
    ):
        cfg: Settings = request.app.state.settings
        storage = request.app.state.storage

        if raw_token:
            old_hash = hash_session_token(raw_token, cfg.SESSION_SECRET_KEY)
            if payload.reset:
                await storage.end_session_by_token_hash(old_hash)
            else:
                existing = await storage.get_session_by_token_hash(old_hash)
                if existing:
                    sid = existing["session_id"]
                    history = _enrich_history_quick_replies(await storage.get_session_history(sid))
                    draft = await storage.get_active_draft(sid)
                    return SessionResponse(
                        session_id=sid,
                        is_new=False,
                        storage_mode=storage.mode_label,
                        human_takeover=bool(existing.get("human_takeover", False)),
                        messages=history,
                        draft_order=draft,
                    )

        new_raw_token = secrets.token_urlsafe(32)
        new_hash = hash_session_token(new_raw_token, cfg.SESSION_SECRET_KEY)
        new_session_id = await storage.create_session(new_hash)

        response.set_cookie(
            key=cfg.SESSION_COOKIE_NAME,
            value=new_raw_token,
            httponly=True,
            samesite="lax",
            secure=cfg.SESSION_COOKIE_SECURE,
            max_age=60 * 60 * 24 * 7,
            path="/",
        )
        logger.info("Cấp phiên mới | sess=%s", short_session_id(new_session_id))
        return SessionResponse(
            session_id=new_session_id,
            is_new=True,
            storage_mode=storage.mode_label,
            messages=[],
            draft_order=None,
        )

    @app.get("/api/v1/sessions/current", response_model=SessionResponse)
    async def get_current_session(
        request: Request,
        sess: dict[str, Any] = Depends(require_active_session),
    ):
        storage = request.app.state.storage
        sid = sess["session_id"]
        history = _enrich_history_quick_replies(await storage.get_session_history(sid))
        draft = await storage.get_active_draft(sid)
        return SessionResponse(
            session_id=sid,
            is_new=False,
            storage_mode=storage.mode_label,
            human_takeover=bool(sess.get("human_takeover", False)),
            messages=history,
            draft_order=draft,
        )

    @app.post("/api/v1/chat/messages", response_model=BotActionResponse)
    async def send_chat_message(
        payload: ChatSendRequest,
        request: Request,
        sess: dict[str, Any] = Depends(require_active_session),
    ):
        cfg: Settings = request.app.state.settings
        if len(payload.message) > cfg.MAX_MESSAGE_LENGTH:
            raise HTTPException(
                status_code=422,
                detail={
                    "error_code": "VALIDATION_ERROR",
                    "message": f"Tin nhắn vượt quá giới hạn {cfg.MAX_MESSAGE_LENGTH} ký tự.",
                },
            )

        sid = sess["session_id"]
        storage = request.app.state.storage

        if payload.client_msg_id:
            cached = await storage.find_cached_reply_by_client_msg_id(sid, payload.client_msg_id)
            if cached:
                return BotActionResponse(**cached)

        enforce_rate_limit(request, sid)

        locked, reader_lock = await _acquire_chat_lock(request, sid)
        if not locked:
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "SESSION_BUSY",
                    "message": "Hệ thống đang trả lời tin nhắn trước đó, anh/chị vui lòng đợi giây lát nhé ạ.",
                },
            )

        try:
            if reader_lock is not None and payload.client_msg_id:
                cached = await storage.find_cached_reply_by_client_msg_id(sid, payload.client_msg_id)
                if cached:
                    return BotActionResponse(**cached)
            uploaded_image: dict[str, Any] | None = None
            user_images: list[dict[str, Any]] = []
            if payload.image_data_url:
                try:
                    uploaded_image = decode_and_save_customer_image(
                        payload.image_data_url,
                        request.app.state.uploads_dir,
                    )
                except ValueError as img_err:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "error_code": "VALIDATION_ERROR",
                            "message": str(img_err),
                        },
                    ) from img_err
                user_images.append(
                    {
                        "url": uploaded_image["url"],
                        "title": (payload.image_name or "Ảnh khách hàng gửi").strip()[:80],
                        "caption": "Ảnh đính kèm từ khách hàng",
                        "category": "customer_upload",
                    }
                )

            user_log_text = payload.message if payload.message else "[Đã gửi ảnh kiểm tra]"

            # Nếu Admin đang bật chế độ Tiếp quản trực tiếp (Live Takeover), tạm dừng AI tự động cho phiên này
            if sess.get("human_takeover"):
                active_draft = await storage.get_active_draft(sid)
                takeover_res = {
                    "status": "ok",
                    "reply": "Dạ tin nhắn của anh/chị đã chuyển trực tiếp tới nhân viên tư vấn đang trực ca ạ.",
                    "business_state": "HUMAN_TAKEOVER_WAITING",
                    "reference_id": None,
                    "session_id": sid,
                    "handoff": {"requested": True, "support_id": None, "saved_to_queue": False, "staff_notified": True},
                    "draft_order": active_draft,
                    "images": [],
                    "user_images": user_images,
                    "human_takeover": True,
                    "integration_mode": "admin_live_takeover",
                }
                await storage.append_user_only_message(
                    session_id=sid,
                    user_msg=user_log_text,
                    client_msg_id=payload.client_msg_id,
                    response_payload=takeover_res,
                    user_images=user_images,
                )
                return BotActionResponse(**takeover_res)

            result = await dispatch_action(
                request=request,
                action="chat",
                session_id=sid,
                payload={
                    "message": payload.message,
                    "client_msg_id": payload.client_msg_id,
                    "uploaded_image": uploaded_image,
                },
            )
            result["user_images"] = user_images
            await storage.append_turn(
                session_id=sid,
                user_msg=user_log_text,
                client_msg_id=payload.client_msg_id,
                bot_reply=result["reply"],
                business_state=result["business_state"],
                reference_id=result.get("reference_id"),
                response_payload=result,
                user_images=user_images,
            )
            return BotActionResponse(**result)
        finally:
            try:
                await storage.release_session_lock(sid)
            finally:
                if reader_lock is not None:
                    reader_lock.release()

    @app.post("/api/v1/orders/confirm", response_model=BotActionResponse)
    async def confirm_draft_order(
        payload: OrderConfirmRequest,
        request: Request,
        sess: dict[str, Any] = Depends(require_active_session),
    ):
        sid = sess["session_id"]
        storage = request.app.state.storage
        enforce_rate_limit(request, sid)

        # Lưu ý: khóa đồng thời cấp đơn nháp (begin_confirm_draft) được thực thi nguyên tử
        # bên trong nhánh confirm_order để kiểm tra chính xác trạng thái CONFIRMED vs CONFIRMING.
        result = await dispatch_action(
            request=request,
            action="confirm_order",
            session_id=sid,
            payload={
                "draft_id": payload.draft_id,
                "version": payload.version,
            },
        )
        await storage.append_turn(
            session_id=sid,
            user_msg=None,
            client_msg_id=None,
            bot_reply=result["reply"],
            business_state=result["business_state"],
            reference_id=result.get("reference_id"),
            response_payload=result,
        )
        return BotActionResponse(**result)

    @app.delete("/api/v1/orders/draft", response_model=BotActionResponse)
    async def discard_or_remove_draft_item(
        request: Request,
        product_code: str | None = Query(default=None),
        sess: dict[str, Any] = Depends(require_active_session),
    ):
        """Khách bấm dấu × trên thẻ Đơn nháp để bỏ toàn bộ đơn nháp hoặc gỡ riêng 1 món mà vẫn giữ nguyên lịch sử chat."""
        sid = sess["session_id"]
        storage = request.app.state.storage
        engine = request.app.state.mvp_engine
        enforce_rate_limit(request, sid)

        locked, reader_lock = await _wait_chat_lock(request, sid)
        if not locked:
            raise HTTPException(status_code=409, detail="Phiên đang xử lý tin nhắn khác, anh/chị thử lại sau vài giây nhé.")
        try:
            draft = await storage.get_active_draft(sid)
            ctx = await engine._load_ctx(sid)
            who = ctx.get("talk_who")
            if not draft or not (draft.get("items") or []):
                reply_txt = polish_reply("Dạ hiện chưa có đơn nháp nào cần bỏ ạ. Anh/chị cần xem sản phẩm nào cứ nhắn em nhé.", who)
                if who:
                    reply_txt = call_guest(reply_txt, who)
                return BotActionResponse(
                    status="ok",
                    reply=reply_txt,
                    business_state="CONSULTING",
                    session_id=sid,
                    draft_order=None,
                    images=[],
                    quick_replies=[],
                    integration_mode="local_mvp_engine",
                )

            target_code = (product_code or "").strip().upper()
            remaining_items = [
                it for it in (draft.get("items") or [])
                if target_code and str(it.get("product_code") or "").strip().upper() != target_code
            ] if target_code else []

            if not remaining_items:
                await storage.cancel_active_draft(sid)
                ctx.pop("pending_pick", None)
                ctx.pop("pending_pack", None)
                ctx.pop("pending_cart_choice", None)
                ctx.pop("pending_delivery_note", None)
                await engine._save_ctx(sid, ctx)
                reply_txt = "Dạ em đã bỏ đơn nháp hiện tại ạ. Anh/chị cần xem hoặc chọn món khác cứ nhắn em nhé."
                reply_txt = polish_reply(reply_txt, who)
                if who:
                    reply_txt = call_guest(reply_txt, who)
                res_payload = {
                    "status": "ok",
                    "reply": reply_txt,
                    "business_state": "CONSULTING",
                    "reference_id": None,
                    "session_id": sid,
                    "draft_order": None,
                    "images": [],
                    "quick_replies": build_contextual_quick_replies(reply_txt, "CONSULTING", []),
                    "integration_mode": "local_mvp_engine",
                }
                await storage.append_turn(
                    session_id=sid,
                    user_msg=None,
                    client_msg_id=None,
                    bot_reply=reply_txt,
                    business_state="CONSULTING",
                    reference_id=None,
                    response_payload=res_payload,
                )
                return BotActionResponse(**res_payload)

            # Gỡ riêng 1 món, giữ các món còn lại và tính lại khuyến mãi/phí ship
            catalog = request.app.state.sheets_store.load_catalog()
            promotions = request.app.state.sheets_store.load_promotions() if hasattr(request.app.state.sheets_store, "load_promotions") else []
            promo_eval = evaluate_cart_promotions(
                items=remaining_items,
                catalog=catalog,
                promotions=promotions,
                voucher_code=draft.get("voucher_code"),
            )
            ship_fee, ship_note = compute_shipping_policy(
                int(promo_eval["subtotal_after_discount_vnd"]),
                draft.get("shipping_address"),
            )
            has_full_contact = bool(
                (draft.get("customer_name") or "").strip()
                and (draft.get("customer_phone") or "").strip()
                and (draft.get("shipping_address") or "").strip()
            )
            updated_draft = await storage.save_or_update_draft(
                sid,
                items=remaining_items,
                subtotal_vnd=int(promo_eval["subtotal_vnd"]),
                discount_vnd=int(promo_eval["discount_vnd"]),
                total_vnd=int(promo_eval["subtotal_after_discount_vnd"]),
                voucher_code=promo_eval.get("applied_voucher_code"),
                promotion_meta={
                    "promotion_summary": promo_eval.get("promotion_summary"),
                    "free_gifts": promo_eval.get("free_gifts") or [],
                    "upsell_hint": promo_eval.get("upsell_hint"),
                    "applied_promotions": promo_eval.get("applied_promotions") or [],
                },
                shipping_fee_vnd=ship_fee,
                shipping_fee_note=ship_note,
                customer_name=draft.get("customer_name"),
                customer_phone=draft.get("customer_phone"),
                shipping_address=draft.get("shipping_address"),
                is_ready=has_full_contact,
            )
            removed_name = next(
                (str(it.get("product_name") or target_code) for it in (draft.get("items") or []) if str(it.get("product_code") or "").strip().upper() == target_code),
                target_code,
            )
            reply_txt = f"Dạ em đã bỏ {removed_name} khỏi đơn nháp. Tạm tính còn {format_vnd(int(promo_eval['subtotal_after_discount_vnd']))} (chưa gồm phí giao) ạ."
            reply_txt = polish_reply(reply_txt, who)
            if who:
                reply_txt = call_guest(reply_txt, who)
            b_state = "DRAFT_READY" if has_full_contact else "DRAFT_COLLECTING"
            res_payload = {
                "status": "ok",
                "reply": reply_txt,
                "business_state": b_state,
                "reference_id": None,
                "session_id": sid,
                "draft_order": updated_draft,
                "images": [],
                "quick_replies": build_contextual_quick_replies(reply_txt, b_state, []),
                "integration_mode": "local_mvp_engine",
            }
            await storage.append_turn(
                session_id=sid,
                user_msg=None,
                client_msg_id=None,
                bot_reply=reply_txt,
                business_state=b_state,
                reference_id=None,
                response_payload=res_payload,
            )
            return BotActionResponse(**res_payload)
        finally:
            try:
                await storage.release_session_lock(sid)
            finally:
                if reader_lock is not None:
                    reader_lock.release()

    @app.post("/api/v1/support/handoff", response_model=BotActionResponse)
    async def request_human_handoff(
        payload: SupportHandoffRequest,
        request: Request,
        sess: dict[str, Any] = Depends(require_active_session),
    ):
        sid = sess["session_id"]
        storage = request.app.state.storage
        enforce_rate_limit(request, sid)

        locked = await storage.acquire_session_lock(sid)
        if not locked:
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "SESSION_BUSY",
                    "message": "Yêu cầu trước đang được xử lý, anh/chị vui lòng đợi giây lát.",
                },
            )

        try:
            result = await dispatch_action(
                request=request,
                action="handoff",
                session_id=sid,
                payload={
                    "reason": payload.reason,
                    "contact_phone": payload.contact_phone,
                },
            )
            await storage.append_turn(
                session_id=sid,
                user_msg=f"[Yêu cầu gặp nhân viên] {payload.reason}",
                client_msg_id=None,
                bot_reply=result["reply"],
                business_state=result["business_state"],
                reference_id=result.get("reference_id"),
                response_payload=result,
            )
            return BotActionResponse(**result)
        finally:
            await storage.release_session_lock(sid)

    @app.get("/api/v1/webhooks/facebook")
    async def verify_facebook_webhook(
        request: Request,
        hub_mode: str | None = Query(default=None, alias="hub.mode"),
        hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
        hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    ):
        cfg: Settings = request.app.state.settings
        if hub_mode == "subscribe" and hub_verify_token == cfg.FB_VERIFY_TOKEN:
            logger.info("Xác minh Facebook Webhook thành công (GET challenge)")
            return PlainTextResponse(content=str(hub_challenge or ""), status_code=200)
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "FB_VERIFY_FAILED",
                "message": "Mã xác minh Facebook Webhook (FB_VERIFY_TOKEN) không hợp lệ.",
            },
        )

    @app.post("/api/v1/webhooks/facebook")
    async def handle_facebook_webhook(
        request: Request,
        x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    ):
        cfg: Settings = request.app.state.settings
        storage = request.app.state.storage
        raw_body = await request.body()

        is_local_sim = request.headers.get("X-FB-Simulator") == "1"
        is_external_meta_request = (
            not is_local_sim
            and not is_direct_local_request(request)
            and (cfg.FB_PAGE_ACCESS_TOKEN or "").strip().startswith("EAA")
        )
        if is_external_meta_request and not (cfg.FB_APP_SECRET or "").strip():
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "FB_APP_SECRET_REQUIRED",
                    "message": "Cần cấu hình FB_APP_SECRET để xác thực chữ ký webhook Facebook khi nhận tin từ mạng ngoài.",
                },
            )
        if not verify_fb_signature(
            raw_body,
            x_hub_signature_256,
            cfg.FB_APP_SECRET,
            require_secret=is_external_meta_request,
        ):
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "FB_INVALID_SIGNATURE",
                    "message": "Chữ ký X-Hub-Signature-256 không hợp lệ.",
                },
            )

        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "INVALID_JSON", "message": "Payload JSON không hợp lệ."},
            ) from exc

        events = parse_facebook_webhook_events(body if isinstance(body, dict) else {})
        is_real_meta_traffic = (
            not is_local_sim
            and bool(events)
            and (cfg.FB_PAGE_ACCESS_TOKEN or "").strip().startswith("EAA")
        )

        def _is_repeat_fb_turn(ev: dict[str, Any]) -> bool:
            """Chống trả lời trùng 2 lần khi chủ Page vừa nối Meta Webhook trực tiếp vừa bật cầu nối AhaChat/Smax."""
            dedup_text = normalize_vn(
                (ev.get("text") or "").strip() or (ev.get("payload") or "").strip() or ("img" if ev.get("image_urls") else "")
            )
            if not dedup_text:
                return False
            now_m = time.monotonic()
            recent_map: dict[str, float] = request.app.state.fb_recent_turns
            for k_old, ts_old in list(recent_map.items()):
                if now_m - ts_old > 12.0:
                    recent_map.pop(k_old, None)
            turn_key = f"{ev['psid']}:{dedup_text}"
            if now_m - recent_map.get(turn_key, -100.0) < 8.0:
                return True
            recent_map[turn_key] = now_m
            return False

        async def _process_fb_events(events: list[dict[str, Any]]) -> dict[str, Any]:
            processed_count = 0
            all_outbound_previews: list[dict[str, Any]] = []
            delivery_reports: list[dict[str, Any]] = []
            held_outbound: list[dict[str, Any]] = []

            for ev in events:
                psid = ev["psid"]
                mid = ev.get("mid")
                kind = ev["kind"]
                if kind == "staff_echo":
                    # Nhân viên đã tự nhắn khách trong Hộp thư Page: bật tiếp quản để bot không nói chen.
                    # Nhân viên tắt tiếp quản trên /admin khi muốn bot trả lời lại.
                    try:
                        sid_tk = await ensure_facebook_session(storage, psid, cfg.SESSION_SECRET_KEY)
                        request.app.state.fb_session_psids[sid_tk] = psid
                        if hasattr(storage, "set_human_takeover"):
                            await storage.set_human_takeover(sid_tk, True)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Không bật được tiếp quản khi nhân viên nhắn từ Hộp thư Page: %s", type(exc).__name__)
                    continue
                ev_text = (ev.get("text") or "").strip()
                ev_payload = (ev.get("payload") or "").strip()

                # Bật ngay hiệu ứng dấu '...' (đang gõ) trên điện thoại khách trong lúc hệ thống xử lý
                if is_real_meta_traffic:
                    asyncio.create_task(send_facebook_typing_on(psid, cfg, request.app.state.fb_http_client))

                # Hỗ trợ khách bấm nút hoặc gõ lệnh làm mới phiên hội thoại trên Messenger
                if ev_payload == "RESET_SESSION" or normalize_vn(ev_text) in ("bat dau phien moi", "tao don moi", "reset"):
                    sid = await ensure_facebook_session(storage, psid, cfg.SESSION_SECRET_KEY, reset=True)
                    request.app.state.fb_session_psids[sid] = psid
                    reset_res = {
                        "status": "ok",
                        "reply": (
                            "Dạ em đã tạo phiên tư vấn mới cho anh/chị trên Fanpage Siêu thị DT rồi ạ! "
                            "Anh/chị đang quan tâm yến chưng, rong nho Okinawa hay hộp quà biếu để em gợi ý nhé ạ?"
                        ),
                        "business_state": "CONSULT_CLARIFY",
                        "reference_id": None,
                        "session_id": sid,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": None,
                        "images": [],
                    }
                    outbound = build_messenger_outbound_messages(psid, reset_res, cfg.PUBLIC_BASE_URL)
                    report = await send_facebook_messages(outbound, cfg, request.app.state.fb_http_client)
                    all_outbound_previews.extend(outbound)
                    delivery_reports.append(report)
                    processed_count += 1
                    continue

                sid = await ensure_facebook_session(storage, psid, cfg.SESSION_SECRET_KEY)
                request.app.state.fb_session_psids[sid] = psid
                if hasattr(storage, "load_session_context") and hasattr(storage, "save_session_context"):
                    try:
                        cur_sctx = await storage.load_session_context(sid)
                        if isinstance(cur_sctx, dict) and cur_sctx.get("fb_psid") != psid:
                            cur_sctx["fb_psid"] = psid
                            await storage.save_session_context(sid, cur_sctx)
                    except Exception:
                        pass

                # Chống xử lý trùng nếu Meta gửi lặp lại cùng một mid
                if mid:
                    cached = await storage.find_cached_reply_by_client_msg_id(sid, mid)
                    if cached:
                        continue

                locked, reader_lock = await _wait_chat_lock(request, sid)
                if not locked:
                    logger.warning("Bỏ một tin Messenger vì phiên bận quá lâu | psid=%s", psid[:8])
                    continue

                try:
                    if reader_lock is not None and mid and await storage.find_cached_reply_by_client_msg_id(sid, mid):
                        continue
                    user_log_msg: str | None = ev_text or ev_payload or "[Attachment]"
                    fb_user_images: list[dict[str, Any]] = []
                    fb_uploaded_img: dict[str, Any] | None = None
                    ev_img_urls = ev.get("image_urls") or []
                    if ev_img_urls:
                        fb_uploaded_img = await download_messenger_image_attachment(
                            ev_img_urls[0],
                            request.app.state.uploads_dir,
                            request.app.state.fb_http_client,
                        )
                        if fb_uploaded_img:
                            fb_user_images.append(
                                {
                                    "url": fb_uploaded_img["url"],
                                    "title": "Ảnh khách gửi qua Messenger",
                                    "caption": "Ảnh đính kèm từ Facebook Messenger",
                                    "category": "customer_upload",
                                }
                            )

                    # Nếu nhân viên đang bật Tiếp quản trực tiếp (Live Takeover) trên /admin -> lưu tin khách và tạm dừng AI
                    sess_meta = await storage.get_session_meta(sid)
                    if sess_meta and sess_meta.get("human_takeover"):
                        active_draft_tk = await storage.get_active_draft(sid)
                        tk_payload = {
                            "status": "ok",
                            "reply": "",
                            "business_state": "HUMAN_TAKEOVER_WAITING",
                            "reference_id": None,
                            "session_id": sid,
                            "handoff": {"requested": True, "support_id": None, "saved_to_queue": False, "staff_notified": True},
                            "draft_order": active_draft_tk,
                            "images": [],
                            "user_images": fb_user_images,
                            "human_takeover": True,
                            "integration_mode": "admin_live_takeover",
                        }
                        await storage.append_user_only_message(
                            session_id=sid,
                            user_msg=user_log_msg or "[Tin nhắn Messenger]",
                            client_msg_id=mid,
                            response_payload=tk_payload,
                            user_images=fb_user_images,
                        )
                        processed_count += 1
                        continue

                    if kind == "image_attachment" and fb_uploaded_img is not None:
                        user_log_msg = "[Đã gửi ảnh qua Messenger]"
                        result = await dispatch_action(
                            request=request,
                            action="chat",
                            session_id=sid,
                            payload={
                                "message": "",
                                "client_msg_id": mid,
                                "uploaded_image": fb_uploaded_img,
                            },
                        )
                    elif kind in ("attachment_only", "image_attachment"):
                        result = {
                            "status": "ok",
                            "reply": (
                                "Dạ em đã nhận được hình ảnh/nhãn dán của anh/chị ạ. "
                                "Anh/chị nhắn thêm tên sản phẩm, mã hàng hoặc nhu cầu cần tư vấn để em hỗ trợ chính xác nhất nhé ạ!"
                            ),
                            "business_state": "CONSULT_CLARIFY",
                            "reference_id": None,
                            "session_id": sid,
                            "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                            "draft_order": await storage.get_active_draft(sid),
                            "images": [],
                        }
                    elif kind == "payload" and ev_payload in ("GET_STARTED", "START"):
                        # Khách vừa mở khung chat, chưa nhắn gì: bot chào trước, không ghi hộ khách câu nào
                        user_log_msg = None
                        greet = _shop_greeting(request.app.state.mvp_engine)
                        result = request.app.state.mvp_engine._plain_talk(sid, greet, await storage.get_active_draft(sid))
                        result["quick_replies"] = build_contextual_quick_replies(
                            reply_text=greet, business_state=result["business_state"], images=[]
                        )
                    elif kind == "payload" and ev_payload.startswith("CONFIRM_ORDER|"):
                        parts = ev_payload.split("|")
                        d_id = parts[1] if len(parts) > 1 else ""
                        ver = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
                        user_log_msg = None
                        result = await dispatch_action(
                            request=request,
                            action="confirm_order",
                            session_id=sid,
                            payload={"draft_id": d_id, "version": ver},
                        )
                    elif kind == "payload" and ev_payload.startswith("HANDOFF_STAFF"):
                        parts = ev_payload.split("|", 1)
                        reason = parts[1] if len(parts) > 1 and parts[1].strip() else "Khách trên Fanpage Facebook cần gặp nhân viên"
                        user_log_msg = f"[Facebook Handoff] {reason}"
                        result = await dispatch_action(
                            request=request,
                            action="handoff",
                            session_id=sid,
                            payload={"reason": reason, "contact_phone": None},
                        )
                    else:
                        chat_msg = ev_text
                        if kind == "payload":
                            if ev_payload.startswith("ASK|"):
                                chat_msg = ev_payload.split("|", 1)[1].strip()
                            else:
                                chat_msg = ev_text or ev_payload
                        chat_msg = chat_msg[: cfg.MAX_MESSAGE_LENGTH]
                        user_log_msg = chat_msg

                        active_draft = await storage.get_active_draft(sid)
                        if active_draft and active_draft.get("status") == "READY_TO_CONFIRM" and (
                            normalize_vn(chat_msg) in ("xac nhan dat hang", "xac nhan don hang", "chot don chinh thuc", "chot don", "chot don luon", "xac nhan", "ok chot don")
                            or is_messenger_agree(chat_msg) and last_reply_asked_confirm(await storage.get_session_history(sid))
                        ):
                            user_log_msg = None
                            result = await dispatch_action(
                                request=request,
                                action="confirm_order",
                                session_id=sid,
                                payload={
                                    "draft_id": active_draft["draft_id"],
                                    "version": int(active_draft.get("version") or 1),
                                },
                            )
                        else:
                            result = await dispatch_action(
                                request=request,
                                action="chat",
                                session_id=sid,
                                payload={
                                    "message": chat_msg,
                                    "client_msg_id": mid,
                                    "uploaded_image": fb_uploaded_img,
                                },
                            )

                    result["user_images"] = fb_user_images
                    await storage.append_turn(
                        session_id=sid,
                        user_msg=user_log_msg,
                        client_msg_id=mid if user_log_msg is not None else None,
                        bot_reply=result["reply"],
                        business_state=result["business_state"],
                        reference_id=result.get("reference_id"),
                        response_payload=result,
                        user_images=fb_user_images,
                    )
                except UpstreamServiceError as exc:
                    logger.warning("Lỗi nghiệp vụ khi xử lý Facebook event | psid=%s err=%s", psid[:8], exc.error_code)
                    result = {
                        "status": "ok",
                        "reply": exc.message,
                        "business_state": "UPSTREAM_FALLBACK",
                        "reference_id": None,
                        "session_id": sid,
                        "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                        "draft_order": await storage.get_active_draft(sid),
                        "images": [],
                    }
                finally:
                    try:
                        await storage.release_session_lock(sid)
                    finally:
                        if reader_lock is not None:
                            reader_lock.release()

                outbound = build_messenger_outbound_messages(
                    psid,
                    result,
                    cfg.PUBLIC_BASE_URL,
                    allow_relative_images=is_local_sim,
                )
                on_cart = str(result.get("business_state") or "").startswith("DRAFT_") or result.get("draft_order") is None
                if held_outbound and not on_cart:
                    outbound = held_outbound + outbound  # khách chỉ hỏi thêm, không sửa giỏ: gửi cả câu ghi nhận giỏ
                held_outbound = []
                if ev.get("followed_by_change") and on_cart:
                    held_outbound = outbound  # khách đổi ý ngay ở dòng sau: chờ kết quả cuối cùng
                    processed_count += 1
                    continue
                report = (
                    {"sent": False, "mode": "local_simulator_preview", "count": len(outbound)}
                    if is_local_sim
                    else await send_facebook_messages(outbound, cfg, request.app.state.fb_http_client)
                )
                all_outbound_previews.extend(outbound)
                delivery_reports.append(report)
                processed_count += 1

            return {
                "status": "EVENT_RECEIVED",
                "processed": processed_count,
                "delivery": delivery_reports,
                "preview_messages": all_outbound_previews,
            }

        # Với tin nhắn thật từ Meta (Token EAA...), trả HTTP 200 tức thì (<15ms) và chạy xử lý ở nền để không kẹt cổng
        if is_real_meta_traffic:
            for ev in events:
                if ev["kind"] == "staff_echo":
                    asyncio.create_task(_process_fb_events([ev]))  # nhân viên vào trả lời: dừng bot ngay, không chờ
                elif not _is_repeat_fb_turn(ev) and request.app.state.fb_message_buffer.add(ev["psid"], ev, _process_fb_events):
                    # Bật ngay dấu "..." trên điện thoại khách trong lúc chờ gộp tin
                    asyncio.create_task(send_facebook_typing_on(ev["psid"], cfg, request.app.state.fb_http_client))
            return {
                "status": "EVENT_RECEIVED",
                "queued": len(events),
                "mode": "async_background",
            }

        return await _process_fb_events(merge_events(events))

    @app.api_route("/api/v1/webhooks/ahachat", methods=["GET", "POST"])
    @app.api_route("/api/v1/webhooks/bridge", methods=["GET", "POST"])
    async def handle_messenger_bridge_webhook(request: Request):
        """
        Cổng cầu nối JSON API miễn phí cho AhaChat / Smax.bot / Botcake:
        Cho phép 100% khách lạ nhắn tin vào Fanpage nhận ngay tư vấn từ 3 Bộ não AI + ảnh sản phẩm + quản trị /admin
        trong lúc chờ Meta xét duyệt quyền pages_messaging chính thức.
        """
        cfg = request.app.state.settings
        storage = request.app.state.storage

        merged_params: dict[str, Any] = dict(request.query_params)
        if request.method == "POST":
            ctype = (request.headers.get("content-type") or "").lower()
            try:
                if "application/json" in ctype:
                    body_json = await request.json()
                    if isinstance(body_json, dict):
                        merged_params.update(body_json)
                elif "form" in ctype:
                    form_data = await request.form()
                    merged_params.update(dict(form_data))
                else:
                    raw_b = await request.body()
                    if raw_b:
                        body_json = httpx.Response(200, content=raw_b).json()
                        if isinstance(body_json, dict):
                            merged_params.update(body_json)
            except Exception:
                pass

        psid = ""
        for k in ("messenger_user_id", "user_id", "sender_id", "psid", "fb_id", "customer_id"):
            val = str(merged_params.get(k) or "").strip()
            if val and not val.startswith("{{"):
                psid = val
                break
        if not psid:
            psid = "bridge_guest_default"

        raw_msg = ""
        for k in ("last_user_input", "message", "text", "last_input_text", "question", "content"):
            val = str(merged_params.get(k) or "").strip()
            if val and not val.startswith("{{"):
                raw_msg = val
                break

        raw_img_url = ""
        for k in ("image_url", "last_image_input", "attachment_url"):
            val = str(merged_params.get(k) or "").strip()
            if val and val.startswith("http"):
                raw_img_url = val
                break

        # Nếu AhaChat gán thẳng link ảnh CDN của Facebook vào {{last_user_input}} khi khách gửi ảnh chụp nắp hũ
        if not raw_img_url and raw_msg.startswith("http") and any(
            ext in raw_msg.lower() for ext in ("fbcdn.net", "fbsbx.com", ".jpg", ".jpeg", ".png", ".webp")
        ):
            raw_img_url = raw_msg
            raw_msg = ""

        if not raw_msg and not raw_img_url:
            return {"messages": []}

        # Chống trả lời trùng 2 lần nếu chủ Page nhắn (đã được Meta Webhook trực tiếp xử lý trước đó < 8s)
        dedup_text = normalize_vn(raw_msg or ("img" if raw_img_url else ""))
        if dedup_text:
            now_m = time.monotonic()
            recent_map: dict[str, float] = request.app.state.fb_recent_turns
            for k_old, ts_old in list(recent_map.items()):
                if now_m - ts_old > 12.0:
                    recent_map.pop(k_old, None)
            turn_key = f"{psid}:{dedup_text}"
            if turn_key in recent_map and (now_m - recent_map[turn_key]) < 8.0:
                return {"messages": []}
            recent_map[turn_key] = now_m

        if normalize_vn(raw_msg) in ("bat dau phien moi", "tao don moi", "reset"):
            sid = await ensure_facebook_session(storage, psid, cfg.SESSION_SECRET_KEY, reset=True)
            request.app.state.fb_session_psids[sid] = psid
            reset_txt = (
                "Dạ em đã tạo phiên tư vấn mới cho anh/chị trên Fanpage Siêu thị DT rồi ạ! "
                "Anh/chị đang quan tâm yến chưng, rong nho Okinawa hay hộp quà biếu để em gợi ý nhé ạ?"
            )
            return {
                "messages": [{"text": reset_txt}],
                "reply": reset_txt,
                "business_state": "CONSULT_CLARIFY",
                "session_id": sid,
            }

        sid = await ensure_facebook_session(storage, psid, cfg.SESSION_SECRET_KEY)
        request.app.state.fb_session_psids[sid] = psid

        # Suy luận base URL HTTPS tự động từ header của tunnel hoặc cấu hình PUBLIC_BASE_URL
        fwd_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        fwd_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
        effective_base_url = (cfg.PUBLIC_BASE_URL or "").strip().rstrip("/")
        if fwd_host and "127.0.0.1" not in fwd_host and "localhost" not in fwd_host and "testserver" not in fwd_host:
            effective_base_url = f"https://{fwd_host}" if "trycloudflare.com" in fwd_host or fwd_proto == "https" else f"{fwd_proto}://{fwd_host}"

        for _ in range(100):  # tin đến lúc bot đang trả lời tin trước: chờ tới lượt, không bỏ
            locked = await storage.acquire_session_lock(sid)
            if locked:
                break
            await asyncio.sleep(0.2)
        if not locked:
            return {"messages": []}

        try:
            fb_user_images: list[dict[str, Any]] = []
            fb_uploaded_img: dict[str, Any] | None = None
            if raw_img_url:
                fb_uploaded_img = await download_messenger_image_attachment(
                    raw_img_url,
                    request.app.state.uploads_dir,
                    request.app.state.fb_http_client,
                )
                if fb_uploaded_img:
                    fb_user_images.append(
                        {
                            "url": fb_uploaded_img["url"],
                            "title": "Ảnh khách gửi qua Messenger",
                            "caption": "Ảnh đính kèm từ Facebook Messenger",
                            "category": "customer_upload",
                        }
                    )

            user_log_msg: str | None = (raw_msg[: cfg.MAX_MESSAGE_LENGTH] if raw_msg else "[Đã gửi ảnh qua Messenger]")

            # Nếu nhân viên đang bật Tiếp quản trực tiếp (Live Takeover) trên /admin -> lưu tin khách và trả mảng rỗng để nhân viên chat tay
            sess_meta = await storage.get_session_meta(sid)
            if sess_meta and sess_meta.get("human_takeover"):
                active_draft_tk = await storage.get_active_draft(sid)
                tk_payload = {
                    "status": "ok",
                    "reply": "",
                    "business_state": "HUMAN_TAKEOVER_WAITING",
                    "reference_id": None,
                    "session_id": sid,
                    "handoff": {"requested": True, "support_id": None, "saved_to_queue": False, "staff_notified": True},
                    "draft_order": active_draft_tk,
                    "images": [],
                    "user_images": fb_user_images,
                    "human_takeover": True,
                    "integration_mode": "admin_live_takeover",
                }
                await storage.append_user_only_message(
                    session_id=sid,
                    user_msg=user_log_msg or "[Tin nhắn Messenger]",
                    client_msg_id=None,
                    response_payload=tk_payload,
                    user_images=fb_user_images,
                )
                return {"messages": []}

            active_draft = await storage.get_active_draft(sid)
            if (
                raw_msg
                and active_draft
                and active_draft.get("status") == "READY_TO_CONFIRM"
                and normalize_vn(raw_msg) in ("xac nhan dat hang", "xac nhan don hang", "chot don chinh thuc", "chot don", "chot don luon", "xac nhan", "ok chot don")
            ):
                user_log_msg = None
                result = await dispatch_action(
                    request=request,
                    action="confirm_order",
                    session_id=sid,
                    payload={
                        "draft_id": active_draft["draft_id"],
                        "version": int(active_draft.get("version") or 1),
                    },
                )
            else:
                result = await dispatch_action(
                    request=request,
                    action="chat",
                    session_id=sid,
                    payload={
                        "message": raw_msg[: cfg.MAX_MESSAGE_LENGTH] if raw_msg else "",
                        "client_msg_id": None,
                        "uploaded_image": fb_uploaded_img,
                    },
                )

            result["user_images"] = fb_user_images
            await storage.append_turn(
                session_id=sid,
                user_msg=user_log_msg,
                client_msg_id=None,
                bot_reply=result["reply"],
                business_state=result["business_state"],
                reference_id=result.get("reference_id"),
                response_payload=result,
                user_images=fb_user_images,
            )
        except UpstreamServiceError as exc:
            result = {
                "status": "ok",
                "reply": exc.message,
                "business_state": "UPSTREAM_FALLBACK",
                "reference_id": None,
                "session_id": sid,
                "handoff": {"requested": False, "support_id": None, "saved_to_queue": False, "staff_notified": False},
                "draft_order": await storage.get_active_draft(sid),
                "images": [],
            }
        finally:
            await storage.release_session_lock(sid)

        outbound = build_messenger_outbound_messages(
            psid,
            result,
            effective_base_url,
            allow_relative_images=not bool(effective_base_url),
        )
        bridge_messages: list[dict[str, Any]] = []
        image_urls_out: list[str] = []
        for item in outbound:
            msg_obj = dict((item or {}).get("message") or {})
            msg_obj.pop("quick_replies", None)
            if "text" in msg_obj and msg_obj["text"]:
                bridge_messages.append({"text": msg_obj["text"]})
            elif "attachment" in msg_obj:
                att = msg_obj["attachment"]
                img_u = str(((att or {}).get("payload") or {}).get("url") or "").strip()
                if img_u:
                    image_urls_out.append(img_u)
                    bridge_messages.append(
                        {
                            "attachment": {
                                "type": "image",
                                "payload": {"url": img_u},
                            }
                        }
                    )

        return {
            "messages": bridge_messages,
            "reply": result.get("reply", ""),
            "business_state": result.get("business_state", "CONSULTING"),
            "session_id": sid,
            "image_1": image_urls_out[0] if len(image_urls_out) > 0 else "",
            "image_2": image_urls_out[1] if len(image_urls_out) > 1 else "",
        }

    app.include_router(admin_router)
    app.include_router(system_router)

    @app.middleware("http")
    async def protect_admin_pages(request: Request, call_next):
        # Máy khác vào /admin, /api/v1/admin/* qua tunnel phải nhập tài khoản + mật khẩu quản trị
        cfg_admin: Settings = request.app.state.settings
        denied = check_admin_access(
            request,
            cfg_admin.ADMIN_USERNAME,
            cfg_admin.ADMIN_PASSWORD,
            failure_limiter=getattr(request.app.state, "admin_auth_limiter", None),
        )
        if denied is not None:
            return denied
        return await call_next(request)

    @app.middleware("http")
    async def disable_browser_cache_for_ui_assets(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if (
            path in ("/", "/admin", "/demo-6-luong")
            or path.startswith("/static/js/")
            or path.startswith("/static/css/")
        ):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    app.mount("/uploads", StaticFiles(directory=str(uploads_dir)), name="uploads")
    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/api/v1/shelf")
    async def product_shelf(request: Request):
        """Kệ hàng trên trang khách: giá và ảnh lấy từ danh mục hiện tại, món hết hàng tự ẩn."""
        catalog = request.app.state.sheets_store.load_catalog()
        items = []
        for name, tone, codes, prompt in _SHELF_LINES:
            prods = [p for c in codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]
            if prods:
                items.append({
                    "name": name, "tone": tone, "prompt": prompt, "image_url": prods[0].get("image_url") or "",
                    "price_from_vnd": min(int(p["price_vnd"]) for p in prods),
                })
        return {"items": items}

    @app.get("/")
    async def serve_index():
        index_file = FRONTEND_DIR / "index.html"
        if not index_file.exists():
            return JSONResponse({"status": "ok", "message": "Frontend chưa khởi tạo."})
        return FileResponse(str(index_file))

    @app.get("/admin")
    async def serve_admin_dashboard():
        admin_file = FRONTEND_DIR / "admin.html"
        if not admin_file.exists():
            return JSONResponse({"status": "error", "message": "Giao diện Admin chưa khởi tạo."})
        return FileResponse(str(admin_file))

    @app.get("/demo-6-luong")
    async def serve_six_flows_demo():
        demo_file = BASE_DIR / "SO_DO_6_LUONG_HOI_THOAI_VA_BAN_THU.html"
        if not demo_file.exists():
            return JSONResponse({"status": "error", "message": "Chưa tìm thấy file Sơ đồ 6 luồng & Bản thử."}, status_code=404)
        return FileResponse(str(demo_file))

    @app.get("/privacy", response_class=HTMLResponse)
    async def serve_privacy_policy():
        html = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chính sách Quyền riêng tư & Bảo mật Thông tin - Công ty CP DT Food (Siêu thị DT)</title>
<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:780px;margin:40px auto;padding:0 20px;line-height:1.65;color:#1e293b}h1{color:#075b3d}</style>
</head><body>
<h1>Chính sách Quyền riêng tư & Bảo mật Thông tin</h1>
<p><strong>Đơn vị vận hành:</strong> Công ty Cổ phần DT Food (D&amp;T Group Khánh Hòa – MST: 4201794039)</p>
<p><strong>Website:</strong> sieuthidt.com | www.dtvietnam.com</p>
<p>Theo chính sách bảo mật thông tin của Công ty Cổ phần DT Food, chúng tôi cam kết không bán, chia sẻ hay cho thuê thông tin cá nhân của khách hàng (Họ tên, Số điện thoại, Địa chỉ, Email, nội dung hội thoại hỗ trợ và chi tiết đơn hàng) cho bất kỳ bên thứ ba nào.</p>
<p>Dữ liệu khách hàng qua Website và Facebook Messenger chỉ được sử dụng nội bộ để tư vấn sản phẩm, xử lý đơn hàng, chăm sóc khách hàng, cung cấp cho đối tác thực hiện dịch vụ theo hợp đồng (như đơn vị giao vận) hoặc khi cơ quan pháp luật có thẩm quyền yêu cầu.</p>
<p><strong>Liên hệ hỗ trợ & bảo mật:</strong> Email: info@dtvietnam.com | Hotline: 0258.222.6999 - 0833.41.6868 | Địa chỉ: Thôn Đắc Lộc, Phường Bắc Nha Trang, Tỉnh Khánh Hòa</p>
</body></html>"""
        return HTMLResponse(content=html)

    @app.get("/data-deletion", response_class=HTMLResponse)
    async def serve_data_deletion_instructions():
        html = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hướng dẫn Yêu cầu Xóa Dữ liệu Người dùng - Công ty CP DT Food (Siêu thị DT)</title>
<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:780px;margin:40px auto;padding:0 20px;line-height:1.65;color:#1e293b}h1{color:#075b3d}</style>
</head><body>
<h1>Hướng dẫn Yêu cầu Chỉnh sửa hoặc Xóa Dữ liệu Cá nhân</h1>
<p>Khách hàng tương tác với Fanpage <strong>DT Food</strong> hoặc Website <strong>Siêu thị DT (sieuthidt.com)</strong> có toàn quyền yêu cầu chỉnh sửa hoặc xóa toàn bộ lịch sử hội thoại và thông tin cá nhân khỏi hệ thống bất cứ lúc nào theo một trong hai cách sau:</p>
<ol>
<li><strong>Qua Email:</strong> Gửi yêu cầu xóa dữ liệu tới <strong>info@dtvietnam.com</strong> kèm Tên Facebook hoặc Số điện thoại liên hệ.</li>
<li><strong>Qua Điện thoại:</strong> Liên hệ trực tiếp Hotline CSKH <strong>0258.222.6999</strong> hoặc <strong>0833.41.6868</strong> (07:30 – 21:00 hằng ngày).</li>
</ol>
<p>Công ty Cổ phần DT Food sẽ xác nhận và xóa hoàn toàn dữ liệu liên quan khỏi hệ thống lưu trữ theo đúng quy định bảo mật thông tin khách hàng.</p>
</body></html>"""
        return HTMLResponse(content=html)

    return app


app = create_app()
