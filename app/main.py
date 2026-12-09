import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.admin_api import admin_router
from app.ai_prompt_spec import sanitize_plain_text_reply
from app.brain_tiers import classify_response_brain_tier, try_tier1_instant_brain
from app.config import Settings, get_settings
from app.catalog_lookup import (
    build_contextual_quick_replies,
    extract_needs_from_message,
    format_session_context_tag,
    infer_product_line_for_code,
    normalize_messenger_slang,
    normalize_vn,
)
from app.facebook_messenger import (
    build_messenger_outbound_messages,
    ensure_facebook_session,
    parse_facebook_webhook_events,
    send_facebook_messages,
    verify_fb_signature,
)
from app.mvp_engine import MvpBusinessEngine
from app.n8n_client import N8nWebhookClient, UpstreamServiceError
from app.rate_limit import SlidingWindowRateLimiter
from app.sanitizer import hash_session_token, short_session_id
from app.schemas import (
    BotActionResponse,
    ChatSendRequest,
    OrderConfirmRequest,
    SessionCreateRequest,
    SessionResponse,
    SupportHandoffRequest,
)
from app.sheets_store import LocalCsvSheetsStore
from app.storage import build_storage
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
        sheets_store = LocalCsvSheetsStore(seed_dir=SEED_DIR, runtime_dir=sheets_dir)
        if hasattr(storage, "sync_all_catalog_to_pg"):
            try:
                await storage.sync_all_catalog_to_pg(
                    sheets_store.list_products_raw(),
                    sheets_store.list_policies_raw(),
                )
            except Exception as sync_err:
                logger.warning("Không thể đồng bộ khởi động CSV -> PostgreSQL: %s", sync_err)
        mvp_engine = MvpBusinessEngine(
            storage=storage,
            sheets_store=sheets_store,
            staff_notify_webhook_url=settings.STAFF_NOTIFY_WEBHOOK_URL,
            gemini_api_key=settings.GEMINI_API_KEY,
            gemini_vision_model=settings.GEMINI_VISION_MODEL,
            gemini_vision_timeout_seconds=settings.GEMINI_VISION_TIMEOUT_SECONDS,
        )
        n8n_client = N8nWebhookClient(settings)
        rate_limiter = SlidingWindowRateLimiter(
            max_requests=settings.RATE_LIMIT_MAX_REQUESTS,
            window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
        )
        app.state.settings = settings
        app.state.uploads_dir = uploads_dir
        app.state.storage = storage
        app.state.sheets_store = sheets_store
        app.state.mvp_engine = mvp_engine
        app.state.n8n_client = n8n_client
        app.state.rate_limiter = rate_limiter
        app.state.fb_http_client = None
        logger.info(
            "FastAPI khởi động | orchestrator=%s | storage=%s",
            "n8n_webhook" if settings.use_n8n_webhook else "local_mvp_engine",
            storage.mode_label,
        )
        try:
            yield
        finally:
            await n8n_client.close()
            await storage.close()

    app = FastAPI(
        title="Chatbot AI Tư vấn & Hỗ trợ Bán hàng – Siêu thị DT (sieuthidt.com)",
        version="1.1.0",
        lifespan=lifespan,
    )
    app.state.uploads_dir = uploads_dir
    app.add_middleware(GZipMiddleware, minimum_size=500)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_: Request, exc: RequestValidationError):
        first_msg = "Dữ liệu đầu vào không hợp lệ."
        for err in exc.errors():
            msg = err.get("msg", "")
            if msg:
                first_msg = msg.replace("Value error, ", "")
                break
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
    async def http_exception_handler(_: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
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
            res["reply"] = sanitize_plain_text_reply(str(res["reply"]))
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
        return res

    def is_mock_reply_passthrough(res: dict[str, Any]) -> bool:
        mode = str(res.get("integration_mode") or "")
        return mode.startswith("mock_") or "stage2" in mode or "stage3" in mode

    def _enrich_history_quick_replies(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not history:
            return history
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

    async def dispatch_action(
        request: Request,
        action: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        cfg: Settings = request.app.state.settings
        user_msg = str(payload.get("message") or "")
        has_uploaded_image = bool(payload.get("uploaded_image"))
        n8n_http = getattr(request.app.state.n8n_client, "_client", None)
        is_mock_n8n_transport = bool(
            n8n_http is not None
            and not isinstance(getattr(n8n_http, "_transport", None), httpx.AsyncHTTPTransport)
        )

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

        # Kiểm tra xem có phải luồng xử lý ảnh Gemini Vision / phản ánh hết hạn HSD cần xử lý trực tiếp tại Engine hay không
        force_local_vision_flow = False
        if action == "chat" and not is_mock_n8n_transport:
            if has_uploaded_image or detect_expiry_complaint_text(user_msg):
                force_local_vision_flow = True
            else:
                try:
                    pre_ctx = await request.app.state.mvp_engine._load_ctx(session_id)
                    if pre_ctx.get("awaiting_expiry_photo") or pre_ctx.get("pending_support_id"):
                        force_local_vision_flow = True
                except Exception:
                    pass

        # ==================== BỘ NÃO CẤP 2 & CẤP 3: TƯ VẤN NGỮ CẢNH / ĐƠN HÀNG / NGOẠI LỆ ====================
        if cfg.use_n8n_webhook and not force_local_vision_flow:
            dispatch_payload = dict(payload)
            loaded_ctx: dict[str, Any] | None = None
            if action == "chat":
                try:
                    catalog_for_ctx = request.app.state.sheets_store.load_catalog()
                except Exception:
                    catalog_for_ctx = None
                loaded_ctx = await request.app.state.mvp_engine._load_ctx(session_id, catalog_for_ctx)
                loaded_ctx["known_needs"] = extract_needs_from_message(user_msg, loaded_ctx.get("known_needs"))
                dispatch_payload["session_context"] = loaded_ctx
                dispatch_payload["ngu_canh_phien_xml"] = format_session_context_tag(loaded_ctx)
            try:
                result = await request.app.state.n8n_client.dispatch(
                    action=action,
                    session_id=session_id,
                    payload=dispatch_payload,
                )
                await request.app.state.storage.sync_draft_view(session_id, result.get("draft_order"))
                if action == "chat" and loaded_ctx is not None:
                    returned_ctx = result.get("session_context")
                    if isinstance(returned_ctx, dict):
                        for k in ("active_product_codes", "active_product_line", "last_product_codes", "pending_handoff_reason"):
                            if k in returned_ctx:
                                loaded_ctx[k] = returned_ctx[k]
                        if isinstance(returned_ctx.get("known_needs"), dict):
                            loaded_ctx["known_needs"].update(
                                {k: v for k, v in returned_ctx["known_needs"].items() if v is not None}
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
                    "n8n gặp lỗi (%s: %s) -> Tự động chuyển dự phòng sang Local Engine (sess=%s)",
                    exc.error_code,
                    exc.message,
                    short_session_id(session_id),
                )
        local_res = await request.app.state.mvp_engine.process_action(
            action=action,
            session_id=session_id,
            payload=payload,
        )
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
            "gemini_vision_configured": bool(cfg.GEMINI_API_KEY.strip()),
            "gemini_vision_model": cfg.GEMINI_VISION_MODEL,
            "facebook_webhook_path": "/api/v1/webhooks/facebook",
            "facebook_page_token_configured": bool(cfg.FB_PAGE_ACCESS_TOKEN.strip()),
            "local_orders_count": len(sheets.list_orders()),
            "local_support_count": len(sheets.list_support_requests()),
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

        locked = await storage.acquire_session_lock(sid)
        if not locked:
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "SESSION_BUSY",
                    "message": "Hệ thống đang trả lời tin nhắn trước đó, anh/chị vui lòng đợi giây lát nhé ạ.",
                },
            )

        try:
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
            await storage.release_session_lock(sid)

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

        if not verify_fb_signature(raw_body, x_hub_signature_256, cfg.FB_APP_SECRET):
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

        is_local_sim = request.headers.get("X-FB-Simulator") == "1"
        events = parse_facebook_webhook_events(body if isinstance(body, dict) else {})
        processed_count = 0
        all_outbound_previews: list[dict[str, Any]] = []
        delivery_reports: list[dict[str, Any]] = []

        for ev in events:
            psid = ev["psid"]
            mid = ev.get("mid")
            kind = ev["kind"]
            ev_text = (ev.get("text") or "").strip()
            ev_payload = (ev.get("payload") or "").strip()

            # Hỗ trợ khách bấm nút hoặc gõ lệnh làm mới phiên hội thoại trên Messenger
            if ev_payload == "RESET_SESSION" or normalize_vn(ev_text) in ("bat dau phien moi", "tao don moi", "reset"):
                sid = await ensure_facebook_session(storage, psid, cfg.SESSION_SECRET_KEY, reset=True)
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

            # Chống xử lý trùng nếu Meta gửi lặp lại cùng một mid
            if mid:
                cached = await storage.find_cached_reply_by_client_msg_id(sid, mid)
                if cached:
                    continue

            locked = await storage.acquire_session_lock(sid)
            if not locked:
                continue

            try:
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
                        elif ev_payload in ("GET_STARTED", "START"):
                            chat_msg = "Xin chào shop, tư vấn giúp mình"
                        else:
                            chat_msg = ev_text or ev_payload
                    chat_msg = chat_msg[: cfg.MAX_MESSAGE_LENGTH]
                    user_log_msg = chat_msg

                    # Trên Messenger, nếu đơn nháp đã READY_TO_CONFIRM và khách gõ rõ "Xác nhận đặt hàng", chuyển sang chốt đơn an toàn
                    active_draft = await storage.get_active_draft(sid)
                    if (
                        active_draft
                        and active_draft.get("status") == "READY_TO_CONFIRM"
                        and normalize_vn(chat_msg) in ("xac nhan dat hang", "xac nhan don hang", "chot don chinh thuc")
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
                # Luôn trả HTTP 200 cho Meta để tránh Meta khóa Webhook khi lỗi tạm thời, đồng thời báo lịch sự cho khách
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
                await storage.release_session_lock(sid)

            outbound = build_messenger_outbound_messages(
                psid,
                result,
                cfg.PUBLIC_BASE_URL,
                allow_relative_images=is_local_sim,
            )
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

    app.include_router(admin_router)

    app.mount("/uploads", StaticFiles(directory=str(uploads_dir)), name="uploads")
    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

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

    return app


app = create_app()
