package app.messages.relay;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.provider.Telephony;
import android.telephony.SmsMessage;
import android.telephony.SubscriptionManager;
import org.json.JSONException;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.util.Base64;

public final class Incoming extends BroadcastReceiver {
    private static int value(Bundle extras, String name) {
        Object v = extras.get(name);
        return v instanceof Number n ? n.intValue() : -1;
    }

    private static Config.Line resolve(Context context, Bundle extras) {
        int sub = value(extras, SubscriptionManager.EXTRA_SUBSCRIPTION_INDEX);
        if (sub < 0) sub = value(extras, "subscription");
        int slot = value(extras, SubscriptionManager.EXTRA_SLOT_INDEX);
        if (slot < 0) slot = value(extras, "slot");
        if (sub < 0 && slot < 0) return null;
        for (Config.Line line : Config.lines(context)) {
            if (sub >= 0 && sub != line.subId()) continue;
            if (slot >= 0 && slot != line.slot()) continue;
            if (sub >= 0 || Config.active(context, line)) return line;
        }
        return null;
    }

    private static String eventId(SmsMessage[] parts) throws NoSuchAlgorithmException {
        MessageDigest hash = MessageDigest.getInstance("SHA-256");
        for (SmsMessage part : parts) hash.update(part.getPdu());
        return "sms-" + Base64.getUrlEncoder().withoutPadding().encodeToString(hash.digest());
    }

    private static void warn(Context context, String reason) {
        Config.prefs(context).edit().putString("warning", reason).putLong("warningAt", System.currentTimeMillis()).apply();
    }

    static void enqueue(Context context, Config.Line line, String externalId, String source, String body,
                        long sent, long received) throws JSONException {
        String number = source.replaceAll("[ ()-]", "");
        String peer = number.matches("\\+?[0-9]{3,15}") ? "sms:" + number
                : "sender:" + Base64.getUrlEncoder().withoutPadding().encodeToString(source.getBytes(StandardCharsets.UTF_8));
        JSONObject event = new JSONObject().put("externalId", externalId)
                .put("conversationExternalId", peer).put("conversationType", "direct")
                .put("conversationTitle", source).put("senderName", source)
                .put("trigger", "direct").put("body", body)
                .put("occurredAt", Instant.ofEpochMilli(sent).toString());
        Queue.open(context).receive(line.id(), event);
        String key = "received." + line.id();
        var prefs = Config.prefs(context);
        prefs.edit().putLong(key, Math.max(received, prefs.getLong(key, 0))).apply();
    }

    @Override public void onReceive(Context context, Intent intent) {
        if (!Telephony.Sms.Intents.SMS_RECEIVED_ACTION.equals(intent.getAction())
                || !Config.enabled(context)) return;
        if (!Config.canReceive(context)) {
            warn(context, "收件权限不足，短信已留在手机。");
            return;
        }
        if (Config.inboxSince(context) > 0 && Config.canRead(context)) {
            RelayService.wake(context);
            return;
        }
        try {
            Bundle extras = intent.getExtras();
            Config.Line line = extras == null ? null : resolve(context, extras);
            if (line == null) {
                warn(context, "无法确认收件 SIM，短信已留在手机。");
                return;
            }
            SmsMessage[] parts = Telephony.Sms.Intents.getMessagesFromIntent(intent);
            if (parts == null || parts.length == 0 || parts[0] == null) throw new IllegalArgumentException();
            String source = parts[0].getOriginatingAddress();
            if (source == null || source.isBlank()) throw new IllegalArgumentException();
            StringBuilder body = new StringBuilder();
            for (SmsMessage part : parts) {
                if (part == null || !source.equals(part.getOriginatingAddress())
                        || part.getMessageBody() == null || part.getPdu() == null) throw new IllegalArgumentException();
                body.append(part.getMessageBody());
            }
            if (body.length() == 0) throw new IllegalArgumentException();
            enqueue(context, line, eventId(parts), source, body.toString(), parts[0].getTimestampMillis(),
                    System.currentTimeMillis());
        } catch (JSONException | NoSuchAlgorithmException | RuntimeException e) {
            warn(context, "新短信未能加入待上传队列，请在手机信息中查看。");
            return;
        }
        RelayService.wake(context);
    }
}
