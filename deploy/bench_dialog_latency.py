#!/usr/bin/env python3
"""端到端对话延迟基准（第 47 章）。

模拟设备按 200ms 块上传麦克风 PCM 到大脑，测量「语音结束 → speak 命令下发 → WAV 可播放」
各阶段耗时，以及连续多轮对话时是否有轮次被吞掉（_busy 丢音频的回归验证）。

用独立 device_id=bench：与真实设备会话隔离，不干扰用户当前正在进行的对话。
  python deploy/bench_dialog_latency.py --host 192.168.1.200 --rounds 3
"""
from __future__ import annotations

import argparse
import io
import time
import wave
from pathlib import Path

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SAMPLE = ROOT / "deploy" / "assets" / "voice_samples" / "girl" / "xft_device_native_speed.wav"
RATE = 16000
CHUNK_MS = 200
CHUNK_BYTES = RATE * 2 * CHUNK_MS // 1000
DEVICE_ID = "bench"


def load_pcm16k(path: Path) -> bytes:
    """把任意采样率的 16bit WAV 线性重采样成 16k PCM（时长/音高不变，仅换采样率）。"""
    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        x = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32)
    n = int(len(x) * RATE / rate)
    idx = np.arange(n, dtype=np.float64) * rate / RATE
    i0 = np.clip(np.floor(idx).astype(np.int64), 0, len(x) - 2)
    frac = idx - i0
    y = (x[i0] * (1 - frac) + x[i0 + 1] * frac) * 2.0  # 放大 2 倍，稳过 VAD 阈值 2000
    return np.clip(y, -32768, 32767).astype("<i2").tobytes()


def wav_info(data: bytes) -> tuple[int, float]:
    with wave.open(io.BytesIO(data), "rb") as wf:
        return wf.getframerate(), wf.getnframes() / wf.getframerate()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.1.200")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--sample", default=str(DEFAULT_SAMPLE))
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--silence-chunks", type=int, default=5, help="语音后补的静音块数（触发 VAD 断句）")
    a = ap.parse_args()

    base = f"http://{a.host}:{a.port}"
    pcm = load_pcm16k(Path(a.sample))
    chunks = [pcm[i:i + CHUNK_BYTES] for i in range(0, len(pcm), CHUNK_BYTES)]
    chunks = [c for c in chunks if len(c) == CHUNK_BYTES]
    silence = b"\x00" * CHUNK_BYTES
    client = httpx.Client(timeout=12.0,
                          headers={"Content-Type": "audio/x-pcm; rate=16000; channels=1; bits=16"})
    print(f"样本 {a.sample}：{len(chunks)} 块 / {len(chunks)*CHUNK_MS/1000:.2f}s 语音，目标 {base}")

    def cmds():
        return client.get(f"{base}/api/commands?device_id={DEVICE_ID}").json().get("commands", [])

    cmds()  # 清空残留命令
    results = []
    for rnd in range(1, a.rounds + 1):
        t0 = time.perf_counter()
        # 模拟设备实时上传（块间隔 200ms）
        for c in chunks:
            tick = time.perf_counter()
            client.post(f"{base}/api/audio?device_id={DEVICE_ID}", content=c)
            dt = CHUNK_MS / 1000 - (time.perf_counter() - tick)
            if dt > 0:
                time.sleep(dt)
        t_voice_end = time.perf_counter()
        for _ in range(a.silence_chunks):
            tick = time.perf_counter()
            client.post(f"{base}/api/audio?device_id={DEVICE_ID}", content=silence)
            dt = CHUNK_MS / 1000 - (time.perf_counter() - tick)
            if dt > 0:
                time.sleep(dt)
        speak = None
        while time.perf_counter() - t0 < 20:
            for c in cmds():
                if c.get("type") == "speak":
                    speak = c
                    break
            if speak:
                break
            time.sleep(0.05)
        t_speak = time.perf_counter()
        info = ""
        if speak:
            url = speak.get("audio_url", "")
            try:
                w = client.get(base + url if url.startswith("/") else url)
                rate, dur = wav_info(w.content)
                info = f"wav={len(w.content)}B rate={rate}Hz dur={dur:.2f}s local_tts={speak.get('local_tts')}"
            except Exception as e:
                info = f"WAV 下载失败: {e}"
            print(f"轮次 {rnd}: 语音结束→speak {t_speak - t_voice_end:.2f}s，"
                  f"整轮 {t_speak - t0:.2f}s | {info} | text={str(speak.get('text'))[:40]}")
        else:
            print(f"轮次 {rnd}: 超时未收到 speak（本轮被吞）")
        results.append(bool(speak))
        # 立刻开始下一轮，检验 _busy 期间是否被丢弃
        time.sleep(0.2)
    print(f"\n命中 {sum(results)}/{len(results)} 轮")
    client.close()
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
