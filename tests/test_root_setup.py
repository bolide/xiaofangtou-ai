"""root 与防待机保活模块的离线验证（不接触设备）。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))
from root_setup import BOOT_IMG, MAGISK_APK, MODULE, UNLOCK_ZIP, verify_boot_image  # noqa: E402


def test_root_boot_image_verified():
    # 第三方 Root 固件/工具不随仓库分发；干净克隆环境没有 XFT_ROOT_DOC_DIR 时跳过，
    # 自备资料后仍会执行完整的 boot 镜像头/Magisk 校验。
    if not (BOOT_IMG.exists() and MAGISK_APK.exists() and UNLOCK_ZIP.exists()):
        pytest.skip("需自备第三方 Root 资料（设 XFT_ROOT_DOC_DIR），干净克隆环境跳过")
    meta = verify_boot_image(BOOT_IMG)
    assert meta["size"] > 8_000_000
    assert meta["page_size"] == 2048
    assert meta["magisk_patched"] is True
    assert len(meta["sha256"]) == 64
    assert MAGISK_APK.exists() and UNLOCK_ZIP.exists()


def test_magisk_module_files_complete():
    for name in ("module.prop", "service.sh", "keeper.sh", "uninstall.sh"):
        assert (MODULE / name).exists(), name
    prop = (MODULE / "module.prop").read_text(encoding="utf-8")
    assert "id=xft_ai_keeper" in prop


@pytest.mark.parametrize("name", ["service.sh", "keeper.sh", "uninstall.sh"])
def test_shell_syntax(name):
    p = subprocess.run(["sh", "-n", str(MODULE / name)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


def test_keeper_covers_standby_and_controller():
    code = (MODULE / "keeper.sh").read_text(encoding="utf-8")
    for token in ("screen_off_timeout 0", "dumpsys deviceidle disable",
                  "whitelist +com.visbot.robotctl", "whitelist +com.xiaofangtou.ai",
                  "visbot1.dex", "dumpsys battery unplug", "pidof com.visbot.robotctl",
                  "绝不 force-stop"):
        assert token in code, token
