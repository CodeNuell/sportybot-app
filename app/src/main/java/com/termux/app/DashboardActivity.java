package com.termux.app;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.webkit.*;
import android.widget.Toast;

import java.io.OutputStream;

/** The bot's dashboard inside the app. Only the local page is ever loaded in this view. */
public class DashboardActivity extends Activity {
    private static final String HOME = "http://127.0.0.1:8765/";
    private static final int PICK = 1, SAVE = 2;

    private final Handler handler = new Handler();
    private WebView web;
    private ValueCallback<Uri[]> picking;
    private String saving;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.addJavascriptInterface(this, "SportyApp");
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, String url) {
                if (url.startsWith(HOME)) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))); } catch (Exception ignored) { }
                return true;
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest request, WebResourceError error) {
                if (!request.isForMainFrame()) return;
                v.loadData("<body style='font-family:sans-serif;padding:24px'>The bot is starting. This page retries by itself. "
                    + "If it stays here, go back and tap Start.</body>", "text/html", "utf-8");
                handler.postDelayed(new Runnable() { public void run() { web.loadUrl(HOME); } }, 3000);
            }
        });
        web.setWebChromeClient(new WebChromeClient() {   // also gives the page its confirm() and alert() boxes
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (picking != null) picking.onReceiveValue(null);
                picking = callback;
                Intent i = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*");
                try { startActivityForResult(i, PICK); } catch (Exception e) { picking = null; return false; }
                return true;
            }
        });
        setContentView(web);
        web.loadUrl(HOME);
    }

    /** Called by the page's "Download settings" button. */
    @JavascriptInterface public void saveConfig(final String json) {
        runOnUiThread(new Runnable() { public void run() {
            saving = json;
            Intent i = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType("application/json").putExtra(Intent.EXTRA_TITLE, "config.json");
            startActivityForResult(i, SAVE);
        } });
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        Uri uri = result == RESULT_OK && data != null ? data.getData() : null;
        if (request == PICK && picking != null) {
            picking.onReceiveValue(uri == null ? null : new Uri[] { uri });
            picking = null;
        } else if (request == SAVE && uri != null && saving != null) {
            try (OutputStream o = getContentResolver().openOutputStream(uri)) {
                o.write(saving.getBytes("UTF-8"));
                Toast.makeText(this, "Settings saved", Toast.LENGTH_LONG).show();
            } catch (Exception e) {
                Toast.makeText(this, "Could not save: " + e.getMessage(), Toast.LENGTH_LONG).show();
            }
        }
    }

    @Override public void onBackPressed() {
        if (web.canGoBack()) web.goBack(); else super.onBackPressed();
    }

    @Override protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        web.destroy();
        super.onDestroy();
    }
}
