package app.messages.relay;

import android.content.Context;
import android.os.SystemClock;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;

final class Channel {
    private static final MediaType JSON = MediaType.get("application/json; charset=utf-8");
    private final Context context;
    private final Config.Line line;
    private final OkHttpClient http;
    private final Queue db;
    private final ScheduledThreadPoolExecutor worker = new ScheduledThreadPoolExecutor(1);
    private final AtomicBoolean pending = new AtomicBoolean();
    private volatile boolean closed;
    private volatile WebSocket socket;
    private volatile long seen;
    private Boolean registeredForSending;
    private String failure;
    private long heartbeatAt;
    private long pollAt;
    private long pingAt;
    private long connectAt;
    private long retryAt;
    private int failures;
    private String state = "";

    Channel(Context ctx, Config.Line line, OkHttpClient http) {
        this.context = ctx;
        this.line = line;
        this.http = http;
        this.db = Queue.open(ctx);
        Config.prefs(ctx).edit().remove("service." + line.id()).putString("status." + line.id(), "正在连接").apply();
        worker.scheduleWithFixedDelay(() -> tick(false), 10, 10, TimeUnit.SECONDS);
    }

    void flush() {
        if (closed) return;
        try {
            worker.execute(() -> tick(false));
        } catch (RejectedExecutionException ignored) { }
    }

    void signal() {
        if (closed || !pending.compareAndSet(false, true)) return;
        try {
            worker.execute(() -> {
                pending.set(false);
                tick(true);
            });
        } catch (RejectedExecutionException ignored) {
            pending.set(false);
        }
    }

    private Request.Builder request(String endpoint) {
        return new Request.Builder().url(line.base() + "/api/connectors/" + endpoint)
                .header("Authorization", "Bearer " + line.token()).header("x-connector-id", line.id());
    }

    private static final class RejectedEvent extends IOException {}

    private JSONObject call(String endpoint, JSONObject body) throws IOException, JSONException {
        Request.Builder builder = request(endpoint);
        if (body != null) builder.post(RequestBody.create(body.toString(), JSON));
        try (Response r = http.newCall(builder.build()).execute()) {
            if (r.code() == 401 || r.code() == 403) throw new SecurityException();
            if ("events".equals(endpoint) && (r.code() == 400 || r.code() == 413 || r.code() == 422)) {
                throw new RejectedEvent();
            }
            JSONObject response = new JSONObject(r.body().string());
            if (!r.isSuccessful() || !response.optBoolean("ok")) {
                if (endpoint.endsWith("/complete") && "invalid_command_lease".equals(response.optString("error"))) {
                    return response;
                }
                throw new IOException("request_failed");
            }
            return response;
        }
    }

    private void connect(long now) {
        WebSocket current = socket;
        if (current != null && now - seen > 95_000) {
            socket = null;
            current.cancel();
        }
        if (socket == null && now >= connectAt) {
            connectAt = now + 25_000;
            seen = now;
            pingAt = now + 40_000;
            socket = http.newWebSocket(request("signal").build(), new WebSocketListener() {
                @Override public void onOpen(WebSocket ws, Response res) {
                    if (closed || socket != ws) { ws.cancel(); return; }
                    seen = SystemClock.elapsedRealtime();
                    signal();
                }
                @Override public void onMessage(WebSocket ws, String text) {
                    if (socket != ws) return;
                    seen = SystemClock.elapsedRealtime();
                    if ("outbound".equals(text) || "command".equals(text)) signal();
                }
                @Override public void onFailure(WebSocket ws, Throwable error, Response res) {
                    if (socket == ws) { socket = null; signal(); }
                }
                @Override public void onClosing(WebSocket ws, int code, String reason) {
                    ws.close(1000, null);
                    if (socket == ws) { socket = null; signal(); }
                }
            });
        } else if (socket != null && now >= pingAt) {
            pingAt = now + 40_000;
            WebSocket live = socket;
            if (live != null) live.send("ping");
        }
    }

    private void update(String text, boolean synced) {
        var editor = Config.prefs(context).edit().putString("status." + line.id(), text);
        if (synced) editor.putLong("last." + line.id(), System.currentTimeMillis());
        editor.apply();
    }

    private void register(boolean send) throws IOException, JSONException {
        JSONArray capabilities = new JSONArray().put("receive_text");
        if (send) capabilities.put("send_text").put("start_sms");
        call("register", new JSONObject().put("id", line.id()).put("kind", "sms")
                .put("channelLabel", "短信").put("accountLabel", line.phoneNumber()).put("displayName", line.label())
                .put("mode", "device_relay").put("capabilities", capabilities));
        String service = send ? Outgoing.checkService(context, line) : "仅收件 · 发送权限已关闭";
        Config.prefs(context).edit().putString("service." + line.id(), service).apply();
        registeredForSending = send;
    }

    private void heartbeat(boolean active, long now) throws IOException, JSONException {
        String current = active ? "online" : "fault";
        if (state.equals(current) && now < heartbeatAt) return;
        call("heartbeat", new JSONObject().put("connectorId", line.id()).put("state", current));
        state = current;
        heartbeatAt = now + (socket == null ? 40_000 : 480_000);
    }

    private void complete() throws IOException, JSONException {
        Queue.Receipt receipt;
        while (!closed && (receipt = db.receipt(line.id())) != null) {
            call("commands/" + receipt.command() + "/complete", receipt.result()
                    .put("connectorId", line.id()).put("leaseToken", receipt.lease()));
            db.reported(line.id(), receipt.command());
        }
    }

    private void sync(boolean notified) throws IOException, JSONException {
        boolean send = Config.canSend(context);
        failure = "线路注册失败";
        if (registeredForSending == null || registeredForSending != send) register(send);
        long now = SystemClock.elapsedRealtime();
        boolean active = Config.active(context, line);
        if (active) connect(now);
        else disconnect();
        if (socket == null) heartbeatAt = Math.min(heartbeatAt, now + 40_000);
        boolean pulse = now >= heartbeatAt || (active != state.equals("online"));
        boolean changed = false;
        failure = "收件上传失败";
        for (int i = 0; active && i < 20 && !closed; i++) {
            JSONObject event = db.nextEvent(line.id());
            if (event == null) break;
            if (!Config.enabled(context) || !Config.canReceive(context) || !Config.active(context, line)) return;
            String external = event.getString("externalId");
            try {
                JSONObject ack = call("events", new JSONObject().put("connectorId", line.id())
                        .put("messages", new JSONArray().put(event)));
                if (ack.optInt("received", -1) != 1 || ack.optInt("suppressed", -1) != 0) {
                    throw new RejectedEvent();
                }
            } catch (RejectedEvent rejected) {
                db.defer(line.id(), external);
                continue;
            }
            db.uploaded(line.id(), external);
            Config.prefs(context).edit().putLong("uploaded." + line.id(), System.currentTimeMillis()).apply();
            changed = true;
        }
        failure = "连接检查失败";
        heartbeat(active, now);
        failure = "发送回执上报失败";
        complete();
        if (!active) {
            update("线路不匹配，请检查 SIM", false);
            return;
        }
        if (socket == null) pollAt = Math.min(pollAt, now + 30_000);
        failure = "发送队列连接失败";
        if (send && (notified || now >= pollAt)) {
            for (int i = 0; i < 5 && !closed; i++) {
                JSONArray commands = call("commands?connectorId=" + line.id() + "&outbound=1&limit=1", null)
                        .getJSONArray("commands");
                if (commands.length() == 0) break;
                Outgoing.process(context, line, commands.getJSONObject(0));
                complete();
                if (i == 4) signal();
            }
            pollAt = now + (socket == null ? 30_000 : 240_000);
            changed = true;
        }
        if (pulse || changed || failures != 0) update("已连接", true);
    }

    private void tick(boolean notified) {
        if (closed || SystemClock.elapsedRealtime() < retryAt) return;
        if (!Config.enabled(context) || !Config.canReceive(context) || !Config.lines(context).contains(line)) {
            disconnect();
            update("同步已暂停，请检查权限", false);
            return;
        }
        try {
            sync(notified || failures > 0);
            failures = 0;
        } catch (IOException | JSONException | RuntimeException error) {
            failures = Math.min(failures + 1, 4);
            retryAt = SystemClock.elapsedRealtime() + (5_000L << failures);
            heartbeatAt = 0;
            update(error instanceof SecurityException ? "授权失效，请检查配对" : failure + "，等待重试", false);
        }
    }

    private void disconnect() {
        WebSocket ws = socket;
        socket = null;
        if (ws != null) ws.close(1000, null);
    }

    void close() {
        closed = true;
        worker.shutdownNow();
        disconnect();
    }
}
