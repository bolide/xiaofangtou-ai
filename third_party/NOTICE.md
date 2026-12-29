# 第三方资产与许可声明

本目录与 `models/`、`deploy/assets/models/` 一起，随本仓库分发**运行本项目所必需的二进制资产**。目的是让别人 clone 仓库后，不必再到各个站点分别下载模型权重、运行库和 ADB 工具，照着 `docs/GETTING_STARTED.md` 就能完成小方头的连接、配置、安装与使用。

> 这些文件**不是**本项目作者的原创作品，权利归各自原作者/上游项目所有。请在使用、再分发前自行确认对应许可是否适用于你的场景；如有疑问，删除相应目录并按 `docs/LOCAL_MODEL_SETUP.md` 自行从官方渠道获取。

## 1. 随仓库分发的资产清单

| 目录 | 内容 | 上游 / 许可 |
|---|---|---|
| `third_party/platform-tools/` | Android SDK Platform-Tools 35.0.2（adb 1.0.41、fastboot、Windows USB 驱动 DLL 等 14 个文件，约 14.5MB） | Google / Android SDK，Apache-2.0。官方许可全文见同目录 `NOTICE.txt`，版本见 `source.properties` |
| `models/paraformer-zh-small/` | 中文非流式 ASR `sherpa-onnx-paraformer-zh-small-2024-03-09` 的 `model.int8.onnx`、`tokens.txt` 及两个测试音频 | k2-fsa / sherpa-onnx Releases `asr-models`；框架 Apache-2.0，模型遵循该 release 标注的许可 |
| `models/tts-xiaoya/` | 中文 TTS `vits-piper-zh_CN-xiao_ya-medium` 的 onnx、lexicon、tokens、3 个 rule fst（已按项目约定重命名） | k2-fsa / sherpa-onnx Releases `tts-models`；框架 Apache-2.0，模型遵循该 release 标注的许可 |
| `deploy/assets/models/standalone/` | 同上两套模型的端侧副本（8 个模型文件）+ `sherpa.jar`、`kotlin-stdlib.jar` | 来自 `sherpa-onnx-1.12.14.aar` 的 `classes.jar`，Apache-2.0 |
| `.../standalone/aar_1214/jni/armeabi-v7a/` | 5 个 ARMv7 native 库（onnxruntime / sherpa-onnx jni、c-api、cxx-api） | 来自 `sherpa-onnx-v1.12.14-android.tar.bz2`，Apache-2.0 |
| `deploy/assets/models/*.jar`、`jni/armeabi-v7a/*.so` | 编译期依赖与视觉 native 库 | MediaPipe Tasks Vision 0.10.14 / TensorFlow Lite 2.14.0 等 AAR 解包，Apache-2.0 |
| `deploy/assets/XRobotHub-v1.0.9.apk` | 设备动作中枢（约 100KB） | 优必选小方头设备配套组件，仅供与自有设备配套使用，权利归原权利人 |

`third_party/ASSETS.sha256` 是上述必需文件的校验清单，可用 `python scripts/verify_assets.py` 校验完整性；重新获取资产后用 `--write-manifest` 更新。

## 2. 明确**不**随仓库分发的内容

| 未包含 | 原因 |
|---|---|
| 编译好的桥接 APK（约 184MB） | 超过 GitHub 单文件 100MB 硬限制。请用仓库源码 `android/build_apk.py` 自行构建，或从 GitHub Release Assets 获取；若坚持随 git 分发需启用 Git LFS |
| AOSP `platform.pk8` / `platform.x509.pem` 签名密钥 | 属于密钥，也是别人环境特有的配置；教程给出获取方式 |
| Root 固件 / boot 镜像 / 解 BL 工具 / 驱动包 | 第三方刷机资料，许可与设备风险高；仅通过 `XFT_ROOT_DOC_DIR` 指向本地目录 |
| 第三方商业 APK（豆包、抖音、小爱同学、讯飞输入法、网易云音乐等） | 闭源商业应用，不得公开再分发 |
| 「安卓手表 ADB 实用工具箱」等第三方 GUI 工具 | 闭源第三方程序，官方 Platform-Tools 已足够完成本项目的全部 ADB 操作 |
| `deploy/backup/`、`media/` 素材缓存、音色样本、设备现场报告、记忆库 | 运行期产物与个人/隐私数据 |

## 3. 平台与版本约束

- 内置的 Platform-Tools 是 **Windows 版**。`deploy/check_env.py` 会优先使用 `ADB_PATH`、`PATH` 中的 `adb`，再回落到本目录；Linux/macOS 用户请自行安装官方 platform-tools 或设置 `ADB_PATH`。
- sherpa-onnx 固定 **1.12.14**：更高版本在 MT8167S（ARMv7）上出现过 `SIGBUS`。
- onnx 权重较大（最大 81.8MB），按 `.gitattributes` 声明为 `binary`，禁止 git 做换行转换；`.gitignore` 用白名单例外精确放行这些目录。
- 若某天改用 Git LFS，务必先 `git lfs install`，否则 clone 到的会是 100 多字节的指针文件，模型加载会失败——`scripts/verify_assets.py` 会检出这种情况。

## 4. 许可文本

本仓库自身代码采用 [MIT](../LICENSE)；Apache-2.0 许可全文见 `third_party/platform-tools/NOTICE.txt`。各模型的具体许可以其官方 release 页面标注为准：

- https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models
- https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models
- https://github.com/k2-fsa/sherpa-onnx/releases/tag/v1.12.14
- https://developer.android.com/tools/releases/platform-tools
