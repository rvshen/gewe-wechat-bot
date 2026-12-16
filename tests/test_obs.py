"""结构化事件 obs.py：落盘/计数/汇总，坏行容错，CLI 输出。"""
import json, os, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

d = Path(tempfile.mkdtemp())
os.environ["BOT_OBS_DIR"] = str(d)
import obs

# 1) emit 落盘 + 计数
obs.emit("msg", msg_id="1", room="R1", cost=0.2, queue_wait=0.01, hits=["chat"], sent=True, error=None)
obs.emit("msg", msg_id="2", room="R1", cost=0.4, hits=[], sent=False)
obs.emit("msg", msg_id="3", room="R2", cost=3.0, hits=["chat"], sent=False, **{"from": "u1"})
obs.emit("llm", model="m", ok=True, ms=120, total_tokens=300)
obs.emit("llm", model="m", ok=False, error="timeout", total_tokens=0)
obs.emit("fallback", rule="search_claim", changed=True, room="R1")
obs.emit("fallback", rule="game_claim", changed=False, room="R1")
files = list(d.glob("*.jsonl"))
assert len(files) == 1, files
lines = [json.loads(x) for x in files[0].read_text(encoding="utf-8").splitlines()]
assert len(lines) == 7 and lines[0]["kind"] == "msg" and lines[0]["room"] == "R1"
assert "ts" in lines[0]
assert obs.snapshot()["counts"]["msg"] == 3 and obs.snapshot()["counts"]["error"] == 1
print("emit 落盘 / 计数 OK")

# 2) summarize 六项指标
day = files[0].stem
s = obs.summarize(obs.load_day(day, d))
assert s["rooms"]["R1"] == {"msgs": 2, "replies": 1, "sent": 1}, s["rooms"]
assert s["rooms"]["R2"]["msgs"] == 1 and s["replies"] == 2 and s["sent"] == 1
assert s["send_success_rate"] == 0.5, s
assert s["latency_n"] == 3 and 2.5 <= s["latency_p95"] <= 3.0, s["latency_p95"]
assert s["llm_calls"] == 2 and s["llm_tokens"] == 300
assert s["fallback_hits"] == 1
assert s["errors"] == 1, s["errors"]          # 只有 llm ok=False 那条算错误
print("summarize 六项指标 OK")

# 3) 空数据 / 坏行容错
assert obs.summarize([])["send_success_rate"] is None and obs.summarize([])["latency_p95"] == 0.0
(files[0].parent / "2099-01-01.jsonl").write_text('not json\n{"kind":"msg","room":"X","hits":["a"],"sent":true}\n', encoding="utf-8")
assert len(obs.load_day("2099-01-01", d)) == 1
assert obs.load_day("1999-01-01", d) == []
print("空数据 / 坏行容错 OK")

# 4) BOT_OBS_DISABLE=1 不落盘
os.environ["BOT_OBS_DISABLE"] = "1"
n_before = len(files[0].read_text(encoding="utf-8").splitlines())
obs.emit("msg", room="R9")
assert len(files[0].read_text(encoding="utf-8").splitlines()) == n_before
del os.environ["BOT_OBS_DISABLE"]
print("BOT_OBS_DISABLE 生效 OK")

# 5) CLI 汇总（JSON 输出）
out = subprocess.run([sys.executable, str(ROOT / "scripts" / "obs_summary.py"), "--day", day, "--dir", str(d), "--json"],
                     capture_output=True, text=True, check=True)
j = json.loads(out.stdout)
assert j["replies"] == 2 and j["llm_tokens"] == 300 and j["rooms"]["R1"]["msgs"] == 2, j
print("obs_summary CLI OK")

print("test_obs OK")
