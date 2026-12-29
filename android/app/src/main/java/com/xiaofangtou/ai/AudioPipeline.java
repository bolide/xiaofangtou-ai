package com.xiaofangtou.ai;

import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.util.Log;

import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;

/** 麦克风采集：16kHz 单声道 PCM16，按块上传大脑做 VAD + ASR。
 *
 *  第 47 章：采集线程与上传线程解耦。原实现在采集线程里同步 POST 每个 200ms 块，
 *  USB 回环 RTT 可忽略，但走 Wi-Fi 连 LAN 大脑时每块多出 10~30ms（抖动时更多），
 *  采集周期变成 200ms+RTT，长时间累积会让音频流逐渐滞后、断续，表现为对话卡顿。
 *  现在采集线程只负责 read 并把块放入有界队列，上传线程独立串行 POST；
 *  队列满时丢最旧块（最多缓存 1.6s），宁可少几块也不让采集被网络拖慢。 */
public class AudioPipeline {
    private static final String TAG = "XFT.Audio";
    private final Config cfg;
    private Thread thread;
    private Thread uploadThread;
    private AudioRecord record;
    private volatile boolean running = false;
    private volatile boolean paused = false;
    private volatile int generation = 0;  // 每代录音线程独立，restart 后旧线程立即退出
    private volatile ArrayBlockingQueue<byte[]> queue;

    public AudioPipeline(Config cfg) {
        this.cfg = cfg;
    }

    public void setPaused(boolean paused) {
        this.paused = paused;
    }

    public void start() {
        if (running) return;
        int minBuf = AudioRecord.getMinBufferSize(cfg.sampleRate,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        int chunk = cfg.sampleRate * cfg.chunkMs / 1000 * 2;
        int bufSize = Math.max(minBuf, chunk * 4);
        try {
            record = new AudioRecord(MediaRecorder.AudioSource.MIC, cfg.sampleRate,
                    AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, bufSize);
            if (record.getState() != AudioRecord.STATE_INITIALIZED) {
                Log.w(TAG, "AudioRecord 初始化失败");
                return;
            }
        } catch (Exception e) {
            Log.w(TAG, "AudioRecord 异常: " + e);
            return;
        }
        running = true;
        final int gen = ++generation;
        final int block = chunk;
        final AudioRecord rec = record;
        final ArrayBlockingQueue<byte[]> q = new ArrayBlockingQueue<byte[]>(8);
        queue = q;
        thread = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    rec.startRecording();
                    while (running && gen == generation) {
                        try {
                            if (paused) {
                                Thread.sleep(40);
                                continue;
                            }
                            byte[] data = new byte[block];
                            int n = rec.read(data, 0, data.length);
                            if (n > 0) {
                                if (!q.offer(data)) {
                                    q.poll();       // 队列积压 = 网络跟不上，丢最旧保持实时
                                    q.offer(data);
                                }
                            } else if (n < 0) {
                                Log.w(TAG, "AudioRecord.read=" + n + "，重试");
                                Thread.sleep(200);
                            }
                        } catch (Throwable t) {
                            // 大脑重启 / USB 重连 / 网络抖动都不允许终止录音线程
                            Log.w(TAG, "音频块异常: " + t);
                            try { Thread.sleep(200); } catch (InterruptedException ignored) {}
                        }
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "音频线程异常: " + t);
                } finally {
                    try { rec.stop(); } catch (Exception ignored) {}
                    rec.release();
                    if (gen == generation) running = false;
                    Log.i(TAG, "audio pipeline stopped gen=" + gen);
                }
            }
        }, "xft-audio");
        uploadThread = new Thread(new Runnable() {
            @Override public void run() {
                while (running && gen == generation) {
                    try {
                        byte[] data = q.poll(300, TimeUnit.MILLISECONDS);
                        if (data == null) continue;
                        if (paused) continue;   // 播报期间不上传，避免把喇叭回声送进 VAD
                        HttpUtil.postBytes(cfg.baseUrl() + "/api/audio?device_id=" + cfg.deviceId,
                                data, "audio/x-pcm; rate=16000; channels=1; bits=16", 1200);
                    } catch (InterruptedException e) {
                        break;
                    } catch (Throwable t) {
                        Log.w(TAG, "音频上传异常: " + t);
                    }
                }
                Log.i(TAG, "audio upload stopped gen=" + gen);
            }
        }, "xft-audio-upload");
        thread.setDaemon(true);
        uploadThread.setDaemon(true);
        thread.start();
        uploadThread.start();
        Log.i(TAG, "audio pipeline started, chunk=" + block + " (capture/upload decoupled)");
    }

    public boolean isAlive() {
        return running && thread != null && thread.isAlive()
                && uploadThread != null && uploadThread.isAlive();
    }

    public void restart() {
        Log.i(TAG, "restarting audio pipeline");
        stop();
        try { Thread.sleep(300); } catch (InterruptedException ignored) {}
        start();
    }

    public void stop() {
        running = false;
        generation++;
        if (thread != null) {
            try { thread.join(1200); } catch (InterruptedException ignored) {}
        }
        if (uploadThread != null) {
            try { uploadThread.join(1200); } catch (InterruptedException ignored) {}
        }
        if (queue != null) queue.clear();
    }
}
