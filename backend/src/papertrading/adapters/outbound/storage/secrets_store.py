"""API keys of the model connection, in `data_dir/secrets.json` (F32). On POSIX the file is
owner-only (chmod 600); on Windows it inherits the user profile's ACL. Nothing returns a key to a
caller except the model client that needs it."""

import json
import os
from pathlib import Path


class SecretsStore:
    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / "secrets.json"

    def get(self, name: str) -> str | None:
        value = self._read().get(name)
        return value or None

    def set(self, name: str, value: str | None) -> None:
        data = self._read()
        if value:
            data[name] = value
        else:
            data.pop(name, None)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_suffix(".tmp")
        temp.write_text(json.dumps(data), encoding="utf-8")
        _restrict(temp)
        os.replace(temp, self._path)

    def _read(self) -> dict[str, str]:
        if not self._path.exists():
            return {}
        try:
            raw: object = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise RuntimeError("secrets.json cannot be read; fix or remove the file") from None
        if not isinstance(raw, dict):
            raise RuntimeError("secrets.json has an unexpected shape")
        return {str(k): str(v) for k, v in raw.items()}  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]


def _restrict(path: Path) -> None:
    if os.name == "posix":
        os.chmod(path, 0o600)
