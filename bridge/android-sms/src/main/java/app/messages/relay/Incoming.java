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
            if (Config.active(context, line)) return line;
        }
        return null;
    }

    private static String eventId(SmsMessage[] parts) throws NoSuchAlgorithmException {
        MessageDigest hash = MessageDigest.getInstance("SHA-256");
        for (SmsMessage part : parts) hash.update(part.getPdu());
        return "sms-" + Base64.getUrlEncoder().withoutPadding().encodeToString(hash.digest());
    }

    @Override public void onReceive(Context context, Intent intent) {
        if (!Telephony.Sms.Intents.SMS_RECEIVED_ACTION.equals(intent.getAction())
                || !Config.enabled(context) || !Config.permitted(context) || intent.getExtras() == null) return;
        try {
            Config.Line line = resolve(context, intent.getExtras());
            if (line == null) {
                Config.prefs(context).edit().putString("warning", "收到一条无法确认 SIM 的短信，已留在手机。").apply();
                return;
            }
            SmsMessage[] parts = Telephony.Sms.Intents.getMessagesFromIntent(intent);
            if (parts == null || parts.length == 0 || parts[0] == null) return;
            String source = parts[0].getOriginatingAddress();
            if (source == null || source.isBlank()) return;
            StringBuilder body = new StringBuilder();
            for (SmsMessage part : parts) {
                if (part == null || !source.equals(part.getOriginatingAddress())
                        || part.getMessageBody() == null || part.getPdu() == null) return;
                body.append(part.getMessageBody());
            }
            if (body.length() == 0) return;
            String number = source.replaceAll("[ ()-]", "");
            String peer = number.matches("\\+?[0-9]{3,15}") ? "sms:" + number
                    : "sender:" + Base64.getUrlEncoder().withoutPadding().encodeToString(source.getBytes(StandardCharsets.UTF_8));
            JSONObject event = new JSONObject().put("externalId", eventId(parts))
                    .put("conversationExternalId", peer).put("conversationType", "direct")
                    .put("conversationTitle", source).put("senderName", source)
                    .put("trigger", "direct").put("body", body.toString())
                    .put("occurredAt", Instant.ofEpochMilli(parts[0].getTimestampMillis()).toString());
            Queue.open(context).receive(line.id(), event);
            RelayService.wake(context);
        } catch (JSONException | NoSuchAlgorithmException | RuntimeException e) {
            Config.prefs(context).edit().putString("warning", "新短信未能同步，请在手机信息中查看。").apply();
        }
    }
}
