package com.xiaofangtou.ai;

import android.content.Context;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.util.Log;

import com.k2fsa.sherpa.onnx.FeatureConfig;
import com.k2fsa.sherpa.onnx.GeneratedAudio;
import com.k2fsa.sherpa.onnx.OfflineModelConfig;
import com.k2fsa.sherpa.onnx.OfflineParaformerModelConfig;
import com.k2fsa.sherpa.onnx.OfflineRecognizer;
import com.k2fsa.sherpa.onnx.OfflineRecognizerConfig;
import com.k2fsa.sherpa.onnx.OfflineRecognizerResult;
import com.k2fsa.sherpa.onnx.OfflineStream;
import com.k2fsa.sherpa.onnx.OfflineTts;
import com.k2fsa.sherpa.onnx.OfflineTtsConfig;
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig;
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig;

/** 设备端独立语音引擎（第 34 章）：Paraformer int8 离线 ASR + Piper xiao_ya 22kHz 离线女声 TTS（第 40~44 章）。
 *
 *  模型打包在 APK assets/standalone/，首次启动解压到应用私有目录后以「文件路径」加载
 *  （构造器传入 null AssetManager 即走 sherpa-onnx 的 newFromFile），避免 ARMv7 上
 *  AAsset_getBuffer 直接 mmap 触发 ONNX Runtime 的 SIGBUS 未对齐访问。 */
public class StandaloneVoice {
    private static final String TAG = "XFT.StandaloneVoice";
    private static final String DIR = "standalone/";
    private static final int SAMPLE_RATE = 16000;
    private static final String[] MODEL_FILES = {
            "asr_model.int8.onnx", "asr_tokens.txt",
            "xiaoya.onnx", "xiaoya_lexicon.txt", "xiaoya_tokens.txt",
            "xiaoya_phone.fst", "xiaoya_date.fst", "xiaoya_number.fst"
    };
    /** 旧版端侧 TTS 残留文件；升级后主动删除，避免 1GB 设备私有目录持续膨胀。 */
    private static final String[] LEGACY_FILES = {
            "tts_zh_CN-huayan-x_low.onnx", "tts_aishell3.onnx",
            "tts_lexicon.txt", "tts_tokens.txt",
            "tts_phone.fst", "tts_date.fst", "tts_number.fst",
            "chaowen.onnx", "chaowen_lexicon.txt", "chaowen_tokens.txt",
            "chaowen_phone.fst", "chaowen_date.fst", "chaowen_number.fst"
    };
    /** 第 44 章：离线也要「活泼少女音」，与在线晓伊 (zh-CN-XiaoyiNeural) 风格统一。
     *  EdgeTTS 晓伊是云端模型，断 PC 且无 Wi-Fi 时无法调用；改用 sherpa-onnx
     *  vits-piper-zh_CN-xiao_ya-medium（小雅，22050Hz / medium / 中文女声），
     *  打包结构与 chaowen 完全一致（lexicon + tokens + rule_fsts），可直接替换模型文件。
     *  不做任何变调/重采样：音高、共振峰、音素时长全部保持模型原生，避免第 41 章
     *  「1.45 倍变调 = 卡通音」的问题，同时保留到 11kHz 的完整带宽。 */
    private static final int TTS_SID = 0;
    /** 第 45 章：取消限速，speed=1.0 让模型用原生语速说话。
     *  之前为对齐在线晓伊 4.17 字/秒压到 0.85，实测听感像机器人一字一顿；
     *  用户明确要求「不要限制速度，让模型用自己的声音音速」。
     *  speed 只影响音素时长，不改变基频/共振峰，故音色仍是小雅原生少女声。 */
    private static final float VOICE_SPEED = 1.0f;
    /** 设备端 sherpa 1.12.14 合成幅度比 PC 端 1.12.40 低约 24%；
     *  实机 gain=0.86 时 rms 1798 / peak 14003，调到 1.08 后 rms≈2258 / peak≈17586，
     *  与晓伊 rms 2352 / peak 14652 的响度对齐（peak 仍远低于 32767，不削波）。 */
    private static final float VOICE_GAIN = 1.08f;
    /** 大模型最小字节数；Android 8.1 从 assets 流式读取偶发截断，必须校验避免误用残片。
     *  换模型时统一使用 xiaoya_ 前缀的新文件名，避免与旧版同名文件被尺寸校验误判为合格。 */
    private static long minSize(String name) {
        if (name.startsWith("asr_model")) return 81828675L;
        // fp32 版 63MB：ARMv7 无 int8 硬件加速，int8 量化反而比 fp32 慢 2.6 倍，故沿用 fp32
        if (name.equals("xiaoya.onnx")) return 60000000L;
        if (name.equals("xiaoya_lexicon.txt")) return 2000000L;
        if (name.equals("xiaoya_tokens.txt")) return 400L;
        if (name.endsWith(".fst")) return 50000L;
        return 100L;
    }

    public interface Listener {
        void onUtterance(String text);
    }

    private final Context ctx;
    private final Listener listener;
    private volatile OfflineRecognizer asr;
    private volatile OfflineTts tts;
    private volatile AudioRecord record;
    private volatile boolean running = false;
    private volatile boolean initCanceled = false;
    private volatile boolean paused = false;
    /** 播报结束后的 VAD 恢复保护期，避免扬声器残余回声被误判成用户新指令。 */
    private volatile long resumeAt = 0;
    private Thread listenThread;
    private Thread initThread;
    private volatile String asrStatus = "未加载";
    private volatile String ttsStatus = "未加载";
    private volatile String modelDir = "";

    public StandaloneVoice(Context ctx, Listener listener) {
        this.ctx = ctx;
        this.listener = listener;
    }

    public String asrStatus() { return asrStatus; }
    public String ttsStatus() { return ttsStatus; }
    public boolean asrReady() { return asr != null; }
    public boolean ttsReady() { return tts != null; }

    /** PC 大脑在线 TTS 离线时按需初始化端侧 VITS，仅用于朗读文本（不启动 ASR 拾音）。 */
    public synchronized void ensureTtsOnly() {
        try {
            ensureModelFiles();
            ensureTts();
        } catch (Throwable t) {
            Log.w(TAG, "ensureTtsOnly: " + t);
        }
    }

    /** 把 APK assets 中的模型解压到应用私有目录（幂等，按大小校验）。 */
    private synchronized String ensureModelFiles() throws Exception {
        java.io.File dir = new java.io.File(ctx.getFilesDir(), "standalone");
        if (!dir.exists() && !dir.mkdirs()) throw new Exception("无法创建模型目录");
        for (String name : MODEL_FILES) {
            java.io.File dst = new java.io.File(dir, name);
            long need = minSize(name);
            if (dst.exists() && dst.length() >= need) continue;
            java.io.File tmp = new java.io.File(dir, name + ".tmp");
            java.io.InputStream is = ctx.getAssets().open(DIR + name);
            java.io.FileOutputStream os = new java.io.FileOutputStream(tmp);
            byte[] buf = new byte[65536];
            int n;
            while ((n = is.read(buf)) > 0) os.write(buf, 0, n);
            os.flush();
            os.close();
            is.close();
            if (tmp.length() < need) {
                tmp.delete();
                throw new Exception("模型解压不完整: " + name + " " + tmp.length() + " < " + need);
            }
            if (!tmp.renameTo(dst)) throw new Exception("模型重命名失败: " + name);
            Log.i(TAG, "extracted " + name + " " + dst.length() + " bytes");
        }
        for (String name : LEGACY_FILES) {
            java.io.File old = new java.io.File(dir, name);
            if (old.exists()) { old.delete(); Log.i(TAG, "removed legacy model " + name); }
        }
        modelDir = dir.getAbsolutePath();
        return modelDir;
    }

    /** 后台异步初始化 ASR，避免阻塞服务启动与开机动画。 */
    public void startAsync() {
        if (initThread != null && initThread.isAlive()) return;
        initCanceled = false;
        initThread = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    String dir = ensureModelFiles();
                    if (initCanceled) return;
                    OfflineTts probe = ensureTts();
                    if (initCanceled) return;
                    Log.i(TAG, "TTS preload: " + (probe == null ? "FAILED" : "OK " + probe.sampleRate()));
                    asrStatus = "加载中";
                    OfflineParaformerModelConfig paraformer = new OfflineParaformerModelConfig();
                    paraformer.setModel(dir + "/asr_model.int8.onnx");
                    OfflineModelConfig model = new OfflineModelConfig();
                    model.setParaformer(paraformer);
                    model.setTokens(dir + "/asr_tokens.txt");
                    model.setModelType("paraformer");
                    model.setNumThreads(1);
                    model.setProvider("cpu");
                    FeatureConfig feat = new FeatureConfig(SAMPLE_RATE, 80, 0.0f);
                    OfflineRecognizerConfig cfg = new OfflineRecognizerConfig();
                    cfg.setFeatConfig(feat);
                    cfg.setModelConfig(model);
                    cfg.setDecodingMethod("greedy_search");
                    // null AssetManager -> newFromFile(config)，避开 ARMv7 mmap 未对齐崩溃
                    OfflineRecognizer r = new OfflineRecognizer(null, cfg);
                    if (initCanceled) { try { r.release(); } catch (Exception ignored) {} return; }
                    asr = r;
                    asrStatus = "就绪";
                    Log.i(TAG, "ASR loaded from file: paraformer int8");
                    startListening();
                } catch (Throwable t) {
                    asrStatus = "失败: " + t.getMessage();
                    Log.e(TAG, "ASR load failed: " + t);
                }
            }
        }, "xft-asr-init");
        initThread.setDaemon(true);
        initThread.start();
    }

    private synchronized OfflineTts ensureTts() {
        if (tts != null) return tts;
        try {
            ttsStatus = "加载中";
            String dir = modelDir.isEmpty() ? ensureModelFiles() : modelDir;
            OfflineTtsVitsModelConfig vits = new OfflineTtsVitsModelConfig();
            vits.setModel(dir + "/xiaoya.onnx");
            vits.setLexicon(dir + "/xiaoya_lexicon.txt");
            vits.setTokens(dir + "/xiaoya_tokens.txt");
            vits.setNoiseScale(0.667f);
            vits.setNoiseScaleW(0.8f);
            vits.setLengthScale(1.0f);
            OfflineTtsModelConfig m = new OfflineTtsModelConfig();
            m.setVits(vits);
            m.setNumThreads(1);
            m.setProvider("cpu");
            OfflineTtsConfig cfg = new OfflineTtsConfig();
            cfg.setModel(m);
            cfg.setRuleFsts(dir + "/xiaoya_phone.fst," + dir + "/xiaoya_date.fst,"
                    + dir + "/xiaoya_number.fst");
            cfg.setMaxNumSentences(1);
            OfflineTts engine = new OfflineTts(null, cfg);
            if (initCanceled) { try { engine.release(); } catch (Exception ignored) {} return null; }
            tts = engine;
            ttsStatus = "就绪";
            Log.i(TAG, "TTS loaded from file: piper xiao_ya 22k girl sid=" + TTS_SID
                    + " speed=" + VOICE_SPEED + " gain=" + VOICE_GAIN
                    + ", sampleRate=" + tts.sampleRate());
        } catch (Throwable t) {
            ttsStatus = "失败: " + t.getMessage();
            Log.e(TAG, "TTS load failed: " + t);
        }
        return tts;
    }

    /** 端侧合成原生采样率 PCM16 WAV（22050Hz），供 AudioPlayer 播放并驱动嘴型。
     *  不做变调、不做重采样：只按 VOICE_GAIN 做一次音量对齐，音色=小雅模型原生少女/女声。 */
    public byte[] synthesize(String text) {
        if (text == null || text.trim().isEmpty()) return null;
        OfflineTts engine = ensureTts();
        if (engine == null) return null;
        try {
            GeneratedAudio audio = engine.generate(text.trim(), TTS_SID, VOICE_SPEED);
            if (audio == null || audio.getSamples() == null || audio.getSamples().length == 0) return null;
            float[] src = audio.getSamples();
            float[] pcm = new float[src.length];
            for (int i = 0; i < src.length; i++) pcm[i] = src[i] * VOICE_GAIN;
            return toWav(pcm, engine.sampleRate());
        } catch (Throwable t) {
            Log.e(TAG, "synthesize: " + t);
            return null;
        }
    }

    private static byte[] toWav(float[] samples, int rate) {
        int n = samples.length;
        byte[] out = new byte[44 + n * 2];
        putAscii(out, 0, "RIFF");
        putLe32(out, 4, 36 + n * 2);
        putAscii(out, 8, "WAVE");
        putAscii(out, 12, "fmt ");
        putLe32(out, 16, 16);
        putLe16(out, 20, 1);
        putLe16(out, 22, 1);
        putLe32(out, 24, rate);
        putLe32(out, 28, rate * 2);
        putLe16(out, 32, 2);
        putLe16(out, 34, 16);
        putAscii(out, 36, "data");
        putLe32(out, 40, n * 2);
        for (int i = 0; i < n; i++) {
            // 必须先限幅再整体乘 32767 后 cast；写成 (int) Math.max(...) * 32767 会先把
            // -1~1 的浮点幅度截断成 0，导致整段 PCM 全静音（端侧「有日志没声音」根因）。
            int s = (int) (Math.max(-1f, Math.min(1f, samples[i])) * 32767);
            out[44 + i * 2] = (byte) (s & 0xff);
            out[44 + i * 2 + 1] = (byte) ((s >> 8) & 0xff);
        }
        return out;
    }

    private static void putAscii(byte[] b, int off, String s) {
        for (int i = 0; i < s.length(); i++) b[off + i] = (byte) s.charAt(i);
    }
    private static void putLe16(byte[] b, int off, int v) {
        b[off] = (byte) (v & 0xff); b[off + 1] = (byte) ((v >> 8) & 0xff);
    }
    private static void putLe32(byte[] b, int off, int v) {
        b[off] = (byte) (v & 0xff); b[off + 1] = (byte) ((v >> 8) & 0xff);
        b[off + 2] = (byte) ((v >> 16) & 0xff); b[off + 3] = (byte) ((v >> 24) & 0xff);
    }

    /** 播报期间必须真正停止录音（不只是丢弃采样）：
     *  MT8167S 的音频 HAL 在 AudioRecord 活跃时会让 STREAM_MUSIC 播放轨无法激活，
     *  AudioTrack.getPlaybackHeadPosition() 不前进、口型电平恒 0，端侧 TTS 写入的数据全部丢弃。
     *  因此 speakStandalone() 的暂停/恢复要落到 AudioRecord.stop()/startRecording()。 */
    public void setPaused(boolean p) {
        paused = p;
        if (p) {
            suspendRecording();
        } else {
            resumeAt = System.currentTimeMillis() + 700;
            resumeRecording();
        }
    }

    private synchronized void suspendRecording() {
        AudioRecord rec = record;
        if (rec != null) {
            try { rec.stop(); Log.i(TAG, "recording suspended for playback"); }
            catch (Throwable t) { Log.w(TAG, "suspend recording: " + t); }
        }
    }

    private synchronized void resumeRecording() {
        AudioRecord rec = record;
        if (rec != null && running && !paused) {
            try { rec.startRecording(); Log.i(TAG, "recording resumed"); }
            catch (Throwable t) { Log.w(TAG, "resume recording: " + t); }
        }
    }

    /** 能量 VAD + 离线识别循环：0.7s 静音断句，最长 12s。 */
    private void startListening() {
        if (listenThread != null && listenThread.isAlive()) return;
        int min = AudioRecord.getMinBufferSize(SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        int block = SAMPLE_RATE * 100 / 1000 * 2;  // 100ms
        int buf = Math.max(min, block * 4);
        try {
            record = new AudioRecord(MediaRecorder.AudioSource.MIC, SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, buf);
            if (record.getState() != AudioRecord.STATE_INITIALIZED) {
                asrStatus = "麦克风初始化失败";
                return;
            }
        } catch (Throwable t) {
            asrStatus = "麦克风异常: " + t.getMessage();
            return;
        }
        running = true;
        final AudioRecord rec = record;
        listenThread = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    rec.startRecording();
                    byte[] data = new byte[block];
                    java.io.ByteArrayOutputStream utter = new java.io.ByteArrayOutputStream();
                    double noise = 120.0;   // 自适应底噪 RMS
                    boolean speaking = false;
                    int silenceBlocks = 0;
                    int maxBlocks = 120;    // 12s
                    int blocks = 0;
                    while (running) {
                        int n = rec.read(data, 0, data.length);
                        if (n <= 0) { Thread.sleep(20); continue; }
                        if (paused || System.currentTimeMillis() < resumeAt) {
                            utter.reset(); speaking = false; silenceBlocks = 0; continue;
                        }
                        double rms = rms(data, n);
                        if (!speaking) {
                            noise = noise * 0.98 + rms * 0.02;
                            if (rms > Math.max(noise * 2.6, 260.0)) {
                                speaking = true;
                                silenceBlocks = 0;
                                blocks = 0;
                                utter.reset();
                                utter.write(data, 0, n);
                                BridgeService.state = "LISTENING";
                            }
                        } else {
                            utter.write(data, 0, n);
                            blocks++;
                            if (rms > Math.max(noise * 1.8, 180.0)) {
                                silenceBlocks = 0;
                            } else {
                                silenceBlocks++;
                            }
                            if (silenceBlocks >= 7 || blocks >= maxBlocks) {
                                speaking = false;
                                byte[] pcm = utter.toByteArray();
                                utter.reset();
                                if (pcm.length >= SAMPLE_RATE) { // 至少 0.5s 语音
                                    recognize(pcm);
                                }
                                BridgeService.state = "IDLE";
                            }
                        }
                    }
                } catch (Throwable t) {
                    Log.e(TAG, "listen loop: " + t);
                    asrStatus = "拾音异常";
                } finally {
                    try { rec.stop(); rec.release(); } catch (Exception ignored) {}
                    running = false;
                }
            }
        }, "xft-vad");
        listenThread.setDaemon(true);
        listenThread.start();
        Log.i(TAG, "local VAD listening started");
    }

    private void recognize(final byte[] pcm) {
        OfflineRecognizer r = asr;
        if (r == null) return;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    float[] samples = new float[pcm.length / 2];
                    for (int i = 0; i < samples.length; i++) {
                        int s = (pcm[i * 2] & 0xff) | ((pcm[i * 2 + 1] & 0xff) << 8);
                        if (s >= 32768) s -= 65536;
                        samples[i] = s / 32768.0f;
                    }
                    OfflineStream stream = r.createStream();
                    try {
                        stream.acceptWaveform(samples, SAMPLE_RATE);
                        r.decode(stream);
                        OfflineRecognizerResult res = r.getResult(stream);
                        String text = res == null ? "" : res.getText().trim();
                        Log.i(TAG, "local ASR: " + text);
                        if (!text.isEmpty() && listener != null) listener.onUtterance(text);
                    } finally {
                        stream.release();
                    }
                } catch (Throwable t) {
                    Log.e(TAG, "recognize: " + t);
                }
            }
        }, "xft-asr").start();
    }

    private static double rms(byte[] b, int n) {
        double sum = 0;
        int count = 0;
        for (int i = 0; i + 1 < n; i += 2) {
            int s = (b[i] & 0xff) | ((b[i + 1] & 0xff) << 8);
            if (s >= 32768) s -= 65536;
            sum += (double) s * s;
            count++;
        }
        return count == 0 ? 0 : Math.sqrt(sum / count);
    }

    /** 切回 PC 大脑：只停端侧拾音与 ASR，保留已预热的端侧 TTS，下次拔线立刻可发声。 */
    public void stopAsrOnly() {
        initCanceled = true;
        running = false;
        if (record != null) {
            try { record.stop(); record.release(); } catch (Exception ignored) {}
            record = null;
        }
        if (listenThread != null) {
            try { listenThread.join(1000); } catch (InterruptedException ignored) {}
            listenThread = null;
        }
        if (asr != null) { try { asr.release(); } catch (Exception ignored) {} asr = null; }
        asrStatus = "未加载";
        paused = false;
    }

    public void stop() {
        running = false;
        initCanceled = true;
        if (record != null) {
            try { record.stop(); record.release(); } catch (Exception ignored) {}
            record = null;
        }
        if (listenThread != null) {
            try { listenThread.join(1000); } catch (InterruptedException ignored) {}
        }
        if (asr != null) { try { asr.release(); } catch (Exception ignored) {} asr = null; }
        if (tts != null) { try { tts.release(); } catch (Exception ignored) {} tts = null; }
        asrStatus = "已停止";
        ttsStatus = "已停止";
    }
}
