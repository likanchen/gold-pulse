"""Verify signed calendar data against the public key embedded in the app."""

from __future__ import annotations

import argparse
import base64
import binascii
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TOOLS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from sign_calendar import canonical_calendar_bytes  # noqa: E402

from goldpulse.updater import verify_data_signature  # noqa: E402


def verify_data_dir(data_dir: Path) -> list[str]:
    """Return human-readable errors for unsigned or invalid calendar files."""

    root = Path(data_dir)
    holiday_path = root / "holidays.json"
    files = ([holiday_path] if holiday_path.is_file() else []) + sorted(
        (root / "market_calendars").glob("*.json")
    )
    errors: list[str] = []
    if not files:
        return [f"no calendar JSON files found under {root}"]
    for path in files:
        label = path.relative_to(root).as_posix()
        signature_path = path.with_name(path.name + ".sig")
        if not signature_path.is_file():
            errors.append(f"{label}: missing signature {signature_path.name}")
            continue
        try:
            signature = base64.b64decode(
                "".join(signature_path.read_text(encoding="ascii").split()),
                validate=True,
            )
        except (OSError, UnicodeError, binascii.Error, ValueError) as exc:
            errors.append(f"{label}: invalid signature file ({exc})")
            continue
        try:
            data = canonical_calendar_bytes(path)
        except (OSError, UnicodeError) as exc:
            errors.append(f"{label}: cannot read calendar ({exc})")
            continue
        if not signature or not verify_data_signature(data, signature):
            errors.append(f"{label}: signature does not match the embedded public key")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", type=Path)
    args = parser.parse_args(argv)
    errors = verify_data_dir(args.data_dir)
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        print(f"calendar signature verification failed: {len(errors)} error(s)")
        return 1
    print("all calendar JSON files have valid signatures for the embedded public key")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
