# 架构设计说明

## 1. 两个运行主体

| 主体 | 技术栈 | 职责 |
|---|---|---|
| 设备端桥接 APK | Android 8.1 / Java（无 Gradle，`build_apk.py` 直接调 SDK build-tools） | 麦克风采集与上传、音频播放与口型、数字人渲染、状态灯、摄像头、端侧 ASR/TTS/动作、四级大脑决策 |
| 大脑服务 `brain/` | Python 3 / FastAPI / uvicorn | 会话状态机、ASR/LLM/VLM/TTS providers、长期记忆、定时任务、动作与导航、Web 控制台 |

设备与大脑通过 `HTTP :8765`（音频块 `/api/audio`、命令 `/api/commands`、事件 `/api/event`）通信；动作由设备端 `LocalActions` 或大脑 `brain/robot/xrobot.py` 调 XRobotHub `:8899`。

## 2. 设备端模块

- `BridgeService.java`：总控。`cloudUsable(cfg)` 是唯一决策点；`probeUsbBrain` / `probeLanBrain` / `resolveBrainHost` / `switchBrainHost` 实现动态切换；网络变化由动态广播即时重判；`brainFailCount` 做 failover。
- `AudioPipeline.java`：采集与上传**线程解耦**（有界队列 8 块、满丢最旧、独立上传线程），避免 Wi-Fi 下 POST 阻塞采集造成累积漂移。
- `AudioPlayer.java`：按 WAV fmt 采样率创建 `AudioTrack`，50ms 分块 + 口型窗口，兼容在线 16k 与端侧 VITS 22050Hz。
- `StandaloneVoice.java`：sherpa-onnx Paraformer ASR + VITS TTS，`TTS_SID=0`、`VOICE_SPEED=1.0`、`VOICE_GAIN=1.08`；原生语速、不变调、不重采样。
- `DeepSeekClient.java` / `LocalBrain.java` / `LocalActions.java` / `LocalVision.java`：Wi-Fi 直连云端、端侧小模型对话与动作、本地轻量视觉。
- `Config.java`：`usbBrainPort` 与 `brainPort` 分离，`lanBrainHost` 只改内存不写 XML，避免 `normalizeHost` 把局域网地址收敛回 `127.0.0.1`。
- `FaceView.java` / `StatusLedView.java` / `SelfTestReceiver.java` / `BootReceiver.java`：拟人脸、状态灯、自测广播、开机自启。

## 3. 大脑模块

- `state.py`：会话状态机（`RobotBrain`），VAD 分段、并行双引擎对话、抢话打断、`play_done` 回声解除、`_pending_audio` 忙时补喂、`speak_task` / `prefetch_task` 可取消与复用同一次合成。
- `providers/tts.py`：`SherpaTTS`（服务器本地 VITS，单 worker 线程池 + 128 条 WAV 缓存，`offline=False`）、`EdgeTTS`（带限时/冷却）、`OpenAITTS`、`MockTTS`；模型缺失时回落在线 TTS。
- `providers/asr.py` / `llm.py` / `vlm.py`：sherpa 本地 ASR、OpenAI 兼容 LLM/VLM（DeepSeek）、mock 实现，均由 `build_*` 工厂按配置构造。
- `memory.py`（SQLite 长期记忆与用户画像）、`scheduler.py`（定时任务）、`robot/`（XRobotHub 驱动、步数化导航、安全约束）、`perception/vad.py`（能量 VAD）。
- `config.py`：YAML + 环境变量覆盖；`config.yaml` 缺失时回退 `config.example.yaml`。
- `main.py`：FastAPI 路由与 WebSocket 控制台，`access_log=False` 降低高频音频块写盘开销。

## 4. 四级优先级状态机

```
PC(USB 大脑, 127.0.0.1:8765)
   ↓ 不通且 Wi-Fi 可用
LAN(局域网大脑, <lan-host>:8765)  ← 探测 /health，连续可达后切回
   ↓ 探测失败
WIFI(端侧语音 + DeepSeek 直连)
   ↓ 无 Wi-Fi 或云端连续失败
LOCAL(端侧 ASR + VITS + 小模型)
```

`WIFI` 与 `LOCAL` 为设备独立模式（`standalone reply[WIFI|LOCAL]`）；恢复网络时由广播触发重判。`setup_standalone.py` 通过 `--brain-port` / `--lan-host` 下发配置，可用端口错位方式可逆模拟「断 PC」。

## 5. 对话链路与延迟优化

一次完整回合：`AudioPipeline` 上传 200ms PCM 块 → VAD 判静音 650ms → sherpa ASR → LLM（DeepSeek，预算 2.5s）→ TTS 合成 → WAV 下发 → `AudioTrack` 播放 → `play_done` 解除回声屏蔽。

已知优化点（详见 `docs/report.html` 第 47 章）：

1. 服务器出口无法访问 EdgeTTS（403），改用服务器本地 VITS，避免每句白等 4.7s 后降级、再由设备弱 CPU 现场合成。
2. `_busy` 期间不再丢弃 PCM，缓存到 `_pending_audio` 并在忙完补喂 VAD，保证连续多轮接话。
3. 台词预热与正式播报复用同一次合成，抢话可取消旧任务。
4. 用 `wav_to_pcm16()` 读 WAV 头真实采样率计算播放时长，避免按 16k 公式高估 22050Hz 时长。
5. 采集/上传线程解耦，消除 `200ms + RTT` 的周期漂移。
6. 关闭 uvicorn access log；`silence_ms` 800→650、`remote_budget_s` 5.0→2.5。

延迟基准工具：`deploy/bench_dialog_latency.py`（独立 `device_id=bench` 模拟设备上传，不干扰真实会话）。

## 6. 模型与外部资产

以下资产**已按约定路径随仓库分发**（clone 后无需下载）；白名单见 `.gitignore`，许可见 [third_party/NOTICE.md](../third_party/NOTICE.md)，完整性用 `python scripts/verify_assets.py` 校验：

| 资产 | 用途 | 期望位置 |
|---|---|---|
| sherpa-onnx 1.12.14 jar + JNI SO（armeabi-v7a）、编译期 jar/SO | 端侧 ASR/TTS 运行时与 APK 编译 | `deploy/assets/models/standalone/`、`deploy/assets/models/` |
| Paraformer-zh-small int8 | 端侧 / 服务器 ASR | `models/paraformer-zh-small/`、端侧副本 |
| `vits-piper-zh_CN-xiao_ya-medium`（22050Hz） | 端侧 / 服务器 TTS | `models/tts-xiaoya/`、端侧副本 |
| Android SDK Platform-Tools 35.0.2（adb/fastboot） | ADB 连接与调试 | `third_party/platform-tools/`（Windows 版） |
| `XRobotHub-v1.0.9.apk` | 设备动作中枢 | `deploy/assets/` |

`android/app/src/main/assets/avatar/*.jpg` 为项目自制的数字人口型素材，同样随仓库分发。**仍需自备**：JDK17、Android SDK build-tools + `android-27`、可选 AOSP platform 签名密钥（`XFT_DEV_DIR`）、Linux/macOS 版 adb、编译好的桥接 APK（约 184MB，超过 GitHub 单文件 100MB 限制）、EfficientDet-Lite0 TFLite 与 Root 固件。

## 7. 部署拓扑

- **PC 直连**：`adb reverse tcp:8765 tcp:8765` + `adb forward tcp:8899 tcp:8899`，`deploy/brain_guard.py` 负责设备上线重建与保活。
- **局域网服务器**：Ubuntu 22.04 + netplan 静态 IPv4（禁用 cloud-init 网络配置）+ systemd `xft-brain.service`；`deploy/ssh_deploy_brain.py` 用 paramiko/SFTP 增量同步。
- **开机与充电**：`BootReceiver` + `deploy/magisk/xft_ai_keeper/` 保活，避免充电状态下被系统限制。
