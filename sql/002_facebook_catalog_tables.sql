-- ============================================================================
-- BẢNG DỮ LIỆU SẢN PHẨM, CHÍNH SÁCH, ĐƠN HÀNG & HỖ TRỢ TRONG POSTGRESQL
-- Giúp Workflow n8n Fanpage Facebook chạy ngay lập tức với Postgres account
-- mà không bắt buộc phải cấu hình Google Cloud OAuth2 phức tạp trên localhost.
-- ============================================================================

CREATE TABLE IF NOT EXISTS dt_products (
    product_code VARCHAR(32) PRIMARY KEY,
    barcode VARCHAR(32),
    product_name TEXT NOT NULL,
    category VARCHAR(120) NOT NULL,
    keywords TEXT NOT NULL DEFAULT '',
    price_vnd BIGINT NOT NULL CHECK (price_vnd >= 0),
    unit VARCHAR(64) NOT NULL DEFAULT '',
    pack_spec VARCHAR(120) NOT NULL DEFAULT '',
    in_stock BOOLEAN NOT NULL DEFAULT TRUE,
    ingredients TEXT NOT NULL DEFAULT '',
    published_benefits TEXT NOT NULL DEFAULT '',
    usage_guide TEXT NOT NULL DEFAULT '',
    storage_guide TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    gallery_urls TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS dt_policies_faq (
    policy_id VARCHAR(48) PRIMARY KEY,
    topic VARCHAR(64) NOT NULL,
    title TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    image_urls TEXT NOT NULL DEFAULT '',
    updated_at VARCHAR(32) NOT NULL DEFAULT '',
    priority_tier INTEGER NOT NULL DEFAULT 2 CHECK (priority_tier IN (1, 2, 3)),
    hit_count INTEGER NOT NULL DEFAULT 0
);

ALTER TABLE dt_policies_faq
    ADD COLUMN IF NOT EXISTS priority_tier INTEGER NOT NULL DEFAULT 2;

ALTER TABLE dt_policies_faq
    ADD COLUMN IF NOT EXISTS hit_count INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS dt_orders (
    order_id VARCHAR(40) PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    session_id UUID NOT NULL,
    draft_id UUID NOT NULL,
    channel VARCHAR(24) NOT NULL DEFAULT 'FACEBOOK',
    customer_psid VARCHAR(64),
    customer_name VARCHAR(120) NOT NULL,
    customer_phone VARCHAR(20) NOT NULL,
    shipping_address TEXT NOT NULL,
    items_summary TEXT NOT NULL,
    items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    subtotal_vnd BIGINT NOT NULL DEFAULT 0,
    discount_vnd BIGINT NOT NULL DEFAULT 0,
    voucher_code VARCHAR(48) NOT NULL DEFAULT '',
    shipping_fee_vnd VARCHAR(32) NOT NULL DEFAULT 'CAN_XAC_NHAN',
    total_vnd BIGINT NOT NULL DEFAULT 0,
    payment_method VARCHAR(32) NOT NULL DEFAULT 'COD',
    delivery_note TEXT NOT NULL DEFAULT '',
    order_status VARCHAR(32) NOT NULL DEFAULT 'NEW',
    sheet_sync_status VARCHAR(24) NOT NULL DEFAULT 'SYNCED',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS discount_vnd BIGINT NOT NULL DEFAULT 0;
ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS voucher_code VARCHAR(48) NOT NULL DEFAULT '';
ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS payment_method VARCHAR(32) NOT NULL DEFAULT 'COD';
ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS delivery_note TEXT NOT NULL DEFAULT '';
ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS sheet_sync_status VARCHAR(24) NOT NULL DEFAULT 'SYNCED';
ALTER TABLE dt_orders ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE TABLE IF NOT EXISTS dt_support (
    support_id VARCHAR(40) PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    session_id UUID NOT NULL,
    trigger_type VARCHAR(48) NOT NULL,
    customer_contact VARCHAR(120) NOT NULL DEFAULT '',
    reason_summary TEXT NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'NEW',
    notify_status VARCHAR(32) NOT NULL DEFAULT 'QUEUED_FROM_FACEBOOK'
);

CREATE TABLE IF NOT EXISTS dt_promotions (
    promo_id VARCHAR(64) PRIMARY KEY,
    title TEXT NOT NULL,
    promo_type VARCHAR(32) NOT NULL DEFAULT 'PRODUCT_DISCOUNT',
    discount_kind VARCHAR(32) NOT NULL DEFAULT 'PERCENT',
    discount_value BIGINT NOT NULL DEFAULT 0,
    max_discount_vnd BIGINT NOT NULL DEFAULT 0,
    scope_type VARCHAR(24) NOT NULL DEFAULT 'ALL',
    target_values TEXT NOT NULL DEFAULT '',
    min_qty INTEGER NOT NULL DEFAULT 1,
    min_subtotal_vnd BIGINT NOT NULL DEFAULT 0,
    voucher_code VARCHAR(48) NOT NULL DEFAULT '',
    gift_product_code VARCHAR(32) NOT NULL DEFAULT '',
    gift_qty INTEGER NOT NULL DEFAULT 0,
    stackable BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    start_date VARCHAR(16) NOT NULL DEFAULT '',
    end_date VARCHAR(16) NOT NULL DEFAULT '',
    public_summary TEXT NOT NULL DEFAULT '',
    updated_at VARCHAR(32) NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS dt_customers (
    customer_id VARCHAR(40) PRIMARY KEY,
    customer_phone VARCHAR(20) NOT NULL UNIQUE,
    customer_name VARCHAR(120) NOT NULL,
    shipping_address TEXT NOT NULL DEFAULT '',
    shipping_zone VARCHAR(32) NOT NULL DEFAULT '',
    fb_psid VARCHAR(64) NOT NULL DEFAULT '',
    web_visitor_hash VARCHAR(64) NOT NULL DEFAULT '',
    order_count INTEGER NOT NULL DEFAULT 0,
    total_spent_vnd BIGINT NOT NULL DEFAULT 0,
    last_order_id VARCHAR(40) NOT NULL DEFAULT '',
    last_order_at VARCHAR(40) NOT NULL DEFAULT '',
    updated_at VARCHAR(40) NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_dt_customers_psid
    ON dt_customers (fb_psid) WHERE fb_psid <> '';

CREATE INDEX IF NOT EXISTS idx_dt_customers_visitor
    ON dt_customers (web_visitor_hash) WHERE web_visitor_hash <> '';

CREATE TABLE IF NOT EXISTS dt_order_revisions (
    revision_id VARCHAR(48) PRIMARY KEY,
    order_id VARCHAR(40) NOT NULL,
    session_id VARCHAR(64) NOT NULL DEFAULT '',
    changed_at VARCHAR(40) NOT NULL,
    action_type VARCHAR(48) NOT NULL,
    change_summary TEXT NOT NULL,
    before_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    after_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    undone BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_dt_order_revisions_order
    ON dt_order_revisions (order_id, changed_at DESC);
