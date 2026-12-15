package app.messages.relay;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.IBinder;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

import okhttp3.OkHttpClient;

public final class RelayService extends Service {
    private static final String CHANNEL = "message_sync";
    private static volatile boolean running;
    static boolean running() { return running; }
    private final Map<Config.Line, Channel> channels = new HashMap<>();
    private final OkHttpClient client = new OkHttpClient.Builder()
            .followRedirects(false).followSslRedirects(false).retryOnConnectionFailure(false)
            .connectTimeout(12, TimeUnit.SECONDS).callTimeout(25, TimeUnit.SECONDS).build();

    static void wake(Context context) {
        if (!Config.enabled(context) || !Config.canReceive(context)) return;
        try {
            context.startForegroundService(new Intent(context, RelayService.class));
        } catch (IllegalStateException | SecurityException e) {
            Config.prefs(context).edit().putString("serviceWarning", "系统暂停了后台服务，请打开应用恢复连接。").apply();
        }
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.createNotificationChannel(new NotificationChannel(CHANNEL, "短信连接", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        PendingIntent stop = PendingIntent.getService(this, 1, new Intent(this, RelayService.class).setAction("stop"),
                PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.notification).setContentIntent(open)
                .setContentTitle("me 短信同步已启用")
                .setContentText("点按查看各张 SIM 的收件、待上传和网关确认状态。")
                .setOngoing(true).setOnlyAlertOnce(true).setShowWhen(false)
                .addAction(new Notification.Action.Builder(null, "停止同步", stop).build()).build();
        startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && "stop".equals(intent.getAction())) {
            Config.prefs(this).edit().putBoolean("enabled", false).apply();
        }
        List<Config.Line> lines = Config.lines(this);
        if (!Config.enabled(this) || !Config.canReceive(this) || lines.isEmpty()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        running = true;
        Config.prefs(this).edit().remove("serviceWarning").apply();
        channels.entrySet().removeIf(entry -> {
            if (lines.contains(entry.getKey())) return false;
            entry.getValue().close();
            return true;
        });
        for (Config.Line line : lines) {
            channels.computeIfAbsent(line, l -> new Channel(getApplicationContext(), l, client)).signal();
        }
        return START_STICKY;
    }

    @Override public void onDestroy() {
        running = false;
        for (Channel c : channels.values()) c.close();
        channels.clear();
        client.dispatcher().cancelAll();
        super.onDestroy();
    }
}
