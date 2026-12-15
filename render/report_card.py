"""双页编辑风群聊日报渲染器（HTML/CSS → Playwright Headless Chromium → 2x Retina PNG）。

输出两张长图：
  - <prefix>-01-speakers.png       （01 / 02 发言榜 & 群友画像，含真实微信头像、排名角标、彩色角色标签、发言数与占比）
  - <prefix>-02-opportunities.png  （02 / 02 可执行商机，浅灰圆角卡片 + 彩色 Emoji + 合规提示）

若运行环境无 Playwright，自动降级到 Pillow 简洁出图（或由上层降级为文字）。
"""
from __future__ import annotations

import base64
import html
import logging
import os
import urllib.request
from pathlib import Path

log = logging.getLogger("render.report_card")

VIEWPORT_W = 750
DEVICE_SCALE = 2

# 马卡龙粉彩角色标签调色板（柔底深字）
PILLS = [
    ("#DCFCE7", "#047857"),  # 薄荷绿
    ("#FFEDD5", "#B45309"),  # 暖杏橙
    ("#DBEAFE", "#1D4ED8"),  # 浅天蓝
    ("#EDE9FE", "#6D28D9"),  # 淡薰衣草紫
    ("#FCE7F3", "#BE185D"),  # 柔粉红
    ("#CCFBF1", "#0F766E"),  # 浅青绿
]

BASE_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  width: 750px;
  background: #FFFFFF;
  color: #1A1A1A;
  font-family: "Noto Sans CJK SC", "Noto Sans SC", "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  -webkit-font-smoothing: antialiased;
  position: relative;
  overflow: hidden;
}
.page {
  position: relative;
  padding: 36px 42px 32px 42px;
  background: #FFFFFF;
}
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 22px;
  border-bottom: 1px solid #EAEAEA;
}
.brand {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}
.brand-avatar {
  width: 54px;
  height: 54px;
  border-radius: 50%;
  object-fit: cover;
  border: 2px solid #F3F4F6;
  background: #F3F4F6;
  flex-shrink: 0;
}
.brand-title {
  font-size: 21px;
  font-weight: 800;
  color: #111111;
  letter-spacing: -0.01em;
  line-height: 1.25;
}
.brand-sub {
  font-size: 13px;
  color: #777777;
  margin-top: 3px;
  font-weight: 500;
}
.header-badge {
  text-align: right;
  background: #F8F9FA;
  border: 1px solid #ECEEF0;
  border-radius: 12px;
  padding: 9px 14px;
  flex-shrink: 0;
}
.header-badge-main {
  font-size: 15px;
  font-weight: 800;
  color: #111111;
  font-variant-numeric: tabular-nums;
}
.header-badge-sub {
  font-size: 11.5px;
  color: #777777;
  margin-top: 2px;
}
.hero {
  padding: 26px 0 22px 0;
}
.meta-line {
  font-size: 12.5px;
  font-weight: 600;
  color: #6B7280;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  margin-bottom: 8px;
}
.hero-title {
  font-size: 38px;
  font-weight: 900;
  color: #111111;
  letter-spacing: -0.02em;
  line-height: 1.18;
  margin-bottom: 12px;
}
.hero-lead {
  font-size: 16px;
  color: #555555;
  line-height: 1.6;
}
.stats-strip {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-top: 18px;
  padding-bottom: 4px;
}
.stat-box {
  background: #F7F7F8;
  border: 1px solid #EFEFF1;
  border-radius: 14px;
  padding: 13px 16px;
}
.stat-label {
  font-size: 12px;
  color: #777777;
  font-weight: 500;
}
.stat-val {
  font-size: 22px;
  font-weight: 800;
  color: #111111;
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
  display: flex;
  align-items: baseline;
  gap: 5px;
}
.stat-unit {
  font-size: 12.5px;
  font-weight: 500;
  color: #666666;
}
/* Page 1: Speaker List */
.speaker-item {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  padding: 18px 0;
  border-top: 1px solid #EAEAEA;
}
.avatar-wrap {
  position: relative;
  width: 54px;
  height: 54px;
  flex-shrink: 0;
  margin-top: 2px;
}
.avatar-img {
  width: 54px;
  height: 54px;
  border-radius: 50%;
  object-fit: cover;
  border: 1.5px solid #EFEFEF;
  background: #F3F4F6;
}
.rank-dot {
  position: absolute;
  right: -3px;
  bottom: -3px;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 800;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 2px solid #FFFFFF;
  font-variant-numeric: tabular-nums;
}
.rank-top {
  background: #111111;
  color: #FFFFFF;
}
.rank-norm {
  background: #E5E7EB;
  color: #374151;
}
.speaker-body {
  flex: 1;
  min-width: 0;
}
.speaker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}
.speaker-id {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.speaker-name {
  font-size: 17px;
  font-weight: 800;
  color: #111111;
  line-height: 1.3;
}
.role-pill {
  font-size: 11.5px;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 999px;
  line-height: 1.35;
  white-space: nowrap;
}
.count-badge {
  flex-shrink: 0;
  font-size: 13px;
  font-weight: 800;
  color: #111111;
  background: #F4F4F5;
  border-radius: 8px;
  padding: 4px 10px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.count-pct {
  font-size: 11.5px;
  font-weight: 500;
  color: #777777;
  margin-left: 4px;
}
.bullet-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.bullet-list li {
  position: relative;
  padding-left: 14px;
  font-size: 14.5px;
  color: #2B2B2B;
  line-height: 1.56;
  text-wrap: pretty;
}
.bullet-list li::before {
  content: "•";
  position: absolute;
  left: 0;
  top: 0;
  color: #111111;
  font-weight: 900;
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
  margin-top: 20px;
  padding-top: 18px;
  border-top: 1px solid #EAEAEA;
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.footer-left {
  display: flex;
  align-items: center;
  gap: 9px;
  font-size: 13.5px;
  font-weight: 700;
  color: #374151;
}
.icon-i {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: #111111;
  color: #FFFFFF;
  font-size: 12px;
  font-weight: 900;
  font-style: italic;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: Georgia, serif;
}
.icon-sq {
  width: 20px;
  height: 20px;
  border-radius: 5px;
  background: #111111;
  color: #FFFFFF;
  font-size: 11px;
  font-weight: 900;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: "Noto Color Emoji", "Segoe UI Emoji", "Apple Color Emoji", sans-serif;
}
.footer-right {
  font-size: 13.5px;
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
    # 缓存 24 小时
    import time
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


def _build_header(rpt: dict, bot_uri: str) -> str:
    st = rpt.get("stats") or {}
    total = int(st.get("total") or 0)
    speakers = int(st.get("speakers") or 0)
    peak_h = st.get("peak_hour")
    hours = st.get("hours") or {}
    peak_cnt = hours.get(peak_h, hours.get(str(peak_h), 0)) if peak_h is not None else 0
    peak_str = f"峰值 {int(peak_h):02d}:00（{peak_cnt} 条）" if peak_h is not None else "全天分布"
    room_name = rpt.get("room_name") or "本群"
    bot_name = (rpt.get("bot_profile") or {}).get("nickName") or "黛西"
    return f"""
    <div class="header">
      <div class="brand">
        <img class="brand-avatar" src="{bot_uri}" alt="{html.escape(bot_name)}" />
        <div>
          <div class="brand-title">{html.escape(room_name)}</div>
          <div class="brand-sub">{html.escape(bot_name)}整理 · 每日群聊精华日报</div>
        </div>
      </div>
      <div class="header-badge">
        <div class="header-badge-main">{total} 条 · {speakers} 人</div>
        <div class="header-badge-sub">{html.escape(peak_str)}</div>
      </div>
    </div>
    """


def build_html_pages(rpt: dict, cache_dir: Path) -> list[tuple[str, str]]:
    """返回 [(suffix, html_str), ...]：固定产出第 1 页；有商机时产出第 2 页。"""
    st = rpt.get("stats") or {}
    total = int(st.get("total") or 0)
    speakers_cnt = int(st.get("speakers") or 0)
    peak_h = st.get("peak_hour")
    hours = st.get("hours") or {}
    peak_cnt = hours.get(peak_h, hours.get(str(peak_h), 0)) if peak_h is not None else 0
    day = rpt.get("day") or ""
    bot = rpt.get("bot_profile") or {}
    bot_name = bot.get("nickName") or "黛西"
    bot_uri = _avatar_data_uri(
        [bot.get("bigHeadImgUrl") or "", bot.get("smallHeadImgUrl") or ""],
        "bot_profile", bot_name, cache_dir,
    )
    short_label = _short_room_label(rpt.get("room_name") or "")
    header_html = _build_header(rpt, bot_uri)

    resolved = rpt.get("speakers_resolved") or []
    opps = rpt.get("opportunities") or []
    total_pages = 2 if opps else 1

    # ---- Page 1: 发言榜 & 群友画像 ----
    lead1 = (rpt.get("summary") or "").strip() or (
        f"从今日 {total} 条群聊消息里统计 Top {len(resolved)} 活跃群友，记录发言数、角色标签与核心贡献。"
    )
    items_html = []
    for sp in resolved:
        idx = sp["rank"]
        av_uri = _avatar_data_uri(
            [sp.get("bigHeadImgUrl") or "", sp.get("smallHeadImgUrl") or ""],
            f"u_{sp.get('wxid') or idx}", sp["name"], cache_dir,
        )
        bg, fg = PILLS[(idx - 1) % len(PILLS)]
        rank_cls = "rank-top" if idx <= 3 else "rank-norm"
        li_html = "".join(f"<li>{html.escape(h)}</li>" for h in (sp.get("highlights") or []))
        items_html.append(f"""
          <div class="speaker-item">
            <div class="avatar-wrap">
              <img class="avatar-img" src="{av_uri}" alt="{html.escape(sp['name'])}" />
              <span class="rank-dot {rank_cls}">{idx}</span>
            </div>
            <div class="speaker-body">
              <div class="speaker-head">
                <div class="speaker-id">
                  <span class="speaker-name">{html.escape(sp['name'])}</span>
                  <span class="role-pill" style="background:{bg};color:{fg};">{html.escape(sp['role'])}</span>
                </div>
                <div class="count-badge">{sp['count']} 条<span class="count-pct">{sp['pct']:.1f}%</span></div>
              </div>
              <ul class="bullet-list">{li_html}</ul>
            </div>
          </div>
        """)

    peak_val = f"{int(peak_h):02d}:00" if peak_h is not None else "-"
    peak_unit = f"{peak_cnt} 条" if peak_h is not None else ""
    page1_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>{BASE_CSS}</style></head>
<body>
  <div class="page">
    {header_html}
    <div class="hero">
      <div class="meta-line">DAILY REPORT · {html.escape(day)}</div>
      <div class="hero-title">发言榜 &amp; 群友画像</div>
      <div class="hero-lead">{html.escape(lead1)}</div>
      <div class="stats-strip">
        <div class="stat-box">
          <div class="stat-label">今日总消息</div>
          <div class="stat-val">{total}<span class="stat-unit">条</span></div>
        </div>
        <div class="stat-box">
          <div class="stat-label">活跃发言人数</div>
          <div class="stat-val">{speakers_cnt}<span class="stat-unit">人</span></div>
        </div>
        <div class="stat-box">
          <div class="stat-label">最热闹时段</div>
          <div class="stat-val">{peak_val}<span class="stat-unit">{html.escape(peak_unit)}</span></div>
        </div>
      </div>
    </div>
    <div class="speaker-list">{"".join(items_html)}</div>
    <div class="footer">
      <div class="footer-left"><span class="icon-i">i</span><span>{html.escape(short_label)}群聊精华 · {html.escape(bot_name)}</span></div>
      <div class="footer-right">01 / {total_pages:02d}</div>
    </div>
  </div>
</body></html>"""

    pages = [("01-speakers", page1_html)]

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
              </div>
            """)
        page2_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>{BASE_CSS}</style></head>
<body>
  <div class="page">
    {header_html}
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
    """优先用 Playwright 自带 Chromium；Windows 本地开发未装时回退系统 Edge。"""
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
    """渲染双页 PNG，返回生成路径列表 [01-speakers.png, 02-opportunities.png]。"""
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
