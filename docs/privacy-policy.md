# Privacy Policy for ___ deck

**Effective date:** December 22, 2026

**___ deck** (Deck) is an open-source Android companion app for connecting to your own Deck host computers. The developer does not operate a central backend server and does not collect, track, or sell your personal data.

## Data stored on your device

All configuration data stays locally on your device:

- **Saved hosts and pairing data:** Host names, Tailscale HTTPS addresses, iroh host public keys, and failover preferences are stored on-device in the app's `localStorage`, Android `SharedPreferences`, and local app data files (`deck.json`, `app.json`).
- **Pairing credentials:** When you pair with one of your Deck hosts, the host issues a `deck_device` session cookie stored in the Android WebView for that host's origin.
- **Optional local files and notes:** Files or notes you explicitly download from a Deck host through the app are saved locally on your device (for example under `Documents/Deck/`).

## Network connections

___ deck connects directly to the Deck host computers you add:

- **Encrypted iroh peer-to-peer tunnels:** When connecting via an iroh host key, the app establishes an end-to-end encrypted QUIC/TLS 1.3 connection (using hybrid post-quantum `X25519MLKEM768` key exchange when supported by both peers). Public iroh/n0 discovery and relay servers are used only to locate the host's public key and forward already-encrypted packets when a direct peer-to-peer connection cannot be established.
- **Tailscale / HTTPS endpoints:** When connecting via a `*.ts.net` URL, traffic goes directly over HTTPS to your own Tailscale endpoint.
- **Loopback forwarding:** For iroh tunnels, the app forwards encrypted tunnel traffic locally on `127.0.0.1` inside the device so the app's WebView can load your host's Deck interface.

Once connected, the app loads the web interface served by your own Deck host. Your host's Deck web page loads pinned frontend libraries (xterm.js, KaTeX, noVNC, CodeMirror) from jsDelivr with subresource integrity checks and fonts from Google Fonts.

## Permissions

- **Camera (`CAMERA`):** Used only on-device when you tap **Scan a pairing code** to read a host's pairing QR code. Camera frames are decoded locally inside the app using `jsQR` and are never recorded, stored, or transmitted.
- **Microphone (`RECORD_AUDIO`):** Used only while dictation is on, after you tap the microphone button. Where the audio goes depends on the voice model you choose in Settings and on your host:
  - **On-device model:** audio is processed on the phone. The model is downloaded through your Deck host, from Hugging Face, only when you ask for it.
  - **Your Deck host:** if your host has a speech-to-text service set up, audio is sent to your host, which passes it to the service you configured there.
  - **Android speech recognition:** audio goes to your phone's speech recognition service. Android may process it on the device or send it to that service's provider, under the provider's own privacy policy.

  The app does not save audio recordings, and the developer never receives them.

## Analytics, ads, and third-party sharing

___ deck contains no advertising SDKs, no analytics or telemetry SDKs, and no crash-reporting SDKs. The developer does not share your data with third parties. Services you choose to use, such as Android speech recognition or the agents on your hosts, handle data under their own terms.

## Data deletion

You control all data stored by the app:

- Remove a saved machine outside your Deck in the app under **Settings → General → More → Pair with another Deck**.
- Revoke a paired phone from any Deck host under **Settings → General → More → Devices**.
- Delete all local app data, saved hosts, and WebView cookies at any time by clearing the app's storage in Android Settings or uninstalling the app.

## Contact and source code

Source code, issue tracking, and support are available on GitHub:
https://github.com/ancorro/deck
