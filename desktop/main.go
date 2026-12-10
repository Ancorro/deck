// Deck PC app: keeps this PC's Deck and its iroh tunnel running in the background, and opens Deck's page: in the Deck
// app window (Windows: deck-app.exe, window_windows.go) or in the browser (http://127.0.0.1:8787/?pc).
//
// The same program builds twice on Windows: deck.exe (a console program: run, stop, install, open) and deck-app.exe
// (-ldflags "-H windowsgui": no console window; with no command it opens the app window). The Start menu's Deck entry
// starts deck-app.exe (user 2026-11-14: "make a deck native app again").
//
//	deck [open [#fragment]]  open Deck in the default browser (starting `deck run` first if Deck isn't up)
//	deck window [#fragment]  the same in the Deck app window (Windows; the browser where WebView2 is missing)
//	deck chrome [#fragment]  the same in a Chrome app-mode window (chrome.go; Edge if no Chrome, else the browser)
//	deck-app [#fragment]     the app window, as `deck window` (what the Start menu entry runs)
//	deck shortcut            add (or update) the Start menu entry for the app window (Windows)
//	deck run                 start Deck and the tunnel, and restart them when they exit (what logon autostart runs)
//	deck stop                stop them, then (Windows) tmux and the agents in it
//	deck install|uninstall   start `deck run` at logon, or not (Windows: HKCU Run value "Deck")
//
// How `run` runs Deck:
//   - Deck already answering (e.g. the `deck` service from install.sh): it leaves that one alone, and takes over if it
//     stops.
//   - Otherwise it starts the Deck server in server/ next to this program (a git checkout: /api/update pulls it and, as
//     DECK_SUPERVISED tells it, just stops; this app starts it again) with `uv`, which brings its own Python and the
//     server's packages, and runs `deck-iroh serve` (tunnel/, same key files).
//   - Windows: no WSL. Sessions run in the MSYS2 tmux in server/msys (msys-kit.sh), and deploy/windows-setup.py sets
//     this user up (Git, Claude Code, Codex) on first run and after app updates.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// version stamps ~/.config/deck/app-version: deploy/windows-setup.py runs again when it changes.
const version = "0.6.0"

// Deck's port (DECK_PORT overrides it, e.g. to test next to a running Deck); the tunnel port is the next one.
func port() int {
	if p, err := strconv.Atoi(os.Getenv("DECK_PORT")); err == nil {
		return p
	}
	return 8787
}

func deckUp() bool {
	c, err := net.DialTimeout("tcp", fmt.Sprintf("127.0.0.1:%d", port()), 300*time.Millisecond)
	if err == nil {
		c.Close()
	}
	return err == nil
}

// The user's home: %USERPROFILE% on Windows, like the server's Path.home() (a shell's HOME may be an MSYS path).
func home() string {
	h, _ := os.UserHomeDir()
	return h
}

// Deck's settings and keys live in ~/.config/deck on every OS (the same place the server and deck-iroh use).
func configDir() string { return filepath.Join(home(), ".config", "deck") }

// This app's log and pid file: %LOCALAPPDATA%\deck on Windows, beside tmux's sockets (deck/config.py).
func stateDir() string {
	d, err := os.UserCacheDir()
	if err != nil {
		d = home()
	}
	return filepath.Join(d, "deck")
}

func exeDir() string {
	exe, _ := os.Executable()
	return filepath.Dir(exe)
}

// The Deck server code: server/ next to this program, or this repo when run from desktop/.
func serverRoot() (string, error) {
	for _, d := range []string{filepath.Join(exeDir(), "server"), filepath.Dir(exeDir())} {
		if _, err := os.Stat(filepath.Join(d, "deck", "server.py")); err == nil {
			return d, nil
		}
	}
	return "", fmt.Errorf("Deck server files not found (%s)", filepath.Join(exeDir(), "server"))
}

// A program next to this one, else in its default install folders or on PATH; "" if none.
func findExe(name string) string {
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	for _, p := range []string{filepath.Join(exeDir(), name), filepath.Join(home(), ".local", "bin", name),
		filepath.Join(home(), ".cargo", "bin", name)} {
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	p, _ := exec.LookPath(name)
	return p
}

// KEY=VALUE lines of ~/.config/deck/env (what the systemd unit loads).
func deckEnv() []string {
	text, _ := os.ReadFile(filepath.Join(configDir(), "env"))
	var env []string
	for _, l := range strings.Split(string(text), "\n") {
		k, v, ok := strings.Cut(l, "=")
		if k = strings.TrimSpace(k); ok && k != "" && !strings.HasPrefix(k, "#") {
			env = append(env, k+"="+strings.TrimSpace(v))
		}
	}
	return env
}

// This environment for the programs the app starts, minus a Deck pane's markers (started from a pane, they would
// point tmux at that pane's server and leak into new sessions), plus ~/.config/deck/env.
func childEnv() []string {
	var env []string
	for _, kv := range os.Environ() {
		k, _, _ := strings.Cut(kv, "=")
		switch strings.ToUpper(k) {
		case "TMUX", "TMUX_PANE", "CLAUDECODE":
			continue
		}
		env = append(env, kv)
	}
	return append(append(env, "PYTHONUTF8=1"), deckEnv()...) // UTF-8 files, not the Windows code page
}

// `python` with the server's packages, run by uv in the server folder. uv asks the package index for them on every
// run; offline, it takes them from its cache instead (needs an earlier run to have cached them).
func python(root string, offline bool, args ...string) *exec.Cmd {
	uv := findExe("uv")
	if uv == "" {
		uv = "uv"
	}
	a := []string{"run", "--no-project", "--python", "3.12", "--with", "aiohttp", "--with", "qrcode"}
	if runtime.GOOS == "windows" {
		a = append(a, "--with", "pywinpty")
	}
	if offline {
		a = append(a, "--offline")
	}
	c := exec.Command(uv, append(append(a, "python"), args...)...)
	c.Dir, c.Env = root, childEnv()
	hide(c)
	return c
}

// Windows: set this user up for Deck (deploy/windows-setup.py) once per app version. On failure Deck starts anyway,
// and the next start tries again.
func setup(root string, out io.Writer) {
	stamp := filepath.Join(configDir(), "app-version")
	if b, _ := os.ReadFile(stamp); runtime.GOOS != "windows" || strings.TrimSpace(string(b)) == version {
		return
	}
	log.Print("setting up Deck (deploy/windows-setup.py; first run: a few minutes)")
	host := strings.ToLower(os.Getenv("COMPUTERNAME"))
	if host == "" {
		host = "pc"
	}
	c := python(root, false, "deploy/windows-setup.py", host)
	c.Stdout, c.Stderr = out, out
	if err := c.Run(); err != nil {
		log.Printf("setting up Deck failed: %v", err)
		return
	}
	os.MkdirAll(configDir(), 0o755)
	os.WriteFile(stamp, []byte(version), 0o644)
}

func pidFile() string { return filepath.Join(stateDir(), "deck.pid") }

// The running `deck run` (0 if none): the pid file's process, if it is still this program.
func supervisor() int {
	b, _ := os.ReadFile(pidFile())
	pid, _ := strconv.Atoi(strings.TrimSpace(string(b)))
	if pid <= 0 || pid == os.Getpid() || !isThisProgram(pid) {
		return 0
	}
	return pid
}

// Programs `run` keeps going, so a stop signal can take them down too.
var children sync.Map // pid -> struct{}

// keep runs what start makes, again whenever it exits: after a second if it ran a while, backing off to a minute if
// it keeps failing fast. start gets how many starts in a row have failed fast (0 after one that ran a while).
func keep(name string, out io.Writer, start func(fails int) *exec.Cmd) {
	wait, fails := time.Second, 0
	for {
		c := start(fails)
		c.Stdin, c.Stdout, c.Stderr = nil, out, out
		t := time.Now()
		err := c.Start()
		if err == nil {
			children.Store(c.Process.Pid, struct{}{})
			err = c.Wait()
			children.Delete(c.Process.Pid)
		}
		if time.Since(t) > time.Minute {
			wait, fails = time.Second, 0
		} else {
			wait, fails = min(2*wait, time.Minute), fails+1
		}
		log.Printf("%s exited (%v); starting it again in %v", name, err, wait)
		time.Sleep(wait)
	}
}

// waitForPort returns at once if nothing answers on Deck's port, else once nothing has for five seconds in a row (a
// Deck restarting itself is back sooner than that).
func waitForPort() {
	if !deckUp() {
		return
	}
	for free := 0; free < 5; time.Sleep(time.Second) {
		if free++; deckUp() {
			free = 0
		}
	}
}

type rotatingWriter struct {
	mu   sync.Mutex
	path string
	f    *os.File
	size int64
	max  int64
}

func newRotatingWriter(path string, max int64) (*rotatingWriter, error) {
	if fi, err := os.Stat(path); err == nil && fi.Size() > max {
		os.Rename(path, path+".old")
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return nil, err
	}
	var sz int64
	if fi, err := f.Stat(); err == nil {
		sz = fi.Size()
	}
	return &rotatingWriter{path: path, f: f, size: sz, max: max}, nil
}

func (w *rotatingWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.f == nil {
		return 0, os.ErrClosed
	}
	if w.size+int64(len(p)) > w.max && w.size > 0 {
		w.f.Close()
		os.Rename(w.path, w.path+".old")
		f, err := os.OpenFile(w.path, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
		if err != nil {
			w.f = nil
			return 0, err
		}
		w.f = f
		w.size = 0
	}
	n, err := w.f.Write(p)
	w.size += int64(n)
	return n, err
}

func (w *rotatingWriter) Close() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.f == nil {
		return nil
	}
	err := w.f.Close()
	w.f = nil
	return err
}

func run() error {
	root, err := serverRoot()
	if err != nil {
		return err
	}
	os.MkdirAll(stateDir(), 0o755)
	lock, err := acquireLock(pidFile() + ".lock")
	if err != nil {
		if pid := supervisor(); pid != 0 {
			fmt.Printf("Deck is already running (deck run, pid %d)\n", pid)
		} else {
			fmt.Println("Deck is already running (deck run)")
		}
		return nil
	}
	defer lock.Close()
	if pid := supervisor(); pid != 0 {
		fmt.Printf("Deck is already running (deck run, pid %d)\n", pid)
		return nil
	}
	logPath := filepath.Join(stateDir(), "server.log")
	out, err := newRotatingWriter(logPath, 10<<20)
	if err != nil {
		return err
	}
	defer out.Close()
	log.SetOutput(io.MultiWriter(os.Stderr, out))
	if err := os.WriteFile(pidFile(), []byte(strconv.Itoa(os.Getpid())), 0o644); err != nil {
		return err
	}
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt, syscall.SIGTERM)
	go func() {
		log.Printf("%v: stopping", <-stop)
		children.Range(func(pid, _ any) bool { killTree(pid.(int)); return true })
		os.Remove(pidFile())
		out.Close()
		lock.Close()
		os.Exit(0)
	}()

	log.Printf("deck %s: Deck on 127.0.0.1:%d from %s", version, port(), root)
	if deckUp() {
		log.Print("Deck is already running; starting ours when it stops")
	}
	waitForPort()
	setup(root, out)
	if iroh := findExe("deck-iroh"); iroh != "" {
		// The iroh tunnel: phones reach this Deck by its key on any network (see tunnel/ and docs/install.md).
		go keep("deck-iroh", out, func(int) *exec.Cmd {
			c := exec.Command(iroh, "serve", "--key", filepath.Join(configDir(), "iroh.key"),
				"--to", fmt.Sprintf("127.0.0.1:%d", port()+1), "--id-file", filepath.Join(configDir(), "iroh.id"))
			c.Env = append(childEnv(), "HOME="+home()) // deck-iroh reads HOME, which Windows doesn't set
			hide(c)
			return c
		})
	} else {
		log.Print("deck-iroh not found: no iroh tunnel")
	}
	keep("Deck server", out, func(fails int) *exec.Cmd {
		waitForPort() // another Deck took the port: let it be until it stops
		// Every other start after one that failed fast runs offline: with no DNS after a logon, uv could not reach the
		// package index and every start failed for 48 minutes (2026-11-19), though the packages were cached.
		c := python(root, fails%2 == 1, "-m", "deck.server")
		c.Env = append(c.Env, fmt.Sprintf("DECK_PORT=%d", port()), fmt.Sprintf("DECK_TUNNEL_PORT=%d", port()+1),
			"DECK_SUPERVISED=1")
		return c
	})
	return nil
}

// Open Deck's page (`?pc`: no handset frame), starting `deck run` first if Deck isn't up: in the default browser, the
// Deck window (how "window": a process of its own, `deck window-run URL`) or the Chrome app window (how "chrome").
func openDeck(fragment, how string) error {
	if !deckUp() && supervisor() == 0 {
		exe, _ := os.Executable()
		// deck-app.exe hands `run` to deck.exe beside it: one program supervises and stamps the app version, so
		// opening the window never runs first-run setup again on its own (deploy/windows-setup.py, once per version)
		if d := filepath.Join(filepath.Dir(exe), "deck.exe"); appBuild() && fileExists(d) {
			exe = d
		}
		c := exec.Command(exe, "run")
		hide(c)
		if err := c.Start(); err != nil {
			return err
		}
		c.Process.Release()
	}
	for t := time.Now(); !deckUp(); time.Sleep(300 * time.Millisecond) {
		if time.Since(t) > 90*time.Second {
			return fmt.Errorf("Deck isn't up yet (first-run setup takes minutes); log: %s",
				filepath.Join(stateDir(), "server.log"))
		}
	}
	url := fmt.Sprintf("http://127.0.0.1:%d/?pc", port())
	if fragment = strings.TrimPrefix(fragment, "#"); fragment != "" {
		url += "#" + fragment // e.g. devices-pair: straight to a new pairing code
	}
	if how == "chrome" {
		if err := openChrome(url); err == nil {
			return nil
		}
	}
	if runtime.GOOS == "windows" && how == "window" {
		exe, _ := os.Executable()
		if app := filepath.Join(filepath.Dir(exe), "deck-app.exe"); !appBuild() && fileExists(app) {
			exe = app // the window gets deck-app.exe's icon and taskbar name
		}
		c := exec.Command(exe, "window-run", url)
		hide(c)
		if err := c.Start(); err == nil {
			c.Process.Release()
			return nil
		}
	}
	return browse(url)
}

func fileExists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

func browse(url string) error {
	switch runtime.GOOS {
	case "windows":
		return exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", url).Start()
	case "darwin":
		return exec.Command("open", url).Start()
	}
	return exec.Command("xdg-open", url).Start()
}

// Stop `deck run`, the server and the tunnel. Windows: then tmux and the agents in it, and the chats' detached
// bridges, which aren't in the server's process tree (and a running tmux.exe would keep an update from replacing the kit).
func stopDeck() error {
	pid := supervisor()
	if pid == 0 {
		return errors.New("Deck isn't running here (no `deck run`)")
	}
	if runtime.GOOS == "windows" {
		killTree(pid)
	} else if p, err := os.FindProcess(pid); err == nil {
		p.Signal(syscall.SIGTERM) // it stops its children
	}
	os.Remove(pidFile())
	stopBridges(dataDir())
	if runtime.GOOS != "windows" {
		return nil
	}
	root, err := serverRoot()
	if err != nil {
		return err
	}
	msys := filepath.Join(root, "msys")
	for _, kv := range childEnv() {
		if k, v, _ := strings.Cut(kv, "="); strings.EqualFold(k, "DECK_MSYS") {
			msys = v
		}
	}
	c := exec.Command(filepath.Join(msys, "usr", "bin", "tmux.exe"), "kill-server")
	c.Env = append(childEnv(), "TMUX_TMPDIR="+filepath.Join(stateDir(), "tmux")) // as deck/config.py sets it
	hide(c)
	c.Run()
	return nil
}

// Deck's data folder (deck/config.py DATA): DECK_DATA in the server's environment, else the config folder.
func dataDir() string {
	for _, kv := range childEnv() {
		if k, v, _ := strings.Cut(kv, "="); strings.EqualFold(k, "DECK_DATA") && v != "" {
			return v
		}
	}
	return configDir()
}

// stopBridges ends the agent chats' bridges (deck/bridges.py), which run detached from the server and outlive it.
// Each registry entry names its bridge's pid; a pid taken over by another program since (a reboot) is left alone.
func stopBridges(data string) {
	files, _ := filepath.Glob(filepath.Join(data, "bridges", "*.json"))
	for _, f := range files {
		if pid := bridgePid(f); pid != 0 && isFileLocked(strings.TrimSuffix(f, ".json")+".lock") && isPython(pid) {
			killTree(pid)
		}
	}
}

// bridgePid reads "pid" from a registry entry; 0 if none.
func bridgePid(file string) int {
	b, err := os.ReadFile(file)
	if err != nil {
		return 0
	}
	var m struct {
		Pid int `json:"pid"`
	}
	if json.Unmarshal(b, &m) != nil {
		return 0
	}
	return m.Pid
}

// appBuild: this is deck-app.exe (the GUI build): with no command, or only a #fragment, it opens the app window.
func appBuild() bool {
	exe, _ := os.Executable()
	return strings.EqualFold(strings.TrimSuffix(filepath.Base(exe), ".exe"), "deck-app")
}

func main() {
	args := append(os.Args[1:], "", "")
	if appBuild() && (args[0] == "" || strings.HasPrefix(args[0], "#")) {
		args = []string{"window", args[0], ""}
	}
	if args[0] == "" {
		args[0] = "open"
	}
	var err error
	switch args[0] {
	case "open", "window", "chrome":
		err = openDeck(args[1], args[0])
	case "window-run": // what `window` starts; the browser if the window can't open (no WebView2 runtime)
		if !webURL(args[1]) {
			err = errors.New("invalid URL")
		} else if err = openWindow(args[1]); err != nil {
			err = browse(args[1])
		}
	case "run":
		err = run()
	case "stop":
		err = stopDeck()
	case "install", "uninstall":
		err = autostart(args[0] == "install")
	case "shortcut":
		err = shortcut()
	default:
		fmt.Fprintln(os.Stderr, "usage: deck [open [#fragment] | window [#fragment] | chrome [#fragment] | run | stop | install | uninstall | shortcut]")
		os.Exit(2)
	}
	if err != nil && appBuild() {
		alert(err.Error()) // the GUI build has no console to print to
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "deck:", err)
		os.Exit(1)
	}
}
