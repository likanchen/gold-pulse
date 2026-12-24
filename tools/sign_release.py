"""使用本地 RSA 私钥为发布 ZIP 生成 base64 签名（上传为 <zip>.sig）。

私钥绝不能提交到仓库；CI 通过 UPDATE_SIGNING_KEY secret 提供，本地发版时
通过 --key 指向仓库外的 PEM 文件。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
from pathlib import Path

_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _read_der(data: bytes, pos: int):
    tag = data[pos]
    pos += 1
    length = data[pos]
    pos += 1
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[pos : pos + count], "big")
        pos += count
    end = pos + length
    return tag, data[pos:end], end


def _ints(sequence: bytes) -> list[int]:
    values: list[int] = []
    pos = 0
    while pos < len(sequence):
        tag, content, pos = _read_der(sequence, pos)
        if tag == 0x02:
            values.append(int.from_bytes(content, "big"))
        elif tag == 0x30:
            continue
    return values


def load_private_numbers(pem_text: str) -> tuple[int, int]:
    """从 PKCS#1 / PKCS#8 PEM 中读取 (modulus, privateExponent)。"""

    lines = [line.strip() for line in pem_text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("空私钥文件")
    if lines[0].startswith("-----BEGIN RSA PRIVATE KEY"):
        body = "".join(line for line in lines if not line.startswith("-----"))
    elif lines[0].startswith("-----BEGIN PRIVATE KEY"):
        body = "".join(line for line in lines if not line.startswith("-----"))
        der = base64.b64decode(body)
        tag, outer, _ = _read_der(der, 0)
        if tag != 0x30:
            raise ValueError("PKCS#8 外層不是 SEQUENCE")
        pos = 0
        octet = b""
        while pos < len(outer):
            t, content, pos = _read_der(outer, pos)
            if t == 0x04:
                octet = content
                break
        if not octet:
            raise ValueError("PKCS#8 中缺少私钥内容")
        body = base64.b64encode(octet).decode("ascii")
    else:
        raise ValueError("不支持的私钥 PEM 格式")
    der = base64.b64decode(body)
    tag, inner, _ = _read_der(der, 0)
    if tag != 0x30:
        raise ValueError("RSA 私钥不是 SEQUENCE")
    values = _ints(inner)
    if len(values) < 4:
        raise ValueError("RSA 私钥字段不完整")
    return values[1], values[3]


def sign_data(data: bytes, private_exponent: int, modulus: int) -> bytes:
    digest = hashlib.sha256(data).digest()
    tail = _SHA256_DIGEST_INFO + digest
    size = (modulus.bit_length() + 7) // 8
    if size < len(tail) + 11:
        raise ValueError("RSA 密钥太短")
    encoded = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail
    signature = pow(int.from_bytes(encoded, "big"), private_exponent, modulus)
    return signature.to_bytes(size, "big")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate GoldPulse release signature")
    parser.add_argument("zip_path", type=Path)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    modulus, private_exponent = load_private_numbers(
        args.key.read_text(encoding="utf-8")
    )
    signature = sign_data(args.zip_path.read_bytes(), private_exponent, modulus)
    output = args.out or args.zip_path.with_name(args.zip_path.name + ".sig")
    output.write_text(base64.b64encode(signature).decode("ascii") + "\n", encoding="ascii")
    print(f"signature written: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
