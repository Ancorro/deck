"""Proofs two hosts exchange to show they hold the same Deck key without sending it."""
import hashlib
import hmac


def canonical_url_binding(netloc: str) -> str:
    raw = netloc.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        host_part = raw[:end + 1] if end >= 0 else raw
        rest = raw[end + 1:] if end >= 0 else ""
        port = rest[1:] if rest.startswith(":") else ""
    elif ":" in raw:
        host_part, port = raw.rsplit(":", 1)
    else:
        host_part, port = raw, ""
    host_part = host_part.rstrip(".")
    return f"url:{host_part}{f':{port}' if port and port != '443' else ''}"


def client_proof(key: str, nonce: str, binding: str) -> str:
    return hmac.new(key.encode("utf-8"), f"deck-site-verify-req:v2:{nonce}:{binding}".encode(), hashlib.sha256).hexdigest()


def server_proof(key: str, nonce: str, binding: str) -> str:
    return hmac.new(key.encode("utf-8"), f"deck-site-verify-res:v2:{nonce}:{binding}".encode(), hashlib.sha256).hexdigest()
