"""模型层护栏（阶段 4）：每日预算、响应缓存、备用供应商、llm 事件。全 mock，不联网。"""
import os, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp())
os.environ["BOT_OBS_DIR"] = str(tmp / "events")
os.environ["BOT_OBS_DISABLE"] = "0"
os.environ["MINIMAX_API_KEY"] = "sk-test"
for k in ("BOT_LLM_FALLBACK_BASE_URL", "BOT_LLM_FALLBACK_API_KEY", "BOT_LLM_FALLBACK_MODEL",
          "BOT_LLM_DAILY_TOKENS", "BOT_LLM_DAILY_CALLS", "BOT_LLM_CACHE_TTL", "BOT_LLM_CACHE_MAX"):
    os.environ.pop(k, None)

import obs
from llm.policy import DailyBudget, ResponseCache
from llm.minimax_client import MiniMaxClient, LLMError

# ---- DailyBudget ----
clock = [time.mktime((2026, 12, 17, 10, 0, 0, 0, 0, -1))]
b = DailyBudget(path=tmp / "b.json", max_tokens=100, max_calls=2, clock=lambda: clock[0])
assert b.exceeded() is None
b.add(tokens=60)
assert b.exceeded() is None
b.add(tokens=50)
assert "token" in b.exceeded(), b.exceeded()
b2 = DailyBudget(path=tmp / "b.json", max_tokens=100, max_calls=2, clock=lambda: clock[0])
assert "token" in b2.exceeded()                              # 落盘后重启仍生效
clock[0] += 86400
assert b2.exceeded() is None and b2.snapshot()["tokens"] == 0  # 跨日自动重置
b3 = DailyBudget(max_tokens=0, max_calls=1, clock=lambda: clock[0])
b3.add(tokens=999)
assert b3.exceeded() is None or "次数" in b3.exceeded()
b3.add(tokens=0)
assert "次数" in b3.exceeded()
print("DailyBudget 限额/落盘/跨日重置 OK")

# ---- ResponseCache ----
t = [0.0]
c = ResponseCache(ttl=10, maxsize=2, clock=lambda: t[0])
assert c.enabled
c.put("a", 1); c.put("b", 2); assert c.get("a") == 1; c.put("c", 3)
assert c.get("b") is None and c.get("a") == 1 and c.get("c") == 3     # LRU 淘汰
t[0] += 11
assert c.get("a") is None                                               # TTL 过期
assert not ResponseCache(ttl=0).enabled and not ResponseCache(maxsize=0).enabled
k1 = ResponseCache.make_key("m", [{"role": "user", "content": "hi"}], "low", None)
k2 = ResponseCache.make_key("m", [{"role": "user", "content": "hi"}], "low", None)
k3 = ResponseCache.make_key("m", [{"role": "user", "content": "hi"}], "high", None)
assert k1 == k2 and k1 != k3
print("ResponseCache LRU/TTL/键 OK")

# ---- 客户端：缓存 / 预算 / 事件 ----
OK = {"choices": [{"message": {"content": "你好呀"}}],
      "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
calls = []


def fake_post_one(url, body, headers):
    calls.append((url, body.get("model"), headers.get("Authorization")))
    return OK


cli = MiniMaxClient(base_urls=("https://p.example/v1",), budget=DailyBudget(max_tokens=0, max_calls=0),
                    cache=ResponseCache(ttl=60))
cli._post_one = fake_post_one
assert cli.chat("hi") == "你好呀"
assert cli.chat("hi") == "你好呀" and len(calls) == 1 and cli.last_cached is True   # 第二次命中缓存
assert cli.complete([{"role": "user", "content": "hi"}], cache=False) == "你好呀" and len(calls) == 2
assert cli.complete_raw([{"role": "user", "content": "hi"}])["content"] == "你好呀" and len(calls) == 3

evs = [e for e in obs.load_day(next((tmp / "events").glob("*.jsonl")).stem, tmp / "events") if e["kind"] == "llm"]
assert len(evs) == 4, len(evs)
assert evs[0]["ok"] is True and evs[0]["total_tokens"] == 15 and evs[0]["cached"] is False
assert evs[1]["cached"] is True and evs[1]["total_tokens"] == 0
print("缓存命中 / cache=False 绕过 / llm 事件 OK")

# 预算用完后不再发请求
bcli = MiniMaxClient(base_urls=("https://p.example/v1",), budget=DailyBudget(max_tokens=10, max_calls=0),
                     cache=ResponseCache(ttl=0))
bcalls = []
bcli._post_one = lambda url, body, headers: (bcalls.append(url), OK)[1]
assert bcli.chat("first") == "你好呀"
try:
    bcli.chat("second"); assert False
except LLMError as e:
    assert "预算" in str(e) and e.retriable is False, e
assert len(bcalls) == 1
print("token 预算超限拦截 OK")

# ---- 备用供应商 ----
os.environ["BOT_LLM_FALLBACK_BASE_URL"] = "https://fb.example/v1"
os.environ["BOT_LLM_FALLBACK_API_KEY"] = "sk-fb"
os.environ["BOT_LLM_FALLBACK_MODEL"] = "fb-model"
fb_calls = []


def primary_or_fb(url, body, headers):
    fb_calls.append((url, body.get("model"), headers.get("Authorization")))
    if "primary" in url:
        raise LLMError("upstream 503", 503, retriable=True)
    return {"choices": [{"message": {"content": "备用回复"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


fbcli = MiniMaxClient(base_urls=("https://primary.example/v1",), budget=DailyBudget(max_tokens=0, max_calls=0),
                      cache=ResponseCache(ttl=0))
fbcli._post_one = primary_or_fb
assert fbcli.chat("x") == "备用回复" and fbcli.last_fallback is True
assert fb_calls[-1][0].startswith("https://fb.example/v1") and fb_calls[-1][1] == "fb-model"
assert fb_calls[-1][2] == "Bearer sk-fb"
assert len(fb_calls) == 2
last_ev = [e for e in obs.load_day(next((tmp / "events").glob("*.jsonl")).stem, tmp / "events") if e["kind"] == "llm"][-1]
assert last_ev["fallback"] is True and last_ev["ok"] is True

# 不可重试错误（如参数错误）不切备用
os.environ["BOT_LLM_FALLBACK_BASE_URL"] = "https://fb.example/v1"
n_calls = []
ncli = MiniMaxClient(base_urls=("https://primary.example/v1",), budget=DailyBudget(max_tokens=0, max_calls=0),
                     cache=ResponseCache(ttl=0))


def bad_req(url, body, headers):
    n_calls.append(url)
    raise LLMError("bad", 400, False)


ncli._post_one = bad_req
try:
    ncli.chat("x"); assert False
except LLMError as e:
    assert str(e) == "bad"
assert len(n_calls) == 1 and all("fb.example" not in u for u in n_calls), n_calls
del os.environ["BOT_LLM_FALLBACK_BASE_URL"], os.environ["BOT_LLM_FALLBACK_API_KEY"], os.environ["BOT_LLM_FALLBACK_MODEL"]
print("备用供应商降级 / 不可重试不降级 OK")

print("test_llm_policy OK")
