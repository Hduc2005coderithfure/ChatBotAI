"""Khách hỏi tìm/mua sản phẩm cho người tiểu đường, kiêng đường.

Từ "tiểu đường" nằm trong MEDICAL_PATTERNS nên trước đây mọi câu có chữ này đều nhận
câu nhắc bác sĩ. Lớp này chạy trước luồng y tế: nếu khách chỉ hỏi mua thì gợi ý dòng yến
không đường (Isomalt) kèm một câu nhắc ngắn. Câu hỏi chữa bệnh/thay thuốc vẫn đi luồng y tế.
"""

from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import normalize_vn
from app.curated_answers import CuratedAnswer, fmt_vnd

SUGAR_FREE_CODES = ("DT-YKD70", "DT-YKD70HQ")

_CONDITION_RE = re.compile(r"\b(?:tieu duong|dai thao duong)\b")
_TREATMENT_RE = re.compile(
    r"\b(?:chua|khoi|tri|dieu tri|thay thuoc|thay the thuoc|ha duong huyet|giam duong huyet|insulin|"
    r"uong thuoc|dang uong thuoc|bao lau|tac dung chua|het benh|on dinh duong huyet|chi so duong)\b"
)
_GIFT_RE = re.compile(r"\b(?:qua|bieu|hop qua)\b")

NOTE = (
    "Sản phẩm là thực phẩm, không thay thế thuốc, nếu người dùng đang điều trị thì nhà mình "
    "hỏi thêm bác sĩ nhé ạ."
)


def match_diabetes_product_answer(message: str, catalog: Any) -> CuratedAnswer | None:
    norm = normalize_vn(message)
    cleaned_norm = re.sub(
        r"\b(?:chu )?khong (?:phai |dung de |nham )?(?:chua|tri|dieu tri|thay (?:the )?thuoc)\b",
        " ",
        norm,
    )
    if not _CONDITION_RE.search(norm) or _TREATMENT_RE.search(cleaned_norm):
        return None
    if re.search(r"\b(?:khong (?:bi |mac |co |phai )?|chua bi |bo qua (?:vu |chuyen )?)(?:tieu duong|dai thao duong)\b", norm):
        return None
    hu = catalog.get_by_code(SUGAR_FREE_CODES[0])
    hop = catalog.get_by_code(SUGAR_FREE_CODES[1])
    avail = [p for p in (hu, hop) if p and p.get("in_stock")]
    if not avail:
        return None
    codes = [p["product_code"] for p in avail]
    if len(avail) == 2 and _GIFT_RE.search(norm):
        reply = (
            f"Dạ, làm quà biếu thì hợp Hộp quà yến chưng không đường 6 hũ: {fmt_vnd(hop['price_vnd'])} "
            f"(dùng Isomalt, không đường kính). Có hũ lẻ 70ml: {fmt_vnd(hu['price_vnd'])} nếu mình muốn mua lẻ.\n"
            f"{NOTE}"
        )
        codes = [hop["product_code"], hu["product_code"]]
    else:
        lines = "\n".join(
            f"- {'Hũ 70ml' if p is hu else 'Hộp quà 6 hũ'}: {fmt_vnd(p['price_vnd'])}" for p in avail
        )
        reply = (
            "Dạ, người cần hạn chế đường thì bên em có dòng yến chưng không đường "
            "(dùng chất tạo ngọt ăn kiêng Isomalt, không đường kính):\n"
            f"{lines}\n{NOTE}"
        )
        if re.search(r"\b(?:moi ngay|ngay)\s*\d+\s*hu\b|\bco tot hon khong\b", norm):
            reply += " Về lượng dùng mỗi ngày (1–2 hũ), anh/chị nên hỏi bác sĩ đang theo dõi để chọn mức phù hợp với đường huyết ạ."
        elif len(avail) == 2:
            reply += " Anh/chị lấy hũ lẻ hay hộp quà ạ?"
    return CuratedAnswer(rule="diabetes_sugar_free", reply=reply, product_codes=codes)
