"""
Bộ mô phỏng điều phối Giai đoạn 3 (chạy trên dữ liệu mẫu seed/Products.csv & seed/Policies_FAQ.csv
khi máy chưa cấu hình Gemini API Key, Google Sheets OAuth và PostgreSQL thật).

Kiểm chứng đầy đủ logic nghiệp vụ Giai đoạn 3:
- Xác thực nội bộ X-Internal-Token.
- Tra cứu có cấu trúc theo mã SP, tên, từ khóa, danh mục và ngân sách VND.
- Bộ nhớ ngữ cảnh hội thoại theo từng session_id độc lập (hỏi nối tiếp "loại đầu tiên", "cách bảo quản").
- Quy tắc xưng "em" - gọi "anh/chị", gợi ý tối đa 3 sản phẩm kèm giá và lý do từ dữ liệu.
- Báo rõ trường dữ liệu bị thiếu (ví dụ SP015 thiếu ingredients/storage_guide) & đề nghị chuyển nhân viên.
- Quy tắc câu hỏi chữa bệnh: chỉ nêu thông tin đã công bố, tránh tư vấn điều trị.
- Hỗ trợ giả lập lỗi Gemini (502) và lỗi Google Sheets (503) phục vụ kiểm thử nhánh lỗi.
"""

from __future__ import annotations

import os
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app.catalog_lookup import (
    ATTRIBUTE_LABELS_VI,
    CatalogStore,
    build_friendly_recipient_and_need_question,
    detect_requested_attributes,
    extract_keywords,
    is_medical_treatment_query,
    is_out_of_scope_policy_query,
    normalize_vn,
)

BASE_DIR = Path(__file__).resolve().parent.parent
SEED_DIR = BASE_DIR / "seed"
EXPECTED_SECRET = os.getenv("N8N_WEBHOOK_SECRET", "dev-internal-n8n-token")


def get_catalog() -> CatalogStore:
    return CatalogStore.from_csv_dir(SEED_DIR)

# Bộ nhớ hội thoại theo session_id (mô phỏng Postgres Chat Memory trong n8n)
_MEMORY_LOCK = Lock()
_SESSION_MEMORY: dict[str, dict[str, Any]] = {}

GREETING_WORDS = {"xin chao", "chao shop", "chao em", "chao ban", "hello", "hi", "alo", "tu van giup", "tu van cho minh"}


def format_vnd(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + "đ"


def get_session_mem(session_id: str) -> dict[str, Any]:
    with _MEMORY_LOCK:
        return _SESSION_MEMORY.setdefault(
            session_id,
            {"turns": [], "last_product_codes": [], "pending_handoff_reason": None},
        )


def reset_all_stage3_memory() -> None:
    with _MEMORY_LOCK:
        _SESSION_MEMORY.clear()


def compose_stage3_consultation(session_id: str, message: str) -> tuple[str, str, list[str]]:
    """
    Soạn phản hồi tư vấn tiếng Việt bám sát dữ liệu mẫu và quy tắc bot.
    Trả về: (reply_text, business_state, referenced_product_codes)
    """
    mem = get_session_mem(session_id)
    last_codes: list[str] = list(mem.get("last_product_codes", []))
    norm_msg = normalize_vn(message)

    catalog = get_catalog()
    prod_search = catalog.search_products(message, last_session_codes=last_codes, limit=3)
    matched_products: list[dict[str, Any]] = prod_search["matched"]
    max_budget: int | None = prod_search["max_budget"]
    min_budget: int | None = prod_search["min_budget"]
    matched_policies = catalog.search_policies(message, limit=2)
    req_attrs = detect_requested_attributes(message)

    # 1. Kiểm tra câu hỏi chữa bệnh / điều trị bệnh lý (Ưu tiên an toàn cao nhất)
    if is_medical_treatment_query(message):
        lines = [
            "Dạ với các vấn đề liên quan đến bệnh lý hoặc điều trị, em xin phép không tư vấn điều trị ạ. "
            "Các sản phẩm tại Siêu thị DT là thực phẩm/đồ uống dinh dưỡng, không phải là thuốc và không có tác dụng thay thế thuốc chữa bệnh; "
            "anh/chị nên tham khảo ý kiến bác sĩ chuyên khoa nhé ạ."
        ]
        if matched_products:
            top = matched_products[0]
            lines.append(
                f"Theo thông tin công bố từ nhà sản xuất của {top['product_name']} "
                f"({format_vnd(top['price_vnd'])}/{top['unit']}): {top['published_benefits'] or 'Chưa có công bố chi tiết'}."
            )
            return ("\n".join(lines), "CONSULT_MEDICAL_DISCLAIMER", [top["product_code"]])
        lines.append(
            "Nếu anh/chị cần tìm thực phẩm không đường hoặc thảo mộc dùng hằng ngày theo chế độ ăn riêng, "
            "anh/chị cho em biết thêm nhu cầu hoặc bấm Gặp nhân viên để được hỗ trợ kỹ hơn ạ."
        )
        return ("\n".join(lines), "CONSULT_MEDICAL_DISCLAIMER", last_codes)

    # 2. Kiểm tra câu hỏi chính sách nằm ngoài dữ liệu cung cấp
    if is_out_of_scope_policy_query(message):
        reply = (
            "Dạ hiện trong dữ liệu chính sách của Siêu thị DT em chưa có thông tin về mục anh/chị vừa hỏi ạ. "
            "Anh/chị có muốn em chuyển yêu cầu cho nhân viên phụ trách kiểm tra và phản hồi trực tiếp cho anh/chị không ạ?"
        )
        mem["pending_handoff_reason"] = message
        return (reply, "CONSULT_SUGGEST_HANDOFF", last_codes)

    # 3. Nếu khách hỏi cả chính sách (giao hàng, đổi trả, thanh toán, giờ mở cửa) mà không nhắm vào SP cụ thể
    if matched_policies and not matched_products:
        pol_lines = ["Dạ em xin gửi anh/chị thông tin chính sách của Siêu thị DT ạ:"]
        for pol in matched_policies:
            pol_lines.append(f"• {pol['title']}: {pol['content']}")
        return ("\n".join(pol_lines), "CONSULTING", last_codes)

    # 4. Nếu tìm thấy sản phẩm phù hợp
    if matched_products:
        new_codes = [p["product_code"] for p in matched_products[:3]]

        # 4a. Khách hỏi thuộc tính chi tiết của 1 sản phẩm cụ thể (giá, thành phần, công dụng, cách dùng, bảo quản)
        if len(matched_products) == 1 and req_attrs:
            p = matched_products[0]
            stock_note = "" if p["in_stock"] else " (Lưu ý: Sản phẩm này hiện đang tạm hết hàng ạ)"
            available_parts: list[str] = [
                f"Dạ em xin gửi anh/chị thông tin của {p['product_name']} – Giá: {format_vnd(p['price_vnd'])}/{p['unit']}{stock_note}:"
            ]
            missing_labels: list[str] = []

            for attr in req_attrs:
                if attr == "price":
                    continue  # Giá đã hiển thị ngay dòng đầu
                val = p.get(attr, "")
                if val:
                    label = ATTRIBUTE_LABELS_VI[attr].capitalize()
                    available_parts.append(f"• {label}: {val}.")
                else:
                    missing_labels.append(ATTRIBUTE_LABELS_VI[attr])

            if matched_policies:
                for pol in matched_policies[:1]:
                    available_parts.append(f"• {pol['title']}: {pol['content']}")

            if missing_labels:
                missing_str = ", ".join(missing_labels)
                available_parts.append(
                    f"Riêng mục {missing_str} hiện dữ liệu hệ thống chưa cập nhật ạ. "
                    f"Anh/chị có muốn em chuyển nhân viên kiểm tra trực tiếp trên bao bì tại quầy giúp anh/chị không ạ?"
                )
                mem["pending_handoff_reason"] = f"Cần kiểm tra {missing_str} của {p['product_code']} - {p['product_name']}"
                return ("\n".join(available_parts), "CONSULT_MISSING_FIELD", [p["product_code"]])

            return ("\n".join(available_parts), "CONSULTING", [p["product_code"]])

        # 4b. Gợi ý danh sách sản phẩm (TỐI ĐA 3 sản phẩm) theo nhu cầu / ngân sách
        top3 = matched_products[:3]
        header = "Dạ dựa trên nhu cầu"
        if max_budget is not None and min_budget is not None:
            header += f" và ngân sách từ {format_vnd(min_budget)} đến {format_vnd(max_budget)}"
        elif max_budget is not None:
            header += f" và ngân sách tối đa {format_vnd(max_budget)}"
        header += ", em gợi ý anh/chị tham khảo các sản phẩm phù hợp tại Siêu thị DT ạ:"

        lines = [header]
        for idx, p in enumerate(top3, start=1):
            stock_txt = "" if p["in_stock"] else " [Tạm hết hàng]"
            reason = p["published_benefits"] or f"Thuộc nhóm {p['category']}"
            lines.append(
                f"{idx}. {p['product_name']} – {format_vnd(p['price_vnd'])}/{p['unit']}{stock_txt}: {reason}."
            )

        if matched_policies:
            lines.append(f"Về {matched_policies[0]['title'].lower()}: {matched_policies[0]['content']}")
        lines.append(build_friendly_recipient_and_need_question(top3, message))

        return ("\n".join(lines), "CONSULTING", new_codes)

    # 5. Nếu có ngân sách quá thấp không khớp sản phẩm nào (ví dụ dưới 10k)
    if max_budget is not None:
        return (
            f"Dạ hiện Siêu thị DT chưa có sản phẩm nào trong mức ngân sách dưới {format_vnd(max_budget)} ạ "
            "(mức giá thấp nhất hiện từ 28.000đ). Anh/chị có muốn nâng nhẹ ngân sách hoặc để em chuyển nhân viên tư vấn thêm không ạ?",
            "CONSULT_NO_BUDGET_MATCH",
            last_codes,
        )

    # 6. Câu chào hỏi hoặc nhu cầu còn quá chung chung -> hỏi thêm mục đích mua, nhu cầu hoặc ngân sách
    tokens = extract_keywords(message)
    if len(tokens) <= 2 or any(g in norm_msg for g in GREETING_WORDS):
        return (
            "Dạ em chào anh/chị! Để em gợi ý đúng sản phẩm nhất, anh/chị cho em biết thêm mục đích mua "
            "(ví dụ: bữa sáng dinh dưỡng, trà thảo mộc thư giãn, làm quà biếu...) và mức ngân sách dự kiến khoảng bao nhiêu nhé ạ?",
            "CONSULT_CLARIFY",
            last_codes,
        )

    # 7. Câu hỏi ngoài danh mục / thiếu dữ liệu sản phẩm cụ thể
    mem["pending_handoff_reason"] = message
    return (
        "Dạ hiện trong danh mục dữ liệu của Siêu thị DT em chưa tìm thấy thông tin về sản phẩm/nội dung anh/chị vừa hỏi ạ. "
        "Anh/chị có muốn em chuyển yêu cầu cho nhân viên kiểm tra trực tiếp tại siêu thị và hỗ trợ anh/chị không ạ?",
        "CONSULT_SUGGEST_HANDOFF",
        last_codes,
    )


mock_n8n_stage3_app = FastAPI(title="Mock n8n Stage 3 Consultation Service")


@mock_n8n_stage3_app.post("/webhook/website-mvp")
async def stage3_website_webhook(
    request: Request,
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
):
    if x_internal_token != EXPECTED_SECRET:
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "error_code": "UNAUTHORIZED_WEBHOOK",
                "message": "Invalid X-Internal-Token.",
            },
        )

    body: dict[str, Any] = await request.json()
    session_id = str(body.get("session_id") or "").strip()
    action = str(body.get("action") or "").strip()
    request_id = str(body.get("request_id") or "no-req")

    if not session_id or not action:
        return JSONResponse(
            status_code=422,
            content={
                "status": "error",
                "error_code": "INVALID_N8N_PAYLOAD",
                "message": "Payload thiếu session_id hoặc action.",
            },
        )

    msg = str(body.get("message") or "")

    # Hỗ trợ kiểm thử nhánh lỗi dịch vụ Gemini (502) & Google Sheets (503)
    if "[TEST_SHEETS_ERROR]" in msg or body.get("simulate_fault") == "sheets_error":
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "error_code": "SHEETS_UNAVAILABLE",
                "message": "Dạ hệ thống tạm thời chưa đọc được dữ liệu từ Google Sheets. Anh/chị vui lòng thử lại sau giây lát ạ.",
            },
        )

    if "[TEST_GEMINI_ERROR]" in msg or body.get("simulate_fault") == "gemini_error":
        return JSONResponse(
            status_code=502,
            content={
                "status": "error",
                "error_code": "GEMINI_UNAVAILABLE",
                "message": "Dạ trợ lý AI Gemini hiện đang gián đoạn tạm thời. Anh/chị vui lòng thử lại hoặc bấm Gặp nhân viên ạ.",
            },
        )

    if action == "handoff":
        sup_id = f"SUP-S3-{request_id[:6].upper()}"
        return {
            "status": "ok",
            "reply": (
                f"Dạ em đã tiếp nhận yêu cầu gặp nhân viên của anh/chị (Mã tham chiếu: {sup_id}). "
                "Ở Giai đoạn 4 hệ thống sẽ ghi trực tiếp vào hàng đợi tab Support ạ."
            ),
            "business_state": "HANDOFF_PENDING_STAGE4",
            "reference_id": sup_id,
            "session_id": session_id,
            "handoff": {
                "requested": True,
                "support_id": sup_id,
                "saved_to_queue": False,
                "staff_notified": False,
            },
            "draft_order": None,
            "integration_mode": "stage3_sample_data_simulator",
        }

    reply_text, b_state, ref_codes = compose_stage3_consultation(session_id, msg)

    with _MEMORY_LOCK:
        mem = _SESSION_MEMORY.setdefault(
            session_id,
            {"turns": [], "last_product_codes": [], "pending_handoff_reason": None},
        )
        mem["turns"].append({"role": "user", "content": msg})
        mem["turns"].append({"role": "assistant", "content": reply_text})
        mem["turns"] = mem["turns"][-20:]
        if ref_codes:
            mem["last_product_codes"] = ref_codes

    return {
        "status": "ok",
        "reply": reply_text,
        "business_state": b_state,
        "reference_id": None,
        "session_id": session_id,
        "handoff": {
            "requested": False,
            "support_id": None,
            "saved_to_queue": False,
            "staff_notified": False,
        },
        "draft_order": None,
        "integration_mode": "stage3_sample_data_simulator",
    }
