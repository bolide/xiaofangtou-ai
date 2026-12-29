"""重启验证：充电限制关闭是否在开机后自动、永久生效（不手动执行任何 root 命令）。"""
import json
import subprocess
import time
import urllib.request

ADB = r"E:/CODE/xiaofangtou/小方头root及更多玩法教程--慎重刷机/1.安装软件/搞机工具箱9.91/搞机工具箱9.91/adb.exe"


def sh(cmd: str, timeout: int = 15) -> str:
    try:
        p = subprocess.run([ADB, "shell", cmd], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return (p.stdout + p.stderr).strip()
    except Exception as e:
        return "ERR:" + str(e)


def get(url: str) -> dict:
    return json.load(urllib.request.urlopen(url, timeout=3))


print("1) reset battery to real charging state")
print("  ", sh("/data/local/xbin/su -c 'dumpsys battery reset'"))
print("  ", sh('dumpsys battery | grep -E "UPDATES|powered:"'))

print("2) reboot")
subprocess.run([ADB, "reboot"], capture_output=True, text=True)
t0 = time.time()
while time.time() - t0 < 180:
    if sh("getprop sys.boot_completed") == "1":
        print("   boot_completed after %.0fs" % (time.time() - t0))
        break
    time.sleep(2)

print("3) wait 60s for boot receivers / hub startup")
time.sleep(60)

print("=== battery ===")
print(sh('dumpsys battery | grep -E "UPDATES|powered:|level:"'))
print("=== resumed activity ===")
print(sh("dumpsys activity activities | grep mResumedActivity"))
print("=== disabled components ===")
print(sh("dumpsys package com.ubtech.visbot | grep -A2 disabledComponents"))
print("=== keeper opts/log ===")
print(sh("/data/local/xbin/su -c 'cat /data/local/xbin/xft_keeper/state/opts.conf; tail -6 /data/local/xbin/xft_keeper/state/keeper.log'"))
print("=== state manager (last) ===")
print(sh("logcat -d -t 4000 | grep -E 'Irt:StateManger|BatteryStatusReceiver|not_usable' | tail -8"))
print("=== physical charging ===")
print(sh("cat /sys/class/power_supply/battery/status"))
print("=== restore usb channels ===")
subprocess.run([ADB, "reverse", "tcp:8765", "tcp:8765"], capture_output=True)
subprocess.run([ADB, "forward", "tcp:8899", "tcp:8899"], capture_output=True)
print("=== hub ping (auto-start check) ===")
print(" ", sh("curl -s http://127.0.0.1:8899/ping") or "(curl unavailable on device)")
try:
    print("  PC->hub:", urllib.request.urlopen("http://127.0.0.1:8899/ping", timeout=4).read()[:200])
except Exception as e:
    print("  PC->hub ERR", e)
print("=== brain / audio / interaction ===")
try:
    print("  health:", json.dumps(get("http://127.0.0.1:8765/health"), ensure_ascii=False)[:220])
    a = get("http://127.0.0.1:8765/api/audio_stats")
    print("  mic_streaming:", a.get("mic_streaming"), "seconds_since_last_chunk:", a.get("seconds_since_last_chunk"))
    hub_before = get("http://192.168.1.204:8899/status").get("executed")
    req = urllib.request.Request("http://127.0.0.1:8765/api/action",
                                 data=json.dumps({"action": "ask", "text": "点点头"}).encode(),
                                 headers={"Content-Type": "application/json"})
    reply = json.load(urllib.request.urlopen(req, timeout=20))
    print("  ask:", json.dumps(reply, ensure_ascii=False)[:250])
    time.sleep(4)
    hub_after = get("http://192.168.1.204:8899/status").get("executed")
    print("  hub executed:", hub_before, "->", hub_after)
except Exception as e:
    print("  brain ERR", e)
