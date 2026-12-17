import asyncio
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

VN_TZ = timezone(timedelta(hours=7))


def now_iso_vn() -> str:
    return datetime.now(VN_TZ).isoformat(timespec="seconds")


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
        "complaint_repeat_count": 0,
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
    for key, count in (("browse_page", 6), ("browse_seen", 256)):
        if isinstance(raw.get(key), list):
            ctx[key] = [c for c in raw[key][:count] if isinstance(c, str)]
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
    v_val = raw.get("pending_voucher_code")
    ctx["pending_voucher_code"] = str(v_val).strip().upper() if v_val else None
    try:
        ctx["complaint_repeat_count"] = max(0, int(raw.get("complaint_repeat_count") or 0))
    except (TypeError, ValueError):
        ctx["complaint_repeat_count"] = 0

    raw_needs = raw.get("known_needs")
    if isinstance(raw_needs, dict):
        for key in ("recipient", "purpose", "dietary", "shipping_zone", "shipping_location"):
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
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET status = 'ENDED', is_processing = 0, last_active_at = ? WHERE token_hash = ?",
                (now_iso_vn(), token_hash),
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
                conn.execute(
                    "UPDATE sessions SET status = 'ENDED', is_processing = FALSE, last_active_at = NOW() WHERE token_hash = %s",
                    (token_hash,),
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

    async def list_pg_orders(self) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT order_id,
                           to_char(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM-DD"T"HH24:MI:SS"+07:00"') AS created_at,
                           session_id::text AS session_id, draft_id::text AS draft_id,
                           customer_name, customer_phone, shipping_address, items_summary,
                           subtotal_vnd::text AS subtotal_vnd, shipping_fee_vnd, total_vnd::text AS total_vnd, order_status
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
                    "UPDATE dt_orders SET order_status = %s WHERE order_id = %s",
                    (new_status.strip().upper(), order_id.strip()),
                )
                conn.commit()
                return cur.rowcount > 0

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


def build_storage(database_url: str, sqlite_path: str) -> PostgresStorage | SQLiteFallbackStorage:
    if database_url.strip():
        return PostgresStorage(database_url=database_url.strip())
    return SQLiteFallbackStorage(db_path=sqlite_path)
