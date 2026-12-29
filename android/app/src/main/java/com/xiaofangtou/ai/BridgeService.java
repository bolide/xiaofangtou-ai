package com.xiaofangtou.ai;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

/** 常驻桥接服务：摄像头取帧 + 麦克风上传 + TTS 播放 + 命令轮询 + 主动触发。 */
public class BridgeService extends Service {
    private static final String TAG = "XFT.Service";
    private static final int NOTIFY_ID = 20261223;
    public static volatile boolean running = false;
    public static volatile String state = "IDLE";
    public static volatile String reply = "你好，我是小方头";
    public static volatile String info = "未连接大脑";
    public static volatile String mood = "neutral";
    public static volatile boolean talking = false;
    /** 口型幅度 0~1：由 AudioPlayer 回读真实播放 PCM 的短时能量驱动（第 26 章）。 */
    public static volatile float mouthLevel = 0f;
    public static volatile Config currentConfig;

    /** 第 38 章三级优先级，第 45 章扩成四级：
     *  PC(USB 大脑) > LAN(192.168.1.200 服务器大脑) > WIFI(端侧语音 + DeepSeek) > LOCAL(本地模型)。
     *  有大脑时优先用大脑；断 PC 且有 Wi-Fi 时先探局域网大脑，不存在才走 DeepSeek；
     *  无 Wi-Fi 时退回纯端侧本地模型。 */
    public static final String PRIORITY = "PC > LAN(192.168.1.200) > WIFI(DeepSeek) > LOCAL";

    /** 第 31 章：右侧状态光点的数据源，2s 周期从大脑三个只读接口采集。 */
    public static volatile boolean healthOk = false;        // /health ok
    public static volatile boolean robotReady = false;      // /health robot.ready（XRobot 中枢）
    public static volatile boolean micStreaming = false;    // /api/audio_stats mic_streaming
    public static volatile boolean apiKeySet = false;       // /api/settings api_key_set
    public static volatile boolean remoteLlmEnabled = false;// /api/settings remote_llm_enabled
    public static volatile double lastChunkAge = 999;       // /api/audio_stats seconds_since_last_chunk
    public static volatile long healthUpdatedAt = 0;        // 最近一次成功采集时间

    /** 第 34 章三态 / 第 38 章优先级：PC(USB 大脑) > WIFI(端侧语音+DeepSeek) > LOCAL(纯端侧离线)。 */
    public static volatile String mode = "PC";
    public static volatile String asrStatus = "未加载";
    public static volatile String ttsStatus = "未加载";
    public static volatile String engineInfo = "";
    private LocalBrain localBrain;
    private StandaloneVoice voice;
    private final JSONArray recentHistory = new JSONArray();
    private volatile boolean standalone = false;
    private int pcHealthyStreak = 0;   // 独立模式下连续探测 PC 大脑健康的次数
    private int audioStaleCount = 0;   // PC 模式下音频通道连续不工作的次数
    private int pcAudioFailCount = 0;  // 切回 PC 后音频通道不通的累计次数
    private int audioLiveStreak = 0;   // PC 音频连续正常的次数
    private long probeCooldownUntil = 0;
    /** 第 38 章：断 PC 后的显式优先级 PC > WIFI(DeepSeek) > LOCAL(本地模型)。 */
    private static final long CLOUD_BACKOFF_MS = 60000L;  // 云端连续失败后的本地退避窗口
    private int cloudFailStreak = 0;      // DeepSeek 连续失败次数
    private long cloudRetryAt = 0;        // 退避截止时刻；Wi-Fi 重连时清零立即重试
    private volatile String lastStandaloneMode = "";
    private android.content.BroadcastReceiver networkReceiver;

    private PowerManager.WakeLock wakeLock;
    private AudioPipeline audio;
    private CameraCapture camera;
    private AudioPlayer player;
    private TriggerEngine triggers;
    private Thread commandThread;
    private Thread screenGuard;
    private static volatile BridgeService instance;
    private volatile boolean alive = false;
    private volatile boolean audioInitialized = false;
    public static volatile int brainFailCount = 0;   // 连续连不上大脑的次数，触发回环重试

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        currentConfig = Config.load(this);
        PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "xft:bridge");
        wakeLock.acquire();
        player = new AudioPlayer(new AudioPlayer.LevelListener() {
            @Override public void onLevel(float level) { mouthLevel = level; }
        });
        camera = new CameraCapture(currentConfig);
        audio = new AudioPipeline(currentConfig);
        localBrain = new LocalBrain(this);
        triggers = new TriggerEngine(this, currentConfig, camera);
        startForegroundCompat();
        ensureRootKeeper();
        registerNetworkReceiver();
    }

    /** 开机/重启服务时触发防待机守护；绝不留驻 mtk-su 子进程（CMDQ 硬件锁互斥）。
     *  开机早期 CMDQ/系统服务繁忙会让 mtk-su 静默失败，故延迟 + 多次短重试；
     *  keeper.sh 的伪装未充电为幂等条件式，重复执行不会重复广播。 */
    private void ensureRootKeeper() {
        new Thread(new Runnable() {
            @Override public void run() {
                // 实测开机后 30~60s 内 mtk-su 的 CMDQ 竞争仍可能失败，窗口拉长到 ~100s
                try { Thread.sleep(15000); } catch (InterruptedException ignored) {}
                for (int attempt = 1; attempt <= 6; attempt++) {
                    Process p = null;
                    try {
                        p = new ProcessBuilder("/data/local/xbin/mtk-su", "-c", "/system/bin/sh")
                                .redirectErrorStream(true).start();
                        java.io.OutputStream os = p.getOutputStream();
                        // 只有确认提权成功才执行 keeper boot，避免 app 权限下静默失败
                        // apply 幂等：伪装未充电只在框架仍上报「已插电」时下发，重复执行安全
                        os.write("[ \"$(id -u)\" = \"0\" ] && sh /data/local/xbin/xft_keeper/keeper.sh apply </dev/null\nexit\n"
                                .getBytes("UTF-8"));
                        os.flush();
                        os.close();
                        for (int i = 0; i < 60 && p.isAlive(); i++) {
                            Thread.sleep(100);
                        }
                        if (p.isAlive()) p.destroyForcibly();
                        Log.i(TAG, "root keeper applied, attempt=" + attempt);
                    } catch (Throwable t) {
                        Log.w(TAG, "root keeper trigger skipped: " + t.getMessage());
                    } finally {
                        if (p != null) p.destroy();
                    }
                    try { Thread.sleep(8000); } catch (InterruptedException ignored) {}
                }
            }
        }, "xft-keeper").start();
    }

    /** 第 38 章：Wi-Fi 开关/联网状态一变就立刻重判优先级，不等 3s 轮询。
     *  第 45 章：LAN 大脑依赖 Wi-Fi，掉 Wi-Fi 时也要立刻从 LAN 模式回落。
     *  动态注册（Android 8.1 对隐式广播清单注册有限制，动态注册不受影响）。 */
    private void registerNetworkReceiver() {
        networkReceiver = new android.content.BroadcastReceiver() {
            @Override public void onReceive(Context c, Intent i) {
                boolean wifi = wifiAvailable(c);
                if (wifi) {
                    // Wi-Fi 恢复：清掉云端退避，立刻重新尝试 DeepSeek / LAN 大脑
                    cloudFailStreak = 0;
                    cloudRetryAt = 0;
                } else if (!standalone && !Config.LOOPBACK.equals(currentConfig.brainHost)) {
                    // 当前正连局域网大脑，Wi-Fi 已断：优先切回 USB 大脑，否则进端侧本地
                    String usb = probeUsbBrain(currentConfig);
                    if (usb != null) {
                        switchBrainHost(currentConfig, usb);
                        setBrainMode(currentConfig);
                        Log.i(TAG, "wifi lost -> brain fallback to USB");
                    } else {
                        enterStandalone(currentConfig);
                    }
                }
                if (standalone) refreshStandaloneStatus(currentConfig);
                Log.i(TAG, "network change: wifi=" + wifi + " -> " + mode
                        + " brain=" + currentConfig.brainHost);
            }
        };
        try {
            registerReceiver(networkReceiver,
                    new android.content.IntentFilter(android.net.ConnectivityManager.CONNECTIVITY_ACTION));
        } catch (Throwable t) {
            Log.w(TAG, "network receiver: " + t);
        }
    }

    private void startForegroundCompat() {
        Intent pi = new Intent(this, MainActivity.class);
        PendingIntent pending = PendingIntent.getActivity(this, 0, pi, PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel("xft", "小方头",
                    NotificationManager.IMPORTANCE_MIN);
            ((NotificationManager) getSystemService(NOTIFICATION_SERVICE)).createNotificationChannel(ch);
            b = new Notification.Builder(this, "xft");
        } else {
            b = new Notification.Builder(this);
        }
        b.setContentTitle("小方头").setContentText("大脑: " + currentConfig.baseUrl())
                .setSmallIcon(android.R.drawable.ic_btn_speak_now).setContentIntent(pending)
                .setOngoing(true);
        startForeground(NOTIFY_ID, b.build());
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (!alive) {
            alive = true;
            running = true;
            startPipelines();
            startScreenGuard();
        }
        return START_STICKY;
    }

    /** 屏幕守护：息屏时仅用应用自身 WakeLock 点亮，不额外调用 mtk-su（CMDQ 硬件锁安全）。 */
    private void startScreenGuard() {
        screenGuard = new Thread(new Runnable() {
            @Override public void run() {
                final PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                while (alive) {
                    try { Thread.sleep(5000); } catch (InterruptedException e) { break; }
                    if (!alive || pm == null) break;
                    try {
                        if (!pm.isInteractive()) {
                            PowerManager.WakeLock wake = pm.newWakeLock(
                                    PowerManager.SCREEN_DIM_WAKE_LOCK
                                            | PowerManager.ACQUIRE_CAUSES_WAKEUP
                                            | PowerManager.ON_AFTER_RELEASE, "xft:screen");
                            wake.acquire(1500);
                            try { Thread.sleep(1200); } catch (InterruptedException ignored) {}
                            if (wake.isHeld()) wake.release();
                            info = "屏幕守护：已点亮";
                            Log.i(TAG, "screen guard: woken up");
                        }
                    } catch (Throwable t) {
                        Log.w(TAG, "screen guard: " + t);
                    }
                }
            }
        }, "xft-screenguard");
        screenGuard.setDaemon(true);
        screenGuard.start();
    }

    private void startPipelines() {
        final Config cfg = currentConfig;
        new Thread(new Runnable() {
            @Override public void run() {
                String hello = "{\"device_id\":\"" + cfg.deviceId + "\",\"model\":\"VB-W-100\","
                        + "\"app_version\":\"2.0.0\",\"capabilities\":[\"camera\",\"mic\",\"speaker\","
                        + "\"screen\",\"face\",\"on_device_vision\",\"proximity_trigger\",\"timer\"]}";
                HttpUtil.Reply r = HttpUtil.postJson(cfg.baseUrl() + "/api/hello", hello, 5000);
                if (r.code != 200) {
                    // 固定 USB 回环：地址不通时重置为 127.0.0.1 再试一次（等 adb reverse 建立）
                    String next = cfg.failoverHost(BridgeService.this);
                    Log.i(TAG, "hello failover -> " + next);
                    r = HttpUtil.postJson(cfg.baseUrl() + "/api/hello", hello, 5000);
                }
                // 第 45 章：USB 大脑不通时，Wi-Fi 环境下先探局域网服务器大脑 192.168.1.200
                if (r.code != 200 && "auto".equals(cfg.runMode)) {
                    String lan = probeLanBrain(cfg);
                    if (lan != null) {
                        switchBrainHost(cfg, lan);
                        r = HttpUtil.postJson(cfg.baseUrl() + "/api/hello", hello, 5000);
                        Log.i(TAG, "hello LAN brain " + lan + ": " + r.code);
                    }
                }
                info = r.code == 200 ? "大脑已连接(" + cfg.brainHost + ")" : "大脑连接失败(" + r.code + ")";
                Log.i(TAG, "hello: " + info + " " + r.body);
                try {
                    if (r.code == 200) {
                        JSONObject jo = new JSONObject(r.body);
                        JSONObject c = jo.optJSONObject("config");
                        if (c != null) {
                            cfg.cameraFpsIdle = (float) c.optDouble("camera_fps_idle", cfg.cameraFpsIdle);
                            cfg.cameraFpsActive = (float) c.optDouble("camera_fps_active", cfg.cameraFpsActive);
                            cfg.continuousAudio = c.optBoolean("continuous_audio", cfg.continuousAudio);
                        }
                    }
                } catch (Exception ignored) {}
                camera.setFps(cfg.cameraFpsIdle);
                camera.start();
                // 第 45 章优先级：USB / LAN 大脑在线就走大脑（即使 run_mode=wifi）；
                // 只有手动强制 local，或两个大脑此刻都不在线，才进入端侧独立模式。
                if ("local".equals(cfg.runMode) || r.code != 200) {
                    enterStandalone(cfg);
                } else {
                    setBrainMode(cfg);
                    if (cfg.continuousAudio) { audio.start(); audioInitialized = true; }
                }
                // 无论 PC 大脑此刻是否已就绪，都后台预热端侧 Piper TTS（不启 ASR/拾音），
                // 这样拔掉数据线或开机早于回环建立时也能尽快发声。
                prewarmStandaloneTts(cfg);
                triggers.start();
            }
        }, "xft-init").start();

        commandThread = new Thread(new Runnable() {
            @Override public void run() {
                while (alive) {
                    try {
                        if (standalone) {
                            // 独立模式：不再高频空连 PC 大脑；每 3s 刷新 Wi-Fi/密钥状态并探测 USB 大脑是否恢复
                            Thread.sleep(3000);
                            refreshStandaloneStatus(cfg);
                            if ("auto".equals(cfg.runMode) && System.currentTimeMillis() >= probeCooldownUntil) {
                                // 第 45 章：按 USB > LAN 顺序找可用大脑；Wi-Fi 下 LAN 大脑优先于 DeepSeek
                                String host = resolveBrainHost(cfg);
                                if (host != null) {
                                    switchBrainHost(cfg, host);
                                    HttpUtil.Reply probe = HttpUtil.get(cfg.baseUrl() + "/health", 1200);
                                    if (isHealthy(probe)) {
                                        // 连续 10 次健康 + 命令通道通才尝试切回大脑模式；
                                        // 音频通道是否真通由切回后的音频看门狗二次确认，
                                        // 半连通会在 16s 内自动退回端侧并进入冷却，不会永久哑巴。
                                        HttpUtil.Reply cmd = HttpUtil.get(
                                                cfg.baseUrl() + "/api/commands?device_id=" + cfg.deviceId, 1500);
                                        if (cmd.code == 200) pcHealthyStreak++;
                                        else pcHealthyStreak = 0;
                                        Log.i(TAG, "probe brain(" + host + "): health=" + probe.code
                                                + " cmds=" + cmd.code + " streak=" + pcHealthyStreak);
                                    } else {
                                        pcHealthyStreak = 0;
                                        Log.i(TAG, "probe brain(" + host + ") unhealthy: " + probe.code);
                                    }
                                } else {
                                    pcHealthyStreak = 0;
                                    Log.i(TAG, "probe brain: no USB/LAN brain online");
                                }
                                if (pcHealthyStreak >= 10) {
                                    pcHealthyStreak = 0;
                                    exitStandalone(cfg);
                                    brainFailCount = 0;
                                }
                            }
                            continue;
                        }
                        // 看门狗：录音线程意外退出时自动拉起
                        if (audioInitialized && cfg.continuousAudio && !audio.isAlive()) audio.restart();
                        HttpUtil.Reply r = HttpUtil.get(cfg.baseUrl() + "/api/commands?device_id=" + cfg.deviceId, 1800);
                        if (r.code == 200) {
                            handleCommands(r.body);
                            brainFailCount = 0;
                            // 恢复后复位连接信息，否则状态光点会永久停在「大脑离线」红灯
                            info = "大脑已连接(" + cfg.brainHost + ")";
                        } else {
                            info = "大脑离线(" + r.code + ")";
                            brainFailCount++;
                        }
                    } catch (Exception e) {
                        info = "大脑离线";
                        brainFailCount++;
                    }
                    if (brainFailCount >= 2 && !standalone) {
                        // 第 45 章：当前大脑失联时先尝试切到另一个可用大脑（USB ↔ LAN），
                        // 两者都不在才正式切入设备端独立对话（WIFI DeepSeek / LOCAL）。
                        String host = resolveBrainHost(cfg);
                        if (host != null && !host.equals(cfg.brainHost)) {
                            switchBrainHost(cfg, host);
                            setBrainMode(cfg);
                            Log.i(TAG, "brain failover -> " + host + " (" + mode + ")");
                        } else {
                            enterStandalone(cfg);
                        }
                        brainFailCount = 0;
                    }
                    try { Thread.sleep(120); } catch (InterruptedException ignored) {}
                }
            }
        }, "xft-cmd");
        commandThread.setDaemon(true);
        commandThread.start();
        startStatusPolling(cfg);
    }

    /** 2 秒采集一次大脑侧健康摘要，供 MainActivity 的状态光点着色。只读接口，不产生副作用。 */
    private void startStatusPolling(final Config cfg) {
        Thread t = new Thread(new Runnable() {
            @Override public void run() {
                while (alive) {
                    if (standalone) {
                        try { Thread.sleep(2000); } catch (InterruptedException ignored) {}
                        continue;
                    }
                    try {
                        HttpUtil.Reply h = HttpUtil.get(cfg.baseUrl() + "/health", 2500);
                        if (h.code == 200) {
                            JSONObject jo = new JSONObject(h.body);
                            healthOk = jo.optBoolean("ok", false);
                            JSONObject robot = jo.optJSONObject("robot");
                            robotReady = robot != null && robot.optBoolean("ready", false);
                            healthUpdatedAt = System.currentTimeMillis();
                        }
                        HttpUtil.Reply a = HttpUtil.get(cfg.baseUrl() + "/api/audio_stats", 2500);
                        if (a.code == 200) {
                            JSONObject jo = new JSONObject(a.body);
                            micStreaming = jo.optBoolean("mic_streaming", false);
                            lastChunkAge = jo.optDouble("seconds_since_last_chunk", 999);
                        } else {
                            micStreaming = false;
                            lastChunkAge = 999;
                        }
                        // 音频流看门狗：残留在半连通状态（命令通、音频不通）时也要切端侧，
                        // 否则设备停在 PC 模式却既听不见也说不出口。
                        if (micStreaming && lastChunkAge < 6.0) {
                            audioStaleCount = 0;
                            audioLiveStreak++;
                            if (audioLiveStreak >= 3) { pcAudioFailCount = 0; audioLiveStreak = 0; }
                        } else {
                            audioStaleCount++;
                            audioLiveStreak = 0;
                        }
                        if (audioStaleCount >= 8 && !standalone && alive) {
                            pcAudioFailCount++;
                            audioStaleCount = 0;
                            long cooldown = pcAudioFailCount >= 2 ? 600000L : 120000L;
                            probeCooldownUntil = System.currentTimeMillis() + cooldown;
                            Log.w(TAG, "PC audio channel stale x" + pcAudioFailCount
                                    + " -> enter standalone, cooldown " + (cooldown / 1000) + "s");
                            enterStandalone(cfg);
                        }
                        HttpUtil.Reply s = HttpUtil.get(cfg.baseUrl() + "/api/settings", 2500);
                        if (s.code == 200) {
                            JSONObject jo = new JSONObject(s.body);
                            apiKeySet = jo.optBoolean("api_key_set", false);
                            remoteLlmEnabled = jo.optBoolean("remote_llm_enabled", false);
                        }
                    } catch (Exception ignored) {}
                    try { Thread.sleep(2000); } catch (InterruptedException ignored) {}
                }
            }
        }, "xft-status");
        t.setDaemon(true);
        t.start();
    }

    private void handleCommands(String body) {
        try {
            JSONObject jo = new JSONObject(body);
            JSONArray arr = jo.optJSONArray("commands");
            if (arr == null) return;
            for (int i = 0; i < arr.length(); i++) {
                JSONObject cmd = arr.getJSONObject(i);
                String type = cmd.optString("type", "");
                if ("speak".equals(type)) {
                    String url = cmd.optString("audio_url", "");
                    reply = cmd.optString("text", "");
                    String m = cmd.optString("mood", "");
                    if (m.length() > 0) mood = m;
                    boolean localTts = cmd.optBoolean("local_tts", false);
                    if (localTts && reply != null && reply.length() > 0) {
                        // PC 在线 TTS 离线时回落的是提示音，改为设备端 Piper 朗读文本（第 35 章）
                        String speakId = cmd.optString("speak_id", "");
                        long playStart = System.currentTimeMillis();
                        audio.setPaused(true);
                        talking = true;
                        state = "SPEAKING";
                        try {
                            if (voice == null) {
                                voice = new StandaloneVoice(this, new StandaloneVoice.Listener() {
                                    @Override public void onUtterance(String text) { }
                                });
                            }
                            if (!voice.ttsReady()) voice.ensureTtsOnly();
                            if (voice.ttsReady()) {
                                speakStandalone(reply, mood);
                            } else {
                                Log.w(TAG, "端侧 Piper 不可用，文本仍显示: " + reply);
                            }
                        } catch (Throwable t) {
                            Log.w(TAG, "端侧 Piper 播报异常: " + t);
                        } finally {
                            talking = false;
                            mouthLevel = 0f;
                            audio.setPaused(false);
                            state = "IDLE";
                            reportPlayDone(speakId, System.currentTimeMillis() - playStart);
                        }
                    } else if (url.length() > 0) {
                        final String full = url.startsWith("http") ? url : currentConfig.baseUrl() + url;
                        final String speakId = cmd.optString("speak_id", "");
                        long playStart = System.currentTimeMillis();
                        audio.setPaused(true);
                        talking = true;
                        state = "SPEAKING";
                        try {
                            HttpUtil.Reply wav = HttpUtil.get(full, 8000);
                            Log.i(TAG, "speak wav: code=" + wav.code + " bytes="
                                    + (wav.bytes == null ? 0 : wav.bytes.length) + " url=" + full);
                            if (wav.code == 200) player.playWav(wav.bytes);
                        } catch (Throwable t) {
                            Log.w(TAG, "播放异常: " + t);
                        } finally {
                            // 任何异常都必须恢复录音，否则麦克风会永久静默
                            talking = false;
                            mouthLevel = 0f;
                            audio.setPaused(false);
                            // 播放一结束立刻回报大脑：精确解除回声屏蔽、回到交流态，
                            // 不再等 PC 侧「估算时长 + 固定尾巴」的定时器。
                            state = "IDLE";
                            reportPlayDone(speakId, System.currentTimeMillis() - playStart);
                        }
                    }
                } else if ("stop_audio".equals(type)) {
                    player.stop();
                    talking = false;
                    mouthLevel = 0f;
                    audio.setPaused(false);
                    state = "IDLE";
                    reportPlayDone("", 0);
                } else if ("display".equals(type)) {
                    state = cmd.optString("state", state);
                    if (cmd.has("text") && cmd.optString("text").length() > 0) reply = cmd.optString("text");
                    String m = cmd.optString("mood", "");
                    if (m.length() > 0) mood = m;
                } else if ("mood".equals(type) || "expression".equals(type)) {
                    String m = cmd.optString("mood", cmd.optString("value", ""));
                    if (m.length() > 0) mood = m;
                } else if ("camera".equals(type)) {
                    camera.setFps((float) cmd.optDouble("fps", currentConfig.cameraFpsIdle));
                } else if ("camera_release".equals(type)) {
                    camera.releaseTemporarily();
                } else if ("camera_resume".equals(type)) {
                    camera.resume();
                } else if ("classify".equals(type)) {
                    classifyAndReport(cmd.optInt("frames", 3));
                } else if ("obstacle_scan".equals(type)) {
                    scanFrontAndReport();
                } else if ("config".equals(type)) {
                    String active = currentConfig.brainHost;   // 保留 LAN 大脑地址与端口，不被 normalizeHost 打回回环
                    int activePort = currentConfig.brainPort;
                    currentConfig = Config.load(BridgeService.this);
                    currentConfig.brainHost = active;
                    currentConfig.brainPort = activePort;
                    Log.i(TAG, "config reloaded from brain command, active=" + active + ":" + activePort);
                    if (standalone && "auto".equals(currentConfig.runMode)) exitStandalone(currentConfig);
                } else if ("show_media".equals(type)) {
                    showMedia(cmd);
                }
            }
        } catch (Exception e) {
            Log.w(TAG, "handleCommands: " + e);
        }
    }

    // ── 第 34 章：设备端独立对话（拔掉数据线 / 不带 PC） ──────────────────────

    /** 切入独立模式：停掉 PC 音频上传，加载端侧 ASR/TTS，按 Wi-Fi + 密钥决定 DeepSeek 是否可用。 */
    /** auto 模式 PC 在线时后台预热端侧 Piper TTS，拔线瞬间即可发声。 */
    private synchronized void prewarmStandaloneTts(final Config cfg) {
        if (voice != null) return;
        final LocalActions actions = new LocalActions(this, camera, localBrain);
        voice = new StandaloneVoice(this, new StandaloneVoice.Listener() {
            @Override public void onUtterance(String text) {
                handleStandaloneUtterance(text, cfg, actions);
            }
        });
        final StandaloneVoice sv = voice;
        new Thread(new Runnable() {
            @Override public void run() { sv.ensureTtsOnly(); }
        }, "xft-tts-prewarm").start();
    }

    private synchronized void enterStandalone(final Config cfg) {
        if (standalone) return;
        try {
            audio.setPaused(true);
            audio.stop();
            audioInitialized = false;
            if (voice == null) {
                final LocalActions actions = new LocalActions(this, camera, localBrain);
                voice = new StandaloneVoice(this, new StandaloneVoice.Listener() {
                    @Override public void onUtterance(String text) {
                        handleStandaloneUtterance(text, cfg, actions);
                    }
                });
            }
            final StandaloneVoice sv = voice;
            standalone = true;
            pcHealthyStreak = 0;
            lastStandaloneMode = "";   // 强制打印一次优先级跃迁日志
            sv.startAsync();
            asrStatus = sv.asrStatus();
            ttsStatus = sv.ttsStatus();
            refreshStandaloneStatus(cfg);
            Log.i(TAG, "priority PC > WIFI > LOCAL: PC offline -> " + mode
                    + " | enter standalone mode: info=" + info
                    + " ttsReady=" + sv.ttsReady() + " asrReady=" + sv.asrReady());
            // 拔线/开机独立时给一句可听见的反馈，避免用户误以为断线后「哑了」；
            // 若端侧 Piper 仍在解压加载，最多等 20s 待其就绪再播。
            new Thread(new Runnable() {
                @Override public void run() {
                    for (int i = 0; i < 67; i++) {
                        if (!standalone || voice != sv) return;
                        if (sv.ttsReady()) break;
                        try { Thread.sleep(300); } catch (InterruptedException ignored) { return; }
                    }
                    if (standalone && voice == sv && !talking && sv.ttsReady()) {
                        // 第 38 章：用一句可听见的播报告诉用户当前落在优先级的哪一级
                        String greet = "WIFI".equals(mode)
                                ? "已连上无线网，我用云端大脑陪你说话啦～"
                                : "现在没有无线网，我用本地大脑陪你说话啦～";
                        speakStandalone(greet, "smile");
                    }
                }
            }, "xft-standalone-greet").start();
        } catch (Throwable t) {
            Log.e(TAG, "enter standalone failed: " + t);
            if (voice != null) { try { voice.stop(); } catch (Exception ignored) {} }
            voice = null;
            standalone = false;
            audio.setPaused(false);
            if (cfg.continuousAudio) { audio.start(); audioInitialized = true; }
        }
    }

    private synchronized void exitStandalone(final Config cfg) {
        if (!standalone) return;
        standalone = false;
        pcHealthyStreak = 0;
        audioStaleCount = 0;
        lastStandaloneMode = "";
        setBrainMode(cfg);
        Log.i(TAG, "priority " + PRIORITY + ": brain online -> " + mode
                + " (" + cfg.brainHost + ")");
        if (voice != null) voice.stopAsrOnly();   // 保留预热 Piper TTS，下次拔线秒发声
        asrStatus = "未加载";
        ttsStatus = voice != null && voice.ttsReady() ? "就绪(预热)" : "未加载";
        audio.setPaused(false);
        if (cfg.continuousAudio) { audio.start(); audioInitialized = true; }
        info = "大脑已连接(" + cfg.brainHost + ")";
        engineInfo = ("LAN".equals(mode) ? "局域网大脑 " + cfg.brainHost : "PC 大脑") + " + 端侧视觉";
        Log.i(TAG, "exit standalone -> " + mode + " brain");
    }

    /** 第 38 章：断 PC 后的第二级优先级判定。
     *  只有「手动强制 local」「无 Wi-Fi」「无密钥/未启用远程」「云端连续失败退避中」才落 LOCAL，
     *  其余一律优先 WIFI(DeepSeek)。PC 在线时不调用本方法，由 exitStandalone 置为 PC。 */
    private boolean cloudUsable(Config cfg) {
        if (cfg == null) return false;
        if ("local".equals(cfg.runMode)) return false;
        if (!DeepSeekClient.available(cfg)) return false;
        if (!wifiAvailable()) return false;
        return System.currentTimeMillis() >= cloudRetryAt;
    }

    /** 云端连续失败 2 次后退避 60s 使用本地模型，避免每句话都卡 12s 超时；成功后立即复位。 */
    private void noteCloudFailure() {
        cloudFailStreak++;
        if (cloudFailStreak >= 2) cloudRetryAt = System.currentTimeMillis() + CLOUD_BACKOFF_MS;
        refreshStandaloneStatus(currentConfig);
        Log.w(TAG, "DeepSeek unavailable -> fallback LOCAL, streak=" + cloudFailStreak
                + " backoff=" + (CLOUD_BACKOFF_MS / 1000) + "s");
    }

    private void noteCloudSuccess() {
        if (cloudFailStreak > 0 || cloudRetryAt > 0) {
            Log.i(TAG, "DeepSeek recovered -> priority back to WIFI");
        }
        cloudFailStreak = 0;
        cloudRetryAt = 0;
    }

    /** 每 3s 刷新独立模式下的健康位与优先级判定（Wi-Fi 与密钥可随时变化）。 */
    private void refreshStandaloneStatus(Config cfg) {
        boolean wifi = wifiAvailable();
        boolean key = DeepSeekClient.available(cfg);
        boolean cloud = cloudUsable(cfg);
        mode = cloud ? "WIFI" : "LOCAL";
        if (!mode.equals(lastStandaloneMode)) {
            Log.i(TAG, "standalone priority: " + (lastStandaloneMode.isEmpty() ? "INIT" : lastStandaloneMode)
                    + " -> " + mode + " (wifi=" + wifi + " key=" + key
                    + " runMode=" + (cfg == null ? "?" : cfg.runMode)
                    + " backoff=" + Math.max(0, (cloudRetryAt - System.currentTimeMillis()) / 1000) + "s)");
            lastStandaloneMode = mode;
        }
        info = cloud ? "Wi-Fi DeepSeek 优先 · 端侧语音" : "本地模型（无 Wi-Fi / 云端不可达）";
        engineInfo = cloud ? "端侧ASR/TTS + DeepSeek " + cfg.llmModel
                : "端侧ASR/TTS + 本地意图引擎";
        healthOk = voice != null && voice.asrReady();
        robotReady = true;
        micStreaming = true;
        lastChunkAge = 0;
        apiKeySet = key;
        remoteLlmEnabled = cfg != null && cfg.remoteLlmEnabled;
        healthUpdatedAt = System.currentTimeMillis();
        if (voice != null) {
            asrStatus = voice.asrStatus();
            ttsStatus = voice.ttsStatus();
        }
        // 思考/播报期间不要用状态文案覆盖用户刚说的话或机器人要说的话
        if (!talking && "IDLE".equals(state)) reply = info;
    }

    public static boolean wifiAvailable(Context ctx) {
        try {
            android.net.ConnectivityManager cm =
                    (android.net.ConnectivityManager) ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return false;
            android.net.NetworkInfo ni = cm.getActiveNetworkInfo();
            return ni != null && ni.isConnected() && (ni.getType() == android.net.ConnectivityManager.TYPE_WIFI
                    || ni.getType() == android.net.ConnectivityManager.TYPE_ETHERNET);
        } catch (Throwable t) { return false; }
    }

    private boolean wifiAvailable() { return wifiAvailable(this); }

    // ── 第 45 章：局域网大脑（192.168.1.200）探测与切换 ──────────────────────

    private static String lanBaseUrl(Config cfg) {
        return "http://" + cfg.lanBrainHost + ":" + cfg.lanBrainPort;
    }

    /** /health 判定：FastAPI 返回 {"ok":true,...}，去空格兼容不同 JSON 序列化风格。 */
    private static boolean isHealthy(HttpUtil.Reply r) {
        return r != null && r.code == 200 && r.body != null
                && r.body.replace(" ", "").contains("\"ok\":true");
    }

    /** 只探 USB 回环大脑（adb reverse tcp:8765），超时 1s，回环拒绝会立即返回。 */
    private String probeUsbBrain(Config cfg) {
        if (cfg == null) return null;
        HttpUtil.Reply r = HttpUtil.get(
                "http://" + Config.LOOPBACK + ":" + cfg.usbBrainPort + "/health", 1000);
        return isHealthy(r) ? Config.LOOPBACK : null;
    }

    /** Wi-Fi 环境下探局域网服务器大脑；无 Wi-Fi 直接跳过，避免每 3s 的连接超时拖慢轮询。 */
    private String probeLanBrain(Config cfg) {
        if (cfg == null || !cfg.lanBrainEnabled || !wifiAvailable()) return null;
        HttpUtil.Reply r = HttpUtil.get(lanBaseUrl(cfg) + "/health", 1200);
        return isHealthy(r) ? cfg.lanBrainHost : null;
    }

    /** 按 USB > LAN 顺序找当前可用的「真大脑」；都不在线返回 null（交给端侧 WIFI/LOCAL 决策）。 */
    private String resolveBrainHost(Config cfg) {
        String usb = probeUsbBrain(cfg);
        if (usb != null) return usb;
        return probeLanBrain(cfg);
    }

    /** 仅改内存中的生效地址：绝不写 SharedPreferences，因为 Config.normalizeHost()
     *  会把 192.168.* 收敛成 127.0.0.1，导致下次 load 丢掉局域网大脑。 */
    private void switchBrainHost(Config cfg, String host) {
        if (cfg == null || host == null || host.equals(cfg.brainHost)) return;
        Log.i(TAG, "brain host: " + cfg.brainHost + ":" + cfg.brainPort
                + " -> " + host + ":" + (Config.LOOPBACK.equals(host)
                        ? cfg.usbBrainPort : cfg.lanBrainPort));
        cfg.brainHost = host;
        // 地址与端口必须同切：LAN 大脑端口可能与 USB 回环不同，
        // 否则 baseUrl() 会拼出 http://192.168.1.200:8766 这类错误地址。
        cfg.brainPort = Config.LOOPBACK.equals(host) ? cfg.usbBrainPort : cfg.lanBrainPort;
    }

    private void setBrainMode(Config cfg) {
        mode = Config.LOOPBACK.equals(cfg.brainHost) ? "PC" : "LAN";
    }

    /** 自测：用端侧 Piper 说出指定文本，供麦克风回采验证 ASR 闭环。 */
    public static void selfTestSpeak(final String text) {
        final BridgeService svc = instance;
        if (svc == null || svc.voice == null || !svc.voice.asrReady()) {
            Log.w(TAG, "selfTestSpeak skipped: standalone voice not ready");
            return;
        }
        new Thread(new Runnable() {
            @Override public void run() { svc.speakStandalone(text, "smile"); }
        }, "xft-selftest-speak").start();
    }

    /** 自测：把端侧 Piper 合成的 PCM WAV 导出到 /sdcard，供 tinyplay 验证真实声学 ASR。 */
    public static void selfTestDumpWav(final String text) {
        final BridgeService svc = instance;
        if (svc == null || svc.voice == null || !svc.voice.asrReady()) {
            Log.w(TAG, "selfTestDumpWav skipped: standalone voice not ready");
            return;
        }
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    byte[] wav = svc.voice.synthesize(text);
                    if (wav == null) { Log.w(TAG, "selfTestDumpWav: synthesize null"); return; }
                    java.io.File out = new java.io.File(svc.getFilesDir(), "xft_tts.wav");
                    java.io.FileOutputStream os = new java.io.FileOutputStream(out);
                    os.write(wav);
                    os.close();
                    Log.i(TAG, "selfTestDumpWav: " + wav.length + " bytes -> " + out.getAbsolutePath());
                } catch (Throwable t) {
                    Log.e(TAG, "selfTestDumpWav: " + t);
                }
            }
        }, "xft-selftest-dump").start();
    }

    /** 自测：直接把识别文本送入端侧对话链路（验证本地意图 / Wi-Fi DeepSeek / TTS）。 */
    public static void selfTestUtterance(final String text) {
        final BridgeService svc = instance;
        if (svc == null || svc.voice == null || !svc.standalone || svc.localBrain == null) {
            Log.w(TAG, "selfTestUtterance skipped: standalone not ready");
            return;
        }
        svc.handleStandaloneUtterance(text, svc.currentConfig,
                new LocalActions(svc, svc.camera, svc.localBrain));
    }

    /** 端侧识别出一句语音：本地意图 → Wi-Fi DeepSeek 开放问答 → 端侧 TTS 播报。 */
    private void handleStandaloneUtterance(final String text, final Config cfg, final LocalActions actions) {
        if (voice == null || talking) return;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    // 说话瞬间重判一次，不等 3s 轮询；三级优先级由 cloudUsable() 单点决定
                    refreshStandaloneStatus(cfg);
                    reply = text;
                    state = "THINKING";
                    mood = "focused";
                    localBrain.remember(text);
                    LocalBrain.Result local = localBrain.respond(text);
                    String finalReply = local.reply;
                    String finalMood = local.mood;
                    boolean cloud = "WIFI".equals(mode);
                    final String replyMode = mode;
                    boolean cloudFailed = false;

                    LocalBrain.Result acted = actions.execute(local, cfg, cloud);
                    if (acted != null) {
                        finalReply = acted.reply;
                        finalMood = acted.mood.isEmpty() ? finalMood : acted.mood;
                    } else if (cloud) {
                        rememberHistory("user", text);
                        String remote = DeepSeekClient.chat(cfg, localBrain.contextPrompt(), text, recentHistory);
                        if (remote != null && !remote.isEmpty()) {
                            noteCloudSuccess();
                            finalReply = remote.replaceAll("[*`#>]", "").trim();
                            finalMood = "smile";
                            rememberHistory("assistant", finalReply);
                        } else {
                            cloudFailed = true;
                        }
                    }
                    if (finalReply == null || finalReply.isEmpty()) finalReply = "嗯，我在呢～";
                    Log.i(TAG, "standalone reply[" + replyMode + "]: " + finalReply);
                    // Wi-Fi 连着但云端不通：短期退避到本地模型，不让每句都卡 12s
                    if (cloudFailed) noteCloudFailure();
                    speakStandalone(finalReply, finalMood);
                } catch (Throwable t) {
                    Log.e(TAG, "standalone utterance: " + t);
                    state = "IDLE";
                    talking = false;
                    if (voice != null) voice.setPaused(false);
                }
            }
        }, "xft-standalone-chat").start();
    }

    private synchronized void rememberHistory(String role, String text) {
        try {
            recentHistory.put(new JSONObject().put("role", role).put("content", text));
            while (recentHistory.length() > 12) recentHistory.remove(0);
        } catch (Exception ignored) {}
    }

    /** 端侧 TTS 合成并播放，沿用 AudioPlayer 的口型幅度驱动。 */
    /** 第 41 章：按标点把回复切成 6~14 字短句。
     *  MT8167S 无 NPU，整段 20 字一次生成要 22s；切句后首句约 5~7s 就能出声，
     *  且播放第 i 句时后台线程预合成第 i+1 句，总耗时≈max(合成, 播放) 而非线性累加。 */
    private static java.util.List<String> splitSpeech(String text) {
        java.util.List<String> out = new java.util.ArrayList<String>();
        if (text == null) return out;
        StringBuilder cur = new StringBuilder();
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '\n' || c == '\r') c = '，';
            cur.append(c);
            boolean brk = "，。！？；,!?;~".indexOf(c) >= 0;
            if (brk || cur.length() >= 14) {
                String s = cur.toString().trim();
                // 纯标点片段单独合成会返回空 PCM（日志 "TTS 合成失败: ？"）并造成一次无谓停顿
                if (!s.isEmpty() && !s.matches("[，。！？；,!?;~\\s]+")) out.add(s);
                cur.setLength(0);
            }
        }
        String tail = cur.toString().trim();
        if (!tail.isEmpty()) {
            // 过短尾巴并到上一句，避免一两个字也单独跑一次 onnx 生成
            if (tail.length() <= 3 && !out.isEmpty()) {
                out.set(out.size() - 1, out.get(out.size() - 1) + tail);
            } else {
                out.add(tail);
            }
        }
        return out;
    }

    private void speakStandalone(String text, String moodValue) {
        voice.setPaused(true);
        talking = true;
        state = "SPEAKING";
        reply = text;
        if (moodValue != null && moodValue.length() > 0) mood = moodValue;
        java.util.concurrent.ExecutorService ex = null;
        try {
            final java.util.List<String> parts = splitSpeech(text);
            Log.i(TAG, "standalone speak: " + parts.size() + " parts, "
                    + (text == null ? 0 : text.length()) + " chars");
            if (parts.isEmpty()) return;
            ex = java.util.concurrent.Executors.newSingleThreadExecutor();
            java.util.concurrent.Future<byte[]> next = ex.submit(
                    new java.util.concurrent.Callable<byte[]>() {
                        @Override public byte[] call() { return voice.synthesize(parts.get(0)); }
                    });
            for (int i = 0; i < parts.size(); i++) {
                byte[] wav;
                try { wav = next.get(); }
                catch (Exception e) { Log.w(TAG, "TTS 预合成失败: " + e); break; }
                if (i + 1 < parts.size()) {
                    final String following = parts.get(i + 1);
                    next = ex.submit(new java.util.concurrent.Callable<byte[]>() {
                        @Override public byte[] call() { return voice.synthesize(following); }
                    });
                }
                if (wav != null) player.playWav(wav);
                else Log.w(TAG, "TTS 合成失败: " + parts.get(i));
            }
        } catch (Throwable t) {
            Log.e(TAG, "speakStandalone: " + t);
        } finally {
            if (ex != null) ex.shutdownNow();
            talking = false;
            mouthLevel = 0f;
            state = "IDLE";
            if (voice != null) voice.setPaused(false);
        }
    }

    /** 播报结束立即回报大脑，让状态与回声屏蔽由真实播放时长驱动而非估算。 */
    private void reportPlayDone(String speakId, long durationMs) {
        try {
            JSONObject e = new JSONObject();
            e.put("device_id", currentConfig.deviceId);
            e.put("type", "play_done");
            JSONObject d = new JSONObject();
            d.put("speak_id", speakId);
            d.put("duration_ms", durationMs);
            e.put("detail", d.toString());
            HttpUtil.Reply r = HttpUtil.postJson(currentConfig.baseUrl() + "/api/event",
                    e.toString(), 1500);
            Log.i(TAG, "play_done: id=" + speakId + " duration=" + durationMs + " -> " + r.code);
        } catch (Throwable t) {
            Log.w(TAG, "play_done report failed: " + t);
        }
    }

    /** 多元素材展示：先取图片字节落缓存，再拉起全屏展示 Activity（到时自动关闭）。 */
    private void showMedia(final JSONObject cmd) {
        final String mtype = cmd.optString("media_type", "image");
        final String title = cmd.optString("title", cmd.optString("text", ""));
        final String caption = cmd.optString("text", "");
        final int duration = cmd.optInt("duration_ms", 4000);
        String raw = cmd.optString("url", "");
        final String full = raw.startsWith("http") ? raw
                : (raw.length() > 0 ? currentConfig.baseUrl() + raw : "");
        new Thread(new Runnable() {
            @Override public void run() {
                String path = "";
                if ("image".equals(mtype) && full.length() > 0) {
                    try {
                        HttpUtil.Reply r = HttpUtil.get(full, 8000);
                        Log.i(TAG, "media image: code=" + r.code + " bytes="
                                + (r.bytes == null ? 0 : r.bytes.length) + " url=" + full);
                        if (r.code == 200 && r.bytes != null && r.bytes.length > 1000) {
                            java.io.File f = new java.io.File(getCacheDir(), "show_media.jpg");
                            java.io.FileOutputStream os = new java.io.FileOutputStream(f);
                            os.write(r.bytes);
                            os.flush();
                            os.close();
                            path = f.getAbsolutePath();
                        }
                    } catch (Throwable t) {
                        Log.w(TAG, "media download: " + t);
                    }
                }
                try {
                    android.content.Intent i = new android.content.Intent(BridgeService.this, MediaActivity.class);
                    i.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK);
                    i.putExtra("path", path);
                    i.putExtra("title", title);
                    i.putExtra("card_text", caption);
                    i.putExtra("media_type", mtype);
                    i.putExtra("duration_ms", duration);
                    startActivity(i);
                    Log.i(TAG, "media activity started: type=" + mtype + " duration=" + duration);
                } catch (Throwable t) {
                    Log.w(TAG, "media activity: " + t);
                }
            }
        }, "xft-media").start();
    }

    /** 用设备端小模型识别当前画面，多帧投票后上报大脑。 */
    private void classifyAndReport(final int frames) {
        final Config cfg = currentConfig;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    state = "LOOKING";
                    mood = "focused";
                    reply = "正在看…";
                    java.util.List<JSONObject> results = new java.util.ArrayList<>();
                    float oldFps = cfg.cameraFpsIdle;
                    camera.setFps(5.0f);
                    long deadline = System.currentTimeMillis() + 25000;
                    long lastTs = camera.latestTimestamp();
                    while (results.size() < frames && System.currentTimeMillis() < deadline) {
                        long ts = camera.latestTimestamp();
                        byte[] jpeg = camera.captureLatest();
                        if (jpeg != null && ts != lastTs) {
                            lastTs = ts;
                            results.add(LocalVision.classify(BridgeService.this, jpeg));
                        } else {
                            Thread.sleep(80);
                        }
                    }
                    camera.setFps(oldFps);
                    JSONObject res = LocalVision.vote(results);
                    res.put("device_id", cfg.deviceId);
                    res.put("ts", System.currentTimeMillis());
                    if (!res.optBoolean("ok")) res.put("msg", LocalVision.status());
                    HttpUtil.Reply r = HttpUtil.postJson(cfg.baseUrl() + "/api/vision_result",
                            res.toString(), 8000);
                    Log.i(TAG, "vision result: " + res + " -> " + r.code);
                    if (r.code != 200) {
                        reply = "识别完成，但大脑没收到";
                        state = "IDLE";
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "classifyAndReport: " + t);
                    reply = "识别失败";
                    state = "IDLE";
                }
            }
        }, "xft-vision").start();
    }

    /** 移动中快速扫一帧，用端侧小模型判断正前方有无障碍物（不播报、不打断对话）。 */
    private void scanFrontAndReport() {
        final Config cfg = currentConfig;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    byte[] jpeg = camera.captureLatest();
                    JSONObject res = jpeg == null ? new JSONObject() : LocalVision.frontScan(BridgeService.this, jpeg);
                    res.put("device_id", cfg.deviceId);
                    res.put("purpose", "obstacle");
                    res.put("ts", System.currentTimeMillis());
                    if (jpeg == null) { res.put("ok", false); res.put("obstacle", false); res.put("msg", "无画面"); }
                    HttpUtil.Reply r = HttpUtil.postJson(cfg.baseUrl() + "/api/obstacle_result",
                            res.toString(), 5000);
                    Log.i(TAG, "front scan: " + res + " -> " + r.code);
                } catch (Throwable t) {
                    Log.w(TAG, "scanFrontAndReport: " + t);
                }
            }
        }, "xft-obstacle").start();
    }

    public static void sendEvent(final Context ctx, final String type, final String detail) {
        final Config cfg = Config.load(ctx);
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    JSONObject o = new JSONObject();
                    o.put("device_id", cfg.deviceId);
                    o.put("type", type);
                    o.put("detail", detail);
                    HttpUtil.postJson(cfg.baseUrl() + "/api/event", o.toString(), 3000);
                } catch (Exception ignored) {}
            }
        }, "xft-event").start();
    }

    public static void sendAction(final Context ctx, final String action, final JSONObject args) {
        final Config cfg = Config.load(ctx);
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    JSONObject o = new JSONObject();
                    o.put("device_id", cfg.deviceId);
                    o.put("action", action);
                    if (args != null) {
                        java.util.Iterator<String> it = args.keys();
                        while (it.hasNext()) {
                            String k = it.next();
                            o.put(k, args.get(k));
                        }
                    }
                    HttpUtil.postJson(cfg.baseUrl() + "/api/action", o.toString(), 5000);
                } catch (Exception ignored) {}
            }
        }, "xft-action").start();
    }

    @Override
    public void onDestroy() {
        alive = false;
        running = false;
        talking = false;
        if (networkReceiver != null) {
            try { unregisterReceiver(networkReceiver); } catch (Throwable ignored) {}
            networkReceiver = null;
        }
        if (commandThread != null) {
            try { commandThread.join(1000); } catch (InterruptedException ignored) {}
        }
        if (triggers != null) triggers.stop();
        if (screenGuard != null) screenGuard.interrupt();
        if (audio != null) audio.stop();
        if (voice != null) voice.stop();
        if (camera != null) camera.stop();
        if (player != null) player.stop();
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        instance = null;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
