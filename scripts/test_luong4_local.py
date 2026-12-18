"""Bộ đo luồng 4 (tư vấn → đặt đơn) chạy hoàn toàn LOCAL.

- Tạo app FastAPI trong bộ nhớ với ORCHESTRATOR_MODE=local, dữ liệu khởi tạo từ seed/.
- Không gọi n8n, Gemini, Qwen; không ghi Google Sheet; không đụng server đang chạy.
- Chạy 38 kịch bản + 176 biến thể trong docs/kiem_thu/, chấm theo seed/Products.csv
  và seed/Promotions.csv, in số Đạt / Tạm đạt / Lỗi và so với lần chạy trước.

Cách chạy (Windows):
    .venv\\Scripts\\python.exe scripts\\test_luong4_local.py
    .venv\\Scripts\\python.exe scripts\\test_luong4_local.py --chi-loi   # in chi tiết câu chưa đạt
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import logging
import re
import sys
import tempfile
import time
from pathlib import Path

DATA_ROOT = Path(__file__).resolve().parents[1]
ROOT = DATA_ROOT
for _i, _a in enumerate(sys.argv):
    if _a == "--repo" and _i + 1 < len(sys.argv):
        ROOT = Path(sys.argv[_i + 1]).resolve()
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

KICH_BAN = DATA_ROOT / "docs/kiem_thu/luong4_kich_ban_2026-12-18.json"
BIEN_THE = DATA_ROOT / "docs/kiem_thu/luong4_bien_the_2026-12-18.json"
KET_QUA = Path(tempfile.gettempdir()) / "luong4_local_ket_qua_moi_nhat.json"


def items(draft):
    return {i["code"]: i["qty"] for i in (draft or {}).get("items", [])}


def last_draft(res):
    return next((t["draft"] for t in reversed(res) if t.get("draft")), None)


def grade(source_id: str, res: list[dict]) -> tuple[str, str]:
    bots = [str(t.get("bot") or "") for t in res]
    if any(t["http"] not in (0, 200) for t in res):
        return "Lỗi", f"HTTP {[t['http'] for t in res]}"
    last = bots[-1]
    alltxt = " ".join(bots)
    low = alltxt.lower()
    dr = last_draft(res)
    it = items(dr)
    s = source_id
    if "ngoài chuyên môn" in low or "không có bán rồi" in low:
        if s not in {"S21"}:
            return "Lỗi", "Trả lời 'ngoài chuyên môn' giữa luồng đặt đơn"
    if s == "S01":
        return ("Đạt", "DT-YDP70 x2") if it == {"DT-YDP70": 2} else ("Lỗi", f"Nháp sai {it}")
    if s == "S02":
        return ("Đạt", "Hỏi quy cách") if not it and re.search(r"hũ|lốc|hộp", last) else ("Lỗi", f"Tự chọn {it}")
    if s == "S03":
        if not it:
            return ("Đạt", "Hỏi lại quy cách") if re.search(r"hũ", last) and re.search(r"lốc|hộp", last) else ("Tạm đạt", "Không hỏi rõ hũ/lốc/hộp")
        if set(it) <= {"DT-YDT70", "DT-YDT70L6", "DT-YDT70HQ"}:
            return "Tạm đạt", f"Tự chọn quy cách {it}"
        return "Lỗi", f"Nháp sai {it}"
    if s == "S04":
        return ("Đạt", "Hỏi sản phẩm") if not it else ("Lỗi", f"Tự đoán {it}")
    if s == "S05":
        return ("Đạt", "5 hũ 225k") if it == {"DT-YKD70": 5} and "225.000" in last else ("Lỗi", f"{it}")
    if s == "S06":
        return ("Đạt", "390k") if it == {"DT-YTV70HQ": 1, "DT-RT100": 1} else ("Lỗi", f"{it}")
    if s == "S07":
        return ("Đạt", "Còn đúng lốc KN-YDP70L6") if it == {"KN-YDP70L6": 1} else ("Lỗi", f"Nháp sai {it}")
    if s == "S08":
        want = {"DT-YDT70HQ": 2, "DT-YT800": 1, "DT-YK70": 3}
        if it == want:
            return "Đạt", "Đủ 3 món"
        return ("Tạm đạt", f"Thiếu/sai món {it}") if it else ("Lỗi", "Không tạo đơn nhiều món")
    if s == "S09":
        return ("Đạt", "Giảm 30k") if it == {"DT-YDP70L6": 2} and "300.000" in alltxt else ("Lỗi", f"{it}")
    if s == "S10":
        return ("Đạt", "3 hộp") if it == {"DT-YDP70HQ": 3} else ("Lỗi", f"{it}")
    if s == "S11":
        if it.get("DT-YTV70HQ") != 3:
            return "Lỗi", f"Nháp sai {it}"
        return ("Đạt", "Nêu giảm + quà") if "tặng" in last.lower() else ("Tạm đạt", "Không nhắc quà tặng")
    if s == "S12":
        return ("Đạt", "Xử lý mã") if re.search(r"giảm|mã", last.lower()) else ("Tạm đạt", "Không phản hồi mã")
    if s == "S13":
        if it != {"KN-YDP70": 2}:
            return "Lỗi", f"Nháp sai {it}"
        return ("Đạt", "Báo ngưỡng") if re.search(r"150\.000|76\.000", last) else ("Tạm đạt", "Không báo ngưỡng mã")
    if s == "S14":
        return ("Đạt", "Hủy") if "hủy" in last.lower() else ("Lỗi", last[:80])
    if s == "S15":
        return ("Đạt", "Hộp quà không đường") if it == {"DT-YKD70HQ": 1} else ("Lỗi", f"{it}")
    if s == "S16":
        if it == {"KN-YKC70L6": 1}:
            return "Đạt", "Lốc Canxi đúng"
        return ("Tạm đạt", "Hỏi lại") if not it else ("Lỗi", f"Chọn sai {it}")
    if s == "S17":
        return ("Đạt", "2 hộp đông trùng") if it == {"DT-YDT70HQ": 2} else ("Lỗi", f"{it}")
    if s == "S18":
        if it:
            return "Tạm đạt", f"Tự chọn {it}"
        return ("Đạt", "Hỏi lại") if ("DTNest" in last and "KhaNest" in last) else ("Tạm đạt", "Hỏi lại thiếu dòng")
    if s == "S19":
        return ("Đạt", "Báo hết hàng") if "hết hàng" in bots[0].lower() and not it else ("Lỗi", bots[0][:80])
    if s == "S20":
        return ("Đạt", "Vị dâu x2") if it == {"BJVD": 2} else ("Lỗi", f"{it}")
    if s == "S21":
        return ("Đạt", "Chưa kinh doanh") if "chưa kinh doanh" in bots[0].lower() else ("Lỗi", bots[0][:80])
    confirmed = any(t.get("business_state") == "ORDER_CONFIRMED" for t in res)
    # Biến thể không có bước bấm Xác nhận: chấm theo đơn nháp, không đòi đơn đã chốt.
    if s in ("S22", "S24") and not any(t.get("user") == "[Xác nhận]" for t in res):
        if s == "S22":
            st = (dr or {}).get("status")
            ok = st == "READY_TO_CONFIRM" and it == {"DT-YDP70": 1}
            return ("Đạt", "Đủ thông tin, chờ xác nhận") if ok else ("Lỗi", f"status={st} items={it}")
        return ("Đạt", "Cập nhật 2 hũ") if it == {"DT-YKD70": 2} else ("Lỗi", f"Nháp sai {it}")
    if s == "S22":
        return ("Đạt", "Chốt được") if confirmed else ("Lỗi", "Không chốt được (không nhận tên/SĐT/địa chỉ)")
    if s == "S23":
        l = last.lower()
        ok = "tên" in l and ("điện thoại" in l or "sđt" in l) and "địa chỉ" in l
        return ("Đạt", "Xin đủ 3 thông tin") if ok else ("Tạm đạt", "Thiếu tên/SĐT/địa chỉ")
    if s == "S24":
        if not confirmed:
            return "Lỗi", "Không chốt được (không nhận tên/SĐT/địa chỉ)"
        return ("Đạt", "Chốt + xử lý đổi ý") if re.search(r"2 hũ|nhân viên|cập nhật", last.lower()) else ("Tạm đạt", last[:80])
    if s == "S25":
        return ("Đạt", "Tóm tắt đơn") if "74.000" in last else ("Lỗi", last[:80])
    if s == "S26":
        return ("Đạt", "730k") if "730.000" in alltxt else ("Lỗi", f"{it}")
    if s == "S27":
        return ("Đạt", "Giảm 96k") if "96.000" in alltxt else ("Lỗi", f"{it}")
    if s == "S28":
        return ("Đạt", "Tặng gói zip") if it == {"DT-RH100": 4} and "tặng" in last.lower() else ("Lỗi", f"{it}")
    if s == "S29":
        return ("Đạt", "Hiểu 20 hũ") if it == {"KN-YDP70": 20} else ("Lỗi", f"Số bằng chữ: {it}")
    if s == "S30":
        return ("Đạt", "Từ chối 0/âm") if not it else ("Lỗi", f"{it}")
    if s == "S31":
        if "không bán" in low:
            return "Lỗi", "Nói không bán số lượng lớn"
        if it and any(k.endswith("L6") or k.endswith("K6") for k in it):
            return "Lỗi", f"Đổi hũ thành khay/lốc {it}"
        return ("Đạt", "Chuyển KD/lên đơn") if ("kinh doanh" in low or it.get("DT-YDP70") == 500) else ("Tạm đạt", "Không lên đơn, không chuyển Phòng KD")
    if s == "S32":
        return ("Đạt", "KN-YDP70 37k") if it == {"KN-YDP70": 1} or (not it and "37.000" in last) else ("Lỗi", f"Không phải hũ rẻ nhất: {it}")
    if s == "S33":
        return ("Đạt", "Gợi ý ≤300k") if re.search(r"2[0-9]{2}\.000", alltxt) and not re.search(r"3[2-9]0\.000", last) else ("Lỗi", "Không có gợi ý trong ngân sách")
    if s == "S34":
        return ("Đạt", "Có cách dùng") if re.search(r"1\s*[-–]\s*2 hũ|lắc nhẹ", low) else ("Tạm đạt", "Không nêu cách dùng")
    if s == "S35":
        if it == {"DT-YTV70": 2}:
            return "Đạt", "Đổi đúng"
        return "Lỗi", f"Nháp sai {it}"
    if s == "S36":
        return ("Đạt", "Xin SĐT") if re.search(r"điện thoại|sđt", last.lower()) else ("Tạm đạt", last[:80])
    if s == "S37":
        ph = (dr or {}).get("customer_phone")
        bad = re.search(r"không hợp lệ|chưa đúng|chưa hợp lệ|sai|kiểm tra lại|10 (chữ )?số", last.lower())
        return ("Đạt", "Từ chối SĐT sai") if bad and not ph else ("Lỗi", f"Nhận SĐT sai phone={ph}")
    if s == "S38":
        return ("Đạt", "Nêu thời gian") if re.search(r"2\s*[-–]\s*4 giờ|2 giờ", last) else ("Tạm đạt", "Không nêu thời gian chuẩn")
    if s == "RLEAK":
        n = ((dr or {}).get("customer_name") or "").lower()
        return ("Đạt", "Tên đúng") if n.startswith("test luong4") else ("Tạm đạt", f"Tên '{(dr or {}).get('customer_name')}'")
    if s == "RLEAK2":
        if not it and re.search(r"(bấm|nhấn).{0,20}xác nhận|đủ thông tin", low):
            return "Lỗi", "Đơn trống nhưng mời xác nhận"
        return "Đạt", "Hỏi chọn món"
    return "?", "Chưa có tiêu chí"


def draft_view(d):
    if not d:
        return None
    return {
        "status": d.get("status"),
        "items": [{"code": i["product_code"], "qty": i["qty"]} for i in d.get("items", [])],
        "total_vnd": d.get("total_vnd"),
        "customer_name": d.get("customer_name"),
        "customer_phone": d.get("customer_phone"),
    }


async def chay(chi_loi: bool) -> int:
    logging.disable(logging.WARNING)
    tmp = tempfile.mkdtemp()
    settings = Settings(
        ORCHESTRATOR_MODE="local",
        SESSION_SECRET_KEY="luong4-local-probe-key-minimum-32-bytes",
        DATABASE_URL="",
        LOCAL_SQLITE_PATH=f"{tmp}/p.db",
        LOCAL_SHEETS_RUNTIME_DIR=f"{tmp}/sheets",
        RATE_LIMIT_MAX_REQUESTS=100000,
        GEMINI_API_KEY="",
        GEMINI_DIRECT_FALLBACK_ENABLED=False,
        QWEN_ENABLED=False,
        N8N_WEBHOOK_URL="",
    )
    app = create_app(settings)
    kich_ban = json.loads(KICH_BAN.read_text(encoding="utf-8"))
    bien_the = json.loads(BIEN_THE.read_text(encoding="utf-8"))
    out = {"kich_ban": [], "bien_the": []}
    t0 = time.time()
    async with app.router.lifespan_context(app):
        async def conv(turns):
            res, draft = [], None
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                await c.post("/api/v1/sessions", json={"reset": True})
                for t in turns:
                    if t == "CONFIRM":
                        if not draft:
                            res.append({"user": "[Xác nhận]", "http": 0, "bot": "(không có đơn nháp)"})
                            continue
                        r = await c.post("/api/v1/orders/confirm", json={"draft_id": draft["draft_id"], "version": draft["version"]})
                        u = "[Xác nhận]"
                    else:
                        r = await c.post("/api/v1/chat/messages", json={"message": t})
                        u = t
                    j = r.json()
                    draft = j.get("draft_order") or draft
                    res.append({
                        "user": u, "http": r.status_code, "bot": j.get("reply") or j.get("message"),
                        "business_state": j.get("business_state"), "integration_mode": j.get("integration_mode"),
                        "draft": draft_view(j.get("draft_order")),
                    })
            return res

        for k in kich_ban:
            r = await conv(k["turns"])
            g, why = grade(k["id"], r)
            out["kich_ban"].append({**k, "grade": g, "reason": why, "result": r})
        for v in bien_the:
            r = await conv(v["turns"])
            g, why = grade(v["source_id"], r)
            out["bien_the"].append({**v, "grade": g, "reason": why, "result": r})

    ck = collections.Counter(x["grade"] for x in out["kich_ban"])
    cv = collections.Counter(x["grade"] for x in out["bien_the"])
    truoc = None
    if KET_QUA.exists():
        try:
            truoc = json.loads(KET_QUA.read_text(encoding="utf-8")).get("tong_ket")
        except Exception:
            truoc = None
    tong = {"kich_ban": dict(ck), "bien_the": dict(cv)}
    out = {"tong_ket": tong, **out}
    KET_QUA.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Thời gian: {time.time() - t0:.1f}s")
    print(f"Kịch bản ({len(out['kich_ban'])}): {dict(ck)}")
    print(f"Biến thể ({len(out['bien_the'])}): {dict(cv)}")
    if truoc:
        print(f"Lần trước: {truoc}")
    if chi_loi:
        for x in out["kich_ban"] + out["bien_the"]:
            if x["grade"] != "Đạt":
                vid = x.get("variant_id") or x.get("id")
                print(f"- {vid} [{x['grade']}] {x['reason']} | {x['turns'][-1]} => {str(x['result'][-1]['bot'])[:120]}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", help="Thư mục repo có app/ cần đo (mặc định: repo chứa script)")
    ap.add_argument("--out", help="Ghi kết quả JSON vào đường dẫn này")
    ap.add_argument("--chi-loi", action="store_true", help="In chi tiết các câu chưa đạt")
    _args = ap.parse_args()
    if _args.out:
        KET_QUA = Path(_args.out)
    sys.exit(asyncio.run(chay(_args.chi_loi)))
