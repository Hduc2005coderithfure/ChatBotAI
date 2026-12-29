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

    # Cấu hình Bộ não 2 – Model Qwen nội bộ công ty (OpenAI-compatible / vLLM / Ollama / DashScope)
    # Chuyên xử lý câu ngoài lề, xã giao Messenger và hỏi đáp ngắn / trung bình để tối ưu tốc độ & chi phí Token
    QWEN_ENABLED: bool = True
    QWEN_API_BASE_URL: str = ""
    QWEN_API_KEY: str = ""
    QWEN_MODEL: str = "qwen2.5-7b-instruct"
    QWEN_TIMEOUT_SECONDS: float = 12.0
    # Budget riêng cho khách thật; kiểm thử quản trị không kéo dài thời gian chờ của khách.
    QWEN_INTERACTIVE_TIMEOUT_SECONDS: float = Field(default=3.0, gt=0)
    QWEN_DIAGNOSTIC_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0)
    QWEN_CIRCUIT_BREAKER_SECONDS: float = 45.0

    # Cấu hình Bộ não 3 – Google Gemini API (Tư vấn đa điều kiện phức tạp, lên đơn nháp & Multimodal Vision NSX/HSD)
    GEMINI_API_KEY: str = ""
    GEMINI_VISION_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_VISION_TIMEOUT_SECONDS: float = 20.0
    GEMINI_CHAT_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_CHAT_TIMEOUT_SECONDS: float = 15.0
    GEMINI_DIRECT_FALLBACK_ENABLED: bool = True
    TURN_READER_ENABLED: bool = False
    TURN_READER_TIMEOUT_SECONDS: float = 4.0

    N8N_WEBHOOK_URL: str = Field(
        default="http://127.0.0.1:5678/webhook/website-mvp",
        validation_alias=AliasChoices("N8N_TARGET_WEBHOOK_URL", "N8N_WEBHOOK_URL"),
    )
    # Webhook riêng chỉ nhận đồng bộ Support; để trống khi chưa cấu hình workflow.
    N8N_SUPPORT_SYNC_URL: str = ""
    N8N_WEBHOOK_SECRET: str = "dev-internal-n8n-token"
    N8N_CONNECT_TIMEOUT_SECONDS: float = 3.0
    N8N_READ_TIMEOUT_SECONDS: float = 20.0
    N8N_CIRCUIT_BREAKER_SECONDS: float = 45.0

    # Webhook thông báo kênh nhân viên tùy chọn (Telegram bridge / Slack / Email webhook)
    STAFF_NOTIFY_WEBHOOK_URL: str = ""

    # Cấu hình tích hợp Fanpage Facebook Messenger (Meta Graph API)
    FB_VERIFY_TOKEN: str = "sieu_thi_dt_fb_verify_2026"
    FB_PAGE_ACCESS_TOKEN: str = ""
    FB_APP_SECRET: str = ""
    FB_GRAPH_API_VERSION: str = "v21.0"
    # Khách nhắn nhiều tin liền: chờ khách ngừng nhắn bấy nhiêu giây (tối đa FB_MERGE_MAX_SECONDS) rồi trả lời một lần
    FB_MERGE_WAIT_SECONDS: float = 2.5
    FB_MERGE_MAX_SECONDS: float = 8.0
    # URL HTTPS công khai (ngrok / Cloudflare Tunnel / tên miền thật) để gửi ảnh sản phẩm sang Messenger
    PUBLIC_BASE_URL: str = ""

    # Đăng nhập trang quản trị khi truy cập từ máy khác qua tunnel (trên chính máy server thì không cần)
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = ""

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
