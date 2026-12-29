import time
from collections import deque
from threading import Lock


class SlidingWindowRateLimiter:
    """Bộ giới hạn tần suất theo cửa sổ trượt cho từng khóa (session_id / IP)."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = {}
        self._lock = Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        """Trả về (được_phép, số_giây_cần_chờ_nếu_bị_chặn)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0

    def is_blocked(self, key: str) -> tuple[bool, int]:
        """Kiểm tra khóa đã chạm ngưỡng giới hạn hay chưa mà không ghi thêm lượt mới."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.get(key)
            if not q:
                return False, 0
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - q[0])) + 1)
                return True, retry_after
            return False, 0

    def record_hit(self, key: str) -> tuple[bool, int]:
        """Ghi nhận một lần vi phạm/thất bại và trả về (đã_bị_khóa, số_giây_cần_chờ)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            q.append(now)
            if len(q) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - q[0])) + 1)
                return True, retry_after
            return False, 0

    def reset(self, key: str) -> None:
        """Xóa lịch sử giới hạn cho khóa (ví dụ sau khi đăng nhập thành công)."""
        with self._lock:
            self._buckets.pop(key, None)
