"""Kiểm thử offline: ngân sách chung, dự phòng, chẩn đoán và giới hạn đồng thời."""
import asyncio
import time
import unittest

import httpx
from app.config import Settings
from app.qwen_chat import DirectQwenChatClient


class ControlledTransport(httpx.AsyncHTTPTransport):
    def __init__(self, *, delay=0, retry=False, status=200):
        super().__init__()
        self.delay = delay
        self.retry = retry
        self.status = status
        self.calls = 0
        self.started = asyncio.Event()

    async def handle_async_request(self, request):
        self.calls += 1
        self.started.set()
        await asyncio.sleep(self.delay)
        if self.retry and self.calls == 1:
            return httpx.Response(422, json={})
        if self.status != 200:
            return httpx.Response(self.status, json={})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": '{"intent":"consult","reply":"Dạ em hỗ trợ ạ."}'
        }}]})


class QwenLatencyTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, transport, **kwargs):
        settings = Settings(
            _env_file=None,
            QWEN_ENABLED=True,
            QWEN_API_BASE_URL="http://qwen.test/v1",
            QWEN_API_KEY="",
            QWEN_TIMEOUT_SECONDS=12,
            QWEN_INTERACTIVE_TIMEOUT_SECONDS=0.08,
            QWEN_DIAGNOSTIC_TIMEOUT_SECONDS=0.5,
            QWEN_CIRCUIT_BREAKER_SECONDS=45,
            **kwargs,
        )
        http = httpx.AsyncClient(transport=transport)
        self.addAsyncCleanup(http.aclose)
        return DirectQwenChatClient(settings, http_client=http)

    async def ask(self, client, **kwargs):
        return await client._call_qwen_json(
            system_prompt="sys", user_xml_prompt="Chào", user_message="Chào", **kwargs
        )

    async def test_slow_api_fails_fast_and_skips_next_network_call(self):
        transport = ControlledTransport(delay=0.2)
        qwen = self.make_client(transport)
        start = time.monotonic()
        self.assertIsNone(await self.ask(qwen))
        self.assertLess(time.monotonic() - start, 0.19)
        self.assertTrue(qwen.is_circuit_open())
        self.assertIsNone(await self.ask(qwen))
        self.assertEqual(transport.calls, 1)

    async def test_diagnostic_can_measure_slow_api_without_resetting_circuit(self):
        transport = ControlledTransport(delay=0.17)
        qwen = self.make_client(transport)
        self.assertIsNone(await self.ask(qwen))
        before = qwen._unhealthy_until
        self.assertEqual((await self.ask(qwen, diagnostic=True))["intent"], "consult")
        self.assertEqual(qwen._unhealthy_until, before)
        self.assertIsNone(await self.ask(qwen))
        self.assertEqual(transport.calls, 2)

    async def test_compatibility_retry_shares_one_budget(self):
        class RetryTransport(ControlledTransport):
            def __init__(self):
                super().__init__(delay=0.1, retry=True)
                self.budgets = []

            async def handle_async_request(self, request):
                self.budgets.append(request.extensions["timeout"]["read"])
                return await super().handle_async_request(request)

        transport = RetryTransport()
        qwen = self.make_client(transport)
        qwen.settings.QWEN_INTERACTIVE_TIMEOUT_SECONDS = 3.0
        result = await self.ask(qwen)

        self.assertIsNotNone(result)
        self.assertEqual(result["intent"], "consult")
        self.assertEqual(transport.calls, 2)
        self.assertLess(transport.budgets[1], transport.budgets[0] - 0.05)
        self.assertFalse(qwen._network_busy)

    async def test_fast_qwen_still_returns_valid_answer(self):
        transport = ControlledTransport(delay=0.001)
        qwen = self.make_client(transport)
        self.assertEqual((await self.ask(qwen))["intent"], "consult")
        self.assertFalse(qwen.is_circuit_open())

    async def test_no_queue_while_real_transport_is_busy(self):
        transport = ControlledTransport(delay=0.04)
        qwen = self.make_client(transport)
        first = asyncio.create_task(self.ask(qwen))
        await transport.started.wait()
        self.assertIsNone(await self.ask(qwen))
        self.assertEqual((await first)["intent"], "consult")
        self.assertEqual(transport.calls, 1)
        self.assertFalse(qwen._network_busy)

    async def test_http_503_opens_breaker(self):
        transport = ControlledTransport(status=503)
        qwen = self.make_client(transport)
        self.assertIsNone(await self.ask(qwen))
        self.assertTrue(qwen.is_circuit_open())
        self.assertIsNone(await self.ask(qwen))
        self.assertEqual(transport.calls, 1)
