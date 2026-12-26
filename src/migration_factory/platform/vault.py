"""Fernet Secret Vault for Saved Platform Accounts (Fabric, Fabric Git, Databricks).

Never stores credentials in plaintext DB columns or mutates os.environ.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping

from cryptography.fernet import Fernet

logger = logging.getLogger(__name__)


class VaultDecryptionError(RuntimeError):
    """Raised when ciphertext cannot be decrypted with the active Fernet key."""


class SecretVault:
    def __init__(self, base_dir: str | Path, explicit_key: str | None = None) -> None:
        raw_key = explicit_key or os.getenv("MIGRATION_FACTORY_ENCRYPTION_KEY", "").strip()
        if raw_key:
            key_bytes = raw_key.encode("utf-8")
        else:
            key_bytes = self._local_file_key(Path(base_dir))
        self._fernet = Fernet(key_bytes)

    @staticmethod
    def _local_file_key(base: Path) -> bytes:
        base.mkdir(parents=True, exist_ok=True)
        key_file = base / ".vault_key"
        if key_file.exists():
            return key_file.read_bytes().strip()
        key_bytes = Fernet.generate_key()
        key_file.write_bytes(key_bytes)
        try:
            key_file.chmod(0o600)
        except OSError as exc:
            logger.warning("Could not restrict permissions on vault key file %s: %s", key_file, exc)
        return key_bytes

    def encrypt_dict(self, secrets: Mapping[str, Any]) -> str:
        clean = {str(k): str(v) for k, v in secrets.items() if v is not None and str(v).strip() != ""}
        if not clean:
            return ""
        payload = json.dumps(clean, sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(payload).decode("ascii")

    def decrypt_dict(self, ciphertext: str) -> dict[str, str]:
        if not ciphertext:
            return {}
        try:
            raw = self._fernet.decrypt(ciphertext.encode("ascii"))
            return dict(json.loads(raw.decode("utf-8")))
        except Exception as exc:
            raise VaultDecryptionError("Secret decryption failed: key mismatch or corrupted ciphertext.") from exc


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 4:
        return "••••"
    return f"••••••••{val[-4:]}"

