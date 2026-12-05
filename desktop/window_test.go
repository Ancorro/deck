package main

import "testing"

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
