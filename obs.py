"""结构化运行事件与指标（阶段 2）。

每条事件一行 JSON 追加到 data/events/YYYY-MM-DD.jsonl（BOT_OBS_DIR 可改目录，BOT_OBS_DISABLE=1 关落盘）。
事件种类：
  msg      每条入站消息处理完一条：msg_id/room/from/type/queue_wait/cost/hits/sent/error
  llm      每次模型调用：model/base/ok/ms/prompt_tokens/completion_tokens/total_tokens/error/cached/fallback
  fallback 兜底改写触发：rule（search_claim / game_claim）/changed/room
summarize(events) 算 6 个核心指标：每群消息与回复数、发送成功率、P95 处理耗时、模型调用数与 token、
兜底改写触发数、错误数。命令行汇总见 scripts/obs_summary.py。
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
_lock = threading.Lock()
_counters: Counter = Counter()
_started = time.time()


def obs_dir() -> Path:
    d = os.environ.get("BOT_OBS_DIR", "").strip()
    if d:
        return Path(d)
    base = os.environ.get("BOT_DATA_DIR", "").strip()
    return (Path(base) if base else Path(__file__).resolve().parent / "data") / "events"


def enabled() -> bool:
    return os.environ.get("BOT_OBS_DISABLE", "") not in ("1", "true", "yes")


def _clean(v):
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    return str(v)


def emit(kind: str, **fields) -> dict:
    """记一条事件：更新进程内计数 + 追加落盘（落盘失败不影响业务）。返回事件 dict（测试用）。"""
    now = datetime.now(TZ)
    rec = {"ts": now.isoformat(timespec="seconds"), "kind": kind, **{k: _clean(v) for k, v in fields.items()}}
    with _lock:
        _counters[kind] += 1
        if fields.get("error"):
            _counters["error"] += 1
        if enabled():
            try:
                d = obs_dir()
                d.mkdir(parents=True, exist_ok=True)
                with (d / f"{now:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            except OSError:
                pass
    return rec


def snapshot() -> dict:
    """本进程启动以来的事件计数（给 /metrics 用）。"""
    with _lock:
        return {"since": _started, "counts": dict(_counters)}


def load_day(day: str, directory: Path | None = None) -> list[dict]:
    """读某天（YYYY-MM-DD）的全部事件；坏行跳过。"""
    p = (Path(directory) if directory else obs_dir()) / f"{day}.jsonl"
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _p95(xs: list[float]) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    idx = min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))
    return round(xs[idx], 3)


def summarize(events) -> dict:
    """把一批事件汇总成核心指标。"""
    rooms: dict[str, dict] = {}
    lat: list[float] = []
    reply_n = sent_n = llm_n = tok = fb = err = 0
    for e in events:
        k = e.get("kind")
        if k == "msg":
            room = e.get("room") or e.get("from") or "?"
            r = rooms.setdefault(room, {"msgs": 0, "replies": 0, "sent": 0})
            r["msgs"] += 1
            if e.get("hits"):
                r["replies"] += 1
                reply_n += 1
            if e.get("sent"):
                r["sent"] += 1
                sent_n += 1
            if e.get("cost") is not None:
                try:
                    lat.append(float(e["cost"]))
                except (TypeError, ValueError):
                    pass
            if e.get("error"):
                err += 1
        elif k == "llm":
            llm_n += 1
            try:
                tok += int(e.get("total_tokens") or 0)
            except (TypeError, ValueError):
                pass
            if e.get("ok") is False or e.get("error"):
                err += 1
        elif k == "fallback":
            if e.get("changed"):
                fb += 1
    return {
        "rooms": rooms,
        "replies": reply_n,
        "sent": sent_n,
        "send_success_rate": round(sent_n / reply_n, 3) if reply_n else None,
        "latency_p95": _p95(lat),
        "latency_n": len(lat),
        "llm_calls": llm_n,
        "llm_tokens": tok,
        "fallback_hits": fb,
        "errors": err,
    }
