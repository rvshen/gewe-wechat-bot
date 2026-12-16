"""MiniMax 大模型客户端（OpenAI 兼容协议 /v1/chat/completions）。

文档：
- 国内站 https://platform.minimaxi.com/docs/guides/text-generation （文档示例域名 api.minimax.cn；api.minimaxi.com 亦可达）
- 海外站 https://platform.minimax.io/docs/guides/text-generation    （api.minimax.io）
- 参数   https://platform.minimax.io/docs/api-reference/text-openai-api

安全：key 只从环境变量 MINIMAX_API_KEY 读取，绝不打印/落盘；异常信息不含请求头、不含 key。

配置（环境变量，均可选）：
  MINIMAX_MODEL        默认 MiniMax-M3.1-Flash
  MINIMAX_BASE_URL     固定某个站点，如 https://api.minimaxi.com/v1；不设则按 DEFAULT_BASE_URLS 顺序尝试，
                       遇到鉴权类错误（401/1004 等，通常是 key 与站点区域不匹配）自动换下一个站点并记住可用的那个。
  MINIMAX_EFFORT       思考深度 low/medium/high/xhigh/max（M3.1-Flash 不能关思考；陪聊默认 low 以降低延迟）
  MINIMAX_TIMEOUT      秒，默认 60

模型层护栏（阶段 4，见 llm/policy.py）：
  每日预算   BOT_LLM_DAILY_TOKENS / BOT_LLM_DAILY_CALLS（0 = 不限）→ 超了直接抛 LLMError 不调接口
  响应缓存   BOT_LLM_CACHE_TTL 秒（默认 120，0 关）/ BOT_LLM_CACHE_MAX
  备用供应商 BOT_LLM_FALLBACK_BASE_URL + _API_KEY + _MODEL：主站可重试错误耗尽重试后切过去
  每次调用发一条 obs "llm" 事件（模型、耗时、token、是否缓存/备用、错误）。
"""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field

import requests

from .policy import DailyBudget, ResponseCache, fallback_config

log = logging.getLogger("llm.minimax")

_shared_budget: DailyBudget | None = None
_shared_cache: ResponseCache | None = None


def _budget() -> DailyBudget:
    global _shared_budget
    if _shared_budget is None:
        try:
            from obs import obs_dir
            path = obs_dir().parent / "llm_budget.json"
        except Exception:
            path = None
        _shared_budget = DailyBudget(path=path)
    return _shared_budget


def _cache() -> ResponseCache:
    global _shared_cache
    if _shared_cache is None:
        _shared_cache = ResponseCache()
    return _shared_cache

DEFAULT_MODEL = "MiniMax-M3.1-Flash"
# sk-cp- 前缀 = Token Plan（订阅）Key；国内/海外 key 不通用，默认先试国内站。
DEFAULT_BASE_URLS = ("https://api.minimaxi.com/v1", "https://api.minimax.io/v1")
_THINK_RE = re.compile(r"<think>.*?</think>", re.S)
_session = requests.Session()        # keep-alive，省 TLS 握手


class LLMError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None, retriable: bool = False):
        super().__init__(msg)
        self.status, self.retriable = status, retriable


def _key() -> str:
    k = os.environ.get("MINIMAX_API_KEY", "").strip()
    i = k.find("sk-")            # 容错：值里可能带「api key 」之类的标签前缀
    if i > 0:
        k = k[i:].strip()
    if not k:
        raise LLMError("环境变量 MINIMAX_API_KEY 未设置")
    return k


@dataclass
class MiniMaxClient:
    model: str = field(default_factory=lambda: os.environ.get("MINIMAX_MODEL", DEFAULT_MODEL))
    effort: str = field(default_factory=lambda: os.environ.get("MINIMAX_EFFORT", "low"))
    timeout: float = field(default_factory=lambda: float(os.environ.get("MINIMAX_TIMEOUT", "60")))
    max_completion_tokens: int = 2048       # 思考 token 也计入，太小会 finish_reason=length 且 content 为空
    temperature: float | None = None
    retries: int = 1                        # 网络错误 / 429 / 5xx 重试次数
    base_urls: tuple[str, ...] = field(default_factory=lambda: (
        (os.environ["MINIMAX_BASE_URL"].rstrip("/"),) if os.environ.get("MINIMAX_BASE_URL") else DEFAULT_BASE_URLS))
    last_usage: dict | None = field(default=None, init=False)
    last_base_url: str | None = field(default=None, init=False)
    budget: object = field(default=None, repr=False)   # DailyBudget；None = 按环境变量懒建共享实例
    cache: object = field(default=None, repr=False)    # ResponseCache；None = 按环境变量懒建共享实例
    last_fallback: bool = field(default=False, init=False)
    last_cached: bool = field(default=False, init=False)

    @staticmethod
    def available() -> bool:
        return bool(os.environ.get("MINIMAX_API_KEY", "").strip())

    # ---- 护栏：预算 / 缓存 / 事件 ----
    def _bd(self) -> DailyBudget:
        return self.budget if self.budget is not None else _budget()

    def _cc(self) -> ResponseCache:
        return self.cache if self.cache is not None else _cache()

    def _check_budget(self) -> None:
        why = self._bd().exceeded()
        if why:
            raise LLMError(why, status=None, retriable=False)

    def _emit(self, ok: bool, t0: float, error: str | None = None, *, cached: bool = False,
              fallback: bool = False) -> None:
        usage = self.last_usage or {}
        tokens = usage.get("total_tokens")
        if tokens is None:
            tokens = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
        try:
            from obs import emit
            emit("llm", model=self.model, base=self.last_base_url, ok=ok, ms=int((time.time() - t0) * 1000),
                 prompt_tokens=usage.get("prompt_tokens") or 0, completion_tokens=usage.get("completion_tokens") or 0,
                 total_tokens=int(tokens or 0), cached=cached, fallback=fallback,
                 error=(error or "")[:160] or None)
        except Exception:
            pass

    def chat(self, user: str, system: str | None = None, history: list[dict] | None = None, **extra) -> str:
        """system 人设 + history（[{role:user/assistant, content}]）+ 本次 user 消息 → 回复文本。"""
        messages = ([{"role": "system", "content": system}] if system else []) + list(history or []) \
            + [{"role": "user", "content": user}]
        return self.complete(messages, **extra)

    def complete(self, messages: list[dict], **extra) -> str:
        no_cache = extra.pop("cache", True) is False
        self.last_cached = False
        self.last_fallback = False
        self.last_usage = None
        body = {"model": self.model, "messages": messages, "reasoning_effort": self.effort,
                "max_completion_tokens": self.max_completion_tokens, **extra}
        if self.temperature is not None:
            body.setdefault("temperature", self.temperature)
        use_cache = not no_cache and "tools" not in body and not body.get("stream")
        ckey = ResponseCache.make_key(self.model, messages, self.effort, body.get("temperature")) if use_cache else None
        if ckey:
            hit = self._cc().get(ckey)
            if hit is not None:
                self.last_cached = True
                self._emit(True, time.time(), cached=True)
                return hit
        t0 = time.time()
        try:
            self._check_budget()
            data = self._post_with_fallback("/chat/completions", body)
            try:
                choice = data["choices"][0]
                text = choice["message"].get("content") or ""
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"响应结构异常: {str(data)[:200]}")
            self.last_usage = data.get("usage")
            text = _THINK_RE.sub("", text).strip()
            if not text:
                raise LLMError(f"模型返回空内容 (finish_reason={choice.get('finish_reason')})")
        except LLMError as e:
            self._emit(False, t0, str(e), fallback=self.last_fallback)
            raise
        u = self.last_usage or {}
        self._bd().add(tokens=u.get("total_tokens") or (u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0))
        if ckey:
            self._cc().put(ckey, text)
        self._emit(True, t0, fallback=self.last_fallback)
        return text

    def complete_raw(self, messages: list[dict], **extra) -> dict:
        """返回原始 assistant message（含 tool_calls），供工具调用循环用；content 里的 <think> 已去掉。"""
        self.last_fallback = False
        self.last_usage = None
        body = {"model": self.model, "messages": messages, "reasoning_effort": self.effort,
                "max_completion_tokens": self.max_completion_tokens, **extra}
        t0 = time.time()
        try:
            self._check_budget()
            data = self._post_with_fallback("/chat/completions", body)
            try:
                msg = dict(data["choices"][0]["message"])
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"响应结构异常: {str(data)[:200]}")
            self.last_usage = data.get("usage")
            msg["content"] = _THINK_RE.sub("", msg.get("content") or "").strip()
        except LLMError as e:
            self._emit(False, t0, str(e), fallback=self.last_fallback)
            raise
        u = self.last_usage or {}
        self._bd().add(tokens=u.get("total_tokens") or (u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0))
        self._emit(True, t0, fallback=self.last_fallback)
        return msg

    def chat_stream(self, user: str, system: str | None = None, history: list[dict] | None = None, **extra):
        """流式：逐块 yield 正文增量（不含思考内容）。只用已知可用站点；出错抛 LLMError（调用方可回退非流式）。"""
        t0 = time.time()
        self.last_usage = None
        self._check_budget()
        messages = ([{"role": "system", "content": system}] if system else []) + list(history or []) \
            + [{"role": "user", "content": user}]
        body = {"model": self.model, "messages": messages, "reasoning_effort": self.effort,
                "max_completion_tokens": self.max_completion_tokens, "stream": True, **extra}
        if self.temperature is not None:
            body.setdefault("temperature", self.temperature)
        base = self.last_base_url or self.base_urls[0]
        headers = {"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"}
        try:
            r = _session.post(base + "/chat/completions", json=body, headers=headers, timeout=self.timeout, stream=True)
        except requests.RequestException as e:
            self._emit(False, t0, f"网络错误: {type(e).__name__}")
            raise LLMError(f"网络错误: {type(e).__name__}", retriable=True) from None
        with r:
            if r.status_code != 200 or "event-stream" not in (r.headers.get("content-type") or ""):
                err = self._check(r) or LLMError(f"流式响应异常 http {r.status_code}", r.status_code)
                self._emit(False, t0, str(err))
                raise err
            self.last_base_url = base
            import json as _json
            # SSE 响应常不带 charset，requests 会推断成 ISO-8859-1 导致中文乱码；强制 UTF-8 解码
            r.encoding = "utf-8"
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    j = _json.loads(data)
                except ValueError:
                    continue
                if j.get("usage"):
                    self.last_usage = j["usage"]
                piece = ((j.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                if piece:
                    yield piece
            u = self.last_usage or {}
            if u:
                self._bd().add(tokens=u.get("total_tokens") or (u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0))
            self._emit(True, t0)

    # ---- 内部 ----
    def _post_with_fallback(self, path: str, body: dict) -> dict:
        """主站（含站点/重试回退）全失败且是 retriable 错误时，切备用供应商再试一次。"""
        try:
            return self._post(path, body)
        except LLMError as e:
            fb = fallback_config()
            if not e.retriable or not fb:
                raise
            log.warning("主模型失败(%s)，切备用供应商 %s", e, fb["base"])
            body2 = dict(body)
            if fb["model"]:
                body2["model"] = fb["model"]
            headers = {"Authorization": f"Bearer {fb['key']}", "Content-Type": "application/json"}
            data = self._post_one(fb["base"] + path, body2, headers)
            self.last_base_url = fb["base"]
            self.last_fallback = True
            return data

    def _post(self, path: str, body: dict) -> dict:
        headers = {"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"}
        order = list(self.base_urls)
        if self.last_base_url in order:           # 已知可用站点优先
            order.remove(self.last_base_url)
            order.insert(0, self.last_base_url)
        err: LLMError | None = None
        for base in order:
            try:
                data = self._post_one(base + path, body, headers)
                self.last_base_url = base
                return data
            except LLMError as e:
                err = e
                if e.status in (401, 403, 1004, 2049):   # 鉴权/区域不匹配 → 换站点
                    log.warning("minimax %s 鉴权失败(%s)，尝试下一个站点", base, e.status)
                    continue
                raise
        raise err or LLMError("无可用站点")

    def _post_one(self, url: str, body: dict, headers: dict) -> dict:
        for attempt in range(self.retries + 1):
            try:
                r = _session.post(url, json=body, headers=headers, timeout=self.timeout)
            except requests.RequestException as e:      # 不把 headers/key 带进异常
                err = LLMError(f"网络错误: {type(e).__name__}", retriable=True)
            else:
                err = self._check(r)
                if err is None:
                    return r.json()
            if not err.retriable or attempt >= self.retries:
                raise err
            time.sleep(1.5 * (attempt + 1))
        raise err  # pragma: no cover

    @staticmethod
    def _check(r: requests.Response) -> LLMError | None:
        try:
            data = r.json()
        except ValueError:
            return LLMError(f"非 JSON 响应 (http {r.status_code})", r.status_code, r.status_code >= 500)
        base = data.get("base_resp") or {}
        code = base.get("status_code") or 0
        if r.status_code == 200 and not code:
            return None
        msg = base.get("status_msg") or (data.get("error") or {}).get("message") or str(data)[:200]
        status = code or r.status_code
        retriable = r.status_code == 429 or r.status_code >= 500 or code in (1002, 1039)   # 限流/超载
        return LLMError(f"MiniMax 错误 http={r.status_code} code={code}: {msg}", status, retriable)
