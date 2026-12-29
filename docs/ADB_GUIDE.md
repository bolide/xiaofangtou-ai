# ADB 完全指南（连接小方头）

本指南覆盖从「一根数据线」到「端口映射、网络 ADB、安装、日志、自测」的全部 ADB 操作。主线教程见 [GETTING_STARTED.md](GETTING_STARTED.md)。

> 约定：`<SERIAL>` 是 `adb devices` 第一列的设备序列号；`<设备IP>` 是小方头在局域网的地址；`<apk>` 是本地 APK 路径。所有 `<...>` 都要替换成自己的值。

## 1. 安装 adb（仓库已内置）

**Windows 用户无需下载**：仓库的 `third_party/platform-tools/` 已附带官方 **Android SDK Platform-Tools 35.0.2**（adb 1.0.41、fastboot、USB 驱动 DLL，约 14.5MB，Apache-2.0；许可全文见同目录 `NOTICE.txt`）。`deploy/check_env.py` 会自动找到它，`deploy/deploy.py` 的所有子命令共用同一个 `find_adb()`。

需要用 `adb` 裸命令时，把该目录加到 `PATH` 即可：

```bash
export PATH="$PWD/third_party/platform-tools:$PATH"     # Git Bash / Linux / macOS
set PATH=%CD%\third_party\platform-tools;%PATH%        # Windows CMD
```

> 内置的是 **Windows 版**。Linux/macOS 用户请自行安装官方 platform-tools（`https://developer.android.com/tools/releases/platform-tools`）或设置 `ADB_PATH` 指向自己的 adb。第三方闭源 GUI 工具（如「安卓手表 ADB 实用工具箱」）不随仓库分发，也不需要。

`deploy/check_env.py` 按以下顺序查找 adb：

1. 环境变量 `ADB_PATH`（指向 adb 可执行文件）
2. `PATH` 中的 `adb`
3. `third_party/platform-tools/adb.exe`（仓库内置）
4. `XFT_DEV_DIR/android-sdk/platform-tools/adb.exe`
5. `XFT_DEV_DIR/platform-tools/adb.exe`
6. `deploy/assets/adb.exe`

也可以完全不配置 PATH，直接指定：

```bash
export ADB_PATH=/path/to/platform-tools/adb          # Linux/macOS
set ADB_PATH=C:\path\to\platform-tools\adb.exe      # Windows CMD
```

验证：

```bash
adb version
python scripts/verify_assets.py        # 校验 adb 与全部模型资产
python deploy/deploy.py check          # 输出「ADB 工具」一项应为 PASS
```

`check` 还会检查 Python 依赖、JDK17、Android SDK、AOSP 签名密钥、大脑端口 8765 与中枢端口 8899，是开始前的统一自检入口。

## 2. 让设备进入「USB 调试」

1. 用数据线连接小方头与 PC（**必须是数据线，不能只充电**）。
2. 在小方头屏幕进入 `设置 → 关于设备`，连续点击「版本号」7 次打开开发者选项。
3. `开发者选项 → USB 调试` 打开；首次连接会在屏幕上弹出「允许 USB 调试」，勾选允许并确认。
4. 部分出厂 ROM 已默认开启 USB 调试，可直接执行下一步确认。

```bash
adb devices
# List of devices attached
# <SERIAL>    device
```

状态必须是 `device`。出现 `unauthorized` 表示没在设备屏幕上点允许；`offline` 表示 adb 版本/连接异常，可 `adb kill-server && adb start-server` 后重试。

多设备（USB + 网络 ADB 同时在线）时所有命令都要带 `-s`：

```bash
adb -s <SERIAL> shell getprop ro.product.model
python deploy/deploy.py --serial <SERIAL> preflight
```

`preflight` 是只读侦察：读取型号、芯片、Android 版本、指纹、电量与 root 状态，并把结果写到 `deploy/device_report.json`（该文件已被 `.gitignore` 排除，含设备序列号，**不要提交**）。

## 3. 两个端口映射（最关键）

小方头与 PC 大脑之间靠 adb 的两条反向/正向通道通信，方向相反，别搞混：

```
┌── 小方头设备 ──────────────┐        ┌── PC ───────────────────┐
│  访问 127.0.0.1:8765      │ ─────▶ │  大脑 FastAPI :8765      │   adb reverse
│  XRobotHub :8899          │ ◀───── │  访问 127.0.0.1:8899    │   adb forward
└───────────────────────────┘        └──────────────────────────┘
```

```bash
# 设备 → PC 大脑（设备端固定把大脑地址写死为 127.0.0.1:8765）
adb reverse tcp:8765 tcp:8765
# 或：python deploy/deploy.py reverse

# PC 大脑 → 设备动作中枢
adb forward tcp:8899 tcp:8899
# install-hub 子命令会自动做这一步

adb reverse --list        # 查看/确认
adb forward --list
adb reverse --remove-all  # 需要清理时
adb forward --remove-all
```

**重要**：这两条映射在设备重启、数据线重插、adb server 重启后会消失，导致「开机后大模型连不上、不能对话」。`deploy/brain_guard.py` 就是为此存在的：

```bash
python deploy/brain_guard.py --once          # 只做一次通道建立 + 拉起大脑
python deploy/brain_guard.py                # 常驻守护，自动重建映射并保活大脑
python deploy/brain_guard.py --install-startup   # 注册 Windows 登录自启
```

开机自愈的完整逻辑见 [GETTING_STARTED.md 第 7 节](GETTING_STARTED.md)。

## 4. 网络 ADB（拔掉数据线后继续调试）

设备与 PC 在同一 Wi-Fi 下：

```bash
# 先保持 USB 连接
python deploy/deploy.py network-adb --ip <设备IP>
# 等价于：adb tcpip 5555 && adb connect <设备IP>:5555

adb devices                       # 应能看到 <设备IP>:5555
adb -s <设备IP>:5555 shell ip addr    # 查看设备实际 IP
adb disconnect <设备IP>:5555      # 断开网络 ADB
adb usb                           # 切回 USB 模式
```

`deploy/deploy.py` 的 `network-adb` 支持 `--ip` 参数直接 connect；不传则只开启 tcpip，之后手动 `adb connect <设备IP>:5555`。

注意：网络 ADB 只解决**调试通道**，不解决大脑服务的位置。拔线后大脑仍要能被设备访问，靠的是 [四级优先级](ARCHITECTURE.md) 中的 LAN / WIFI / LOCAL 模式，不是 `adb reverse`。

## 5. 安装 APK 与传输文件

```bash
# 常规安装（可能被设备端弹窗阻塞，见下方「坑」）
adb install -r <apk>
# 项目封装：会额外授予摄像头/麦克风权限并拉起应用
python deploy/deploy.py install-bridge
python deploy/deploy.py install-bridge --brain-host <PC地址>:8765
```

**实战推荐（大 APK / Windows Git Bash 必看）**：`adb install -r` 在部分环境会长时间卡住无输出，改用 push + 设备本地安装：

```bash
MSYS_NO_PATHCONV=1 adb push <apk> /data/local/tmp/xft.apk
adb shell pm install -r /data/local/tmp/xft.apk
adb shell dumpsys package com.xiaofangtou.ai | grep versionName
```

`MSYS_NO_PATHCONV=1` 用于阻止 Git Bash 把 Windows 路径 `E:/...` 转换成 MSYS 路径；漏掉它会报「找不到文件」。

其它常用命令：

```bash
adb shell pm list packages | grep xiaofangtou              # 确认包名
adb shell pm grant com.xiaofangtou.ai android.permission.CAMERA
adb shell pm grant com.xiaofangtou.ai android.permission.RECORD_AUDIO
adb shell am force-stop com.xiaofangtou.ai                 # 停服务（写配置前建议先停）
adb shell monkey -p com.xiaofangtou.ai 1                   # 拉起应用
adb shell am start -n com.xiaofangtou.ai/.ConfigActivity   # 打开配置页
adb pull /data/local/tmp/xft.wav ./                        # 取回设备上的文件
adb shell ls -la /data/data/com.xiaofangtou.ai/shared_prefs/
```

## 6. 看日志

```bash
adb logcat -d -v threadtime | grep -E "XFT\."        # Linux/macOS
adb shell "logcat -d -v threadtime -t 3000 | grep -E 'XFT\.' | tail -60"   # Windows
```

常用排查关键词：

| 关键词 | 含义 |
|---|---|
| `XFT.Config` | 配置加载结果（runMode / lan / keyLen） |
| `XFT.Bridge` | 大脑切换、hello、failover、独立模式回复 |
| `XFT.Audio` | 采集上传、播放、口型 |
| `XFT.StandaloneVoice` | 端侧 ASR/TTS 模型加载与合成 |
| `XFT.DeepSeek` | Wi-Fi 直连云端对话 |
| `XFT.SelfTest` | 自测广播执行结果 |

正常链路应能看到 `hello LAN brain ...: 200`、`audio pipeline started ... (capture/upload decoupled)`、`standalone reply[WIFI|LOCAL]` 之类的日志。

## 7. 自测广播（无需说话即可验证链路）

`SelfTestReceiver` 需要应用私有目录中的令牌；`deploy/setup_standalone.py` 会自动写入。令牌仅用于本地自测，生产环境可删除设备上的 `.selftest_token` 文件。

```bash
# 直接把一段文本送入对话链路（验证本地意图 / DeepSeek / TTS）
adb shell am broadcast -a com.xiaofangtou.ai.SELF_TEST_UTTERANCE \
  --es token xft-selftest-2026 --es text "你好，你是谁"

# 用端侧 TTS 朗读指定文本（验证喇叭与 ASR 声学闭环）
adb shell am broadcast -a com.xiaofangtou.ai.SELF_TEST_SPEAK \
  --es token xft-selftest-2026 --es text "你好呀，我是小方头"

# 导出端侧合成的 WAV 到设备（约 19 秒后可 adb pull）
adb shell am broadcast -a com.xiaofangtou.ai.SELF_TEST_DUMP_WAV \
  --es token xft-selftest-2026 --es text "测试音色"
```

## 8. 故障排查速查

| 现象 | 处理 |
|---|---|
| `adb devices` 无设备 | 换数据线、确认 USB 调试、看设备屏幕授权弹窗、`adb kill-server && adb start-server` |
| `unauthorized` / `offline` | 屏幕点允许；重插线；更新 platform-tools |
| 多台设备命令报错 | 全部加 `-s <SERIAL>`，或 `deploy/deploy.py --serial <SERIAL>` |
| `adb install -r` 卡住 | 改用 `MSYS_NO_PATHCONV=1 adb push` + `adb shell pm install -r` |
| Git Bash 报路径不存在 | 加 `MSYS_NO_PATHCONV=1`，或用 `/e/...` 形式路径 |
| 应用装完不说话 | `pm grant` 麦克风权限；`adb shell monkey -p ... 1` 拉起；看 `XFT.Audio` 日志 |
| 开机后连不上大脑 | `adb reverse --list` 为空 → `python deploy/brain_guard.py --once` |
| `:8765` / `:8899` 被占用 | `python deploy/deploy.py check` 会提示，先停掉旧进程 |
| 配置文件写入后被覆盖 | 写配置前 `am force-stop com.xiaofangtou.ai`，避免运行中的 `Config.save()` 覆写 |

完整的命令速查也见 [GETTING_STARTED.md 附录](GETTING_STARTED.md)。
