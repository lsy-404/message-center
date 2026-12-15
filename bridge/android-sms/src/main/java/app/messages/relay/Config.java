package app.messages.relay;

import android.Manifest;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.telephony.SubscriptionInfo;
import android.telephony.SubscriptionManager;
import org.json.JSONArray;
import org.json.JSONObject;
import java.net.URI;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

final class Config {
    record Line(String id, String token, String label, String phoneNumber, int slot, int subId, String base) {}
    static SharedPreferences prefs(Context c) { return c.getSharedPreferences("relay", Context.MODE_PRIVATE); }
    static boolean canReceive(Context c) {
        return c.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) == PackageManager.PERMISSION_GRANTED
                && c.checkSelfPermission(Manifest.permission.RECEIVE_SMS) == PackageManager.PERMISSION_GRANTED;
    }
    static boolean canRead(Context c) {
        return c.checkSelfPermission(Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED;
    }
    static long inboxSince(Context c) {
        return prefs(c).getLong("inboxSince", 0);
    }
    static void setInbox(Context c, boolean useInbox) {
        var edit = prefs(c).edit().putLong("inboxSince", useInbox ? System.currentTimeMillis() : 0)
                .remove("inboxWarning");
        for (Line line : lines(c)) edit.remove("cursor." + line.id());
        edit.apply();
    }
    static boolean canSend(Context c) {
        return c.checkSelfPermission(Manifest.permission.SEND_SMS) == PackageManager.PERMISSION_GRANTED;
    }
    static boolean canNotify(Context c) {
        return c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED;
    }
    static boolean enabled(Context c) { return prefs(c).getBoolean("enabled", false); }
    static List<Line> lines(Context c) {
        try { return parse(c, prefs(c).getString("configuration", ""), false); }
        catch (Exception e) { return new ArrayList<>(); }
    }
    static boolean active(Context c, Line line) {
        if (c.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) != PackageManager.PERMISSION_GRANTED) return false;
        try {
            List<SubscriptionInfo> list = c.getSystemService(SubscriptionManager.class).getActiveSubscriptionInfoList();
            if (list != null) for (SubscriptionInfo info : list)
                if (info.getSimSlotIndex() == line.slot() && info.getSubscriptionId() == line.subId()) return true;
        } catch (SecurityException ignored) { }
        return false;
    }
    static List<Line> parse(Context c, String raw, boolean requireActive) throws Exception {
        JSONObject obj = new JSONObject(raw);
        String base = obj.getString("base");
        URI uri = new URI(base);
        if (!"https".equals(uri.getScheme()) || uri.getHost() == null || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null || !"/messages".equals(uri.getRawPath()) || uri.getPort() != -1 || !uri.toASCIIString().equals(base)) throw new IllegalArgumentException();
        JSONArray array = obj.getJSONArray("lines");
        if (array.length() < 1 || array.length() > 2) throw new IllegalArgumentException();
        List<Line> result = new ArrayList<>();
        Set<String> ids = new HashSet<>(), tokens = new HashSet<>(), numbers = new HashSet<>();
        Set<Integer> slots = new HashSet<>(), subs = new HashSet<>();
        for (int i = 0; i < array.length(); i++) {
            JSONObject item = array.getJSONObject(i);
            String id = item.getString("id"), token = item.getString("token"), label = item.getString("label");
            String number = item.getString("phoneNumber");
            if (!number.matches("[+][1-9][0-9]{6,14}") || !numbers.add(number)) throw new IllegalArgumentException();
            int slot = item.getInt("slot"), sub = item.getInt("subId");
            if (!id.matches("sms-[A-Za-z0-9_-]{4,80}") || !token.matches("[A-Za-z0-9_-]{43}") || label.isBlank() || label.length() > 80 || slot < 0 || slot > 1 || sub < 0 || !ids.add(id) || !tokens.add(token) || !slots.add(slot) || !subs.add(sub)) throw new IllegalArgumentException();
            Line line = new Line(id, token, label, number, slot, sub, base);
            if (requireActive && !active(c, line)) throw new IllegalArgumentException();
            result.add(line);
        }
        return result;
    }
}
