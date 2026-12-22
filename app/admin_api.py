"""
Hệ thống API Quản trị & Huấn luyện AI (/api/v1/admin/*) cho Siêu thị DT (D&T Group):
1. Thống kê tổng quan & Giám sát toàn bộ câu hỏi khách hàng theo thời gian thực.
2. Live Takeover: Admin tạm dừng AI để nhảy vào chat trả lời trực tiếp cho khách, sau đó bật lại AI.
3. AI Training Studio: Tự động lọc câu hỏi AI chưa hiểu (Knowledge Gaps), thêm/sửa FAQ, từ lóng,
   chân dung ngữ cảnh khách hàng và chấm điểm độ hiểu ngữ cảnh AI ngay trên giao diện Web.
4. Quản lý 44 Sản phẩm (giá, tồn kho, từ khóa, thành phần) với đồng bộ kép CSV + PostgreSQL (cho n8n).
5. Quản lý Đơn hàng (Orders) & Phiếu yêu cầu hỗ trợ (Support).
"""

from __future__ import annotations

from datetime import datetime
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.ai_prompt_spec import OFFICIAL_DT_SYSTEM_PROMPT, build_xml_input_blocks
from app.ai_training import resolve_ai_training_file
from app.catalog_lookup import _CONTEXT_RULES_CACHE, load_context_rules, normalize_vn
from app.facebook_messenger import send_facebook_messages
from app.mvp_engine import MvpBusinessEngine
from app.promotions_engine import (
    VALID_DISCOUNT_KINDS,
    VALID_PROMO_TYPES,
    VALID_SCOPE_TYPES,
    evaluate_promotion_status,
    filter_live_promotions,
    format_promotions_xml_block,
    normalize_promotion_row,
)
from app.sanitizer import hash_session_token
from app.sheets_store import LocalCsvSheetsStore
from app.storage import VN_TZ, build_storage
from app.system_check import summarize_brain_metrics
from app.vision_inspector import decode_and_save_customer_image

BASE_DIR = Path(__file__).resolve().parent.parent

admin_router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


class TakeoverToggleRequest(BaseModel):
    enabled: bool


class AdminReplyRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    enable_takeover: bool = True


class ProductUpsertRequest(BaseModel):
    product_code: str = Field(min_length=2, max_length=32)
    barcode: str | None = None
    product_name: str = Field(min_length=2, max_length=250)
    category: str = Field(min_length=2, max_length=120)
    keywords: str = ""
    price_vnd: int = Field(ge=0)
    unit: str = Field(min_length=1, max_length=64)
    pack_spec: str = ""
    in_stock: bool = True
    ingredients: str = ""
    published_benefits: str = ""
    usage_guide: str = ""
    storage_guide: str = ""
    image_url: str | None = None
    gallery_urls: str | None = None


class PolicyUpsertRequest(BaseModel):
    policy_id: str = Field(min_length=2, max_length=48)
    topic: str = Field(default="faq", min_length=2, max_length=64)
    title: str = Field(min_length=2, max_length=250)
    keywords: str = Field(min_length=2, max_length=600)
    content: str = Field(min_length=4, max_length=3000)
    image_urls: str | None = None
    clear_images: bool = False
    priority_tier: int = Field(default=1, ge=1, le=3)
    resolved_message_id: int | None = None
    resolved_question: str | None = None


class PolicyImageUploadRequest(BaseModel):
    image_data_url: str = Field(min_length=20, max_length=12_000_000)
    image_name: str | None = None


class PolicyTierPatchRequest(BaseModel):
    priority_tier: int = Field(ge=1, le=3)


class OrderStatusPatchRequest(BaseModel):
    order_status: str = Field(min_length=2, max_length=32)


class SupportStatusPatchRequest(BaseModel):
    status: str = Field(min_length=2, max_length=32)


class ContextRulesUpdateRequest(BaseModel):
    slang_abbreviations: dict[str, str]
    customer_personas: list[dict[str, Any]]
    synonym_groups: list[list[str]] | None = None


class PromotionUpsertRequest(BaseModel):
    promo_id: str = Field(min_length=2, max_length=64)
    title: str = Field(min_length=2, max_length=250)
    promo_type: str = Field(default="PRODUCT_DISCOUNT", min_length=3, max_length=32)
    discount_kind: str = Field(default="PERCENT", min_length=3, max_length=32)
    discount_value: int = Field(default=0, ge=0)
    max_discount_vnd: int = Field(default=0, ge=0)
    scope_type: str = Field(default="ALL", min_length=3, max_length=24)
    target_values: str = ""
    min_qty: int = Field(default=1, ge=1)
    min_subtotal_vnd: int = Field(default=0, ge=0)
    voucher_code: str = ""
    gift_product_code: str = ""
    gift_qty: int = Field(default=0, ge=0)
    stackable: bool = False
    is_active: bool = True
    start_date: str = ""
    end_date: str = ""
    public_summary: str = ""


class PromotionToggleRequest(BaseModel):
    is_active: bool


async def _merge_orders(storage: Any, sheets: LocalCsvSheetsStore) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for r in sheets.list_orders():
        oid = (r.get("order_id") or "").strip()
        if oid:
            by_id[oid] = dict(r)
    if hasattr(storage, "list_pg_orders"):
        try:
            for r in await storage.list_pg_orders():
                oid = (r.get("order_id") or "").strip()
                if oid and oid not in by_id:
                    by_id[oid] = dict(r)
        except Exception:
            pass
    items = list(by_id.values())
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


async def _merge_support(storage: Any, sheets: LocalCsvSheetsStore) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for r in sheets.list_support_requests():
        sid = (r.get("support_id") or "").strip()
        if sid:
            by_id[sid] = dict(r)
    if hasattr(storage, "list_pg_support"):
        try:
            for r in await storage.list_pg_support():
                sid = (r.get("support_id") or "").strip()
                if sid and sid not in by_id:
                    by_id[sid] = dict(r)
        except Exception:
            pass
    items = list(by_id.values())
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


@admin_router.get("/overview")
async def get_admin_overview(request: Request):
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    cfg = request.app.state.settings

    sessions = await storage.list_admin_sessions(limit=200)
    unanswered = await storage.list_unanswered_questions(limit=200)
    orders = await _merge_orders(storage, sheets)
    supports = await _merge_support(storage, sheets)
    products = sheets.list_products_raw()
    policies = sheets.list_policies_raw()
    promotions = sheets.load_promotions()
    live_promotions = filter_live_promotions(promotions)

    total_questions = sum(int(s.get("user_question_count") or 0) for s in sessions)
    active_takeovers = sum(1 for s in sessions if s.get("human_takeover"))
    attention_sessions = sum(1 for s in sessions if s.get("needs_attention"))
    new_orders = sum(1 for o in orders if (o.get("order_status") or "").upper() in ("NEW", "NEW_FACEBOOK"))
    revenue_vnd = 0
    for o in orders:
        if (o.get("order_status") or "").upper() != "CANCELLED":
            try:
                revenue_vnd += int(float(o.get("total_vnd") or 0))
            except ValueError:
                pass
    open_supports = sum(1 for sp in supports if (sp.get("status") or "").upper() != "RESOLVED")

    tier1_count = sum(1 for p in policies if str(p.get("priority_tier") or "2").strip() == "1")
    tier2_count = sum(1 for p in policies if str(p.get("priority_tier") or "2").strip() == "2")
    tier3_count = sum(1 for p in policies if str(p.get("priority_tier") or "2").strip() == "3")
    pending_sync_orders_count = sum(
        1 for o in orders if str(o.get("sheet_sync_status") or "").strip().upper() in ("PENDING", "FAILED")
    )
    catalog_sync = sheets.compare_seed_vs_runtime() if hasattr(sheets, "compare_seed_vs_runtime") else {"in_sync": True, "total_diffs": 0}
    brain_metrics = summarize_brain_metrics(getattr(request.app.state, "brain_metrics", None))

    return {
        "status": "ok",
        "metrics": {
            "total_sessions": len(sessions),
            "attention_sessions": attention_sessions,
            "active_takeovers": active_takeovers,
            "total_user_questions": total_questions,
            "unanswered_count": len(unanswered),
            "ai_alert_count": len(getattr(request.app.state, "ai_alerts", []) or []),
            "total_orders": len(orders),
            "new_orders": new_orders,
            "pending_sync_orders_count": pending_sync_orders_count,
            "revenue_vnd": revenue_vnd,
            "open_support_count": open_supports,
            "products_count": len(products),
            "out_of_stock_count": sum(1 for p in products if str(p.get("in_stock", "")).upper() != "TRUE"),
            "policies_count": len(policies),
            "promotions_count": len(promotions),
            "active_promotions_count": len(live_promotions),
            "tier1_count": tier1_count,
            "tier2_count": tier2_count,
            "tier3_count": tier3_count,
            "catalog_in_sync": bool(catalog_sync.get("in_sync", True)),
            "catalog_diff_count": int(catalog_sync.get("total_diffs") or 0),
        },
        "brain_metrics": brain_metrics,
        "system": {
            "orchestrator_mode": "n8n_webhook" if cfg.use_n8n_webhook else "local_mvp_engine",
            "storage_mode": storage.mode_label,
        },
    }


@admin_router.get("/sessions")
async def list_sessions_for_admin(request: Request):
    storage = request.app.state.storage
    sessions = await storage.list_admin_sessions(limit=150)
    return {"status": "ok", "sessions": sessions}


@admin_router.get("/sessions/{session_id}")
async def get_session_detail_for_admin(session_id: str, request: Request):
    storage = request.app.state.storage
    meta = await storage.get_session_meta(session_id)
    if not meta:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SESSION_NOT_FOUND", "message": "Không tìm thấy phiên hội thoại."},
        )
    messages = await storage.get_session_history(session_id)
    draft = await storage.get_active_draft(session_id)
    return {
        "status": "ok",
        "session": meta,
        "messages": messages,
        "draft_order": draft,
    }


@admin_router.post("/sessions/{session_id}/takeover")
async def toggle_session_takeover(session_id: str, payload: TakeoverToggleRequest, request: Request):
    storage = request.app.state.storage
    ok = await storage.set_human_takeover(session_id, payload.enabled)
    if not ok:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SESSION_NOT_FOUND", "message": "Không tìm thấy phiên hội thoại."},
        )
    messages = await storage.get_session_history(session_id)
    return {
        "status": "ok",
        "session_id": session_id,
        "human_takeover": payload.enabled,
        "messages": messages,
    }


@admin_router.post("/sessions/{session_id}/reply")
async def send_admin_reply_to_customer(session_id: str, payload: AdminReplyRequest, request: Request):
    storage = request.app.state.storage
    meta = await storage.get_session_meta(session_id)
    if not meta:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SESSION_NOT_FOUND", "message": "Không tìm thấy phiên hội thoại."},
        )
    cleaned = payload.message.strip()
    if not cleaned:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "EMPTY_MESSAGE", "message": "Nội dung phản hồi không được để trống."},
        )

    if payload.enable_takeover and not meta.get("human_takeover"):
        await storage.set_human_takeover(session_id, True)

    inserted = await storage.append_staff_message(session_id, cleaned)
    updated_meta = await storage.get_session_meta(session_id)

    # Nếu phiên này là khách trên Fanpage Facebook Messenger -> bắn tin nhắn trả lời tay của Admin thẳng về Messenger khách!
    fb_delivery: dict[str, Any] | None = None
    cfg = getattr(request.app.state, "settings", None)
    fb_psid = (getattr(request.app.state, "fb_session_psids", None) or {}).get(session_id)
    if not fb_psid and hasattr(storage, "load_session_context"):
        try:
            s_ctx = await storage.load_session_context(session_id)
            if isinstance(s_ctx, dict) and s_ctx.get("fb_psid"):
                fb_psid = str(s_ctx["fb_psid"]).strip()
        except Exception:
            fb_psid = None
    if fb_psid and cfg is not None and (cfg.FB_PAGE_ACCESS_TOKEN or "").strip():
        fb_outbound = [
            {
                "recipient": {"id": fb_psid},
                "messaging_type": "RESPONSE",
                "message": {"text": cleaned},
            }
        ]
        fb_delivery = await send_facebook_messages(
            fb_outbound,
            cfg,
            getattr(request.app.state, "fb_http_client", None),
        )

    return {
        "status": "ok",
        "session": updated_meta,
        "message": inserted,
        "facebook_delivery": fb_delivery,
    }


@admin_router.get("/alerts")
async def list_ai_alerts(request: Request):
    """Những lần Gemini/n8n nghẽn gần đây (mới nhất trước), để nhóm biết chỗ nghẽn."""
    alerts = list(getattr(request.app.state, "ai_alerts", []) or [])
    by_source: dict[str, int] = {}
    for item in alerts:
        by_source[item["source"]] = by_source.get(item["source"], 0) + 1
    return {"status": "ok", "total": len(alerts), "by_source": by_source, "items": alerts}


@admin_router.get("/unanswered")
async def list_unanswered_customer_questions(request: Request):
    storage = request.app.state.storage
    items = await storage.list_unanswered_questions(limit=150)
    return {"status": "ok", "items": items}


@admin_router.post("/unanswered/{message_id}/resolve")
async def resolve_unanswered_customer_question(message_id: int, request: Request):
    storage = request.app.state.storage
    resolved_count = 0
    if hasattr(storage, "mark_question_trained"):
        resolved_count = await storage.mark_question_trained(message_id=message_id)
    return {"status": "ok", "message_id": message_id, "resolved_count": resolved_count}


@admin_router.get("/products")
async def admin_list_products(request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    return {"status": "ok", "products": sheets.list_products_raw()}


@admin_router.post("/products")
async def admin_upsert_product(payload: ProductUpsertRequest, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    data = payload.model_dump(exclude_none=True)
    saved = sheets.upsert_product(data)
    if hasattr(storage, "sync_product_to_pg"):
        try:
            await storage.sync_product_to_pg(saved)
        except Exception:
            pass
    return {"status": "ok", "product": saved}


@admin_router.get("/policies")
async def admin_list_policies(request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    return {"status": "ok", "policies": sheets.list_policies_raw()}


def _normalize_pipe_image_urls(raw: str) -> str:
    seen: list[str] = []
    for part in str(raw or "").replace("\n", "|").split("|"):
        u = part.strip()
        if u and u not in seen:
            seen.append(u)
    return "|".join(seen)


@admin_router.post("/policies/upload-image")
async def admin_upload_policy_image(payload: PolicyImageUploadRequest, request: Request):
    uploads_dir: Path = request.app.state.uploads_dir
    try:
        saved = decode_and_save_customer_image(payload.image_data_url, uploads_dir)
    except ValueError as err:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_IMAGE", "message": str(err)},
        ) from err
    return {
        "status": "ok",
        "url": saved["url"],
        "filename": saved["filename"],
    }


def _infer_product_image_urls_from_text(sheets: LocalCsvSheetsStore, text: str, limit: int = 6) -> list[str]:
    norm_txt = normalize_vn(text or "")
    if not norm_txt:
        return []
    catalog = sheets.load_catalog()
    hits: list[tuple[int, str]] = []
    for prod in catalog.products:
        img = str(prod.get("image_url") or "").strip()
        if not img:
            continue
        p_name = normalize_vn(prod.get("product_name") or "")
        p_code = normalize_vn(prod.get("product_code") or "")
        pos = -1
        if p_name and len(p_name) >= 8 and p_name in norm_txt:
            pos = norm_txt.find(p_name)
        elif p_code and f" {p_code} " in f" {norm_txt} ":
            pos = norm_txt.find(p_code)
        if pos >= 0:
            hits.append((pos, img))
    hits.sort(key=lambda x: x[0])
    urls: list[str] = []
    for _, img in hits:
        if img not in urls:
            urls.append(img)
        if len(urls) >= limit:
            break
    return urls


@admin_router.post("/policies")
async def admin_upsert_policy(payload: PolicyUpsertRequest, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    pid_upper = payload.policy_id.strip().upper()
    existing_pol = next(
        (r for r in sheets.list_policies_raw() if str(r.get("policy_id") or "").strip().upper() == pid_upper),
        None,
    )
    policy_dict = payload.model_dump(
        exclude={"resolved_message_id", "resolved_question", "clear_images"},
        exclude_none=True,
    )

    if payload.clear_images:
        policy_dict["image_urls"] = ""
    elif "image_urls" in policy_dict:
        cleaned_imgs = _normalize_pipe_image_urls(policy_dict["image_urls"])
        if cleaned_imgs:
            policy_dict["image_urls"] = cleaned_imgs
        elif existing_pol is not None and (existing_pol.get("image_urls") or "").strip():
            # Đã có mục cũ có ảnh và truyền rõ image_urls="" -> cho phép xóa ảnh
            policy_dict["image_urls"] = ""
        else:
            # Mục mới tạo mà chưa truyền ảnh -> tự động kế thừa ảnh gốc của lượt chat hoặc ảnh SP nhắc trong văn bản
            policy_dict.pop("image_urls", None)

    if not payload.clear_images and "image_urls" not in policy_dict:
        existing_imgs = (existing_pol.get("image_urls") or "").strip() if existing_pol else ""
        if not existing_imgs:
            inherited: list[str] = []
            if payload.resolved_message_id is not None and hasattr(storage, "get_turn_assistant_image_urls"):
                try:
                    inherited = await storage.get_turn_assistant_image_urls(payload.resolved_message_id)
                except Exception:
                    inherited = []
            if not inherited:
                inherited = _infer_product_image_urls_from_text(
                    sheets, f"{payload.title}\n{payload.content}"
                )
            if inherited:
                policy_dict["image_urls"] = "|".join(inherited)

    saved = sheets.upsert_policy(policy_dict, updated_date=today_str)
    if hasattr(storage, "sync_policy_to_pg"):
        try:
            await storage.sync_policy_to_pg(saved)
        except Exception:
            pass
    resolved_count = 0
    if hasattr(storage, "mark_question_trained"):
        try:
            resolved_count = await storage.mark_question_trained(
                message_id=payload.resolved_message_id,
                question_text=payload.resolved_question or payload.title,
            )
        except Exception:
            pass
    return {"status": "ok", "policy": saved, "resolved_count": resolved_count}


@admin_router.patch("/policies/{policy_id}/tier")
async def admin_change_policy_tier(policy_id: str, payload: PolicyTierPatchRequest, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    updated = sheets.update_policy_tier(policy_id, payload.priority_tier)
    if not updated:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "POLICY_NOT_FOUND", "message": "Không tìm thấy câu hỏi/FAQ cần đổi cấp bậc."},
        )
    if hasattr(storage, "sync_policy_to_pg"):
        try:
            await storage.sync_policy_to_pg(updated)
        except Exception:
            pass
    return {"status": "ok", "policy": updated}


@admin_router.delete("/policies/{policy_id}")
async def admin_delete_policy(policy_id: str, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    deleted = sheets.delete_policy(policy_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "POLICY_NOT_FOUND", "message": "Không tìm thấy mã chính sách/FAQ cần xóa."},
        )
    if hasattr(storage, "delete_policy_from_pg"):
        try:
            await storage.delete_policy_from_pg(policy_id)
        except Exception:
            pass
    return {"status": "ok", "deleted_policy_id": policy_id.upper()}


def _serialize_admin_promotion(raw: dict[str, Any]) -> dict[str, Any]:
    norm = normalize_promotion_row(raw)
    is_live, runtime_status = evaluate_promotion_status(norm)
    return {
        "promo_id": norm["promo_id"],
        "title": norm["title"],
        "promo_type": norm["promo_type"],
        "discount_kind": norm["discount_kind"],
        "discount_value": norm["discount_value"],
        "max_discount_vnd": norm["max_discount_vnd"],
        "scope_type": norm["scope_type"],
        "target_values": norm["target_values"],
        "min_qty": norm["min_qty"],
        "min_subtotal_vnd": norm["min_subtotal_vnd"],
        "voucher_code": norm["voucher_code"],
        "gift_product_code": norm["gift_product_code"],
        "gift_qty": norm["gift_qty"],
        "stackable": norm["stackable"],
        "is_active": norm["is_active"],
        "start_date": norm["start_date"],
        "end_date": norm["end_date"],
        "public_summary": norm["public_summary"],
        "updated_at": norm["updated_at"],
        "is_live": is_live,
        "runtime_status": runtime_status,
    }


@admin_router.get("/promotions")
async def admin_list_promotions(request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    raw_list = sheets.list_promotions_raw()
    return {
        "status": "ok",
        "promotions": [_serialize_admin_promotion(r) for r in raw_list],
    }


@admin_router.post("/promotions")
async def admin_upsert_promotion(payload: PromotionUpsertRequest, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage

    p_type = payload.promo_type.strip().upper()
    if p_type not in VALID_PROMO_TYPES:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_PROMO_TYPE", "message": f"Loại khuyến mãi '{p_type}' không hợp lệ."},
        )
    d_kind = payload.discount_kind.strip().upper()
    if d_kind not in VALID_DISCOUNT_KINDS:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_DISCOUNT_KIND", "message": f"Hình thức giảm '{d_kind}' không hợp lệ."},
        )
    s_type = payload.scope_type.strip().upper()
    if s_type not in VALID_SCOPE_TYPES:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_SCOPE_TYPE", "message": f"Phạm vi áp dụng '{s_type}' không hợp lệ."},
        )
    if d_kind == "PERCENT" and payload.discount_value > 100:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_PERCENT", "message": "Mức giảm phần trăm (%) không được vượt quá 100%."},
        )
    s_date = payload.start_date.strip()[:10]
    e_date = payload.end_date.strip()[:10]
    if len(s_date) == 10 and len(e_date) == 10 and s_date > e_date:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_DATE_RANGE", "message": "Ngày bắt đầu không được lớn hơn ngày kết thúc."},
        )
    if p_type == "VOUCHER" and not payload.voucher_code.strip():
        raise HTTPException(
            status_code=422,
            detail={"error_code": "MISSING_VOUCHER_CODE", "message": "Vui lòng nhập Mã Voucher khách hàng cần gõ."},
        )

    today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    saved = sheets.upsert_promotion(payload.model_dump(), updated_date=today_str)
    if hasattr(storage, "sync_promotion_to_pg"):
        try:
            await storage.sync_promotion_to_pg(saved)
        except Exception:
            pass
    return {"status": "ok", "promotion": _serialize_admin_promotion(saved)}


@admin_router.patch("/promotions/{promo_id}/toggle")
async def admin_toggle_promotion(promo_id: str, payload: PromotionToggleRequest, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    updated = sheets.toggle_promotion(promo_id, payload.is_active, updated_date=today_str)
    if not updated:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "PROMOTION_NOT_FOUND", "message": "Không tìm thấy mã chính sách khuyến mãi."},
        )
    if hasattr(storage, "sync_promotion_to_pg"):
        try:
            await storage.sync_promotion_to_pg(updated)
        except Exception:
            pass
    return {"status": "ok", "promotion": _serialize_admin_promotion(updated)}


@admin_router.delete("/promotions/{promo_id}")
async def admin_delete_promotion(promo_id: str, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    deleted = sheets.delete_promotion(promo_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "PROMOTION_NOT_FOUND", "message": "Không tìm thấy mã chính sách khuyến mãi cần xóa."},
        )
    if hasattr(storage, "delete_promotion_from_pg"):
        try:
            await storage.delete_promotion_from_pg(promo_id)
        except Exception:
            pass
    return {"status": "ok", "deleted_promo_id": promo_id.strip().upper()}


@admin_router.get("/context-rules")
async def admin_get_context_rules():
    return {"status": "ok", "rules": load_context_rules()}


@admin_router.put("/context-rules")
async def admin_update_context_rules(payload: ContextRulesUpdateRequest):
    current = load_context_rules()
    updated = {
        "version": current.get("version", "2.1"),
        "description": current.get(
            "description",
            "Bộ tri thức ngữ cảnh, từ lóng và chân dung khách hàng cho Chatbot AI Siêu thị DT.",
        ),
        "slang_abbreviations": {
            str(k).strip().lower(): str(v).strip()
            for k, v in payload.slang_abbreviations.items()
            if str(k).strip() and str(v).strip()
        },
        "customer_personas": payload.customer_personas,
        "synonym_groups": payload.synonym_groups if payload.synonym_groups is not None else current.get("synonym_groups", []),
    }
    target_path = BASE_DIR / "data" / "ai_training" / "context_rules.json"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    rules_text = json.dumps(updated, ensure_ascii=False, indent=2)
    target_path.write_text(rules_text, encoding="utf-8")
    # Đồng bộ bản gốc seed/ để chỉnh sửa trên admin được commit lên GitHub (giống Policies_FAQ.csv)
    (BASE_DIR / "seed" / "context_rules.json").write_text(rules_text + "\n", encoding="utf-8")
    _CONTEXT_RULES_CACHE["mtime"] = -1.0
    return {"status": "ok", "rules": load_context_rules()}


@admin_router.post("/evaluate-ai")
async def admin_run_ai_context_evaluation(request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    cases_path = resolve_ai_training_file("golden_test_cases.json")
    if not cases_path.exists():
        return {"status": "ok", "passed": 0, "total": 0, "score_percent": 0.0, "details": []}

    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    catalog = sheets.load_catalog()

    with tempfile.TemporaryDirectory() as tmp:
        eval_storage = build_storage("", str(Path(tmp) / "admin_eval.db"))
        await eval_storage.init()
        eval_engine = MvpBusinessEngine(storage=eval_storage, sheets_store=sheets)
        details: list[dict[str, Any]] = []
        passed = 0
        try:
            for tc in cases:
                sid = await eval_storage.create_session(
                    hash_session_token(tc["id"], "admin-eval-secret-key-32-chars-min")
                )
                res = await eval_engine.process_action("chat", sid, {"message": tc["query"]})
                reply = res["reply"]
                state = res["business_state"]

                exp_state = tc.get("expected_state")
                exp_codes = tc.get("expected_codes") or []
                exp_pols = tc.get("expected_policy_ids") or []

                state_ok = (not exp_state) or (state == exp_state)
                reply_lower = reply.lower()
                code_ok = (not exp_codes) or any(
                    c in reply
                    or (
                        catalog.get_by_code(c) is not None
                        and catalog.get_by_code(c)["product_name"].lower() in reply_lower
                    )
                    for c in exp_codes
                )
                pol_ok = True
                if exp_pols:
                    matched_pols = [p["policy_id"] for p in catalog.search_policies(tc["query"], limit=3)]
                    pol_ok = any(pid in matched_pols for pid in exp_pols)

                ok = state_ok and code_ok and pol_ok
                if ok:
                    passed += 1
                details.append(
                    {
                        "id": tc["id"],
                        "category": tc.get("category", ""),
                        "query": tc["query"],
                        "passed": ok,
                        "actual_state": state,
                        "reply_preview": reply[:180],
                    }
                )
        finally:
            await eval_storage.close()

    total = len(cases)
    pct = round((passed / total * 100.0), 1) if total else 0.0
    return {
        "status": "ok",
        "passed": passed,
        "total": total,
        "score_percent": pct,
        "details": details,
    }


@admin_router.get("/orders")
async def admin_list_orders(request: Request):
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    return {"status": "ok", "orders": await _merge_orders(storage, sheets)}


@admin_router.post("/orders/retry-sync")
async def admin_retry_pending_orders_sync(request: Request):
    """Đồng bộ lại các đơn hàng PENDING/FAILED sang Google Sheets và cập nhật trạng thái trong CSDL."""
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    runner = getattr(request.app.state, "order_sheet_sync_runner", None)
    result = sheets.retry_pending_orders_sync(sync_runner=runner)
    if hasattr(storage, "update_order_sheet_sync_status"):
        for oid in result.get("synced_order_ids") or []:
            try:
                await storage.update_order_sheet_sync_status(oid, "SYNCED")
            except Exception:
                pass
        for oid in result.get("failed_order_ids") or []:
            try:
                await storage.update_order_sheet_sync_status(oid, "FAILED")
            except Exception:
                pass
    return {"status": "ok", **result}


@admin_router.get("/data-sync")
async def admin_check_data_sync(request: Request):
    """Đối chiếu sai lệch dữ liệu giữa nguồn gốc seed/*.csv, bản chạy data/sheets/*.csv và đơn chờ đồng bộ."""
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    catalog_diff = sheets.compare_seed_vs_runtime()
    pending_orders = sheets.list_pending_sync_orders()
    return {
        "status": "ok",
        "storage_mode": storage.mode_label,
        "catalog": catalog_diff,
        "pending_sync_orders_count": len(pending_orders),
        "pending_sync_order_ids": [str(o.get("order_id") or "") for o in pending_orders if o.get("order_id")],
    }


@admin_router.post("/data-sync/reconcile")
async def admin_reconcile_data_sync(request: Request):
    """Đồng bộ một chiều từ nguồn gốc duy nhất seed/*.csv sang data/sheets/*.csv và PostgreSQL (nếu bật)."""
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    report = sheets.sync_seed_to_runtime()
    pg_synced = False
    if hasattr(storage, "sync_all_catalog_to_pg"):
        try:
            await storage.sync_all_catalog_to_pg(
                sheets.list_products_raw(),
                sheets.list_policies_raw(),
            )
            pg_synced = True
        except Exception:
            pass
    if hasattr(storage, "sync_all_promotions_to_pg"):
        try:
            await storage.sync_all_promotions_to_pg(sheets.list_promotions_raw())
        except Exception:
            pass
    return {
        "status": "ok",
        "pg_synced": pg_synced,
        "catalog": report,
    }


@admin_router.patch("/orders/{order_id}")
async def admin_update_order_status(order_id: str, payload: OrderStatusPatchRequest, request: Request):
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    csv_ok = sheets.update_order_status(order_id, payload.order_status)
    pg_ok = False
    if hasattr(storage, "update_pg_order_status"):
        try:
            pg_ok = await storage.update_pg_order_status(order_id, payload.order_status)
        except Exception:
            pass
    if not csv_ok and not pg_ok:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ORDER_NOT_FOUND", "message": "Không tìm thấy mã đơn hàng."},
        )
    return {"status": "ok", "order_id": order_id, "order_status": payload.order_status.upper()}


@admin_router.get("/support")
async def admin_list_support(request: Request):
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    return {"status": "ok", "support_requests": await _merge_support(storage, sheets)}


@admin_router.patch("/support/{support_id}")
async def admin_update_support_status(support_id: str, payload: SupportStatusPatchRequest, request: Request):
    storage = request.app.state.storage
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    csv_ok = sheets.update_support_status(support_id, payload.status)
    pg_ok = False
    if hasattr(storage, "update_pg_support_status"):
        try:
            pg_ok = await storage.update_pg_support_status(support_id, payload.status)
        except Exception:
            pass
    if not csv_ok and not pg_ok:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SUPPORT_NOT_FOUND", "message": "Không tìm thấy phiếu hỗ trợ."},
        )
    return {"status": "ok", "support_id": support_id, "ticket_status": payload.status.upper()}


@admin_router.get("/prompt-spec")
async def admin_get_prompt_spec(request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    catalog = sheets.load_catalog()
    sample_prods = catalog.products[:2]
    sample_pols = catalog.policies[:1]
    sample_promos_xml = format_promotions_xml_block(sheets.load_promotions())
    sample_xml = build_xml_input_blocks(
        user_message="Tư vấn quà biếu ông bà kiêng ngọt dưới 300k",
        session_context={
            "active_product_codes": ["DT-YKD70", "DT-YKD70HQ"],
            "active_product_line": "yen_khong_duong",
            "known_needs": {"recipient": "ong_ba", "purpose": "bieu_tang", "dietary": "khong_duong", "budget_max": 300000},
        },
        products=sample_prods,
        policies=sample_pols,
        promotions_xml=sample_promos_xml,
        max_budget_vnd=300_000,
    )
    return {
        "status": "ok",
        "system_prompt": OFFICIAL_DT_SYSTEM_PROMPT,
        "input_blocks": [
            "<tin_nhan_khach>",
            "<lich_su>",
            "<ngu_canh_phien>",
            "<san_pham>",
            "<chinh_sach>",
            "<khuyen_mai>",
            "<ngan_sach>",
            "<don_nhap>",
        ],
        "output_schema": {
            "intent": "consult|draft_update|handoff_create",
            "reply": "...",
            "referenced_codes": [],
            "referenced_policy_ids": [],
            "draft_proposal": None,
            "handoff_reason": None,
        },
        "sample_xml_input": sample_xml,
    }
