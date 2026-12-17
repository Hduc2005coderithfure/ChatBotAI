"""Xuất toàn bộ câu hỏi khách thật (kèm câu bot trả lời) ra CSV để duyệt và dạy lại AI.

Chỉ ĐỌC database, không sửa gì. Che số điện thoại, email, tên, địa chỉ trước khi ghi file.
File ra nằm trong data/ai_training/review/ (thư mục data/ không được commit lên Git).

Chạy:  .\\.venv\\Scripts\\python.exe scripts\\export_training_questions.py
"""

from __future__ import annotations

import asyncio
import csv
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.catalog_lookup import normalize_vn  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.storage import build_storage  # noqa: E402

# Thư mục dự án chứa .env và data/ (mặc định là thư mục chứa script; đổi bằng biến môi trường DT_PROJECT_DIR)
PROJECT_DIR = Path(os.environ.get("DT_PROJECT_DIR") or BASE_DIR).resolve()
OUT_DIR = PROJECT_DIR / "data" / "ai_training" / "review"
MISSING_INFO_SENTENCE = "kiểm tra lại với bộ phận kho"

# ---------------------------------------------------------------------------
# Che thông tin cá nhân
# ---------------------------------------------------------------------------

PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){8,10}(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Dòng có nhãn rõ ràng (thường là phiếu đơn hàng): "Người nhận: ...", "SĐT: ...", "Địa chỉ: ..."
LABELLED_LINE_RE = re.compile(
    r"(?im)^(\s*[-•*]?\s*(?:người nhận|họ tên|họ và tên|tên khách(?: hàng)?|tên người nhận|khách hàng|sđt|số điện thoại|"
    r"điện thoại|địa chỉ(?: nhận hàng| giao hàng)?|đ/c)\s*[:：]).*$"
)
# Tên ngay sau cụm giới thiệu tên (chữ hoa đầu từ, phân biệt hoa/thường)
NAME_AFTER_RE = re.compile(
    r"((?i:(?<!\[)\b(?:tên|tên là|tên mình là|tên em là|tên anh là|tên chị là|mình tên|em tên|anh tên|chị tên|người nhận là|người nhận))\s*[:,]?\s*)"
    r"((?:[A-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ][\wÀ-ỹ]*\s*){1,4})"
)
ADDRESS_LABEL_RE = re.compile(r"((?<!\[)\b(?i:địa chỉ|đ/c|đc|số nhà)\b(?!\])(?:[^:：\n\[]{0,30}[:：]\s*|\s*,\s*|\s+(?i:là|ở|tại)\s+|\s+(?=[\dA-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ])))([^\n]+)")
# Đơn vị hành chính đi kèm tên riêng/số: "phường Tân Lập", "Q.1", "123/4 ..." (không bắt "đường phèn", "ngoại tỉnh")
ADMIN_UNIT_RE = re.compile(
    r"(?:\b\d+[A-Za-z]?\s*/\s*\d+[^\n,]*"
    r"|\b(?i:số)\s+\d+\s+[^\n,]+"
    r"|\b(?i:phường|quận|huyện|xã|thị trấn|thị xã|tỉnh|thành phố|tp\.?|p\.|q\.|ngõ|ngách|hẻm|kiệt|thôn|xóm|ấp|khu phố|chung cư|tòa)\s+[A-ZĐ0-9][^\n,]*"
    r"|\b(?i:đường)\s+(?!(?i:isomalt|phèn|ăn kiêng)|\d+\s*(?i:ml|g|gr|hũ|%))[A-ZĐ0-9][^\n,]*)"
)
# Bot gọi khách bằng tên: "Dạ anh Đức Nguyễn ơi" (bỏ qua từ không phải tên như "Họ tên", "Siêu thị")
NOT_A_NAME = {"Họ", "Siêu", "DT", "DTNest", "KhaNest", "Khánh", "Nha", "Okinawa", "Baby", "Yến", "Em", "Shop",
              "Taurine", "Lysine", "Canxi", "Quý"}
# "anh/chị/cô/chú/bác + Chữ Hoa" gần như luôn là tên khách ("cảm ơn anh Đức nhiều ạ").
# "em/bạn + Chữ Hoa" thì chỉ che khi giống tên thật (2 chữ hoa, hoặc đứng trước dấu câu / "ơi, nhé, ạ"),
# để không che nhầm "em Đã lưu", "em Áp dụng", "bên em Đóng gói".
HONORIFIC_NAME_RE = re.compile(
    r"\b((?i:anh|chị|cô|chú|bạn|em|bác))\s+((?:[A-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ]\w*)(?:\s+[A-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ]\w*){0,2})"
)
_NAME_TAIL_RE = re.compile(r"\s*(?:[,.!?;:)\n]|$|(?i:ơi|nhé|nha|ạ|à|nhỉ|nè)\b)")


def _mask_honorific_name(m: re.Match[str]) -> str:
    tokens = m.group(2).split()
    if tokens[0] in NOT_A_NAME:
        return m.group(0)
    strict = m.group(1).lower() in ("em", "bạn")
    if strict and len(tokens) < 2 and not _NAME_TAIL_RE.match(m.string, m.end()):
        return m.group(0)
    return f"{m.group(1)} [TÊN]"


# Kiểu nhắn gộp "Tên, SĐT, địa chỉ" khi chốt đơn
NAME_BEFORE_PHONE_RE = re.compile(r"(^|\n)\s*([^\n,\d\[\]]{2,40}?)\s*[,\-–]\s*\[SĐT\]")
AFTER_PHONE_RE = re.compile(r"\[SĐT\]\s*[,\-–]\s*([^\n]+)")


def mask_pii(text: str) -> str:
    if not text:
        return ""
    out = EMAIL_RE.sub("[EMAIL]", text)
    out = PHONE_RE.sub("[SĐT]", out)
    out = NAME_BEFORE_PHONE_RE.sub(lambda m: f"{m.group(1)}[TÊN], [SĐT]", out)
    out = AFTER_PHONE_RE.sub("[SĐT], [ĐỊA CHỈ]", out)
    out = LABELLED_LINE_RE.sub(lambda m: f"{m.group(1)} [ĐÃ CHE]", out)
    out = NAME_AFTER_RE.sub(lambda m: f"{m.group(1)}[TÊN] ", out)
    out = ADDRESS_LABEL_RE.sub(lambda m: f"{m.group(1)}[ĐỊA CHỈ]", out)
    out = ADMIN_UNIT_RE.sub("[ĐỊA CHỈ]", out)
    out = HONORIFIC_NAME_RE.sub(_mask_honorific_name, out)
    out = re.sub(r"(\[ĐỊA CHỈ\][\s,]*){2,}", "[ĐỊA CHỈ] ", out)
    return out.strip()


# ---------------------------------------------------------------------------
# Gom nhóm chủ đề (khớp theo ranh giới từ trên chuỗi không dấu)
# ---------------------------------------------------------------------------

TOPICS: list[tuple[str, str]] = [
    ("Khiếu nại / hàng lỗi", r"\b(?:bi vo|vo hu|vo nap|be hu|bi be|bi hong|hu hong|hang loi|bi loi|bi chua|vi chua|bi tanh|mui tanh|moc|khieu nai|buc minh|that vong|lua dao|hoan tien|doi tra|tra hang|doi hang)\b"),
    ("Đặt đơn / thông tin nhận hàng", r"\[sdt\]|\b(?:chot don|xac nhan don|huy don|sua don|dat hang|dat mua|len don|ho ten)\b|^\s*\d+\s*(?:hu|hop|khay|loc|thung)\b|\b(?:cho|lay|mua|dat|ship)\s+(?:toi|minh|em|anh|chi)?\s*\d+\s*(?:hu|hop|khay|loc|thung|goi|chai)\b"),
    ("Giao hàng / phí ship", r"\b(?:ship|giao hang|giao toi|giao ve|van chuyen|phi ship|freeship|bao lau|may ngay|nhan hang|cod|may bay|noi thanh|ngoai thanh|tinh)\b"),
    ("Thanh toán", r"\b(?:chuyen khoan|thanh toan|stk|so tai khoan|tien mat|momo|zalopay|quet ma|qr)\b"),
    ("Khuyến mãi / voucher", r"\b(?:khuyen mai|uu dai|giam gia|voucher|ma giam|sale|tang kem|qua tang kem)\b"),
    ("Cho bé / trẻ em", r"\b(?:cho be|be nha|be may|tre em|tre nho|em be|baby joy|sua yen|may tuoi|thang tuoi|con nho|con minh)\b"),
    ("Bà bầu / sức khỏe / bệnh", r"\b(?:bau|mang thai|cho con bu|tieu duong|huyet ap|benh|om|ung thu|da day|sau mo|di ung|suc khoe|cong dung|tac dung)\b"),
    ("Biếu tặng / quà", r"\b(?:bieu|qua tang|hop qua|lam qua|tang sep|tang ong|tang ba|tang me|tet|doi tac|sinh nhat)\b"),
    ("Người lớn tuổi / kiêng đường", r"\b(?:ong ba|bo me|nguoi gia|lon tuoi|kieng duong|khong duong|it ngot|isomalt|an kieng)\b"),
    ("Cách dùng / bảo quản / hạn dùng", r"\b(?:cach dung|cach an|uong luc|an luc|bao quan|tu lanh|han su dung|hsd|nsx|de duoc|mo nap|cach ngam|ngam)\b"),
    ("Công ty / giấy phép / chứng nhận", r"\b(?:cong ty|giay phep|chung nhan|uy tin|giam doc|nguon goc|xuat xu|nha may|dia chi shop|cua hang o dau)\b"),
    ("Thành phần / chất lượng", r"\b(?:thanh phan|nguyen chat|hang gia|yen gia|co that khong|ham luong|bao nhieu phan tram|soi yen|calo)\b"),
    ("Hình ảnh / xem mã sản phẩm", r"\b(?:hinh|anh san pham|co anh|xem anh|gui anh|video)\b|\b[a-z]{2,3} [a-z]{2,6}\d{2,3}[a-z0-9]*\b"),
    ("Giá / bảng giá", r"\b(?:gia|bao nhieu tien|bang gia|bnhieu|bn tien|het bao nhieu)\b"),
    ("Rong nho / thạch", r"\b(?:rong nho|thach)\b"),
    ("Chè tổ yến", r"\b(?:che to yen|che yen)\b"),
    ("Hỏi sản phẩm / loại nào", r"\b(?:co nhung loai|loai nao|san pham|tim hieu|tu van|goi y|yen|hop lon|hop nho|hop to|loai nho|loai lon)\b"),
    ("Hỏi về bot / ngoài phạm vi", r"\b(?:cau long|vot|giay|website|html|model|ai|robot|bot|nguoi that|1 1|com|bong da)\b"),
    ("Chào hỏi / xã giao", r"\b(?:chao|chaof|cahfo|hello|hi|alo|shop oi|ad oi|cam on|thanks|good night|haha|ok|oke|vang)\b"),
]


def classify_topic(norm_q: str) -> str:
    for name, pattern in TOPICS:
        if re.search(pattern, norm_q):
            return name
    return "Khác / ngoài phạm vi"


def question_key(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", normalize_vn(text))).strip()


# ---------------------------------------------------------------------------
# Gắn cờ đáng nghi
# ---------------------------------------------------------------------------

PRICE_RE = re.compile(r"(\d{1,3}(?:[.,]\d{3})+|\d+\s*k)\s*(?:đ|d|vnd|vnđ|đồng|k)?", re.IGNORECASE)
COMPLAINT_RE = re.compile(
    r"\b(?:sai roi|tra loi sai|khong dung|khong hieu|hoi roi|noi roi|bot ngu|ngu the|buc minh|chan qua|that vong|lua dao|"
    r"bi vo|bi be|bi hong|bi chua|bi tanh|hang loi|hoan tien|khieu nai)\b"
)


def _to_vnd(raw: str) -> int | None:
    raw = raw.strip().lower().replace(" ", "")
    if raw.endswith("k"):
        digits = re.sub(r"\D", "", raw[:-1])
        return int(digits) * 1000 if digits else None
    digits = re.sub(r"\D", "", raw)
    return int(digits) if digits else None


def known_amounts(sheets_dir: Path) -> set[int]:
    """Mọi số tiền có trong Products / Policies_FAQ / Promotions để nhận ra giá 'lạ' trong câu bot trả lời."""
    amounts: set[int] = set()
    for name in ("Products.csv", "Policies_FAQ.csv", "Promotions.csv"):
        path = sheets_dir / name
        if not path.exists():
            continue
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                for val in row.values():
                    text = str(val or "")
                    if text.isdigit() and len(text) >= 4:
                        amounts.add(int(text))
                    for m in PRICE_RE.finditer(text):
                        v = _to_vnd(m.group(1))
                        if v:
                            amounts.add(v)
    return amounts


def suspicious_flags(
    question: str,
    reply: str,
    state: str,
    responder: str,
    repeated: bool,
    amounts: set[int],
) -> list[str]:
    flags: list[str] = []
    if not reply:
        flags.append("không có câu trả lời")
    if responder == "staff":
        flags.append("nhân viên trả lời")
    if state in ("CONSULT_MISSING_FIELD", "CONSULT_SUGGEST_HANDOFF", "CONSULT_CLARIFY"):
        flags.append("bot chưa chắc")
    if MISSING_INFO_SENTENCE in reply:
        flags.append("thiếu dữ liệu")
    if state.startswith("HANDOFF"):
        flags.append("chuyển nhân viên")
    if repeated:
        flags.append("khách hỏi lại")
    if COMPLAINT_RE.search(normalize_vn(question)):
        flags.append("khách phàn nàn/không hài lòng")
    if not state.startswith("DRAFT") and state not in ("ORDER_CONFIRMED",):
        odd = sorted({v for m in PRICE_RE.finditer(reply) if (v := _to_vnd(m.group(1))) and v >= 1000 and v not in amounts})
        if odd:
            flags.append("giá không có trong dữ liệu: " + ", ".join(f"{v:,}đ".replace(",", ".") for v in odd[:4]))
    return flags


# ---------------------------------------------------------------------------
# Đọc database
# ---------------------------------------------------------------------------

async def load_messages() -> list[dict[str, Any]]:
    settings = get_settings()
    storage = build_storage(settings.DATABASE_URL, settings.LOCAL_SQLITE_PATH)
    await storage.init()
    sql = (
        "SELECT session_id::text AS session_id, id, role, content, COALESCE(business_state, '') AS business_state, created_at "
        "FROM chat_messages ORDER BY session_id, id"
    )
    try:
        pool = getattr(storage, "_pool", None) or getattr(storage, "pool", None)
        if pool is not None:  # Postgres
            with pool.connection() as conn:
                cur = conn.execute(sql)
                cols = [c.name for c in cur.description]
                return [dict(zip(cols, r)) if not isinstance(r, dict) else dict(r) for r in cur.fetchall()]
        import sqlite3  # SQLite cục bộ

        conn = sqlite3.connect(settings.LOCAL_SQLITE_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql.replace("::text", "")).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    finally:
        await storage.close()


def build_rows(messages: list[dict[str, Any]], amounts: set[int]) -> list[dict[str, Any]]:
    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in messages:
        by_session[str(m["session_id"])].append(m)

    session_alias = {sid: f"P{i:03d}" for i, sid in enumerate(sorted(by_session, key=lambda s: by_session[s][0]["id"]), 1)}
    rows: list[dict[str, Any]] = []
    for sid, msgs in by_session.items():
        turn = 0
        prev_bot = ""
        prev_key = ""
        for i, m in enumerate(msgs):
            if m["role"] != "user":
                if m["role"] in ("assistant", "staff"):
                    prev_bot = str(m["content"] or "")
                continue
            turn += 1
            question = str(m["content"] or "")
            answer = next((x for x in msgs[i + 1 :] if x["role"] in ("assistant", "staff", "user")), None)
            if answer is not None and answer["role"] == "user":
                answer = None
            reply = str(answer["content"] or "") if answer else ""
            state = str(answer["business_state"] or "") if answer else ""
            responder = answer["role"] if answer else ""
            key = question_key(question)
            repeated = bool(key) and key == prev_key
            created = m.get("created_at")
            rows.append(
                {
                    "nhom_chu_de": classify_topic(normalize_vn(question)),
                    "khach": session_alias[sid],
                    "luot": turn,
                    "ngay": created.strftime("%Y-%m-%d") if hasattr(created, "strftime") else str(created or "")[:10],
                    "cau_bot_truoc_do": mask_pii(prev_bot)[:300],
                    "cau_khach_hoi": mask_pii(question),
                    "cau_bot_tra_loi": mask_pii(reply),
                    "nguoi_tra_loi": {"assistant": "bot", "staff": "nhân viên"}.get(responder, ""),
                    "trang_thai": state,
                    "co_dang_nghi": "; ".join(suspicious_flags(question, reply, state, responder, repeated, amounts)),
                    "_key": key,
                }
            )
            prev_key = key
            if reply:
                prev_bot = reply
    return rows


FIELDS = [
    "stt",
    "nhom_chu_de",
    "so_lan_hoi_giong",
    "khach",
    "luot",
    "ngay",
    "cau_bot_truoc_do",
    "cau_khach_hoi",
    "cau_bot_tra_loi",
    "nguoi_tra_loi",
    "trang_thai",
    "co_dang_nghi",
    "danh_gia (Đúng/Sai/Thiếu)",
    "cau_tra_loi_dung",
    "ghi_chu",
]


def main() -> None:
    os.chdir(PROJECT_DIR)  # để Settings đọc đúng .env và đường dẫn tương đối của dự án
    settings = get_settings()
    messages = asyncio.run(load_messages())
    sheets_dir = Path(settings.LOCAL_SHEETS_RUNTIME_DIR or PROJECT_DIR / "data" / "sheets")
    if not sheets_dir.is_absolute():
        sheets_dir = PROJECT_DIR / sheets_dir
    rows = build_rows(messages, known_amounts(sheets_dir))

    key_count = Counter(r["_key"] for r in rows)
    topic_order = {name: i for i, (name, _) in enumerate(TOPICS)}
    rows.sort(key=lambda r: (topic_order.get(r["nhom_chu_de"], 99), -key_count[r["_key"]], r["_key"], r["khach"], r["luot"]))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out_path = OUT_DIR / f"cau_hoi_khach_that_{stamp}.csv"
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:  # BOM để Excel đọc đúng tiếng Việt
        writer = csv.DictWriter(f, fieldnames=FIELDS, quoting=csv.QUOTE_MINIMAL)
        writer.writeheader()
        for i, r in enumerate(rows, 1):
            out = {k: r.get(k, "") for k in FIELDS}
            out["stt"] = i
            out["so_lan_hoi_giong"] = key_count[r["_key"]]
            writer.writerow(out)

    summary_path = OUT_DIR / f"tong_hop_theo_nhom_{stamp}.csv"
    by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_topic[r["nhom_chu_de"]].append(r)
    with summary_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["nhom_chu_de", "so_cau_hoi", "so_cau_khac_nhau", "so_cau_dang_nghi"])
        for topic, items in sorted(by_topic.items(), key=lambda kv: -len(kv[1])):
            writer.writerow([topic, len(items), len({x["_key"] for x in items}), sum(1 for x in items if x["co_dang_nghi"])])

    flagged = sum(1 for r in rows if r["co_dang_nghi"])
    print(f"Đã xuất {len(rows)} câu hỏi của {len({r['khach'] for r in rows})} khách, {len(key_count)} câu khác nhau, {flagged} câu đáng nghi.")
    print(f"File chi tiết : {out_path}")
    print(f"File tổng hợp : {summary_path}")


if __name__ == "__main__":
    main()
