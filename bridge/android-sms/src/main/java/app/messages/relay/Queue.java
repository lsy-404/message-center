package app.messages.relay;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.DatabaseUtils;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import java.util.HashSet;
import java.util.Set;
import org.json.JSONException;
import org.json.JSONObject;

final class Queue extends SQLiteOpenHelper {
    private static Queue instance;

    static synchronized Queue open(Context context) {
        if (instance == null) instance = new Queue(context.getApplicationContext());
        return instance;
    }

    private Queue(Context context) {
        super(context, "sms.db", null, 1);
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE inbound (line TEXT, external TEXT, event TEXT NOT NULL, PRIMARY KEY(line,external))");
        db.execSQL("CREATE TABLE dispatch (line TEXT, request TEXT, command TEXT NOT NULL, lease TEXT NOT NULL, "
                + "result TEXT, finished INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(line,request))");
    }

    @Override public void onUpgrade(SQLiteDatabase db, int before, int after) {
        throw new IllegalStateException("unsupported_database_version");
    }

    @Override public void onOpen(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE IF NOT EXISTS inbox_ack (line TEXT, external TEXT, PRIMARY KEY(line,external))");
        db.execSQL("CREATE TABLE IF NOT EXISTS deferred (line TEXT, external TEXT, due INTEGER NOT NULL, delay INTEGER NOT NULL, PRIMARY KEY(line,external))");
    }

    Set<String> known(String line) {
        Set<String> ids = new HashSet<>();
        try (Cursor c = getReadableDatabase().rawQuery(
                "SELECT external FROM inbox_ack WHERE line=? UNION ALL SELECT external FROM inbound WHERE line=?",
                new String[]{line, line})) {
            while (c.moveToNext()) ids.add(c.getString(0));
        }
        return ids;
    }

    void defer(String line, String external) {
        long now = System.currentTimeMillis();
        getWritableDatabase().execSQL(
                "INSERT INTO deferred(line,external,due,delay) VALUES(?,?,?,30000) "
                        + "ON CONFLICT(line,external) DO UPDATE SET "
                        + "due=?+min(delay*4,21600000), delay=min(delay*4,21600000)",
                new Object[]{line, external, now + 30_000, now});
    }

    long deferred(String line) {
        return DatabaseUtils.queryNumEntries(getReadableDatabase(), "deferred", "line=?", new String[]{line});
    }

    void receive(String line, JSONObject event) throws JSONException {
        getWritableDatabase().execSQL(
                "INSERT INTO inbound (line,external,event) VALUES(?,?,?) ON CONFLICT(line,external) DO NOTHING",
                new Object[]{line, event.getString("externalId"), event.toString()});
    }

    long pending(String line) {
        return DatabaseUtils.queryNumEntries(getReadableDatabase(), "inbound", "line=?", new String[]{line});
    }

    JSONObject nextEvent(String line) throws JSONException {
        try (Cursor c = getReadableDatabase().rawQuery(
                "SELECT i.event FROM inbound i LEFT JOIN deferred d USING(line,external) "
                        + "WHERE i.line=? AND (d.due IS NULL OR d.due<=?) ORDER BY i.rowid LIMIT 1",
                new String[]{line, Long.toString(System.currentTimeMillis())})) {
            return c.moveToFirst() ? new JSONObject(c.getString(0)) : null;
        }
    }

    void uploaded(String line, String external) {
        SQLiteDatabase db = getWritableDatabase();
        String[] key = {line, external};
        db.beginTransaction();
        try {
            if (external.startsWith("sms-inbox-")) {
                db.execSQL("INSERT OR IGNORE INTO inbox_ack VALUES(?,?)", key);
            }
            db.delete("deferred", "line=? AND external=?", key);
            db.delete("inbound", "line=? AND external=?", key);
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }

    // Write before handing the message to the modem so a process restart cannot send it twice.
    boolean begin(String line, JSONObject cmd) throws JSONException {
        String request = cmd.getString("idempotencyKey");
        ContentValues row = new ContentValues();
        row.put("line", line);
        row.put("request", request);
        row.put("command", cmd.getString("id"));
        row.put("lease", cmd.getString("leaseToken"));
        SQLiteDatabase db = getWritableDatabase();
        if (db.insertWithOnConflict("dispatch", null, row, SQLiteDatabase.CONFLICT_IGNORE) != -1) return true;
        db.execSQL("UPDATE dispatch SET lease=?,finished=0 WHERE line=? AND request=? AND command=?",
                new Object[]{cmd.getString("leaseToken"), line, request, cmd.getString("id")});
        return false;
    }

    void result(String line, String request, JSONObject outcome) {
        getWritableDatabase().execSQL("UPDATE dispatch SET result=? WHERE line=? AND request=?",
                new Object[]{outcome.toString(), line, request});
    }

    record Receipt(String command, String lease, JSONObject result) {}

    Receipt receipt(String line) throws JSONException {
        try (Cursor c = getReadableDatabase().rawQuery(
                "SELECT command,lease,result FROM dispatch WHERE line=? AND finished=0 ORDER BY rowid LIMIT 1",
                new String[]{line})) {
            if (!c.moveToFirst()) return null;
            JSONObject outcome = c.isNull(2)
                    ? new JSONObject().put("uncertain", true).put("error", "sms_dispatch_interrupted")
                    : new JSONObject(c.getString(2));
            return new Receipt(c.getString(0), c.getString(1), outcome);
        }
    }

    void reported(String line, String command) {
        getWritableDatabase().execSQL("UPDATE dispatch SET finished=1,lease='' WHERE line=? AND command=?",
                new Object[]{line, command});
    }
}
