"""Fish Audio TTS 与 Agnes AI 生图单测（全 mock，不联网不发消息）。"""
import base64
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image
import agnes_media
import minimax_media
import tts_fish
from features import voice_reply as vr
from features.image_gen import ImageGen, failure_text


class _Resp:
    def __init__(self, status_code=200, content=b"", json_data=None, text=""):
        self.status_code = status_code
        self.content = content
        self._json = json_data
        self.text = text

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"http {self.status_code}")


# ---- 1) Fish Audio TTS：请求头/体、奇数字节对齐、429 重试、402 熔断 ----
orig_fish_post = tts_fish._session.post
orig_env = dict(os.environ)
try:
    os.environ["FISH_AUDIO_API_KEY"] = "fish_test_key"
    os.environ["FISH_AUDIO_MODEL"] = "s3-pro-free"
    os.environ["FISH_AUDIO_VOICE_ID"] = "voice_123"
    os.environ["FISH_AUDIO_SPEED"] = "1.2"
    os.environ["BOT_TTS_USAGE_LOG"] = str(Path(tempfile.mkdtemp()) / "tts.jsonl")
    tts_fish._blocked_day["d"] = ""

    seen = []

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.append((url, json, headers))
        if len(seen) == 1:
            return _Resp(429, text="rate limit")
        return _Resp(200, content=b"\x01\x02\x03\x04\x05")  # 5 字节奇长度

    setattr(tts_fish._session, "post", fake_post)
    pcm = tts_fish.synth_pcm("你好世界")
    assert pcm == b"\x01\x02\x03\x04", pcm
    assert len(seen) == 2
    assert seen[0][2]["model"] == "s3-pro-free"
    assert seen[0][2]["Authorization"] == "Bearer fish_test_key"
    assert seen[0][1]["reference_id"] == "voice_123"
    assert seen[0][1]["format"] == "pcm" and seen[0][1]["sample_rate"] == 24000
    assert seen[0][1]["prosody"]["speed"] == 1.2
    assert seen[0][1]["temperature"] == tts_fish.DEFAULT_TEMPERATURE
    assert seen[0][1]["top_p"] == tts_fish.DEFAULT_TOP_P
    assert seen[0][1]["chunk_length"] == tts_fish.DEFAULT_CHUNK_LENGTH

    # 未显式设置 FISH_AUDIO_VOICE_ID 时，默认锁定 AD学姐，防止随机音色
    os.environ.pop("FISH_AUDIO_VOICE_ID", None)
    seen.clear()
    setattr(tts_fish._session, "post", lambda url, json=None, headers=None, timeout=None: (seen.append(json), _Resp(200, content=b"\x01\x02"))[1])
    tts_fish.synth_pcm("默认音色测试")
    assert seen[0]["reference_id"] == tts_fish.DEFAULT_VOICE_ID

    # 优先走 Fish（即使 MINIMAX_API_KEY 也存在）
    os.environ["MINIMAX_API_KEY"] = "sk-test"
    setattr(tts_fish._session, "post", lambda *a, **kw: _Resp(200, content=b"\x10\x20" * 100))
    data, eng = vr.synth_pcm("测试优先顺序")
    assert eng == "fish" and len(data) == 200

    # 402 熔断
    setattr(tts_fish._session, "post", lambda *a, **kw: _Resp(402, json_data={"message": "No payment"}))
    try:
        tts_fish.synth_pcm("测试")
        assert False, "应抛 TTSError"
    except tts_fish.TTSError as e:
        assert e.billing is True and not tts_fish.available()
finally:
    setattr(tts_fish._session, "post", orig_fish_post)
    tts_fish._blocked_day["d"] = ""
    os.environ.clear()
    os.environ.update(orig_env)

print("Fish Audio TTS 单测 ✅")

# ---- 2) Agnes 生图：URL 下载、大图自动压 JPEG、敏感词识别、ImageGen 自动选 Agnes ----
orig_ag_post = agnes_media._session.post
orig_ag_get = agnes_media._session.get
try:
    os.environ["AGNES_API_KEY"] = "agnes_test_key"
    os.environ["AGNES_IMAGE_MODEL"] = "agnes-image-2.5-flash"
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 180, 90)).save(buf, "PNG")
    png_bytes = buf.getvalue()

    ag_calls = []

    def fake_ag_post(url, json=None, timeout=None, headers=None):
        ag_calls.append((url, json, headers))
        return _Resp(200, json_data={"data": [{"url": "https://img.example/out.png"}]})

    setattr(agnes_media._session, "post", fake_ag_post)
    setattr(agnes_media._session, "get", lambda url, timeout=None: _Resp(200, content=png_bytes))

    out_dir = Path(tempfile.mkdtemp())
    p = agnes_media.generate_image("橘猫晒太阳", out_dir, aspect_ratio="16:9")
    assert p.exists() and p.suffix == ".png" and p.read_bytes() == png_bytes
    assert ag_calls[0][1]["size"] == "1280x720"
    assert ag_calls[0][1]["model"] == "agnes-image-2.5-flash"

    # b64_json + 超 5MB 自动转 JPEG
    big_webp = io.BytesIO()
    Image.new("RGB", (300, 300), (80, 120, 200)).save(big_webp, "WEBP")
    setattr(agnes_media._session, "post", lambda *a, **kw: _Resp(
        200, json_data={"data": [{"b64_json": base64.b64encode(big_webp.getvalue()).decode()}]}
    ))
    p2 = agnes_media.generate_image("蓝天", out_dir)
    assert p2.exists() and p2.suffix == ".jpg" and p2.read_bytes()[:3] == b"\xff\xd8\xff"

    # 敏感词错误处理与 failure_text 兼容
    setattr(agnes_media._session, "post", lambda *a, **kw: _Resp(400, json_data={"error": {"message": "safety policy violated"}}))
    try:
        agnes_media.generate_image("bad", out_dir)
        assert False
    except minimax_media.MediaError as e:
        assert e.sensitive is True and "换个说法" in failure_text(e)

    # ImageGen(gen_fn=None) 自动选择 agnes_media.generate_image
    g = ImageGen(lambda s: True, lambda s: True, lambda s: False, lambda r: None, out_dir=out_dir)
    assert g.gen_fn is agnes_media.generate_image
finally:
    setattr(agnes_media._session, "post", orig_ag_post)
    setattr(agnes_media._session, "get", orig_ag_get)
    os.environ.clear()
    os.environ.update(orig_env)

print("Agnes 生图单测 ✅")
print("test_fish_tts_and_agnes 全部通过")
