"""Hourly electricity cost for the Energy dashboard."""

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started

from .const import DOMAIN, FEES
from .coordinator import CostUpdater

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    updater = CostUpdater(hass, {**entry.data, **entry.options})
    await updater.async_load()
    entry.runtime_data = updater
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    def run(*_) -> None:
        entry.async_create_background_task(hass, updater.async_update(), DOMAIN)

    @callback
    def sensor_changed(_event: Event) -> None:
        run()

    @callback
    def started(_hass: HomeAssistant) -> None:
        run()

    @callback
    def hourly(_now) -> None:
        run()

    entry.async_on_unload(async_at_started(hass, started))
    entry.async_on_unload(async_track_time_interval(hass, hourly, timedelta(hours=1)))
    tracked = [updater.conf[key] for key in FEES]
    if reading := updater.reading_sensor():
        tracked.append(reading)
    entry.async_on_unload(async_track_state_change_event(hass, tracked, sensor_changed))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
