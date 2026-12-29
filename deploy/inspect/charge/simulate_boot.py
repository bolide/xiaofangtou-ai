"""复现 BridgeService 开机触发 keeper.sh boot 的提权环境，诊断 unplug 是否生效。"""
import base64
import subprocess

ADB = r"E:/CODE/xiaofangtou/小方头root及更多玩法教程--慎重刷机/1.安装软件/搞机工具箱9.91/搞机工具箱9.91/adb.exe"


def sh(cmd: str) -> str:
    p = subprocess.run([ADB, "shell", cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return (p.stdout + p.stderr).strip()


print("reset:", sh("/data/local/xbin/su -c 'dumpsys battery reset'"))
print("battery before:", sh('dumpsys battery | grep -E "UPDATES|powered:"'))
script = "sh /data/local/xbin/xft_keeper/keeper.sh boot </dev/null\nexit\n"
b64 = base64.b64encode(script.encode()).decode()
print("write script:", sh("echo " + b64 + " | base64 -d > /data/local/tmp/.xft_test.sh"))
print("mtk-su boot:", sh("/data/local/xbin/mtk-su -c /system/bin/sh < /data/local/tmp/.xft_test.sh")[:400])
print("battery after:", sh('dumpsys battery | grep -E "UPDATES|powered:"'))
print("log:", sh("/data/local/xbin/su -c 'tail -5 /data/local/xbin/xft_keeper/state/keeper.log'"))
