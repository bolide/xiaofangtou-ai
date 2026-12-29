#!/system/bin/sh
# Magisk 开机服务：等待系统就绪后应用防待机、拉起双服务、启动守护循环
BASE=/data/adb/modules/xft_ai_keeper
mkdir -p /data/adb/xft_keeper

i=0
while [ "$(getprop sys.boot_completed)" != "1" ] && [ "$i" -lt 90 ]; do
    sleep 2
    i=$((i + 1))
done
sleep 8

sh "$BASE/keeper.sh" boot

# 巡检循环：本进程由 Magisk 以 root 启动，不经 mtk-su，不占用 CMDQ 硬件锁。
# apply_standby 内的伪装未充电为条件式，仅在框架重新上报「已插电」时下发，无重复广播。
while true; do
    sleep 20
    sh "$BASE/keeper.sh" apply >/dev/null 2>&1
done
