package app.messages.relay;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.telephony.SmsManager;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.BitSet;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

final class Outgoing {
    private static SmsManager manager(Context context, Config.Line line) {
        SmsManager sms = context.getSystemService(SmsManager.class);
        if (sms == null) throw new UnsupportedOperationException();
        return sms.createForSubscriptionId(line.subId());
    }

    static String checkService(Context context, Config.Line line) {
        if (!Config.active(context, line)) return "卡槽不可用或已更换";
        try {
            SmsManager sms = manager(context, line);
            if (sms.getSubscriptionId() != line.subId()) return "系统订阅不匹配";
            if (sms.divideMessage("短信").isEmpty()) return "无法完成短信分段";
            return sms.getSmsCapacityOnIcc() >= 0 ? "系统短信服务已响应 · 分段正常" : "分段正常 · 未确认系统短信服务";
        } catch (SecurityException error) {
            return "无法读取电话状态，请检查权限";
        } catch (RuntimeException error) {
            return "未能确认系统短信服务";
        }
    }

    private static boolean hasEntries(JSONObject payload, String key) {
        if (!payload.has(key)) return false;
        JSONArray items = payload.optJSONArray(key);
        return items == null || items.length() != 0;
    }

    private static JSONObject failed(String error) throws JSONException {
        return new JSONObject().put("ok", false).put("error", error);
    }

    static void process(Context context, Config.Line line, JSONObject cmd) throws JSONException {
        Queue db = Queue.open(context);
        String key = cmd.getString("idempotencyKey");
        if (!db.begin(line.id(), cmd)) return;
        JSONObject result;
        try {
            result = send(context, line, cmd);
        } catch (UnsupportedOperationException e) {
            result = failed("sms_unsupported");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            result = failed("sms_send_interrupted").put("uncertain", true);
        } catch (RuntimeException e) {
            result = failed("sms_dispatch_error").put("uncertain", true);
        }
        db.result(line.id(), key, result);
    }

    private static JSONObject send(Context context, Config.Line line, JSONObject cmd)
            throws JSONException, InterruptedException {
        JSONObject payload = cmd.optJSONObject("payload");
        if (!"send_text".equals(cmd.optString("kind")) || payload == null
                || hasEntries(payload, "attachments") || hasEntries(payload, "mentions")) {
            return failed("sms_text_only");
        }
        String peer = payload.optString("externalConversationId");
        if (!peer.matches("sms:\\+?[0-9]{3,15}") || !(payload.opt("body") instanceof String text)
                || text.isBlank() || text.length() > 20_000) return failed("invalid_sms_conversation");
        SmsManager manager = manager(context, line);
        ArrayList<String> parts = manager.divideMessage(text);
        if (parts.isEmpty() || parts.size() > 255) return failed("invalid_sms_length");

        String action = context.getPackageName() + ".SENT." + UUID.randomUUID();
        CountDownLatch done = new CountDownLatch(parts.size());
        BitSet reported = new BitSet(parts.size());
        BitSet success = new BitSet(parts.size());
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override public void onReceive(Context ctx, Intent intent) {
                int part = intent.getIntExtra("part", -1);
                if (!action.equals(intent.getAction()) || part < 0 || part >= parts.size() || reported.get(part)) return;
                reported.set(part);
                if (getResultCode() == Activity.RESULT_OK) success.set(part);
                done.countDown();
            }
        };
        ArrayList<PendingIntent> callbacks = new ArrayList<>();
        context.registerReceiver(receiver, new IntentFilter(action), Context.RECEIVER_NOT_EXPORTED);
        try {
            for (int i = 0; i < parts.size(); i++) {
                Intent result = new Intent(action).setPackage(context.getPackageName()).putExtra("part", i);
                callbacks.add(PendingIntent.getBroadcast(context, i, result,
                        PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_ONE_SHOT));
            }
            if (!Config.enabled(context) || !Config.canReceive(context) || !Config.canSend(context) || !Config.lines(context).contains(line)
                    || !Config.active(context, line) || manager.getSubscriptionId() != line.subId()) {
                return failed("sms_line_unavailable");
            }
            if (parts.size() == 1) manager.sendTextMessage(peer.substring(4), null, text, callbacks.get(0), null);
            else manager.sendMultipartTextMessage(peer.substring(4), null, parts, callbacks, null);
            if (!done.await(90, TimeUnit.SECONDS)) return failed("sms_sent_timeout").put("uncertain", true);
            if (success.isEmpty()) return failed("sms_send_failed");
            if (success.cardinality() != parts.size()) return failed("sms_partial_send").put("uncertain", true);
            return new JSONObject().put("ok", true).put("result",
                    new JSONObject().put("confirmation", "sms_sent").put("parts", parts.size()));
        } finally {
            context.unregisterReceiver(receiver);
            for (PendingIntent callback : callbacks) callback.cancel();
        }
    }
}
