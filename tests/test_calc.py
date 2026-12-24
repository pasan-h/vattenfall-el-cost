import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components" / "electricity_cost"))

from calc import backfill_range, build_rates, hourly_costs, month_summary, rates_for  # noqa: E402

ZONE = ZoneInfo("Europe/Stockholm")
RATES = [
    {"from": "2025-01-01", "energy_tax": 0.439, "transfer_fee": 0.356,
     "fixed_fee_year": 2000, "markup": 0.1, "trading_fee_year": 0},
    {"from": "2026-01-01", "energy_tax": 0.36},
]


def month_rows(year, month, kwh):
    start = datetime(year, month, 1, tzinfo=ZONE).astimezone(timezone.utc)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=ZONE).astimezone(timezone.utc)
    hours = int((end - start) / timedelta(hours=1))
    return [((start + timedelta(hours=i)).timestamp(), kwh / hours) for i in range(hours)]


def total(rows, prices):
    return sum(cost for _, cost in hourly_costs(rows, ZONE, RATES, 0.25, prices))


# A whole month: every kWh at its full rate plus the month's share of the fixed fee.
want = (300 * (1.5 + 0.1 + 0.36 + 0.356) + 2000 * 30 / 365) * 1.25
assert abs(total(month_rows(2026, 11, 300), {"2026-11": 1.5}) - want) < 1e-6

# The 25-hour DST day still carries exactly one day of the fixed fee.
assert abs(total(month_rows(2026, 10, 0), {"2026-10": 1.0}) - 2000 * 31 / 365 * 1.25) < 1e-6

# The older energy tax applies before 2026.
difference = total(month_rows(2025, 11, 100), {"2025-11": 1.0}) - total(
    month_rows(2026, 11, 100), {"2026-11": 1.0}
)
assert abs(difference - 100 * (0.439 - 0.36) * 1.25) < 1e-6

# The series stops at a month without a price.
rows = month_rows(2026, 10, 10) + month_rows(2026, 11, 10)
assert len(hourly_costs(rows, ZONE, RATES, 0.25, {"2026-10": 1.0})) == 745

# A part month: 22 of 31 days, with the whole month's fixed fee.
rows = month_rows(2026, 12, 310)[: 22 * 24]
summary = month_summary(rows, ZONE, RATES, 0.25, {"2026-12": 1.5})
per_kwh, fixed = 1.5 + 0.1 + 0.36 + 0.356, 2000 * 31 / 365
assert abs(summary["to_date"] - (220 * per_kwh + fixed) * 1.25) < 1e-6
assert abs(summary["projected"] - (310 * per_kwh + fixed) * 1.25) < 1e-6
assert summary["through"] == "2026-12-22"

# Sensor values seen in 2026, with earlier years taking that year's energy tax.
seen = [{"from": "2026-12-23", "energy_tax": 0.36, "transfer_fee": 0.356, "fixed_fee_year": 2000}]
rates = build_rates(seen, 0.1, 600, "2027-06-30", [])
assert rates_for(rates, "2025-06-01")["energy_tax"] == 0.439
assert rates_for(rates, "2024-07-01")["energy_tax"] == 0.428
assert rates_for(rates, "2026-12-01")["energy_tax"] == 0.36
assert rates_for(rates, "2027-06-30")["trading_fee_year"] == 0
assert rates_for(rates, "2027-07-01")["trading_fee_year"] == 600
# A later change applies from its own date, and the user's history wins.
seen.append({**seen[0], "from": "2027-02-01", "transfer_fee": 0.4})
rates = build_rates(seen, 0.1, 0, None, [{"from": "2025-01-01", "transfer_fee": 0.3}])
assert rates_for(rates, "2024-12-31")["transfer_fee"] == 0.356
assert rates_for(rates, "2025-01-01")["transfer_fee"] == 0.3
assert rates_for(rates, "2027-02-01")["transfer_fee"] == 0.4
# A reduced regional tax keeps its reduction in earlier years.
north = build_rates([{**seen[0], "energy_tax": 0.264}], 0, 0, None, [])
assert abs(rates_for(north, "2025-06-01")["energy_tax"] - (0.439 - 0.096)) < 1e-9


def hour(year, month, day, hour_=23):
    return datetime(year, month, day, hour_, tzinfo=ZONE).timestamp()


def days(last, reading, today):
    return backfill_range(last, reading, ZONE, today)


# Readings to fetch: nothing when the statistic has them, else at least four days.
today = date(2026, 12, 24)
assert days(hour(2026, 12, 23), hour(2026, 12, 23), today) is None
assert days(hour(2026, 12, 22), hour(2026, 12, 23), today) == (date(2026, 12, 20), date(2026, 12, 23))
# A long outage starts from the last day in the statistic, across months.
assert days(hour(2026, 11, 23), hour(2026, 12, 23), today) == (date(2026, 11, 23), date(2026, 12, 23))
# The rest of a day that was published in part.
assert days(hour(2026, 12, 23, 11), hour(2026, 12, 23), today) == (date(2026, 12, 20), date(2026, 12, 23))
# Hours from today cannot be fetched yet, so they neither count nor extend the range.
assert days(hour(2026, 12, 23), hour(2026, 12, 24, 9), today) is None
assert days(hour(2026, 12, 22), hour(2026, 12, 24, 9), today) == (date(2026, 12, 20), date(2026, 12, 23))
# The 23 and 25-hour days end at their own last hour.
for changed in (date(2026, 3, 29), date(2026, 10, 25)):
    last_hour = hour(changed.year, changed.month, changed.day)
    after = changed + timedelta(days=1)
    assert days(last_hour, last_hour + 3600, after) is None
    assert days(last_hour - 3600, last_hour, after) == (changed - timedelta(days=3), changed)

print("all checks passed")
