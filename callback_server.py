"""gewe 回调接收端（薄）。

POST /callback/<CALLBACK_SECRET>     ← gewe 控制台填这个（gewe 推送无法自定义 header，用 secret path）
POST /callback  + Header X-Callback-Secret: <CALLBACK_SECRET>   ← 本地调试用
GET  /healthz

收到即：原始 JSON 追加落盘 data/inbox/YYYY-MM-DD.jsonl → 立即返回 200（gewe 要求 3 秒内）
→ normalize 后按会话（群 / 私聊对方）投进 SessionQueues：同群严格保序、不同群并行，
  一个群在等模型/工具时不再堵住其它群（旧版是单个 worker 吃一个全局队列，存在队头阻塞）。

环境变量：CALLBACK_SECRET(必填)、PORT(默认 8787)、BOT_DATA_DIR、
BOT_SEND_ENABLED=1 才真正发送（且仅限 BOT_SEND_ALLOW 白名单）、BOT_OFFLINE=1 本地离线调试。
"""
from __future__ import annotations

import hmac
import json
import logging
import os
from pathlib import Path
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent


def _load_bot_env(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ[k.strip()] = v.strip()


_load_bot_env(BASE / "bot.env")

from flask import Flask, abort, jsonify, request

from app import DATA_DIR, build_router
from models import normalize
import obs
from session_queue import SessionQueues

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("callback")
TZ = ZoneInfo("Asia/Shanghai")
SECRET = os.environ.get("CALLBACK_SECRET", "")
INBOX = DATA_DIR / "inbox"
INBOX.mkdir(parents=True, exist_ok=True)


class _RedactSecret(logging.Filter):
    """访问日志里把 secret path 打码，避免 secret 落进日志。"""
    def filter(self, record):
        if SECRET:
            msg = record.getMessage()
            if SECRET in msg:
                record.msg, record.args = msg.replace(SECRET, "<secret>"), ()
        return True


logging.getLogger("werkzeug").addFilter(_RedactSecret())

app = Flask(__name__)
router = None
queues: "SessionQueues | None" = None          # main() 里初始化；测试可注入
_lock = threading.Lock()
_enqueue_lock = threading.Lock()               # 「normalize → 入队」在请求线程间也保持到达顺序


def _ok_secret(given: str | None) -> bool:
    return bool(SECRET) and given is not None and hmac.compare_digest(given, SECRET)


def _persist(payload: dict) -> None:
    rec = {"recv_at": datetime.now(TZ).isoformat(timespec="seconds"), "payload": payload}
    path = INBOX / f"{datetime.now(TZ):%Y-%m-%d}.jsonl"
    with _lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _dispatch(msg, queued_sec: float = 0.0) -> None:
    """在工作线程里真正路由一条消息；记排队耗时/处理耗时，并发一条结构化 msg 事件。"""
    t0 = time.time()
    trace, err = [], None
    try:
        trace = router.dispatch(msg) or []
        log.info("routed %s room=%s from=%s type=%s queue_wait=%.2fs cost=%.2fs -> %s", msg.msg_id,
                 msg.room_id, msg.from_wxid, msg.type_name, queued_sec, time.time() - t0, trace)
    except Exception as e:
        err = repr(e)
        log.exception("dispatch failed msg=%s room=%s", getattr(msg, "msg_id", "?"), getattr(msg, "room_id", None))
    finally:
        items = [t for t in trace if isinstance(t, dict)]
        obs.emit("msg", msg_id=getattr(msg, "msg_id", ""), room=getattr(msg, "room_id", None) or "",
                 type=getattr(msg, "type_name", ""), queue_wait=round(queued_sec, 3),
                 cost=round(time.time() - t0, 3),
                 hits=[t.get("feature") for t in items if t.get("reply") or t.get("early")],
                 sent=any(bool(t.get("sent")) for t in items), error=err, **{"from": getattr(msg, "from_wxid", "")})


def submit_payload(payload: dict, qs: "SessionQueues | None" = None, dispatch=None) -> bool:
    """normalize 后按会话入队。返回是否入队（非消息包 / 畸形包返回 False，调用方照常回 200）。"""
    qs = queues if qs is None else qs
    dispatch = _dispatch if dispatch is None else dispatch
    with _enqueue_lock:
        try:
            msg = normalize(payload)
        except Exception:
            log.exception("normalize failed，已落盘不入队")
            return False
        if msg is None:
            log.info("非消息回调（可能是地址验证包），已落盘不处理")
            return False
        key = msg.room_id or msg.from_wxid or "-"
        if qs is None:                      # 兜底：没初始化队列（如单测直接调）时同步处理
            dispatch(msg, 0.0)
            return True
        n = qs.submit(key, lambda queued: dispatch(msg, queued))
        if n > 1:
            log.info("msg=%s 进入会话队列 %s（前面还有 %d 条）", msg.msg_id, key, n - 1)
        return True


def _receive():
    payload = request.get_json(silent=True, force=True)
    if payload is None:
        payload = {"_raw_text": request.get_data(as_text=True)[:10000]}
    _persist(payload)
    submit_payload(payload)
    return jsonify({"ret": 200})


@app.post("/callback/<secret>")
def callback_path(secret):
    if not _ok_secret(secret):
        abort(404)
    return _receive()


@app.post("/callback")
def callback_header():
    if not _ok_secret(request.headers.get("X-Callback-Secret")):
        abort(401)
    return _receive()


@app.get("/healthz")
def healthz():
    return jsonify({"ok": True, "queued": queues.pending() if queues is not None else 0})


@app.get("/metrics")
def metrics():
    """本进程启动以来的事件计数快照（messages / llm / fallback / error…）。"""
    return jsonify(obs.snapshot())


def main():
    global router, queues
    if not SECRET:
        raise SystemExit("请设置环境变量 CALLBACK_SECRET")
    if os.environ.get("BOT_OFFLINE") == "1":   # 本地调试：群成员用模拟数据，不调 gewe
        from simulate import fake_list, fake_info
        router = build_router(fetch_list=fake_list, fetch_info=fake_info, send_enabled=False)
    else:
        router = build_router(send_enabled=os.environ.get("BOT_SEND_ENABLED") == "1",
                              report_async=True,
                              context_path=DATA_DIR / "chat_context.json")
    queues = SessionQueues()                   # 每会话一条队列：同群保序、不同群并行
    app.run(host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8787")))


if __name__ == "__main__":
    main()
