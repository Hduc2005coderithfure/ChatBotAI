"""
Adapter đọc/ghi 4 tab dữ liệu nghiệp vụ (Products, Policies_FAQ, Orders, Support)
trên bản sao CSV cục bộ (khởi tạo tự động từ thư mục seed/) phục vụ chạy sản phẩm độc lập
và kiểm đếm dòng thực tế trong kiểm thử tích hợp trước khi nối Google Sheets API thật qua n8n.
"""

from __future__ import annotations

import csv
import shutil
import threading
from pathlib import Path
from typing import Any

from app.catalog_lookup import CatalogStore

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
    "shipping_fee_vnd",
    "total_vnd",
    "order_status",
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

    def __init__(self, seed_dir: str | Path, runtime_dir: str | Path) -> None:
        self.seed_dir = Path(seed_dir)
        self.runtime_dir = Path(runtime_dir)
        self._lock = threading.Lock()
        # Cờ mô phỏng lỗi phục vụ kiểm thử tự động
        self.simulate_read_error: bool = False
        self.simulate_order_write_mode: str = "normal"  # normal | timeout_before_write | timeout_after_write | error
        self.simulate_support_write_error: bool = False
        self._catalog_cache: tuple[tuple[int, int, int, int], CatalogStore] | None = None
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        for name in ("Products.csv", "Policies_FAQ.csv", "Orders.csv", "Support.csv"):
            src = self.seed_dir / name
            dst = self.runtime_dir / name
            if not dst.exists() and src.exists():
                shutil.copyfile(src, dst)

    @property
    def products_path(self) -> Path:
        return self.runtime_dir / "Products.csv"

    @property
    def policies_path(self) -> Path:
        return self.runtime_dir / "Policies_FAQ.csv"

    @property
    def orders_path(self) -> Path:
        return self.runtime_dir / "Orders.csv"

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

    def append_order_verified(self, order_row: dict[str, Any]) -> dict[str, str]:
        """
        Ghi 1 dòng vào tab Orders (đảm bảo giữ số 0 đầu của customer_phone dạng chuỗi)
        và đọc xác minh lại theo order_id trước khi trả thành công.
        """
        if self.simulate_order_write_mode == "error":
            raise SheetsServiceUnavailableError("Lỗi dịch vụ khi ghi vào tab Orders.")
        if self.simulate_order_write_mode == "timeout_before_write":
            raise SheetsWriteUncertainTimeoutError("Timeout khi đang gửi yêu cầu ghi vào tab Orders.")

        clean_row = {col: str(order_row.get(col, "")) for col in ORDERS_HEADERS}
        # Đảm bảo số điện thoại luôn lưu chuỗi giữ số 0 đầu
        clean_row["customer_phone"] = str(order_row.get("customer_phone", "")).strip()

        with self._lock:
            file_exists = self.orders_path.exists() and self.orders_path.stat().st_size > 0
            with self.orders_path.open("a", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=ORDERS_HEADERS)
                if not file_exists:
                    writer.writeheader()
                writer.writerow(clean_row)

        if self.simulate_order_write_mode == "timeout_after_write":
            raise SheetsWriteUncertainTimeoutError(
                "Timeout nhận phản hồi từ Google Sheets sau khi gửi lệnh ghi."
            )

        verified = self.find_order_by_id(clean_row["order_id"])
        if not verified:
            raise SheetsServiceUnavailableError("Không xác minh được bản ghi đơn hàng vừa ghi.")
        return verified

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

            with self.products_path.open("w", encoding="utf-8-sig", newline="") as f:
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
            with self.policies_path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            return dict(target_row)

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
            with self.policies_path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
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
                with self.policies_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(rows)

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
            with self.policies_path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(kept)
            return True

    def update_order_status(self, order_id: str, new_status: str) -> bool:
        target = order_id.strip()
        with self._lock:
            if not self.orders_path.exists():
                return False
            with self.orders_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = list(reader.fieldnames or ORDERS_HEADERS)
                rows = [dict(r) for r in reader]
            changed = False
            for r in rows:
                if r.get("order_id", "").strip() == target:
                    r["order_status"] = new_status.strip().upper()
                    changed = True
            if changed:
                with self.orders_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(rows)
            return changed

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
                    changed = True
            if changed:
                with self.support_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(rows)
            return changed
