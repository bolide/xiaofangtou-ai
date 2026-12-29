package com.xiaofangtou.ai;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.util.Log;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;
import android.widget.Toast;

/** 小方头主界面：拟人脸蛋 + 状态 HUD + 底部操作条 + 左上角配置开关。 */
public class MainActivity extends Activity {
    private static final int REQ_PERM = 1001;
    private FaceView face;
    private TextView stateText, moodText, replyText, infoText, statusLabel;
    private StatusLedView statusLed;
    private int lastStatusLevel = -1;
    private final Handler handler = new Handler();
    private SensorManager sensorManager;
    private long lastShake = 0;
    private long lastFaceTap = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setContentView(R.layout.activity_main);
        face = findViewById(R.id.faceView);
        stateText = findViewById(R.id.stateText);
        moodText = findViewById(R.id.moodText);
        replyText = findViewById(R.id.replyText);
        infoText = findViewById(R.id.infoText);
        statusLed = findViewById(R.id.statusLed);
        statusLabel = findViewById(R.id.statusLabel);

        findViewById(R.id.configBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(MainActivity.this, ConfigActivity.class));
            }
        });
        findViewById(R.id.talkBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                BridgeService.sendEvent(MainActivity.this, "button", "screen");
                face.setMood("curious");
            }
        });
        findViewById(R.id.lookBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                BridgeService.sendAction(MainActivity.this, "classify", null);
                face.setMood("focused");
            }
        });
        findViewById(R.id.faceBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                face.setMood("silly");
                BridgeService.sendEvent(MainActivity.this, "grimace", "screen");
            }
        });
        findViewById(R.id.stopBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                BridgeService.sendAction(MainActivity.this, "stop", null);
                face.setMood("surprised");
            }
        });
        face.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                long now = System.currentTimeMillis();
                if (now - lastFaceTap < 600) return;
                lastFaceTap = now;
                face.setMood("silly");
                BridgeService.sendEvent(MainActivity.this, "grimace", "face-tap");
            }
        });

        sensorManager = (SensorManager) getSystemService(Context.SENSOR_SERVICE);
        Sensor accel = sensorManager != null ? sensorManager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) : null;
        if (accel != null) {
            sensorManager.registerListener(shakeListener, accel, SensorManager.SENSOR_DELAY_NORMAL);
        }
        ensurePermissions();
        startBridge();
        handler.post(uiLoop);
    }

    private void startBridge() {
        if (BridgeService.running) return;
        Intent i = new Intent(this, BridgeService.class);
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(i);
        else startService(i);
    }

    private void ensurePermissions() {
        String[] needed = {Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO};
        boolean missing = false;
        for (String p : needed) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) missing = true;
        }
        if (missing) requestPermissions(needed, REQ_PERM);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (code == REQ_PERM) startBridge();
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_VOICE_ASSIST || keyCode == KeyEvent.KEYCODE_DPAD_CENTER
                || keyCode == KeyEvent.KEYCODE_ENTER) {
            BridgeService.sendEvent(this, "button", "keycode=" + keyCode);
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    private final SensorEventListener shakeListener = new SensorEventListener() {
        @Override public void onSensorChanged(SensorEvent event) {
            long now = System.currentTimeMillis();
            if (now - lastShake < 1500) return;
            float x = event.values[0], y = event.values[1], z = event.values[2];
            float mag = (float) Math.sqrt(x * x + y * y + z * z);
            if (mag > 17.0f) {
                lastShake = now;
                BridgeService.sendEvent(MainActivity.this, "shake", "tap-to-talk");
                face.setMood("curious");
            }
        }
        @Override public void onAccuracyChanged(Sensor sensor, int accuracy) {}
    };

    /** 从桥接服务拉取心情/状态/台词，驱动脸蛋与 HUD。 */
    private final Runnable uiLoop = new Runnable() {
        @Override public void run() {
            String st = BridgeService.state;
            stateText.setText(st);
            moodText.setText(BridgeService.mood.toUpperCase()
                    + (BridgeService.talking ? " · SPEAKING" : ""));
            replyText.setText(BridgeService.reply);
            infoText.setText(BridgeService.info);
            face.setState(st);
            face.setMood(BridgeService.mood);
            face.setTalking(BridgeService.talking);
            // 说话时按真实音频幅度做 25fps 口型同步；空闲维持 8fps 省电（画面仍完全静态）
            face.setMouthLevel(BridgeService.mouthLevel);
            updateStatusLed();
            handler.postDelayed(this, BridgeService.talking ? 40 : 120);
        }
    };

    /** 第 31 章：把设备端 + 大脑侧的健康信号折算成右侧光点颜色。
     *  优先级 红 > 黄 > 青 > 绿 > 灰；全部正常且空闲 = 绿色。 */
    private int computeStatusLevel() {
        long now = System.currentTimeMillis();
        if (BridgeService.healthUpdatedAt == 0) return StatusLedView.GRAY;  // 尚未采集
        // 第 34 章：独立模式由设备端 ASR/TTS 与本机中枢直接判定，不依赖 PC 大脑
        if (!"PC".equals(BridgeService.mode)) {
            String st0 = (BridgeService.state == null ? "" : BridgeService.state).toUpperCase();
            boolean busy0 = BridgeService.talking || st0.contains("SPEAK") || st0.contains("MOV")
                    || st0.contains("SCAN") || st0.contains("LISTEN") || st0.contains("THINK");
            if (!BridgeService.healthOk) return StatusLedView.AMBER;  // 端侧模型加载中
            return busy0 ? StatusLedView.CYAN : StatusLedView.GREEN;
        }
        boolean healthy = BridgeService.healthOk && BridgeService.robotReady
                && BridgeService.brainFailCount < 3
                && (now - BridgeService.healthUpdatedAt) < 8000;
        String info = BridgeService.info == null ? "" : BridgeService.info;
        if (!healthy || info.contains("大脑离线")) return StatusLedView.RED;
        String st = (BridgeService.state == null ? "" : BridgeService.state).toUpperCase();
        // 播报/执行动作时麦克风被主动暂停，属正常忙碌，不能当成麦克风流降级
        boolean busy = BridgeService.talking || st.contains("SPEAK") || st.contains("MOV")
                || st.contains("SCAN") || st.contains("LISTEN");
        if (busy) return StatusLedView.CYAN;
        if (!BridgeService.micStreaming || BridgeService.lastChunkAge > 8
                || !BridgeService.apiKeySet || !BridgeService.remoteLlmEnabled)
            return StatusLedView.AMBER;
        return StatusLedView.GREEN;
    }

    private void updateStatusLed() {
        int lv = computeStatusLevel();
        statusLed.setLevel(lv);
        statusLabel.setText(StatusLedView.label(lv));
        statusLabel.setTextColor(StatusLedView.color(lv));
        if (lv != lastStatusLevel) {
            lastStatusLevel = lv;
            Log.i("XFT.Status", "level=" + lv + " label=" + StatusLedView.label(lv));
        }
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(uiLoop);
        if (sensorManager != null) sensorManager.unregisterListener(shakeListener);
        super.onDestroy();
    }
}
