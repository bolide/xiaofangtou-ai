"""语音合成：OpenAI 兼容 / Edge TTS / 离线提示音。"""
from __future__ import annotations

import asyncio
import io
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

import numpy as np

from ..config import settings
from .audio_util import mock_tts_wav, wav_to_pcm16, pcm16_to_wav


class MockTTS:
    async def synthesize(self, text: str) -> bytes:
        return mock_tts_wav(text)


class OpenAITTS:
    def __init__(self, cfg: dict[str, Any]):
        self.api_base = str(cfg.get("api_base", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = str(cfg.get("api_key", ""))
        self.model = str(cfg.get("model", "tts-1"))
        self.voice = str(cfg.get("voice", "alloy"))
        self.timeout = 45.0

    async def synthesize(self, text: str) -> bytes:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.api_base}/audio/speech",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model, "voice": self.voice, "input": text, "response_format": "wav"},
            )
            resp.raise_for_status()
            return resp.content


class EdgeTTS:
    """在线中文 TTS；无外网时快速降级，绝不把对话卡在联网重试上。

    第 33 章：edge_tts 无内置超时，断网时 save() 会长时间挂起并重试 3 次，
    表现为「识别到了、也出了文本，但迟迟不出声」。现在单次合成限时 6s、
    最多 2 次，失败后进入 30s 离线冷却，期间直接回落离线提示音。
    """
    OFFLINE_COOLDOWN_S = 30.0
    SYNTH_TIMEOUT_S = 6.0

    def __init__(self, cfg: dict[str, Any]):
        self.voice = str(cfg.get("voice", "zh-CN-XiaoyiNeural"))
        # 在线合成在国内网络下常要 5~10 秒；常用短台词缓存后可直接秒下发。
        self._cache: dict[str, bytes] = {}
        self._max_cache = 64
        self.offline = False              # 供 /health、/api/settings 暴露离线模式
        self._offline_until = 0.0

    def _remember(self, text: str, data: bytes) -> None:
        if len(self._cache) >= self._max_cache:
            self._cache.pop(next(iter(self._cache)), None)
        self._cache[text] = data

    def _mark_offline(self) -> None:
        if not self.offline:
            print("[小方头大脑] 在线语音合成不可用，进入离线本地应答模式", flush=True)
        self.offline = True
        self._offline_until = time.time() + self.OFFLINE_COOLDOWN_S

    async def synthesize(self, text: str) -> bytes:
        hit = self._cache.get(text)
        if hit:
            return hit
        if time.time() < self._offline_until:
            return mock_tts_wav(text)
        import edge_tts
        try:
            import imageio_ffmpeg
            ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_bin = "ffmpeg"
        for attempt in range(2):
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
                mp3_path = Path(tmp.name)
            try:
                await asyncio.wait_for(
                    edge_tts.Communicate(text, self.voice).save(str(mp3_path)),
                    timeout=self.SYNTH_TIMEOUT_S)
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg_bin, "-y", "-i", str(mp3_path), "-ar", "16000", "-ac", "1",
                    "-f", "wav", str(mp3_path) + ".wav",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                await proc.wait()
                wav_path = Path(str(mp3_path) + ".wav")
                if proc.returncode == 0 and wav_path.exists():
                    data = wav_path.read_bytes()
                    wav_path.unlink(missing_ok=True)
                    if data and len(data) > 44:
                        self._remember(text, data)
                        self.offline = False
                    return data
            except Exception:
                pass
            finally:
                Path(str(mp3_path) + ".wav").unlink(missing_ok=True)
                mp3_path.unlink(missing_ok=True)
            await asyncio.sleep(0.3)
        self._mark_offline()
        return mock_tts_wav(text)


class SherpaTTS:
    """服务器本地 VITS 语音合成（sherpa-onnx），零外网依赖。

    第 47 章：微软 EdgeTTS 端点对服务器出口返回 403（WSServerHandshakeError），
    在线合成每句白等 4~6s 后回落无语义提示音，再让设备端 MT8167S 现场跑 VITS，
    断 PC 后表现为「识别到了、很久才出声、对话卡顿缓慢」。改为在 2 核服务器上跑
    与端侧同款的 xiao_ya 22050Hz VITS：合成约 1s、无外网依赖、设备只需下载 WAV 播放。

    注意 generate() 是同步 CPU 密集调用，必须放进单 worker 线程池：
    直接在事件循环里跑会阻塞 /health、/api/audio 等所有请求，反而制造卡顿。
    """
    NAMES = {
        "model": ("xiaoya.onnx", "zh_CN-xiao_ya-medium.onnx"),
        "lexicon": ("xiaoya_lexicon.txt", "lexicon.txt"),
        "tokens": ("xiaoya_tokens.txt", "tokens.txt"),
        "phone": ("xiaoya_phone.fst", "phone.fst"),
        "date": ("xiaoya_date.fst", "date.fst"),
        "number": ("xiaoya_number.fst", "number.fst"),
    }

    def __init__(self, cfg: dict[str, Any]):
        import os
        import concurrent.futures
        import sherpa_onnx

        self.model_dir = os.environ.get("XFT_TTS_MODEL_DIR") or str(
            cfg.get("model_dir", "models/tts-xiaoya"))
        self.speed = float(cfg.get("speed", 1.0))
        self.gain = float(cfg.get("gain", 0.9))
        self.sid = int(cfg.get("sid", 0))
        self.num_threads = int(cfg.get("num_threads", 2))
        self._max_cache = int(cfg.get("cache_size", 128))
        self._cache: dict[str, bytes] = {}
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="xft-tts")
        self.offline = False   # 本地合成有语义，设备端应直接下载 WAV 播放

        def path(key: str) -> str:
            for name in self.NAMES[key]:
                p = os.path.join(self.model_dir, name)
                if os.path.isfile(p):
                    return p
            raise FileNotFoundError("TTS 模型缺少 %s：%s" % (key, self.model_dir))

        tcfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=path("model"), lexicon=path("lexicon"), tokens=path("tokens"),
                    noise_scale=0.667, noise_scale_w=0.8, length_scale=1.0, data_dir="",
                ),
                num_threads=self.num_threads, provider="cpu", debug=False,
            ),
            rule_fsts=",".join(path(k) for k in ("phone", "date", "number")),
            max_num_sentences=1,
        )
        self._engine = sherpa_onnx.OfflineTts(tcfg)
        self.sample_rate = int(self._engine.sample_rate)
        print("[小方头大脑] 本地 VITS 语音合成已加载：%s，%dHz，speed=%.2f gain=%.2f"
              % (self.model_dir, self.sample_rate, self.speed, self.gain), flush=True)

    def _remember(self, text: str, data: bytes) -> None:
        if len(self._cache) >= self._max_cache:
            self._cache.pop(next(iter(self._cache)), None)
        self._cache[text] = data

    def _synth(self, text: str) -> bytes:
        # 可能与 prefetch_tts 排队进同一线程池；若预取已完成就直接吃缓存
        hit = self._cache.get(text)
        if hit:
            return hit
        audio = self._engine.generate(text, sid=self.sid, speed=self.speed)
        x = np.asarray(audio.samples, dtype=np.float32)
        if x.size == 0:
            return mock_tts_wav(text)
        pcm = np.clip(x * self.gain, -1.0, 1.0)
        return pcm16_to_wav((pcm * 32767).astype("<i2").tobytes(), self.sample_rate)

    async def synthesize(self, text: str) -> bytes:
        key = (text or "").strip()
        if not key:
            return mock_tts_wav(key)
        hit = self._cache.get(key)
        if hit:
            return hit
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(self._executor, self._synth, key)
        self._remember(key, data)
        return data


def build_tts(cfg: dict[str, Any] | None = None):
    cfg = cfg or settings.provider("tts")
    t = cfg.get("type")
    if t == "sherpa":
        try:
            return SherpaTTS(cfg)
        except Exception as exc:  # 模型未部署的开发机仍回落在线 TTS，不让大脑起不来
            print("[小方头大脑] 本地 TTS 加载失败，回落 EdgeTTS: %s" % exc, flush=True)
            return EdgeTTS(cfg)
    if t == "openai" and cfg.get("api_key"):
        return OpenAITTS(cfg)
    if t == "edge":
        return EdgeTTS(cfg)
    return MockTTS()
