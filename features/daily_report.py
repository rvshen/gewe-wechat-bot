"""功能 6：聊天总结日报（AI 双页精华版：今日群聊综合精华 + 可执行商机）。

数据：data/stats.db 的发言统计（messages）+ 当天消息正文（texts）+ 群成员实时昵称与头像（gewe）。
模型：一次调用 LLM 输出 JSON {summary, topics, titles, quotes, opp_lead, opportunities}（省额度，不分多次）。
输出：双页编辑风长图（render/report_card.py → imagehost → gewe postImage，依次发送 01/02 与 02/02）：
  - 01/02《今日群聊精华》：KPI 三栏卡 + 今日概览 + 热门话题（含叠排头像）+ 活跃榜 Top 8 + 时段分布 4 栏卡 + 群友称号 + 今日金句
  - 02/02《可执行商机》：3~5 张合规可落地商机圆角卡片 + 合规提示
  出图失败自动降级为结构化文字。

触发：
  群内 @小助手 日报 / 群聊总结 / 今日总结 / AI日报（「昨日总结」「昨日AI日报」→ 昨天）
  定时：python3 jobs/daily_report.py [--yesterday] [--room ID] [--date YYYY-MM-DD]
受开关 daily_report 控制（默认关）；只对模型白名单（=真发白名单）会话调模型。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

log = logging.getLogger("feature.daily_report")
TZ = ZoneInfo("Asia/Shanghai")
TRIGGERS = {"日报": 0, "群聊总结": 0, "今日总结": 0, "AI日报": 0, "ai日报": 0, "昨日总结": -1, "昨日AI日报": -1}
MAX_CHARS = 32000           # 喂给模型的聊天记录上限（字符），超出保留最近的
MIN_TEXT_MSGS = 5
MAX_TOPICS = 5
MAX_TITLES = 5
MAX_QUOTES = 3
MAX_OPPORTUNITIES = 5

SYSTEM = (
    "你是「黛西」，一位专业克制、幽默敏锐的 AI 社群编辑与商业分析师。"
    "你需要根据真实群聊记录提炼两页精华日报：① 今日群聊综合精华（概览、热门话题、群友称号、金句）；② 合规可落地的商业机会分析。"
    "严禁编造聊天记录中不存在的人物、数字或事件；商机板块严禁输出灰产、伪造证件/学籍、破解/绕过风控、侵犯隐私或违规荐股等踩线玩法。"
    "只输出严格合法的 JSON，不要 markdown 代码块，不要多余解释。"
)

PROMPT = """请分析微信群「{room}」{day} 的真实聊天记录，生成两页群聊日报（精华版）的数据 JSON。

## 输出要求
1. summary：2~3 句今日概览（60~100 字），概括今天群里聊了哪几大主线和整体氛围，口吻轻松利落。
2. topics：提取 1~{max_topics} 个热门话题（忽略纯灌水/表情）。每项：
   - topic：话题标题（6~14 字，有概括力）。
   - contributors：主要参与者群昵称数组（最多 4 人，按参与度排序，严格使用记录里的名字，不要输出 wxid）。
   - detail：1~2 句讲清谁说了什么、前因后果或结论（50~85 字，信息密度高、不啰嗦）。
3. titles：从活跃群友里选最多 {max_titles} 位授予今日称号（每人一个、不重复）。每项：
   - name：严格使用名单里的群昵称。
   - emoji：1 个贴合称号的常用彩色 Emoji（如 👑 🛠️ ⚡ 🎯 🤖 🔥 💡 🎙️）。
   - title：称号名（2~6 字，如 龙王、技术专家、破甲侠、互动达人、机器人园长，可结合当日内容创新）。
   - reason：一句话颁奖理由（18~34 字，结合具体发言表现）。
4. quotes：挑 0~{max_quotes} 句群友真实说过的有趣、有梗或有洞察的原话（不低俗、不攻击）。每项：
   - content：原话内容（保留原意，句末补齐中文句号/问号/感叹号）。
   - sender：发言人群昵称。
   - reason：一句话点评（10~22 字）。
5. opp_lead：一句话商机导语（26~40 字），给第 2 页《可执行商机》用。
6. opportunities：从今日群聊的真实实测、工具演化、用户痛点与变现案例中，提炼 3~{max_opportunities} 个**合规、可复制、可落地**的商业机会。每项：
   - emoji：1 个贴合主题的常用彩色 Emoji（如 🧊 🤖 ⚡ 📊 🛠️ 🎬 🌍 ✨）。
   - title：商机标题（8~16 字，直奔主题）。
   - desc：商机说明（48~64 字，紧凑到 2 行内讲清：群内实测依据 + 切入场景/产品形态 + 变现/交付落脚点）。
   - **合规红线**：坚决过滤灰产、刷单、伪造学籍/身份资料、破解/绕过风控、违规薅羊毛、违法荐股等灰色玩法；若当日无足够正经商机，宁缺毋滥（可少于 3 条或返回 []）。
7. JSON 格式铁律：所有字符串值内部严禁出现英文双引号 `"` 或未转义换行符，如需引用请一律使用中文直角引号「」；不要输出尾逗号。

## 群友数据（按发言数降序；count=消息数，avg_len=平均字数，night=0-6点消息数，emoji=表情数，image=图片数）
{users}

## 聊天记录（格式：[HH:MM] 名字: 内容）
{messages}

## 只返回如下 JSON，不要 markdown 代码块，不要多余文字：
{{"summary": "...",
 "topics": [{{"topic": "...", "contributors": ["..."], "detail": "..."}}],
 "titles": [{{"name": "...", "emoji": "👑", "title": "...", "reason": "..."}}],
 "quotes": [{{"content": "...", "sender": "...", "reason": "..."}}],
 "opp_lead": "...",
 "opportunities": [{{"emoji": "⚡", "title": "...", "desc": "..."}}]}}"""


def day_of(offset: int = 0, base: datetime | None = None) -> str:
    return ((base or datetime.now(TZ)) + timedelta(days=offset)).strftime("%Y-%m-%d")


def format_messages(texts: list[dict], limit: int = MAX_CHARS) -> str:
    lines = [f"[{datetime.fromtimestamp(t['ts'], TZ):%H:%M}] {t['name']}: {t['content'].replace(chr(10), ' ')}"
             for t in texts]
    out, size = [], 0
    for line in reversed(lines):          # 超长时保留最近的
        size += len(line) + 1
        if size > limit:
            break
        out.append(line)
    return "\n".join(reversed(out))


def _loads_tolerant(raw_json: str) -> dict:
    try:
        return json.loads(raw_json)
    except json.JSONDecodeError:
        cleaned = re.sub(r",\s*([}\]])", r"\1", raw_json)
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            repaired = re.sub(r'(?<=[^\s{\[:,])"(?=[^\s}\]:,])', "」", cleaned)
            return json.loads(repaired)


def _ensure_punct(s: str) -> str:
    s = (s or "").strip().strip("“”\"「」")
    if s and s[-1] not in "。！？…!?.":
        s += "？" if any(s.endswith(w) for w in ("吗", "呢", "嘛", "么", "吧")) and "水平" in s else "。"
    return s


def parse_json(text: str) -> dict:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.S)
    i, j = t.find("{"), t.rfind("}")
    if i == -1 or j == -1:
        raise ValueError("模型输出里没有 JSON")
    d = _loads_tolerant(t[i:j + 1])

    topics = []
    for x in (d.get("topics") or []):
        if not isinstance(x, dict):
            continue
        topic = str(x.get("topic") or "").strip()
        detail = str(x.get("detail") or "").strip()
        contribs = [str(c).strip() for c in (x.get("contributors") or []) if str(c).strip()][:4]
        if topic and detail:
            topics.append({"topic": topic, "contributors": contribs, "detail": detail})

    titles = []
    for x in (d.get("titles") or []):
        if not isinstance(x, dict):
            continue
        name = str(x.get("name") or "").strip()
        title = str(x.get("title") or "").strip()
        reason = str(x.get("reason") or "").strip()
        emoji = str(x.get("emoji") or "").strip()
        if name and title:
            titles.append({"name": name, "emoji": emoji, "title": title, "reason": reason})

    quotes = []
    for x in (d.get("quotes") or []):
        if not isinstance(x, dict):
            continue
        content = _ensure_punct(str(x.get("content") or ""))
        sender = str(x.get("sender") or "").strip()
        reason = str(x.get("reason") or "").strip()
        if content and sender:
            quotes.append({"content": content, "sender": sender, "reason": reason})

    opportunities = []
    for x in (d.get("opportunities") or []):
        if not isinstance(x, dict):
            continue
        title = str(x.get("title") or "").strip()
        desc = str(x.get("desc") or "").strip()
        if title and desc:
            opportunities.append({
                "emoji": str(x.get("emoji") or "💡").strip() or "💡",
                "title": title,
                "desc": desc,
            })

    return {
        "summary": str(d.get("summary") or "").strip(),
        "opp_lead": str(d.get("opp_lead") or "").strip(),
        "topics": topics[:MAX_TOPICS],
        "titles": titles[:MAX_TITLES],
        "quotes": quotes[:MAX_QUOTES],
        "opportunities": opportunities[:MAX_OPPORTUNITIES],
    }


def _enrich_members(rpt: dict) -> None:
    """用实时群昵称修正 stats.members，并构建 name -> avatar 元数据映射供渲染器查头像。"""
    members_meta = rpt.get("members_meta") or {}
    st = rpt.get("stats") or {}
    name_to_meta: dict[str, dict] = {}
    for wxid, meta in members_meta.items():
        info = {"wxid": wxid, **meta}
        for key in (meta.get("displayName"), meta.get("nickName")):
            k = (key or "").strip()
            if k:
                name_to_meta[k] = info
    resolved_members = []
    for m in st.get("members") or []:
        wxid = m.get("wxid", "")
        meta = members_meta.get(wxid) or {}
        shown = (meta.get("displayName") or meta.get("nickName") or m.get("name") or wxid).strip()
        entry = {
            "wxid": wxid,
            "name": shown,
            "count": int(m.get("count") or 0),
            "bigHeadImgUrl": meta.get("bigHeadImgUrl") or "",
            "smallHeadImgUrl": meta.get("smallHeadImgUrl") or "",
        }
        resolved_members.append(entry)
        if shown and shown not in name_to_meta:
            name_to_meta[shown] = entry
        old_n = (m.get("name") or "").strip()
        if old_n and old_n not in name_to_meta:
            name_to_meta[old_n] = entry
    rpt["active_members"] = resolved_members
    rpt["name_to_meta"] = name_to_meta


def report_text(rpt: dict) -> str:
    """结构化纯文字版（用于出图失败降级或单测校验）。"""
    st = rpt["stats"]
    peak = f" · 最热闹 {st['peak_hour']:02d}:00" if st.get("peak_hour") is not None else ""
    L = [f"📰【{rpt.get('room_name') or '本群'}】{rpt['day']} 群聊日报",
         f"消息 {st['total']} 条 · {st['speakers']} 人发言{peak}"]
    if rpt.get("summary"):
        L += ["", rpt["summary"]]
    if rpt.get("topics"):
        L += ["", "💬 热门话题"]
        for i, t in enumerate(rpt["topics"], 1):
            who = f"（{'、'.join(t.get('contributors') or [])}）" if t.get("contributors") else ""
            L.append(f"{i}. {t.get('topic', '')}{who}：{t.get('detail', '')}")
    members = rpt.get("active_members") or st.get("members") or []
    if members:
        L += ["", "🏆 活跃榜"] + [f"{i}. {m['name']} {m['count']} 条" for i, m in enumerate(members[:8], 1)]
    if rpt.get("titles"):
        L += ["", "🎖 群友称号"] + [
            f"· {t.get('name', '')}【{t.get('title', '')}】{t.get('reason', '')}" for t in rpt["titles"]
        ]
    if rpt.get("quotes"):
        L += ["", "✨ 今日金句"] + [
            f"「{q.get('content', '')}」—— {q.get('sender', '')}" for q in rpt["quotes"]
        ]
    if rpt.get("opportunities"):
        L += ["", "💡 可执行商机"]
        for i, opp in enumerate(rpt["opportunities"], 1):
            L.append(f"{i}. {opp.get('emoji', '💡')} {opp.get('title', '')}：{opp.get('desc', '')}")
    return "\n".join(L)


def page1_text(rpt: dict) -> str:
    st = rpt["stats"]
    L = [f"📰【{rpt.get('room_name') or '本群'}】{rpt['day']} 今日群聊精华（01/02）",
         f"消息 {st['total']} 条 · {st['speakers']} 人发言"]
    if rpt.get("summary"):
        L.append(rpt["summary"])
    topics = rpt.get("topics") or []
    if topics:
        L.append("热门话题：" + "；".join(t.get("topic", "") for t in topics[:5] if t.get("topic")))
    members = rpt.get("active_members") or st.get("members") or []
    if members:
        L.append("活跃榜：" + "、".join(f"{m['name']}({m['count']}条)" for m in members[:5]))
    return "\n".join(L)


def page2_text(rpt: dict) -> str:
    L = [f"💡【{rpt.get('room_name') or '本群'}】{rpt['day']} 可执行商机（02/02）"]
    for i, opp in enumerate(rpt.get("opportunities") or [], 1):
        L.append(f"{i}. {opp.get('emoji', '💡')} {opp.get('title', '')}：{opp.get('desc', '')}")
    return "\n".join(L)


class DailyReporter:
    """与 router 解耦的日报生成器：feature 和定时任务共用。"""

    def __init__(self, stats, llm_factory, room_name_of: Callable[[str], str] | None = None,
                 out_dir: str | Path | None = None, render_image: bool = True,
                 max_topics: int = MAX_TOPICS, max_titles: int = MAX_TITLES,
                 max_quotes: int = MAX_QUOTES, max_opportunities: int = MAX_OPPORTUNITIES,
                 fetch_members: Callable[[str], dict] | None = None,
                 bot_profile_fn: Callable[[], dict] | None = None,
                 max_speakers: int = 10):
        self.stats, self._llm, self.room_name_of = stats, llm_factory, room_name_of or (lambda r: "")
        self.out_dir = Path(out_dir) if out_dir else Path(__file__).resolve().parent.parent / "data" / "reports"
        self.render_image = render_image
        self.fetch_members = fetch_members
        self.bot_profile_fn = bot_profile_fn
        self.limits = dict(
            max_topics=max_topics,
            max_titles=max_titles,
            max_quotes=max_quotes,
            max_opportunities=max_opportunities,
            max_speakers=max_speakers,
        )

    @property
    def llm(self):
        if isinstance(self._llm, type) or not hasattr(self._llm, "chat"):
            self._llm = self._llm()
        return self._llm

    def _load_members_meta(self, room_id: str) -> dict[str, dict]:
        if not self.fetch_members:
            return {}
        try:
            data = self.fetch_members(room_id) or {}
            out = {}
            for m in data.get("memberList") or []:
                wxid = m.get("wxid")
                if wxid:
                    out[wxid] = {
                        "nickName": m.get("nickName") or "",
                        "displayName": m.get("displayName") or "",
                        "smallHeadImgUrl": m.get("smallHeadImgUrl") or "",
                        "bigHeadImgUrl": m.get("bigHeadImgUrl") or "",
                    }
            return out
        except Exception as e:
            log.warning("拉取群成员头像元数据失败 room=%s: %s", room_id, e)
            return {}

    def _load_bot_profile(self) -> dict:
        if not self.bot_profile_fn:
            return {"nickName": "黛西", "smallHeadImgUrl": "", "bigHeadImgUrl": ""}
        try:
            p = self.bot_profile_fn() or {}
            return {
                "nickName": p.get("nickName") or "黛西",
                "smallHeadImgUrl": p.get("smallHeadImgUrl") or "",
                "bigHeadImgUrl": p.get("bigHeadImgUrl") or "",
            }
        except Exception as e:
            log.warning("拉取机器人资料失败: %s", e)
            return {"nickName": "黛西", "smallHeadImgUrl": "", "bigHeadImgUrl": ""}

    def build(self, room_id: str, day: str) -> dict:
        """返回 rpt dict：stats + 群成员元数据 + AI 字段（AI 失败时只有统计，ai_error 记录原因）。"""
        stats = self.stats.daily(room_id, day)
        members_meta = self._load_members_meta(room_id)
        bot_profile = self._load_bot_profile()

        raw_texts = self.stats.texts(room_id, day)
        resolved_texts = []
        for t in raw_texts:
            meta = members_meta.get(t["sender"]) or {}
            shown = (meta.get("displayName") or meta.get("nickName") or t["name"] or t["sender"]).strip()
            resolved_texts.append({**t, "name": shown})

        rpt = {
            "room_id": room_id,
            "room_name": self.room_name_of(room_id) or "",
            "day": day,
            "stats": stats,
            "members_meta": members_meta,
            "bot_profile": bot_profile,
            "summary": "",
            "opp_lead": "",
            "topics": [],
            "titles": [],
            "quotes": [],
            "opportunities": [],
            "quiet": False,
        }
        _enrich_members(rpt)

        text_msgs = [t for t in resolved_texts if t["msg_type"] == 1]
        if len(text_msgs) < MIN_TEXT_MSGS:
            rpt["quiet"] = True
            rpt["summary"] = "今天群里比较安静，没聊出什么话题～" if stats["total"] else ""
            return rpt

        user_profiles = self.stats.user_profiles(room_id, day)[:15]
        users_lines = []
        for u in user_profiles:
            meta = members_meta.get(u["wxid"]) or {}
            shown = (meta.get("displayName") or meta.get("nickName") or u["name"] or u["wxid"]).strip()
            users_lines.append(json.dumps({
                "name": shown,
                "count": u["count"],
                "avg_len": u["avg_len"],
                "night": u["night"],
                "emoji": u["emoji"],
                "image": u["image"],
            }, ensure_ascii=False))

        prompt = PROMPT.format(
            room=rpt["room_name"] or "本群",
            day=day,
            users="\n".join(users_lines),
            messages=format_messages(resolved_texts),
            max_topics=self.limits["max_topics"],
            max_titles=self.limits["max_titles"],
            max_quotes=self.limits["max_quotes"],
            max_opportunities=self.limits["max_opportunities"],
        )

        last_err = None
        for attempt in range(2):
            try:
                req_prompt = prompt if attempt == 0 else (
                    prompt + "\n\n【重要重试提醒】上次输出 JSON 解析失败，本次务必输出严格合法的 JSON，字符串内禁止出现任何英文双引号。"
                )
                raw = self.llm.chat(req_prompt, system=SYSTEM, max_completion_tokens=6144)
                rpt.update(parse_json(raw))
                last_err = None
                break
            except Exception as e:
                last_err = e
                log.warning("日报 AI 生成失败（第 %d 次）room=%s day=%s: %s", attempt + 1, room_id, day, e)
        if last_err is not None:
            rpt["ai_error"] = str(last_err)[:200]
        return rpt

    def make_replies(self, room_id: str, day: str, skip_quiet: bool = False) -> list:
        """生成双页日报 Reply 列表（[01今日群聊精华, 02可执行商机]）；静默日可返回 []。"""
        from router import Reply
        rpt = self.build(room_id, day)
        if rpt.get("quiet") and skip_quiet:
            return []
        if rpt.get("quiet"):
            return [Reply(room_id, report_text(rpt))]

        if self.render_image:
            try:
                from render.report_card import render_pages
                prefix = f"{room_id.split('@')[0]}-{day}"
                pages = render_pages(rpt, self.out_dir, prefix=prefix)
                replies = []
                if len(pages) >= 1:
                    replies.append(Reply(room_id, page1_text(rpt), image_path=str(pages[0])))
                if len(pages) >= 2:
                    replies.append(Reply(room_id, page2_text(rpt), image_path=str(pages[1])))
                if replies:
                    return replies
            except Exception as e:
                log.warning("日报出图失败，降级文字: %s", e)
        return [Reply(room_id, report_text(rpt))]

    def make_reply(self, room_id: str, day: str):
        """兼容单 Reply 接口（返回第一页，且把全文放入 content 以便测试与降级）。"""
        from router import Reply
        rpt = self.build(room_id, day)
        text = report_text(rpt)
        img = None
        if self.render_image and not rpt.get("quiet"):
            try:
                from render.report_card import render_pages
                pages = render_pages(rpt, self.out_dir, prefix=f"{room_id.split('@')[0]}-{day}")
                if pages:
                    img = str(pages[0])
            except Exception as e:
                log.warning("日报出图失败，降级文字: %s", e)
        return Reply(room_id, text, image_path=img)


class DailyReportFeature:
    name = "daily_report"
    passive = False
    toggle_key = "daily_report"

    def __init__(self, reporter: DailyReporter, allow: Callable[[str], bool] | None = None,
                 deliver: Callable | None = None, async_mode: bool = False):
        """async_mode=True：先回一句「正在整理」，后台线程生成后用 deliver(reply) 依次发出两张日报图。"""
        self.reporter, self.allow, self.deliver, self.async_mode = reporter, allow, deliver, async_mode

    def match(self, msg) -> bool:
        if not (msg.is_group and msg.msg_type == 1 and not msg.is_self and msg.self_wxid in msg.at_list):
            return False
        if msg.command_text not in TRIGGERS:
            return False
        if self.allow is not None and not self.allow(msg.room_id):
            log.info("daily_report 跳过 %s：不在模型白名单", msg.room_id)
            return False
        return True

    def handle(self, msg):
        day = day_of(TRIGGERS[msg.command_text], datetime.fromtimestamp(msg.create_time, TZ))
        if self.async_mode and self.deliver:
            def work():
                try:
                    replies = self.reporter.make_replies(msg.room_id, day, skip_quiet=False)
                    for idx, rep in enumerate(replies):
                        if idx > 0:
                            time.sleep(2.0)
                        self.deliver(rep)
                except Exception:
                    log.exception("日报后台生成失败")
            threading.Thread(target=work, daemon=True, name="daily-report").start()
            return "📝 黛西正在整理群聊日报，稍等片刻～"
        return self.reporter.make_reply(msg.room_id, day)
