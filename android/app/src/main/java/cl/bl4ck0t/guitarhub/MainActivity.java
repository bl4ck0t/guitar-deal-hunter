package cl.bl4ck0t.guitarhub;

import android.app.Activity;
import android.content.ClipData;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

public class MainActivity extends Activity {
    private static final int FILE_CHOOSER_REQ = 1001;

    private WebView webView;
    private LinearLayout splashOverlay;
    private TextView splashStatus;
    private ProgressBar splashSpinner;
    private Button retryButton;
    private ValueCallback<Uri[]> filePathCallback;
    private String appHost;
    private boolean pageLoadedOnce = false;
    private final Handler handler = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        Window win = getWindow();
        win.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        win.setStatusBarColor(Color.parseColor("#05060a"));
        win.setNavigationBarColor(Color.parseColor("#05060a"));

        String appUrl = BuildConfig.APP_URL;
        Uri parsed = Uri.parse(appUrl);
        appHost = parsed.getHost() != null ? parsed.getHost().toLowerCase() : "";

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#05060a"));
        root.setFitsSystemWindows(true);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#05060a"));
        webView.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        ));
        configureWebView(webView);
        root.addView(webView);

        splashOverlay = buildSplashOverlay();
        root.addView(splashOverlay);

        setContentView(root);

        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState);
        } else {
            loadApp(appUrl);
        }
    }

    private LinearLayout buildSplashOverlay() {
        float dp = getResources().getDisplayMetrics().density;
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(Color.parseColor("#05060a"));
        box.setPadding((int) (28 * dp), (int) (28 * dp), (int) (28 * dp), (int) (28 * dp));
        box.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        ));

        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        LinearLayout.LayoutParams iconLp = new LinearLayout.LayoutParams((int) (84 * dp), (int) (84 * dp));
        iconLp.bottomMargin = (int) (18 * dp);
        box.addView(icon, iconLp);

        TextView title = new TextView(this);
        title.setText("Guitar Hub");
        title.setTextColor(Color.WHITE);
        title.setTextSize(24);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER);
        box.addView(title);

        splashStatus = new TextView(this);
        splashStatus.setText("Conectando con tu servidor…");
        splashStatus.setTextColor(Color.parseColor("#9aa3b2"));
        splashStatus.setTextSize(14);
        splashStatus.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams stLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        stLp.topMargin = (int) (8 * dp);
        stLp.bottomMargin = (int) (20 * dp);
        box.addView(splashStatus, stLp);

        splashSpinner = new ProgressBar(this);
        splashSpinner.setIndeterminate(true);
        box.addView(splashSpinner);

        retryButton = new Button(this);
        retryButton.setText("Reintentar");
        retryButton.setVisibility(View.GONE);
        retryButton.setAllCaps(false);
        retryButton.setTextColor(Color.parseColor("#05060a"));
        retryButton.setBackgroundColor(Color.WHITE);
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        btnLp.topMargin = (int) (16 * dp);
        retryButton.setPadding((int) (24 * dp), (int) (10 * dp), (int) (24 * dp), (int) (10 * dp));
        retryButton.setOnClickListener(v -> loadApp(BuildConfig.APP_URL));
        box.addView(retryButton, btnLp);

        return box;
    }

    private void loadApp(String url) {
        splashStatus.setText("Conectando con tu servidor…");
        splashSpinner.setVisibility(View.VISIBLE);
        retryButton.setVisibility(View.GONE);
        splashOverlay.setVisibility(View.VISIBLE);
        webView.loadUrl(url);
        // Si Render Free está despertando (~15-35s), avisar amablemente al usuario.
        handler.removeCallbacksAndMessages(null);
        handler.postDelayed(() -> {
            if (!pageLoadedOnce && splashOverlay.getVisibility() == View.VISIBLE) {
                splashStatus.setText("Despertando servidor en la nube (unos segundos)…");
            }
        }, 4500);
    }

    private void configureWebView(WebView wv) {
        WebSettings s = wv.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(false);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportMultipleWindows(false);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setUserAgentString(s.getUserAgentString() + " GuitarHubAndroid/1.0");

        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(true);
        cm.setAcceptThirdPartyCookies(wv, true);

        wv.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (uri == null) return false;
                String scheme = uri.getScheme() != null ? uri.getScheme().toLowerCase() : "";
                String host = uri.getHost() != null ? uri.getHost().toLowerCase() : "";
                if (!scheme.equals("http") && !scheme.equals("https")) {
                    openExternal(uri);
                    return true;
                }
                if (!appHost.isEmpty() && !host.equals(appHost)) {
                    openExternal(uri);
                    return true;
                }
                // Las descargas del propio APK van al navegador/sistema para abrir el instalador Android
                String path = uri.getPath() != null ? uri.getPath() : "";
                if (path.endsWith(".apk")) {
                    openExternal(uri);
                    return true;
                }
                return false;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                CookieManager.getInstance().flush();
                if (url != null && url.startsWith("http")) {
                    pageLoadedOnce = true;
                    handler.removeCallbacksAndMessages(null);
                    splashOverlay.setVisibility(View.GONE);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request != null && request.isForMainFrame()) {
                    splashSpinner.setVisibility(View.GONE);
                    splashStatus.setText("No se pudo conectar. Revisa tu internet o intenta de nuevo.");
                    retryButton.setVisibility(View.VISIBLE);
                    splashOverlay.setVisibility(View.VISIBLE);
                }
            }
        });

        wv.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(
                    WebView webView,
                    ValueCallback<Uri[]> filePathCallback,
                    FileChooserParams fileChooserParams
            ) {
                if (MainActivity.this.filePathCallback != null) {
                    MainActivity.this.filePathCallback.onReceiveValue(null);
                }
                MainActivity.this.filePathCallback = filePathCallback;
                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("image/*");
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try {
                    startActivityForResult(Intent.createChooser(intent, "Elegir fotos"), FILE_CHOOSER_REQ);
                    return true;
                } catch (Exception e) {
                    MainActivity.this.filePathCallback = null;
                    return false;
                }
            }
        });
    }

    private void openExternal(Uri uri) {
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            startActivity(intent);
        } catch (Exception ignored) {
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != FILE_CHOOSER_REQ || filePathCallback == null) return;
        Uri[] results = null;
        if (resultCode == RESULT_OK && data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                results = new Uri[clip.getItemCount()];
                for (int i = 0; i < clip.getItemCount(); i++) {
                    results[i] = clip.getItemAt(i).getUri();
                }
            } else if (data.getData() != null) {
                results = new Uri[]{data.getData()};
            }
        }
        filePathCallback.onReceiveValue(results);
        filePathCallback = null;
    }

    @Override
    public void onBackPressed() {
        // Primero intenta cerrar cualquier modal abierto en Guitar Hub; si no, vuelve atrás o minimiza.
        webView.evaluateJavascript(
                "(function(){var m=document.querySelector('#modal:not(.hidden),#setup-modal:not(.hidden)');if(m){document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));return 'modal';}return 'none';})()",
                res -> {
                    if (res != null && res.contains("modal")) return;
                    if (webView.canGoBack()) {
                        webView.goBack();
                    } else {
                        super.onBackPressed();
                    }
                }
        );
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        webView.saveState(outState);
    }
}
