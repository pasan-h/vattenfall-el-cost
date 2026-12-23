"""Run in a disposable, network-disabled Home Assistant container."""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
import sys
import traceback
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant import bootstrap, core, loader
from homeassistant.components.energy import data as energy, validate
from homeassistant.components.recorder import get_instance, statistics
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.helpers import entity_registry as er
from zeroconf import IPVersion

ZONE = ZoneInfo("Europe/Stockholm")
SOURCE = "vattenfall:hourly_consumption_test"
COST = "electricity_cost:grid"


async def settle(hass):
    for _ in range(3):
        await hass.async_block_till_done(wait_background_tasks=True)
        await get_instance(hass).async_block_till_done()


async def run():
    hass = core.HomeAssistant("/config")
    loader.async_setup(hass)
    hass.config.skip_pip = True
    config = {
        "homeassistant": {
            "time_zone": "Europe/Stockholm",
            "currency": "SEK",
            "latitude": 59.3,
            "longitude": 18.0,
            "elevation": 1,
            "unit_system": "metric",
        },
        "recorder": {"commit_interval": 0},
        "energy": {},
        "sensor": {},
        "frontend": {},
        "http": {},
    }
    assert await bootstrap.async_from_config_dict(config, hass)
    await hass.async_start()
    await hass.async_block_till_done()

    # 100 kWh spread over November 2026, and fee sensors like Vattenfall's.
    start = datetime(2026, 11, 1, tzinfo=ZONE).astimezone(timezone.utc)
    hours = 30 * 24
    statistics.async_add_external_statistics(
        hass,
        {
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "name": "Vattenfall Hourly Consumption TEST",
            "source": "vattenfall",
            "statistic_id": SOURCE,
            "unit_class": "energy",
            "unit_of_measurement": "kWh",
        },
        [
            {"start": start + timedelta(hours=i), "state": 100 / hours, "sum": 100 / hours * (i + 1)}
            for i in range(hours)
        ],
    )
    registry = er.async_get(hass)
    fees = {
        "transfer_fee_sensor": ("transfer_fee", "0.445", "SEK/kWh"),
        "energy_tax_sensor": ("energy_tax", "0.45", "SEK/kWh"),
        "fixed_fee_sensor": ("fixed_fee", "2500", "SEK/year"),
    }
    chosen = {}
    for field, (key, value, unit) in fees.items():
        entry = registry.async_get_or_create(
            "sensor", "vattenfall", key, translation_key=key, suggested_object_id="grid_" + key
        )
        chosen[field] = entry.entity_id
        hass.states.async_set(entry.entity_id, value, {"unit_of_measurement": unit})
    await settle(hass)

    async def average(self, first, last):
        return 1.0

    flow = hass.config_entries.flow
    result = await flow.async_init("electricity_cost", context={"source": "user"})
    print("Flow:", result["type"], result.get("step_id"))
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    print("Suggested:", suggested)
    assert suggested["consumption_statistic"] == SOURCE
    assert all(suggested[field] == entity_id for field, entity_id in chosen.items())

    user = {
        "consumption_statistic": SOURCE,
        **chosen,
        "price_area": "SE3",
        "markup_ore": 10.0,
        "trading_fee_year": 600,
        "trading_fee_free_until": "2027-06-30",
    }
    bad = await flow.async_configure(
        result["flow_id"], {**user, "energy_tax_sensor": chosen["fixed_fee_sensor"]}
    )
    assert bad["errors"] == {"energy_tax_sensor": "wrong_unit"}

    import custom_components.electricity_cost.prices as prices

    def expected(kwh_price_excl, fixed_year_excl):
        return (100 * kwh_price_excl + fixed_year_excl * 30 / 365) * 1.25

    async def month_cost():
        await settle(hass)
        rows = await get_instance(hass).async_add_executor_job(
            statistics.statistics_during_period,
            hass, start, None, {COST}, "month", None, {"change"},
        )
        return rows[COST][0]["change"]

    with patch.object(prices.PriceClient, "async_average", average):
        result = await flow.async_configure(result["flow_id"], user)
        assert result["type"] == "create_entry", result
        entry = result["result"]
        cost = await month_cost()
        want = expected(1.0 + 0.1 + 0.36 + 0.356, 2000)
        print("Month cost:", round(cost, 2), "expected", round(want, 2))
        assert abs(cost - want) < 0.01
        sensors = {
            name: hass.states.get("sensor.electricity_cost_" + name).state
            for name in ("this_month", "projected_month")
        }
        print("Sensors:", sensors)
        assert all(abs(float(value) - want) < 1 for value in sensors.values())

        again = await flow.async_init("electricity_cost", context={"source": "user"})
        assert again["type"] == "abort", again

        options = hass.config_entries.options
        form = await options.async_init(entry.entry_id)
        history = [{"from": "2026-11-01", "transfer_fee": 0.3}]
        changed = {**user, "markup_ore": 20, "rate_history": history}
        changed.pop("trading_fee_free_until")
        result = await options.async_configure(form["flow_id"], changed)
        assert result["type"] == "create_entry", result
        cost = await month_cost()
        # No waiver now, a higher markup, and the 2026-11 transfer fee row.
        want = expected(1.0 + 0.2 + 0.36 + 0.3, 2000 + 600)
        print("After options:", round(cost, 2), "expected", round(want, 2))
        assert abs(cost - want) < 0.01

        manager = await energy.async_get_manager(hass)
        await manager.async_update(
            {"energy_sources": [energy.ENERGY_SOURCE_SCHEMA(
                [{"type": "grid", "stat_energy_from": SOURCE, "stat_cost": COST,
                  "stat_energy_to": None, "stat_compensation": None,
                  "entity_energy_price": None, "number_energy_price": None,
                  "entity_energy_price_export": None, "number_energy_price_export": None,
                  "cost_adjustment_day": 0}]
            )[0]]}
        )
        await settle(hass)
        issues = await validate.async_validate(hass)
        print("Energy issues:", issues.energy_sources)

        assert await hass.config_entries.async_reload(entry.entry_id)
        await settle(hass)
        print("Reload:", entry.state.value)
        assert entry.state.value == "loaded"
    await hass.async_stop()


logging.basicConfig(level=logging.ERROR)
try:
    with patch(
        "homeassistant.components.zeroconf._async_get_zc_args",
        return_value={"interfaces": ["127.0.0.1"], "ip_version": IPVersion.V4Only},
    ):
        asyncio.run(asyncio.wait_for(run(), 85))
except BaseException:
    traceback.print_exc()
    sys.stdout.flush()
    os._exit(1)
print("DONE")
sys.stdout.flush()
os._exit(0)
