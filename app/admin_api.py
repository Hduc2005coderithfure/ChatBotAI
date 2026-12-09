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
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.ai_prompt_spec import OFFICIAL_DT_SYSTEM_PROMPT, build_xml_input_blocks
from app.catalog_lookup import _CONTEXT_RULES_CACHE, load_context_rules
from app.mvp_engine import MvpBusinessEngine
from app.sanitizer import hash_session_token
from app.sheets_store import LocalCsvSheetsStore
from app.storage import VN_TZ, build_storage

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
    image_urls: str = ""
    priority_tier: int = Field(default=1, ge=1, le=3)
    resolved_message_id: int | None = None
    resolved_question: str | None = None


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

    return {
        "status": "ok",
        "metrics": {
            "total_sessions": len(sessions),
            "attention_sessions": attention_sessions,
            "active_takeovers": active_takeovers,
            "total_user_questions": total_questions,
            "unanswered_count": len(unanswered),
            "total_orders": len(orders),
            "new_orders": new_orders,
            "revenue_vnd": revenue_vnd,
            "open_support_count": open_supports,
            "products_count": len(products),
            "out_of_stock_count": sum(1 for p in products if str(p.get("in_stock", "")).upper() != "TRUE"),
            "policies_count": len(policies),
            "tier1_count": tier1_count,
            "tier2_count": tier2_count,
            "tier3_count": tier3_count,
        },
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
    return {
        "status": "ok",
        "session": updated_meta,
        "message": inserted,
    }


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


@admin_router.post("/policies")
async def admin_upsert_policy(payload: PolicyUpsertRequest, request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    storage = request.app.state.storage
    today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    policy_dict = payload.model_dump(exclude={"resolved_message_id", "resolved_question"})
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
    target_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
    _CONTEXT_RULES_CACHE["mtime"] = -1.0
    return {"status": "ok", "rules": load_context_rules()}


@admin_router.post("/evaluate-ai")
async def admin_run_ai_context_evaluation(request: Request):
    sheets: LocalCsvSheetsStore = request.app.state.sheets_store
    cases_path = BASE_DIR / "data" / "ai_training" / "golden_test_cases.json"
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
    sample_xml = build_xml_input_blocks(
        user_message="Tư vấn quà biếu ông bà kiêng ngọt dưới 300k",
        session_context={
            "active_product_codes": ["DT-YKD70", "DT-YKD70HQ"],
            "active_product_line": "yen_khong_duong",
            "known_needs": {"recipient": "ong_ba", "purpose": "bieu_tang", "dietary": "khong_duong", "budget_max": 300000},
        },
        products=sample_prods,
        policies=sample_pols,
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
