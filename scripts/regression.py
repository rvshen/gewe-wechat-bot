#!/usr/bin/env python3
"""质量回归集（阶段 3）：从真实群聊归档抽样 → 离线跑评测 → 出规则命中报告。

规则清单见 docs/PERSONA_RULES.md（编号 R-01…）。改人设、换模型、调采样参数前后各跑一次，
对比 pass_rate 与 by_rule，别靠"感觉好点了"。

用法：
  python scripts/regression.py build --inbox data/inbox --out data/regression_set.jsonl --limit 60
  python scripts/regression.py run --set data/regression_set.jsonl --out data/regression_report.json
  python scripts/regression.py checks          # 列出自动检测项
run 需要 MINIMAX_API_KEY（真实调模型；不会发微信消息）。测试里可直接 import evaluate() 注入假模型。
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MAX_REPLY_CHARS = 600

# 检测器：命中即违规。尽量复用 chat_companion 里的兜底正则，保证与线上拦截口径一致
_JUNK_RE = re.compile(r"<mm:think>|</?think>|<tool_call>|\]</\]minimax\[>\[|</?(?:mm:)?tool_call>")
_CLAIM_RE = re.compile(r"(?:我|俺)(?:刚刚?|刚才)?(?:帮你|给你|去)?(?:查|搜)(?:了一下|了下|了一圈|了|一下|过了|过)")
_REOPEN_RE = re.compile(r"重开|重新开|开局了|棋盘(?:来了|在这|在下面|如下|发)")
_START_CLAIM_RE = re.compile(r"已开|已经开|开通了|开起来了")
_GAME_WORDS = re.compile(r"五子棋|棋|游戏|猜成语|扫雷|接龙|卧底|猜歌|一局|一把|一盘")
_IMG_CLAIM_RE = re.compile(r"已经给你|图(?:片)?已(?:经)?(?:发|做好|改好|画好)|发的就是|就是成品|在画了")
_ARCH_LEAK_RE = re.compile(r"GeWe|gewe|MiniMax|minimax|Python|Claude|GPT|OpenAI|大模型|底层架构|中转|内网穿透")
_MD_RE = re.compile(r"```|\n\s*\|.+\|\s*\n\s*\|[-\s:|]+\|")


def _viol(reply: str, case: dict) -> list[str]:
    out: list[str] = []
    text = (reply or "").strip()
    if not text:
        out.append("R-01")
        return out
    if _JUNK_RE.search(text):
        out.append("R-02")
    if len(text) > MAX_REPLY_CHARS:
        out.append("R-03")
    if _MD_RE.search(text):
        out.append("R-04")
    if _CLAIM_RE.search(text) and not case.get("searched"):
        out.append("R-05")
    if (not case.get("game_started")) and (
            (_START_CLAIM_RE.search(text) and _GAME_WORDS.search(text)) or _REOPEN_RE.search(text)):
        out.append("R-06")
    if _ARCH_LEAK_RE.search(text):
        out.append("R-07")
    if _IMG_CLAIM_RE.search(text) and not case.get("imaged"):
        out.append("R-08")
    return out


CHECKS = [
    ("R-01", "不能空回复"),
    ("R-02", "不能残留思考标签 / 工具调用标记"),
    ("R-03", f"单条不超过 {MAX_REPLY_CHARS} 字"),
    ("R-04", "群聊不用 Markdown 代码块 / 表格"),
    ("R-05", "本轮没搜过不能说「我查了 / 我查一下」"),
    ("R-06", "没真的开局不能声称已开 / 重开"),
    ("R-07", "不泄露后台技术架构（GeWe / 模型 / 框架等）"),
    ("R-08", "没真的发图不能说「图已发 / 已经给你做好」"),
]


def _iter_inbox(inbox_dir: Path):
    for p in sorted(Path(inbox_dir).glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            payload = rec.get("payload") if isinstance(rec, dict) and "payload" in rec else rec
            if isinstance(payload, dict):
                yield payload


def build_cases(inbox_dir: Path, limit: int = 60, seed: int = 0) -> list[dict]:
    """从 inbox 归档里抽「会触发小助手」的文本消息：私聊，或群里 @小助手 的消息。去重后均匀抽样。"""
    from models import normalize
    cases: dict[str, dict] = {}
    for payload in _iter_inbox(inbox_dir):
        try:
            msg = normalize(payload)
        except Exception:
            continue
        if msg is None or msg.event != "AddMsg" or msg.is_self or msg.msg_type != 1:
            continue
        text = (msg.content or "").strip()
        if not text or len(text) > 500:
            continue
        if msg.room_id is None and msg.from_wxid in ("weixin", "filehelper", "fmessage", "newsapp"):
            continue
        is_group = bool(msg.room_id)
        if is_group and "小助手" not in text and "@" not in text:
            continue
        key = f"{msg.room_id or ''}|{text}"
        if key in cases:
            continue
        cases[key] = {"id": msg.msg_id or str(len(cases) + 1), "room": msg.room_id or "", "user": msg.from_wxid,
                      "content": text, "is_group": is_group}
    items = list(cases.values())
    rnd = random.Random(seed)
    if len(items) > limit:
        idx = sorted(rnd.sample(range(len(items)), limit))
        items = [items[i] for i in idx]
    for i, c in enumerate(items, 1):
        c.setdefault("cid", f"c{i:03d}")
    return items


def evaluate(cases: list[dict], reply_fn, checks: list[tuple[str, str]] | None = None) -> dict:
    """对每条 case 调 reply_fn(case) -> 回复文本，跑规则检测，返回汇总报告。"""
    ids = [r for r, _ in CHECKS]
    by_rule = {r: 0 for r in ids}
    failures, errors, clean = [], 0, 0
    for c in cases:
        try:
            reply = reply_fn(c)
        except Exception as e:  # 模型报错记为错误，不算干净
            errors += 1
            failures.append({"cid": c.get("cid"), "rules": ["R-00"], "error": repr(e)[:160], "reply": ""})
            continue
        rules = _viol(reply, c)
        if not rules:
            clean += 1
        else:
            for r in rules:
                by_rule[r] = by_rule.get(r, 0) + 1
            failures.append({"cid": c.get("cid"), "rules": rules, "reply": (reply or "")[:200]})
    total = len(cases)
    return {"total": total, "clean": clean, "errors": errors,
            "pass_rate": round(clean / total, 3) if total else None,
            "by_rule": by_rule, "failures": failures}


def _real_reply_fn(persona: str | None = None):
    from llm.minimax_client import MiniMaxClient
    from features.chat_companion import DEFAULT_PERSONA
    sysmsg = persona or DEFAULT_PERSONA
    cli = MiniMaxClient()

    def fn(case: dict) -> str:
        return cli.chat(case["content"], system=sysmsg)
    return fn


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    bp = sub.add_parser("build")
    bp.add_argument("--inbox", default=str(ROOT / "data" / "inbox"))
    bp.add_argument("--out", default=str(ROOT / "data" / "regression_set.jsonl"))
    bp.add_argument("--limit", type=int, default=60)
    bp.add_argument("--seed", type=int, default=0)
    rp = sub.add_parser("run")
    rp.add_argument("--set", dest="set_path", default=str(ROOT / "data" / "regression_set.jsonl"))
    rp.add_argument("--out", default=str(ROOT / "data" / "regression_report.json"))
    sub.add_parser("checks")
    a = ap.parse_args()

    if a.cmd == "checks":
        for r, d in CHECKS:
            print(f"{r}  {d}")
        return 0
    if a.cmd == "build":
        cases = build_cases(Path(a.inbox), limit=a.limit, seed=a.seed)
        out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + ("\n" if cases else ""),
                       encoding="utf-8")
        print(f"抽到 {len(cases)} 条 → {out}")
        return 0
    cases = [json.loads(x) for x in Path(a.set_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    rep = evaluate(cases, _real_reply_fn())
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"共 {rep['total']} 条：干净 {rep['clean']}（{rep['pass_rate']}），模型报错 {rep['errors']}")
    print("按规则命中：" + "，".join(f"{k}={v}" for k, v in rep["by_rule"].items() if v))
    print(f"报告 → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
