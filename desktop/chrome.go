package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

const defaultChromeCDPPort = "9224"

func chromePath() string {
	var cands []string
	switch runtime.GOOS {
	case "windows":
		for _, env := range []string{"ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"} {
			if d := os.Getenv(env); d != "" {
				cands = append(cands, filepath.Join(d, "Google", "Chrome", "Application", "chrome.exe"))
			}
		}
		for _, env := range []string{"ProgramFiles(x86)", "ProgramFiles"} {
			if d := os.Getenv(env); d != "" {
				cands = append(cands, filepath.Join(d, "Microsoft", "Edge", "Application", "msedge.exe"))
			}
		}
	case "darwin":
		cands = []string{"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
			"/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"}
	default:
		for _, n := range []string{"google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"} {
			if p, err := exec.LookPath(n); err == nil {
				return p
			}
		}
	}
	for _, p := range cands {
		if fileExists(p) {
			return p
		}
	}
	return ""
}

func chromeArgs(url, profile, portEnv string) []string {
	args := []string{"--app=" + url, "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check",
		"--window-size=1500,950"}
	port := strings.TrimSpace(portEnv)
	switch strings.ToLower(port) {
	case "0", "off", "false":
		return args
	}
	if n, err := strconv.Atoi(port); err != nil || n < 1 || n > 65535 {
		port = defaultChromeCDPPort
	}
	return append(args, "--remote-debugging-port="+port, "--remote-debugging-address=127.0.0.1")
}

func openChrome(url string) error {
	exe := chromePath()
	if exe == "" {
		return errors.New("Chrome (or Edge) isn't installed")
	}
	c := exec.Command(exe, chromeArgs(url, filepath.Join(stateDir(), "chrome"), os.Getenv("DECK_CHROME_CDP_PORT"))...)
	if err := c.Start(); err != nil {
		return err
	}
	return c.Process.Release()
}
