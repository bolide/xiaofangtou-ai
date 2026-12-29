# 小方头 AI（XiaoFangTou AI）

把优必选「小方头 / VB-W-100」桌面机器人改造成可离线语音交流、摄像头识别、动作避障、拟人脸表情与长期记忆的智能机器人，并支持 PC / 局域网 / 云端 / 端侧四级大脑自动切换。

> 本仓库是**可公开发布的源码快照**：已剔除真实 API Key、SSH 口令、设备序列号、MAC 地址、内网拓扑与运行期隐私数据，并把本机路径、默认地址改为环境变量或示例值。详见 [SECURITY.md](SECURITY.md)。
>
> 本地模型（Paraformer ASR / 小雅 VITS / sherpa-onnx 运行库）与官方 adb、fastboot 工具**已随仓库附带**，clone 后不用再到各处下载；第三方许可见 [third_party/NOTICE.md](third_party/NOTICE.md)，完整性用 `python scripts/verify_assets.py` 校验。

**📘 第一次上手请直接看 [从零打通小方头：连接 → 安装 → 配置 → 使用](docs/GETTING_STARTED.md)** —— 按阶段照做即可完成 ADB 连接、端口映射、APK 安装、端侧/服务器本地模型配置、DeepSeek 接入、四级优先级验证与日常使用；ADB 与本地模型分别有专章 [ADB_GUIDE.md](docs/ADB_GUIDE.md)、[LOCAL_MODEL_SETUP.md](docs/LOCAL_MODEL_SETUP.md)。

## 特性

- **四级大脑优先级**：`PC(USB) > LAN(局域网服务器) > WIFI(端侧语音 + DeepSeek) > LOCAL(端侧小模型)`；网络变化即时重判、连续失败自动降级。
- **端侧离线语音**：sherpa-onnx Paraformer 中文 ASR + VITS 中文 TTS，断网也能说与听；TTS 使用原生语速，不做变调或重采样。
- **PC / 服务器大脑**：FastAPI + WebSocket 控制台，SQLite 长期记忆、用户画像、定时任务、多模态 VLM、动作安全约束。
- **拟人脸与交互**：3D 小男孩蓝色科技感数字人、连续插值口型、眨眼与轻微摇晃、状态灯、素材展示。
- **动作与避障**：XRobotHub 中枢控制，步数化导航、段前障碍扫描、急停关键词、速度/距离/会话预算限制。
- **开机自启与自愈**：BootReceiver、Magisk keeper、brain_guard 保活、netplan 静态地址、systemd 服务。

## 架构

```
┌──────────────────── 小方头设备 (Android 8.1 / MT8167S) ────────────────────┐
│  AudioPipeline ─ 采集/上传解耦 ─┐                                          │
│  StandaloneVoice (ASR/VITS)     ├─ BridgeService ── 四级优先级决策 ────────┤
│  FaceView / CameraCapture       │        │ PC(USB) / LAN / WIFI / LOCAL     │
│  LocalActions ─ XRobotHub:8899 ─┘        │                                 │
└────────────────────────────────────────┼─────────────────────────────────┘
                                         │ HTTP :8765
                          ┌──────────────┴──────────────┐
                          │  brain/ (FastAPI 大脑)       │
                          │  state / providers / robot   │
                          │  memory(SQLite) / scheduler  │
                          └──────────────┬──────────────┘
                     DeepSeek / VLM / 本地 ASR·TTS 模型
```

详细设计见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，完整开发过程与实机取证见 [docs/report.html](docs/report.html)。

## 目录结构

```
.
├── brain/                  # PC / 服务器大脑（FastAPI + 状态机 + providers）
│   ├── providers/          # ASR / LLM / VLM / TTS（含服务器本地 VITS）
│   ├── robot/              # XRobotHub 驱动、导航、安全约束
│   ├── perception/         # 能量 VAD
│   └── web/index.html      # Web 控制台
├── android/                # 设备端桥接 APK 源码（Java，无 Gradle）
│   ├── app/src/main/       # java / res / assets/avatar（数字人素材）
│   └── build_apk.py        # 用 Android SDK build-tools 直接编译签名
├── deploy/                 # 部署、运维、诊断工具脚本
│   ├── ssh_*.py            # 静态 IP / 服务器部署 / SSH 探查（口令只走环境变量）
│   ├── setup_standalone.py # 端侧配置下发
│   ├── bench_dialog_latency.py / inspect/  # 延迟基准与画面/充电验证
│   └── magisk/xft_ai_keeper/               # 开机自启与充电保活
├── models/                 # PC/服务器大脑模型（Paraformer ASR + 小雅 VITS，已内置）
├── third_party/            # 官方 adb/fastboot、ASSETS.sha256 校验清单、NOTICE.md 许可声明
├── tests/                  # pytest 回归测试（130 项）
├── docs/                   # 教程、架构说明与脱敏后的开发报告
│   ├── GETTING_STARTED.md  # 从零打通：连接 / 安装 / 配置 / 使用（主线教程）
│   ├── ADB_GUIDE.md        # ADB、端口映射、网络 ADB、日志与自测广播
│   ├── LOCAL_MODEL_SETUP.md# 端侧/服务器本地模型（已内置）放置与验证
│   ├── ARCHITECTURE.md     # 模块划分与四级优先级状态机
│   └── report.html         # 47 章开发报告（已脱敏）
├── scripts/               # check_secrets.py（密钥自检）、verify_assets.py（资产校验）
├── .github/workflows/ci.yml# GitHub Actions：pytest + 密钥扫描
├── config.example.yaml     # 脱敏示例配置，需要自己修改成config.yaml（默认全 mock，零密钥可跑）
├── requirements.txt / run_brain.py
└── .env.example / .gitignore / LICENSE / SECURITY.md
```

## 快速开始（PC 大脑，无需硬件）

```bash
python -m venv .venv && .venv\Scripts\activate   # Windows
# source .venv/bin/activate                      # Linux/macOS
pip install -r requirements.txt
cp config.example.yaml config.yaml               # 或直接只用环境变量
python run_brain.py                              # 监听 0.0.0.0:8765
```

默认 `config.example.yaml` 的 provider 全是 `mock`，**不需要任何 API Key**即可启动大脑与跑测试（模型文件已随仓库附带，但 mock 模式不加载）：

```bash
python -m pytest -q          # 130 passed
python scripts/check_secrets.py
python scripts/verify_assets.py   # 校验随仓库分发的模型与 adb
```

接入真实能力时，**不要**把 Key 写进 `config.yaml`，改用环境变量（`.env` 已被忽略）：

```bash
XFT_LLM_API_KEY=<your-key> XFT_LLM_TYPE=openai python run_brain.py
```

常用环境变量见 [.env.example](.env.example)；`brain/config.py` 支持 `XFT_<PROVIDER>_TYPE / _API_KEY / _API_BASE / _MODEL` 覆盖，以及 `XFT_CONFIG`、`XFT_PORT`、`XFT_ROBOT_MODE`、`XFT_MEMORY_DB`。

以上是**不带硬件的最小验证**。要真正让小方头连上、装好、配好并用起来，请按 [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) 的阶段 1~5 操作（ADB 连接 → 安装 → 配置 → 使用 → 长期运行），ADB 命令细节见 [docs/ADB_GUIDE.md](docs/ADB_GUIDE.md)，端侧/服务器本地模型见 [docs/LOCAL_MODEL_SETUP.md](docs/LOCAL_MODEL_SETUP.md)。

## 设备端与服务器部署

**设备端 APK**：`android/build_apk.py` 依赖本地 Android SDK（build-tools、android-27）与 JDK17，可选 AOSP platform 签名密钥；端侧模型、jar 与 native 库**已随仓库放在 `deploy/assets/models/`**，`python scripts/verify_assets.py` 可确认。把 SDK/JDK 放到 `XFT_DEV_DIR` 指定目录后运行：

```bash
XFT_DEV_DIR=/path/to/dev python android/build_apk.py
```

**局域网大脑服务器**（Ubuntu 22.04，示例地址 `192.168.1.200`）：

```bash
XFT_SSH_PASS=<password> XFT_SSH_HOST=<server-ip> python deploy/ssh_set_static.py --ip <cidr>
XFT_SSH_PASS=<password> XFT_BRAIN_HOST=<server-ip> python deploy/ssh_deploy_brain.py
```

口令只从 `XFT_SSH_PASS` 环境变量读取，不落盘、不写日志。部署脚本会把 `brain/`、`config.yaml`、模型目录同步到 `XFT_REMOTE_DIR`（默认 `/opt/xft-brain`）并注册 `xft-brain.service`。

**端侧配置下发**：`python deploy/setup_standalone.py --lan-host <server-ip>`；`deploy/deploy.py` 负责 `adb reverse/forward` 与健康检查。

## 安全与脱敏

- 不入库：`config.yaml`、`.env`、SSH 口令、平台签名密钥、设备序列号与 MAC、SQLite 记忆库、日志、设备现场报告。
- **随仓库分发**（白名单精确放行）：ONNX 权重、词典/FST、sherpa-onnx 与 MediaPipe 的 jar/SO、官方 adb/fastboot（`third_party/platform-tools/`）、`XRobotHub-v1.0.9.apk`；许可见 [third_party/NOTICE.md](third_party/NOTICE.md)。
- 不入库：白名单外的 APK（含约 184MB 的桥接 APK，超过 GitHub 单文件 100MB 限制）、AAR / TFLite / 固件镜像 / 音色样本 / 素材缓存 / 历史备份。
- 已替换：真实内网地址改为 `192.168.1.200` 等示例地址、设备序列号改为 `<DEVICE_SERIAL>`、MAC 改为 `<SERVER_MAC>`、本机 Windows 路径改为 `Path.home()` 与 `XFT_DEV_DIR`、签名默认口令改为 `XFT_KEYSTORE_PASS`。
- 提交前请运行 `python scripts/check_secrets.py`；CI 也会执行同样检查。

完整规则见 [SECURITY.md](SECURITY.md)。

## 硬件与许可

- 目标设备：优必选小方头 `VB-W-100`，MT8167S / Android 8.1 / 1GB RAM / 无 NPU；Root 与系统签名相关操作有变砖风险，请自行评估。
- 自研源码采用 [MIT](LICENSE)；随仓库分发的模型权重与平台工具遵循各自许可，见 [third_party/NOTICE.md](third_party/NOTICE.md)；AOSP 密钥与固件不在本仓库分发。

## 文档

| 文档 | 内容 |
|---|---|
| **[docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)** | **主线教程：从零完成连接、安装、配置、使用、长期运行** |
| [docs/ADB_GUIDE.md](docs/ADB_GUIDE.md) | ADB 安装、USB 调试、reverse/forward 原理、网络 ADB、日志、自测广播、排障 |
| [docs/LOCAL_MODEL_SETUP.md](docs/LOCAL_MODEL_SETUP.md) | 本地模型层次、内置资产与放置路径、官方备用下载地址、验证、音色与语速 |
| [third_party/NOTICE.md](third_party/NOTICE.md) | 随仓库分发的模型/adb 资产清单、第三方许可与不包含项 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 模块划分、对话链路、优先级状态机、延迟优化 |
| [docs/report.html](docs/report.html) | 完整开发报告（47 章，已脱敏） |
| [SECURITY.md](SECURITY.md) | 敏感信息清单、清理规则与自检方法 |
| [CHANGELOG.md](CHANGELOG.md) | 版本记录 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 参与开发约定 |
