package main

import (
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestChildEnv(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", os.Getenv("HOME"))
	t.Setenv("TMUX", "/tmp/tmux-1/default,1,0")
	os.MkdirAll(configDir(), 0o755)
	file := "# note\nDECK_HOST_NAME = pc \r\n=x\nDECK_ORIGINS=a=b\n"
	os.WriteFile(filepath.Join(configDir(), "env"), []byte(file), 0o644)
	env := childEnv()
	want := []string{"PYTHONUTF8=1", "DECK_HOST_NAME=pc", "DECK_ORIGINS=a=b"}
	if got := env[len(env)-3:]; !slices.Equal(got, want) {
		t.Fatalf("env tail = %q, want %q", got, want)
	}
	if slices.ContainsFunc(env, func(kv string) bool { return strings.HasPrefix(kv, "TMUX=") }) {
		t.Fatal("TMUX leaked into the server's environment")
	}
}

func TestPythonOffline(t *testing.T) {
	for _, offline := range []bool{false, true} {
		args := python(t.TempDir(), offline, "-m", "deck.server").Args
		i, j := slices.Index(args, "--offline"), slices.Index(args, "python")
		if (i >= 0) != offline || (offline && i > j) {
			t.Fatalf("offline=%v: args %q", offline, args)
		}
	}
}

func TestIrohDaemonUp(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/status" && r.Header.Get("Authorization") == "Bearer secret-tok" {
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"version":"0.2.0"}`))
			return
		}
		w.WriteHeader(http.StatusUnauthorized)
	}))
	defer srv.Close()
	port := srv.Listener.Addr().(*net.TCPAddr).Port
	dir := t.TempDir()
	good := filepath.Join(dir, "good.json")
	os.WriteFile(good, []byte(`{"port":`+strings.TrimSpace(srv.Listener.Addr().String()[strings.LastIndex(srv.Listener.Addr().String(), ":")+1:])+`,"token":"secret-tok"}`), 0o600)
	if !irohDaemonUp(good) {
		t.Fatalf("expected irohDaemonUp=true for live mock daemon on port %d", port)
	}
	bad := filepath.Join(dir, "bad.json")
	os.WriteFile(bad, []byte(`{"port":`+strings.TrimSpace(srv.Listener.Addr().String()[strings.LastIndex(srv.Listener.Addr().String(), ":")+1:])+`,"token":"wrong"}`), 0o600)
	if irohDaemonUp(bad) {
		t.Fatal("expected irohDaemonUp=false for wrong token")
	}
	if irohDaemonUp(filepath.Join(dir, "missing.json")) {
		t.Fatal("expected irohDaemonUp=false for missing ctl file")
	}
}

func TestDataDirRespectsDeckData(t *testing.T) {
	custom := filepath.Join(t.TempDir(), "custom-deck-data")
	t.Setenv("DECK_DATA", custom)
	if got := dataDir(); got != custom {
		t.Fatalf("dataDir() = %q, want %q", got, custom)
	}
}
