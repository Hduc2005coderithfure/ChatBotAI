"""
Adapter đọc/ghi 4 tab dữ liệu nghiệp vụ (Products, Policies_FAQ, Orders, Support)
trên bản sao CSV cục bộ (khởi tạo tự động từ thư mục seed/) phục vụ chạy sản phẩm độc lập
và kiểm đếm dòng thực tế trong kiểm thử tích hợp trước khi nối Google Sheets API thật qua n8n.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

from app.catalog_lookup import CatalogStore
from app.promotions_engine import PROMO_FIELDNAMES, normalize_promotion_row

LIVE_GSHEET_SPREADSHEET_ID = "1cmJPXBQXA-99zi60ydSwiUmKjoFH1HFqHjTXRDbpklo"

ORDERS_HEADERS = [
    "order_id",
    "created_at",
    "session_id",
    "draft_id",
    "customer_name",
    "customer_phone",
    "shipping_address",
    "items_summary",
    "items_json",
    "subtotal_vnd",
    "discount_vnd",
    "voucher_code",
    "shipping_fee_vnd",
    "total_vnd",
    "payment_method",
    "delivery_note",
    "order_status",
    "sheet_sync_status",
    "updated_at",
]

CUSTOMERS_HEADERS = [
    "customer_id",
    "customer_phone",
    "customer_name",
    "shipping_address",
    "shipping_zone",
    "fb_psid",
    "order_count",
    "total_spent_vnd",
    "last_order_id",
    "last_order_at",
    "updated_at",
]

SUPPORT_HEADERS = [
    "support_id",
    "created_at",
    "session_id",
    "trigger_type",
    "customer_contact",
    "reason_summary",
    "status",
    "notify_status",
]


class SheetsServiceUnavailableError(Exception):
    """Lỗi đọc/ghi bảng dữ liệu."""


class SheetsWriteUncertainTimeoutError(Exception):
    """Lỗi quá thời gian chờ khi ghi bảng tính (chưa rõ đã ghi thành công hay chưa)."""


class LocalCsvSheetsStore:
    """Quản lý 4 file CSV tương ứng 4 tab Google Sheets với khóa luồng an toàn."""

    def __init__(self, seed_dir: str | Path, runtime_dir: str | Path, *, support_sync_enabled: bool = False) -> None:
        self.seed_dir = Path(seed_dir)
        self.runtime_dir = Path(runtime_dir)
        self._lock = threading.Lock()
        # Cờ mô phỏng lỗi phục vụ kiểm thử tự động
        self.simulate_read_error: bool = False
        self.simulate_order_write_mode: str = "normal"  # normal | timeout_before_write | timeout_after_write | error
        self.simulate_support_write_error: bool = False
        self._catalog_cache: tuple[tuple[int, int, int, int], CatalogStore] | None = None
        self._promotions_cache: tuple[tuple[int, int], list[dict[str, Any]]] | None = None
        self._gsheet_sync_lock = threading.Lock()
        self.support_sync_enabled = support_sync_enabled
        self._ensure_initialized()

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _sync_policies_preserving_hits(src: Path, dst: Path) -> None:
        old_hits: dict[str, str] = {}
        try:
            with dst.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    pid = str(row.get("policy_id") or "").strip()
                    hc = str(row.get("hit_count") or "").strip()
                    if pid and hc and hc.isdigit() and int(hc) > 0:
                        old_hits[pid] = hc
        except Exception:
            old_hits = {}
        if not old_hits:
            shutil.copyfile(src, dst)
            return
        with src.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = list(reader.fieldnames or [])
            rows = list(reader)
        if not fieldnames:
            shutil.copyfile(src, dst)
            return
        for row in rows:
            pid = str(row.get("policy_id") or "").strip()
            if pid in old_hits and "hit_count" in fieldnames:
                cur = str(row.get("hit_count") or "0").strip()
                if not cur.isdigit() or int(old_hits[pid]) > int(cur):
                    row["hit_count"] = old_hits[pid]
        tmp_path = dst.with_suffix(".csv.tmp")
        with tmp_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, quoting=csv.QUOTE_MINIMAL)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp_path, dst)

    def _ensure_initialized(self) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = self.runtime_dir / ".seed_sync_manifest.json"
        try:
            manifest: dict[str, str] = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
            if not isinstance(manifest, dict):
                manifest = {}
        except Exception:
            manifest = {}
        manifest_changed = False

        # Chỉ đồng bộ tự động 3 bảng danh mục/chính sách gốc từ seed khi seed có bản mới hơn;
        # tuyệt đối không ghi đè dữ liệu vận hành (Orders.csv, Support.csv, Customers.csv) hoặc file admin đã sửa tay.
        catalog_seed_files = {"Products.csv", "Policies_FAQ.csv", "Promotions.csv"}
        for name in ("Products.csv", "Policies_FAQ.csv", "Orders.csv", "Support.csv", "Promotions.csv", "Customers.csv"):
            src = self.seed_dir / name
            dst = self.runtime_dir / name
            if not src.exists():
                continue
            if not dst.exists():
                shutil.copyfile(src, dst)
                if name in catalog_seed_files:
                    manifest[name] = self._file_sha256(src)
                    manifest_changed = True
                continue
            if name not in catalog_seed_files:
                continue
            src_sha = self._file_sha256(src)
            dst_sha = self._file_sha256(dst)
            prev_seed_sha = manifest.get(name)
            should_sync = False
            if prev_seed_sha is not None:
                if src_sha != prev_seed_sha and dst_sha == prev_seed_sha:
                    should_sync = True
            else:
                if dst_sha == src_sha:
                    manifest[name] = src_sha
                    manifest_changed = True
                elif src.stat().st_mtime_ns > dst.stat().st_mtime_ns:
                    should_sync = True
            if should_sync:
                if name == "Policies_FAQ.csv":
                    self._sync_policies_preserving_hits(src, dst)
                else:
                    shutil.copyfile(src, dst)
                manifest[name] = src_sha
                manifest_changed = True

        if manifest_changed:
            try:
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        if not self.customers_path.exists():
            with self.customers_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=CUSTOMERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                writer.writeheader()

    def _is_primary_runtime(self) -> bool:
        try:
            primary_runtime = (self.seed_dir.resolve().parent / "data" / "sheets").resolve()
            return self.runtime_dir.resolve() == primary_runtime
        except Exception:
            return False

    @property
    def products_path(self) -> Path:
        return self.runtime_dir / "Products.csv"

    @property
    def policies_path(self) -> Path:
        return self.runtime_dir / "Policies_FAQ.csv"

    @property
    def promotions_path(self) -> Path:
        return self.runtime_dir / "Promotions.csv"

    @property
    def orders_path(self) -> Path:
        return self.runtime_dir / "Orders.csv"

    @property
    def customers_path(self) -> Path:
        return self.runtime_dir / "Customers.csv"

    @property
    def support_path(self) -> Path:
        return self.runtime_dir / "Support.csv"

    def _catalog_signature(self) -> tuple[int, int, int, int]:
        p_st = self.products_path.stat() if self.products_path.exists() else None
        f_st = self.policies_path.stat() if self.policies_path.exists() else None
        return (
            p_st.st_mtime_ns if p_st else 0,
            p_st.st_size if p_st else 0,
            f_st.st_mtime_ns if f_st else 0,
            f_st.st_size if f_st else 0,
        )

    def invalidate_catalog_cache(self) -> None:
        self._catalog_cache = None

    def load_catalog(self) -> CatalogStore:
        """Đọc danh mục Products & Policies_FAQ kèm bộ nhớ đệm RAM tự làm mới theo mtime (tốc độ ~0.02ms)."""
        if self.simulate_read_error:
            raise SheetsServiceUnavailableError("Không thể kết nối đọc dữ liệu bảng Products/Policies_FAQ.")
        with self._lock:
            sig = self._catalog_signature()
            if self._catalog_cache is not None and self._catalog_cache[0] == sig:
                return self._catalog_cache[1]
            catalog = CatalogStore.from_csv_dir(self.runtime_dir)
            self._catalog_cache = (sig, catalog)
            return catalog

    def _promotions_signature(self) -> tuple[int, int]:
        st = self.promotions_path.stat() if self.promotions_path.exists() else None
        return (st.st_mtime_ns if st else 0, st.st_size if st else 0)

    def invalidate_promotions_cache(self) -> None:
        self._promotions_cache = None

    def load_promotions(self) -> list[dict[str, Any]]:
        """Đọc danh sách chính sách khuyến mãi từ Promotions.csv với bộ nhớ đệm RAM tự làm mới theo mtime."""
        if self.simulate_read_error:
            raise SheetsServiceUnavailableError("Không thể kết nối đọc dữ liệu bảng Promotions.")
        with self._lock:
            sig = self._promotions_signature()
            if self._promotions_cache is not None and self._promotions_cache[0] == sig:
                return [dict(p) for p in self._promotions_cache[1]]
            if not self.promotions_path.exists():
                self._promotions_cache = (sig, [])
                return []
            with self.promotions_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = [
                    normalize_promotion_row(dict(r))
                    for r in csv.DictReader(f)
                    if str(r.get("promo_id") or "").strip()
                ]
            self._promotions_cache = (sig, rows)
            return [dict(p) for p in rows]

    def list_promotions_raw(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.promotions_path.exists():
                return []
            with self.promotions_path.open("r", encoding="utf-8-sig", newline="") as f:
                return [dict(r) for r in csv.DictReader(f) if str(r.get("promo_id") or "").strip()]

    def _mirror_promotions_to_seed_if_primary(self) -> None:
        try:
            primary_runtime = (self.seed_dir.resolve().parent / "data" / "sheets").resolve()
            if self.runtime_dir.resolve() == primary_runtime and self.promotions_path.exists():
                shutil.copyfile(self.promotions_path, self.seed_dir / "Promotions.csv")
        except Exception:
            pass

    def upsert_promotion(self, promo_data: dict[str, Any], updated_date: str) -> dict[str, str]:
        norm = normalize_promotion_row(promo_data)
        pid = norm["promo_id"]
        if not pid:
            raise ValueError("Mã khuyến mãi (promo_id) không được để trống.")

        serializable = {
            "promo_id": pid,
            "title": norm["title"],
            "promo_type": norm["promo_type"],
            "discount_kind": norm["discount_kind"],
            "discount_value": str(norm["discount_value"]),
            "max_discount_vnd": str(norm["max_discount_vnd"]),
            "scope_type": norm["scope_type"],
            "target_values": norm["target_values"],
            "min_qty": str(norm["min_qty"]),
            "min_subtotal_vnd": str(norm["min_subtotal_vnd"]),
            "voucher_code": norm["voucher_code"],
            "gift_product_code": norm["gift_product_code"],
            "gift_qty": str(norm["gift_qty"]) if norm["gift_product_code"] else "0",
            "stackable": "TRUE" if norm["stackable"] else "FALSE",
            "is_active": "TRUE" if norm["is_active"] else "FALSE",
            "start_date": norm["start_date"],
            "end_date": norm["end_date"],
            "public_summary": norm["public_summary"],
            "updated_at": updated_date,
        }

        with self._lock:
            rows: list[dict[str, str]] = []
            fieldnames = list(PROMO_FIELDNAMES)
            if self.promotions_path.exists():
                with self.promotions_path.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    existing_fields = list(reader.fieldnames or PROMO_FIELDNAMES)
                    for h in PROMO_FIELDNAMES:
                        if h not in existing_fields:
                            existing_fields.append(h)
                    fieldnames = existing_fields
                    rows = [dict(r) for r in reader if str(r.get("promo_id") or "").strip()]

            replaced = False
            for idx, r in enumerate(rows):
                if r.get("promo_id", "").strip().upper() == pid:
                    merged = {col: r.get(col, "") for col in fieldnames}
                    merged.update(serializable)
                    rows[idx] = merged
                    replaced = True
                    break

            if not replaced:
                new_row = {col: "" for col in fieldnames}
                new_row.update(serializable)
                rows.append(new_row)

            with self.promotions_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames, quoting=csv.QUOTE_MINIMAL)
                writer.writeheader()
                writer.writerows(rows)
            self._promotions_cache = None
            self._mirror_promotions_to_seed_if_primary()
            return dict(serializable)

    def toggle_promotion(self, promo_id: str, is_active: bool, updated_date: str) -> dict[str, str] | None:
        target = promo_id.strip().upper()
        with self._lock:
            if not self.promotions_path.exists():
                return None
            with self.promotions_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or PROMO_FIELDNAMES)
                rows = [dict(r) for r in reader if str(r.get("promo_id") or "").strip()]
            updated_row: dict[str, str] | None = None
            for r in rows:
                if r.get("promo_id", "").strip().upper() == target:
                    r["is_active"] = "TRUE" if is_active else "FALSE"
                    r["updated_at"] = updated_date
                    updated_row = dict(r)
                    break
            if updated_row is None:
                return None
            with self.promotions_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames, quoting=csv.QUOTE_MINIMAL)
                writer.writeheader()
                writer.writerows(rows)
            self._promotions_cache = None
            self._mirror_promotions_to_seed_if_primary()
            return updated_row

    def delete_promotion(self, promo_id: str) -> bool:
        target = promo_id.strip().upper()
        with self._lock:
            if not self.promotions_path.exists():
                return False
            with self.promotions_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or PROMO_FIELDNAMES)
                rows = [dict(r) for r in reader if str(r.get("promo_id") or "").strip()]
            kept = [r for r in rows if r.get("promo_id", "").strip().upper() != target]
            if len(kept) == len(rows):
                return False
            with self.promotions_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames, quoting=csv.QUOTE_MINIMAL)
                writer.writeheader()
                writer.writerows(kept)
            self._promotions_cache = None
            self._mirror_promotions_to_seed_if_primary()
            return True

    def update_product_price_for_demo(self, product_code: str, new_price_vnd: int) -> bool:
        """Hỗ trợ cập nhật giá sản phẩm trong bảng runtime phục vụ kiểm thử/demo đổi giá."""
        target = product_code.strip().upper()
        with self._lock:
            with self.products_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or [])
                rows = list(reader)
            changed = False
            for r in rows:
                if r["product_code"].strip().upper() == target:
                    r["price_vnd"] = str(int(new_price_vnd))
                    changed = True
            if changed:
                with self.products_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(rows)
            return changed

    def find_order_by_id(self, order_id: str) -> dict[str, str] | None:
        if self.simulate_read_error:
            raise SheetsServiceUnavailableError("Không thể đọc tab Orders để đối chiếu mã đơn.")
        with self._lock:
            if not self.orders_path.exists():
                return None
            with self.orders_path.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if row.get("order_id", "").strip() == order_id:
                        return dict(row)
        return None

    def list_orders(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.orders_path.exists():
                return []
            with self.orders_path.open("r", encoding="utf-8-sig", newline="") as f:
                return [dict(r) for r in csv.DictReader(f)]

    def _normalize_order_csv_dict(self, raw: dict[str, Any]) -> dict[str, str]:
        out = {col: str(raw.get(col, "") if raw.get(col) is not None else "") for col in ORDERS_HEADERS}
        out["customer_phone"] = str(raw.get("customer_phone", "") or "").strip()
        if not out["discount_vnd"]:
            out["discount_vnd"] = "0"
        if not out["payment_method"]:
            out["payment_method"] = "COD"
        if not out["order_status"]:
            out["order_status"] = "NEW"
        if not out["sheet_sync_status"]:
            out["sheet_sync_status"] = "SYNCED"
        if not out["updated_at"]:
            out["updated_at"] = out["created_at"]
        return out

    def append_order_verified(self, order_row: dict[str, Any]) -> dict[str, str]:
        """
        Ghi 1 dòng vào tab Orders (đảm bảo giữ số 0 đầu của customer_phone dạng chuỗi)
        và đọc xác minh lại theo order_id trước khi trả thành công.
        """
        if self.simulate_order_write_mode == "error":
            raise SheetsServiceUnavailableError("Lỗi dịch vụ khi ghi vào tab Orders.")
        if self.simulate_order_write_mode == "timeout_before_write":
            raise SheetsWriteUncertainTimeoutError("Timeout khi đang gửi yêu cầu ghi vào tab Orders.")

        clean_row = self._normalize_order_csv_dict(order_row)

        with self._lock:
            file_exists = self.orders_path.exists() and self.orders_path.stat().st_size > 0
            needs_header_upgrade = False
            existing_rows: list[dict[str, str]] = []
            if file_exists:
                with self.orders_path.open("r", encoding="utf-8-sig", newline="") as rf:
                    reader = csv.DictReader(rf)
                    curr_fields = list(reader.fieldnames or [])
                    if curr_fields != ORDERS_HEADERS:
                        needs_header_upgrade = True
                        existing_rows = [self._normalize_order_csv_dict(dict(r)) for r in reader if str(r.get("order_id") or "").strip()]
            if not file_exists or needs_header_upgrade:
                existing_rows.append(clean_row)
                with self.orders_path.open("w", encoding="utf-8", newline="") as wf:
                    writer = csv.DictWriter(wf, fieldnames=ORDERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                    writer.writeheader()
                    writer.writerows(existing_rows)
            else:
                with self.orders_path.open("a", encoding="utf-8", newline="") as af:
                    writer = csv.DictWriter(af, fieldnames=ORDERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                    writer.writerow(clean_row)

        if self.simulate_order_write_mode == "timeout_after_write":
            raise SheetsWriteUncertainTimeoutError(
                "Timeout nhận phản hồi từ Google Sheets sau khi gửi lệnh ghi."
            )

        verified = self.find_order_by_id(clean_row["order_id"])
        if not verified:
            raise SheetsServiceUnavailableError("Không xác minh được bản ghi đơn hàng vừa ghi.")
        self.trigger_gsheet_tab_sync_async("Orders")
        return verified

    def upsert_order_row(self, order_row: dict[str, Any]) -> dict[str, str]:
        """Cập nhật toàn bộ dòng đơn hàng đã chốt theo order_id (phục vụ sửa/hủy/hoàn tác hậu chốt đơn)."""
        clean_row = self._normalize_order_csv_dict(order_row)
        target_id = clean_row["order_id"].strip()
        if not target_id:
            raise ValueError("order_id không được để trống.")
        with self._lock:
            rows: list[dict[str, str]] = []
            if self.orders_path.exists() and self.orders_path.stat().st_size > 0:
                with self.orders_path.open("r", encoding="utf-8-sig", newline="") as f:
                    rows = [self._normalize_order_csv_dict(dict(r)) for r in csv.DictReader(f) if str(r.get("order_id") or "").strip()]
            replaced = False
            for idx, r in enumerate(rows):
                if r.get("order_id", "").strip() == target_id:
                    rows[idx] = clean_row
                    replaced = True
                    break
            if not replaced:
                rows.append(clean_row)
            with self.orders_path.open("w", encoding="utf-8", newline="") as wf:
                writer = csv.DictWriter(wf, fieldnames=ORDERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                writer.writeheader()
                writer.writerows(rows)
        self.trigger_gsheet_tab_sync_async("Orders")
        return dict(clean_row)

    def _queue_support_sync_locked(self, row: dict[str, str]) -> None:
        """Persist only changed local tickets; never bulk overwrite the shared sheet."""
        if not self.support_sync_enabled:
            return
        folder = self.runtime_dir / "support_outbox"
        folder.mkdir(exist_ok=True)
        sid = row.get("support_id", "")
        if not sid or not sid.replace("-", "").isalnum():
            return
        path = folder / (sid + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)

    def pending_support_sync(self) -> list[dict[str, str]]:
        with self._lock:
            return [json.loads(p.read_text(encoding="utf-8"))
                    for p in sorted((self.runtime_dir / "support_outbox").glob("*.json"))]

    def acknowledge_support_sync(self, row: dict[str, str]) -> None:
        with self._lock:
            path = self.runtime_dir / "support_outbox" / (row["support_id"] + ".json")
            if path.exists() and json.loads(path.read_text(encoding="utf-8")) == row:
                path.unlink()

    def append_support_row(self, support_row: dict[str, Any]) -> dict[str, str]:
        if self.simulate_support_write_error or self.simulate_read_error:
            raise SheetsServiceUnavailableError("Không thể ghi yêu cầu hỗ trợ vào tab Support.")
        clean_row = {col: str(support_row.get(col, "")) for col in SUPPORT_HEADERS}
        with self._lock:
            file_exists = self.support_path.exists() and self.support_path.stat().st_size > 0
            with self.support_path.open("a", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=SUPPORT_HEADERS)
                if not file_exists:
                    writer.writeheader()
                writer.writerow(clean_row)
            self._queue_support_sync_locked(clean_row)
        return clean_row

    def update_support_notify_status(self, support_id: str, notify_status: str) -> None:
        with self._lock:
            if not self.support_path.exists():
                return
            with self.support_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            for r in rows:
                if r.get("support_id") == support_id:
                    r["notify_status"] = notify_status
                    self._queue_support_sync_locked(r)
            with self.support_path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=SUPPORT_HEADERS)
                writer.writeheader()
                writer.writerows(rows)

    def update_support_contact(self, support_id: str, customer_contact: str, extra_note: str = "") -> bool:
        updated = False
        with self._lock:
            if not self.support_path.exists():
                return False
            with self.support_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            for r in rows:
                if r.get("support_id") == support_id:
                    if customer_contact.strip():
                        r["customer_contact"] = customer_contact.strip()
                    if extra_note.strip():
                        curr_reason = (r.get("reason_summary") or "").strip()
                        r["reason_summary"] = f"{curr_reason} | {extra_note.strip()}".strip(" |")
                    updated = True
                    self._queue_support_sync_locked(r)
            if updated:
                with self.support_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=SUPPORT_HEADERS)
                    writer.writeheader()
                    writer.writerows(rows)
        return updated

    def list_support_requests(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.support_path.exists():
                return []
            with self.support_path.open("r", encoding="utf-8-sig", newline="") as f:
                return [dict(r) for r in csv.DictReader(f)]

    def list_products_raw(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.products_path.exists():
                return []
            with self.products_path.open("r", encoding="utf-8-sig", newline="") as f:
                return [dict(r) for r in csv.DictReader(f)]

    def upsert_product(self, product_data: dict[str, Any]) -> dict[str, str]:
        code = str(product_data.get("product_code") or "").strip().upper()
        if not code:
            raise ValueError("Mã sản phẩm (product_code) không được để trống.")
        default_headers = [
            "product_code", "barcode", "product_name", "category", "keywords",
            "price_vnd", "unit", "pack_spec", "in_stock", "ingredients",
            "published_benefits", "usage_guide", "storage_guide", "image_url", "gallery_urls",
        ]
        with self._lock:
            rows: list[dict[str, str]] = []
            fieldnames = default_headers
            if self.products_path.exists():
                with self.products_path.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    fieldnames = list(reader.fieldnames or default_headers)
                    rows = [dict(r) for r in reader]

            in_stock_val = product_data.get("in_stock", True)
            if isinstance(in_stock_val, str):
                in_stock_str = "TRUE" if in_stock_val.strip().upper() in ("TRUE", "1", "YES", "CON") else "FALSE"
            else:
                in_stock_str = "TRUE" if bool(in_stock_val) else "FALSE"

            target_row: dict[str, str] | None = None
            for r in rows:
                if r.get("product_code", "").strip().upper() == code:
                    target_row = r
                    break

            if target_row is None:
                target_row = {col: "" for col in fieldnames}
                target_row["product_code"] = code
                rows.append(target_row)

            for col in fieldnames:
                if col == "product_code":
                    target_row[col] = code
                elif col == "in_stock" and "in_stock" in product_data:
                    target_row[col] = in_stock_str
                elif col == "price_vnd" and "price_vnd" in product_data:
                    target_row[col] = str(max(0, int(product_data["price_vnd"])))
                elif col in product_data and product_data[col] is not None:
                    target_row[col] = str(product_data[col]).strip()

            with self.products_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            return dict(target_row)

    def list_policies_raw(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.policies_path.exists():
                return []
            with self.policies_path.open("r", encoding="utf-8-sig", newline="") as f:
                return [dict(r) for r in csv.DictReader(f)]

    def upsert_policy(self, policy_data: dict[str, Any], updated_date: str) -> dict[str, str]:
        pid = str(policy_data.get("policy_id") or "").strip().upper()
        if not pid:
            raise ValueError("Mã chính sách/FAQ (policy_id) không được để trống.")
        default_headers = [
            "policy_id", "topic", "title", "keywords", "content",
            "updated_at", "image_urls", "priority_tier", "hit_count",
        ]
        with self._lock:
            rows: list[dict[str, str]] = []
            fieldnames = list(default_headers)
            if self.policies_path.exists():
                with self.policies_path.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    existing_fields = list(reader.fieldnames or default_headers)
                    for h in default_headers:
                        if h not in existing_fields:
                            existing_fields.append(h)
                    fieldnames = existing_fields
                    rows = [dict(r) for r in reader]

            target_row: dict[str, str] | None = None
            for r in rows:
                for h in fieldnames:
                    r.setdefault(h, "2" if h == "priority_tier" else ("0" if h == "hit_count" else ""))
                if r.get("policy_id", "").strip().upper() == pid:
                    target_row = r

            if target_row is None:
                target_row = {col: "" for col in fieldnames}
                target_row["policy_id"] = pid
                target_row["priority_tier"] = str(policy_data.get("priority_tier") or "1")
                target_row["hit_count"] = "0"
                rows.append(target_row)

            for col in fieldnames:
                if col == "policy_id":
                    target_row[col] = pid
                elif col == "updated_at":
                    target_row[col] = updated_date
                elif col == "priority_tier":
                    if "priority_tier" in policy_data and policy_data["priority_tier"] is not None:
                        t_val = str(policy_data["priority_tier"]).strip()
                        target_row[col] = t_val if t_val in ("1", "2", "3") else "2"
                    elif not target_row.get(col):
                        target_row[col] = "2"
                elif col == "hit_count":
                    if "hit_count" in policy_data and policy_data["hit_count"] is not None:
                        target_row[col] = str(max(0, int(policy_data["hit_count"])))
                    elif not target_row.get(col):
                        target_row[col] = "0"
                elif col in policy_data and policy_data[col] is not None:
                    target_row[col] = str(policy_data[col]).strip()

            rows.sort(key=lambda r: (int(r.get("priority_tier") or "2"), r.get("policy_id", "")))
            with self.policies_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            self._mirror_policies_to_seed_if_primary()
            return dict(target_row)

    def _mirror_policies_to_seed_if_primary(self) -> None:
        try:
            primary_runtime = (self.seed_dir.resolve().parent / "data" / "sheets").resolve()
            if self.runtime_dir.resolve() == primary_runtime and self.policies_path.exists():
                shutil.copyfile(self.policies_path, self.seed_dir / "Policies_FAQ.csv")
        except Exception:
            pass

    def update_policy_tier(self, policy_id: str, priority_tier: int) -> dict[str, str] | None:
        target = policy_id.strip().upper()
        tier_str = str(priority_tier) if priority_tier in (1, 2, 3) else "2"
        with self._lock:
            if not self.policies_path.exists():
                return None
            with self.policies_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or [])
                if "priority_tier" not in fieldnames:
                    fieldnames.append("priority_tier")
                if "hit_count" not in fieldnames:
                    fieldnames.append("hit_count")
                rows = [dict(r) for r in reader]
            updated_row: dict[str, str] | None = None
            for r in rows:
                r.setdefault("priority_tier", "2")
                r.setdefault("hit_count", "0")
                if r.get("policy_id", "").strip().upper() == target:
                    r["priority_tier"] = tier_str
                    updated_row = dict(r)
            if updated_row is None:
                return None
            rows.sort(key=lambda r: (int(r.get("priority_tier") or "2"), r.get("policy_id", "")))
            with self.policies_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            self._mirror_policies_to_seed_if_primary()
            return updated_row

    def increment_policy_hits(self, policy_ids: list[str]) -> None:
        targets = {p.strip().upper() for p in policy_ids if p and p.strip()}
        if not targets:
            return
        with self._lock:
            if not self.policies_path.exists():
                return
            with self.policies_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or [])
                if "hit_count" not in fieldnames:
                    fieldnames.append("hit_count")
                rows = [dict(r) for r in reader]
            changed = False
            for r in rows:
                if r.get("policy_id", "").strip().upper() in targets:
                    curr = int(r.get("hit_count") or 0) if str(r.get("hit_count") or "0").isdigit() else 0
                    r["hit_count"] = str(curr + 1)
                    changed = True
            if changed:
                with self.policies_path.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(rows)
                # Không chép sang seed/: hit_count chỉ là thống kê lúc chạy. Chép mỗi lần khách hỏi
                # làm seed/Policies_FAQ.csv luôn bị sửa, dễ commit nhầm và gây xung đột khi cả nhóm pull.

    def delete_policy(self, policy_id: str) -> bool:
        target = policy_id.strip().upper()
        with self._lock:
            if not self.policies_path.exists():
                return False
            with self.policies_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or [])
                rows = [dict(r) for r in reader]
            kept = [r for r in rows if r.get("policy_id", "").strip().upper() != target]
            if len(kept) == len(rows):
                return False
            with self.policies_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(kept)
            self._mirror_policies_to_seed_if_primary()
            return True

    def update_order_status(self, order_id: str, new_status: str) -> bool:
        target = order_id.strip()
        with self._lock:
            if not self.orders_path.exists():
                return False
            with self.orders_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = [self._normalize_order_csv_dict(dict(r)) for r in csv.DictReader(f) if str(r.get("order_id") or "").strip()]
            changed = False
            for r in rows:
                if r.get("order_id", "").strip() == target:
                    r["order_status"] = new_status.strip().upper()
                    changed = True
            if changed:
                with self.orders_path.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=ORDERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                    writer.writeheader()
                    writer.writerows(rows)
        if changed:
            self.trigger_gsheet_tab_sync_async("Orders")
        return changed

    def list_customers(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.customers_path.exists():
                return []
            with self.customers_path.open("r", encoding="utf-8-sig", newline="") as f:
                return [dict(r) for r in csv.DictReader(f) if str(r.get("customer_phone") or "").strip()]

    def find_customer_by_phone(self, phone: str) -> dict[str, str] | None:
        target = str(phone or "").strip()
        if not target:
            return None
        for r in self.list_customers():
            if r.get("customer_phone", "").strip() == target:
                return r
        return None

    def upsert_customer_row(self, customer_row: dict[str, Any]) -> dict[str, str]:
        phone = str(customer_row.get("customer_phone") or "").strip()
        if not phone:
            raise ValueError("customer_phone không được để trống.")
        clean = {col: str(customer_row.get(col, "") if customer_row.get(col) is not None else "") for col in CUSTOMERS_HEADERS}
        clean["customer_phone"] = phone
        with self._lock:
            rows: list[dict[str, str]] = []
            if self.customers_path.exists() and self.customers_path.stat().st_size > 0:
                with self.customers_path.open("r", encoding="utf-8-sig", newline="") as f:
                    rows = [dict(r) for r in csv.DictReader(f) if str(r.get("customer_phone") or "").strip()]
            replaced = False
            for idx, r in enumerate(rows):
                if r.get("customer_phone", "").strip() == phone:
                    merged = {col: r.get(col, "") for col in CUSTOMERS_HEADERS}
                    for k, v in clean.items():
                        if v != "" or k in ("shipping_address", "shipping_zone"):
                            merged[k] = v
                    rows[idx] = merged
                    clean = merged
                    replaced = True
                    break
            if not replaced:
                rows.append(clean)
            with self.customers_path.open("w", encoding="utf-8", newline="") as wf:
                writer = csv.DictWriter(wf, fieldnames=CUSTOMERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                writer.writeheader()
                writer.writerows(rows)
            # Không chép Customers.csv sang seed/: tệp chứa SĐT, địa chỉ khách thật, không được lên GitHub.
        self.trigger_gsheet_tab_sync_async("Customers")
        return dict(clean)

    def mark_order_sheet_sync_status(self, order_id: str, sync_status: str) -> None:
        target = str(order_id or "").strip()
        with self._lock:
            if not self.orders_path.exists():
                return
            with self.orders_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = [self._normalize_order_csv_dict(dict(r)) for r in csv.DictReader(f) if str(r.get("order_id") or "").strip()]
            changed = False
            for r in rows:
                if (not target and r.get("sheet_sync_status") != sync_status) or (target and r.get("order_id") == target):
                    r["sheet_sync_status"] = sync_status
                    changed = True
            if changed:
                with self.orders_path.open("w", encoding="utf-8", newline="") as wf:
                    writer = csv.DictWriter(wf, fieldnames=ORDERS_HEADERS, quoting=csv.QUOTE_MINIMAL)
                    writer.writeheader()
                    writer.writerows(rows)

    def trigger_gsheet_tab_sync_async(self, tab_name: str) -> None:
        """
        Đồng bộ bất đồng bộ (chịu lỗi mạng) tệp CSV runtime sang tab tương ứng trên Google Sheet thật.
        Chỉ kích hoạt trên thư mục runtime chính (data/sheets); nếu Google Sheet tạm lỗi/timeout thì
        gắn trạng thái PENDING mà không làm gián đoạn phản hồi cho khách hàng.
        """
        if not self._is_primary_runtime():
            return
        csv_file = self.orders_path if tab_name == "Orders" else (self.customers_path if tab_name == "Customers" else None)
        if csv_file is None or not csv_file.exists():
            return
        gsheets_bin = shutil.which("gsheets")
        if not gsheets_bin:
            return

        def _worker() -> None:
            with self._gsheet_sync_lock:
                try:
                    proc = subprocess.run(
                        [gsheets_bin, "mutate", "import-csv", LIVE_GSHEET_SPREADSHEET_ID, str(csv_file), "--sheet", tab_name],
                        capture_output=True,
                        text=True,
                        timeout=18,
                    )
                    if proc.returncode == 0:
                        if tab_name == "Orders":
                            self.mark_order_sheet_sync_status("", "SYNCED")
                    else:
                        if tab_name == "Orders":
                            self.mark_order_sheet_sync_status("", "PENDING")
                except Exception:
                    if tab_name == "Orders":
                        self.mark_order_sheet_sync_status("", "PENDING")

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def compare_seed_vs_runtime(
        self,
        filenames: tuple[str, ...] = ("Products.csv", "Policies_FAQ.csv", "Promotions.csv"),
    ) -> dict[str, Any]:
        """So sánh dữ liệu gốc seed/*.csv với bản chạy data/sheets/*.csv (bỏ qua cột hit_count chạy runtime)."""
        key_cols = {
            "Products.csv": "product_code",
            "Policies_FAQ.csv": "policy_id",
            "Promotions.csv": "promo_id",
        }
        ignore_cols = {
            "Policies_FAQ.csv": {"hit_count"},
        }

        def _load_keyed(path: Path, key_col: str, ignored: set[str]) -> dict[str, dict[str, str]]:
            if not path.exists():
                return {}
            out: dict[str, dict[str, str]] = {}
            with path.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    k = str(row.get(key_col) or "").strip().upper()
                    if not k:
                        continue
                    out[k] = {
                        str(col): str(val or "").strip()
                        for col, val in row.items()
                        if col and col not in ignored
                    }
            return out

        files_report: dict[str, dict[str, Any]] = {}
        total_diffs = 0
        with self._lock:
            for name in filenames:
                kcol = key_cols.get(name, "")
                ignored = ignore_cols.get(name, set())
                seed_map = _load_keyed(self.seed_dir / name, kcol, ignored)
                rt_map = _load_keyed(self.runtime_dir / name, kcol, ignored)
                diff_keys: list[str] = []
                for k in sorted(set(seed_map) | set(rt_map)):
                    if seed_map.get(k) != rt_map.get(k):
                        diff_keys.append(k)
                total_diffs += len(diff_keys)
                files_report[name] = {
                    "seed_rows": len(seed_map),
                    "runtime_rows": len(rt_map),
                    "diff_count": len(diff_keys),
                    "in_sync": len(diff_keys) == 0,
                    "sample_diff_keys": diff_keys[:10],
                }
        return {
            "in_sync": total_diffs == 0,
            "total_diffs": total_diffs,
            "files": files_report,
        }

    def sync_seed_to_runtime(
        self,
        filenames: tuple[str, ...] = ("Products.csv", "Policies_FAQ.csv", "Promotions.csv"),
    ) -> dict[str, Any]:
        """Đồng bộ một chiều từ nguồn gốc seed/*.csv sang data/sheets/*.csv (giữ lại hit_count của Policies_FAQ)."""
        synced_files: list[str] = []
        with self._lock:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            for name in filenames:
                src = self.seed_dir / name
                dst = self.runtime_dir / name
                if not src.exists():
                    continue
                if name == "Policies_FAQ.csv" and dst.exists():
                    existing_hits: dict[str, str] = {}
                    with dst.open("r", encoding="utf-8-sig", newline="") as rf:
                        for row in csv.DictReader(rf):
                            pid = str(row.get("policy_id") or "").strip().upper()
                            if pid:
                                existing_hits[pid] = str(row.get("hit_count") or "0").strip() or "0"
                    with src.open("r", encoding="utf-8-sig", newline="") as sf:
                        reader = csv.DictReader(sf)
                        fieldnames = list(reader.fieldnames or [])
                        rows = [dict(r) for r in reader if str(r.get("policy_id") or "").strip()]
                    if "hit_count" in fieldnames:
                        for r in rows:
                            pid = str(r.get("policy_id") or "").strip().upper()
                            if pid in existing_hits:
                                r["hit_count"] = existing_hits[pid]
                    with dst.open("w", encoding="utf-8", newline="") as wf:
                        writer = csv.DictWriter(wf, fieldnames=fieldnames, quoting=csv.QUOTE_MINIMAL)
                        writer.writeheader()
                        writer.writerows(rows)
                else:
                    shutil.copyfile(src, dst)
                synced_files.append(name)
            self._catalog_cache = None
            self._promotions_cache = None
        report = self.compare_seed_vs_runtime(filenames)
        report["synced_files"] = synced_files
        return report

    def list_pending_sync_orders(self) -> list[dict[str, str]]:
        """Lấy danh sách các đơn hàng có trạng thái đồng bộ Google Sheets là PENDING hoặc FAILED."""
        pending: list[dict[str, str]] = []
        for row in self.list_orders():
            st = str(row.get("sheet_sync_status") or "").strip().upper()
            if st in ("PENDING", "FAILED"):
                pending.append(row)
        return pending

    def retry_pending_orders_sync(
        self,
        sync_runner: Callable[[Path, str], bool] | None = None,
    ) -> dict[str, Any]:
        """Thử đồng bộ lại các đơn hàng PENDING/FAILED lên Google Sheets (chống ghi trùng theo order_id)."""
        pending = self.list_pending_sync_orders()
        order_ids = list(dict.fromkeys(str(r.get("order_id") or "").strip() for r in pending if str(r.get("order_id") or "").strip()))
        if not order_ids:
            return {
                "attempted": 0,
                "synced": 0,
                "failed": 0,
                "synced_order_ids": [],
                "failed_order_ids": [],
                "reason": "no_pending_orders",
            }

        with self._gsheet_sync_lock:
            ok = False
            reason = "ok"
            if sync_runner is not None:
                try:
                    ok = bool(sync_runner(self.orders_path, "Orders"))
                    if not ok:
                        reason = "runner_failed"
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    reason = f"runner_error:{type(exc).__name__}"
            else:
                gsheets_bin = shutil.which("gsheets")
                if not gsheets_bin:
                    return {
                        "attempted": len(order_ids),
                        "synced": 0,
                        "failed": len(order_ids),
                        "synced_order_ids": [],
                        "failed_order_ids": order_ids,
                        "reason": "gsheets_cli_missing",
                    }
                try:
                    proc = subprocess.run(
                        [gsheets_bin, "mutate", "import-csv", LIVE_GSHEET_SPREADSHEET_ID, str(self.orders_path), "--sheet", "Orders"],
                        capture_output=True,
                        text=True,
                        timeout=18,
                    )
                    ok = proc.returncode == 0
                    if not ok:
                        reason = f"gsheets_exit_{proc.returncode}"
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    reason = f"gsheets_error:{type(exc).__name__}"

        target_status = "SYNCED" if ok else "FAILED"
        for oid in order_ids:
            self.mark_order_sheet_sync_status(oid, target_status)
        return {
            "attempted": len(order_ids),
            "synced": len(order_ids) if ok else 0,
            "failed": 0 if ok else len(order_ids),
            "synced_order_ids": order_ids if ok else [],
            "failed_order_ids": [] if ok else order_ids,
            "reason": reason,
        }

    def update_support_status(self, support_id: str, new_status: str) -> bool:
        target = support_id.strip()
        with self._lock:
            if not self.support_path.exists():
                return False
            with self.support_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or SUPPORT_HEADERS)
                rows = [dict(r) for r in reader]
            changed = False
            for r in rows:
                if r.get("support_id", "").strip() == target:
                    r["status"] = new_status.strip().upper()
                    self._queue_support_sync_locked(r)
                    changed = True
            if changed:
                with self.support_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(rows)
            return changed
