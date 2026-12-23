"""Install the public repository with Marketplace in a disposable container.

Needs network access to GitHub and elprisetjustnu.se, but no credentials:

    ssh <docker host> "docker run --rm -i --tmpfs /config --entrypoint python \
      ghcr.io/home-assistant/home-assistant:2026.12.3 -u -" < tests/market_check.py
"""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import sys
import traceback
from unittest.mock import patch
from zoneinfo import ZoneInfo

import aiohttp
from yarl import URL
from zeroconf import IPVersion

from homeassistant import bootstrap, core, loader
from homeassistant.components.recorder import get_instance, statistics
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.setup import async_setup_component

REPOSITORY = "pasan-h/vattenfall-el-cost"
SOURCE = "vattenfall:hourly_consumption_test"
ALLOWED = (
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "www.elprisetjustnu.se",
)
sys.path.insert(0, "/config")
original = aiohttp.ClientSession._request


async def guarded(self, method, str_or_url=None, *args, **kwargs):
    url = URL(str_or_url or kwargs.pop("url"))
    if url.scheme != "https" or url.host not in ALLOWED:
        raise aiohttp.ClientConnectionError("Test blocked " + str(url.host))
    kwargs["headers"] = {
        key: value
        for key, value in (kwargs.get("headers") or {}).items()
        if key.lower() != "authorization"
    }
    kwargs.pop("auth", None)
    response = await original(self, method, url, *args, **kwargs)
    if url.host != "www.elprisetjustnu.se":
        print(" ", url.host, url.path, response.status)
    return response


async def run():
    os.chdir("/config")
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
        "frontend": {},
        "http": {"server_host": "127.0.0.1"},
    }
    assert await bootstrap.async_from_config_dict(config, hass)
    assert await async_setup_component(hass, "marketplace", {})
    await hass.async_start()
    await hass.async_block_till_done()

    marketplace = hass.config_entries.async_entries("marketplace")[0].runtime_data
    marketplace.configuration.token = "fixture"
    target = Path("/config/custom_components/electricity_cost")
    assert not target.exists()
    errors = await marketplace.async_register_repository(
        repository_full_name=REPOSITORY, category="integration"
    )
    print("Add repository errors:", errors)
    assert not errors
    repository = marketplace.repositories.get_by_full_name(REPOSITORY)
    await repository.async_install_repository()
    files = sorted(
        str(path.relative_to(target)) for path in target.rglob("*") if path.is_file()
    )
    print("Installed:", files)
    assert {"manifest.json", "prices.py", "brand/icon.png"} <= set(files)

    # What a restart would do: look for custom integrations again.
    hass.data.pop(loader.DATA_CUSTOM_COMPONENTS, None)

    zone = ZoneInfo("Europe/Stockholm")
    start = datetime(2026, 11, 1, tzinfo=zone).astimezone(timezone.utc)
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
            {
                "start": start + timedelta(hours=i),
                "state": 300 / hours,
                "sum": 300 / hours * (i + 1),
            }
            for i in range(hours)
        ],
    )
    for name, value, unit in (
        ("transfer", "0.445", "SEK/kWh"),
        ("tax", "0.45", "SEK/kWh"),
        ("fixed", "2500", "SEK/year"),
    ):
        hass.states.async_set("sensor.fee_" + name, value, {"unit_of_measurement": unit})
    await get_instance(hass).async_block_till_done()

    flow = hass.config_entries.flow
    result = await flow.async_init("electricity_cost", context={"source": "user"})
    result = await flow.async_configure(
        result["flow_id"],
        {
            "consumption_statistic": SOURCE,
            "transfer_fee_sensor": "sensor.fee_transfer",
            "energy_tax_sensor": "sensor.fee_tax",
            "fixed_fee_sensor": "sensor.fee_fixed",
            "price_area": "SE3",
            "markup_ore": 10.0,
            "trading_fee_year": 600,
            "trading_fee_free_until": "2027-06-30",
        },
    )
    assert result["type"] == "create_entry", result
    for _ in range(3):
        await hass.async_block_till_done(wait_background_tasks=True)
        await get_instance(hass).async_block_till_done()
    state = hass.states.get("sensor.electricity_cost_this_month")
    print("This month:", state.state, dict(state.attributes))
    # 300 kWh at spot + markup + tax + transfer, plus 30 days of the fixed fee.
    per_kwh = state.attributes["average_spot_excl_vat"] + 0.1 + 0.36 + 0.356
    want = (300 * per_kwh + 2000 * 30 / 365) * 1.25
    assert abs(float(state.state) - want) < 1.5
    print("PASSED")


logging.basicConfig(level=logging.ERROR)
try:
    with (
        patch(
            "homeassistant.components.zeroconf._async_get_zc_args",
            return_value={"interfaces": ["127.0.0.1"], "ip_version": IPVersion.V4Only},
        ),
        patch.object(aiohttp.ClientSession, "_request", guarded),
    ):
        asyncio.run(asyncio.wait_for(run(), 240))
except BaseException:
    traceback.print_exc()
    sys.stdout.flush()
    os._exit(1)
sys.stdout.flush()
os._exit(0)
