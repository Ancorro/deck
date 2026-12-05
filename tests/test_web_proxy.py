"""Regression tests for SSRF-hardened Web view probe and opaque-sandboxed proxy routes."""
from __future__ import annotations

import socket

import pytest

from deck import config, server, site
from deck.api import web_proxy


@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(site, "_state", {"role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {}})
    return await aiohttp_client(server.make_app())


@pytest.mark.parametrize("bad_url", [
    "",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "http://user:pass@example.com/",
    "http://127.0.0.1:8787/",
    "http://[::1]:8787/",
    "http://10.0.0.1/",
    "http://172.16.0.1/",
    "http://192.168.1.1/",
    "http://100.64.0.1/",
    "http://169.254.169.254/latest/meta-data/",
    "http://[::ffff:127.0.0.1]/",
    "https://localhost/",
    "https://my-host.ts.net/",
    "https://printer.local/",
])
async def test_web_probe_and_proxy_reject_ssrf_and_local_urls(client, bad_url):
    r1 = await client.get("/api/web/probe", params={"url": bad_url})
    r2 = await client.get("/api/web/proxy", params={"url": bad_url})
    assert r1.status == 400 and r2.status == 400


async def test_web_probe_rejects_dns_resolving_to_private_or_tailnet_ip(client, monkeypatch):
    async def fake_getaddrinfo(self, host, port, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("100.64.0.42", 443))]

    import asyncio
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", fake_getaddrinfo)
    r = await client.get("/api/web/probe", params={"url": "https://rebind.example/profile"})
    assert r.status == 400
    assert "private or local IP" in (await r.json())["error"]


async def test_web_proxy_rejects_redirect_to_loopback(client, monkeypatch):
    async def fake_getaddrinfo(self, host, port, **kw):
        ip = "140.82.112.4" if host == "public.example" else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))]

    async def fake_fetch_hop(method, url, entries, timeout, *, read_body):
        return 302, {"Location": "http://127.0.0.1:8787/api/settings"}, "http://127.0.0.1:8787/api/settings", b""

    import asyncio
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(web_proxy, "_fetch_hop", fake_fetch_hop)
    r = await client.get("/api/web/proxy", params={"url": "https://public.example/"})
    assert r.status == 400


def test_framing_blocked_and_rewrite_html():
    assert web_proxy.framing_blocked({"X-Frame-Options": "DENY"}) == (True, "x-frame-options")
    assert web_proxy.framing_blocked({"X-Frame-Options": "SAMEORIGIN"}) == (True, "x-frame-options")
    assert web_proxy.framing_blocked({"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"}) == (
        True, "csp-frame-ancestors"
    )
    assert web_proxy.framing_blocked({"Content-Security-Policy": "frame-ancestors *"}) == (False, "")
    assert web_proxy.framing_blocked({}) == (False, "")

    raw = (
        b"<!doctype html><html><head>"
        b'<meta http-equiv="Content-Security-Policy" content="script-src \'none\'">'
        b'<base href="/Ancorro">'
        b"<title>Ancorro</title></head><body><h1>Hi</h1></body></html>"
    )
    out = web_proxy.rewrite_proxy_html(raw, "https://github.com/Ancorro").decode("utf-8")
    assert '<base href="https://github.com/Ancorro">' in out
    assert "http-equiv" not in out
    assert "deck-web-nav" in out


async def test_web_probe_and_proxy_headers_enforce_opaque_sandbox(client, monkeypatch):
    calls = []

    async def fake_fetch(raw_url, method, timeout, *, read_body):
        calls.append((raw_url, method, read_body))
        if method == "HEAD":
            return (
                "https://github.com/Ancorro",
                200,
                {"Content-Type": "text/html; charset=utf-8", "X-Frame-Options": "deny"},
                b"",
            )
        return (
            "https://github.com/Ancorro",
            200,
            {"Content-Type": "text/html; charset=utf-8", "X-Frame-Options": "deny"},
            b"<html><head><title>Ancorro</title></head><body><a href='/Ancorro/deck'>deck</a></body></html>",
        )

    monkeypatch.setattr(web_proxy, "_fetch_validated", fake_fetch)
    probe = await client.get("/api/web/probe", params={"url": "https://github.com/Ancorro"})
    assert probe.status == 200
    pdata = await probe.json()
    assert pdata["frameable"] is False and pdata["reason"] == "x-frame-options"

    proxied = await client.get("/api/web/proxy", params={"url": "https://github.com/Ancorro"})
    assert proxied.status == 200
    csp = proxied.headers.get("Content-Security-Policy", "")
    assert "sandbox" in csp and "frame-ancestors 'self'" in csp
    assert "allow-same-origin" not in csp and "allow-top-navigation" not in csp
    assert proxied.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert proxied.headers.get("X-Content-Type-Options") == "nosniff"
    body = await proxied.text()
    assert '<base href="https://github.com/Ancorro">' in body
    assert "deck-web-nav" in body

    err_resp = web_proxy._proxy_error_html("<script>alert(1)</script>", "bad <b>err</b>", 'https://x.test/"')
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in err_resp.text
    assert "<script>alert" not in err_resp.text
    assert "allow-popups" in err_resp.headers["Content-Security-Policy"]
