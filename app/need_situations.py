"""Luồng 3 – các tình huống chọn món cần tính hoặc cần nhớ món vừa gợi ý.

need_picker lọc món theo tiền/đối tượng; file này lo những câu mà lọc thôi chưa đủ:
chia tiền cho nhiều người, mua dùng hằng ngày, mua cho hai đối tượng cùng lúc, người mới ốm dậy,
ăn chay nhưng vẫn muốn yến, và câu hỏi nối tiếp ("vị nào còn", "lấy 5 phần thì sao", "cái rẻ nhất").
Giá và thành phần luôn lấy từ danh mục. Mỗi câu trả lời: tối đa 3 món và một câu hỏi.
"""

from __future__ import annotations

import re
from typing import Any

from app.catalog_lookup import CatalogStore
from app.curated_answers import CuratedAnswer, fmt_vnd
from app import need_picker as np

_COUNT = r"(\d{1,2}|mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi)"
_EACH_RE = re.compile(r"\b(?:moi|tung) (?:nguoi|nha|dua|be|chau|ong|ba|co|ban|suat|phan)\b")
_PEOPLE_RE = re.compile(rf"\b{_COUNT} (?:nguoi|nha|dua|be|chau|ong|ba(?! (?:me|ma))|co(?: giao)?|thay(?: co)?|ban|sep|dong nghiep|nhan vien|khach|doi tac|suat)\b")
_DAILY_RE = re.compile(r"\b(?:hang ngay|moi ngay|hang tuan|dung dan|uong dan|an dan|uong thuong xuyen|(?:trong |ca |mot |1 )(?:mot |1 )?thang)\b")
_RECOVER_RE = re.compile(r"\b(?:om day|om xong|khoi om|het om|benh day|vua khoi benh|sau (?:khi )?om)\b")
_GIFT_DAY_RE = re.compile(r"\b(?:sinh nhat|mung tho|dam cuoi|sap cuoi|cuoi (?:ban|em|chi|anh)|ky niem|tan gia|khai truong|8 ?/? ?3|20 ?/? ?1[01]|valentine|giang sinh|noel|ngay (?:phu nu|nha giao)|qua cuoi)\b")
_BETTER_RE = re.compile(r"\b(?:loai|cai|dong|mon|vi) nao (?:\w+ )?(?:bo|tot|ngon|hop|chat luong) hon\b|\b(?:nen (?:lay|mua|chon|dung)|chon) (?:loai|cai|dong) nao\b")
_LONG_USE_RE = re.compile(r"^(?:(?:the|vay|be|chau|minh|em|loai|nay|no|co) )*(?:uong|dung|an) (?:lau dai|lau|thuong xuyen|hang ngay|moi ngay|lien tuc) (?:co )?(?:duoc|sao|on)\b")
_ANY_BOX_RE = re.compile(r"^(?:(?:shop|em|anh|chi|minh|cho|lay|mua|dat|oi|xin|ban) )*(?:\d{1,2}|mot|hai|ba) (hop|loc|khay)(?: qua)? yen(?: (?:di|nha|nhe|a|em|shop))*$")
_SICK_RE = re.compile(rf"\b(?:{np._SICK}|kieng duong|kieng ngot)\b")
_CHEAPEST_RE = re.compile(r"^(?:(?:thoi|vay|the|cho|lay|chon|minh|em|anh|chi|xem|loai nao cung duoc) )*(?:re thoi$|re la duoc$|cai|loai|mau|mon|hop|hu)? ?(?:nao )?re nhat(?: (?:di|thoi|nha|nhe|a|em|shop|la (?:cai|loai|mau) nao|gia bao nhieu|bao nhieu))*$")
_TIMES_RE = re.compile(rf"^(?:(?:the|vay|neu|ma|con|minh|em|anh|chi) )*(?:lay|mua|dat) {_COUNT} (?:phan|cai|mon|bo|suat)(?: (?:thi|la|het|tong|gia))* (?:sao|bao nhieu|the nao|may tien)\b")
_FLAVOR_ASK_RE = re.compile(r"\b(?:vi (?:nao|gi) (?:\w+ )?(?:con|co)|(?:con|co) (?:nhung |cac |may )?vi (?:nao|gi)|con vi nao|(?:nhung|cac) vi nao)\b|^(?:co )?may vi\b")
_PICKY_RE = re.compile(r"\b(?:ken an|bieng an|luoi an|kho an)\b")
_VEGAN_YEN_RE = re.compile(rf"\b(?:{np._VEGAN})\b.*\byen\b.*\b(?:duoc khong|dung duoc|uong duoc|an duoc|co phai|duoc ko)\b")
_WHICH_RE = re.compile(r"\b(?:chon|lay|mua|nen) (?:\w+ )?(?:cai|loai|mau|goi|hop|hu) nao\b|\b(?:cai|loai|mau) nao (?:\w+ )?(?:dang tien|dang mua|loi hon|tot hon|ok hon|hop hon|nen mua|nen lay)\b")
_HOW_MANY_RE = re.compile(r"\b(?:mua |lay )?(?:\w+ )?duoc may (?:hu|cai)\b|\bmua may hu\b")
_SUGAR_ASK_RE = re.compile(r"^(?:(?:the|vay|ma|loai|cai|hu|hop|nay|do|no|yen) )*co duong (?:khong|ko|k|trong do khong)\b")
_DRINK_RE = re.compile(r"(?<!khong )(?<!ko )(?<!chua )\b(?:thich|muon|me) (?:\w+ )?(?:uong nuoc|nuoc (?:trai cay|ep|uong)|do uong)\b")
_HAS_FLAVOR_RE = re.compile(r"\bco vi (dau|dua luoi|xoai|vai|viet quat)\b")
_LINE_PRICE_RE = re.compile(r"\b(?:nhieu|bao nhieu|gia sao|nhiu|may tien)\b")
_STILL_YEN_RE = re.compile(r"\b(?:van|cu) (?:\w+ )?(?:thich|muon|lay|chon|dung|mua) (?:\w+ )?yen\b(?! (?:tre|cho be))|\bthich yen hon\b")
_DIFF_LINE_RE = re.compile(r"\bkhac (?:gi|nhau|sao|the nao|cho nao|voi)\b")


def _num(raw: str) -> int:
    return int(raw) if raw.isdigit() else np._NUM[raw]


def _stock(catalog: CatalogStore, line: str, kind: str | None = None) -> list[dict[str, Any]]:
    return sorted((p for p in catalog.products if p.get("in_stock") and np.product_line(p) == line and (kind is None or np.product_kind(p) == kind)), key=lambda p: int(p["price_vnd"]))


def _say(rule: str, text: str, items: list[dict[str, Any]]) -> CuratedAnswer:
    return CuratedAnswer(rule, text, [str(p["product_code"]) for p in items][:3], image_mode="products")


def _qty_row(p: dict[str, Any], q: int) -> str:
    unit = np._LABEL[np.product_kind(p)]
    return f"- {q} {unit} {p['product_name']}: {fmt_vnd(int(p['price_vnd']) * q)}"


def _shown(ctx: dict[str, Any], catalog: CatalogStore) -> list[dict[str, Any]]:
    codes = [str(c) for c, _ in ((ctx.get("need") or {}).get("shown") or [])] or [str(c) for c in (ctx.get("last_product_codes") or [])[:3]]
    return [p for c in codes if (p := catalog.get_by_code(c)) and p.get("in_stock")]


def _follow_up(n: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """Câu nối tiếp món vừa gợi ý."""
    old, shown = ctx.get("need") or {}, _shown(ctx, catalog)
    if _STILL_YEN_RE.search(n) and (old.get("who") == "chay" or shown and all(np.product_line(p) in np._VEGAN_LINES for p in shown)):
        picks = _stock(catalog, "duong_phen", "hu")[:1] + _stock(catalog, "khong_duong", "hu")[:1]
        return _say("need_vegan_yen", "Dạ yến chưng làm từ tổ yến nên không phải món chay ạ. Nếu anh/chị vẫn dùng được yến thì có:\n" + "\n".join(np._row(p, 1) for p in picks) + "\nAnh/chị thích mẫu nào ạ?", picks)
    if not shown:
        return None
    lines = {np.product_line(p) for p in shown}
    if (old.get("who") == "be" or lines & {"tre_em", "sua_yen"}) and _DRINK_RE.search(n) and (drinks := _stock(catalog, "nuoc_yen")):
        shown, lines = drinks, {"nuoc_yen"}
        n = "vi nao con"
    if (m := _HAS_FLAVOR_RE.search(n)) and "nuoc_yen" in lines:
        hit = next((p for p in catalog.products if np.product_line(p) == "nuoc_yen" and np._FLAVORS[m[1]] in np.normalize_vn(str(p["product_name"]))), None)
        if hit and hit.get("in_stock"):
            return _say("need_flavor", f"Dạ có {hit['product_name']}, giá {np._per_unit(hit)} ạ. Anh/chị lấy mấy hộp ạ?", [hit])
    if _SUGAR_ASK_RE.match(n) and "khong_duong" in lines and lines <= {"khong_duong"}:
        return _say("need_sugar", f"Dạ không có đường kính ạ, loại này dùng chất tạo ngọt ăn kiêng Isomalt. Anh/chị lấy mấy {np._LABEL[np.product_kind(shown[0])]} ạ?", shown)
    if re.search(r"\b(?:gelatin|gelatine|mo dong vat|da heo|chat tao dong)\b", n) and (lines & {"thach", "thach_mem"} or "thach" in n):
        jelly = [p for p in shown if np.product_line(p) in ("thach", "thach_mem")][:2] or [
            p for p in catalog.products if p.get("in_stock") and np.product_line(p) in ("thach", "thach_mem")
        ][:2]
        if jelly:
            return _say("need_ingredient", "Dạ thành phần công bố không ghi gelatin ạ:\n" + "\n".join(f"- {p['product_name']}: {np.reason_of(p)}" for p in jelly) + "\nAnh/chị lấy loại nào ạ?", jelly)
    if _LINE_PRICE_RE.search(n) and len(n.split()) <= 9 and (hit := [p for p in shown if np.product_line(p) in np._lines_in(n)]) and len(hit) == 1 and len(shown) > 1 and not np._hits(np._KIND_RES, n):
        return _say("need_price", f"Dạ {hit[0]['product_name']} giá {np._per_unit(hit[0])} ạ. Anh/chị lấy mấy {np._LABEL[np.product_kind(hit[0])]} ạ?", hit)
    if _WHICH_RE.search(n) and len(shown) >= 2 and not np._lines_in(n) and np._amounts(n, n) == (None, None) and len({p["price_vnd"] for p in shown[:2]}) == 2:
        a, b = sorted(shown[:2], key=lambda p: int(p["price_vnd"]))
        return _say("need_which", f"Dạ muốn tiết kiệm thì lấy {a['product_name']} ({np._per_unit(a)}); muốn loại {np.brief_reason(b)} thì lấy {b['product_name']} ({np._per_unit(b)}) ạ. Anh/chị chọn mẫu nào ạ?", [a, b])
    if _FLAVOR_ASK_RE.search(n) and any(np.product_line(p) == "nuoc_yen" for p in shown):
        drinks = [p for p in catalog.products if np.product_line(p) == "nuoc_yen"]
        name = lambda p: re.sub(r"^.*\((?:Vị )?|\)\s*$", "", str(p["product_name"]))  # noqa: E731
        have, out = [p for p in drinks if p.get("in_stock")], [p for p in drinks if not p.get("in_stock")]
        gone = f", vị {', '.join(name(p) for p in out)} đang tạm hết" if out else ""
        return _say("need_flavors", f"Dạ Baby Joy có vị {', '.join(name(p) for p in have)}, giá {fmt_vnd(int(have[0]['price_vnd']))}/hộp{gone} ạ. Anh/chị lấy vị nào ạ?", have)
    if _CHEAPEST_RE.match(n) and len(shown) >= 2:
        pool = [p for p in (np._candidates(old, catalog) if old.get("lines") is not None else shown) if not old.get("gift") or np.product_kind(p) == np.product_kind(shown[0])] or shown
        p = min(pool, key=lambda x: int(x["price_vnd"]))
        return _say("need_cheapest", f"Dạ rẻ nhất là {p['product_name']}, giá {np._per_unit(p)} ạ. Anh/chị lấy mấy {np._LABEL[np.product_kind(p)]} ạ?", [p])
    if len(shown) >= 2 and re.search(r"\b(?:sang|cao cap|xin|dat|dep) nhat (?:\w+ )?(?:trong|may cai|cac mau|do\b)|^(?:cai|loai|mau|hop) nao (?:sang|cao cap|xin|dat) nhat", n):
        p = max(shown, key=lambda x: int(x["price_vnd"]))
        return _say("need_top", f"Dạ cao cấp nhất trong các mẫu vừa rồi là {p['product_name']}, giá {np._per_unit(p)} ({np.brief_reason(p)}) ạ. Anh/chị lấy mấy {np._LABEL[np.product_kind(p)]} ạ?", [p])
    if (old.get("who") == "be" or lines <= {"tre_em", "sua_yen"}) and re.match(r"^(?:(?:the|vay|ma|be|chau|uong|dung|an) )*(?:moi )?ngay (?:\w+ )?may (?:lan|bua|cu)\b", n):
        guide = _stock(catalog, "tre_em", "hu")[-1]
        return _say("need_dose", f"Dạ {str(guide.get('usage_guide') or '').strip().rstrip('.')} ạ.", [guide])
    if len(shown) == 3 and re.match(r"^(?:(?:thoi|vay|cho|em|anh|chi|minh) )*(?:lay|chon|xem) (?:cai|loai|mau|hop|mon) (?:o )?(?:giua|chinh giua)\b", n):
        p = shown[1]
        return _say("need_middle", f"Dạ mẫu giữa là {p['product_name']}, giá {np._per_unit(p)} ạ. Anh/chị lấy mấy {np._LABEL[np.product_kind(p)]} ạ?", [p])
    if _LONG_USE_RE.match(n) and np.product_line(shown[0]) in (*np._ADULT_YEN, "tre_em", "sua_yen") and (guide := str(shown[0].get("usage_guide") or "").strip().rstrip(".")):
        return _say("need_dose", f"Dạ dùng hằng ngày được ạ. {guide}.", shown[:1])
    if (m := _TIMES_RE.match(n)) and 1 < _num(m[1]) <= 50:
        q = _num(m[1])
        return _say("need_times", "Dạ giá niêm yết, chưa trừ ưu đãi:\n" + "\n".join(_qty_row(p, q) for p in shown[:3]) + "\nAnh/chị lấy mẫu nào để em tính ưu đãi ạ?", shown[:3])
    if _PICKY_RE.search(n) and not re.search(r"\b(?:thuoc|chua)\b", n) and any(np.product_line(p) in ("tre_em", "sua_yen") for p in shown):
        jars = [p for p in shown if np.product_line(p) in ("tre_em", "sua_yen") and np.product_kind(p) == "hu"][:3]
        if jars:
            return _say("need_picky", "Dạ bé kén ăn thì anh/chị lấy 1 hũ cho bé thử vị trước ạ:\n" + "\n".join(np._row(p, 1) for p in jars) + "\nAnh/chị lấy loại nào ạ?", jars)
    named = np._lines_in(re.sub(r"\bkhong duong\b", "isomalt", n))
    if _DIFF_LINE_RE.search(n) and len(named) == 1 and named[0] in np._ADULT_YEN and re.search(r"\b(?:loai|dong|cai|mau|hu|hop) (?:do|nay|kia|ay)\b", n):
        others = [p for p in shown if np.product_line(p) in np._ADULT_YEN and np.product_line(p) != named[0]]
        kind = np.product_kind(others[0]) if others else "hu"
        base = next((p for p in shown if np.product_line(p) == named[0] and np.product_kind(p) == kind), None) or next(iter(_stock(catalog, named[0], kind)), None)
        if others and base:
            rows = [base, *others[:2]]
            return _say("need_vs", "Dạ khác nhau ở thành phần ạ:\n" + "\n".join(np._row(p, 1, full=True) for p in rows) + "\nAnh/chị thích mẫu nào ạ?", rows)
    return None


def answer_situation(message: str, n: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """None: câu này để need_picker và các lớp khác trả lời."""
    n = re.sub(rf"\b{_COUNT} nhan vien\b", r"\1 nguoi", n)  # "quà cho 8 nhân viên": người nhận quà, không phải xin gặp nhân viên
    if (ans := _follow_up(n, ctx, catalog)) is not None:
        return ans
    if np._NOT_MINE_RE.search(n) or np._ORDER_RE.search(n) and not _ANY_BOX_RE.match(n) or np._CONTACT_RE.search(n) or len(n.split()) > 40:
        return None
    if _VEGAN_YEN_RE.search(n):
        picks = _stock(catalog, "rong_nho")[:1] + _stock(catalog, "thach", "hop")[:1]
        ctx["need"] = {**np.read_need(message), "who": "chay", "lines": [], "shown": [[str(p["product_code"]), 1] for p in picks]}
        return _say("need_vegan_yen", "Dạ yến chưng làm từ tổ yến nên không phải món chay ạ. Người ăn chay thì hợp:\n" + "\n".join(np._row(p, 1) for p in picks) + "\nAnh/chị thích món nào ạ?", picks)
    low, high = np._amounts(message, n)
    need = np.read_need(message)
    kid = need["who"] == "be" or (ctx.get("need") or {}).get("who") == "be" or bool(re.search(r"\b(?:be|chau|con nho|em be)\b", n))
    if need["age"] is not None and need["age"] < 1 or need["who"] == "bau" or need["allergy"]:
        return None

    def keep(items: list[dict[str, Any]], **extra: Any) -> None:
        ctx["need"] = {**need, **extra, "shown": [[str(p["product_code"]), 1] for p in items]}

    # "Cho 1 hộp yến": chưa nói loại nào thì đưa đúng quy cách đó để chọn
    if m := _ANY_BOX_RE.match(n):
        kind = "hop" if m[1] == "hop" else m[1]
        picks = [p for x in ("duong_phen", "khong_duong", "tu_vi") for p in _stock(catalog, x, kind)[:1]]
        if picks:
            keep(picks, lines=[], kinds=[kind], gift=kind == "hop")
            return _say("need_which_box", f"Dạ {np._LABEL[kind]} yến bên em có:\n" + "\n".join(np._row(p, 1) for p in picks) + "\nAnh/chị lấy loại nào ạ?", picks)
    # "Tứ vị với đông trùng loại nào bổ hơn": nêu khác nhau theo thành phần, không nói loại nào bổ hơn
    two = [x for x in np._lines_in(n) if x in np._ADULT_YEN]
    if len(two) == 2 and _BETTER_RE.search(n) and not high and not low:
        rows = [p for x in two for p in _stock(catalog, x, "hu")[:1]]
        if len(rows) == 2:
            keep(rows, lines=two)
            return _say("need_vs", "Dạ hai loại khác nhau ở thành phần ạ:\n" + "\n".join(np._row(p, 1, full=True) for p in rows) + "\nAnh/chị thích loại nào ạ?", rows)

    # Mua cho bé và người kiêng đường trong cùng một câu: mỗi người một dòng riêng
    if kid and _SICK_RE.search(n) and re.search(r"\b(?:ong|ba|me|bo|cha|ma|noi|ngoai)\b", n) and not need["lines"]:
        a, b = (_stock(catalog, "tre_em", "loc") or _stock(catalog, "tre_em", "hu"))[0], _stock(catalog, "khong_duong", "hu")[0]
        qa, qb = 1, 6
        if high:
            if int(a["price_vnd"]) + int(b["price_vnd"]) > high:
                a, qa = _stock(catalog, "tre_em", "hu")[0], 2
            qb = min(12, max(1, (high - int(a["price_vnd"]) * qa) // int(b["price_vnd"])))
        total = int(a["price_vnd"]) * qa + int(b["price_vnd"]) * qb
        if not high or total <= high:
            keep([a, b])
            return _say("need_two_people", f"Dạ em chia thế này ạ:\n- Cho bé: {_qty_row(a, qa)[2:]}\n- Cho người kiêng đường: {_qty_row(b, qb)[2:]}\nTổng {fmt_vnd(total)}. Người đang điều trị thì hỏi thêm bác sĩ trước khi dùng. Anh/chị lấy như vậy không ạ?", [a, b])

    # "Mỗi người một hộp, tổng tầm 600": chia đều tiền rồi mới chọn mẫu
    many = _PEOPLE_RE.search(n)
    whole = many and _num(many[1]) >= 3 and need["gift"] and not _EACH_RE.search(n) and re.search(r"\b(?:ngan sach|tong|co)\b", n)  # "ngân sách 2 triệu, quà cho 8 nhân viên"
    if high and (whole or _EACH_RE.search(n) and re.search(r"\b(?:tong|het|ca thay|tat ca|gom lai)\b", n)):
        people = _num(many[1]) if many else 2 if re.search(r"\b(?:ba (?:ma|me)|bo me|cha me|ong ba)\b", n) else 0
        if 2 <= people <= 20:
            share = high // people
            each = {**need, "low": None, "high": share, "gift": True, "kinds": need["kinds"] or ["hop"], "want": None, "single": False}
            picks = [p for p, _ in np.choose(each, catalog)]
            if picks:
                keep(picks, low=None, high=share, gift=True, kinds=each["kinds"])
                return _say("need_share", f"Dạ {people} phần, tổng trong {fmt_vnd(high)} thì có:\n" + "\n".join(_qty_row(p, people) for p in picks) + "\nAnh/chị thích mẫu nào ạ?", picks)

    # Mới ốm dậy: dòng đông trùng, có nêu số tiền thì chỉ đưa mẫu vừa tiền
    if _RECOVER_RE.search(n) and not re.search(r"\b(?:mo xong|moi mo|vua mo|phau thuat)\b", n) and not kid and not need["gift"] and not need["lines"] and not _SICK_RE.search(n):
        picks = [p for kind in ("hu", "loc") for p in _stock(catalog, "dong_trung", kind)[:1] if not high or int(p["price_vnd"]) <= high]
        if need["kinds"] == ["hu"]:  # chỉ muốn hũ lẻ dùng thử: thêm hũ đường phèn cho dễ uống
            picks = [p for p in picks if np.product_kind(p) == "hu"] + [p for p in _stock(catalog, "duong_phen", "hu") if "dtnest" in np.normalize_vn(str(p["product_name"]))][:1]
        if picks:
            keep(picks, lines=["dong_trung"])
            pct = re.search(r"\((\d{2})%\)", str(picks[0].get("ingredients") or ""))
            head = f"Dạ người mới ốm dậy thì hợp yến đông trùng hạ thảo{f' ({pct[1]}% tổ yến)' if pct else ''} ạ:"
            rows = "\n".join(f"- {p['product_name']}: {np._per_unit(p)}" for p in picks)
            return _say("need_recover", f"{head}\n{rows}\nĐang uống thuốc thì hỏi bác sĩ trước khi dùng. {'Anh/chị lấy loại nào ạ?' if need['kinds'] == ['hu'] else 'Anh/chị lấy hũ lẻ dùng thử hay lốc 6 hũ ạ?'}", picks)

    # Có số tiền và mua để dùng hằng ngày: nói luôn mua được mấy hũ
    if high and (_DAILY_RE.search(n) and not need["kinds"] or _HOW_MANY_RE.search(n) and not ((ctx.get("need") or {}).get("shown"))) and not kid and not need["gift"] and set(need["kinds"]) <= {"hu"} and set(need["lines"]) <= {*np._ADULT_YEN} and high <= 1_000_000:
        lines = need["lines"] or (["khong_duong"] if _SICK_RE.search(n) else ["duong_phen", "khong_duong"])
        jars = [p for x in lines if x in np._ADULT_YEN for p in _stock(catalog, x, "hu")[:1] if int(p["price_vnd"]) <= high]
        if jars:
            keep(jars)
            tail_q = (
                f"\nAnh/chị muốn đặt {high // int(jars[0]['price_vnd'])} hũ này không ạ?"
                if len(jars) == 1
                else "\nAnh/chị thích loại nào ạ?"
            )
            return _say("need_daily", f"Dạ {fmt_vnd(high)} mua hũ lẻ thì được:\n" + "\n".join(_qty_row(p, high // int(p["price_vnd"])) for p in jars[:3]) + tail_q, jars)

    # Dịp cần quà mà chưa nêu tiền: đưa hộp quà, không đưa hũ lẻ
    if _GIFT_DAY_RE.search(n) and not high and not low and not kid and not need["lines"] and not need["kinds"] and re.search(r"\b(?:mua|tang|bieu|chon|qua|goi y|tu van)\b", n):
        picks = [p for p, _ in np.choose({**need, "gift": True, "kinds": ["hop"], "lines": ["duong_phen", "khong_duong", "tu_vi"], "high": 400_000}, catalog)]
        if picks:
            keep(picks, gift=True, kinds=["hop"])
            return _say("need_gift_day", "Dạ làm quà thì có hộp quà 6 hũ ạ:\n" + "\n".join(np._row(p, 1) for p in picks) + "\nAnh/chị thích mẫu nào ạ?", picks)
    return None
