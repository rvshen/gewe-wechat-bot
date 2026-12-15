"""双页极简编辑风群聊日报渲染器（HTML/CSS → Playwright Headless Chromium → 2x Retina PNG）。

输出两张长图：
  - <prefix>-01-digest.png         （01 / 02 今日群聊精华：KPI 三栏卡 / 今日概览 / 热门话题叠排头像 / 活跃榜 Top 8 / 时段分布 4 栏卡 / 群友称号 / 今日金句）
  - <prefix>-02-opportunities.png  （02 / 02 可执行商机：3~5 张浅灰圆角商机卡片 + 合规提示）
"""
from __future__ import annotations

import base64
import html
import logging
import os
import time
import urllib.request
from datetime import datetime
from pathlib import Path

log = logging.getLogger("render.report_card")

VIEWPORT_W = 750
DEVICE_SCALE = 2
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
SLOT_RANGES = [("凌晨", "00–06"), ("上午", "06–12"), ("下午", "12–18"), ("晚上", "18–24")]

# 群友称号马卡龙荣誉胶囊调色板（柔底深字）
HONOR_PILLS = [
    ("#FEF3C7", "#B45309", "👑"),  # 暖金
    ("#DBEAFE", "#1D4ED8", "🛠️"),  # 天蓝
    ("#EDE9FE", "#6D28D9", "⚡"),  # 淡紫
    ("#DCFCE7", "#047857", "🎯"),  # 薄荷
    ("#FCE7F3", "#BE185D", "🤖"),  # 柔粉
    ("#CCFBF1", "#0F766E", "🔥"),  # 青绿
]

CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  width: 750px;
  background: #FFFFFF;
  color: #18181B;
  font-family: "Noto Sans CJK SC", "Noto Sans SC", "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  -webkit-font-smoothing: antialiased;
}
.page {
  padding: 36px 42px 32px 42px;
  background: #FFFFFF;
}
/* Header */
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 20px;
  border-bottom: 1px solid #EAEAEA;
}
.brand {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}
.brand-avatar {
  width: 52px;
  height: 52px;
  border-radius: 50%;
  object-fit: cover;
  border: 2px solid #F3F4F6;
  background: #F3F4F6;
  flex-shrink: 0;
}
.brand-title {
  font-size: 20px;
  font-weight: 800;
  color: #111111;
  line-height: 1.25;
}
.brand-sub {
  font-size: 12.5px;
  color: #71717A;
  margin-top: 3px;
  font-weight: 500;
}
.date-pill {
  background: #F4F4F5;
  border: 1px solid #E4E4E7;
  border-radius: 999px;
  padding: 7px 14px;
  font-size: 12.5px;
  font-weight: 700;
  color: #27272A;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  flex-shrink: 0;
}
/* Hero */
.hero {
  padding: 24px 0 18px 0;
}
.meta-line {
  font-size: 12px;
  font-weight: 700;
  color: #4F6BFF;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  margin-bottom: 6px;
}
.hero-title {
  font-size: 36px;
  font-weight: 900;
  color: #111111;
  letter-spacing: -0.02em;
  line-height: 1.18;
  margin-bottom: 14px;
}
.hero-lead {
  font-size: 15.8px;
  color: #52525B;
  line-height: 1.6;
}
/* KPI 3 cards */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-top: 2px;
}
.kpi-card {
  background: #F7F8FA;
  border: 1px solid #ECEEF2;
  border-radius: 14px;
  padding: 14px 16px;
}
.kpi-card.accent {
  background: linear-gradient(135deg, #EEF2FF 0%, #F5F7FF 100%);
  border-color: #DDE5FF;
}
.kpi-label {
  font-size: 12px;
  color: #71717A;
  font-weight: 600;
}
.kpi-val {
  font-size: 26px;
  font-weight: 900;
  color: #111111;
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
  display: flex;
  align-items: baseline;
  gap: 5px;
}
.kpi-card.accent .kpi-val {
  color: #2945E5;
}
.kpi-unit {
  font-size: 12.5px;
  font-weight: 600;
  color: #71717A;
}
/* Section Header */
.sec {
  margin-top: 25px;
}
.sec-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 13px;
}
.sec-title {
  display: flex;
  align-items: center;
  gap: 9px;
  font-size: 19px;
  font-weight: 800;
  color: #111111;
}
.sec-bar {
  width: 4px;
  height: 18px;
  border-radius: 999px;
  background: #2945E5;
  display: inline-block;
}
.sec-sub {
  font-size: 12px;
  color: #8A8F98;
  font-weight: 500;
}
/* Overview Callout */
.overview-box {
  background: #F8F9FB;
  border-left: 3.5px solid #18181B;
  border-radius: 0 14px 14px 0;
  padding: 16px 20px;
  font-size: 15px;
  line-height: 1.68;
  color: #27272A;
  text-wrap: pretty;
}
/* Topics */
.topic-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.topic-card {
  background: #F7F7F9;
  border: 1px solid #EFEFF2;
  border-radius: 16px;
  padding: 16px 20px;
}
.topic-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}
.topic-left {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}
.topic-num {
  font-size: 11.5px;
  font-weight: 800;
  color: #FFFFFF;
  background: #18181B;
  border-radius: 6px;
  padding: 2px 7px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  flex-shrink: 0;
}
.topic-name {
  font-size: 16.5px;
  font-weight: 800;
  color: #111111;
}
.topic-who {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.mini-avatars {
  display: flex;
  align-items: center;
}
.mini-av {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  object-fit: cover;
  border: 1.5px solid #FFFFFF;
  margin-left: -6px;
  background: #E5E7EB;
}
.mini-av:first-child { margin-left: 0; }
.who-names {
  font-size: 11.5px;
  color: #71717A;
  max-width: 230px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.topic-detail {
  font-size: 14.2px;
  color: #3F3F46;
  line-height: 1.62;
  text-wrap: pretty;
}
/* Active Leaderboard */
.board-card {
  background: #FAFAFB;
  border: 1px solid #EFEFF2;
  border-radius: 16px;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 11px;
}
.bar-row {
  display: grid;
  grid-template-columns: 22px 28px 186px 1fr 78px;
  align-items: center;
  gap: 10px;
}
.rank-num {
  font-size: 12.5px;
  font-weight: 800;
  text-align: center;
  font-variant-numeric: tabular-nums;
  color: #A1A1AA;
}
.rank-num.r1 { color: #D97706; }
.rank-num.r2 { color: #2945E5; }
.rank-num.r3 { color: #4F6BFF; }
.row-av {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  object-fit: cover;
  border: 1px solid #E4E4E7;
  background: #E5E7EB;
}
.row-name {
  font-size: 13.8px;
  font-weight: 700;
  color: #18181B;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.track {
  height: 10px;
  background: #ECEEF3;
  border-radius: 999px;
  overflow: hidden;
}
.fill {
  height: 100%;
  border-radius: 999px;
  background: #93A8FF;
}
.fill.f1 { background: linear-gradient(90deg, #1E3A8A 0%, #3B5BFF 100%); }
.fill.f2 { background: linear-gradient(90deg, #3B5BFF 0%, #6382FF 100%); }
.fill.f3 { background: #6E8BFF; }
.row-val {
  text-align: right;
  font-size: 13px;
  font-weight: 800;
  color: #18181B;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.row-pct {
  font-size: 11px;
  font-weight: 500;
  color: #8A8F98;
  margin-left: 3px;
}
/* Time Slots 4-col grid */
.slot-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
}
.slot-card {
  background: #F7F7F9;
  border: 1px solid #EFEFF2;
  border-radius: 14px;
  padding: 13px 14px;
}
.slot-card.peak {
  background: #EEF2FF;
  border-color: #C7D4FF;
}
.slot-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.slot-name {
  font-size: 13.5px;
  font-weight: 800;
  color: #18181B;
}
.peak-tag {
  font-size: 10px;
  font-weight: 800;
  background: #2945E5;
  color: #FFFFFF;
  padding: 2px 6px;
  border-radius: 999px;
}
.slot-range {
  font-size: 11px;
  color: #8A8F98;
  margin-top: 2px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.slot-num {
  font-size: 22px;
  font-weight: 900;
  color: #111111;
  margin-top: 8px;
  font-variant-numeric: tabular-nums;
}
.slot-card.peak .slot-num { color: #2945E5; }
.slot-card.zero .slot-num { color: #A1A1AA; }
.slot-unit {
  font-size: 11.5px;
  font-weight: 500;
  color: #71717A;
  margin-left: 3px;
}
.slot-bar {
  margin-top: 8px;
  height: 5px;
  background: #E4E6EC;
  border-radius: 999px;
  overflow: hidden;
}
.slot-fill {
  height: 100%;
  border-radius: 999px;
  background: #6E8BFF;
}
.slot-card.peak .slot-fill { background: #2945E5; }
/* Titles / Honor Badges */
.title-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.title-row {
  display: flex;
  align-items: center;
  gap: 14px;
  background: #FAFAFB;
  border: 1px solid #EFEFF2;
  border-radius: 14px;
  padding: 13px 16px;
}
.title-av {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  object-fit: cover;
  border: 1.5px solid #EAEAEA;
  background: #E5E7EB;
  flex-shrink: 0;
}
.title-body {
  flex: 1;
  min-width: 0;
}
.title-top {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}
.title-user {
  font-size: 15.5px;
  font-weight: 800;
  color: #111111;
}
.honor-pill {
  font-size: 11.5px;
  font-weight: 800;
  padding: 2.5px 9px;
  border-radius: 999px;
  font-family: "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei UI", "Noto Color Emoji", "Segoe UI Emoji", sans-serif;
}
.title-reason {
  font-size: 13.8px;
  color: #52525B;
  line-height: 1.52;
}
/* Quotes */
.quote-list {
  display: flex;
  flex-direction: column;
  gap: 11px;
}
.quote-card {
  position: relative;
  background: #FAF9F6;
  border: 1px solid #EFECE4;
  border-radius: 15px;
  padding: 16px 20px 14px 22px;
}
.quote-mark {
  position: absolute;
  left: 14px;
  top: 4px;
  font-size: 38px;
  line-height: 1;
  font-family: Georgia, serif;
  color: #E2D9C8;
  font-weight: 900;
  user-select: none;
}
.quote-text {
  position: relative;
  z-index: 1;
  font-size: 16px;
  font-weight: 800;
  color: #18181B;
  line-height: 1.48;
  padding-left: 14px;
}
.quote-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 9px;
  padding-left: 14px;
}
.quote-av {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  object-fit: cover;
  border: 1px solid #E4E4E7;
  background: #E5E7EB;
}
.quote-author {
  font-size: 12.8px;
  font-weight: 700;
  color: #27272A;
}
.quote-sep {
  color: #D4D4D8;
  font-size: 12px;
}
.quote-note {
  font-size: 12.8px;
  color: #71717A;
}
/* Page 2: Opportunity Cards */
.opp-list {
  display: flex;
  flex-direction: column;
  gap: 15px;
  padding-bottom: 8px;
}
.opp-card {
  background: #F7F7F8;
  border: 1px solid #EFEFF1;
  border-radius: 18px;
  padding: 21px 24px;
}
.opp-title {
  font-size: 20px;
  font-weight: 800;
  color: #111111;
  line-height: 1.35;
  margin-bottom: 9px;
  display: flex;
  align-items: center;
  gap: 9px;
}
.opp-emoji {
  font-family: "Noto Color Emoji", "Segoe UI Emoji", "Apple Color Emoji", sans-serif;
  font-size: 21px;
  line-height: 1;
}
.opp-desc {
  font-size: 15.2px;
  color: #4A4A4A;
  line-height: 1.62;
  text-wrap: pretty;
}
.compliance-note {
  margin-top: 8px;
  padding: 11px 16px;
  border-radius: 12px;
  background: #FAFAFA;
  border: 1px dashed #E2E4E8;
  font-size: 12.5px;
  color: #6B7280;
  line-height: 1.5;
}
/* Footer */
.footer {
  margin-top: 24px;
  padding-top: 16px;
  border-top: 1px solid #EAEAEA;
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.footer-left {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 700;
  color: #3F3F46;
}
.icon-dot {
  width: 19px;
  height: 19px;
  border-radius: 50%;
  background: #18181B;
  color: #FFFFFF;
  font-size: 11px;
  font-weight: 900;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: Georgia, serif;
  font-style: italic;
}
.icon-sq {
  width: 20px;
  height: 20px;
  border-radius: 5px;
  background: #18181B;
  color: #FFFFFF;
  font-size: 11px;
  font-weight: 900;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: "Noto Color Emoji", "Segoe UI Emoji", "Apple Color Emoji", sans-serif;
}
.footer-right {
  font-size: 13px;
  font-weight: 600;
  color: #6B7280;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  letter-spacing: 0.06em;
}
"""


def _avatar_cache_dir(out_dir: Path) -> Path:
    d = out_dir.parent / "avatar_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _avatar_data_uri(urls: list[str], key: str, fallback_text: str, cache_dir: Path) -> str:
    safe_key = "".join(c if c.isalnum() or c in "_-" else "_" for c in (key or "x"))[:48]
    cache_file = cache_dir / f"{safe_key}.img"
    raw = None
    if cache_file.exists() and cache_file.stat().st_size > 200 and (time.time() - cache_file.stat().st_mtime) < 86400:
        raw = cache_file.read_bytes()
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for url in urls:
            if not url or not str(url).startswith(("http://", "https://")):
                continue
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with opener.open(req, timeout=8) as resp:
                    buf = resp.read()
                if len(buf) > 200:
                    raw = buf
                    cache_file.write_bytes(raw)
                    break
            except Exception:
                continue
        if raw is None and cache_file.exists() and cache_file.stat().st_size > 200:
            raw = cache_file.read_bytes()

    if raw and len(raw) > 200:
        mime = "image/png" if raw[:4] == b"\x89PNG" else "image/jpeg"
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    ch = html.escape((fallback_text or "?")[0].upper())
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120">'
        f'<rect width="120" height="120" rx="60" fill="#E5E7EB"/>'
        f'<text x="60" y="75" text-anchor="middle" font-size="48" font-weight="700" '
        f'fill="#374151" font-family="sans-serif">{ch}</text></svg>'
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _short_room_label(room_name: str) -> str:
    n = (room_name or "本群").strip()
    if "「" in n and "」" in n:
        s = n[n.find("「"):n.find("」") + 1]
        if 2 <= len(s) <= 8:
            return s
    return n[:8]


def _date_with_weekday(day: str) -> str:
    try:
        dt = datetime.strptime(day, "%Y-%m-%d")
        return f"{day} · {WEEKDAYS[dt.weekday()]}"
    except Exception:
        return day


def _format_who_names(who: list[str]) -> str:
    if not who:
        return ""
    joined = "、".join(who)
    if len(joined) <= 22:
        return joined
    if len(who) >= 3:
        first_two = "、".join(w.split(" ")[0][:10] for w in who[:2])
        return f"{first_two} 等 {len(who)} 人"
    return "、".join(w.split(" ")[0][:12] for w in who)


def _peak_slot_label(slots: dict) -> str:
    if not slots:
        return "当日峰值"
    best = max(slots.items(), key=lambda kv: kv[1])
    return f"{best[0]}峰值" if best[1] > 0 else "全天分布"


def _build_header(rpt: dict, bot_uri: str, subtitle: str) -> str:
    room_name = rpt.get("room_name") or "本群"
    bot_name = (rpt.get("bot_profile") or {}).get("nickName") or "黛西"
    date_label = _date_with_weekday(rpt.get("day") or "")
    return f"""
    <div class="header">
      <div class="brand">
        <img class="brand-avatar" src="{bot_uri}" alt="{html.escape(bot_name)}" />
        <div>
          <div class="brand-title">{html.escape(room_name)}</div>
          <div class="brand-sub">{html.escape(bot_name)}整理 · {html.escape(subtitle)}</div>
        </div>
      </div>
      <div class="date-pill">{html.escape(date_label)}</div>
    </div>
    """


def build_html_pages(rpt: dict, cache_dir: Path) -> list[tuple[str, str]]:
    """返回 [(suffix, html_str), ...]：01-digest（今日群聊精华）+ 02-opportunities（可执行商机）。"""
    st = rpt.get("stats") or {}
    total = int(st.get("total") or 0)
    speakers_cnt = int(st.get("speakers") or 0)
    peak_h = st.get("peak_hour")
    slots_map = st.get("slots") or {}
    day = rpt.get("day") or ""

    bot = rpt.get("bot_profile") or {}
    bot_name = bot.get("nickName") or "黛西"
    bot_uri = _avatar_data_uri(
        [bot.get("bigHeadImgUrl") or "", bot.get("smallHeadImgUrl") or ""],
        "bot_profile", bot_name, cache_dir,
    )
    short_label = _short_room_label(rpt.get("room_name") or "")
    name_to_meta = rpt.get("name_to_meta") or {}

    # 头像缓存查找器（按名字或 wxid）
    av_memo: dict[str, str] = {}

    def avatar_of(name: str, explicit_meta: dict | None = None) -> str:
        key_name = (name or "").strip()
        if key_name in av_memo:
            return av_memo[key_name]
        meta = explicit_meta or name_to_meta.get(key_name) or {}
        if not meta and key_name:
            # 轻度前缀兜底（防止模型省略空格后缀）
            for k, v in name_to_meta.items():
                if k.startswith(key_name) or key_name.startswith(k):
                    meta = v
                    break
        uri = _avatar_data_uri(
            [meta.get("bigHeadImgUrl") or "", meta.get("smallHeadImgUrl") or ""],
            f"u_{meta.get('wxid') or key_name}", key_name or "?", cache_dir,
        )
        av_memo[key_name] = uri
        return uri

    opps = rpt.get("opportunities") or []
    total_pages = 2 if opps else 1

    # ---- Page 1: 今日群聊精华 ----
    sections_html = []

    # 1. 今日概览
    if rpt.get("summary"):
        sections_html.append(f"""
        <div class="sec">
          <div class="sec-head">
            <div class="sec-title"><span class="sec-bar"></span><span>今日概览</span></div>
            <div class="sec-sub">一句话看懂今天聊了啥</div>
          </div>
          <div class="overview-box">{html.escape(rpt['summary'])}</div>
        </div>""")

    # 2. 热门话题
    topics = rpt.get("topics") or []
    if topics:
        t_cards = []
        for i, t in enumerate(topics, 1):
            who = t.get("contributors") or []
            avs = "".join(f'<img class="mini-av" src="{avatar_of(w)}" alt="{html.escape(w)}" />' for w in who[:4])
            who_str = _format_who_names(who)
            who_block = (
                f'<div class="topic-who"><div class="mini-avatars">{avs}</div>'
                f'<span class="who-names">{html.escape(who_str)}</span></div>'
            ) if who else ""
            t_cards.append(f"""
              <div class="topic-card">
                <div class="topic-top">
                  <div class="topic-left">
                    <span class="topic-num">{i:02d}</span>
                    <span class="topic-name">{html.escape(t.get('topic') or '')}</span>
                  </div>
                  {who_block}
                </div>
                <div class="topic-detail">{html.escape(t.get('detail') or '')}</div>
              </div>""")
        sections_html.append(f"""
        <div class="sec">
          <div class="sec-head">
            <div class="sec-title"><span class="sec-bar"></span><span>热门话题</span></div>
            <div class="sec-sub">Top {len(topics)} 核心讨论</div>
          </div>
          <div class="topic-list">{"".join(t_cards)}</div>
        </div>""")

    # 3. 活跃榜 Top 8
    active = (rpt.get("active_members") or st.get("members") or [])[:8]
    if active:
        vmax = max(int(active[0].get("count") or 1), 1)
        denom = max(total, 1)
        rows = []
        for idx, m in enumerate(active, 1):
            cnt = int(m.get("count") or 0)
            w_pct = max(6, round(cnt * 100.0 / vmax, 1))
            share = cnt * 100.0 / denom
            rcls = f"r{idx}" if idx <= 3 else ""
            fcls = f"f{idx}" if idx <= 3 else ""
            rows.append(f"""
              <div class="bar-row">
                <div class="rank-num {rcls}">{idx}</div>
                <img class="row-av" src="{avatar_of(m['name'], m)}" alt="{html.escape(m['name'])}" />
                <div class="row-name">{html.escape(m['name'])}</div>
                <div class="track"><div class="fill {fcls}" style="width:{w_pct}%"></div></div>
                <div class="row-val">{cnt} 条<span class="row-pct">{share:.0f}%</span></div>
              </div>""")
        sections_html.append(f"""
        <div class="sec">
          <div class="sec-head">
            <div class="sec-title"><span class="sec-bar"></span><span>活跃榜</span></div>
            <div class="sec-sub">按发言条数统计 · Top {len(active)}</div>
          </div>
          <div class="board-card">{"".join(rows)}</div>
        </div>""")

    # 4. 时段分布 4 栏卡
    if slots_map:
        smax = max(int(slots_map.get(k, 0)) for k, _ in SLOT_RANGES)
        s_cards = []
        for sname, srange in SLOT_RANGES:
            cnt = int(slots_map.get(sname, 0))
            is_peak = smax > 0 and cnt == smax
            cls = "peak" if is_peak else ("zero" if cnt == 0 else "")
            bw = round(cnt * 100.0 / smax, 1) if smax and cnt else 0
            badge = '<span class="peak-tag">峰值</span>' if is_peak else ""
            unit = "条" if cnt > 0 else "暂无"
            s_cards.append(f"""
              <div class="slot-card {cls}">
                <div class="slot-head"><span class="slot-name">{sname}</span>{badge}</div>
                <div class="slot-range">{srange}</div>
                <div class="slot-num">{cnt}<span class="slot-unit">{unit}</span></div>
                <div class="slot-bar"><div class="slot-fill" style="width:{bw}%"></div></div>
              </div>""")
        sections_html.append(f"""
        <div class="sec">
          <div class="sec-head">
            <div class="sec-title"><span class="sec-bar"></span><span>时段分布</span></div>
            <div class="sec-sub">全天 24 小时热度走势</div>
          </div>
          <div class="slot-grid">{"".join(s_cards)}</div>
        </div>""")

    # 5. 群友称号
    titles = rpt.get("titles") or []
    if titles:
        t_rows = []
        for idx, t in enumerate(titles):
            bg, fg, def_emoji = HONOR_PILLS[idx % len(HONOR_PILLS)]
            em = (t.get("emoji") or def_emoji).strip()
            badge_txt = f"{em} {t.get('title') or ''}".strip()
            uname = t.get("name") or ""
            t_rows.append(f"""
              <div class="title-row">
                <img class="title-av" src="{avatar_of(uname)}" alt="{html.escape(uname)}" />
                <div class="title-body">
                  <div class="title-top">
                    <span class="title-user">{html.escape(uname)}</span>
                    <span class="honor-pill" style="background:{bg};color:{fg};">{html.escape(badge_txt)}</span>
                  </div>
                  <div class="title-reason">{html.escape(t.get('reason') or '')}</div>
                </div>
              </div>""")
        sections_html.append(f"""
        <div class="sec">
          <div class="sec-head">
            <div class="sec-title"><span class="sec-bar"></span><span>群友称号</span></div>
            <div class="sec-sub">今日 {len(titles)} 位高光人物</div>
          </div>
          <div class="title-list">{"".join(t_rows)}</div>
        </div>""")

    # 6. 今日金句
    quotes = rpt.get("quotes") or []
    if quotes:
        q_cards = []
        for q in quotes:
            sender = q.get("sender") or ""
            note = q.get("reason") or ""
            note_html = f'<span class="quote-sep">·</span><span class="quote-note">{html.escape(note)}</span>' if note else ""
            q_cards.append(f"""
              <div class="quote-card">
                <span class="quote-mark">“</span>
                <div class="quote-text">{html.escape(q.get('content') or '')}</div>
                <div class="quote-meta">
                  <img class="quote-av" src="{avatar_of(sender)}" alt="{html.escape(sender)}" />
                  <span class="quote-author">{html.escape(sender)}</span>
                  {note_html}
                </div>
              </div>""")
        sections_html.append(f"""
        <div class="sec">
          <div class="sec-head">
            <div class="sec-title"><span class="sec-bar"></span><span>今日金句</span></div>
            <div class="sec-sub">群聊名场面摘录</div>
          </div>
          <div class="quote-list">{"".join(q_cards)}</div>
        </div>""")

    peak_val = f"{int(peak_h):02d}:00" if peak_h is not None else "-"
    peak_unit = _peak_slot_label(slots_map)
    page1_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>{CSS}</style></head>
<body>
  <div class="page">
    {_build_header(rpt, bot_uri, "每日群聊综合日报")}
    <div class="hero">
      <div class="meta-line">DAILY DIGEST · FULL RECAP</div>
      <div class="hero-title">今日群聊精华</div>
      <div class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label">总消息数</div>
          <div class="kpi-val">{total}<span class="kpi-unit">条</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">参与发言</div>
          <div class="kpi-val">{speakers_cnt}<span class="kpi-unit">人</span></div>
        </div>
        <div class="kpi-card accent">
          <div class="kpi-label">最热闹时段</div>
          <div class="kpi-val">{peak_val}<span class="kpi-unit">{html.escape(peak_unit)}</span></div>
        </div>
      </div>
    </div>
    {"".join(sections_html)}
    <div class="footer">
      <div class="footer-left"><span class="icon-dot">i</span><span>{html.escape(short_label)}每日综合日报 · {html.escape(bot_name)}</span></div>
      <div class="footer-right">01 / {total_pages:02d}</div>
    </div>
  </div>
</body></html>"""

    pages = [("01-digest", page1_html)]

    # ---- Page 2: 可执行商机 ----
    if opps:
        lead2 = (rpt.get("opp_lead") or "").strip() or (
            f"围绕今日群内实测、技术痛点与工具演化，提炼 {len(opps)} 个合规可落地的变现与交付方向。"
        )
        cards_html = []
        for opp in opps:
            cards_html.append(f"""
              <div class="opp-card">
                <div class="opp-title"><span class="opp-emoji">{html.escape(opp.get('emoji') or '💡')}</span><span>{html.escape(opp.get('title') or '')}</span></div>
                <div class="opp-desc">{html.escape(opp.get('desc') or '')}</div>
              </div>""")
        page2_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>{CSS}</style></head>
<body>
  <div class="page">
    {_build_header(rpt, bot_uri, "每日群聊商机精选")}
    <div class="hero">
      <div class="meta-line">DAILY REPORT · {html.escape(day)}</div>
      <div class="hero-title">可执行商机</div>
      <div class="hero-lead">{html.escape(lead2)}</div>
    </div>
    <div class="opp-list">{"".join(cards_html)}</div>
    <div class="compliance-note">
      提示：以上商机仅基于当日群内公开讨论提炼，已自动过滤违规及灰产玩法，落地前请结合自身资源小步验证。
    </div>
    <div class="footer">
      <div class="footer-left"><span class="icon-sq">⚡</span><span>{html.escape(short_label)}可执行商机 · {html.escape(bot_name)}</span></div>
      <div class="footer-right">02 / {total_pages:02d}</div>
    </div>
  </div>
</body></html>"""
        pages.append(("02-opportunities", page2_html))

    return pages


def _launch_browser(p):
    exe = os.environ.get("REPORT_BROWSER_PATH")
    if exe and Path(exe).exists():
        return p.chromium.launch(executable_path=exe, headless=True)
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        for cand in (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
        ):
            if Path(cand).exists():
                return p.chromium.launch(executable_path=cand, headless=True)
        raise


def render_pages(rpt: dict, out_dir: str | Path, prefix: str = "report") -> list[Path]:
    """渲染双页 PNG，返回生成路径列表 [01-digest.png, 02-opportunities.png]。"""
    from playwright.sync_api import sync_playwright

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = _avatar_cache_dir(out_dir)
    html_pages = build_html_pages(rpt, cache_dir)
    outputs: list[Path] = []

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            ctx = browser.new_context(
                viewport={"width": VIEWPORT_W, "height": 1000},
                device_scale_factor=DEVICE_SCALE,
            )
            page = ctx.new_page()
            for suffix, html_str in html_pages:
                dst = out_dir / f"{prefix}-{suffix}.png"
                page.set_content(html_str, wait_until="load")
                h = page.evaluate("() => Math.ceil(document.querySelector('.page').getBoundingClientRect().height)")
                page.set_viewport_size({"width": VIEWPORT_W, "height": max(int(h), 400)})
                page.screenshot(path=str(dst), full_page=True)
                outputs.append(dst)
        finally:
            browser.close()
    return outputs


def render(rpt: dict, out: str | Path) -> Path:
    """兼容单图接口：生成第 1 页并落到指定路径。"""
    out = Path(out)
    pages = render_pages(rpt, out.parent, prefix=out.stem)
    if pages and pages[0] != out:
        pages[0].replace(out)
        return out
    return out
