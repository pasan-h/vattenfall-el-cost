# Electricity Cost for Vattenfall (Sweden)

See what your electricity costs in Home Assistant: a cost history in the Energy dashboard, plus
this month's cost to date and projected. It combines your Vattenfall Eldistribution consumption
and fees with the monthly average spot price.

Unofficial, not affiliated with Vattenfall. It is built for a **monthly average** ("rörligt pris")
contract in Sweden. It is not suitable for hourly or quarter-hour priced, or fixed price, contracts.

## Requirements

- Home Assistant Core 2026.12.3 or later, with Recorder.
- The [Vattenfall integration](https://github.com/NicklasWallgren/ha-vattenfall), signed in with a
  **Vattenfall Eldistribution** account. Check that it shows hourly consumption and the transfer
  fee, energy tax and fixed fee sensors. Version 0.12.0 or later is needed to keep the hourly
  readings up to date.
- Your consumption history, imported once: run the action `vattenfall.backfill` under
  **Settings → Tools → Actions** with your earliest date, yesterday, and mode `hourly`. This
  creates the hourly statistic.
- A recent supplier invoice, for your markup and yearly fee.

## Install with Marketplace

1. Open **Settings → Marketplace** and select **Add from link**.
2. Paste `https://github.com/pasan-h/vattenfall-el-cost` and select **Add**.
3. Install the integration and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration** and search for
   **Electricity Cost for Vattenfall**.

Manual installation: copy `custom_components/electricity_cost` into `custom_components/` in your
configuration directory, restart and do step 4.

## Set up

The form suggests the Vattenfall statistic and sensors when it finds them. You can pick others,
as long as they have the same units.

| Field | What to choose or enter |
| --- | --- |
| Hourly consumption statistic | `Vattenfall Hourly Consumption …` |
| Transfer fee sensor | SEK/kWh, including VAT (`… Transfer fee incl. VAT`) |
| Energy tax sensor | SEK/kWh, including VAT (`… Energy tax incl. VAT`) |
| Fixed grid fee sensor | SEK/year, including VAT (`… Fixed fee incl. VAT, incl. discount`) |
| Price area | SE1 to SE4, printed on your invoice |
| Supplier markup | öre/kWh **excluding** VAT. Add up every per-kWh line except the spot price, for example "Fast påslag spot" and "Rörliga kostnader" |
| Supplier yearly fee | SEK/year excluding VAT ("Årsavgift") |
| Yearly fee waived until | Last day of a discount, if you have one |
| Earlier rates | Optional, see below |
| Keep hourly readings up to date | On by default, see below |

Change any of these later with **Configure** on the integration.

### Hourly readings

The Vattenfall integration updates its sensors by itself, but only adds hourly readings to the
statistic when its `vattenfall.backfill` action runs. With **Keep hourly readings up to date** on,
this integration runs that action when Vattenfall has published newer hours, normally once a day,
and then updates the cost. It fetches at least the last four days, and everything missing since the
last reading after a longer break. You need no automation for this.

It works when the fee sensors and the statistic come from the same Vattenfall entry.

## Add the cost to the Energy dashboard

1. Open **Settings → Dashboards → Energy** and edit your grid connection.
2. Keep your Vattenfall hourly consumption as the imported energy.
3. Under **Cost tracking**, choose the total-cost option and pick **Electricity cost**.

The first run downloads prices for your whole history, which can take a few minutes.

## Sensors

| Sensor | Meaning |
| --- | --- |
| `sensor.electricity_cost_this_month` | SEK incl. VAT for the newest month with readings, with the whole month's fixed fees. Attributes: kWh, last day included, average spot price |
| `sensor.electricity_cost_projected_month` | The same month if the rest of it matches its average use and price so far |

Vattenfall Eldistribution publishes full days, so figures normally run through yesterday.

## How it calculates

Each hour costs:

    (kWh × (monthly average spot + markup + transfer fee + energy tax) + share of fixed fees) × 1.25

The Energy dashboard spreads the fixed fees day by day. The month-to-date sensor counts them in
full, so the two differ until the month ends.

## Rates over time

- **Current rates** come from your fee sensors. When one changes, the new value applies from that
  day and earlier costs keep the old one.
- **Before you installed it**, today's transfer and fixed fees are assumed. Energy tax uses the
  Swedish rate for each year, keeping any regional reduction your sensor shows.
- **Markup** applies to the whole history.

If you know older rates, enter them under **Earlier rates** as a list, excluding VAT. Each entry
applies from its date until something newer:

```yaml
- from: "2024-07-01"
  transfer_fee: 0.33        # SEK/kWh
  fixed_fee_year: 1800      # SEK/year
- from: "2025-01-01"
  transfer_fee: 0.345
```

Allowed values: `transfer_fee`, `energy_tax`, `fixed_fee_year`, `markup` (SEK/kWh),
`trading_fee_year`.

Costs are estimates. Compare a month with your invoice.

## Data and privacy

Spot prices come from [elprisetjustnu.se](https://www.elprisetjustnu.se)
("Elpriser tillhandahålls av Elprisetjustnu.se"), available from November 2022. Requests contain
only the date and price area. Consumption and settings stay in Home Assistant.

## Troubleshooting

- **Hourly readings stop at an old day:** check that the Vattenfall sensor
  `Latest consumption reading` is newer, and check the log for `Could not update the hourly
  readings`. It is retried hourly.
- **Sensors unavailable:** check that the three fee sensors have values, then wait or reload the
  integration.
- **No cost in the Energy dashboard:** check the log for `No spot price`. It is retried hourly.
- **Cost differs from your invoice:** check the markup (excluding VAT) and add earlier rates.

## Development

    uv run --with tzdata python -B tests/test_calc.py
    ./tests/run-ha.ps1 -DockerHost <ssh host with Docker>

The second command runs the integration in a disposable Home Assistant container without network
access.

`tests/market_check.py` installs the public repository through Marketplace in such a container; how to
run it is in the file.
