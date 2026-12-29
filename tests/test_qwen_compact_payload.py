"""Offline: prompt ngắn nhưng giữ dữ liệu, không gọi dồn khi Upbase trả 429."""
import json
import unittest

import httpx

from app.config import Settings
from app.qwen_chat import DirectQwenChatClient


class CaptureTransport(httpx.AsyncHTTPTransport):
    def __init__(self, status=200, headers=None):
        super().__init__()
        self.status = status
        self.headers = headers
        self.bodies = []

    async def handle_async_request(self, request):
        self.bodies.append(json.loads(request.content))
        return httpx.Response(
            self.status, headers=self.headers,
            json={"choices": [{"message": {"content": '{"intent":"consult","reply":"Dạ em hỗ trợ ạ."}'}}]},
        )


class QwenCompactTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, transport, url="https://ai.upbase.vn/v1/chat/completions"):
        cfg = Settings(_env_file=None, QWEN_ENABLED=True, QWEN_API_BASE_URL=url,
                       QWEN_API_KEY="", QWEN_TIMEOUT_SECONDS=12,
                       QWEN_INTERACTIVE_TIMEOUT_SECONDS=3, QWEN_DIAGNOSTIC_TIMEOUT_SECONDS=30,
                       QWEN_CIRCUIT_BREAKER_SECONDS=45)
        client = httpx.AsyncClient(transport=transport)
        self.addAsyncCleanup(client.aclose)
        return DirectQwenChatClient(cfg, http_client=client)

    def prepared(self):
        return {
            "xml_input": "<ngu_canh_phien>\n{\"active_product_line\":\"yen\"}\n</ngu_canh_phien>\n"
                         "<ngan_sach>\nTối đa 300.000đ\n</ngan_sach>\n"
                         "<lich_su>\nKhách: " + "a" * 600 + "\n</lich_su>",
            "products_for_prompt": [{
                "product_code": "DT-YDP70", "product_name": "Yến đường phèn",
                "price_vnd": 45000, "unit": "Hũ 70ml", "in_stock": True,
                "ingredients": "Tổ yến 25%", "usage_guide": "Lắc nhẹ",
                "storage_guide": "Bảo quản nơi khô ráo",
            }],
            "policies_for_prompt": [],
            "promotions_xml": "<khuyen_mai>\nƯu đãi mẫu\n</khuyen_mai>",
        }

    async def ask(self, qwen, message, prepared=None, **kwargs):
        return await qwen._call_qwen_json(system_prompt="sys", user_message=message,
                                          user_xml_prompt=message, prepared=prepared, **kwargs)

    async def test_price_only_excludes_detail_and_keeps_context_budget(self):
        t = CaptureTransport()
        q = self.make_client(t)
        await self.ask(q, "Giá bao nhiêu?", self.prepared())
        payload = t.bodies[0]
        self.assertEqual(set(payload), {"question"})
        prompt = payload["question"]
        for item in ("DT-YDP70", "45.000đ", "Hũ 70ml", "<ngu_canh_phien>", "300.000đ"):
            self.assertIn(item, prompt)
        for item in ("Tổ yến 25%", "Lắc nhẹ", "Bảo quản nơi khô ráo", "<lich_su>", "<khuyen_mai>"):
            self.assertNotIn(item, prompt)
        self.assertLess(len(prompt), 650)

    async def test_requested_details_are_not_replaced_by_unrelated_fields(self):
        t = CaptureTransport()
        q = self.make_client(t)
        await self.ask(q, "ham luong to yen va bao quan the nao?", self.prepared())
        prompt = t.bodies[0]["question"]
        self.assertIn("Tổ yến 25%", prompt)
        self.assertIn("Bảo quản nơi khô ráo", prompt)
        self.assertNotIn("Lắc nhẹ", prompt)

    async def test_oversize_policy_not_truncated_or_sent(self):
        t = CaptureTransport()
        q = self.make_client(t)
        p = self.prepared()
        p["policies_for_prompt"] = [{"policy_id": "P", "title": "Đổi trả", "content": "x" * 2500}]
        self.assertIsNone(await self.ask(q, "Chính sách đổi trả?", p))
        self.assertEqual(t.bodies, [])

    async def test_offtopic_has_no_catalog_context(self):
        t = CaptureTransport()
        q = self.make_client(t)
        await self.ask(q, "Chào bạn", self.prepared(), is_off_topic=True)
        prompt = t.bodies[0]["question"]
        self.assertIn("<tin_nhan_khach>\nChào bạn\n</tin_nhan_khach>", prompt)
        self.assertNotIn("DT-YDP70", prompt)
        self.assertLess(len(prompt), 200)

    async def test_429_retry_after_blocks_chat_and_diagnostic(self):
        t = CaptureTransport(429, {"Retry-After": "120"})
        q = self.make_client(t)
        self.assertIsNone(await self.ask(q, "Chào bạn", diagnostic=True))
        self.assertGreaterEqual(q.circuit_seconds_remaining(), 119)
        self.assertIsNone(await self.ask(q, "Chào bạn"))
        self.assertIsNone(await self.ask(q, "Chào bạn", diagnostic=True))
        self.assertEqual(len(t.bodies), 1)

    async def test_openai_compatible_short_output_only_for_offtopic(self):
        t = CaptureTransport()
        q = self.make_client(t, "http://qwen.test/v1")
        await self.ask(q, "Chào bạn", is_off_topic=True)
        await self.ask(q, "Tư vấn sản phẩm")
        self.assertEqual(t.bodies[0]["max_tokens"], 256)
        self.assertEqual(t.bodies[1]["max_tokens"], 900)
