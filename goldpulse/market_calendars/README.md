# 全球黄金市场日历数据层

本目录按市场维护独立的日历数据文件，由 [`goldpulse/global_markets.py`](../global_markets.py) 加载、校验和查询。
它不依赖上金所的 `holidays.json`（SGE 除外；SGE 的节假日与“无夜市”由该已签名日历动态提供）。

## 当前覆盖

| 文件 | 市场 | 类型 | 时区 | 覆盖/数据源 |
| --- | --- | --- | --- | --- |
| `sge.json` | 上海黄金交易所 | exchange | Asia/Shanghai（固定 +08:00） | 2026–2027；现有 `trading_calendar` / `holidays.json` |
| `lbma.json` | LBMA 黄金基准价（ICE Benchmark Administration） | benchmark | Europe/London（EU 夏令时） | 2026–2027；LBMA Gold Price Holiday Calendar 2026/2027 |
| `comex.json` | COMEX 黄金期货（CME Globex） | exchange | America/Chicago（美国夏令时） | 2026–2027；CME Group 交易时间与节假日表 |
| `ose.json` | 大阪交易所 OSE 黄金期货 | exchange | Asia/Tokyo（固定 +09:00） | 2026–2027；JPX/OSE 交易时间与节假日交易公告 |
| `mcx.json` | 印度多种商品交易所 MCX 黄金期货 | exchange | Asia/Kolkata（固定 +05:30） | 2026–2027；MCX 交易时间与节假日公告 |
| `dgcx.json` | DGCX 黄金期货 | exchange | Asia/Dubai（固定 +04:00） | 2026–2027；DGCX Gold Futures、TRDG-2024-003、TRDG-2026-005、TRDG-2026-040 |
| `hkgx.json` | HKGX 电子平台伦敦金 | exchange | Asia/Hong_Kong（固定 +08:00） | **2026**；HKGX 电子交易时间与 2026 年市场时间调整通知 |

- **LBMA** 是场外/基准定价市场，没有交易所统一开闭市；数据表示工作日上午 10:30 / 下午 15:00 定价拍卖的定价日/休市，半日时只关闭下午拍卖。整个伦敦 OTC 市场并不因此关闭。
- **DGCX** 仅覆盖黄金期货（DG）：2026-01-01 至 2026-11-04 为迪拜时间 07:00–23:55，自 2026-11-05 起为 04:00–23:55；不包含 Spot Gold T0、Gold Perpetual Spot 等其他合约，也不包含 UAE 临时公告的假日。
- **HKGX** 仅覆盖电子交易平台伦敦金/银（Loco London），不包含公开喊价市场、人民币公斤金条、香港白银或 999.9 金。2027 年其余交易时间调整通知尚未发布，因此此文件只覆盖到 2026-12-31；覆盖到期前 90/30 天会在 UI 提醒，`check_market_calendars.py` 也会在发布前要求补全。

## 数据格式

每个文件包含：

- `id`、`name`、`exchange`、`country`、`display_order`、`kind`（`exchange` 或 `benchmark`）
- `timezone.name`、`timezone.rule`（`fixed` / `us` / `eu`）、标准/夏令时 UTC 偏移分钟数
- `coverage`: `[起, 止]`；超出覆盖期为 `unknown`（早于起）或 `expired`（晚于止）
- `source`、`source_urls`、`updated_at`、`notes`
- `weekly`（exchange）：周一到周日（`mon`…`sun`）会话模板：
  - `id`、`label`、`open`、`close`（`HH:MM` 本地时间）
  - `close < open` 表示跨午夜；`close: "24:00"` 表示到当日结束
  - 可选 `open_us_dst` / `close_us_dst`：美国夏令时期间使用的开/收盘时间（MCX、HKGX）
  - 可选 `schedule_versions`: `[{"effective_from": "YYYY-MM-DD", "weekly": {...}},...]`，按日期切换周模板（DGCX 2026-11-05 时段变更）
- `auction_days`、`auction_times`（benchmark）：例如周一至周五的 `{"id":"am","label":"上午定价","time":"10:30"}` 与 `pm 15:00`
- `exceptions`: 按日期覆盖：
  - `closed: true` 全天休市
  - `closed_sessions: ["morning"]` 只关闭指定会话；benchmark 用 `["pm"]` 表示仅上午定价
  - `session_overrides: {"overnight": {"close": "13:30"}}` 覆盖开/收盘或 `{"closed": true}`（benchmark 不支持）
  - `closed: false` 表示节假日交易日照常执行周模板（OSE）
  - `name` 为休市/节假日名称
- `holiday_provider: "sge_calendar"`：仅 SGE 使用，动态从现有上金所日历生成 `coverage` 与 `exceptions`

所有日期均为市场**本地日期**，时间均为当地墙上时间；美国/欧盟时区按对应夏令时规则换算，标有 `open_us_dst`/`close_us_dst` 的固定时区市场按美国夏令时日期切换。

## 公共 API

```python
from datetime import datetime, timezone
from goldpulse.global_markets import (
    list_markets, market_info, market_status, market_statuses,
    market_events, market_coverage_status, market_coverage_warnings,
    is_market_open, validate_market_calendars,
)

status = market_status("comex", datetime(2026, 6, 19, 17, 1, tzinfo=timezone.utc))
print(status.status, status.session_id, status.next_change)
```

- `status`: `open` / `closed` / `benchmark`（LBMA 定价日）/ `unknown`（早于覆盖）/ `expired`（晚于覆盖）
- `covered=False` 表示超出覆盖范围
- `next_change`: 下一次开/收盘或下一场定价的 UTC 时间（benchmark 为下一场拍卖）
- `holiday_name`: 当日节假日/节假日交易名称
- `local_datetime`: 市场本地墙上时间；`updated_at` 为数据更新时间
- `market_events(market_id, start, end)`：交易所开/收盘事件（UTC）；benchmark 不产生开闭市事件
- `market_coverage_status()` / `market_coverage_warnings()`：覆盖剩余天数与 90/30 天、过期等级

## 维护约定

1. 每年官方日历发布后，更新对应市场文件并修改 `updated_at`、`coverage` 和必要的 `schedule_versions`。
2. 新增市场时新建 JSON，不修改其他市场文件；`validate_market_calendars()` 会校验 ID、时区、会话引用、日期覆盖与例外日期。
3. 交易所临时调整（CME 临时收盘时间、JPX 演练停市、DGCX/HKGX 假期通知等）需补充 `exceptions` 并注明来源；MCX 的穆胡拉特/特别交易时段尚未建模，发布前应核对。
4. 修改任何 JSON 后运行 `py -3 tools/sign_market_calendars.py --key <私钥.pem>` 生成/更新对应 `.sig`（签名覆盖 UTF-8、LF 规范化文本），再提交 JSON 与 `.sig`。
5. 发布前运行 `py -3 tools/check_market_calendars.py --min-days 365`，确保每个市场至少覆盖未来 365 天；当前 HKGX 覆盖至 2026-12-31，在 2027 通知发布前该检查会返回失败，这是有意设置的发布门槛。
6. 程序默认启动后及每 24 小时按 ETag 检查远端同名文件；验签、schema 校验通过且远端 `updated_at` 更晚时写入 `%APPDATA%\GoldPulse\market_calendars\<id>.json` 并应用。覆盖文件优先级高于随包文件；无效覆盖会回退内置。自动更新失败按 30 分钟起退避（最长 6 小时）。
7. 上述自动更新仍依赖维护者在每年官方公告或临时变更后人工更新并签名，不是零维护；每年/每次发布前应执行覆盖检查并核对各官方来源。

## 已知限制

- LBMA 不是交易所；`benchmark` 状态不能解释为伦敦 OTC 市场开市/休市。
- COMEX 临时公告可能进一步修改交易时间；`comex.json` 反映整理时点的 CME 2026–2027 安排，使用前应核对官方公告。
- MCX 的特别/穆胡拉特交易时段不在当前列表中；DGCX 临时 UAE 假日与 HKGX 2027 年通知也尚未纳入。
- OSE 夜盘按 17:00–次日 06:00 建模；JPX 节假日交易安排以 JPX 公告为准。
- SGE 交易时段取现货黄金日盘 09:00–15:30、夜盘 20:00–次日 02:30；SGE 节假日/无夜市继承现有上金所签名日历。
- 界面只显示已接入市场；LBMA、DGCX、HKGX 通过设置中心的市场列表勾选加入，默认选中仍为 SGE/COMEX/OSE/MCX。
