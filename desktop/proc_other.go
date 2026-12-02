//go:build !windows

package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

// hide starts c in its own process group, so killTree reaches what it starts (uv's Python).
func hide(c *exec.Cmd) {
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
}

func killTree(pid int) {
	syscall.Kill(-pid, syscall.SIGTERM)
}

func isThisProgram(pid int) bool {
	out, err := exec.Command("ps", "-p", strconv.Itoa(pid), "-o", "comm=").Output()
	exe, _ := os.Executable()
	return err == nil && filepath.Base(strings.TrimSpace(string(out))) == filepath.Base(exe)
}

func shortcut() error { return errors.New("the Start menu entry is Windows-only") }

func alert(string) {}

func autostart(bool) error {
	return errors.New("autostart is Windows-only; on Linux, deploy/install.sh sets up the deck and deck-iroh services")
}

func acquireLock(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}

func isFileLocked(path string) bool {
	f, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		return false
	}
	defer f.Close()
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return true
	}
	syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
	return false
}

// isPython: pid runs a Python (a chat bridge; deck/bridges.py starts them on the server's Python).
func isPython(pid int) bool {
	out, err := exec.Command("ps", "-p", strconv.Itoa(pid), "-o", "comm=").Output()
	return err == nil && strings.HasPrefix(strings.TrimSpace(string(out)), "python")
}
