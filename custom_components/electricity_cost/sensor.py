"""This month's electricity cost, to date and projected."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import CURRENCY, DOMAIN, SIGNAL


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    updater = entry.runtime_data
    async_add_entities(
        [
            MonthCostSensor(updater, "to_date", "Electricity cost this month", "this_month"),
            MonthCostSensor(
                updater, "projected", "Electricity cost projected month", "projected_month"
            ),
        ]
    )


class MonthCostSensor(SensorEntity):
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 0

    def __init__(self, updater, key: str, name: str, suffix: str) -> None:
        self._updater = updater
        self._key = key
        self._attr_name = name
        self._attr_unique_id = f"{DOMAIN}_{suffix}"
        self._attr_native_unit_of_measurement = CURRENCY

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL, self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._updater.summary is not None

    @property
    def native_value(self):
        summary = self._updater.summary
        return None if summary is None else round(summary[self._key])

    @property
    def extra_state_attributes(self):
        summary = self._updater.summary
        if summary is None or self._key != "to_date":
            return None
        return {
            "kwh": round(summary["kwh"], 3),
            "through": summary["through"],
            "average_spot_excl_vat": round(summary["average_spot"], 4),
        }
