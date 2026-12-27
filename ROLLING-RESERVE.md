# Rolling household protection

Ordinary and manual export protect the household from **now until the next cheap window**, not a fixed evening block. Each plan uses the latest battery reading, the remaining fractions of forecast hours, current forecast weather and the chosen household model. The raw archive is unchanged. No result is fitted to a user's hoped-for remainder.

For an audited metered model with at least 14 chronological calibration days and a valid remaining-window error distribution, the AC export-protection budget is the **peak cumulative forecast deficit plus the selected percentile of held-out errors for those remaining hours**. The broad historical consumption percentile is a fallback, not an additional floor. Live validation continues and is reported separately; archived forecast calibration does not mean the live weather provider has been validated. Forward errors are used only for comparable local start times and remaining durations. Old full-evening errors are not reused as last-hour errors.

Protection retains the historical floor when the model lacks the required calibration/source audit, and when Protect tonight explicitly requests extra protection. Unavailable/stale forecasts retain the existing fallback or block export; out-of-range temperatures still block ordinary/manual export. Solar credit still requires independent validation. Loss allowance, the minimum SOC, discretionary reserve, overrides, command buffer and all inverter interlocks remain separate and unchanged.

The dashboard distinguishes two questions:

- **Expected battery left at cheap charging:** stored energy minus the central remaining net demand divided by configured efficiency, assuming no further charging or export. The minimum appears once. If demand would cross it, the display retains the minimum and reports estimated later grid supply instead.
- **Safe export now:** energy above the risk-adjusted protection budget, less the independent command/reaction buffer. This can be zero even when the central prediction has energy left.

Expected battery energy is not a guarantee. Hourly records apportion partial hours uniformly; sudden heating, hot-water cycles and unusual household activity can differ. The model's error band describes observed forecast misses and can remain substantial. A cautious budget above stored energy is not itself a prediction of a household shortfall. Approved profitable Axle events have their existing separately authorised policy; the no-export projection does not assume such an event.

Offline checks: `tests/test_rolling_reserve.py` covers shrinking horizons, partial hours, calendar midnight, both UK DST changes, invalid/missing model inputs, explicit extra protection, comparable live-error windows, grid supply at the minimum and cheap-window boundaries. No inverter commands are issued by these tests.
