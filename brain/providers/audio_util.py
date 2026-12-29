"""PCM/WAV 工具函数。"""
from __future__ import annotations

import io
import math
import struct
import wave
import numpy as np


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def wav_to_pcm16(data: bytes) -> tuple[bytes, int, int]:
    with wave.open(io.BytesIO(data), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        return wf.readframes(wf.getnframes()), rate, channels


def rms(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    arr = np.frombuffer(pcm, dtype="<i2")
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr.astype(np.float64) ** 2)))


def mock_tts_wav(text: str, sample_rate: int = 16000) -> bytes:
    """离线生成一段轻柔提示音（不依赖外部 TTS 即可验证喇叭播放链路）。"""
    duration = min(1.6, max(0.45, len(text) * 0.035))
    n = int(sample_rate * duration)
    t = np.linspace(0, duration, n, endpoint=False)
    # 简单三音和弦包络，避免刺耳
    freq = 440.0 + 60.0 * math.sin(len(text))
    signal = (0.22 * np.sin(2 * np.pi * freq * t)
              + 0.10 * np.sin(2 * np.pi * freq * 1.5 * t))
    env = np.minimum(1.0, t / 0.04) * np.minimum(1.0, (duration - t) / 0.12)
    samples = np.clip(signal * env * 32767, -32768, 32767).astype("<i2")
    return pcm16_to_wav(samples.tobytes(), sample_rate)
