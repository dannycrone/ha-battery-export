# Hybrid forecast observer

This optional observer estimates remaining household consumption excluding measured EV use, in AC kWh until the next cheap start. It cannot start or stop export, change the active learner, adjust the reserve or promote itself. It receives existing datasets by reference, reads small state snapshots, and publishes a comparison on the Learning card and in the status attribute `shadow_forecast`. It performs no extra training in Home Assistant. The existing active forecast continues to determine dispatch. Confirmation polling is a separate controller change documented in SEGMENTS.md.

## Installation and data

For an installation with the matching ecoNEXT entity IDs in shadow_runtime.py, place an empty JSON object in `battery_export_data/shadow-validation.json` before startup to opt in. Leave it absent to stay off. Only use the private replay seed on the site that produced it. To stop observing, move that file aside while the integration is unloaded. Retain a copy for recovery. This observer file is separate from the standard learning archive. It contains household schedules and validation summaries. Keep it private.

The observer runs in an executor approximately every ten minutes. It skips incomplete forecast coverage and missing EV-adjusted historical loads. It compares the same local hours with earlier completed windows only. It uses the configured match count and recency timescale, with a cap of 60 candidates in the final blend. Weekday, seasonal phase, major Christmas and New Year dates, hourly outdoor temperature, cloud, and 3/7/14-day demand trends affect ranking. This is a limited calendar signal, not a full holiday or occupancy calendar. Daylight saving windows with mismatching local hours are rejected. Partial hours use proportional energy.

The schedule feature compares indoor temperature shortfalls relative to the planned zone targets. Hot water periods give weight to the preceding tank temperature. This influences selection of historical consumption profiles rather than adding a second heating load. The active climate preset, manual overrides and actual compressor runtime may differ from programmed periods. Missing periods remain unknown. The observer records a daily snapshot of schedule settings for future matching. Historical snapshots are unavailable before installation. Older matches compare measured conditions under today's targets. The currently observed schedule is not proof of what was programmed in the past.

## Evaluation

The candidates are the active hourly model and a weighted mean of similar historical windows. For each local reference hour (08, 17, 20), use up to 42 prior completed comparisons to choose the analogue share in 10 percentage point steps, minimising absolute error with a small prior penalty. A share of zero or one is legitimate. With no evidence the initial comparison assigns 25% to analogues. The initial snapshot and the first available comparison in the opening 15 minutes of each reference hour are frozen, then scored after the final metered hour is available. Overlapping windows are correlated. Missing targets are skipped after three days. Keep at most 126 forward results and 60 schedule dates. Report forward error separately from any replay seed.

Offline replay requires NumPy, timezone data, the site's private archive and a JSON mapping of schedule entities to states. Run from the repository root with:

    python tests/shadow_replay.py PATH_TO_ARCHIVE SCHEDULE_JSON LAT LON --fit --seed
    python tests/shadow_replay.py PATH_TO_ARCHIVE SCHEDULE_JSON LAT LON --no-schedule

The first command writes replay predictions and a seed under the private archive path. The second reuses those predictions. Optional shadow-ev-*.csv files are headerless timestamp,energy pairs from hourly meter changes. Use the correct local timezone, latitude and longitude in the harness for other locations. The replay evaluates the selected model family with weekly refitting, archived fixed-lead weather and at-issue context. It cannot recreate every historic live forecast, sensor revision or tariff change. Historical results alone must never qualify a production switch.
