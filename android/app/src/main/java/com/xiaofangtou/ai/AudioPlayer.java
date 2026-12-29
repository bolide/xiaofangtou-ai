package com.xiaofangtou.ai;

import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.util.Log;

/** 喇叭播放：解析 16kHz 单声道 PCM16 WAV 并通过 AudioTrack 输出。
 *
 *  第 26 章：在播放循环里按 AudioTrack 播放头位置回读「刚播出的那一段」PCM，
 *  计算短时 RMS 并自适应归一化，输出 0~1 的口型幅度给 LevelListener，
 *  供 FaceView 做真正的音频驱动嘴型同步（不是定时乱张嘴）。 */
public class AudioPlayer {
    private static final String TAG = "XFT.Player";

    /** 口型幅度回调：0 = 静音闭嘴，1 = 最大开口。约 30ms 一次。 */
    public interface LevelListener {
        void onLevel(float level);
    }

    private AudioTrack track;
    /** 当前 AudioTrack 的采样率；在线 TTS 为 16kHz，端侧 chaowen 原生为 22050Hz（第 42 章）。 */
    private volatile int trackRate = 16000;
    private final LevelListener listener;
    private volatile boolean playing = false;
    private volatile boolean sampling = false;
    private Thread levelThread;
    private volatile float smoothed = 0f;   // 带峰值保持的平滑幅度
    private volatile float peak = 0.05f;   // 自适应峰值（跟随本句语音的整体音量）
    /** 已写入 AudioTrack 的帧数。MTK 的 getPlaybackHeadPosition() 在 write 期间恒为 0，
     *  播完才跳到末尾，无法驱动口型，因此改用写入进度作为口型采样游标。 */
    private volatile int sampledHead = 0;

    public AudioPlayer() { this(null); }

    public AudioPlayer(LevelListener l) {
        listener = l;
        ensureTrack(16000);
    }

    /** 按 WAV 采样率复用/重建 AudioTrack。
     *  在线 EdgeTTS 统一转成 16kHz；第 42 章起端侧 chaowen 直接以 22050Hz 原生播放，
     *  省掉下采样，保住 8–11kHz 高频与模型原生音素时长。 */
    private synchronized AudioTrack ensureTrack(int rate) {
        if (rate < 8000 || rate > 48000) rate = 16000;
        if (track != null && trackRate == rate) return track;
        if (track != null) {
            try { track.pause(); track.flush(); track.release(); } catch (Exception ignored) {}
        }
        int min = AudioTrack.getMinBufferSize(rate,
                AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
        track = new AudioTrack(AudioManager.STREAM_MUSIC, rate,
                AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT,
                Math.max(min, rate), AudioTrack.MODE_STREAM);
        trackRate = rate;
        Log.i(TAG, "AudioTrack rate=" + rate + " state=" + track.getState());
        return track;
    }

    private void emit(float v) {
        smoothed = v;
        if (listener != null) listener.onLevel(v);
    }

    public synchronized void playWav(byte[] wav) {
        byte[] pcm = extractPcm(wav);
        if (pcm == null || pcm.length < 44) {
            Log.w(TAG, "无效 WAV 数据: raw=" + (wav == null ? 0 : wav.length)
                    + " pcm=" + (pcm == null ? 0 : pcm.length));
            return;
        }
        int rate = wavRate(wav);
        AudioTrack t = ensureTrack(rate);
        Log.i(TAG, "播放 PCM: " + pcm.length + " 字节 rate=" + rate);
        stop();
        emit(0f);
        peak = 0.05f;
        sampledHead = 0;
        // track.write(byte[]) 在 MODE_STREAM 下会阻塞到整段音频几乎播完，
        // 因此口型采样必须由独立线程在写入期间按播放头持续进行。
        startSampling(pcm);
        try {
            if (t.getState() != AudioTrack.STATE_INITIALIZED) return;
            playing = true;
            t.play();
            // 分块写入：MT8167S 的 AudioTrack.write(byte[]) 会整段阻塞，期间
            // getPlaybackHeadPosition() 不前进，口型采样线程只能读到 0（嘴不动）。
            // 每次 50ms PCM，让播放头随真实播放逐步推进，嘴型才能跟随语音。
            int chunk = (rate / 20) * 2;   // 50ms 单声道 PCM16 字节数
            int off = 0;
            while (playing && off < pcm.length) {
                int n = Math.min(chunk, pcm.length - off);
                int w = t.write(pcm, off, n);
                if (w <= 0) break;
                off += w;
                sampledHead = off / 2;
            }
            int totalFrames = pcm.length / 2;
            long deadline = System.currentTimeMillis() + pcm.length * 1000L / (rate * 2) + 1500;
            while (playing && t.getPlaybackHeadPosition() < totalFrames
                    && System.currentTimeMillis() < deadline) {
                Thread.sleep(30);
            }
            Log.i(TAG, "playback head=" + t.getPlaybackHeadPosition() + "/" + totalFrames
                    + " playState=" + t.getPlayState());
            playing = false;
            t.pause();
            t.flush();
        } catch (Exception e) {
            Log.w(TAG, "播放失败: " + e);
            playing = false;
        } finally {
            stopSampling();
            emit(0f);       // 播完/异常一律回到闭嘴，绝不留一张张嘴脸
        }
    }

    private void startSampling(final byte[] pcm) {
        sampling = true;
        levelThread = new Thread(new Runnable() {
            @Override public void run() {
                int tick = 0;
                while (sampling) {
                    try {
                        float v = levelAt(pcm, sampledHead);
                        emit(v);
                        if (++tick % 12 == 0) Log.i(TAG, "lip level=" + v);
                    } catch (Throwable ignored) {}
                    try { Thread.sleep(25); } catch (InterruptedException e) { break; }
                }
            }
        }, "xft-lipsync");
        levelThread.setDaemon(true);
        levelThread.start();
    }

    private void stopSampling() {
        sampling = false;
        Thread t = levelThread;
        levelThread = null;
        if (t != null) t.interrupt();
    }

    /** 取播放头之前 25ms 的 PCM 计算 RMS → 自适应归一化 → 短峰值保持。 */
    private float levelAt(byte[] pcm, int head) {
        int frames = pcm.length / 2;
        int end = Math.max(0, Math.min(head, frames));
        int start = Math.max(0, end - trackRate / 40);  // 25ms 窗口，随采样率自适应
        if (end - start < 40) return 0f;
        double sum = 0;
        int n = 0;
        for (int i = start; i < end; i += 2) {       // 隔点采样，减少 CPU 占用
            int off = i * 2;
            if (off + 1 >= pcm.length) break;
            int s = (short) ((pcm[off] & 0xff) | ((pcm[off + 1] & 0xff) << 8));
            double v = s / 32768.0;
            sum += v * v;
            n++;
        }
        if (n == 0) return 0f;
        float rms = (float) Math.sqrt(sum / n);
        peak = Math.max(rms, peak * 0.996f);         // 峰值缓慢回落，适应不同句子音量
        // 平方根压缩：语音动态范围很大，线性归一化会让绝大多数音节挤在低档
        float norm = (float) Math.sqrt(Math.min(1f, rms / Math.max(peak, 0.035f)));
        float held = Math.max(norm, smoothed * 0.85f); // 峰值保持，避免 40ms UI 轮询漏掉音节
        if (held < 0.06f) held = 0f;                 // 静音间隙明确闭嘴
        return Math.min(1f, held);
    }

    public synchronized void stop() {
        playing = false;
        stopSampling();
        emit(0f);
        try {
            track.pause();
            track.flush();
        } catch (Exception ignored) {}
    }

    public boolean isPlaying() {
        return playing;
    }

    public float getLevel() {
        return smoothed;
    }

    /** 从 fmt chunk 读采样率；无 WAV 头（裸 PCM）时默认 16kHz，保持旧行为。 */
    private static int wavRate(byte[] wav) {
        try {
            if (wav == null || wav.length < 44) return 16000;
            if (!"RIFF".equals(new String(wav, 0, 4, "US-ASCII"))) return 16000;
            int off = 12;
            while (off + 8 <= wav.length) {
                String id = new String(wav, off, 4, "US-ASCII");
                int len = leInt(wav, off + 4);
                if (len < 0 || len > wav.length) break;
                int dataOff = off + 8;
                if ("fmt ".equals(id) && dataOff + 8 <= wav.length) {
                    int r = leInt(wav, dataOff + 4);
                    if (r >= 8000 && r <= 48000) return r;
                    return 16000;
                }
                off = dataOff + len + (len & 1);
            }
            return 16000;
        } catch (Exception e) {
            return 16000;
        }
    }

    private static byte[] extractPcm(byte[] wav) {
        try {
            if (wav == null || wav.length < 44) return null;
            if (!"RIFF".equals(new String(wav, 0, 4, "US-ASCII"))) return wav;
            int off = 12;
            while (off + 8 <= wav.length) {
                String id = new String(wav, off, 4, "US-ASCII");
                int len = leInt(wav, off + 4);
                if (len < 0 || len > wav.length) break;
                int dataOff = off + 8;
                if ("data".equals(id)) {
                    int size = Math.min(len, wav.length - dataOff);
                    if (size < 44) return null;
                    byte[] pcm = new byte[size];
                    System.arraycopy(wav, dataOff, pcm, 0, size);
                    return pcm;
                }
                off = dataOff + len + (len & 1);
            }
            return null;
        } catch (Exception e) {
            return null;
        }
    }

    private static int leInt(byte[] b, int off) {
        return (b[off] & 0xff) | ((b[off + 1] & 0xff) << 8)
                | ((b[off + 2] & 0xff) << 16) | ((b[off + 3] & 0xff) << 24);
    }
}
