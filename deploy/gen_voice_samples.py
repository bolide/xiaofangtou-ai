"""试听样本生成：AISHELL-3 多说话人 VITS，用于挑选小方头的「小男孩」端侧音色。"""
import os
import sys
import wave
import numpy as np
import sherpa_onnx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "deploy", "assets", "models", "aishell3_src", "vits-icefall-zh-aishell3")
OUT = os.path.join(ROOT, "deploy", "assets", "voice_samples")
os.makedirs(OUT, exist_ok=True)

TEXT = "你好呀！我是小方头，今天想和我聊点什么？"
SIDS = [1, 6, 16, 32, 69, 10, 33, 40, 66, 100]


def f0_estimate(x, rate):
    """自相关估基频中位数（只取有声帧）。"""
    n = int(rate * 0.04)
    step = n
    vals = []
    for off in range(0, len(x) - n, step):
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


def write_wav(path, samples, rate):
    s = np.clip(samples, -1.0, 1.0)
    pcm = (s * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def resample_linear(x, src_rate, out_rate, pitch=1.0):
    """线性插值把 src_rate 的样本重采样为 out_rate；pitch>1 同时升调并加快语速。"""
    n = len(x)
    m = max(1, int(n * out_rate / (src_rate * pitch)))
    pos = np.arange(m, dtype=np.float64) * (src_rate * pitch / out_rate)
    i0 = np.floor(pos).astype(np.int64)
    frac = pos - i0
    i0 = np.clip(i0, 0, n - 2)
    return (x[i0] * (1 - frac) + x[i0 + 1] * frac).astype(np.float32)


def main():
    d = SRC
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=os.path.join(d, "model.onnx"),
                lexicon=os.path.join(d, "lexicon.txt"),
                tokens=os.path.join(d, "tokens.txt"),
            ),
            num_threads=2,
            provider="cpu",
            debug=False,
        ),
        rule_fsts=",".join(os.path.join(d, f) for f in ("phone.fst", "date.fst", "number.fst")),
        max_num_sentences=1,
    )
    tts = sherpa_onnx.OfflineTts(cfg)
    print("sample_rate =", tts.sample_rate, "speakers =", tts.num_speakers)
    for sid in SIDS:
        a = tts.generate(TEXT, sid=sid, speed=1.0)
        x = np.asarray(a.samples, dtype=np.float32)
        f0 = f0_estimate(x, a.sample_rate)
        name = f"aishell3_sid{sid:03d}_f0{int(f0)}"
        write_wav(os.path.join(OUT, name + "_8k.wav"), x, a.sample_rate)
        # 与设备端一致：上采样到 16kHz，pitch=1.15 做少年化变调
        y = resample_linear(x, a.sample_rate, 16000, 1.15)
        write_wav(os.path.join(OUT, name + "_boy16k.wav"), y, 16000)
        print(f"sid={sid:3d} f0={f0:6.1f} Hz dur={len(x)/a.sample_rate:.2f}s -> {name}")


if __name__ == "__main__":
    main()
