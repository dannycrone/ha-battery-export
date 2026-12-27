# Changelog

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
