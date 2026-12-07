"""The admin token: 32 random bytes, kept in data_dir/admin_token and reused across restarts."""

import os
import secrets
from pathlib import Path

TOKEN_FILE = "admin_token"
TOKEN_BYTES = 32


def load_or_create_admin_token(data_dir: Path) -> str:
    path = data_dir / TOKEN_FILE
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
        path.unlink()
    data_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    return token
