"""Create and sign the release manifest that binds a ZIP to its version and digest."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path

from sign_release import load_private_numbers, sign_data

MANIFEST_NAME = "update_manifest.json"


def manifest_bytes(version: str, asset_name: str, sha256: str) -> bytes:
    payload = {
        "schema": 1,
        "version": version,
        "asset": asset_name,
        "sha256": sha256,
    }
    return (
        json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip_path", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args(argv)
    zip_path = args.zip_path
    version = args.version.strip().lstrip("vV")
    if not zip_path.is_file():
        raise SystemExit(f"ZIP not found: {zip_path}")
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    data = manifest_bytes(version, zip_path.name, digest)
    out_dir = args.out_dir or zip_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / MANIFEST_NAME
    manifest_path.write_bytes(data)
    modulus, private_exponent = load_private_numbers(
        args.key.read_text(encoding="utf-8")
    )
    signature = sign_data(data, private_exponent, modulus)
    manifest_path.with_name(MANIFEST_NAME + ".sig").write_text(
        base64.b64encode(signature).decode("ascii") + "\n", encoding="ascii"
    )
    print(f"manifest written: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
