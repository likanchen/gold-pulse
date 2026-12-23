"""金脉 GoldPulse 启动入口（源码运行与 PyInstaller 打包共用）。"""

from goldpulse.app import run

if __name__ == "__main__":
    raise SystemExit(run())
