package dev.deck.app;

import android.Manifest;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.util.ArrayList;
import java.util.List;

@CapacitorPlugin(name = "Tunnel")
public class TunnelPlugin extends Plugin {
    private String[] extractKeys(JSArray arr) {
        if (arr == null) return new String[0];
        List<String> out = new ArrayList<>();
        for (int i = 0; i < arr.length(); i++) {
            try {
                String k = arr.getString(i);
                if (k != null && !k.isEmpty()) out.add(k);
            } catch (Exception ignored) {
            }
        }
        return out.toArray(new String[0]);
    }

    @PluginMethod
    public void open(PluginCall call) {
        String key = call.getString("key", "");
        new Thread(() -> {
            try {
                int port = Tunnel.open(key);
                JSObject res = new JSObject();
                res.put("port", port);
                ((MainActivity) getActivity()).exposePluginsTo("http://127.0.0.1:" + port, () -> call.resolve(res));
            } catch (Exception e) {
                call.reject(e.getMessage());
            }
        }).start();
    }

    @PluginMethod
    public void preopen(PluginCall call) {
        String[] keys = extractKeys(call.getArray("keys", new JSArray()));
        new Thread(() -> {
            JSObject ports = new JSObject();
            for (String key : keys) {
                try {
                    ports.put(key, Tunnel.open(key));
                } catch (Exception ignored) {
                }
            }
            JSObject res = new JSObject();
            res.put("ports", ports);
            call.resolve(res);
        }).start();
    }

    @PluginMethod
    public void setBackground(PluginCall call) {
        boolean enabled = Boolean.TRUE.equals(call.getBoolean("enabled", false));
        String[] keys = extractKeys(call.getArray("keys", new JSArray()));
        Intent svc = new Intent(getContext(), TunnelService.class);
        if (!enabled) {
            svc.setAction(TunnelService.ACTION_STOP);
            try {
                getContext().startService(svc);
            } catch (Exception ignored) {
                getContext().stopService(new Intent(getContext(), TunnelService.class));
            }
            call.resolve();
            return;
        }
        if (Build.VERSION.SDK_INT >= 33
            && ContextCompat.checkSelfPermission(getContext(), Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            && getActivity() != null) {
            ActivityCompat.requestPermissions(
                getActivity(),
                new String[]{Manifest.permission.POST_NOTIFICATIONS},
                4103
            );
        }
        svc.setAction(TunnelService.ACTION_START);
        svc.putExtra(TunnelService.EXTRA_KEYS, keys);
        try {
            ContextCompat.startForegroundService(getContext(), svc);
            call.resolve();
        } catch (Exception e) {
            call.reject(e.getMessage());
        }
    }
}
