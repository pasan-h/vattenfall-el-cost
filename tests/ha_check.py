"""Run in a disposable, network-disabled Home Assistant container."""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import sys
import traceback
from types import MappingProxyType
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.components.energy import data as energy, validate
from homeassistant.components.recorder import get_instance, statistics
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.helpers import entity_registry as er
from zeroconf import IPVersion

ZONE = ZoneInfo("Europe/Stockholm")
SOURCE = "vattenfall:hourly_consumption_test"
COST = "electricity_cost:grid"

# Stands in for the Vattenfall integration: its action writes one day of 1 kWh hours.
STUB = '''
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.exceptions import HomeAssistantError

calls = []
fail = False


async def async_setup_entry(hass, entry):
    async def backfill(call):
        calls.append(dict(call.data))
        if fail:
            raise HomeAssistantError("test failure")
        end = datetime.fromisoformat(call.data["end_date"])
        start = end.replace(tzinfo=ZoneInfo("Europe/Stockholm")).astimezone(timezone.utc)
        before = 100 + 24 * (end.day - 1)
        async_add_external_statistics(
            hass,
            {
                "has_sum": True,
                "mean_type": StatisticMeanType.NONE,
                "name": "Vattenfall Hourly Consumption TEST",
                "source": "vattenfall",
                "statistic_id": "vattenfall:hourly_consumption_test",
                "unit_class": "energy",
                "unit_of_measurement": "kWh",
            },
            [
                {"start": start + timedelta(hours=i), "state": 1, "sum": before + i + 1}
                for i in range(24)
            ],
        )

    hass.services.async_register("vattenfall", "backfill", backfill)
    return True


async def async_unload_entry(hass, entry):
    hass.services.async_remove("vattenfall", "backfill")
    return True
'''


def write_stub():
    folder = Path("/config/custom_components/vattenfall")
    folder.mkdir()
    (folder / "__init__.py").write_text(STUB)
    (folder / "config_flow.py").write_text(
        "from homeassistant.config_entries import ConfigFlow\n\n\n"
        "class Flow(ConfigFlow, domain='vattenfall'):\n    VERSION = 1\n    MINOR_VERSION = 2\n"
    )
    (folder / "manifest.json").write_text(
        '{"domain": "vattenfall", "name": "Vattenfall", "version": "0.0.1",'
        ' "codeowners": [], "documentation": "https://example.com", "iot_class": "calculated"}'
    )


async def settle(hass):
    for _ in range(3):
        await hass.async_block_till_done(wait_background_tasks=True)
        await get_instance(hass).async_block_till_done()


async def check_backfill(hass, entry, chosen, settings):
    """New readings are fetched once, and only for the matching, loaded entry."""
    source = config_entries.ConfigEntry(
        version=1, minor_version=2, domain="vattenfall", title="Grid", source="user",
        data={"metering_point_id": "TEST"}, options={}, unique_id="TEST",
        discovery_keys=MappingProxyType({}), subentries_data=None,
    )
    await hass.config_entries.async_add(source)
    assert source.state.value == "loaded", source.state
    import custom_components.vattenfall as stub

    registry = er.async_get(hass)
    for entity_id in chosen.values():
        registry.async_update_entity(entity_id, config_entry_id=source.entry_id)
    sensor = registry.async_get_or_create(
        "sensor", "vattenfall", f"{source.entry_id}_latest_reading", config_entry=source
    ).entity_id

    async def publish(day):
        reading = datetime(2026, 12, day, 23, tzinfo=ZONE).astimezone(timezone.utc)
        hass.states.async_set(sensor, reading.isoformat())
        await settle(hass)

    async def update():
        await entry.runtime_data.async_update()
        await settle(hass)

    async def december():
        rows = await get_instance(hass).async_add_executor_job(
            statistics.statistics_during_period,
            hass, datetime(2026, 12, 1, tzinfo=ZONE), None, {COST}, "hour", None, {"change"},
        )
        return [row["change"] for row in rows.get(COST, [])]

    # Reload so that the reading sensor is tracked: its change alone starts the update.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert stub.calls == []
    await publish(1)
    print("Backfill calls:", stub.calls)
    assert stub.calls == [{
        "start_date": "2026-11-28", "end_date": "2026-12-01",
        "mode": "hourly", "entry_id": source.entry_id,
    }]
    costs = await december()
    want = (24 * (1.0 + 0.2 + 0.36 + 0.3) + 2600 / 365) * 1.25
    print("New day cost:", len(costs), round(sum(costs), 2), "expected", round(want, 2))
    assert len(costs) == 24 and abs(sum(costs) - want) < 0.01
    await update()
    assert len(stub.calls) == 1

    # A failure keeps the figures, and the next run tries again.
    stub.fail = True
    await publish(2)
    assert len(stub.calls) == 2 and len(await december()) == 24
    assert hass.states.get("sensor.electricity_cost_this_month").state != "unavailable"
    stub.fail = False
    await update()
    assert len(stub.calls) == 3 and len(await december()) == 48

    # Vattenfall not loaded, or its sensor unavailable.
    assert await hass.config_entries.async_unload(source.entry_id)
    await publish(3)
    assert len(stub.calls) == 3
    assert await hass.config_entries.async_setup(source.entry_id)
    hass.states.async_set(sensor, "unavailable")
    await update()
    assert len(stub.calls) == 3

    # The entry belongs to another meter than the chosen statistic.
    hass.config_entries.async_update_entry(source, data={"metering_point_id": "OTHER"})
    await publish(3)
    assert len(stub.calls) == 3
    hass.config_entries.async_update_entry(source, data={"metering_point_id": "TEST"})

    # Switched off, then on again.
    options = hass.config_entries.options
    for enabled, calls in ((False, 3), (True, 4)):
        form = await options.async_init(entry.entry_id)
        result = await options.async_configure(
            form["flow_id"], {**settings, "update_readings": enabled}
        )
        assert result["type"] == "create_entry", result
        await settle(hass)
        assert len(stub.calls) == calls, (enabled, stub.calls)
    assert len(await december()) == 72
    print("Backfill: checks passed")


async def run():
    write_stub()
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
        await check_backfill(hass, entry, chosen, changed)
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
