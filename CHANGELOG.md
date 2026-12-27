# Changelog

## 1.6.1

- Put energy above the minimum inside the battery bar, without a badge or an extra card.
- Label the orange marker with both protected kWh and percent of full capacity.
- Distinguish expected household use from the conservative reserve; show conversion allowance.
- Refresh the integration-owned card resource through native HA APIs on upgrade.
- Forecast, reserve settings, dispatch safety and inverter controls are unchanged.

## 1.6.0

- Four simplified main tabs and separate detail pages, with independent cards.
- Native HA integration setup/options and a one-button dashboard setup panel.
- Stable integration power sensors follow configurable source mappings.
- Default manual-export annotations are blank on new installations.
- Export remains off after installation/restart; existing settings and data persist.

The forecasting and dispatch safety engine is unchanged from the validated 1.5
model family. No live discharge test is part of the release.
