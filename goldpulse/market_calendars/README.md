# 全球黄金市场日历数据层

本目录按交易所维护独立的日历数据文件，由 [`goldpulse/global_markets.py`](../global_markets.py) 加载、校验和查询。
它不依赖上金所的 `holidays.json`（SGE 除外；SGE 的节假日与“无夜市”由该已签名日历动态提供）。

## 当前覆盖

| 文件 | 市场 | 时区 | 2026–2027 数据源 |
| --- | --- | --- | --- |
| `sge.json` | 上海黄金交易所 | Asia/Shanghai（固定 +08:00） | 现有 `trading_calendar` / `holidays.json` |
| `comex.json` | COMEX 黄金期货（CME Globex） | America/Chicago（美国夏令时） | CME Group 交易时间与 2026–2027 节假日时间表 |
| `ose.json` | 大阪交易所 OSE 黄金期货 | Asia/Tokyo（固定 +09:00） | JPX/OSE 交易时间、节假日交易与休业日 |
| `mcx.json` | 印度多种商品交易所 MCX 黄金期货 | Asia/Kolkata（固定 +05:30） | MCX 交易时间与 2026–2027 交易节假日公告 |

伦敦 LBMA 是场外/基准定价市场（24 小时双边 OTC 与 10:30/15:00 定价拍卖），没有统一的交易所开闭市时间，暂不放进“交易所开闭市”日历；后续如需展示，应单独建定价拍卖模型，而不是套用交易所 session。

## 数据格式

每个文件包含：

- `id`、`name`、`exchange`、`country`、`display_order`
- `timezone.name`、`timezone.rule`（`fixed` 或 `us`）、标准/夏令时 UTC 偏移分钟数
- `coverage`: `[起, 止]`，超出覆盖范围的查询返回 `unknown`
- `source`、`source_urls`、`updated_at`、`notes`
- `weekly`: 周一到周日（`mon`…`sun`）的会话模板：
  - `id`、`label`、`open`、`close`，`HH:MM` 本地时间
  - `close < open` 表示跨午夜（如 `20:00–02:30`）
  - `close: "24:00"` 表示到当日结束
  - 可选 `close_us_dst`: 美国夏令时期间使用的收盘时间（MCX 晚间时段）
- `exceptions`: 按日期覆盖：
  - `closed: true` 全天休市
  - `closed_sessions: ["morning"]` 只关闭指定会议
  - `session_overrides: {"overnight": {"close": "13:30"}}` 覆盖开/收盘或 `{"closed": true}`
  - `closed: false` 表示节假日交易日照常执行周模板（OSE）
  - `name` 为休市/节假日名称
- `holiday_provider: "sge_calendar"`：仅 SGE 使用，动态从现有上金所日历生成 `coverage` 与 `exceptions`

所有日期均为市场**本地日期**，时间均为当地墙上时间；美国时区按美国夏令时规则换算，MCX 晚间收盘时间按美国夏令时状态切换。

## 公共 API

```python
from datetime import datetime, timezone
from goldpulse.global_markets import (
    list_markets, market_info, market_status, market_statuses,
    is_market_open, validate_market_calendars,
)

status = market_status("comex", datetime(2026, 6, 19, 17, 1, tzinfo=timezone.utc))
print(status.status, status.session_id, status.next_change)
```

- `status`: `open` / `closed` / `unknown`
- `covered=False` 且 `status="unknown"` 表示查询日期超出该市场数据覆盖范围
- `next_change`: 下一次开/收盘的 UTC 时间（有覆盖数据且可计算时）
- `holiday_name`: 当日节假日/节假日交易名称
- `local_datetime`: 市场本地墙上时间

## 维护约定

1. 每年官方日历发布后，更新对应交易所文件并修改 `updated_at`、`coverage`。
2. 新增市场时新建 JSON，不修改其他交易所文件；`validate_market_calendars()` 会校验 ID、时区、会话引用、日期覆盖。
3. 交易所临时调整（如 CME 临时收盘时间、JPX 演练停市、MCX 特别交易时段）需补充 `exceptions` 并注明来源。
4. 修改任何 JSON 后运行 `py -3 tools/sign_market_calendars.py --key <私钥.pem>` 生成/更新对应 `.sig`（签名覆盖 UTF-8、LF 规范化文本），再提交 JSON 与 `.sig`。
5. 程序默认启动后及每 24 小时按 ETag 检查远端同名文件；验签、schema 校验通过且远端 `updated_at` 更晚时写入 `%APPDATA%\GoldPulse\market_calendars\<id>.json` 并应用。覆盖文件优先级高于随包文件；无效覆盖会回退内置。自动更新失败按 30 分钟起退避（最长 6 小时）。
6. 上述自动更新仍依赖维护者在每年官方公告或临时变更后人工更新并签名，不是零维护。

## 已知限制

- 已在设置中心接入“显示全球市场开闭市”开关与市场多选；状态条嵌入主卡片，只显示 SGE/COMEX/OSE/MCX，明确标注仅覆盖已接入市场，未接入市场不显示。
- CME 节假日前后的临时公告可能进一步修改交易时间；`comex.json` 反映整理时点的 CME 2026–2027 安排，使用前应核对官方公告。
- MCX 的特别/穆胡拉特交易时段不在当前列表中。
- OSE 夜盘按 17:00–次日 06:00 建模；JPX 节假日交易安排以 JPX 公告为准。
- SGE 交易时段取现货黄金日盘 09:00–15:30、夜盘 20:00–次日 02:30；SGE 节假日/无夜市继承现有上金所签名日历。
