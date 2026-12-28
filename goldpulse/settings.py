"""本地设置、持仓位置、缓存与开机自启。"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import DEFAULT_UI_SCALE, MAX_UI_SCALE, MIN_UI_SCALE
from .market import Snapshot
from .reference import REFERENCE_PRODUCTS, DEFAULT_REFERENCE_PRODUCT

log = logging.getLogger(__name__)

# 3/5 秒轮询过于频繁，容易触发行情接口限流；旧配置中的 3/5 秒会在读取时自动归并为 10 秒。
ALLOWED_INTERVALS = (10, 15, 30, 60)
# 完整卡片背景不透明度（仅 full 模式使用）。
ALLOWED_ALPHAS = (0.70, 0.82, 0.92, 1.0)
# 仅保留数字和折线模式的背景不透明度（0 表示全透明）。
MINIMAL_ALPHAS = (0.0, 0.20, 0.40, 0.60)
DISPLAY_MODE_FULL = "full"
DISPLAY_MODE_MINIMAL = "minimal"
ALLOWED_DISPLAY_MODES = (DISPLAY_MODE_FULL, DISPLAY_MODE_MINIMAL)
ALLOWED_MARKET_ALERT_LEAD = (0, 1, 5, 10, 15, 30)
ALL_MARKET_ALERT_EVENTS = ("before_open", "open", "before_close", "close")
AUTOSTART_NAME = "GoldPulse"


@dataclass
class Settings:
    x: int | None = None
    y: int | None = None
    always_on_top: bool = True
    locked: bool = False
    click_through: bool = False
    click_through_confirmed: bool = False
    display_mode: str = DISPLAY_MODE_FULL
    background_alpha: float = 0.82
    minimal_alpha: float = 0.0
    refresh_seconds: int = 10
    autostart: bool = False
    ui_scale: float = DEFAULT_UI_SCALE
    offhours_reference: bool = True
    reference_product: str = DEFAULT_REFERENCE_PRODUCT
    reference_params: dict[str, dict[str, float]] = field(default_factory=dict)
    long_holiday_recent: bool = True
    auto_check_updates: bool = True
    update_skipped_version: str = ""
    update_etag: str = ""
    update_last_check: str = ""
    update_failure_count: int = 0
    update_retry_at: float = 0.0
    auto_update_calendar: bool = True
    calendar_etag: str = ""
    calendar_last_check: str = ""
    calendar_last_error: str = ""
    calendar_failure_count: int = 0
    calendar_retry_at: float = 0.0
    market_calendar_etags: dict[str, str] = field(default_factory=dict)
    market_calendar_last_check: str = ""
    market_calendar_last_error: str = ""
    market_calendar_failure_count: int = 0
    market_calendar_retry_at: float = 0.0
    market_status_enabled: bool = True
    market_status_markets: list[str] = field(
        default_factory=lambda: ["sge", "comex", "ose", "mcx"]
    )
    market_status_show_full: bool = True
    market_status_show_minimal: bool = True
    market_alerts_enabled: bool = False
    market_alert_lead_minutes: int = 5
    market_alert_events: list[str] = field(
        default_factory=lambda: list(ALL_MARKET_ALERT_EVENTS)
    )
    market_alert_sent: dict[str, str] = field(default_factory=dict)
    alert_upper: float | None = None
    alert_lower: float | None = None
    alert_percent: float | None = None
    alert_percent_baseline: float | None = None
    alert_repeat: bool = False
    alert_muted: bool = False
    alert_paused: bool = False
    alert_upper_latched: bool = False
    alert_lower_latched: bool = False
    alert_history: list[dict[str, Any]] = field(default_factory=list)
    alert_snooze_until: float = 0.0
    proxy_url: str = ""

    @classmethod
    def from_dict(cls, data: Any) -> "Settings":
        if not isinstance(data, dict):
            return cls()
        out = cls()
        x, y = data.get("x"), data.get("y")
        if isinstance(x, int) and not isinstance(x, bool) and isinstance(y, int) and not isinstance(y, bool):
            out.x, out.y = x, y
        alpha = data.get("background_alpha", out.background_alpha)
        legacy_minimal = False
        if (
            isinstance(alpha, (int, float))
            and not isinstance(alpha, bool)
            and math.isfinite(float(alpha))
        ):
            # 旧版本把 0.0 当作“全透明 · 仅保留数字与折线”的唯一入口；
            # 现在迁移为独立的显示模式，完整卡片透明度恢复默认 0.82。
            legacy_minimal = float(alpha) <= 1e-9
            out.background_alpha = (
                0.82
                if legacy_minimal
                else round(min(1.0, max(0.70, float(alpha))), 3)
            )
        else:
            out.background_alpha = 0.82
        mode = data.get("display_mode")
        if isinstance(mode, str) and mode in ALLOWED_DISPLAY_MODES:
            out.display_mode = mode
        else:
            out.display_mode = DISPLAY_MODE_MINIMAL if legacy_minimal else DISPLAY_MODE_FULL
        minimal_alpha = data.get("minimal_alpha", out.minimal_alpha)
        if (
            isinstance(minimal_alpha, (int, float))
            and not isinstance(minimal_alpha, bool)
            and math.isfinite(float(minimal_alpha))
        ):
            out.minimal_alpha = round(
                min(0.60, max(0.0, float(minimal_alpha))), 3
            )
        else:
            out.minimal_alpha = 0.0
        interval = data.get("refresh_seconds", out.refresh_seconds)
        if isinstance(interval, (int, float)) and not isinstance(interval, bool):
            out.refresh_seconds = min(ALLOWED_INTERVALS, key=lambda v: abs(v - float(interval)))
        else:
            out.refresh_seconds = 10
        for key in (
            "always_on_top",
            "locked",
            "click_through",
            "click_through_confirmed",
            "autostart",
            "offhours_reference",
            "long_holiday_recent",
            "auto_check_updates",
            "auto_update_calendar",
            "market_status_enabled",
            "market_status_show_full",
            "market_status_show_minimal",
            "market_alerts_enabled",
            "alert_repeat",
            "alert_muted",
            "alert_paused",
        ):
            val = data.get(key)
            if isinstance(val, bool):
                setattr(out, key, val)
        scale = data.get("ui_scale", DEFAULT_UI_SCALE)
        if isinstance(scale, (int, float)) and not isinstance(scale, bool) and math.isfinite(float(scale)):
            out.ui_scale = round(min(MAX_UI_SCALE, max(MIN_UI_SCALE, float(scale))), 2)
        else:
            out.ui_scale = DEFAULT_UI_SCALE
        product = data.get("reference_product")
        if isinstance(product, str) and product in REFERENCE_PRODUCTS:
            out.reference_product = product
        else:
            out.reference_product = DEFAULT_REFERENCE_PRODUCT
        out.reference_params = _sanitize_reference_params(data.get("reference_params"))
        out.alert_upper = _optional_price(data.get("alert_upper"))
        out.alert_lower = _optional_price(data.get("alert_lower"))
        # 兼容 v1.7 及更早版本的单一 alert_price/alert_direction 配置。
        if "alert_upper" not in data and "alert_lower" not in data:
            legacy_price = _optional_price(data.get("alert_price"))
            if legacy_price is not None:
                if data.get("alert_direction") == "below":
                    out.alert_lower = legacy_price
                else:
                    out.alert_upper = legacy_price
        out.alert_percent = _optional_percent(data.get("alert_percent"))
        out.alert_percent_baseline = _optional_price(
            data.get("alert_percent_baseline")
        )
        if out.alert_percent is None or out.alert_percent_baseline is None:
            out.alert_percent = None
            out.alert_percent_baseline = None
        out.alert_upper_latched = bool(
            data.get("alert_upper_latched") is True and out.alert_upper is not None
        )
        out.alert_lower_latched = bool(
            data.get("alert_lower_latched") is True and out.alert_lower is not None
        )
        out.alert_history = _sanitize_alert_history(data.get("alert_history"))
        skipped = data.get("update_skipped_version")
        if isinstance(skipped, str) and re.fullmatch(
            r"v?\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.-]+)?", skipped.strip()
        ):
            out.update_skipped_version = skipped.strip()[:32]
        etag = data.get("update_etag")
        if isinstance(etag, str):
            out.update_etag = etag.strip()[:256]
        last_check = data.get("update_last_check")
        if isinstance(last_check, str):
            out.update_last_check = last_check.strip()[:40]
        calendar_etag = data.get("calendar_etag")
        if isinstance(calendar_etag, str):
            out.calendar_etag = calendar_etag.strip()[:256]
        calendar_last_check = data.get("calendar_last_check")
        if isinstance(calendar_last_check, str):
            out.calendar_last_check = calendar_last_check.strip()[:40]
        calendar_last_error = data.get("calendar_last_error")
        if isinstance(calendar_last_error, str):
            out.calendar_last_error = calendar_last_error.strip()[:200]
        market_etags = data.get("market_calendar_etags")
        if isinstance(market_etags, dict):
            for key, value in list(market_etags.items())[:32]:
                if (
                    isinstance(key, str)
                    and re.fullmatch(r"[a-z0-9_]{1,32}", key)
                    and isinstance(value, str)
                ):
                    out.market_calendar_etags[key] = value.strip()[:256]
        market_last_check = data.get("market_calendar_last_check")
        if isinstance(market_last_check, str):
            out.market_calendar_last_check = market_last_check.strip()[:40]
        market_last_error = data.get("market_calendar_last_error")
        if isinstance(market_last_error, str):
            out.market_calendar_last_error = market_last_error.strip()[:200]
        market_status_markets = data.get("market_status_markets")
        if isinstance(market_status_markets, list):
            cleaned_markets: list[str] = []
            for value in market_status_markets:
                if (
                    isinstance(value, str)
                    and re.fullmatch(r"[a-z0-9_]{1,32}", value)
                    and value not in cleaned_markets
                ):
                    cleaned_markets.append(value)
            out.market_status_markets = cleaned_markets[:16]
        lead = data.get("market_alert_lead_minutes", out.market_alert_lead_minutes)
        if isinstance(lead, (int, float)) and not isinstance(lead, bool):
            out.market_alert_lead_minutes = min(
                ALLOWED_MARKET_ALERT_LEAD,
                key=lambda value: abs(value - float(lead)),
            )
        else:
            out.market_alert_lead_minutes = 5
        raw_alert_events = data.get("market_alert_events")
        if isinstance(raw_alert_events, list):
            cleaned_events: list[str] = []
            for value in raw_alert_events:
                if (
                    isinstance(value, str)
                    and value in ALL_MARKET_ALERT_EVENTS
                    and value not in cleaned_events
                ):
                    cleaned_events.append(value)
            out.market_alert_events = cleaned_events
        raw_alert_sent = data.get("market_alert_sent")
        if isinstance(raw_alert_sent, dict):
            for key, value in list(raw_alert_sent.items())[:512]:
                if (
                    isinstance(key, str)
                    and 1 <= len(key) <= 200
                    and isinstance(value, str)
                ):
                    out.market_alert_sent[key] = value[:40]
        failures = data.get("update_failure_count", 0)
        if isinstance(failures, int) and not isinstance(failures, bool):
            out.update_failure_count = min(20, max(0, failures))
        calendar_failures = data.get("calendar_failure_count", 0)
        if isinstance(calendar_failures, int) and not isinstance(calendar_failures, bool):
            out.calendar_failure_count = min(20, max(0, calendar_failures))
        market_failures = data.get("market_calendar_failure_count", 0)
        if isinstance(market_failures, int) and not isinstance(
            market_failures, bool
        ):
            out.market_calendar_failure_count = min(20, max(0, market_failures))
        for key in (
            "update_retry_at",
            "calendar_retry_at",
            "market_calendar_retry_at",
            "alert_snooze_until",
        ):
            value = _finite_number(data.get(key, 0.0))
            if value is not None and value >= 0.0:
                setattr(out, key, float(value))
        proxy = data.get("proxy_url")
        if isinstance(proxy, str):
            text = proxy.strip()
            if text.lower().startswith(("http://", "https://")) and len(text) <= 2048:
                out.proxy_url = text
        return out

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _finite_number(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if math.isfinite(value) else None


def _optional_price(raw: Any, *, low: float = 0.0, high: float = 100000.0) -> float | None:
    value = _finite_number(raw)
    if value is None or not (low < value <= high):
        return None
    return round(value, 2)


def _optional_percent(raw: Any) -> float | None:
    value = _finite_number(raw)
    if value is None or not (0.0 < value <= 50.0):
        return None
    return round(value, 2)


def _sanitize_reference_params(raw: Any) -> dict[str, dict[str, float]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for key, values in raw.items():
        if key not in REFERENCE_PRODUCTS or not isinstance(values, dict):
            continue
        item: dict[str, float] = {}
        for field_name, low, high in (
            ("spread", 0.0, 50.0),
            ("bias", -50.0, 50.0),
            ("band", 0.5, 30.0),
        ):
            value = _finite_number(values.get(field_name))
            if value is not None:
                item[field_name] = round(min(high, max(low, value)), 2)
        if item:
            out[key] = item
    return out


def _sanitize_alert_history(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[-200:]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            continue
        entry: dict[str, Any] = {
            "time": str(item.get("time", ""))[:32],
            "kind": kind.strip()[:24],
            "source": str(item.get("source", ""))[:40],
        }
        for key in ("price", "target", "pct"):
            value = _finite_number(item.get(key))
            if value is not None:
                entry[key] = round(value, 4)
        if isinstance(item.get("muted"), bool):
            entry["muted"] = item["muted"]
        out.append(entry)
    return out[-200:]


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def default_home() -> Path:
    """配置目录，可用 GOLDPULSE_HOME 覆盖（绿色/便携运行）。"""

    override = os.environ.get("GOLDPULSE_HOME")
    if override:
        return Path(override).expanduser()
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "GoldPulse"
    return Path.home() / ".goldpulse"


class SettingsStore:
    def __init__(self, home: Path | str | None = None) -> None:
        self.home = Path(home) if home is not None else default_home()
        self.settings_path = self.home / "settings.json"
        self.cache_path = self.home / "last_snapshot.json"
        self.reference_path = self.home / "reference_state.json"
        self.price_history_path = self.home / "price_history.json"
        self.log_path = self.home / "goldpulse.log"

    def load(self) -> Settings:
        try:
            raw = self.settings_path.read_text(encoding="utf-8")
            return Settings.from_dict(json.loads(raw))
        except FileNotFoundError:
            return Settings()
        except (OSError, ValueError, TypeError) as exc:
            log.warning("读取设置失败，使用默认值: %s", exc)
            return Settings()

    def save(self, settings: Settings) -> bool:
        try:
            _atomic_write_text(
                self.settings_path,
                json.dumps(settings.to_dict(), ensure_ascii=False, indent=2),
            )
            return True
        except OSError as exc:
            log.warning("保存设置失败: %s", exc)
            return False

    def load_cache(self) -> Snapshot | None:
        try:
            raw = self.cache_path.read_text(encoding="utf-8")
            return Snapshot.from_dict(json.loads(raw))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, KeyError) as exc:
            log.info("忽略无法读取的行情缓存: %s", exc)
            return None

    def save_cache(self, snapshot: Snapshot) -> bool:
        try:
            _atomic_write_text(
                self.cache_path,
                json.dumps(snapshot.to_dict(), ensure_ascii=False, separators=(",", ":")),
            )
            return True
        except OSError as exc:
            log.warning("保存行情缓存失败: %s", exc)
            return False

    def load_reference_state(self) -> dict[str, Any]:
        try:
            raw = self.reference_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError) as exc:
            log.info("忽略无法读取的休市参考缓存: %s", exc)
            return {}

    def save_reference_state(self, state: dict[str, Any]) -> bool:
        try:
            _atomic_write_text(
                self.reference_path,
                json.dumps(state, ensure_ascii=False, separators=(",", ":")),
            )
            return True
        except OSError as exc:
            log.warning("保存休市参考缓存失败: %s", exc)
            return False


# ---------------------------------------------------------------------------
# 开机自启（仅当前用户，HKCU Run）
# ---------------------------------------------------------------------------

def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --autostart'
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else python
    entry = Path(sys.argv[0]).resolve()
    if entry.suffix.lower() == ".py" and entry.name == "__main__.py":
        # python -m goldpulse 时改指向包目录的上一级 main.py（若存在）。
        candidate = entry.parent.parent / "main.py"
        entry = candidate if candidate.exists() else entry
    return f'"{launcher}" "{entry}" --autostart'


def autostart_supported() -> bool:
    return sys.platform == "win32"


def is_autostart_enabled() -> bool:
    if not autostart_supported():
        return False
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_NAME)
            return bool(str(value).strip())
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    """写入/移除自启项；失败时抛出 OSError 交由界面提示。"""

    if not autostart_supported():
        raise OSError("当前系统不支持开机自启")
    import winreg  # type: ignore[import-not-found]

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        if enabled:
            winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_NAME)
            except FileNotFoundError:
                pass
