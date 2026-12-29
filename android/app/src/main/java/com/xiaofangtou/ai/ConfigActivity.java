package com.xiaofangtou.ai;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

/** 科技感配置页：远程大模型接入、并行小模型、主动触发器、能力清单。 */
public class ConfigActivity extends Activity {
    private EditText hostEdit, apiBaseEdit, apiKeyEdit, modelEdit, wakeWordEdit;
    private Spinner runModeSpin;
    private static final String[] MODE_LABELS = {"自动（PC > 局域网大脑 > Wi-Fi DeepSeek > 本地模型）", "强制纯本地模型（不连PC/不用云端）", "强制本机 + Wi-Fi DeepSeek（不回PC）"};
    private static final String[] MODE_VALUES = {"auto", "local", "wifi"};
    private CheckBox llmEnabled, localEnabled, wakeTrigger, requireWakeWord, proximityTrigger, timerTrigger;
    private TextView cfgStatus, capsText, llmHint;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_config);
        hostEdit = findViewById(R.id.hostEdit);
        apiBaseEdit = findViewById(R.id.apiBaseEdit);
        apiKeyEdit = findViewById(R.id.apiKeyEdit);
        modelEdit = findViewById(R.id.modelEdit);
        wakeWordEdit = findViewById(R.id.wakeWordEdit);
        runModeSpin = findViewById(R.id.runModeSpin);
        ArrayAdapter<String> adapter = new ArrayAdapter<String>(this,
                android.R.layout.simple_spinner_item, MODE_LABELS);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        runModeSpin.setAdapter(adapter);
        llmEnabled = findViewById(R.id.llmEnabled);
        localEnabled = findViewById(R.id.localEnabled);
        wakeTrigger = findViewById(R.id.wakeTrigger);
        requireWakeWord = findViewById(R.id.requireWakeWord);
        proximityTrigger = findViewById(R.id.proximityTrigger);
        timerTrigger = findViewById(R.id.timerTrigger);
        cfgStatus = findViewById(R.id.cfgStatus);
        capsText = findViewById(R.id.capsText);
        llmHint = findViewById(R.id.llmHint);

        Config cfg = Config.load(this);
        for (int i = 0; i < MODE_VALUES.length; i++) {
            if (MODE_VALUES[i].equals(cfg.runMode)) { runModeSpin.setSelection(i); break; }
        }
        hostEdit.setText(cfg.brainHost + ":" + cfg.brainPort);
        apiBaseEdit.setText(cfg.llmApiBase);
        apiKeyEdit.setText(cfg.llmApiKey);
        modelEdit.setText(cfg.llmModel);
        wakeWordEdit.setText(cfg.wakeWord);
        llmEnabled.setChecked(cfg.remoteLlmEnabled);
        localEnabled.setChecked(cfg.localModelEnabled);
        wakeTrigger.setChecked(cfg.triggerWake);
        requireWakeWord.setChecked(cfg.requireWakeWord);
        proximityTrigger.setChecked(cfg.triggerProximity);
        timerTrigger.setChecked(cfg.triggerTimer);

        findViewById(R.id.backBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        findViewById(R.id.saveBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { save(); }
        });
        findViewById(R.id.testBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { testLink(); }
        });
        findViewById(R.id.capsBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { loadCaps(); }
        });
        findViewById(R.id.timersBtn).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { loadTimers(); }
        });
        loadCaps();
        testLink();
    }

    private void collect(Config cfg) {
        String s = hostEdit.getText().toString().trim();
        String[] parts = s.split(":");
        if (parts.length == 2) {
            cfg.brainHost = parts[0];
            try { cfg.brainPort = Integer.parseInt(parts[1]); } catch (Exception ignored) {}
        } else if (parts.length == 1 && parts[0].length() > 0) {
            cfg.brainHost = parts[0];
        }
        // 局域网 IP 会随 DHCP 变化，统一收敛到 USB 回环；配置页显示规范化后的地址
        cfg.brainHost = Config.normalizeHost(cfg.brainHost);
        cfg.brainHostWifi = Config.normalizeHost(cfg.brainHostWifi);
        hostEdit.setText(cfg.brainHost + ":" + cfg.brainPort);
        cfg.runMode = MODE_VALUES[Math.max(0, Math.min(MODE_VALUES.length - 1,
                runModeSpin.getSelectedItemPosition()))];
        cfg.llmApiBase = apiBaseEdit.getText().toString().trim();
        cfg.llmApiKey = apiKeyEdit.getText().toString().trim();
        cfg.llmModel = modelEdit.getText().toString().trim();
        cfg.wakeWord = wakeWordEdit.getText().toString().trim();
        if (cfg.wakeWord.length() == 0) cfg.wakeWord = "小方头";
        cfg.remoteLlmEnabled = llmEnabled.isChecked();
        cfg.localModelEnabled = localEnabled.isChecked();
        cfg.triggerWake = wakeTrigger.isChecked();
        cfg.requireWakeWord = requireWakeWord.isChecked();
        cfg.triggerProximity = proximityTrigger.isChecked();
        cfg.triggerTimer = timerTrigger.isChecked();
    }

    private void save() {
        final Config cfg = Config.load(this);
        String oldUrl = cfg.baseUrl();
        String oldMode = cfg.runMode;
        collect(cfg);
        cfg.save(this);
        final boolean needRestart = !oldUrl.equals(cfg.baseUrl()) || !oldMode.equals(cfg.runMode);
        final String payload = cfg.toJson();
        final String url = cfg.baseUrl() + "/api/settings";
        new Thread(new Runnable() {
            @Override public void run() {
                HttpUtil.Reply r = HttpUtil.postJson(url, payload, 6000);
                show(r.code == 200 ? "配置已保存并同步到大脑" : "已保存到本机（独立模式无需大脑）");
                if (needRestart && BridgeService.running) {
                    // 地址变化需要重启桥接服务使新地址生效
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            stopService(new Intent(ConfigActivity.this, BridgeService.class));
                            new android.os.Handler().postDelayed(new Runnable() {
                                @Override public void run() {
                                    Intent i = new Intent(ConfigActivity.this, BridgeService.class);
                                    if (android.os.Build.VERSION.SDK_INT >= 26)
                                        startForegroundService(i);
                                    else startService(i);
                                }
                            }, 500);
                        }
                    });
                }
            }
        }, "xft-save").start();
    }

    private void testLink() {
        final Config cfg = Config.load(this);
        collect(cfg);
        final String url = cfg.baseUrl() + "/health";
        new Thread(new Runnable() {
            @Override public void run() {
                HttpUtil.Reply r = HttpUtil.get(url, 4000);
                final boolean ok = r.code == 200 && r.body.contains("\"ok\":true");
                runOnUiThread(new Runnable() {
                    @Override public void run() {
                        cfgStatus.setText(ok ? "● ONLINE" : "● OFFLINE");
                        cfgStatus.setTextColor(ok ? 0xFF3DE0B0 : 0xFFFF7B8F);
                    }
                });
            }
        }, "xft-ping").start();
    }

    private void loadCaps() {
        final Config cfg = Config.load(this);
        collect(cfg);
        final String url = cfg.baseUrl() + "/api/capabilities";
        new Thread(new Runnable() {
            @Override public void run() {
                HttpUtil.Reply r = HttpUtil.get(url, 5000);
                String txt = "能力清单获取失败(" + r.code + ")";
                try {
                    if (r.code == 200) {
                        JSONObject jo = new JSONObject(r.body);
                        JSONArray arr = jo.optJSONArray("capabilities");
                        StringBuilder sb = new StringBuilder();
                        sb.append("双引擎：").append(jo.optString("engine", "")).append("\n");
                        if (arr != null) {
                            for (int i = 0; i < arr.length(); i++) {
                                JSONObject o = arr.optJSONObject(i);
                                if (o == null) continue;
                                sb.append("▸ ").append(o.optString("name", ""))
                                        .append("  ").append(o.optString("desc", "")).append("\n");
                            }
                        }
                        txt = sb.toString().trim();
                        final String llm = jo.optString("llm", "");
                        final String local = jo.optString("local_model", "");
                        runOnUiThread(new Runnable() {
                            @Override public void run() {
                                llmHint.setText("远程：" + llm + "  |  端侧：" + local);
                            }
                        });
                    }
                } catch (Exception ignored) {}
                final String out = txt;
                runOnUiThread(new Runnable() {
                    @Override public void run() { capsText.setText(out); }
                });
            }
        }, "xft-caps").start();
    }

    private void loadTimers() {
        final Config cfg = Config.load(this);
        collect(cfg);
        final String url = cfg.baseUrl() + "/api/timers";
        new Thread(new Runnable() {
            @Override public void run() {
                HttpUtil.Reply r = HttpUtil.get(url, 5000);
                String msg;
                try {
                    JSONObject jo = new JSONObject(r.body);
                    JSONArray arr = jo.optJSONArray("timers");
                    if (arr == null || arr.length() == 0) {
                        msg = "暂无定时任务。试着说：『20分钟后告诉我饭煮好了』";
                    } else {
                        StringBuilder sb = new StringBuilder();
                        for (int i = 0; i < arr.length(); i++) {
                            JSONObject o = arr.optJSONObject(i);
                            sb.append("· ").append(o.optString("text", ""))
                                    .append("  剩余 ").append(o.optInt("remaining_s")).append(" 秒\n");
                        }
                        msg = sb.toString().trim();
                    }
                } catch (Exception e) { msg = "获取失败：" + r.body; }
                final String out = msg;
                runOnUiThread(new Runnable() {
                    @Override public void run() {
                        new AlertDialog.Builder(ConfigActivity.this)
                                .setTitle("定时任务 / TIMERS")
                                .setMessage(out)
                                .setPositiveButton("关闭", null)
                                .show();
                    }
                });
            }
        }, "xft-timers").start();
    }

    private void show(final String msg) {
        runOnUiThread(new Runnable() {
            @Override public void run() { Toast.makeText(ConfigActivity.this, msg, Toast.LENGTH_SHORT).show(); }
        });
    }
}
