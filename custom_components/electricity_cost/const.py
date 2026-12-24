"""Constants."""

DOMAIN = "electricity_cost"
STATISTIC_ID = f"{DOMAIN}:grid"
SIGNAL = f"{DOMAIN}_updated"

CONF_CONSUMPTION = "consumption_statistic"
CONF_TRANSFER_SENSOR = "transfer_fee_sensor"
CONF_TAX_SENSOR = "energy_tax_sensor"
CONF_FIXED_SENSOR = "fixed_fee_sensor"
CONF_AREA = "price_area"
CONF_MARKUP = "markup_ore"
CONF_TRADING_FEE = "trading_fee_year"
CONF_FREE_UNTIL = "trading_fee_free_until"
CONF_HISTORY = "rate_history"
CONF_BACKFILL = "update_readings"

# Fee sensor settings, the rate they set and the unit they must have (incl. VAT).
FEES = {
    CONF_TRANSFER_SENSOR: ("transfer_fee", "SEK/kWh"),
    CONF_TAX_SENSOR: ("energy_tax", "SEK/kWh"),
    CONF_FIXED_SENSOR: ("fixed_fee_year", "SEK/year"),
}
AREAS = ["SE1", "SE2", "SE3", "SE4"]
VAT = 0.25
CURRENCY = "SEK"
