"""模型层护栏（阶段 4）：每日预算、响应缓存、备用供应商配置。

预算（环境变量，0 = 不限制）：
  BOT_LLM_DAILY_TOKENS  每日 token 上限（跨进程按日持久化到 data/llm_budget.json）
  BOT_LLM_DAILY_CALLS   每日调用次数上限
缓存（环境变量）：
  BOT_LLM_CACHE_TTL     缓存秒数，默认 120；设 0 关闭
  BOT_LLM_CACHE_MAX     最多缓存条数，默认 256
备用供应商（环境变量，不设则行为与原来一致：只试 MINIMAX_BASE_URLS + 鉴权回退）：
  BOT_LLM_FALLBACK_BASE_URL / BOT_LLM_FALLBACK_API_KEY / BOT_LLM_FALLBACK_MODEL
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path


class DailyBudget:
    """按自然日（本地时间）计数的 token / 调用次数预算，线程安全，可落盘跨进程/重启保留。"""

    def __init__(self, path: "str | Path | None" = None, max_tokens: int | None = None,
                 max_calls: int | None = None, clock=time.time):
        self.path = Path(path) if path else None
        self.max_tokens = int(os.environ.get("BOT_LLM_DAILY_TOKENS", "0")) if max_tokens is None else int(max_tokens)
        self.max_calls = int(os.environ.get("BOT_LLM_DAILY_CALLS", "0")) if max_calls is None else int(max_calls)
        self.clock = clock
        self._lock = threading.Lock()
        self._state = self._load()

    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self.clock()))

    def _fresh(self) -> dict:
        return {"day": self._today(), "tokens": 0, "calls": 0}

    def _load(self) -> dict:
        st = {}
        if self.path is not None:
            try:
                st = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
            except (OSError, ValueError):
                st = {}
        if not isinstance(st, dict) or st.get("day") != self._today():
            st = self._fresh()
        st.setdefault("tokens", 0)
        st.setdefault("calls", 0)
        return st

    def _rollover(self) -> None:
        if self._state.get("day") != self._today():
            self._state = self._fresh()

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def exceeded(self) -> str | None:
        """超预算时返回原因字符串，否则 None。"""
        with self._lock:
            self._rollover()
            if self.max_tokens and self._state["tokens"] >= self.max_tokens:
                return f"今日模型 token 预算已用完（{self._state['tokens']}/{self.max_tokens}）"
            if self.max_calls and self._state["calls"] >= self.max_calls:
                return f"今日模型调用次数预算已用完（{self._state['calls']}/{self.max_calls}）"
        return None

    def add(self, tokens: int = 0, calls: int = 1) -> None:
        with self._lock:
            self._rollover()
            self._state["tokens"] += max(0, int(tokens or 0))
            self._state["calls"] += max(0, int(calls or 0))
            self._save()

    def snapshot(self) -> dict:
        with self._lock:
            self._rollover()
            return dict(self._state)


class ResponseCache:
    """进程内 LRU + TTL 响应缓存。ttl<=0 或 maxsize<=0 时不缓存。"""

    def __init__(self, ttl: float | None = None, maxsize: int | None = None, clock=time.time):
        self.ttl = float(os.environ.get("BOT_LLM_CACHE_TTL", "120")) if ttl is None else float(ttl)
        self.maxsize = int(os.environ.get("BOT_LLM_CACHE_MAX", "256")) if maxsize is None else int(maxsize)
        self.clock = clock
        self._lock = threading.Lock()
        self._data: "OrderedDict[str, tuple[float, object]]" = OrderedDict()

    @property
    def enabled(self) -> bool:
        return self.ttl > 0 and self.maxsize > 0

    @staticmethod
    def make_key(model: str, messages: list, effort: str = "", temperature=None) -> str:
        payload = json.dumps({"m": model, "msgs": messages, "e": effort, "t": temperature},
                             ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str):
        if not self.enabled:
            return None
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            exp, val = hit
            if self.clock() >= exp:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return val

    def put(self, key: str, value) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._data[key] = (self.clock() + self.ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


def fallback_config() -> dict | None:
    """读备用供应商配置；没配 base 就返回 None。"""
    base = os.environ.get("BOT_LLM_FALLBACK_BASE_URL", "").strip().rstrip("/")
    key = os.environ.get("BOT_LLM_FALLBACK_API_KEY", "").strip()
    if not base or not key:
        return None
    return {"base": base, "key": key, "model": os.environ.get("BOT_LLM_FALLBACK_MODEL", "").strip()}
