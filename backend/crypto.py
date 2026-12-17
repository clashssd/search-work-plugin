"""
Search Work — shared crypto helpers (AES-GCM).
One key file (PLUGIN_DIR/.key) is shared between config.json and vault.db fields.
Per-field encrypt: base64(nonce(12) + ciphertext).
"""
from __future__ import annotations

import base64
import os
import sys
import threading
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if getattr(sys, "frozen", False):
    # PyInstaller one-file: exe lives in backend/ subdir of install dir.
    # PLUGIN_DIR = exe's parent's parent (the "search-work" install root).
    exe_dir = Path(sys.argv[0]).resolve().parent
    PLUGIN_DIR = exe_dir.parent
else:
    PLUGIN_DIR = Path(__file__).resolve().parent.parent
KEY_FILE = PLUGIN_DIR / ".key"

_key_lock = threading.Lock()
_key_cache: bytes | None = None


def _load_or_create_key() -> bytes:
    global _key_cache
    with _key_lock:
        if _key_cache is not None:
            return _key_cache
        if KEY_FILE.exists():
            _key_cache = KEY_FILE.read_bytes()
            return _key_cache
        key = os.urandom(32)
        KEY_FILE.write_bytes(key)
        try:
            KEY_FILE.chmod(0o600)
        except Exception:
            pass
        _key_cache = key
        return key


def key() -> bytes:
    return _load_or_create_key()


def encrypt_field(plain: str) -> str:
    """AES-GCM encrypt a string field. Returns base64(nonce(12)+ct)."""
    if not plain:
        return ""
    k = key()
    nonce = os.urandom(12)
    ct = AESGCM(k).encrypt(nonce, plain.encode("utf-8"), None)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt_field(blob: str) -> str:
    """Reverse of encrypt_field. Returns '' for empty input.
    Falls back to raw value if it is not valid base64 ciphertext
    (used by the one-time plaintext→encrypted migration)."""
    if not blob:
        return ""
    try:
        raw = base64.b64decode(blob.encode("ascii"))
        nonce, ct = raw[:12], raw[12:]
        return AESGCM(key()).decrypt(nonce, ct, None).decode("utf-8")
    except Exception:
        # Legacy plaintext value — leave as-is (caller migrates separately).
        return blob


def is_encrypted(blob: str) -> bool:
    """Heuristic: encrypted fields are base64 with length >= 40 (12B nonce + >=1B ct)."""
    if not blob or len(blob) < 40:
        return False
    try:
        raw = base64.b64decode(blob.encode("ascii"))
        return len(raw) >= 13
    except Exception:
        return False
