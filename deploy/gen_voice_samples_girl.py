"""离线少女/女声候选评估：与在线晓伊 (zh-CN-XiaoyiNeural) 逐项对齐。

用 sherpa-onnx Python 端加载与设备同架构的 VITS 模型，扫描 speed / 增益 /
温和变调，输出 f0、字速、rms、谱质心、4-8k 占比，并写出试听 WAV。
"""
import os
import sys
import wave
import numpy as np
import sherpa_onnx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "deploy", "assets", "models")
OUT = os.path.join(ROOT, "deploy", "assets", "voice_samples", "girl")
os.makedirs(OUT, exist_ok=True)

TEXT = "你好呀！我是小方头，今天想和我聊点什么？"
CHARS = 20  # 与既有评估脚本一致，仅用于字速换算

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_voice_samples_normal import f0_estimate, spectral, report, write_wav  # noqa: E402


def build(model_dir, onnx_name, data_dir=None):
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=os.path.join(model_dir, onnx_name),
                lexicon=os.path.join(model_dir, "lexicon.txt"),
                tokens=os.path.join(model_dir, "tokens.txt"),
                data_dir=data_dir or "",
            ),
            num_threads=2,
            provider="cpu",
            debug=False,
        ),
        rule_fsts=",".join(os.path.join(model_dir, f)
                          for f in ("phone.fst", "date.fst", "number.fst")),
        max_num_sentences=1,
    )
    return sherpa_onnx.OfflineTts(cfg)


def resample_same_rate(x, rate, pitch, gain):
    """保持输出采样率不变的轻量变调（同时缩短时长，等效升调）。"""
    n = len(x)
    m = max(1, int(n / pitch))
    pos = np.arange(m, dtype=np.float64) * pitch
    i0 = np.clip(np.floor(pos).astype(np.int64), 0, n - 2)
    frac = pos - i0
    return (x[i0] * (1 - frac) + x[i0 + 1] * frac).astype(np.float32) * gain


def main():
    d = os.path.join(MODELS, "xiao_ya_src", "vits-piper-zh_CN-xiao_ya-medium")
    tts = build(d, "zh_CN-xiao_ya-medium.onnx")
    print("xiao_ya sample_rate =", tts.sample_rate, "speakers =", tts.num_speakers)
    rate = tts.sample_rate

    # speed 扫描：找与晓伊 4.17 字/秒最接近的原生语速（不做变调最自然）
    for speed in (1.0, 0.95, 0.9, 0.85, 0.8):
        a = tts.generate(TEXT, sid=0, speed=speed)
        x = np.asarray(a.samples, dtype=np.float32)
        p = os.path.join(OUT, "xiaoya_s%03d.wav" % int(speed * 100))
        write_wav(p, x, rate)
        report("小雅 speed=%.2f gain=1.00" % speed, x, rate)

    # 温和提亮变调（保持 22050 带宽，不损失 8-11kHz）
    a = tts.generate(TEXT, sid=0, speed=0.9)
    x = np.asarray(a.samples, dtype=np.float32)
    for pitch in (1.08, 1.15, 1.22):
        y = resample_same_rate(x, rate, pitch, 1.0)
        p = os.path.join(OUT, "xiaoya_p%03d.wav" % int(pitch * 100))
        write_wav(p, y, rate)
        report("小雅 p=%.2f (speed .9)" % pitch, y, rate)


if __name__ == "__main__":
    main()
