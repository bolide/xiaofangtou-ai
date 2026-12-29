# 本地模型与离线语音配置教程

本教程讲清楚「本地模型」在小方头系统里到底是什么、放在哪、怎么验证。**模型权重、sherpa-onnx 运行库与 adb 工具已随本仓库分发**，clone 后无需另行下载；先跑一次 `python scripts/verify_assets.py` 校验完整性。第 1 节的官方地址只在升级版本或资产被误删时才需要。第三方许可汇总见 [third_party/NOTICE.md](../third_party/NOTICE.md)。

## 0. 先厘清概念：这里没有端侧 7B 大模型

小方头是 `MT8167S / Android 8.1 / 1GB RAM / 无 NPU`，跑不动通用大语言模型。系统里的「本地」分三层，别混：

| 层 | 模型 | 跑在哪 | 作用 |
|---|---|---|---|
| 端侧语音 | Paraformer-zh-small int8（ASR）+ VITS `xiao_ya` 22050Hz（TTS） | 设备 APK 内，sherpa-onnx 1.12.14 | **完全离线**地听与说 |
| 端侧对话/动作 | `LocalBrain` / `LocalActions` / `LocalVision`（轻量规则+小模型） | 设备 | 无网时仍能对话、识别唤醒词、执行动作 |
| 大脑侧 | 服务器本地 VITS（`SherpaTTS`）+ DeepSeek LLM | PC 或局域网服务器 | 大脑合成语音并下发 WAV；LLM 走 DeepSeek |

所以「断网也能聊天」= 端侧 ASR/TTS + 端侧轻量对话模型；「聊天更聪明」= 连 PC/服务器大脑，由它调 DeepSeek。四级优先级见 [ARCHITECTURE.md](ARCHITECTURE.md)。若真要端侧跑 7B 级 LLM，需要换硬件（8GB+ RAM 与 NPU），不在本项目范围。

## 1. 资产已内置（官方地址备用）

仓库已按第 2 节的约定路径放好全部模型、jar 与 native 库，直接校验即可：

```bash
python scripts/verify_assets.py          # 期望输出「资产校验通过」
```

仅在升级、重新获取或文件损坏时才用下面四个官方地址。全部来自 sherpa-onnx 官方 GitHub Releases，遵循各自的模型许可（汇总见 [third_party/NOTICE.md](../third_party/NOTICE.md)）：

```bash
mkdir -p /tmp/xft-models && cd /tmp/xft-models

# (1) 中文 ASR：Paraformer small（含 model.int8.onnx 与 tokens.txt）
curl -L -O https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-paraformer-zh-small-2024-03-09.tar.bz2

# (2) 中文 TTS：小雅 VITS（含 onnx / lexicon / tokens / 3 个 rule fst）
curl -L -O https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-zh_CN-xiao_ya-medium.tar.bz2

# (3) Android AAR 1.12.14（Java 接口 classes.jar + kotlin-stdlib）
curl -L -O https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.12.14/sherpa-onnx-1.12.14.aar

# (4) Android native 库（armeabi-v7a 的 .so）
curl -L -O https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.12.14/sherpa-onnx-v1.12.14-android.tar.bz2

for f in *.tar.bz2; do tar xjf "$f"; done
```

> 版本务必用 **1.12.14**：更高版本在 ARMv7 上出现过 `SIGBUS`。AAR 解包得到 `classes.jar`，重命名为 `sherpa.jar`。

## 2. 三个放置路径（仓库已就位，供核对）

### 2.1 PC / 服务器大脑（Python 侧）

```
models/paraformer-zh-small/
├── model.int8.onnx      # ← ASR 包里的 model.int8.onnx
└── tokens.txt           # ← ASR 包里的 tokens.txt

models/tts-xiaoya/
├── xiaoya.onnx          # ← zh_CN-xiao_ya-medium.onnx
├── xiaoya_lexicon.txt   # ← lexicon.txt
├── xiaoya_tokens.txt    # ← tokens.txt
├── xiaoya_phone.fst     # ← phone.fst
├── xiaoya_date.fst      # ← date.fst
└── xiaoya_number.fst    # ← number.fst
```

对应 `config.example.yaml` 的 `providers.asr.model_dir` 与 `providers.tts.model_dir`。把 provider 类型切到 `sherpa` 即可启用：

```bash
cp config.example.yaml config.yaml
# 编辑 config.yaml：providers.asr.type: sherpa、providers.tts.type: sherpa
# 或用环境变量覆盖：
XFT_ASR_TYPE=sherpa XFT_TTS_TYPE=sherpa python run_brain.py
```

`SherpaTTS` 用单 worker 线程池 + 128 条 WAV 缓存，合成约 1.0~1.45s，`offline=False` 表示设备只需下载播放、不必现场合成。模型缺失时 `build_tts()` 会回落到在线 TTS（开发机可用，服务器出口通常不可用）。

### 2.2 端侧 APK（设备侧，离线听说）

构建脚本 `android/build_apk.py` 从 `deploy/assets/models/standalone/` 复制以下 8 个文件到 APK 的 `assets/standalone/`，**文件名必须完全一致**：

| 目标文件名 | 来源 |
|---|---|
| `asr_model.int8.onnx` | Paraformer 包 `model.int8.onnx` |
| `asr_tokens.txt` | Paraformer 包 `tokens.txt` |
| `xiaoya.onnx` | `zh_CN-xiao_ya-medium.onnx` |
| `xiaoya_lexicon.txt` | `lexicon.txt` |
| `xiaoya_tokens.txt` | `tokens.txt` |
| `xiaoya_phone.fst` / `xiaoya_date.fst` / `xiaoya_number.fst` | 对应的 `*.fst` |

> 上述 8 个文件与 `aar_1214/jni/armeabi-v7a/` 的 5 个 `.so` **已随仓库分发**，`build_apk.py` 可直接读取。只有按第 1 节重新下载过模型才需要手工复制：

```bash
mkdir -p deploy/assets/models/standalone/aar_1214/jni/armeabi-v7a
cp /tmp/xft-models/<ASR包>/model.int8.onnx deploy/assets/models/standalone/asr_model.int8.onnx
cp /tmp/xft-models/<ASR包>/tokens.txt      deploy/assets/models/standalone/asr_tokens.txt
# ... 按上表复制其余 6 个 xiaoya_* 文件
```

`StandaloneVoice.java` 首次启动会把它们从 assets 解压到应用私有目录并按最小字节数校验，避免 Android 8.1 上流式读取截断（`xiaoya.onnx` 需 ≥60MB）。加载后以「文件路径」方式给 sherpa-onnx，不用 AssetManager。

### 2.3 编译期依赖（构建 APK 用）

`android/build_apk.py` 还要求以下文件（**已随仓库分发**，许可见 [third_party/NOTICE.md](../third_party/NOTICE.md)）：

```
deploy/assets/models/
├── mp.jar / mpcore.jar / guava-27.0.1-android.jar / protobuf-javalite-4.26.1.jar
├── flogger-0.6.jar / flogger-system-backend-0.6.jar
├── dt-api.jar / dt-cct.jar / dt-runtime.jar / javax.inject-1.jar
├── annotation-1.1.0.jar / auto-value-annotations-1.8.1.jar   # provided
├── jni/armeabi-v7a/libmediapipe_tasks_vision_jni.so           # MediaPipe Task Vision AAR 解出
└── standalone/
    ├── sherpa.jar              # ← sherpa-onnx-1.12.14.aar 的 classes.jar
    ├── kotlin-stdlib.jar       # ← AAR 解出
    ├── sherpa-1.12.14.aar      # 官方 AAR 备份
    └── aar_1214/jni/armeabi-v7a/
        ├── libonnxruntime.so / libonnxruntime4j_jni.so
        ├── libsherpa-onnx-c-api.so / libsherpa-onnx-cxx-api.so
        └── libsherpa-onnx-jni.so    # ← 官方 android tar.bz2 解出
```

这些 jar/so 主要来自 **TensorFlow Lite / MediaPipe Task Vision AAR** 与 sherpa-onnx AAR 的 `classes.jar` / `jni/` 解包，按上表重命名即可。脚本会在缺文件时明确报出路径。

> `aapt2 link` 使用 `-0 onnx -0 txt -0 mvn -0 fst` 保持模型/词典未压缩，随后 `zipalign -p 4096` 做 4KB 页对齐，onnxruntime 才能在 ARMv7 上直接 mmap 权重。

## 3. 验证

**Python 侧（PC / 服务器）**：

```bash
python - <<'PY'
import asyncio, io, wave, numpy as np
from brain.providers.tts import build_tts
tts = build_tts()
wav = asyncio.run(tts.synthesize("你好呀，我是小方头"))
w = wave.open(io.BytesIO(wav))
x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
print("engine:", type(tts).__name__, "rate:", w.getframerate(),
      "dur: %.2fs" % (w.getnframes()/w.getframerate()), "rms: %.0f" % np.sqrt(np.mean(x*x)))
PY
# 期望：engine=SherpaTTS, rate=22050, rms≈2000+，无削峰
```

**设备侧**（先按 [GETTING_STARTED.md](GETTING_STARTED.md) 装好 APK 并运行 `setup_standalone.py` 写入令牌）：

```bash
adb shell am broadcast -a com.xiaofangtou.ai.SELF_TEST_SPEAK \
  --es token xft-selftest-2026 --es text "你好呀，我是小方头"
adb shell "logcat -d -v threadtime | grep -E 'XFT.StandaloneVoice' | tail -20"
# 期望：TTS loaded from file: piper xiao_ya 22k ...
```

**端到端延迟基准**（可选，用独立会话，不干扰真实对话）：

```bash
python deploy/bench_dialog_latency.py --host <大脑地址> --rounds 4
```

## 4. 音色与语速

端侧 TTS 参数在 `StandaloneVoice.java`：

```java
private static final int TTS_SID = 0;
private static final float VOICE_SPEED = 1.0f;   // 原生语速，不人为变速
private static final float VOICE_GAIN = 1.08f;   // 实机幅度校准
```

`synthesize()` 直接 `generate(text, sid, speed)` → 增益 → 按 `engine.sampleRate()` 写 WAV，**不变调、不重采样**。服务器侧 `SherpaTTS` 默认 `speed=1.0 / gain=0.9`，可在 `config.yaml` 的 `providers.tts` 调整。想换音色，把另一套 VITS 模型按同样的 8 文件命名替换即可（`StandaloneVoice` 的 `MODEL_FILES` 与 `LEGACY_FILES` 列出了历史候选）。

## 5. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| 端侧模型加载后无声 | 检查 `xiaoya.onnx` 大小 ≥60MB（assets 解压截断），看 `XFT.StandaloneVoice` 日志 |
| ARMv7 上 `SIGBUS` | 必须 sherpa-onnx **1.12.14**；不要用更新版本 |
| 服务器 TTS 回落在线、每句等 4~5 秒 | `models/tts-xiaoya/` 缺文件或 provider 未设为 `sherpa` |
| 播放变快/变调 | `AudioPlayer` 会按 WAV 头采样率建 `AudioTrack`；确认没把 22050Hz WAV 当 16k 处理 |
| 离线说话像机器人 | 不要设 `VOICE_SPEED < 1.0`；保持 1.0 原生语速 |
| 内存不足 / 卡顿 | 1GB RAM 且无 NPU，模型 num_threads 建议 2；不要在端侧跑大 LLM |
| 模型/adb 文件缺失或校验失败 | 跑 `python scripts/verify_assets.py` 定位；重新 clone 或按第 1 节官方地址恢复；确认没把 Git LFS 指针当成真文件 |
| 模型许可 | 权重与 adb 来自 sherpa-onnx / Android SDK 各 release，遵循各自许可；汇总见 [third_party/NOTICE.md](../third_party/NOTICE.md) |
