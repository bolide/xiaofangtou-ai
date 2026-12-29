"""配置加载：YAML + 环境变量覆盖。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.example.yaml"


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        path = DEFAULT_CONFIG
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@dataclass
class Settings:
    raw: dict[str, Any] = field(default_factory=dict)
    config_path: Path = DEFAULT_CONFIG

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Settings":
        p = Path(path) if path else Path(os.environ.get("XFT_CONFIG", ROOT / "config.yaml"))
        raw = _load_yaml(p)
        # 允许用环境变量快速切换驱动/端口，便于 USB 与 Wi-Fi 两种部署方式
        robot = raw.setdefault("robot", {})
        for key, env in (("mode", "XFT_ROBOT_MODE"), ("xrobot_host", "XFT_ROBOT_HOST"),
                         ("xrobot_port", "XFT_ROBOT_PORT")):
            val = os.environ.get(env)
            if val:
                robot[key] = int(val) if key == "xrobot_port" else val
        server = raw.setdefault("server", {})
        if os.environ.get("XFT_PORT"):
            server["port"] = int(os.environ["XFT_PORT"])
        return cls(raw=raw, config_path=p)

    def section(self, name: str) -> dict[str, Any]:
        return dict(self.raw.get(name) or {})

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def provider(self, name: str) -> dict[str, Any]:
        """读取 provider 配置，并允许用环境变量覆盖 api_key/api_base/model。"""
        cfg = dict((self.raw.get("providers") or {}).get(name) or {})
        prefix = "XFT_" + name.upper() + "_"
        for key in ("type", "api_base", "api_key", "model", "voice", "temperature"):
            env = os.environ.get(prefix + key)
            if env:
                cfg[key] = env
        return cfg


settings = Settings.load()
