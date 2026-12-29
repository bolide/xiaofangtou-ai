"""轻量能量 VAD：在 1GB 内存设备上无需额外模型，按块判定说话起止。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..providers.audio_util import rms


@dataclass
class VADResult:
    utterance: bytes | None = None
    just_started: bool = False
    just_ended: bool = False
    speaking: bool = False
    energy: float = 0.0


class EnergyVAD:
    def __init__(self, threshold: float = 240.0, silence_ms: int = 600, max_utterance_ms: int = 12000,
                 chunk_ms: int = 200, sample_rate: int = 16000):
        self.threshold = threshold
        self.silence_ms = silence_ms
        self.max_utterance_ms = max_utterance_ms
        self.chunk_ms = chunk_ms
        self.sample_rate = sample_rate
        self.speaking = False
        self._buffer = bytearray()
        self._silence = 0
        self._started_at = 0.0
        self.enabled = True

    def reset(self) -> None:
        self.speaking = False
        self._buffer.clear()
        self._silence = 0
        self._started_at = 0.0

    def feed(self, pcm: bytes) -> VADResult:
        energy = rms(pcm)
        voiced = self.enabled and energy >= self.threshold
        res = VADResult(speaking=self.speaking, energy=round(energy, 1))

        if voiced and not self.speaking:
            self.speaking = True
            self._buffer.clear()
            self._started_at = time.time()
            res.just_started = True
        if self.speaking:
            self._buffer.extend(pcm)
            self._silence = 0 if voiced else self._silence + self.chunk_ms
            elapsed_ms = (time.time() - self._started_at) * 1000
            if self._silence >= self.silence_ms or elapsed_ms >= self.max_utterance_ms:
                res.utterance = bytes(self._buffer)
                res.just_ended = True
                self.reset()
        res.speaking = self.speaking
        return res
