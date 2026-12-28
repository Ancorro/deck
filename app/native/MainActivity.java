package dev.deck.app;

import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.WebView;
import com.getcapacitor.Bridge;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.Logger;
import java.lang.reflect.Method;
import java.util.HashSet;
import java.util.Set;

public class MainActivity extends BridgeActivity {
    private final Set<String> trusted = new HashSet<>();
    private final Set<String> exposed = new HashSet<>();
    private final Set<String> tunnelOrigins = new HashSet<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        registerPlugin(DictationPlugin.class);
        registerPlugin(TunnelPlugin.class);
        registerPlugin(HostsPlugin.class);
        super.onCreate(savedInstanceState);
        trusted.addAll(getSharedPreferences("deck", Context.MODE_PRIVATE).getStringSet("hosts", new HashSet<>()));
        if (!trusted.isEmpty()) exposePluginsTo(new HashSet<>(trusted));
        exposed.addAll(trusted);
        openHostLink(getIntent());
        getOnBackPressedDispatcher().addCallback(this, new androidx.activity.OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView web = getBridge().getWebView();
                String url = web.getUrl();
                if (url == null || url.startsWith("https://localhost")) {
                    setEnabled(false);
                    getOnBackPressedDispatcher().onBackPressed();
                    setEnabled(true);
                    return;
                }
                web.evaluateJavascript("(() => { const d = document.querySelector('dialog[open]:not(#pairgate)');"
                    + " if (d) { d.close(); return 1; } return 0; })()", (closed) -> {
                    if (!"1".equals(closed)) moveTaskToBack(true);
                });
            }
        });
        WebView view = getBridge().getWebView();
        view.setDownloadListener((url, agent, disposition, mime, length) -> {
            try { startActivity(browserIntent(Uri.parse(url))); } catch (Exception e) { Logger.error("Deck: no browser for the download", e); }
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        openHostLink(intent);
    }

    private static Intent browserIntent(Uri uri) {
        Intent browser = Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, Intent.CATEGORY_APP_BROWSER);
        return browser.setData(uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
    }

    private void openInBrowser(Uri uri) {
        try {
            startActivity(browserIntent(uri));
        } catch (Exception e) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (Exception e2) {
                Logger.error("Deck: no browser for link " + uri, e2);
            }
        }
    }

    private static String originOf(Uri uri) {
        int port = uri.getPort();
        boolean std = (port == -1)
            || ("https".equals(uri.getScheme()) && port == 443)
            || ("http".equals(uri.getScheme()) && port == 80);
        return uri.getScheme() + "://" + uri.getHost() + (std ? "" : ":" + port);
    }

    private static String linkParam(Uri uri, String name) {
        String v = uri.getQueryParameter(name);
        if (v != null && !v.isEmpty()) return v;
        String frag = uri.getEncodedFragment();
        if (frag == null || frag.isEmpty()) return null;
        v = Uri.parse("deck://link?" + frag).getQueryParameter(name);
        return v == null || v.isEmpty() ? null : v;
    }

    private static boolean isDeckHostLink(Uri uri) {
        String code = uri.getQueryParameter("pair");
        String frag = uri.getFragment();
        if (code != null && !code.isEmpty()) return true;
        if (frag != null && frag.contains("pair=")) return true;
        int port = uri.getPort();
        boolean deckPort = (port == -1 || port == 443 || port == 8787);
        String path = uri.getPath();
        boolean rootPath = (path == null || path.isEmpty() || "/".equals(path));
        return deckPort && rootPath;
    }

    private void openHostLink(Intent intent) {
        Uri uri = intent == null ? null : intent.getData();
        if (uri != null && "deck".equals(uri.getScheme())) {
            String key = uri.getQueryParameter("key");
            if (key == null || key.isEmpty()) return;
            String name = uri.getQueryParameter("name");
            String host = uri.getHost();
            if ("open".equals(host)) {
                String launcher = "https://localhost/#openkey=" + Uri.encode(key)
                    + "&name=" + Uri.encode(name != null ? name : "");
                WebView web = getBridge().getWebView();
                web.post(() -> web.loadUrl(launcher));
                return;
            }
            String code = uri.getQueryParameter("code");
            String launcher = "https://localhost/#add=" + Uri.encode(key)
                + "&name=" + Uri.encode(name != null ? name : "")
                + "&pair=" + Uri.encode(code != null ? code : "");
            WebView web = getBridge().getWebView();
            web.post(() -> web.loadUrl(launcher));
            return;
        }
        if (uri == null || !"https".equals(uri.getScheme()) || uri.getHost() == null || !uri.getHost().endsWith(".ts.net")) return;
        if (!isDeckHostLink(uri)) {
            openInBrowser(uri);
            return;
        }
        toList(uri);
    }

    private void toList(Uri link) {
        String code = linkParam(link, "pair"), key = linkParam(link, "iroh"), name = linkParam(link, "name");
        String url = "https://localhost/#open=" + Uri.encode(originOf(link))
            + (code != null ? "&pair=" + Uri.encode(code) : "")
            + (key != null ? "&iroh=" + Uri.encode(key) : "")
            + (name != null ? "&name=" + Uri.encode(name) : "");
        WebView web = getBridge().getWebView();
        web.post(() -> web.loadUrl(url));
    }

    void trust(Set<String> origins) {
        trusted.retainAll(tunnelOrigins);
        trusted.addAll(origins);
        getSharedPreferences("deck", Context.MODE_PRIVATE).edit().putStringSet("hosts", new HashSet<>(origins)).apply();
        Set<String> fresh = new HashSet<>(origins);
        fresh.removeAll(exposed);
        if (!fresh.isEmpty()) {
            exposed.addAll(fresh);
            exposePluginsTo(fresh);
        }
    }

    Boolean guard(Uri url) {
        String scheme = url.getScheme(), host = url.getHost();
        if (host == null || !("https".equals(scheme) || "http".equals(scheme))) return null;
        String origin = originOf(url);
        if (origin.equals("https://localhost") || trusted.contains(origin)) return null;
        if (host.endsWith(".localhost")) return null;
        if (host.equals("127.0.0.1") || host.equals("localhost")) return true;
        if (host.endsWith(".ts.net")) {
            if (isDeckHostLink(url)) {
                toList(url);
            } else {
                openInBrowser(url);
            }
            return true;
        }
        return null;
    }

    void exposePluginsTo(String origin, Runnable onDone) {
        runOnUiThread(() -> {
            if (tunnelOrigins.add(origin)) {
                trusted.add(origin);
                exposePluginsTo(java.util.Collections.singleton(origin));
            }
            if (onDone != null) onDone.run();
        });
    }

    private void exposePluginsTo(Set<String> origins) {
        try {
            Method get = Bridge.class.getDeclaredMethod("getJSInjector");
            get.setAccessible(true);
            Object injector = get.invoke(getBridge());
            Method script = injector.getClass().getDeclaredMethod("getScriptString");
            script.setAccessible(true);
            Class<?> compat = Class.forName("androidx.webkit.WebViewCompat");
            compat.getMethod("addDocumentStartJavaScript", WebView.class, String.class, Set.class)
                .invoke(null, getBridge().getWebView(), script.invoke(injector), origins);
        } catch (Exception e) {
            Logger.error("Deck: plugins not exposed to host pages", e);
        }
    }
}
