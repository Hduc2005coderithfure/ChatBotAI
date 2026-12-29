# Dùng: python nghiem_thu.py <worktree> [a|b|c ...]
import sys,asyncio,tempfile,logging,os,re
sys.stdout.reconfigure(encoding='utf-8')
R=sys.argv[1]; sys.path.insert(0,R); os.chdir(R); logging.disable(50)
import httpx
from app.config import Settings
from app.main import create_app
KHONG={}  # đơn rỗng
KD="đặt 2 hũ yến không đường DTNest"; OD={"DT-YKD70":2}; HQ="lấy 2 hộp quà yến đường phèn DTNest"; NL=r"ngoài chuyên môn|không có bán"
# (đợt, các lượt, đơn mong đợi hoặc None, regex phải có, regex cấm)
C=[
("a",["2 hộp quà yến đường phèn DTNest bao nhiêu tiền"],KHONG,r"290\.000|580\.000",None),
("a",["6 hũ yến không đường DTNest có được freeship không"],KHONG,"ship|giao",None),
("a",["5 hũ khanest đường phèn giá sao"],KHONG,r"37\.000|185\.000",None),
("a",["3 lốc yến tứ vị hết nhiêu vậy"],KHONG,None,"đã ghi nhận"),
("a",["2 hũ khanest đp"],{"KN-YDP70":2},None,None),
("a",["2 chục hũ khanest đp"],{"KN-YDP70":20},None,None),
("a",["hũ nào rẻ nhất lấy 5"],{"KN-YDP70":5},None,None),
("a",["hũ rẻ nhất 3 hũ"],{"KN-YDP70":3},None,None),
("a",["hũ nào rẻ nhất"],KHONG,r"37\.000","đã ghi nhận"),
("a",[KD,"đổi thành 5 hũ"],{"DT-YKD70":5},r"225\.000",None),
("a",["2 hũ dtnest đp","đổi tứ vị"],{"DT-YTV70":2},None,None),
("b",["bé nhà mình 5 tuổi uống yến loại nào","loại canxi có không","lấy 1 lốc"],{"KN-YKC70L6":1},None,None),
("b",["yến trẻ em KhaNest có mấy loại","loại canxi giá sao","cho mình 1 lốc"],{"KN-YKC70L6":1},None,None),
("b",["yến cho bé loại canxi","thôi lấy loại taurine","1 lốc"],{"KN-YKT70L6":1},None,None),
("b",["dtnest đường phèn bn","2 hũ"],{"DT-YDP70":2},None,None),
("b",["dtnest đường phèn bn","khanest đường phèn thì sao","2 hũ"],{"KN-YDP70":2},None,None),
("b",["mình muốn đặt yến tứ vị"],KHONG,r"50\.000[\s\S]*300\.000[\s\S]*320\.000",None),
("b",["baby joy việt quất còn không","vậy lấy vị dâu 2 hộp"],{"BJVD":2},None,None),
("c",[HQ,"mua thêm 1 hộp nữa thì sao"],{"DT-YDP70HQ":2},r"826\.500[\s\S]*tặng",NL),
("c",["yến đông trùng hạ thảo dùng sao","biếu được không"],KHONG,r"380\.000",NL),
("c",["yến đông trùng hạ thảo dùng sao","biếu được không","lấy 2 cái"],KHONG,"hộp|lốc|hũ",NL),
("c",["đặt 1 hộp chè yến 4 chén","mình có mã DTFOOD10"],{"CYH4":1},r"72\.000[\s\S]*408\.000",NL+"|DTFOOD10"),
("c",["lấy 2 hũ KN đp nha","có mã KHACHMOI20 áp dc ko"],{"KN-YDP70":2},r"150\.000[\s\S]*76\.000",NL+"|KHACHMOI20"),
("c",["KHACHMOI20"],KHONG,None,NL+"|KHACHMOI20"),
("c",["có 300k mua quà biếu sếp nên lấy gì"],KHONG,r"290\.000",r"3[2-9]0\.000|[4-9][0-9]0\.000"),
("c",["có 100k mua quà biếu sếp"],KHONG,None,r"240\.000đ phù hợp|480\.000|600\.000"),
("c",["đặt 1 hộp quà yến đường phèn KhaNest","giao trong 1 tiếng được không"],{"KN-YDP70HQ":1},"2(?:.|\\s+đến\\s+)4 giờ",NL),
("c",[KD,"Nguyen Van Test, 555, 1 duong Test, Nha Trang"],OD,"chưa (đúng|hợp lệ)",None),
("c",[KD,"đơn mình đủ chưa"],OD,None,NL),
]
for q in("thời tiết hôm nay thế nào","viết giúp mình đoạn code python","shop có bán điện thoại không","hôm nay đá bóng ai thắng"): C.append(("x",[KD,q],OD,None,r"45\.000|Bổ sung dưỡng chất"))
async def m():
    t=tempfile.mkdtemp(); ok=0; chon=[x for x in C if x[0]=="x" or len(sys.argv)<3 or x[0] in sys.argv[2:]]
    app=create_app(Settings(_env_file=None,ORCHESTRATOR_MODE="local",SESSION_SECRET_KEY="probe-key-minimum-32-bytes-long-xxxxx",DATABASE_URL="",LOCAL_SQLITE_PATH=t+"/p.db",LOCAL_SHEETS_RUNTIME_DIR=t+"/s",RATE_LIMIT_MAX_REQUESTS=9999,GEMINI_API_KEY="",GEMINI_DIRECT_FALLBACK_ENABLED=False,QWEN_ENABLED=False,N8N_WEBHOOK_URL=""))
    async with app.router.lifespan_context(app):
        for d,ts,don,co,cam in chon:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://t") as c:
                await c.post("/api/v1/sessions",json={"reset":True})
                for q in ts: j=(await c.post("/api/v1/chat/messages",json={"message":q})).json()
            b=str(j.get("reply")); its={i["product_code"]:i["qty"] for i in (j.get("draft_order") or {}).get("items",[])}
            loi=[]
            if don is not None and its!=don: loi.append(f"đơn={its}, cần {don}")
            if co and not re.search(co,b): loi.append("thiếu "+co)
            if cam and re.search(cam,b): loi.append("có nội dung cấm")
            ok+=not loi
            if loi: print(f"LỖI [{d}] {' → '.join(ts)}\n   {'; '.join(loi)}\n   bot: {b[:200]!r}")
    print(f"NGHIỆM THU: {ok}/{len(chon)}")
asyncio.run(m())
