"""回调端按会话并发（杠杆 1）：不同群并行不互堵、同群严格保序、非消息包不入队、/healthz 暴露队列深度。"""
import sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import callback_server as cb
from session_queue import SessionQueues
from helpers import raw, ROOM

ROOM2 = "20000000009@chatroom"


def key_of(msg):
    return msg.room_id or msg.from_wxid


# 1) 不同群并行：A 群被模型卡住时，B 群的消息照常处理完
q = SessionQueues(max_sessions=4, idle_exit=0.5)
gate, a_started = threading.Event(), threading.Event()
b_finished = threading.Event()
started_rooms = []
_lk = threading.Lock()


def dispatch(msg, queued):
    k = key_of(msg)
    with _lk:
        started_rooms.append(k)
    if k == ROOM:
        a_started.set()
        gate.wait(3)
    if k == ROOM2:
        b_finished.set()


assert cb.submit_payload(raw("wxid_a", "卡住 A 群", room=ROOM), qs=q, dispatch=dispatch) is True
assert a_started.wait(2), "A 群没开始处理"
assert cb.submit_payload(raw("wxid_b", "B 群不该被堵", room=ROOM2), qs=q, dispatch=dispatch) is True
assert b_finished.wait(1.0), "A 群处理中把 B 群堵住了（仍是单 worker 队头阻塞）"
gate.set()
assert q.drain(5)
print("不同群并行、不被慢群堵住 OK")

# 2) 同群严格串行且保序；排队耗时如实传给处理函数
q2 = SessionQueues(max_sessions=4, idle_exit=0.5)
order, waits = [], []
active = [0, 0]   # 当前并发, 最大并发
def serial(msg, queued):
    active[0] += 1
    active[1] = max(active[1], active[0])
    try:
        order.append(msg.content)
        waits.append(queued)
        time.sleep(0.08)
    finally:
        active[0] -= 1

for i in range(4):
    assert cb.submit_payload(raw("wxid_a", f"m{i}", room=ROOM), qs=q2, dispatch=serial) is True
assert q2.drain(5)
assert order == ["m0", "m1", "m2", "m3"], order
assert active[1] == 1, active
assert waits[0] < 0.05 and waits[3] >= 0.15, waits
print("同群串行保序 + 排队耗时上报 OK")

# 3) 非消息包（地址验证等）不入队、不占会话
called = []
assert cb.submit_payload({}, qs=q2, dispatch=lambda *a: called.append(a)) is False
assert called == [] and q2.pending() == 0
print("非消息回调不入队 OK")

# 4) 畸形 payload 不抛异常（请求线程要立刻返回 200）
assert cb.submit_payload({"TypeName": "AddMsg", "Data": {"MsgType": "not-a-number"}}, qs=q2,
                         dispatch=lambda *a: called.append(a)) is False
assert called == []
print("畸形 payload 不抛异常 OK")

# 5) /healthz 暴露当前排队深度
old_queues = cb.queues
try:
    cb.queues = q2
    client = cb.app.test_client()
    r = client.get("/healthz")
    assert r.status_code == 200 and r.get_json() == {"ok": True, "queued": 0}, r.get_json()
    hold = threading.Event()
    q2.submit("Z@solo", lambda qd: hold.wait(2))
    time.sleep(0.05)
    j = client.get("/healthz").get_json()
    assert j["ok"] is True and j["queued"] >= 1, j
    hold.set()
    assert q2.drain(5)
finally:
    cb.queues = old_queues
print("/healthz 暴露队列深度 OK")

print("test_callback_concurrency OK")
