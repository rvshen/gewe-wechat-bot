#!/usr/bin/env python3
"""把某天的运行事件汇总成核心指标（默认今天，Asia/Shanghai）。

用法：
  python scripts/obs_summary.py                    # 人类可读
  python scripts/obs_summary.py --day 2026-12-17  # 指定日期
  python scripts/obs_summary.py --json             # 机器可读（给看板/机器人）
  python scripts/obs_summary.py --dir /path/events # 指定事件目录（默认 data/events 或 BOT_OBS_DIR）
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import obs  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default=datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d"))
    ap.add_argument("--dir", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    events = obs.load_day(a.day, Path(a.dir) if a.dir else None)
    s = obs.summarize(events)
    if a.json:
        print(json.dumps({"day": a.day, "events": len(events), **s}, ensure_ascii=False))
        return 0
    print(f"日期 {a.day}（事件 {len(events)} 条）")
    print(f"  回复数 {s['replies']} 条，真发成功 {s['sent']} 条，发送成功率 {s['send_success_rate']}")
    print(f"  处理耗时 P95 {s['latency_p95']}s（样本 {s['latency_n']}）")
    print(f"  模型调用 {s['llm_calls']} 次，token 合计 {s['llm_tokens']}")
    print(f"  兜底改写触发 {s['fallback_hits']} 次，错误 {s['errors']} 条")
    for room, r in sorted(s["rooms"].items(), key=lambda kv: -kv[1]["msgs"]):
        print(f"  - {room}: 消息 {r['msgs']}，有回复 {r['replies']}，真发 {r['sent']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
