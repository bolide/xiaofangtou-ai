#!/system/bin/sh
# 小方头 AI 常驻守护：防休眠 / 防 Doze / 防屏保 / 自愈拉起
# 仅依赖 Android 8.1 /system/bin/sh + toybox，需在 root 下执行
BASE=/data/local/xbin/xft_keeper
STATE=/data/local/xbin/xft_keeper/state
LOG=$STATE/keeper.log
OPT=$STATE/opts.conf

KEEP_SCREEN=1
# 默认开启：永久关闭原厂「充电时不可操作」限制（ChargingState + BatteryActivity 拦截）
FAKE_UNPLUGGED=1
WATCHDOG_INTERVAL=20

[ -f "$OPT" ] && . "$OPT"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"
    sz=$(wc -c < "$LOG" 2>/dev/null || echo 0)
    if [ "$sz" -gt 200000 ]; then
        tail -n 120 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
    fi
}

# 系统控制器直连前提：平台签名中枢 + UBTECH SDK dex 可读
apply_standby() {
    # 1) 屏幕常亮：本地教程证实原厂会在重启后把 60000 覆盖回去，故每次巡检重设
    if [ "$KEEP_SCREEN" = "1" ]; then
        settings put system screen_off_timeout 0 >/dev/null 2>&1
    fi
    # 2) 禁用 Doze 与 App Standby
    dumpsys deviceidle disable >/dev/null 2>&1
    dumpsys deviceidle whitelist +com.visbot.robotctl >/dev/null 2>&1
    dumpsys deviceidle whitelist +com.xiaofangtou.ai >/dev/null 2>&1
    settings put global always_finish_activities 0 >/dev/null 2>&1
    am set-standby-bucket com.visbot.robotctl active >/dev/null 2>&1
    am set-standby-bucket com.xiaofangtou.ai active >/dev/null 2>&1
    appops set com.visbot.robotctl android:background_activity_start allow >/dev/null 2>&1
    appops set com.xiaofangtou.ai android:background_activity_start allow >/dev/null 2>&1
    # 3) 伪装「未充电」：BatteryService 置为 UPDATES STOPPED 并广播 chargePlug=0，
    #    原厂 BatteryStatusReceiver 因此不进入 ChargingState，充电界面/按键拦截/提示音全部消失。
    #    条件式执行：仅在框架仍上报「已插电」时下发，避免巡检重复广播扰动状态机。
    if [ "$FAKE_UNPLUGGED" = "1" ]; then
        if dumpsys battery | grep -qE "(AC|USB|Wireless) powered: true"; then
            dumpsys battery unplug >/dev/null 2>&1
            log "fake unplugged applied (charging lock disabled)"
        fi
    fi
    # 4) 确保 SDK dex 与录音/摄像头权限
    [ -f /data/local/tmp/visbot1.dex ] && chmod 666 /data/local/tmp/visbot1.dex >/dev/null 2>&1
    pm grant com.xiaofangtou.ai android.permission.CAMERA >/dev/null 2>&1
    pm grant com.xiaofangtou.ai android.permission.RECORD_AUDIO >/dev/null 2>&1
}

start_ai() {
    # 注意：绝不 force-stop 中枢，否则 UBTECH 竞争会话重建会静默丢弃转向指令
    am start -n com.visbot.robotctl/com.xrobot.hub.MainActivity >/dev/null 2>&1
    am start -n com.xiaofangtou.ai/.MainActivity >/dev/null 2>&1
    am startservice -n com.xiaofangtou.ai/.BridgeService >/dev/null 2>&1
}

# 注意：本机使用 CVE-2020-0069 (mtk-su) 免解锁 root，其核心依赖 CMDQ 硬件锁。
# 绝不可让 mtk-su 派生常驻后台进程，否则后续提权调用会卡死在 cmdq_core_acquire_task。
# 因此这里只做一次性 apply + start，由 BridgeService 开机自启时触发一次，无常驻 watchdog。
boot() {
    apply_standby
    start_ai
    log "boot applied (screen=$KEEP_SCREEN unplug=$FAKE_UNPLUGGED)"
}

case "$1" in
    apply)  apply_standby; log "applied standby protection" ;;
    start)  start_ai; log "AI services started" ;;
    boot)   boot ;;
    status)
        echo "=== 防待机状态 ==="
        settings get system screen_off_timeout
        dumpsys deviceidle | grep -E "mState|whitelist" | head -6
        echo "=== 进程 ==="
        pidof com.visbot.robotctl || echo "XRobotHub: DOWN"
        pidof com.xiaofangtou.ai || echo "Bridge: DOWN"
        echo "=== 系统控制器 ==="
        ls -l /data/local/tmp/visbot1.dex 2>/dev/null || echo "visbot1.dex: MISSING"
        echo "=== 充电限制 ==="
        echo "FAKE_UNPLUGGED=$FAKE_UNPLUGGED"
        dumpsys battery | grep -E "UPDATES STOPPED|powered:|status:" | head -6
        echo "=== 最近日志 ==="
        tail -n 20 "$LOG" 2>/dev/null
        ;;
    *)
        echo "usage: keeper.sh {apply|start|boot|status}"
        exit 1
        ;;
esac
