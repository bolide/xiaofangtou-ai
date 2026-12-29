# 安全与敏感信息处理

本项目从一台真实设备与一台局域网服务器的开发现场整理而来。发布快照已做如下清理，**克隆后仍需按本地环境重新配置**。

## 已剔除的内容

| 类别 | 具体项 | 处理方式 |
|---|---|---|
| 凭据 | DeepSeek / OpenAI 兼容 API Key | 全部改为空值或 `<YOUR_DEEPSEEK_API_KEY>` 占位，改用 `XFT_*_API_KEY` 环境变量 |
| 凭据 | SSH 口令、`platform.p12/.pk8/.pem` 签名密钥 | 口令只从 `XFT_SSH_PASS` 读取，不落盘；密钥文件不入库 |
| 凭据 | 签名默认口令 | 改为 `XFT_KEYSTORE_PASS` 环境变量（默认沿用 AOSP 公开 test-key 约定值） |
| 环境指纹 | 设备序列号、服务器 MAC、设备 Wi-Fi / 服务器 / 旧 DHCP 地址 | 分别替换为 `<DEVICE_SERIAL>`、`<SERVER_MAC>` 与 `192.168.1.200` 等示例地址 |
| 环境指纹 | 本机 Windows 用户目录 | 改为 `Path.home()` 与 `XFT_DEV_DIR` |
| 隐私数据 | SQLite 长期记忆库、运行日志、设备现场报告、音色样本 WAV | 不入库，`.gitignore` 排除 |
| 大文件 / 第三方资产 | 仅白名单内的模型权重、运行库与官方 adb 工具随仓库分发；其余 APK/AAR/ONNX/SO/固件/素材缓存/历史备份 | 白名单精确放行（见 `.gitignore` 与 [third_party/NOTICE.md](third_party/NOTICE.md)），其余不入库 |
| 配置 | `config.yaml`（生效配置）、`.env` | 只发布 `config.example.yaml` 与 `.env.example` |

## 地址替换对照

开发报告与源码中的真实内网地址已统一映射为示例段，避免泄露网络拓扑：

| 用途 | 发布快照中的示例值 |
|---|---|
| 局域网大脑服务器 | `192.168.1.200` |
| 设备 Wi-Fi | `192.168.1.201` |
| 旧 DHCP 地址 | `192.168.1.202` |
| 其它历史地址 | `192.168.1.203` ~ `192.168.1.205` |
| 网关 | `192.168.1.1`（通用值，保留） |
| USB 回环 | `127.0.0.1`（协议固定值，保留） |

这些示例值只是占位：部署到自己网络时通过 `--lan-host`、`XFT_BRAIN_HOST`、`XFT_SSH_HOST`、`config.yaml` 的 `robot.xrobot_hosts` 指定真实地址，**不要提交**。

## 自检

```bash
python scripts/check_secrets.py            # 发现疑似密钥/凭据/设备标识即返回 1
python scripts/check_secrets.py --strict   # 连示例地址也视为可疑
python scripts/verify_assets.py            # 校验随仓库分发的模型 / adb 资产完整性
```

CI（`.github/workflows/ci.yml`）会在每次 push / PR 上运行这两个脚本，再执行 `pytest`。

检查规则覆盖：`sk-` 长串 API Key、PEM 私钥、设备序列号、MAC、硬编码用户目录、SSH 口令字面值、签名默认口令、Bearer Token、非白名单私有网段地址，以及白名单外的禁止文件名/二进制后缀。随仓库分发的二进制**不扫描内容**（仅按 `third_party/ASSETS.sha256` 校验），也不含任何凭据。

## 发布前检查清单

- [ ] `config.yaml`、`.env` 未纳入版本控制（`git status --ignored` 可复核）
- [ ] `git ls-files` 中的 `*.onnx / *.so / *.jar / *.exe` 仅来自白名单目录（见 `third_party/NOTICE.md`），不含 `*.p12 / *.db / *.log` 与白名单外的 `*.apk`
- [ ] `python scripts/check_secrets.py` 通过
- [ ] `python scripts/verify_assets.py` 通过（确认模型不是 Git LFS 指针）
- [ ] `python -m pytest -q` 通过
- [ ] `docs/report.html` 中无 `<DEVICE_SERIAL>` / `<SERVER_MAC>` 之外的真实标识
- [ ] 教程（`docs/GETTING_STARTED.md` / `ADB_GUIDE.md` / `LOCAL_MODEL_SETUP.md`）里的 `<设备IP>`、`<服务器IP>`、`<你的 DeepSeek Key>` 仍是占位符，未替换成真实值
- [ ] 如历史上曾误提交密钥，先在服务商处**吊销并轮换**，再清理 git 历史

## 漏洞报告

如发现安全问题，请通过仓库 Issues 或私有渠道联系维护者，不要公开张贴可利用的密钥或设备信息。
