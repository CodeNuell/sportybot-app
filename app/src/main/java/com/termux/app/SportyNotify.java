package com.termux.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import com.termux.R;
import com.termux.shared.termux.TermuxConstants;

import java.io.*;

/** Reads the lines termux/notifier.py writes and shows them as Android notifications. */
final class SportyNotify {
    static String status = "Ready";
    private static final String ALERTS = "sporty_alerts";
    private static final Handler handler = new Handler(Looper.getMainLooper());
    private static Runnable loop;
    private static int id = 5000;

    static void start(final Context context, final Runnable statusChanged) {
        stop();
        loop = new Runnable() {
            public void run() {
                read(context, statusChanged);
                handler.postDelayed(this, 4000);
            }
        };
        handler.post(loop);
    }

    static void stop() {
        if (loop != null) handler.removeCallbacks(loop);
        loop = null;
    }

    private static void read(Context context, Runnable statusChanged) {
        File home = new File(TermuxConstants.TERMUX_HOME_DIR_PATH);
        File taken = new File(home, "notify.reading");
        if (!new File(home, "notify.tsv").renameTo(taken)) return;   // nothing new
        try (BufferedReader r = new BufferedReader(new InputStreamReader(new FileInputStream(taken), "UTF-8"))) {
            for (String line; (line = r.readLine()) != null; ) {
                String[] p = line.split("\t", -1);
                if (p.length < 3) continue;
                if (p[0].equals("status")) { status = p[1]; statusChanged.run(); }
                else alert(context, p[1], p[2]);
            }
        } catch (IOException ignored) {
        }
        taken.delete();
    }

    private static void alert(Context context, String title, String text) {
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            manager.createNotificationChannel(new NotificationChannel(ALERTS, "Bets and stops", NotificationManager.IMPORTANCE_HIGH));
            b = new Notification.Builder(context, ALERTS);
        } else {
            b = new Notification.Builder(context).setPriority(Notification.PRIORITY_HIGH).setDefaults(Notification.DEFAULT_ALL);
        }
        PendingIntent open = PendingIntent.getActivity(context, 0, new Intent(context, SetupActivity.class), PendingIntent.FLAG_UPDATE_CURRENT);
        manager.notify(id++, b.setSmallIcon(R.drawable.ic_service_notification).setColor(0xFF18A957)
            .setContentTitle(title).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
            .setContentIntent(open).setAutoCancel(true).build());
    }
}
