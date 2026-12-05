package main

import (
	"net/url"
	"strconv"
	"strings"
)

const defaultWebViewCDPPort = "9223"

// webURL: only http(s) pages go to the app window's Web view pane or the default browser (window_windows.go): rundll32's
// FileProtocolHandler (browse) would run a file: link or another scheme it is handed.
func webURL(u string) bool {
	p, err := url.Parse(u)
	return err == nil && (p.Scheme == "http" || p.Scheme == "https") && p.Host != ""
}

// webviewCDPArgs appends --remote-debugging-port to WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS so Playwright MCP can attach
// to Deck's WebView2 window and Web view pane. DECK_WEBVIEW_CDP_PORT overrides the port ("0"/"off" disables).
func webviewCDPArgs(existing, portEnv string) string {
	port := strings.TrimSpace(portEnv)
	if strings.EqualFold(port, "0") || strings.EqualFold(port, "off") || strings.EqualFold(port, "false") {
		return existing
	}
	if strings.Contains(strings.ToLower(existing), "--remote-debugging-port") {
		return existing
	}
	if n, err := strconv.Atoi(port); err != nil || n < 1 || n > 65535 {
		port = defaultWebViewCDPPort
	}
	flag := "--remote-debugging-port=" + port
	if strings.TrimSpace(existing) == "" {
		return flag
	}
	return strings.TrimSpace(existing) + " " + flag
}
