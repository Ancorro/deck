package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

var (
	runValue     = "Deck"
	irohTaskName = "Deck Iroh"
)

const runKey = `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`

func hide(c *exec.Cmd) {
	c.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x0800_0000}
}

func killTree(pid int) {
	c := exec.Command("taskkill.exe", "/T", "/F", "/PID", strconv.Itoa(pid))
	hide(c)
	c.Run()
}

func tasklistRow(pid int) string {
	c := exec.Command("tasklist.exe", "/FI", fmt.Sprintf("PID eq %d", pid), "/FO", "CSV", "/NH")
	hide(c)
	out, err := c.Output()
	if err != nil {
		return ""
	}
	return strings.ToLower(string(out))
}

func isThisProgram(pid int) bool {
	exe, _ := os.Executable()
	line := tasklistRow(pid)
	for _, name := range []string{filepath.Base(exe), "deck.exe", "deck-app.exe"} {
		if strings.HasPrefix(line, strings.ToLower(`"`+name+`"`)) {
			return true
		}
	}
	return false
}

func shortcut() error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	app := filepath.Join(filepath.Dir(exe), "deck-app.exe")
	if !fileExists(app) {
		return fmt.Errorf("deck-app.exe is not next to %s", filepath.Base(exe))
	}
	dir := filepath.Join(os.Getenv("APPDATA"), "Microsoft", "Windows", "Start Menu", "Programs")
	name := "Deck"
	if t := linkTarget(filepath.Join(dir, "Deck.lnk")); t != "" && !strings.EqualFold(t, app) && !strings.EqualFold(t, exe) {
		name = "Deck app"
	}
	script := fmt.Sprintf(`$s = (New-Object -ComObject WScript.Shell).CreateShortcut(%s); $s.TargetPath = %s; `+
		`$s.WorkingDirectory = %s; $s.IconLocation = %s; $s.Description = 'Deck: your agents and terminals'; $s.Save()`,
		psQuote(filepath.Join(dir, name+".lnk")), psQuote(app), psQuote(filepath.Dir(app)), psQuote(app+",0"))
	c := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script)
	hide(c)
	if out, err := c.CombinedOutput(); err != nil {
		return fmt.Errorf("shortcut: %s", strings.TrimSpace(string(out)))
	}
	fmt.Printf("Start menu: %s (opens %s)\n", name, app)
	return nil
}

func linkTarget(lnk string) string {
	if !fileExists(lnk) {
		return ""
	}
	c := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
		"(New-Object -ComObject WScript.Shell).CreateShortcut("+psQuote(lnk)+").TargetPath")
	hide(c)
	out, _ := c.Output()
	return strings.TrimSpace(string(out))
}

func psQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }

func alert(text string) {
	t, _ := syscall.UTF16PtrFromString(text)
	title, _ := syscall.UTF16PtrFromString("Deck")
	syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(t)), uintptr(unsafe.Pointer(title)), 0x10)
}

func irohTaskRegistered() bool {
	c := exec.Command("schtasks.exe", "/Query", "/TN", irohTaskName)
	hide(c)
	return c.Run() == nil
}

func startIrohTask() {
	script := fmt.Sprintf(`Start-ScheduledTask -TaskName %s -ErrorAction SilentlyContinue`, psQuote(irohTaskName))
	c := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script)
	hide(c)
	_ = c.Run()
}

func irohAutostart(on bool, irohExe string) error {
	if !on {
		script := fmt.Sprintf(
			`Unregister-ScheduledTask -TaskName %s -Confirm:$false -ErrorAction SilentlyContinue`,
			psQuote(irohTaskName),
		)
		c := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script)
		hide(c)
		_ = c.Run()
		return nil
	}
	if !fileExists(irohExe) {
		return nil
	}
	conhost := filepath.Join(os.Getenv("WINDIR"), "System32", "conhost.exe")
	script := fmt.Sprintf(
		`$u = [Security.Principal.WindowsIdentity]::GetCurrent().Name; `+
			`$a = New-ScheduledTaskAction -Execute %s -Argument %s; `+
			`$t = New-ScheduledTaskTrigger -AtLogOn -User $u; `+
			`$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([timespan]::Zero) -MultipleInstances IgnoreNew -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1); `+
			`Register-ScheduledTask -TaskName %s -Action $a -Trigger $t -Settings $s -User $u -RunLevel Limited -Force | Out-Null`,
		psQuote(conhost),
		psQuote(fmt.Sprintf(`--headless "%s" daemon`, irohExe)),
		psQuote(irohTaskName),
	)
	c := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script)
	hide(c)
	if out, err := c.CombinedOutput(); err != nil {
		return fmt.Errorf("iroh task: %s", strings.TrimSpace(string(out)))
	}
	return nil
}

func autostart(on bool) error {
	args := []string{"delete", runKey, "/v", runValue, "/f"}
	exe, err := os.Executable()
	if on {
		if err != nil {
			return err
		}
		conhost := filepath.Join(os.Getenv("WINDIR"), "System32", "conhost.exe")
		args = []string{"add", runKey, "/v", runValue, "/t", "REG_SZ", "/d",
			fmt.Sprintf(`"%s" --headless "%s" run`, conhost, exe), "/f"}
	}
	c := exec.Command("reg.exe", args...)
	hide(c)
	if out, err := c.CombinedOutput(); err != nil {
		return fmt.Errorf("reg %s: %s", args[0], strings.TrimSpace(string(out)))
	}
	irohExe := ""
	if exe != "" {
		irohExe = filepath.Join(filepath.Dir(exe), "deck-iroh.exe")
	}
	return irohAutostart(on, irohExe)
}

var (
	kernel32     = syscall.NewLazyDLL("kernel32.dll")
	lockFileEx   = kernel32.NewProc("LockFileEx")
	unlockFileEx = kernel32.NewProc("UnlockFileEx")
)

const (
	lockfileFailImmediately = 0x1
	lockfileExclusiveLock   = 0x2
)

func acquireLock(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	var ol syscall.Overlapped
	r1, _, err := lockFileEx.Call(f.Fd(), lockfileExclusiveLock|lockfileFailImmediately, 0, 1, 0, uintptr(unsafe.Pointer(&ol)))
	if r1 == 0 {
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
	var ol syscall.Overlapped
	r1, _, _ := lockFileEx.Call(f.Fd(), lockfileExclusiveLock|lockfileFailImmediately, 0, 1, 0, uintptr(unsafe.Pointer(&ol)))
	if r1 == 0 {
		return true
	}
	unlockFileEx.Call(f.Fd(), 0, 1, 0, uintptr(unsafe.Pointer(&ol)))
	return false
}

func isPython(pid int) bool { return strings.HasPrefix(tasklistRow(pid), `"python`) }
