"""Sign the bundled holiday calendar with the release RSA key.

Run locally with the repository-external private key:
  py -3 tools/sign_calendar.py goldpulse/holidays.json --key <private.pem>
The signature covers UTF-8 text with LF line endings.
"""

from __future__ import annotations

import argparse
import base64
from pathlib import Path

from sign_release import load_private_numbers, sign_data


def canonical_calendar_bytes(path: Path) -> bytes:
    text = Path(path).read_text(encoding="utf-8")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign GoldPulse holidays.json")
    parser.add_argument("calendar_path", type=Path)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    modulus, private_exponent = load_private_numbers(
        args.key.read_text(encoding="utf-8")
    )
    signature = sign_data(
        canonical_calendar_bytes(args.calendar_path), private_exponent, modulus
    )
    output = args.out or args.calendar_path.with_name(args.calendar_path.name + ".sig")
    output.write_text(
        base64.b64encode(signature).decode("ascii") + "\n", encoding="ascii"
    )
    print(f"signature written: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
