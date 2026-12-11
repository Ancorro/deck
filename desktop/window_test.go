package main

import (
	"strings"
	"testing"
)

func TestChromeArgs(t *testing.T) {
	base := []string{"--app=http://127.0.0.1:8787/?pc&chrome=1", "--user-data-dir=P", "--no-first-run",
		"--no-default-browser-check", "--window-size=1500,950"}
	cdp := func(port string) []string {
		return append(append([]string{}, base...), "--remote-debugging-port="+port, "--remote-debugging-address=127.0.0.1")
	}
	for _, c := range []struct {
		env  string
		want []string
	}{{"", cdp("9224")}, {"9300", cdp("9300")}, {"junk", cdp("9224")}, {"off", base}, {"0", base}} {
		got := chromeArgs("http://127.0.0.1:8787/?pc&chrome=1", "P", c.env)
		if strings.Join(got, " ") != strings.Join(c.want, " ") {
			t.Errorf("chromeArgs(env %q) = %q, want %q", c.env, got, c.want)
		}
	}
}
