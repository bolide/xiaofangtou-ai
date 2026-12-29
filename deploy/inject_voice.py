"""现场诊断工具：把一句中文合成为语音，按 200ms 块注入大脑 /api/audio。

用法：python deploy/inject_voice.py "小方头" [--wait 4]
用于在没有真人说话时验证 麦克风→VAD→ASR→唤醒/对话 全链路。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from brain.config import settings
from brain.providers.asr import build_asr
from brain.providers.tts import build_tts
from brain.providers.audio_util import wav_to_pcm16

BASE = "http://127.0.0.1:8765"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", help="要注入的中文语音内容")
    ap.add_argument("--wait", type=float, default=4.0, help="注入后等待秒数")
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()

    wav = asyncio.run(build_tts(settings.provider("tts")).synthesize(args.text))
    res = wav_to_pcm16(wav)
    pcm = res[0] if isinstance(res, tuple) else wav[44:]
    preview = asyncio.run(build_asr(settings.provider("asr")).transcribe(pcm, 16000))
    print(f"合成 {len(wav)} 字节，ASR 预识别: {preview!r}")

    chunk = 6400  # 200ms @16k/16bit/mono
    silence = b"\x00" * chunk
    t0 = time.time()
    with httpx.Client(timeout=10) as c:
        for i in range(0, len(pcm), chunk):
            c.post(f"{args.base}/api/audio?device_id=xiaofangtou-01", content=pcm[i:i + chunk])
        for _ in range(6):
            c.post(f"{args.base}/api/audio?device_id=xiaofangtou-01", content=silence)
    print(f"注入完成，用时 {time.time() - t0:.2f}s")
    if args.wait > 0:
        time.sleep(args.wait)
    with httpx.Client(timeout=10) as c:
        st = c.get(f"{args.base}/api/state").json()
        stats = c.get(f"{args.base}/api/audio_stats").json()
    print("state:", st["state"], "last_asr:", repr(st["last_asr"]),
          "last_reply:", repr(st["last_reply"]), "distance:", st["session_distance_cm"])
    print("wake_count:", stats.get("wake_count"), "mic_streaming:", stats.get("mic_streaming"))
    for t in st["transcript"][-6:]:
        print(" ", t["role"], str(t["text"])[:100])


if __name__ == "__main__":
    main()
