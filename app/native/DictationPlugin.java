package dev.deck.app;

import android.Manifest;
import android.content.Intent;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Build;
import android.os.Bundle;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.webkit.CookieManager;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;
import com.k2fsa.sherpa.onnx.FeatureConfig;
import com.k2fsa.sherpa.onnx.OfflineModelConfig;
import com.k2fsa.sherpa.onnx.OfflineRecognizer;
import com.k2fsa.sherpa.onnx.OfflineRecognizerConfig;
import com.k2fsa.sherpa.onnx.OfflineStream;
import com.k2fsa.sherpa.onnx.OfflineTransducerModelConfig;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

@CapacitorPlugin(name = "Dictation", permissions = { @Permission(strings = { Manifest.permission.RECORD_AUDIO }, alias = "microphone") })
public class DictationPlugin extends Plugin {
    private static final int SAMPLE_RATE = 16000;
    private static final int CHUNK_SAMPLES = SAMPLE_RATE * 25;
    private static final String DEFAULT_MODEL_BASE_URL =
        "https://huggingface.co/Ancorro/parakeet-unified-en-0.6b-mixed-onnx/resolve/main/";
    private static final String[] MODEL_FILES = {
        "encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"
    };

    private SpeechRecognizer rec;
    private volatile PluginCall pendingPermission;

    private void captureReady(String captureId) {
        JSObject event = new JSObject();
        event.put("captureId", captureId);
        notifyListeners("ready", event);
    }
    private boolean onDevice;

    private final ExecutorService sttExec = Executors.newSingleThreadExecutor();
    private final AtomicBoolean recording = new AtomicBoolean(false);
    private final AtomicBoolean downloading = new AtomicBoolean(false);
    private OfflineRecognizer sherpaRec;
    private AudioRecord audioRecord;
    private Thread recordThread;
    private ByteArrayOutputStream pcmBuf;
    private boolean usingSherpa;

    private File modelDir() {
        return new File(getContext().getFilesDir(), "stt/parakeet-unified");
    }

    private boolean isModelReady() {
        File dir = modelDir();
        for (String name : MODEL_FILES) {
            File f = new File(dir, name);
            if (!f.isFile() || f.length() == 0) return false;
        }
        return true;
    }

    @PluginMethod
    public void modelStatus(PluginCall call) {
        File dir = modelDir();
        long bytes = 0;
        for (String name : MODEL_FILES) {
            File f = new File(dir, name);
            if (f.isFile()) bytes += f.length();
        }
        JSObject r = new JSObject();
        r.put("ready", isModelReady());
        r.put("downloading", downloading.get());
        r.put("model", "parakeet-unified");
        r.put("bytes", bytes);
        call.resolve(r);
    }

    @PluginMethod
    public void downloadModel(PluginCall call) {
        if (isModelReady()) {
            JSObject r = new JSObject();
            r.put("ready", true);
            call.resolve(r);
            return;
        }
        if (!downloading.compareAndSet(false, true)) {
            call.reject("Model download already in progress");
            return;
        }
        final String baseUrl = call.getString("baseUrl", DEFAULT_MODEL_BASE_URL);
        sttExec.execute(() -> {
            try {
                File dir = modelDir();
                if (!dir.exists() && !dir.mkdirs()) throw new IllegalStateException("Cannot create " + dir);
                for (String name : MODEL_FILES) {
                    File dst = new File(dir, name);
                    if (dst.isFile() && dst.length() > 0) continue;
                    File part = new File(dir, name + ".part");
                    HttpURLConnection conn = (HttpURLConnection) new URL(baseUrl + name).openConnection();
                    conn.setConnectTimeout(15000);
                    conn.setReadTimeout(120000);
                    conn.setInstanceFollowRedirects(true);
                    String cookie = CookieManager.getInstance().getCookie(baseUrl);
                    if (cookie != null && !cookie.isEmpty()) {
                        conn.setRequestProperty("Cookie", cookie);
                    }
                    int code = conn.getResponseCode();
                    if (code != 200) throw new IllegalStateException("HTTP " + code + " fetching " + name);
                    long total = conn.getContentLengthLong();
                    long done = 0;
                    int lastPct = -1;
                    try (InputStream in = conn.getInputStream(); FileOutputStream out = new FileOutputStream(part)) {
                        byte[] buf = new byte[65536];
                        int n;
                        while ((n = in.read(buf)) > 0) {
                            out.write(buf, 0, n);
                            done += n;
                            if (total > 0) {
                                int pct = (int) ((done * 100L) / total);
                                if (pct != lastPct && (pct % 5 == 0 || pct == 100)) {
                                    lastPct = pct;
                                    JSObject p = new JSObject();
                                    p.put("file", name);
                                    p.put("pct", pct);
                                    notifyListeners("modelProgress", p);
                                }
                            }
                        }
                    } finally {
                        conn.disconnect();
                    }
                    if (!part.renameTo(dst)) throw new IllegalStateException("Failed to finalize " + name);
                }
                JSObject r = new JSObject();
                r.put("ready", true);
                r.put("model", "parakeet-unified");
                call.resolve(r);
            } catch (Throwable e) {
                call.reject("Model download failed: " + (e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName()));
            } finally {
                downloading.set(false);
            }
        });
    }

    @PluginMethod
    public void start(PluginCall call) {
        if (getPermissionState("microphone") != PermissionState.GRANTED) {
            pendingPermission = call;
            requestPermissionForAlias("microphone", call, "micPermission");
            return;
        }
        begin(call, true);
    }

    @PermissionCallback
    private void micPermission(PluginCall call) {
        if (pendingPermission != call) { call.reject("Recording cancelled"); return; }
        pendingPermission = null;
        if (getPermissionState("microphone") == PermissionState.GRANTED) begin(call, true);
        else call.reject("Microphone permission denied");
    }

    @PluginMethod
    public void stop(PluginCall call) {
        pendingPermission = null;
        if (usingSherpa) {
            stopSherpa(call, false);
            return;
        }
        getActivity().runOnUiThread(() -> {
            if (rec != null) rec.stopListening();
            call.resolve();
        });
    }

    @PluginMethod
    public void cancel(PluginCall call) {
        pendingPermission = null;
        if (usingSherpa) {
            stopSherpa(call, true);
            return;
        }
        getActivity().runOnUiThread(() -> { release(); call.resolve(); });
    }

    private void release() {
        if (rec != null) { rec.cancel(); rec.destroy(); rec = null; }
    }

    private synchronized OfflineRecognizer ensureSherpa() {
        if (sherpaRec != null) return sherpaRec;
        File dir = modelDir();
        OfflineTransducerModelConfig transducer = new OfflineTransducerModelConfig();
        transducer.setEncoder(new File(dir, "encoder.int8.onnx").getAbsolutePath());
        transducer.setDecoder(new File(dir, "decoder.onnx").getAbsolutePath());
        transducer.setJoiner(new File(dir, "joiner.onnx").getAbsolutePath());

        OfflineModelConfig model = new OfflineModelConfig();
        model.setTransducer(transducer);
        model.setTokens(new File(dir, "tokens.txt").getAbsolutePath());
        model.setNumThreads(2);
        model.setModelType("nemo_transducer");
        model.setProvider("cpu");

        FeatureConfig feat = new FeatureConfig();
        feat.setSampleRate(SAMPLE_RATE);
        feat.setFeatureDim(128);

        OfflineRecognizerConfig cfg = new OfflineRecognizerConfig();
        cfg.setFeatConfig(feat);
        cfg.setModelConfig(model);
        cfg.setDecodingMethod("greedy_search");

        sherpaRec = new OfflineRecognizer(null, cfg);
        return sherpaRec;
    }

    private void startSherpa(PluginCall call) {
        if (usingSherpa && recording.get()) {
            if (call != null) {
                JSObject r = new JSObject();
                r.put("onDevice", true);
                r.put("model", "parakeet-unified");
                call.resolve(r);
            }
            return;
        }
        usingSherpa = true;
        int minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        );
        int bufSize = Math.max(minBuf * 2, SAMPLE_RATE);
        try {
            audioRecord = new AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                bufSize
            );
            if (audioRecord.getState() != AudioRecord.STATE_INITIALIZED) {
                throw new IllegalStateException("AudioRecord init failed");
            }
        } catch (Exception e) {
            usingSherpa = false;
            if (audioRecord != null) { audioRecord.release(); audioRecord = null; }
            beginLang(Locale.getDefault().toLanguageTag(), call, true);
            return;
        }
        final AudioRecord ar = audioRecord;
        final ByteArrayOutputStream buf = new ByteArrayOutputStream(SAMPLE_RATE * 2 * 10);
        pcmBuf = buf;
        try {
            ar.startRecording();
        } catch (Exception e) {
            usingSherpa = false;
            audioRecord = null;
            pcmBuf = null;
            ar.release();
            beginLang(Locale.getDefault().toLanguageTag(), call, true);
            return;
        }
        recording.set(true);
        // The thread keeps its own references: stopSherpa clears the fields while read() may still be blocked,
        // and a NullPointerException on this thread would kill the whole app.
        final String captureId = call.getString("captureId", "");
        recordThread = new Thread(() -> {
            boolean first = true;
            byte[] tmp = new byte[4096];
            try {
                while (recording.get()) {
                    int n = ar.read(tmp, 0, tmp.length);
                    if (n > 0) {
                        synchronized (buf) { buf.write(tmp, 0, n); }
                        if (first && recording.get()) {
                            first = false;
                            captureReady(captureId);
                        }
                    } else if (n < 0) {
                        break;
                    }
                }
            } catch (Throwable ignored) {
                recording.set(false);
            }
        }, "deck-stt-rec");
        recordThread.start();
        if (call != null) {
            JSObject r = new JSObject();
            r.put("onDevice", true);
            r.put("model", "parakeet-unified");
            call.resolve(r);
        }
    }

    // Match the server: lowest energy 120 ms window centered near 25 seconds.
    static int dictationLength(float[] samples, int off) {
        int left = samples.length - off;
        if (left <= SAMPLE_RATE * 28) return left;
        int best = CHUNK_SAMPLES;
        double minimum = Double.POSITIVE_INFINITY;
        for (int delta = -97; delta <= 97; delta++) {
            int center = CHUNK_SAMPLES + delta * 320;
            double energy = 0;
            for (int i = off + center - 960; i < off + center + 960; i++) {
                double value = samples[i];
                energy += value * value;
            }
            if (energy < minimum || (energy == minimum &&
                    Math.abs(delta * 320) < Math.abs(best - CHUNK_SAMPLES))) {
                best = center;
                minimum = energy;
            }
        }
        return best;
    }

    private void stopSherpa(PluginCall call, boolean discard) {
        recording.set(false);
        final AudioRecord ar = audioRecord;
        final Thread rt = recordThread;
        final ByteArrayOutputStream buf = pcmBuf;
        audioRecord = null;
        recordThread = null;
        pcmBuf = null;
        usingSherpa = false;
        if (call != null) call.resolve();
        sttExec.execute(() -> {
            try {
                if (ar != null) {
                    try { ar.stop(); } catch (Exception ignored) {}
                }
                if (rt != null) {
                    try { rt.join(1000); } catch (InterruptedException ignored) {}
                }
                if (ar != null && (rt == null || !rt.isAlive())) {
                    try { ar.release(); } catch (Exception ignored) {}
                }
                if (discard || buf == null) {
                    notifyListeners("end", new JSObject());
                    return;
                }
                byte[] raw;
                synchronized (buf) { raw = buf.toByteArray(); }
                int nSamples = raw.length / 2;
                if (nSamples < 2400) {
                    notifyListeners("end", new JSObject());
                    return;
                }
                float[] samples = new float[nSamples];
                ByteBuffer bb = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN);
                for (int i = 0; i < nSamples; i++) {
                    samples[i] = bb.getShort() / 32768.0f;
                }
                OfflineRecognizer recognizer = ensureSherpa();
                StringBuilder sb = new StringBuilder();
                if (nSamples > SAMPLE_RATE * 28) {
                    for (int off = 0; off < nSamples; ) {
                        int len = dictationLength(samples, off);
                        float[] chunk = new float[len];
                        System.arraycopy(samples, off, chunk, 0, len);
                        off += len;
                        String part = decodeChunk(recognizer, chunk);
                        if (!part.isEmpty()) {
                            if (sb.length() > 0) sb.append(' ');
                            sb.append(part);
                        }
                    }
                } else {
                    sb.append(decodeChunk(recognizer, samples));
                }
                String text = sb.toString().trim();
                if (!text.isEmpty()) {
                    JSObject seg = new JSObject();
                    seg.put("text", text);
                    notifyListeners("segment", seg);
                }
                notifyListeners("end", new JSObject());
            } catch (Throwable e) {
                // Includes UnsatisfiedLinkError / OutOfMemoryError from loading the 661 MB model: report, don't crash.
                if (e instanceof OutOfMemoryError || e instanceof LinkageError) {
                    synchronized (this) { sherpaRec = null; }
                }
                JSObject err = new JSObject();
                err.put("code", -1);
                err.put("message", "On-device voice model failed: "
                    + (e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName()));
                notifyListeners("error", err);
            }
        });
    }

    private static String decodeChunk(OfflineRecognizer recognizer, float[] samples) {
        OfflineStream stream = recognizer.createStream();
        try {
            stream.acceptWaveform(samples, SAMPLE_RATE);
            recognizer.decode(stream);
            String txt = recognizer.getResult(stream).getText();
            return txt != null ? txt.trim() : "";
        } finally {
            stream.release();
        }
    }

    private Intent intent(String lang) {
        Intent i = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        i.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        i.putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang);
        i.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
        if (Build.VERSION.SDK_INT >= 33) {
            i.putExtra(RecognizerIntent.EXTRA_ENABLE_FORMATTING, RecognizerIntent.FORMATTING_OPTIMIZE_QUALITY);
            i.putExtra(RecognizerIntent.EXTRA_MASK_OFFENSIVE_WORDS, false);
            if (onDevice) {
                i.putExtra(RecognizerIntent.EXTRA_SEGMENTED_SESSION, RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS);
                i.putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 4000L);
            }
        }
        return i;
    }

    private void begin(PluginCall call, boolean tryOnDevice) {
        String engine = call != null ? call.getString("engine", "auto") : "auto";
        boolean wantSystem = "system".equals(engine) || "android".equals(engine);
        if (!wantSystem && isModelReady()) {
            startSherpa(call);
            return;
        }
        String lang = call.getString("language", Locale.getDefault().toLanguageTag());
        beginLang(lang, call, tryOnDevice);
    }

    @Override
    protected void handleOnDestroy() {
        super.handleOnDestroy();
        recording.set(false);
        if (audioRecord != null) {
            try { audioRecord.stop(); } catch (Exception ignored) {}
            audioRecord.release();
            audioRecord = null;
        }
        // Free the recognizer on the decode thread, after any decode in flight: releasing it here while
        // sttExec is mid-decode is a native use-after-free that takes the app down.
        try {
            sttExec.execute(() -> {
                synchronized (this) {
                    if (sherpaRec != null) {
                        try { sherpaRec.release(); } catch (Throwable ignored) {}
                        sherpaRec = null;
                    }
                }
            });
        } catch (Exception ignored) {}
        sttExec.shutdown();
        if (getActivity() != null) getActivity().runOnUiThread(this::release);
        else release();
    }

    private void beginLang(String lang, PluginCall call, boolean tryOnDevice) {
        beginLang(lang, call, tryOnDevice, call.getString("captureId", ""));
    }

    private void beginLang(String lang, PluginCall call, boolean tryOnDevice, String captureId) {
        getActivity().runOnUiThread(() -> {
            release();
            onDevice = tryOnDevice && Build.VERSION.SDK_INT >= 33 && SpeechRecognizer.isOnDeviceRecognitionAvailable(getContext());
            try {
                rec = onDevice ? SpeechRecognizer.createOnDeviceSpeechRecognizer(getContext())
                               : SpeechRecognizer.createSpeechRecognizer(getContext());
            } catch (Exception e) {
                if (call != null) call.reject(e.getMessage());
                return;
            }
            final Intent intent = intent(lang);
            final SpeechRecognizer mine = rec;
            rec.setRecognitionListener(new RecognitionListener() {
                boolean current() { return rec == mine; }
                void finished() { notifyListeners("end", new JSObject()); release(); }
                @Override public void onReadyForSpeech(Bundle b) { if (current()) captureReady(captureId); }
                @Override public void onBeginningOfSpeech() {}
                @Override public void onRmsChanged(float v) {}
                @Override public void onBufferReceived(byte[] b) {}
                @Override public void onEndOfSpeech() {}
                @Override public void onEvent(int t, Bundle b) {}

                @Override public void onPartialResults(Bundle b) { if (current()) emit("partial", b); }

                @Override public void onSegmentResults(Bundle b) { if (current()) emit("segment", b); }

                @Override public void onEndOfSegmentedSession() { if (current()) finished(); }

                @Override public void onResults(Bundle b) {
                    if (!current()) return;
                    emit("segment", b);
                    finished();
                }

                @Override public void onError(int code) {
                    if (!current()) return;
                    boolean noModel = code == SpeechRecognizer.ERROR_LANGUAGE_NOT_SUPPORTED
                        || code == SpeechRecognizer.ERROR_LANGUAGE_UNAVAILABLE;
                    if (onDevice && noModel) {
                        try { mine.triggerModelDownload(intent); }
                        catch (Exception ignored) {}
                        beginLang(lang, null, false, captureId);
                        return;
                    }
                    JSObject e = new JSObject();
                    e.put("code", code);
                    e.put("message", describe(code));
                    release();
                    notifyListeners("error", e);
                }
            });
            rec.startListening(intent);
            if (call != null) {
                JSObject r = new JSObject();
                r.put("onDevice", onDevice);
                call.resolve(r);
            }
        });
    }

    private void emit(String event, Bundle b) {
        ArrayList<String> m = b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        JSObject o = new JSObject();
        o.put("text", m != null && !m.isEmpty() ? m.get(0) : "");
        notifyListeners(event, o);
    }

    private static String describe(int code) {
        switch (code) {
            case SpeechRecognizer.ERROR_NO_MATCH: return "didn't catch that";
            case SpeechRecognizer.ERROR_SPEECH_TIMEOUT: return "no speech heard";
            case SpeechRecognizer.ERROR_AUDIO: return "microphone error";
            case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS: return "microphone permission needed";
            case SpeechRecognizer.ERROR_NETWORK: case SpeechRecognizer.ERROR_NETWORK_TIMEOUT: return "network error";
            case SpeechRecognizer.ERROR_RECOGNIZER_BUSY: return "recognizer busy";
            default: return "speech error " + code;
        }
    }
}
