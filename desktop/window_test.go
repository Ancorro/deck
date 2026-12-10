package main

import (
	"strings"
	"testing"
)

// The app window hands only web pages to the default browser or the Web view's pane: rundll32's FileProtocolHandler
// (browse) would run a file: link or another scheme it was given.
func TestWebURL(t *testing.T) {
	for u, want := range map[string]bool{
		"https://example.com/page":          true,
		"http://127.0.0.1:8787/?pc":         true,
		"HTTPS://EXAMPLE.COM/upper-is-fine": true,
		"file:///C:/Windows/notepad.exe":    false,
		"javascript:alert(1)":               false,
		"ms-settings:":                      false,
		"mailto:someone@example.com":        false,
		"https:no-host":                     false,
		`C:\Windows\System32\calc.exe`:      false,
		`\\server\share\run.exe`:            false,
		"":                                  false,
	} {
		if got := webURL(u); got != want {
			t.Errorf("webURL(%q) = %v, want %v", u, got, want)
		}
	}
}

func TestWebViewCDPArgs(t *testing.T) {
	cases := []struct {
		existing, portEnv, want string
	}{
		{"", "", "--remote-debugging-port=9223"},
		{"--lang=en-US", "", "--lang=en-US --remote-debugging-port=9223"},
		{"", "9229", "--remote-debugging-port=9229"},
		{"", "0", ""},
		{"--lang=en-US", "off", "--lang=en-US"},
		{"--remote-debugging-port=9222", "9229", "--remote-debugging-port=9222"},
		{"", "not-a-port", "--remote-debugging-port=9223"},
	}
	for _, c := range cases {
		if got := webviewCDPArgs(c.existing, c.portEnv); got != c.want {
			t.Errorf("webviewCDPArgs(%q, %q) = %q, want %q", c.existing, c.portEnv, got, c.want)
		}
	}
}

func TestChromeArgs(t *testing.T) {
	base := []string{"--app=http://127.0.0.1:8787/?pc", "--user-data-dir=P", "--no-first-run",
		"--no-default-browser-check", "--window-size=1500,950"}
	cdp := func(port string) []string {
		return append(append([]string{}, base...), "--remote-debugging-port="+port, "--remote-debugging-address=127.0.0.1")
	}
	for _, c := range []struct {
		env  string
		want []string
	}{{"", cdp("9224")}, {"9300", cdp("9300")}, {"junk", cdp("9224")}, {"off", base}, {"0", base}} {
		got := chromeArgs("http://127.0.0.1:8787/?pc", "P", c.env)
		if strings.Join(got, " ") != strings.Join(c.want, " ") {
			t.Errorf("chromeArgs(env %q) = %q, want %q", c.env, got, c.want)
		}
	}
}
