"""Set up from the UI."""

from datetime import date

import voluptuous as vol

from homeassistant.components.recorder.statistics import async_list_statistic_ids
from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, selector

from .const import (
    AREAS,
    CONF_AREA,
    CONF_BACKFILL,
    CONF_CONSUMPTION,
    CONF_FREE_UNTIL,
    CONF_HISTORY,
    CONF_MARKUP,
    CONF_TRADING_FEE,
    DOMAIN,
    FEES,
    STATISTIC_ID,
)

HISTORY_KEYS = (
    "energy_tax",
    "transfer_fee",
    "fixed_fee_year",
    "markup",
    "trading_fee_year",
)


async def _consumption_options(hass: HomeAssistant) -> list[dict]:
    rows = await async_list_statistic_ids(hass, statistic_type="sum")
    return [
        {
            "value": row["statistic_id"],
            "label": f"{row.get('name') or row['statistic_id']} ({row['statistic_id']})",
        }
        for row in rows
        if row.get("unit_class") == "energy" and row["statistic_id"] != STATISTIC_ID
    ]


def _detected(hass: HomeAssistant) -> dict:
    """Suggest the Vattenfall Eldistribution fee sensors, if installed."""
    found = {}
    for entry in er.async_get(hass).entities.values():
        if entry.platform != "vattenfall" or entry.disabled:
            continue
        for conf_key, (rate_key, _) in FEES.items():
            if entry.translation_key == rate_key.removesuffix("_year"):
                found[conf_key] = entry.entity_id
    return found


async def _schema(hass: HomeAssistant, current: dict) -> vol.Schema:
    consumption = await _consumption_options(hass)
    suggested = {**_detected(hass), **current}
    if CONF_CONSUMPTION not in suggested:
        for option in consumption:
            if option["value"].startswith("vattenfall:hourly_consumption"):
                suggested[CONF_CONSUMPTION] = option["value"]

    def field(marker, key, default=None):
        value = suggested.get(key, default)
        if value is None:
            return marker(key)
        return marker(key, description={"suggested_value": value})

    sensor = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))

    def number(unit):
        return selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, step="any", mode="box", unit_of_measurement=unit
            )
        )

    return vol.Schema(
        {
            field(vol.Required, CONF_CONSUMPTION): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=consumption, mode="dropdown", custom_value=True
                )
            ),
            **{field(vol.Required, key): sensor for key in FEES},
            field(vol.Required, CONF_AREA, "SE3"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=AREAS)
            ),
            field(vol.Required, CONF_MARKUP, 0): number("öre/kWh"),
            field(vol.Required, CONF_TRADING_FEE, 0): number("SEK/year"),
            field(vol.Optional, CONF_FREE_UNTIL): selector.DateSelector(),
            field(vol.Optional, CONF_HISTORY): selector.ObjectSelector(),
            vol.Optional(
                CONF_BACKFILL, default=current.get(CONF_BACKFILL, True)
            ): selector.BooleanSelector(),
        }
    )


def _errors(hass: HomeAssistant, data: dict) -> dict:
    errors = {}
    for conf_key, (_, unit) in FEES.items():
        state = hass.states.get(data[conf_key])
        if state is None or state.attributes.get("unit_of_measurement") != unit:
            errors[conf_key] = "wrong_unit"
    try:
        for row in data.get(CONF_HISTORY) or []:
            row["from"] = date.fromisoformat(str(row["from"])).isoformat()
            if set(row) - {"from", *HISTORY_KEYS}:
                raise ValueError
            for key in set(row) - {"from"}:
                row[key] = float(row[key])
    except (KeyError, TypeError, ValueError):
        errors[CONF_HISTORY] = "bad_history"
    return errors


class ElectricityCostFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = _errors(self.hass, user_input)
            if not errors:
                return self.async_create_entry(title="Electricity cost", data=user_input)
        schema = await _schema(self.hass, user_input or {})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return ElectricityCostOptions()


class ElectricityCostOptions(OptionsFlow):
    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = _errors(self.hass, user_input)
            if not errors:
                # Keep cleared optional fields cleared over the original data.
                user_input.setdefault(CONF_FREE_UNTIL, None)
                user_input.setdefault(CONF_HISTORY, None)
                return self.async_create_entry(data=user_input)
        current = user_input or {
            **self.config_entry.data,
            **self.config_entry.options,
        }
        schema = await _schema(self.hass, current)
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
