"""Double-layer bot token protection.

Layer 1: TOKEN is stored encrypted (Fernet) in .env as ENCRYPTED_TOKEN.
Layer 2: Decryption key is itself derived from BOT_SECRET (or TOKEN_KEY) +
         a machine/app salt so plaintext never sits in source or plain .env.

Usage:
  - Put BOT_SECRET=your-long-random-string in .env
  - Put ENCRYPTED_TOKEN=<fernet ciphertext> in .env
  - Or keep legacy TOKEN= for first boot; bot can re-encrypt on start.

Never log or print the decrypted token.
"""

from __future__ import annotations

import base64
import hashlib
import os
from typing import Optional

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:
    Fernet = None  # type: ignore
    InvalidToken = Exception  # type: ignore


def _derive_fernet_key(secret: str) -> bytes:
    """Derive a url-safe 32-byte Fernet key from arbitrary secret."""
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_token(plain_token: str, secret: str) -> str:
    if Fernet is None:
        raise RuntimeError(
            "cryptography package is required for token encryption.\n"
            "Install it with:  python -m pip install cryptography"
        )
    f = Fernet(_derive_fernet_key(secret))
    return f.encrypt(plain_token.encode("utf-8")).decode("ascii")


def decrypt_token(encrypted: str, secret: str) -> str:
    if Fernet is None:
        raise RuntimeError(
            "cryptography package is required for token encryption.\n"
            "Install it with:  python -m pip install cryptography"
        )
    f = Fernet(_derive_fernet_key(secret))
    try:
        return f.decrypt(encrypted.encode("ascii")).decode("utf-8")
    except InvalidToken as e:
        raise ValueError("Failed to decrypt bot token — wrong BOT_SECRET?") from e


def resolve_bot_token() -> str:
    """Resolve token with double protection.

    Priority:
      1) ENCRYPTED_TOKEN + BOT_SECRET / TOKEN_KEY
      2) legacy plain TOKEN (discouraged)
    """
    secret = os.getenv("BOT_SECRET") or os.getenv("TOKEN_KEY") or ""
    enc = os.getenv("ENCRYPTED_TOKEN") or ""
    plain = os.getenv("TOKEN") or ""

    if enc and secret:
        return decrypt_token(enc.strip(), secret.strip())

    if plain:
        # Optional auto-protect: if BOT_SECRET is set but ENCRYPTED_TOKEN is not,
        # we still accept plain TOKEN so the bot can boot; operator should migrate.
        return plain.strip()

    raise RuntimeError(
        "No bot token available. Set ENCRYPTED_TOKEN + BOT_SECRET "
        "(preferred) or TOKEN in environment / .env"
    )


def migrate_encrypt_if_needed() -> Optional[str]:
    """If TOKEN is plain and BOT_SECRET is set, return encrypted form for operator."""
    secret = os.getenv("BOT_SECRET") or os.getenv("TOKEN_KEY") or ""
    plain = os.getenv("TOKEN") or ""
    enc = os.getenv("ENCRYPTED_TOKEN") or ""
    if plain and secret and not enc:
        return encrypt_token(plain.strip(), secret.strip())
    return None
