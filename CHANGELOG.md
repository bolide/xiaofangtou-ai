# 更新记录

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号沿用设备端 APK 的 `versionName`。

## [资产] — 内置本地模型与 ADB 安装程序

- 随仓库分发 PC/服务器模型（`models/`）、端侧 APK 模型与编译期 jar/SO（`deploy/assets/models/`）、官方 Android SDK Platform-Tools 35.0.2（`third_party/platform-tools/`）与 `XRobotHub-v1.0.9.apk`，共 55 个文件约 352MB；clone 后无需另行下载。
- `deploy/check_env.py` 的 `find_adb()` 增加内置 `third_party/platform-tools/` 查找位；`.gitignore` 改为白名单精确放行，`.gitattributes` 声明二进制，`scripts/check_secrets.py` 同步放行白名单。
- 新增 `scripts/verify_assets.py` 与 `third_party/ASSETS.sha256`，CI 增加资产完整性检查；新增 `third_party/NOTICE.md` 汇总第三方许可与不包含项。
- 三份教程、README、ARCHITECTURE、SECURITY 全面改写为「资产已内置」，仅保留官方备用下载地址与仍需自备的 SDK/JDK/固件说明。
- 桥接 APK（约 184MB）因 GitHub 单文件 100MB 硬限制仍不入库，改用本地构建或 Release Assets。

## [文档] — 从零上手教程

- 新增 [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)：按「连接 → 安装 → 配置 → 使用 → 长期运行」五阶段，串起完整可复现流程。
- 新增 [docs/ADB_GUIDE.md](docs/ADB_GUIDE.md)：platform-tools / USB 调试、`adb reverse` 与 `adb forward` 原理、网络 ADB、push + pm install、日志关键词、自测广播与排障表。
- 新增 [docs/LOCAL_MODEL_SETUP.md](docs/LOCAL_MODEL_SETUP.md)：澄清端侧没有 7B 大模型；给出 Paraformer / 小雅 VITS / sherpa-onnx 1.12.14 AAR 的官方下载地址、重命名表与验证命令。
- 清理 `deploy/check_env.py` 中残留的本机绝对路径，改为 `XFT_ROOT_DOC_DIR`；`scripts/check_secrets.py` 增加盘符绝对路径与运行期文件检测规则。

## [2.9.23-lanfast] — 断 PC 对话延迟优化

- 新增服务器本地 VITS TTS（`SherpaTTS`），替代不可用的在线 EdgeTTS，消除每句白等与端侧现场合成。
- 大脑侧：忙时音频缓存补喂 VAD、可取消的预热/播报任务复用同一次合成、按 WAV 真实采样率计算回声屏蔽、关闭 uvicorn access log、缩短静音判定与远程预算。
- 设备端：`AudioPipeline` 采集/上传线程解耦，消除 Wi-Fi 累积漂移。
- 新增 `deploy/bench_dialog_latency.py` 端到端延迟基准工具。

## [2.9.22-lanbrain] — 四级优先级与服务器部署

- 优先级定为 `PC(USB) > LAN(局域网服务器) > WIFI(DeepSeek) > LOCAL`，网络广播即时重判。
- PC 大脑部署到静态地址服务器（systemd 常驻），并核验 CPU / 内存资源。
- 端侧离线 TTS 取消限速，使用模型原生语速。

## [2.9.x] — 端侧独立语音与音色

- 断数据线后仍可语音交流：端侧 ASR / VITS TTS / 能量 VAD 与小模型对话。
- 音色多轮调优，最终采用 22050Hz 小雅 VITS 原生直出并实机校准音量。
- 修复静音链路（`int` 强转优先级、`AudioRecord`/`AudioTrack` 占用、WAV 采样率、口型窗口）。

## [2.9.x] — 拟人脸与交互

- 3D 小男孩蓝色科技感数字人、连续插值口型、眨眼与轻微摇晃、状态灯、素材展示 4 秒。
- 唤醒词、动作/避障、步数化导航（一秒一步）、魔方等物体识别改由云端 VLM 兜底。

## [早期] — 系统改造与基础能力

- Root 与系统控制器、关闭待机/充电限制、卸载冗余软件、开机自启。
- FastAPI 大脑、DeepSeek 接入、长期记忆、定时任务、Web 控制台、pytest 回归测试。

---

完整章节与实机取证见 [docs/report.html](docs/report.html)。
