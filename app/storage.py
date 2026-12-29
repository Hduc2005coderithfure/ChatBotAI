import asyncio
import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable

UNSHIPPED_EDITABLE_ORDER_STATUSES = frozenset({"NEW", "CONFIRMED", "NEW_FACEBOOK"})

VN_TZ = timezone(timedelta(hours=7))


def now_iso_vn() -> str:
    return datetime.now(VN_TZ).isoformat(timespec="seconds")


def _archive_ended_token_hash(session_id: str, token_hash: str) -> str:
    """Sinh mã lưu trữ 64 ký tự hex cho phiên đã kết thúc để không trùng UNIQUE constraint khi tạo phiên mới."""
    return hashlib.sha256(f"ended:{session_id}:{token_hash}".encode("utf-8")).hexdigest()


def generate_stable_order_id() -> str:
    date_part = datetime.now(VN_TZ).strftime("%Y%m%d")
    rand_part = uuid.uuid4().hex[:6].upper()
    return f"DT-{date_part}-{rand_part}"


def _row_to_draft_dict(row: Any) -> dict[str, Any]:
    items_raw = row["items_json"]
    items = json.loads(items_raw) if isinstance(items_raw, str) else (items_raw or [])
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    subtotal_vnd = int(row["subtotal_vnd"] or 0)
    discount_vnd = (
        int(row["discount_vnd"] or 0)
        if "discount_vnd" in keys and row["discount_vnd"] is not None
        else 0
    )
    voucher_code = row["voucher_code"] if "voucher_code" in keys else None
    promo_raw = row["promotion_json"] if "promotion_json" in keys else None
    if isinstance(promo_raw, str):
        try:
            promo_meta = json.loads(promo_raw) if promo_raw.strip() else {}
        except ValueError:
            promo_meta = {}
    elif isinstance(promo_raw, dict):
        promo_meta = promo_raw
    else:
        promo_meta = {}
    subtotal_after = int(
        promo_meta.get("subtotal_after_discount_vnd", max(0, subtotal_vnd - discount_vnd))
    )
    return {
        "draft_id": str(row["draft_id"]),
        "session_id": str(row["session_id"]),
        "order_id": row["order_id"],
        "version": int(row["version"]),
        "status": row["status"],
        "customer_name": row["customer_name"],
        "customer_phone": row["customer_phone"],
        "shipping_address": row["shipping_address"],
        "items": items,
        "subtotal_vnd": subtotal_vnd,
        "discount_vnd": discount_vnd,
        "subtotal_after_discount_vnd": subtotal_after,
        "voucher_code": voucher_code,
        "promotion_summary": promo_meta.get("promotion_summary"),
        "upsell_hint": promo_meta.get("upsell_hint"),
        "applied_promotions": promo_meta.get("applied_promotions") or [],
        "free_gifts": promo_meta.get("free_gifts") or [],
        "shipping_fee_vnd": int(row["shipping_fee_vnd"]) if row["shipping_fee_vnd"] is not None else None,
        "shipping_fee_note": row["shipping_fee_note"],
        "total_vnd": int(row["total_vnd"] or 0),
        "awaiting_profile_confirmation": bool(promo_meta.get("awaiting_profile_confirmation", False)),
    }


def _public_draft_view(draft: dict[str, Any] | None) -> dict[str, Any] | None:
    if not draft:
        return None
    copy = dict(draft)
    copy.pop("session_id", None)
    return copy


def default_session_context() -> dict[str, Any]:
    return {
        "active_product_codes": [],
        "active_product_line": None,
        "active_format": None,
        "last_product_codes": [],
        "pending_handoff_reason": None,
        "awaiting_expiry_photo": False,
        "awaiting_shipping_location": False,
        "pending_support_id": None,
        "pending_voucher_code": None,
        "pending_cart_choice": None,
        "pending_cart_remove": None,
        "complaint_repeat_count": 0,
        "photo_unclear_count": 0,
        "fb_psid": None,
        "web_visitor_hash": None,
        "awaiting_profile_confirmation": False,
        "profile_declined_in_draft": False,
        "candidate_profile": None,
        "recent_confirmed_order_ids": [],
        "last_order_revision_id": None,
        "pending_post_order_confirm": None,
        "care": {},
        "known_needs": {
            "recipient": None,
            "purpose": None,
            "dietary": None,
            "budget_min": None,
            "budget_max": None,
            "qty": None,
            "shipping_zone": None,
            "shipping_location": None,
        },
    }


def normalize_session_context(raw: Any) -> dict[str, Any]:
    ctx = default_session_context()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        return ctx

    active_codes = [str(c).strip().upper() for c in (raw.get("active_product_codes") or []) if str(c).strip()]
    last_codes = [str(c).strip().upper() for c in (raw.get("last_product_codes") or []) if str(c).strip()]
    if not active_codes and last_codes:
        active_codes = list(last_codes)
    if not last_codes and active_codes:
        last_codes = list(active_codes)
    ctx["active_product_codes"] = list(dict.fromkeys(active_codes))[:6]
    ctx["last_product_codes"] = list(dict.fromkeys(last_codes))[:6]
    for key, count in (("browse_page", 6), ("browse_seen", 256), ("shown_codes", 256), ("elder_browse_seen", 256)):
        if isinstance(raw.get(key), list):
            ctx[key] = [c for c in raw[key][:count] if isinstance(c, str)]
    elder_scope = raw.get("elder_browse_scope")
    if isinstance(elder_scope, list) and len(elder_scope) == 5:
        ctx["elder_browse_scope"] = elder_scope
    line_val = raw.get("active_product_line")
    ctx["active_product_line"] = str(line_val).strip() if line_val else None
    fmt_val = raw.get("active_format")
    ctx["active_format"] = str(fmt_val).strip() if fmt_val else None
    if raw.get("last_product_line_codes"):
        ctx["last_product_line_codes"] = [
            str(c).strip().upper() for c in raw["last_product_line_codes"] if str(c).strip()
        ][:12]
    reason_val = raw.get("pending_handoff_reason")
    ctx["pending_handoff_reason"] = str(reason_val).strip() if reason_val else None
    ctx["awaiting_expiry_photo"] = bool(raw.get("awaiting_expiry_photo", False))
    ctx["awaiting_shipping_location"] = bool(raw.get("awaiting_shipping_location", False))
    sup_val = raw.get("pending_support_id")
    ctx["pending_support_id"] = str(sup_val).strip() if sup_val else None
    pending = raw.get("pending_cart_choice")
    if isinstance(pending, dict) and isinstance(pending.get("codes"), list):
        codes = [c for c in pending["codes"][:6] if isinstance(c, str)]
        qty = pending.get("qty")
        if codes and isinstance(qty, int) and qty > 0:
            ctx["pending_cart_choice"] = {"codes": codes, "qty": qty}
    pending_remove = raw.get("pending_cart_remove")
    if isinstance(pending_remove, dict) and isinstance(pending_remove.get("codes"), list):
        codes = [c for c in pending_remove["codes"] if isinstance(c, str)]
        draft_id, version = pending_remove.get("draft_id"), pending_remove.get("version")
        if codes and isinstance(draft_id, str) and isinstance(version, int):
            ctx["pending_cart_remove"] = {"draft_id": draft_id, "version": version, "codes": codes}
    v_val = raw.get("pending_voucher_code")
    ctx["pending_voucher_code"] = str(v_val).strip().upper() if v_val else None
    try:
        ctx["complaint_repeat_count"] = max(0, int(raw.get("complaint_repeat_count") or 0))
    except (TypeError, ValueError):
        ctx["complaint_repeat_count"] = 0
    try:
        ctx["photo_unclear_count"] = max(0, int(raw.get("photo_unclear_count") or 0))
    except (TypeError, ValueError):
        ctx["photo_unclear_count"] = 0

    psid_val = raw.get("fb_psid")
    ctx["fb_psid"] = str(psid_val).strip() if psid_val else None
    vis_val = raw.get("web_visitor_hash")
    ctx["web_visitor_hash"] = str(vis_val).strip() if vis_val else None
    ctx["awaiting_profile_confirmation"] = bool(raw.get("awaiting_profile_confirmation", False))
    ctx["profile_declined_in_draft"] = bool(raw.get("profile_declined_in_draft", False))
    cand_prof = raw.get("candidate_profile")
    if isinstance(cand_prof, dict) and cand_prof.get("customer_phone"):
        ctx["candidate_profile"] = {
            "customer_id": str(cand_prof.get("customer_id") or "").strip(),
            "customer_name": str(cand_prof.get("customer_name") or "").strip(),
            "customer_phone": str(cand_prof.get("customer_phone") or "").strip(),
            "shipping_address": str(cand_prof.get("shipping_address") or "").strip(),
        }
    rec_orders = raw.get("recent_confirmed_order_ids")
    if isinstance(rec_orders, list):
        ctx["recent_confirmed_order_ids"] = [str(o).strip() for o in rec_orders if str(o).strip()][-15:]
    rev_id = raw.get("last_order_revision_id")
    ctx["last_order_revision_id"] = str(rev_id).strip() if rev_id else None
    pend_po = raw.get("pending_post_order_confirm")
    if isinstance(pend_po, dict) and pend_po.get("action"):
        ctx["pending_post_order_confirm"] = dict(pend_po)
    if isinstance(raw.get("care"), dict):  # tình trạng sức khỏe / sự cố khách đã kể trong phiên
        ctx["care"] = {str(k): v for k, v in raw["care"].items() if isinstance(v, (str, int, bool))}

    raw_needs = raw.get("known_needs")
    if isinstance(raw_needs, dict):
        for key in ("recipient", "child_age", "purpose", "dietary", "shipping_zone", "shipping_location"):
            val = raw_needs.get(key)
            ctx["known_needs"][key] = str(val).strip() if val else None
        for key in ("budget_min", "budget_max", "qty"):
            val = raw_needs.get(key)
            if val is not None and str(val).strip() != "":
                try:
                    ctx["known_needs"][key] = int(val)
                except (TypeError, ValueError):
                    ctx["known_needs"][key] = None
    return ctx


def _compact_bot_reply_for_n8n_memory(bot_reply: str, max_chars: int = 140) -> str:
    cleaned = " ".join(str(bot_reply or "").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    trimmed = cleaned[: max_chars - 1].rsplit(" ", 1)[0].strip()
    return (trimmed or cleaned[: max_chars - 1].strip()) + "…"


class SQLiteFallbackStorage:
    """
    Kho lưu trữ SQLite cục bộ với giao dịch nguyên tử (BEGIN IMMEDIATE) cho kiểm soát
    đơn nháp, khóa đồng thời và khôi phục lịch sử phiên trên Windows 10.
    """

    mode_label = "sqlite_local (Chưa chạy tích hợp thật với PostgreSQL)"

    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    async def init(self) -> None:
        self._init_sync()

    def _init_sync(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                is_processing INTEGER NOT NULL DEFAULT 0,
                session_context_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                last_active_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                client_msg_id TEXT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                business_state TEXT,
                reference_id TEXT,
                images_json TEXT NOT NULL DEFAULT '[]',
                cached_response_json TEXT,
                created_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_msg_dedup
                ON chat_messages(session_id, client_msg_id)
                WHERE client_msg_id IS NOT NULL AND role = 'user';

            CREATE TABLE IF NOT EXISTS draft_orders (
                draft_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                order_id TEXT UNIQUE,
                version INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'COLLECTING',
                customer_name TEXT,
                customer_phone TEXT,
                shipping_address TEXT,
                items_json TEXT NOT NULL DEFAULT '[]',
                subtotal_vnd INTEGER NOT NULL DEFAULT 0,
                discount_vnd INTEGER NOT NULL DEFAULT 0,
                voucher_code TEXT,
                promotion_json TEXT NOT NULL DEFAULT '{}',
                shipping_fee_vnd INTEGER,
                shipping_fee_note TEXT,
                total_vnd INTEGER NOT NULL DEFAULT 0,
                confirmed_at TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dt_orders (
                order_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                session_id TEXT NOT NULL,
                draft_id TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'WEB',
                customer_psid TEXT NOT NULL DEFAULT '',
                customer_name TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                shipping_address TEXT NOT NULL,
                items_summary TEXT NOT NULL,
                items_json TEXT NOT NULL DEFAULT '[]',
                subtotal_vnd INTEGER NOT NULL DEFAULT 0,
                discount_vnd INTEGER NOT NULL DEFAULT 0,
                voucher_code TEXT NOT NULL DEFAULT '',
                shipping_fee_vnd TEXT NOT NULL DEFAULT 'CAN_XAC_NHAN',
                total_vnd INTEGER NOT NULL DEFAULT 0,
                payment_method TEXT NOT NULL DEFAULT 'COD',
                delivery_note TEXT NOT NULL DEFAULT '',
                order_status TEXT NOT NULL DEFAULT 'NEW',
                sheet_sync_status TEXT NOT NULL DEFAULT 'SYNCED',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dt_customers (
                customer_id TEXT PRIMARY KEY,
                customer_phone TEXT NOT NULL UNIQUE,
                customer_name TEXT NOT NULL,
                shipping_address TEXT NOT NULL DEFAULT '',
                shipping_zone TEXT NOT NULL DEFAULT '',
                fb_psid TEXT NOT NULL DEFAULT '',
                web_visitor_hash TEXT NOT NULL DEFAULT '',
                order_count INTEGER NOT NULL DEFAULT 0,
                total_spent_vnd INTEGER NOT NULL DEFAULT 0,
                last_order_id TEXT NOT NULL DEFAULT '',
                last_order_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS dt_order_revisions (
                revision_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT '',
                changed_at TEXT NOT NULL,
                action_type TEXT NOT NULL,
                change_summary TEXT NOT NULL,
                before_json TEXT NOT NULL DEFAULT '{}',
                after_json TEXT NOT NULL DEFAULT '{}',
                undone INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS ai_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                source TEXT NOT NULL,
                code TEXT NOT NULL,
                detail TEXT NOT NULL,
                session_short TEXT NOT NULL DEFAULT '',
                question TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # Tương thích ngược nếu tệp SQLite cũ chưa có cột images_json, human_takeover hoặc cột khuyến mãi
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(chat_messages);").fetchall()]
        if "images_json" not in cols:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN images_json TEXT NOT NULL DEFAULT '[]';")
        sess_cols = [r["name"] for r in conn.execute("PRAGMA table_info(sessions);").fetchall()]
        if "human_takeover" not in sess_cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN human_takeover INTEGER NOT NULL DEFAULT 0;")
        if "session_context_json" not in sess_cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN session_context_json TEXT NOT NULL DEFAULT '{}';")
        draft_cols = [r["name"] for r in conn.execute("PRAGMA table_info(draft_orders);").fetchall()]
        if "discount_vnd" not in draft_cols:
            conn.execute("ALTER TABLE draft_orders ADD COLUMN discount_vnd INTEGER NOT NULL DEFAULT 0;")
        if "voucher_code" not in draft_cols:
            conn.execute("ALTER TABLE draft_orders ADD COLUMN voucher_code TEXT;")
        if "promotion_json" not in draft_cols:
            conn.execute("ALTER TABLE draft_orders ADD COLUMN promotion_json TEXT NOT NULL DEFAULT '{}';")
        conn.execute("UPDATE sessions SET is_processing = 0 WHERE is_processing = 1;")
        conn.commit()
        self._conn = conn

    async def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    async def create_session(self, token_hash: str) -> str:
        assert self._conn is not None
        session_id = str(uuid.uuid4())
        ts = now_iso_vn()
        with self._lock:
            existing = self._conn.execute(
                "SELECT session_id, status FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
            if existing is not None:
                if existing["status"] == "ACTIVE":
                    return str(existing["session_id"])
                old_sid = str(existing["session_id"])
                self._conn.execute(
                    "UPDATE sessions SET token_hash = ?, is_processing = 0, last_active_at = ? WHERE session_id = ?",
                    (_archive_ended_token_hash(old_sid, token_hash), ts, old_sid),
                )
            self._conn.execute(
                """
                INSERT INTO sessions (session_id, token_hash, status, is_processing, created_at, last_active_at)
                VALUES (?, ?, 'ACTIVE', 0, ?, ?)
                """,
                (session_id, token_hash, ts, ts),
            )
            self._conn.commit()
        return session_id

    async def end_session_by_token_hash(self, token_hash: str) -> None:
        assert self._conn is not None
        ts = now_iso_vn()
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchall()
            for r in rows:
                sid = str(r["session_id"])
                archived_hash = _archive_ended_token_hash(sid, token_hash)
                self._conn.execute(
                    "UPDATE sessions SET status = 'ENDED', is_processing = 0, token_hash = ?, last_active_at = ? WHERE session_id = ?",
                    (archived_hash, ts, sid),
                )
            self._conn.commit()

    async def get_session_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        assert self._conn is not None
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id, status, is_processing, human_takeover FROM sessions WHERE token_hash = ? AND status = 'ACTIVE'",
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            return {
                "session_id": row["session_id"],
                "status": row["status"],
                "is_processing": bool(row["is_processing"]),
                "human_takeover": bool(row["human_takeover"]),
            }

    async def get_session_meta(self, session_id: str) -> dict[str, Any] | None:
        assert self._conn is not None
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id, status, is_processing, human_takeover, created_at, last_active_at FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not row:
                return None
            return {
                "session_id": row["session_id"],
                "status": row["status"],
                "is_processing": bool(row["is_processing"]),
                "human_takeover": bool(row["human_takeover"]),
                "created_at": row["created_at"],
                "last_active_at": row["last_active_at"],
            }

    async def get_session_context(self, session_id: str) -> dict[str, Any]:
        assert self._conn is not None
        with self._lock:
            row = self._conn.execute(
                "SELECT session_context_json FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not row:
                return default_session_context()
            return normalize_session_context(row["session_context_json"])

    async def save_session_context(self, session_id: str, context: dict[str, Any]) -> None:
        assert self._conn is not None
        normalized = normalize_session_context(context)
        payload_str = json.dumps(normalized, ensure_ascii=False)
        ts = now_iso_vn()
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET session_context_json = ?, last_active_at = ? WHERE session_id = ?",
                (payload_str, ts, session_id),
            )
            self._conn.commit()

    async def set_human_takeover(self, session_id: str, enabled: bool) -> bool:
        assert self._conn is not None
        ts = now_iso_vn()
        notice = (
            "Nhân viên tư vấn Siêu thị DT đã tham gia hỗ trợ trực tiếp cho anh/chị."
            if enabled
            else "Trợ lý AI Siêu thị DT đã tiếp tục hỗ trợ tự động cho anh/chị."
        )
        with self._lock:
            cur = self._conn.execute(
                "UPDATE sessions SET human_takeover = ?, last_active_at = ? WHERE session_id = ?",
                (1 if enabled else 0, ts, session_id),
            )
            if cur.rowcount == 0:
                self._conn.commit()
                return False
            self._conn.execute(
                """
                INSERT INTO chat_messages (session_id, client_msg_id, role, content, business_state, reference_id, images_json, cached_response_json, created_at)
                VALUES (?, NULL, 'system_notice', ?, ?, NULL, '[]', NULL, ?)
                """,
                (session_id, notice, "TAKEOVER_ON" if enabled else "TAKEOVER_OFF", ts),
            )
            self._conn.commit()
            return True

    async def append_user_only_message(
        self,
        session_id: str,
        user_msg: str,
        client_msg_id: str | None,
        response_payload: dict[str, Any],
        user_images: list[dict[str, Any]] | None = None,
    ) -> None:
        assert self._conn is not None
        ts = now_iso_vn()
        cached_str = json.dumps(response_payload, ensure_ascii=False)
        u_imgs = user_images if user_images is not None else response_payload.get("user_images", [])
        user_images_str = json.dumps(u_imgs, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chat_messages
                    (session_id, client_msg_id, role, content, business_state, reference_id, images_json, cached_response_json, created_at)
                VALUES (?, ?, 'user', ?, 'HUMAN_TAKEOVER_WAITING', NULL, ?, ?, ?)
                """,
                (session_id, client_msg_id, user_msg, user_images_str, cached_str, ts),
            )
            self._conn.execute(
                "UPDATE sessions SET last_active_at = ? WHERE session_id = ?",
                (ts, session_id),
            )
            self._conn.commit()

    async def append_staff_message(self, session_id: str, content: str) -> dict[str, Any]:
        assert self._conn is not None
        ts = now_iso_vn()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO chat_messages
                    (session_id, client_msg_id, role, content, business_state, reference_id, images_json, cached_response_json, created_at)
                VALUES (?, NULL, 'staff', ?, 'STAFF_REPLY', NULL, '[]', NULL, ?)
                """,
                (session_id, content, ts),
            )
            msg_id = int(cur.lastrowid or 0)
            self._conn.execute(
                "UPDATE sessions SET last_active_at = ? WHERE session_id = ?",
                (ts, session_id),
            )
            self._conn.commit()
            return {
                "id": msg_id,
                "role": "staff",
                "content": content,
                "business_state": "STAFF_REPLY",
                "reference_id": None,
                "images": [],
                "created_at": ts,
            }

    async def list_admin_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        assert self._conn is not None
        attention_states = {
            "HANDOFF_SAVED",
            "AWAITING_EXPIRY_PHOTO",
            "CONSULT_MISSING_FIELD",
            "CONSULT_SUGGEST_HANDOFF",
            "CONSULT_NO_BUDGET_MATCH",
            "HUMAN_TAKEOVER_WAITING",
        }
        with self._lock:
            sess_rows = self._conn.execute(
                """
                SELECT session_id, status, human_takeover, created_at, last_active_at
                FROM sessions
                ORDER BY last_active_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for s in sess_rows:
                sid = s["session_id"]
                msgs = self._conn.execute(
                    "SELECT id, role, content, business_state, created_at FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                    (sid,),
                ).fetchall()
                draft_row = self._conn.execute(
                    "SELECT status, order_id, customer_name, customer_phone, total_vnd FROM draft_orders WHERE session_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                user_msgs = [m for m in msgs if m["role"] == "user"]
                last_msg = msgs[-1] if msgs else None
                last_bot = next((m for m in reversed(msgs) if m["role"] in ("assistant", "staff")), None)
                needs_att = bool(s["human_takeover"]) or any(
                    (m["business_state"] or "") in attention_states for m in msgs
                )
                out.append(
                    {
                        "session_id": sid,
                        "status": s["status"],
                        "human_takeover": bool(s["human_takeover"]),
                        "created_at": s["created_at"],
                        "last_active_at": s["last_active_at"],
                        "message_count": len(msgs),
                        "user_question_count": len(user_msgs),
                        "last_user_message": user_msgs[-1]["content"] if user_msgs else "",
                        "last_message_role": last_msg["role"] if last_msg else "",
                        "last_message_preview": (last_msg["content"][:120] if last_msg else ""),
                        "last_business_state": (last_bot["business_state"] if last_bot else "EMPTY"),
                        "needs_attention": needs_att,
                        "draft_status": draft_row["status"] if draft_row else None,
                        "order_id": draft_row["order_id"] if draft_row else None,
                        "customer_name": draft_row["customer_name"] if draft_row else None,
                        "customer_phone": draft_row["customer_phone"] if draft_row else None,
                        "total_vnd": int(draft_row["total_vnd"] or 0) if draft_row else 0,
                    }
                )
            return out

    async def list_unanswered_questions(self, limit: int = 100) -> list[dict[str, Any]]:
        assert self._conn is not None
        gap_states = (
            "CONSULT_MISSING_FIELD",
            "CONSULT_SUGGEST_HANDOFF",
            "CONSULT_NO_BUDGET_MATCH",
            "HANDOFF_SAVED",
        )
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, session_id, role, content, business_state, created_at
                FROM chat_messages
                ORDER BY session_id, id ASC
                """
            ).fetchall()
            gaps: list[dict[str, Any]] = []
            prev_user: sqlite3.Row | None = None
            for r in rows:
                if r["role"] == "user":
                    prev_user = r
                elif r["role"] == "assistant" and prev_user is not None and prev_user["session_id"] == r["session_id"]:
                    if (r["business_state"] or "") in gap_states:
                        gaps.append(
                            {
                                "id": int(prev_user["id"]),
                                "session_id": r["session_id"],
                                "question": prev_user["content"],
                                "bot_reply": r["content"],
                                "business_state": r["business_state"],
                                "created_at": prev_user["created_at"],
                            }
                        )
                    prev_user = None
            gaps.sort(key=lambda x: x["id"], reverse=True)
            return gaps[:limit]

    async def mark_question_trained(
        self,
        message_id: int | None = None,
        question_text: str | None = None,
    ) -> int:
        assert self._conn is not None
        gap_states = {
            "CONSULT_MISSING_FIELD",
            "CONSULT_SUGGEST_HANDOFF",
            "CONSULT_NO_BUDGET_MATCH",
            "HANDOFF_SAVED",
        }
        norm_target = (question_text or "").strip().lower()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, session_id, role, content, business_state FROM chat_messages ORDER BY session_id, id ASC"
            ).fetchall()
            assistant_ids: list[int] = []
            prev_user: sqlite3.Row | None = None
            for r in rows:
                if r["role"] == "user":
                    prev_user = r
                elif r["role"] == "assistant" and prev_user is not None and prev_user["session_id"] == r["session_id"]:
                    if (r["business_state"] or "") in gap_states:
                        id_match = message_id is not None and int(prev_user["id"]) == int(message_id)
                        txt_match = bool(norm_target) and str(prev_user["content"] or "").strip().lower() == norm_target
                        if id_match or txt_match:
                            assistant_ids.append(int(r["id"]))
                    prev_user = None
            for aid in assistant_ids:
                self._conn.execute(
                    "UPDATE chat_messages SET business_state = 'CONSULT_TRAINED' WHERE id = ?",
                    (aid,),
                )
            if assistant_ids:
                self._conn.commit()
            return len(assistant_ids)

    async def get_turn_assistant_image_urls(self, user_message_id: int) -> list[str]:
        assert self._conn is not None
        with self._lock:
            u_row = self._conn.execute(
                "SELECT session_id FROM chat_messages WHERE id = ?",
                (int(user_message_id),),
            ).fetchone()
            if not u_row:
                return []
            follow_rows = self._conn.execute(
                "SELECT role, images_json FROM chat_messages WHERE session_id = ? AND id > ? ORDER BY id ASC LIMIT 6",
                (u_row["session_id"], int(user_message_id)),
            ).fetchall()
            urls: list[str] = []
            for r in follow_rows:
                if r["role"] == "user":
                    break
                if r["role"] == "assistant" and r["images_json"]:
                    try:
                        imgs = json.loads(r["images_json"])
                        if isinstance(imgs, list):
                            for im in imgs:
                                if isinstance(im, dict) and im.get("url") and im.get("category") != "customer_upload":
                                    u = str(im["url"]).strip()
                                    if u and u not in urls:
                                        urls.append(u)
                    except Exception:
                        pass
            return urls

    async def acquire_session_lock(self, session_id: str) -> bool:
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE sessions
                SET is_processing = 1, last_active_at = ?
                WHERE session_id = ? AND status = 'ACTIVE' AND is_processing = 0
                """,
                (now_iso_vn(), session_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    async def release_session_lock(self, session_id: str) -> None:
        assert self._conn is not None
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET is_processing = 0, last_active_at = ? WHERE session_id = ?",
                (now_iso_vn(), session_id),
            )
            self._conn.commit()

    async def find_cached_reply_by_client_msg_id(
        self, session_id: str, client_msg_id: str
    ) -> dict[str, Any] | None:
        assert self._conn is not None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT cached_response_json
                FROM chat_messages
                WHERE session_id = ? AND client_msg_id = ? AND role = 'user'
                """,
                (session_id, client_msg_id),
            ).fetchone()
            if row and row["cached_response_json"]:
                return json.loads(row["cached_response_json"])
            return None

    async def append_turn(
        self,
        session_id: str,
        user_msg: str | None,
        client_msg_id: str | None,
        bot_reply: str,
        business_state: str,
        reference_id: str | None,
        response_payload: dict[str, Any],
        user_images: list[dict[str, Any]] | None = None,
    ) -> None:
        assert self._conn is not None
        ts = now_iso_vn()
        cached_str = json.dumps(response_payload, ensure_ascii=False)
        images_str = json.dumps(response_payload.get("images", []), ensure_ascii=False)
        u_imgs = user_images if user_images is not None else response_payload.get("user_images", [])
        user_images_str = json.dumps(u_imgs, ensure_ascii=False)
        with self._lock:
            if user_msg is not None:
                self._conn.execute(
                    """
                    INSERT INTO chat_messages
                        (session_id, client_msg_id, role, content, business_state, reference_id, images_json, cached_response_json, created_at)
                    VALUES (?, ?, 'user', ?, NULL, NULL, ?, ?, ?)
                    """,
                    (session_id, client_msg_id, user_msg, user_images_str, cached_str, ts),
                )
            self._conn.execute(
                """
                INSERT INTO chat_messages
                    (session_id, client_msg_id, role, content, business_state, reference_id, images_json, cached_response_json, created_at)
                VALUES (?, NULL, 'assistant', ?, ?, ?, ?, NULL, ?)
                """,
                (session_id, bot_reply, business_state, reference_id, images_str, ts),
            )
            self._conn.commit()

    async def get_session_history(self, session_id: str) -> list[dict[str, Any]]:
        assert self._conn is not None
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, role, content, business_state, reference_id, images_json, created_at
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id ASC
                """,
                (session_id,),
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                raw_imgs = d.pop("images_json", "[]")
                d["images"] = json.loads(raw_imgs) if raw_imgs else []
                result.append(d)
            return result

    async def get_active_draft(self, session_id: str) -> dict[str, Any] | None:
        assert self._conn is not None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT *
                FROM draft_orders
                WHERE session_id = ?
                  AND status IN ('COLLECTING', 'READY_TO_CONFIRM', 'CONFIRMING', 'PENDING_VERIFY')
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            return _public_draft_view(_row_to_draft_dict(row)) if row else None

    async def save_or_update_draft(
        self,
        session_id: str,
        *,
        customer_name: str | None,
        customer_phone: str | None,
        shipping_address: str | None,
        items: list[dict[str, Any]],
        subtotal_vnd: int,
        shipping_fee_vnd: int | None,
        shipping_fee_note: str | None,
        total_vnd: int,
        is_ready: bool,
        discount_vnd: int = 0,
        voucher_code: str | None = None,
        promotion_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            assert self._conn is not None
            ts = now_iso_vn()
            items_str = json.dumps(items, ensure_ascii=False)
            promo_str = json.dumps(promotion_meta or {}, ensure_ascii=False)
            new_status = "READY_TO_CONFIRM" if is_ready else "COLLECTING"

            with self._lock:
                existing = self._conn.execute(
                    """
                    SELECT * FROM draft_orders
                    WHERE session_id = ?
                      AND status IN ('COLLECTING', 'READY_TO_CONFIRM', 'PENDING_VERIFY')
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (session_id,),
                ).fetchone()

                if existing is None:
                    draft_id = str(uuid.uuid4())
                    order_id = generate_stable_order_id() if is_ready else None
                    version = 1
                    self._conn.execute(
                        """
                        INSERT INTO draft_orders (
                            draft_id, session_id, order_id, version, status,
                            customer_name, customer_phone, shipping_address,
                            items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                            shipping_fee_vnd, shipping_fee_note, total_vnd, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            draft_id,
                            session_id,
                            order_id,
                            version,
                            new_status,
                            customer_name,
                            customer_phone,
                            shipping_address,
                            items_str,
                            subtotal_vnd,
                            int(discount_vnd or 0),
                            voucher_code,
                            promo_str,
                            shipping_fee_vnd,
                            shipping_fee_note,
                            total_vnd,
                            ts,
                        ),
                    )
                else:
                    draft_id = existing["draft_id"]
                    # Giữ nguyên order_id ổn định nếu đã được cấp trước đó
                    order_id = existing["order_id"] or (generate_stable_order_id() if is_ready else None)
                    version = int(existing["version"]) + 1
                    self._conn.execute(
                        """
                        UPDATE draft_orders SET
                            order_id = ?,
                            version = ?,
                            status = ?,
                            customer_name = ?,
                            customer_phone = ?,
                            shipping_address = ?,
                            items_json = ?,
                            subtotal_vnd = ?,
                            discount_vnd = ?,
                            voucher_code = ?,
                            promotion_json = ?,
                            shipping_fee_vnd = ?,
                            shipping_fee_note = ?,
                            total_vnd = ?,
                            updated_at = ?
                        WHERE draft_id = ?
                        """,
                        (
                            order_id,
                            version,
                            new_status,
                            customer_name,
                            customer_phone,
                            shipping_address,
                            items_str,
                            subtotal_vnd,
                            int(discount_vnd or 0),
                            voucher_code,
                            promo_str,
                            shipping_fee_vnd,
                            shipping_fee_note,
                            total_vnd,
                            ts,
                            draft_id,
                        ),
                    )
                self._conn.commit()
                updated = self._conn.execute(
                    "SELECT * FROM draft_orders WHERE draft_id = ?", (draft_id,)
                ).fetchone()
                return _public_draft_view(_row_to_draft_dict(updated))  # type: ignore[return-value]

        return _op()

    async def begin_confirm_draft(
        self, session_id: str, draft_id: str, expected_version: int
    ) -> tuple[str, dict[str, Any] | None]:
        """
        Kiểm tra nguyên tử quyền sở hữu phiên, trạng thái đơn nháp, version
        và chuyển sang trạng thái khóa CONFIRMING để chống bấm xác nhận 2 lần đồng thời.
        """
        def _op() -> tuple[str, dict[str, Any] | None]:
            assert self._conn is not None
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM draft_orders WHERE draft_id = ?",
                    (draft_id,),
                ).fetchone()
                if row is None:
                    return ("NOT_FOUND", None)
                draft = _row_to_draft_dict(row)
                if draft["session_id"] != session_id:
                    return ("FORBIDDEN", None)
                if draft["status"] == "CONFIRMED":
                    return ("ALREADY_CONFIRMED", _public_draft_view(draft))
                if draft["status"] == "CONFIRMING":
                    return ("CONCURRENT_BUSY", _public_draft_view(draft))
                if draft["status"] == "COLLECTING":
                    return ("INCOMPLETE", _public_draft_view(draft))
                if draft["status"] not in ("READY_TO_CONFIRM", "PENDING_VERIFY"):
                    return ("INVALID_STATE", _public_draft_view(draft))
                if draft["version"] != expected_version:
                    return ("VERSION_MISMATCH", _public_draft_view(draft))

                order_id = draft["order_id"] or generate_stable_order_id()
                self._conn.execute(
                    "UPDATE draft_orders SET status = 'CONFIRMING', order_id = ?, updated_at = ? WHERE draft_id = ?",
                    (order_id, now_iso_vn(), draft_id),
                )
                self._conn.commit()
                draft["status"] = "CONFIRMING"
                draft["order_id"] = order_id
                return ("LOCKED_FOR_CONFIRM", _public_draft_view(draft))

        return _op()

    async def finalize_confirm_draft(
        self,
        draft_id: str,
        new_status: str,
        *,
        updated_items: list[dict[str, Any]] | None = None,
        subtotal_vnd: int | None = None,
        discount_vnd: int | None = None,
        voucher_code: str | None = None,
        clear_voucher_code: bool = False,
        promotion_meta: dict[str, Any] | None = None,
        shipping_fee_vnd: int | None = None,
        shipping_fee_note: str | None = None,
        total_vnd: int | None = None,
        bump_version: bool = False,
    ) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            assert self._conn is not None
            ts = now_iso_vn()
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM draft_orders WHERE draft_id = ?", (draft_id,)
                ).fetchone()
                assert row is not None
                ver = int(row["version"]) + (1 if bump_version else 0)
                items_str = (
                    json.dumps(updated_items, ensure_ascii=False)
                    if updated_items is not None
                    else row["items_json"]
                )
                sub = subtotal_vnd if subtotal_vnd is not None else row["subtotal_vnd"]
                disc = discount_vnd if discount_vnd is not None else int(row["discount_vnd"] or 0)
                v_code = None if clear_voucher_code else (voucher_code if voucher_code is not None else row["voucher_code"])
                promo_str = (
                    json.dumps(promotion_meta, ensure_ascii=False)
                    if promotion_meta is not None
                    else (row["promotion_json"] or "{}")
                )
                ship_fee = shipping_fee_vnd if updated_items is not None else row["shipping_fee_vnd"]
                ship_note = shipping_fee_note if shipping_fee_note is not None else row["shipping_fee_note"]
                tot = total_vnd if total_vnd is not None else row["total_vnd"]
                conf_at = ts if new_status == "CONFIRMED" else row["confirmed_at"]

                self._conn.execute(
                    """
                    UPDATE draft_orders SET
                        version = ?,
                        status = ?,
                        items_json = ?,
                        subtotal_vnd = ?,
                        discount_vnd = ?,
                        voucher_code = ?,
                        promotion_json = ?,
                        shipping_fee_vnd = ?,
                        shipping_fee_note = ?,
                        total_vnd = ?,
                        confirmed_at = ?,
                        updated_at = ?
                    WHERE draft_id = ?
                    """,
                    (ver, new_status, items_str, sub, disc, v_code, promo_str, ship_fee, ship_note, tot, conf_at, ts, draft_id),
                )
                self._conn.commit()
                after = self._conn.execute(
                    "SELECT * FROM draft_orders WHERE draft_id = ?", (draft_id,)
                ).fetchone()
                return _public_draft_view(_row_to_draft_dict(after))  # type: ignore[return-value]

        return _op()

    async def cancel_active_draft(self, session_id: str) -> dict[str, Any] | None:
        """Hủy đơn nháp đang thu thập / sẵn sàng xác nhận (chuyển sang CANCELLED, không đụng đơn CONFIRMED/CONFIRMING)."""
        def _op() -> dict[str, Any] | None:
            assert self._conn is not None
            ts = now_iso_vn()
            with self._lock:
                row = self._conn.execute(
                    """
                    SELECT *
                    FROM draft_orders
                    WHERE session_id = ?
                      AND status IN ('COLLECTING', 'READY_TO_CONFIRM')
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (session_id,),
                ).fetchone()
                if not row:
                    return None
                draft_id = row["draft_id"]
                self._conn.execute(
                    "UPDATE draft_orders SET status = 'CANCELLED', updated_at = ? WHERE draft_id = ?",
                    (ts, draft_id),
                )
                self._conn.commit()
                cancelled = _row_to_draft_dict(row)
                cancelled["status"] = "CANCELLED"
                return _public_draft_view(cancelled)

        return _op()

    async def sync_draft_view(self, session_id: str, draft: dict[str, Any] | None) -> None:
        if not draft or not draft.get("draft_id"):
            return

        def _op() -> None:
            assert self._conn is not None
            ts = now_iso_vn()
            items_str = json.dumps(draft.get("items", []), ensure_ascii=False)
            disc_vnd = int(draft.get("discount_vnd", 0) or 0)
            v_code = draft.get("voucher_code")
            promo_meta = {
                "subtotal_after_discount_vnd": int(
                    draft.get("subtotal_after_discount_vnd", max(0, int(draft.get("subtotal_vnd", 0)) - disc_vnd))
                ),
                "promotion_summary": draft.get("promotion_summary"),
                "upsell_hint": draft.get("upsell_hint"),
                "applied_promotions": draft.get("applied_promotions") or [],
                "free_gifts": draft.get("free_gifts") or [],
                "awaiting_profile_confirmation": bool(draft.get("awaiting_profile_confirmation", False)),
            }
            promo_str = json.dumps(promo_meta, ensure_ascii=False)
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO draft_orders (
                        draft_id, session_id, order_id, version, status,
                        customer_name, customer_phone, shipping_address,
                        items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                        shipping_fee_vnd, shipping_fee_note, total_vnd, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(draft_id) DO UPDATE SET
                        order_id = excluded.order_id,
                        version = excluded.version,
                        status = excluded.status,
                        customer_name = excluded.customer_name,
                        customer_phone = excluded.customer_phone,
                        shipping_address = excluded.shipping_address,
                        items_json = excluded.items_json,
                        subtotal_vnd = excluded.subtotal_vnd,
                        discount_vnd = excluded.discount_vnd,
                        voucher_code = excluded.voucher_code,
                        promotion_json = excluded.promotion_json,
                        shipping_fee_vnd = excluded.shipping_fee_vnd,
                        shipping_fee_note = excluded.shipping_fee_note,
                        total_vnd = excluded.total_vnd,
                        updated_at = excluded.updated_at
                    """,
                    (
                        draft["draft_id"],
                        session_id,
                        draft.get("order_id"),
                        int(draft.get("version", 1)),
                        draft.get("status", "COLLECTING"),
                        draft.get("customer_name"),
                        draft.get("customer_phone"),
                        draft.get("shipping_address"),
                        items_str,
                        int(draft.get("subtotal_vnd", 0)),
                        disc_vnd,
                        v_code,
                        promo_str,
                        draft.get("shipping_fee_vnd"),
                        draft.get("shipping_fee_note"),
                        int(draft.get("total_vnd", 0)),
                        ts,
                    ),
                )
                self._conn.commit()

        _op()

    def _row_to_order_record(self, row: Any) -> dict[str, Any]:
        items_raw = row["items_json"]
        items = json.loads(items_raw) if isinstance(items_raw, str) and items_raw.strip() else (items_raw if isinstance(items_raw, list) else [])
        return {
            "order_id": str(row["order_id"]),
            "created_at": str(row["created_at"]),
            "session_id": str(row["session_id"]),
            "draft_id": str(row["draft_id"]),
            "channel": str(row["channel"] or "WEB"),
            "customer_psid": str(row["customer_psid"] or ""),
            "customer_name": str(row["customer_name"] or ""),
            "customer_phone": str(row["customer_phone"] or ""),
            "shipping_address": str(row["shipping_address"] or ""),
            "items_summary": str(row["items_summary"] or ""),
            "items_json": json.dumps(items, ensure_ascii=False),
            "items": items,
            "subtotal_vnd": int(row["subtotal_vnd"] or 0),
            "discount_vnd": int(row["discount_vnd"] or 0),
            "voucher_code": str(row["voucher_code"] or ""),
            "shipping_fee_vnd": str(row["shipping_fee_vnd"] or "CAN_XAC_NHAN"),
            "total_vnd": int(row["total_vnd"] or 0),
            "payment_method": str(row["payment_method"] or "COD"),
            "delivery_note": str(row["delivery_note"] or ""),
            "order_status": str(row["order_status"] or "NEW").upper(),
            "sheet_sync_status": str(row["sheet_sync_status"] or "SYNCED"),
            "updated_at": str(row["updated_at"] or row["created_at"]),
        }

    async def upsert_confirmed_order_record(self, order_row: dict[str, Any]) -> dict[str, Any]:
        assert self._conn is not None
        ts = now_iso_vn()
        items_val = order_row.get("items_json", "[]")
        if not isinstance(items_val, str):
            items_val = json.dumps(items_val or [], ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dt_orders (
                    order_id, created_at, session_id, draft_id, channel, customer_psid,
                    customer_name, customer_phone, shipping_address, items_summary, items_json,
                    subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                    payment_method, delivery_note, order_status, sheet_sync_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    customer_name = excluded.customer_name,
                    customer_phone = excluded.customer_phone,
                    shipping_address = excluded.shipping_address,
                    items_summary = excluded.items_summary,
                    items_json = excluded.items_json,
                    subtotal_vnd = excluded.subtotal_vnd,
                    discount_vnd = excluded.discount_vnd,
                    voucher_code = excluded.voucher_code,
                    shipping_fee_vnd = excluded.shipping_fee_vnd,
                    total_vnd = excluded.total_vnd,
                    payment_method = excluded.payment_method,
                    delivery_note = excluded.delivery_note,
                    order_status = excluded.order_status,
                    sheet_sync_status = excluded.sheet_sync_status,
                    updated_at = excluded.updated_at
                """,
                (
                    str(order_row["order_id"]).strip(),
                    str(order_row.get("created_at") or ts),
                    str(order_row.get("session_id") or ""),
                    str(order_row.get("draft_id") or ""),
                    str(order_row.get("channel") or "WEB"),
                    str(order_row.get("customer_psid") or ""),
                    str(order_row.get("customer_name") or ""),
                    str(order_row.get("customer_phone") or ""),
                    str(order_row.get("shipping_address") or ""),
                    str(order_row.get("items_summary") or ""),
                    items_val,
                    int(order_row.get("subtotal_vnd") or 0),
                    int(order_row.get("discount_vnd") or 0),
                    str(order_row.get("voucher_code") or ""),
                    str(order_row.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
                    int(order_row.get("total_vnd") or 0),
                    str(order_row.get("payment_method") or "COD").upper(),
                    str(order_row.get("delivery_note") or ""),
                    str(order_row.get("order_status") or "NEW").upper(),
                    str(order_row.get("sheet_sync_status") or "SYNCED"),
                    str(order_row.get("updated_at") or ts),
                ),
            )
            self._conn.commit()
            saved = self._conn.execute(
                "SELECT * FROM dt_orders WHERE order_id = ?",
                (str(order_row["order_id"]).strip(),),
            ).fetchone()
            return self._row_to_order_record(saved)

    async def get_confirmed_order_by_id(self, order_id: str) -> dict[str, Any] | None:
        assert self._conn is not None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM dt_orders WHERE order_id = ?",
                (str(order_id or "").strip(),),
            ).fetchone()
            return self._row_to_order_record(row) if row else None

    async def list_session_confirmed_orders(
        self,
        session_id: str,
        *,
        customer_phone: str | None = None,
        fb_psid: str | None = None,
    ) -> list[dict[str, Any]]:
        assert self._conn is not None
        clauses = ["session_id = ?"]
        params: list[Any] = [session_id]
        if customer_phone and customer_phone.strip():
            clauses.append("customer_phone = ?")
            params.append(customer_phone.strip())
        if fb_psid and fb_psid.strip():
            clauses.append("(customer_psid <> '' AND customer_psid = ?)")
            params.append(fb_psid.strip())
        sql = f"SELECT * FROM dt_orders WHERE ({' OR '.join(clauses)}) ORDER BY created_at DESC LIMIT 20"
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
            return [self._row_to_order_record(r) for r in rows]

    async def list_pg_orders(self) -> list[dict[str, Any]]:
        assert self._conn is not None
        with self._lock:
            rows = self._conn.execute("SELECT * FROM dt_orders ORDER BY created_at DESC").fetchall()
            out = []
            for r in rows:
                d = self._row_to_order_record(r)
                d.pop("items", None)
                d["subtotal_vnd"] = str(d["subtotal_vnd"])
                d["discount_vnd"] = str(d["discount_vnd"])
                d["total_vnd"] = str(d["total_vnd"])
                out.append(d)
            return out

    async def update_pg_order_status(self, order_id: str, new_status: str) -> bool:
        assert self._conn is not None
        ts = now_iso_vn()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE dt_orders SET order_status = ?, updated_at = ? WHERE order_id = ?",
                (new_status.strip().upper(), ts, order_id.strip()),
            )
            self._conn.commit()
            return cur.rowcount > 0

    async def atomic_mutate_confirmed_order(
        self,
        *,
        order_id: str,
        session_id: str,
        action_type: str,
        change_summary: str,
        mutator_fn: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        """
        Atomic State Guard: Kiểm tra trạng thái đơn ngay trong khóa giao dịch DB trước khi sửa.
        Nếu đơn đã sang PACKING/SHIPPING/COMPLETED/CANCELLED thì chặn sửa tự động.
        Lưu snapshot trước & sau vào dt_order_revisions để hỗ trợ Hoàn tác 1 chạm & Audit Log.
        """
        assert self._conn is not None
        ts = now_iso_vn()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM dt_orders WHERE order_id = ?",
                (order_id.strip(),),
            ).fetchone()
            if row is None:
                return ("NOT_FOUND", None, None)
            before_rec = self._row_to_order_record(row)
            if before_rec["order_status"] not in UNSHIPPED_EDITABLE_ORDER_STATUSES:
                return ("LOCKED_WAREHOUSE", before_rec, None)

            after_rec = mutator_fn(dict(before_rec))
            after_items_val = after_rec.get("items_json", "[]")
            if not isinstance(after_items_val, str):
                after_items_val = json.dumps(after_items_val or [], ensure_ascii=False)
            elif isinstance(after_rec.get("items"), list):
                after_items_val = json.dumps(after_rec["items"], ensure_ascii=False)
            after_rec["items_json"] = after_items_val
            after_rec["updated_at"] = ts

            self._conn.execute(
                """
                UPDATE dt_orders SET
                    customer_name = ?,
                    customer_phone = ?,
                    shipping_address = ?,
                    items_summary = ?,
                    items_json = ?,
                    subtotal_vnd = ?,
                    discount_vnd = ?,
                    voucher_code = ?,
                    shipping_fee_vnd = ?,
                    total_vnd = ?,
                    payment_method = ?,
                    delivery_note = ?,
                    order_status = ?,
                    updated_at = ?
                WHERE order_id = ?
                """,
                (
                    str(after_rec.get("customer_name") or ""),
                    str(after_rec.get("customer_phone") or ""),
                    str(after_rec.get("shipping_address") or ""),
                    str(after_rec.get("items_summary") or ""),
                    after_items_val,
                    int(after_rec.get("subtotal_vnd") or 0),
                    int(after_rec.get("discount_vnd") or 0),
                    str(after_rec.get("voucher_code") or ""),
                    str(after_rec.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
                    int(after_rec.get("total_vnd") or 0),
                    str(after_rec.get("payment_method") or "COD").upper(),
                    str(after_rec.get("delivery_note") or ""),
                    str(after_rec.get("order_status") or "NEW").upper(),
                    ts,
                    order_id.strip(),
                ),
            )
            rev_id = f"REV-{uuid.uuid4().hex[:10].upper()}"
            self._conn.execute(
                """
                INSERT INTO dt_order_revisions (
                    revision_id, order_id, session_id, changed_at, action_type,
                    change_summary, before_json, after_json, undone
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    rev_id,
                    order_id.strip(),
                    session_id,
                    ts,
                    action_type,
                    change_summary,
                    json.dumps(before_rec, ensure_ascii=False),
                    json.dumps(after_rec, ensure_ascii=False),
                ),
            )
            self._conn.commit()
            refreshed = self._conn.execute(
                "SELECT * FROM dt_orders WHERE order_id = ?",
                (order_id.strip(),),
            ).fetchone()
            return ("UPDATED", self._row_to_order_record(refreshed), rev_id)

    async def atomic_undo_order_revision(
        self, revision_id: str
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        assert self._conn is not None
        ts = now_iso_vn()
        with self._lock:
            rev = self._conn.execute(
                "SELECT * FROM dt_order_revisions WHERE revision_id = ?",
                (revision_id.strip(),),
            ).fetchone()
            if rev is None:
                return ("NOT_FOUND", None, None)
            if bool(rev["undone"]):
                return ("ALREADY_UNDONE", None, None)
            oid = str(rev["order_id"])
            ord_row = self._conn.execute(
                "SELECT * FROM dt_orders WHERE order_id = ?",
                (oid,),
            ).fetchone()
            if ord_row is None:
                return ("NOT_FOUND", None, None)
            curr_ord = self._row_to_order_record(ord_row)
            if curr_ord["order_status"] not in UNSHIPPED_EDITABLE_ORDER_STATUSES:
                return ("LOCKED_WAREHOUSE", curr_ord, None)

            before_rec = json.loads(rev["before_json"]) if isinstance(rev["before_json"], str) else dict(rev["before_json"])
            b_items = before_rec.get("items_json", "[]")
            if not isinstance(b_items, str):
                b_items = json.dumps(b_items or [], ensure_ascii=False)
            self._conn.execute(
                """
                UPDATE dt_orders SET
                    customer_name = ?,
                    customer_phone = ?,
                    shipping_address = ?,
                    items_summary = ?,
                    items_json = ?,
                    subtotal_vnd = ?,
                    discount_vnd = ?,
                    voucher_code = ?,
                    shipping_fee_vnd = ?,
                    total_vnd = ?,
                    payment_method = ?,
                    delivery_note = ?,
                    order_status = ?,
                    updated_at = ?
                WHERE order_id = ?
                """,
                (
                    str(before_rec.get("customer_name") or ""),
                    str(before_rec.get("customer_phone") or ""),
                    str(before_rec.get("shipping_address") or ""),
                    str(before_rec.get("items_summary") or ""),
                    b_items,
                    int(before_rec.get("subtotal_vnd") or 0),
                    int(before_rec.get("discount_vnd") or 0),
                    str(before_rec.get("voucher_code") or ""),
                    str(before_rec.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
                    int(before_rec.get("total_vnd") or 0),
                    str(before_rec.get("payment_method") or "COD").upper(),
                    str(before_rec.get("delivery_note") or ""),
                    str(before_rec.get("order_status") or "NEW").upper(),
                    ts,
                    oid,
                ),
            )
            self._conn.execute(
                "UPDATE dt_order_revisions SET undone = 1 WHERE revision_id = ?",
                (revision_id.strip(),),
            )
            self._conn.commit()
            restored = self._conn.execute("SELECT * FROM dt_orders WHERE order_id = ?", (oid,)).fetchone()
            rev_info = {
                "revision_id": str(rev["revision_id"]),
                "order_id": oid,
                "action_type": str(rev["action_type"]),
                "change_summary": str(rev["change_summary"]),
            }
            return ("UNDONE", self._row_to_order_record(restored), rev_info)

    async def list_order_revisions(self, order_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        assert self._conn is not None
        with self._lock:
            if order_id and order_id.strip():
                rows = self._conn.execute(
                    "SELECT * FROM dt_order_revisions WHERE order_id = ? ORDER BY changed_at DESC LIMIT ?",
                    (order_id.strip(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM dt_order_revisions ORDER BY changed_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "revision_id": str(r["revision_id"]),
                    "order_id": str(r["order_id"]),
                    "session_id": str(r["session_id"]),
                    "changed_at": str(r["changed_at"]),
                    "action_type": str(r["action_type"]),
                    "change_summary": str(r["change_summary"]),
                    "undone": bool(r["undone"]),
                }
                for r in rows
            ]

    async def upsert_customer_profile(
        self,
        *,
        customer_phone: str,
        customer_name: str,
        shipping_address: str,
        shipping_zone: str = "",
        fb_psid: str = "",
        web_visitor_hash: str = "",
        last_order_id: str = "",
        order_total_delta_vnd: int = 0,
        order_count_delta: int = 0,
    ) -> dict[str, Any]:
        assert self._conn is not None
        phone = str(customer_phone or "").strip()
        ts = now_iso_vn()
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM dt_customers WHERE customer_phone = ?",
                (phone,),
            ).fetchone()
            if existing is None:
                cid = f"CUS-{phone[-4:]}-{uuid.uuid4().hex[:4].upper()}"
                cnt = max(0, int(order_count_delta))
                spent = max(0, int(order_total_delta_vnd))
                last_oid = last_order_id or ""
                last_at = ts if last_order_id else ""
                self._conn.execute(
                    """
                    INSERT INTO dt_customers (
                        customer_id, customer_phone, customer_name, shipping_address,
                        shipping_zone, fb_psid, web_visitor_hash, order_count,
                        total_spent_vnd, last_order_id, last_order_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        phone,
                        customer_name.strip(),
                        shipping_address.strip(),
                        shipping_zone.strip(),
                        fb_psid.strip(),
                        web_visitor_hash.strip(),
                        cnt,
                        spent,
                        last_oid,
                        last_at,
                        ts,
                    ),
                )
            else:
                cid = str(existing["customer_id"])
                new_name = customer_name.strip() or str(existing["customer_name"])
                new_addr = shipping_address.strip() or str(existing["shipping_address"])
                new_zone = shipping_zone.strip() or str(existing["shipping_zone"])
                new_psid = fb_psid.strip() or str(existing["fb_psid"])
                new_vis = web_visitor_hash.strip() or str(existing["web_visitor_hash"])
                cnt = max(0, int(existing["order_count"] or 0) + int(order_count_delta))
                spent = max(0, int(existing["total_spent_vnd"] or 0) + int(order_total_delta_vnd))
                last_oid = last_order_id.strip() or str(existing["last_order_id"] or "")
                last_at = ts if last_order_id else str(existing["last_order_at"] or "")
                self._conn.execute(
                    """
                    UPDATE dt_customers SET
                        customer_name = ?,
                        shipping_address = ?,
                        shipping_zone = ?,
                        fb_psid = ?,
                        web_visitor_hash = ?,
                        order_count = ?,
                        total_spent_vnd = ?,
                        last_order_id = ?,
                        last_order_at = ?,
                        updated_at = ?
                    WHERE customer_phone = ?
                    """,
                    (
                        new_name,
                        new_addr,
                        new_zone,
                        new_psid,
                        new_vis,
                        cnt,
                        spent,
                        last_oid,
                        last_at,
                        ts,
                        phone,
                    ),
                )
            if web_visitor_hash.strip():
                self._conn.execute(
                    "UPDATE dt_customers SET web_visitor_hash = '' WHERE web_visitor_hash = ? AND customer_phone <> ?",
                    (web_visitor_hash.strip(), phone),
                )
            if fb_psid.strip():
                self._conn.execute(
                    "UPDATE dt_customers SET fb_psid = '' WHERE fb_psid = ? AND customer_phone <> ?",
                    (fb_psid.strip(), phone),
                )
            self._conn.commit()
            saved = self._conn.execute("SELECT * FROM dt_customers WHERE customer_phone = ?", (phone,)).fetchone()
            return dict(saved)

    async def find_customer_profile(
        self,
        *,
        customer_phone: str | None = None,
        fb_psid: str | None = None,
        web_visitor_hash: str | None = None,
    ) -> dict[str, Any] | None:
        assert self._conn is not None
        with self._lock:
            if customer_phone and customer_phone.strip():
                r = self._conn.execute(
                    "SELECT * FROM dt_customers WHERE customer_phone = ?",
                    (customer_phone.strip(),),
                ).fetchone()
                if r:
                    return dict(r)
            if fb_psid and fb_psid.strip():
                r = self._conn.execute(
                    "SELECT * FROM dt_customers WHERE fb_psid = ? ORDER BY updated_at DESC LIMIT 1",
                    (fb_psid.strip(),),
                ).fetchone()
                if r:
                    return dict(r)
            if web_visitor_hash and web_visitor_hash.strip():
                r = self._conn.execute(
                    "SELECT * FROM dt_customers WHERE web_visitor_hash = ? ORDER BY updated_at DESC LIMIT 1",
                    (web_visitor_hash.strip(),),
                ).fetchone()
                if r:
                    return dict(r)
        return None

    async def unlink_visitor_from_customer(self, web_visitor_hash: str) -> None:
        if not web_visitor_hash or not web_visitor_hash.strip():
            return
        assert self._conn is not None
        with self._lock:
            self._conn.execute(
                "UPDATE dt_customers SET web_visitor_hash = '' WHERE web_visitor_hash = ?",
                (web_visitor_hash.strip(),),
            )
            self._conn.commit()

    async def list_customers_db(self) -> list[dict[str, Any]]:
        assert self._conn is not None
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dt_customers ORDER BY updated_at DESC, order_count DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    async def update_order_sheet_sync_status(self, order_id: str, sync_status: str) -> bool:
        target = str(order_id or "").strip()
        if not target:
            return False
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(
                "UPDATE dt_orders SET sheet_sync_status = ?, updated_at = ? WHERE order_id = ?",
                (str(sync_status or "SYNCED").strip().upper(), now_iso_vn(), target),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def save_ai_alert_sync(self, alert: dict[str, Any]) -> None:
        if self._conn is None:
            return
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ai_alerts (created_at, source, code, detail, session_short, question)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(alert.get("at") or now_iso_vn()),
                    str(alert.get("source") or "unknown")[:32],
                    str(alert.get("code") or "UNKNOWN")[:64],
                    str(alert.get("detail") or "")[:500],
                    str(alert.get("session") or "")[:32],
                    str(alert.get("question") or "")[:200],
                ),
            )
            self._conn.execute(
                "DELETE FROM ai_alerts WHERE id NOT IN (SELECT id FROM ai_alerts ORDER BY id DESC LIMIT 200)"
            )
            self._conn.commit()

    async def save_ai_alert(self, alert: dict[str, Any]) -> None:
        self.save_ai_alert_sync(alert)

    async def list_ai_alerts(self, limit: int = 100) -> list[dict[str, Any]]:
        assert self._conn is not None
        safe_limit = max(1, min(int(limit or 100), 200))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT created_at, source, code, detail, session_short, question
                FROM ai_alerts
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [
            {
                "at": str(r["created_at"]),
                "source": str(r["source"]),
                "code": str(r["code"]),
                "detail": str(r["detail"]),
                "session": str(r["session_short"]),
                "question": str(r["question"]),
            }
            for r in rows
        ]


class PostgresStorage:
    """
    Kho lưu trữ PostgreSQL chính thức dùng SELECT ... FOR UPDATE cho kiểm soát đồng thời đơn nháp.
    """

    mode_label = "postgresql"

    def __init__(self, database_url: str, sql_init_path: str = "sql/001_init_schema.sql") -> None:
        self.database_url = database_url
        self.sql_init_path = Path(sql_init_path)
        self._pool: Any = None

    async def init(self) -> None:
        def _init_pool() -> None:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            self._pool = ConnectionPool(
                conninfo=self.database_url,
                min_size=1,
                max_size=10,
                kwargs={"row_factory": dict_row, "autocommit": False},
                open=True,
            )
            with self._pool.connection() as conn:
                conn.execute("SET lock_timeout = '2s';")
                if self.sql_init_path.exists():
                    sql_text = self.sql_init_path.read_text(encoding="utf-8")
                    conn.execute(sql_text)
                sql_002 = self.sql_init_path.parent / "002_facebook_catalog_tables.sql"
                if sql_002.exists():
                    conn.execute(sql_002.read_text(encoding="utf-8"))
                conn.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS human_takeover BOOLEAN NOT NULL DEFAULT FALSE;")
                conn.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS session_context_json JSONB NOT NULL DEFAULT '{}'::jsonb;")
                conn.execute("ALTER TABLE draft_orders ADD COLUMN IF NOT EXISTS discount_vnd BIGINT NOT NULL DEFAULT 0;")
                conn.execute("ALTER TABLE draft_orders ADD COLUMN IF NOT EXISTS voucher_code VARCHAR(48);")
                conn.execute("ALTER TABLE draft_orders ADD COLUMN IF NOT EXISTS promotion_json JSONB NOT NULL DEFAULT '{}'::jsonb;")
                conn.execute("ALTER TABLE dt_policies_faq ADD COLUMN IF NOT EXISTS priority_tier INTEGER NOT NULL DEFAULT 2;")
                conn.execute("ALTER TABLE dt_policies_faq ADD COLUMN IF NOT EXISTS hit_count INTEGER NOT NULL DEFAULT 0;")
                conn.execute("ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS discount_vnd BIGINT NOT NULL DEFAULT 0;")
                conn.execute("ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS voucher_code VARCHAR(48) NOT NULL DEFAULT '';")
                conn.execute("ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS payment_method VARCHAR(32) NOT NULL DEFAULT 'COD';")
                conn.execute("ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS delivery_note TEXT NOT NULL DEFAULT '';")
                conn.execute("ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS sheet_sync_status VARCHAR(24) NOT NULL DEFAULT 'SYNCED';")
                conn.execute("ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ai_alerts (
                        id BIGSERIAL PRIMARY KEY,
                        created_at TEXT NOT NULL,
                        source VARCHAR(32) NOT NULL,
                        code VARCHAR(64) NOT NULL,
                        detail TEXT NOT NULL,
                        session_short VARCHAR(32) NOT NULL DEFAULT '',
                        question TEXT NOT NULL DEFAULT ''
                    );
                    """
                )
                chk = conn.execute(
                    "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE conname = 'chat_messages_role_check'"
                ).fetchone()
                if not chk or "staff" not in str(chk.get("def") or ""):
                    conn.execute("ALTER TABLE chat_messages DROP CONSTRAINT IF EXISTS chat_messages_role_check;")
                    conn.execute(
                        "ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_role_check CHECK (role IN ('user', 'assistant', 'staff', 'system_notice'));"
                    )
                conn.execute("UPDATE sessions SET is_processing = FALSE WHERE is_processing = TRUE;")
                conn.execute("SET lock_timeout = '0';")
                conn.commit()

        await asyncio.to_thread(_init_pool)

    async def close(self) -> None:
        if self._pool is not None:
            await asyncio.to_thread(self._pool.close, 1.5)
            self._pool = None

    async def create_session(self, token_hash: str) -> str:
        def _op() -> str:
            session_id = str(uuid.uuid4())
            with self._pool.connection() as conn:
                existing = conn.execute(
                    "SELECT session_id::text AS session_id, status FROM sessions WHERE token_hash = %s FOR UPDATE",
                    (token_hash,),
                ).fetchone()
                if existing is not None:
                    if existing["status"] == "ACTIVE":
                        conn.commit()
                        return str(existing["session_id"])
                    old_sid = str(existing["session_id"])
                    conn.execute(
                        "UPDATE sessions SET token_hash = %s, is_processing = FALSE, last_active_at = NOW() WHERE session_id = %s::uuid",
                        (_archive_ended_token_hash(old_sid, token_hash), old_sid),
                    )
                conn.execute(
                    "INSERT INTO sessions (session_id, token_hash, status, is_processing) VALUES (%s, %s, 'ACTIVE', FALSE)",
                    (session_id, token_hash),
                )
                conn.commit()
            return session_id

        return await asyncio.to_thread(_op)

    async def end_session_by_token_hash(self, token_hash: str) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    "SELECT session_id::text AS session_id FROM sessions WHERE token_hash = %s",
                    (token_hash,),
                ).fetchall()
                for r in rows:
                    sid = str(r["session_id"])
                    archived_hash = _archive_ended_token_hash(sid, token_hash)
                    conn.execute(
                        "UPDATE sessions SET status = 'ENDED', is_processing = FALSE, token_hash = %s, last_active_at = NOW() WHERE session_id = %s::uuid",
                        (archived_hash, sid),
                    )
                conn.commit()

        await asyncio.to_thread(_op)

    async def get_session_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                row = conn.execute(
                    "SELECT session_id::text AS session_id, status, is_processing, human_takeover FROM sessions WHERE token_hash = %s AND status = 'ACTIVE'",
                    (token_hash,),
                ).fetchone()
                return dict(row) if row else None

        return await asyncio.to_thread(_op)

    async def get_session_context(self, session_id: str) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            with self._pool.connection() as conn:
                row = conn.execute(
                    "SELECT session_context_json FROM sessions WHERE session_id = %s",
                    (session_id,),
                ).fetchone()
                if not row:
                    return default_session_context()
                return normalize_session_context(row.get("session_context_json"))

        return await asyncio.to_thread(_op)

    async def save_session_context(self, session_id: str, context: dict[str, Any]) -> None:
        normalized = normalize_session_context(context)
        payload_str = json.dumps(normalized, ensure_ascii=False)

        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    "UPDATE sessions SET session_context_json = %s::jsonb, last_active_at = NOW() WHERE session_id = %s",
                    (payload_str, session_id),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def get_session_meta(self, session_id: str) -> dict[str, Any] | None:
        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT session_id::text AS session_id, status, is_processing, human_takeover,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(last_active_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS last_active_at
                    FROM sessions WHERE session_id = %s
                    """,
                    (session_id,),
                ).fetchone()
                return dict(row) if row else None

        return await asyncio.to_thread(_op)

    async def set_human_takeover(self, session_id: str, enabled: bool) -> bool:
        notice = (
            "Nhân viên tư vấn Siêu thị DT đã tham gia hỗ trợ trực tiếp cho anh/chị."
            if enabled
            else "Trợ lý AI Siêu thị DT đã tiếp tục hỗ trợ tự động cho anh/chị."
        )

        def _op() -> bool:
            with self._pool.connection() as conn:
                cur = conn.execute(
                    "UPDATE sessions SET human_takeover = %s, last_active_at = NOW() WHERE session_id = %s",
                    (enabled, session_id),
                )
                if cur.rowcount == 0:
                    conn.commit()
                    return False
                conn.execute(
                    "INSERT INTO chat_messages (session_id, role, content, business_state) VALUES (%s, 'system_notice', %s, %s)",
                    (session_id, notice, "TAKEOVER_ON" if enabled else "TAKEOVER_OFF"),
                )
                conn.commit()
                return True

        return await asyncio.to_thread(_op)

    async def append_user_only_message(
        self,
        session_id: str,
        user_msg: str,
        client_msg_id: str | None,
        response_payload: dict[str, Any],
        user_images: list[dict[str, Any]] | None = None,
    ) -> None:
        def _op() -> None:
            cached_str = json.dumps(response_payload, ensure_ascii=False)
            u_imgs = user_images if user_images is not None else response_payload.get("user_images", [])
            user_images_str = json.dumps(u_imgs, ensure_ascii=False)
            with self._pool.connection() as conn:
                conn.execute(
                    "INSERT INTO chat_messages (session_id, client_msg_id, role, content, business_state, images_json, cached_response_json) VALUES (%s, %s, 'user', %s, 'HUMAN_TAKEOVER_WAITING', %s::jsonb, %s::jsonb)",
                    (session_id, client_msg_id, user_msg, user_images_str, cached_str),
                )
                conn.execute("UPDATE sessions SET last_active_at = NOW() WHERE session_id = %s", (session_id,))
                conn.commit()

        await asyncio.to_thread(_op)

    async def append_staff_message(self, session_id: str, content: str) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    INSERT INTO chat_messages (session_id, role, content, business_state, images_json)
                    VALUES (%s, 'staff', %s, 'STAFF_REPLY', '[]'::jsonb)
                    RETURNING id, role, content, business_state, reference_id, images_json AS images,
                              to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at
                    """,
                    (session_id, content),
                ).fetchone()
                conn.execute("UPDATE sessions SET last_active_at = NOW() WHERE session_id = %s", (session_id,))
                conn.commit()
                return dict(row)

        return await asyncio.to_thread(_op)

    async def list_admin_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        attention_states = {
            "HANDOFF_SAVED",
            "AWAITING_EXPIRY_PHOTO",
            "CONSULT_MISSING_FIELD",
            "CONSULT_SUGGEST_HANDOFF",
            "CONSULT_NO_BUDGET_MATCH",
            "HUMAN_TAKEOVER_WAITING",
        }

        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                sess_rows = conn.execute(
                    """
                    SELECT session_id::text AS session_id, status, human_takeover,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(last_active_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS last_active_at
                    FROM sessions
                    ORDER BY last_active_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()
                if not sess_rows:
                    conn.rollback()
                    return []

                sids = [s["session_id"] for s in sess_rows]
                all_msgs = conn.execute(
                    """
                    SELECT session_id::text AS session_id, id, role, content, business_state
                    FROM chat_messages
                    WHERE session_id = ANY(%s::uuid[])
                    ORDER BY session_id, id ASC
                    """,
                    (sids,),
                ).fetchall()
                all_drafts = conn.execute(
                    """
                    SELECT DISTINCT ON (session_id)
                           session_id::text AS session_id, status, order_id, customer_name, customer_phone, total_vnd
                    FROM draft_orders
                    WHERE session_id = ANY(%s::uuid[])
                    ORDER BY session_id, updated_at DESC
                    """,
                    (sids,),
                ).fetchall()
                conn.rollback()

                msgs_by_sid: dict[str, list[dict[str, Any]]] = {sid: [] for sid in sids}
                for m in all_msgs:
                    msgs_by_sid[m["session_id"]].append(m)
                draft_by_sid: dict[str, dict[str, Any]] = {d["session_id"]: d for d in all_drafts}

                out: list[dict[str, Any]] = []
                for s in sess_rows:
                    sid = s["session_id"]
                    msgs = msgs_by_sid.get(sid, [])
                    draft_row = draft_by_sid.get(sid)
                    user_msgs = [m for m in msgs if m["role"] == "user"]
                    last_msg = msgs[-1] if msgs else None
                    last_bot = next((m for m in reversed(msgs) if m["role"] in ("assistant", "staff")), None)
                    needs_att = bool(s["human_takeover"]) or any(
                        (m["business_state"] or "") in attention_states for m in msgs
                    )
                    out.append(
                        {
                            "session_id": sid,
                            "status": s["status"],
                            "human_takeover": bool(s["human_takeover"]),
                            "created_at": s["created_at"],
                            "last_active_at": s["last_active_at"],
                            "message_count": len(msgs),
                            "user_question_count": len(user_msgs),
                            "last_user_message": user_msgs[-1]["content"] if user_msgs else "",
                            "last_message_role": last_msg["role"] if last_msg else "",
                            "last_message_preview": (last_msg["content"][:120] if last_msg else ""),
                            "last_business_state": (last_bot["business_state"] if last_bot else "EMPTY"),
                            "needs_attention": needs_att,
                            "draft_status": draft_row["status"] if draft_row else None,
                            "order_id": draft_row["order_id"] if draft_row else None,
                            "customer_name": draft_row["customer_name"] if draft_row else None,
                            "customer_phone": draft_row["customer_phone"] if draft_row else None,
                            "total_vnd": int(draft_row["total_vnd"] or 0) if draft_row else 0,
                        }
                    )
                return out

        return await asyncio.to_thread(_op)

    async def list_unanswered_questions(self, limit: int = 100) -> list[dict[str, Any]]:
        gap_states = (
            "CONSULT_MISSING_FIELD",
            "CONSULT_SUGGEST_HANDOFF",
            "CONSULT_NO_BUDGET_MATCH",
            "HANDOFF_SAVED",
        )

        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT id, session_id::text AS session_id, role, content, business_state,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at
                    FROM chat_messages
                    ORDER BY session_id, id ASC
                    """
                ).fetchall()
                gaps: list[dict[str, Any]] = []
                prev_user: dict[str, Any] | None = None
                for r in rows:
                    if r["role"] == "user":
                        prev_user = r
                    elif r["role"] == "assistant" and prev_user is not None and prev_user["session_id"] == r["session_id"]:
                        if (r["business_state"] or "") in gap_states:
                            gaps.append(
                                {
                                    "id": int(prev_user["id"]),
                                    "session_id": r["session_id"],
                                    "question": prev_user["content"],
                                    "bot_reply": r["content"],
                                    "business_state": r["business_state"],
                                    "created_at": prev_user["created_at"],
                                }
                            )
                        prev_user = None
                gaps.sort(key=lambda x: x["id"], reverse=True)
                return gaps[:limit]

        return await asyncio.to_thread(_op)

    async def mark_question_trained(
        self,
        message_id: int | None = None,
        question_text: str | None = None,
    ) -> int:
        gap_states = {
            "CONSULT_MISSING_FIELD",
            "CONSULT_SUGGEST_HANDOFF",
            "CONSULT_NO_BUDGET_MATCH",
            "HANDOFF_SAVED",
        }
        norm_target = (question_text or "").strip().lower()

        def _op() -> int:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    "SELECT id, session_id::text AS session_id, role, content, business_state FROM chat_messages ORDER BY session_id, id ASC"
                ).fetchall()
                assistant_ids: list[int] = []
                prev_user: dict[str, Any] | None = None
                for r in rows:
                    if r["role"] == "user":
                        prev_user = r
                    elif r["role"] == "assistant" and prev_user is not None and prev_user["session_id"] == r["session_id"]:
                        if (r["business_state"] or "") in gap_states:
                            id_match = message_id is not None and int(prev_user["id"]) == int(message_id)
                            txt_match = bool(norm_target) and str(prev_user["content"] or "").strip().lower() == norm_target
                            if id_match or txt_match:
                                assistant_ids.append(int(r["id"]))
                        prev_user = None
                if assistant_ids:
                    conn.execute(
                        "UPDATE chat_messages SET business_state = 'CONSULT_TRAINED' WHERE id = ANY(%s)",
                        (assistant_ids,),
                    )
                    conn.commit()
                return len(assistant_ids)

        return await asyncio.to_thread(_op)

    async def get_turn_assistant_image_urls(self, user_message_id: int) -> list[str]:
        def _op() -> list[str]:
            with self._pool.connection() as conn:
                u_row = conn.execute(
                    "SELECT session_id FROM chat_messages WHERE id = %s",
                    (int(user_message_id),),
                ).fetchone()
                if not u_row:
                    return []
                follow_rows = conn.execute(
                    "SELECT role, images_json FROM chat_messages WHERE session_id = %s AND id > %s ORDER BY id ASC LIMIT 6",
                    (u_row["session_id"], int(user_message_id)),
                ).fetchall()
                urls: list[str] = []
                for r in follow_rows:
                    if r["role"] == "user":
                        break
                    if r["role"] == "assistant" and r["images_json"]:
                        imgs = r["images_json"]
                        if isinstance(imgs, str):
                            try:
                                imgs = json.loads(imgs)
                            except Exception:
                                imgs = []
                        if isinstance(imgs, list):
                            for im in imgs:
                                if isinstance(im, dict) and im.get("url") and im.get("category") != "customer_upload":
                                    u = str(im["url"]).strip()
                                    if u and u not in urls:
                                        urls.append(u)
                return urls

        return await asyncio.to_thread(_op)

    async def sync_all_catalog_to_pg(
        self,
        products: list[dict[str, str]],
        policies: list[dict[str, str]],
    ) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                for row in products:
                    conn.execute(
                        """
                        INSERT INTO dt_products (
                            product_code, barcode, product_name, category, keywords,
                            price_vnd, unit, pack_spec, in_stock, ingredients,
                            published_benefits, usage_guide, storage_guide, image_url, gallery_urls, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (product_code) DO UPDATE SET
                            barcode = EXCLUDED.barcode,
                            product_name = EXCLUDED.product_name,
                            category = EXCLUDED.category,
                            keywords = EXCLUDED.keywords,
                            price_vnd = EXCLUDED.price_vnd,
                            unit = EXCLUDED.unit,
                            pack_spec = EXCLUDED.pack_spec,
                            in_stock = EXCLUDED.in_stock,
                            ingredients = EXCLUDED.ingredients,
                            published_benefits = EXCLUDED.published_benefits,
                            usage_guide = EXCLUDED.usage_guide,
                            storage_guide = EXCLUDED.storage_guide,
                            image_url = EXCLUDED.image_url,
                            gallery_urls = EXCLUDED.gallery_urls,
                            updated_at = NOW();
                        """,
                        (
                            row["product_code"],
                            row.get("barcode", ""),
                            row.get("product_name", ""),
                            row.get("category", ""),
                            row.get("keywords", ""),
                            int(row.get("price_vnd") or 0),
                            row.get("unit", ""),
                            row.get("pack_spec", ""),
                            str(row.get("in_stock", "TRUE")).upper() == "TRUE",
                            row.get("ingredients", ""),
                            row.get("published_benefits", ""),
                            row.get("usage_guide", ""),
                            row.get("storage_guide", ""),
                            row.get("image_url", ""),
                            row.get("gallery_urls", ""),
                        ),
                    )
                for row in policies:
                    raw_t = str(row.get("priority_tier") or "2").strip()
                    p_tier = int(raw_t) if raw_t in ("1", "2", "3") else 2
                    raw_h = str(row.get("hit_count") or "0").strip()
                    p_hits = int(raw_h) if raw_h.isdigit() else 0
                    conn.execute(
                        """
                        INSERT INTO dt_policies_faq (policy_id, topic, title, keywords, content, image_urls, updated_at, priority_tier, hit_count)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (policy_id) DO UPDATE SET
                            topic = EXCLUDED.topic,
                            title = EXCLUDED.title,
                            keywords = EXCLUDED.keywords,
                            content = EXCLUDED.content,
                            image_urls = EXCLUDED.image_urls,
                            updated_at = EXCLUDED.updated_at,
                            priority_tier = EXCLUDED.priority_tier;
                        """,
                        (
                            row["policy_id"],
                            row.get("topic", "faq"),
                            row.get("title", ""),
                            row.get("keywords", ""),
                            row.get("content", ""),
                            row.get("image_urls", ""),
                            row.get("updated_at", ""),
                            p_tier,
                            p_hits,
                        ),
                    )
                valid_pol_ids = [r["policy_id"] for r in policies if r.get("policy_id")]
                if valid_pol_ids:
                    conn.execute(
                        "DELETE FROM dt_policies_faq WHERE NOT (policy_id = ANY(%s))",
                        (valid_pol_ids,),
                    )
                conn.commit()

        await asyncio.to_thread(_op)

    async def sync_product_to_pg(self, row: dict[str, str]) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO dt_products (
                        product_code, barcode, product_name, category, keywords,
                        price_vnd, unit, pack_spec, in_stock, ingredients,
                        published_benefits, usage_guide, storage_guide, image_url, gallery_urls, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (product_code) DO UPDATE SET
                        barcode = EXCLUDED.barcode,
                        product_name = EXCLUDED.product_name,
                        category = EXCLUDED.category,
                        keywords = EXCLUDED.keywords,
                        price_vnd = EXCLUDED.price_vnd,
                        unit = EXCLUDED.unit,
                        pack_spec = EXCLUDED.pack_spec,
                        in_stock = EXCLUDED.in_stock,
                        ingredients = EXCLUDED.ingredients,
                        published_benefits = EXCLUDED.published_benefits,
                        usage_guide = EXCLUDED.usage_guide,
                        storage_guide = EXCLUDED.storage_guide,
                        image_url = EXCLUDED.image_url,
                        gallery_urls = EXCLUDED.gallery_urls,
                        updated_at = NOW();
                    """,
                    (
                        row["product_code"],
                        row.get("barcode", ""),
                        row.get("product_name", ""),
                        row.get("category", ""),
                        row.get("keywords", ""),
                        int(row.get("price_vnd") or 0),
                        row.get("unit", ""),
                        row.get("pack_spec", ""),
                        str(row.get("in_stock", "TRUE")).upper() == "TRUE",
                        row.get("ingredients", ""),
                        row.get("published_benefits", ""),
                        row.get("usage_guide", ""),
                        row.get("storage_guide", ""),
                        row.get("image_url", ""),
                        row.get("gallery_urls", ""),
                    ),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def sync_policy_to_pg(self, row: dict[str, str]) -> None:
        def _op() -> None:
            raw_t = str(row.get("priority_tier") or "2").strip()
            p_tier = int(raw_t) if raw_t in ("1", "2", "3") else 2
            raw_h = str(row.get("hit_count") or "0").strip()
            p_hits = int(raw_h) if raw_h.isdigit() else 0
            with self._pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO dt_policies_faq (policy_id, topic, title, keywords, content, image_urls, updated_at, priority_tier, hit_count)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (policy_id) DO UPDATE SET
                        topic = EXCLUDED.topic,
                        title = EXCLUDED.title,
                        keywords = EXCLUDED.keywords,
                        content = EXCLUDED.content,
                        image_urls = EXCLUDED.image_urls,
                        updated_at = EXCLUDED.updated_at,
                        priority_tier = EXCLUDED.priority_tier;
                    """,
                    (
                        row["policy_id"],
                        row.get("topic", "faq"),
                        row.get("title", ""),
                        row.get("keywords", ""),
                        row.get("content", ""),
                        row.get("image_urls", ""),
                        row.get("updated_at", ""),
                        p_tier,
                        p_hits,
                    ),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def increment_pg_policy_hits(self, policy_ids: list[str]) -> None:
        cleaned = [p.strip().upper() for p in policy_ids if p and p.strip()]
        if not cleaned:
            return

        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    "UPDATE dt_policies_faq SET hit_count = COALESCE(hit_count, 0) + 1 WHERE policy_id = ANY(%s)",
                    (cleaned,),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def append_compact_n8n_memory(
        self,
        session_id: str,
        user_msg: str,
        bot_reply: str,
        referenced_codes: list[str] | None = None,
    ) -> None:
        """
        Đồng bộ bản tóm tắt siêu gọn (~50 tokens) của lượt trả lời Cấp 1 vào n8n_chat_histories
        để nếu lượt kế tiếp khách hỏi nối tiếp bằng đại từ ('lấy 2 hộp đó'), Bộ não Cấp 2 (n8n + Gemini)
        vẫn hiểu trọn mạch hội thoại mà không tốn token ở lượt Cấp 1.
        """
        human_obj = {
            "type": "human",
            "content": f"TIN NHẮN KHÁCH: {user_msg}",
            "additional_kwargs": {},
            "response_metadata": {},
        }
        compact_reply = _compact_bot_reply_for_n8n_memory(bot_reply, max_chars=140)
        ai_summary = json.dumps(
            {
                "intent": "consult",
                "reply": compact_reply,
                "referenced_codes": referenced_codes or [],
                "referenced_policy_ids": [],
                "draft_proposal": None,
                "handoff_reason": None,
            },
            ensure_ascii=False,
        )
        ai_obj = {
            "type": "ai",
            "content": ai_summary,
            "tool_calls": [],
            "additional_kwargs": {},
            "response_metadata": {},
            "invalid_tool_calls": [],
        }

        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    "INSERT INTO n8n_chat_histories (session_id, message) VALUES (%s, %s::jsonb), (%s, %s::jsonb)",
                    (
                        session_id,
                        json.dumps(human_obj, ensure_ascii=False),
                        session_id,
                        json.dumps(ai_obj, ensure_ascii=False),
                    ),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def delete_policy_from_pg(self, policy_id: str) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute("DELETE FROM dt_policies_faq WHERE policy_id = %s", (policy_id.upper(),))
                conn.commit()

        await asyncio.to_thread(_op)

    async def sync_all_promotions_to_pg(self, promotions: list[dict[str, Any]]) -> None:
        from app.promotions_engine import normalize_promotion_row

        def _op() -> None:
            with self._pool.connection() as conn:
                valid_ids: list[str] = []
                for raw in promotions:
                    p = normalize_promotion_row(raw)
                    if not p["promo_id"]:
                        continue
                    valid_ids.append(p["promo_id"])
                    conn.execute(
                        """
                        INSERT INTO dt_promotions (
                            promo_id, title, promo_type, discount_kind, discount_value,
                            max_discount_vnd, scope_type, target_values, min_qty, min_subtotal_vnd,
                            voucher_code, gift_product_code, gift_qty, stackable, is_active,
                            start_date, end_date, public_summary, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (promo_id) DO UPDATE SET
                            title = EXCLUDED.title,
                            promo_type = EXCLUDED.promo_type,
                            discount_kind = EXCLUDED.discount_kind,
                            discount_value = EXCLUDED.discount_value,
                            max_discount_vnd = EXCLUDED.max_discount_vnd,
                            scope_type = EXCLUDED.scope_type,
                            target_values = EXCLUDED.target_values,
                            min_qty = EXCLUDED.min_qty,
                            min_subtotal_vnd = EXCLUDED.min_subtotal_vnd,
                            voucher_code = EXCLUDED.voucher_code,
                            gift_product_code = EXCLUDED.gift_product_code,
                            gift_qty = EXCLUDED.gift_qty,
                            stackable = EXCLUDED.stackable,
                            is_active = EXCLUDED.is_active,
                            start_date = EXCLUDED.start_date,
                            end_date = EXCLUDED.end_date,
                            public_summary = EXCLUDED.public_summary,
                            updated_at = EXCLUDED.updated_at;
                        """,
                        (
                            p["promo_id"],
                            p["title"],
                            p["promo_type"],
                            p["discount_kind"],
                            int(p["discount_value"]),
                            int(p["max_discount_vnd"]),
                            p["scope_type"],
                            p["target_values"],
                            int(p["min_qty"]),
                            int(p["min_subtotal_vnd"]),
                            p["voucher_code"],
                            p["gift_product_code"],
                            int(p["gift_qty"]),
                            bool(p["stackable"]),
                            bool(p["is_active"]),
                            p["start_date"],
                            p["end_date"],
                            p["public_summary"],
                            p["updated_at"],
                        ),
                    )
                if valid_ids:
                    conn.execute(
                        "DELETE FROM dt_promotions WHERE NOT (promo_id = ANY(%s))",
                        (valid_ids,),
                    )
                else:
                    conn.execute("DELETE FROM dt_promotions")
                conn.commit()

        await asyncio.to_thread(_op)

    async def sync_promotion_to_pg(self, row: dict[str, Any]) -> None:
        from app.promotions_engine import normalize_promotion_row

        p = normalize_promotion_row(row)
        if not p["promo_id"]:
            return

        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO dt_promotions (
                        promo_id, title, promo_type, discount_kind, discount_value,
                        max_discount_vnd, scope_type, target_values, min_qty, min_subtotal_vnd,
                        voucher_code, gift_product_code, gift_qty, stackable, is_active,
                        start_date, end_date, public_summary, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (promo_id) DO UPDATE SET
                        title = EXCLUDED.title,
                        promo_type = EXCLUDED.promo_type,
                        discount_kind = EXCLUDED.discount_kind,
                        discount_value = EXCLUDED.discount_value,
                        max_discount_vnd = EXCLUDED.max_discount_vnd,
                        scope_type = EXCLUDED.scope_type,
                        target_values = EXCLUDED.target_values,
                        min_qty = EXCLUDED.min_qty,
                        min_subtotal_vnd = EXCLUDED.min_subtotal_vnd,
                        voucher_code = EXCLUDED.voucher_code,
                        gift_product_code = EXCLUDED.gift_product_code,
                        gift_qty = EXCLUDED.gift_qty,
                        stackable = EXCLUDED.stackable,
                        is_active = EXCLUDED.is_active,
                        start_date = EXCLUDED.start_date,
                        end_date = EXCLUDED.end_date,
                        public_summary = EXCLUDED.public_summary,
                        updated_at = EXCLUDED.updated_at;
                    """,
                    (
                        p["promo_id"],
                        p["title"],
                        p["promo_type"],
                        p["discount_kind"],
                        int(p["discount_value"]),
                        int(p["max_discount_vnd"]),
                        p["scope_type"],
                        p["target_values"],
                        int(p["min_qty"]),
                        int(p["min_subtotal_vnd"]),
                        p["voucher_code"],
                        p["gift_product_code"],
                        int(p["gift_qty"]),
                        bool(p["stackable"]),
                        bool(p["is_active"]),
                        p["start_date"],
                        p["end_date"],
                        p["public_summary"],
                        p["updated_at"],
                    ),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def delete_promotion_from_pg(self, promo_id: str) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute("DELETE FROM dt_promotions WHERE promo_id = %s", (promo_id.strip().upper(),))
                conn.commit()

        await asyncio.to_thread(_op)

    def _pg_row_to_order_record(self, row: Any) -> dict[str, Any]:
        items_raw = row.get("items_json")
        if isinstance(items_raw, str):
            items = json.loads(items_raw) if items_raw.strip() else []
        elif isinstance(items_raw, list):
            items = items_raw
        else:
            items = []
        created_str = str(row.get("created_at") or "")
        updated_str = str(row.get("updated_at") or created_str)
        return {
            "order_id": str(row["order_id"]),
            "created_at": created_str,
            "session_id": str(row["session_id"]),
            "draft_id": str(row["draft_id"]),
            "channel": str(row.get("channel") or "WEB"),
            "customer_psid": str(row.get("customer_psid") or ""),
            "customer_name": str(row.get("customer_name") or ""),
            "customer_phone": str(row.get("customer_phone") or ""),
            "shipping_address": str(row.get("shipping_address") or ""),
            "items_summary": str(row.get("items_summary") or ""),
            "items_json": json.dumps(items, ensure_ascii=False),
            "items": items,
            "subtotal_vnd": int(row.get("subtotal_vnd") or 0),
            "discount_vnd": int(row.get("discount_vnd") or 0),
            "voucher_code": str(row.get("voucher_code") or ""),
            "shipping_fee_vnd": str(row.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
            "total_vnd": int(row.get("total_vnd") or 0),
            "payment_method": str(row.get("payment_method") or "COD"),
            "delivery_note": str(row.get("delivery_note") or ""),
            "order_status": str(row.get("order_status") or "NEW").upper(),
            "sheet_sync_status": str(row.get("sheet_sync_status") or "SYNCED"),
            "updated_at": updated_str,
        }

    async def upsert_confirmed_order_record(self, order_row: dict[str, Any]) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            items_val = order_row.get("items_json", "[]")
            if not isinstance(items_val, str):
                items_val = json.dumps(items_val or [], ensure_ascii=False)
            oid = str(order_row["order_id"]).strip()
            with self._pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO dt_orders (
                        order_id, session_id, draft_id, channel, customer_psid,
                        customer_name, customer_phone, shipping_address, items_summary, items_json,
                        subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                        payment_method, delivery_note, order_status, sheet_sync_status, updated_at
                    ) VALUES (%s, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (order_id) DO UPDATE SET
                        customer_name = EXCLUDED.customer_name,
                        customer_phone = EXCLUDED.customer_phone,
                        shipping_address = EXCLUDED.shipping_address,
                        items_summary = EXCLUDED.items_summary,
                        items_json = EXCLUDED.items_json,
                        subtotal_vnd = EXCLUDED.subtotal_vnd,
                        discount_vnd = EXCLUDED.discount_vnd,
                        voucher_code = EXCLUDED.voucher_code,
                        shipping_fee_vnd = EXCLUDED.shipping_fee_vnd,
                        total_vnd = EXCLUDED.total_vnd,
                        payment_method = EXCLUDED.payment_method,
                        delivery_note = EXCLUDED.delivery_note,
                        order_status = EXCLUDED.order_status,
                        sheet_sync_status = EXCLUDED.sheet_sync_status,
                        updated_at = NOW()
                    """,
                    (
                        oid,
                        str(order_row.get("session_id") or str(uuid.uuid4())),
                        str(order_row.get("draft_id") or str(uuid.uuid4())),
                        str(order_row.get("channel") or "WEB"),
                        str(order_row.get("customer_psid") or ""),
                        str(order_row.get("customer_name") or ""),
                        str(order_row.get("customer_phone") or ""),
                        str(order_row.get("shipping_address") or ""),
                        str(order_row.get("items_summary") or ""),
                        items_val,
                        int(order_row.get("subtotal_vnd") or 0),
                        int(order_row.get("discount_vnd") or 0),
                        str(order_row.get("voucher_code") or ""),
                        str(order_row.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
                        int(order_row.get("total_vnd") or 0),
                        str(order_row.get("payment_method") or "COD").upper(),
                        str(order_row.get("delivery_note") or ""),
                        str(order_row.get("order_status") or "NEW").upper(),
                        str(order_row.get("sheet_sync_status") or "SYNCED"),
                    ),
                )
                conn.commit()
                saved = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                           customer_name, customer_phone, shipping_address, items_summary, items_json,
                           subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                           payment_method, delivery_note, order_status, sheet_sync_status
                    FROM dt_orders WHERE order_id = %s
                    """,
                    (oid,),
                ).fetchone()
                return self._pg_row_to_order_record(saved)

        return await asyncio.to_thread(_op)

    async def get_confirmed_order_by_id(self, order_id: str) -> dict[str, Any] | None:
        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                           customer_name, customer_phone, shipping_address, items_summary, items_json,
                           subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                           payment_method, delivery_note, order_status, sheet_sync_status
                    FROM dt_orders WHERE order_id = %s
                    """,
                    (str(order_id or "").strip(),),
                ).fetchone()
                return self._pg_row_to_order_record(row) if row else None

        return await asyncio.to_thread(_op)

    async def list_session_confirmed_orders(
        self,
        session_id: str,
        *,
        customer_phone: str | None = None,
        fb_psid: str | None = None,
    ) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            clauses = ["session_id::text = %s"]
            params: list[Any] = [session_id]
            if customer_phone and customer_phone.strip():
                clauses.append("customer_phone = %s")
                params.append(customer_phone.strip())
            if fb_psid and fb_psid.strip():
                clauses.append("(customer_psid IS NOT NULL AND customer_psid <> '' AND customer_psid = %s)")
                params.append(fb_psid.strip())
            sql = f"""
                SELECT order_id,
                       to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                       to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                       session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                       customer_name, customer_phone, shipping_address, items_summary, items_json,
                       subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                       payment_method, delivery_note, order_status, sheet_sync_status
                FROM dt_orders
                WHERE ({' OR '.join(clauses)})
                ORDER BY created_at DESC
                LIMIT 20
            """
            with self._pool.connection() as conn:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [self._pg_row_to_order_record(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def list_pg_orders(self) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id,
                           customer_name, customer_phone, shipping_address, items_summary, items_json::text AS items_json,
                           subtotal_vnd::text AS subtotal_vnd, COALESCE(discount_vnd, 0)::text AS discount_vnd,
                           COALESCE(voucher_code, '') AS voucher_code, shipping_fee_vnd, total_vnd::text AS total_vnd,
                           COALESCE(payment_method, 'COD') AS payment_method, COALESCE(delivery_note, '') AS delivery_note,
                           order_status, COALESCE(sheet_sync_status, 'SYNCED') AS sheet_sync_status
                    FROM dt_orders
                    ORDER BY created_at DESC
                    """
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def update_pg_order_status(self, order_id: str, new_status: str) -> bool:
        def _op() -> bool:
            with self._pool.connection() as conn:
                cur = conn.execute(
                    "UPDATE dt_orders SET order_status = %s, updated_at = NOW() WHERE order_id = %s",
                    (new_status.strip().upper(), order_id.strip()),
                )
                conn.commit()
                return cur.rowcount > 0

        return await asyncio.to_thread(_op)

    async def atomic_mutate_confirmed_order(
        self,
        *,
        order_id: str,
        session_id: str,
        action_type: str,
        change_summary: str,
        mutator_fn: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        def _op() -> tuple[str, dict[str, Any] | None, str | None]:
            ts = now_iso_vn()
            oid = order_id.strip()
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                           customer_name, customer_phone, shipping_address, items_summary, items_json,
                           subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                           payment_method, delivery_note, order_status, sheet_sync_status
                    FROM dt_orders WHERE order_id = %s FOR UPDATE
                    """,
                    (oid,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return ("NOT_FOUND", None, None)
                before_rec = self._pg_row_to_order_record(row)
                if before_rec["order_status"] not in UNSHIPPED_EDITABLE_ORDER_STATUSES:
                    conn.rollback()
                    return ("LOCKED_WAREHOUSE", before_rec, None)

                after_rec = mutator_fn(dict(before_rec))
                after_items_val = after_rec.get("items_json", "[]")
                if not isinstance(after_items_val, str):
                    after_items_val = json.dumps(after_items_val or [], ensure_ascii=False)
                elif isinstance(after_rec.get("items"), list):
                    after_items_val = json.dumps(after_rec["items"], ensure_ascii=False)
                after_rec["items_json"] = after_items_val
                after_rec["updated_at"] = ts

                conn.execute(
                    """
                    UPDATE dt_orders SET
                        customer_name = %s,
                        customer_phone = %s,
                        shipping_address = %s,
                        items_summary = %s,
                        items_json = %s::jsonb,
                        subtotal_vnd = %s,
                        discount_vnd = %s,
                        voucher_code = %s,
                        shipping_fee_vnd = %s,
                        total_vnd = %s,
                        payment_method = %s,
                        delivery_note = %s,
                        order_status = %s,
                        updated_at = NOW()
                    WHERE order_id = %s
                    """,
                    (
                        str(after_rec.get("customer_name") or ""),
                        str(after_rec.get("customer_phone") or ""),
                        str(after_rec.get("shipping_address") or ""),
                        str(after_rec.get("items_summary") or ""),
                        after_items_val,
                        int(after_rec.get("subtotal_vnd") or 0),
                        int(after_rec.get("discount_vnd") or 0),
                        str(after_rec.get("voucher_code") or ""),
                        str(after_rec.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
                        int(after_rec.get("total_vnd") or 0),
                        str(after_rec.get("payment_method") or "COD").upper(),
                        str(after_rec.get("delivery_note") or ""),
                        str(after_rec.get("order_status") or "NEW").upper(),
                        oid,
                    ),
                )
                rev_id = f"REV-{uuid.uuid4().hex[:10].upper()}"
                conn.execute(
                    """
                    INSERT INTO dt_order_revisions (
                        revision_id, order_id, session_id, changed_at, action_type,
                        change_summary, before_json, after_json, undone
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, FALSE)
                    """,
                    (
                        rev_id,
                        oid,
                        session_id,
                        ts,
                        action_type,
                        change_summary,
                        json.dumps(before_rec, ensure_ascii=False),
                        json.dumps(after_rec, ensure_ascii=False),
                    ),
                )
                conn.commit()
                refreshed = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                           customer_name, customer_phone, shipping_address, items_summary, items_json,
                           subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                           payment_method, delivery_note, order_status, sheet_sync_status
                    FROM dt_orders WHERE order_id = %s
                    """,
                    (oid,),
                ).fetchone()
                return ("UPDATED", self._pg_row_to_order_record(refreshed), rev_id)

        return await asyncio.to_thread(_op)

    async def atomic_undo_order_revision(
        self, revision_id: str
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        def _op() -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
            with self._pool.connection() as conn:
                rev = conn.execute(
                    "SELECT * FROM dt_order_revisions WHERE revision_id = %s FOR UPDATE",
                    (revision_id.strip(),),
                ).fetchone()
                if rev is None:
                    conn.rollback()
                    return ("NOT_FOUND", None, None)
                if bool(rev["undone"]):
                    conn.rollback()
                    return ("ALREADY_UNDONE", None, None)
                oid = str(rev["order_id"])
                ord_row = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                           customer_name, customer_phone, shipping_address, items_summary, items_json,
                           subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                           payment_method, delivery_note, order_status, sheet_sync_status
                    FROM dt_orders WHERE order_id = %s FOR UPDATE
                    """,
                    (oid,),
                ).fetchone()
                if ord_row is None:
                    conn.rollback()
                    return ("NOT_FOUND", None, None)
                curr_ord = self._pg_row_to_order_record(ord_row)
                if curr_ord["order_status"] not in UNSHIPPED_EDITABLE_ORDER_STATUSES:
                    conn.rollback()
                    return ("LOCKED_WAREHOUSE", curr_ord, None)

                before_rec = json.loads(rev["before_json"]) if isinstance(rev["before_json"], str) else dict(rev["before_json"])
                b_items = before_rec.get("items_json", "[]")
                if not isinstance(b_items, str):
                    b_items = json.dumps(b_items or [], ensure_ascii=False)
                conn.execute(
                    """
                    UPDATE dt_orders SET
                        customer_name = %s,
                        customer_phone = %s,
                        shipping_address = %s,
                        items_summary = %s,
                        items_json = %s::jsonb,
                        subtotal_vnd = %s,
                        discount_vnd = %s,
                        voucher_code = %s,
                        shipping_fee_vnd = %s,
                        total_vnd = %s,
                        payment_method = %s,
                        delivery_note = %s,
                        order_status = %s,
                        updated_at = NOW()
                    WHERE order_id = %s
                    """,
                    (
                        str(before_rec.get("customer_name") or ""),
                        str(before_rec.get("customer_phone") or ""),
                        str(before_rec.get("shipping_address") or ""),
                        str(before_rec.get("items_summary") or ""),
                        b_items,
                        int(before_rec.get("subtotal_vnd") or 0),
                        int(before_rec.get("discount_vnd") or 0),
                        str(before_rec.get("voucher_code") or ""),
                        str(before_rec.get("shipping_fee_vnd") or "CAN_XAC_NHAN"),
                        int(before_rec.get("total_vnd") or 0),
                        str(before_rec.get("payment_method") or "COD").upper(),
                        str(before_rec.get("delivery_note") or ""),
                        str(before_rec.get("order_status") or "NEW").upper(),
                        oid,
                    ),
                )
                conn.execute(
                    "UPDATE dt_order_revisions SET undone = TRUE WHERE revision_id = %s",
                    (revision_id.strip(),),
                )
                conn.commit()
                restored = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           to_char(updated_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS updated_at,
                           session_id::text AS session_id, draft_id::text AS draft_id, channel, customer_psid,
                           customer_name, customer_phone, shipping_address, items_summary, items_json,
                           subtotal_vnd, discount_vnd, voucher_code, shipping_fee_vnd, total_vnd,
                           payment_method, delivery_note, order_status, sheet_sync_status
                    FROM dt_orders WHERE order_id = %s
                    """,
                    (oid,),
                ).fetchone()
                rev_info = {
                    "revision_id": str(rev["revision_id"]),
                    "order_id": oid,
                    "action_type": str(rev["action_type"]),
                    "change_summary": str(rev["change_summary"]),
                }
                return ("UNDONE", self._pg_row_to_order_record(restored), rev_info)

        return await asyncio.to_thread(_op)

    async def list_order_revisions(self, order_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                if order_id and order_id.strip():
                    rows = conn.execute(
                        "SELECT revision_id, order_id, session_id, changed_at, action_type, change_summary, undone FROM dt_order_revisions WHERE order_id = %s ORDER BY changed_at DESC LIMIT %s",
                        (order_id.strip(), limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT revision_id, order_id, session_id, changed_at, action_type, change_summary, undone FROM dt_order_revisions ORDER BY changed_at DESC LIMIT %s",
                        (limit,),
                    ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def upsert_customer_profile(
        self,
        *,
        customer_phone: str,
        customer_name: str,
        shipping_address: str,
        shipping_zone: str = "",
        fb_psid: str = "",
        web_visitor_hash: str = "",
        last_order_id: str = "",
        order_total_delta_vnd: int = 0,
        order_count_delta: int = 0,
    ) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            phone = str(customer_phone or "").strip()
            ts = now_iso_vn()
            with self._pool.connection() as conn:
                existing = conn.execute(
                    "SELECT * FROM dt_customers WHERE customer_phone = %s FOR UPDATE",
                    (phone,),
                ).fetchone()
                if existing is None:
                    cid = f"CUS-{phone[-4:]}-{uuid.uuid4().hex[:4].upper()}"
                    cnt = max(0, int(order_count_delta))
                    spent = max(0, int(order_total_delta_vnd))
                    last_oid = last_order_id or ""
                    last_at = ts if last_order_id else ""
                    conn.execute(
                        """
                        INSERT INTO dt_customers (
                            customer_id, customer_phone, customer_name, shipping_address,
                            shipping_zone, fb_psid, web_visitor_hash, order_count,
                            total_spent_vnd, last_order_id, last_order_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            cid,
                            phone,
                            customer_name.strip(),
                            shipping_address.strip(),
                            shipping_zone.strip(),
                            fb_psid.strip(),
                            web_visitor_hash.strip(),
                            cnt,
                            spent,
                            last_oid,
                            last_at,
                            ts,
                        ),
                    )
                else:
                    new_name = customer_name.strip() or str(existing["customer_name"])
                    new_addr = shipping_address.strip() or str(existing["shipping_address"])
                    new_zone = shipping_zone.strip() or str(existing["shipping_zone"])
                    new_psid = fb_psid.strip() or str(existing["fb_psid"])
                    new_vis = web_visitor_hash.strip() or str(existing["web_visitor_hash"])
                    cnt = max(0, int(existing["order_count"] or 0) + int(order_count_delta))
                    spent = max(0, int(existing["total_spent_vnd"] or 0) + int(order_total_delta_vnd))
                    last_oid = last_order_id.strip() or str(existing["last_order_id"] or "")
                    last_at = ts if last_order_id else str(existing["last_order_at"] or "")
                    conn.execute(
                        """
                        UPDATE dt_customers SET
                            customer_name = %s,
                            shipping_address = %s,
                            shipping_zone = %s,
                            fb_psid = %s,
                            web_visitor_hash = %s,
                            order_count = %s,
                            total_spent_vnd = %s,
                            last_order_id = %s,
                            last_order_at = %s,
                            updated_at = %s
                        WHERE customer_phone = %s
                        """,
                        (
                            new_name,
                            new_addr,
                            new_zone,
                            new_psid,
                            new_vis,
                            cnt,
                            spent,
                            last_oid,
                            last_at,
                            ts,
                            phone,
                        ),
                    )
                if web_visitor_hash.strip():
                    conn.execute(
                        "UPDATE dt_customers SET web_visitor_hash = '' WHERE web_visitor_hash = %s AND customer_phone <> %s",
                        (web_visitor_hash.strip(), phone),
                    )
                if fb_psid.strip():
                    conn.execute(
                        "UPDATE dt_customers SET fb_psid = '' WHERE fb_psid = %s AND customer_phone <> %s",
                        (fb_psid.strip(), phone),
                    )
                conn.commit()
                saved = conn.execute("SELECT * FROM dt_customers WHERE customer_phone = %s", (phone,)).fetchone()
                return dict(saved)

        return await asyncio.to_thread(_op)

    async def find_customer_profile(
        self,
        *,
        customer_phone: str | None = None,
        fb_psid: str | None = None,
        web_visitor_hash: str | None = None,
    ) -> dict[str, Any] | None:
        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                if customer_phone and customer_phone.strip():
                    r = conn.execute(
                        "SELECT * FROM dt_customers WHERE customer_phone = %s",
                        (customer_phone.strip(),),
                    ).fetchone()
                    if r:
                        return dict(r)
                if fb_psid and fb_psid.strip():
                    r = conn.execute(
                        "SELECT * FROM dt_customers WHERE fb_psid = %s ORDER BY updated_at DESC LIMIT 1",
                        (fb_psid.strip(),),
                    ).fetchone()
                    if r:
                        return dict(r)
                if web_visitor_hash and web_visitor_hash.strip():
                    r = conn.execute(
                        "SELECT * FROM dt_customers WHERE web_visitor_hash = %s ORDER BY updated_at DESC LIMIT 1",
                        (web_visitor_hash.strip(),),
                    ).fetchone()
                    if r:
                        return dict(r)
            return None

        return await asyncio.to_thread(_op)

    async def unlink_visitor_from_customer(self, web_visitor_hash: str) -> None:
        if not web_visitor_hash or not web_visitor_hash.strip():
            return

        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    "UPDATE dt_customers SET web_visitor_hash = '' WHERE web_visitor_hash = %s",
                    (web_visitor_hash.strip(),),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def list_customers_db(self) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM dt_customers ORDER BY updated_at DESC, order_count DESC"
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def list_pg_support(self) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT support_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           session_id::text AS session_id, trigger_type, customer_contact,
                           reason_summary, status, notify_status
                    FROM dt_support
                    ORDER BY created_at DESC
                    """
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def update_pg_support_status(self, support_id: str, new_status: str) -> bool:
        def _op() -> bool:
            with self._pool.connection() as conn:
                cur = conn.execute(
                    "UPDATE dt_support SET status = %s WHERE support_id = %s",
                    (new_status.strip().upper(), support_id.strip()),
                )
                conn.commit()
                return cur.rowcount > 0

        return await asyncio.to_thread(_op)

    async def acquire_session_lock(self, session_id: str) -> bool:
        def _op() -> bool:
            with self._pool.connection() as conn:
                cur = conn.execute(
                    "UPDATE sessions SET is_processing = TRUE, last_active_at = NOW() WHERE session_id = %s AND status = 'ACTIVE' AND is_processing = FALSE",
                    (session_id,),
                )
                conn.commit()
                return cur.rowcount == 1

        return await asyncio.to_thread(_op)

    async def release_session_lock(self, session_id: str) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    "UPDATE sessions SET is_processing = FALSE, last_active_at = NOW() WHERE session_id = %s",
                    (session_id,),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    @staticmethod
    def _safe_client_msg_id(client_msg_id: str | None) -> str | None:
        if not client_msg_id:
            return None
        s = str(client_msg_id).strip()
        if not s:
            return None
        if len(s) <= 240:
            return s
        import hashlib
        return f"sha256:{hashlib.sha256(s.encode('utf-8')).hexdigest()}"

    async def find_cached_reply_by_client_msg_id(
        self, session_id: str, client_msg_id: str
    ) -> dict[str, Any] | None:
        safe_mid = self._safe_client_msg_id(client_msg_id)
        if not safe_mid:
            return None

        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                row = conn.execute(
                    "SELECT cached_response_json FROM chat_messages WHERE session_id = %s AND client_msg_id = %s AND role = 'user'",
                    (session_id, safe_mid),
                ).fetchone()
                if row and row["cached_response_json"]:
                    val = row["cached_response_json"]
                    return val if isinstance(val, dict) else json.loads(val)
                return None

        return await asyncio.to_thread(_op)

    async def append_turn(
        self,
        session_id: str,
        user_msg: str | None,
        client_msg_id: str | None,
        bot_reply: str,
        business_state: str,
        reference_id: str | None,
        response_payload: dict[str, Any],
        user_images: list[dict[str, Any]] | None = None,
    ) -> None:
        safe_mid = self._safe_client_msg_id(client_msg_id)
        safe_state = (business_state or "")[:64]
        safe_ref = (reference_id[:250] if reference_id else None)

        def _op() -> None:
            cached_str = json.dumps(response_payload, ensure_ascii=False)
            images_str = json.dumps(response_payload.get("images", []), ensure_ascii=False)
            u_imgs = user_images if user_images is not None else response_payload.get("user_images", [])
            user_images_str = json.dumps(u_imgs, ensure_ascii=False)
            with self._pool.connection() as conn:
                if user_msg is not None:
                    conn.execute(
                        "INSERT INTO chat_messages (session_id, client_msg_id, role, content, images_json, cached_response_json) VALUES (%s, %s, 'user', %s, %s::jsonb, %s::jsonb)",
                        (session_id, safe_mid, user_msg, user_images_str, cached_str),
                    )
                conn.execute(
                    "INSERT INTO chat_messages (session_id, role, content, business_state, reference_id, images_json) VALUES (%s, 'assistant', %s, %s, %s, %s::jsonb)",
                    (session_id, bot_reply, safe_state, safe_ref, images_str),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def get_session_history(self, session_id: str) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT id, role, content, business_state, reference_id, images_json AS images,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at
                    FROM chat_messages
                    WHERE session_id = %s
                    ORDER BY id ASC
                    """,
                    (session_id,),
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def get_active_draft(self, session_id: str) -> dict[str, Any] | None:
        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, session_id::text AS session_id, order_id, version, status,
                           customer_name, customer_phone, shipping_address,
                           items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                           shipping_fee_vnd, shipping_fee_note, total_vnd
                    FROM draft_orders
                    WHERE session_id = %s
                      AND status IN ('COLLECTING', 'READY_TO_CONFIRM', 'CONFIRMING', 'PENDING_VERIFY')
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (session_id,),
                ).fetchone()
                return _public_draft_view(_row_to_draft_dict(row)) if row else None

        return await asyncio.to_thread(_op)

    async def save_or_update_draft(
        self,
        session_id: str,
        *,
        customer_name: str | None,
        customer_phone: str | None,
        shipping_address: str | None,
        items: list[dict[str, Any]],
        subtotal_vnd: int,
        shipping_fee_vnd: int | None,
        shipping_fee_note: str | None,
        total_vnd: int,
        is_ready: bool,
        discount_vnd: int = 0,
        voucher_code: str | None = None,
        promotion_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            items_str = json.dumps(items, ensure_ascii=False)
            promo_str = json.dumps(promotion_meta or {}, ensure_ascii=False)
            new_status = "READY_TO_CONFIRM" if is_ready else "COLLECTING"
            with self._pool.connection() as conn:
                existing = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, order_id, version
                    FROM draft_orders
                    WHERE session_id = %s
                      AND status IN ('COLLECTING', 'READY_TO_CONFIRM', 'PENDING_VERIFY')
                    FOR UPDATE
                    """,
                    (session_id,),
                ).fetchone()
                if existing is None:
                    draft_id = str(uuid.uuid4())
                    order_id = generate_stable_order_id() if is_ready else None
                    version = 1
                    conn.execute(
                        """
                        INSERT INTO draft_orders (
                            draft_id, session_id, order_id, version, status,
                            customer_name, customer_phone, shipping_address,
                            items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                            shipping_fee_vnd, shipping_fee_note, total_vnd, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s, %s, %s, NOW())
                        """,
                        (
                            draft_id,
                            session_id,
                            order_id,
                            version,
                            new_status,
                            customer_name,
                            customer_phone,
                            shipping_address,
                            items_str,
                            subtotal_vnd,
                            int(discount_vnd or 0),
                            voucher_code,
                            promo_str,
                            shipping_fee_vnd,
                            shipping_fee_note,
                            total_vnd,
                        ),
                    )
                else:
                    draft_id = existing["draft_id"]
                    order_id = existing["order_id"] or (generate_stable_order_id() if is_ready else None)
                    version = int(existing["version"]) + 1
                    conn.execute(
                        """
                        UPDATE draft_orders SET
                            order_id = %s, version = %s, status = %s,
                            customer_name = %s, customer_phone = %s, shipping_address = %s,
                            items_json = %s::jsonb, subtotal_vnd = %s,
                            discount_vnd = %s, voucher_code = %s, promotion_json = %s::jsonb,
                            shipping_fee_vnd = %s, shipping_fee_note = %s, total_vnd = %s, updated_at = NOW()
                        WHERE draft_id = %s
                        """,
                        (
                            order_id,
                            version,
                            new_status,
                            customer_name,
                            customer_phone,
                            shipping_address,
                            items_str,
                            subtotal_vnd,
                            int(discount_vnd or 0),
                            voucher_code,
                            promo_str,
                            shipping_fee_vnd,
                            shipping_fee_note,
                            total_vnd,
                            draft_id,
                        ),
                    )
                conn.commit()
                after = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, session_id::text AS session_id, order_id, version, status,
                           customer_name, customer_phone, shipping_address,
                           items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                           shipping_fee_vnd, shipping_fee_note, total_vnd
                    FROM draft_orders WHERE draft_id = %s
                    """,
                    (draft_id,),
                ).fetchone()
                return _public_draft_view(_row_to_draft_dict(after))  # type: ignore[return-value]

        return await asyncio.to_thread(_op)

    async def begin_confirm_draft(
        self, session_id: str, draft_id: str, expected_version: int
    ) -> tuple[str, dict[str, Any] | None]:
        def _op() -> tuple[str, dict[str, Any] | None]:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, session_id::text AS session_id, order_id, version, status,
                           customer_name, customer_phone, shipping_address,
                           items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                           shipping_fee_vnd, shipping_fee_note, total_vnd
                    FROM draft_orders WHERE draft_id = %s
                    FOR UPDATE
                    """,
                    (draft_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return ("NOT_FOUND", None)
                draft = _row_to_draft_dict(row)
                if draft["session_id"] != session_id:
                    conn.rollback()
                    return ("FORBIDDEN", None)
                if draft["status"] == "CONFIRMED":
                    conn.rollback()
                    return ("ALREADY_CONFIRMED", _public_draft_view(draft))
                if draft["status"] == "CONFIRMING":
                    conn.rollback()
                    return ("CONCURRENT_BUSY", _public_draft_view(draft))
                if draft["status"] == "COLLECTING":
                    conn.rollback()
                    return ("INCOMPLETE", _public_draft_view(draft))
                if draft["status"] not in ("READY_TO_CONFIRM", "PENDING_VERIFY"):
                    conn.rollback()
                    return ("INVALID_STATE", _public_draft_view(draft))
                if draft["version"] != expected_version:
                    conn.rollback()
                    return ("VERSION_MISMATCH", _public_draft_view(draft))

                order_id = draft["order_id"] or generate_stable_order_id()
                conn.execute(
                    "UPDATE draft_orders SET status = 'CONFIRMING', order_id = %s, updated_at = NOW() WHERE draft_id = %s",
                    (order_id, draft_id),
                )
                conn.commit()
                draft["status"] = "CONFIRMING"
                draft["order_id"] = order_id
                return ("LOCKED_FOR_CONFIRM", _public_draft_view(draft))

        return await asyncio.to_thread(_op)

    async def finalize_confirm_draft(
        self,
        draft_id: str,
        new_status: str,
        *,
        updated_items: list[dict[str, Any]] | None = None,
        subtotal_vnd: int | None = None,
        discount_vnd: int | None = None,
        voucher_code: str | None = None,
        clear_voucher_code: bool = False,
        promotion_meta: dict[str, Any] | None = None,
        shipping_fee_vnd: int | None = None,
        shipping_fee_note: str | None = None,
        total_vnd: int | None = None,
        bump_version: bool = False,
    ) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, session_id::text AS session_id, order_id, version, status,
                           customer_name, customer_phone, shipping_address,
                           items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                           shipping_fee_vnd, shipping_fee_note, total_vnd, confirmed_at
                    FROM draft_orders WHERE draft_id = %s FOR UPDATE
                    """,
                    (draft_id,),
                ).fetchone()
                assert row is not None
                ver = int(row["version"]) + (1 if bump_version else 0)
                items_obj = updated_items if updated_items is not None else row["items_json"]
                items_str = json.dumps(items_obj, ensure_ascii=False)
                sub = subtotal_vnd if subtotal_vnd is not None else row["subtotal_vnd"]
                disc = discount_vnd if discount_vnd is not None else int(row.get("discount_vnd") or 0)
                v_code = None if clear_voucher_code else (voucher_code if voucher_code is not None else row.get("voucher_code"))
                promo_obj = promotion_meta if promotion_meta is not None else (row.get("promotion_json") or {})
                promo_str = promo_obj if isinstance(promo_obj, str) else json.dumps(promo_obj, ensure_ascii=False)
                ship_fee = shipping_fee_vnd if updated_items is not None else row["shipping_fee_vnd"]
                ship_note = shipping_fee_note if shipping_fee_note is not None else row["shipping_fee_note"]
                tot = total_vnd if total_vnd is not None else row["total_vnd"]

                conn.execute(
                    """
                    UPDATE draft_orders SET
                        version = %s,
                        status = %s,
                        items_json = %s::jsonb,
                        subtotal_vnd = %s,
                        discount_vnd = %s,
                        voucher_code = %s,
                        promotion_json = %s::jsonb,
                        shipping_fee_vnd = %s,
                        shipping_fee_note = %s,
                        total_vnd = %s,
                        confirmed_at = CASE WHEN %s = 'CONFIRMED' THEN NOW() ELSE confirmed_at END,
                        updated_at = NOW()
                    WHERE draft_id = %s
                    """,
                    (ver, new_status, items_str, sub, disc, v_code, promo_str, ship_fee, ship_note, tot, new_status, draft_id),
                )
                conn.commit()
                after = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, session_id::text AS session_id, order_id, version, status,
                           customer_name, customer_phone, shipping_address,
                           items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                           shipping_fee_vnd, shipping_fee_note, total_vnd
                    FROM draft_orders WHERE draft_id = %s
                    """,
                    (draft_id,),
                ).fetchone()
                return _public_draft_view(_row_to_draft_dict(after))  # type: ignore[return-value]

        return await asyncio.to_thread(_op)

    async def cancel_active_draft(self, session_id: str) -> dict[str, Any] | None:
        """Hủy đơn nháp đang thu thập / sẵn sàng xác nhận trên PostgreSQL (status = 'CANCELLED')."""
        def _op() -> dict[str, Any] | None:
            with self._pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT draft_id::text AS draft_id, session_id::text AS session_id, order_id, version, status,
                           customer_name, customer_phone, shipping_address,
                           items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                           shipping_fee_vnd, shipping_fee_note, total_vnd
                    FROM draft_orders
                    WHERE session_id = %s
                      AND status IN ('COLLECTING', 'READY_TO_CONFIRM')
                    ORDER BY updated_at DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (session_id,),
                ).fetchone()
                if not row:
                    conn.rollback()
                    return None
                conn.execute(
                    "UPDATE draft_orders SET status = 'CANCELLED', updated_at = NOW() WHERE draft_id = %s",
                    (row["draft_id"],),
                )
                conn.commit()
                cancelled = _row_to_draft_dict(row)
                cancelled["status"] = "CANCELLED"
                return _public_draft_view(cancelled)

        return await asyncio.to_thread(_op)

    async def sync_draft_view(self, session_id: str, draft: dict[str, Any] | None) -> None:
        if not draft or not draft.get("draft_id"):
            return

        def _op() -> None:
            items_str = json.dumps(draft.get("items", []), ensure_ascii=False)
            disc_vnd = int(draft.get("discount_vnd", 0) or 0)
            v_code = draft.get("voucher_code")
            promo_meta = {
                "subtotal_after_discount_vnd": int(
                    draft.get("subtotal_after_discount_vnd", max(0, int(draft.get("subtotal_vnd", 0)) - disc_vnd))
                ),
                "promotion_summary": draft.get("promotion_summary"),
                "upsell_hint": draft.get("upsell_hint"),
                "applied_promotions": draft.get("applied_promotions") or [],
                "free_gifts": draft.get("free_gifts") or [],
                "awaiting_profile_confirmation": bool(draft.get("awaiting_profile_confirmation", False)),
            }
            promo_str = json.dumps(promo_meta, ensure_ascii=False)
            with self._pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO draft_orders (
                        draft_id, session_id, order_id, version, status,
                        customer_name, customer_phone, shipping_address,
                        items_json, subtotal_vnd, discount_vnd, voucher_code, promotion_json,
                        shipping_fee_vnd, shipping_fee_note, total_vnd, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s, %s, %s, NOW())
                    ON CONFLICT (draft_id) DO UPDATE SET
                        order_id = EXCLUDED.order_id,
                        version = EXCLUDED.version,
                        status = EXCLUDED.status,
                        customer_name = EXCLUDED.customer_name,
                        customer_phone = EXCLUDED.customer_phone,
                        shipping_address = EXCLUDED.shipping_address,
                        items_json = EXCLUDED.items_json,
                        subtotal_vnd = EXCLUDED.subtotal_vnd,
                        discount_vnd = EXCLUDED.discount_vnd,
                        voucher_code = EXCLUDED.voucher_code,
                        promotion_json = EXCLUDED.promotion_json,
                        shipping_fee_vnd = EXCLUDED.shipping_fee_vnd,
                        shipping_fee_note = EXCLUDED.shipping_fee_note,
                        total_vnd = EXCLUDED.total_vnd,
                        updated_at = NOW()
                    """,
                    (
                        draft["draft_id"],
                        session_id,
                        draft.get("order_id"),
                        int(draft.get("version", 1)),
                        draft.get("status", "COLLECTING"),
                        draft.get("customer_name"),
                        draft.get("customer_phone"),
                        draft.get("shipping_address"),
                        items_str,
                        int(draft.get("subtotal_vnd", 0)),
                        disc_vnd,
                        v_code,
                        promo_str,
                        draft.get("shipping_fee_vnd"),
                        draft.get("shipping_fee_note"),
                        int(draft.get("total_vnd", 0)),
                    ),
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def update_order_sheet_sync_status(self, order_id: str, sync_status: str) -> bool:
        target = str(order_id or "").strip()
        if not target:
            return False

        def _op() -> bool:
            with self._pool.connection() as conn:
                cur = conn.execute(
                    "UPDATE dt_orders SET sheet_sync_status = %s, updated_at = NOW() WHERE order_id = %s",
                    (str(sync_status or "SYNCED").strip().upper(), target),
                )
                conn.commit()
                return (cur.rowcount or 0) > 0

        return await asyncio.to_thread(_op)

    async def save_ai_alert(self, alert: dict[str, Any]) -> None:
        def _op() -> None:
            with self._pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO ai_alerts (created_at, source, code, detail, session_short, question)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(alert.get("at") or now_iso_vn()),
                        str(alert.get("source") or "unknown")[:32],
                        str(alert.get("code") or "UNKNOWN")[:64],
                        str(alert.get("detail") or "")[:500],
                        str(alert.get("session") or "")[:32],
                        str(alert.get("question") or "")[:200],
                    ),
                )
                conn.execute(
                    "DELETE FROM ai_alerts WHERE id NOT IN (SELECT id FROM ai_alerts ORDER BY id DESC LIMIT 200)"
                )
                conn.commit()

        await asyncio.to_thread(_op)

    async def list_ai_alerts(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit or 100), 200))

        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT created_at, source, code, detail, session_short, question
                    FROM ai_alerts
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (safe_limit,),
                ).fetchall()
                return [
                    {
                        "at": str(r["created_at"]),
                        "source": str(r["source"]),
                        "code": str(r["code"]),
                        "detail": str(r["detail"]),
                        "session": str(r["session_short"]),
                        "question": str(r["question"]),
                    }
                    for r in rows
                ]

        return await asyncio.to_thread(_op)


def build_storage(database_url: str, sqlite_path: str) -> PostgresStorage | SQLiteFallbackStorage:
    if database_url.strip():
        return PostgresStorage(database_url=database_url.strip())
    return SQLiteFallbackStorage(db_path=sqlite_path)
