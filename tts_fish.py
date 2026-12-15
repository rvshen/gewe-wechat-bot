"""Fish Audio 语音合成（https://api.fish.audio/v1/tts）→ PCM（s16le 24kHz 单声道），供微信语音发送使用。

Key 只从环境变量 FISH_AUDIO_API_KEY 读取，绝不打印、不落盘、不进日志/异常。
模型默认 s3-pro-free（官方免费开发者档；可通过 FISH_AUDIO_MODEL 覆盖，如 s2.1-pro-free / s3-pro）。
音色可通过 FISH_AUDIO_VOICE_ID 指定 reference_id；默认锁定「骚气御姐音」（f44181a3d6d444beae284ad585a1af37），避免不传 reference_id 时随机抽音色。
用量追加到 data/tts_usage.jsonl；遇到 401/402 计费或鉴权类错误当天熔断，由上层回退文字。
"""
from __future__ import annotations

import datetime
import json
import os
import time
import uuid
from pathlib import Path

import requests

ENDPOINT = os.environ.get("FISH_AUDIO_ENDPOINT", "https://api.fish.audio/v1/tts")
DEFAULT_MODEL = "s3-pro-free"
DEFAULT_VOICE_ID = "f44181a3d6d444beae284ad585a1af37"  # 骚气御姐音
DEFAULT_SPEED = 0.95
DEFAULT_TEMPERATURE = 0.45
DEFAULT_TOP_P = 0.65
DEFAULT_CHUNK_LENGTH = 200
SAMPLE_RATE = 24000
USAGE_LOG = os.environ.get(
    "BOT_TTS_USAGE_LOG",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "tts_usage.jsonl"),
)
BILLING_HINTS = ("balance", "quota", "insufficient", "payment", "credit", "invalid token", "余额", "额度", "欠费")


class TTSError(Exception):
    def __init__(self, msg: str, billing: bool = False):
        super().__init__(msg)
        self.billing = billing


_session = requests.Session()
_blocked_day = {"d": ""}


def _key() -> str:
    return os.environ.get("FISH_AUDIO_API_KEY", "").strip()


def _model() -> str:
    return os.environ.get("FISH_AUDIO_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def _voice_id() -> str:
    return os.environ.get("FISH_AUDIO_VOICE_ID", DEFAULT_VOICE_ID).strip() or DEFAULT_VOICE_ID


def _speed() -> float:
    try:
        v = float(os.environ.get("FISH_AUDIO_SPEED", str(DEFAULT_SPEED)))
        return min(max(v, 0.5), 2.0)
    except ValueError:
        return DEFAULT_SPEED


def _temperature() -> float:
    try:
        v = float(os.environ.get("FISH_AUDIO_TEMPERATURE", str(DEFAULT_TEMPERATURE)))
        return min(max(v, 0.1), 1.0)
    except ValueError:
        return DEFAULT_TEMPERATURE


def _top_p() -> float:
    try:
        v = float(os.environ.get("FISH_AUDIO_TOP_P", str(DEFAULT_TOP_P)))
        return min(max(v, 0.1), 1.0)
    except ValueError:
        return DEFAULT_TOP_P


def _chunk_length() -> int:
    try:
        v = int(os.environ.get("FISH_AUDIO_CHUNK_LENGTH", str(DEFAULT_CHUNK_LENGTH)))
        return min(max(v, 100), 300)
    except ValueError:
        return DEFAULT_CHUNK_LENGTH


def available() -> bool:
    return bool(_key()) and _blocked_day["d"] != datetime.date.today().isoformat()


def _log(chars: int, ok: bool, extra: dict) -> None:
    rec = {
        "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "bot": "gewe-wechat-bot",
        "service": "fish-audio",
        "endpoint": ENDPOINT,
        "model": _model(),
        "chars": chars,
        "voice": _voice_id() or "default",
        "ok": ok,
    }
    rec.update(extra)
    try:
        Path(USAGE_LOG).parent.mkdir(parents=True, exist_ok=True)
        with open(USAGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def synth_pcm(
    text: str,
    timeout: float | None = None,
    voice_id: str | None = None,
    speed: float | None = None,
) -> bytes:
    key = _key()
    if not key:
        raise TTSError("FISH_AUDIO_API_KEY 未设置")
    if not available():
        raise TTSError("Fish Audio TTS 今日已停用（鉴权/额度类错误）", billing=True)

    t = (text or "").strip()[:800]
    if not t:
        raise TTSError("空文本无法合成")

    to = float(timeout if timeout is not None else os.environ.get("FISH_AUDIO_TIMEOUT", "20.0"))
    mdl = _model()
    vid = (voice_id if voice_id is not None else _voice_id()).strip()
    spd = _speed() if speed is None else min(max(float(speed), 0.5), 2.0)

    body: dict = {
        "text": t,
        "format": "pcm",
        "sample_rate": SAMPLE_RATE,
        "prosody": {"speed": spd},
        "temperature": _temperature(),
        "top_p": _top_p(),
        "chunk_length": _chunk_length(),
    }
    if vid:
        body["reference_id"] = vid

    rid = str(uuid.uuid4())
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "model": mdl,
    }

    t0 = time.monotonic()
    err: tuple | None = None
    pcm = b""
    for attempt in (1, 2):
        err = None
        try:
            r = _session.post(ENDPOINT, json=body, headers=headers, timeout=(5.0, to))
            if r.status_code == 200:
                pcm = r.content or b""
                if not pcm:
                    err = ("empty", "未收到音频")
                else:
                    break
            else:
                txt = (r.text or "")[:250]
                msg = txt
                try:
                    j = r.json()
                    msg = str(j.get("message") or j.get("detail") or txt)
                except ValueError:
                    pass
                err = (r.status_code, msg[:200])
                if r.status_code in (429, 500, 502, 503, 504) and attempt == 1:
                    time.sleep(0.6)
                    continue
                break
        except requests.RequestException as e:
            err = ("network", type(e).__name__)
            if attempt == 1:
                time.sleep(0.5)
                continue
            break

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    extra = {"request_id": rid, "elapsed_ms": elapsed_ms, "audio_bytes": len(pcm)}
    if err or not pcm:
        err = err or ("empty", "未收到音频")
        extra.update(error_code=err[0], error_msg=str(err[1])[:200])
        _log(len(t), False, extra)
        msg_lower = str(err[1]).lower()
        billing = err[0] in (401, 402) or any(h in msg_lower for h in BILLING_HINTS)
        if billing:
            _blocked_day["d"] = datetime.date.today().isoformat()
        raise TTSError(f"Fish TTS 失败 code={err[0]} msg={str(err[1])[:120]}", billing=billing)

    if len(pcm) % 2 == 1:
        pcm = pcm[:-1]
    if not pcm:
        _log(len(t), False, {**extra, "error_code": "empty", "error_msg": "PCM 长度为 1"})
        raise TTSError("Fish TTS 返回无效 PCM")

    _log(len(t), True, extra)
    return pcm
