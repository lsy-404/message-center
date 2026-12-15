package app.messages.relay;

import android.content.Context;
import android.database.ContentObserver;
import android.database.Cursor;
import android.os.Handler;
import android.os.HandlerThread;
import android.provider.Telephony;
import android.provider.Telephony.Sms;
import org.json.JSONException;

import java.util.ArrayList;
import java.util.List;
import java.util.function.Consumer;

final class Inbox extends ContentObserver {
    record Entry(long id, long received) {
        String externalId() { return "sms-inbox-" + id + "-" + received; }
    }

    private final Context context;
    private final HandlerThread thread = new HandlerThread("sms-inbox");
    private final Handler worker;
    private final Consumer<Config.Line> queued;
    private final Runnable refresh = this::scan;
    private final Runnable reconcile = new Runnable() {
        @Override public void run() {
            if (closed) return;
            scan();
            if (!closed) worker.postDelayed(this, 300_000);
        }
    };
    private volatile boolean closed;
    final long since;

    Inbox(Context context, long since, Consumer<Config.Line> queued) {
        super(null);
        this.context = context.getApplicationContext();
        this.since = since;
        this.queued = queued;
        thread.start();
        worker = new Handler(thread.getLooper());
    }

    void start() {
        var resolver = context.getContentResolver();
        resolver.registerContentObserver(Sms.CONTENT_URI, true, this);
        resolver.registerContentObserver(Telephony.MmsSms.CONTENT_URI, true, this);
        worker.postDelayed(reconcile, 300_000);
    }

    @Override public void onChange(boolean selfChange) {
        if (closed) return;
        worker.removeCallbacks(refresh);
        worker.postDelayed(refresh, 250);
    }

    void close() {
        closed = true;
        context.getContentResolver().unregisterContentObserver(this);
        worker.removeCallbacksAndMessages(null);
        thread.quitSafely();
    }

    private static boolean allowed(Context context, Config.Line line, long since) {
        return since > 0 && Config.enabled(context) && Config.canRead(context) && Config.canReceive(context)
                && Config.inboxSince(context) == since && Config.lines(context).contains(line) && Config.active(context, line);
    }

    private static Cursor query(Context context, String[] columns, String where, String... values) {
        Cursor cursor = context.getContentResolver().query(Sms.Inbox.CONTENT_URI, columns, where, values, Sms._ID + " ASC");
        if (cursor == null) throw new IllegalStateException();
        return cursor;
    }

    private static final String[] INDEX = {Sms._ID, Sms.DATE, Sms.SUBSCRIPTION_ID};
    private static final String[] MESSAGE = {Sms.ADDRESS, Sms.BODY, Sms.DATE_SENT, Sms.SUBSCRIPTION_ID, Sms.DATE, Sms._ID};

    static List<Entry> choices(Context context, Config.Line line, long since, long minute) {
        if (!allowed(context, line, since)) throw new SecurityException();
        long end = minute + 60_000;
        List<Entry> result = new ArrayList<>();
        if (minute >= end) return result;
        try (Cursor c = query(context, INDEX, "sub_id=? AND date>=? AND date<?",
                String.valueOf(line.subId()), String.valueOf(minute), String.valueOf(end))) {
            while (c.moveToNext()) {
                long time = c.getLong(1);
                if (!c.isNull(2) && c.getInt(2) == line.subId() && time >= minute && time < end) {
                    result.add(new Entry(c.getLong(0), time));
                }
            }
        }
        return result;
    }

    static boolean enqueue(Context context, Config.Line line, long since, Entry entry) throws JSONException {
        if (!allowed(context, line, since)) throw new SecurityException();
        try (Cursor c = query(context, MESSAGE, "_id=? AND sub_id=? AND date=?",
                String.valueOf(entry.id()), String.valueOf(line.subId()), String.valueOf(entry.received()))) {
            if (!c.moveToFirst()) return false;
            if (c.isNull(3) || c.getInt(3) != line.subId()
                    || c.getLong(4) != entry.received() || c.getLong(5) != entry.id()) throw new IllegalStateException();
            String source = c.getString(0), body = c.getString(1);
            if (source == null || source.isBlank() || body == null || body.isEmpty()) return false;
            long sent = c.getLong(2);
            if (!allowed(context, line, since)) throw new SecurityException();
            Incoming.enqueue(context, line, entry.externalId(), source, body,
                    sent > 0 ? sent : entry.received(), entry.received());
            return true;
        }
    }

    private void scan() {
        boolean failed = false;
        for (Config.Line line : Config.lines(context)) {
            if (closed || !allowed(context, line, since)) continue;
            var prefs = Config.prefs(context);
            boolean changed = false;
            try (Cursor c = query(context, INDEX, "sub_id=? AND date>=?",
                    String.valueOf(line.subId()), String.valueOf(since))) {
                var known = Queue.open(context).known(line.id());
                while (!closed && c.moveToNext()) {
                    long id = c.getLong(0), time = c.getLong(1);
                    if (c.isNull(2) || c.getInt(2) != line.subId() || time < since) continue;
                    Entry entry = new Entry(id, time);
                    if (known.contains(entry.externalId())) continue;
                    if (enqueue(context, line, since, entry)) {
                        changed = true;
                    } else {
                        prefs.edit().putString("warning", "一条收件已删除或缺少发件人、正文，未转发。")
                                .putLong("warningAt", time).apply();
                    }
                }
            } catch (RuntimeException | JSONException error) {
                failed = true;
            }
            if (changed && !closed) queued.accept(line);
        }
        if (closed || Config.inboxSince(context) != since) return;
        Config.prefs(context).edit().putString("inboxWarning", failed
                ? "收件箱读取失败，请检查权限并重新打开应用。" : "").apply();
    }
}
