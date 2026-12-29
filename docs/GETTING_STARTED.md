# 从零打通小方头：连接 → 安装 → 配置 → 使用

这份教程面向第一次接触本项目的人：**只靠本仓库 + 一台 PC + 一根数据线**（本地模型与 adb 工具已随仓库附带），把优必选小方头（`VB-W-100`）变成能离线听说、能联网用 DeepSeek、能动作的桌面机器人。

配套文档：

| 文档 | 什么时候看 |
|---|---|
| [ADB_GUIDE.md](ADB_GUIDE.md) | 所有 adb 命令、端口映射原理、网络 ADB、日志与自测广播 |
| [LOCAL_MODEL_SETUP.md](LOCAL_MODEL_SETUP.md) | 端侧/服务器本地模型下载、重命名、放置与验证 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 想理解模块划分与四级优先级状态机 |
| [SECURITY.md](../SECURITY.md) | 密钥、内网地址、设备标识的处理规则 |
| [third_party/NOTICE.md](../third_party/NOTICE.md) | 随仓库分发的模型/adb 资产清单与第三方许可 |
| [docs/report.html](report.html) | 47 章完整开发记录与实机取证 |

---

## 路线图

| 阶段 | 做什么 | 完成标志 |
|---|---|---|
| 0 准备 | 装 Python / 依赖、校验内置模型与 adb | `verify_assets.py` 通过、`deploy.py check` 无 FAIL |
| 1 连接 | USB 调试、`adb reverse` / `forward` | `adb devices` 出现 `device`，`/health` 与 `/ping` 通 |
| 2 安装 | 中枢 + 桥接 APK（Root 可选） | 屏幕出现「小方头」并启动桥接 |
| 3 配置 | `config.yaml`、设备端 `xft_bridge.xml`、四级优先级 | 能按 `PC > LAN > WIFI > LOCAL` 自动切换 |
| 4 使用 | 语音、动作、素材、自测 | 说话有回应，`pytest` / `selftest` 通过 |
| 5 长期运行 | 开机自启、服务器部署、静态 IP | 断电重启后无需人工干预 |

---

## 阶段 0：准备

**硬件**：小方头 `VB-W-100`（MT8167S / Android 8.1 / 1GB RAM）、数据线、PC、同一局域网的 Wi-Fi（可选）、Ubuntu 22.04 小服务器（可选，用于常驻大脑）。

**PC 软件**：Python ≥3.10、JDK17、Android SDK build-tools + `android-27` platform、可选的 AOSP platform 签名密钥。**adb / fastboot 已内置**在 `third_party/platform-tools/`（Windows 版 35.0.2）；Linux/macOS 用户自行安装官方 platform-tools 或设 `ADB_PATH`。

```bash
git clone <你的仓库URL> && cd <仓库目录>
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q                      # 130 passed，确认基线可用
python scripts/verify_assets.py          # 校验内置模型 / 运行库 / adb（约 350MB）
python deploy/deploy.py check             # 环境自检，FAIL 项必须先修
```

`check` 里的 `WARN` 大多是可选的（JDK/SDK/签名密钥/编译好的 APK 尚未准备），按下面各阶段补齐；「ADB 工具」与模型相关项应因内置资产而通过。adb 查找顺序与 `ADB_PATH` / `XFT_DEV_DIR` 见 [ADB_GUIDE.md 第 1 节](ADB_GUIDE.md)。

**已随仓库分发的资产**（clone 即得，先 `python scripts/verify_assets.py` 校验；许可见 [third_party/NOTICE.md](../third_party/NOTICE.md)）：

- `deploy/assets/XRobotHub-v1.0.9.apk`（设备原厂动作中枢）
- `models/`、`deploy/assets/models/`：Paraformer ASR、小雅 VITS 权重、sherpa-onnx 1.12.14 jar/native 库、MediaPipe/TFLite 编译期 jar 与 `.so` → [LOCAL_MODEL_SETUP.md](LOCAL_MODEL_SETUP.md)
- `third_party/platform-tools/`：官方 adb 1.0.41 / fastboot（Windows 版，Apache-2.0）→ [ADB_GUIDE.md 第 1 节](ADB_GUIDE.md)

**仍需自备**（许可、体积或平台原因）：

- JDK17、Android SDK build-tools + `android-27` platform（→ `XFT_DEV_DIR`）、可选 AOSP platform 签名密钥
- Linux/macOS 版 platform-tools
- 编译好的桥接 APK（约 184MB，超过 GitHub 单文件 100MB 限制；按 2.3 节本地构建或从 Release Assets 获取）
- Root 相关固件与工具（可选）→ `deploy/root_setup.py` 会提示所需文件

---

## 阶段 1：用 ADB 连接设备

详细原理与全部命令见 [ADB_GUIDE.md](ADB_GUIDE.md)，这里只给最短路径。

```bash
# 1) 设备开启 USB 调试后确认连接
adb devices                              # <SERIAL>  device
python deploy/deploy.py preflight          # 只读侦察，输出型号/Android 版本/root 状态

# 2) 两条端口映射（重启/重插后会消失，见阶段 5）
python deploy/deploy.py reverse            # adb reverse tcp:8765 tcp:8765
adb forward tcp:8899 tcp:8899              # 或由 deploy/deploy.py install-hub 自动完成
adb reverse --list && adb forward --list

# 3) 验证大脑与中枢
curl http://127.0.0.1:8765/health
curl http://127.0.0.1:8899/ping
```

拔线后仍要调试，可用网络 ADB（[ADB_GUIDE.md 第 4 节](ADB_GUIDE.md)）：

```bash
python deploy/deploy.py network-adb --ip <设备IP>
adb connect <设备IP>:5555
```

**常见坑**：`adb install -r` 卡住 → 用 `MSYS_NO_PATHCONV=1 adb push <apk> /data/local/tmp/xft.apk` + `adb shell pm install -r /data/local/tmp/xft.apk`；多设备要带 `-s <SERIAL>`；Git Bash 路径要加 `MSYS_NO_PATHCONV=1`。

---

## 阶段 2：安装

### 2.1 Root（可选，谨慎）

`deploy/deploy.py` 走的是**保守路线：不刷分区、不解锁 Bootloader**。桥接 APK 走 HTTP，用 `--unsigned` 的 debug 签名也能跑，因此 Root **不是必须的**。Root 仅用于：

- 开机自启与防待机（Magisk keeper）
- 用 root 直接写设备端 `xft_bridge.xml` 批量下发配置
- 系统签名带来的额外系统能力

如确需 Root，务必先备份再操作：

```bash
python deploy/root_setup.py check                    # 只读检查
python deploy/deploy.py backup                       # 演练模式，只打印建议命令
python deploy/root_setup.py backup --confirm-backup  # 实际备份（需 root）
python deploy/root_setup.py install-keeper           # 安装开机守护模块
python deploy/root_setup.py apply                    # 应用防待机与白名单
python deploy/root_setup.py status                   # 查看守护状态
```

> 刷 boot / 解锁 Bootloader 有变砖风险，且固件与工具不随本仓库分发。首次部署建议**跳过 Root**，用配置页（3.3 节）完成配置。

### 2.2 安装动作中枢

```bash
python deploy/deploy.py install-hub
# 等价于：adb install -r deploy/assets/XRobotHub-v1.0.9.apk
#         + 拉起 com.visbot.robotctl + adb forward tcp:8899 tcp:8899
curl http://127.0.0.1:8899/ping           # 期望 ready=true
```

没有中枢也不影响语音：把 `config.yaml` 的 `robot.mode` 设为 `mock`（本地仿真）或 `no_hardware`（只记录不执行），动作链路不会报错。

### 2.3 编译桥接 APK

模型、AAR、jar、so 已随仓库放在 `deploy/assets/models/` 与 `models/`，先跑 `python scripts/verify_assets.py` 确认；只需自备 JDK17 与 Android SDK（含 android-27、build-tools），用 `XFT_DEV_DIR` 指向它们，然后：

```bash
XFT_DEV_DIR=<sdk/jdk/签名密钥目录> python android/build_apk.py
# 产物：deploy/assets/XiaoFangTouAIBridge.apk
# 无平台签名密钥时：python android/build_apk.py --unsigned
```

脚本用 `aapt2 / javac / d8 / zipalign / apksigner` 直接编译，不依赖 Gradle；缺任何依赖都会明确打印路径。

### 2.4 安装到设备

```bash
# 方式 A：项目封装（自动授权 + 拉起）
python deploy/deploy.py install-bridge

# 方式 B：推荐，大 APK 更稳（Windows Git Bash 需 MSYS_NO_PATHCONV=1）
MSYS_NO_PATHCONV=1 adb push deploy/assets/XiaoFangTouAIBridge.apk /data/local/tmp/xft.apk
adb shell pm install -r /data/local/tmp/xft.apk

adb shell pm grant com.xiaofangtou.ai android.permission.CAMERA
adb shell pm grant com.xiaofangtou.ai android.permission.RECORD_AUDIO
adb shell monkey -p com.xiaofangtou.ai 1
adb shell dumpsys package com.xiaofangtou.ai | grep versionName
```

在设备屏幕上打开「小方头」，点「启动桥接」并允许摄像头/麦克风权限。屏幕右上角的配置入口（或 `adb shell am start -n com.xiaofangtou.ai/.ConfigActivity`）可打开配置页。

---

## 阶段 3：配置

### 3.1 PC / 服务器大脑的 `config.yaml`

```bash
cp config.example.yaml config.yaml       # 已被 .gitignore 排除，切勿提交
python run_brain.py                       # 监听 0.0.0.0:8765
curl http://127.0.0.1:8765/health        # ok=true
```

`config.example.yaml` 默认所有 provider 为 `mock`，零密钥即可跑。要用真实能力，**优先用环境变量注入密钥**：

```bash
XFT_LLM_API_KEY=<你的 DeepSeek Key> XFT_LLM_TYPE=openai python run_brain.py
```

或编辑本地 `config.yaml` 的 `providers.llm.api_key`（同样不要提交）。`brain/config.py` 支持 `XFT_<PROVIDER>_TYPE / _API_KEY / _API_BASE / _MODEL` 覆盖，完整变量表见 [.env.example](../.env.example)。

服务器本地 TTS 与本地 ASR 的启用方式见 [LOCAL_MODEL_SETUP.md 第 2.1 节](LOCAL_MODEL_SETUP.md)。

### 3.2 设备端配置下发（需 root）

`deploy/setup_standalone.py` 读取**本机** `config.yaml` 的 `providers.llm` 段，把 Key / 模型 / 模式写入设备 `/data/data/com.xiaofangtou.ai/shared_prefs/xft_bridge.xml`：

```bash
python deploy/setup_standalone.py                     # 自动同步密钥与模型，模式保持原样
python deploy/setup_standalone.py --mode local        # 强制纯离线本地模型
python deploy/setup_standalone.py --mode wifi         # 强制端侧语音 + Wi-Fi 直连 DeepSeek
python deploy/setup_standalone.py --lan-host <服务器IP>   # 指定局域网大脑
python deploy/setup_standalone.py --brain-port 8766   # 可逆模拟「断 PC」（调试用，测完改回 8765）
```

脚本会先 `am force-stop` 再写 XML，避免运行中的 `Config.save()` 覆写；同时写入自测广播令牌。输出中的 `key_masked=` 只显示前 6 位。

> **安全提醒**：Key 会落在设备应用私有目录里。请使用额度受限、可随时轮换的 Key；设备若转交他人，先清除该配置（见 [SECURITY.md](../SECURITY.md)）。

### 3.3 无 root：用配置页

```bash
adb shell am start -n com.xiaofangtou.ai/.ConfigActivity
```

页面可设置：大脑地址/端口、API Base、API Key、模型、唤醒词、运行模式下拉框（`auto` / `wifi` / `local`）、远程 LLM / 本地模型 / 唤醒 / 靠近 / 定时开关。保存时会同步给大脑（`/api/settings` 热更新），独立模式下则只存本机。

配置键与 `xft_bridge.xml` 的对应关系（root 手工写入时也用这些名字）：

| 键 | 含义 | 默认 |
|---|---|---|
| `run_mode` | `auto` / `wifi` / `local` | `auto` |
| `brain_host` / `brain_port` | USB 回环大脑地址与端口 | `127.0.0.1` / `8765` |
| `lan_brain_host` / `lan_brain_port` / `lan_brain_enabled` | 局域网大脑 | `192.168.1.200` / `8765` / `true` |
| `llm_api_base` / `llm_api_key` / `llm_model` / `remote_llm_enabled` | DeepSeek 直连 | 空 / `deepseek-flash` |
| `local_asr_enabled` / `local_tts_enabled` / `local_model_enabled` | 端侧离线能力 | `true` |
| `wake_word` / `require_wake_word` | 唤醒词与是否必须先喊 | `小方头` / `false` |
| `trigger_wake` / `trigger_proximity` / `trigger_timer` | 主动触发器 | `true` |

### 3.4 四级优先级与验证

`BridgeService.cloudUsable()` 是唯一决策点，链路为：

```
PC(USB 大脑) > LAN(局域网服务器大脑) > WIFI(端侧语音 + DeepSeek) > LOCAL(端侧小模型)
```

| 场景 | 期望日志 / 行为 |
|---|---|
| 数据线连着、PC 大脑在跑 | 走 PC，`hello ...: 200` |
| 断 PC + Wi-Fi + 服务器大脑在 | `hello LAN brain <服务器IP>: 200` |
| 停掉服务器大脑 | `INIT -> WIFI`，`DeepSeek chat ok`，`standalone reply[WIFI]` |
| 关闭 Wi-Fi | `WIFI -> LOCAL`，端侧 ASR/VITS 与轻量对话模型接管 |
| 恢复 Wi-Fi 与服务器 | `probe brain streak=10` 后 `brain online -> LAN` |

不真的拔线也能验证：把设备端 `brain_port` 改成 8766（见 3.2 节）让 USB 大脑探测失败，即可模拟断 PC；测完改回 8765。

---

## 阶段 4：使用与验证

**日常交互**：默认 `require_wake_word=false`，直接说话即可交流；也可先喊「小方头」（支持同音误识别别名）。动作指令示例：「前进三步」「向后退一步」「左转」「停下」；急停词包括「停下 / 停 / 别动 / 急停 / stop」。开放问答如「西瓜的英语怎么说」走云端时由 DeepSeek 回答，离线时由端侧轻量模型兜底。

**屏幕形象**：3D 小男孩蓝色科技感数字人，口型跟语音、常态眨眼与轻微摇晃；右侧状态灯显示链路状态；素材展示默认 4 秒后自动关闭。

**自测与诊断**：

```bash
python deploy/deploy.py selftest            # 单元测试 + 大脑 /health + 中枢 /ping
python deploy/inject_voice.py "小方头"       # 向大脑注入一段语音样本，验证声学链路
python deploy/bench_dialog_latency.py --host <大脑地址> --rounds 4   # 端到端延迟基准
python scripts/verify_assets.py            # 模型 / adb 资产完整性
python scripts/check_secrets.py            # 提交前敏感信息自检

# 无需说话的自测广播（详见 ADB_GUIDE.md 第 7 节）
adb shell am broadcast -a com.xiaofangtou.ai.SELF_TEST_UTTERANCE \
  --es token xft-selftest-2026 --es text "你好，你是谁"
adb shell "logcat -d -v threadtime | grep -E 'XFT\.' | tail -60"
```

正常链路应在日志里看到 `hello LAN brain ...: 200`、`audio pipeline started ... (capture/upload decoupled)`、`standalone reply[WIFI|LOCAL]` 等。优化后的语音结束→出声延迟约 3~4.7 秒（DeepSeek 1.1~1.6s + 服务器 VITS 1.0~1.45s + VAD 静音 0.65s），连续多轮接话不再被吞。

---

## 阶段 5：长期运行

**PC 直连自愈**：

```bash
python deploy/brain_guard.py                # 常驻：等设备上线、重建 reverse/forward、保活大脑
python deploy/brain_guard.py --install-startup   # Windows 登录自启
```

**设备开机/充电保活**（需 root）：`deploy/magisk/xft_ai_keeper/` 模块配合 `BootReceiver` 与 `MY_PACKAGE_REPLACED`，避免开机后服务不起、充电时被系统限制。

**局域网服务器大脑**（Ubuntu 22.04，示例地址 `192.168.1.200`）：

```bash
XFT_SSH_PASS=<口令> XFT_SSH_HOST=<服务器IP> python deploy/ssh_set_static.py --ip <CIDR> --gateway <网关>
XFT_SSH_PASS=<口令> XFT_BRAIN_HOST=<服务器IP> python deploy/ssh_deploy_brain.py
XFT_SSH_PASS=<口令> python deploy/ssh_ctl.py run --host <服务器IP> --cmd "systemctl is-active xft-brain"
```

口令只从 `XFT_SSH_PASS` 读取，不落盘。部署脚本用 paramiko/SFTP 同步 `brain/`、`config.yaml`、模型目录，注册 `xft-brain.service`（`Restart=always`），远端目录由 `XFT_REMOTE_DIR` 指定（默认 `/opt/xft-brain`）。

> 服务器设成静态 IP 后，还应在本机路由器的 DHCP 池里排除或保留该地址，避免 IP 冲突；设备 Wi-Fi 地址若变化，需同步服务器 `config.yaml` 的 `robot.xrobot_hosts`，否则动作链路会断。

---

## 排障 FAQ

| 现象 | 检查顺序 |
|---|---|
| 完全没声音 | 麦克风权限 → `monkey` 拉起 → `XFT.Audio` 日志 → `AudioPlayer` 采样率 → 端侧模型是否完整（[LOCAL_MODEL_SETUP.md](LOCAL_MODEL_SETUP.md)） |
| 断 PC 后不说话 | `run_mode` 是否 `auto`、Wi-Fi 是否可用、`llm_api_key` 是否已下发、看 `XFT.Bridge` 的 `INIT -> WIFI` / `WIFI -> LOCAL` |
| 对话卡顿缓慢 | 服务器本地 TTS 是否启用（在线 EdgeTTS 常被 403 拒绝）；跑 `bench_dialog_latency.py` 量化；见 [ARCHITECTURE.md 第 5 节](ARCHITECTURE.md) |
| 开机后大模型连不上 | `adb reverse --list` 为空 → `brain_guard.py --once`；`systemctl is-active xft-brain` |
| 动作不执行 | `curl 127.0.0.1:8899/ping` 的 `ready`；`robot.mode` 是否 `mock`；`robot.xrobot_hosts` 是否指向设备当前 IP |
| 识别不准 | 环境底噪与 `audio.vad_energy_threshold`（默认 2000）；`silence_ms` 650；唤醒词别名表 |
| 配置改完又变回去 | 写 XML 前 `am force-stop com.xiaofangtou.ai` |
| 模型加载失败 | 文件名是否与 `MODEL_FILES` 完全一致、`xiaoya.onnx` ≥60MB、sherpa-onnx 必须 1.12.14 |
| 提交被 CI 拦下 | `python scripts/check_secrets.py` 会指出具体文件与规则 |

---

## 附录 A：命令速查

```bash
# 环境与测试
python deploy/deploy.py check | preflight | selftest
python -m pytest -q
python scripts/check_secrets.py
python scripts/verify_assets.py

# 连接
adb devices
python deploy/deploy.py reverse
adb forward tcp:8899 tcp:8899
python deploy/deploy.py network-adb --ip <设备IP>

# 安装
python deploy/deploy.py install-hub | install-bridge
MSYS_NO_PATHCONV=1 adb push <apk> /data/local/tmp/xft.apk
adb shell pm install -r /data/local/tmp/xft.apk

# 配置
cp config.example.yaml config.yaml && python run_brain.py
python deploy/setup_standalone.py --mode auto --lan-host <服务器IP>
adb shell am start -n com.xiaofangtou.ai/.ConfigActivity

# 运行与守护
python deploy/brain_guard.py --once
python deploy/brain_guard.py
python deploy/inject_voice.py "小方头"
python deploy/bench_dialog_latency.py --host <大脑地址> --rounds 4
```

## 附录 B：关键文件位置

| 位置 | 内容 |
|---|---|
| `config.yaml`（本地，不入库） | 大脑生效配置 |
| `config.example.yaml` | 脱敏示例配置，默认全 mock |
| `/data/data/com.xiaofangtou.ai/shared_prefs/xft_bridge.xml`（设备） | 设备端运行配置 |
| `deploy/memory/xft_memory.db` | 长期记忆 SQLite（运行期生成，不入库） |
| `deploy/assets/XiaoFangTouAIBridge.apk` | 编译产物（约 184MB，超过 100MB 限制，不入库） |
| `deploy/assets/models/standalone/`、`deploy/assets/models/*.jar` | 端侧模型与编译依赖（**随仓库分发**） |
| `models/paraformer-zh-small/`、`models/tts-xiaoya/` | PC / 服务器模型（**随仓库分发**） |
| `third_party/platform-tools/`、`third_party/ASSETS.sha256` | 官方 adb / fastboot 与资产校验清单（**随仓库分发**） |
| `deploy/brain_guard.log`、`deploy/device_report.json` | 运行日志与设备报告（不入库） |

完整环境变量见 [.env.example](../.env.example)，安全清单见 [SECURITY.md](../SECURITY.md)。
