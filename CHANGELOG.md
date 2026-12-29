# Changelog

## 1.6.4 frontend correction

- During an active cheap window, show its configured end time and paused export instead of misleading zero-use and end-of-window battery projections. Restore the normal remaining-demand card outside the cheap window.
- Show Paused instead of a numerical export-surplus estimate during cheap charging. Forecast, reserve, command logic and enable state are unchanged; no HA restart is required.

## 1.6.4

- Preserve the validated saved master enable choice across restarts. New installations and invalid saved settings remain disabled by default.
- Independently gate all new starts until fresh post-start SOC, power, status and timer reports arrive and a checked valid reserve forecast is loaded.
- Reconcile interrupted owned sessions before later scheduled commands; do not resume manual requests or old event approvals. Confirm post-stop idle/timer reports and honour cooldown.
- Keep faults latched, leave unrelated inverter operations alone and require review for unattributable/malformed restored ownership. Startup checks never start a discharge themselves.

## 1.6.3

- Protect tonight expires at the next configured cheap charging start, including activation during an existing cheap window. Absolute deadlines persist across restarts and expire without rolling forward.
- Active protection follows charging-window edits. A disabled window cannot partly enable protection, and an already-expired deadline is never re-armed by an edit.
- The separate temporary reserve override retains its configurable hours-based duration. No reserve levels, export schedules or enable state are changed.

## 1.6.2

- Wait for enough surplus for a complete configured timed segment rather than starting one-minute crumbs at the reserve boundary.
- Separate start eligibility from running safety in both the arbiter and independent watchdog. An owned segment does not stop just because another full segment no longer fits.
- Retain the reaction buffer during discharge; use the existing SOC hysteresis only as additional start headroom. Hard reserves, overrides, disabled/fault/stale gates, deadlines and event cancellation remain immediate stop conditions.
- Keep bounded native commands, cooldown, physical confirmation and single-owner arbitration. No live discharge test and no automatic enable.

## 1.6.1

- Recalculate protection from the remaining weather-conditioned forecast and whole-window calibration errors. Audited metered models no longer take the maximum of that result and an unrelated historical consumption percentile while live validation builds.
- Preserve historical fallback for unavailable/unqualified models and explicit Protect tonight. Keep minimum SOC, command buffer, stale-sensor handling and all dispatch limits.
- Match forward forecast errors by remaining duration and local start; a full-evening miss is not reused as a last-hour buffer.
- Show the no-export expected battery energy and energy above minimum at cheap charging, separate from the export safety budget. Expected depletion reports later grid supply rather than predicting discharge below the minimum.
- Validate rolling horizons, partial hours, midnight, both DST transitions, missing forecast data, audit failure, extra protection and cheap-window boundaries without inverter commands.

- Put energy above the minimum inside the battery bar, without a badge or an extra card.
- Label the orange marker with both protected kWh and percent of full capacity.
- Distinguish expected household use from the conservative reserve; show conversion allowance.
- Refresh the integration-owned card resource through native HA APIs on upgrade.
- Minimum SOC, dispatch interlocks and inverter controls remain unchanged.

## 1.6.0

- Four simplified main tabs and separate detail pages, with independent cards.
- Native HA integration setup/options and a one-button dashboard setup panel.
- Stable integration power sensors follow configurable source mappings.
- Default manual-export annotations are blank on new installations.
- Export remains off after installation/restart; existing settings and data persist.

The forecasting and dispatch safety engine is unchanged from the validated 1.5
model family. No live discharge test is part of the release.
