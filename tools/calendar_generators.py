"""Pure calendar generators/parsers used by the automated data publisher."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta


def easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm."""

    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        last = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def generate_lbma_exceptions(year: int) -> dict[date, dict]:
    """UK bank holidays + LBMA half-day auctions for one year."""

    exceptions: dict[date, dict] = {}

    def add_closed(day: date, label: str) -> None:
        exceptions[day] = {"name": label, "closed": True}

    def add_observed(day: date, label: str) -> None:
        used = set(exceptions)
        target = day
        while target.weekday() >= 5 or target in used:
            target += timedelta(days=1)
        add_closed(target, label)

    new_year = date(year, 1, 1)
    add_observed(new_year, "New Year's Day")
    easter = easter_sunday(year)
    add_closed(easter - timedelta(days=2), "Good Friday")
    add_closed(easter + timedelta(days=1), "Easter Monday")
    add_closed(nth_weekday(year, 5, 0, 1), "Early May Bank Holiday")
    add_closed(last_weekday(year, 5, 0), "Spring Bank Holiday")
    add_closed(last_weekday(year, 8, 0), "Summer Bank Holiday")
    add_observed(date(year, 12, 25), "Christmas Day")
    add_observed(date(year, 12, 26), "Boxing Day")

    for day, label in (
        (date(year, 12, 24), "Christmas Eve"),
        (date(year, 12, 31), "New Year's Eve"),
    ):
        if day.weekday() < 5 and day not in exceptions:
            exceptions[day] = {"name": label, "closed_sessions": ["pm"]}
    return exceptions


def generate_dgcx_exceptions(year: int) -> dict[date, dict]:
    """DGCX's fixed trading-holiday list (ad hoc UAE holidays are notices)."""

    exceptions: dict[date, dict] = {
        date(year, 1, 1): {"name": "New Year's Day", "closed": True},
        easter_sunday(year) - timedelta(days=2): {
            "name": "Good Friday",
            "closed": True,
        },
        date(year, 12, 25): {"name": "Christmas Day", "closed": True},
    }
    return exceptions


def _strip_cell(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", value)).replace("\xa0", " ").strip()


def parse_jpx_holiday_html(text: str) -> dict[int, dict[date, dict]]:
    """Parse the JPX Derivatives Holiday Trading table rows by year."""

    tables = re.findall(r"<table[^>]*>.*?</table>", text, re.S | re.I)
    table = next(
        (
            item
            for item in tables
            if "Eligible Holidays" in item and "Finalized or Scheduled" in item
        ),
        "",
    )
    if not table:
        raise ValueError("JPX holiday-trading table not found")
    results: dict[int, dict[date, dict]] = {}
    current_year: int | None = None
    for raw_row in re.findall(r"<tr[^>]*>.*?</tr>", table, re.S | re.I):
        cells = [
            _strip_cell(cell)
            for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", raw_row, re.S | re.I)
        ]
        if len(cells) == 6 and re.fullmatch(r"\d{4}", cells[0]):
            current_year = int(cells[0])
            date_text, holiday, state = cells[1], cells[3], cells[4]
        elif len(cells) == 5 and current_year is not None:
            date_text, holiday, state = cells[0], cells[2], cells[3]
        else:
            continue
        from datetime import datetime

        try:
            parsed = datetime.strptime(
                f"{date_text} {current_year}", "%B %d %Y"
            ).date()
        except ValueError as exc:
            raise ValueError(f"invalid JPX date: {date_text}") from exc
        bucket = results.setdefault(current_year, {})
        bucket[parsed] = {
            "name": holiday,
            "closed": state.startswith("Not Open"),
        }
    if not results:
        raise ValueError("no JPX holiday rows parsed")
    # New Year holidays are not listed when they fall on fixed days.
    for year, bucket in results.items():
        for month, day in ((1, 1), (1, 2), (1, 3)):
            fixed = date(year, month, day)
            bucket.setdefault(fixed, {"name": "New Year Holidays", "closed": True})
    return results


def parse_mcx_markdown(text: str) -> dict[int, dict[date, dict]]:
    """Parse MCX holiday tables from the public Geojit mirror markdown."""

    from datetime import datetime

    results: dict[int, dict[date, dict]] = {}
    headings = list(
        re.finditer(r"Trading holidays for the calendar year\s+(\d{4})", text, re.I)
    )
    for index, heading in enumerate(headings):
        year = int(heading.group(1))
        section_end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        section = text[heading.end() : section_end]
        table_match = re.search(r"<table[^>]*>.*?</table>", section, re.S | re.I)
        if not table_match:
            continue
        bucket: dict[date, dict] = {}
        for raw_row in re.findall(
            r"<tr[^>]*>.*?</tr>", table_match.group(0), re.S | re.I
        ):
            cells = [
                _strip_cell(cell)
                for cell in re.findall(
                    r"<t[dh][^>]*>(.*?)</t[dh]>", raw_row, re.S | re.I
                )
            ]
            if len(cells) < 5:
                continue
            try:
                day = datetime.strptime(cells[1], "%B %d, %Y").date()
            except ValueError:
                continue
            morning = cells[-2].strip().lower()
            evening = cells[-1].strip().lower()
            if morning.startswith("closed") and evening.startswith("closed"):
                bucket[day] = {"name": cells[0], "closed": True}
            elif morning.startswith("closed"):
                bucket[day] = {"name": cells[0], "closed_sessions": ["morning"]}
            elif evening.startswith("closed"):
                bucket[day] = {"name": cells[0], "closed_sessions": ["evening"]}
        if bucket:
            results[year] = bucket
    if not results:
        raise ValueError("no MCX holiday tables parsed")
    return results


def generate_sge_year(
    data: dict, expected_year: int | None = None
) -> tuple[dict[str, str], set[str]]:
    """Build SGE holiday/no-night sets from holiday-cn's year feed."""

    if not isinstance(data, dict):
        raise ValueError("SGE holiday feed must be a JSON object")
    days = data.get("days")
    if not isinstance(days, list):
        raise ValueError("SGE holiday feed is missing days")
    raw_year = data.get("year")
    try:
        year = int(raw_year)
    except (TypeError, ValueError) as exc:
        raise ValueError("SGE holiday feed is missing year") from exc
    if expected_year is not None and year != expected_year:
        raise ValueError(
            f"SGE holiday feed year {year} does not match requested year {expected_year}"
        )
    off_days: list[date] = []
    for item in days:
        if not isinstance(item, dict) or item.get("isOffDay") is not True:
            continue
        try:
            day = date.fromisoformat(str(item.get("date") or ""))
        except ValueError as exc:
            raise ValueError("SGE holiday feed contains an invalid date") from exc
        if day.year != year:
            raise ValueError(
                f"SGE holiday feed date {day.isoformat()} is outside {year}"
            )
        off_days.append(day)
    off_days = sorted(set(off_days))
    if len(off_days) < 5:
        raise ValueError("SGE holiday feed contains too few off days")
    labels: dict[str, str] = {}
    for item in days:
        if not isinstance(item, dict) or item.get("isOffDay") is not True:
            continue
        try:
            day = date.fromisoformat(str(item.get("date") or "")).isoformat()
        except ValueError:
            continue
        name = str(item.get("name") or "").strip()
        if day and name:
            labels[day] = f"{year} {name}"
    if not labels:
        raise ValueError("SGE holiday feed contains no named holidays")
    no_night: set[str] = set()
    blocks: list[list[date]] = []
    for day in off_days:
        if blocks and day != blocks[-1][-1] + timedelta(days=1):
            blocks.append([day])
        elif blocks:
            blocks[-1].append(day)
        else:
            blocks.append([day])
    for block in blocks:
        previous = block[0] - timedelta(days=1)
        while previous.weekday() >= 5:
            previous -= timedelta(days=1)
        no_night.add(previous.isoformat())
    return labels, no_night
