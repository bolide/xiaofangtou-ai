package com.xiaofangtou.ai;

import android.content.Context;
import android.content.SharedPreferences;

/** 设备端配置：既保存在 SharedPreferences，也可通过 /api/settings 同步给大脑做热更新。 */
public class Config {
    private static final String PREF = "xft_bridge";
    /** 本地大脑固定走 USB 回环(adb reverse tcp:8765)，局域网 IP 会随 DHCP 变化，不使用。 */
    public static final String LOOPBACK = "127.0.0.1";
    public String brainHost = LOOPBACK;
    public String brainHostWifi = LOOPBACK;  // 兼容旧 SharedPreferences 字段；已停用局域网 failover
    /** USB 回环大脑端口（持久配置）；brainPort 是「当前生效端口」，切 LAN 大脑时会临时变。 */
    public int usbBrainPort = 8765;
    public int brainPort = 8765;

    /** 第 45 章：局域网大脑（PC 大脑部署到静态 IP 服务器 192.168.1.200）。
     *  与 brainHost 分开：brainHost 仍恒为 USB 回环（normalizeHost 会把局域网 IP 收敛掉），
     *  局域网地址只在内存中作为「当前生效大脑」临时赋给 brainHost，不写回 SharedPreferences。
     *  lan_brain_* 可由 root 写入 XML 覆盖，便于换服务器而不重打包 APK。 */
    public static final String DEFAULT_LAN_HOST = "192.168.1.200";
    public String lanBrainHost = DEFAULT_LAN_HOST;
    public int lanBrainPort = 8765;
    public boolean lanBrainEnabled = true;
    public String deviceId = "xiaofangtou-01";
    public int sampleRate = 16000;
    public int chunkMs = 200;
    public float cameraFpsIdle = 1.0f;
    public float cameraFpsActive = 3.0f;
    public boolean continuousAudio = true;

    // 独立运行模式（第 34 章）：auto=USB大脑优先，断开自动切端侧；local=强制端侧离线；wifi=强制端侧+Wi-Fi直连
    public String runMode = "auto";
    public boolean localAsrEnabled = true;
    public boolean localTtsEnabled = true;

    // 远程大模型（与设备端小模型并行）
    public boolean remoteLlmEnabled = true;
    public String llmApiBase = "https://api.deepseek.com";
    public String llmApiKey = "";
    public String llmModel = "deepseek-flash";
    public boolean localModelEnabled = true;

    // 主动触发器
    public boolean triggerWake = true;
    public boolean requireWakeWord = false;   // true=必须先喊唤醒词；false=说话即交流
    public boolean triggerProximity = true;
    public boolean triggerTimer = true;
    public String wakeWord = "小方头";
    public int proximityIntervalS = 6;
    public float proximityMinArea = 0.16f;

    /** 局域网私有地址会随路由器 DHCP 变化而失效，统一收敛到 USB 回环；自定义域名/公网地址保留。 */
    public static String normalizeHost(String h) {
        if (h == null) return LOOPBACK;
        h = h.trim();
        if (h.length() == 0 || LOOPBACK.equals(h) || "localhost".equals(h)) return LOOPBACK;
        String[] p = h.split("\\.");
        if (p.length == 4) {
            try {
                int a = Integer.parseInt(p[0]);
                int b = Integer.parseInt(p[1]);
                if (a == 10 || (a == 192 && b == 168) || (a == 172 && b >= 16 && b <= 31)) {
                    return LOOPBACK;
                }
            } catch (NumberFormatException ignored) {}
        }
        return h;
    }

    public static Config load(Context ctx) {
        SharedPreferences sp = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE);
        Config c = new Config();
        c.brainHost = normalizeHost(sp.getString("brain_host", c.brainHost));
        c.brainHostWifi = normalizeHost(sp.getString("brain_host_wifi", c.brainHostWifi));
        c.usbBrainPort = sp.getInt("brain_port", c.usbBrainPort);
        c.brainPort = c.usbBrainPort;
        c.lanBrainHost = sp.getString("lan_brain_host", c.lanBrainHost).trim();
        c.lanBrainPort = sp.getInt("lan_brain_port", c.lanBrainPort);
        c.lanBrainEnabled = sp.getBoolean("lan_brain_enabled", c.lanBrainEnabled);
        c.deviceId = sp.getString("device_id", c.deviceId);
        c.sampleRate = sp.getInt("sample_rate", c.sampleRate);
        c.chunkMs = sp.getInt("chunk_ms", c.chunkMs);
        c.cameraFpsIdle = sp.getFloat("camera_fps_idle", c.cameraFpsIdle);
        c.cameraFpsActive = sp.getFloat("camera_fps_active", c.cameraFpsActive);
        c.continuousAudio = sp.getBoolean("continuous_audio", c.continuousAudio);
        c.runMode = sp.getString("run_mode", c.runMode);
        c.localAsrEnabled = sp.getBoolean("local_asr_enabled", c.localAsrEnabled);
        c.localTtsEnabled = sp.getBoolean("local_tts_enabled", c.localTtsEnabled);
        c.remoteLlmEnabled = sp.getBoolean("remote_llm_enabled", c.remoteLlmEnabled);
        c.llmApiBase = sp.getString("llm_api_base", c.llmApiBase);
        c.llmApiKey = sp.getString("llm_api_key", c.llmApiKey);
        c.llmModel = sp.getString("llm_model", c.llmModel);
        c.localModelEnabled = sp.getBoolean("local_model_enabled", c.localModelEnabled);
        c.triggerWake = sp.getBoolean("trigger_wake", c.triggerWake);
        c.requireWakeWord = sp.getBoolean("require_wake_word", c.requireWakeWord);
        c.triggerProximity = sp.getBoolean("trigger_proximity", c.triggerProximity);
        c.triggerTimer = sp.getBoolean("trigger_timer", c.triggerTimer);
        c.wakeWord = sp.getString("wake_word", c.wakeWord);
        c.proximityIntervalS = sp.getInt("proximity_interval_s", c.proximityIntervalS);
        c.proximityMinArea = sp.getFloat("proximity_min_area", c.proximityMinArea);
        android.util.Log.i("XFT.Config", "load keys=" + sp.getAll().keySet()
                + " runMode=" + c.runMode + " remote=" + c.remoteLlmEnabled
                + " lan=" + c.lanBrainHost + ":" + c.lanBrainPort + "/" + c.lanBrainEnabled
                + " keyLen=" + c.llmApiKey.length());
        return c;
    }

    public void save(Context ctx) {
        ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE).edit()
                .putString("brain_host", normalizeHost(brainHost))
                .putString("brain_host_wifi", normalizeHost(brainHostWifi))
                .putInt("brain_port", usbBrainPort)
                .putString("lan_brain_host", lanBrainHost)
                .putInt("lan_brain_port", lanBrainPort)
                .putBoolean("lan_brain_enabled", lanBrainEnabled)
                .putString("device_id", deviceId)
                .putInt("sample_rate", sampleRate)
                .putInt("chunk_ms", chunkMs)
                .putFloat("camera_fps_idle", cameraFpsIdle)
                .putFloat("camera_fps_active", cameraFpsActive)
                .putBoolean("continuous_audio", continuousAudio)
                .putString("run_mode", runMode)
                .putBoolean("local_asr_enabled", localAsrEnabled)
                .putBoolean("local_tts_enabled", localTtsEnabled)
                .putBoolean("remote_llm_enabled", remoteLlmEnabled)
                .putString("llm_api_base", llmApiBase)
                .putString("llm_api_key", llmApiKey)
                .putString("llm_model", llmModel)
                .putBoolean("local_model_enabled", localModelEnabled)
                .putBoolean("trigger_wake", triggerWake)
                .putBoolean("require_wake_word", requireWakeWord)
                .putBoolean("trigger_proximity", triggerProximity)
                .putBoolean("trigger_timer", triggerTimer)
                .putString("wake_word", wakeWord)
                .putInt("proximity_interval_s", proximityIntervalS)
                .putFloat("proximity_min_area", proximityMinArea)
                .apply();
    }

    public String baseUrl() {
        return "http://" + brainHost + ":" + brainPort;
    }

    /** 局域网 IP 会变，已停用 Wi-Fi 直连 failover；只在 USB 回环上重试并记住回环地址。
     *  只写回环地址两个字段，避免用旧内存配置整体覆写 root/配置页写入的密钥与运行模式。 */
    public String failoverHost(Context ctx) {
        brainHost = LOOPBACK;
        brainHostWifi = LOOPBACK;
        brainPort = usbBrainPort;
        ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE).edit()
                .putString("brain_host", LOOPBACK)
                .putString("brain_host_wifi", LOOPBACK)
                .apply();
        return brainHost;
    }

    /** 同步到大脑的配置（不含大脑地址本身）。 */
    public String toJson() {
        try {
            org.json.JSONObject o = new org.json.JSONObject();
            o.put("remote_llm_enabled", remoteLlmEnabled);
            o.put("llm_api_base", llmApiBase);
            o.put("llm_api_key", llmApiKey);
            o.put("llm_model", llmModel);
            o.put("local_model_enabled", localModelEnabled);
            o.put("trigger_wake", triggerWake);
            o.put("require_wake_word", requireWakeWord);
            o.put("trigger_proximity", triggerProximity);
            o.put("trigger_timer", triggerTimer);
            o.put("wake_word", wakeWord);
            o.put("device_id", deviceId);
            return o.toString();
        } catch (Exception e) {
            return "{}";
        }
    }
}
