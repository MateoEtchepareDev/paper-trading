"""Writes the REST OpenAPI document to web/openapi.json, without starting a server.

Run from the repo root with `uv run --directory .. python web/scripts/export-openapi.py`, or
`npm run api:openapi` in web/. The data directory is a temporary one, so nothing real is touched.
"""

import json
import os
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "openapi.json"


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data_dir:
        os.environ["PT_DATA_DIR"] = data_dir
        from papertrading.main import create_app

        spec = create_app().openapi()
    OUT.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
