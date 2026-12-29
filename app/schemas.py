from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator, model_validator


class SessionCreateRequest(BaseModel):
    reset: bool = False


class ChatImageItem(BaseModel):
    url: str
    title: str
    caption: str | None = None
    category: str = "product"


class QuickReplyOption(BaseModel):
    label: str
    message: str = ""
    prefill: str | None = None
    action: str | None = None


class HandoffInfo(BaseModel):
    requested: bool = False
    support_id: str | None = None
    saved_to_queue: bool = False
    staff_notified: bool = False


class DraftOrderItem(BaseModel):
    product_code: str
    product_name: str
    qty: int = Field(ge=1)
    unit_price_vnd: int = Field(ge=0)
    line_total_vnd: int = Field(ge=0)
    image_url: str | None = None


class DraftOrderView(BaseModel):
    draft_id: str
    order_id: str | None = None
    version: int = Field(default=1, ge=1)
    status: str
    customer_name: str | None = None
    customer_phone: str | None = None
    shipping_address: str | None = None
    items: list[DraftOrderItem] = Field(default_factory=list)
    subtotal_vnd: int = 0
    discount_vnd: int = 0
    subtotal_after_discount_vnd: int = 0
    voucher_code: str | None = None
    promotion_summary: str | None = None
    upsell_hint: str | None = None
    applied_promotions: list[dict[str, Any]] = Field(default_factory=list)
    free_gifts: list[dict[str, Any]] = Field(default_factory=list)
    shipping_fee_vnd: int | None = None
    shipping_fee_note: str | None = None
    total_vnd: int = 0
    awaiting_profile_confirmation: bool = False


class ChatMessageHistoryItem(BaseModel):
    id: int
    role: str
    content: str
    business_state: str | None = None
    reference_id: str | None = None
    images: list[ChatImageItem] = Field(default_factory=list)
    quick_replies: list[QuickReplyOption] = Field(default_factory=list)
    created_at: str


class SessionResponse(BaseModel):
    status: Literal["ok"] = "ok"
    session_id: str
    is_new: bool
    storage_mode: str
    human_takeover: bool = False
    messages: list[ChatMessageHistoryItem] = Field(default_factory=list)
    draft_order: DraftOrderView | None = None


class ChatSendRequest(BaseModel):
    message: str = ""
    client_msg_id: str | None = Field(default=None, max_length=64)
    image_data_url: str | None = Field(default=None, max_length=9_000_000)
    image_name: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def validate_message_or_image(self) -> "ChatSendRequest":
        cleaned = (self.message or "").strip()
        has_img = bool(self.image_data_url and self.image_data_url.strip())
        if not cleaned and not has_img:
            raise ValueError("Tin nhắn không được để trống.")
        if len(cleaned) > 1000:
            raise ValueError("Tin nhắn vượt quá giới hạn 1000 ký tự. Anh/chị chia nhỏ câu hỏi giúp em nhé.")
        self.message = cleaned
        if self.image_data_url is not None:
            self.image_data_url = self.image_data_url.strip() or None
        return self


class OrderConfirmRequest(BaseModel):
    draft_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)


class SupportHandoffRequest(BaseModel):
    reason: str = Field(min_length=2, max_length=500)
    contact_phone: str | None = Field(default=None, max_length=15)

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Vui lòng nhập nội dung cần nhân viên hỗ trợ.")
        return cleaned


class BotActionResponse(BaseModel):
    """Hợp đồng phản hồi chuẩn cho mọi tương tác nghiệp vụ (hỗ trợ đính kèm bộ ảnh trực quan & nút bấm nhanh)."""

    status: Literal["ok"] = "ok"
    reply: str
    handoff: HandoffInfo = Field(default_factory=HandoffInfo)
    business_state: str = "TECHNICAL_READY"
    reference_id: str | None = None
    session_id: str
    draft_order: DraftOrderView | None = None
    images: list[ChatImageItem] = Field(default_factory=list)
    user_images: list[ChatImageItem] = Field(default_factory=list)
    quick_replies: list[QuickReplyOption] = Field(default_factory=list)
    human_takeover: bool = False
    integration_mode: str = "n8n_webhook"
    brain_tier: str = "TIER_2_CONTEXT_AI"
