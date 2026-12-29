"""音色候选包：把「在线 EdgeTTS 中文音色」与「离线 chaowen 参数档」渲染成可试听 WAV。

用法：python deploy/gen_voice_choices.py
输出：deploy/assets/voice_samples/choices/*.wav + 终端指标表

说明：离线档统一以 22050Hz 输出（变调用 resample_linear 但 outRate=srcRate，
      因此只改音高/时长，不损失 8–11kHz 高频，与设备 2.9.18 的播放链路兼容）。
"""
import asyncio
import os
import wave

import numpy as np
import sherpa_onnx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "deploy", "assets", "models", "chaowen_src",
                   "vits-piper-zh_CN-chaowen-medium-int8")
OUT = os.path.join(ROOT, "deploy", "assets", "voice_samples", "choices")
TEXT = "你好呀！我是小方头，今天想和我聊点什么？"
CHARS = 20

ONLINE = [
    ("Yunxia", "zh-CN-YunxiaNeural", "可爱男童（第 39~42 章在线音色）"),
    ("Yunxi", "zh-CN-YunxiNeural", "阳光少年／活泼男声"),
    ("Yunjian", "zh-CN-YunjianNeural", "激情浑厚男声"),
    ("Yunyang", "zh-CN-YunyangNeural", "专业播报男声"),
    ("Xiaoxiao", "zh-CN-XiaoxiaoNeural", "温暖女声"),
    ("Xiaoyi", "zh-CN-XiaoyiNeural", "活泼少女音（当前在线音色）"),
]

OFFLINE = [
    ("natural", 0.82, 1.00, "自然男声（当前离线音色）"),
    ("youth", 0.85, 1.10, "温和少年音（轻微提亮不变调卡通）"),
    ("calm", 0.72, 1.00, "沉稳慢速男声"),
    ("bright", 0.85, 1.18, "偏年轻明亮男声"),
]


def f0_estimate(x, rate):
    n = int(rate * 0.04)
    vals = []
    for off in range(0, len(x) - n, n):
        seg = x[off:off + n].astype(np.float64)
        if np.sqrt(np.mean(seg ** 2)) < 0.01:
            continue
        seg = seg - seg.mean()
        ac = np.correlate(seg, seg, mode="full")[n - 1:]
        lo, hi = int(rate / 400), int(rate / 70)
        if hi >= len(ac):
            continue
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.3 * ac[0]:
            vals.append(rate / k)
    return float(np.median(vals)) if vals else 0.0


def spectral(x, rate):
    sp = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    fr = np.fft.rfftfreq(len(x), 1 / rate)
    tot = sp.sum()

    def band(a, b):
        return float(sp[(fr >= a) & (fr < b)].sum()) / tot
    return band(1000, 4000), band(4000, 8000), float((fr * sp).sum() / tot)


def report(label, x, rate):
    dur = len(x) / rate
    b14, b48, cen = spectral(x, rate)
    print("%-36s rate=%5d 字速=%.2f f0=%.0fHz rms=%.0f centroid=%.0fHz 4-8k=%.3f"
          % (label, rate, CHARS / dur, f0_estimate(x, rate),
             np.sqrt(np.mean(x * x)) * 32767, cen, b48))


def write_wav(path, samples, rate):
    s = np.clip(samples, -1.0, 1.0)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((s * 32767).astype("<i2").tobytes())


def resample_linear(x, src_rate, out_rate, pitch, gain):
    n = len(x)
    m = max(1, int(n * out_rate / (src_rate * pitch)))
    pos = np.arange(m, dtype=np.float64) * (src_rate * pitch / out_rate)
    i0 = np.clip(np.floor(pos).astype(np.int64), 0, n - 2)
    frac = pos - i0
    return (x[i0] * (1 - frac) + x[i0 + 1] * frac).astype(np.float32) * gain


def mp3_to_wav_16k(mp3_path, wav_path):
    import subprocess
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        ff = "ffmpeg"
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(mp3_path),
                     "-ar", "16000", "-ac", "1", str(wav_path)], check=True)
    with wave.open(wav_path) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768


async def gen_online():
    import edge_tts
    for tag, voice, desc in ONLINE:
        mp3 = os.path.join(OUT, "_%s.mp3" % tag)
        wav = os.path.join(OUT, "online_%s.wav" % tag)
        try:
            await edge_tts.Communicate(TEXT, voice).save(mp3)
            x = mp3_to_wav_16k(mp3, wav)
            report("[在线] %-10s %s" % (tag, desc), x, 16000)
        except Exception as e:
            print("[在线] %s 失败: %s" % (tag, e))


def gen_offline():
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=os.path.join(SRC, "zh_CN-chaowen-medium.onnx"),
                lexicon=os.path.join(SRC, "lexicon.txt"),
                tokens=os.path.join(SRC, "tokens.txt"),
            ),
            num_threads=2, provider="cpu"),
        rule_fsts=",".join(os.path.join(SRC, f) for f in ("phone.fst", "date.fst", "number.fst")),
        max_num_sentences=1)
    tts = sherpa_onnx.OfflineTts(cfg)
    rate = tts.sample_rate
    for tag, speed, pitch, desc in OFFLINE:
        a = tts.generate(TEXT, sid=0, speed=speed)
        x = np.asarray(a.samples, dtype=np.float32)
        # outRate == srcRate：纯变调，不降带宽（设备 AudioPlayer 已支持按 WAV 头播放）
        y = resample_linear(x, rate, rate, pitch, 0.62)
        wav = os.path.join(OUT, "offline_%s.wav" % tag)
        write_wav(wav, y, rate)
        report("[离线] %-10s %s" % (tag, desc), y, rate)


def main():
    os.makedirs(OUT, exist_ok=True)
    print("=== 在线 EdgeTTS（PC / Wi-Fi DeepSeek 场景的 PC 大脑 TTS）===")
    asyncio.run(gen_online())
    print("=== 离线端侧 chaowen（无 PC 场景，22050Hz 原生带宽）===")
    gen_offline()
    print("样本目录:", OUT)


if __name__ == "__main__":
    main()
