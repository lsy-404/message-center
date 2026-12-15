package app.messages.relay;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DatePickerDialog;
import android.text.InputFilter;
import android.text.InputType;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Toast;

import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.List;
import java.util.Locale;

final class Recovery {
    private final Activity activity;
    private final Config.Line line;
    private final long since;
    private final ZoneId zone = ZoneId.systemDefault();
    private LocalDate day = LocalDate.now(zone);

    Recovery(Activity activity, Config.Line line) {
        this.activity = activity;
        this.line = line;
        this.since = Config.inboxSince(activity);
    }

    void open() {
        LinearLayout fields = new LinearLayout(activity);
        fields.setOrientation(LinearLayout.VERTICAL);
        int space = (int) (24 * activity.getResources().getDisplayMetrics().density);
        fields.setPadding(space, space / 2, space, 0);
        Button date = new Button(activity);
        date.setText(day.toString());
        date.setOnClickListener(v -> new DatePickerDialog(activity, (p, year, month, d) -> {
            day = LocalDate.of(year, month + 1, d);
            date.setText(day.toString());
        }, day.getYear(), day.getMonthValue() - 1, day.getDayOfMonth()).show());
        fields.addView(date);
        EditText time = new EditText(activity);
        time.setHint("收件时间，四位数字，如 0930");
        time.setSingleLine();
        time.setInputType(InputType.TYPE_CLASS_NUMBER);
        time.setFilters(new InputFilter[]{new InputFilter.LengthFilter(4)});
        fields.addView(time);
        AlertDialog dialog = new AlertDialog.Builder(activity).setTitle("补传 SIM " + (line.slot() + 1) + " 的漏收短信")
                .setMessage("按手机当地时间查找。列出该分钟内系统允许读取的收件时间。")
                .setView(fields).setNegativeButton("取消", null).setPositiveButton("查找", null).show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String digits = time.getText().toString();
            if (!digits.matches("([01][0-9]|2[0-3])[0-5][0-9]")) {
                time.setError("请输入 0000 至 2359 之间的有效时间");
                return;
            }
            LocalTime clock = LocalTime.parse(digits, DateTimeFormatter.ofPattern("HHmm", Locale.ROOT));
            long minute = day.atTime(clock).atZone(zone).toInstant().toEpochMilli();
            dialog.dismiss();
            new Thread(() -> {
                try {
                    List<Inbox.Entry> rows = Inbox.choices(activity, line, since, minute);
                    activity.runOnUiThread(() -> choose(rows));
                } catch (RuntimeException error) {
                    notice("查找失败，请检查收件箱权限与 SIM 状态。");
                }
            }, "sms-lookup").start();
        });
    }

    private void choose(List<Inbox.Entry> rows) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        if (rows.isEmpty()) {
            notice("该分钟没有可补传的收件。");
            return;
        }
        var format = DateTimeFormatter.ofPattern("uuuu-MM-dd  HH:mm:ss.SSS", Locale.ROOT).withZone(zone);
        String[] labels = rows.stream().map(entry -> format.format(Instant.ofEpochMilli(entry.received())))
                .toArray(String[]::new);
        new AlertDialog.Builder(activity).setTitle("选择 SIM " + (line.slot() + 1) + " 的收件时间")
                .setItems(labels, (d, i) -> new AlertDialog.Builder(activity).setTitle("补传这条短信？")
                        .setMessage("SIM " + (line.slot() + 1) + "  ·  " + labels[i]
                                + "\n将把发件人和正文转发到已配对的 ME。请确认这条短信尚未通过系统广播转发。")
                        .setNegativeButton("取消", null).setPositiveButton("确认补传", (dialog, which) -> send(rows.get(i)))
                        .show())
                .setNegativeButton("取消", null).show();
    }

    private void send(Inbox.Entry entry) {
        new Thread(() -> {
            try {
                if (!Inbox.enqueue(activity, line, since, entry)) {
                    notice("未能读取这条短信，已取消补传。");
                    return;
                }
                RelayService.wake(activity);
                notice("已加入待上传队列，请查看网关确认时间。");
            } catch (Exception error) {
                notice("未能补传，请检查权限、SIM 和短信是否仍在手机上。");
            }
        }, "sms-recovery").start();
    }

    private void notice(String text) {
        activity.runOnUiThread(() -> Toast.makeText(activity, text, Toast.LENGTH_LONG).show());
    }
}
