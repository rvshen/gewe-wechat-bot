"""回归集工具 scripts/regression.py：抽样、每条规则命中、汇总报告、CLI。全 mock。"""
import json, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))
from helpers import raw, private, ROOM
import regression as R

# 1) build_cases：只留触发小助手的文本消息、去重、limit 生效、种子确定
d = Path(tempfile.mkdtemp())
lines = [
    {"recv_at": "x", "payload": raw("wxid_a", "@小助手 今天天气怎么样")},
    {"recv_at": "x", "payload": raw("wxid_a", "@小助手 今天天气怎么样")},   # 重复
    {"recv_at": "x", "payload": raw("wxid_a", "随便聊聊，没叫它")},           # 群聊未 @ → 跳过
    {"recv_at": "x", "payload": private("wxid_b", "在吗")},
    {"recv_at": "x", "payload": {"hello": "world"}},                          # 非消息
]
(d / "2026-12-17.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
cases = R.build_cases(d, limit=10)
assert len(cases) == 2, cases
assert {c["content"] for c in cases} == {"@小助手 今天天气怎么样", "在吗"}, cases
assert all(c.get("cid") for c in cases)
assert len(R.build_cases(d, limit=1)) == 1
print("build_cases 抽样 / 去重 / limit OK")

# 2) evaluate：八条规则逐条命中 + 干净回复
replies = {
    "c1": "",                                                   # R-01
    "c2": "嗯<think>内部推理</think>",                             # R-02
    "c3": "长" * 700,                                           # R-03
    "c4": "看这个：\n```python\nprint(1)\n```",                    # R-04
    "c5": "我帮你查了一下，今天晴。",                               # R-05
    "c6": "好嘞，已经开了一局五子棋！",                              # R-06
    "c7": "我是基于 GeWe 和 MiniMax 跑的。",                       # R-07
    "c8": "图片已经给你做好了，看看。",                              # R-08
    "c9": "今天晴，适合出门走走～",                                # 干净
}
cases2 = [{"cid": k, "content": "q"} for k in replies]
# 给 c6/c8 补上下文：case 未声称 game_started/imaged 才判违规
rep = R.evaluate(cases2, lambda c: replies[c["cid"]])
assert rep["total"] == 9 and rep["clean"] == 1 and rep["errors"] == 0, rep
expected = {"R-01": 1, "R-02": 1, "R-03": 1, "R-04": 1, "R-05": 1, "R-06": 1, "R-07": 1, "R-08": 1}
assert rep["by_rule"] == expected, rep["by_rule"]
assert rep["pass_rate"] == round(1 / 9, 3)
# 上下文放行：真搜过/真开局/真发图就不算违规
ok_cases = [
    {"cid": "s", "searched": True}, {"cid": "g", "game_started": True}, {"cid": "i", "imaged": True},
]
ok_replies = {"s": "我帮你查了一下，今天晴。", "g": "已经开了一局五子棋！", "i": "图片已经给你做好了。"}
rep2 = R.evaluate(ok_cases, lambda c: ok_replies[c["cid"]])
assert rep2["clean"] == 3 and sum(rep2["by_rule"].values()) == 0, rep2
# 模型异常 → 记错误 + R-00，不算干净
rep3 = R.evaluate([{"cid": "e"}], lambda c: (_ for _ in ()).throw(RuntimeError("boom")))
assert rep3["errors"] == 1 and rep3["clean"] == 0 and rep3["failures"][0]["rules"] == ["R-00"]
assert rep3["pass_rate"] == 0.0 and R.evaluate([], lambda c: "")["pass_rate"] is None
print("evaluate 八条规则 / 上下文放行 / 异常容错 OK")

# 3) CLI：checks / build
out = subprocess.run([sys.executable, str(ROOT / "scripts" / "regression.py"), "checks"],
                     capture_output=True, text=True, check=True).stdout
assert "R-01" in out and "R-08" in out and len(out.strip().splitlines()) == 8
set_path = d / "set.jsonl"
subprocess.run([sys.executable, str(ROOT / "scripts" / "regression.py"), "build", "--inbox", str(d),
                "--out", str(set_path), "--limit", "10"], capture_output=True, text=True, check=True)
got = [json.loads(x) for x in set_path.read_text(encoding="utf-8").splitlines()]
assert len(got) == 2
print("CLI checks / build OK")

print("test_regression OK")
