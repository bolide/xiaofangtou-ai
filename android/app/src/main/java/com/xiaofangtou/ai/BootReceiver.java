package com.xiaofangtou.ai;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/** 开机自启：拉起桥接服务 + 把「小方头」主界面带到前台；root keeper.sh 另有 am start 兜底。 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        try {
            if (!BridgeService.running) {
                Intent svc = new Intent(ctx, BridgeService.class);
                if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(svc);
                else ctx.startService(svc);
            }
        } catch (Exception ignored) {}
        // 开机保活：XRobotHub 中枢没有稳定开机自启，root keeper 开机提权又可能失败，
        // 这里先直接拉起 :8899 运动控制链路，再由下面的 MainActivity 把脸蛋带回前台
        try {
            Intent hub = new Intent();
            hub.setClassName("com.visbot.robotctl", "com.xrobot.hub.MainActivity");
            hub.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(hub);
        } catch (Exception ignored) {}
        // 启动小方头程序本体（脸蛋界面）
        try {
            Intent ui = new Intent(ctx, MainActivity.class);
            ui.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
            ctx.startActivity(ui);
        } catch (Exception ignored) {}
    }
}
