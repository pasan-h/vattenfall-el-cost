"""Keep the cost statistic and this month's figures up to date."""

import asyncio
import calendar
import logging
from datetime import date, datetime

import voluptuous as vol

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .calc import backfill_range, build_rates, hourly_costs, month_key, month_summary
from .const import (
    CONF_AREA,
    CONF_BACKFILL,
    CONF_CONSUMPTION,
    CONF_FREE_UNTIL,
    CONF_HISTORY,
    CONF_MARKUP,
    CONF_TRADING_FEE,
    CONF_TRANSFER_SENSOR,
    CURRENCY,
    DOMAIN,
    FEES,
    SIGNAL,
    STATISTIC_ID,
    VAT,
)
from .prices import FIRST_DAY, PriceClient

_LOGGER = logging.getLogger(__name__)

VATTENFALL = "vattenfall"
BACKFILL_TIMEOUT = 300


class CostUpdater:
    def __init__(self, hass: HomeAssistant, conf: dict) -> None:
        self.hass = hass
        self.conf = conf
        self.store = Store(hass, 1, f"{DOMAIN}.data")
        self.client = PriceClient(async_get_clientsession(hass), conf[CONF_AREA])
        self.data: dict | None = None
        self.summary: dict | None = None
        self.written = None
        self._backfill_failed = False
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        data = await self.store.async_load() or {}
        source = [self.conf[CONF_CONSUMPTION], *(self.conf[key] for key in FEES)]
        if data.get("source") != source:
            data = {"source": source, "rates": [], "prices": {}}
        self.data = data

    async def async_update(self, *_) -> None:
        async with self._lock:
            last = await self._async_update()
            if last is not None and await self._async_backfill(last):
                await self._async_update()

    def _vattenfall_entry(self) -> ConfigEntry | None:
        """The Vattenfall entry behind both the fee sensors and the statistic."""
        sensor = er.async_get(self.hass).async_get(self.conf[CONF_TRANSFER_SENSOR])
        if sensor is None or sensor.platform != VATTENFALL or not sensor.config_entry_id:
            return None
        entry = self.hass.config_entries.async_get_entry(sensor.config_entry_id)
        if entry is None:
            return None
        point = str(entry.data.get("metering_point_id", "")).lower()
        if self.conf[CONF_CONSUMPTION] != f"{VATTENFALL}:hourly_consumption_{point}":
            return None
        return entry

    def reading_sensor(self) -> str | None:
        """Vattenfall's sensor with the time of the newest published hour."""
        entry = self._vattenfall_entry()
        if entry is None or not self.conf.get(CONF_BACKFILL, True):
            return None
        return er.async_get(self.hass).async_get_entity_id(
            "sensor", VATTENFALL, f"{entry.entry_id}_latest_reading"
        )

    async def _async_backfill(self, last: float) -> bool:
        """Have Vattenfall write published hours that the statistic lacks.

        Its own updates only refresh sensors. If it ever writes the statistic
        itself, there is nothing newer to fetch here and this does nothing.
        """
        sensor = self.reading_sensor()
        state = self.hass.states.get(sensor) if sensor else None
        reading = dt_util.parse_datetime(state.state) if state else None
        entry = self._vattenfall_entry()
        if reading is None or entry is None or entry.state is not ConfigEntryState.LOADED:
            return False
        zone = await dt_util.async_get_time_zone("Europe/Stockholm")
        # Vattenfall checks against the system date, which can be behind Sweden's.
        today = min(dt_util.now(zone).date(), date.today())
        days = backfill_range(last, reading.timestamp(), zone, today)
        if days is None:
            return False
        try:
            async with asyncio.timeout(BACKFILL_TIMEOUT):
                await self.hass.services.async_call(
                    VATTENFALL,
                    "backfill",
                    {
                        "start_date": days[0].isoformat(),
                        "end_date": days[1].isoformat(),
                        "mode": "hourly",
                        "entry_id": entry.entry_id,
                    },
                    blocking=True,
                )
        except (HomeAssistantError, vol.Invalid, TimeoutError) as err:
            level = logging.DEBUG if self._backfill_failed else logging.WARNING
            _LOGGER.log(level, "Could not update the hourly readings, will retry: %r", err)
            self._backfill_failed = True
            return False
        self._backfill_failed = False
        _LOGGER.debug("Updated the hourly readings from %s to %s", *days)
        await get_instance(self.hass).async_block_till_done()
        return True

    def _read_fees(self) -> dict | None:
        """Current fees excl. VAT, or None while a sensor has no usable value."""
        fees = {}
        for conf_key, (rate_key, unit) in FEES.items():
            state = self.hass.states.get(self.conf[conf_key])
            if state is None or state.attributes.get("unit_of_measurement") != unit:
                return None
            try:
                fees[rate_key] = round(float(state.state) / (1 + VAT), 6)
            except ValueError:
                return None
        return fees

    async def _async_observe_fees(self) -> list[dict]:
        rates = self.data["rates"]
        fees = self._read_fees()
        if fees is None:
            return rates
        if rates and all(rates[-1][key] == value for key, value in fees.items()):
            return rates
        today = dt_util.now().date().isoformat()
        if rates and rates[-1]["from"] == today:
            rates.pop()
        rates.append({"from": today, **fees})
        await self.store.async_save(self.data)
        return rates

    async def _async_rows(self, zone) -> list[tuple[float, float]]:
        source = self.conf[CONF_CONSUMPTION]
        stats = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            dt_util.utc_from_timestamp(0),
            None,
            {source},
            "hour",
            {"energy": "kWh"},
            {"change"},
        )
        return [
            (row["start"], row["change"])
            for row in stats.get(source, [])
            if row.get("change") is not None
            and datetime.fromtimestamp(row["start"], zone).date() >= FIRST_DAY
        ]

    async def _async_update(self) -> float | None:
        """Recalculate, and return the start of the newest hour with consumption."""
        observed = await self._async_observe_fees()
        if not observed:
            _LOGGER.debug("Waiting for the fee sensors")
            return None
        zone = await dt_util.async_get_time_zone("Europe/Stockholm")
        rows = await self._async_rows(zone)
        if not rows:
            _LOGGER.warning("No hourly consumption in %s", self.conf[CONF_CONSUMPTION])
            return None

        last = rows[-1][0]
        rates = build_rates(
            observed,
            self.conf[CONF_MARKUP] / 100,
            self.conf[CONF_TRADING_FEE],
            self.conf.get(CONF_FREE_UNTIL),
            self.conf.get(CONF_HISTORY) or [],
        )
        prices = await self._async_prices(rows, zone)
        self.summary = month_summary(rows, zone, rates, VAT, prices)
        async_dispatcher_send(self.hass, SIGNAL)

        costs = hourly_costs(rows, zone, rates, VAT, prices)
        signature = (len(costs), round(sum(cost for _, cost in costs), 4))
        if not costs or signature == self.written:
            return last
        total = 0.0
        points = []
        for ts, cost in costs:
            total += cost
            points.append(
                {"start": dt_util.utc_from_timestamp(ts), "state": cost, "sum": total}
            )
        async_add_external_statistics(
            self.hass,
            {
                "has_sum": True,
                "mean_type": StatisticMeanType.NONE,
                "name": "Electricity cost",
                "source": DOMAIN,
                "statistic_id": STATISTIC_ID,
                "unit_class": None,
                "unit_of_measurement": CURRENCY,
            },
            points,
        )
        self.written = signature
        _LOGGER.info("Wrote %d hours of cost to %s", len(points), STATISTIC_ID)
        return last

    async def _async_prices(self, rows, zone) -> dict[str, float]:
        """Monthly averages. Finished months are saved, so each is fetched once."""
        stored = self.data["prices"]
        prices = dict(stored)
        last_day = datetime.fromtimestamp(rows[-1][0], zone).date()
        today = dt_util.now(zone).date()
        months = sorted({month_key(datetime.fromtimestamp(ts, zone)) for ts, _ in rows})
        for key in months:
            if key in prices:
                continue
            year, month = map(int, key.split("-"))
            month_end = date(year, month, calendar.monthrange(year, month)[1])
            try:
                prices[key] = await self.client.async_average(
                    date(year, month, 1), min(month_end, last_day)
                )
            except Exception as err:  # noqa: BLE001 - retried on the next run
                # The series stops at a missing month, so later ones can wait.
                _LOGGER.warning("No spot price for %s: %s", key, err)
                break
            if month_end < today and last_day >= month_end:
                stored[key] = prices[key]
                await self.store.async_save(self.data)
        return prices
