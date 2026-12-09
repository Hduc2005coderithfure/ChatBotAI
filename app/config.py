from functools import lru_cache
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Cấu hình ứng dụng đọc từ tệp .env hoặc biến môi trường hệ thống."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )

    APP_ENV: str = "development"
    APP_HOST: str = "127.0.0.1"
    APP_PORT: int = 8000

    # Chế độ điều phối:
    # - "auto" / "local": chạy ngay bộ xử lý nghiệp vụ nội bộ với dữ liệu CSV/SQLite-Postgres (chưa cần API ngoài)
    # - "n8n": chuyển toàn bộ điều phối sang n8n Webhook POST (khi đã bật n8n + Gemini + Google Sheets)
    ORCHESTRATOR_MODE: str = "auto"

    SESSION_SECRET_KEY: str = "dev-only-change-me-in-env-32-chars-minimum"
    SESSION_COOKIE_NAME: str = "dt_session_token"
    SESSION_COOKIE_SECURE: bool = False

    DATABASE_URL: str = ""
    LOCAL_SQLITE_PATH: str = "data/local_dev.db"
    LOCAL_SHEETS_RUNTIME_DIR: str = "data/sheets"
    LOCAL_UPLOADS_DIR: str = "data/uploads"

    # Cấu hình Google Gemini Multimodal Vision API (Nhận diện NSX/HSD, bao bì sản phẩm & ảnh lỗi)
    GEMINI_API_KEY: str = ""
    GEMINI_VISION_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_VISION_TIMEOUT_SECONDS: float = 20.0

    N8N_WEBHOOK_URL: str = Field(
        default="http://127.0.0.1:5678/webhook/website-mvp",
        validation_alias=AliasChoices("N8N_TARGET_WEBHOOK_URL", "N8N_WEBHOOK_URL"),
    )
    N8N_WEBHOOK_SECRET: str = "dev-internal-n8n-token"
    N8N_CONNECT_TIMEOUT_SECONDS: float = 3.0
    N8N_READ_TIMEOUT_SECONDS: float = 20.0

    # Webhook thông báo kênh nhân viên tùy chọn (Telegram bridge / Slack / Email webhook)
    STAFF_NOTIFY_WEBHOOK_URL: str = ""

    # Cấu hình tích hợp Fanpage Facebook Messenger (Meta Graph API)
    FB_VERIFY_TOKEN: str = "sieu_thi_dt_fb_verify_2026"
    FB_PAGE_ACCESS_TOKEN: str = ""
    FB_APP_SECRET: str = ""
    FB_GRAPH_API_VERSION: str = "v21.0"
    # URL HTTPS công khai (ngrok / Cloudflare Tunnel / tên miền thật) để gửi ảnh sản phẩm sang Messenger
    PUBLIC_BASE_URL: str = ""

    MAX_MESSAGE_LENGTH: int = 1000
    RATE_LIMIT_MAX_REQUESTS: int = 10
    RATE_LIMIT_WINDOW_SECONDS: int = 60

    @property
    def use_n8n_webhook(self) -> bool:
        if ".internal/" in self.N8N_WEBHOOK_URL:
            return True
        mode = self.ORCHESTRATOR_MODE.strip().lower()
        return mode == "n8n"


@lru_cache
def get_settings() -> Settings:
    return Settings()
