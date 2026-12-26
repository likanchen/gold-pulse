"""Sign every global market calendar JSON with the release RSA key.

Usage:
  py -3 tools/sign_market_calendars.py --key <private.pem>

Signatures cover canonical UTF-8 text with LF line endings and are written
next to each JSON file as <name>.json.sig.
"""

from __future__ import annotations

import argparse
import base64
from pathlib import Path

from sign_release import load_private_numbers, sign_data

ROOT = Path(__file__).resolve().parents[1]


def canonical_bytes(path: Path) -> bytes:
    text = Path(path).read_text(encoding="utf-8")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign GoldPulse market calendars")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument(
        "--calendar-dir",
        type=Path,
        default=ROOT / "goldpulse" / "market_calendars",
    )
    args = parser.parse_args(argv)
    modulus, private_exponent = load_private_numbers(
        args.key.read_text(encoding="utf-8")
    )
    paths = sorted(args.calendar_dir.glob("*.json"))
    if not paths:
        raise SystemExit(f"no calendar JSON found in {args.calendar_dir}")
    for path in paths:
        signature = sign_data(canonical_bytes(path), private_exponent, modulus)
        output = path.with_name(path.name + ".sig")
        output.write_text(
            base64.b64encode(signature).decode("ascii") + "\n",
            encoding="ascii",
        )
        print(f"signed: {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
