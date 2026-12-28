package dev.deck.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;
import androidx.core.app.NotificationCompat;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;

public class TunnelService extends Service {
    public static final String ACTION_START = "dev.deck.app.TUNNEL_START";
    public static final String ACTION_STOP = "dev.deck.app.TUNNEL_STOP";
    public static final String EXTRA_KEYS = "keys";
    private static final String PREF_KEYS = "bg_tunnel_keys";
    private static final String CHANNEL_ID = "deck_tunnel";
    private static final int NOTIFICATION_ID = 4102;

    @Override
    public void onCreate() {
        super.onCreate();
        createChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        SharedPreferences prefs = getSharedPreferences("deck", Context.MODE_PRIVATE);
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            prefs.edit().remove(PREF_KEYS).apply();
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return START_NOT_STICKY;
        }
        Notification note = buildNotification();
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(NOTIFICATION_ID, note);
        }
        String[] keys;
        if (intent != null && intent.hasExtra(EXTRA_KEYS)) {
            keys = intent.getStringArrayExtra(EXTRA_KEYS);
            Set<String> saved = new HashSet<>();
            if (keys != null) {
                for (String k : keys) {
                    if (k != null && !k.isEmpty()) saved.add(k);
                }
            }
            prefs.edit().putStringSet(PREF_KEYS, saved).apply();
        } else {
            Set<String> saved = prefs.getStringSet(PREF_KEYS, null);
            keys = saved != null ? saved.toArray(new String[0]) : null;
        }
        if (keys != null && keys.length > 0) {
            final String[] toOpen = Arrays.copyOf(keys, keys.length);
            new Thread(() -> {
                for (String key : toOpen) {
                    if (key == null || key.isEmpty()) continue;
                    try {
                        Tunnel.open(key);
                    } catch (Exception e) {
                        Log.w("DeckTunnel", "Failed to open peer tunnel: " + e.getMessage());
                    }
                }
            }).start();
        }
        return START_REDELIVER_INTENT;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(
                CHANNEL_ID,
                "Deck tunnel",
                NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("Keeps local encrypted iroh tunnels open for Chrome");
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) nm.createNotificationChannel(ch);
        }
    }

    private Notification buildNotification() {
        Intent stopIntent = new Intent(this, TunnelService.class).setAction(ACTION_STOP);
        int piFlags = PendingIntent.FLAG_UPDATE_CURRENT
            | (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ? PendingIntent.FLAG_IMMUTABLE : 0);
        PendingIntent stopPi = PendingIntent.getService(this, 1, stopIntent, piFlags);

        Intent openIntent = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent openPi = PendingIntent.getActivity(this, 0, openIntent, piFlags);

        return new NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("Deck tunnel active")
            .setContentText("Mirrored sites available in Chrome")
            .setSmallIcon(R.drawable.ic_stat_deck)
            .setOngoing(true)
            .setContentIntent(openPi)
            .addAction(0, "Stop", stopPi)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build();
    }
}
