"""
Bộ não 2 – Client kết nối API Model Qwen nội bộ của công ty (DirectQwenChatClient).

Thiết kế tối ưu cho Fanpage Facebook Messenger & Web Chat theo kiến trúc 3 Bộ não:
- Bộ não 1 (Local Instant): Câu hỏi đơn giản, lặp lại nhiều (< 50ms, 0 Token).
- Bộ não 2 (Qwen Công ty): Câu ngoài lề/xã giao Messenger, câu nối mạch ngắn, hỏi đáp sản phẩm/chính sách độ phức tạp vừa.
- Bộ não 3 (Google Gemini): Tư vấn đa điều kiện phức tạp, lên đơn nháp nhiều lượt, khiếu nại khó & đọc ảnh Vision NSX/HSD.

Hỗ trợ mọi chuẩn triển khai API Qwen phổ biến:
- Chuẩn OpenAI-compatible: vLLM, SGLang, LiteLLM, LM Studio, Ollama (/v1/chat/completions), DashScope compatible-mode.
- Chuẩn Ollama gốc (/api/chat).
- Tự gọt sạch thẻ <think>...</think> của dòng Qwen3 / QwQ trước khi bóc JSON 6 trường.
- Tích hợp Circuit Breaker 30 giây để khi server Qwen nội bộ bảo trì sẽ chuyển ngay 0ms sang Bộ não 3 (Gemini).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import httpx

from app.catalog_lookup import CatalogStore, detect_short_format_reply
from app.config import Settings
from app.gemini_chat import apply_validated_llm_output, prepare_llm_turn_context
from app.vision_inspector import _extract_json_dict

logger = logging.getLogger("chatbot_dt.qwen_chat")

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)


def strip_qwen_thinking_blocks(raw_text: str) -> str:
    """Loại bỏ khối suy luận <think>...</think> của Qwen3 / QwQ để lấy sạch đối tượng JSON trả lời."""
    if not raw_text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", str(raw_text))
    # Trường hợp model cắt cụt thẻ </think> chưa đóng kịp
    if "<think>" in cleaned.lower() and "</think>" not in cleaned.lower():
        idx = cleaned.lower().rfind("<think>")
        cleaned = cleaned[:idx]
    return cleaned.strip()


def resolve_qwen_chat_completions_url(base_url: str) -> str:
    """
    Chuẩn hóa địa chỉ endpoint Qwen:
    - 'http://192.168.1.50:8001' -> 'http://192.168.1.50:8001/v1/chat/completions'
    - 'http://192.168.1.50:8001/v1' -> 'http://192.168.1.50:8001/v1/chat/completions'
    - 'http://192.168.1.50:8001/v1/chat/completions' -> giữ nguyên
    - 'http://127.0.0.1:11434/api/chat' -> giữ nguyên (Ollama native)
    """
    clean = (base_url or "").strip().rstrip("/")
    if not clean:
        return ""
    low = clean.lower()
    if low.endswith("/chat/completions") or low.endswith("/api/chat"):
        return clean
    if low.endswith("/v1") or low.endswith("/compatible-mode/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


class DirectQwenChatClient:
    """Client gọi API Model Qwen nội bộ công ty với Circuit Breaker & Hậu kiểm An toàn Python."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._injected_client = http_client
        self._unhealthy_until: float = 0.0
        self._supports_json_response_format: bool = True
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(
                timeout=float(settings.QWEN_TIMEOUT_SECONDS or 12.0),
                connect=3.5,
            )
        )

    async def close(self) -> None:
        if self._injected_client is None:
            await self._client.aclose()

    def is_circuit_open(self) -> bool:
        return self._unhealthy_until > time.monotonic()

    def circuit_seconds_remaining(self) -> int:
        """Số giây còn lại trước khi thử gọi lại Qwen (0 nếu không bị ngắt)."""
        remaining = self._unhealthy_until - time.monotonic()
        return int(remaining + 0.999) if remaining > 0 else 0

    def reset_circuit(self) -> None:
        self._unhealthy_until = 0.0

    @property
    def is_available(self) -> bool:
        if not self.settings.QWEN_ENABLED:
            return False
        return bool((self.settings.QWEN_API_BASE_URL or "").strip())

    def _extract_content_text(self, data: dict[str, Any]) -> str:
        # 1. Chuẩn OpenAI-compatible: choices[0].message.content
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0] if isinstance(choices[0], dict) else {}
            msg = first.get("message") if isinstance(first.get("message"), dict) else {}
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                return content
            if isinstance(content, list):
                parts = [
                    str(p.get("text") or "")
                    for p in content
                    if isinstance(p, dict) and p.get("type") in (None, "text")
                ]
                joined = "\n".join(parts).strip()
                if joined:
                    return joined
            if isinstance(first.get("text"), str):
                return str(first["text"])

        # 2. Chuẩn Ollama native (/api/chat): message.content
        ollama_msg = data.get("message")
        if isinstance(ollama_msg, dict) and isinstance(ollama_msg.get("content"), str):
            return str(ollama_msg["content"])

        # 3. Chuẩn DashScope native: output.text hoặc output.choices[0].message.content
        out = data.get("output")
        if isinstance(out, dict):
            if isinstance(out.get("text"), str) and out["text"].strip():
                return str(out["text"])
            out_choices = out.get("choices")
            if isinstance(out_choices, list) and out_choices:
                m = (out_choices[0] or {}).get("message") or {}
                if isinstance(m.get("content"), str):
                    return str(m["content"])

        # 4. Chuẩn cổng RAG nội bộ ai.upbase.vn (trả về answer / reply / response / content / data.*)
        for key in ("answer", "reply", "response", "content", "result", "text", "output_text"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        inner_data = data.get("data")
        if isinstance(inner_data, dict):
            for key in ("answer", "reply", "response", "content", "result", "text"):
                val = inner_data.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

        return ""

    def _build_upbase_question_payload(
        self,
        *,
        user_message: str,
        prepared: dict[str, Any] | None = None,
        user_xml_prompt: str = "",
        is_off_topic: bool = False,
    ) -> str:
        """
        Đóng gói trường 'question' siêu gọn cho cổng CPU llama.cpp tại https://ai.upbase.vn/v1/chat/completions:
        - Tiết kiệm 70% prompt tokens để giảm thời gian prefill CPU từ ~24s xuống ~5-8s
        - Tránh tuyệt đối lỗi nginx 413 và vẫn khóa chặt dòng sản phẩm đang xem (Context Lock).
        """
        clean_msg = user_message.strip()
        if is_off_topic:
            return (
                "[Ngoài phạm vi mua sắm: đáp thân thiện, dí dỏm duyên dáng 1-2 câu dưới 35 từ như nhân viên thật (tối đa 1 emoji), "
                "nêu rõ em chỉ hỗ trợ yến sào, chè tổ yến và rong nho Khánh Hòa tại Siêu thị DT, referenced_codes=[]]\n"
                f"<tin_nhan_khach>\n{clean_msg}\n</tin_nhan_khach>"
            )

        if not prepared:
            return user_xml_prompt[:1800] if user_xml_prompt else f"<tin_nhan_khach>\n{clean_msg}\n</tin_nhan_khach>"

        parts: list[str] = [
            "[Phong cách: trả lời ngắn gọn 25-55 từ, tự nhiên thân thiện như nhân viên thật trên Messenger, chỉ nêu tên + giá + tình trạng hàng, không nhồi thành phần/cách dùng nếu khách chưa hỏi; nghiêm túc tuyệt đối khi hỏi bệnh lý/khiếu nại]"
        ]
        raw_xml = str(prepared.get("xml_input") or "")
        short_fmt = detect_short_format_reply(clean_msg)
        if short_fmt:
            parts.append(
                "[Khách đổi quy cách đóng gói trong cùng dòng đang xem: CHỈ giới thiệu đúng các sản phẩm nằm trong <san_pham> dưới đây, không nhắc lại quy cách cũ]"
            )
        else:
            # Chỉ giữ tối đa 2 dòng cuối của <lich_su> để nhớ mạch mà không tốn token prefill
            m_hist = re.search(r"<lich_su>\n(.*?)\n</lich_su>", raw_xml, flags=re.DOTALL)
            if m_hist:
                h_lines = [ln.strip() for ln in m_hist.group(1).splitlines() if ln.strip()][-2:]
                if h_lines:
                    parts.append("<lich_su>\n" + "\n".join(h_lines) + "\n</lich_su>")

        m_ctx = re.search(r"<ngu_canh_phien>.*?</ngu_canh_phien>", raw_xml, flags=re.DOTALL)
        if m_ctx:
            parts.append(m_ctx.group(0))

        norm_q = clean_msg.lower()
        need_detail = any(w in norm_q for w in ("thành phần", "thanh phan", "cách dùng", "cach dung", "ngâm", "ngam", "bảo quản", "bao quan"))
        prods = list(prepared.get("products_for_prompt") or [])[:4]
        if prods:
            p_lines: list[str] = []
            for p in prods:
                st = "còn hàng" if p.get("in_stock", True) else "tạm hết hàng"
                line = f"- [{p['product_code']}] {p['product_name']} ({p['unit']}): {int(p.get('price_vnd') or 0):,}đ, {st}".replace(",", ".")
                if need_detail:
                    extra = p.get("usage_guide") or p.get("ingredients") or ""
                    if extra:
                        line += f" | {extra}"
                p_lines.append(line)
            parts.append("<san_pham>\n" + "\n".join(p_lines) + "\n</san_pham>")

        pols = list(prepared.get("policies_for_prompt") or [])[:2]
        if pols:
            pol_lines = [f"- [{pl['policy_id']}] {pl['title']}: {pl['content']}" for pl in pols]
            parts.append("<chinh_sach>\n" + "\n".join(pol_lines) + "\n</chinh_sach>")

        promo_xml = str(prepared.get("promotions_xml") or "").strip()
        if promo_xml and any(
            w in norm_q for w in ("khuyến mãi", "khuyen mai", "ưu đãi", "uu dai", "giảm giá", "giam gia", "voucher", "mã", "sale", "bớt")
        ):
            parts.append(promo_xml)

        parts.append(f"<tin_nhan_khach>\n{clean_msg}\n</tin_nhan_khach>")
        joined = "\n".join(parts)
        if len(joined) > 2100:
            tail = f"<tin_nhan_khach>\n{clean_msg}\n</tin_nhan_khach>"
            joined = joined[: max(400, 2050 - len(tail))].rstrip() + "\n" + tail
        return joined

    async def _call_qwen_json(
        self,
        *,
        system_prompt: str,
        user_xml_prompt: str,
        user_message: str = "",
        is_off_topic: bool = False,
        prepared: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        endpoint = resolve_qwen_chat_completions_url(self.settings.QWEN_API_BASE_URL)
        if not endpoint:
            return None

        is_real_transport = isinstance(getattr(self._client, "_transport", None), httpx.AsyncHTTPTransport)
        if is_real_transport and self.is_circuit_open():
            return None

        headers: dict[str, str] = {"Content-Type": "application/json"}
        api_key = (self.settings.QWEN_API_KEY or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        model_name = (self.settings.QWEN_MODEL or "qwen2.5-7b-instruct").strip()
        low_ep = endpoint.lower()
        is_ollama_native = low_ep.endswith("/api/chat")
        is_upbase_gateway = "ai.upbase.vn" in low_ep

        if is_upbase_gateway:
            req_body: dict[str, Any] = {
                "question": self._build_upbase_question_payload(
                    user_message=user_message or user_xml_prompt,
                    prepared=prepared,
                    user_xml_prompt=user_xml_prompt,
                    is_off_topic=is_off_topic,
                )
            }
        elif is_ollama_native:
            req_body = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_xml_prompt},
                ],
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.2, "num_predict": 900},
            }
        else:
            req_body = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_xml_prompt},
                ],
                "temperature": 0.2,
                "max_tokens": 900,
                "stream": False,
            }
            if self._supports_json_response_format:
                req_body["response_format"] = {"type": "json_object"}
                # Tắt chế độ suy nghĩ dài trên Qwen3 (vLLM / SGLang) để phản hồi Messenger cực nhanh (< 800ms)
                req_body["chat_template_kwargs"] = {"enable_thinking": False}

        timeout_budget = float(self.settings.QWEN_TIMEOUT_SECONDS or 12.0)
        resp: httpx.Response | None = None
        try:
            resp = await asyncio.wait_for(
                self._client.post(endpoint, headers=headers, json=req_body),
                timeout=timeout_budget,
            )
            # Nếu vLLM / server nội bộ từ chối tham số phụ response_format / chat_template_kwargs (HTTP 400/422),
            # tự gỡ tham số phụ và gọi lại 1 lần sạch sẽ
            if (
                not is_ollama_native
                and not is_upbase_gateway
                and resp.status_code in (400, 422)
                and ("response_format" in req_body or "chat_template_kwargs" in req_body)
            ):
                self._supports_json_response_format = False
                req_body.pop("response_format", None)
                req_body.pop("chat_template_kwargs", None)
                resp = await asyncio.wait_for(
                    self._client.post(endpoint, headers=headers, json=req_body),
                    timeout=timeout_budget,
                )
            if is_real_transport and resp.status_code < 500:
                self.reset_circuit()
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            cooldown = float(self.settings.QWEN_CIRCUIT_BREAKER_SECONDS or 30.0)
            if is_real_transport and cooldown > 0:
                self._unhealthy_until = time.monotonic() + cooldown
            logger.warning("Qwen API không kết nối được (%s) -> bật circuit breaker %.0fs, chuyển sang Gemini", type(exc).__name__, cooldown)
            return None
        except Exception as exc:
            cooldown = float(self.settings.QWEN_CIRCUIT_BREAKER_SECONDS or 30.0)
            if is_real_transport and cooldown > 0:
                self._unhealthy_until = time.monotonic() + cooldown
            logger.warning(
                "Qwen API timeout/lỗi mạng: %s -> bật circuit breaker %.0fs, chuyển sang Gemini",
                type(exc).__name__,
                cooldown,
            )
            return None

        if resp is None or resp.status_code != 200:
            logger.warning(
                "Qwen API trả mã HTTP %s -> chuyển dự phòng sang Bộ não 3 (Gemini)",
                resp.status_code if resp is not None else "None",
            )
            return None

        try:
            data = resp.json()
            raw_content = self._extract_content_text(data if isinstance(data, dict) else {})
            cleaned_content = strip_qwen_thinking_blocks(raw_content)
            parsed = _extract_json_dict(cleaned_content)
            if parsed is None and cleaned_content:
                # Hỗ trợ trường hợp cổng RAG ai.upbase.vn trả câu chữ tiếng Việt thuần thay vì JSON
                clean_plain = re.sub(r"^Trợ\s+lý\s+riêng\s*[:\-–]\s*", "", cleaned_content, flags=re.IGNORECASE).strip()
                parsed = {
                    "intent": "consult",
                    "reply": clean_plain or cleaned_content,
                    "referenced_codes": [],
                    "referenced_policy_ids": [],
                    "draft_proposal": None,
                    "handoff_reason": None,
                }
            return parsed
        except Exception as exc:
            logger.warning("Qwen API lỗi bóc JSON (%s) -> chuyển dự phòng sang Bộ não 3 (Gemini)", exc)
            return None

    async def generate_chat_turn(
        self,
        *,
        session_id: str,
        user_message: str,
        catalog: CatalogStore,
        storage: Any,
        mvp_engine: Any,
        ctx: dict[str, Any],
        active_draft: dict[str, Any] | None,
        domain_kind: str = "in_domain",
    ) -> dict[str, Any] | None:
        """
        Gọi Bộ não 2 (Model Qwen công ty) xử lý câu ngoài lề / xã giao / hỏi đáp ngắn & trung bình,
        sau đó chạy đúng bộ hậu kiểm an toàn Python như Gemini. Trả về None nếu lỗi để tự leo thang lên Gemini.
        """
        if not self.is_available:
            return None

        promos_for_turn = (
            mvp_engine.sheets_store.load_promotions()
            if hasattr(mvp_engine, "sheets_store") and hasattr(mvp_engine.sheets_store, "load_promotions")
            else []
        )
        prepared = await prepare_llm_turn_context(
            session_id=session_id,
            user_message=user_message,
            catalog=catalog,
            storage=storage,
            ctx=ctx,
            active_draft=active_draft,
            domain_kind=domain_kind,
            promotions=promos_for_turn,
        )
        parsed = await self._call_qwen_json(
            system_prompt=prepared["system_prompt"],
            user_xml_prompt=prepared["xml_input"],
            user_message=user_message,
            is_off_topic=bool(prepared.get("is_off_topic")),
            prepared=prepared,
        )
        return await apply_validated_llm_output(
            parsed=parsed,
            prepared=prepared,
            session_id=session_id,
            user_message=user_message,
            catalog=catalog,
            mvp_engine=mvp_engine,
            ctx=ctx,
            active_draft=active_draft,
            integration_mode="qwen_company_api",
        )
