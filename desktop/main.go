package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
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

const version = "0.10.0"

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

func home() string {
	h, _ := os.UserHomeDir()
	return h
}

func configDir() string { return filepath.Join(home(), ".config", "deck") }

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

func serverRoot() (string, error) {
	for _, d := range []string{filepath.Join(exeDir(), "server"), filepath.Dir(exeDir())} {
		if fileExists(filepath.Join(d, "deck", "server.py")) {
			return d, nil
		}
	}
	return "", fmt.Errorf("Deck server files not found (%s)", filepath.Join(exeDir(), "server"))
}

func findExe(name string) string {
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	for _, p := range []string{filepath.Join(exeDir(), name), filepath.Join(home(), ".local", "bin", name),
		filepath.Join(home(), ".cargo", "bin", name)} {
		if fileExists(p) {
			return p
		}
	}
	p, _ := exec.LookPath(name)
	return p
}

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
	return append(append(env, "PYTHONUTF8=1"), deckEnv()...)
}

// childVar is the value the server gets: in a list with repeats, the last one wins.
func childVar(name string) string {
	value := ""
	for _, kv := range childEnv() {
		if k, v, _ := strings.Cut(kv, "="); strings.EqualFold(k, name) {
			value = v
		}
	}
	return value
}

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

func supervisor() int {
	b, _ := os.ReadFile(pidFile())
	pid, _ := strconv.Atoi(strings.TrimSpace(string(b)))
	if pid <= 0 || pid == os.Getpid() || !isThisProgram(pid) {
		return 0
	}
	return pid
}

var children sync.Map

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

func irohDaemonUp(ctlPath string) bool {
	b, err := os.ReadFile(ctlPath)
	if err != nil {
		return false
	}
	var ctl struct {
		Port  int    `json:"port"`
		Token string `json:"token"`
	}
	if json.Unmarshal(b, &ctl) != nil || ctl.Port <= 0 || ctl.Port > 65535 || ctl.Token == "" {
		return false
	}
	req, err := http.NewRequest("GET", fmt.Sprintf("http://127.0.0.1:%d/status", ctl.Port), nil)
	if err != nil {
		return false
	}
	req.Header.Set("Authorization", "Bearer "+ctl.Token)
	client := http.Client{Timeout: 300 * time.Millisecond}
	resp, err := client.Do(req)
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusOK
}

func run() error {
	root, err := serverRoot()
	if err != nil {
		return err
	}
	os.MkdirAll(stateDir(), 0o755)
	lock, err := acquireLock(pidFile() + ".lock")
	if err == nil {
		defer lock.Close()
	}
	if pid := supervisor(); pid != 0 {
		fmt.Printf("Deck is already running (deck run, pid %d)\n", pid)
		return nil
	} else if err != nil {
		fmt.Println("Deck is already running (deck run)")
		return nil
	}
	out, err := newRotatingWriter(filepath.Join(stateDir(), "server.log"), 10<<20)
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
	if oldFiles, err := filepath.Glob(filepath.Join(exeDir(), "deck-iroh.exe*.old")); err == nil {
		for _, old := range oldFiles {
			_ = os.Remove(old)
		}
	}
	ddir := dataDir()
	ctlPath := filepath.Join(ddir, "iroh-ctl.json")
	idPath := filepath.Join(ddir, "iroh.id")
	keyPath := filepath.Join(ddir, "iroh.key")
	daemonUp := irohDaemonUp(ctlPath)
	if !daemonUp && irohTaskRegistered() {
		startIrohTask()
		for i := 0; i < 16 && !daemonUp; i++ {
			time.Sleep(250 * time.Millisecond)
			daemonUp = irohDaemonUp(ctlPath)
		}
	}
	if daemonUp {
		log.Print("deck-iroh daemon already running independently")
	} else if iroh := findExe("deck-iroh"); iroh != "" {
		go keep("deck-iroh", out, func(int) *exec.Cmd {
			c := exec.Command(iroh, "daemon", "--key", keyPath,
				"--to", fmt.Sprintf("127.0.0.1:%d", port()+1), "--id-file", idPath,
				"--config", filepath.Join(ddir, "iroh.toml"), "--ctl-file", ctlPath)
			c.Env = append(childEnv(), "HOME="+home(), "DECK_DATA="+ddir)
			hide(c)
			return c
		})
	} else {
		log.Print("deck-iroh not found: no iroh tunnel")
	}
	for i := 0; i < 12; i++ {
		if fi, err := os.Stat(idPath); err == nil && fi.Size() > 0 {
			break
		}
		time.Sleep(250 * time.Millisecond)
	}
	keep("Deck server", out, func(fails int) *exec.Cmd {
		waitForPort()
		c := python(root, fails%2 == 1, "-m", "deck.server")
		c.Env = append(c.Env, fmt.Sprintf("DECK_PORT=%d", port()), fmt.Sprintf("DECK_TUNNEL_PORT=%d", port()+1),
			"DECK_SUPERVISED=1")
		return c
	})
	return nil
}

func openDeck(fragment, how string) error {
	if !deckUp() && supervisor() == 0 {
		exe, _ := os.Executable()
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
		url += "#" + fragment
	}
	if how == "window" || how == "chrome" {
		if err := openChrome(url); err == nil {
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

func stopDeck() error {
	pid := supervisor()
	if pid == 0 {
		return errors.New("Deck isn't running here (no `deck run`)")
	}
	if runtime.GOOS == "windows" {
		killTree(pid)
	} else if p, err := os.FindProcess(pid); err == nil {
		p.Signal(syscall.SIGTERM)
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
	msys := childVar("DECK_MSYS")
	if msys == "" {
		msys = filepath.Join(root, "msys")
	}
	c := exec.Command(filepath.Join(msys, "usr", "bin", "tmux.exe"), "kill-server")
	c.Env = append(childEnv(), "TMUX_TMPDIR="+filepath.Join(stateDir(), "tmux"))
	hide(c)
	c.Run()
	return nil
}

func dataDir() string {
	if d := childVar("DECK_DATA"); d != "" {
		return d
	}
	return configDir()
}

func stopBridges(data string) {
	files, _ := filepath.Glob(filepath.Join(data, "bridges", "*.json"))
	for _, f := range files {
		if pid := bridgePid(f); pid != 0 && isFileLocked(strings.TrimSuffix(f, ".json")+".lock") && isPython(pid) {
			killTree(pid)
		}
	}
}

func bridgePid(file string) int {
	b, _ := os.ReadFile(file)
	var m struct {
		Pid int `json:"pid"`
	}
	if json.Unmarshal(b, &m) != nil {
		return 0
	}
	return m.Pid
}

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
	case "run":
		err = run()
	case "stop":
		err = stopDeck()
	case "install", "uninstall":
		err = autostart(args[0] == "install")
	case "shortcut":
		err = shortcut()
	case "serve":
		var root string
		if root, err = serverRoot(); err == nil {
			c := python(root, false, append([]string{"deploy/deck-serve"}, os.Args[2:]...)...)
			c.Stdin, c.Stdout, c.Stderr = os.Stdin, os.Stdout, os.Stderr
			err = c.Run()
		}
	default:
		fmt.Fprintln(os.Stderr, "usage: deck [open [#fragment] | window [#fragment] | chrome [#fragment] | run | stop | install | uninstall | shortcut | serve [args]]")
		os.Exit(2)
	}
	if err != nil && appBuild() {
		alert(err.Error())
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "deck:", err)
		os.Exit(1)
	}
}
