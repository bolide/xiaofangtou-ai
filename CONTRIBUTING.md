# 参与开发

## 本地环境

```bash
python -m venv .venv
pip install -r requirements.txt
python -m pytest -q
```

默认配置 `config.example.yaml` 全部使用 mock provider，不需要任何密钥或模型即可运行测试。需要真实能力时，复制为 `config.yaml`（已被忽略）或用 `XFT_*` 环境变量注入。

## 提交前

1. `python -m pytest -q` — 全量回归测试。
2. `python scripts/check_secrets.py` — 敏感信息自检；CI 会重复这一步。
3. 不要把 `config.yaml`、`.env`、签名密钥、`*.db`、日志或**白名单外**的模型权重/APK 加入提交；白名单资产见 `third_party/NOTICE.md`，改动后同步 `third_party/ASSETS.sha256`。

## 约定

- 凭据与环境相关值（IP、主机名、路径、端口）通过环境变量或 CLI 参数传入，不写死在源码里。
- 新增 provider 时提供 `mock` 实现，保证无网络/无密钥环境下测试仍可跑通。
- 设备端 Java 改动需同步 `android/build_apk.py` 的版本号，并在 `CHANGELOG.md` 记录。
- 文档中的具体地址使用示例段（`192.168.1.200` 等），设备标识使用 `<DEVICE_SERIAL>` 等占位符。
