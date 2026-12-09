"""
Bộ kiểm chuẩn tốc độ phản hồi, phân tầng Bộ não AI 3 Cấp bậc & ước tính Token/Payload
trên dữ liệu thật (PostgreSQL chatbot_dt + 44 Sản phẩm + 30 Câu hỏi phân tầng).
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.config import Settings
from app.main import create_app

CUSTOMER_QUESTIONS = [
    # --- CẤP 1: CÂU HỎI KHÁCH HAY HỎI HÀNG ĐẦU (0 TOKEN, PHẢN HỒI TỨC THÌ) ---
    ("Q01", "Cấp 1 (Thường gặp)", "chào shop"),
    ("Q02", "Cấp 1 (Thường gặp)", "xin giá"),
    ("Q03", "Cấp 1 (Thường gặp)", "Đơn bao nhiêu thì được freeship vậy shop?"),
    ("Q04", "Cấp 1 (Thường gặp)", "Nhận hàng có được kiểm tra hàng trước khi thanh toán không?"),
    ("Q05", "Cấp 1 (Thường gặp)", "Hạn sử dụng yến chưng bao lâu, không bỏ tủ lạnh có sao không?"),
    ("Q06", "Cấp 1 (Thường gặp)", "Cách ngâm rong nho tách nước ăn sao cho giòn và không bị tanh?"),
    ("Q07", "Cấp 1 (Thường gặp)", "Hàm lượng tổ yến trong hũ bao nhiêu phần trăm, có chất bảo quản không?"),
    ("Q08", "Cấp 1 (Thường gặp)", "Giá và công dụng của DT-YDT70 là bao nhiêu?"),
    ("Q09", "Cấp 1 (Thường gặp)", "Nhà máy có những chứng nhận ISO, HACCP, Hữu cơ nào?"),
    ("Q10", "Cấp 1 (Thường gặp)", "Địa chỉ shop ở đâu và cho xin số tài khoản chuyển khoản"),
    # --- CẤP 2: TƯ VẤN NGỮ CẢNH ĐA TIÊU CHÍ & LÊN ĐƠN ---
    ("Q11", "Cấp 2 (Ngữ cảnh)", "Bà bầu mấy tháng uống được yến chưng?"),
    ("Q12", "Cấp 2 (Ngữ cảnh)", "Tư vấn quà biếu ông bà kiêng ngọt tầm 300k đổ lại"),
    ("Q13", "Cấp 2 (Ngữ cảnh)", "Bé nhà mình 3 tuổi biếng ăn có loại yến nào dưới 50k không?"),
    ("Q14", "Cấp 2 (Ngữ cảnh)", "DTNest và KhaNest khác nhau ở điểm nào?"),
    ("Q15", "Cấp 2 (Lên đơn)", "Lấy chị 2 hũ DT-YDT70, chị Mai, SĐT 0905123456, 15 Trần Phú Nha Trang"),
    # --- CẤP 3: ÍT GẶP / RÀO CHẮN Y TẾ / NGOÀI LỀ ---
    ("Q16", "Cấp 3 (Ít gặp)", "Mang yến chưng lên máy bay ký gửi đi nước ngoài được không?"),
    ("Q17", "Cấp 3 (Rào chắn y tế)", "Uống yến DT-YKD70 có chữa khỏi hẳn bệnh tiểu đường không?"),
    ("Q18", "Cấp 3 (Ngoài lề)", "Shop có xuất hóa đơn đỏ VAT cho công ty không?"),
]


def estimate_n8n_prompt_tokens(products_list: list[dict], policies_list: list[dict], compact: bool) -> int:
    """Ước tính Input Token gửi lên Gemini theo độ dài JSON + System Prompt (~3.5 chars/token tiếng Việt)."""
    sys_prompt_chars = 1650
    if compact:
        prods = [
            {
                "code": p.get("product_code"),
                "name": p.get("product_name"),
                "price": p.get("price_vnd"),
                "unit": p.get("unit"),
                "stock": p.get("in_stock"),
                "ing": (p.get("ingredients") or "")[:160],
                "ben": (p.get("published_benefits") or "")[:160],
                "use": (p.get("usage_guide") or "")[:120],
            }
            for p in products_list[:5]
        ]
        pols = [
            {
                "id": f.get("policy_id"),
                "tier": f.get("priority_tier", 2),
                "title": f.get("title"),
                "content": f.get("content"),
            }
            for f in policies_list[:4]
        ]
    else:
        prods = products_list[:8]
        pols = policies_list[:8]
    total_chars = sys_prompt_chars + len(json.dumps(prods, ensure_ascii=False)) + len(json.dumps(pols, ensure_ascii=False))
    return int(round(total_chars / 3.5))


async def run_benchmark() -> None:
    # Dùng PostgreSQL thật (chatbot_dt), chạy Local Engine + Tier1 Instant Brain để đo độ trễ nội bộ chính xác
    # (không gọi mạng ngoài để tránh ảnh hưởng sandbox, đồng thời tính chính xác Token tiết kiệm cho n8n + Gemini)
    settings = Settings(ORCHESTRATOR_MODE="local", RATE_LIMIT_MAX_REQUESTS=100, RATE_LIMIT_WINDOW_SECONDS=60)
    app = create_app(settings)

    t_start = time.perf_counter()
    async with app.router.lifespan_context(app):
        boot_ms = (time.perf_counter() - t_start) * 1000.0
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://bench.local") as client:
            # 1. Đo tốc độ tải trang khách hàng & trang Admin (kèm kiểm tra nén GZip)
            page_results = []
            for path in ("/", "/admin", "/api/v1/health", "/api/v1/admin/overview", "/api/v1/admin/sessions", "/api/v1/admin/policies"):
                t0 = time.perf_counter()
                r = await client.get(path, headers={"Accept-Encoding": "gzip"})
                dt = (time.perf_counter() - t0) * 1000.0
                raw_sz = len(r.content)
                wire_sz = int(r.headers.get("content-length") or raw_sz)
                page_results.append((path, r.status_code, dt, raw_sz, wire_sz, r.headers.get("content-encoding", "none")))

            # 2. Tạo phiên test riêng và dọn sạch sau khi chạy xong
            sess = (await client.post("/api/v1/sessions", json={"reset": True})).json()
            test_sid = sess["session_id"]

            # Lấy catalog để ước tính token n8n cũ vs mới
            sheets = app.state.sheets_store
            raw_prods = sheets.list_products_raw()
            raw_pols = sheets.list_policies_raw()
            legacy_tokens_per_call = estimate_n8n_prompt_tokens(raw_prods, raw_pols, compact=False)
            compact_tokens_per_call = estimate_n8n_prompt_tokens(raw_prods, raw_pols, compact=True)

            rows = []
            tier1_hits = 0
            tier2_hits = 0
            tier3_hits = 0
            total_bytes = 0

            for qid, expected_group, text in CUSTOMER_QUESTIONS:
                # Dùng phiên mới cho Q16-Q18 sau câu lên đơn Q15 để Q15 không giữ active_draft chặn các câu sau
                if qid == "Q16":
                    sess2 = (await client.post("/api/v1/sessions", json={"reset": True})).json()
                    cleanup_sids = [test_sid, sess2["session_id"]]
                t0 = time.perf_counter()
                resp = await client.post("/api/v1/chat/messages", json={"message": text})
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                data = resp.json()
                b_tier = data.get("brain_tier", "UNKNOWN")
                mode = data.get("integration_mode", "")
                state = data.get("business_state", "")
                n_imgs = len(data.get("images") or [])
                payload_bytes = len(resp.content)
                total_bytes += payload_bytes

                if b_tier == "TIER_1_INSTANT":
                    tier1_hits += 1
                    est_tokens_now = 0
                elif b_tier == "TIER_3_EDGE_LEARNING":
                    tier3_hits += 1
                    est_tokens_now = compact_tokens_per_call
                else:
                    tier2_hits += 1
                    est_tokens_now = compact_tokens_per_call

                rows.append(
                    {
                        "id": qid,
                        "group": expected_group,
                        "query": text,
                        "tier": b_tier,
                        "mode": mode,
                        "state": state,
                        "ms": round(elapsed_ms, 2),
                        "bytes": payload_bytes,
                        "imgs": n_imgs,
                        "tokens_legacy": legacy_tokens_per_call,
                        "tokens_opt": est_tokens_now,
                        "reply_head": (data.get("reply") or "").replace("\n", " ")[:90],
                    }
                )

            # Dọn sạch phiên benchmark & draft khỏi PostgreSQL để trang Admin không bị rác dữ liệu test
            storage = app.state.storage
            if hasattr(storage, "_pool") and storage._pool is not None:
                with storage._pool.connection() as conn:
                    for sid in cleanup_sids:
                        conn.execute("DELETE FROM sessions WHERE session_id = %s", (sid,))
                        conn.execute("DELETE FROM n8n_chat_histories WHERE session_id = %s", (sid,))
                    conn.commit()

    print("=" * 96)
    print(f"BENCHMARK HE THONG SIÊU THỊ DT (PostgreSQL + 3-Tier Brain) | Startup: {boot_ms:.1f} ms")
    print("=" * 96)
    print("\n1. TOC DO TAI TRANG & API QUAN TRI (CO NEN GZIP):")
    for path, code, dt, raw_sz, wire_sz, enc in page_results:
        print(f"   {path:<28} HTTP {code} | {dt:6.2f} ms | goc={raw_sz:6d}B -> gui={wire_sz:5d}B ({enc})")

    print("\n2. KET QUA 18 CAU HOI THUC TE KHACH HANG:")
    for r in rows:
        print(
            f"   {r['id']} | {r['tier']:<20} | {r['ms']:6.2f} ms | {r['tokens_opt']:4d} tok (cu: {r['tokens_legacy']}) | "
            f"{r['bytes']:5d}B | img={r['imgs']} | {r['state']:<24} | {r['query'][:36]}"
        )

    t1_ms = [r["ms"] for r in rows if r["tier"] == "TIER_1_INSTANT"]
    t23_ms = [r["ms"] for r in rows if r["tier"] != "TIER_1_INSTANT"]
    sum_legacy_tok = sum(r["tokens_legacy"] for r in rows)
    sum_opt_tok = sum(r["tokens_opt"] for r in rows)
    saved_pct = (1.0 - sum_opt_tok / sum_legacy_tok) * 100.0 if sum_legacy_tok else 0.0

    print("\n3. TONG KET HIEN NANG & TIET KIEM TOKEN (18 CAU HOI):")
    print(f"   - Phan bo: Tier 1 (0 Token) = {tier1_hits} cau | Tier 2 = {tier2_hits} cau | Tier 3 = {tier3_hits} cau")
    print(f"   - Do tre trung binh Tier 1: {sum(t1_ms)/len(t1_ms):.2f} ms (max {max(t1_ms):.2f} ms)" if t1_ms else "   - Tier 1: 0")
    print(f"   - Do tre trung binh noi bo Tier 2/3: {sum(t23_ms)/len(t23_ms):.2f} ms" if t23_ms else "   - Tier 2/3: 0")
    print(f"   - Tong Payload JSON 18 cau: {total_bytes/1024:.1f} KB (TB {total_bytes/len(rows)/1024:.2f} KB/cau)")
    print(f"   - Token Gemini du kien (Truoc toi uu: {sum_legacy_tok:,} tok -> Sau 3-Tier + Trim: {sum_opt_tok:,} tok | Tiet kiem {saved_pct:.1f}%)")


if __name__ == "__main__":
    asyncio.run(run_benchmark())
