"""第 40 章：评估 22.05kHz chaowen 男声模型，挑选「清晰 + 不快 + 仍像小男孩」的端侧参数。

用法：python deploy/gen_voice_samples_chaowen.py
输出：deploy/assets/voice_samples/chaowen_*.wav 与终端指标表
"""
import os
import wave

import numpy as np
import sherpa_onnx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "deploy", "assets", "models", "chaowen_src", "vits-piper-zh_CN-chaowen-medium-int8")
OUT = os.path.join(ROOT, "deploy", "assets", "voice_samples")
TEXT = "你好呀！我是小方头，今天想和我聊点什么？"
CHARS = 20  # 上面这句的字符数，用于估算字速
PLAY_RATE = 16000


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


def resample_linear(x, src_rate, out_rate, pitch, gain):
    """与端侧 StandaloneVoice.resample 完全一致的线性插值；pitch>1 升调并缩短时长。"""
    n = len(x)
    m = max(1, int(n * out_rate / (src_rate * pitch)))
    pos = np.arange(m, dtype=np.float64) * (src_rate * pitch / out_rate)
    i0 = np.clip(np.floor(pos).astype(np.int64), 0, n - 2)
    frac = pos - i0
    return (x[i0] * (1 - frac) + x[i0 + 1] * frac).astype(np.float32) * gain


def write_wav(path, samples, rate):
    s = np.clip(samples, -1.0, 1.0)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((s * 32767).astype("<i2").tobytes())


def report(label, x, rate):
    dur = len(x) / rate
    b14, b48, cen = spectral(x, rate)
    print("%-34s dur=%.2fs 字速=%.2f f0=%.0fHz rms=%.0f peak=%.0f 1-4k=%.3f 4-8k=%.3f centroid=%.0fHz"
          % (label, dur, CHARS / dur, f0_estimate(x, rate),
             np.sqrt(np.mean(x * x)) * 32767, np.max(np.abs(x)) * 32767, b14, b48, cen))


def main():
    os.makedirs(OUT, exist_ok=True)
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
    print("sample_rate =", tts.sample_rate, "speakers =", tts.num_speakers)

    # 对照：在线云夏（16k wav，由 mp3 转出）
    ref = os.path.join(OUT, "_yunxia16k.wav")
    if os.path.exists(ref):
        with wave.open(ref) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
        report("在线 YunxiaNeural(参照)", x, w.getframerate())

    raw = tts.generate(TEXT, sid=0, speed=1.0)
    x0 = np.asarray(raw.samples, dtype=np.float32)
    print("--- 模型原始输出 ---")
    report("chaowen raw 22050Hz", x0, raw.sample_rate)
    write_wav(os.path.join(OUT, "chaowen_raw22k.wav"), x0, raw.sample_rate)

    print("--- 候选参数（pitch=变调, speed=模型语速, gain=增益）---")
    for speed, pitch, gain in [
        (1.00, 1.00, 1.0), (1.00, 1.15, 1.0), (1.00, 1.25, 1.0),
        (0.85, 1.15, 1.0), (0.80, 1.20, 1.0), (0.75, 1.20, 1.0), (0.72, 1.25, 1.0),
    ]:
        a = tts.generate(TEXT, sid=0, speed=speed)
        x = np.asarray(a.samples, dtype=np.float32)
        y = resample_linear(x, a.sample_rate, PLAY_RATE, pitch, gain)
        name = "chaowen_s%02d_p%02d.wav" % (int(speed * 100), int(pitch * 100))
        write_wav(os.path.join(OUT, name), y, PLAY_RATE)
        report("speed=%.2f pitch=%.2f gain=%.1f" % (speed, pitch, gain), y, PLAY_RATE)


if __name__ == "__main__":
    main()
