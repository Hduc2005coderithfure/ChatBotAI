-- ============================================================================
-- KHỞI TẠO SCHEMA POSTGRESQL – DỰ ÁN CHATBOT AI SIÊU THỊ DT
-- Chạy tự động khi FastAPI kết nối DATABASE_URL hoặc chạy thủ công qua psql
-- ============================================================================

CREATE TABLE IF NOT EXISTS sessions (
    session_id UUID PRIMARY KEY,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'ENDED')),
    is_processing BOOLEAN NOT NULL DEFAULT FALSE,
    human_takeover BOOLEAN NOT NULL DEFAULT FALSE,
    session_context_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_active_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS human_takeover BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS session_context_json JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE TABLE IF NOT EXISTS chat_messages (
    id BIGSERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    client_msg_id VARCHAR(255),
    role VARCHAR(16) NOT NULL CHECK (role IN ('user', 'assistant', 'staff', 'system_notice')),
    content TEXT NOT NULL,
    business_state VARCHAR(64),
    reference_id VARCHAR(255),
    images_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    cached_response_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_session_order
    ON chat_messages (session_id, id ASC);

ALTER TABLE chat_messages
    ADD COLUMN IF NOT EXISTS images_json JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE chat_messages
    ALTER COLUMN client_msg_id TYPE VARCHAR(255),
    ALTER COLUMN business_state TYPE VARCHAR(64),
    ALTER COLUMN reference_id TYPE VARCHAR(255);

CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_messages_client_dedup
    ON chat_messages (session_id, client_msg_id)
    WHERE client_msg_id IS NOT NULL AND role = 'user';

ALTER TABLE chat_messages
    ADD COLUMN IF NOT EXISTS images_json JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS draft_orders (
    draft_id UUID PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    order_id VARCHAR(32) UNIQUE,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    status VARCHAR(24) NOT NULL DEFAULT 'COLLECTING'
        CHECK (status IN ('COLLECTING', 'READY_TO_CONFIRM', 'CONFIRMING', 'PENDING_VERIFY', 'CONFIRMED', 'CANCELLED')),
    customer_name VARCHAR(120),
    customer_phone VARCHAR(10),
    shipping_address TEXT,
    items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    subtotal_vnd BIGINT NOT NULL DEFAULT 0 CHECK (subtotal_vnd >= 0),
    discount_vnd BIGINT NOT NULL DEFAULT 0 CHECK (discount_vnd >= 0),
    voucher_code VARCHAR(48),
    promotion_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    shipping_fee_vnd BIGINT NULL CHECK (shipping_fee_vnd IS NULL OR shipping_fee_vnd >= 0),
    shipping_fee_note TEXT,
    total_vnd BIGINT NOT NULL DEFAULT 0 CHECK (total_vnd >= 0),
    confirmed_at TIMESTAMPTZ NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE draft_orders
    ADD COLUMN IF NOT EXISTS discount_vnd BIGINT NOT NULL DEFAULT 0;

ALTER TABLE draft_orders
    ADD COLUMN IF NOT EXISTS voucher_code VARCHAR(48);

ALTER TABLE draft_orders
    ADD COLUMN IF NOT EXISTS promotion_json JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_draft_per_session
    ON draft_orders (session_id)
    WHERE status IN ('COLLECTING', 'READY_TO_CONFIRM', 'CONFIRMING', 'PENDING_VERIFY');

-- Bảng bộ nhớ hội thoại tương thích chuẩn node Postgres Chat Memory của n8n
CREATE TABLE IF NOT EXISTS n8n_chat_histories (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(255) NOT NULL,
    message JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_n8n_chat_histories_session
    ON n8n_chat_histories (session_id);
