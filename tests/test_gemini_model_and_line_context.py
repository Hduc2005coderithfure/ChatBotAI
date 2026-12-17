"""Kiểm thử: model Gemini đã ngừng (404) được bỏ qua, và AI nhận đủ quy cách khi khách gọi tên một dòng sản phẩm."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.gemini_chat import DirectGeminiChatClient, find_named_product_lines, prepare_llm_turn_context
from app.sheets_store import LocalCsvSheetsStore
from app.system_check import _check_gemini_model

BASE_DIR = Path(__file__).resolve().parent.parent
FAKE_GEMINI_KEY = "AIzaSyLineContextSecretValue_DoNotLeak1"


class _NoHistoryStorage:
    async def get_session_history(self, session_id: str) -> list:
        return []


def _catalog(tmp_path: Path):
    return LocalCsvSheetsStore(seed_dir=BASE_DIR / "seed", runtime_dir=tmp_path / "sheets").load_catalog()


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Sữa yến cho bé", ["sua_yen"]),
        ("sua yen gia bao nhieu", ["sua_yen"]),
        ("Yến chưng đường phèn còn hàng không", ["yen_duong_phen"]),
        ("Chè tổ yến có mấy loại", ["che_to_yen"]),
        ("So sánh sữa yến và chè yến", ["sua_yen", "che_to_yen"]),
        ("Yến chưng cho bé loại nào ngon", ["yen_tre_em"]),
        ("Shop có nhận chuyển khoản không", []),
        ("Phí vận chuyển bao nhiêu", []),
    ],
)
def test_find_named_product_lines_uses_word_boundaries(message: str, expected: list[str]):
    assert find_named_product_lines(message) == expected


@pytest.mark.asyncio
async def test_llm_prompt_gets_every_format_of_named_line(tmp_path: Path):
    prepared = await prepare_llm_turn_context(
        session_id="s1",
        user_message="Sữa yến cho bé",
        catalog=_catalog(tmp_path),
        storage=_NoHistoryStorage(),
        ctx={},
        active_draft=None,
    )
    codes = [p["product_code"] for p in prepared["products_for_prompt"]]
    # Đủ 2 quy cách sữa yến trẻ em, đứng đầu để cả Qwen (chỉ đọc 4 mã đầu) cũng thấy
    assert codes == ["DT-STK70", "DT-STK70C4"]
    assert "DT-STK70C4" in prepared["xml_input"]


@pytest.mark.asyncio
async def test_active_product_is_kept_after_line_products(tmp_path: Path):
    prepared = await prepare_llm_turn_context(
        session_id="s1",
        user_message="Sữa yến cho bé",
        catalog=_catalog(tmp_path),
        storage=_NoHistoryStorage(),
        ctx={"active_product_codes": ["DT-YK70"]},
        active_draft=None,
    )
    codes = [p["product_code"] for p in prepared["products_for_prompt"]]
    assert codes[:2] == ["DT-STK70", "DT-STK70C4"]
    assert "DT-YK70" in codes


@pytest.mark.asyncio
async def test_retired_gemini_model_is_skipped_on_next_calls():
    calls: list[str] = []
    healthy = {"gemini-flash-lite-latest": True}

    def handler(request: httpx.Request) -> httpx.Response:
        model = request.url.path.split("/models/")[1].split(":")[0]
        calls.append(model)
        if model == "gemini-2.5-flash":
            return httpx.Response(404, json={"error": {"message": "no longer available to new users"}})
        if model == "gemini-flash-lite-latest" and healthy[model]:
            text = '{"intent":"consult","reply":"Dạ em chào anh/chị ạ"}'
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})
        return httpx.Response(503, json={"error": {"message": "high demand"}})

    settings = Settings(GEMINI_API_KEY=FAKE_GEMINI_KEY, GEMINI_CHAT_MODEL="gemini-2.5-flash")
    client = DirectGeminiChatClient(settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    first = await client._call_gemini_json(system_prompt="sys", user_xml_prompt="<tin_nhan_khach>Xin chào</tin_nhan_khach>")
    assert first and first["reply"]
    assert calls.count("gemini-2.5-flash") == 1

    # Lần sau model đang chạy bị quá tải: bot thử các model dự phòng nhưng không gọi lại model đã 404
    healthy["gemini-flash-lite-latest"] = False
    await client._call_gemini_json(system_prompt="sys", user_xml_prompt="<tin_nhan_khach>Xin chào</tin_nhan_khach>")
    assert calls.count("gemini-2.5-flash") == 1
    await client.close()


@pytest.mark.asyncio
async def test_status_check_reports_retired_gemini_model():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith(":generateContent")
        return httpx.Response(404, json={"error": {"message": "no longer available to new users"}})

    settings = Settings(GEMINI_API_KEY=FAKE_GEMINI_KEY)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        item = await _check_gemini_model(
            settings,
            http,
            True,
            item_id="gemini_chat",
            name="Bộ não 3: Gemini",
            model="gemini-2.5-flash",
            purpose_when_off="",
            env_name="GEMINI_CHAT_MODEL",
        )
    assert item["status"] == "error"
    assert "GEMINI_CHAT_MODEL" in item["fix"]
    assert FAKE_GEMINI_KEY not in str(item)


def test_policy_hit_count_does_not_rewrite_seed(tmp_path: Path):
    import shutil

    seed_dir = tmp_path / "seed"
    shutil.copytree(BASE_DIR / "seed", seed_dir)
    runtime_dir = tmp_path / "data" / "sheets"  # đúng bố cục thật -> store coi là runtime chính
    store = LocalCsvSheetsStore(seed_dir=seed_dir, runtime_dir=runtime_dir)
    store.load_catalog()
    seed_before = (seed_dir / "Policies_FAQ.csv").read_bytes()
    first_pid = store.list_policies_raw()[0]["policy_id"]

    store.increment_policy_hits([first_pid])

    # Thống kê lượt hỏi chỉ ghi vào runtime, seed/ (file commit lên Git) giữ nguyên
    assert (seed_dir / "Policies_FAQ.csv").read_bytes() == seed_before
    hits = {r["policy_id"]: r["hit_count"] for r in store.list_policies_raw()}
    assert hits[first_pid] != ""
