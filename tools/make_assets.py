"""生成应用图标（PNG + 多尺寸 ICO）。运行：python tools/make_assets.py"""

from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QGuiApplication  # noqa: E402
from PIL import Image  # noqa: E402

from goldpulse.icons import make_app_pixmap  # noqa: E402


def main() -> int:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    app.setApplicationName("GoldPulse")
    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)

    pixmap = make_app_pixmap(256)
    png_path = assets / "goldpulse.png"
    ico_path = assets / "goldpulse.ico"
    if not pixmap.save(str(png_path), "PNG"):
        raise RuntimeError("无法保存图标 PNG")

    image = Image.open(io.BytesIO(pixmap_to_png_bytes(pixmap))).convert("RGBA")
    image.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Wrote {png_path} ({png_path.stat().st_size} bytes)")
    print(f"Wrote {ico_path} ({ico_path.stat().st_size} bytes)")
    return 0


def pixmap_to_png_bytes(pixmap) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    return bytes(buffer.data())


if __name__ == "__main__":
    raise SystemExit(main())
