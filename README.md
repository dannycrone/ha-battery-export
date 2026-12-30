# Hanchu Battery Export Controller

A standalone Home Assistant integration for coordinated timed battery export.
Scheduled/manual export, household protection and weather-aware learning work
without an Axle account. Axle Self Dispatch is an optional future event input.

## Install without copying files

1. In Home Assistant **Settings > Marketplace > Add from link**, enter
   `https://github.com/dannycrone/ha-battery-export` and install the integration.
   Restart when Home Assistant requests it.
2. In **Settings > Devices & services > Add integration**, select
   **Hanchu Battery Export Controller** and choose the existing inverter,
   consumption and weather sensors. Install/configure the native Hanchu
   integration first. No credentials are stored by this controller.
3. Open **Configure > Dashboard setup > Create or open dashboard**.
   The dashboard and its resource are created automatically. Existing edited
   dashboards are preserved; there is no YAML or resource file to copy.
4. Enter actual tariff rates (new-install defaults deliberately block ordinary export), then review the equipment limits, active tariffs and household reserve before
   enabling export. Master starts off on a new installation. Later restarts preserve your saved choice and wait for startup safety checks before scheduled operation.

The integration is shown under Devices & services. Marketplace manages downloads
and updates; these are separate Home Assistant pages. Legacy HACS links also open
Marketplace on current Home Assistant releases.

## Everyday use

**Today:** battery, spare energy, tonight's protection, export enable, Protect
 tonight and Stop. **Plan:** scheduled/manual export. **Learning:** forecast and
validation progress. **Settings:** active tariffs and normal protection. Technical,
Axle and data tools are separate detail pages. All cards remain independently
editable in Home Assistant.

Ordinary/manual export retains predicted household energy plus protection.
An explicitly authorised profitable Axle event can use a separate emergency floor
when replacement import costs are covered. IOG blocks Axle participation. Event
prices must be confirmed; no registration or participation is activated by install.

Only the Hanchu native bounded fast-discharge service is used. It has no power
setpoint. Planning/stop thresholds cannot replace the commissioned inverter and
DNO export protections. The current supported controller profile is limited to
12 kW and 40.96 kWh; do not assume other hardware has been validated. Keep the
inverter's independent minimum SOC. No live dispatch is part of installation.

## Learning and recovery

Measured EV AC energy is subtracted before household fitting. Missing EV readings
remain unknown, and reconstructed ASHP history remains a separate estimate. Historic
and issued forecasts, daily/yearly totals and curated context accumulate in a
portable archive. My data downloads a full ZIP and CSVs; keep copies off HA.
Restoring requires administrator access, disabled export and no owned session.
A full HA backup also retains settings, mappings, model/ownership Store and the
entity registry. Original sensor/inverter integrations need their own restoration.

Your readings, source mappings, account credentials and learning archives are
local to your installation and are not included in this source repository.

## Reading the two battery bars

Both bars use full battery capacity. The dashed line marks the minimum. Orange shows only stored energy held back above that minimum, including the extra margin for starting a command. Empty space never counts as surplus. Teal shows potential battery surplus before losses. The forecast bar carries that split forward under the no-export assumption, using the current protection decision. It does not predict a later controller decision.

The potential AC figure uses the safe-export sensor. It deducts the reaction buffer and start deadband and accounts for efficiency. It is neither a dispatch instruction nor a net meter prediction. The controller checks whether a whole segment fits and applies schedule, price, telemetry, ownership and power checks. An owned segment has separate continuation rules. Forecast details show the error allowance separately from household consumption.

Run the offline display checks with `node tests/cheap_window_card.cjs` and `node tests/dashboard_setup.cjs`.

[Hybrid shadow forecast](SHADOW.md) describes the optional read-only challenger, evidence collection and offline replay. The observer never supplies dispatch inputs.

## Today's export

The independent export_today card under Power now reads the whole-site daily grid export counter. It accepts an optional export_meter entity override in kWh. Revenue uses the current configured export rate for the whole day. Estimated net profit subtracts cheap replacement energy divided by the controller efficiency, using full precision before displaying pounds or pence. Direct solar, variable prices, battery wear, standing charges and later peak imports can change the actual result. This is a contribution estimate, separate from total household cost.

## Yesterday

The separate yesterday card uses the previous Europe/London calendar day, including UK clock changes. It requests five-minute import and export changes from Recorder and applies matching Octopus previous-day prices when a single import/export pair is available. Two-rate imports are grouped by price. Otherwise the configured cheap window groups the readings. Missing prices fall back to the configured rates, with a note. A missing meter interval withholds the result and triggers a retry. The card accepts import_meter and export_meter overrides in kWh.

Net electricity cost includes the configured standing charge and deducts gross export revenue once. The separate estimated export profit assumes cheap replacement at configured efficiency. All amounts on the two daily cards are in pounds with extra precision for small amounts. Values are rounded independently for display.
