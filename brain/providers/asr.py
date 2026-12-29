"""语音识别：本地 sherpa-onnx paraformer / OpenAI 兼容 Whisper / 离线 mock。

音频由 Android 桥接端按 200ms 块上传，VAD 在 brain/perception/vad.py 切分，
这里负责把一整段 PCM16 转成中文文本。本地模型跑在 PC 侧大脑进程内，
不需要设备算力、不需要联网、不需要额外密钥。
"""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from ..config import settings
from .audio_util import pcm16_to_wav, rms

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL_DIR = ROOT / "models" / "paraformer-zh-small"


class SherpaASR:
    """离线中文 ASR：sherpa-onnx paraformer-small int8（约 82MB）。"""

    def __init__(self, cfg: dict[str, Any]):
        import sherpa_onnx

        self.model_dir = Path(str(cfg.get("model_dir") or DEFAULT_MODEL_DIR))
        if not self.model_dir.is_absolute():
            self.model_dir = ROOT / self.model_dir
        model = self.model_dir / str(cfg.get("model_file", "model.int8.onnx"))
        tokens = self.model_dir / str(cfg.get("tokens_file", "tokens.txt"))
        missing = [p for p in (model, tokens) if not p.exists()]
        if missing:
            raise FileNotFoundError("本地 ASR 模型缺失: " + ", ".join(str(p) for p in missing))
        self.model_name = model.name
        self._lock = threading.Lock()  # onnxruntime 会话非线程安全，串行识别
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=str(model),
            tokens=str(tokens),
            num_threads=int(cfg.get("num_threads", 2)),
            sample_rate=16000,
            feature_dim=80,
            decoding_method="greedy_search",
            debug=False,
            provider="cpu",
        )

    def _transcribe_sync(self, samples: np.ndarray) -> str:
        with self._lock:
            stream = self.recognizer.create_stream()
            stream.accept_waveform(16000, samples)
            self.recognizer.decode_stream(stream)
            return str(stream.result.text)

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if sample_rate != 16000:
            # 线性重采样（VAD 端固定 16k，此分支仅用于兼容外部音源）
            n = max(1, round(len(samples) * 16000 / sample_rate))
            src = np.arange(len(samples), dtype=np.float32) * (sample_rate / 16000.0)
            samples = np.interp(np.arange(n, dtype=np.float32), src, samples).astype(np.float32)
        loop = asyncio.get_running_loop()
        return (await loop.run_in_executor(None, self._transcribe_sync, samples)).strip()


class MockASR:
    """离线模式下的可预测识别：根据音量/时长产生测试短语，供全链路验证。"""

    def __init__(self) -> None:
        self.override_text: str | None = None

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        if self.override_text is not None:
            return self.override_text
        if rms(pcm) < 100:
            return ""
        # 真实部署时替换为 whisper / funasr；此处返回可触发不同动作的确定性测试文本
        duration = len(pcm) / (2 * sample_rate)
        phrases = ["向前走三十厘米", "看看前面有什么", "你好，小方头", "停下来"]
        return phrases[int(duration * 3) % len(phrases)]


class OpenAIASR:
    def __init__(self, cfg: dict[str, Any]):
        self.api_base = str(cfg.get("api_base", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = str(cfg.get("api_key", ""))
        self.model = str(cfg.get("model", "whisper-1"))
        self.timeout = 30.0

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        wav = pcm16_to_wav(pcm, sample_rate)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.api_base}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                data={"model": self.model, "language": "zh", "response_format": "json"},
                files={"file": ("speech.wav", wav, "audio/wav")},
            )
            resp.raise_for_status()
            return str(resp.json().get("text", "")).strip()


def build_asr(cfg: dict[str, Any] | None = None) -> SherpaASR | MockASR | OpenAIASR:
    cfg = cfg or settings.provider("asr")
    kind = str(cfg.get("type", "auto")).lower()
    if kind in ("sherpa", "local", "auto"):
        try:
            return SherpaASR(cfg)
        except Exception as exc:  # noqa: BLE001
            print(f"[小方头大脑] 本地 ASR 不可用({exc})，回退到云端/mock")
            if kind != "auto":
                raise
    if str(cfg.get("type", "")).lower() == "openai" and cfg.get("api_key"):
        return OpenAIASR(cfg)
    return MockASR()
