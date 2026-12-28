# Security

Deck gives whoever gets in a shell on your computer. It listens on `127.0.0.1` by default.

## Who gets in

| Way in | Pairing |
|---|---|
| The host itself, port 8787 | Not needed. Every process and user account on the host gets in, so run Deck only on a computer you alone use. |
| Local self-mirror port (derived from `iroh.id`) | Serves `/mirror` only on isolated `http://s<port>.localhost` origins. Rejects any `X-Forwarded-For` header and blocks all `/api/*` and Deck routes. |
| The iroh tunnel (`deck-iroh`), port 8788 (`deck/tcp/1`) | Always needed |
| Optional iroh service forwarding (`deck/svc/1`) | Cryptographically authenticated by peer iroh ID against the `allow` list in `~/.config/deck/iroh.toml` before any local socket is opened |
| Optional Tailscale (`tailscale serve`) to port 8787 | Needed, except from this host's own addresses in `DECK_LOCAL_IPS` |
| Your other hosts, with the shared host key | Not needed. The key gives full access. |

**Pairing.** A code works once and expires after 5 minutes. You approve the new device on the host or on the device
that made the code. The host stores only a hash of the device's secret. A paired device has full access until you remove
it in Settings → General → More → Devices, so remove a lost phone there.

**Daemon control API.** `deck-iroh daemon` binds a loopback-only control port recorded in `~/.config/deck/iroh-ctl.json`
(mode `0600`) protected by a fresh random bearer token.

**Site mirrors.** `/mirror` serves sites listed in `~/.config/deck/sites.json`, temporary `deck-serve` registrations,
auto-registered loopback plugin web apps, and (optionally) `tailscale serve` sites. Each mirrored site opens on its own
`http://s<port>.localhost:<port>` origin so mirrored code never sees Deck's cookie or API. Cross-host peer mirrors mint
short-lived, single-use tickets through host-key-authenticated `POST /api/mirror/ticket` (blocked from browser `/peer/`
proxying). Paired remote devices (over iroh or HTTPS) validate against synced `devices.json`, so removing a device ends
its mirror access across synced hosts; unpaired local PC browsers receive a bounded 1-hour peer mirror session over the
iroh tunnel. The sites themselves see a remote visitor (`192.0.2.1`).

**`DECK_AUTH`.** `on` (default) requires pairing. `auto` is open until the first device is approved. `off` turns pairing
off on port 8787. With `auto` or `off`, anyone who reaches port 8787 may get in. The tunnel always requires pairing.

**Host key.** `~/.config/deck/host-key` gives full access to every host that shares it. Copy it only to your own hosts.

## Reverse proxies

Never point a proxy at port 8787: its requests can look like the host's own browser and skip pairing. Point it at port
8788 and add its public address to `DECK_ORIGINS`.

## Agents

- With **Skip permissions (YOLO)** on, agents run commands without asking. It is off by default.
- Pi never asks for permission, whatever that setting is.
- **Agents can see sessions** and the shelf's **Agents** box control what Deck offers to agents. They are not a security
  boundary: any process on the host can already reach Deck.

- A custom interface's script runs in the Deck page with your access, so it can do anything you can do in Deck. Use only
  ones you or your agents made, or have read.

## Outside services

- The page loads fonts from Google Fonts, and libraries from jsDelivr that are pinned by hash.
- The tunnel is encrypted end to end. Public iroh servers help devices find each other and relay encrypted traffic.
- Phone alerts go through the ntfy server you choose. On ntfy.sh, anyone who knows the topic name can read them.
- Agents send your prompts and files to their own providers under those providers' terms.
