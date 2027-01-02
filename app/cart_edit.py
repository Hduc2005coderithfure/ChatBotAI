"""Luồng 4: đọc câu sửa giỏ (đổi vị, đổi loại, bỏ rồi lấy món khác, nhiều việc trong một câu) và các câu đọc lại đơn.

Chỉ nhận khi hiểu hết mọi chữ trong câu; còn chữ lạ thì trả None cho lớp sau, không sửa giỏ nửa vời.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from app.catalog_lookup import CatalogStore, normalize_vn
from app.followup_answers import product_kind, sibling_products, talk_norm
from app.need_picker import product_line

_FLAVOR = r"dau|xoai|vai|dua luoi|viet quat"
_BRAND = {"khanest": "khanest", "kha nest": "khanest", "dtnest": "dtnest", "dt nest": "dtnest", "okinawa": "okinawa", "khasea": "khasea", "baby joy": "baby joy"}
_LINE = (  # xét theo thứ tự: tên dài trước
    ("nuoc_yen", r"nuoc trai cay(?: yen sao)?(?: rong nho)?"), ("sua_yen", r"sua yen"), ("tre_em", r"(?:yen )?(?:cho |danh cho )?(?:tre em|em be|be)"),
    ("che", r"che(?: to)?(?: yen)?"), ("khong_duong", r"khong duong|isomalt"), ("dong_trung", r"dong trung(?: ha thao)?"), ("tu_vi", r"(?:duong phen )?tu vi"),
    ("duong_phen", r"duong phen"), ("thach_mem", r"thach mem(?: rong nho)?"), ("thach", r"thach(?: thanh)?(?: rong nho)?"), ("rong_nho", r"rong nho(?: tach nuoc)?"),
)
_KIND = (("hop", r"hop(?: qua)?"), ("loc", r"loc"), ("khay", r"khay(?: mang co)?"), ("hu", r"hu(?: le| roi)?"), ("goi", r"goi(?: zip)?|zip"), ("tui", r"tui(?: luoi)?|bich"), ("chen", r"chen"), ("tho", r"tho"))
_UNIT = r"hu|hop(?: qua)?|loc|khay|goi|tui|bich|chen|phan|cai"
_TOKEN = (("500gr", r"(?:500|nua) ?(?:gr|gram|gam|g|ky|kg)|nua ky"), ("1000gr", r"1000 ?(?:gr|gram|gam|g)|1 ?(?:kg|ky|ki)"), ("240gr", r"240 ?(?:gr|gram|gam|g)|12 goi"), ("100g", r"100 ?(?:gr|gram|gam|g)"), ("5 goi", r"5 goi"), ("premium", r"premium"), ("canxi", r"canxi"), ("taurine", r"taurine(?: (?:va )?lysine)?|lysine"), ("ngu vi", r"ngu vi"))
_FILLER = set(
    "da vang ok oke uh u um shop oi em e anh a chi c minh m mk tui toi ban nha nhe nhen nghen nghe ne hen di giup gium dum ho cho luon thoi lai ra cai mon loai vi dong hang hieu "
    "le tien the san nhan di do nay ay kia la thi ma voi va roi nua dung chi duoc xin y dinh muon can lay yen chung 70ml giup gui co the con".split()
)
_NUM = {"mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6}


@dataclass(frozen=True)
class CartEdit:
    ops: tuple[tuple[str, str, int | None], ...]
    note: str = ""


@dataclass
class _Said:
    line: str | None
    kind: str | None
    brand: str | None
    tokens: tuple[str, ...]
    qty: int | None
    rest: str

    @property
    def named(self) -> bool:
        return bool(self.line or self.kind or self.brand or self.tokens)


def _name(p: dict[str, Any]) -> str:
    return normalize_vn(str(p["product_name"]))


def _read(text: str) -> _Said:
    """Tách một cụm nói về món thành dòng, quy cách, hãng, vị/cỡ, số lượng; chữ không hiểu để ở rest."""
    t = f" {text} "
    tokens: list[str] = []
    qty = None
    t = re.sub(r"\b(?:di shop )?cho (?:no )?(?:re|dep|gon|tien|chac|lich su|sang)(?: hon)?\b", " ", t)  # lý do đổi, không phải tên món
    for key, pat in (("hop 2 che", r"hop (?:qua )?(?:2|hai) (?:chen )?(?:che yen|che|chen)(?: cao cap)?"), ("4 chen", r"hop (?:qua )?(?:che yen |che )?(?:cao cap )?(?:4|bon) chen(?: che yen| che)?(?: cao cap)?")):
        t, hit = re.subn(rf"\b{pat}\b", " hop che ", t)
        if hit:
            tokens.append(key)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\b(loc|khay|hop qua|hop|loai) (?:(\w+ \w+|\w+) )?(?:6|sau|4) hu\b", lambda m: f"{m[1]} {m[2] or ''} ", t)
    if m := re.search(rf"\b(\d{{1,2}}|{'|'.join(_NUM)}) ({_UNIT})\b(?! zip \d)", t):
        if not (m[2] == "goi" and m[1] in ("5", "12") and re.search(r"\bhop\b", t[: m.start()])):
            qty = int(m[1]) if m[1].isdigit() else _NUM[m[1]]
            t = t[: m.start()] + f" {'' if m[2] in ('phan', 'cai') else m[2]} " + t[m.end():]
            t = re.sub(r"\s+", " ", t)
    for key, pat in _TOKEN:
        t, hit = re.subn(rf"\b(?:{pat})\b", " ", t)
        if hit:
            tokens.append(key)
    brand = None
    for word, key in _BRAND.items():
        t, hit = re.subn(rf"\b{word}\b", " ", t)
        brand = brand or (key if hit else None)
    for m in re.finditer(rf"\b({_FLAVOR})\b", t):
        tokens.append(f"vi {m[1]}")
    t = re.sub(rf"\b(?:{_FLAVOR})\b", " ", t)
    line = None
    for key, pat in _LINE:
        if m := re.search(rf"\b(?:{pat})\b", t):
            line = line or key
            t = t[: m.start()] + " " + t[m.end():]
            if key == "che" and re.search(r"\brong nho\b", t):
                tokens.append("che yen rong nho")
                t = re.sub(r"\brong nho\b", " ", t)
            break
    kind = None
    for key, pat in _KIND:
        t, hit = re.subn(rf"\b(?:{pat})\b", " ", t)
        kind = kind or (key if hit else None)
    if qty is None and (m := re.search(r"\b(\d{1,2})\b", t)):
        qty = int(m[1])
        t = t[: m.start()] + " " + t[m.end():]
    return _Said(line, kind, brand, tuple(dict.fromkeys(tokens)), qty, " ".join(w for w in t.split() if w not in _FILLER))


def _fits(p: dict[str, Any], line: str | None, kind: str | None, brand: str | None, tokens: tuple[str, ...]) -> bool:
    name = _name(p)
    return (not line or product_line(p) == line) and (not kind or product_kind(p) == kind) and (not brand or name.startswith(brand)) and all(t in name for t in tokens)


def _in_cart(said: _Said, cart: list[dict[str, Any]]) -> dict[str, Any] | None:
    hits = [p for p in cart if _fits(p, said.line, said.kind, said.brand, said.tokens)] if said.named else []
    return hits[0] if len(hits) == 1 else None


def _target(old: dict[str, Any], said: _Said, catalog: CatalogStore) -> dict[str, Any] | None:
    """Món mới = món cũ thay bằng những điểm khách vừa nói; không ra đúng một món thì None."""
    if not said.named:
        return None
    line = said.line or product_line(old)
    kept = [t for t, _ in _TOKEN if t in ("canxi", "taurine") and t in _name(old)] if line == product_line(old) and not said.tokens else []
    tokens = (*said.tokens, *kept)
    if any(t.startswith("vi ") for t in tokens) and line != "nuoc_yen":
        return None
    old_brand = _name(old).split(" ")[0]
    kinds = [said.kind] if said.kind else [product_kind(old)] if not any(t in ("hop 2 che", "4 chen", "premium", "240gr", "500gr", "1000gr", "5 goi") for t in said.tokens) else [None]
    for brand in [said.brand] if said.brand else [old_brand, None]:
        hits = [p for p in catalog.products if p is not old and p["product_code"] != old["product_code"] and _fits(p, line, kinds[0], brand, tokens)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None
    if not said.kind and kinds[0] in ("loc", "khay"):  # dòng mới không có lốc/khay (yến không đường): lấy hộp quà 6 hũ (duc duyệt câu 34)
        hits = [p for p in catalog.products if p.get("in_stock") and _fits(p, line, "hop", said.brand, tokens)]
        return hits[0] if len(hits) == 1 else None
    return None


_OTHER_PACK_RE = re.compile(r"^(?:(?:mà|à|ờ|ý|hay|thế|vậy|chị|anh|em|mình) )*(?:thôi|đổi ý|hay là)[, ]*(?:cho (?:chị|anh|em|mình) )?(?:lấy|qua|chuyển|đổi)(?: sang| qua| thành)? (lốc|khay|hộp quà|hũ lẻ)\b(?! (?:yến|của|dtnest|khanest|rong|thạch|chè|nào))", re.IGNORECASE)


def _clauses(message: str) -> list[str] | None:
    raw = unicodedata.normalize("NFC", message or "").lower()
    if "?" in raw or re.search(r"\d{8,}|\d[.,]\d|\bđôi\b", raw):
        return None
    raw = re.sub(r"[,;.]?\s*(?:mà\s+)?(?:nếu|lỡ|ma neu|neu|lo)\s+(?:\w+\s+)?(?:không có|hết|khong co|het)(?:\s+(?:hàng|hang))?\s*(?:thì|thi|,)", " neuhet ", raw)
    raw = re.sub(r"\b(?:rồi|với lại|nhưng|đồng thời)\b|\bcòn (?=(?!lại|đúng|có|mỗi|\d|một|hai|ba|bốn|năm|sáu)\S)|\b(?:và|với) (?=[^,;.]*\b(?:còn|lấy|bỏ|đổi|thêm|bớt)\b)", " ; ", raw)
    parts = [re.sub(r"\s+", " ", normalize_vn(re.sub(r"[^\w\s]", " ", x))).strip() for x in re.split(r"[,;.\n+]", raw)]
    return [re.sub(r"\b(?:hop|tui|loc|khay|hu) nha\b", lambda m: m[0][:-4], x) for x in parts if x and x != "con"] or None


_UNIT_VI = r"(?:hũ|hộp|lốc|khay|gói|túi|chén|thố|phần|cái)"


def plain_cart_talk(message: str, draft: dict[str, Any] | None) -> str | None:
    """Khách đang có giỏ, nói tắt hoặc nói vòng: đưa về câu sửa giỏ chuẩn mà các lớp sau đã đọc đúng. None: để nguyên câu."""
    items = (draft or {}).get("items") or []
    raw = re.sub(r"(?:[\s,.!]|\b(?:nha|nhé|nhe|ạ|em|shop|giúp (?:anh|chị|mình|em)|đi)\b)+$", "", unicodedata.normalize("NFC", message or "").strip(), flags=re.IGNORECASE)
    if not items or not raw or "?" in raw or len(raw) > 70 or re.search(r"\d{6,}", raw):
        return None
    if m := re.fullmatch(rf"(?:(?:thôi|à|ừ|không|ko) ?,? ?)*(?:vẫn|cứ|giữ)(?: (?:giữ|nguyên|lấy|là|để))* (\d{{1,2}})(?: {_UNIT_VI})?(?: (?:thôi|như cũ|như vậy))*", raw, re.IGNORECASE):
        return "giữ nguyên đơn" if any(int(i["qty"]) == int(m[1]) for i in items) else None
    if len(items) == 1 and (m := re.fullmatch(rf"(?:(?:thôi|à|hay|vậy) ?,? ?)*lấy (?:cái |loại )?({_UNIT_VI})? ?(?:lớn|nhỏ|to|bé)(?: hơn)?( [^,.]+)?", raw, re.IGNORECASE)):
        return f"đổi sang {(m[1] or '').strip()}{m[2]}" if m[2] and re.search(r"\d", m[2]) else None  # đang có hộp 5 gói, "lấy hộp lớn 12 gói đi": đổi cỡ, không phải mua thêm
    if re.fullmatch(r"(?:không|ko|thôi)(?: cần| thêm)*[, ]+(?:(?:cứ|vẫn|em) )*(?:giữ|để)(?: (?:nguyên|như|cũ|vậy|y|đơn|lúc nãy))+", raw, re.IGNORECASE):
        return "giữ nguyên đơn"
    if m := re.fullmatch(rf"(?:cho|để|lấy) (\d{{1,2}}|một|hai|ba) ({_UNIT_VI})( [^,.]+?)? (?:thành|sang|qua) ([^,.]+)", raw, re.IGNORECASE):
        return f"đổi {m[1]} {m[2]}{m[3] or ''} sang {m[4]}"
    if m := re.fullmatch(r"(?:(?:thôi|à|vậy) ?,? ?)*(?:tất cả|toàn bộ|hết) (?:đều )?(?:lấy|đổi|qua|sang|thành|đổi sang|chuyển sang) ([^,.\d]+?)(?: hết| luôn| thôi)*", raw, re.IGNORECASE):
        return f"đổi hết sang {m[1]}"
    if m := re.fullmatch(r"(?:(?:thôi|à) ?,? ?)*((?:bỏ|xóa|xoá) [^,.\d]+?)(?: luôn| hết| thôi| ra)+", raw, re.IGNORECASE):
        return m[1] if re.search(r"\b(?:yến|thạch|rong|chè|nước|sữa|joy|hộp|lốc|khay|hũ|gói|túi)\b", m[1], re.IGNORECASE) else None
    return None


def confirm_less(message: str, draft: dict[str, Any] | None) -> str | None:
    """"Thôi bớt lại 1 hộp thôi" khi giỏ có 2: có thể là còn 1, cũng có thể là bớt đi 1 – sửa còn 1 rồi hỏi lại cho chắc (duc duyệt câu 35)."""
    items = (draft or {}).get("items") or []
    m = re.search(rf"\b(?:bớt|giảm)(?: lại| xuống)?(?: còn| chỉ còn)? (\d{{1,2}}|một) ({_UNIT_VI}) thôi\b", unicodedata.normalize("NFC", message or ""), re.IGNORECASE)
    if not m or len(items) != 1:
        return None
    return f"{m[1]} {m[2].lower()} {items[0].get('product_name')}"


def read_cart_edit(message: str, draft: dict[str, Any] | None, catalog: CatalogStore) -> CartEdit | None:
    """"Đổi vị vải sang dưa lưới, thạch còn 1 túi" -> các phép sửa giỏ; không chắc từng chữ thì None."""
    items = (draft or {}).get("items") or []
    have = {str(i["product_code"]): int(i["qty"]) for i in items}
    cart = [p for c in have if (p := catalog.get_by_code(c))]
    if len(cart) == 1 and (pack := _OTHER_PACK_RE.match(message or "")) and "?" not in message:
        message = f"đổi sang {pack.group(1)}"  # "mà thôi lấy lốc cho dễ xách": đổi quy cách của món đang có
    parts = _clauses(message) if cart else None
    if not parts or len(message) > 260:
        return None
    after = dict(have)
    notes: list[str] = []
    sold_out: list[str] = []
    dropped: dict[str, Any] | None = None
    last: dict[str, Any] | None = None
    swaps = done = 0

    def swap(old: dict[str, Any], text: str, moved: int | None) -> bool:
        nonlocal swaps, last
        first, _, alt = text.partition("neuhet")
        said = _read(first)
        new = _target(old, said, catalog) if not said.rest else None
        if new is not None and not new.get("in_stock"):
            other = _read(re.sub(r"\b(?:thay|doi)(?: bang| sang| qua)?\b", " ", alt)) if alt.strip() else None
            spare = _target(old, other, catalog) if other and not other.rest else None
            if spare is None or not spare.get("in_stock"):
                left = [str(p["product_name"]).split("(")[-1].rstrip(")") if product_line(p) == "nuoc_yen" else str(p["product_name"]) for p in catalog.products if p.get("in_stock") and p is not old and product_line(p) == product_line(new) and product_kind(p) == product_kind(new)]
                sold_out.append(f"{new['product_name']} đang tạm hết hàng ạ." + (f" Bên em có {', '.join(left[:4])}." if left else ""))
                return False
            notes.append(f"{new['product_name']} đang tạm hết hàng nên em lấy {spare['product_name']} ạ.")
            new, said = spare, other
        if new is None:
            return False
        if not said.qty and product_line(new) == product_line(old) and {product_kind(old), product_kind(new)} & {"hu"} and product_kind(old) != product_kind(new):
            return False  # "6 hũ đổi sang lốc": lớp quy đổi hũ ra lốc tính số lượng
        o, c, had = str(old["product_code"]), str(new["product_code"]), have[str(old["product_code"])]
        some = moved if moved and moved < had else None
        after[o] = had - some if some else 0
        if said.qty and c in after and after[c] > 0 and not re.search(r"\b(?:them|nua)\b", first):
            after[c] = said.qty  # "bỏ rong nho, đổi sang lấy 3 hộp quà tứ vị" khi giỏ đã có 1 -> gán thành 3, không cộng thành 4
        else:
            after[c] = after.get(c, 0) + (said.qty or some or had)
        last, swaps = new, swaps + 1
        return True

    for part in parts:
        if m := re.fullmatch(r"(.*?)\b(?:doi|thay|chuyen)\b(.*?)\b(?:sang|qua(?! tang| bieu)|thanh|bang)\b(.+)", re.sub(r"\bthach thanh\b", "thach", part.replace("hop qua", "hopqua"))):
            lead, a, b = (x.replace("hopqua", "hop qua").strip() for x in m.groups())
            said = _read(f"{lead} {a}")
            if said.rest:
                return None
            old = _in_cart(said, cart)
            if old is None and not said.named:
                options = [p for p in cart if after.get(str(p["product_code"])) and _target(p, _read(b.partition("neuhet")[0]), catalog)]
                old = dropped or (options[0] if len(options) == 1 else None)
            if old is None or not after.get(str(old["product_code"]), 0) and old is not dropped or not swap(old, b, said.qty):
                return CartEdit((), sold_out[0]) if sold_out else None
            dropped, done = None, done + 1
            continue
        if re.search(r"\b(?:bo|khong lay|khong mua|thoi khong)\b", part) and not re.search(r"\b(?:bo (?:vao|trong|them|ngoai))\b", part):
            said = _read(re.sub(r"\b(?:bo|khong lay|khong mua|thoi khong)\b", " ", part))
            old = _in_cart(said, cart)
            if said.rest or old is None or said.qty and said.qty != have[str(old["product_code"])]:
                return None
            after[str(old["product_code"])], dropped, done = 0, old, done + 1
            continue
        if dropped is not None and re.search(r"\b(?:lay|muon|thay|doi|cho)\b", part):
            full = _read(part)
            if len(parts) == 2 and full.line and full.kind and full.qty:
                return None  # "bỏ hộp quà, lấy 2 hũ đường phèn": món mới nói đủ tên, lớp đặt hàng đã đọc được
            took = re.sub(r"\b(?:thay(?: bang| vao| the)?|doi(?: sang| qua)?)\b", " ", part, count=1) if "neuhet" not in part.split("thay")[0] else part
            if swap(dropped, took, None):
                dropped, done = None, done + 1
                continue
        if re.search(r"\bneuhet\b", part):
            return None
        adding, less = re.search(r"\bthem\b", part), re.search(r"\b(?:rut|bot|giam)\b(?! (?:con|xuong))", part)
        said = _read(re.sub(r"\b(?:them|rut|bot|giam|con|xuong|chi lay|lay)\b", " ", part))
        if said.rest or not said.qty:
            return None
        item = _in_cart(said, [*cart, *([last] if last else [])]) if said.named else last
        if item is None and last is not None and _fits(last, said.line, said.kind, said.brand, said.tokens):
            item = last
        if item is None and adding:
            fresh = [p for p in catalog.products if p.get("in_stock") and _fits(p, said.line, said.kind, said.brand, said.tokens)] if said.line else []
            item = fresh[0] if len(fresh) == 1 else None
        if item is None or not adding and str(item["product_code"]) not in after or not re.search(r"\b(?:con|lay|xuong|chi|them|rut|bot|giam|dung)\b", part):
            return None
        code = str(item["product_code"])
        now = after.get(code, 0)
        after[code] = now + said.qty if adding else now - said.qty if less else said.qty
        if after[code] < 1:
            return None
        last, done = item, done + 1
    if not swaps and done < 2 or after == have or not any(after.values()):
        return None
    ops = [("remove", c, None) for c in have if not after.get(c)] + [("set", c, q) for c, q in after.items() if q and q != have.get(c)]
    return CartEdit(tuple(ops), " ".join(notes))


_PACK = r"(hu|hop qua|hop|loc|khay|goi|tui|chen)"
_COUNT = r"(\d{1,2}|mot|hai|ba|bon|nam|sau)"
_PACK_FIX_RES = (  # "2 hũ không phải 2 khay" / "không phải 2 khay mà là 2 hũ"
    re.compile(rf"(?P<lead>.*?)\b{_COUNT.replace('(', '(?P<qty>', 1)} {_PACK.replace('(', '(?P<new>', 1)}(?: (?:le|thoi|ma|nha|nhe|a|em|shop))* (?:chu |ma )?(?:khong|dung) (?:phai |lay )?(?:la )?(?:{_COUNT} )?{_PACK.replace('(', '(?P<old>', 1)}(?P<tail>.*)"),
    re.compile(rf"(?P<lead>.*?)\b(?:khong|dung) (?:phai |lay )?(?:la )?(?:{_COUNT} )?{_PACK.replace('(', '(?P<old>', 1)}(?: (?:dau|nha|nhe|em|shop))* (?:ma |la |lay |anh |chi |em )*{_COUNT.replace('(', '(?P<qty>', 1)} {_PACK.replace('(', '(?P<new>', 1)}(?P<tail>.*)"),
)
_PACK_DROP_RE = re.compile(rf"(?P<lead>.*?)\b(?:bo|huy|xoa) (?:cai |mon |don |hang )*(?:{_COUNT.replace('(', '(?P<qty>', 1)} )?{_PACK.replace('(', '(?P<old>', 1)}(?P<tail>.*)")
_ORDER_WORDS = re.compile(r"\b(?:co|chot|dat|mua|don|le|roi|phai|khong|vay|a)\b")


def _only_filler(text: str) -> bool:
    said = _read(_ORDER_WORDS.sub(" ", text))
    return not said.rest and not said.named and said.qty is None


def _kind(word: str) -> str:
    return "hop" if word == "hop qua" else word


def _same_in(old: dict[str, Any], kind: str, catalog: CatalogStore) -> list[dict[str, Any]]:
    """Đúng món đó ở quy cách khác; yến trẻ em có hai loại thì giữ loại Canxi/Taurine đang nói."""
    found = sibling_products(old, kind, catalog)
    kept = [t for t in ("canxi", "taurine") if t in _name(old)]
    return [p for p in found if all(t in _name(p) for t in kept)] if len(found) > 1 else found


def read_pack_fix(message: str, draft: dict[str, Any] | None, seen: str, catalog: CatalogStore) -> CartEdit | None:
    """Khách chỉ nói quy cách, không nói tên món: "lấy 2 hũ không phải 2 khay", "bỏ đơn 2 khay", hoặc đang xem khay 4 hũ mà "chốt 2 hũ"."""
    if "?" in (message or "") or len(message or "") > 120 or re.search(r"\d{6,}", message):
        return None
    n = re.sub(r"\s+", " ", re.sub(r"[^\w ]", " ", talk_norm(message))).strip()
    have = {str(i["product_code"]): int(i["qty"]) for i in (draft or {}).get("items") or []}
    cart = [p for c in have if (p := catalog.get_by_code(c))]
    for pattern in _PACK_FIX_RES if cart else ():
        m = pattern.fullmatch(n)
        if not m or _kind(m["new"]) == _kind(m["old"]) or not _only_filler(m["lead"]) or not _only_filler(m["tail"]):
            continue
        old = [p for p in cart if product_kind(p) == _kind(m["old"])]
        new = _same_in(old[0], _kind(m["new"]), catalog) if len(old) == 1 else []
        if len(new) != 1:
            return None
        qty = int(m["qty"]) if m["qty"].isdigit() else _NUM[m["qty"]]
        return CartEdit((("remove", str(old[0]["product_code"]), None), ("set", str(new[0]["product_code"]), qty)))
    if len(cart) > 1 and (m := _PACK_DROP_RE.fullmatch(n)) and _only_filler(m["lead"]) and _only_filler(m["tail"]):
        old = [p for p in cart if product_kind(p) == _kind(m["old"])]
        if len(old) != 1:
            return None
        code = str(old[0]["product_code"])
        less = (int(m["qty"]) if m["qty"].isdigit() else _NUM[m["qty"]]) if m["qty"] else have[code]
        return CartEdit((("set", code, have[code] - less),) if less < have[code] else (("remove", code, None),))
    viewing = catalog.get_by_code(seen) if seen and not cart else None
    size = re.search(r"\((\d+) hũ\)", unicodedata.normalize("NFC", str(viewing["product_name"]))) if viewing else None
    if size and re.search(r"\b(?:lay|chot|dat|mua|cho)\b", n):
        said = _read(_ORDER_WORDS.sub(" ", n))
        if said.kind == "hu" and said.qty and said.qty % int(size[1]) and not (said.rest or said.line or said.brand or said.tokens):
            new = _same_in(viewing, "hu", catalog)  # khay 4 hũ mà khách lấy 2 hũ: là hũ lẻ
            if len(new) == 1:
                return CartEdit((("set", str(new[0]["product_code"]), said.qty),))
    return None


_HALF_RE = re.compile(r"^Dạ Siêu thị DT chỉ lên đơn theo số lượng nguyên dương")


def bad_phone_note(message: str) -> str:
    """"09000051137" -> báo rõ thừa hay thiếu mấy số, để khách biết chỗ sai."""
    for m in re.finditer(r"(?<![\d.])0\d{7,12}(?!\d|\.\d)", message or ""):
        if len(m[0]) != 10:
            return f"Số {m[0]} có {len(m[0])} chữ số, {'thừa' if len(m[0]) > 10 else 'thiếu'} {abs(len(m[0]) - 10)} số ạ."
    return ""


def read_back(reply: str, message: str, note: str, note_is_new: bool, draft: dict[str, Any] | None) -> str:
    """Đọc lại đơn cho đủ: lời dặn giao hàng, SĐT sai chỗ nào; câu nửa hộp thì trả lời gọn."""
    out = str(reply or "")
    items = (draft or {}).get("items") or []
    if items and _HALF_RE.match(out):
        return "Dạ bên em chỉ lên đơn theo số lượng nguyên dương (1, 2, 3), không tách nửa hộp ạ. Giỏ em vẫn giữ như cũ, anh/chị lấy mấy phần để em sửa lại?"
    asks_phone = re.search(r"(?<![^\s])[^.\n]*cho em xin[^.\n]*số điện thoại", out)
    if asks_phone and "chưa hợp lệ" not in out and "chữ số, th" not in out and (wrong := bad_phone_note(message)):
        out = f"{out[: asks_phone.start()]}{wrong} {out[asks_phone.start():].lstrip()}"
    if note and f'"{note}"' not in out and "ghi chú giao hàng" not in out.lower() and (note_is_new or items and "Giao tới:" in out):
        line = f'Ghi chú giao hàng: "{note}".'
        at = re.search(r"\n?(?:Anh/[Cc]hị|Mình|Chị|Anh) (?:vui lòng |giúp em )?(?:kiểm tra|cho em xin)", out)
        out = f"{out[: at.start()].rstrip()}\n{line}\n{out[at.start():].lstrip()}" if at else f"{out.rstrip()}\n{line}"
    return out
