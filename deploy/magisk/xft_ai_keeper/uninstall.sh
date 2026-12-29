#!/system/bin/sh
# 卸载时恢复原厂 1 分钟熄屏与白名单，不影响已安装的 APK
settings put system screen_off_timeout 60000 >/dev/null 2>&1
dumpsys deviceidle whitelist -com.visbot.robotctl >/dev/null 2>&1
dumpsys deviceidle whitelist -com.xiaofangtou.ai >/dev/null 2>&1
# 恢复原厂充电模式：重启 BatteryService 的上报，充电时重新进入 ChargingState
dumpsys battery reset >/dev/null 2>&1
rm -f /data/local/xbin/xft_keeper/state/opts.conf
