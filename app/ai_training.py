"""Đường dẫn bộ dữ liệu dạy AI (golden test cases, system prompt Facebook).

Ưu tiên bản chạy thật trong `data/ai_training/` (không commit, mỗi máy tự sửa),
nếu chưa có thì dùng bản gốc trong `seed/ai_training/` (có trên GitHub).
"""

from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RUNTIME_AI_TRAINING_DIR = BASE_DIR / "data" / "ai_training"
SEED_AI_TRAINING_DIR = BASE_DIR / "seed" / "ai_training"


def resolve_ai_training_file(name: str) -> Path:
    """Trả về `data/ai_training/<name>` nếu tồn tại, ngược lại `seed/ai_training/<name>`."""
    runtime_path = RUNTIME_AI_TRAINING_DIR / name
    if runtime_path.exists():
        return runtime_path
    return SEED_AI_TRAINING_DIR / name
