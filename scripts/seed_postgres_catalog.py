"""
Đồng bộ toàn bộ dữ liệu sản phẩm (Products.csv) và chính sách/nhà máy (Policies_FAQ.csv)
vào PostgreSQL (chatbot_dt) để Workflow n8n Fanpage Facebook chạy trực tiếp siêu tốc.

Cách chạy lại mỗi khi bạn sửa file CSV:
    .\.venv\Scripts\python.exe scripts\seed_postgres_catalog.py
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import psycopg

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.config import get_settings


def main() -> int:
    settings = get_settings()
    db_url = (settings.DATABASE_URL or "").strip()
    if not db_url:
        print("[LỖI] Chưa cấu hình DATABASE_URL trong tệp .env")
        return 1

    sheets_dir = BASE_DIR / "data" / "sheets"
    if not (sheets_dir / "Products.csv").exists():
        sheets_dir = BASE_DIR / "seed"

    sql_001 = (BASE_DIR / "sql" / "001_init_schema.sql").read_text(encoding="utf-8")
    sql_002 = (BASE_DIR / "sql" / "002_facebook_catalog_tables.sql").read_text(encoding="utf-8")

    with psycopg.connect(db_url, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(sql_001)
            cur.execute(sql_002)
            cur.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS human_takeover BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE chat_messages DROP CONSTRAINT IF EXISTS chat_messages_role_check;")
            cur.execute("ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_role_check CHECK (role IN ('user', 'assistant', 'staff', 'system_notice'));")

            prod_count = 0
            with (sheets_dir / "Products.csv").open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    code = (row.get("product_code") or "").strip().upper()
                    if not code:
                        continue
                    cur.execute(
                        """
                        INSERT INTO dt_products (
                            product_code, barcode, product_name, category, keywords,
                            price_vnd, unit, pack_spec, in_stock, ingredients,
                            published_benefits, usage_guide, storage_guide, image_url, gallery_urls, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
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
                            code,
                            (row.get("barcode") or "").strip(),
                            (row.get("product_name") or "").strip(),
                            (row.get("category") or "").strip(),
                            (row.get("keywords") or "").strip(),
                            int(row.get("price_vnd") or 0),
                            (row.get("unit") or "").strip(),
                            (row.get("pack_spec") or "").strip(),
                            (row.get("in_stock") or "").strip().upper() == "TRUE",
                            (row.get("ingredients") or "").strip(),
                            (row.get("published_benefits") or "").strip(),
                            (row.get("usage_guide") or "").strip(),
                            (row.get("storage_guide") or "").strip(),
                            (row.get("image_url") or "").strip(),
                            (row.get("gallery_urls") or "").strip(),
                        ),
                    )
                    prod_count += 1

            pol_count = 0
            with (sheets_dir / "Policies_FAQ.csv").open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    pid = (row.get("policy_id") or "").strip()
                    if not pid:
                        continue
                    cur.execute(
                        """
                        INSERT INTO dt_policies_faq (
                            policy_id, topic, title, keywords, content, image_urls, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (policy_id) DO UPDATE SET
                            topic = EXCLUDED.topic,
                            title = EXCLUDED.title,
                            keywords = EXCLUDED.keywords,
                            content = EXCLUDED.content,
                            image_urls = EXCLUDED.image_urls,
                            updated_at = EXCLUDED.updated_at;
                        """,
                        (
                            pid,
                            (row.get("topic") or "").strip(),
                            (row.get("title") or "").strip(),
                            (row.get("keywords") or "").strip(),
                            (row.get("content") or "").strip(),
                            (row.get("image_urls") or "").strip(),
                            (row.get("updated_at") or "").strip(),
                        ),
                    )
                    pol_count += 1

            conn.commit()
            print(f"[THÀNH CÔNG] Đã nạp {prod_count} sản phẩm vào bảng dt_products và {pol_count} chính sách vào bảng dt_policies_faq (PostgreSQL chatbot_dt).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
