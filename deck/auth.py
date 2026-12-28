"""The deck-pair command: show a pairing code and approve the device that uses it."""
import argparse
import os
import sys
import time
from typing import Any, cast

from .core import auth, config


def _print_qr(link: str) -> None:
    try:
        import qrcode  # noqa: PLC0415
    except ImportError:
        return
    q = cast(Any, qrcode).QRCode(border=1)
    q.add_data(link)
    q.print_ascii(invert=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="deck-pair", description="Pair a phone or browser with this Deck.")
    ap.add_argument("url", nargs="?", help="this Deck's address (default: first DECK_ORIGINS entry)")
    a = ap.parse_args(argv)
    base = a.url or os.environ.get("DECK_ORIGINS", "").split(",")[0] or ""
    c = auth.new_code("host")
    iroh = ""
    try:
        iroh = config.IROH_ID.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    is_public = bool(base) and base.startswith("https://")
    if not is_public and iroh:
        link = f"deck://pair?key={iroh}&name={config.HOST_NAME}&code={c['code']}"
    else:
        origin = (base or "http://127.0.0.1:8787").rstrip("/")
        link = f"{origin}/#pair={c['code']}"
        if iroh:
            link += f"&iroh={iroh}&name={config.HOST_NAME}"
    _print_qr(link)
    print(f"\nScan, or open on the device: {link}\nValid 5 minutes, once. Waiting for the device…")
    while time.time() < c["expires"]:
        p = auth.pending(c["code"])
        if p:
            ok = input(f'Allow "{p["name"]}"? [y/N] ').strip().lower() == "y"
            auth.decide(c["code"], "host", ok)
            print("Paired." if ok else "Refused.")
            return 0 if ok else 1
        time.sleep(1)
    print("Code expired.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
