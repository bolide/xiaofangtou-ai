package com.xiaofangtou.ai;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

import java.io.BufferedReader;
import java.io.FileReader;

/** root/shell 自测入口：需携带应用私有目录中的令牌（第三方应用无法读取）。
 *
 *  - action=com.xiaofangtou.ai.SELF_TEST_SPEAK, extra text=...
 *    用端侧 Piper TTS 说出指定中文，供麦克风回采，验证 ASR 声学闭环。
 *  - action=com.xiaofangtou.ai.SELF_TEST_UTTERANCE, extra text=...
 *    直接把识别文本送入独立对话链路，验证本地意图 / Wi-Fi DeepSeek / TTS。
 */
public class SelfTestReceiver extends BroadcastReceiver {
    private static final String TAG = "XFT.SelfTest";
    private static final String SPEAK = "com.xiaofangtou.ai.SELF_TEST_SPEAK";
    private static final String UTTER = "com.xiaofangtou.ai.SELF_TEST_UTTERANCE";
    private static final String DUMP = "com.xiaofangtou.ai.SELF_TEST_DUMP_WAV";

    private static String readToken(Context ctx) {
        try (BufferedReader r = new BufferedReader(new FileReader(
                new java.io.File(ctx.getFilesDir(), ".selftest_token")))) {
            String s = r.readLine();
            return s == null ? "" : s.trim();
        } catch (Exception e) {
            return "";
        }
    }

    @Override public void onReceive(Context ctx, Intent intent) {
        String action = intent == null ? "" : intent.getAction();
        if (!SPEAK.equals(action) && !UTTER.equals(action) && !DUMP.equals(action)) return;
        String token = intent.getStringExtra("token");
        String expected = readToken(ctx);
        if (expected.isEmpty() || !expected.equals(token)) {
            Log.w(TAG, "denied unauthorized token for " + action);
            return;
        }
        String text = intent.getStringExtra("text");
        if (text == null || text.trim().isEmpty()) return;
        Log.i(TAG, "action=" + action + " text=" + text);
        if (SPEAK.equals(action)) BridgeService.selfTestSpeak(text.trim());
        else if (DUMP.equals(action)) BridgeService.selfTestDumpWav(text.trim());
        else BridgeService.selfTestUtterance(text.trim());
    }
}
