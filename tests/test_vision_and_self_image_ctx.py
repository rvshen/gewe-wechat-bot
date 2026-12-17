"""回归测试：看图能力 + 长图缩放 + 跨进程发图上下文同步 + 日报/统计能力声明。全 mock。"""
import base64
import io
import sys
import tempfile
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import build_router
from features.capabilities import describe
from features.chat_context import ChatContext
from features.media_in import to_data_url
from features.settings import FeatureSettings
from models import normalize
from router import Reply
from tests.helpers import BOT, MEMBERS, ROOM, raw


class FakeLLM:
    def __init__(self):
        self.calls = []

    def chat(self, user, system=None, history=None, **kw):
        self.calls.append({"user": user, "system": system, "history": list(history or [])})
        return "这两张日报图我刚发的，看到啦" if isinstance(user, list) else "知道啦"


def _make_png(w: int, h: int) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), (240, 240, 245)).save(b, "PNG")
    return b.getvalue()


# 1) 长图缩放保持可读分辨率，普通图仍 ≤1024
normal_du = to_data_url(_make_png(3000, 2000))
normal_im = Image.open(io.BytesIO(base64.b64decode(normal_du.split(",", 1)[1])))
assert max(normal_im.size) == 1024, normal_im.size

tall_du = to_data_url(_make_png(1500, 5380))
tall_im = Image.open(io.BytesIO(base64.b64decode(tall_du.split(",", 1)[1])))
assert tall_im.size[1] == 2400 and tall_im.size[0] >= 650, tall_im.size
print("1. 普通图与长图自适应压缩 ✅")


# 2) 跨进程 ChatContext 同步：已启动的主进程能立即看到独立日报进程发出的图片记录，且互不覆盖
tmp = Path(tempfile.mkdtemp())
ctx_path = tmp / "chat_context.json"
st = FeatureSettings(None)
for k in ("chat_companion", "vision", "daily_report", "speech_stats"):
    st.set(ROOM, k, True)

png_bytes = _make_png(1500, 3600)
dl_calls = []


def _dl_img(xml, t):
    dl_calls.append((xml, t))
    return "http://oos.example/report.png"


def _mk_router(llm, sent_list):
    r = build_router(
        fetch_list=lambda x: MEMBERS,
        fetch_info=lambda x: {},
        sender=lambda m: sent_list.append(m),
        send_enabled=True,
        db_path=tmp / "stats.db",
        llm=llm,
        settings=st,
        allow_targets={ROOM},
        amap_tools=False,
        context_path=ctx_path,
        media_io={
            "download_voice": lambda xml, mid: "http://oos.example/v.silk",
            "download_image": _dl_img,
            "asr": lambda w: "",
            "fetch": lambda u: png_bytes,
        },
    )
    r.multi_async = False
    r.sleep = lambda s: None
    return r


main_llm = FakeLLM()
main_sent = []
main_router = _mk_router(main_llm, main_sent)  # 模拟常驻 callback_server 进程（先启动）

# 主进程先收到一条早间闲聊，初始化内存上下文
main_router.dispatch(normalize(raw("wxid_a", "早安各位", [])))

# 模拟独立 cron 进程 jobs/daily_report.py 发两张日报图
cron_sent = []
cron_router = _mk_router(FakeLLM(), cron_sent)
img1 = tmp / "r1.png"
img2 = tmp / "r2.png"
img1.write_bytes(png_bytes)
img2.write_bytes(png_bytes)
cron_router.deliver(Reply(ROOM, "📰【电波群】2026-12-16 今日群聊精华（01/02）\n活跃榜：阿帝(51条)", image_path=str(img1)))
cron_router.deliver(Reply(ROOM, "💡【电波群】2026-12-16 可执行商机（02/02）\n1. AI 电话助理", image_path=str(img2)))

# 3) 群友直接引用机器人刚发的日报图（未显式 @ 机器人），复现 2026-12-17 10:06:13
quote_self_img = (
    f"<msg><appmsg><title>这两个做的真的不错</title><type>57</type>"
    f"<refermsg><type>3</type><svrid>7517907084229624947</svrid>"
    f"<fromusr>{ROOM}</fromusr><chatusr>{BOT}</chatusr><displayname>黛西</displayname>"
    f"<content>&lt;?xml version=\"1.0\"?&gt;&lt;msg&gt;&lt;img aeskey=\"k\" cdnmidimgurl=\"u\"/&gt;&lt;/msg&gt;</content>"
    f"</refermsg></appmsg></msg>"
)
main_router.dispatch(normalize(raw("wxid_b", quote_self_img, [], mt=49)))

assert len(dl_calls) == 1, f"应下载被引用的图，实际 {dl_calls}"
assert len(main_llm.calls) == 1, main_llm.calls
call = main_llm.calls[-1]
assert isinstance(call["user"], list) and any(p.get("type") == "image_url" for p in call["user"]), call["user"]

hist_joined = "\n".join(f"{m['role']}:{m['content']}" for m in call["history"])
assert "[我发了一张图片]" in hist_joined, hist_joined
assert "2026-12-16 今日群聊精华" in hist_joined, hist_joined
assert "可执行商机" in hist_joined, hist_joined
assert "AI 日报：" in call["system"] and "不把小助手自己的发言计入活跃榜" in call["system"]
assert "发言统计：" in call["system"]
assert "看图：" in call["system"]
print("2. 跨进程日报发图同步 + 引用自己发的图走看图 + 能力清单 ✅")

# 再确认磁盘上的 chat_context.json 仍同时保留 cron 写的日报和主进程新写的对话（没被覆盖）
reloaded = ChatContext(ctx_path).entries(ROOM)
joined_disk = "\n".join(e["t"] for e in reloaded)
assert "早安各位" in joined_disk and "2026-12-16 今日群聊精华" in joined_disk and "这两个做的真的不错" in joined_disk, joined_disk
print("3. 磁盘上下文合并无覆盖 ✅")

# 4) 别人发的图：引用 + @小助手 能看图；不引用不误抓别人的图
dl_calls.clear()
img_xml = '<?xml version="1.0"?><msg><img aeskey="k2" cdnmidimgurl="u2" length="10"/></msg>'
main_router.dispatch(normalize(raw("wxid_a", img_xml, [], mt=3)))
main_router.dispatch(normalize(raw("wxid_b", "@小助手\u2005看看这张图里写的啥", [BOT])))
assert len(dl_calls) == 0, "未引用别人图片时不该误抓"
quote_other_img = (
    f"<msg><appmsg><title>@小助手\u2005看看这张图里写的啥</title><type>57</type>"
    f"<refermsg><type>3</type><svrid>888</svrid>"
    f"<fromusr>{ROOM}</fromusr><chatusr>wxid_a</chatusr><displayname>群友A</displayname>"
    f"<content>&lt;?xml version=\"1.0\"?&gt;&lt;msg&gt;&lt;img aeskey=\"k2\" cdnmidimgurl=\"u2\"/&gt;&lt;/msg&gt;</content>"
    f"</refermsg></appmsg></msg>"
)
main_router.dispatch(normalize(raw("wxid_b", quote_other_img, [BOT], mt=49)))
assert len(dl_calls) == 1 and isinstance(main_llm.calls[-1]["user"], list), dl_calls
print("4. 引用别人图片+@看图 & 不误抓未引用图 ✅")

# 5) 能力清单关闭时不泄露
bare = describe(lambda s, k: False, "g")
assert "AI 日报：" not in bare and "发言统计：" not in bare
print("5. 能力清单关闭状态兼容 ✅")

print("test_vision_and_self_image_ctx 全部通过 ✅")
