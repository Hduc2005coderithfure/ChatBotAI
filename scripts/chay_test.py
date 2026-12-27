r"""Chạy test song song, chia đều từng test ra nhiều phần.

    .venv\Scripts\python.exe scripts\chay_test.py            # toàn bộ, 6 phần
    .venv\Scripts\python.exe scripts\chay_test.py 4 tests/test_luong4_mon_kem_thong_tin.py
"""
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    parts = int(args.pop(0)) if args and args[0].isdigit() else 6
    start, runs = time.time(), []
    with tempfile.TemporaryDirectory() as tmp:
        for k in range(1, parts + 1):
            log = open(Path(tmp) / f"{k}.txt", "w+", encoding="utf-8", errors="replace")
            env = {**os.environ, "DT_PHAN": f"{k}/{parts}", "PYTHONIOENCODING": "utf-8"}
            cmd = [sys.executable, "-m", "pytest", "-q", "-rfE", "-p", "no:cacheprovider", *(args or ["tests"])]
            runs.append((subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT), log))
        passed = failed = 0
        bad_exit = False
        for k, (proc, log) in enumerate(runs, 1):
            code = proc.wait()
            log.seek(0)
            text = log.read()
            log.close()
            tail = text.strip().splitlines()[-1] if text.strip() else ""
            passed += sum(int(x) for x in re.findall(r"(\d+) passed", tail))
            failed += sum(int(x) for x in re.findall(r"(\d+) (?:failed|error)", tail))
            if code not in (0, 1, 5) or code == 1 and not re.search(r"failed|error", tail):
                bad_exit = True
                print(f"Phần {k} dừng bất thường (mã {code}):\n{text[-1500:]}")
            if code == 1:
                print("\n".join(x[:400] for x in text.splitlines() if re.match(r"(?:FAILED|ERROR|E  )", x)))
    print(f"Đạt {passed}, hỏng {failed}, {time.time() - start:.0f} giây ({parts} phần)")
    return 1 if failed or bad_exit else 0


if __name__ == "__main__":
    raise SystemExit(main())
