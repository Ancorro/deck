# Google Play Store Submission Guide (`___ deck`)

Actionable checklist for building, configuring, and submitting the Android companion app (`dev.deck.app`, display name `___ deck`) to Google Play Console.

## 1. Keystore, signed `.aab`, and Play App Signing

Create an upload keystore once (skip if you already have `deck.keystore` and back it up offline; `*.keystore` is gitignored):

```bash
keytool -genkeypair -keystore deck-upload.keystore -alias deck \
  -keyalg RSA -keysize 4096 -validity 36500
```

Build a clean public Android App Bundle (`.aab`) with an empty initial host list:

```bash
DECK_APP_VERSION=0.6.0 \
DECK_BUILD_AAB=1 \
DECK_KEYSTORE=/path/to/deck-upload.keystore \
DECK_KEYSTORE_PASS='<keystore-password>' \
app/build.sh
```

Notes:
- `DECK_APP_VERSION` sets `versionName` and computes `versionCode` (`major * 10000 + minor * 100 + patch`, e.g. `0.6.0` -> `600`), ensuring each release increments `versionCode`.
- Keep `DECK_ABIS` at the default (`arm64-v8a`) for release builds.
- In Play Console (**Setup -> App signing**), enroll in **Play App Signing** (required for new apps). Let Google manage the app signing key and use `deck-upload.keystore` solely as your upload key.
- If distributing both GitHub APKs and Play Store builds, keep the upload keystore backed up securely and do not lose it; Play Support must reset lost upload keys.

## 2. Privacy Policy URL

Publish [docs/privacy-policy.md](privacy-policy.md) and enter its raw or rendered public HTTPS URL in Play Console (**App content -> Privacy policy**), for example:

```text
https://github.com/ancorro/deck/blob/main/docs/privacy-policy.md
```

## 3. Data Safety Form Answers

In **App content -> Data safety**:

1. **Does your app collect or share any of the required user data types?** -> **No**
   - The developer runs no central backend, telemetry, analytics, ad SDK, or crash-reporting SDK.
   - Host addresses and iroh keys stay in local app storage (`localStorage`, `SharedPreferences`, `deck.json`, `app.json`).
   - QR code scanning (`CAMERA`) decodes frames locally in-memory with `jsQR`.
   - Voice dictation (`RECORD_AUDIO`) hands audio only to Android's system `RecognitionService`.
   - All host communication goes directly between the user's device and the user's own Deck host(s) over encrypted iroh QUIC/TLS 1.3 tunnels or HTTPS.
2. **Is all of the user data collected by your app encrypted in transit?** -> N/A when **No** is selected above (if asked in any follow-up, note traffic to hosts is encrypted via iroh QUIC/TLS 1.3 or HTTPS).
3. **Do you provide a way for users to request that their data is deleted?** -> N/A when **No** is selected above (users remove all local data via Android **Clear storage** or uninstall, and revoke pairing on their host).

## 4. Permission Justifications

If Play Console requests declarations or review notes for sensitive permissions:

- **`android.permission.CAMERA`**:
  Used only when the user taps **Scan a pairing code** on the host setup screen to scan a QR code displayed by their own Deck computer. QR decoding runs entirely on-device using the bundled `jsQR` library; no images or video are recorded, stored, or sent off-device.
- **`android.permission.RECORD_AUDIO`**:
  Used only when the user taps the microphone dictation button in a chat composer. Audio is routed to Android's built-in `SpeechRecognizer` (`RecognitionService`, preferring on-device recognition on Android 13+ when available) to transcribe speech into text in the message box. No audio is recorded or stored by the app.

## 5. Store Listing Text and Graphics

- **App name:** `___ deck`
- **Short description (68 / 80 chars max):**
  ```text
  Control coding agents and terminals on your own PCs from your phone.
  ```
- **Full description:**
  ```text
  ___ deck is the Android companion app for Deck, a self-hosted workspace for running and steering AI coding agents and terminal sessions on your own computers.

  Connect from anywhere without opening firewall ports or relying on a cloud account. The app links directly to your Linux, WSL, or Windows Deck hosts over an end-to-end encrypted peer-to-peer iroh tunnel or your Tailscale HTTPS address.

  Features:
  - Agent chats: Stream replies from Claude Code, Codex, OpenCode, Pi, Gemini, and ACP agents with expandable thinking blocks, inline tool activity, live checklists, and tappable prompt/permission buttons.
  - Persistent sessions: Agents run as detached processes on your computer, so tasks keep running when your phone locks or loses signal.
  - Terminal access: Full shell sessions with a mobile key row (Esc, Tab, arrows, Ctrl+C) and touch scrollback.
  - Board and shelf: View shared agent status cards, notes, links, and saved files across all your paired hosts.
  - Voice dictation and QR pairing: Dictate prompts using Android speech recognition and pair new computers by scanning a pairing QR code.

  Requirements:
  - Requires a Deck host running on at least one computer you control (Linux, WSL, or Windows). Setup instructions and open-source host software are available at https://github.com/ancorro/deck.
  ```

- **Graphic assets:**
  - **App icon (`512x512` PNG, 32-bit, no alpha):** Export from `deck/static/icon.svg` (or `deck/static/icon-maskable.svg`). Not currently checked in as a PNG; generate before upload.
  - **Feature graphic (`1024x500` PNG or JPEG):** Not currently in the repo. Generate using the Deck dark surface (`#141414`), accent (`#ff4f12`), and the mark from `deck/static/icon.svg`.
  - **Phone screenshots (at least 2, PNG/JPEG, min side >= 320 px, aspect ratio <= 2:1):**
    Existing phone screenshots in the repo:
    - `docs/img/pad-dark.png` (390x844)
    - `docs/img/pad.png` (390x844)
    - `docs/img/terminal-dark.png` (390x844)
    - `docs/img/terminal.png` (390x844)
    Note: `390x844` has an aspect ratio of ~2.16:1, which slightly exceeds Google Play's 2:1 maximum aspect ratio. Crop or re-capture at 9:16 (for example `1080x1920` or `390x780`) before uploading to Play Console. (`docs/img/desktop.png` and `docs/img/desktop-dark.png` are `1280x760` desktop captures and can be used for 16:9/tablet slots if needed.)

## 6. Reviewer "App Access" Instructions

Because `___ deck` starts with an empty host list and connects to the user's own self-hosted Deck computer, fill out **App content -> App access -> All or some functionality is restricted** and provide testing instructions:

1. **Provide a live demo pairing link / QR and pre-approve or auto-approve the test session (recommended):**
   Run an isolated test Deck instance (see `docs/install.md` -> *Testing next to a real install*), generate a pairing link/QR (`deck-pair`), and include the pairing link or QR details and test steps in the Play Console **App access** instructions. Keep the test host online during review and approve the reviewer's pairing request (or set `DECK_AUTH=auto` on an isolated Tailscale test instance if testing via Tailscale rather than tunnel).
2. **Explain the flow to the reviewer:**
   - Launch `___ deck`.
   - Tap **Scan a pairing code** (or paste the provided pairing link into **Pairing link or host address** and tap **Add**).
   - Confirm adding the host when prompted.
   - Once connected and paired, the reviewer can open agent chats, the terminal tab, the Board, the Shelf, and test voice dictation.
3. **Self-updating note for Play review:**
   Google Play builds disable in-app APK self-updating (the **App** APK download/update control in host **Settings → General → More** is not used for Play-distributed builds; updates are delivered exclusively through Google Play).

## 7. Personal Developer Account 14-Day Closed Test

If submitting from a personal Google Play Developer account created after November 2023, Google requires a **closed test** before you can apply for production access:

1. Create a **Closed testing** track release with your signed `.aab`.
2. Recruit at least **12 testers** (opted in via the Play testing opt-in link) and keep the closed test running continuously for at least **14 days**.
3. After the 14-day period completes, submit the production access questionnaire in Play Console before promoting the release to **Production**.
