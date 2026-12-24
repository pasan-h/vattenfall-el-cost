"""Hourly electricity cost, free of Home Assistant imports so it can be tested alone."""

import calendar
from collections import Counter
from datetime import date, datetime, timedelta, tzinfo

RATE_KEYS = (
    "energy_tax",
    "transfer_fee",
    "fixed_fee_year",
    "markup",
    "trading_fee_year",
)


def month_key(start: datetime) -> str:
    return f"{start.year:04d}-{start.month:02d}"


def rates_for(rates: list[dict], day: str) -> dict:
    """Merge every rate row valid on `day`; later rows override earlier ones."""
    merged: dict = {}
    for row in sorted(rates, key=lambda r: r["from"]):
        if row["from"] <= day:
            merged.update(row)
    missing = [key for key in RATE_KEYS if key not in merged]
    if missing:
        raise ValueError(f"No rate for {', '.join(missing)} on {day}")
    return merged


def hourly_costs(
    rows: list[tuple[float, float]],
    zone: tzinfo,
    rates: list[dict],
    vat: float,
    prices: dict[str, float],
) -> list[tuple[float, float]]:
    """Return (start timestamp, cost incl. VAT) for each consumption hour.

    `rows` holds (start timestamp, kWh) in time order and `prices` the average
    spot price per month, per kWh excluding VAT. The series stops at the first
    month without a price, so that no hour is ever costed with a wrong one.
    """
    starts = [datetime.fromtimestamp(ts, zone) for ts, _ in rows]
    hours_in_day = Counter(start.date() for start in starts)
    result: list[tuple[float, float]] = []
    for (ts, kwh), start in zip(rows, starts):
        spot = prices.get(month_key(start))
        if spot is None:
            break
        rate = rates_for(rates, start.date().isoformat())
        per_kwh = spot + rate["markup"] + rate["energy_tax"] + rate["transfer_fee"]
        per_day = (rate["fixed_fee_year"] + rate["trading_fee_year"]) / 365
        cost = kwh * per_kwh + per_day / hours_in_day[start.date()]
        result.append((ts, cost * (1 + vat)))
    return result


def month_summary(
    rows: list[tuple[float, float]],
    zone: tzinfo,
    rates: list[dict],
    vat: float,
    prices: dict[str, float],
) -> dict | None:
    """Cost of the newest month with data, and its projection to month end.

    Unlike the hourly series, both include the whole month's fixed fees, as the
    invoice will. Returns None while that month has no price.
    """
    last = datetime.fromtimestamp(rows[-1][0], zone)
    key = month_key(last)
    if key not in prices:
        return None
    month = [
        (start, kwh)
        for start, kwh in ((datetime.fromtimestamp(ts, zone), kwh) for ts, kwh in rows)
        if month_key(start) == key
    ]
    month_days = calendar.monthrange(last.year, last.month)[1]
    days = len({start.date() for start, _ in month})
    variable = 0.0
    for start, kwh in month:
        rate = rates_for(rates, start.date().isoformat())
        variable += kwh * (
            prices[key] + rate["markup"] + rate["energy_tax"] + rate["transfer_fee"]
        )
    rate = rates_for(rates, last.date().isoformat())
    fixed = (rate["fixed_fee_year"] + rate["trading_fee_year"]) * month_days / 365
    return {
        "to_date": (variable + fixed) * (1 + vat),
        "projected": (variable / days * month_days + fixed) * (1 + vat),
        "kwh": sum(kwh for _, kwh in month),
        "through": last.date().isoformat(),
        "average_spot": prices[key],
    }


def backfill_range(
    last_ts: float, reading_ts: float, zone: tzinfo, today: date
) -> tuple[date, date] | None:
    """Days to fetch when Vattenfall has newer hours than the statistic, else None.

    Only whole days before `today` can be fetched. At least four days are, so that
    corrected or late hours are picked up too.
    """
    midnight = datetime(today.year, today.month, today.day, tzinfo=zone).timestamp()
    through = min(reading_ts, midnight - 3600)
    if last_ts >= through:
        return None
    end = datetime.fromtimestamp(through, zone).date()
    return min(datetime.fromtimestamp(last_ts, zone).date(), end - timedelta(days=3)), end


# Swedish energy tax per kWh excluding VAT, by calendar year.
ENERGY_TAX = {2022: 0.360, 2023: 0.392, 2024: 0.428, 2025: 0.439, 2026: 0.360}
ALWAYS = "2000-01-01"


def build_rates(
    observed: list[dict],
    markup: float,
    trading_fee: float,
    free_until: str | None,
    history: list[dict],
) -> list[dict]:
    """Combine what the fee sensors have shown with the user's own settings.

    `observed` rows are excl. VAT, oldest first. The oldest also covers the time
    before it was seen, except that earlier years get that year's energy tax,
    keeping any regional reduction the sensor shows. `history` rows win.
    """
    first = observed[0]
    rows = [{**first, "from": ALWAYS, "markup": markup, "trading_fee_year": 0.0}]
    seen_year = int(first["from"][:4])
    if seen_year in ENERGY_TAX:
        difference = first["energy_tax"] - ENERGY_TAX[seen_year]
        rows += [
            {"from": f"{year}-01-01", "energy_tax": tax + difference}
            for year, tax in ENERGY_TAX.items()
            if year <= seen_year
        ]
    rows += observed[1:]
    start = (
        (date.fromisoformat(free_until) + timedelta(days=1)).isoformat()
        if free_until
        else ALWAYS
    )
    rows.append({"from": start, "trading_fee_year": trading_fee})
    return rows + list(history)
