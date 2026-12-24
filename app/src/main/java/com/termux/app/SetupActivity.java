package com.termux.app;

import android.app.Activity;
import android.content.Context;
import android.os.Build;
import android.os.PowerManager;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.provider.Settings;
import android.view.View;
import android.view.WindowManager;
import android.widget.*;

import androidx.core.content.ContextCompat;

import com.termux.shared.termux.TermuxConstants;
import com.termux.shared.termux.TermuxConstants.TERMUX_APP.TERMUX_SERVICE;

import java.io.*;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** SportyBot's home screen. The work is done by the scripts in ~/sportyBot, run by TermuxService. */
public class SetupActivity extends Activity {
    private static boolean running;   // a command of ours is running; resets if Android kills the app (and the command with it)

    private final Handler handler = new Handler();
    private final File home = new File(TermuxConstants.TERMUX_HOME_DIR_PATH);
    private final File log = new File(home, "setup.log");
    private TextView status, detail;
    private ProgressBar bar;

    private final Runnable refresh = new Runnable() {
        public void run() {
            show();
            handler.postDelayed(this, 1000);
        }
    };

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad, pad, pad);

        status = text(box, 20);
        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(4);
        box.addView(bar);
        detail = text(box, 12);

        button(box, "Set up", new View.OnClickListener() { public void onClick(View v) { setUp(); } });
        button(box, "Open dashboard", new View.OnClickListener() { public void onClick(View v) {
            open(new Intent(SetupActivity.this, DashboardActivity.class));
        } });
        button(box, "Start", new View.OnClickListener() { public void onClick(View v) { tap("start"); } });
        button(box, "Stop", new View.OnClickListener() { public void onClick(View v) { tap("stop"); } });
        button(box, "Battery settings", new View.OnClickListener() { public void onClick(View v) {
            Uri me = Uri.parse("package:" + getPackageName());
            PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
            boolean ask = Build.VERSION.SDK_INT >= 23 && !power.isIgnoringBatteryOptimizations(getPackageName());
            open(new Intent(ask ? Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS : Settings.ACTION_APPLICATION_DETAILS_SETTINGS, me));
        } });
        button(box, "Terminal (for problems)", new View.OnClickListener() { public void onClick(View v) {
            open(new Intent(SetupActivity.this, TermuxActivity.class));
        } });
        final File auto = new File(home, ".sportybot-autostart");
        CheckBox boot = new CheckBox(this);
        boot.setText("Start after the phone restarts");
        boot.setChecked(auto.exists());
        boot.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            public void onCheckedChanged(CompoundButton b, boolean on) {
                try {
                    if (on) { home.mkdirs(); auto.createNewFile(); } else auto.delete();
                } catch (IOException e) { say("Could not save that: " + e.getMessage()); }
            }
        });
        box.addView(boot);
        text(box, 14).setText("Check that Dry run is ON in the dashboard. With it off, bets use real money.");

        ScrollView scroll = new ScrollView(this);
        scroll.addView(box);
        setContentView(scroll);
    }

    @Override protected void onResume() { super.onResume(); handler.post(refresh); }

    @Override protected void onPause() { super.onPause(); handler.removeCallbacks(refresh); }

    private TextView text(LinearLayout box, int size) {
        TextView t = new TextView(this);
        t.setTextSize(size);
        t.setPadding(0, 16, 0, 16);
        box.addView(t);
        return t;
    }

    private void button(LinearLayout box, String label, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(label);
        b.setOnClickListener(l);
        box.addView(b);
    }

    private void open(Intent i) {
        try { startActivity(i); } catch (Exception e) { say("Could not open: " + e.getMessage()); }
    }

    private void say(String s) { Toast.makeText(this, s, Toast.LENGTH_LONG).show(); }

    private boolean installed() { return new File(home, ".sportybot-installed").exists(); }

    private void setUp() {
        if (running) { say("Please wait, still working."); return; }
        // Unpacks Termux's base system on first run, then calls us back.
        TermuxInstaller.setupBootstrapIfNeeded(this, new Runnable() { public void run() {
            try { unpackBot(SetupActivity.this); } catch (IOException e) { say("Could not unpack the bot: " + e.getMessage()); return; }
            exec("if pgrep -f 'bot[.]py' >/dev/null; then echo 'A bot run is active. Press Stop in the dashboard first.'; exit 1; fi; "
                + "[ -f .sportybot-installed ] && sh sportyBot/termux/sporty-stop.sh; "
                + "sh sportyBot/termux/install.sh && touch .sportybot-installed");
        } });
    }

    private void tap(String what) {
        if (running) { say("Please wait, still working."); return; }
        if (!installed()) { say("Tap Set up first."); return; }
        if (what.equals("start")) {   // after an app update this is all it takes to use the new bot files
            try { unpackBot(this); } catch (IOException e) { say("Could not update the bot: " + e.getMessage()); return; }
        }
        exec("sh sportyBot/termux/tap.sh " + what);
    }

    /** Writes the app's copy of the bot over ~/sportyBot. It holds code only, never your login, settings or history. */
    private static void unpackBot(Context context) throws IOException {
        File dir = new File(TermuxConstants.TERMUX_HOME_DIR_PATH, "sportyBot");
        try (ZipInputStream zip = new ZipInputStream(context.getAssets().open("bot.zip"))) {
            byte[] buf = new byte[8192];
            for (ZipEntry e; (e = zip.getNextEntry()) != null; ) {
                File out = new File(dir, e.getName());
                if (e.isDirectory()) continue;
                out.getParentFile().mkdirs();
                try (FileOutputStream o = new FileOutputStream(out)) {
                    for (int n; (n = zip.read(buf)) > 0; ) o.write(buf, 0, n);
                }
            }
        }
    }

    private void exec(String script) {
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        log.delete();
        String all = "cd \"$HOME\"; (" + script + ") > setup.log 2>&1 </dev/null; echo \"EXIT $?\" >> setup.log";
        running = true;
        shell(this, all);
    }

    private static void shell(Context context, String script) {
        Uri sh = new Uri.Builder().scheme(TERMUX_SERVICE.URI_SCHEME_SERVICE_EXECUTE)
            .path(TermuxConstants.TERMUX_BIN_PREFIX_DIR_PATH + "/sh").build();
        Intent i = new Intent(TERMUX_SERVICE.ACTION_SERVICE_EXECUTE, sh, context, TermuxService.class);
        i.putExtra(TERMUX_SERVICE.EXTRA_ARGUMENTS, new String[] { "-c", script });
        i.putExtra(TERMUX_SERVICE.EXTRA_BACKGROUND, true);
        ContextCompat.startForegroundService(context, i);
    }

    /** After a reboot, if the box is ticked. Starts the dashboard only; Automated mode stays off. */
    public static void startAfterBoot(Context context) {
        File home = new File(TermuxConstants.TERMUX_HOME_DIR_PATH);
        if (new File(home, ".sportybot-autostart").exists() && new File(home, ".sportybot-installed").exists()) {
            try { unpackBot(context); } catch (IOException ignored) { }   // the copy already there still works
            shell(context, "cd \"$HOME\"; termux-wake-lock; sleep 60; sh sportyBot/termux/tap.sh start > boot.log 2>&1 </dev/null");
        }
    }

    private void show() {
        String text = "";
        try (RandomAccessFile f = new RandomAccessFile(log, "r")) {
            byte[] b = new byte[(int) f.length()];
            f.readFully(b);
            text = new String(b, "UTF-8");
        } catch (IOException ignored) { }   // no log yet

        String[] lines = text.trim().split("\n");
        String last = lines[lines.length - 1];
        boolean ended = last.startsWith("EXIT ");
        if (ended) {
            running = false;
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
        int step = 0;
        for (int n = 1; n <= 3; n++) if (text.contains("== " + n + "/3")) step = n;

        if (running) {
            status.setText(step == 0 ? "Working..." : new String[] { "", "Downloading tools", "Setting up the browser", "Starting the bot" }[step]);
        } else if (ended && !last.equals("EXIT 0")) {
            status.setText("It stopped. Check your internet, then try again.");
        } else {
            status.setText(installed() ? "SportyBot is ready" : "Tap Set up (keep charging, use good internet)");
        }
        bar.setProgress(running ? step : installed() ? 4 : 0);
        bar.setVisibility(running || !installed() ? View.VISIBLE : View.GONE);

        int from = Math.max(0, lines.length - (ended ? 6 : 2));
        StringBuilder tail = new StringBuilder();
        for (int n = from; n < lines.length - (ended ? 1 : 0); n++) tail.append(lines[n]).append('\n');
        detail.setText(tail);
    }
}
