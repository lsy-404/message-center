package app.messages.relay;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.text.DateFormat;
import java.util.Date;
import java.util.List;

public final class MainActivity extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private LocalServerSocket server;
    private int generation;
    private LinearLayout content;
    private final Runnable refresh = new Runnable() { public void run() { render(); handler.postDelayed(this, 5000); } };
    private int dp(float n) { return (int)(n * getResources().getDisplayMetrics().density + .5f); }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(246, 248, 252));
        getWindow().setNavigationBarColor(Color.rgb(246, 248, 252));
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(Color.rgb(246, 248, 252));
        content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(24), dp(28), dp(24), dp(32));
        scroll.addView(content);
        setContentView(scroll);
        render();
    }
    @Override protected void onResume() {
        super.onResume();
        RelayService.wake(this);
        handler.removeCallbacks(refresh);
        handler.post(refresh);
    }
    @Override protected void onPause() { super.onPause(); handler.removeCallbacks(refresh); closePairing(); }
    @Override protected void onDestroy() { closePairing(); super.onDestroy(); }
    private TextView text(String value, int size, int color, boolean bold) {
        TextView v = new TextView(this); v.setText(value); v.setTextSize(size); v.setTextColor(color);
        if (bold) v.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        v.setLineSpacing(dp(3), 1f); return v;
    }
    private GradientDrawable background(int color, int radius) { GradientDrawable d = new GradientDrawable(); d.setColor(color); d.setCornerRadius(dp(radius)); return d; }
    private void gap(LinearLayout box, int height) { View v = new View(this); box.addView(v, new LinearLayout.LayoutParams(1, dp(height))); }
    private Button button(String title, boolean primary, View.OnClickListener listener) {
        Button b = new Button(this); b.setText(title); b.setAllCaps(false); b.setTextSize(15); b.setTextColor(primary ? Color.WHITE : Color.rgb(32, 70, 113));
        b.setBackground(background(primary ? Color.rgb(41, 91, 151) : Color.rgb(226, 235, 246), 14));
        b.setOnClickListener(listener); return b;
    }
    private void render() {
        if (content == null || isFinishing()) return;
        content.removeAllViews();
        int dark = Color.rgb(26, 42, 61), muted = Color.rgb(94, 111, 130);
        content.addView(text("me · 短信", 28, dark, true));
        gap(content, 8);
        content.addView(text("让这部手机安全地连接消息中心", 15, muted, false));
        gap(content, 24);
        LinearLayout card = new LinearLayout(this); card.setOrientation(LinearLayout.VERTICAL); card.setPadding(dp(20), dp(20), dp(20), dp(20)); card.setBackground(background(Color.WHITE, 20)); content.addView(card);
        boolean running = Config.enabled(this) && RelayService.running();
        card.addView(text(running ? "●  服务已开启" : Config.enabled(this) ? "○  正在恢复服务" : "○  服务已停止", 18, dark, true));
        gap(card, 10);
        card.addView(text("连接后可接收新短信，并根据消息中心的指令发送短信。不会读取历史短信。可随时停止或恢复。", 14, muted, false));
        gap(card, 16);
        boolean allowed = Config.permitted(this);
        card.addView(text(allowed ? "所需权限已开启" : "需要电话状态、接收短信、发送短信和通知权限", 14, allowed ? Color.rgb(32, 120, 89) : Color.rgb(155, 95, 35), true));
        if (!allowed) { gap(card, 12); card.addView(button("检查并授予权限", false, v -> requestPermissions(new String[]{Manifest.permission.READ_PHONE_STATE, Manifest.permission.RECEIVE_SMS, Manifest.permission.SEND_SMS, Manifest.permission.POST_NOTIFICATIONS}, 1)), new LinearLayout.LayoutParams(-1, dp(48))); }
        String warning = Config.prefs(this).getString("warning", "");
        if (!warning.isBlank()) card.addView(text(warning, 14, Color.rgb(155, 95, 35), false));
        gap(content, 22);
        content.addView(text("连接与线路", 19, dark, true)); gap(content, 10);
        List<Config.Line> lines = Config.lines(this);
        if (lines.isEmpty()) content.addView(text("尚未配对。通过 USB 发起配对，并在手机上确认。", 14, muted, false));
        else {
            try { content.addView(text("目标：" + new java.net.URI(lines.get(0).base()).getHost(), 14, muted, false)); } catch (Exception ignored) { }
        }
        for (int slot = 0; slot < 2; slot++) {
            Config.Line found = null; for (Config.Line line : lines) if (line.slot() == slot) found = line;
            gap(content, 10);
            LinearLayout row = new LinearLayout(this); row.setOrientation(LinearLayout.VERTICAL); row.setPadding(dp(16), dp(14), dp(16), dp(14)); row.setBackground(background(Color.WHITE, 16)); content.addView(row);
            row.addView(text(found == null ? "SIM " + (slot + 1) + " · 未配置" : found.label() + "  " + found.phoneNumber(), 15, dark, true));
            if (found != null) {
                boolean active = Config.active(this, found);
                String status = active ? "卡槽匹配" : "卡槽不可用或已更换";
                long last = Config.prefs(this).getLong("last." + found.id(), 0);
                String sync = last > 0 ? DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(new Date(last)) : "尚未同步";
                String state = running ? Config.prefs(this).getString("status." + found.id(), "等待同步") : Config.enabled(this) ? "等待服务启动" : "已停止";
                if (allowed && running && active) {
                    String service = Config.prefs(this).getString("service." + found.id(), "正在检查系统短信服务");
                    status = status + "  ·  " + state + "\n" + service;
                } else status = status + "  ·  " + state;
                gap(row, 4); row.addView(text(status + "\n最近同步：" + sync, 13, muted, false));
            }
        }
        gap(content, 24);
        content.addView(button("通过 USB 配对", true, v -> beginPairing()), new LinearLayout.LayoutParams(-1, dp(50)));
        gap(content, 10);
        content.addView(button(Config.enabled(this) ? "停止服务" : "恢复服务", false, v -> {
            if (Config.enabled(this)) { Config.prefs(this).edit().putBoolean("enabled", false).apply(); stopService(new Intent(this, RelayService.class)); render(); }
            else if (!Config.permitted(this) || Config.lines(this).isEmpty() || Config.lines(this).stream().anyMatch(line -> !Config.active(this, line))) showMessage("无法恢复", "请先授予权限，并确认已配对的 SIM 卡仍在原卡槽中。");
            else { Config.prefs(this).edit().putBoolean("enabled", true).apply(); startForegroundService(new Intent(this, RelayService.class)); render(); }
        }), new LinearLayout.LayoutParams(-1, dp(50)));
    }
    private void showMessage(String title, String message) { if (!isFinishing()) new AlertDialog.Builder(this).setTitle(title).setMessage(message).setPositiveButton("知道了", null).show(); }
    private synchronized void closePairing() { generation++; if (server != null) { try { server.close(); } catch (Exception ignored) {} server = null; } }
    private void beginPairing() {
        if (!Config.permitted(this)) { showMessage("需要权限", "请先授予所需权限，以便确认手机卡槽。 "); return; }
        closePairing();
        final int current = generation;
        try { synchronized (this) { server = new LocalServerSocket("me_sms_setup_v1"); } }
        catch (Exception e) { showMessage("无法配对", "配对通道暂不可用，请稍后重试。"); return; }
        AlertDialog waiting = new AlertDialog.Builder(this).setTitle("等待 USB 配对").setMessage("请在已授权的电脑上发起配对。通道将在 60 秒后关闭。") .setNegativeButton("取消", (d, w) -> closePairing()).create();
        waiting.setOnCancelListener(d -> closePairing()); waiting.show();
        handler.postDelayed(() -> { if (current == generation) { closePairing(); waiting.dismiss(); showMessage("配对已超时", "请重新开始配对。"); } }, 60000);
        final LocalServerSocket listener = server;
        new Thread(() -> {
            try (LocalSocket socket = listener.accept()) {
                if (socket.getPeerCredentials().getUid() != 2000) throw new SecurityException();
                socket.setSoTimeout(15000);
                InputStream in = socket.getInputStream(); ByteArrayOutputStream bytes = new ByteArrayOutputStream();
                int b; while ((b = in.read()) != -1 && b != '\n') { if (bytes.size() >= 16384) throw new IllegalArgumentException(); bytes.write(b); }
                if (b != '\n') throw new IllegalArgumentException();
                String raw = bytes.toString(StandardCharsets.UTF_8.name());
                List<Config.Line> proposed = Config.parse(this, raw, true);
                handler.post(() -> {
                    if (current != generation || isFinishing()) return;
                    closePairing(); waiting.dismiss();
                    StringBuilder message = new StringBuilder("目标：").append(proposed.get(0).base()).append("\n\n线路：");
                    for (Config.Line line : proposed) message.append("\nSIM ").append(line.slot() + 1).append(" · ").append(line.label()).append("\n").append(line.phoneNumber());
                    message.append("\n\n确认后将启用新短信接收和发送服务。");
                    new AlertDialog.Builder(this).setTitle("确认连接").setMessage(message.toString()).setNegativeButton("取消", null).setPositiveButton("确认并启用", (d, w) -> {
                        try {
                            Config.parse(this, raw, true);
                            if (!Config.permitted(this)) throw new IllegalStateException();
                            Config.prefs(this).edit().putString("configuration", raw).putBoolean("enabled", true).apply();
                            startForegroundService(new Intent(this, RelayService.class)); render();
                        } catch (Exception e) { showMessage("无法启用", "权限或 SIM 卡状态已变化，请重新配对。"); }
                    }).show();
                });
            } catch (Exception e) { handler.post(() -> { if (current == generation) { closePairing(); waiting.dismiss(); showMessage("配对失败", "未能验证配对数据或手机卡槽，请重新尝试。"); } }); }
        }, "usb-pairing").start();
    }
    @Override public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) { super.onRequestPermissionsResult(requestCode, permissions, results); render(); }
}
