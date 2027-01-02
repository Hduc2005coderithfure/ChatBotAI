"""Luồng 3 – Gợi ý theo ngân sách / người dùng.

Chỉ chạy khi khách nêu khoảng tiền hoặc đối tượng dùng (ông bà, bé, kiêng ngọt, ăn chay, biếu sếp...) và muốn được gợi ý món.
Bước 1: đọc điều kiện lọc (tiền, đối tượng, dòng, quy cách, phần khách loại ra), chỉ lấy hàng còn.
Bước 2: đưa tối đa 3 món kèm giá và lý do lấy nguyên từ danh mục.
Bước 3: mời khách chọn 1 mẫu.
Điều kiện được nhớ sang lượt sau ("đổi trần còn 280k", "bỏ hộp quà ra").
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from app.catalog_lookup import CatalogStore, normalize_vn, spell_money
from app.curated_answers import CuratedAnswer, fmt_vnd, parse_budget
from app.followup_answers import codes_mentioned_in_reply, product_kind

_LABEL = {"hu": "hũ", "loc": "lốc", "khay": "khay", "hop": "hộp", "chen": "chén", "goi": "gói", "tui": "túi", "tho": "thố"}
_ADULT_YEN = ("khong_duong", "duong_phen", "tu_vi", "dong_trung")
_NUM = {"mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9, "muoi": 10}

# Dòng hàng khách nói ra (đã bỏ dấu)
_LINE_RES: list[tuple[str, str]] = [
    ("sua_yen", r"sua yen|yen sua|vi sua"),
    ("tre_em", r"yen (?:chung )?(?:cho )?(?:tre em|em be|be)|(?:dong|loai|mau|hu|hop) (?:rieng )?(?:cho |danh cho )?tre(?: em)?|danh (?:rieng )?cho be"),
    ("khong_duong", r"khong duong|isomalt|(?:kieng|tranh|thay|han che) (?:duong|ngot|do ngot)|duong an kieng|vi thanh"),
    ("dong_trung", r"dong trung|them vi"),
    ("tu_vi", r"tu vi|thao moc|hat sen|them vi"),
    ("duong_phen", r"duong phen|nguyen ban"),
    ("thach_mem", r"thach mem"),
    ("thach", r"thach"),
    ("che", r"che|(?:4|2|bon|hai) chen|trang mieng"),
    ("nuoc_yen", r"baby ?joy|nuoc trai cay|nuoc (?:ep )?yen"),
    ("yen_tuoi", r"yen tuoi|tho yen"),
    ("rong_nho", r"rong nho|rong bien"),
]
_KIND_RES: list[tuple[str, str]] = [
    ("hu", r"hu le|hu nho|hu roi|(?:1|2|mot|hai|vai|may) hu(?! nua)|(?<!\d )(?<!sau )(?<!bon )hu(?! thuy tinh)|ban le(?! thoi)|mua le|mau de thu|mau dung thu|dung thu|mau thu|mua thu"),
    ("loc", r"loc(?! (?:lai|giup|vai|cho|ra|theo|may|hai|2|3|ba))"),
    ("khay", r"khay"),
    ("hop", r"(?<!phu )(?<!thich )(?<!ket )(?<!truong )hop(?! (?:voi (?:nguoi|be|ong|ba|me|minh|tui|em)|y|ly|cho|nhat|hon|de|moc|gu|khau vi)\b)|(?:voi|hay|hoac|va) hop|mua bieu"),
    ("chen", r"(?<!\d )(?<!hai )(?<!bon )(?<!may )chen(?! (?:anh|hinh|vo|vao)\b)|mot chen|1 chen"),
]
_FLAVORS = {"dau": "vi dau", "dua luoi": "vi dua luoi", "xoai": "vi xoai", "vai": "vi vai", "viet quat": "vi viet quat"}
_FLAVOR_SAID = {"dau": r"dâu\b", "dua luoi": r"dưa lưới|dua luoi", "xoai": r"xoài|xoai\b", "vai": r"vải\b", "viet quat": r"việt quất|viet quat"}
_COLORS = {"đỏ": r"đỏ\b|\bmau do\b", "cam": r"(?:màu|mẫu|hộp) cam\b|\bmau cam\b", "xanh hoàng gia": r"\bxanh\b"}
_HAS = {"bot sua": "bột sữa", "canxi": "Canxi", "vitamin d3": "Vitamin D3", "lysine": "Lysine", "taurine": "Taurine", "isomalt": "Isomalt", "hat sen": "hạt sen", "tao do": "táo đỏ", "ky tu": "kỷ tử"}
_MUST = {"canxi": r"canxi|calcium", "vitamin d3": r"(?:vitamin )?d3", "taurine": r"taurine?", "lysine": r"lysine?"}

_ASK_RE = re.compile(
    r"\b(?:xem|goi y|lua|chon|tu van|gioi thieu|loc|gui|muon|can (?:mua|tim|xem|chon|mot|hai|mau|hop|hu|loc|qua)|tim|thich|(?:hai|2|3|ba) (?:mau|loai|mon|phuong an|quy cach)|vai (?:mau|loai|mon|hu|hop)|so (?:sanh )?(?:hai|vai|hop|2)|mua|bieu|nen|co (?:mau|loai|mon|hop|hu) nao|nao|co yen|cho (?:coi|minh|em|anh|chi|to|tui|xin)|lay|can (?:hop|yen|quy cach)|kiem|coi|co ban|so (?:cho|thu))\b"
)
# Câu của việc khác (sau bán, chính sách, sỉ, cam kết): không phải nhờ gợi ý món
_NOT_MINE_RE = re.compile(
    r"\b(?:ship|phi giao|voucher|ma giam|khuyen mai|uu dai|giam gia|chiet khau|(?<!bac )si|dai ly|(?<!thuc )(?<!an )vat|hoa don|in logo|nhan vien|doi tra|hoan tien|khieu nai|don (?:hang|cua|minh|do|nay)|"
    r"re nhat|dat nhat|dia chi|sdt|so dien thoai|chuyen khoan|tai khoan|thiep|loi chuc|viet tay|calo|kcal|cam ket|bao dam|dam bao|dong kiem|mo kien|nhiem cheo|hai quan|nhap canh|giay to|chung nhan|thay (?:the )?thuoc|(?:chua|khoi|tri|het) benh|tac dung|"
    r"doi thu|ben khac|cho khac|re the|dat the|mac the|gia that|gia goc|ha duong|moi giao|vua giao|mop|bep|nut|be nat|ho nap|hong|hu hong)\b"
)
# Hỏi thông tin về món (cách dùng, bảo quản, mang máy bay): chỉ là gợi ý món khi cùng câu có nêu khoảng tiền
_INFO_RE = re.compile(
    r"\b(?:bao quan|de duoc bao lau|han su dung|hsd|date|xach tay|ky gui|may bay|theo nhan|nhan ghi|huong dan|lieu|lac|muc nao|chung nao|la tu dau|tu dau|vi sao|tai sao|gia (?:bao nhieu|sao|the nao)|(?<!xem )(?<!cho )may hu|may chen|gom|la gi|khac (?:gi|nhau|cho)|"
    r"tuoi may|ngay (?:uong|dung)|uong may|dung duoc khong|bao nhieu|may thang|mot tuan|tuan may|vo tu|bao nhieu (?:gam|phan tram)|sot me|nuoc cham|xac nhan)\b"
)
_ORDER_RE = re.compile(
    r"\b(?:dat(?! (?:hon|the|nhat|qua))|chot|len don|giao (?:cho|den|toi|ve))\b|^(?:cho|lay|mua)(?: (?:cho|giup|gium|dum|em|anh|chi|minh|toi|tui|co|chu|luon)){0,3} (?:\d+|mot|hai|ba|bon|nam|sau) (?:hu|hop|loc|khay|goi|chen|tui)\b|\blay (?:luon )?(?:\d+|mot|hai|ba) (?:hu|hop|loc|khay|goi|chen|tui)\b(?! (?:la|thi|re|dat)\b)"
)
# Khách mua thật (số lượng, SĐT, nơi nhận): việc của luồng 4
_BUY_QTY_RE = re.compile(r"\b(?:mua|lay|dat(?! hon)|gui|them|can|cho)(?: \w+){0,4}? (?:\d{1,3}|mot|hai|ba|bon|nam|sau|cap|doi) (?:hu|hop|loc|khay|goi|chen|tui|tho|bich|zip)\b")
_LOOK_RE = re.compile(r"\b(?:xem|goi y|tu van|loc giup|gioi thieu|chon|lua|so|nao|mau|loai|vi|phuong an|cach|tham khao|chup thanh phan|tinh giup|may cach)\b")
_CONTACT_RE = re.compile(r"(?<!\d)0\d{8,10}(?!\d)|\b(?:gui|giao|ship|nhan)(?: \w+){0,3}? (?:\d+[a-z]?(?:/\d+)* (?!hu\b|hop\b|loc\b|khay\b|goi\b|chen\b|tui\b|mau\b|loai\b|k\b|trieu\b|nghin\b)[a-z]+ [a-z]+)")
_FOLLOW_RE = re.compile(
    r"\b(?:lua lai|xem lai|doi|chuyen|thoi|con|chi|bo|neu|giu|loc lai|gio|vay|tran|ngan sach|giam|tang|khong lay|khong thich|chap nhan|van phai|van du|chung mot)\b"
)
_DIFF_RE = re.compile(r"\b(?:lech|chenh|hon kem|cung gia|re (?:tien (?:hang )?)?hon|bot duoc|them bao nhieu so|re hon|dat hon|mac hon|hon nhau|cao hon|thap hon|venh|chenh lech|bot bao nhieu so|hon (?:\w+ ){0,4}bao nhieu)\b")

_SO_VOI_RE = re.compile(r"\bso (?:cai|goi|hop|hu|loc|khay|loai|mau|thu)\b.*\b(?:voi|va)\b")  # "so cái zip với hộp nhỏ"

_ELDER = r"ong ba|ong (?:noi|ngoai|em|minh|anh|chi|cu)|ba (?:noi|ngoai|em|minh|cu)|cha me|bo me|ba me|lon tuoi|nguoi gia|(?:cho|bieu|tham|mua cho|tang) (?:ong|ba|bo|me|cha|ma|tia|thay|co giao|cu)|bac (?:tui|toi|minh|em)|(?:cong|nha) cu|(?:me|bo|ba|cha) (?:em|minh|chi|anh|chong|vo|toi)"
_BOSS = r"sep|doi tac|cap tren|khach hang|vip"
_SICK = r"tieu duong|duong huyet|dieu tri|benh nen|huyet ap|uong thuoc"
_PREG = r"bau|mang thai|thai ky|co thai"
_EARLY_RE = re.compile(r"\b(?:bau|thai) (?:\w+ ){0,2}?(?:[1-3]|mot|hai|ba) (?:thang|tuan)\b|\b(?:3|ba) thang dau\b|\bthang (?:thu )?(?:nhat|hai|ba|[1-3])\b(?! (?:tuoi|\d))|\bnghen\b")
_ALLERGY = r"di ung"
_VEGAN = r"an chay|chay truong|thuan chay|do chay"
_GIFT = r"bieu|tang|(?:mua|lam|hop|mon|tui|goi|chuong|chon|bo|tien) qua|qua (?:bieu|tang|tet|cho|cap|cuoi|sinh nhat|tan gia)|tham|chuc tet|ghe nha|di chuc"


_NOT_MONEY = r"(?! ?(?:k\b|đ\b|đồng\b|tr\b|triệu|nghìn|ngàn|nghin|ngan|trăm|tram|ml|g\b|gr|gam|gram|%|hũ|hủ|hộp|lốc|khay|gói|túi|chén|thố|cây|phần|món|mẫu|loại|kiểu|người|bé|đứa|tuổi|tuần|tháng|ngày|năm|giờ|phút|lần|hu\b|hop\b|loc\b|goi\b|tui\b|chen\b|mon\b|mau\b|loai\b|nguoi\b|tuoi\b|thang\b|ngay\b|phan\b|t\b|th\b|\d|[.,/]\d))"
_ELDER_MARK = object()  # câu nói tới cha mẹ, ông bà theo cách gọi địa phương
_NUM_VI = {"một": "1", "mot": "1", "hai": "2", "ba": "3", "bốn": "4", "bon": "4", "năm": "5", "nam": "5", "sáu": "6", "sau": "6"}
# Cách nói miệng, tiếng địa phương -> cách nói chuẩn mà các bộ đọc phía dưới hiểu
_SAY: tuple[tuple[str, Any], ...] = (
    (r"\b(?:đc|dc|đk|đựoc)\b", "được"),
    (r"\blọc\b", "tìm"),  # bỏ dấu thì "lọc" lẫn với "lốc"
    (r"\b(?:trong |ở )?bếp\b", "ở nhà"),  # bỏ dấu thì "bếp" lẫn với "bẹp"
    (r"\bthầy u\b", "bố mẹ"), (r"^u (?=(?:nhà |bên )?(?:em|mình|tui|tôi|anh|chị)\b)", "mẹ "),
    (r"\b(?:xách|mang|đem|kiếm) quà\b", "biếu quà"),  # có dấu mới chắc là quà, "xách qua" thì không
    (r"\b(?:dạng|loại|kiểu) (?:xách |mang |đem )?(?:đi )?(?:thăm|biếu|tặng|làm quà)\b", "hộp quà biếu"),
    (r"\b(?:dạng|loại|kiểu) nhiều hũ\b", "lốc hay khay"),
    (r"\b(?:cả|nguyên) lố\b", "cả lốc"),
    (r"\b(?:ngại|khỏi|đừng|(?:chứ )?(?:không|ko|k|hông|hong|chưa)(?: (?:muốn|cần|dám))?) (?:ôm|rinh|vác|khuân)(?: (?:cả|nguyên|luôn))* (lốc|khay|hộp|thùng)\b", r"không lấy \1"),
    (r"\b(hộp(?: quà)?|lốc|khay|thố)(?: (?:đẹp|cứng|sang|xịn))? (?:phí|tốn|uổng)(?: tiền)?\b", r"không lấy \1"),
    (r"(?<!thị )(?<!shop )(?<!hàng )\b(?-i:DT)\b(?! ?nest|-)", "DTNest"), (r"\b(hũ|hộp|lốc|khay) dt\b(?! ?nest)", r"\1 DTNest"),
    (r"\b(\d{2,3}k) (?:trở |đổ |đo |do )?(?:lui|xuống dưới)\b", r"\1 đổ lại"),
    (r"\b(?:cùng lắm|cung lam)(?= \d)", "tối đa"), (r"\b(?:còn|con) (?:có|co|mỗi|moi|chỉ|chi)(?= \d{2,3}\b)", "còn"),
    (r"\b(?:kịch kim|kịch trần|kich kim|kich tran|max)(?= \d)", "tối đa"),
    (r"\b(?:cặp|đôi) (?=(?:mẫu|món|loại|hộp|hũ)\b)", "2 "), (r"\brẽ (?:qua|sang)\b", "đổi sang"),
    (r"\b(\d{2,3}) ?(tới|toi|đến|den|-|–) ?(\d{2,3})\b" + _NOT_MONEY, r"\1k \2 \3k"),
    (r"\b(?:nhà )?(?:bé|cháu|con|tụi nhỏ) (?:có|mua|đủ|dùng) (?:rồi|đủ rồi)\b", ""),
    (r"\b(?:yến sữa|yen sua)\b", "sữa yến"),
    (r"\b(\d{2,4}k) (?:tròn vo|tròn trịa|tròn|chẵn|tron vo|chan)\b", r"đúng \1"),
    (r"\b(?:nghía|soi)(?= )", "xem"), (r"\blọ\b", "hũ"), (r"\btem(?= (?:đúng|giá))", "giá"),
    (r"\b(\d{1,2})th\b", r"\1 tháng"), (r"\bnửa triệu\b", "500k"), (r"\bđổ lui\b", "đổ lại"),
    (r"\b(?:ví|ngân quỹ|khóa|khoá)(?= (?:tối đa |tầm )?\d)", "ngân sách"),
    (r"\b((?:cháu|nhóc|bé|con|cu|nhỏ)(?: \w+){0,3}? (?:tròn|mới|đủ|lên)) (\d{1,2})(?=\s*(?:[,.]|$))", r"\1 \2 tuổi"),
    (r"\b(?:bỏ|né|đừng (?:mua|lấy)|kiêng)(?: (?:loại|dòng|yến|món))* (?:đường )?phèn\b", "kiêng đường"), (r"\b(?:khong|ko|k) (?:dung|an|lay) duong phen\b", "kiêng đường"),
    (r"\b(?:né|đừng lấy|tránh|(?:không|ko|k|hong|hông)(?: (?:muốn|thích))?(?: (?:dùng|lấy|ăn|uống))?)(?: (?:loại|dòng|món|thứ|có))* đường phèn\b", "kiêng đường"),
    (r"\b(?:chán|ngán)(?= (?:loại|dòng|món|vị|hũ|hộp|cái)\b)", "không thích"),
    (r"\bnhích (?:được |lên |thêm )*(?=\d)", "tối đa "),
    (r"(?<!đường )(?<!duong )\bphèn\b", "đường phèn"),
    (r"\brong (?=(?:đóng|kiểu|dạng|trộn|với|okinawa)\b)", "rong nho "),
    (r"\b(\d{2,3}) (?:đổ lại|đổ xuống|trở xuống|trở lại)\b", r"\1k đổ lại"),
    (r"\bnửa (?:củ|triệu)\b|\bnua (?:cu|trieu)\b", "500k"),
    (r"\b(\d|một|mot|hai|ba|bốn|bon|năm|nam) (?:lít|lit|loét)\b", lambda m: f"{_NUM_VI.get(m[1].lower(), m[1])}00k"),
    (r"\b(\d|một|mot) (?:củ|cu)\b(?! (?:cải|khoai))", lambda m: f"{_NUM_VI.get(m[1].lower(), m[1])}000k"),
    (r"\b(hai|ba|bốn|năm|sáu|bảy|tám|chín) trăm(?: (?:nghìn|ngàn|k))?\b(?! (?:gam|gram|g|ml|rưỡi|\w+ mươi))", lambda m: f"{ {'bảy': 7, 'tám': 8, 'chín': 9}.get(m[1].lower()) or _NUM_VI[m[1].lower()] }00k"),
    (r"\b(\d|một|mot|hai|ba) xi\b", lambda m: f"{_NUM_VI.get(m[1].lower(), m[1])}00k"),
    (r"\b(?:tròn|tron|chẵn|chan) (?=\d{2,4} ?k\b)", "đúng "),
    (r",? (?:dưới|duoi) \d{2,4}k? (?:cũng|cung) (?:được|duoc|dc|ok)\b", ""),
    (r"\b(?:đồ rong|do rong)\b|\brong(?= (?:gói|goi|chia|tươi|hộp|hop|zip)\b)", "rong nho"),
    (r"\b(?:dòng|dong|bên|ben|hiệu|hieu|con|hàng|hang) dt\b(?! ?nest)", "dòng DTNest"),
    (r"\b(?:đừng|không lấy|bỏ|trừ|khỏi)(?: (?:hộp|loại|dòng|hàng|món|mấy|cái))*(?: riêng)? (?:cho|của) (?:trẻ(?: em| nhỏ)?|bé|con nít)\b", "không lấy yến trẻ em"),
    (r"\bngại(?: cả)? (?=hộp|lốc|khay)", "không lấy "),
    (r"\b(?:tờ|to) (\d{2,3})\b" + _NOT_MONEY, r"có \1k"),
    (r"\b(dưới|duoi|trên|tren|trần|tran|tối đa|toi da|không quá|khong qua|tầm|tam|khoảng|khoang|còn(?: đúng)?|con(?: dung)?|xuống(?: còn)?|xuong(?: con)?|ngân sách|góp|gop|dư|du|mức|muc|lên|len|trong (?:đúng|dung)) (\d{2,3})\b" + _NOT_MONEY, r"\1 \2k"),
    (r"\b(?:dư|du|góp|gop|cầm|cam|dùng|có đúng|co dung) (?=\d{2,4}k\b)", "có "),
    (r"\b(?:chị|anh|cô|chú|bác|bà|ông|mẹ|bố|ba|má|mạ|ổng|bả|thầy|nhà|em|mình|tui|tôi|lại|cứ|\w+ lại) chê\b", "không thích"),
    (r"(?<![^\W_])((?:cái |món |mấy )?(?:hộp quà|hộp|lốc|khay|thố|chè|zip|gói zip))(?: làm)? chi cho (?:phí|tốn|mệt)\b", r"không lấy \1"),
    (r"(?<![^\W_])((?:cái |món |mấy |gói )?(?:hộp quà|hộp|lốc|khay|thố|chè|zip|đông trùng|tứ vị|sữa yến))(?: \w+)? (?:thôi khỏi|thì thôi|thì khỏi|khỏi lấy|để (?:tui|tôi|mình|em|anh|chị) hỏi)\b", r"không lấy \1"),
    (r"\b(?:đừng|dung|khỏi|khoi)(?: có)?(?: \w+){0,3}? (?=(?:list |mấy |cái |món |gói )?(?:hộp|hop|lốc|loc|khay|thố|tho|chè|che|zip|đông trùng|tứ vị)\b)", "không lấy "),
    (r"\bkhông lấy (?:list|mấy|cái|món|gói) ", "không lấy "),
    (r"\b(?:bỏ|gạch|loại|gạt)(?: (?:dòng|hết|mấy|cái|loại|món))* (?:có đường|chữ đường phèn|đường phèn)(?: (?:đi|ra))?", "kiêng đường"),
    (r"\bchữ đường phèn là (?:gạt|bỏ|loại)(?: ra)?", "kiêng đường"),
    (r"\bđừng (?:gắt|đậm|ngọt quá|quá ngọt)\b", "thanh nhẹ"),
    (r"\b(?:né|cắt|bớt|ngán|kỵ|cữ|kiêng|yêu cầu không|không ăn|ko ăn|ăn ít|dang cat|cat|yeu cau ko|ne)(?: (?:đồ|chất))? (?:đường kính|đường|ngọt|duong kinh|sucrose|ngọt lịm)\b(?! phèn)", "kiêng đường"),
    (r"\b(?:loại|dòng|mẫu|yến) (?:cho người )?kiêng\b(?! (?:ngọt|đường))|\bchất ngọt ăn kiêng\b|\bchat ngot an kieng\b", "loại không đường"),
    (r"\b(?:nửa năm|nua nam|sáu tháng|sau thang)\b", "6 tháng tuổi"),
    (r"\b(\d{1,2}) ?th\b", r"\1 tháng"),
    (r"\b(?:lên|được|tròn) (ba|bốn|năm|sáu|hai)\b(?! (?:hũ|hộp|lốc|khay|gói|túi|trăm|mẫu|loại|món|tháng|tuần|mươi|miếng|muỗng|bữa|lần|ngày|năm|người|đứa|bé|cái|chén|vị|ba|bốn))", lambda m: f"{_NUM_VI[m[1].lower()]} tuổi"),
    (r"\b(?:nhóc|cu cậu|cu tí|cu tèo|cậu nhóc|bé út|tụi nhỏ|sắp nhỏ|ma đen|thôi nôi|thoi noi)\b", "bé"),
    (r"\b(?:thầy|thay|cô|co) (?:cũ|cu|chủ nhiệm|chu nhiem|giáo|giao)\b|\bcảm ơn (?:cô|thầy)\b", "biếu thầy cô giáo"),
    (r"\b(?:cha|ba|bố|má|mẹ|mạ|ông|bà|nội|ngoại) (?:tui|tớ|t|tao|mị|tau)\b|\b(?:biếu|cho|né|đem cho|mua cho) (?:nội|ngoại)\b|\b(?:nội|ngoại) (?:né|kiêng|thích|khoái|dặn)\b", _ELDER_MARK),
    (r"\b(?:coi|kiếm|dòm|ngó|nhắm|chỉ(?= (?:tui|em|mình|tớ|tôi|giúp|giùm|hộ)\b))(?= )", "xem"),
    (r"^(.*\b)(?:coi|kiem|xem) (?=(?:gium|giup|co|yen|2|hai)\b)", r"\1xem "),
)


_VEGAN_LINES = ("rong_nho", "thach", "thach_mem")
_BRANDS = ("khanest", "dtnest", "okinawa", "khasea")


def _brands_in(n: str) -> list[str]:
    t = n.replace("kha nest", "khanest").replace("dt nest", "dtnest")
    return [b for b in _BRANDS if re.search(rf"\b{b}\b", t)]


def _plain_talk(message: str) -> str:
    t = unicodedata.normalize("NFC", message or "")
    if not t.isascii():  # gõ có dấu thì "rong" đứng riêng là rong nho (không lẫn "rộng", "ròng")
        t = re.sub(r"(?i)(?<!bán )(?<!hàng )\brong\b(?! (?:nho|biển|chơi|rêu))", "rong nho", t)
    elder = False
    for pat, rep in _SAY:
        if rep is _ELDER_MARK:
            elder = bool(re.search(pat, t, flags=re.IGNORECASE))
        else:
            t = re.sub(pat, rep, t, flags=re.IGNORECASE)
    return f"{t} cho ông bà" if elder and "?" not in t[-1:] else t[:-1] + " cho ông bà?" if elder else t


def _norm(message: str) -> str:
    t = spell_money(_plain_talk(message))
    t = re.sub(r"(?i)\bdùng(?=\s*[,;.]|\s+(?:muốn|cần|lấy|thích)\b)", "xài", t)  # "gia đình dùng, muốn hai mẫu": không phải "đừng muốn"
    t = re.sub(r"(?i)\bđúng\b", "chuẩn", t)  # bỏ dấu thì "đúng" lẫn với "đừng"
    t = normalize_vn(re.sub(r"(?i)(?<!phù )(?<!thích )\bhợp\b", "phù hợp", t))
    return re.sub(r"\s+", " ", re.sub(r"\ban ?kieng\b", "an kieng", t)).strip()


def product_line(p: dict[str, Any]) -> str:
    n = normalize_vn(str(p.get("product_name") or ""))
    for key, pat in (
        ("nuoc_yen", "nuoc trai cay"), ("thach_mem", "thach mem"), ("thach", "thach thanh"), ("rong_nho", "rong nho tach nuoc"), ("che", r"che yen"),
        ("yen_tuoi", "yen tuoi"), ("sua_yen", "sua yen"), ("tre_em", "tre em"), ("khong_duong", "khong duong"), ("dong_trung", "dong trung"), ("tu_vi", "tu vi"), ("duong_phen", "duong phen"),
    ):
        if re.search(pat, n):
            return key
    return ""


def reason_of(p: dict[str, Any]) -> str:
    """Một ý ngắn để khách phân biệt, lấy nguyên từ thành phần, quy cách và mô tả trong danh mục."""
    parts, ing, line = [], normalize_vn(str(p.get("ingredients") or "")), product_line(p)
    name = normalize_vn(str(p.get("product_name") or ""))
    if product_kind(p) == "hop" and (m := re.search(r"[Hh]ộp quà (?:màu )?(đỏ|cam|xanh hoàng gia)", str(p.get("published_benefits") or ""))):
        parts.append(f"hộp màu {m.group(1)}")
    if line not in ("thach", "thach_mem", "rong_nho") and (
        m := re.search(r"tổ yến[^,;.()]{0,30}\((\d{2})%\)", str(p.get("ingredients") or ""), re.IGNORECASE)
    ):
        parts.append(f"{m.group(1)}% tổ yến")
    if line == "khong_duong":
        parts.append("ngọt bằng Isomalt, không đường kính")
    elif line == "tu_vi":
        parts.append("có hạt sen, táo đỏ, kỷ tử, nhãn nhục")
    elif line == "dong_trung":
        parts.append("có đông trùng hạ thảo")
    elif line == "duong_phen":
        parts.append("vị đường phèn")
    elif line in ("tre_em", "sua_yen"):
        if line == "sua_yen":
            parts.append("vị sữa")
        adds = [lbl for lbl in ("Taurine", "Lysine", "Canxi", "Vitamin D3") if normalize_vn(lbl) in ing]
        if adds:
            parts.append("có " + ", ".join(adds))
    elif line == "che" and product_kind(p) == "chen":
        parts.append("tổ yến với rong nho, hạt sen, táo đỏ" if "rong nho" in ing else "tổ yến với hạt sen, táo đỏ, kỷ tử, nhãn nhục, bạch quả")
    elif line == "che":
        n = 1 if "hop 2" in name else 2
        parts.append(f"{n} chén rong nho, {n} chén ngũ vị" + (", hộp cứng thiết kế cao cấp" if "premium" in name else ""))
    elif line == "rong_nho":
        unit = normalize_vn(str(p.get("unit") or ""))
        parts.append("chia 5 gói nhỏ 20g" if "5 goi" in unit else "hộp lớn 12 gói" if "12 goi" in unit else "túi zip gọn" if "zip" in unit else "rong nho biển Ninh Hòa")
    elif line == "nuoc_yen" and (m := re.search(r"(?:nước ép|cốt) [^,]+", str(p.get("ingredients") or ""))):
        parts.append(f"{m.group(0)}, có tổ yến")
    elif line == "yen_tuoi":
        parts.append("thố lớn 800g, đậm sợi yến")
    elif line in ("thach", "thach_mem"):
        parts.append("bột thạch thực vật" if line == "thach_mem" else "bột rau câu thực vật")
    return ", ".join(parts)


def brief_reason(p: dict[str, Any]) -> str:
    """Đúng một lý do ngắn cho dòng gợi ý; chi tiết hơn chỉ nói khi khách hỏi so sánh."""
    line, kind, full = product_line(p), product_kind(p), reason_of(p)
    if line == "khong_duong":
        return "dùng Isomalt, không đường kính"
    if line == "tu_vi":
        return "táo đỏ, hạt sen"
    if line == "sua_yen":
        return "vị sữa"
    if line == "che":
        return "hộp cứng cao cấp" if "premium" in normalize_vn(str(p.get("product_name") or "")) else "có hạt sen, táo đỏ" if kind == "chen" else ""
    if line == "nuoc_yen":
        return full.split(", ")[0]
    if line == "tre_em":
        return full.split(", ", 1)[1] if "tổ yến, " in full else full
    return next((x for x in full.split(", ") if "tổ yến" in x), full.split(", ")[0])


def _hits(pairs: list[tuple[str, str]], n: str) -> list[str]:
    return [k for k, pat in pairs if re.search(rf"\b(?:{pat})\b", n)]


def _lines_in(n: str) -> list[str]:
    t = re.sub(r"\b(?:nuoc (?:trai cay )?yen(?: sao)?|che(?: yen)?|vi) rong nho\b", lambda m: m.group(0).replace("rong nho", " "), n)
    t = re.sub(r"\bchen(?: le)? rong nho\b", "che ", t)
    t = re.sub(r"\bthach(?: thanh| mem)?(?: \w+)? rong nho\b", lambda m: m.group(0).replace("rong nho", " "), t)
    got = _hits(_LINE_RES, t)
    if "thach_mem" in got and "thach" in got:
        got.remove("thach")
    if "tu_vi" in got and "duong_phen" in got and re.search(r"\bduong phen tu vi\b", t):
        got.remove("duong_phen")
    return got


def _split_excluded(n_raw: str) -> tuple[str, str]:
    """Tách phần khách loại ra: "đừng lấy hộp quà", "không thích chè", "bỏ hộp quà ra", "ngoài vị dâu"."""
    out: list[str] = []

    def grab(m: re.Match[str]) -> str:
        out.append(m.group(1))
        return " "

    pack = r"(?:hop qua|goi zip|hop|loc|khay|tho|zip)"
    line = r"(?:yen tre em|sua yen|che|dong trung|tu vi|duong phen|khong duong|(?:khanest|dtnest|okinawa|khasea)(?! (?:canxi|taurine|lysine|loai|dong|vi)\b))"
    fill = r"(?: (?:han|luon|het|bot|giup|may|cai|dong|hang|hieu|ben))*"
    # "bỏ đông trùng, lốc tứ vị với khay...": tên dòng đứng trước thì chữ "lốc" sau nó là ý khác
    n_raw = re.sub(rf"\b(?:khong (?:lay|thich|muon)|bo|cat|gat|dung (?:mua|dua|lay)){fill} ({pack}(?: {line})?|{line}|rong nho|rong|thach)\b(?! (?:vao|trong|tu lanh))", grab, n_raw)
    kept = re.sub(r"\b(?:khong(?! duong)|ko|dung|khoi|chang)(?: \w+)? (?:lay|thich|khoai|muon|can|xem|chon|mua|quen)\b((?: (?!(?:chi|nhung|ma|cho|em|thi|lua|chon|xem|doi)\b)[a-z0-9]+){1,5})", grab, n_raw)
    kept = re.sub(r"\b(?:bo|gat) ((?:[a-z0-9]+ ){1,4}?)(?:ra|di|luon|nhe|nha)\b", grab, kept)
    kept = re.sub(r"\bthay vi (?:mua |lay |chon )?((?:[a-z0-9]+ ?){1,2})", grab, kept)
    kept = re.sub(r"\bngoai (baby joy|rong nho|thach|che(?: yen)?|sua yen) (?=(?:con|co|ra|thi)\b)", grab, kept)
    kept = re.sub(r"\bngoai ((?:vi )?(?:dau|dua luoi|xoai|vai|viet quat))\b", grab, kept)
    return kept, " ; ".join(out)


def _amounts(message: str, n: str) -> tuple[int | None, int | None]:
    text = spell_money(_plain_talk(message))
    text = re.sub(r"(?i)\b(\d) ?(?:triệu|tr|trieu) ?(\d)\b(?!\d)", lambda m: f"{int(m.group(1)) * 1000 + int(m.group(2)) * 100}k", text)
    text = re.sub(r"(?i)\b(\d) ?(?:triệu|tr|trieu) ?(?:rưỡi|ruoi)(?!\w)", lambda m: f"{m.group(1)}500k", text)
    text = re.sub(r"(?i)\b(\d) ?(?:triệu|trieu|tr)\b", lambda m: f"{m.group(1)}000k", text)
    text = re.sub(r"(?i)\b(\d) ?chục\b", r"\g<1>0k", text)
    text = re.sub(r"(?i)\b(\d{2,3}) ?(?:nghìn|ngàn|nghin|ngan)\b", r"\1k", text)
    text = re.sub(r"(?i)\b(\d{2,3})(?=\s*(?:-|–|đến|tới|den|toi)\s*\d{2,4}k)", r"\1k", text)
    text = re.sub(r"(?i)(\d{2,4}k)\s*(?:-|–|đến|tới|den|toi)\s*(\d{2,3})\b(?!k)", r"\1 đến \2k", text)
    low = text.lower()
    m = re.search(r"\b(?:trên|tren|hơn|hon)\s*(\d{2,4})k.{0,30}?(?:tới|đến|dưới|tối đa|không quá|trần|toi da|toi|den|duoi|khong qua|tran)\s*(\d{2,4})k", low)
    if m:
        return int(m.group(1)) * 1000 + 1, int(m.group(2)) * 1000
    m = re.search(r"\b(\d{2,4})k\s*(?:-|–|đến|tới|den|toi)?\s*(?:hơn |hon |khoảng |khoang |tầm |tam )?(\d{2,4})k", low)
    if m:
        a, b = sorted((int(m.group(1)) * 1000, int(m.group(2)) * 1000))
        return a, b
    m = re.search(r"(?:dưới|duoi|chưa tới|chưa đến|chua toi|chua den|rẻ hơn|nhỏ hơn|nho hon|thấp hơn|thap hon)\s*(\d{2,4})k", low)
    if m:
        return None, int(m.group(1)) * 1000 - 1  # "dưới 50k" không gồm món đúng 50k
    m = re.search(r"(?:đúng|dung)\s*(\d{2,4})k", low)
    if m and re.search(r"\b(?:tien|vi|gia|ngan sach|mot (?:hop|mon|hu)|baby ?joy|danh|hu|phai)\b", n):
        return int(m.group(1)) * 1000, int(m.group(1)) * 1000
    m = re.search(r"(?:tối đa|không quá|trần|còn|chỉ có|có|ngân sách|tầm|khoảng|xuống|trong|toi da|khong qua|tran|con|co|cỡ|ngan sach|tam|khoang|xuong|lên|len|nới|noi)\s*(?:còn |là |xuống |tầm |khoảng |tới |đến |toi |den |lên )?(\d{2,4})k", low)
    if m:
        return None, int(m.group(1)) * 1000
    m = re.search(r"(?:giá niêm yết|gia niem yet|giá|gia|hàng|hang|tầm|tam|mẫu|mau|trên|tren|cao cấp|cao cap|xịn|xin|sang|đắt|dat) (?:hơn|hon)\s*(\d{3,4})k", low)  # "nhỏ hơn 100k", "rẻ hơn 100k" là mức trần, không vào đây
    if m:
        return int(m.group(1)) * 1000 + 1, None
    lo, hi = parse_budget(text)
    if lo is None and hi is None and (m := re.search(r"(?:\btổng(?: cộng| tiền)?|\btong(?: cong| tien)?) (?:là |la |tầm |tam |khoảng |khoang |hết |het )?(\d{2,4})k\b|^\s*(?:em |mình |chị |anh |có |co )*(\d{2,4})k (?:mua|thì mua|thi mua|chọn|chon|lấy được|lay duoc)\b", low)):
        return None, int(m[1] or m[2]) * 1000  # "tổng 1 triệu", "300k mua cho cả nhà"
    if lo is not None and lo < 10000 or hi is not None and hi < 10000:
        return None, None
    return lo, hi


def _age(n: str) -> float | None:
    n = re.sub(r"\b(?:uong|dung|an|xai|du|trong|ca|moi|duoc) (?:trong |duoc |du |ca )?(?:\d{1,2}|" + "|".join(_NUM) + r") thang\b", " ", n)  # "uống một tháng" là thời gian dùng, không phải tuổi
    m = re.search(r"\b(\d{1,2}|" + "|".join(_NUM) + r") ?(tuoi|thang|t)\b", n)
    if not m:
        return None
    v = _NUM.get(m.group(1)) or int(m.group(1)) if not m.group(1).isdigit() else int(m.group(1))
    return v / 12 if m.group(2) == "thang" else float(v)


def _audience(n: str) -> str | None:
    n = re.sub(r"\bme (?:cua )?(?:be|chau)\b", "me", n)  # "mua yến cho mẹ bé": người dùng là mẹ
    kid = re.search(r"\b(?:be|chau|con (?:trai|gai)|con (?:minh|em|chi|anh)|em be|nhoc|tre)\b", n)
    age = _age(n)
    if re.search(rf"\b(?:{_PREG})\b", n):
        return "bau"
    if kid and (age is not None and age < 16 or re.search(r"\bcho (?:be|chau|con|em be|nhoc|tre)\b|\bbe\b", n)) and not re.search(rf"\b(?:cha me|bo me|ba me) (?:be|chau)\b|\btham (?:ba|ong)\b|\bnguoi lon\b", n):
        return "be"
    if age is not None and 1 <= age < 16 and re.search(r"\d ?(?:tuoi|t)\b|tuoi\b", n):
        return "be"
    if re.search(rf"\b(?:{_BOSS})\b", n):
        return "sep"
    if re.search(rf"\b(?:{_VEGAN})\b", n):
        return "chay"
    if re.search(rf"\b(?:{_ELDER})\b", n):
        return "lon_tuoi"
    if re.search(rf"\b(?:{_SICK}|kieng (?:ngot|duong)|tranh duong|an kieng)\b", n):
        return "kieng_ngot"
    return None


def _flavors_in(message: str, *, sure: bool) -> list[str]:
    low, n = unicodedata.normalize("NFC", message).lower(), _norm(message)
    return [k for k, pat in _FLAVOR_SAID.items() if re.search(rf"\bvi {k}\b", n) or sure and re.search(rf"\b(?:{pat})", low)]


def _colors_in(message: str) -> list[str]:
    low = unicodedata.normalize("NFC", message).lower()
    return [k for k, pat in _COLORS.items() if re.search(rf"\b(?:{pat})" if k == "đỏ" else pat, low)]


def _with_plain_yen(lines: list[str], n: str) -> list[str]:
    """"Hộp chè với hộp yến", "yến hay chè đều được": chữ yến đứng riêng là yến chưng người lớn."""
    if lines and set(lines) <= {"che", "rong_nho", "nuoc_yen", "yen_tuoi", "thach", "thach_mem"}:
        rest = re.sub(r"\b(?:che (?:to )?yen|nuoc (?:trai cay |ep )?yen(?: sao)?|yen tuoi|tho yen)\b", " ", n)
        if re.search(r"\byen\b", rest):
            return [*lines, *_ADULT_YEN]
    return lines


def _read_need(message: str) -> dict[str, Any]:
    n_all = _norm(message)
    n, dropped = _split_excluded(n_all)
    lines, kinds = _lines_in(n), _hits(_KIND_RES, n)
    low, high = _amounts(message, n_all)
    lines = _with_plain_yen(lines, n)
    no_yen = bool(
        re.search(
            r"\bkhong (?:dung|an|uong|lay|thich|mua) (?:do |mon |mui )?yen\b(?! (?:duong|khong|tu|dong|tuoi|tre))"
            r"|\b(?:so|ngai) mui yen\b"
            r"|\bbo yen (?:nhe|nha|di|ra|luon)\b",
            n_all,
        )
    )
    if lines == ["sua_yen"] and _audience(n_all) == "be" and re.search(r"\byen\b", re.sub(r"\bsua yen\b|\byen sua\b", " ", n)):
        lines = ["tre_em", "sua_yen"]  # "hũ yến với hũ sữa yến" cho bé
    if no_yen:
        lines = [x for x in lines if x not in (*_ADULT_YEN, "tre_em", "sua_yen", "che")]
    six = bool(re.search(r"\b(?:6|sau) hu\b|\b(?:loc|hop|khay) (?:6|sau)\b", n))
    loose = bool(re.search(r"(?<!hop )(?<!loc )(?<!khay )(?<!bo )(?<!qua )(?<!loai )(?<!kieu )(?<!mau )\b(?:6|sau) hu\b|\bhu (?:le |roi )?du (?:6|sau)\b|\b(?:6|sau) (?:cai|hu) (?:le|roi)\b", n))
    six = six or loose
    if six and "hu" in kinds and not re.search(r"\bhu (?:le|roi)\b|\bmua le\b", n):
        kinds.remove("hu")
    if "hu" in kinds and {"hop", "loc", "khay"} & set(kinds) and not re.search(r"\bhu (?:le|roi)\b|\b(?:mua|ban) (?:le|thu)\b|\bhu (?:voi|hay|hoac|va)\b|\b(?:voi|hay|hoac|va) (?:\w+ )?hu\b", n) and re.search(r"\bhop (?:yen )?(?:\w+ )?hu\b", n):
        kinds.remove("hu")  # "hộp yến hũ 70ml": là hộp
    gift = bool(re.search(rf"\b(?:{_GIFT})\b", n))
    if "hu" in kinds and gift and re.search(r"\b(?:yen hu|hu yen)\b", n) and not re.search(r"\bhu (?:le|roi|nho)\b|\b(?:mua|ban) (?:le|thu)\b|\b(?:\d+|mot|hai|vai|may) hu\b", n):
        kinds.remove("hu")  # mua quà mà nói "yến hũ": chỉ loại yến, không phải xin hũ lẻ
    if "hu" in kinds and set(lines) and set(lines) <= {"rong_nho", "thach", "thach_mem", "che", "nuoc_yen"} and not re.search(r"\bhu\b", n):
        kinds.remove("hu")  # "rong nho mua thử": không phải hũ
    want = re.search(r"\b(hai|2|ba|3) (?:mau|kieu|co|phuong an|mon|loai|lua chon|quy cach|vi|hop|hu|goi|cach|dong)\b", n)
    age = _age(n_all)
    return {
        "lines": lines, "kinds": kinds, "low": low, "high": high, "six": six, "loose": loose, "who": _audience(n_all), "age": age,
        "no_lines": list(dict.fromkeys([*_lines_in(dropped), *([*_ADULT_YEN, "tre_em", "sua_yen", "che"] if no_yen else []), *(["tre_em", "sua_yen"] if re.search(r"\bnguoi lon\b", n) and _audience(n_all) != "be" else [])])), "no_kinds": _hits([*_KIND_RES, ("goi", r"(?:goi )?zip"), ("tho", r"tho")], dropped),
        "no_named": [[k, next((b for b in ("khanest", "dtnest") if b in dropped.replace("kha nest", "khanest").replace("dt nest", "dtnest")), "")] for k, pat in _MUST.items() if re.search(rf"\b(?:{pat})\b", dropped)],
        "no_flavors": [k for k in _FLAVORS if re.search(rf"\b{k}\b", dropped)] + [k for k in _FLAVORS if re.search(rf"\bbo (?:vi )?{k} (?:de|lay|sang|qua)\b", n_all)],
        "flavors": [],
        "brand": next(iter(_brands_in(n)), None),
        "no_brands": [b for part in dropped.split(" ; ") for b in _brands_in(part) if not _hits(list(_MUST.items()), part) and not _lines_in(part)],
        "snack": bool(re.search(r"\ban vat\b", n)),
        "must": [k for k, pat in _MUST.items() if re.search(rf"\b(?:{pat})\b", n)],
        "size": (re.findall(r"\b(?:5|12) goi\b|\b(?:100|240|500|1000) ?gr?\b|\b4 chen\b", n) or [None])[0],
        "packs": bool(re.search(r"\b(?:chia (?:san|goi|nho|nhieu|lat nhat)|goi nho|nhieu goi|tung goi)\b", n)),
        "want": (_NUM.get(want.group(1)) or int(want.group(1))) if want else None,
        "single": bool(re.search(r"\b(?:dung |chi |duy nhat )?(?:mot|1) (?:hop|goi|hu|mon|bo|tui|loai|san pham|sp|cai|chen)\b|\b(?:duy nhat|chi) (?:mot|1)\b", n)),
        "gift": gift, "yen": bool(re.search(r"\byen\b", n)),
        "sick": bool(re.search(rf"\b(?:{_SICK})\b", n_all)), "allergy": bool(re.search(rf"\b(?:{_ALLERGY})\b", n_all)),
        "both": bool(re.search(r"\bchung (?:mot |1 )?hop\b", n)),
        "asks_many": bool(re.search(r"\b(?:cac|vai|may|it|nhieu|hai|2|3|ca) (?:mau|kieu|co|loai|vi|hu|hop|goi|cach|mon|dong|lua chon|quy cach|phuong an)\b|\bca (?:hu|hop)\b|\bhoac\b|\bdeu duoc\b", n)),
        "gift_box": bool(re.search(r"\bhop qua\b", n)) and not set(lines) & {"rong_nho", "nuoc_yen", "thach", "thach_mem"},
    }


def _merge(old: dict[str, Any], new: dict[str, Any], n: str) -> dict[str, Any]:
    """Lượt sau chỉ nói phần đổi: phần không nhắc lại thì giữ như cũ."""
    out = dict(old)
    if new["low"] is not None or new["high"] is not None:
        out["low"], out["high"] = new["low"], new["high"]
    if new["who"] == "lon_tuoi" and "khong_duong" in (old.get("lines") or []) and old.get("who") in (None, "kieng_ngot", "lon_tuoi"):
        new = {**new, "who": old.get("who")}  # vẫn là người đang kiêng đường: không mở lại món đường phèn
        n = re.sub(r"\b(?:cha me|bo me|ba me)\b", " ", n)
    moved = new["who"] and new["who"] != old.get("who") or re.search(r"\b(?:nguoi lon|cha me|bo me|ba me)\b", n)
    if moved and new["who"] != "be":
        new = {**new, "lines": [x for x in new["lines"] if x not in ("tre_em", "sua_yen")]}
    if moved:
        out.update(who=new["who"] or "lon_tuoi", age=new["age"], lines=[], must=[], kinds=[], brand=None, six=False)
    if new["lines"]:
        out["lines"] = new["lines"]
        if not new["kinds"] and not new["six"] and set(new["lines"]) - set(old.get("lines") or []) and old.get("lines"):
            out["kinds"], out["six"] = [], False
    if new["kinds"]:
        out["kinds"] = list(dict.fromkeys([*(out.get("kinds") or []), *new["kinds"]])) if re.search(r"\bcung (?:duoc|ok|on)\b", n) else new["kinds"]
    elif re.search(r"\b(?:quy cach|kieu) nao\b|\b(?:hai|2|may|cac|nhung) (?:kieu|quy cach)\b", n):
        out["kinds"] = []  # hỏi lại các quy cách: không giữ quy cách cũ
    out["size"] = new["size"]
    for key in ("must", "flavors", "brand"):
        if new[key]:
            out[key] = new[key]
    for key in ("no_lines", "no_kinds", "no_flavors", "no_brands"):
        out[key] = list(dict.fromkeys(list(old.get(key) or []) + new[key]))
    out["no_named"] = [*(old.get("no_named") or []), *new["no_named"]]
    out["no_lines"] = [x for x in out["no_lines"] if x not in new["lines"]]
    out["no_kinds"] = [x for x in out["no_kinds"] if x not in new["kinds"]]
    out["no_brands"] = [x for x in out["no_brands"] if x != new["brand"]]
    out["brand"] = None if out.get("brand") in out["no_brands"] else out.get("brand")
    out["lines"] = [x for x in out.get("lines") or [] if x not in out["no_lines"]]
    out["kinds"] = [x for x in out.get("kinds") or [] if x not in out["no_kinds"]]
    if new["kinds"] or new["lines"]:
        out["gift_box"] = new["gift_box"]
    for key in ("six", "loose", "gift", "yen", "sick", "allergy", "packs", "snack"):
        out[key] = bool(out.get(key) or new[key])
    if set(new["lines"]) & {"duong_phen", "tu_vi", "dong_trung"} and not new["sick"]:
        out["sick"] = False
    for key in ("want", "single", "both", "asks_many", "ask_line", "ask_gap", "same_price"):
        out[key] = new.get(key)
    out.pop("yes_no", None)
    return out


def _candidates(need: dict[str, Any], catalog: CatalogStore) -> list[dict[str, Any]]:
    lines, kinds = list(need["lines"]), list(need["kinds"])
    who, kid = need.get("who"), need.get("who") == "be"
    if kid and not set(lines) & {"tre_em", "sua_yen", "nuoc_yen", "thach", "thach_mem"}:
        lines = ["tre_em"] if "sua_yen" in need["no_lines"] else ["tre_em", "sua_yen"]
    elif need["sick"] and not set(lines) & {"rong_nho", "che", "thach", "thach_mem"}:
        lines = ["khong_duong"]
    elif who == "chay":
        lines = [x for x in lines if x in _VEGAN_LINES] or (["thach", "rong_nho"] if need.get("snack") else ["rong_nho"])
    elif not lines and need.get("snack") and who not in ("bau", "kieng_ngot"):
        lines = ["thach", "thach_mem", "rong_nho", "che"]
    elif not lines and who == "lon_tuoi" and need.get("gift") and not need["yen"] and kinds in ([], ["hop"]) and need["high"]:
        lines = [*_ADULT_YEN, "che"]  # quà cho thầy cô, cha mẹ: hộp yến hoặc hộp chè yến
    elif not lines and who in ("lon_tuoi", "bau"):
        lines = ["duong_phen", "khong_duong", "tu_vi"] if kinds != ["hop"] else [*_ADULT_YEN]
    elif not lines and need["yen"] and (kinds or need["six"]):
        lines = [*_ADULT_YEN]
    if need["both"] and "che" in lines:
        kinds = ["hop"]
    if who == "sep" and not kinds and not lines:
        kinds = ["hop"]
    out = []
    for p in catalog.products:
        name, line, kind = normalize_vn(str(p.get("product_name") or "")), product_line(p), product_kind(p)
        ing = normalize_vn(str(p.get("ingredients") or ""))
        if not p.get("in_stock") or line in need["no_lines"] or kind in need["no_kinds"]:
            continue
        if lines and line not in lines or not lines and not kid and line in ("tre_em", "sua_yen", "nuoc_yen") and not (line == "nuoc_yen" and need["low"] and need["low"] == need["high"]):
            continue
        if kinds and kind not in kinds and not (kinds == ["hop"] and line == "yen_tuoi" and not need["six"] and (need["low"] or 0) >= 500_000):
            continue
        if need["brand"] and need["brand"] not in name or any(b in name for b in need.get("no_brands") or []):
            continue
        if who == "bau" and not need["brand"] and not need["lines"] and "khanest" in name:
            continue  # hướng dẫn cho mẹ bầu của shop chỉ nêu các dòng DTNest
        if any(k in name and b in name for k, b in need.get("no_named") or []):
            continue  # "chán loại Canxi KhaNest": bỏ đúng món đó
        if need.get("gift_box") and kind == "hop" and line in ("rong_nho", "nuoc_yen", "thach", "thach_mem"):
            continue  # "hộp quà" là hộp biếu yến/chè, không phải hộp rong nho, thạch
        if need["six"] and line in (*_ADULT_YEN, "tre_em", "sua_yen") and kind != "hu" and "6 hu" not in name:
            continue
        if need["six"] and line not in (*_ADULT_YEN, "tre_em"):
            continue
        if need.get("packs") and line == "rong_nho" and not re.search(r"\d+ goi", name):
            continue
        if need.get("size") == "4 chen":
            if line != "che" or kind != "hop" or "hop 2" in name:
                continue
        elif need.get("size") and need["size"].replace(" ", "").removesuffix("r").removesuffix("g") not in re.findall(r"\d+", name):
            continue
        if need["must"] and not all(k in ing for k in need["must"]):
            continue
        if line == "nuoc_yen":
            fl = next((k for k, v in _FLAVORS.items() if v in name), None)
            if fl in need["no_flavors"] or need["flavors"] and fl not in need["flavors"]:
                continue
        if "premium" in name and need.get("plain_box"):
            continue
        out.append(p)
    return out


def _family_of(line: str) -> str:
    return "yen" if line in _ADULT_YEN else "be" if line in ("tre_em", "sua_yen") else line


def _family(p: dict[str, Any]) -> str:
    return _family_of(product_line(p))


def _in_money(price: int, need: dict[str, Any]) -> bool:
    return (need["low"] is None or price >= need["low"]) and (need["high"] is None or price <= need["high"])


def choose(need: dict[str, Any], catalog: CatalogStore) -> list[tuple[dict[str, Any], int]]:
    """Tối đa 3 món (kèm số lượng để vừa khoảng tiền), ưu tiên khác dòng, khác quy cách để khách dễ so."""
    pool, limit = _candidates(need, catalog), min(3, need.get("want") or 3)
    fits: list[tuple[dict[str, Any], int]] = []
    for p in pool:
        price, kind = int(p["price_vnd"]), product_kind(p)
        if need["six"] and kind == "hu" and (need["loose"] or "hu" not in need["kinds"]):
            if need["loose"] and _in_money(price * 6, need):
                fits.append((p, 6))
        elif _in_money(price, need):
            fits.append((p, 1))
    if need["low"] and len(fits) < 2 and not need["single"] and (need.get("want") or 0) >= 2:
        for p in sorted(pool, key=lambda x: -int(x["price_vnd"])):
            if not any(p is q for q, _ in fits) and _in_money(int(p["price_vnd"]) * 2, need):
                fits.append((p, 2))
                break
    if need.get("gift") and not need["kinds"] and need["high"] and any(product_kind(p) == "hop" for p, _ in fits):
        fits = [x for x in fits if product_kind(x[0]) not in ("hu", "chen")]  # làm quà thì không đưa hũ lẻ khi đã có hộp vừa tiền
    if need.get("same_price"):
        groups = [[y for y in fits if int(y[0]["price_vnd"]) == int(x[0]["price_vnd"])] for x in fits]
        fits = next((g for g in groups if len(g) >= 2), fits)
    top = need.get("who") == "sep" or need.get("gift") and need["low"] is None and need["high"] is not None
    elder_first = need.get("who") == "kieng_ngot"

    def rank(x: tuple[dict[str, Any], int]) -> tuple:
        p, q = x
        line = product_line(p)
        order = need["lines"].index(line) if line in need["lines"] else 9
        box = 0 if need.get("gift") and product_kind(p) == "hop" else 1
        return (0 if not elder_first or line == "khong_duong" else 1, box, order if len(need["lines"]) > 1 else 0, -int(p["price_vnd"]) if top else int(p["price_vnd"]) * q, not reason_of(p))

    fits.sort(key=rank)
    picked: list[tuple[dict[str, Any], int]] = []
    if len({_family(p) for p, _ in fits}) > 1 and len({_family_of(x) for x in need["lines"]}) > 1:
        for x in fits:  # khách nêu hai nhóm hàng (chè và yến): mỗi nhóm có ít nhất một món
            if len(picked) < limit and not any(_family(x[0]) == _family(y[0]) for y in picked):
                picked.append(x)
    for level in (0, 0.5, 1, 1.5, 2):  # khác dòng và khác quy cách; khác dòng; khác một trong hai; lấy nốt
        for x in fits:
            if len(picked) >= limit or any(x[0] is y[0] for y in picked):
                continue
            line, kind = product_line(x[0]), product_kind(x[0])
            same_line = any(product_line(y[0]) == line for y in picked)
            same_kind = any(product_kind(y[0]) == kind for y in picked)
            if level == 0 and picked and (same_line and len({product_line(f[0]) for f in fits}) > 1 or len(need["kinds"]) > 1 and same_kind):
                continue
            if level == 0.5 and same_line:
                continue
            if level < 2 and top and need["high"] and not need["lines"] and any(y[0]["price_vnd"] == x[0]["price_vnd"] for y in picked):
                continue  # quà theo ngân sách: ba mức giá khác nhau để khách dễ chọn
            if level == 1 and any(product_line(y[0]) == line and product_kind(y[0]) == kind for y in picked):
                continue
            picked.append(x)
    return picked


def _money_head(need: dict[str, Any]) -> str:
    low, high = need["low"], need["high"]
    if low is not None and low == high:
        return f"đúng {fmt_vnd(high)}"
    if low is not None and high is not None:
        return f"trên {fmt_vnd(low - 1)}, tối đa {fmt_vnd(high)}" if low % 1000 else f"từ {fmt_vnd(low)} đến {fmt_vnd(high)}"
    if high is not None:
        return f"dưới {fmt_vnd(high + 1)}" if (high + 1) % 1000 == 0 else f"tối đa {fmt_vnd(high)}"
    if low is not None and low % 1000:
        return f"trên {fmt_vnd(low - 1)}"
    return f"từ {fmt_vnd(low)}" if low is not None else ""


def _row(p: dict[str, Any], q: int, *, full: bool = False) -> str:
    price, unit = int(p["price_vnd"]), _LABEL[product_kind(p)]
    cost = f"{fmt_vnd(price)}/{unit}" if q == 1 else f"{q} {unit} × {fmt_vnd(price)} = {fmt_vnd(price * q)}"
    why = reason_of(p) if full else brief_reason(p)
    return f"- {p['product_name']}: {cost}" + (f" ({why})" if why else "")


def _render(rule: str, need: dict[str, Any], picks: list[tuple[dict[str, Any], int]], *, say_money: bool = True, lead: str = "") -> CuratedAnswer:
    money = _money_head(need) if say_money else ""
    head = lead or (f"Dạ {money} thì có:" if money else "Dạ em gợi ý mình:")
    notes = []
    if need["allergy"]:
        head = "Dạ em gửi mẫu để mình xem thành phần, chưa dùng thử vội ạ:"
        notes.append("Từng dị ứng thì mình đưa nhãn cho bác sĩ xem trước khi dùng nhé.")
    elif need.get("who") == "bau":
        notes.append("Mẹ bầu nên hỏi bác sĩ sản khoa trước khi dùng ạ.")
    elif need["sick"]:
        notes.append(
            "Nguồn chưa có lịch dùng riêng theo độ tuổi hay số buổi mỗi tuần; đang theo dõi hoặc điều trị thì mình hỏi bác sĩ trước khi dùng ạ."
            if need.get("ask_schedule")
            else "Đang theo dõi hoặc điều trị thì mình hỏi bác sĩ trước khi dùng ạ."
        )
    if need.get("ask_line"):
        notes.append("Về dây chuyền sản xuất, thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ.")
    if need.get("ask_gap") and len(picks) == 2 and (gap := abs(int(picks[0][0]["price_vnd"]) * picks[0][1] - int(picks[1][0]["price_vnd"]) * picks[1][1])):
        notes.append(f"Hai mẫu chênh nhau {fmt_vnd(gap)} ạ.")
    if need.get("fly"):
        notes.append("Bay nội địa thì yến hũ 70ml và rong nho đều xách tay hoặc ký gửi được ạ.")
    ask = "Mình thích mẫu nào ạ?" if len(picks) > 1 else "Mình xem mẫu này được không ạ?"
    body = "\n".join(_row(p, q) for p, q in picks)
    return CuratedAnswer(rule=rule, reply=f"{head}\n{body}\n{' '.join([*notes, ask])}", product_codes=[str(p["product_code"]) for p, _ in picks], image_mode="products")


def _pointed(message: str, old: dict[str, Any], catalog: CatalogStore) -> list[dict[str, Any]]:
    """Món khách chỉ trong câu hỏi tiếp ("tứ vị", "mẫu cam", "hộp đỏ với hộp không đường"), ưu tiên món vừa gợi ý."""
    out: list[dict[str, Any]] = []
    shown = [str(c) for c, _ in old.get("shown") or []]
    whole = _hits(_KIND_RES, _norm(message)) or old.get("kinds") or []
    for part in re.split(r"\b(?:với|và|hay|hoặc|thì|voi|va|thi)\b", unicodedata.normalize("NFC", message).lower()):
        n = _split_excluded(_norm(part))[0]
        lines, colors = _lines_in(re.sub(r"\b(?:kieng|tranh|han che) (?:duong|ngot|do ngot)\b", " ", n)) or _lines_in(n), _colors_in(part)
        kinds = _hits(_KIND_RES, n) or whole
        brand = next((b for b in ("khanest", "dtnest", "okinawa", "khasea") if b in n), None)
        adds = [k for k in ("canxi", "taurine", "lysine") if re.search(rf"\b(?:{_MUST[k]})\b", n)]
        if not lines and not colors and not brand and not adds:
            continue
        fit = [
            p for p in catalog.products
            if p.get("in_stock") and (not lines or product_line(p) in lines) and (not kinds or product_kind(p) in kinds) and (not brand or brand in normalize_vn(str(p["product_name"])))
            and (not colors or any(f"hộp màu {c}" in reason_of(p) for c in colors)) and (lines or colors or product_line(p) in (old.get("lines") or [product_line(p)]))
            and (not adds or all(k in normalize_vn(str(p["product_name"])) for k in adds)) and (lines or colors or old.get("who") != "be" or product_line(p) == "tre_em")
        ]
        shown_brands = {str(q["product_name"]).split(" ")[0] for c in shown if (q := catalog.get_by_code(c))}
        first = str(out[0]["product_name"]).split(" ")[0] if out else ""
        fit.sort(key=lambda p: (str(p["product_code"]) not in shown, bool(shown_brands) and str(p["product_name"]).split(" ")[0] not in shown_brands, bool(first) and not str(p["product_name"]).startswith(first), int(p["price_vnd"])))
        if fit and fit[0] not in out:
            out.append(fit[0])
    return out


_FLY_RE = re.compile(r"\b(?:máy bay|chuyến bay|may bay|chuyen bay|mai bay|bay (?:ra|vào|về|từ|chuyến) (?!ăn|chia|bàn))")  # xét chữ có dấu: "bày ra" không phải đi máy bay
_ABROAD_RE = re.compile(r"\b(?:nuoc ngoai|xuat canh)\b|\b(?:sang|qua|di) (?:uc|my|nhat|han|canada|sing\w*|thai|dai loan|phap|duc|anh quoc)\b")
_MISSING = "Dạ thông tin này em xin phép kiểm tra lại với bộ phận kho/kỹ thuật rồi báo lại anh/chị ngay ạ"
_CUSTOMS = "Dạ tổ yến mang ra nước ngoài thì tùy quy định kiểm dịch của nước nhập cảnh, em không dám bảo đảm được qua ạ."


def _same_price_pair(message: str, n: str, old: dict[str, Any], catalog: CatalogStore) -> list[dict[str, Any]]:
    """"Hai hũ 45k khác nhau sao", "hai lọ KhaNest cùng 38k": đúng hai món cùng giá, cùng quy cách trong nhóm khách đang xem."""
    if not re.search(r"\b(?:hai|2) (?:hu|hop|loc|khay|goi|chen|mau|loai|mon)\b|\bcung gia\b", n) or not (m := re.search(r"(?i)\b(\d{2,3}) ?(?:k|nghìn|ngàn|nghin|ngan)\b", spell_money(message))):
        return []
    kept = _split_excluded(n)[0]
    kinds, brand = _hits(_KIND_RES, kept), next(iter(_brands_in(kept)), None)
    seen = {product_line(p) for c, _ in old.get("shown") or [] if (p := catalog.get_by_code(c))}
    group = seen | ({"tre_em", "sua_yen"} if old.get("who") == "be" else {*_ADULT_YEN} if seen & {*_ADULT_YEN} else set())
    fit = [p for p in catalog.products if p.get("in_stock") and int(p["price_vnd"]) == int(m[1]) * 1000 and product_line(p) in group and (not kinds or product_kind(p) in kinds) and (not brand or brand in normalize_vn(str(p["product_name"])))]
    fit = [p for p in fit if not _refused(p, old)]
    return fit if len(fit) == 2 else []


def _refused(p: dict[str, Any], need: dict[str, Any]) -> bool:
    """Món thuộc dòng, quy cách, hãng hoặc vị khách đã nói là không lấy."""
    name = normalize_vn(str(p.get("product_name") or ""))
    return (
        product_line(p) in (need.get("no_lines") or []) or product_kind(p) in (need.get("no_kinds") or []) or any(b in name for b in need.get("no_brands") or [])
        or any(_FLAVORS[f] in name for f in need.get("no_flavors") or []) or any(k in name and b in name for k, b in need.get("no_named") or [])
    )


def _remember_refused(old: dict[str, Any], message: str) -> dict[str, Any]:
    """Khách vừa hỏi so sánh vừa bỏ bớt ("bỏ KhaNest, nới tới 280k, khay với lốc chênh bao nhiêu"): nhớ phần bỏ và mức tiền mới."""
    new = read_need(message)
    out = dict(old)
    for key in ("no_lines", "no_kinds", "no_flavors", "no_brands"):
        out[key] = list(dict.fromkeys([*(old.get(key) or []), *new[key]]))
    if new["brand"]:
        out["no_brands"] = [b for b in out["no_brands"] if b != new["brand"]]
    if out.get("brand") in out["no_brands"]:
        out["brand"] = None
    out["lines"] = [x for x in out.get("lines") or [] if x not in out["no_lines"]]
    out["kinds"] = [x for x in out.get("kinds") or [] if x not in out["no_kinds"]]
    return out


def _ask_about_shown(message: str, n: str, old: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """Khách hỏi tiếp về các món vừa gợi ý: chênh giá, tổng tiền, có vừa ngân sách không, khác nhau chỗ nào, món nào có thành phần đó."""
    shown = [(p, int(q)) for c, q in old.get("shown") or [] if (p := catalog.get_by_code(c))]

    def say(rule: str, text: str, items: list[dict[str, Any]]) -> CuratedAnswer:
        return CuratedAnswer(rule, text, [str(p["product_code"]) for p in items], image_mode="products")

    if re.search(r"\bmoi (?:vi|loai|mau|mon|thu) (?:mot|1)\b", n) and len(shown) >= 2 and (old.get("high") or _amounts(message, n)[1] or re.search(r"\b(?:vuot|qua|trong|muc|toi)\s*\d{2,4}k\b", n)) and not re.search(r"\bhop (?:2|hai) chen\b", n) and re.search(r"\b(?:vuot|het|bao nhieu|tong|du|qua)\b", n):
        ask_cap = int(mc[1]) * 1000 if (mc := re.search(r"\b(?:vuot|qua|trong|muc|toi)\s*(\d{2,4})k\b", n)) else _amounts(message, n)[1]
        total, top = sum(int(p["price_vnd"]) for p, _ in shown), int(ask_cap or old["high"])
        gap = total - top
        tail = f"vượt {fmt_vnd(top)} là {fmt_vnd(gap)}" if gap > 0 else f"vẫn trong mức {fmt_vnd(top)}"
        calc = " + ".join(fmt_vnd(int(p["price_vnd"])) for p, _ in shown)
        return say("need_total", f"Dạ mỗi loại một phần là {calc} = {fmt_vnd(total)}, {tail} ạ. Mình muốn chọn mẫu nào ạ?", [p for p, _ in shown])
    if re.search(r"\b(?:cam ket|bao dam|dam bao|chac chan|co phai|tu)\b", n) and re.search(r"\b(?:an (?:com )?ngon|het (?:bieng an|benh|ho)|khoi|tang (?:can|chieu cao)|ha (?:duong|huyet)|(?:duong huyet|huyet ap) (?:\w+ ){0,3}(?:ha|giam))\b", n):
        who = "bác sĩ nhi" if old.get("who") == "be" else "bác sĩ điều trị"
        return say("need_no_claim", f"Dạ không ạ, yến là thực phẩm bồi bổ, không phải thuốc nên bên em không cam kết kết quả đó. Mình hỏi thêm {who} trước khi dùng nhé.", [p for p, _ in shown][:3])
    if re.search(r"\b(?:nhap canh|hai quan|thong quan|kiem dich)\b", n):
        rong_note = "Dạ rong nho tách nước Okinawa đạt chuẩn FDA dễ mang theo hơn; riêng " if "rong nho" in n else ""
        base_c = _CUSTOMS[3:] if (rong_note and _CUSTOMS.startswith("Dạ ")) else _CUSTOMS
        return say("need_customs", f"{rong_note}{base_c} Mình kiểm tra trước giúp em nhé.", [p for p, _ in shown if product_line(p) != "rong"][:2])
    if (one := re.search(r"\bco ban (?:\w+ )?(?:mot|1|le) (hop|hu|loc|khay|goi|tui|chen)\b", n)) and "?" in message:
        same = [p for p, _ in shown if product_kind(p) == one[1]]
        if (packs := re.search(r"\b(\d+) goi\b", n)) and len(same) != 1:
            same = [p for p in same or [p for p, _ in shown] if f"{packs[1]} goi" in normalize_vn(str(p["product_name"]))]
        if len(same) == 1:
            p = same[0]
            return say("need_one", f"Dạ có ạ, mình lấy 1 {one[1].replace('hop', 'hộp').replace('hu', 'hũ').replace('loc', 'lốc').replace('goi', 'gói').replace('tui', 'túi').replace('chen', 'chén')} vẫn được: {p['product_name']} giá {_per_unit(p)}. Mình lấy mẫu này nhé?", [p])
    if old.get("who") == "bau" and re.search(r"\b(?:thang (?:thu )?(?:nhat|hai|ba|1|2|3)|(?:3|ba) thang dau|dang nghen)\b", n):
        return CuratedAnswer("need_early", "Dạ 3 tháng đầu thì chưa nên tự dùng yến ạ, mình hỏi bác sĩ sản khoa trước nhé. Từ tháng thứ 4 bác sĩ đồng ý thì em gợi ý mẫu phù hợp ạ.", [], image_mode="none")
    if shown and re.search(r"\b(?:thiep|loi chuc|chu cam on|viet (?:ho|giup|tay|gium)|vai chu)\b", n):
        return CuratedAnswer("need_missing", _MISSING, [str(p["product_code"]) for p, _ in shown][:2], image_mode="products", business_state="CONSULT_MISSING_FIELD")
    boxed = [p for p, _ in shown if product_kind(p) == "hop"]
    if len(boxed) >= 2 and re.search(r"\b(?:mau (?:vo|hop|sac)|hai mau|vo)\b", n) and re.search(r"\b(?:quai|tui)\b", n) and any("hộp màu" in reason_of(p) for p in boxed):
        rows = "\n".join(f"- {p['product_name']}: {next((x for x in reason_of(p).split(', ') if x.startswith('hộp màu')), 'hộp quà cứng')}" for p in boxed)
        return say("need_box", f"Dạ hai hộp khác nhau ạ:\n{rows}\nHộp nào cũng kèm quai hoặc túi xách, mình không cần mua túi ngoài. Mình thích mẫu nào ạ?", boxed)
    if re.search(r"\bhop (?:2|hai) chen\b", n) and re.search(r"\b(?:moi chen|giong nhau|hai vi|2 vi|khac vi)\b", n) and not re.search(r"\b(?:so|chenh|hon|lech)\b", n):
        box = next((p for p in catalog.products if p.get("in_stock") and "hop 2 che" in normalize_vn(str(p["product_name"]))), None)
        if box:
            return say("need_box", f"Dạ hộp 2 chén gồm 1 chén rong nho và 1 chén ngũ vị, hai vị khác nhau, giá {fmt_vnd(int(box['price_vnd']))}/hộp ạ. Mình lấy mẫu này không ạ?", [box])
    if (re.search(r"\bhop (?:2|hai) chen\b", n) and re.search(r"\bchen\b.*\bchen\b", n) or re.search(r"\bhop\b.*\bca (?:2|hai) vi\b.*\b(?:2|hai) chen\b.*\bso\b", n)) and re.search(r"\bso\b|\b(?:them|chenh|hon|lech|re|dat) (?:\w+ ){0,3}(?:nhieu|hon)\b|\bso voi\b", n):
        cups = [p for p in catalog.products if p.get("in_stock") and product_line(p) == "che" and product_kind(p) == "chen"]
        box = next((p for p in catalog.products if p.get("in_stock") and "hop 2 che" in normalize_vn(str(p["product_name"]))), None)
        if len(cups) == 2 and box:
            total, price = sum(int(p["price_vnd"]) for p in cups), int(box["price_vnd"])
            return say("need_diff", f"Dạ mua lẻ mỗi vị 1 chén là {' + '.join(fmt_vnd(int(p['price_vnd'])) for p in cups)} = {fmt_vnd(total)}, {box['product_name']} giá {fmt_vnd(price)}, chênh {fmt_vnd(abs(price - total))} ạ. Mình chọn cách nào ạ?", [box, *cups])
    pointed = _pointed(message, old, catalog)
    if len(pointed) == 1 and shown and (this := re.search(r"\b(hop|hu|loc|khay) (?:nay|kia|do|vua roi)\b", n)) and re.search(r"\bso (?:voi|sanh)\b|\bkhac\b|\bcung\b", n):
        # "so với hộp đường phèn thì hộp này...": "hộp này" là món đang xem, đúng quy cách khách nói
        lines_seen, brand = {product_line(p) for p, _ in shown} - {product_line(pointed[0])}, str(pointed[0]["product_name"]).split(" ")[0]
        fit = [p for p in [*[p for p, _ in shown], *catalog.products] if p.get("in_stock") and product_kind(p) == this[1] and product_line(p) in lines_seen and str(p["product_name"]).startswith(brand)]
        pointed = [*pointed, *fit[:1]] if len(lines_seen) == 1 else pointed
    if not pointed and shown and (said_ks := re.findall(r"\b(\d{2,3})k\b", n)):
        pointed = [p for p, _ in shown if any(int(p["price_vnd"]) == int(x) * 1000 for x in said_ks)][:1]
    if re.search(r"\b(?:tinh vao|nam trong|vua (?:khit|tien|muc|trong|tam)|qua tien|vuot tien|(?:con )?(?:phu hop|hop) muc tien|lot (?:vao )?(?:tam|muc))\b", n) and pointed and not re.search(r"\b(?:[2-9]|\d{2}|hai|ba|bon|nam|sau) (?:hu|hop|goi|chen|tui|loc|khay)\b", n):
        new_low, new_high = _amounts(message, n)
        in_question = re.search(r"\b(?:tran|xuong|con|neu|phai|muc|trong|tam|khit)\b", n) and (new_low or new_high)
        limit = {"low": new_low, "high": new_high} if in_question else {"low": old.get("low"), "high": old.get("high")}
        if limit["low"] is not None or limit["high"] is not None:
            p = pointed[0]
            price = int(p["price_vnd"])
            ok = _in_money(price, limit)
            old.update(limit if in_question else {})
            rest = [(q, k) for q, k in choose({**old, "want": 2 if ok else 3, "brand": None}, catalog) if q is not p]
            text = f"Dạ {p['product_name']} giá {_per_unit(p)}, {'vừa mức' if ok else 'không nằm trong mức'} {_money_head(limit)} ạ."
            if rest:
                text += ("\nCùng mức này còn có:\n" if ok else "\nĐúng mức này có:\n") + "\n".join(_row(q, k) for q, k in rest[:3])
            return say("need_within", f"{text}\nMình thích mẫu nào ạ?", [p, *[q for q, _ in rest]][:3])
    if shown and re.search(r"\b(?:day chuyen|nhiem cheo|(?:dinh|lan) hai san)\b", n):
        lines = _lines_in(n) or old.get("lines") or []
        same = [p for p, _ in shown if product_line(p) in lines] or [p for p in catalog.products if p.get("in_stock") and product_line(p) in lines]
        sua = [p for p, _ in shown if product_line(p) == "sua_yen"]
        if (old.get("allergy") or re.search(r"\bdi ung\b", n)) and "sua" in n and sua:
            reg = [p for p, _ in shown if product_line(p) != "sua_yen"]
            parts = [f"{', '.join(str(p['product_name']) for p in sua)} có ghi bột sữa trong thành phần nên bé dị ứng sữa cần loại ra ạ."]
            if reg:
                ing = re.sub(r"^Nước tinh khiết,\s*", "", str(reg[0].get("ingredients") or "")).rstrip(".")
                parts.append(f"{reg[0]['product_name']} (công bố: {ing}) chưa xác nhận về dây chuyền dùng chung nên chưa bảo đảm an toàn cho bé từng dị ứng sữa; anh/chị nên hỏi bác sĩ trước khi cho bé dùng ạ.")
            pics = list(dict.fromkeys([*(str(p["product_code"]) for p in sua[:1]), *(str(p["product_code"]) for p in reg[:1])]))[:2]
            return CuratedAnswer("need_missing", f"{_MISSING}\n{' '.join(parts)}", pics, image_mode="products", business_state="CONSULT_MISSING_FIELD")
        return CuratedAnswer("need_missing", _MISSING, [str(p["product_code"]) for p in same][:2], image_mode="products", business_state="CONSULT_MISSING_FIELD")
    if len(shown) >= 2 and re.search(r"\b(?:mo (?:hu|nap|ra)|da mo|sau khi mo)\b", n) and re.search(r"\b(?:cat|de|giu|tu (?:mat|lanh)|bao lau|duoc lau)\b", n):
        rows = [(p, g) for p, _ in shown if "mở" in (g := str(p.get("storage_guide") or "").strip().rstrip("."))]
        if len(rows) >= 2:
            return say("need_store", "Dạ theo hướng dẫn từng mẫu:\n" + "\n".join(f"- {p['product_name']}: {g[:1].lower() + g[1:]}" for p, g in rows), [p for p, _ in rows])
    if shown and all(product_line(p) == "khong_duong" for p, _ in shown) and re.search(r"\bisomalt\b", n) and re.search(r"\b(?:cung|ca hai|deu|van)\b", n) and not _DIFF_RE.search(n):
        both_txt = " và ".join(f"{p['product_name']} ({_per_unit(p)})" for p, _ in shown[:2])
        return say("need_sugar", f"Dạ đúng ạ, {both_txt} đều dùng chất tạo ngọt ăn kiêng Isomalt, không đường kính ạ. Mình chọn mẫu nào ạ?", [p for p, _ in shown][:2])
    if len(pointed) == 1 and re.search(r"\b(?:nhung vi|vi thao moc|gom nhung (?:vi|gi)|thanh phan)\b", n) and pointed[0].get("ingredients"):
        p_ing = pointed[0]
        return say("need_ing", f"Dạ {p_ing['product_name']} ({_per_unit(p_ing)}) có thành phần: {str(p_ing['ingredients']).rstrip('.')}. Mình lấy mẫu này nhé?", [p_ing])
    if shown and re.search(r"\b(?:xach tay|ky gui|may bay|len may bay)\b", n) and re.search(r"\b(?:nhieu|(?:hop|hu|mon|mau) (?:do|nay|ay))\b", n) and not _ABROAD_RE.search(n) and any("70ml" in str(p.get("unit") or "") + str(p["product_name"]) or product_line(p) in _ADULT_YEN for p, _ in shown):
        return say("need_wrap", "Dạ được ạ, hũ 70ml và hộp quà mang lên máy bay xách tay hoặc ký gửi chuyến nội địa đều được. Mang nhiều hũ thì nên đóng thùng ký gửi, bên em bọc chống sốc miễn phí.", [p for p, _ in shown][:2])
    if shown and re.search(r"\b(?:boc|chong soc)\b", n) and re.search(r"\b(?:vali|ky gui|may bay|bay)\b", n):
        return say("need_wrap", "Dạ có ạ, đi máy bay thì bên em bọc chống sốc miễn phí, mình mang nhiều hũ thì nên đóng thùng ký gửi. Mình chọn mẫu nào để em chuẩn bị ạ?", [p for p, _ in shown][:3])
    if old.get("who") == "be" and shown and re.search(r"\bthay (?:luon |cho |han )?(?:bua|com)\b", n):
        return say("need_meal", "Dạ không nên ạ, yến trẻ em là để dùng thêm ở bữa phụ sáng hoặc xế chiều, bé vẫn cần bữa ăn chính. Bé 1–3 tuổi dùng 1/2 đến 1 hũ mỗi ngày ạ.", [p for p, _ in shown][:2])
    if old.get("who") != "be" and shown and re.search(r"\bthay (?:luon |cho |han )?(?:bua|com)\b", n):
        return say("need_meal", "Dạ yến chưng là thực phẩm bồi bổ, không khuyến nghị dùng thay bữa chính và không cam kết giảm cân ạ. Mình nên hỏi bác sĩ hoặc chuyên gia dinh dưỡng về chế độ ăn nhé.", [p for p, _ in shown][:2])
    if (calc_m := re.search(r"\b(\d{1,2}|hai|ba|bon|nam|sau) (hu|hop|goi|chen|tui|loc|khay)(?: [\w]+){0,3}? (\d{2,3})k\b", n)) and shown and re.search(r"\b(?:het|bao nhieu|nhieu tien|tong|tinh|la)\b", n) and not re.search(r"\b(?:vua|du|vuot|trong|so voi|re hon bao nhieu|tiet kiem)\b", n):
        u_price, c_lines = int(calc_m[3]) * 1000, _lines_in(n)
        same_p = [p for p, _ in shown if product_kind(p) == calc_m[2] and int(p["price_vnd"]) == u_price and (not c_lines or product_line(p) in c_lines)]
        same_p = same_p or [p for p in catalog.products if p.get("in_stock") and product_kind(p) == calc_m[2] and int(p["price_vnd"]) == u_price and (not c_lines or product_line(p) in c_lines)]
        if len(same_p) == 1:
            p_hit, q_hit = same_p[0], int(calc_m[1]) if calc_m[1].isdigit() else _NUM[calc_m[1]]
            return say("need_total", f"Dạ {q_hit} {_LABEL[calc_m[2]]} {p_hit['product_name']} là {q_hit} × {fmt_vnd(u_price)} = {fmt_vnd(u_price * q_hit)} (chưa gồm phí giao) ạ. Mình lấy {q_hit} {_LABEL[calc_m[2]]} này không ạ?", [p_hit])
        if len(same_p) >= 2:
            q_hit = int(calc_m[1]) if calc_m[1].isdigit() else _NUM[calc_m[1]]
            return say("need_total", f"Dạ {q_hit} {_LABEL[calc_m[2]]} đồng giá {fmt_vnd(u_price)}/{_LABEL[calc_m[2]]} là {q_hit} × {fmt_vnd(u_price)} = {fmt_vnd(u_price * q_hit)} (chưa gồm phí giao) ạ. Mình chọn mẫu nào ạ?", same_p[:2])
    count = re.search(r"\b(?:(\d{1,2}|mot|hai|ba|bon|nam|sau) |(lay|mua) )(hu|hop|goi|chen|tui|loc|khay)\b", n)
    cap_hits = re.findall(r"\b(?:vua(?: khit| trong| muc| tam)?|trong|muc|co|cam|con)\s*(\d{2,4})k\b", n)
    if count and (count[1] or "con du" in n) and shown and re.search(r"\b(?:vua (?:khit|du|tien|tui|trong|muc|tam)|du (?:tien|khong|ko|k)|con du|khit|lot|co du|qua tien|vuot)\b", n) and (cap := (int(cap_hits[-1]) * 1000 if cap_hits else None) or _amounts(message, n)[1] or old.get("high")):
        u_kind = count[3]
        lines_said = _lines_in(n)
        pr_m = re.search(rf"\b{u_kind}(?: [\w]+){{0,3}} (\d{{2,3}})k\b", n)
        same = [p for p, _ in shown if product_kind(p) == u_kind and (not lines_said or product_line(p) in lines_said) and (not pr_m or int(p["price_vnd"]) == int(pr_m[1]) * 1000)]
        if len(same) == 1:
            p, qty = same[0], (1 if not count[1] else int(count[1]) if count[1].isdigit() else _NUM[count[1]])
            total = int(p["price_vnd"]) * qty
            gap = int(cap) - total
            ends = f"còn dư {fmt_vnd(gap)}" if gap > 0 else "vừa đúng số tiền" if gap == 0 else f"thiếu {fmt_vnd(-gap)}"
            old["high"] = int(cap)
            return say("need_total", f"Dạ {qty} {_LABEL[u_kind]} {p['product_name']} là {qty} × {fmt_vnd(int(p['price_vnd']))} = {fmt_vnd(total)}, mình có {fmt_vnd(int(cap))} thì {ends} (chưa gồm phí giao) ạ. Mình chọn mẫu này không ạ?", [p])
    unit = re.search(r"\b(?:duoc|lay duoc|mua duoc)(?: toi da)? may (hu|hop|goi|chen|tui|loc)\b", n)
    if unit and shown and (cap := _amounts(message, n)[1] or old.get("high")):
        line = (_lines_in(n) or [product_line(shown[0][0])])[0]
        same = [p for p in catalog.products if p.get("in_stock") and product_kind(p) == unit[1] and product_line(p) == line]
        if pk_m := re.search(r"\b(5|12) goi\b", n):
            same = [p for p in same if f"{pk_m[1]} goi" in normalize_vn(str(p["product_name"]))] or same
        elif pr_m := re.search(rf"\b{unit[1]}(?: [\w]+){{0,3}} (\d{{2,3}})k\b", n):
            same = [p for p in same if int(p["price_vnd"]) == int(pr_m[1]) * 1000] or same
        if same and int(min(same, key=lambda p: int(p["price_vnd"]))["price_vnd"]) <= int(cap):
            p = min(same, key=lambda p: (not any(p is q for q, _ in shown), int(p["price_vnd"])))
            count = int(cap) // int(p["price_vnd"])
            old["high"] = int(cap)
            return say("need_count", f"Dạ {fmt_vnd(int(cap))} lấy được tối đa {count} {_LABEL[unit[1]]} {p['product_name']}: {count} × {fmt_vnd(int(p['price_vnd']))} = {fmt_vnd(count * int(p['price_vnd']))} (chưa gồm phí giao) ạ. Mình lấy mấy {_LABEL[unit[1]]} ạ?", [p])
    if re.search(r"\b(?:may|bao nhieu|bao|bn|so) (?:gam|gram|g)\b", n) and re.search(r"\b(?:duong|ngot|isomalt|iso)\b", n) and shown:
        asked = _hits(_KIND_RES, n)
        asked_lines = _lines_in(n)
        if asked_lines:
            near = [p for p, _ in shown if product_line(p) in asked_lines and (not asked or product_kind(p) in asked)]
            if not near:
                near = [p for p in catalog.products if p.get("in_stock") and product_line(p) in asked_lines and (not asked or product_kind(p) in asked)][:1]
        else:
            near = [p for p, _ in shown if product_kind(p) in asked] or [p for p, _ in shown]
        sick = " Đang uống thuốc hoặc điều trị thì mình hỏi bác sĩ điều trị trước khi dùng nhé." if re.search(rf"\b(?:{_SICK})\b", n) else ""
        codes_miss = [str(p["product_code"]) for p in near][:2]
        return CuratedAnswer("need_missing", f"{_MISSING}.{sick}" if sick else _MISSING, codes_miss, image_mode="products" if codes_miss else "none", business_state="CONSULT_MISSING_FIELD")
    colors = _colors_in(message)
    if colors and pointed and re.search(r"\bmay hu\b|\bquai\b|\btui\b", n) and product_kind(pointed[0]) == "hop":
        p = pointed[0]
        count = re.search(r"(\d) (?:hũ|chén)", str(p["product_name"]))
        bag = ", kèm quai hoặc túi xách để biếu" if re.search(r"\b(?:quai|tui)\b", n) else ""
        return say("need_box", f"Dạ hộp màu {colors[0]} là {p['product_name']}, gồm {count.group(0) if count else 'đủ bộ'}, giá {fmt_vnd(int(p['price_vnd']))}{bag} ạ. Mình chọn mẫu này nhé?", [p])
    if not re.search(r"\bdi ung\b", n) and len(pointed) >= 2 and re.search(r"%|\bphan tram\b|\bty le\b", f"{message.lower()} {n}") and re.search(r"\byen\b", n):
        rows = [(p, m.group(1)) for p in pointed[:3] if (m := re.search(r"\((\d{2})%\)", str(p.get("ingredients") or "")))]
        if len(rows) == len(pointed[:3]):
            head = f"Dạ đều là {rows[0][1]}% tổ yến theo thành phần công bố ạ:" if len({x for _, x in rows}) == 1 else "Dạ theo thành phần công bố ạ:"
            body = "\n".join(f"- {p['product_name']}: {pct}% tổ yến, {'ngọt bằng Isomalt, ' if product_line(p) == 'khong_duong' else 'dùng đường phèn, ' if 'đường phèn' in str(p.get('ingredients') or '').lower() else ''}{_per_unit(p)}" for p, pct in rows)
            calm = re.search(r"\bkieng (?:duong|ngot)\b", n) or old.get("who") == "kieng_ngot" or old.get("sick")
            tail = "Mình kiêng đường thì chọn mẫu dùng Isomalt nhé." if calm and any(product_line(p) == "khong_duong" for p, _ in rows) else "Mình thích mẫu nào ạ?"
            return say("need_pct", f"{head}\n{body}\n{tail}", [p for p, _ in rows])
    if not re.search(r"\bdi ung\b", n) and ((re.search(r"\b(?:ty le|phan tram)\b", n) or "%" in message) and re.search(r"\byen\b", n) and shown or len(shown) >= 2 and re.search(r"\b(?:co|luong|nhieu|to) yen (?:nhu|ngang|bang) nhau\b", n)):
        rows = [(p, m.group(1)) for p, _ in shown if (m := re.search(r"\((\d{2})%\)", str(p.get("ingredients") or "")))]
        if rows:
            body = "\n".join(f"- {p['product_name']}: {pct}% tổ yến" for p, pct in rows)
            return say("need_pct", f"Dạ theo thành phần công bố:\n{body}\nMình thích mẫu nào ạ?", [p for p, _ in rows])
    if (which := re.search(r"\b(?:dong|hu|mau|loai|mon|goi) nao (?:\w+ )?(?:ghi |co )+", n)) and (key := next((k for k in _HAS if k in n[which.start():]), None)):
        pool = pointed if len(pointed) >= 2 else [p for p, _ in shown]
        yes = [p for p in pool if key in normalize_vn(str(p.get("ingredients") or ""))]
        no = [p for p in pool if p not in yes]
        if yes and no:
            note = " Từng dị ứng thì mình đưa nhãn cho bác sĩ xem trước khi dùng nhé." if old.get("allergy") else " Mình chọn mẫu nào ạ?"
            return say("need_has", f"Dạ {', '.join(str(p['product_name']) for p in yes)} có ghi {_HAS[key]} ạ. Thành phần của {', '.join(str(p['product_name']) for p in no)} không ghi {_HAS[key]}.{note}", [*yes, *no][:3])
    kept, _ = _split_excluded(n)
    kinds, lines = _hits(_KIND_RES, kept), _lines_in(kept)
    gone = _lines_in(_split_excluded(n)[1])
    stay = [(p, q) for p, q in shown if product_line(p) not in gone] if gone else []
    two = [(p, q) for p, q in shown if (not kinds or product_kind(p) in kinds) and (not lines or product_line(p) in lines)]
    if (said_brand := _brands_in(kept)) and len(mine := [(p, q) for p, q in shown if said_brand[0] in normalize_vn(str(p["product_name"]))]) == 2 and _DIFF_RE.search(n):
        two = mine
    if len(two) != 2 and len(shown) == 2 and re.search(r"\btiet kiem\b|\bhai\b|\bgap (?:doi|may)\b", n):
        two = shown
    if left := re.search(r"\b(?:bo|tru|khong lay|gat) (?:dong |hang |hieu )?(khanest|dtnest|okinawa|khasea)\b", n):
        rest = [(p, q) for p, q in shown if left[1] not in normalize_vn(str(p["product_name"]))]
        two, pointed = (rest, []) if len(rest) == 2 else (two, pointed)
    if len(two) == 2 and len({k for k in kinds if k != "hu"}) >= 2 and product_kind(two[0][0]) == product_kind(two[1][0]):
        two = []  # hỏi khay với lốc mà mới có hai khay: tìm đủ hai quy cách
    if len(flavs_cmp := _flavors_in(message, sure=True)) == 2 and re.search(r"\b(?:khac|so)\b", n) and ("nuoc_yen" in (old.get("lines") or []) or any(product_line(p) == "nuoc_yen" for p, _ in shown)):
        f_pair = [next((p for p in catalog.products if p.get("in_stock") and product_line(p) == "nuoc_yen" and fl in normalize_vn(str(p["product_name"]))), None) for fl in flavs_cmp]
        if all(f_pair) and f_pair[0] is not f_pair[1]:
            return say("need_vs", "Dạ hai mẫu cùng giá 300.000đ/hộp nhưng khác vị trái cây ạ:\n" + "\n".join(_row(p, 1, full=True) for p in f_pair) + "\nMình thích vị nào ạ?", f_pair)
    if shown and (len(two) != 2 or re.search(r"\b(?:hop|loc|khay)\b.*\b(?:4|bon|6|sau) hu (?:le|roi)\b|\b(?:4|bon|6|sau) hu (?:le|roi)\b.*\b(?:hop|loc|khay)\b|\b(?:5|12) goi\b|\bzip\b|\b(?:500|1000) ?gr?\b|\b1 ?(?:kg|ky)\b|\b15 cay\b", n)) and (_DIFF_RE.search(n) or re.search(r"\bkhac (?:nhau|moi|cho nao|gi|sao)\b|\bgap (?:doi|may)\b|\btiet kiem\b", n) or _SO_VOI_RE.search(n)):
        two = _pair_from(n, kinds, shown, old, catalog) or two
    if len(stay) == 2 and len(shown) > 2:
        two = stay  # "gạt vị sữa ra, còn 2 món kia lệch nhau mấy k"
    if len(two) != 2 and len(pointed) == 1 and lines and not re.search(r"\b(?:6|sau) hu\b|\b(?:hai|2) (?:kieu|loai|mau)\b", n) and _DIFF_RE.search(n):
        base, near = pointed[0], [(p, q) for p, q in shown if p is not pointed[0] and product_kind(p) == product_kind(pointed[0])]
        near.sort(key=lambda x: str(x[0]["product_name"]).split(" ")[0] != str(base["product_name"]).split(" ")[0])
        two = [(base, 1), near[0]] if near else two
    if len(two) != 2 and len(pointed) == 2 and _DIFF_RE.search(n):
        two = [(p, 1) for p in pointed]
    twins = _same_price_pair(message, n, old, catalog)
    if re.search(r"\bkhac (?:\w+ ){0,3}(?:cho nao|ra sao|the nao)\b|\bkhac (?:cho nao|nhau|gi|sao|vi|moi|cai gi|vo|ruot|chi)\b|\bso (?:cho|giup|gium|sanh)\b.*\bvoi\b|\bcung (?:dong|loai) (?:ha|a|khong|phai khong|(?:dung|chuan) khong)\b", n) and ("?" in message or re.search(r"\bso (?:cho|giup|gium|sanh)\b", n)):
        pair = twins or pointed if len(twins or pointed) == 2 else [p for p, _ in two] if len(two) == 2 else []
        brand = next((b for b in ("khanest", "dtnest", "okinawa", "khasea") if b in n), None)
        if brand and not pair and len(mine := [p for p, _ in shown if brand in normalize_vn(str(p["product_name"]))]) == 2:
            pair = mine  # "hai lốc KhaNest khác chỗ nào": đúng hai mẫu của hãng đó vừa gợi ý
        if len(pointed) == 1 and not pair:
            other = next((p for p, _ in shown if product_line(p) != product_line(pointed[0]) and product_kind(p) == product_kind(pointed[0])), None) or next(
                (p for p in _candidates({**old, "kinds": [product_kind(pointed[0])]}, catalog) if product_line(p) != product_line(pointed[0])), None)
            pair = [pointed[0], other] if other else []
        if len(kinds) == 2 and len(pointed) == 1 and (mate := next((p for p in catalog.products if p.get("in_stock") and product_line(p) == product_line(pointed[0]) and product_kind(p) in kinds and product_kind(p) != product_kind(pointed[0]) and str(p["product_name"]).split(" ")[0] == str(pointed[0]["product_name"]).split(" ")[0]), None)):
            pair = [pointed[0], mate]  # cùng một dòng, khác quy cách: hũ dùng thử và hộp
        if len(pair) == 2 and (product_kind(pair[0]) != product_kind(pair[1]) and len(kinds) == 2 or product_kind(pair[0]) == product_kind(pair[1]) or re.search(r"\bkhac (?:moi|vo)\b", n)):
            gap = abs(int(pair[0]["price_vnd"]) - int(pair[1]["price_vnd"]))
            same = pair[0]["price_vnd"] == pair[1]["price_vnd"]
            head = "Dạ hai mẫu cùng giá nhưng khác nhau ạ:" if same else "Dạ hai mẫu khác nhau ạ:"
            pack_note = ""
            if product_line(pair[0]) == product_line(pair[1]) and {product_kind(pair[0]), product_kind(pair[1])} == {"loc", "hop"}:
                pack_note = "\nKhác nhau chủ yếu ở quy cách đóng gói: lốc 6 hũ gọn nhẹ dùng hằng ngày tiết kiệm hơn, còn hộp quà 6 hũ đóng hộp cứng sang trọng hợp đi biếu tặng."
            tail = (pack_note + f"\nHai mẫu chênh nhau {fmt_vnd(gap)}.") if gap else pack_note
            if old.get("who") == "bau":
                tail += "\nMẹ bầu nên hỏi bác sĩ sản khoa trước khi dùng ạ."
            keep = " Mình cần loại không đường thì chọn mẫu dùng Isomalt nhé." if "khong_duong" in (old.get("lines") or []) and any(product_line(p) == "khong_duong" for p in pair) else " Mình thích mẫu nào ạ?"
            return say("need_vs", head + "\n" + "\n".join(_row(p, 1, full=True) for p in pair) + tail + "\n" + keep.strip(), pair)
    if len(two) == 2 and (_DIFF_RE.search(n) or _SO_VOI_RE.search(n) or re.search(r"\btiet kiem\b|\bgap (?:doi|may)\b", n)):
        (a, qa), (b, qb) = sorted(two, key=lambda x: int(x[0]["price_vnd"]) * x[1])
        ca, cb = int(a["price_vnd"]) * qa, int(b["price_vnd"]) * qb
        if ca == cb:
            if not re.search(r"\b(?:lech|chenh|cung gia|hon kem|khac)\b", n):
                return None
            return say("need_diff", f"Dạ hai mẫu cùng giá {fmt_vnd(ca)}, khác nhau ở thành phần ạ:\n{_row(a, qa, full=True)}\n{_row(b, qb, full=True)}\nMình thích mẫu nào ạ?", [a, b])
        na, nb = (f"{q} {_LABEL[product_kind(p)]} {p['product_name']}" if q > 1 else str(p["product_name"]) for p, q in ((a, qa), (b, qb)))
        if re.search(r"\bgap (?:doi|may)\b", n) and cb % ca == 0:
            return say("need_diff", f"Dạ {nb} giá {fmt_vnd(cb)}, gấp {cb // ca} lần {na} ({fmt_vnd(ca)}) ạ. Mình chọn mẫu nào ạ?", [b, a])
        guide = ""
        if old.get("who") == "be" and re.search(r"\b(?:nua hu|may hu|huong dan)\b", n):
            guide = " Bé 1 đến 3 tuổi dùng 1/2 đến 1 hũ mỗi ngày, vào bữa phụ sáng hoặc xế chiều ạ."
        taste = " Hai hộp đều có 2 chén rong nho và 2 chén ngũ vị, bản Premium khác ở hộp thiết kế cao cấp." if product_line(a) == product_line(b) == "che" and "premium" in normalize_vn(str(b["product_name"])) and "4 chen" in normalize_vn(str(a["product_name"])) else ""
        if qa == qb == 1 and product_line(a) == product_line(b) == "rong_nho":
            ga, gb = (re.search(r"(\d+) ?g", normalize_vn(str(p.get("unit") or ""))) for p in (a, b))
            if ga and gb and ga[1] == gb[1]:
                taste = f" Hai loại đều {ga[1]}g, {_LABEL[product_kind(b)]} thì {reason_of(b)}."
        if product_line(a) == product_line(b) == "khong_duong" and re.search(r"\bisomalt\b", n):
            taste += " Cả hai đều dùng chất tạo ngọt Isomalt, không đường kính."
        return say("need_diff", f"Dạ {na} giá {fmt_vnd(ca)}, rẻ hơn {nb} ({fmt_vnd(cb)}) là {fmt_vnd(cb - ca)} ạ.{taste}{guide} Mình chọn mẫu nào ạ?", [a, b])
    return None


def _pair_from(n: str, kinds: list[str], shown: list[tuple[dict[str, Any], int]], old: dict[str, Any], catalog: CatalogStore) -> list[tuple[dict[str, Any], int]]:
    """Hai món khách đang so: "khay với lốc", "hộp với 6 hũ rời", "cỡ 5 gói so với 12". Ưu tiên món vừa gợi ý, thiếu thì lấy đúng dòng, đúng hãng đó trong danh mục."""
    base = next((p for p, _ in shown if product_line(p) == "rong_nho"), shown[0][0]) if re.search(r"\b(?:zip|(?:5|12) goi)\b", n) else shown[0][0]
    kept, dropped = _split_excluded(n)
    off = {**old, "no_brands": [*(old.get("no_brands") or []), *_brands_in(dropped)]}
    named = _brands_in(kept)[:1] or list(dict.fromkeys(b for p, _ in shown if not _refused(p, off) for b in _brands_in(normalize_vn(str(p["product_name"])))))
    if product_line(base) == "rong_nho" and "khasea" not in kept and "okinawa" in named:
        named = ["okinawa", *[b for b in named if b != "okinawa"]]
    full_tag = lambda p: normalize_vn(f"{p['product_name']} {p.get('unit') or ''}").replace("gr", "g")
    packs = list(dict.fromkeys(re.findall(r"\b(5|12)\b", n)))
    if product_line(base) == "rong_nho" and len(packs) == 2:
        both = [next((p for p in catalog.products if p.get("in_stock") and product_line(p) == "rong_nho" and f"{x} goi" in full_tag(p)), None) for x in packs]
        return [(p, 1) for p in both] if all(both) else []
    if product_line(base) == "rong_nho" and re.search(r"\bzip\b", n) and len(packs) == 1:
        z = next((p for p in catalog.products if p.get("in_stock") and product_line(p) == "rong_nho" and product_kind(p) == "goi"), None)
        bx = next((p for p in catalog.products if p.get("in_stock") and product_line(p) == "rong_nho" and f"{packs[0]} goi" in full_tag(p)), None)
        return [(z, 1), (bx, 1)] if z and bx else []
    t_sizes = list(dict.fromkeys(re.findall(r"\b(500|1000)(?: ?gr?\b|\b)", re.sub(r"\b1 ?(?:kg|ky)\b", "1000", n))))
    if product_line(base) in ("thach", "thach_mem") and len(t_sizes) == 2:
        both = [next((p for p in catalog.products if p.get("in_stock") and product_line(p) == "thach" and f"{x}g" in full_tag(p)), None) for x in t_sizes]
        return [(p, 1) for p in both] if all(both) else []
    if product_line(base) in ("thach", "thach_mem") and "thach mem" in n and len(t_sizes) == 1:
        tm = next((p for p in catalog.products if p.get("in_stock") and product_line(p) == "thach_mem"), None)
        bg = next((p for p in catalog.products if p.get("in_stock") and f"{t_sizes[0]}g" in full_tag(p)), None)
        return [(bg, 1), (tm, 1)] if tm and bg else []
    if product_line(base) in ("thach", "thach_mem") and "15 cay" in n and len(t_sizes) == 1:
        bx = next((p for p in catalog.products if p.get("in_stock") and "15 cay" in full_tag(p)), None)
        bg = next((p for p in catalog.products if p.get("in_stock") and f"{t_sizes[0]}g" in full_tag(p)), None)
        return [(bx, 1), (bg, 1)] if bx and bg else []
    if "premium" in n and re.search(r"\b(?:4|bon) chen\b|\b(?:ban|loai|hop) thuong\b", n):
        both = [next((p for p in catalog.products if p.get("in_stock") and x in normalize_vn(str(p["product_name"]))), None) for x in ("premium", "cao cap 4 chen")]
        return [(p, 1) for p in both] if all(both) else []
    want = [(k, 1) for k in kinds if k != "hu"]
    if product_line(base) == "rong_nho" and re.search(r"\b(?:zip|goi zip)\b", n) and "hop" in kinds:
        want = [("goi", 1), ("hop", 1)]
    if (qh := re.search(r"\b(4|bon|6|sau) (?:hu|cai)\b", n)) and re.search(r"\bhu (?:\w+ )?(?:le|roi)\b", n):
        want.append(("hu", 4 if qh[1] in ("4", "bon") else 6))
    if len(want) != 2:
        return []
    parts = re.split(r"\b(?:voi|va|hay|hoac)\b", kept)
    for brand in named:  # cùng một hãng mới dễ so; hãng đầu không đủ hai quy cách thì xét hãng kế
        mates = [p for p in catalog.products if p.get("in_stock") and brand in _brands_in(normalize_vn(str(p["product_name"]))) and not _refused(p, off)]
        out = []
        for kind, q in want:
            said = next((x for part in parts if _hits(_KIND_RES, part) == [kind] and (x := _lines_in(part))), None)
            fit = [p for p in mates if product_kind(p) == kind and product_line(p) in (said or [product_line(base)])]  # "lốc tứ vị": theo đúng dòng khách nêu
            if fit:
                out.append((next((p for p, _ in shown if p in fit), None) or min(fit, key=lambda p: int(p["price_vnd"])), q))
        if len(out) == 2:
            return out
    return []


def _per_unit(p: dict[str, Any]) -> str:
    return f"{fmt_vnd(int(p['price_vnd']))}/{_LABEL[product_kind(p)]}"


def _kid_guide(n: str, need: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """"Bé 7 tuổi dùng hũ DTNest yến trẻ em theo nhãn thế nào": đọc đúng hướng dẫn ghi trên món khách hỏi."""
    if need["age"] is None or need["age"] < 1 or need["age"] >= 16 or not set(need["lines"]) & {"tre_em", "sua_yen"} or not need["brand"]:
        return None
    if not re.search(r"\b(?:theo nhan|nhan ghi|huong dan|lieu dung|dung the nao|ngay may|may hu|chung nhom|nhom|het (?:lun|luon)|chia (?:nua|doi|ra)|nua (?:hu|hay)|(?:ca|nguyen) hu|hay nguyen)\b", n):
        return None
    p = next((x for x in catalog.products if product_line(x) in need["lines"] and product_kind(x) == "hu" and need["brand"] in normalize_vn(str(x["product_name"]))), None)
    guide = str((p or {}).get("usage_guide") or "").strip().rstrip(".")
    if not guide:
        return None
    return CuratedAnswer("need_guide", f"Dạ theo hướng dẫn của {p['product_name']}: {guide[:1].lower() + guide[1:]} ạ.", [str(p["product_code"])], image_mode="products")


def read_need(message: str) -> dict[str, Any]:
    need = _read_need(message)
    if re.search(r"\bdi ung (?:\w+ )?(?:sua|lactose)\b|\bkhong dung nap (?:duoc )?(?:sua|lactose)\b", _norm(message)):
        need["lines"] = [x for x in need["lines"] if x != "sua_yen"]
        need["no_lines"] = list(dict.fromkeys([*need["no_lines"], "sua_yen"]))  # sữa yến có bột sữa: không gợi ý cho người dị ứng sữa
    return need


def answer_need(message: str, ctx: dict[str, Any], catalog: CatalogStore) -> CuratedAnswer | None:
    """Trả lời luồng 3, đồng thời ghi điều kiện vào ctx["need"] để lượt sau dùng tiếp. None: không phải việc của luồng 3."""
    n = _norm(message)
    # Fail-closed: câu đặt hàng rõ món + số lượng (kể cả có kèm vế hỏi phụ "tiện hỏi...") -> nhường luồng đặt hàng
    first_raw = re.split(r"[,;.?!]|\btien hoi\b|\bcho hoi\b", message, maxsplit=1, flags=re.IGNORECASE)[0]
    first_clause = _norm(first_raw)
    if (
        re.search(
            r"\b(?:lay|dat|mua|chot)\b(?:\s+(?:cho|giup|gium))?(?:\s+(?:em|anh|chi|minh|toi|co|chu|bac))?\s+\d{1,2}\s+(?:hop qua|hop|hu|loc|khay|goi|tui|chen|tho)\b",
            first_clause,
        )
        and not re.search(
            r"\b(?:neu|thi tong|thi het|duoc khong|bao nhieu|ngan sach|tam|khoang|duoi|lech|chenh|sao|so voi|khac|voi nguyen hop|hay )\b",
            first_clause,
        )
    ):
        return None
    old = ctx.get("need") if isinstance(ctx.get("need"), dict) else None
    if re.search(r"\bmua nhieu\b", n):
        return None  # hỏi mua số lượng nhiều
    if re.search(r"\b(?:DT|KN|KS|BJ)-?[A-Z0-9]{3,}\b|\bHCY[A-Z]*\b", message):
        return None  # khách nêu đúng mã món
    from app.need_situations import answer_situation

    if re.match(r"(?:(?:vay|the|ok|oke|thoi|cho|lay|em|anh|chi|minh) )*(?:\d{1,2}|mot|hai|ba|bon|nam|sau) (?:hu|hop|loc|khay|goi|tui|chen)\b(?! (?:nao|gi|le hay|hay|(?:qua )?yen(?: (?:di|nha|nhe|a|em|shop))*$))", n) and "?" not in message and _amounts(message, n) == (None, None) and not _DIFF_RE.search(n) and not re.search(r"\b(?:bao nhieu|sao|the nao|may|khong|hay)\b", n) and re.search(r"\b(?:chen|yen|che|rong|thach|dong trung|tu vi|duong|loai (?:do|nay)|cai (?:do|nay)|canxi)\b", n.split(" ", 2)[-1]):
        return None  # "vậy 2 hộp 4 chén": khách đã chốt món và số lượng, việc của luồng 4
    if n and (case := answer_situation(message, n, ctx, catalog)) is not None:
        if old and ctx.get("need") is old:
            ctx["need"] = {**old, "shown": [[c, 1] for c in case.product_codes]}
        return case
    if not n or len(n.split()) > 45 or _CONTACT_RE.search(n):
        return None
    cap_inline_m = re.search(
        r"\b(?:du|tam|khoang|ngan sach|co|voi|het|mua|lay)\s*(\d{2,4})\s*(?:k|nghin|ngan)\b",
        n,
    )
    cap_inline = int(cap_inline_m.group(1)) * 1000 if cap_inline_m else None
    budget_fill_ask = bool(
        re.search(
            r"\b(?:lay (?:toan bo|het|lam sao|sao cho|cho) (?:du )?|mua (?:toan bo|het|lam sao|cho du)|lam sao (?:cho )?du|toan bo|duoc bao nhieu|mua duoc may|lay duoc may)\b",
            n,
        )
        and (_amounts(message, n)[1] or cap_inline or (old and old.get("high")))
    )
    if _ORDER_RE.search(n) and not budget_fill_ask and not (_DIFF_RE.search(n) and re.search(r"\b(?:sao|bao nhieu|may|nhieu khong|the nao)\b|\?", n + message[-3:]) or "?" in message and re.search(r"\b(?:con du|vua|vuot|bao nhieu|may|het nhieu|tiet kiem)\b", n)):
        return None
    if _BUY_QTY_RE.search(n) and not budget_fill_ask and not _LOOK_RE.search(n) and "?" not in message and _amounts(message, n) == (None, None):
        return None
    # "500k lấy toàn bộ yến sữa cho anh đi" / "DTNest - TPBS Sữa yến 70ml: 60.000đ lấy làm sao đủ 500k"
    if budget_fill_ask:
        cap = int(_amounts(message, n)[1] or cap_inline or (old.get("high") if old else 0) or 0)
        if cap >= 30_000:
            req_lines = _lines_in(n) or (old.get("lines") if old else []) or (
                [product_line(p)] if (old and old.get("shown") and (p := catalog.get_by_code(old["shown"][0][0]))) else []
            )
            # Khi khách đã nêu đích danh "sữa yến" (VD: "500k lấy toàn bộ sữa yến cho bé") mà không hỏi thêm "yến chưng"
            # -> chỉ giữ đúng dòng sua_yen, tránh bị "cho bé" kéo thêm dòng tre_em đè mất sữa yến
            if "sua_yen" in req_lines and not re.search(r"\byen chung\b|\byen thuong\b", n):
                req_lines = ["sua_yen"]
            req_brand = next(iter(_brands_in(n)), None)
            wants_70ml = bool(re.search(r"\b70\s*ml\b", n)) and not re.search(r"\b(?:khay|loc|hop)\b", n)
            pool = [
                p for p in catalog.products
                if p.get("in_stock")
                and (not req_lines or product_line(p) in req_lines)
                and (not req_brand or req_brand in normalize_vn(str(p["product_name"])))
                and int(p["price_vnd"]) <= cap
            ]
            if pool:
                if wants_70ml:
                    jar = next((p for p in pool if product_kind(p) == "hu"), pool[0])
                    cnt_j = cap // int(jar["price_vnd"])
                    tot_j = cnt_j * int(jar["price_vnd"])
                    rem_j = cap - tot_j
                    rem_txt = f" (còn dư {fmt_vnd(rem_j)})" if rem_j else " (vừa đủ)"
                    pack = next((p for p in pool if product_kind(p) in ("khay", "loc", "hop") and int(p["price_vnd"]) <= cap), None)
                    lines_out = [
                        f"Dạ với ngân sách {fmt_vnd(cap)}, em tính số lượng phù hợp ạ:",
                        f"- {jar['product_name']}: {cnt_j} hũ × {fmt_vnd(int(jar['price_vnd']))} = {fmt_vnd(tot_j)}{rem_txt}",
                    ]
                    pics = [jar]
                    if pack and pack is not jar:
                        cnt_p = cap // int(pack["price_vnd"])
                        tot_p = cnt_p * int(pack["price_vnd"])
                        lines_out.append(
                            f"- Hoặc chọn tiết kiệm hơn: {cnt_p} {_LABEL[product_kind(pack)]} {pack['product_name']} = {fmt_vnd(tot_p)}"
                        )
                        pics.append(pack)
                    lines_out.append("Anh/chị muốn chọn phương án nào để em ghi đơn ạ?")
                    base_need = {**(old or read_need(message)), "high": cap, "lines": req_lines}
                    ctx["need"] = {**base_need, "shown": [[str(p["product_code"]), 1] for p in pics]}
                    return CuratedAnswer("need_count", "\n".join(lines_out), [str(p["product_code"]) for p in pics], image_mode="products")
                # Nhóm có nhiều quy cách (VD: Sữa yến có Hũ 60k + Khay 230k): tính sẵn số lượng cho từng quy cách trong mức tiền
                pool_sorted = sorted(pool, key=lambda p: (product_kind(p) == "hu", -int(p["price_vnd"])))[:3]
                lines_out = [f"Dạ với ngân sách {fmt_vnd(cap)}, em tính các phương án vừa tầm ạ:"]
                for p in pool_sorted:
                    cnt = cap // int(p["price_vnd"])
                    tot = cnt * int(p["price_vnd"])
                    unit_lbl = _LABEL.get(product_kind(p), "phần")
                    lines_out.append(f"- {p['product_name']}: {cnt} {unit_lbl} × {fmt_vnd(int(p['price_vnd']))} = {fmt_vnd(tot)}")
                lines_out.append("Anh/chị muốn chọn phương án nào để em ghi đơn ạ?")
                base_need = {**(old or read_need(message)), "high": cap, "lines": req_lines}
                ctx["need"] = {**base_need, "shown": [[str(p["product_code"]), 1] for p in pool_sorted]}
                return CuratedAnswer("need_count", "\n".join(lines_out), [str(p["product_code"]) for p in pool_sorted], image_mode="products")
    if old and (more := _ask_about_shown(message, n, old, catalog)) is not None:
        old = _remember_refused(old, message)
        ctx["need"] = {**old, "shown": [[c, 1] for c in more.product_codes]} if more.rule in ("need_within", "need_box", "need_diff", "need_vs", "need_total") else old
        return more
    if not old and re.search(r"\b(?:6|sau) hu\b", n) and re.search(r"\b(?:roi|le)\b", n) and re.search(r"\bhop\b", n) and _DIFF_RE.search(n):
        # "6 hũ mua rời mắc hơn hộp quà hay rẻ hơn": so giá món vừa nói tới, không phải đặt 6 hộp
        seen = [c for c in ctx.get("last_product_codes") or [] if catalog.get_by_code(c)]
        ask = {**read_need(""), "ask_line": False, "ask_gap": True, "flavors": [], "shown": [[c, 1] for c in seen[:3]]}
        if seen and (more := _ask_about_shown(message, n, ask, catalog)) is not None and more.rule == "need_diff":
            ctx["need"] = ask
            return more
    if _NOT_MINE_RE.search(n) or re.search(r"\b(?:nam trong muc|vua tien|con du|du may k|thua bao nhieu)\b", n):
        return None
    new = read_need(message)
    new["same_price"] = bool(re.search(r"\bgia (?:ngang|bang) nhau\b|\bcung (?:muc )?gia\b|\bngang gia\b", n))
    new["ask_line"], new["ask_gap"] = bool(new["allergy"] and re.search(r"\bday chuyen\b|\bchung chuyen\b", n)), bool(_DIFF_RE.search(n))
    topic_drink = "nuoc_yen" in new["lines"] or bool(old and "nuoc_yen" in (old.get("lines") or [])) or bool(re.search(r"\b(?:do uong|nuoc uong)\b", n))
    new["flavors"] = [k for k in _flavors_in(message, sure=topic_drink) if k not in new["no_flavors"]]
    if new["flavors"] and not new["lines"] and re.search(r"\b(?:do uong|nuoc uong)\b", n):
        new["lines"] = ["nuoc_yen"]
    if not new["who"] and re.search(r"\b(?:khong|ko|k) (?:co )?sua\b", n):
        seen_last = [catalog.get_by_code(c) for c in (ctx.get("last_product_codes") or [])[:3]]
        if seen_last and all(p and product_line(p) in ("tre_em", "sua_yen") for p in seen_last):
            new["who"] = "be"
            new["no_lines"] = list(dict.fromkeys([*new["no_lines"], "sua_yen"]))
    if old and (guide := _kid_guide(n, {**new, "age": new["age"] if new["age"] is not None else old.get("age") if old.get("who") == "be" else None, "lines": new["lines"] or old.get("lines") or ["tre_em"] * (old.get("who") == "be")}, catalog)) is not None:
        return guide
    if new["who"] == "be" and new["age"] is not None and new["age"] < 1 and re.search(r"\byen\b", n) and re.search(r"\b(?:mua|bieu|tang|chon|goi y|xem|tu van|nem|mieng|tap an|an thu)\b", n):
        ctx["need"] = {**new, "shown": []}
        return CuratedAnswer(
            "need_infant", "Dạ bé dưới 1 tuổi chưa nên dùng yến ạ, kể cả ăn thử một ít. Yến trẻ em bên em dùng cho bé từ 1 tuổi trở lên. Mình có muốn em gợi ý yến cho ba mẹ bé không ạ?",
            [], image_mode="none",
        )
    more_money = False
    if old and old.get("high") and (plus := re.search(r"\bthem (?:duoc |vo |vao )?(\d{2,3})k\b", n)):
        new["low"], new["high"] = None, int(old["high"]) + int(plus.group(1)) * 1000  # "thêm được 40k": cộng vào số tiền đã nói
        more_money = True
    budget = new["low"] is not None or new["high"] is not None
    exact = budget and new["low"] == new["high"] and re.search(r"\b(?:mon|mau|loai|thu|hang) (?:nao|gi)\b|\bco (?:gi|chi)\b", n)
    about = (
        exact
        or budget and (new["gift"] or new["snack"] or new["who"] == "chay" or bool(new["no_brands"] or new["no_lines"] or new["no_kinds"]))
        or new["lines"] or new["kinds"] or new["six"] or new["yen"] or new["flavors"]
        or budget and (new["want"] or new["asks_many"])
        or new["who"] in ("be", "lon_tuoi") and re.search(r"\b(?:loai|mon|mau|dong) (?:nao|cho|gi)\b", n)
    )
    if not budget and _INFO_RE.search(n) and not (new["want"] or 0) >= 2 and not re.search(r"\bmoi cach\b", n) and not (new["sick"] and new["who"] == "lon_tuoi" and re.search(r"\b(?:loai|mau|mon|dong) nao\b", n)):
        return None
    if not budget and not new["who"] and not new["want"] and re.search(r"\b(?:coi|xem|gui|cho|xin) (?:\w+ )?(?:hinh|anh)\b", n) and re.search(r"\b(?:hình|ảnh)\b", message, re.IGNORECASE):
        return None  # xin hình một món: việc của lớp ảnh, không gợi ý lại
    fresh = bool((budget or new["who"]) and about and (_ASK_RE.search(n) or budget and len(n.split()) >= 5))  # "tầm 250-400k, dạng nhiều hũ để trong bếp": nêu tiền và kiểu món là đang nhờ gợi ý
    changed = budget or new["lines"] or new["kinds"] or new["no_lines"] or new["no_kinds"] or new["no_brands"] or new["must"] or new["flavors"] or new["both"] or new["want"]
    follow = bool(old and changed and (_FOLLOW_RE.search(n) or new["both"] or new["lines"] and _ASK_RE.search(n) and not _INFO_RE.search(n)))
    follow = follow or more_money
    # "100k mua được gì cho má", "tầm ba trăm", "con gái 12 tuổi đang ôn thi": đủ để gợi ý dù không có chữ "tư vấn"
    if not fresh and not _INFO_RE.search(n) and len(n.split()) <= 12:
        fresh = bool(
            budget and (new["who"] and re.search(r"\b(?:mua|co|duoc) (?:\w+ )?gi\b", n) or re.fullmatch(r"(?:tam|khoang|ngan sach) \d{2,4}k", n) and not old)
            or new["who"] == "be" and new["age"] is not None and 1 <= new["age"] < 16 and not new["lines"] and "?" not in message and re.search(r"\b(?:on thi|di hoc|hoc nhieu)\b", n)
        )
    if not fresh and not follow:
        return None
    if new["who"] == "bau" and _EARLY_RE.search(n):
        ctx["need"] = {**new, "shown": []}  # 3 tháng đầu hoặc đang nghén: chưa gợi ý yến dù có nêu tiền
        return None
    if new["who"] == "bau" and not budget and not new["sick"] and len(new["lines"]) < 2 and not (new["asks_many"] and new["kinds"] and re.search(r"\bthang (?:thu )?(?:[4-9]|tu|nam|sau|bay|tam|chin)\b", n)):
        ctx["need"] = {**new, "shown": []}  # lớp chăm sóc mẹ bầu trả lời; nhớ nhu cầu cho lượt sau
        return None
    # Nếu khách quay lại hỏi tìm hiểu chung một dòng sản phẩm (VD: "Tôi muốn tìm hiểu sản phẩm yến chưng cho bé")
    # mà không nêu hãng/ngân sách -> không giữ dính bộ lọc cũ (brand/lines/high) từ lượt trước
    if re.search(r"\b(?:tim hieu|co nhung loai nao|cac loai|bang gia)\b", n) and not budget and not new["brand"]:
        return None
    need = _merge(old, new, n) if follow and not (fresh and new["who"] and budget and not (new["who"] == "lon_tuoi" and old.get("who") in (None, "kieng_ngot", "lon_tuoi") and "khong_duong" in (old.get("lines") or []) and not new["lines"])) else new
    lead = ""
    if "viet quat" in need["flavors"] and "nuoc_yen" in need["no_lines"]:
        need["flavors"], need["kinds"] = [], []
        lead = f"Dạ vị Việt quất đang tạm hết hàng ạ. {_money_head(need)[:1].upper() + _money_head(need)[1:]} thì có:" if budget else "Dạ vị Việt quất đang tạm hết hàng ạ. Bên em có:"
    if "viet quat" in need["flavors"] and not any(p.get("in_stock") and "viet quat" in normalize_vn(str(p["product_name"])) for p in catalog.products):
        need["flavors"] = [x for x in need["flavors"] if x != "viet quat"]
        need["no_flavors"] = list(dict.fromkeys([*need["no_flavors"], "viet quat"]))
        lead = "Dạ vị Việt quất đang tạm hết hàng ạ. Mình xem vị khác cùng giá nhé:"
    if budget and need["high"] and re.search(r"\bghep\b|\btong (?:tien )?(?:cho )?(?:2|hai) mon\b", n):
        combo_lines = [x for x in need["lines"] if x in {"rong_nho", "thach", "thach_mem", "che", *_ADULT_YEN}]
        adult_in = [x for x in combo_lines if x in _ADULT_YEN]
        non_adult_in = list(dict.fromkeys(x for x in combo_lines if x not in _ADULT_YEN))
        combo_groups: list[set[str]] = []
        if len(set(combo_lines)) == 2:
            uniq = list(dict.fromkeys(combo_lines))
            combo_groups = [{uniq[0]}, {uniq[1]}]
        elif adult_in and len(non_adult_in) == 1:
            combo_groups = [set(adult_in), {non_adult_in[0]}]
        if len(combo_groups) == 2:
            ga, gb = combo_groups
            pool = [
                p for p in catalog.products
                if p.get("in_stock")
                and product_line(p) not in need["no_lines"]
                and product_kind(p) not in need["no_kinds"]
                and not any(b in normalize_vn(str(p.get("product_name") or "")) for b in need.get("no_brands") or [])
            ]
            pairs = sorted(
                (
                    (a, b)
                    for a in pool if product_line(a) in ga
                    for b in pool if product_line(b) in gb and int(a["price_vnd"]) + int(b["price_vnd"]) <= need["high"]
                ),
                key=lambda x: -(int(x[0]["price_vnd"]) + int(x[1]["price_vnd"])),
            )
            pairs = [x for i, x in enumerate(pairs) if not any(x[0] is y[0] for y in pairs[:i])][:2]
            if pairs:
                body = "\n".join(f"- {a['product_name']} ({fmt_vnd(int(a['price_vnd']))}) + {b['product_name']} ({fmt_vnd(int(b['price_vnd']))}) = {fmt_vnd(int(a['price_vnd']) + int(b['price_vnd']))}" for a, b in pairs)
                codes = list(dict.fromkeys(str(p["product_code"]) for x in pairs for p in x))[:3]
                ctx["need"] = {**need, "shown": [[c, 1] for c in codes]}
                return CuratedAnswer("need_combo", f"Dạ {_money_head(need)} thì ghép được:\n{body}\nMình thích cặp nào ạ?", codes, image_mode="products")
    need["fly"] = bool(_FLY_RE.search(unicodedata.normalize("NFC", message).lower())) and not _ABROAD_RE.search(n)
    need["ask_schedule"] = bool(need["sick"] and re.search(r"\b(?:may buoi|moi tuan|lich dung|tinh rieng|theo tuoi)\b", n))
    picks = choose(need, catalog)
    if len(picks) == 1 and fresh and not new["who"] and re.search(r"\bco (?:\w+ ){1,8}?(?:khong|ko|k|hong)\b", n):
        need["yes_no"] = True  # "chỉ có 40k thì có hũ nào không": câu có/không về một món; lớp cũ đã nêu giá món thì giữ
    if not picks:
        if not budget or not (pool := _candidates(need, catalog)):
            return None
        near = min(pool, key=lambda p: abs(int(p["price_vnd"]) - int(need["high"] or need["low"] or 0)))
        ctx["need"] = {**need, "shown": [[str(near["product_code"]), 1]]}
        return CuratedAnswer(
            "need_none", f"Dạ {_money_head(need)} thì bên em chưa có mẫu đúng ý mình ạ. Gần nhất là:\n{_row(near, 1)}\nMình xem mẫu này được không ạ?",
            [str(near["product_code"])], image_mode="products", business_state="CONSULT_NO_BUDGET_MATCH",
        )
    ctx["need"] = {**need, "shown": [[str(p["product_code"]), q] for p, q in picks]}
    ans = _render("need_pick", need, picks, say_money=budget, lead=lead)
    if (cap := need.get("high")) and re.search(r"\b(?:2|hai)\s+hop\b", n):
        wants_sugar_free = (
            need.get("who") == "kieng_ngot"
            or "khong_duong" in (need.get("lines") or [])
            or bool(re.search(r"\b(?:kieng ngot|kieng duong|khong duong|it ngot|tieu duong|isomalt)\b", n))
        )
        gift_2 = [
            p for p in catalog.products
            if p.get("in_stock")
            and product_kind(p) == "hop"
            and "hop qua" in normalize_vn(f"{p['product_name']} {p['unit']}")
            and int(p["price_vnd"]) * 2 <= int(cap)
            and (not wants_sugar_free or product_line(p) == "khong_duong")
            and (need.get("who") == "be" or product_line(p) not in ("tre_em", "sua_yen"))
        ]
        if gift_2:
            best_pair = max(gift_2, key=lambda p: int(p["price_vnd"]))
            bp_price = int(best_pair["price_vnd"])
            pair_note = f"Nếu muốn mua 2 hộp quà trong mức {fmt_vnd(int(cap))}, anh/chị chọn 2 {best_pair['product_name']} (2 × {fmt_vnd(bp_price)} = {fmt_vnd(bp_price * 2)}) là vừa tầm ạ."
            if "\nMình thích mẫu nào ạ?" in ans.reply:
                new_reply = ans.reply.replace("\nMình thích mẫu nào ạ?", f"\n{pair_note}\nMình thích mẫu nào ạ?")
            elif "\nMình xem mẫu này được không ạ?" in ans.reply:
                new_reply = ans.reply.replace("\nMình xem mẫu này được không ạ?", f"\n{pair_note}\nMình xem mẫu này được không ạ?")
            else:
                new_reply = f"{ans.reply}\n{pair_note}"
            new_codes = list(dict.fromkeys([*ans.product_codes, str(best_pair["product_code"])]))
            ans = CuratedAnswer(ans.rule, new_reply, new_codes, image_mode=ans.image_mode)
            ctx["need"]["shown"] = [[c, 1] for c in new_codes]
    if len(picks) == 1 and product_kind(picks[0][0]) == "hu" and re.search(r"\b(?:1|mot) hu\b.*\b(?:2|hai) hu\b", n) and (cap := need.get("high")) and int(picks[0][0]["price_vnd"]) * 2 <= int(cap):
        price = int(picks[0][0]["price_vnd"])
        ans = CuratedAnswer(ans.rule, ans.reply.replace("\nMình xem mẫu này được không ạ?", f"\n1 hũ giá {fmt_vnd(price)}, 2 hũ giá {fmt_vnd(price * 2)} (chưa gồm phí giao) ạ.\nMình xem mẫu này được không ạ?"), ans.product_codes, image_mode=ans.image_mode)
    if _ABROAD_RE.search(n):
        ans = CuratedAnswer(ans.rule, f"{ans.reply}\n{_CUSTOMS}", ans.product_codes, image_mode=ans.image_mode)
    return ans


def covers_message(message: str, reply: str) -> bool:
    """Tin hỏi nhiều ý (giá, % tổ yến, ưu đãi, quy cách khác) thì câu gợi ý chỉ được trả lời thay khi đáp đủ các ý đó."""
    n, r = normalize_vn(message), normalize_vn(reply)
    if re.search(r"\bgia (?:bao nhieu|sao|the nao|nhieu)\b|\bbao (?:nhieu )?tien\b", n) and not re.search(r"\d{2,3}\.000đ", reply):
        return False
    if re.search(r"\bphan tram\b|%|\bham luong\b", message.lower() + " " + n) and "%" not in reply:
        return False
    if re.search(r"\bco giam\b|\bgiam gia\b|\bkhuyen mai\b|\buu dai\b|\bvoucher\b", n) and not re.search(r"\bgiam\b|\btang\b|\buu dai\b", r):
        return False
    if re.search(r"\bkhac (?:nhau|gi)\b", n) and "thanh phan cong bo" in r:
        return False
    return all(k in r for k in re.findall(r"\bco (loc|khay|hop qua)\b[^,.?]*\b(?:khong|ko|k|hong)\b", n))


def breaks_need(reply: str, mode: str, need: dict[str, Any], picks: list[str], catalog: CatalogStore) -> bool:
    """Câu trả lời sẵn có không đáp đúng nhu cầu khách vừa nêu: món vượt tiền, sai dòng/đối tượng, hoặc không đưa món nào.
    Câu của Gemini/Qwen chỉ xét món sai; câu tư vấn sức khỏe đã có thì giữ, trừ khi người dùng đang theo dõi đường huyết."""
    said = [p for c in codes_mentioned_in_reply(reply, catalog) if (p := catalog.get_by_code(c))]
    local = mode.startswith(("curated_answer:", "local_mvp", "tier1_"))
    if not local and not said:
        return False
    if re.match(r"curated_answer:(?:care_|l6_|kids?_|flow)", mode) and not need.get("sick") and not (need.get("low") or need.get("high")):
        return False
    high, low = need.get("high"), need.get("low")
    if local and (high is not None or low is not None) and picks and not re.search(r"\d{2,3}\.000đ", reply):
        return True
    if local and picks and need.get("want") and len(re.findall(r"(?m)^- ", reply)) > need["want"]:
        return True  # khách xin 2 mẫu mà đưa cả danh sách
    if need.get("who") == "be" and {"tre_em", "sua_yen"} <= set(need.get("lines") or []) and len({product_line(p) for p in said}) < 2:
        return True  # hỏi cả hũ yến lẫn hũ sữa yến mà chỉ đưa một dòng
    if local and picks and len(reply) > 420 and not re.search(r"\?.*\?", reply):
        return True  # câu có sẵn quá dài, khách ngại đọc
    if local and picks and need.get("who") == "sep" and high is not None and said and picks[0] not in {str(p["product_code"]) for p in said}:
        return True  # quà cho sếp, đối tác: mẫu cao cấp nhất trong mức tiền phải có mặt
    if picks and high is not None and "vượt mức" in reply:
        return True  # bảo mọi món đều vượt tiền trong khi có món vừa tiền
    if need.get("yes_no") and re.search(r"\d{2,3}\.000đ", reply):
        return False
    if need.get("age") and need.get("who") == "be" and re.search(r"mấy tuổi", reply):
        return True  # khách đã nói tuổi bé rồi mà còn hỏi lại
    rows = [int(x.replace(".", "")) for x in re.findall(r"(?m)^- .*?(\d{1,3}(?:\.\d{3})+)đ", reply)]
    if len(said) < len(rows) and (high is not None or low is not None):  # tên món viết gọn ("DTNest hộp quà tứ vị"): soát theo giá từng dòng
        if any(high is not None and x > high or low is not None and x < low for x in rows):
            return True
        lines_said = [_hits([(k, v) for k, v in (("hop", "hop"), ("loc", "loc"), ("khay", "khay"), ("hu", r"hu(?! le)|hu le"))], normalize_vn(x)) for x in re.findall(r"(?m)^- (.*?)(?:\(|:)", reply)]
        off = sum(bool(k and (k[0] in need["no_kinds"] or need["kinds"] and k[0] not in need["kinds"])) for k in lines_said)
        other = [ln for x in re.findall(r"(?m)^- (.*?)(?:\(|:)", reply) if (ln := _lines_in(normalize_vn(x))) and need["yen"] and "che" in ln and "che" not in need["lines"]]
        return off * 2 >= len(rows) or bool(other)
    if any(_refused(p, need) for p in said):
        return True  # món khách đã nói không lấy
    if need.get("who") == "chay" and any(product_line(p) not in _VEGAN_LINES for p in said):
        return True  # món có tổ yến cho người ăn chay
    if need.get("who") == "be" and any(product_line(p) in _ADULT_YEN and product_line(p) not in (need.get("lines") or []) for p in said):
        return True  # yến người lớn cho bé
    if not said and need.get("flavors") and picks:
        return True  # khách nêu đúng vị mà câu cũ chỉ kể chung
    if not said:  # câu cũ gọi tắt tên dòng khách hỏi và có giá ("Thạch rong nho 216.000đ"): giữ
        return not (rows or re.search(r"\d{2,3}\.000đ", reply)) or not set(_lines_in(normalize_vn(reply))) & {*(need.get("lines") or []), *({"thach_mem"} if "thach" in (need.get("lines") or []) else set())}
    if high is not None and any(int(p["price_vnd"]) > int(high) for p in said):
        return True
    boxes = {str(p["product_code"]) for p in catalog.products if product_kind(p) == "hop"}
    if local and need.get("gift") and not need.get("kinds") and picks and picks[0] in boxes and not any(str(p["product_code"]) in boxes for p in said):
        return True  # hỏi quà biếu mà chỉ đưa hũ lẻ
    if local and need.get("gift") and need.get("who") != "be" and picks and any(product_line(p) in ("tre_em", "sua_yen") for p in said):
        return True  # quà cho người lớn mà lẫn hộp yến trẻ em
    if low is not None and (any if local and len(said) > 1 else all)(int(p["price_vnd"]) < int(low) for p in said):
        return True
    fit = {str(p["product_code"]) for p in _candidates(need, catalog)}
    kids = sum(product_line(p) in ("tre_em", "sua_yen") for p in said)
    if kids and high is not None and need.get("kinds") and need.get("yen") and need.get("who") != "be" and not set(need.get("lines") or []) & {"tre_em", "sua_yen"} and len(picks) >= len(said):
        return True  # "lốc yến tầm 250-400k" không nói mua cho bé: không lẫn yến trẻ em
    if need.get("who") != "be" and not set(need.get("lines") or []) & {"tre_em", "sua_yen"} and kids * (len(said) if need.get("who") else 2) > (0 if need.get("who") else len(said)):
        return True  # gợi ý yến trẻ em cho người lớn
    if sum(str(p["product_code"]) not in fit for p in said) * (3 if need.get("size") else 2) > len(said):
        return True
    if not local:
        return False
    if len(said) < min(2, len(picks)) and ((need.get("want") or 0) >= 2 or len(need.get("kinds") or []) >= 2 or need.get("asks_many")):
        return True  # khách xin vài mẫu mà chỉ đưa một mẫu
    asked = {_family_of(x) for x in need.get("lines") or []}
    if len(asked) >= 2 and asked & {_family_of(product_line(catalog.get_by_code(c))) for c in picks} - {_family_of(product_line(p)) for p in said}:
        return True
    named = set(need.get("lines") or [])  # khách nêu tên đúng 2 dòng yến mà câu cũ chỉ đưa 1
    return len(named) == 2 and named <= set(_ADULT_YEN) and bool(named & {product_line(catalog.get_by_code(c)) for c in picks} - {product_line(p) for p in said})


def whole_need_message(message: str) -> bool:
    """Tin nhiều câu nhưng cùng nói một nhu cầu có nêu khoảng tiền, không kèm câu hỏi thông tin: đọc cả tin, không tách từng câu."""
    n = _norm(message)
    return _amounts(message, n) != (None, None) and not _INFO_RE.search(n)
