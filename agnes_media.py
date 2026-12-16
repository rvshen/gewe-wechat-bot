"""Agnes AI 生图接口（https://apihub.agnes-ai.com/v1/images/generations）。

Key 只从环境变量 AGNES_API_KEY 读取，绝不打印、不落盘、不进日志/异常。
默认模型：agnes-image-2.5-flash（可通过 AGNES_IMAGE_MODEL 覆盖）。
异常直接抛出 minimax_media.MediaError，保持与 features/image_gen.py 的失败话术/重试契约完全兼容。
"""
from __future__ import annotations

import base64
import io
import logging
import os
import re
import time
from pathlib import Path

import requests

from minimax_media import IMAGE_READ_TIMEOUT, IMAGE_RETRY_MIN_SEC, IMAGE_TOTAL_SEC, MediaError

DEFAULT_BASE = "https://apihub.agnes-ai.com/v1"
DEFAULT_MODEL = "agnes-image-2.5-flash"
MAX_IMAGE_BYTES = 5 * 1024 * 1024

_ASPECT_SIZE = {
    "1:1": "1024x1024",
    "16:9": "1280x720",
    "9:16": "720x1280",
    "4:3": "1024x768",
    "3:4": "768x1024",
}

_session = requests.Session()
log = logging.getLogger("agnes_media")


def _key() -> str:
    return os.environ.get("AGNES_API_KEY", "").strip()


def _base() -> str:
    return (os.environ.get("AGNES_BASE_URL", DEFAULT_BASE).strip() or DEFAULT_BASE).rstrip("/")


def _model() -> str:
    return os.environ.get("AGNES_IMAGE_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def configured() -> bool:
    return bool(_key())


def _post(path: str, body: dict, timeout) -> dict:
    key = _key()
    if not key:
        raise MediaError("AGNES_API_KEY 未设置")
    try:
        r = _session.post(
            _base() + path,
            json=body,
            timeout=timeout,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
    except requests.RequestException as e:
        raise MediaError(
            f"网络错误 {type(e).__name__}",
            network=True,
            timeout=isinstance(e, requests.Timeout),
        ) from None
    try:
        j = r.json()
    except ValueError:
        raise MediaError(f"非 JSON 响应 http {r.status_code}") from None
    if r.status_code != 200:
        err = j.get("error") if isinstance(j.get("error"), dict) else {}
        msg = str(err.get("message") or j.get("message") or j.get("detail") or "")[:200]
        code = err.get("code") or j.get("code") or r.status_code
        sens = bool(re.search(r"sensitive|safety|policy|moderation|nsfw|敏感|违规", msg, re.I))
        net = r.status_code in (429, 500, 502, 503, 504)
        raise MediaError(f"Agnes {path} http {r.status_code} code={code} {msg}", code=code, sensitive=sens, network=net)
    return j


def _normalize_image_bytes(raw: bytes) -> tuple[bytes, str]:
    """确保输出为 ≤5MB 的 PNG 或 JPEG（relay 图床仅放行 PNG/JPEG 且上限 5MB）。"""
    if not raw:
        raise MediaError("图片内容为空")
    if len(raw) <= MAX_IMAGE_BYTES and raw[:3] in (b"\xff\xd8\xff", b"\x89PN"):
        ext = "png" if raw[:3] == b"\x89PN" else "jpg"
        return raw, ext
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(raw)).convert("RGB")
        for q in (92, 85, 75, 65):
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=q, optimize=True)
            data = buf.getvalue()
            if len(data) <= MAX_IMAGE_BYTES:
                return data, "jpg"
        im.thumbnail((1280, 1280))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=75, optimize=True)
        data = buf.getvalue()
        if len(data) <= MAX_IMAGE_BYTES:
            return data, "jpg"
    except Exception as e:
        raise MediaError(f"图片格式转换失败: {type(e).__name__}") from None
    raise MediaError(f"图片过大 ({len(raw)} 字节)")


def generate_image(
    prompt: str,
    out_dir: Path,
    aspect_ratio: str = "1:1",
    timeout: float | None = None,
    subject_ref: str | None = None,
    total: float | None = None,
    _clock=time.monotonic,
) -> Path:
    """调用 Agnes AI 生图并保存到 out_dir，返回本地文件路径（png 或 jpg）。"""
    del subject_ref  # Agnes images/generations 当前走文生图描述（改图场景由 make_describe 写成完整描述）
    read_to = float(timeout if timeout is not None else IMAGE_READ_TIMEOUT)
    total_sec = float(total if total is not None else IMAGE_TOTAL_SEC)
    deadline = _clock() + total_sec
    size = _ASPECT_SIZE.get(aspect_ratio, "1024x1024")
    body = {
        "model": _model(),
        "prompt": (prompt or "")[:1500],
        "size": size,
        "response_format": "url",
    }

    def left() -> float:
        return deadline - _clock()

    def with_retry(what: str, fn):
        for attempt in (1, 2):
            budget = min(read_to, left() - 5)
            try:
                return fn(max(budget, 5.0))
            except MediaError as e:
                if not e.network or attempt == 2 or left() < IMAGE_RETRY_MIN_SEC:
                    raise
                log.warning("%s 网络失败（%s），剩余 %.0fs，重试一次", what, e, left())

    j = with_retry("Agnes生图请求", lambda t: _post("/images/generations", body, (10, t)))
    items = j.get("data") or []
    if not items or not isinstance(items[0], dict):
        raise MediaError(f"Agnes 没有返回图片 data={str(j)[:120]}")

    first = items[0]
    raw_bytes = b""
    url = (first.get("url") or "").strip()
    b64 = (first.get("b64_json") or "").strip()
    if url:
        def download(t):
            try:
                r = _session.get(url, timeout=(10, min(t, 60)))
                r.raise_for_status()
                return r.content
            except requests.RequestException as e:
                net = not isinstance(e, requests.HTTPError)
                raise MediaError(
                    f"下载图片失败 {type(e).__name__}",
                    network=net,
                    timeout=isinstance(e, requests.Timeout),
                ) from None

        raw_bytes = with_retry("Agnes下载图片", download)
    elif b64:
        try:
            raw_bytes = base64.b64decode(b64)
        except Exception:
            raise MediaError("Agnes 返回的 b64_json 无法解码") from None
    else:
        raise MediaError("Agnes 返回缺少 url 和 b64_json")

    content, ext = _normalize_image_bytes(raw_bytes)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"gen-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid() % 1000}{int(time.time() * 1000) % 1000:03d}.{ext}"
    p.write_bytes(content)
    return p
