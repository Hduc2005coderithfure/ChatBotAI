"""Gộp các tin khách nhắn liên tục trên Messenger thành một lượt.

Khách thường gửi 3-4 dòng liền. Mỗi khách có một hàng chờ riêng:
- chờ khách ngừng nhắn `quiet` giây (tối đa `max_wait` giây kể từ tin đầu) rồi xử lý một lần;
- tin đến lúc bot đang trả lời nằm lại hàng chờ cho lượt sau, không bỏ;
- bấm nút (Xác nhận, câu hỏi nhanh) thì xử lý ngay, sau các tin đã nhắn trước đó.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.catalog_lookup import normalize_vn
from app.scope_gate import judge_scope

logger = logging.getLogger(__name__)

MAX_TURN_CHARS = 550
# Dòng mở đầu một lần đổi ý: phải làm xong phần trước rồi mới sửa trên giỏ đó
_CHANGE_RE = re.compile(
    r"^(?:(?:a|ah|u|uh|ma|e|em|shop|oi|y|khoan|quen|con|voi) )*"
    r"(?:thoi\b(?! (?:chot|duoc|ok|vay))|khoan\b|doi (?:sang|thanh|qua|lai|cai|loai|y|mon|hop|loc|hu)|bo (?!sung)|bot \d|xoa|huy|khong lay|ko lay|k lay|them \d|them (?:mot|hai|ba|cho)|lay them|cho them|nham)"
)
_ORDER_RE = re.compile(r"\b(?:lay|dat|mua|chot|cho (?:anh|chi|em|minh|a|c|toi|co|chu|bac)|\d+ ?(?:hop|hu|loc|khay|tui|goi|chen))\b")


# Không phải đang đặt món mới: khách bỏ mua, hoặc nói về đơn đã đặt trước đó
_CANCELLED_RE = re.compile(
    r"\b(?:khong|ko|k|khoi) (?:mua|lay|dat)\b|\bhuy\b|\b(?:hom (?:qua|truoc|kia)|tuan truoc|da dat|dat roi|moi nhan|nhan duoc|da nhan)\b"
)
# Câu hỏi giao hàng, thanh toán, đổi trả đứng riêng một dòng: hỏi thêm một việc khác với món đang nói
_SERVICE_ASK_RE = re.compile(
    r"^(?=.*\b(?:giao|ship|phi|thanh toan|chuyen khoan|cod|doi tra|kiem hang|hoa don)\b)"
    r"(?=.*\b(?:khong|ko|k|may|bao nhieu|bao lau|nhieu|sao|the nao|khi nao|chua)\b)"
)
_PRICE_ASK_RE = re.compile(r"\b(?:gia|bao nhieu|nhieu tien|bao tien)\b")
_NAME_LINE_RE = re.compile(r"^(?:(?:anh|chị|em|mình|người nhận)\s+)?tên\s*(?:là|:)?\s*[^\W\d_]", re.IGNORECASE)
_BARE_PLACE_RE = re.compile(r"^[A-ZĐÀ-Ỹ][^\W\d_]*(?:\s+[A-ZĐÀ-Ỹ][^\W\d_]*){1,3}$")


def _label_bare_address(lines: list[str]) -> list[str]:
    """"tên Nam" / "0900..." / "Nih Thân": đã có dòng tên riêng thì dòng chữ trơn là nơi nhận, không phải tên."""
    if not any(_NAME_LINE_RE.match(x) for x in lines) or not any(re.search(r"0\d{8,}", x.replace(" ", "")) for x in lines):
        return lines
    return [f"địa chỉ {x}" if _BARE_PLACE_RE.match(x) else x for x in lines]


def plan_turns(lines: list[str]) -> list[tuple[str, bool]]:
    """Từ các dòng khách nhắn liền, trả ra các lượt cần xử lý (thường chỉ một).

    Mỗi lượt kèm cờ: True nếu lượt sau là khách đổi ý trên chính lượt này (không cần gửi câu trả lời giữa chừng).
    """
    kept: list[str] = []
    for line in lines:
        line = line.strip()
        if line and (not kept or normalize_vn(line) != normalize_vn(kept[-1])):
            kept.append(line)
    if len(kept) > 1:
        # Dòng ngoài lề xen giữa các dòng mua hàng: bỏ riêng dòng đó, không để nó làm hỏng cả tin
        inside = [line for line in kept if judge_scope(line, waiting_for_info=True) == "pass"]
        kept = _label_bare_address(inside or kept[-1:])
    turns: list[list[str]] = []
    changed: list[bool] = []
    for line in kept:
        norm = normalize_vn(line)
        so_far = normalize_vn(" ".join(turns[-1])) if turns else ""
        ordering = bool(_ORDER_RE.search(so_far)) and not _CANCELLED_RE.search(so_far)
        # "à thôi" rồi mới "đổi sang không đường": cùng một lần đổi ý
        bare_change = bool(turns) and len(turns[-1][-1].split()) <= 3 and bool(_CHANGE_RE.match(normalize_vn(turns[-1][-1])))
        starts_change = ordering and not bare_change and bool(_CHANGE_RE.match(norm))
        asks_more = bool(_SERVICE_ASK_RE.match(norm)) and (ordering or bool(_PRICE_ASK_RE.search(so_far)))
        too_long = bool(turns) and len("\n".join(turns[-1])) + len(line) > MAX_TURN_CHARS
        if not turns or too_long or starts_change or asks_more:
            if turns:
                changed.append(starts_change)
            turns.append([line])
        else:
            turns[-1].append(line)
    changed.append(False)
    return [("\n".join(t), c) for t, c in zip(turns, changed)]


def merge_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gộp các sự kiện chữ đứng liền nhau của cùng một khách; ảnh và nút giữ nguyên thứ tự."""
    out: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []

    def flush() -> None:
        turns = plan_turns([str(e.get("text") or "") for e in run])
        for idx, (text, changed) in enumerate(turns):
            # Lượt cuối mang mid của tin cuối, các lượt trước mang mid của tin đầu để không trùng khóa
            source = run[-1] if idx == len(turns) - 1 else run[min(idx, len(run) - 1)]
            out.append({**source, "text": text, "followed_by_change": changed})
        run.clear()

    for ev in events:
        if ev.get("kind") == "text" and not ev.get("image_urls"):
            if run and run[-1].get("psid") != ev.get("psid"):
                flush()
            run.append(ev)
        else:
            flush()
            out.append(ev)
    flush()
    return out


def _groups(events: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Các lượt đổi ý nối nhau đi chung một nhóm để chỉ gửi kết quả cuối."""
    groups: list[list[dict[str, Any]]] = []
    for ev in events:
        if groups and groups[-1][-1].get("followed_by_change"):
            groups[-1].append(ev)
        else:
            groups.append([ev])
    return groups


class MessageBuffer:
    def __init__(self, quiet: float, max_wait: float) -> None:
        self.quiet = max(0.0, quiet)
        self.max_wait = max(self.quiet, max_wait)
        self._waiting: dict[str, list[dict[str, Any]]] = {}
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._seen_mids: dict[str, float] = {}

    def add(
        self,
        psid: str,
        event: dict[str, Any],
        handle: Callable[[list[dict[str, Any]]], Awaitable[Any]],
    ) -> bool:
        """Đưa một tin vào hàng chờ. Trả False nếu Meta gửi lặp lại đúng tin đó."""
        now = time.monotonic()
        mid = event.get("mid")
        if mid:
            for old, at in list(self._seen_mids.items()):
                if now - at > 600:
                    self._seen_mids.pop(old, None)
            if mid in self._seen_mids:
                return False
            self._seen_mids[mid] = now
        self._waiting.setdefault(psid, []).append({**event, "_at": now})
        self._wake.setdefault(psid, asyncio.Event()).set()
        worker = self._workers.get(psid)
        if worker is None or worker.done():
            self._workers[psid] = asyncio.create_task(self._run(psid, handle))
        return True

    async def drain(self) -> None:
        """Chờ xử lý xong mọi tin đang có (dùng khi tắt server và khi kiểm thử)."""
        while self._workers:
            await asyncio.gather(*list(self._workers.values()), return_exceptions=True)

    async def _wait_until_quiet(self, psid: str) -> None:
        wake = self._wake[psid]
        while True:
            wake.clear()
            queue = self._waiting[psid]
            if any(ev.get("kind") == "payload" for ev in queue):
                return
            now = time.monotonic()
            due = min(queue[-1]["_at"] + self.quiet, queue[0]["_at"] + self.max_wait)
            if now >= due:
                return
            try:
                await asyncio.wait_for(wake.wait(), timeout=due - now)
            except asyncio.TimeoutError:
                return

    async def _run(self, psid: str, handle: Callable[[list[dict[str, Any]]], Awaitable[Any]]) -> None:
        try:
            while self._waiting.get(psid):
                await self._wait_until_quiet(psid)
                batch, self._waiting[psid] = self._waiting[psid], []
                for group in _groups(merge_events(batch)):
                    try:
                        await handle(group)
                    except Exception:  # một tin lỗi không được làm mất các tin sau
                        logger.exception("Lỗi khi xử lý tin Messenger")
        finally:
            self._waiting.pop(psid, None)
            self._wake.pop(psid, None)
            self._workers.pop(psid, None)
